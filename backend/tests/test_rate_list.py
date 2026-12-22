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
    monkeypatch.setattr(ps, "list_rate", lambda pn: FAKE.get(str(pn).strip().upper()))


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
