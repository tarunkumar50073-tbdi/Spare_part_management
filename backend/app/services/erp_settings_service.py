"""ERP connection settings from the Settings page (30 Nov 2026: "setting page
me erp setting k naam se paramters h jinte bhi vo dedo like ip etc with
restart button ... cancel and restart button").

The values live in this machine's backend/.env (ERP_DB_* and the ERP sync
knobs) - the laptop and the server each keep their own. Saving:
  1. keeps a copy of the old .env beside it (.env.bak-<stamp>);
  2. rewrites only the changed ERP_* lines (every other line stays as it was);
  3. puts the new values into the running app's config at once.
"Restart" restarts the ERP connection, not the whole app: the ERP client reads
the config on every connect, so the next read uses the new address; the poller
picks up a new interval and is started if it was not running; and a read runs
straight away so the result shows. The password is never sent back - a blank
password on save keeps the current one.
"""
import logging
import os
import re
import shutil
import threading
from datetime import datetime

from flask import current_app

from app.utils.exceptions import BadRequestError

logger = logging.getLogger("dxstore.erp_settings")

# (env key, label, kind, min, max)
FIELDS = [
    ("ERP_DB_HOST", "ERP server IP / host", "host", None, None),
    ("ERP_DB_PORT", "Port", "int", 1, 65535),
    ("ERP_DB_NAME", "Database name", "name", None, None),
    ("ERP_DB_SCHEMA", "Schema", "name", None, None),
    ("ERP_DB_USER", "User", "name", None, None),
    ("ERP_DB_PASSWORD", "Password", "secret", None, None),
    ("ERP_DB_CONNECT_TIMEOUT", "Connect timeout (seconds)", "int", 1, 120),
    ("ERP_SYNC_POLL_SECONDS", "Read ERP every (seconds, 0 = off)", "int", 0, 86400),
    ("ERP_SYNC_SINCE_DAYS", "Refresh the last (days)", "int", 1, 3650),
    ("ERP_HISTORY_YEARS", "Keep history (years)", "int", 0, 10),
    ("ERP_UNIT_CD", "ERP unit code", "name", None, None),
]
KEYS = [f[0] for f in FIELDS]
_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,252}$")
_NAME = re.compile(r"^[A-Za-z0-9_.\-]{1,63}$")
_lock = threading.Lock()


def _env_path():
    app = current_app
    path = app.config.get("ERP_ENV_PATH")
    if path:
        return path
    backend_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(backend_dir, ".env")


KEEP_BACKUPS = 10


def _env_value(v):
    """A value as one .env line in single quotes, so # quotes and spaces are
    kept. Numbers stay bare. (${...} is still expanded by python-dotenv, so a
    value with it fails the read-back check in save and is refused.)"""
    if isinstance(v, int):
        return str(v)
    return "'" + str(v) + "'"


def _read_env(path):
    try:
        from dotenv import dotenv_values
    except ImportError:                          # no dotenv: the quoting alone stands
        return None
    # Read the way config.py's load_dotenv reads it (with ${} expansion).
    return dotenv_values(path)


def _prune_backups(path):
    """Keep only the newest KEEP_BACKUPS .env.bak-* copies (each holds secrets)."""
    import glob
    for old in sorted(glob.glob(f"{glob.escape(path)}.bak-*"))[:-KEEP_BACKUPS]:
        try:
            os.remove(old)
        except OSError:
            pass


class ERPSettingsService:
    def get(self):
        c = current_app.config
        out = []
        for key, label, kind, lo, hi in FIELDS:
            if kind == "secret":
                out.append({"key": key, "label": label, "kind": kind, "set": bool(c.get(key))})
            else:
                v = c.get(key)
                out.append({"key": key, "label": label, "kind": kind, "value": "" if v is None else v,
                            "min": lo, "max": hi})
        return {"fields": out, "env_file": os.path.basename(_env_path())}

    def _clean(self, data):
        if not isinstance(data, dict):
            raise BadRequestError("Send the settings as an object")
        unknown = [k for k in data if k not in KEYS]
        if unknown:
            raise BadRequestError(f"Not an ERP setting: {', '.join(unknown)}")
        clean = {}
        for key, label, kind, lo, hi in FIELDS:
            if key not in data:
                continue
            raw = data[key]
            if kind == "secret":
                if raw in (None, ""):
                    continue                      # blank = keep the current password
                if not isinstance(raw, str) or "\n" in raw or "\r" in raw or len(raw) > 200:
                    raise BadRequestError("Password: plain text on one line, up to 200 characters")
                clean[key] = raw
                continue
            text = "" if raw is None else str(raw).strip()
            if kind == "int":
                if not re.fullmatch(r"\d{1,6}", text):
                    raise BadRequestError(f"{label}: a whole number")
                val = int(text)
                if (lo is not None and val < lo) or (hi is not None and val > hi):
                    raise BadRequestError(f"{label}: between {lo} and {hi}")
                clean[key] = val
            elif kind == "host":
                if not _HOST.fullmatch(text):
                    raise BadRequestError(f"{label}: an IP address or host name")
                clean[key] = text
            else:
                if not _NAME.fullmatch(text):
                    raise BadRequestError(f"{label}: letters, numbers, . _ - only")
                clean[key] = text
        return clean

    def save(self, data, user):
        clean = self._clean(data)
        c = current_app.config
        changed = {k: v for k, v in clean.items() if c.get(k) != v}
        if not changed:
            return {"changed": [], "backup": None}
        path = _env_path()
        with _lock:
            lines = []
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as fh:
                    lines = fh.read().splitlines()
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                backup = f"{path}.bak-{stamp}"
                shutil.copy2(path, backup)
            else:
                backup = None
            done = set()
            for i, line in enumerate(lines):
                m = re.match(r"\s*([A-Z0-9_]+)\s*=", line)
                if m and m.group(1) in changed:
                    lines[i] = f"{m.group(1)}={_env_value(changed[m.group(1)])}"
                    done.add(m.group(1))
            for key in KEYS:
                if key in changed and key not in done:
                    lines.append(f"{key}={_env_value(changed[key])}")
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write("\n".join(lines) + "\n")
            # The file must read back as what was typed (2 Dec 2026 audit: a
            # password with # $ quotes or spaces came back different after the
            # next start, and ERP stopped without a word) - else nothing changes.
            back = _read_env(tmp)
            if back is not None:
                wrong = [k for k, v in changed.items() if back.get(k) != str(v)]
                if wrong:
                    os.remove(tmp)
                    raise BadRequestError(f"{', '.join(wrong)}: could not be saved so that it reads back "
                                          "the same - avoid ' and ${ in it")
            os.replace(tmp, path)
            _prune_backups(path)
            for key, val in changed.items():
                c[key] = val
        logger.info("ERP settings changed by %s: %s", user, ", ".join(sorted(changed)))
        return {"changed": sorted(changed), "backup": os.path.basename(backup) if backup else None}

    def restart(self):
        """Restart the ERP connection with the running config: (re)start the
        poller and read ERP once now. Returns the connection check."""
        from app.services.erp_db_client import ERPDBClient, ERPDBNotConfigured
        from app.services.erp_sync_service import ERPSyncService
        app = current_app._get_current_object()
        ERPSyncService().start_poller(app)
        ERPSyncService.wake_poller()             # a new interval applies now, not after the old sleep
        try:
            ping = ERPDBClient().ping()
        except ERPDBNotConfigured:
            return {"ok": False, "error": "ERP host, user or password is not set"}
        except Exception as exc:                 # unreachable, wrong login ... - shown, not raised
            first = (str(exc).splitlines() or [""])[0][:200]
            return {"ok": False, "error": f"{type(exc).__name__}: {first}" if first else type(exc).__name__}

        def read_now():
            try:
                with app.app_context():
                    ERPSyncService().sync_all()
            except Exception:                    # noqa: BLE001 - the status row shows it
                logger.exception("ERP read after restart failed")

        threading.Thread(target=read_now, name="erp-read-after-restart", daemon=True).start()
        return {"ok": True, **ping}
