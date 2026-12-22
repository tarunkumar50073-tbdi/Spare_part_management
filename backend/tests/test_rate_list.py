"""22 Dec 2026: a NEW part with no rate takes its rate from the store's Rate
List; a typed rate wins and an existing part is never changed by it."""
from app.extensions import db
from app.models.part import Part
from app.services import part_service as ps
from app.utils import rate_list
import io

from openpyxl import Workbook

_n = {"n": 0}


def _uniq():
    _n["n"] += 1
    return f"RATELIST-{_n['n']}"


def _xlsx(rows):
    wb = Workbook(); ws = wb.active
    ws.append(["Part No", "Part Name", "UOM"])
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return buf


def _existing(pn):
    db.session.add(Part(part_no=pn, part_name="Exists", uom="NO", part_type="OTHER", store_code="MAINTENANCE"))
    db.session.commit()

FAKE = {}


def _fake(monkeypatch):
    monkeypatch.setattr(ps, "list_rate", lambda pn, rates=None: FAKE.get(str(pn).strip().upper()))


def test_list_file_loads_rates():
    assert rate_list.list_rate("CNMM0026") == 150.0
    assert rate_list.list_rate(" cnmm0026 ") == 150.0
    assert rate_list.list_rate("NOT-A-PART-XYZ") is None


def test_new_part_on_screen_gets_list_rate(monkeypatch):
    _fake(monkeypatch)
    pn = _uniq(); FAKE[pn.upper()] = 630.85
    part = ps.PartService().create({"part_no": pn, "part_name": "New", "uom": "NOS",
                                    "part_type": "OTHER", "store_code": "MAINTENANCE"})
    assert float(part.unit_price) == 630.85


def test_typed_rate_wins(monkeypatch):
    _fake(monkeypatch)
    pn = _uniq(); FAKE[pn.upper()] = 630.85
    part = ps.PartService().create({"part_no": pn, "part_name": "New", "uom": "NOS", "unit_price": 99,
                                    "part_type": "OTHER", "store_code": "MAINTENANCE"})
    assert float(part.unit_price) == 99


def test_import_fills_new_parts_only(monkeypatch):
    _fake(monkeypatch)
    ex, new = _uniq(), _uniq()
    _existing(ex)
    FAKE[ex.upper()] = 10.0
    FAKE[new.upper()] = 20.5
    ps.PartService().bulk_import_excel(_xlsx([(ex, "", "NO"), (new, "Brand New", "NO")]))
    db.session.expire_all()
    assert Part.query.filter_by(part_no=ex).one().unit_price in (None, 0)
    assert float(Part.query.filter_by(part_no=new).one().unit_price) == 20.5


# ---- Rate Upload on Part Master (22 Dec 2026) ----
from app.models.app_setting import AppSetting
from app.services import rate_upload_service as ru
from app.utils.exceptions import BadRequestError


def _rate_file(rows, title_rows=0, heads=("SR NO", " ITEM CODE ", "ITEM DESCRIPTION", "UOM", "RATE", "VALUE")):
    wb = Workbook(); ws = wb.active
    for i in range(title_rows):
        ws.append([f"TITLE {i}"])
    ws.append(list(heads))
    for r in rows:
        ws.append(list(r))
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()


def _part(pn, rate=None, uom="KG"):
    db.session.add(Part(part_no=pn, part_name="P " + pn, uom=uom, part_type="OTHER",
                        store_code="MAINTENANCE", unit_price=rate))
    db.session.commit()


def test_rate_upload_reads_only_part_and_rate():
    a, b, c = _uniq(), _uniq(), _uniq()
    _part(a, 100); _part(b, None); _part(c, 50)
    data = _rate_file([
        (1, a, "x", "NOS", 120.5, 999),        # change
        (2, b.lower(), "x", "NOS", 18394.4722, 1),  # fill, rounded, case-free
        (3, c, "x", "NOS", 50, 1),             # same
        (4, "NOPE-PART-1", "x", "NOS", 10, 1),  # not in app
        (5, a + "X", "x", "NOS", "", 1),       # bad
    ], title_rows=5)
    pv = ru.preview(data)
    assert pv["header_row"] == 6
    assert pv["counts"]["change"] == 1 and pv["counts"]["fill"] == 1 and pv["counts"]["same"] == 1
    assert pv["counts"]["not_in_app"] == 1 and pv["counts"]["bad"] == 1
    db.session.expire_all()
    assert float(Part.query.filter_by(part_no=a).one().unit_price) == 100   # preview wrote nothing

    res = ru.apply(data, filename="Rate List.xlsx")
    assert res["changed"] == 1 and res["filled"] == 1
    db.session.expire_all()
    pa = Part.query.filter_by(part_no=a).one()
    assert float(pa.unit_price) == 120.5 and pa.uom == "KG"     # UOM untouched
    assert float(Part.query.filter_by(part_no=b).one().unit_price) == 18394.47
    # The file joined the Rate List: a part made later takes its rate.
    assert rate_list.list_rate("NOPE-PART-1") == 10.0
    part = ps.PartService().create({"part_no": "NOPE-PART-1", "part_name": "Later", "uom": "NOS",
                                    "part_type": "OTHER", "store_code": "MAINTENANCE"})
    assert float(part.unit_price) == 10.0
    AppSetting.query.filter_by(key=rate_list.SETTING_KEY).delete(); db.session.commit()


def test_rate_upload_needs_both_columns():
    try:
        ru.preview(_rate_file([("A", 1)], heads=("Part No", "Qty")))
        assert False, "should refuse"
    except BadRequestError:
        pass
