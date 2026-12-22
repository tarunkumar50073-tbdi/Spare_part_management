"""Rate Upload on Part Master (22 Dec 2026, "excel upload ka bna de, usme se
part number, rate jo chahiye sirf vo use kar liyo").

Any Excel works: the reader finds the Part No column (Part No / Item Code)
and the Rate column (Rate / Unit Price / Price) in the first rows of any
sheet - so the store's own Rate List with its title rows goes in as it is.
Only those two columns are read; nothing else on a part is touched.

Preview first (old rate -> new rate per part), then Apply. Apply also adds
the file's rows to the Rate List, so a part made later takes its rate from it.
"""
import io
import json
from datetime import datetime, timezone

from openpyxl import load_workbook

from app.extensions import db
from app.models.app_setting import AppSetting
from app.models.part import Part
from app.services.audit_log_service import AuditLogService
from app.services.live_stock_service import LiveStockService
from app.utils.db_tx import atomic
from app.utils.excel_io import normalize_header
from app.utils.exceptions import BadRequestError
from app.utils import rate_list

PART_HEADS = {"partno", "partnumber", "itemcode", "itemcd", "partcode", "itemno"}
RATE_HEADS = {"rate", "unitprice", "price", "unitrate", "rateperunit"}
HEAD_SCAN_ROWS = 25
MAX_ROWS = 20000


def _num(v):
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def read_file(data):
    """{PART_NO_UPPER: (part_no as typed, rate)} plus the problems found."""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise BadRequestError("This is not an Excel (.xlsx) file")
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            p_col = r_col = None
            head_row = 0
            for i, row in enumerate(rows, start=1):
                heads = [normalize_header(c) for c in (row or ())]
                p = next((j for j, h in enumerate(heads) if h in PART_HEADS), None)
                r = next((j for j, h in enumerate(heads) if h in RATE_HEADS), None)
                if p is not None and r is not None:
                    p_col, r_col, head_row = p, r, i
                    break
                if i >= HEAD_SCAN_ROWS:
                    break
            if p_col is None:
                continue
            rates, bad, clash = {}, [], []
            for n, row in enumerate(rows, start=head_row + 1):
                if n - head_row > MAX_ROWS:
                    raise BadRequestError(f"More than {MAX_ROWS:,} rows - split the file")
                row = row or ()
                pn = str(row[p_col]).strip() if p_col < len(row) and row[p_col] is not None else ""
                if not pn:
                    continue
                raw = row[r_col] if r_col < len(row) else None
                rate = _num(raw)
                if rate is None or rate <= 0:
                    bad.append({"row": n, "part_no": pn, "rate": raw if raw not in (None, "") else "blank"})
                    continue
                rate = round(rate, 2)
                key = pn.upper()
                if key in rates and rates[key][1] != rate:
                    clash.append({"row": n, "part_no": pn, "first": rates[key][1], "this": rate})
                rates[key] = (pn, rate)
            return {"sheet": ws.title, "header_row": head_row, "rates": rates, "bad": bad, "clash": clash}
    finally:
        wb.close()
    raise BadRequestError("No sheet has both a Part No (or Item Code) column and a Rate column")


def _allowed(user):
    if user is None or user.is_admin:
        return None
    return {a.store_code for a in user.store_access}


def _plan(data, user):
    f = read_file(data)
    stores = _allowed(user)
    parts = {p.part_no.strip().upper(): p for p in Part.query.all()}
    change, fill, same, missing = [], [], [], []
    for key, (pn, rate) in sorted(f["rates"].items()):
        part = parts.get(key)
        if part is None or (stores is not None and part.store_code not in stores):
            missing.append({"part_no": pn, "rate": rate})
            continue
        old = float(part.unit_price) if part.unit_price is not None else 0.0
        row = {"part_no": part.part_no, "part_name": part.part_name, "old": old, "new": rate}
        if old <= 0:
            fill.append(row)
        elif abs(old - rate) < 0.005:
            same.append(row)
        else:
            change.append(row)
    change.sort(key=lambda r: -abs(r["new"] - r["old"]))
    return f, parts, {"change": change, "fill": fill, "same": same, "missing": missing}


def preview(data, user=None):
    f, _, plan = _plan(data, user)
    return {
        "sheet": f["sheet"], "header_row": f["header_row"],
        "counts": {"change": len(plan["change"]), "fill": len(plan["fill"]), "same": len(plan["same"]),
                   "not_in_app": len(plan["missing"]), "bad": len(f["bad"]), "clash": len(f["clash"]),
                   "rows": len(f["rates"])},
        "change": plan["change"], "fill": plan["fill"], "not_in_app": plan["missing"][:500],
        "bad": f["bad"][:500], "clash": f["clash"][:200],
    }


def apply(data, user=None, filename=None):
    f, parts, plan = _plan(data, user)
    who = user.username if user else "system"
    todo = plan["change"] + plan["fill"]
    with atomic():
        for r in todo:
            parts[r["part_no"].strip().upper()].unit_price = r["new"]
        # The file's rows join the Rate List: newest upload wins per Part No.
        saved = rate_list.uploaded()
        saved.update({k: rate for k, (_, rate) in f["rates"].items()})
        row = AppSetting.query.filter_by(key=rate_list.SETTING_KEY).first()
        if row is None:
            row = AppSetting(key=rate_list.SETTING_KEY)
            db.session.add(row)
        row.value = json.dumps({"rates": saved, "last_file": filename,
                                "last_at": datetime.now(timezone.utc).isoformat(), "last_by": who})
        row.updated_by = who
        AuditLogService().log(
            action="PART_RATES_UPLOADED", entity_type="PART", entity_id=0,
            user="STORE" if user else "SYSTEM",   # the column takes STORE / SYSTEM
            quantity=len(todo),
            remarks=(f"Rate Upload by {who}: {len(plan['change'])} changed, {len(plan['fill'])} filled"
                     f" from {filename or 'file'}")[:255])
    LiveStockService.invalidate_rows_cache()
    return {"changed": len(plan["change"]), "filled": len(plan["fill"]), "same": len(plan["same"]),
            "not_in_app": len(plan["missing"]), "bad": len(f["bad"]), "rate_list_size": len(rate_list.all_rates())}
