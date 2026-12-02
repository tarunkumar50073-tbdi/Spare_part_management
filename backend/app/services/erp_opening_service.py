"""Opening stock straight from ERP's live stock (2 Dec 2026: "erp k live stock
se app chle hme manual stock file na upload karni pade opening stock k liye" -
"tareeka 1 bana de, baaki ka 0 kar de").

The server reads ERP's current stock every few minutes into erp_stock (its
accepted closing stock per part, this plant's unit; what is under quality
inspection kept apart). This sets the app's In Stock of every active part of
the store to that figure in one go - no Excel:

* a part ERP lists -> ERP's closing stock;
* a part ERP does not list -> 0 (ERP leaves out every item with no accepted
  stock - the store's call: "baaki ka 0 kar de");
* each change is an OPENING row on the part's ledger ("Opening from ERP live
  stock"), counted as of the day of ERP's figure, so ERP GRN posting adds
  only GRNs newer than it (as the 5 Nov opening upload did);
* GRN lines ERP still holds under inspection are noted against this count, so
  they are added when quality accepts them (note_held, as the upload does);
* labels follow the stock (2 Dec 2026: "jo stock erp me wo hi update. lable
  bhi stock k acording"): where the QR-labelled packets on the shelf are more
  than ERP's figure, the oldest are cancelled first (FIFO - they are the ones
  issued) until the labels left fit in ERP's stock.

Preview first (nothing written), then apply. Nothing is sent to ERP.
"""
from datetime import timedelta

from sqlalchemy import func

from app.extensions import db
from app.models.base import utcnow
from app.models.erp_stock import ERPStock
from app.models.part import Part
from app.models.spare_packet import SpareBatch, SparePacket
from app.models.spare_stock import SpareStock
from app.utils.exceptions import BadRequestError

# ERP's figure must be this fresh to be loaded as opening stock.
MAX_AGE = timedelta(hours=6)


def _aware(t):
    from datetime import timezone
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t


def _labels_to_cancel(part_id, qty):
    """The part's AVAILABLE packets to cancel so the labels left fit in `qty`:
    the oldest first (FIFO order - received day, receipt, label no.), as the
    oldest are the ones that went out."""
    packets = (SparePacket.query.join(SpareBatch, SpareBatch.id == SparePacket.batch_id)
               .filter(SparePacket.part_id == part_id, SparePacket.status == "AVAILABLE")
               .order_by(SpareBatch.received_on, SpareBatch.id, SparePacket.seq, SparePacket.id).all())
    total = sum(float(x.qty) for x in packets)
    out = []
    for x in packets:
        if total <= qty + 1e-9:
            break
        out.append(x)
        total -= float(x.qty)
    return out


def _num(v):
    return round(float(v), 2) if v is not None else None


class ErpOpeningService:
    def _read(self, store_code):
        if not store_code:
            raise BadRequestError("store_code is required")
        parts = (Part.query.filter(Part.store_code == store_code, Part.is_active.is_(True))
                 .order_by(Part.part_no).all())
        ids = [p.id for p in parts]
        erp, stock = {}, {}
        for start in range(0, len(ids), 900):
            chunk = ids[start:start + 900]
            erp.update({e.part_id: e for e in ERPStock.query.filter(ERPStock.part_id.in_(chunk))})
            stock.update({s.part_id: s for s in SpareStock.query.filter(SpareStock.part_id.in_(chunk))})
        # The last read of ERP for THIS store's parts; a row older than it was
        # left from an earlier read (a partial read while ERP was rebuilding
        # keeps the missing parts as they were) - its figure is not current.
        stamps = [e.synced_at for e in erp.values() if e.synced_at is not None]
        read_at = max(stamps, key=_aware) if stamps else None
        old = (sum(1 for t in stamps if _aware(t) < _aware(read_at) - timedelta(minutes=2))
               if read_at is not None else 0)
        self._old_rows = old
        return parts, erp, stock, read_at

    @staticmethod
    def _fresh(read_at):
        if read_at is None:
            return False, None
        if read_at.tzinfo is None:
            from datetime import timezone
            read_at = read_at.replace(tzinfo=timezone.utc)
        age = utcnow() - read_at
        return age <= MAX_AGE, round(age.total_seconds() / 60)

    def preview(self, store_code):
        """What apply would do, without writing anything."""
        from app.services.erp_grn_posting_service import ErpGrnPostingService
        from app.services.spare_packet_service import SparePacketService
        parts, erp, stock, read_at = self._read(store_code)
        fresh, age_min = self._fresh(read_at)
        rows, unchanged = [], 0
        before_value = after_value = 0.0
        in_erp = under = 0
        for p in parts:
            e = erp.get(p.id)
            s = stock.get(p.id)
            app_qty = _num(s.qty_on_hand) if s is not None and s.qty_on_hand is not None else None
            erp_qty = _num(e.qty_on_hand) if e is not None else 0.0
            if e is not None:
                in_erp += 1
                if e.under_insp:
                    under += 1
            rate = float(p.unit_price) if p.unit_price is not None else None
            if rate is not None:
                before_value += (app_qty or 0) * rate
                after_value += erp_qty * rate
            if app_qty is not None and app_qty == erp_qty:
                unchanged += 1
                continue
            packed = SparePacketService.packed_available(p.id) if erp_qty < (app_qty or 0) else 0
            cut = _labels_to_cancel(p.id, erp_qty) if packed and erp_qty < packed - 1e-9 else []
            rows.append({
                "part_id": p.id, "part_no": p.part_no, "item_description": p.part_name, "uom": p.uom,
                "app_qty": app_qty, "erp_qty": erp_qty, "in_erp": e is not None,
                "change": round(erp_qty - (app_qty or 0), 2),
                "value_change": (round((erp_qty - (app_qty or 0)) * rate, 2) if rate is not None else None),
                "under_insp": _num(e.under_insp) if e is not None and e.under_insp else None,
                "labelled": packed or None,
                "labels_cancel": len(cut) or None,
                "labels_cancel_qty": round(sum(float(x.qty) for x in cut), 2) or None,
            })
        rows.sort(key=lambda r: (not r["labels_cancel"], -abs(r["value_change"] or 0), -abs(r["change"]), r["part_no"] or ""))
        snap = ErpGrnPostingService.snapshot_day()
        old = self._old_rows
        return {
            "old_rows": old, "erp_fresh_all": fresh and not old,
            "store_code": store_code, "erp_read_at": read_at.isoformat() if read_at else None,
            "erp_age_minutes": age_min, "erp_fresh": fresh, "max_age_hours": int(MAX_AGE.total_seconds() // 3600),
            "count_as_of": snap.isoformat() if snap else None,
            "parts": len(parts), "in_erp": in_erp, "not_in_erp": len(parts) - in_erp,
            "will_change": len(rows), "unchanged": unchanged,
            "label_parts": sum(1 for r in rows if r["labels_cancel"]),
            "labels_cancel": sum(r["labels_cancel"] or 0 for r in rows),
            "to_zero": sum(1 for r in rows if not r["in_erp"]),
            "under_inspection_parts": under,
            "value_before": round(before_value, 2), "value_after": round(after_value, 2),
            "rows": rows,
        }

    def apply(self, store_code, user=None):
        """Set every active part's In Stock to ERP's live figure (0 when ERP
        does not list it). Returns what was done."""
        from app.services.erp_grn_posting_service import ErpGrnPostingService
        from app.services.spare_stock_service import SpareStockService
        parts, erp, stock, read_at = self._read(store_code)
        fresh, age_min = self._fresh(read_at)
        if self._old_rows:
            raise BadRequestError(
                f"ERP's last stock read was partial ({self._old_rows} part(s) carry an older figure) - "
                "try again after the next ERP read")
        if not fresh:
            raise BadRequestError(
                "ERP's stock has not been read in the last "
                f"{int(MAX_AGE.total_seconds() // 3600)} hours"
                + (f" (last read {age_min} minutes ago)" if age_min is not None else " (never read)")
                + " - check the ERP connection, then try again")
        snap = ErpGrnPostingService.snapshot_day()
        if snap is None:
            raise BadRequestError("The day of ERP's stock figure is not known yet - try again after the next ERP read")
        svc = SpareStockService()
        tag = f"ERP-LIVE-{read_at:%Y%m%d%H%M}"
        note = f"Opening from ERP live stock (ERP figure of {snap:%d.%m.%Y})"
        updated, same, counted, labels = 0, 0, set(), []
        for p in parts:
            e = erp.get(p.id)
            qty = _num(e.qty_on_hand) if e is not None else 0.0
            s = stock.get(p.id)
            app_qty = _num(s.qty_on_hand) if s is not None and s.qty_on_hand is not None else None
            # Labels first, so the stock may go down to ERP's figure.
            if app_qty is not None and qty < app_qty:
                cut = _labels_to_cancel(p.id, qty)
                if cut:
                    ids = [x.id for x in cut]
                    SparePacket.query.filter(SparePacket.id.in_(ids), SparePacket.status == "AVAILABLE").update(
                        {"status": "CANCELLED", "cancelled_at": utcnow(), "cancelled_by": (user or "STORE")[:60],
                         "cancel_reason": f"Opening from ERP live stock: ERP stock {qty:g} - oldest labels "
                                          f"taken as issued ({tag})"[:255]},
                        synchronize_session=False)
                    labels.append({"part_id": p.id, "part_no": p.part_no, "cancelled": len(ids),
                                   "qty": round(sum(float(x.qty) for x in cut), 2)})
            _, delta = svc._write(p.id, qty, "OPENING", reference=tag, remarks=note, user=user,
                                  counted=True, count_as_of=snap)
            counted.add(p.id)
            if delta:
                updated += 1
            else:
                same += 1
        db.session.flush()
        # What ERP holds under inspection now is in no count: noted, so it is
        # added when quality accepts it.
        grn = ErpGrnPostingService()
        qc_noted = grn.note_held(grn.lines(store_code), part_ids=counted, user=user)
        db.session.commit()
        try:
            from app.services.audit_log_service import AuditLogService
            AuditLogService().log(
                action="ERP_OPENING", entity_type="store", entity_id=None, user=user or "STORE",
                remarks=(f"{store_code}: opening from ERP live stock ({snap:%d.%m.%Y}) - {updated} changed, "
                         f"{same} same, {sum(x['cancelled'] for x in labels)} labels cancelled")[:255])
            db.session.commit()
        except Exception:                           # noqa: BLE001
            db.session.rollback()
        return {"store_code": store_code, "reference": tag, "count_as_of": snap.isoformat(),
                "updated": updated, "unchanged": same, "labels": labels,
                "labels_cancelled": sum(x["cancelled"] for x in labels), "qc_waiting_noted": qc_noted,
                "erp_read_at": read_at.isoformat()}
