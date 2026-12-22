"""The store's Rate List (22 Dec 2026, "Rate List.xlsx", physical inventory
as on 31.03.2026): Part No -> rate.

He loaded these rates into the app the same day, and asked that a part which
is not in the app yet gets its rate from this list when it is made later.
So a NEW part (screen or Excel import) with no rate takes the list's rate.
An existing part is never touched here, and a rate typed in always wins.
"""
import json
import os
from functools import lru_cache

_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "rate_list.json")


@lru_cache(maxsize=1)
def _rates():
    try:
        with open(_PATH, encoding="utf-8") as f:
            return {k.strip().upper(): float(v) for k, v in json.load(f).get("rates", {}).items()}
    except (OSError, ValueError):
        return {}


def list_rate(part_no):
    """The list's rate for this Part No, or None if the list has none."""
    if not part_no:
        return None
    return _rates().get(str(part_no).strip().upper())


def has_rate(value):
    try:
        return value is not None and value != "" and float(value) > 0
    except (TypeError, ValueError):
        return False
