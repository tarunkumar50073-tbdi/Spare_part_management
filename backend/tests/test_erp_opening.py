"""Opening stock from ERP's live stock, no Excel (2 Dec 2026: "tareeka 1 bana
de, baaki ka 0 kar de"): every active part of the store is set to ERP's
closing stock, 0 when ERP does not list it; labels on the shelf above ERP's
figure keep a part as it is; an old ERP read is refused."""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models.base import utcnow
from app.models.erp_stock import ERPStock
from app.models.part import Part
from app.models.spare_stock import SpareStock, SpareStockLedger
from app.services.erp_opening_service import ErpOpeningService
from app.services.spare_stock_service import SpareStockService
from app.utils.exceptions import BadRequestError

STORE = "ERPOPEN_T"
_n = {"n": 0}


def _part(qty=None):
    _n["n"] += 1
    p = Part(part_no=f"EO-{_n['n']}", part_name=f"ERP OPENING PART {_n['n']}", uom="NOS",
             part_type="OTHER", store_code=STORE, unit_price=10)
    db.session.add(p)
    db.session.commit()
    if qty is not None:
        SpareStockService().set_quantity(p.id, qty, txn_type="OPENING")
    return p


def _erp(p, qty, under=0, age=timedelta(minutes=5)):
    db.session.add(ERPStock(part_id=p.id, qty_on_hand=qty, under_insp=under, synced_at=utcnow() - age))
    db.session.commit()


@pytest.fixture(autouse=True)
def _clean():
    from app.models.store import Store
    st = Store.query.filter_by(code=STORE).first()
    if st is None:
        st = Store(code=STORE, name="ERP Opening Test Store")
        db.session.add(st)
    st.is_active = True
    db.session.commit()
    yield
    # Never left active: other tests count the active stores.
    Store.query.filter_by(code=STORE).update({"is_active": False})
    db.session.commit()
    ids = [p.id for p in Part.query.filter_by(store_code=STORE)]
    if ids:
        ERPStock.query.filter(ERPStock.part_id.in_(ids)).delete(synchronize_session=False)
        Part.query.filter(Part.id.in_(ids)).update({"is_active": False}, synchronize_session=False)
        db.session.commit()


def _qty(p):
    db.session.expire_all()
    s = SpareStock.query.filter_by(part_id=p.id).first()
    return float(s.qty_on_hand) if s else None


def test_preview_then_apply_sets_erp_figures_and_zero_for_unlisted(app):
    a, b, c, d = _part(5), _part(7), _part(3), _part()
    _erp(a, 12)                 # ERP more
    _erp(b, 7)                  # same
    # c: ERP does not list it -> 0; d: never counted, ERP lists it
    _erp(d, 4, under=2)
    with app.test_request_context():
        pv = ErpOpeningService().preview(STORE)
        assert pv["erp_fresh"] and pv["parts"] == 4 and pv["in_erp"] == 3 and pv["not_in_erp"] == 1
        assert pv["unchanged"] == 1 and pv["will_change"] == 3 and pv["to_zero"] == 1
        rows = {r["part_no"]: r for r in pv["rows"]}
        assert rows[a.part_no]["change"] == 7 and rows[c.part_no]["erp_qty"] == 0
        assert rows[d.part_no]["app_qty"] is None and rows[d.part_no]["under_insp"] == 2
        assert _qty(a) == 5                                     # preview wrote nothing
        out = ErpOpeningService().apply(STORE, user="tester")
    assert out["updated"] == 3 and out["unchanged"] == 1 and out["blocked"] == []
    assert (_qty(a), _qty(b), _qty(c), _qty(d)) == (12, 7, 0, 4)
    row = (SpareStockLedger.query.filter_by(part_id=a.id, txn_type="OPENING")
           .order_by(SpareStockLedger.id.desc()).first())
    assert row.reference == out["reference"] and "ERP live stock" in row.remarks
    s = SpareStock.query.filter_by(part_id=b.id).one()
    assert s.count_as_of is not None and s.count_as_of.isoformat() == out["count_as_of"]   # baseline moved too


def test_labels_on_the_shelf_keep_a_part_and_an_old_read_is_refused(app):
    import datetime
    from app.models.spare_packet import SpareBatch, SparePacket
    p = _part(10)
    _erp(p, 2)
    b = SpareBatch(receipt_no=f"RCP-EO{p.id}", store_code=STORE, part_id=p.id, source="OPENING",
                   received_on=datetime.date.today(), qty=5)
    db.session.add(b)
    db.session.flush()
    db.session.add(SparePacket(code=f"EOK{p.id}", kind="PACKET", batch_id=b.id, part_id=p.id, seq=1, qty=5,
                               status="AVAILABLE"))
    db.session.commit()
    with app.test_request_context():
        pv = ErpOpeningService().preview(STORE)
        row = next(r for r in pv["rows"] if r["part_no"] == p.part_no)
        assert row["blocked"] and row["labelled"] == 5
        out = ErpOpeningService().apply(STORE, user="tester")
    assert [x["part_no"] for x in out["blocked"]] == [p.part_no] and _qty(p) == 10
    SparePacket.query.filter_by(batch_id=b.id).delete()
    db.session.commit()
    q = _part(1)
    ERPStock.query.filter(ERPStock.part_id.in_([x.id for x in Part.query.filter_by(store_code=STORE)])).delete(
        synchronize_session=False)
    db.session.commit()
    _erp(q, 9, age=timedelta(hours=7))
    with app.test_request_context():
        with pytest.raises(BadRequestError):
            ErpOpeningService().apply(STORE, user="tester")
    assert _qty(q) == 1


def test_a_partial_erp_read_is_refused(app):
    a, b = _part(1), _part(2)
    _erp(a, 5)
    _erp(b, 6, age=timedelta(minutes=30))        # left from an earlier read
    with app.test_request_context():
        assert ErpOpeningService().preview(STORE)["old_rows"] == 1
        with pytest.raises(BadRequestError):
            ErpOpeningService().apply(STORE, user="tester")
    assert (_qty(a), _qty(b)) == (1, 2)


def test_routes_need_the_stock_right_and_a_confirm(app):
    from app.models.user import User
    u = User(username=f"eo{_n['n']}", role="ADMIN", is_active=True)
    u.set_password("Start#2026")
    db.session.add(u)
    db.session.commit()
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = u.id
    p = _part(2)
    _erp(p, 6)
    assert c.get(f"/api/v1/spare-stock/erp-opening/preview?store_code={STORE}").status_code == 200
    assert c.post(f"/api/v1/spare-stock/erp-opening/apply?store_code={STORE}", json={}).status_code == 400
    r = c.post(f"/api/v1/spare-stock/erp-opening/apply?store_code={STORE}", json={"confirm": "ERP"})
    assert r.status_code == 201, r.get_json()
    assert _qty(p) == 6
    key = app.test_client()
    assert key.get(f"/api/v1/spare-stock/erp-opening/preview?store_code={STORE}",
                   headers={"X-API-Key": app.config["API_KEY"]}).status_code in (401, 403)
