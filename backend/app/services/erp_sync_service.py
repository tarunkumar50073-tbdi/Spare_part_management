"""ERP -> app mirror sync (READ-ONLY on the ERP side).

Reads the plant ERP Postgres (schema termsdb) through ERPDBClient and refreshes
the local ERP-report mirror tables via their existing replace_* methods. Only
the local SQLite mirrors are written; ERP is never modified.

termsdb tables read (the store, 27 Oct 2026: "erp api me jo bhi data milta h
wo upto date chahiye turant upload hona chahiye" — every 2 minutes on the
server, ERP_SYNC_POLL_SECONDS=120, and "Read ERP now" on ERP Control):
    termsdb.gate_entry            -> GateEntry          (vehicle-in / material arrival; feeds window-time)
    termsdb.srv_report            -> ReceivingRegister  (GRN receiving history)
    termsdb.current_stock         -> ERPStock           (ERP's stock: clos_stock summed over its locations,
                                                         per part — the ERP side of ERP vs Physical)
    termsdb.challan_register      -> ErpRgpLine         (RGPs, JobWorkService)
Each table is read on its own: one failing never stops the others, and how
each went — rows, ERP's own newest date, any error — is saved in app_settings
(erp_sync_status), so every machine sees the server's last run. Only one read
runs at a time across machines (a PostgreSQL advisory lock), so the server's
poller and a button press elsewhere can never write the same mirror together.
termsdb.line_rejection_report is not read: its mirror was removed on 17 Nov
2026 with every rejection view of the app. The other four reports (RGP,
Pending GRN, Current Stock, Stock Valuation, Gate Exit) await their own ERP
source tables — when those appear, add a mapper here the same way.

Gate entries and GRN lines keep their history (27 Nov 2026): each run reads
the last ERP_SYNC_SINCE_DAYS and swaps only that date window, so older rows
stay; ERP_HISTORY_YEARS of history is loaded once, one year per run, after the
refresh (a failing year never stops new GRNs; skipped after 5 tries). Re-running
is idempotent and never double-counts. ERP stock and RGP lines stay snapshots. Poller mirrors the ERP
ledger inbox one: per-process, guarded, daemon thread, errors surfaced not fatal.
"""
import logging
import os
import socket
import threading
import time
from contextlib import contextmanager
from datetime import date, timedelta

from flask import current_app
from sqlalchemy import text

from app.models.base import utcnow
from app.services.erp_db_client import ERPDBClient, ERPDBNotConfigured
from app.services.gate_service import GateService
from app.services.receiving_register_service import ReceivingRegisterService

logger = logging.getLogger("dxstore.erp_sync")

STORE_CODE = "CHILD_PART"
SYNC_STATUS_KEY = "erp_sync_status"
# Which process saved a run: the saved status is shown by OTHER processes only.
THIS_PROCESS = f"{socket.gethostname()}:{os.getpid()}"
# pg_try_advisory_lock key of the ERP read (any number no other code uses).
SYNC_LOCK_KEY = 72620271
# ERP's own newest record per table: what "up to date" means for each.
ERP_LATEST_SQL = {
    "gate_entry": 'SELECT max(gate_entry_dt)::text FROM "{s}".gate_entry',
    "receiving_register": 'SELECT max(grn_date)::text FROM "{s}".srv_report',
    "erp_stock": 'SELECT max(created_at)::text FROM "{s}".current_stock',
    "rgp_lines": 'SELECT max(updated_at)::text FROM "{s}".challan_register',
}


@contextmanager
def _one_read_at_a_time():
    """True when this run may read ERP: no other machine / thread is reading now."""
    from app.extensions import db
    if db.engine.dialect.name != "postgresql":
        yield True
        return
    conn = db.engine.connect()
    try:
        got = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": SYNC_LOCK_KEY}).scalar())
        try:
            yield got
        finally:
            if got:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SYNC_LOCK_KEY})
                conn.commit()
    finally:
        conn.close()


def _num(value):
    """ERP qty columns are `character varying`. Cast to float; blank, 'None' and
    anything non-numeric become None rather than raising — a bad cell must not
    fail a 15k-row sync."""
    if value is None:
        return None
    s = str(value).strip().replace(",", "")
    if s == "" or s.lower() == "none":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _fit(model, row):
    """One ERP row cut to the mirror's column sizes: a 200-letter vendor name
    in an old year must not fail the whole read (PostgreSQL refuses too-long
    text)."""
    out = {}
    for k, v in row.items():
        if k == "store_code":
            continue
        if isinstance(v, str):
            col = model.__table__.columns.get(k)
            size = getattr(getattr(col, "type", None), "length", None)
            if size and len(v) > size:
                v = v[:size]
        out[k] = v
    return out


class ERPSyncService:
    # Per-process status, like ERPLedgerInboxService — survives across requests
    # and the poller thread.
    _last_sync_at = None
    _last_result = None
    _last_error = None
    _poller_started = False
    _lock = threading.Lock()

    def __init__(self):
        self.erp = ERPDBClient()
        self.gate = GateService()
        self.receiving = ReceivingRegisterService()

    def configured(self):
        return self.erp.configured()

    def _since_date(self):
        days = current_app.config.get("ERP_SYNC_SINCE_DAYS", 0)
        return (date.today() - timedelta(days=days)) if days and days > 0 else None

    # ---- history kept (27 Nov 2026: "last 5 saal ka data dekhna ho to") ----
    # Gate entries and GRN lines are history, not a snapshot: a read replaces
    # only its own date window (the last ERP_SYNC_SINCE_DAYS), so what is older
    # stays. ERP_HISTORY_YEARS of it is loaded once, a year at a time, and
    # resumes where it stopped if a read fails half-way.
    HISTORY_KEY = "erp_history:{}"

    @staticmethod
    def _replace_window(model, date_col, rows, start, end=None):
        """Swap this store's mirror rows dated in [start, end) for `rows`.
        start None = the whole mirror. Open-ended (end None) also takes the
        undated rows, as the old full swap did. An empty read never empties a
        window that had rows (ERP rebuilding / half-read): kept as it was."""
        from app.extensions import db
        from sqlalchemy import or_
        col = getattr(model, date_col)
        q = model.query.filter(model.store_code == STORE_CODE)
        if start is not None:
            q = q.filter(col >= start, col < end) if end is not None else q.filter(or_(col >= start, col.is_(None)))
        if not rows:
            had = q.count()
            if had:
                logger.warning("ERP read of %s gave no rows for %s..%s - the %s rows there are kept",
                               model.__tablename__, start, end, had)
            return 0
        q.delete(synchronize_session=False)
        db.session.add_all([model(store_code=STORE_CODE, **_fit(model, r)) for r in rows])
        db.session.commit()
        return len(rows)

    HISTORY_MAX_TRIES = 5

    def _history(self, table, load):
        """Load ERP_HISTORY_YEARS of `table` once, oldest year first, up to the
        refresh window - ONE year per call, so a 2-minute run never holds the
        ERP read (GRN posting, ERP stock, RGP) for the whole 5 years.
        `load(start, end)` reads and stores one window. A year that keeps
        failing (HISTORY_MAX_TRIES runs) is skipped and named in the saved
        state, so it can never block the years after it. Returns the rows
        loaded this call (0 once the history is in)."""
        from app.models.app_setting import AppSetting
        years = int(current_app.config.get("ERP_HISTORY_YEARS", 0) or 0)
        since = self._since_date()
        if years <= 0 or since is None:
            return 0
        want = since - timedelta(days=365 * years)
        key = self.HISTORY_KEY.format(table)
        st = AppSetting.get_value(key, {}) or {}
        have = date.fromisoformat(st["from"]) if st.get("from") else None
        if st.get("done") and have is not None and have <= want:
            return 0
        if not st.get("done") and have is not None and have <= want and st.get("until"):
            base, cur = have, date.fromisoformat(st["until"])        # resume a load that stopped
        else:
            base, cur = want, want
            st = {}
        skipped = list(st.get("skipped") or [])
        if cur >= since:
            AppSetting.set_value(key, {"from": base.isoformat(), "until": since.isoformat(), "done": True,
                                       "skipped": skipped}, "SYSTEM")
            return 0
        end = min(cur + timedelta(days=365), since)
        try:
            loaded = load(cur, end)
        except Exception as exc:
            from app.extensions import db
            db.session.rollback()
            tries = int(st.get("tries") or 0) + 1
            if tries < self.HISTORY_MAX_TRIES:
                AppSetting.set_value(key, {"from": base.isoformat(), "until": cur.isoformat(), "tries": tries,
                                           "skipped": skipped, "error": str(exc)[:300]}, "SYSTEM")
                raise
            logger.error("ERP %s history %s..%s failed %s times - skipped: %s", table, cur, end, tries, exc)
            skipped.append(f"{cur.isoformat()}..{end.isoformat()}")
            loaded = 0
        done = end >= since
        AppSetting.set_value(key, {"from": base.isoformat(), "until": end.isoformat(), "done": done,
                                   "skipped": skipped}, "SYSTEM")
        logger.info("ERP %s history %s..%s loaded (%s rows)%s", table, cur, end, loaded, " - all in" if done else "")
        return loaded

    RECHECK_KEY = "erp_recheck:{}"

    def _recheck_last_year(self, table, load):
        """Once a day, read again the year just before the refresh window: a GRN
        line older than ERP_SYNC_SINCE_DAYS still changes in ERP (quality
        accepts / rejects it late, a date is corrected) and would otherwise stay
        as it was when it left the window (27 Nov 2026 audit)."""
        from app.models.app_setting import AppSetting
        since = self._since_date()
        st = AppSetting.get_value(self.HISTORY_KEY.format(table), {}) or {}
        if since is None or not st.get("done"):
            return 0
        key = self.RECHECK_KEY.format(table)
        today = date.today().isoformat()
        if AppSetting.get_value(key) == today:
            return 0
        n = load(since - timedelta(days=365), since)
        AppSetting.set_value(key, today, "SYSTEM")
        return n

    def _history_safe(self, table, load):
        """The history load (and the daily re-read of last year) never stops the
        refresh: run after it, a failure only logged and tried again next run."""
        try:
            return self._history(table, load) + self._recheck_last_year(table, load)
        except Exception as exc:
            from app.extensions import db
            db.session.rollback()
            logger.warning("ERP %s history load failed this run (tried again next run): %s", table, exc)
            return 0

    # ---- per-table mappers (ERP column -> mirror column) ----
    GATE_COLS = ["gate_entry_no", "gate_entry_dt", "gate_entry_time", "ven_cd", "ven_name",
                 "challan_dt", "po_no", "item_cd", "reference_code", "item_desc", "qty"]

    def _gate_rows(self, start, end=None):
        raw = self.erp.fetch_rows("gate_entry", self.GATE_COLS, since_col="gate_entry_dt",
                                  since_date=start, until_date=end)
        return [{
            "gate_entry_no": r.get("gate_entry_no"),
            "gate_entry_dt": r.get("gate_entry_dt"),
            "gate_entry_time": r.get("gate_entry_time"),
            "ven_cd": r.get("ven_cd"), "ven_name": r.get("ven_name"),
            "bill_no": None, "bill_date": r.get("challan_dt"),
            "po_no": r.get("po_no"),
            "item_code": r.get("item_cd"),
            "reference_code": r.get("reference_code"),
            "item_desc": r.get("item_desc"),
            "qty": _num(r.get("qty")),
            "hsn": None,
        } for r in raw]

    def sync_gate_entry(self):
        from app.models.gate_entry import GateEntry
        since = self._since_date()
        n = self._replace_window(GateEntry, "gate_entry_dt", self._gate_rows(since), since)
        self._history_safe("gate_entry", lambda a, b: self._replace_window(
            GateEntry, "gate_entry_dt", self._gate_rows(a, b), a, b))
        return n

    GRN_COLS = ["grn_no", "grn_date", "vendor_cd", "vendor_name", "invoice_no",
                "item_cd", "item_desc", "challan_qty", "receipt_qty", "accept_qty", "reject_qty"]

    def _grn_rows(self, start, end=None):
        raw = self.erp.fetch_rows("srv_report", self.GRN_COLS, since_col="grn_date",
                                  since_date=start, until_date=end)
        return [{
            "grn_no": r.get("grn_no"), "grn_date": r.get("grn_date"),
            "ven_cd": r.get("vendor_cd"), "ven_name": r.get("vendor_name"),
            "gate_entry_no": None, "gate_entry_dt": None,
            "challan_no": r.get("invoice_no"), "challan_dt": None,
            "po_no": None,
            "item_cd": r.get("item_cd"), "item_desc": r.get("item_desc"),
            "challan_qty": _num(r.get("challan_qty")), "receipt_qty": _num(r.get("receipt_qty")),
            "accept_qty": _num(r.get("accept_qty")), "reject_qty": _num(r.get("reject_qty")),
        } for r in raw]

    def sync_receiving_register(self):
        from app.models.receiving_register import ReceivingRegister
        since = self._since_date()
        n = self._replace_window(ReceivingRegister, "grn_date", self._grn_rows(since), since)
        self._history_safe("receiving_register", lambda a, b: self._replace_window(
            ReceivingRegister, "grn_date", self._grn_rows(a, b), a, b))
        return n

    def sync_current_stock(self):
        """ERP's stock per part: clos_stock (accepted, not under inspection)
        summed over ERP's locations of this plant's unit (ERP_UNIT_CD, 10001), for every active app part ERP lists, with
        under_insp beside it (what ERP still holds under quality inspection,
        5 Nov 2026). A part ERP no longer lists loses its figure (reads
        "Awaiting ERP") rather than a guessed 0. Physical stock (spare_stock)
        is never touched."""
        from app.extensions import db
        from app.models.erp_stock import ERPStock
        from app.models.part import Part
        from app.utils.erp_unit import is_plant_unit
        from app.services.erp_grn_posting_service import ErpGrnPostingService
        totals, insp = {}, {}
        cols = ["item_cd", "clos_stock", "under_insp", "unit_cd"]
        try:
            # created_at: when ERP rebuilt the table (a time of day; 12 Nov 2026).
            raw = self.erp.fetch_rows("current_stock", cols + ["created_at"])
        except Exception:  # noqa: BLE001 — a renamed column must not stop the stock read
            logger.warning("ERP current_stock read without created_at", exc_info=True)
            raw = self.erp.fetch_rows("current_stock", cols)
        if not raw:
            logger.warning("ERP current_stock read gave no rows - last figures kept")
            return 0
        # When ERP's under-inspection figure was made: a GRN newer than it is
        # in none of it (ErpGrnPostingService.record_snapshot).
        ErpGrnPostingService.record_snapshot(raw)
        for r in raw:
            # This plant's unit only (5 Nov 2026: Plant 1 = unit 10001).
            if not is_plant_unit(r.get("unit_cd")):
                continue
            code, qty = (r.get("item_cd") or "").strip().upper(), _num(r.get("clos_stock"))
            if code and qty is not None:
                totals[code] = round(totals.get(code, 0.0) + qty, 2)
                # A blank under_insp is "not given", not 0 (21 Nov 2026 audit):
                # read as 0 it let a GRN still in QC count as cleared and be
                # added to stock. None unless some row of the part has a figure.
                u = _num(r.get("under_insp"))
                if u is not None:
                    insp[code] = round((insp.get(code) or 0.0) + u, 2)
                else:
                    insp.setdefault(code, None)
        parts = {(p.part_no or "").strip().upper(): p.id for p in Part.query.filter(Part.is_active.is_(True))}
        now = utcnow()
        have = {e.part_id: e for e in ERPStock.query.all()}
        present = []
        for code, qty in totals.items():
            pid = parts.get(code)
            if pid is None:
                continue
            present.append(pid)
            row = have.pop(pid, None)
            under = insp.get(code)
            if row is None:
                db.session.add(ERPStock(part_id=pid, qty_on_hand=qty, under_insp=under, synced_at=now))
            else:
                if float(row.qty_on_hand or 0) != qty:
                    row.qty_on_hand = qty
                if (None if row.under_insp is None else float(row.under_insp)) != under:
                    row.under_insp = under
        for start in range(0, len(present), 500):
            (ERPStock.query.filter(ERPStock.part_id.in_(present[start:start + 500]))
             .update({"synced_at": now}, synchronize_session=False))
        # An empty read (ERP rebuilding current_stock around 02:00) is not
        # "ERP lists nothing": keep the last figures until a real read comes.
        if not totals:
            logger.warning("ERP current_stock read gave no rows for this plant - last figures kept")
            db.session.rollback()
            return 0
        # A read taken while ERP is still filling the table (25 Nov 2026 audit)
        # lists far fewer parts than last time: the missing ones are kept, not
        # turned into "Awaiting ERP", when more vanish than were read.
        if len(have) > max(50, len(present)):
            logger.warning("ERP current_stock read %s parts, %s more missing - kept as they were (ERP still filling?)",
                           len(present), len(have))
        else:
            for row in have.values():
                db.session.delete(row)
        db.session.commit()
        return len(present)

    def _erp_latest(self):
        """{table: ERP's own newest record} — read only, best effort."""
        out = {}
        try:
            conn = self.erp._connect()
            try:
                cur = conn.cursor()
                schema = current_app.config.get("ERP_DB_SCHEMA", "termsdb")
                for name, sql in ERP_LATEST_SQL.items():
                    try:
                        cur.execute(sql.format(s=schema))
                        out[name] = cur.fetchone()[0]
                    except Exception:  # noqa: BLE001 — one table renamed must not hide the rest
                        out[name] = None
            finally:
                conn.close()
        except Exception:  # noqa: BLE001
            pass
        return out

    def _step(self, tables, name, fn):
        """Run one table's read; its outcome goes in `tables`, never raised."""
        from app.extensions import db
        started = time.monotonic()
        try:
            n = fn()
            tables[name] = {"ok": True, "rows": n, "error": None, "seconds": round(time.monotonic() - started, 1)}
            return n
        except Exception as exc:  # noqa: BLE001 — logged and shown, the next table still runs
            db.session.rollback()
            logger.exception("ERP read of %s failed", name)
            tables[name] = {"ok": False, "rows": None, "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                            "seconds": round(time.monotonic() - started, 1)}
            return None

    def sync_all(self):
        """Refresh every mirror that has an ERP source. One run at a time — in
        this process and across machines (_one_read_at_a_time); a run that
        finds another going returns {"skipped": ...} at once. Raises
        ERPDBNotConfigured when credentials are unset. Returns rows per table."""
        if not self.configured():
            raise ERPDBNotConfigured("ERP DB not configured")
        if not self._lock.acquire(blocking=False):
            return {"skipped": "An ERP read is already running"}
        try:
            with _one_read_at_a_time() as mine:
                if not mine:
                    return {"skipped": "An ERP read is already running on another machine"}
                return self._sync_all()
        finally:
            self._lock.release()

    def _sync_all(self):
        from app.models.app_setting import AppSetting
        tables = {}
        result = {
            "gate_entry": self._step(tables, "gate_entry", self.sync_gate_entry),
            "receiving_register": self._step(tables, "receiving_register", self.sync_receiving_register),
            "erp_stock": self._step(tables, "erp_stock", self.sync_current_stock),
        }
        errors = [f"{k}: {v['error']}" for k, v in tables.items() if not v["ok"]]
        ERPSyncService._last_sync_at = utcnow().isoformat()
        ERPSyncService._last_result = result
        ERPSyncService._last_error = "; ".join(errors) or None
        # Spare receiving is read from ERP: a GRN line whose quality ERP has
        # accepted becomes store stock, once (ErpGrnPostingService). A failure
        # here is logged and never fails the mirror sync itself.
        try:
            from app.services.erp_grn_posting_service import ErpGrnPostingService
            from app.utils.event_bus import publish
            posted = ErpGrnPostingService().post("MAINTENANCE").get("posted", [])
            result["spare_grn_posted"] = len(posted)
            if posted:
                publish("stock", {"store_code": "MAINTENANCE", "action": "erp_grn"})
        except Exception:  # noqa: BLE001
            logger.exception("Posting ERP GRNs to spare stock failed")
        # ERP's RGP lines, for linking job work returns (27 Oct 2026). Its own
        # failure is kept and shown by JobWorkService; never fails this sync.
        def rgp():
            from app.services.job_work_service import JobWorkService
            st = JobWorkService().sync()
            if not st.get("ok"):
                raise RuntimeError(st.get("last_error") or "ERP RGP read failed")
            return st.get("lines")
        result["rgp_lines"] = self._step(tables, "rgp_lines", rgp)
        latest = self._erp_latest()
        for name, t in tables.items():
            t["erp_latest"] = latest.get(name)
        try:
            AppSetting.set_value(SYNC_STATUS_KEY, {
                "at": ERPSyncService._last_sync_at, "ok": all(t["ok"] for t in tables.values()),
                "process": THIS_PROCESS,
                "tables": tables, "error": ERPSyncService._last_error,
                "poll_seconds": current_app.config.get("ERP_SYNC_POLL_SECONDS", 0)}, "SYSTEM")
        except Exception:  # noqa: BLE001
            logger.exception("Saving the ERP sync status failed")
        return result

    def status(self):
        """This process's last run, or — when it has none (the poller runs on
        the server) — the last run saved by any machine."""
        from app.models.app_setting import AppSetting
        saved = AppSetting.get_value(SYNC_STATUS_KEY, {}) or {}
        mine = ERPSyncService._last_sync_at
        use_saved = (bool(saved.get("at")) and saved.get("process") != THIS_PROCESS
                     and (not mine or saved["at"] > mine))
        return {
            "configured": self.configured(),
            "poll_seconds": (saved.get("poll_seconds") if use_saved and saved.get("poll_seconds") is not None
                             else current_app.config.get("ERP_SYNC_POLL_SECONDS", 0)),
            "since_days": current_app.config.get("ERP_SYNC_SINCE_DAYS", 0),
            "last_sync_at": saved.get("at") if use_saved else mine,
            "last_result": ({k: v.get("rows") for k, v in (saved.get("tables") or {}).items()} if use_saved
                            else ERPSyncService._last_result),
            "last_error": saved.get("error") if use_saved else ERPSyncService._last_error,
            # Each table's last outcome, whoever read it last.
            "tables": saved.get("tables") or {},
            "saved_by_other_machine": use_saved,
        }

    def start_poller(self, app):
        """Start the background sync loop once. No-op if the interval is 0, the
        ERP DB is not configured, or a poller is already running in this process.
        `app.config` is read directly (no app context here in create_app); the
        loop opens its own app_context per run."""
        interval = app.config.get("ERP_SYNC_POLL_SECONDS", 0)
        configured = bool(app.config.get("ERP_DB_HOST") and app.config.get("ERP_DB_USER")
                          and app.config.get("ERP_DB_PASSWORD"))
        if not interval or interval <= 0 or not configured or ERPSyncService._poller_started:
            return
        ERPSyncService._poller_started = True

        def loop():
            # Sync-first, not sleep-first: refresh ERP data ~immediately on start
            # so it is fresh the moment the app comes up (and after every restart),
            # then repeat on the interval. Sleep-first meant a backend that
            # restarted within the interval never completed a first sync — which
            # is exactly why the mirror could sit days behind ERP.
            time.sleep(3)  # let the app finish starting before the first pull
            while True:
                # The interval is read every round, so a change from the ERP
                # Settings page applies without restarting the app; 0 pauses.
                every = int(app.config.get("ERP_SYNC_POLL_SECONDS", interval) or 0)
                if every > 0:
                    try:
                        with app.app_context():
                            self.sync_all()
                    except Exception as exc:  # noqa: BLE001 — never let the poller thread die
                        ERPSyncService._last_error = f"{type(exc).__name__}: {exc}"
                        logger.exception("ERP sync failed")
                # Waits on an event, not a plain sleep: Restart on the ERP
                # Settings page wakes it, so a new interval applies at once
                # (2 Dec 2026 audit: a 1-day interval kept its old sleep).
                ERPSyncService._wake.wait(every if every > 0 else 60)
                ERPSyncService._wake.clear()

        threading.Thread(target=loop, name="erp-sync-poller", daemon=True).start()

    _wake = threading.Event()

    @staticmethod
    def wake_poller():
        """End the poller's current wait so it reads the interval again now."""
        ERPSyncService._wake.set()
