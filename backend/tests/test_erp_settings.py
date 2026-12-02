"""ERP Settings on the Settings page (30 Nov 2026)."""
import os

import pytest

from app.extensions import db
from app.models.user import User


def _admin(client):
    u = User(username=f"erpset{os.urandom(3).hex()}", role="ADMIN", is_active=True)
    u.set_password("pw")
    db.session.add(u)
    db.session.commit()
    with client.session_transaction() as s:
        s["user_id"] = u.id
    return u


@pytest.fixture
def env_file(app, tmp_path):
    path = tmp_path / ".env"
    path.write_text("SECRET_KEY=keep-me\nERP_DB_HOST=192.168.30.10\nERP_DB_PASSWORD=old\n# note\n", encoding="utf-8")
    saved = {k: app.config.get(k) for k in ("ERP_ENV_PATH", "ERP_DB_HOST", "ERP_DB_PASSWORD", "ERP_DB_PORT")}
    app.config["ERP_ENV_PATH"] = str(path)
    app.config["ERP_DB_PASSWORD"] = "old"
    yield path
    app.config.update(saved)


def test_settings_save_rewrites_only_erp_lines_and_keeps_a_backup(app, env_file):
    client = app.test_client()
    _admin(client)
    r = client.get("/api/v1/erp/settings")
    assert r.status_code == 200
    fields = {f["key"]: f for f in r.get_json()["data"]["fields"]}
    assert fields["ERP_DB_PASSWORD"] == {"key": "ERP_DB_PASSWORD", "label": "Password", "kind": "secret", "set": True}
    assert "old" not in r.get_data(as_text=True)                    # never sent back
    r = client.put("/api/v1/erp/settings", json={"restart": False,
                   "values": {"ERP_DB_HOST": "192.168.29.15", "ERP_DB_PORT": "5433", "ERP_DB_PASSWORD": ""}})
    assert r.status_code == 200, r.get_json()
    assert r.get_json()["data"]["saved"]["changed"] == ["ERP_DB_HOST", "ERP_DB_PORT"]
    text = env_file.read_text(encoding="utf-8")
    assert "ERP_DB_HOST='192.168.29.15'" in text and "ERP_DB_PORT=5433" in text
    assert "SECRET_KEY=keep-me" in text and "# note" in text and "ERP_DB_PASSWORD=old" in text
    assert any(p.name.startswith(".env.bak-") for p in env_file.parent.iterdir())
    assert app.config["ERP_DB_HOST"] == "192.168.29.15" and app.config["ERP_DB_PORT"] == 5433


def test_bad_values_and_non_admins_are_refused(app, env_file):
    client = app.test_client()
    _admin(client)
    for bad in ({"ERP_DB_HOST": "10.0.0.1; rm"}, {"ERP_DB_PORT": "99999"}, {"SECRET_KEY": "x"},
                {"ERP_DB_PASSWORD": "a\nB=c"}):
        assert client.put("/api/v1/erp/settings", json={"restart": False, "values": bad}).status_code == 400
    assert "ERP_DB_HOST=192.168.30.10" in env_file.read_text(encoding="utf-8")
    other = app.test_client()
    u = User(username=f"plain{os.urandom(3).hex()}", role="STORE_USER", is_active=True)
    u.set_password("pw")
    db.session.add(u)
    db.session.commit()
    with other.session_transaction() as s:
        s["user_id"] = u.id
    assert other.get("/api/v1/erp/settings").status_code == 403
    key = app.test_client()
    assert key.put("/api/v1/erp/settings", json={"values": {}}, headers={"X-API-Key": app.config["API_KEY"]}).status_code == 403


def test_restart_reports_an_unreachable_erp_without_failing(app, env_file, monkeypatch):
    from app.services import erp_db_client
    monkeypatch.setattr(erp_db_client.ERPDBClient, "ping", lambda self: (_ for _ in ()).throw(OSError("No route to host")))
    client = app.test_client()
    _admin(client)
    r = client.post("/api/v1/erp/settings/restart")
    assert r.status_code == 200
    assert r.get_json()["data"]["ok"] is False and "No route to host" in r.get_json()["data"]["error"]


def test_a_password_with_special_characters_reads_back_the_same(app, env_file):
    """2 Dec 2026 audit: # $ quotes and spaces must survive the next start."""
    from dotenv import dotenv_values
    from app.services.erp_settings_service import ERPSettingsService
    from app.utils.exceptions import BadRequestError
    import pytest as _pt
    with app.test_request_context():
        for pw in ["ab #12", "p$Xq", 'a"b', " pw "]:
            ERPSettingsService().save({"ERP_DB_PASSWORD": pw}, "tester")
            assert dotenv_values(str(env_file))["ERP_DB_PASSWORD"] == pw     # as config.py reads it
            assert app.config["ERP_DB_PASSWORD"] == pw
        for bad in ["it's", "p${X}q"]:
            with _pt.raises(BadRequestError):
                ERPSettingsService().save({"ERP_DB_PASSWORD": bad}, "tester")
        assert dotenv_values(str(env_file))["ERP_DB_PASSWORD"] == " pw "     # unchanged
    baks = [p for p in env_file.parent.iterdir() if p.name.startswith(".env.bak-")]
    assert len(baks) <= 10
