"""The store's Rate List: Part No -> rate.

22 Dec 2026: he gave "Rate List.xlsx" (physical inventory as on 31.03.2026)
and asked that a part which is not in the app yet gets its rate from that list
when it is made later. So a NEW part (screen or Excel import) with no rate
takes the list's rate; an existing part is never touched here, and a rate
typed in always wins.

The first list ships with the code (assets/rate_list.json). Every Rate Upload
on Part Master adds its rows on top (app setting "rate_list"), so the newest
upload's rate wins for a Part No and older rows the upload did not carry stay.
"""
import json
import os
from functools import lru_cache

_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "rate_list.json")
SETTING_KEY = "rate_list"


def _clean(d):
    out = {}
    for k, v in (d or {}).items():
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        if k and v > 0:
            out[str(k).strip().upper()] = round(v, 2)
    return out


@lru_cache(maxsize=1)
def _shipped():
    try:
        with open(_PATH, encoding="utf-8") as f:
            return _clean(json.load(f).get("rates", {}))
    except (OSError, ValueError):
        return {}


def uploaded():
    """The rows added by Rate Uploads (Part No -> rate)."""
    from app.models.app_setting import AppSetting
    saved = AppSetting.get_value(SETTING_KEY) or {}
    return _clean(saved.get("rates") if isinstance(saved, dict) else {})


def all_rates():
    return {**_shipped(), **uploaded()}


def list_rate(part_no, rates=None):
    """The list's rate for this Part No, or None if the list has none."""
    if not part_no:
        return None
    return (rates if rates is not None else all_rates()).get(str(part_no).strip().upper())


def has_rate(value):
    try:
        return value is not None and value != "" and float(value) > 0
    except (TypeError, ValueError):
        return False
