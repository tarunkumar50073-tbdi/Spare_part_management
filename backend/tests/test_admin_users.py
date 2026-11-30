"""Admin user management: create with a password kept only as a hash, per-module
View/Edit rights, and the guards (unique username, min password, self-delete)."""
import pytest

from app.extensions import db
from app.models.user import User
from app.services.admin_service import AdminService
from app.utils.exceptions import BadRequestError


def test_create_user_stores_only_the_hash_and_permissions():
    svc = AdminService()
    out = svc.create_user({
        "username": "operator1", "password": "pass12345", "full_name": "Op One",
        "role": "STORE_USER",
        "permissions": {"store_stock": {"view": True, "edit": True},
                        "reports": {"view": True, "edit": False}},
        "stores": ["MAINTENANCE"],
    })
    assert out["username"] == "operator1"
    assert "password" not in out                                # never readable (4 Nov 2026)
    # An old {view, edit} map is taken as every write the screen has (Store
    # Stock: create + update, it has no delete) — CRUD since 24 Oct 2026.
    assert out["permissions"]["store_stock"] == {"view": True, "create": True, "update": True, "delete": False}
    assert out["stores"] == ["MAINTENANCE"]

    user = User.query.filter_by(username="operator1").first()
    assert user.check_password("pass12345")                     # hash still authenticates
    assert user.can("store_stock", "edit")
    assert user.can("reports", "view")
    assert not user.can("reports", "edit")                    # view-only
    assert not user.can("part_master", "view")                # not granted at all


def test_reset_password_keeps_no_readable_copy():
    svc = AdminService()
    u = svc.create_user({"username": "op2", "password": "old123456", "role": "STORE_USER"})
    svc.reset_password(u["id"], "new12345")
    user = User.query.get(u["id"])
    assert user.check_password("new12345")
    # Never plain text: only a sealed copy for the admin's 👁 (30 Nov 2026).
    assert user.password_plain.startswith("enc1:") and "new12345" not in user.password_plain


def test_duplicate_username_and_short_password_rejected():
    svc = AdminService()
    svc.create_user({"username": "dupe", "password": "abcd1234", "role": "STORE_USER"})
    with pytest.raises(BadRequestError):
        svc.create_user({"username": "DUPE", "password": "abcd1234"})   # case-insensitive clash
    with pytest.raises(BadRequestError):
        svc.create_user({"username": "shortpw", "password": "abcdefg"})  # 7 < 8 chars (24 Oct 2026)


def test_admin_role_has_every_permission():
    svc = AdminService()
    a = svc.create_user({"username": "adminx", "password": "abcd1234", "role": "ADMIN"})
    user = User.query.get(a["id"])
    assert user.can("part_master", "edit")
    assert user.can("admin", "edit")
    # Every action each screen has: Reports is read-only.
    assert user.get_permissions()["reports"] == {"view": True, "create": False, "update": False, "delete": False}
    assert user.get_permissions()["part_master"] == {"view": True, "create": True, "update": True, "delete": True}


def test_cannot_delete_own_account():
    svc = AdminService()
    a = svc.create_user({"username": "selfadmin", "password": "abcd1234", "role": "ADMIN"})
    with pytest.raises(BadRequestError):
        svc.delete_user(a["id"], acting_user_id=a["id"])


def test_demote_only_stores_and_perms_are_cleared_for_admin():
    svc = AdminService()
    u = svc.create_user({"username": "mixed", "password": "abcd1234", "role": "STORE_USER",
                         "permissions": {"reports": {"view": True, "edit": True}},
                         "stores": ["MAINTENANCE"]})
    promoted = svc.update_user(u["id"], {"role": "ADMIN"})
    assert promoted["stores"] == []              # admin access is implicit
    assert promoted["permissions"] == {}


def test_readable_copies_left_from_before_are_wiped_at_start():
    """4 Nov 2026: "password saaf text me h isko sahi kar de" — any readable
    copy kept before is wiped (start-up step), the login still works."""
    from app import _clear_plain_passwords
    svc = AdminService()
    u = svc.create_user({"username": "oldcopy", "password": "keep12345", "role": "STORE_USER"})
    user = User.query.get(u["id"])
    user.password_plain = "keep12345"                          # as the old code stored it
    db.session.commit()
    _clear_plain_passwords()
    user = User.query.get(u["id"])
    assert user.password_plain is None and user.check_password("keep12345")
