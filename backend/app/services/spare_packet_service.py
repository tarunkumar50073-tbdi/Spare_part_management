"""Spare receipts, packets, QR labels and FIFO — the store's spec of 27 Oct 2026
(ERP gate entry -> physical verification -> packet creation -> unique QR labels
-> FIFO stock -> issue of whole packets). The models say what each thing is
(models/spare_packet.py); this is what may be done with them.

The store chose (27 Oct 2026):
  * stock comes in as today, when ERP accepts the GRN (ErpGrnPostingService);
    verifying, packing and printing never add stock — "ERP accept pe (abhi jaisa)";
  * stock already on the shelf stays loose and is issued by quantity, and the
    supervisor may make an OPENING batch of it to pack — "loose rahe, chaho to
    packet bana sako";
  * packet or individual unit is chosen when the labels are made, receipt by
    receipt — "label banate waqt supervisor chune".

And on 27 Oct 2026, later:
  * the stock already on the shelf gets labels too, rack by rack — the Old
    stock list (old_stock): count, pack, print. A receipt row from before the
    receipts were first read is old stock, never a receipt to verify;
  * a box that comes with the supplier's own QR / barcode gets no label of
    ours — "uske qr/bar ko map karenge apne part k saath". If every box's code
    differs, each box is a packet carrying that code (supplier_code: FIFO and
    one issue, as our labels); if the code is the same on every box, a box
    cannot be told apart, so the code is mapped to the part (Map to Part) and
    the stock stays loose, issued by scanning it with a quantity.

And on 28 Oct 2026: labels after the gate entry, not after ERP's QC — "gate
entry k baad store verification k baad hi (QR) nikal de"; "store stock to erp
api se update hoga jo erp ka process h". A spare part's ERP gate entry is a
receipt (source GATE, receipts_from_gate) to verify and label at once; its
packets wait as QC_PENDING — printed, never issued — until ERP accepts the GRN,
which finds the gate receipt (receipt_for_ledger) and puts them on the shelf,
or cancels what QC did not accept. Stock still moves only with ERP.

Invariants kept here and in SpareStockService:
  * a receipt's packets never hold more than it was verified at (nor than it
    received), and all AVAILABLE packets of a part never more than its on hand;
  * a packet is issued whole, once (a conditional UPDATE: two scans of the same
    QR cannot both win), in the same transaction as the ISSUE ledger row;
  * FIFO is by receipt — received_on, then receipt id — not by the day a label
    was printed; issuing from a newer receipt while an older one still has
    packets needs a recorded reason.
"""
import math
import re
import secrets
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.base import utcnow
from app.models.app_setting import AppSetting
from app.models.gate_entry import GateEntry
from app.models.label_print_audit import LabelPrintAudit
from app.models.part import Part
from app.models.part_barcode import PartBarcode
from app.models.receiving_register import ReceivingRegister
from app.models.spare_packet import SpareBatch, SparePacket
from app.models.spare_stock import SpareStock, SpareStockLedger
from app.models.store import Section
from app.utils.db_tx import atomic
from app.utils.exceptions import BadRequestError, NotFoundError

STORE = "MAINTENANCE"
CODE_PREFIX = "SPK-"
# The packet code since 28 Oct 2026 (the store: "TBdatepartnomber", "2026 krna
# 26 ki jagah"): TB + the date + the Part No. + "-" + that part's label number
# on that date. The date is YYYYMMDD since 10 Nov 2026 (the store: "tb k baad
# yyyymmdd format hona chahiye") — TB20261110CNTR3953-01; it was DDMMYYYY
# before (TB28102026CNTR0332-01). The date is when the material came in (the
# receipt's date), or the labelling day for old stock. Codes made before —
# DDMMYYYY ones and SPK-XXXXXXXX — keep working: a packet is found by its
# stored code, and both date orders are 8 digits. They never collide either:
# no YYYYMMDD reads as a valid DDMMYYYY date (month 13+), nor the other way.
# Since 14 Nov 2026 the code has no label number ("dono me number hata de,
# saare change kar de old bhi"): TB + date + Part No. - every packet (or
# individual piece) of a part made with one date carries the same code, and the
# packets themselves are told apart by their id and seq. A scan of the code
# takes the oldest available packet of it; scanning it again takes the next.
# An old label with "-NN" still scans: the number is dropped (lot_code).
TB_PREFIX = "TB"
# A label of the rework shelf ends in "-RW" (17 Nov 2026: "rework ka qr scan karen to
# uski location and uski jitni qty wo khule and ok material ka qr ... uski"): its own
# code, so a scan knows the shelf, and fresh and rework stock keep their own FIFO.
TB_CODE = re.compile(r"TB\d{8}[A-Z0-9]+(?:-RW)?(?:-\d{2,3})?")
REWORK_TAG = "-RW"
_LABEL_NO = re.compile(r"-\d{2,3}$")
CODE_MAX = 24                      # spare_packets.code
# What the QR carries besides the code, for any scanner to read ("naye date
# wala and spec and location"): CODE | spec | location. The app reads the code
# before the first "|".
QR_SEP = " | "
QR_SPEC_MAX = 68                   # 10 Nov 2026: "68 kar de" (was 60)
_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"     # no 0 / O / 1 / I to misread
MAX_PER_CALL = 500
MAX_ISSUE_AT_ONCE = 50                # labels of one part in one issue
MAX_QTY = Decimal("1000000")
PAGE_SIZE, MAX_PAGE_SIZE = 25, 100
# Parts measured, not counted - a length, a weight, a volume (14 Nov 2026: a
# rack's 30 MTR silicone sleeve would have got 30 labels): labelled as one lot,
# one QR for all of it, and issued from that label by quantity, a bit at a time.
# Rolls and sets are counted pieces.
BULK_UOMS = {"MTR", "MTRS", "MTT", "MT", "M", "METER", "METRE", "KG", "KGS", "LTR", "LTRS", "LIT", "L", "ML",
             "GM", "GMS", "GRAM"}


def is_bulk(part):
    """Is the part measured (metres, kilos, litres) rather than counted?"""
    return (getattr(part, "uom", None) or "").strip().upper().rstrip(".") in BULK_UOMS
# Parts labelled in one go from a rack (14 Nov 2026: "old stock k lable rack
# wise 1 saath").
MAX_RACK_PARTS = 300
# When receipts started being kept (app_settings): the first time the receipts
# were read. A receipt row from before is old stock on the shelf.
SINCE_KEY = "spare_packets_receipts_since"
# Who made a gate entry receipt, and who put / cancelled its labels at ERP's QC.
GATE_BY, QC_BY = "ERP-GATE", "ERP-QC"
GATE_LOCK_KEY = 72620281
# A packet that still waits for ERP's QC (a gate entry receipt not accepted yet)
# can be printed and cancelled, but never issued.
LABELLED = ("AVAILABLE", "QC_PENDING")
SUPPLIER_CODE_MAX = 255
# A box's code that is the same on every box (it names the part already, or two
# boxes were scanned alike): the screen offers to map it to the part instead.
SAME_CODE = "SAME_CODE"
# The Old stock list's states: nothing labelled yet; some labelled, more left;
# all of it labelled (or waiting in a receipt to be packed); and the part's
# supplier code is mapped, so its loose stock scans as it is.
OLD_TODO, OLD_PARTLY, OLD_DONE, OLD_RECEIPT, OLD_SUPPLIER = "TODO", "PARTLY", "DONE", "RECEIPT", "SUPPLIER"
OLD_SHOW = {"todo": (OLD_TODO, OLD_PARTLY), "done": (OLD_DONE, OLD_RECEIPT, OLD_SUPPLIER)}


def _token(n=8):
    return "".join(secrets.choice(_ALPHABET) for _ in range(n))


def _n(v):
    if v is None:
        return None
    v = float(v)
    return int(v) if v.is_integer() else round(v, 2)


def _iso(v):
    return v.isoformat() if v is not None else None


def _plant_date(stamp):
    if stamp is None:
        return None
    if isinstance(stamp, date) and not isinstance(stamp, datetime):
        return stamp
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone().date()


def _qty(value, label, allow_zero=False):
    try:
        q = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise BadRequestError(f"{label} must be a number") from None
    if not q.is_finite() or q < 0 or (q == 0 and not allow_zero):
        raise BadRequestError(f"{label} must be {'0 or more' if allow_zero else 'more than 0'}")
    if q > MAX_QTY:
        raise BadRequestError(f"{label} is too large")
    if q != q.quantize(Decimal("0.01")):
        raise BadRequestError(f"{label} can have at most 2 decimals")
    return q


def _text(value, limit, label):
    t = str(value).strip() if value is not None else ""
    if len(t) > limit:
        raise BadRequestError(f"{label} is too long (at most {limit} characters)")
    return t or None


def _filter_day(value, what):
    """A YYYY-MM-DD filter date; a 400 for anything else, not a 500 (21 Nov 2026 audit)."""
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise BadRequestError(f"{what} must be a date like 2026-11-21") from None


def _who(user):
    return (str(user) if user else "SYSTEM")[:60]


# What can stand between the code and the rest of a QR read. A scanner set to
# another keyboard layout, or used with Caps Lock on / Num Lock off, types the
# "|" as "\\" (10 Nov 2026: "TB10112026CNTR1544-01 \\ pcimr5-10-1"), so a
# backslash, a slash or a space ends the code too; a packet code has none.
_CODE_END = re.compile(r"[|\\/\s]")


def normalize_code(code):
    """A packet code as typed or scanned — a whole QR read (CODE | spec |
    location) gives its code, whatever the scanner made of the "|".

    A TB code is taken from anywhere in the read (10 Nov 2026): the wireless
    gun sometimes drops an Enter, so the tail of the scan before sits in front
    of the code ("232 PORT HONEYWELLTB20261110CGMM0810-01 SCANNER …", or a
    stray "h" before "TB…"), and two reads can run together."""
    text = (code or "").strip().upper()
    found = TB_CODE.search(text)
    if found:
        return found.group(0)
    return _CODE_END.split(text, 1)[0].strip()


def lot_code(code):
    """The code a label carries: a TB code without any old "-NN"."""
    c = normalize_code(code)
    return _LABEL_NO.sub("", c) if c.startswith(TB_PREFIX) else c


def is_packet_code(code):
    c = normalize_code(code)
    return c.startswith(CODE_PREFIX) or bool(TB_CODE.fullmatch(c))


def qr_payload(packet):
    """What a packet's QR carries: its code, the part's spec and the location
    — the code first, so the app (normalize_code) finds the packet by it."""
    spec = ((packet.part.specification if packet.part is not None else None) or "").strip()[:QR_SPEC_MAX]
    return QR_SEP.join(x for x in (packet.code, spec, (packet.location or "").strip()) if x)


def rack_of(location):
    """The rack a location is on — its first part: "R14-S1-B1 (2)" -> "R14"."""
    text = (location or "").strip().upper()
    return re.split(r"[-/ ]", text)[0] if text else "No location"


def _natural(text):
    """"R2" before "R10": the digits compared as numbers."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", (text or "").upper()) if t]


def _batch_ref(batch):
    """How a receipt is named in notes and files (25 Nov 2026: the app's own
    RCP- number "koi kaam ka nhi"): its ERP gate entry no., else its GRN no.,
    else "opening stock"; the RCP- number only when it has none of these."""
    if batch is None:
        return ""
    if batch.gate_entry_no:
        return f"gate entry {batch.gate_entry_no}"
    if batch.grn_no:
        return f"GRN {batch.grn_no}"
    if batch.source == "OPENING":
        return "opening stock"
    return batch.receipt_no or ""


class SparePacketService:

    # ---- figures --------------------------------------------------------------------

    @staticmethod
    def packed_available(part_id):
        """The part's quantity sitting in AVAILABLE packets."""
        v = (db.session.query(func.coalesce(func.sum(SparePacket.qty), 0))
             .filter(SparePacket.part_id == part_id, SparePacket.status == "AVAILABLE").scalar())
        return float(v or 0)

    @staticmethod
    def _packed_of(receipt_id):
        """What a receipt's packets hold, issued or not (cancelled ones freed theirs)."""
        v = (db.session.query(func.coalesce(func.sum(SparePacket.qty), 0))
             .filter(SparePacket.batch_id == receipt_id, SparePacket.status != "CANCELLED").scalar())
        return float(v or 0)

    def _on_hand(self, part_id):
        row = SpareStock.query.filter_by(part_id=part_id).first()
        return float(row.qty_on_hand or 0) if row and row.qty_on_hand is not None else 0.0

    def figures(self, part_id):
        on_hand = self._on_hand(part_id)
        packed = self.packed_available(part_id)
        return {"on_hand": _n(on_hand), "packed_available": _n(packed),
                "loose": _n(round(on_hand - packed, 2))}

    # ---- receipts ---------------------------------------------------------------------

    @staticmethod
    def _new_receipt_no():
        for _ in range(10):
            no = f"RCP-{_token(6)}"
            if not SpareBatch.query.filter_by(receipt_no=no).first():
                return no
        raise BadRequestError("Could not make a receipt number — try again")

    def receipt_for_ledger(self, ledger, user=None):
        """The receipt (batch) for a RECEIPT ledger row, made once. An ERP GRN
        row takes its GRN date, gate entry and supplier from the ERP GRN
        register; any other receipt row the plant date it was written."""
        found = SpareBatch.query.filter_by(ledger_id=ledger.id).first()
        if found is not None:
            return found
        part = ledger.part if getattr(ledger, "part", None) is not None else db.session.get(Part, ledger.part_id)
        erp = (ledger.status or "") == "ERP_GRN"
        rr = None
        if erp and ledger.reference:
            key = ledger.reference.strip().upper()
            rr = (ReceivingRegister.query
                  .filter(func.upper(func.trim(ReceivingRegister.grn_no)) == key,
                          func.upper(func.trim(ReceivingRegister.item_cd)) == (part.part_no or "").strip().upper())
                  .order_by(ReceivingRegister.grn_date).first())
        if erp:
            gate = self._gate_receipt_for(part, ledger, rr)
            if gate is not None:
                return gate
        received_on = (rr.grn_date if rr and rr.grn_date else None) or _plant_date(ledger.created_at) or date.today()
        receipt = SpareBatch(
            receipt_no=self._new_receipt_no(), store_code=part.store_code, part_id=part.id,
            source="ERP_GRN" if erp else "RECEIPT", ledger_id=ledger.id, received_on=received_on,
            qty=ledger.qty_delta, uom=part.uom,
            grn_no=ledger.reference if erp else None,
            gate_entry_no=rr.gate_entry_no if rr else None, gate_entry_dt=rr.gate_entry_dt if rr else None,
            invoice_no=getattr(ledger, "invoice_no", None) or (rr.challan_no if rr else None),
            supplier_name=rr.ven_name if rr else None, ven_cd=rr.ven_cd if rr else None,
            created_by=_who(user or ledger.created_by),
        )
        db.session.add(receipt)
        db.session.flush()
        return receipt

    # ---- receipts from the gate entry (28 Oct 2026) ------------------------------------

    @staticmethod
    def _gate_lock():
        """Two readers making gate receipts at once (the server's ERP read and a
        Receipts screen) take turns on PostgreSQL; SQLite has one writer anyway."""
        from sqlalchemy import text
        if db.engine.dialect.name == "postgresql":
            db.session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": GATE_LOCK_KEY})

    def receipts_from_gate(self, store_code, part_ids=None, since=None):
        """A receipt for every ERP gate entry of the store's active parts since
        receipts are kept that has none yet (one per gate entry no. + part, its
        lines added up). Nothing in stock moves: the stock still comes when ERP
        accepts the GRN (ErpGrnPostingService), which then finds this receipt.
        Returns how many were made."""
        since_day = _plant_date(since or self.receipts_since())
        G = GateEntry
        q = (db.session.query(G.gate_entry_no, func.min(G.gate_entry_dt), func.sum(G.qty), func.max(G.ven_cd),
                              func.max(G.ven_name), func.max(G.bill_no), Part.id)
             .join(Part, func.upper(func.trim(Part.part_no)) == func.upper(func.trim(G.item_code)))
             .filter(Part.store_code == store_code, Part.is_active.is_(True), G.gate_entry_no.isnot(None),
                     G.gate_entry_dt >= since_day, G.qty > 0)
             .group_by(G.gate_entry_no, Part.id))
        if part_ids:
            q = q.filter(Part.id.in_(part_ids))
        have = {(pid, (no or "").strip().upper()) for pid, no in db.session.query(SpareBatch.part_id, SpareBatch.gate_entry_no)
                .filter(SpareBatch.source == "GATE")}
        made = 0
        from app.utils.erp_unit import is_plant_doc
        for no, day, qty, ven_cd, ven_name, bill, pid in q.all():
            key = (pid, (no or "").strip().upper())
            # This plant's gate entries only: 2627/001/... is unit 10001 (5 Nov 2026).
            if key in have or not is_plant_doc(no):
                continue
            with atomic():
                self._gate_lock()
                taken = SpareBatch.query.filter(SpareBatch.source == "GATE", SpareBatch.part_id == pid,
                                                func.upper(func.trim(SpareBatch.gate_entry_no)) == key[1]).first()
                if taken is None:
                    part = db.session.get(Part, pid)
                    db.session.add(SpareBatch(
                        receipt_no=self._new_receipt_no(), store_code=store_code, part_id=pid, source="GATE",
                        received_on=day, qty=qty, uom=part.uom, gate_entry_no=no.strip(), gate_entry_dt=day,
                        invoice_no=bill, supplier_name=ven_name, ven_cd=ven_cd, created_by=GATE_BY))
                    db.session.flush()
                    made += 1
            have.add(key)
        return made

    def _gate_receipt_for(self, part, ledger, rr):
        """The gate entry receipt an accepted ERP GRN line belongs to: the one
        that already holds this GRN, else the part's oldest one not yet tied to
        a GRN from on / before the GRN date — the same supplier and quantity
        first. Tied to it, the labels made before QC go on the shelf, or are
        cancelled for what ERP did not accept. None when there is none."""
        grn = (ledger.reference or "").strip()
        found = (SpareBatch.query.filter(SpareBatch.source == "GATE", SpareBatch.part_id == part.id,
                                         func.upper(func.trim(SpareBatch.grn_no)) == grn.upper()).first()
                 if grn else None)
        if found is None:
            saved = AppSetting.get_value(SINCE_KEY)
            if saved:
                self.receipts_from_gate(part.store_code, part_ids=[part.id], since=datetime.fromisoformat(saved))
            grn_day = (rr.grn_date if rr and rr.grn_date else None) or _plant_date(ledger.created_at)
            from app.utils.erp_unit import is_plant_doc
            cands = [c for c in SpareBatch.query.filter(SpareBatch.source == "GATE", SpareBatch.part_id == part.id,
                                                        SpareBatch.grn_no.is_(None)).all()
                     if (not grn_day or not c.gate_entry_dt or c.gate_entry_dt <= grn_day)
                     and is_plant_doc(c.gate_entry_no)]
            if not cands:
                return None
            ven = ((rr.ven_cd if rr else None) or "").strip().upper()
            name = ((rr.ven_name if rr else None) or "").strip().upper()
            want = float(rr.receipt_qty) if rr is not None and rr.receipt_qty is not None else None

            def fit(c):
                same = (ven and (c.ven_cd or "").strip().upper() == ven) or (
                    name and (c.supplier_name or "").strip().upper() == name)
                return (not same, want is None or float(c.qty) != want, c.gate_entry_dt or date.max, c.id)

            found = min(cands, key=fit)
            found.grn_no = grn or None
            if not found.invoice_no and rr is not None:
                found.invoice_no = rr.challan_no
            if found.ledger_id is None and not SpareBatch.query.filter_by(ledger_id=ledger.id).first():
                found.ledger_id = ledger.id
            db.session.flush()
        self._release_gate_packets(found)
        return found

    @staticmethod
    def _accepted(receipt):
        """What ERP accepted into stock on a gate receipt's GRN (all its posts)."""
        if receipt.source != "GATE" or not receipt.grn_no:
            return None
        L = SpareStockLedger
        v = (db.session.query(func.coalesce(func.sum(L.qty_delta), 0))
             .filter(L.part_id == receipt.part_id, L.txn_type == "RECEIPT", L.status == "ERP_GRN",
                     func.upper(func.trim(L.reference)) == receipt.grn_no.strip().upper()).scalar())
        return float(v or 0)

    @staticmethod
    def _erp_grns_after_gate(receipts):
        """{receipt id: the ERP GRN line that most likely covers it, or None}
        for gate receipts not yet accepted (1 Dec 2026: "receipt me qc pending
        in erp dikha rha h but receiving me nhi") - the part's first GRN of
        THIS plant (2 Dec 2026 audit: never another unit's) on or after the
        gate day, the same part + date match Receiving uses (ERP does not link
        a gate entry to its GRN). None: no GRN made yet, so "GRN pending in
        ERP", not QC. One read for all of them (was one per receipt)."""
        from app.models.receiving_register import ReceivingRegister as R
        from app.utils.erp_unit import is_plant_doc
        want = [r for r in receipts if r.gate_entry_dt and r.part and r.part.part_no]
        out = {r.id: None for r in receipts}
        if not want:
            return out
        codes = sorted({r.part.part_no.strip().upper() for r in want})
        first = min(r.gate_entry_dt for r in want)
        by_code = {}
        for start in range(0, len(codes), 500):
            chunk = codes[start:start + 500]
            # item_cd as stored plus its upper-case form, so the item_cd index
            # serves the usual (already upper-case) codes.
            q = (R.query.filter(or_(R.item_cd.in_(chunk), func.upper(func.trim(R.item_cd)).in_(chunk)),
                                R.grn_date >= first, R.grn_no.isnot(None))
                 .order_by(R.grn_date, R.id))
            for g in q:
                if is_plant_doc(g.grn_no):
                    by_code.setdefault((g.item_cd or "").strip().upper(), []).append(g)
        for r in want:
            g = next((x for x in by_code.get(r.part.part_no.strip().upper(), [])
                      if x.grn_date and x.grn_date >= r.gate_entry_dt), None)
            if g is not None:
                out[r.id] = {"grn_no": g.grn_no, "grn_date": _iso(g.grn_date),
                             "accept_qty": _n(g.accept_qty) if g.accept_qty is not None else None}
        return out

    @classmethod
    def _erp_grn_after_gate(cls, receipt):
        return cls._erp_grns_after_gate([receipt]).get(receipt.id)

    def grn_pending_receipts(self, store_code, part_ids=None):
        """Gate receipts ERP has made no GRN for yet (1 Dec 2026: "jo card h
        grn / qc pending wo 0 dikha rha h") - arrived, not in the part's stock
        count, and no GRN of the part on / after the gate day in the register.
        Newest first."""
        from app.utils.erp_unit import is_plant_doc
        q = SpareBatch.query.filter(SpareBatch.store_code == store_code, SpareBatch.source == "GATE",
                                    SpareBatch.grn_no.is_(None))
        if part_ids is not None:
            q = q.filter(SpareBatch.part_id.in_(list(part_ids) or [0]))
        rows = [r for r in q.order_by(SpareBatch.received_on.desc(), SpareBatch.id.desc()).all()
                if is_plant_doc(r.gate_entry_no)]
        in_count = self._gate_in_count(store_code, rows)
        rows = [r for r in rows if r.id not in in_count]
        grns = self._erp_grns_after_gate(rows)
        return [r for r in rows if grns.get(r.id) is None]

    def _cap(self, receipt):
        """The most a receipt's packets may hold: what came in — for a gate
        receipt ERP has accepted, what ERP accepted."""
        accepted = self._accepted(receipt)
        return float(receipt.qty) if accepted is None else min(float(receipt.qty), accepted)

    def _release_gate_packets(self, receipt):
        """ERP accepted the GRN: the gate receipt's packets waiting for QC go on
        the shelf, oldest first, as far as the accepted quantity goes; the rest
        are cancelled — QC did not accept that much."""
        accepted = self._accepted(receipt) or 0.0
        live = float(db.session.query(func.coalesce(func.sum(SparePacket.qty), 0))
                     .filter(SparePacket.batch_id == receipt.id, SparePacket.status.in_(("AVAILABLE", "ISSUED")))
                     .scalar() or 0)
        waiting = (SparePacket.query.filter_by(batch_id=receipt.id, status="QC_PENDING")
                   .order_by(SparePacket.seq).all())
        for p in waiting:
            if live + float(p.qty) <= accepted + 1e-9:
                p.status = "AVAILABLE"
                live += float(p.qty)
            else:
                p.status = "CANCELLED"
                p.cancelled_at = utcnow()
                p.cancelled_by = QC_BY
                p.cancel_reason = (f"Not accepted in ERP QC — GRN {receipt.grn_no}: "
                                   f"{accepted:g} of {float(receipt.qty):g} accepted")[:255]
        db.session.flush()

    @staticmethod
    def receipts_since():
        """When receipts started being kept on this database: saved the first
        time it is asked (the receipts list's first read), or the first receipt
        batch made, if that was earlier. Stock received before is old stock —
        packed from the Old stock list, never a receipt to verify (it may be
        long issued)."""
        saved = AppSetting.get_value(SINCE_KEY)
        if saved:
            return datetime.fromisoformat(saved)
        first = (db.session.query(func.min(SpareBatch.created_at))
                 .filter(SpareBatch.source != "OPENING").scalar())
        now = utcnow()
        if first is not None and first.tzinfo is None:
            first = first.replace(tzinfo=timezone.utc)
        since = min(first, now) if first is not None else now
        AppSetting.set_value(SINCE_KEY, since.isoformat(), "SYSTEM")
        return since

    def sync_receipts(self, store_code):
        """A receipt for every RECEIPT ledger row of the store's parts that has
        none yet and came in since receipts are kept (receipts_since) — one an
        ERP GRN post missed, or another receipt row. Safe to run again and
        again (one receipt per ledger row)."""
        since = self.receipts_since()
        missing = (SpareStockLedger.query
                   .join(Part, Part.id == SpareStockLedger.part_id)
                   .outerjoin(SpareBatch, SpareBatch.ledger_id == SpareStockLedger.id)
                   .filter(Part.store_code == store_code, SpareStockLedger.txn_type == "RECEIPT",
                           SpareStockLedger.qty_delta > 0, SpareBatch.id.is_(None),
                           SpareStockLedger.created_at >= since)
                   .order_by(SpareStockLedger.id).limit(2000).all())
        made = 0
        for ledger in missing:
            try:
                with atomic():
                    self.receipt_for_ledger(ledger)
                made += 1
            except IntegrityError:
                db.session.rollback()       # made by a concurrent request a moment ago
        return made

    @staticmethod
    def last_grn_date(part, upto):
        """The newest GRN date of the part in ERP's register on or before
        `upto` (a GRN accepted as nothing - all rejected - left out), or None."""
        no = (part.part_no or "").strip().upper()
        if not no:
            return None
        return (db.session.query(func.max(ReceivingRegister.grn_date))
                .filter(func.upper(func.trim(ReceivingRegister.item_cd)) == no,
                        ReceivingRegister.grn_date <= upto,
                        or_(ReceivingRegister.accept_qty.is_(None), ReceivingRegister.accept_qty != 0))
                .scalar())

    def opening_receipt(self, part_id, qty, user=None, remarks=None):
        """A batch of the stock already on the shelf, so it can be packed — the
        store's "loose rahe, chaho to packet bana sako". It is counted by the
        supervisor making it, so it is verified at once; its date is when the
        shelf was last counted (it is the oldest stock there is). No stock
        moves: it can take no more than is loose."""
        part = db.session.get(Part, part_id)
        if part is None or not part.is_active:
            raise NotFoundError(f"Part {part_id} not found")
        q = _qty(qty, "Quantity")
        with atomic():
            self._lock_stock(part.id)
            figs = self.figures(part.id)
            if float(q) > figs["loose"]:
                raise BadRequestError(f"Only {figs['loose']:g} {part.uom or ''} of {part.part_no} is without a label "
                                      f"(in stock {figs['on_hand']:g}, in packets {figs['packed_available']:g})")
            row = SpareStock.query.filter_by(part_id=part.id).first()
            counted = (_plant_date(row.last_counted_at) or _plant_date(row.created_at)) if row else None
            # The date the material came in, not the day it is counted or labelled
            # (14 Nov 2026: "printing lable par receving date aani chahiye"): the
            # part's newest GRN in ERP's register up to the count; the count day
            # only when ERP has no GRN of it.
            when = self.last_grn_date(part, counted or date.today()) or counted
            now = utcnow()
            receipt = SpareBatch(
                receipt_no=self._new_receipt_no(), store_code=part.store_code, part_id=part.id, source="OPENING",
                received_on=when or date.today(), qty=q, uom=part.uom,
                verify_status="VERIFIED", verified_qty=q, verified_by=_who(user), verified_at=now,
                verify_remarks=_text(remarks, 255, "Remarks") or "Stock on the shelf, counted when the batch was made",
                created_by=_who(user),
            )
            db.session.add(receipt)
            db.session.flush()
        return self.receipt_dict(receipt)

    def verify(self, receipt_id, counted_qty, user=None, remarks=None):
        """The supervisor's physical count of a receipt. Counted = received is
        VERIFIED; anything else is a MISMATCH and needs a remark. Labels can be
        made only after, and never for more than was counted."""
        receipt = self._receipt(receipt_id)
        counted = _qty(counted_qty, "Counted quantity", allow_zero=True)
        remarks = _text(remarks, 255, "Remarks")
        mismatch = counted != Decimal(str(receipt.qty))
        if mismatch and not remarks:
            raise BadRequestError(f"Counted {_n(counted)} but {_n(receipt.qty)} was received — say why in Remarks")
        with atomic():
            packed = self._packed_of(receipt.id)
            if float(counted) < packed:
                raise BadRequestError(f"{packed:g} of this receipt is already in packets — the count cannot be less")
            receipt.verified_qty = counted
            receipt.verify_status = "MISMATCH" if mismatch else "VERIFIED"
            receipt.verified_by = _who(user)
            receipt.verified_at = utcnow()
            receipt.verify_remarks = remarks
        return self.receipt_dict(receipt)

    def unverify(self, receipt_id, reason, user=None):
        """Undo a receipt's verification: it waits for its count again (the
        store, 4 Nov 2026: a receipt verified by mistake or in a test had no way
        back — "haan bna de"). Only while none of its labels is live (cancel
        them first, or labels would be left without a count) and not while it
        is kept loose (Reopen first). A reason is asked for; the old count, who
        made it and when go in the Audit Trail. Never touches stock."""
        receipt = self._receipt(receipt_id)
        reason = _text(reason, 150, "Reason")
        if not reason:
            raise BadRequestError("Say why the verification is undone (wrong receipt, testing …)")
        if receipt.verify_status not in ("VERIFIED", "MISMATCH"):
            raise BadRequestError(f"This receipt ({_batch_ref(receipt)}) is not verified — there is nothing to undo")
        if receipt.loose_note:
            raise BadRequestError(f"This receipt ({_batch_ref(receipt)}) is kept loose — Reopen it first, then undo the verification")
        from app.services.audit_log_service import AuditLogService
        with atomic():
            live = (db.session.query(func.count(SparePacket.id))
                    .filter(SparePacket.batch_id == receipt.id, SparePacket.status != "CANCELLED").scalar() or 0)
            if live:
                raise BadRequestError(f"{live} label(s) of this receipt ({_batch_ref(receipt)}) are made — cancel them first, "
                                      "then undo the verification")
            was = (f"{receipt.verify_status.lower()} {_n(receipt.verified_qty)} by {receipt.verified_by or '?'}"
                   f" on {receipt.verified_at:%d.%m.%Y %H:%M} UTC" if receipt.verified_at else
                   f"{receipt.verify_status.lower()} {_n(receipt.verified_qty)}")
            AuditLogService().log(action="RECEIPT_UNVERIFIED", entity_type="SPARE_RECEIPT", entity_id=receipt.id,
                                  user="STORE", quantity=receipt.verified_qty,
                                  remarks=f"{_batch_ref(receipt)} by {_who(user)}: undid {was} — {reason}"[:255])
            receipt.verify_status = "PENDING"
            receipt.verified_qty = None
            receipt.verified_by = None
            receipt.verified_at = None
            receipt.verify_remarks = None
        return self.receipt_dict(receipt)

    # ---- packets ----------------------------------------------------------------------

    @staticmethod
    def _new_codes(part, day, n, rework=False):
        """The code of n new packets of a part on a date: TB + YYYYMMDD + Part
        No., the same for all of them (14 Nov 2026 - no label number); a label
        of the rework shelf ends in -RW (17 Nov 2026)."""
        no = re.sub(r"[^A-Z0-9]", "", (part.part_no or "").upper())
        stem = f"{TB_PREFIX}{day:%Y%m%d}"
        tag = REWORK_TAG if rework else ""
        return [f"{stem}{no[:max(1, CODE_MAX - len(stem) - len(tag))]}{tag}"] * n

    @staticmethod
    def standard_qty(part):
        """The part's Pkt Qty (Part Master package_standard), or None. Only a
        part with one is packed in our packets, always that many a packet
        (the store, 13 Nov 2026: "jinme qty h wo hi pack honge" ... "agar kisi
        part ki pkt qty standard badla pade to badal sake" - in Part Master)."""
        v = part.package_standard if part is not None else None
        return Decimal(str(v)) if v is not None and float(v) > 0 else None

    def plan(self, receipt, kind, packet_qty=None, count=None, last_smaller=False, supplier=False):
        """How a receipt's remaining verified quantity would be packed: the
        packets' quantities, and what stays loose. Nothing is written.
        Packets with our labels hold the part's Pkt Qty; boxes that carry the
        supplier's own label (`supplier`) hold what the supplier put in them."""
        if receipt.verify_status not in ("VERIFIED", "MISMATCH"):
            raise BadRequestError("Verify the receipt physically first — labels come after the count")
        if receipt.loose_note:
            raise BadRequestError(f"This receipt is kept loose: {receipt.loose_note}")
        verified = float(receipt.verified_qty if receipt.verified_qty is not None else 0)
        packable = round(min(verified, self._cap(receipt)) - self._packed_of(receipt.id), 2)
        if packable <= 0:
            raise BadRequestError("Everything verified on this receipt is already packed")
        if kind == "UNIT" and is_bulk(receipt.part):
            # One label for the whole lot of a measured part.
            size = Decimal(str(packable))
        elif kind == "UNIT":
            size = Decimal("1")
        elif kind == "PACKET" and supplier:
            size = _qty(packet_qty, "Quantity per packet")
        elif kind == "PACKET":
            std = self.standard_qty(receipt.part)
            if std is None:
                raise BadRequestError(
                    f"{receipt.part.part_no} has no Pkt Qty in Part Master — only parts with a Pkt Qty are packed. "
                    "Set it there to pack this part, or label each piece (Individual part).",
                    errors={"code": "NO_PKT_QTY"})
            if packet_qty not in (None, "") and _qty(packet_qty, "Quantity per packet") != std:
                raise BadRequestError(
                    f"{receipt.part.part_no} is packed {_n(std)} a packet (Pkt Qty in Part Master) — "
                    "change it there to pack another quantity",
                    errors={"code": "PKT_QTY", "pkt_qty": _n(std)})
            size = std
        else:
            raise BadRequestError("Choose Small Parts Packet or Individual Part")
        full = math.floor(round(packable / float(size), 6))
        n = full if count in (None, "") else int(_qty(count, "Number of packets"))
        if n > full:
            raise BadRequestError(f"Only {full} full packet(s) of {_n(size)} fit in the {packable:g} left to pack")
        sizes = [size] * n
        rest = round(packable - n * float(size), 2)
        if last_smaller:
            if kind == "UNIT":
                raise BadRequestError("An individual part is one piece — no smaller last label")
            if n != full or rest <= 0:
                raise BadRequestError("A smaller last packet is made only when packing all that is left")
            sizes.append(Decimal(str(rest)))
            rest = 0.0
        if not sizes:
            raise BadRequestError(f"{packable:g} is left — less than one packet of {_n(size)}"
                                  + ("" if kind == "UNIT" else "; tick the smaller last packet to pack it"))
        if len(sizes) > MAX_PER_CALL:
            raise BadRequestError(f"At most {MAX_PER_CALL} labels at a time")
        return {"packable": packable, "sizes": sizes, "loose_after": rest}

    def pack(self, receipt_id, kind, packet_qty=None, count=None, last_smaller=False, user=None,
             supplier_codes=None, location=None):
        """Make the receipt's packets (or individual units), each with its own
        QR code. Stock does not change: the packets are part of what is on
        hand, never more than is loose. `supplier_codes`: the boxes came with
        the supplier's own label — one code read off each box, in packet
        order; no label of ours is printed for them."""
        kind = (kind or "").upper()
        receipt = self._receipt(receipt_id)
        with atomic():
            self._lock_stock(receipt.part_id)
            db.session.refresh(receipt)
            plan = self.plan(receipt, kind, packet_qty, count, last_smaller, supplier=supplier_codes is not None)
            boxes = (self._box_codes(supplier_codes, len(plan["sizes"]), receipt.part)
                     if supplier_codes is not None else None)
            total = float(sum(plan["sizes"]))
            figs = self.figures(receipt.part_id)
            # A gate entry receipt ERP has not accepted yet is not in stock:
            # its labels wait for QC, and take nothing from the shelf.
            before_qc = receipt.source == "GATE" and not receipt.grn_no
            if not before_qc and total > figs["loose"] + 1e-9:
                raise BadRequestError(
                    f"Only {figs['loose']:g} of {receipt.part.part_no} is without a label on the shelf "
                    f"(in stock {figs['on_hand']:g}, in packets {figs['packed_available']:g}) — "
                    f"{total:g} cannot be packed")
            seq = (db.session.query(func.coalesce(func.max(SparePacket.seq), 0))
                   .filter(SparePacket.batch_id == receipt.id).scalar() or 0)
            # The code's date: when the material came in - for old stock, the day
            # the shelf was counted (its batch's received_on), never the day the
            # label is printed (14 Nov 2026: CNTR1543's one lot had three codes,
            # labelled on 5, 6 and 14 Nov), so a lot keeps one code.
            day = receipt.received_on or date.today()
            rework_shelf = (receipt.part.rework_location or "").strip()
            rework = bool(location and rework_shelf and location.strip() == rework_shelf)
            codes = self._new_codes(receipt.part, day, len(plan["sizes"]), rework=rework)
            made = []
            for i, size in enumerate(plan["sizes"]):
                seq += 1
                p = SparePacket(code=codes[i], kind=kind, batch_id=receipt.id, part_id=receipt.part_id,
                                seq=seq, qty=size, uom=receipt.uom or receipt.part.uom,
                                location=location or receipt.part.location,
                                status="QC_PENDING" if before_qc else "AVAILABLE",
                                created_by=_who(user),
                                supplier_code=boxes[i] if boxes else None)
                db.session.add(p)
                made.append(p)
            db.session.flush()
        return {"receipt": self.receipt_dict(receipt), "packets": [self.packet_dict(p) for p in made],
                "loose_after": _n(plan["loose_after"])}

    def cancel(self, code, reason, user=None):
        """Take back a packet made by mistake (AVAILABLE only). Its quantity is
        loose again; the code is never reused."""
        reason = _text(reason, 255, "Reason")
        if not reason:
            raise BadRequestError("Say why the packet is cancelled")
        packet = self._packet(code)
        with atomic():
            done = (SparePacket.query.filter(SparePacket.id == packet.id, SparePacket.status.in_(LABELLED))
                    .update({"status": "CANCELLED", "cancelled_at": utcnow(), "cancelled_by": _who(user),
                             "cancel_reason": reason}, synchronize_session=False))
            if not done:
                raise BadRequestError(f"Packet {packet.code} is {packet.status.lower()} — only an available one "
                                      "can be cancelled")
        db.session.refresh(packet)
        return self.packet_dict(packet)

    # ---- the supplier's own label ----------------------------------------------------------

    @staticmethod
    def _names_part(code):
        """The part a whole read names today — an active mapping, a Part No. or
        a part's own barcode — or None."""
        from app.services.barcode_service import BarcodeService
        bs = BarcodeService()
        mapping = bs.pb_repo.get_active_by_code(code)
        return mapping.part if mapping else bs.part_repo.get_by_scan_code(code)

    def _code_problem(self, code, part):
        """(message, same) when a box's code cannot be that box's own code:
        `same` = it is the part's code (the same on every box: keep it loose)."""
        if is_packet_code(code):
            return "That is one of our packet labels (TB… / SPK-…), not the supplier's code", False
        if len(code) > SUPPLIER_CODE_MAX:
            return f"The code is longer than {SUPPLIER_CODE_MAX} characters", False
        boxed = SparePacket.query.filter_by(supplier_code=code, status="AVAILABLE").first()
        if boxed is not None:
            return f"This code is already on packet {boxed.code} ({boxed.part.part_no}) on the shelf", False
        named = self._names_part(code)
        if named is not None:
            if named.id == part.id:
                return (f"This code is {part.part_no}'s own code (its Part No. or a code mapped to it) — the same on "
                        "every box, so a box cannot be told apart. Keep the stock loose: it is issued by scanning "
                        "this code with a quantity.", True)
            return f"This code belongs to another part, {named.part_no}", False
        return None, False

    def check_box_code(self, part_id, code):
        """What the screen says as each box's code is scanned: ok, or why not
        (same = the part's own code, so keep the stock loose instead)."""
        part = self._part(part_id)
        code = (code or "").strip()
        if not code:
            raise BadRequestError("Scan the code on the box")
        message, same = self._code_problem(code, part)
        return {"code": code, "ok": message is None, "message": message, "same": same,
                "fields": self._mappable(code)}

    def _box_codes(self, codes, n, part):
        """The boxes' codes, one per packet, each its box's own."""
        codes = [str(c).strip() if c is not None else "" for c in (codes or [])]
        if len(codes) != n or not all(codes):
            raise BadRequestError(f"Scan the supplier's code on every box: {n} box{'es' if n != 1 else ''}, "
                                  f"{sum(1 for c in codes if c)} scanned")
        first = {}
        for i, code in enumerate(codes):
            if code in first:
                raise BadRequestError(
                    f"Box {i + 1} has the same code as box {first[code] + 1} — the supplier's code is the same on "
                    "every box, so a box cannot be told apart. Keep the stock loose (the code is mapped to the "
                    "part and issued with a quantity), or print our labels.",
                    errors={"code": SAME_CODE, "scanned": code, "fields": self._mappable(code)})
            first[code] = i
            message, same = self._code_problem(code, part)
            if message:
                raise BadRequestError(f"Box {i + 1}: {message}",
                                      errors={"code": SAME_CODE if same else "BAD_CODE", "scanned": code,
                                              "fields": self._mappable(code)})
        return codes

    @staticmethod
    def _mappable(code):
        """What of a read can be mapped to a part: the whole read, and each of
        its fields (a supplier QR "ITEM|LOT|QTY") — none longer than a mapping
        holds."""
        from app.services.barcode_service import SCAN_CODE_MAX, scan_fields
        out = [code] if len(code) <= SCAN_CODE_MAX else []
        out += [f for f in scan_fields(code) if f != code and len(f) <= SCAN_CODE_MAX]
        return out

    def keep_loose(self, part_id, scanned, map_code=None, receipt_id=None, user=None):
        """The supplier's code is the same on every box: map it to the part, so
        scanning it names the part (Map to Part) — the stock stays loose and is
        issued with a quantity. A code that names the part already needs no
        mapping; one naming another part is refused. With `receipt_id`, that
        receipt is marked kept loose — nothing left to pack."""
        from app.services.barcode_service import BarcodeService
        part = self._part(part_id)
        scanned = (scanned or "").strip()
        if not scanned:
            raise BadRequestError("Scan the code on the box")
        if is_packet_code(scanned):
            raise BadRequestError("That is one of our packet labels (TB… / SPK-…), not the supplier's code")
        receipt = None
        if receipt_id is not None:
            receipt = self._receipt(receipt_id)
            if receipt.part_id != part.id:
                raise BadRequestError("That receipt is of another part")
            if receipt.verify_status not in ("VERIFIED", "MISMATCH"):
                raise BadRequestError("Verify the receipt physically first — labels come after the count")
        bs = BarcodeService()
        named = self._names_part(scanned)
        if named is None:
            field = bs._field_match(scanned)
            named = self._names_part(field) if field else None
        if named is not None and named.id != part.id:
            raise BadRequestError(f"This code belongs to another part, {named.part_no} — it cannot be "
                                  f"mapped to {part.part_no}")
        mapped = None
        with atomic():
            if named is None:
                fields = self._mappable(scanned)
                # A read of one field maps as it is; of several (ITEM|LOT|QTY), the
                # item code is picked — the whole read would change lot to lot.
                choice = (map_code or "").strip() or (fields[0] if len(fields) == 1 else "")
                if choice not in fields:
                    raise BadRequestError("Pick the part's item code out of the scanned code",
                                          errors={"code": "PICK_FIELD", "fields": fields})
                bs.map_supplier_barcode(part.id, choice, user=_who(user))
                mapped = choice
            if receipt is not None:
                shown = mapped or scanned
                receipt.loose_note = (f"Supplier code {shown[:80]} is the same on every box — kept loose, "
                                      "issued by scanning it with a quantity")[:255]
        return {"mapped": mapped, "already": named is not None, "part": self._part_dict(part),
                "receipt": self.receipt_dict(receipt) if receipt is not None else None}

    def reopen(self, receipt_id):
        """Undo keep_loose on a receipt: it can be packed again (the code stays mapped)."""
        receipt = self._receipt(receipt_id)
        with atomic():
            receipt.loose_note = None
        return self.receipt_dict(receipt)

    # ---- old stock on the shelf -------------------------------------------------------------

    def _old_figures(self, part_ids=None, store_code=None):
        """{part id: (packed available, packets ever, waiting in receipts)} —
        waiting = what open receipts (not OPENING, not kept loose) still have
        to pack: that stock gets its labels in the Receipts tab."""
        def scope(q, col):
            if part_ids is not None:
                return q.filter(col.in_(part_ids))
            return q.join(Part, Part.id == col).filter(Part.store_code == store_code)

        packed = dict(scope(db.session.query(SparePacket.part_id, func.sum(SparePacket.qty))
                            .filter(SparePacket.status == "AVAILABLE"), SparePacket.part_id)
                      .group_by(SparePacket.part_id).all())
        ever = dict(scope(db.session.query(SparePacket.part_id, func.count(SparePacket.id))
                          .filter(SparePacket.status.in_(("AVAILABLE", "ISSUED"))), SparePacket.part_id)
                    .group_by(SparePacket.part_id).all())
        in_batch = dict(scope(db.session.query(SparePacket.batch_id, func.sum(SparePacket.qty))
                              .filter(SparePacket.status != "CANCELLED"), SparePacket.part_id)
                        .group_by(SparePacket.batch_id).all())
        waiting = {}
        batches = scope(SpareBatch.query.filter(
            SpareBatch.source != "OPENING", SpareBatch.loose_note.is_(None),
            or_(SpareBatch.source != "GATE", SpareBatch.grn_no.isnot(None))), SpareBatch.part_id).all()
        # A gate receipt whose material is already in the part's stock count
        # is not "to verify" in Receipts (it says "Label from Old stock"), so it
        # waits for nothing here either (4 Dec 2026: CNMM2590 after Opening
        # from ERP - neither tab offered its labels).
        in_count = self._gate_in_count(store_code, batches)
        for b in batches:
            if b.id in in_count:
                continue
            cap = self._cap(b)
            limit = cap if b.verify_status == "PENDING" else min(float(b.verified_qty or 0), cap)
            left = round(limit - float(in_batch.get(b.id) or 0), 2)
            if left > 0:
                waiting[b.part_id] = round(waiting.get(b.part_id, 0) + left, 2)
        ids = set(packed) | set(ever) | set(waiting)
        return {pid: (float(packed.get(pid) or 0), int(ever.get(pid) or 0), float(waiting.get(pid) or 0))
                for pid in ids}

    @staticmethod
    def _old_row(on_hand, packed, ever, waiting, supplier):
        loose = max(round(on_hand - packed, 2), 0.0)
        wait = min(waiting, loose)
        todo = round(loose - wait, 2)
        if todo > 0:
            state = OLD_PARTLY if ever else (OLD_SUPPLIER if supplier else OLD_TODO)
        else:
            state = OLD_RECEIPT if wait > 0 else OLD_DONE
        return {"on_hand": _n(on_hand), "packed_available": _n(packed), "loose": _n(loose),
                "waiting_in_receipts": _n(wait), "to_label": _n(todo), "packets_made": ever, "state": state}

    def old_figures(self, part_id):
        part = self._part(part_id)
        packed, ever, waiting = self._old_figures([part.id]).get(part.id, (0.0, 0, 0.0))
        supplier = PartBarcode.query.filter_by(part_id=part.id, source="SUPPLIER", is_active=True).first()
        return self._old_row(self._on_hand(part.id), packed, ever, waiting, supplier is not None)

    def old_stock(self, store_code, section_id=None, rack=None, q=None, show="todo", page=1, page_size=50,
                  everything=False):
        """The Old stock list: every active part with stock on the shelf, rack
        by rack (section, rack, location, Part No.), what of it has no label
        yet (to_label = loose - what waits in a receipt) and its state, with
        the progress of the section / rack picked. `show`: todo (nothing or
        part labelled), done, or all."""
        query = (db.session.query(Part, SpareStock.qty_on_hand)
                 .join(SpareStock, SpareStock.part_id == Part.id)
                 .filter(Part.store_code == store_code, Part.is_active.is_(True), SpareStock.qty_on_hand > 0))
        if section_id not in (None, ""):
            if not str(section_id).strip().isdigit():
                raise BadRequestError("section_id must be a whole number")
            query = query.filter(Part.section_id == int(section_id))
        text = (q or "").strip()
        if text:
            like = f"%{text}%"
            query = query.filter(or_(Part.part_no.ilike(like), Part.part_name.ilike(like),
                                     Part.location.ilike(like), Part.rework_location.ilike(like),
                                     Part.specification.ilike(like)))
        found = query.all()
        figs = self._old_figures(store_code=store_code)
        supplier = {pid for (pid,) in db.session.query(PartBarcode.part_id)
                    .join(Part, Part.id == PartBarcode.part_id)
                    .filter(Part.store_code == store_code, PartBarcode.source == "SUPPLIER",
                            PartBarcode.is_active.is_(True)).distinct()}
        sections = {s.id: s.name for s in Section.query.all()}
        rows, racks = [], {}
        wanted_rack = (rack or "").strip().upper() or None
        for part, on_hand in found:
            packed, ever, waiting = figs.get(part.id, (0.0, 0, 0.0))
            row = self._old_row(float(on_hand or 0), packed, ever, waiting, part.id in supplier)
            # A part with a rework location sits on two shelves (14 Nov 2026: "rework wale
            # part k label nhi aa rhe" - R16's rework bins listed nothing): it is listed at
            # each, Fresh and Rework. One stock figure: what is labelled at one is no longer
            # without a label at the other.
            rework = (part.rework_location or "").strip()
            bins = [("FRESH" if rework else None, part.location)] + ([("REWORK", rework)] if rework else [])
            for bin_, where in bins:
                r = rack_of(where)
                tally = racks.setdefault(r, {"rack": r, "parts": 0, "to_do": 0})
                tally["parts"] += 1
                tally["to_do"] += row["state"] in OLD_SHOW["todo"]
                if wanted_rack and r != wanted_rack:
                    continue
                rows.append({"part": {"id": part.id, "part_no": part.part_no, "part_name": part.part_name,
                                      "uom": part.uom, "location": where,
                                      "specification": part.specification,
                                      "packet_qty": _n(self.standard_qty(part)), "bulk": is_bulk(part),
                                      "section": sections.get(part.section_id), "section_id": part.section_id},
                             "rack": r, "bin": bin_, **row})
        rows.sort(key=lambda x: ((x["part"]["section"] or "~").lower(), _natural(x["rack"]),
                                 _natural(x["part"]["location"]), x["part"]["part_no"] or ""))
        # Each part once, though a part with a rework shelf has two rows.
        once = list({x["part"]["id"]: x for x in rows}.values())
        summary = {"parts": len(once),
                   "to_do": sum(1 for x in once if x["state"] == OLD_TODO),
                   "partly": sum(1 for x in once if x["state"] == OLD_PARTLY),
                   "done": sum(1 for x in once if x["state"] in OLD_SHOW["done"]),
                   "qty_to_label": _n(round(sum(x["to_label"] for x in once), 2))}
        if show in OLD_SHOW:
            rows = [x for x in rows if x["state"] in OLD_SHOW[show]]
        size = max(1, len(rows)) if everything else max(1, min(int(page_size or 50), MAX_PAGE_SIZE))
        page = max(1, int(page or 1))
        return {"rows": rows[(page - 1) * size: page * size], "total": len(rows), "page": page,
                "pages": -(-len(rows) // size), "page_size": size, "summary": summary,
                "racks": sorted(racks.values(), key=lambda t: _natural(t["rack"]))}

    @staticmethod
    def old_stock_sections(store_code):
        """[{id, name}] of the sections holding the store's shelf stock."""
        rows = (db.session.query(Section.id, Section.name)
                .join(Part, Part.section_id == Section.id)
                .join(SpareStock, SpareStock.part_id == Part.id)
                .filter(Part.store_code == store_code, Part.is_active.is_(True), SpareStock.qty_on_hand > 0)
                .distinct().all())
        return [{"id": i, "name": n} for i, n in sorted(rows, key=lambda r: (r[1] or "").lower())]

    def _old_plan(self, part, counted, kind, packet_qty, last_smaller, supplier=False):
        """How `counted` of the part's unlabelled shelf stock would be packed —
        a plan of an opening batch not yet made."""
        figs = self.old_figures(part.id)
        if float(counted) > figs["to_label"] + 1e-9:
            wait = figs["waiting_in_receipts"]
            raise BadRequestError(
                f"Counted {_n(counted)} but the app has {figs['to_label']:g} {part.uom or ''} of {part.part_no} "
                f"without a label (in stock {figs['on_hand']:g}, in packets {figs['packed_available']:g}"
                + (f", waiting in receipts {wait:g}" if wait else "")
                + ") — put the extra stock right first (stock count), then label it")
        draft = SpareBatch(verify_status="VERIFIED", verified_qty=counted, qty=counted, part_id=part.id)
        draft.part = part
        plan = self.plan(draft, kind, packet_qty, None, last_smaller, supplier=supplier)
        if draft in db.session:          # pulled in through part's backref: never saved
            db.session.expunge(draft)
        return plan, figs

    def old_stock_plan(self, part_id, counted_qty, kind, packet_qty=None, last_smaller=False, supplier=False):
        part = self._part(part_id)
        counted = _qty(counted_qty, "Counted on the shelf")
        plan, figs = self._old_plan(part, counted, (kind or "").upper(), packet_qty, last_smaller, supplier)
        return {"figures": figs, **self._plan_out(plan)}

    @staticmethod
    def _plan_out(plan):
        sizes = plan["sizes"]
        last = sizes[-1] if len(sizes) > 1 and sizes[-1] != sizes[0] else None
        return {"packable": _n(plan["packable"]), "count": len(sizes), "packet_qty": _n(sizes[0]),
                "last_qty": _n(last), "total": _n(sum(sizes)), "loose_after": _n(plan["loose_after"])}

    def old_stock_pack(self, part_id, counted_qty, kind, packet_qty=None, last_smaller=False, user=None,
                       supplier_codes=None, remarks=None, bin=None):
        """Label old stock: what was counted on the shelf is packed as an
        OPENING batch of exactly what goes into packets (so nothing of it is
        left "to pack" in the Receipts tab); the rest stays loose. No stock
        moves."""
        part = self._part(part_id)
        counted = _qty(counted_qty, "Counted on the shelf")
        kind = (kind or "").upper()
        with atomic():
            self._lock_stock(part.id)
            plan, _ = self._old_plan(part, counted, kind, packet_qty, last_smaller, supplier_codes is not None)
            sizes = plan["sizes"]
            smaller = len(sizes) > 1 and sizes[-1] != sizes[0]
            note = _text(remarks, 120, "Remarks")
            opening = self.opening_receipt(
                part.id, sum(sizes), user=user,
                remarks=f"Old stock on the shelf: counted {_n(counted)}, packed {_n(sum(sizes))}"
                        + (f" — {note}" if note else ""))
            # Counted at the rework shelf: its labels say the rework location.
            where = (part.rework_location or "").strip() if (bin or "").upper() == "REWORK" else None
            out = self.pack(opening["id"], kind, packet_qty=sizes[0], count=len(sizes) - smaller,
                            last_smaller=smaller, user=user, supplier_codes=supplier_codes, location=where or None)
        out["counted"] = _n(counted)
        out["figures"] = self.old_figures(part.id)
        return out

    def rack_pack(self, items, user=None):
        """Label a rack's old stock in one go: for each part its counted qty;
        a part with a Pkt Qty goes in its packets (a smaller last packet for
        what is left), any other part a label a piece. Each part on its own:
        one that cannot be labelled (counted more than the app has, nothing
        counted) is reported and the rest are still made. The labels come
        back in rack order (location, then part), ready to print."""
        rows = [x for x in (items or []) if isinstance(x, dict)]
        if not rows:
            raise BadRequestError("No parts to label")
        if len(rows) > MAX_RACK_PARTS:
            raise BadRequestError(f"At most {MAX_RACK_PARTS} parts in one go")
        made, errors, done = [], [], 0
        for x in rows:
            # A bad row (a part gone, a count that is not a number) is reported
            # with the others, never aborts the run halfway with earlier parts
            # already labelled (21 Nov 2026 audit).
            try:
                part = self._part(x.get("part_id"))
            except (BadRequestError, NotFoundError) as exc:
                errors.append({"part_id": x.get("part_id"), "part_no": x.get("part_no"),
                               "message": getattr(exc, "message", None) or str(exc)})
                continue
            raw = x.get("counted_qty")
            if raw in (None, ""):
                continue                                   # not counted: left as it is
            try:
                if float(raw) <= 0:
                    continue
            except (TypeError, ValueError):
                errors.append({"part_id": part.id, "part_no": part.part_no,
                               "message": f"Counted qty '{raw}' is not a number"})
                continue
            std = self.standard_qty(part)
            try:
                counted = _qty(raw, "Counted on the shelf")
                bin_ = x.get("bin")
                if std is not None:
                    smaller = counted % std != 0
                    out = self.old_stock_pack(part.id, counted, "PACKET", last_smaller=smaller, user=user, bin=bin_)
                else:
                    out = self.old_stock_pack(part.id, counted, "UNIT", user=user, bin=bin_)
            except (BadRequestError, NotFoundError) as exc:
                db.session.rollback()
                errors.append({"part_id": part.id, "part_no": part.part_no,
                               "message": getattr(exc, "message", None) or str(exc)})
                continue
            done += 1
            made.extend(out["packets"])
        made.sort(key=lambda p: (_natural(p.get("location") or ""), p["part"]["part_no"], p["seq"], p["id"]))
        return {"parts": done, "packets": made, "errors": errors}

    # ---- FIFO and issue ---------------------------------------------------------------------

    @staticmethod
    def _fifo_query(part_id):
        return (SparePacket.query.join(SpareBatch, SpareBatch.id == SparePacket.batch_id)
                .filter(SparePacket.part_id == part_id, SparePacket.status == "AVAILABLE")
                .order_by(SpareBatch.received_on, SpareBatch.id, SparePacket.seq, SparePacket.id))

    def fifo_check(self, packet):
        """None when nothing older waits: no available packet came in on an
        earlier day than this one. Otherwise the oldest packet — issuing this
        one would skip it. Material of the same day is the same age, whichever
        receipt it was packed from (10 Nov 2026: three CNTR1543 packets, all
        old stock counted 05 Nov, warned "received 05 Nov should go before
        received 05 Nov" — "isme 1543-1 hi to h phir fifo warnig kyu")."""
        first = self._fifo_query(packet.part_id).first()
        if first is None or first.batch_id == packet.batch_id:
            return None
        if first.batch.received_on < packet.batch.received_on:
            return first
        return None

    def fifo(self, part_id):
        """The part's available packets in issue order, with its figures."""
        part = db.session.get(Part, part_id)
        if part is None:
            raise NotFoundError(f"Part {part_id} not found")
        rows = self._fifo_query(part_id).all()
        # Issue first: every packet of the oldest day (same day = same age).
        first_day = rows[0].batch.received_on if rows else None
        return {
            "part": self._part_dict(part), **self.figures(part_id),
            "packets": [{**self.packet_dict(p), "rank": i + 1, "issue_first": p.batch.received_on == first_day}
                        for i, p in enumerate(rows)],
        }

    def issue(self, code, department, user=None, employee_id=None, issued_to_mobile=None, issued_to=None,
              remarks=None, override_reason=None, scan_source=None, qty=None):
        """Issue a whole packet (or one individual unit): its full quantity,
        once, to a department + person, through the same issue as Scan Part's
        (ISSUE ledger row, journal). Skipping an older receipt's packets needs
        a reason, kept on the packet."""
        from app.services.spare_stock_service import SpareStockService
        packet = self._packet(code)
        if packet.status == "QC_PENDING":
            raise BadRequestError(f"Packet {packet.code} waits for quality (QC) in ERP — it can be issued once ERP "
                                  "accepts its GRN")
        if packet.status != "AVAILABLE":
            when = packet.issued_at.astimezone().strftime("%d-%b-%Y %H:%M") if packet.issued_at else ""
            raise BadRequestError(
                f"Packet {packet.code} was already issued{(' on ' + when) if when else ''}"
                f"{(' to ' + packet.department) if packet.department else ''}"
                if packet.status == "ISSUED" else f"Packet {packet.code} was cancelled — it cannot be issued")
        reason = _text(override_reason, 255, "FIFO reason")
        older = self.fifo_check(packet)
        if older is not None and not reason:
            raise BadRequestError(
                f"Older stock first: packet {older.code} (received {older.batch.received_on:%d-%b-%Y}) "
                f"should go before this one (received {packet.batch.received_on:%d-%b-%Y}). "
                "Issue that one, or give a reason to issue this one.",
                errors={"code": "FIFO", "oldest": self.packet_dict(older)})
        stock = SpareStockService()
        # A measured part's lot label (14 Nov 2026) gives a part of itself: the
        # qty asked goes out, the rest stays on the shelf under the same label.
        take = None
        if qty not in (None, "") and not is_bulk(packet.part):
            # A packet of a counted part goes whole: a smaller qty is refused,
            # not dropped unseen (21 Nov 2026 audit). Its own full qty is fine.
            if _qty(qty, "Issue qty") != Decimal(str(packet.qty)):
                raise BadRequestError(
                    f"Packet {packet.code} goes out whole ({_n(packet.qty)} {packet.uom or ''}) — "
                    "a part of it cannot be issued")
        if qty not in (None, "") and is_bulk(packet.part):
            take = _qty(qty, "Issue qty")
            if take > Decimal(str(packet.qty)):
                raise BadRequestError(f"Only {_n(packet.qty)} {packet.uom or ''} is left on label {packet.code}")
            if take == Decimal(str(packet.qty)):
                take = None                                   # all of it: the whole label goes
        if take is not None:
            with atomic():
                won = (SparePacket.query.filter(SparePacket.id == packet.id, SparePacket.status == "AVAILABLE",
                                                SparePacket.qty >= take)
                       .update({"qty": SparePacket.qty - take}, synchronize_session=False))
                if not won:
                    raise BadRequestError(f"Label {packet.code} was just issued from another screen")
                note = f"Part of lot {packet.code} ({_batch_ref(packet.batch)})"
                if older is not None:
                    note += f" — FIFO skipped: {reason}"
                if remarks:
                    note += f" · {remarks}"
                result = stock.issue(
                    packet.part_id, float(take), department, reference=packet.code, remarks=note[:255],
                    user=user, issued_to=issued_to, employee_id=employee_id, issued_to_mobile=issued_to_mobile,
                    scanned_code=packet.code, scan_source=scan_source, from_packet=True,
                )
            db.session.refresh(packet)
            result["packet"] = self.packet_dict(packet)
            return result
        with atomic():
            # The qty too: a part of a lot taken on another screen meanwhile
            # leaves less on the label than this screen read (27 Nov 2026 audit).
            won = (SparePacket.query.filter_by(id=packet.id, status="AVAILABLE")
                   .filter(SparePacket.qty == packet.qty)
                   .update({"status": "ISSUED", "issued_at": utcnow(), "issued_by": _who(user),
                            "department": _text(department, 60, "Department"),
                            "fifo_override_reason": reason if older is not None else None},
                           synchronize_session=False))
            if not won:
                raise BadRequestError(f"Packet {packet.code} was just issued or changed from another screen - scan it again")
            note = f"Packet {packet.code} ({packet.kind.lower()}, {_batch_ref(packet.batch)})"
            if older is not None:
                note += f" — FIFO skipped: {reason}"
            if remarks:
                note += f" · {remarks}"
            result = stock.issue(
                packet.part_id, float(packet.qty), department, reference=packet.code, remarks=note[:255],
                user=user, issued_to=issued_to, employee_id=employee_id, issued_to_mobile=issued_to_mobile,
                scanned_code=packet.code, scan_source=scan_source, from_packet=True,
            )
            SparePacket.query.filter_by(id=packet.id).update(
                {"issue_ledger_id": result["issue"]["id"], "issued_to": (result["issue"].get("issued_to") or "")[:120]},
                synchronize_session=False)
        db.session.refresh(packet)
        result["packet"] = self.packet_dict(packet)
        return result

    # ---- several labels of one part, one person, one go ---------------------------------------
    # 10 Nov 2026: "agar user 1 baar me same part 4 qty. le jaayega" … "1 baar me scan karke 4
    # nhi jud sakte" … "ek hi part jaise cntr1541 … 4 qty … agar part hi alag alaag h to wo to
    # alag alag hi issue hone chahiye". The labels are scanned into one issue; the person and
    # department are given once; all go out together or none does. Each label is still its own
    # ISSUE line (its code the reference), oldest first.

    def _issue_set(self, codes):
        """The packets of one issue, all of ONE part, all available. A label's
        code names every packet of its part and day (14 Nov 2026), so each scan
        of it takes the next one on the shelf, oldest first; a packet id (the
        list the screen already holds) names that packet."""
        refs = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
        if not refs:
            raise BadRequestError("No labels to issue")
        if len(refs) > MAX_ISSUE_AT_ONCE:
            raise BadRequestError(f"At most {MAX_ISSUE_AT_ONCE} labels in one issue")
        packets, taken = [], set()
        for ref in sorted(refs, key=lambda r: not r.isdigit()):      # the ones the screen holds first
            if ref.isdigit() and int(ref) in taken:
                continue
            p = self.find(ref, exclude=taken)
            if p is None:
                lot = lot_code(ref)
                if any(q.code == lot for q in packets):
                    raise BadRequestError(f"No more packets of {lot} on the shelf — all of them are in this issue",
                                          errors={"code": "NO_MORE"})
                raise NotFoundError(f"No packet {lot or ref}")
            if p.status != "AVAILABLE" and not ref.isdigit() and any(q.code == p.code for q in packets):
                raise BadRequestError(f"No more packets of {p.code} on the shelf — all of them are in this issue",
                                      errors={"code": "NO_MORE"})
            taken.add(p.id)
            packets.append(p)
        first = packets[0]
        for p in packets[1:]:
            if p.part_id != first.part_id:
                raise BadRequestError(
                    f"Label {p.code} is {p.part.part_no}, not {first.part.part_no} — a different part is "
                    "issued separately",
                    errors={"code": "OTHER_PART", "packet": self.packet_dict(p)})
        for p in packets:
            if p.status == "QC_PENDING":
                raise BadRequestError(f"Label {p.code} waits for quality (QC) in ERP — it cannot be issued yet",
                                      errors={"code": "NOT_AVAILABLE", "packet": self.packet_dict(p)})
            if p.status != "AVAILABLE":
                raise BadRequestError(
                    f"Label {p.code} was already issued{(' to ' + p.department) if p.department else ''}"
                    if p.status == "ISSUED" else f"Label {p.code} was cancelled — it cannot be issued",
                    errors={"code": "NOT_AVAILABLE", "packet": self.packet_dict(p)})
        return packets

    def fifo_check_set(self, packets):
        """The oldest available packet of the part, outside this set, that came
        in on an earlier day than the newest one in it — what issuing the set
        would skip; None when nothing older waits."""
        ids = {p.id for p in packets}
        newest = max(p.batch.received_on for p in packets)
        for q in self._fifo_query(packets[0].part_id):
            if q.id not in ids:
                return q if q.batch.received_on < newest else None
        return None

    def issue_check(self, codes):
        """What the issue form shows as labels are scanned in: the labels, the
        total, and whether older stock is skipped. Changes nothing."""
        packets = self._issue_set(codes)
        older = self.fifo_check_set(packets)
        return {
            "part_id": packets[0].part_id, "count": len(packets),
            "qty": _n(sum(p.qty for p in packets)), "uom": packets[0].uom,
            "packets": [self.packet_dict(p) for p in packets],
            "fifo": {"ok": older is None, "oldest": self.packet_dict(older) if older else None},
        }

    def issue_many(self, codes, department, user=None, employee_id=None, issued_to_mobile=None, issued_to=None,
                   remarks=None, override_reason=None, scan_source=None):
        """Issue several labels of one part to one person at once — all or none."""
        packets = self._issue_set(codes)
        reason = _text(override_reason, 255, "FIFO reason")
        older = self.fifo_check_set(packets)
        if older is not None and not reason:
            newest = max(p.batch.received_on for p in packets)
            raise BadRequestError(
                f"Older stock first: packet {older.code} (received {older.batch.received_on:%d-%b-%Y}) "
                f"should go before these (received up to {newest:%d-%b-%Y}). "
                "Issue that one, or give a reason to issue these.",
                errors={"code": "FIFO", "oldest": self.packet_dict(older)})
        packets.sort(key=lambda p: (p.batch.received_on, p.batch_id, p.seq, p.id))
        # ONE issue line for the lot (14 Nov 2026: "ye 1, 1 karke kyu issue hua 2 kyu nhi hua"):
        # the labels scanned together go out as one issue of their total; each
        # packet points at it, and a packet still comes back whole, once.
        from app.services.spare_stock_service import SpareStockService
        total = sum(Decimal(str(p.qty)) for p in packets)
        codes_used = list(dict.fromkeys(p.code for p in packets))
        skipped = older is not None
        with atomic():
            for p in packets:
                won = (SparePacket.query.filter_by(id=p.id, status="AVAILABLE")
                       .update({"status": "ISSUED", "issued_at": utcnow(), "issued_by": _who(user),
                                "department": _text(department, 60, "Department"),
                                "fifo_override_reason": reason if skipped else None},
                               synchronize_session=False))
                if not won:
                    raise BadRequestError(f"Label {p.code} was just issued from another screen")
            note = (f"{len(packets)} label{'s' if len(packets) != 1 else ''} of {', '.join(codes_used)}"
                    f" ({', '.join(sorted({_batch_ref(p.batch) for p in packets}))})")
            if skipped:
                note += f" — FIFO skipped: {reason}"
            if remarks:
                note += f" · {remarks}"
            result = SpareStockService().issue(
                packets[0].part_id, float(total), department, reference=", ".join(codes_used)[:80],
                remarks=note[:255], user=user, issued_to=issued_to, employee_id=employee_id,
                issued_to_mobile=issued_to_mobile, scanned_code=packets[0].code, scan_source=scan_source,
                from_packet=True,
            )
            SparePacket.query.filter(SparePacket.id.in_([p.id for p in packets])).update(
                {"issue_ledger_id": result["issue"]["id"],
                 "issued_to": (result["issue"].get("issued_to") or "")[:120]}, synchronize_session=False)
        for p in packets:
            db.session.refresh(p)
        return {
            "count": len(packets), "qty": _n(total), "uom": packets[0].uom,
            "part_id": packets[0].part_id, "part_no": packets[0].part.part_no,
            "issued_to": result["issue"].get("issued_to"),
            "issues": [result["issue"]], "packets": [self.packet_dict(p) for p in packets],
        }

    # ---- labels -------------------------------------------------------------------------------

    def record_print(self, codes, reprint=False, reason=None, user=None):
        """The labels came out of the printer: one print-audit row per packet
        (Part, the code printed, the location printed, the receipt), and the
        packet's print count. A reprint needs a reason. Never touches stock."""
        refs = [str(c).strip() for c in (codes or []) if str(c or "").strip()]
        if not refs:
            raise BadRequestError("No labels to record")
        if len(refs) > MAX_PER_CALL:
            raise BadRequestError(f"At most {MAX_PER_CALL} labels at a time")
        reason = _text(reason, 255, "Reason")
        if reprint and not reason:
            raise BadRequestError("Say why the label is printed again (torn, lost, faded …)")
        # Each label by its packet's id (a code is shared by the packets of one day).
        packets, seen = [], set()
        for ref in refs:
            p = self._packet(ref, prefer=LABELLED, exclude=seen)
            seen.add(p.id)
            packets.append(p)
        not_available = [p.code for p in packets if p.status not in LABELLED]
        if not_available:
            raise BadRequestError(f"Packet {not_available[0]} is not available — its label is not printed")
        printed = [p.code for p in packets if p.print_count and not reprint]
        if printed:
            raise BadRequestError(f"The label of {printed[0]} is printed already — reprint it, with a reason")
        with atomic():
            now = utcnow()
            for p in packets:
                db.session.add(LabelPrintAudit(
                    part_id=p.part_id, barcode_value=p.code, copies=1, printed_by=_who(user),
                    is_reprint=bool(reprint), reason=reason, source="PACKET",
                    symbology="QR", location_printed=(p.location or "")[:40] or None,
                    reference=p.batch.receipt_no))
                p.print_count = (p.print_count or 0) + 1
                p.last_printed_at = now
        return {"recorded": len(packets)}

    # ---- reading ---------------------------------------------------------------------------------

    def receipts(self, store_code, status=None, q=None, page=1, page_size=PAGE_SIZE):
        """Receipts newest first, each with what is verified, packed, issued
        and still to pack. status: PENDING (not verified), TO_PACK (verified,
        something left to pack), PACKED, or blank for all."""
        self.sync_receipts(store_code)
        self.receipts_from_gate(store_code)
        # Only material that came in (gate entry / GRN): stock already on the
        # shelf is labelled from the Old stock list, and the batch it makes there
        # is no receipt (28 Oct 2026: "receipt me shelf stock kyu dikha rha h").
        query = SpareBatch.query.join(Part, Part.id == SpareBatch.part_id).filter(
            SpareBatch.store_code == store_code, SpareBatch.source != "OPENING")
        text = (q or "").strip()
        if text:
            like = f"%{text}%"
            query = query.filter(or_(Part.part_no.ilike(like), Part.part_name.ilike(like),
                                     SpareBatch.grn_no.ilike(like), SpareBatch.gate_entry_no.ilike(like),
                                     SpareBatch.receipt_no.ilike(like), SpareBatch.supplier_name.ilike(like)))
        if status == "PENDING":
            query = query.filter(SpareBatch.verify_status == "PENDING")
        rows = query.order_by(SpareBatch.received_on.desc(), SpareBatch.id.desc()).all()
        # Another plant's gate entry is no receipt here (5 Nov 2026: Plant 1 =
        # unit 10001; one made before that rule stays in the table, not listed).
        from app.utils.erp_unit import is_plant_doc
        rows = [r for r in rows if r.source != "GATE" or is_plant_doc(r.gate_entry_no)]
        # Gate receipts whose material is already in the part's stock count are
        # not "to verify" (5 Nov 2026: "ye saare pending qc hi dikha rhen h").
        in_count = self._gate_in_count(store_code, rows)
        if status == "PENDING":
            rows = [r for r in rows if r.id not in in_count]
        size = max(1, min(int(page_size or PAGE_SIZE), MAX_PAGE_SIZE))
        page = max(1, int(page or 1))
        if status in ("TO_PACK", "PACKED"):
            # These filter on what is packed, so every receipt is worked out.
            grns = self._erp_grns_after_gate([r for r in rows if r.source == "GATE" and not r.grn_no])
            out = [self.receipt_dict(r, counted_on=in_count.get(r.id), erp_grns=grns) for r in rows]
            if status == "TO_PACK":
                out = [r for r in out if r["verify_status"] != "PENDING" and r["to_pack"] > 0]
            else:
                out = [r for r in out if r["verify_status"] != "PENDING" and r["to_pack"] <= 0]
            total, page_rows = len(out), out[(page - 1) * size: page * size]
        else:
            # All / to verify: only the page shown is worked out (21 Nov 2026
            # audit: each receipt costs ~6 queries, so every receipt per page
            # was thousands of queries over Tailscale).
            total = len(rows)
            shown = rows[(page - 1) * size: page * size]
            grns = self._erp_grns_after_gate([r for r in shown if r.source == "GATE" and not r.grn_no])
            page_rows = [self.receipt_dict(r, counted_on=in_count.get(r.id), erp_grns=grns) for r in shown]
        return {"rows": page_rows, "total": total, "page": page,
                "pages": -(-total // size), "page_size": size}

    @staticmethod
    def _gate_in_count(store_code, rows):
        """{receipt id: count day} - the gate entry receipts (not verified, not
        tied to a GRN) whose material is already in the part's stock count.

        ERP's SRV copy mostly leaves the accepted qty of IN-series GRNs empty
        (since Aug 2026), so such a receipt was never tied to its GRN and kept
        showing "QC pending in ERP" / "To verify" for good (5 Nov 2026, after
        the opening count from ERP's stock). Each GRN line still waiting -
        quality pending, or to be added - claims one gate receipt of its part:
        the latest one on / before the GRN date (at most 30 days), the same
        supplier and quantity first. A receipt no such line claims, dated on /
        before the part's count, came in before that count: it is in it.

        A gate receipt already tied to its GRN (ERP accepted it) and still not
        verified, with no labels, is in the count too when its stock-in was
        written before that count was (5 Nov 2026: the two CN GRNs of 02.11,
        added that day, then inside the 05.11 count)."""
        out = {}
        tied = [r for r in rows if r.source == "GATE" and r.grn_no and r.verify_status == "PENDING" and r.ledger_id]
        if tied:
            stock = {s.part_id: s for s in SpareStock.query.filter(
                SpareStock.part_id.in_(sorted({r.part_id for r in tied}))).all()}
            led = dict(db.session.query(SpareStockLedger.id, SpareStockLedger.created_at)
                       .filter(SpareStockLedger.id.in_(sorted({r.ledger_id for r in tied}))).all())
            labelled = {bid for (bid,) in db.session.query(SparePacket.batch_id)
                        .filter(SparePacket.batch_id.in_([r.id for r in tied])).distinct()}
            for r in tied:
                st, at = stock.get(r.part_id), led.get(r.ledger_id)
                counted_at = st.last_counted_at if st is not None else None
                if r.id in labelled or at is None or counted_at is None:
                    continue
                if at.tzinfo is None:
                    at = at.replace(tzinfo=timezone.utc)
                if counted_at.tzinfo is None:
                    counted_at = counted_at.replace(tzinfo=timezone.utc)
                if at < counted_at:
                    out[r.id] = st.count_as_of or _plant_date(counted_at)
        cand = [r for r in rows if r.source == "GATE" and not r.grn_no and r.verify_status == "PENDING"
                and r.gate_entry_dt is not None]
        if not cand:
            return out
        from app.services.erp_grn_posting_service import ErpGrnPostingService
        grn = ErpGrnPostingService()
        part_ids = sorted({r.part_id for r in cand})
        base = grn._baseline(part_ids)
        waiting = {}
        for line in grn.lines(store_code):
            if (line["part_id"] in base and line["grn_date"]
                    and line["state"] in ("QUALITY_PENDING", "WILL_POST", "OFF")):
                waiting.setdefault(line["part_id"], []).append(line)
        by_part = {}
        for r in cand:
            by_part.setdefault(r.part_id, []).append(r)
        for pid, recs in by_part.items():
            claimed = set()
            for line in sorted(waiting.get(pid, []), key=lambda x: x["grn_date"]):
                day = date.fromisoformat(line["grn_date"])
                fits = [r for r in recs if r.id not in claimed and r.gate_entry_dt <= day
                        and (day - r.gate_entry_dt).days <= 30]
                if not fits:
                    continue
                ven = (line.get("ven_cd") or "").strip().upper()
                qty = float(line.get("receipt_qty") or 0)
                best = max(fits, key=lambda r: (bool(ven) and (r.ven_cd or "").strip().upper() == ven,
                                                float(r.qty or 0) == qty, r.gate_entry_dt, r.id))
                claimed.add(best.id)
            count_day, counted = base.get(pid, (None, False))
            if not (counted and count_day):
                continue
            for r in recs:
                if r.id not in claimed and r.gate_entry_dt <= count_day:
                    out[r.id] = count_day
        return out

    # The labels printed and put on the shelf, as a file (14 Nov 2026: "jo lable
    # print karke lga diye unki excel/pdf download ho jaaye").
    PRINTED_COLUMNS = [
        ("QR Label", "code"), ("Part No", "part_no"), ("Item Description", "item_description"), ("Type", "type"),
        ("Qty", "qty"), ("UOM", "uom"), ("Location", "location"), ("Received", "received"),
        ("Gate Entry No", "gate_entry_no"), ("Status", "status"), ("Times Printed", "printed"),
        ("Last Printed", "last_printed"), ("Issued On", "issued_on"), ("Issued To", "issued_to"),
        ("Department", "department"),
    ]

    # ---- a rack's labels to print (21 Nov 2026: "R-6 k lable bne the lekin print
    # nhi huye ... tick box ka option bhi taaki 2000 lable me se 50 nikal saku") ----

    MAX_RACK_LABELS = 6000

    @staticmethod
    def _labelled_query(store_code, unprinted=True, section_id=None):
        query = (SparePacket.query.join(Part, Part.id == SparePacket.part_id)
                 .filter(Part.store_code == store_code, SparePacket.status.in_(LABELLED),
                         SparePacket.supplier_code.is_(None)))
        if unprinted:
            query = query.filter(func.coalesce(SparePacket.print_count, 0) == 0)
        if section_id:
            query = query.filter(Part.section_id == int(section_id))
        return query

    def rack_label_summary(self, store_code, unprinted=True):
        """Rack by rack: how many labels (by default not printed yet), of how
        many parts, and which sections' parts they are. One line a rack, not a
        section (21 Nov 2026: "rack k according aana chahiye na ki dept. k" -
        R6 holds Maintenance and General Tool Room parts on the same shelves,
        and printing them apart broke the shelf order)."""
        rows = (self._labelled_query(store_code, unprinted)
                .with_entities(Part.section_id, SparePacket.location, SparePacket.part_id).all())
        names = {x.id: x.name for x in Section.query.all()}
        out = {}
        for sec, loc, pid in rows:
            rack = rack_of(loc)
            item = out.setdefault(rack, {"section_id": None, "rack": rack, "labels": 0, "parts": set(),
                                         "sections": set(), "_bins": {}})
            item["labels"] += 1
            item["parts"].add(pid)
            item["sections"].add(names.get(sec) or "No section")
            item["_bins"].setdefault((loc or "").strip().upper(), set()).add(sec)
        items = []
        for v in out.values():
            # The same bin written in two sections is two different shelves
            # (Oct 2026): say so, the rows carry their section.
            clash = sum(1 for secs in v.pop("_bins").values() if len(secs) > 1)
            items.append({**v, "parts": len(v["parts"]), "sections": sorted(v["sections"]),
                          "section": " + ".join(sorted(v["sections"])), "shared_bins": clash})
        items.sort(key=lambda x: _natural(x["rack"]))
        return {"racks": items, "labels": sum(x["labels"] for x in items)}

    def rack_labels(self, store_code, rack, section_id=None, unprinted=True):
        """Every label on one rack (of one section), in rack order - location,
        part, label - for the print dialog's tick boxes."""
        from sqlalchemy.orm import joinedload
        rack = (rack or "").strip().upper()
        if not rack:
            raise BadRequestError("Pick a rack")
        up = func.upper(func.trim(func.coalesce(SparePacket.location, "")))
        query = self._labelled_query(store_code, unprinted, section_id)
        if rack == "NO LOCATION":
            query = query.filter(up == "")
        else:
            query = query.filter(or_(up == rack, up.like(f"{rack}-%"), up.like(f"{rack}/%"), up.like(f"{rack} %")))
        rows = (query.options(joinedload(SparePacket.part), joinedload(SparePacket.batch))
                .limit(self.MAX_RACK_LABELS + 1).all())
        if len(rows) > self.MAX_RACK_LABELS:
            raise BadRequestError(f"More than {self.MAX_RACK_LABELS} labels on rack {rack} - pick its section")
        rows.sort(key=lambda p: (_natural(p.location or ""), p.part.part_no if p.part else "", p.seq or 0, p.id))
        return {"rack": rack, "section_id": int(section_id) if section_id else None,
                "rows": [self.packet_dict(p) for p in rows]}

    def printed_labels(self, store_code, q=None, issued_only=False, date_from=None, date_to=None):
        """Every label of the store printed at least once and not cancelled,
        shelf order (location, part, label), with where each one stands.
        issued_only (15 Nov 2026: "issued only filter bana de"): only the labels
        that went out, printed here or the supplier's, newest issue first,
        optionally issued between date_from and date_to (YYYY-MM-DD)."""
        query = (SparePacket.query.join(SpareBatch, SpareBatch.id == SparePacket.batch_id)
                 .join(Part, Part.id == SparePacket.part_id).filter(Part.store_code == store_code))
        if issued_only:
            query = query.filter(SparePacket.status == "ISSUED")
            if date_from:
                query = query.filter(SparePacket.issued_at >= datetime.combine(
                    _filter_day(date_from, "From date"), datetime.min.time()).astimezone())
            if date_to:
                query = query.filter(SparePacket.issued_at < datetime.combine(
                    date.fromordinal(_filter_day(date_to, "To date").toordinal() + 1), datetime.min.time()).astimezone())
        else:
            query = query.filter(SparePacket.print_count > 0, SparePacket.status != "CANCELLED")
        text = (q or "").strip()
        if text:
            like = f"%{text}%"
            query = query.filter(or_(SparePacket.code.ilike(like), Part.part_no.ilike(like),
                                     Part.part_name.ilike(like), SparePacket.location.ilike(like)))
        word = {"AVAILABLE": "On the shelf", "QC_PENDING": "Waiting for QC", "ISSUED": "Issued"}

        def when(ts):
            return ts.astimezone().strftime("%d.%m.%Y %H:%M") if ts else ""
        rows = []
        for p in query.all():
            kind = "Lot" if (p.kind == "UNIT" and is_bulk(p.part)) else ("Individual" if p.kind == "UNIT" else "Packet")
            rows.append({
                "code": p.code, "part_no": p.part.part_no, "item_description": p.part.part_name, "type": kind,
                "qty": _n(p.qty), "uom": p.uom or p.part.uom or "", "location": p.location or "",
                "received": p.batch.received_on.strftime("%d.%m.%Y") if p.batch.received_on else "",
                "gate_entry_no": p.batch.gate_entry_no or "", "status": word.get(p.status, p.status),
                "printed": p.print_count or 0, "last_printed": when(p.last_printed_at),
                "issued_on": when(p.issued_at) if p.status == "ISSUED" else "",
                "issued_to": (p.issued_to or "") if p.status == "ISSUED" else "",
                "department": (p.department or "") if p.status == "ISSUED" else "",
                "_order": (_natural(p.location or ""), p.part.part_no, p.code, p.seq, p.id),
                "_issued": (p.issued_at.timestamp() if p.issued_at else 0, p.id),
            })
        if issued_only:
            rows.sort(key=lambda r: r["_issued"], reverse=True)
        else:
            rows.sort(key=lambda r: r["_order"])
        for r in rows:
            r.pop("_order")
            r.pop("_issued")
        return rows

    def packets(self, store_code, status=None, q=None, page=1, page_size=PAGE_SIZE, issued=False,
                date_from=None, date_to=None, batch_id=None, unprinted=False):
        """Packets of the store: AVAILABLE in FIFO order, or (issued=True) the
        issue history newest first with department, person and who issued.
        batch_id + unprinted (21 Nov 2026): one receipt's labels not printed
        yet, for "Print new labels" on a receipt of any size."""
        query = (SparePacket.query.join(SpareBatch, SpareBatch.id == SparePacket.batch_id)
                 .join(Part, Part.id == SparePacket.part_id).filter(Part.store_code == store_code))
        if batch_id:
            query = query.filter(SparePacket.batch_id == int(batch_id))
        if unprinted:
            query = query.filter(SparePacket.status.in_(LABELLED),
                                 func.coalesce(SparePacket.print_count, 0) == 0)
        if issued:
            query = query.filter(SparePacket.status == "ISSUED")
            if date_from:
                query = query.filter(SparePacket.issued_at >= datetime.combine(_filter_day(date_from, "From date"),
                                                                              datetime.min.time()).astimezone())
            if date_to:
                query = query.filter(SparePacket.issued_at < datetime.combine(
                    date.fromordinal(_filter_day(date_to, "To date").toordinal() + 1), datetime.min.time()).astimezone())
        elif status:
            query = query.filter(SparePacket.status == status)
        text = (q or "").strip()
        if text:
            like = f"%{text}%"
            query = query.filter(or_(Part.part_no.ilike(like), Part.part_name.ilike(like),
                                     SparePacket.code.ilike(like), SpareBatch.receipt_no.ilike(like),
                                     SparePacket.supplier_code.ilike(like),
                                     SpareBatch.grn_no.ilike(like), SparePacket.department.ilike(like),
                                     SparePacket.issued_to.ilike(like)))
        order = ((SparePacket.issued_at.desc(), SparePacket.id.desc()) if issued else
                 (Part.part_no, SpareBatch.received_on, SpareBatch.id, SparePacket.seq))
        total = query.count()
        size = max(1, min(int(page_size or PAGE_SIZE), MAX_PAGE_SIZE))
        page = max(1, int(page or 1))
        rows = query.order_by(*order).offset((page - 1) * size).limit(size).all()
        return {"rows": [self.packet_dict(p) for p in rows], "total": total, "page": page,
                "pages": -(-total // size), "page_size": size}

    def get(self, code):
        p = self._packet(code)
        out = self.packet_dict(p)
        older = self.fifo_check(p) if p.status == "AVAILABLE" else None
        out["fifo"] = {"ok": older is None, "oldest": self.packet_dict(older) if older else None}
        return out

    def parts(self, store_code, q, limit=20):
        """Parts to make an opening batch of: the store's, with what is loose."""
        text = (q or "").strip()
        if len(text) < 2:
            return []
        like = f"%{text}%"
        rows = (Part.query.filter(Part.store_code == store_code, Part.is_active.is_(True),
                                  or_(Part.part_no.ilike(like), Part.part_name.ilike(like),
                                      Part.specification.ilike(like)))
                .order_by(func.length(Part.part_no), Part.part_no).limit(max(1, min(int(limit), 50))).all())
        return [{**self._part_dict(p), **self.figures(p.id)} for p in rows]

    # ---- shapes --------------------------------------------------------------------------------

    @staticmethod
    def _part_dict(part):
        # Section names read once per request (21 Nov 2026: a rack of 534
        # labels read its section 534 times - sessions hold rows weakly, so each
        # get() went to the database again; 68 s over Tailscale).
        section = SparePacketService._section(part.section_id)
        return {"id": part.id, "part_no": part.part_no, "part_name": part.part_name, "uom": part.uom,
                "location": part.location, "rework_location": part.rework_location,
                "specification": part.specification,
                "packet_qty": _n(SparePacketService.standard_qty(part)),
                "bulk": is_bulk(part),
                "section": section.name if section else None}

    @staticmethod
    def _section(section_id):
        if not section_id:
            return None
        from flask import g, has_app_context
        cache = g.setdefault("_dx_sections", {}) if has_app_context() else {}
        if section_id not in cache:
            cache[section_id] = db.session.get(Section, section_id)
        return cache[section_id]

    def receipt_dict(self, r, counted_on=None, erp_grns=None):
        packed = self._packed_of(r.id)
        counts = dict(db.session.query(SparePacket.status, func.count(SparePacket.id))
                      .filter(SparePacket.batch_id == r.id).group_by(SparePacket.status).all())
        issued_qty = float(db.session.query(func.coalesce(func.sum(SparePacket.qty), 0))
                           .filter(SparePacket.batch_id == r.id, SparePacket.status == "ISSUED").scalar() or 0)
        verified = float(r.verified_qty) if r.verified_qty is not None else None
        accepted = self._accepted(r)
        cap = float(r.qty) if accepted is None else min(float(r.qty), accepted)
        limit = min(verified, cap) if verified is not None and not r.loose_note else 0.0
        return {
            "id": r.id, "receipt_no": r.receipt_no, "source": r.source, "store_code": r.store_code,
            "part": SparePacketService._part_dict(r.part), "received_on": _iso(r.received_on),
            "qty": _n(r.qty), "uom": r.uom or r.part.uom, "grn_no": r.grn_no, "gate_entry_no": r.gate_entry_no,
            "gate_entry_dt": _iso(r.gate_entry_dt), "invoice_no": r.invoice_no, "supplier_name": r.supplier_name,
            "verify_status": r.verify_status, "verified_qty": _n(r.verified_qty), "verified_by": r.verified_by,
            "verified_at": _iso(r.verified_at), "verify_remarks": r.verify_remarks, "loose_note": r.loose_note,
            "packed_qty": _n(packed), "issued_qty": _n(issued_qty),
            "to_pack": _n(round(max(limit - packed, 0), 2)),
            "packets": {"available": counts.get("AVAILABLE", 0), "issued": counts.get("ISSUED", 0),
                        "cancelled": counts.get("CANCELLED", 0), "qc_pending": counts.get("QC_PENDING", 0)},
            # A gate entry receipt: QC_PENDING until ERP accepts its GRN, then
            # ACCEPTED with what was accepted; IN_COUNT when its material is
            # already in the part's stock count (counted_on). None for any other.
            "qc": (None if r.source != "GATE" else "IN_COUNT" if counted_on
                   else "ACCEPTED" if r.grn_no else "QC_PENDING"),
            "counted_on": _iso(counted_on) if counted_on else None,
            "erp_grn": ((erp_grns.get(r.id) if erp_grns is not None else self._erp_grn_after_gate(r))
                        if r.source == "GATE" and not r.grn_no and not counted_on else None),
            "accepted_qty": _n(accepted) if accepted is not None else None,
            "created_by": r.created_by, "created_at": _iso(r.created_at),
        }

    @staticmethod
    def packet_dict(p):
        if p is None:
            return None
        r = p.batch
        return {
            "id": p.id, "code": p.code, "qr": qr_payload(p), "kind": p.kind, "seq": p.seq, "qty": _n(p.qty),
            "uom": p.uom,
            "location": p.location, "status": p.status, "supplier_code": p.supplier_code,
            "part": SparePacketService._part_dict(p.part),
            "receipt": {"id": r.id, "receipt_no": r.receipt_no, "source": r.source, "received_on": _iso(r.received_on),
                        "grn_no": r.grn_no, "gate_entry_no": r.gate_entry_no, "supplier_name": r.supplier_name},
            "created_by": p.created_by, "created_at": _iso(p.created_at),
            "issued_at": _iso(p.issued_at), "issued_by": p.issued_by, "department": p.department,
            "issued_to": p.issued_to, "issue_ledger_id": p.issue_ledger_id,
            "fifo_override_reason": p.fifo_override_reason,
            "cancelled_at": _iso(p.cancelled_at), "cancelled_by": p.cancelled_by, "cancel_reason": p.cancel_reason,
            "print_count": p.print_count or 0, "last_printed_at": _iso(p.last_printed_at),
        }

    # ---- helpers ------------------------------------------------------------------------------

    @staticmethod
    def _receipt(receipt_id):
        r = db.session.get(SpareBatch, receipt_id)
        if r is None:
            raise NotFoundError(f"Receipt {receipt_id} not found")
        return r

    @staticmethod
    def _part(part_id):
        part = db.session.get(Part, int(part_id)) if str(part_id).strip().isdigit() else None
        if part is None or not part.is_active:
            raise NotFoundError(f"Part {part_id} not found")
        return part

    @staticmethod
    def is_rework(packet):
        return bool(packet is not None and (packet.code or "").endswith(REWORK_TAG))

    def shelves(self, part):
        """A part's two shelves (17 Nov 2026): the rework quantity is what its
        rework labels (-RW) on the shelf hold; the new / OK shelf has the rest."""
        on_shelf = (db.session.query(func.coalesce(func.sum(SparePacket.qty), 0))
                    .filter(SparePacket.part_id == part.id, SparePacket.status == "AVAILABLE",
                            SparePacket.code.like(f"%{REWORK_TAG}")).scalar() or 0)
        rework_qty = float(on_shelf)
        stock = float(self.figures(part.id)["on_hand"])
        return {"new_location": part.location, "new_qty": _n(max(stock - rework_qty, 0)),
                "rework_location": part.rework_location, "rework_qty": _n(rework_qty), "uom": part.uom}

    def shelf(self, packet):
        """What a scanned label stands for (17 Nov 2026): the rework shelf -
        its location and the rework quantity (rework labels on the shelf) - or
        the OK shelf - its location and the rest of the stock."""
        part = packet.part
        sh = self.shelves(part)
        if self.is_rework(packet):
            return {"kind": "REWORK", "label": "Rework part",
                    "location": packet.location or part.rework_location, "qty": sh["rework_qty"], "uom": part.uom}
        return {"kind": "OK", "label": "New part", "location": part.location,
                "qty": sh["new_qty"], "uom": part.uom}

    @staticmethod
    def find(ref, prefer=("AVAILABLE", "QC_PENDING", "ISSUED", "CANCELLED"), exclude=()):
        """The packet a reference names, or None. A number is the packet's id
        (the screens' lists); a code - scanned or typed, with or without an old
        "-NN" - names every packet of its part and day, of which the first in
        `prefer`'s status order is taken: the oldest on the shelf (FIFO, seq),
        the latest issued. Packets in `exclude` (ids) are passed over, so a code
        scanned three times gives three packets."""
        text = str(ref if ref is not None else "").strip()
        if text.isdigit():
            p = db.session.get(SparePacket, int(text))
            return p if p is not None and p.id not in exclude else None
        code = normalize_code(text)
        if not code:
            return None
        names = {code, lot_code(code)}
        rows = (SparePacket.query.join(SpareBatch, SpareBatch.id == SparePacket.batch_id)
                .filter(SparePacket.code.in_(names)).all())
        rank = {s: i for i, s in enumerate(prefer)}
        rows = [p for p in rows if p.id not in exclude and p.status in rank]
        if not rows:
            return None

        def order(p):
            issued = -(p.issued_at.timestamp() if p.issued_at else 0) if p.status == "ISSUED" else 0
            return (rank[p.status], issued, p.batch.received_on, p.batch_id, p.seq, p.id)
        return min(rows, key=order)

    @classmethod
    def _packet(cls, code, prefer=("AVAILABLE", "QC_PENDING", "ISSUED", "CANCELLED"), exclude=()):
        p = cls.find(code, prefer, exclude)
        if p is None:
            raise NotFoundError(f"No packet {normalize_code(str(code or '')) or '(blank)'}")
        return p

    @staticmethod
    def _lock_stock(part_id):
        """The part's stock row locked, so packing and issuing the same part
        can't race (SpareStockService._lock)."""
        from app.services.spare_stock_service import SpareStockService
        row = SpareStock.query.filter_by(part_id=part_id).first()
        if row is not None:
            SpareStockService._lock(SpareStock, row.id)
