"""Authentication API (/api/v1/auth) — login, logout, and who-am-I."""
from flask import Blueprint, current_app, request, session

from app.schemas.auth_schema import LoginSchema
from app.services.auth_service import AuthService
from app.utils import captcha
from app.utils.rate_limit import over_limit
from app.utils.response import error_response, success_response
from app.utils.validators import validate_payload

bp = Blueprint("auth", __name__, url_prefix="/api/v1/auth")
service = AuthService()

SESSION_USER_KEY = "user_id"
SESSION_SIG_KEY = "sig"


@bp.route("/login", methods=["POST"])
def login():
    # Turn away a device that is hammering the login endpoint before we even
    # look at the credentials, so a password can't be brute-forced.
    if current_app.config.get("RATE_LIMIT_ENABLED", True):
        ip = request.remote_addr or "unknown"
        if over_limit(f"login:{ip}", current_app.config["LOGIN_RATE_MAX"], current_app.config["LOGIN_RATE_WINDOW"]):
            return error_response(
                "Too many login attempts from this device. Please wait a minute and try again.", 429)
    data = validate_payload(LoginSchema(), request.get_json(force=True) or {})
    cfg = current_app.config
    # The Security Check comes first, so a wrong code costs no try of the
    # account; the code is used up either way (the screen draws a new one).
    if cfg.get("LOGIN_CAPTCHA_ENABLED", True) and not captcha.check(
            session, cfg["SECRET_KEY"], data.get("captcha"), cfg["LOGIN_CAPTCHA_TTL"]):
        return error_response("Security code is wrong — type the 2 letters + 2 numbers shown.", 400)
    lock = ((cfg["LOGIN_LOCK_ATTEMPTS"], cfg["LOGIN_LOCK_MINUTES"])
            if cfg.get("LOGIN_LOCK_ENABLED", True) else None)
    user = service.authenticate(data["username"], data["password"], lock=lock)
    # Rotate the session on login so a session id captured before sign-in
    # can't be reused afterwards.
    session.clear()
    session[SESSION_USER_KEY] = user.id
    session[SESSION_SIG_KEY] = AuthService.session_sig(user)
    session.permanent = True
    # The Live Board TV / Kiosk stays signed in (see _secure_cookie_sessions).
    if user.device_only:
        session["device"] = True
    return success_response(user.to_public_dict(), "Signed in")


@bp.route("/change-password", methods=["POST"])
def change_password():
    """A signed-in user changes their own password (30 Nov 2026): the current
    password is required. Their other sign-ins end (the session mark follows the
    new password); this one stays signed in."""
    from app.services.admin_service import AdminService
    from app.extensions import db
    user = service.get_user(session.get(SESSION_USER_KEY))
    if user is None:
        return error_response("Sign in first", 401)
    data = request.get_json(force=True) or {}
    old, new = data.get("old_password") or "", data.get("new_password") or ""
    # 5 tries in 15 minutes, like the sign-in (2 Dec 2026 audit): a signed-in
    # shared PC must not be a way to guess a password without limit.
    from app.utils.rate_limit import over_limit
    if over_limit(f"chpw:{user.id}", 5, 15 * 60):
        return error_response("Too many tries - wait 15 minutes and try again", 429)
    if not user.check_password(old):
        return error_response("The current password is wrong", 400)
    if old == new:
        return error_response("The new password must be different", 400)
    AdminService._check_password(new)
    user.set_password(new)
    db.session.commit()
    session[SESSION_SIG_KEY] = AuthService.session_sig(user)
    try:
        AdminService().audit.log(action="PASSWORD_CHANGED", entity_type="user", entity_id=user.id,
                                 user="STORE", remarks=f"'{user.username}' changed their own password"[:255])
        db.session.commit()
    except Exception:
        db.session.rollback()
    return success_response(None, "Password changed")


@bp.route("/captcha", methods=["GET"])
def new_captcha():
    """A new Security Check code for this browser, as a picture (SVG). Only an
    HMAC of it is kept, in the session; see utils/captcha. With the check
    switched off (LOGIN_CAPTCHA_ENABLED, off since 24 Oct 2026) it answers
    {"enabled": false} and the sign-in screen shows no code."""
    if not current_app.config.get("LOGIN_CAPTCHA_ENABLED", True):
        resp, status = success_response({"enabled": False})
        resp.headers["Cache-Control"] = "no-store"
        return resp, status
    svg = captcha.issue(session, current_app.config["SECRET_KEY"])
    resp, status = success_response({"enabled": True, "svg": svg, "ttl": current_app.config["LOGIN_CAPTCHA_TTL"]})
    resp.headers["Cache-Control"] = "no-store"
    return resp, status


@bp.route("/logout", methods=["POST"])
def logout():
    """Ends the login — unless the tab asking signed in as someone other than
    the user signed in now (X-DX-User): that tab is done, but the other
    person's login, made in another tab, stays."""
    from app import TAB_USER_HEADER
    tab_user = request.headers.get(TAB_USER_HEADER)
    if not tab_user or tab_user == str(session.get(SESSION_USER_KEY)):
        session.clear()
    return success_response(None, "Signed out")


@bp.route("/me", methods=["GET"])
def me():
    """Who the cookie belongs to. Returns null rather than 401 so the SPA can
    ask this on boot to decide between the login screen and the dashboard,
    without a failed request in the console every time."""
    user = service.get_user(session.get(SESSION_USER_KEY))
    if user:
        had = str(session.get(SESSION_SIG_KEY) or "")
        if had.split(":")[0] == str(user.id) and had != AuthService.session_sig(user):
            session.clear()                 # password reset since: back to the login screen
            user = None
    return success_response(user.to_public_dict() if user else None)
