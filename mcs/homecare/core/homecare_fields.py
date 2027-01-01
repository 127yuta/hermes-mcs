"""台帳や処方の保存先を参照せずに、入力値と訂正する項目を扱う。"""
from datetime import date
import re

_CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]", re.ASCII)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$", re.ASCII)


class InvalidFields(ValueError):
    """Input the register rejects; ``fields`` names each field to correct."""

    def __init__(self, fields):
        super().__init__("invalid_fields")
        self.fields = sorted(set(fields))


def calendar_date(value):
    """True for a ``YYYY-MM-DD`` string naming a real day (so 2026-02-31 is refused, 2028-02-29 kept)."""
    if not isinstance(value, str) or not _DATE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def clock_time(value):
    """True for an ``HH:MM`` wall-clock time from 00:00 to 23:59."""
    return isinstance(value, str) and bool(_CLOCK.fullmatch(value))


def unknown_fields(values, fields):
    """``["values"]`` when ``values`` has a key outside ``fields``: an unknown key is never echoed back."""
    return ["values"] if any(key not in fields for key in values) else []


def text_field(values, bad, field, limit, *, required=False):
    """``values[field]`` stripped, or "" with ``field`` added to ``bad`` when it is not text within ``limit``."""
    value = values.get(field, "")
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value.strip()) > limit or required and not value.strip():
        bad.append(field)
        return ""
    return value.strip()
