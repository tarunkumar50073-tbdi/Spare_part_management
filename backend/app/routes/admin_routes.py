"""Admin API (/api/v1/admin) — user management + per-module rights.

ADMIN-only for people (admin_required); there is no machine caller here. The
returned user records include the readable password on purpose (admin visibility
was an explicit choice) — this endpoint is the only place it leaves the server.
"""
from flask import Blueprint, request

from app.schemas.settings_schema import (
    LabelConfigSchema, LabelPrinterSchema, SmtpConfigSchema, SmtpTestSchema,
)
from app.services.admin_service import AdminService
from app.services.backup_service import BackupService
from app.services.settings_service import SettingsService
from app.services.store_service import StoreService
from app.utils.authz import admin_required, current_user, signed_in_required
from app.utils.exceptions import BadRequestError
from app.utils.response import success_response
from app.utils.validators import validate_payload

bp = Blueprint("admin", __name__, url_prefix="/api/v1/admin")
service = AdminService()
settings = SettingsService()
stores = StoreService()


def _username():
    u = current_user()
    return u.username if u else None


def _is_active(payload):
    val = (payload or {}).get("is_active")
    if not isinstance(val, bool):
        raise BadRequestError("is_active (true/false) is required")
    return val


@bp.route("/modules", methods=["GET"])
@admin_required
def modules():
    return success_response(service.modules())


@bp.route("/users", methods=["GET"])
@admin_required
def list_users():
    return success_response(service.list_users())


@bp.route("/users", methods=["POST"])
@admin_required
def create_user():
    return success_response(service.create_user(request.get_json(force=True) or {}), "User created")


@bp.route("/users/<int:user_id>", methods=["PUT"])
@admin_required
def update_user(user_id):
    return success_response(service.update_user(user_id, request.get_json(force=True) or {}), "User updated")


@bp.route("/users/<int:user_id>/reset-password", methods=["POST"])
@admin_required
def reset_password(user_id):
    data = request.get_json(force=True) or {}
    return success_response(service.reset_password(user_id, data.get("password")), "Password reset")


@bp.route("/users/<int:user_id>/password", methods=["GET"])
@admin_required
@signed_in_required
def view_password(user_id):
    """The user's password for the admin's 👁 (30 Nov 2026), from its sealed
    copy; every look is written to the audit log. A password set before 30 Nov
    2026 (or on a machine with another SECRET_KEY) has no copy to open."""
    return success_response(service.view_password(user_id))


@bp.route("/users/<int:user_id>", methods=["DELETE"])
@admin_required
def delete_user(user_id):
    acting = current_user()
    return success_response(service.delete_user(user_id, acting.id if acting else None), "User deleted")


# ---- Settings: system status (read-only), label template + printer, store/section visibility ----

@bp.route("/system-status", methods=["GET"])
@admin_required
def system_status():
    return success_response(settings.system_status())


# "Back up now" (System status) — one database backup on the spot, besides the
# automatic daily one (store's request of 16 Oct 2026). A person signed in as an
# administrator, not the machine key: it writes a file on the server. A failed
# backup is a 200 with ok false and the reason, like the SMTP test mail.
@bp.route("/backup-now", methods=["POST"])
@admin_required
@signed_in_required
def backup_now():
    result = BackupService().run(trigger="MANUAL", user=_username())
    if result.get("ok"):
        return success_response(result, f"Backup saved: {result['file']}")
    return success_response(result, f"Backup not made: {result.get('error') or 'unknown error'}")


# The DX label helper (tools/label-helper) as one zip, to set up direct label
# printing on a PC with a label printer (5 Nov 2026: "ek file iske admin
# section me dal de m usko install kru"). Windows files get Windows line ends,
# whatever the server's checkout has.
@bp.route("/label-helper.zip", methods=["GET"])
@admin_required
def label_helper_zip():
    import io
    import zipfile
    from pathlib import Path
    from flask import send_file
    from app.utils.exceptions import NotFoundError
    folder = Path(__file__).resolve().parents[3] / "tools" / "label-helper"
    files = sorted(f for f in folder.iterdir() if f.is_file()) if folder.is_dir() else []
    if not files:
        raise NotFoundError("The label helper files are not on this server (tools/label-helper)")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            data = f.read_bytes()
            if f.suffix.lower() in (".bat", ".cmd", ".vbs", ".ps1", ".md"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            z.writestr(f"DX Label Helper/{f.name}", data)
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True, download_name="DX Label Helper.zip")


@bp.route("/label-config", methods=["GET"])
@admin_required
def get_label_config():
    return success_response(settings.label_config())


@bp.route("/label-config", methods=["PUT"])
@admin_required
def set_label_config():
    data = validate_payload(LabelConfigSchema(), request.get_json(force=True) or {})
    return success_response(settings.set_label_config(data, _username()), "Label settings saved")


@bp.route("/label-printer", methods=["GET"])
@admin_required
def get_label_printer():
    """The configured label printer, address included (admin only — the
    public /barcode/printer-status never echoes the host)."""
    return success_response(settings.label_printer())


@bp.route("/label-printer", methods=["PUT"])
@admin_required
def set_label_printer():
    data = validate_payload(LabelPrinterSchema(), request.get_json(force=True) or {})
    return success_response(settings.set_label_printer(data, _username()), "Label printer saved")


# ---- SMTP mail server (non-secret: host / port / From / TLS / auth toggle) ----
# Saving it and the test mail need a signed-in administrator: the machine key
# must not be able to repoint the mail server or send a mail to any address.
@bp.route("/smtp-config", methods=["GET"])
@admin_required
def get_smtp_config():
    return success_response(settings.smtp_config())


@bp.route("/smtp-config", methods=["PUT"])
@admin_required
@signed_in_required
def set_smtp_config():
    data = validate_payload(SmtpConfigSchema(), request.get_json(force=True) or {})
    return success_response(settings.set_smtp_config(data, _username()), "Mail server settings saved")


@bp.route("/smtp-test", methods=["POST"])
@admin_required
@signed_in_required
def smtp_test():
    data = validate_payload(SmtpTestSchema(), request.get_json(force=True) or {})
    result = settings.send_test_mail(data["to"], _username())
    if result.get("ok"):
        return success_response(result, "Test mail sent")
    return success_response(result, f"Test mail not sent: {result.get('reason', 'unknown')}")


@bp.route("/store-visibility", methods=["GET"])
@admin_required
def store_visibility():
    return success_response(settings.store_visibility())


@bp.route("/stores/<code>/active", methods=["PUT"])
@admin_required
def set_store_active(code):
    active = _is_active(request.get_json(force=True) or {})
    result = stores.update_store(code, {"is_active": active})
    return success_response(result, "Store shown" if active else "Store hidden")


@bp.route("/sections/<int:section_id>/active", methods=["PUT"])
@admin_required
def set_section_active(section_id):
    active = _is_active(request.get_json(force=True) or {})
    result = stores.update_section(section_id, {"is_active": active})
    return success_response(result, "Section shown" if active else "Section hidden")
