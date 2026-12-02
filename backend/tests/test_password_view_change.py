"""Change my own password; the admin's 👁 (30 Nov 2026)."""
import os

from app.extensions import db
from app.models.user import User


def _user(role="STORE_USER", pw="Start#2026"):
    u = User(username=f"pw{os.urandom(3).hex()}", role=role, is_active=True)
    u.set_password(pw)
    db.session.add(u)
    db.session.commit()
    return u


def _as(app, u):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = u.id
    return c


def test_secretbox_round_trip_and_wrong_key():
    from app.utils.secretbox import open_box, seal
    box = seal("Abc@123", "k1")
    assert box.startswith("enc1:") and "Abc@123" not in box
    assert open_box(box, "k1") == "Abc@123"
    assert open_box(box, "other-key") is None
    assert open_box("plain", "k1") is None


def test_no_plain_text_kept_and_admin_sees_it(app):
    u = _user(pw="Start#2026")
    assert u.password_plain.startswith("enc1:") and "Start#2026" not in u.password_plain
    admin = _as(app, _user(role="ADMIN"))
    r = admin.get(f"/api/v1/admin/users/{u.id}/password")
    assert r.status_code == 200 and r.get_json()["data"]["password"] == "Start#2026"
    # Not shown in the user list, not to a non-admin, not to the machine key.
    assert "Start#2026" not in admin.get("/api/v1/admin/users").get_data(as_text=True)
    assert _as(app, _user()).get(f"/api/v1/admin/users/{u.id}/password").status_code == 403
    key = app.test_client()
    assert key.get(f"/api/v1/admin/users/{u.id}/password", headers={"X-API-Key": app.config["API_KEY"]}).status_code == 403
    # A user from before (no copy) says why.
    u.password_plain = None
    db.session.commit()
    assert admin.get(f"/api/v1/admin/users/{u.id}/password").get_json()["data"]["password"] is None


def test_change_my_password_needs_the_current_one(app):
    u = _user(pw="Start#2026")
    me = _as(app, u)
    assert me.get("/api/v1/stores").status_code == 200
    other = _as(app, u)                       # another sign-in of the same user
    assert other.get("/api/v1/stores").status_code == 200
    r = me.post("/api/v1/auth/change-password", json={"old_password": "wrong", "new_password": "New#20261"})
    assert r.status_code == 400
    r = me.post("/api/v1/auth/change-password", json={"old_password": "Start#2026", "new_password": "New#20261"})
    assert r.status_code == 200, r.get_json()
    db.session.refresh(u)
    assert u.check_password("New#20261") and not u.check_password("Start#2026")
    assert me.get("/api/v1/stores").status_code == 200        # this sign-in stays
    assert other.get("/api/v1/stores").status_code == 401     # the other one ends
    assert app.test_client().post("/api/v1/auth/change-password", json={}).status_code == 401


def test_change_password_stops_after_five_tries(app):
    """2 Dec 2026 audit: no endless guessing of the current password."""
    u = _user(pw="Start#2026")
    me = _as(app, u)
    for _ in range(5):
        assert me.post("/api/v1/auth/change-password",
                       json={"old_password": "wrong", "new_password": "New#20261"}).status_code == 400
    r = me.post("/api/v1/auth/change-password", json={"old_password": "Start#2026", "new_password": "New#20261"})
    assert r.status_code == 429
    db.session.refresh(u)
    assert u.check_password("Start#2026")
