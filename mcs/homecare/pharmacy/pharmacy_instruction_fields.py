"""追加指示の対象と数量を、呼出元が確認した処方の版と許可した単位・意味に限定する。"""
from __future__ import annotations

from datetime import date
import re

from homecare_records import calendar_date
import pharmacy_dosage as dosage
import pharmacy_rp as rp

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_INDEX = {name: index for index, name in enumerate(WEEKDAYS)}
CONFIRMATION_STATES = ("unconfirmed", "confirmed", "contraindicated", "unknown")
_ISO_DATETIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?(?:Z|[+-]\d{2}:\d{2})?$"
)


class FieldValueError(ValueError):
    """Internal field validation error converted to InvalidFields by callers."""


def clean_positive_int(raw, field, *, minimum=1, maximum=3650):
    """Validate an integer in [minimum, maximum] without accepting bools or floats."""
    if type(raw) is not int or not minimum <= raw <= maximum:
        raise FieldValueError(field)
    return raw


def clean_choice(raw, field, allowed):
    """Validate a string choice belonging strictly to allowed."""
    if not isinstance(raw, str) or raw not in allowed:
        raise FieldValueError(field)
    return raw


def clean_text(raw, field, *, max_length=100):
    """Validate a non-empty bounded text field without control characters."""
    if not isinstance(raw, str) or "\x00" in raw:
        raise FieldValueError(field)
    text = raw.strip()
    if not text or len(text) > max_length:
        raise FieldValueError(field)
    return text


def clean_bool(raw, field):
    """Validate a strict boolean without accepting ints or strings."""
    if type(raw) is not bool:
        raise FieldValueError(field)
    return raw


def clean_number(raw, field, *, allow_fraction=False):
    """Validate an exact positive numeric string without rounding or float coercion."""
    if type(allow_fraction) is not bool:
        raise FieldValueError("allow_fraction")
    amount = dosage._number(raw, single=allow_fraction)
    if not amount:
        raise FieldValueError(field)
    return amount


def clean_iso_datetime(raw, field):
    """Validate an ISO-8601 datetime with explicit hour and minute (never infer time from a date)."""
    if not isinstance(raw, str):
        raise FieldValueError(field)
    match = _ISO_DATETIME_RE.fullmatch(raw)
    if not match or not calendar_date(match[1]):
        raise FieldValueError(field)
    hour, minute = int(match[2]), int(match[3])
    second = int(match[4]) if match[4] is not None else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        raise FieldValueError(field)
    return raw


def clean_confirmation(raw):
    """Validate a pharmacist confirmation block shared by processing and narcotic PCA instructions."""
    if not isinstance(raw, dict):
        raise FieldValueError("confirmation")
    allowed = {"status", "evidence_source", "evidence_version", "evidence_date", "confirmed_by", "note"}
    if raw.keys() - allowed:
        raise FieldValueError("confirmation")
    status = clean_choice(raw.get("status"), "confirmation", CONFIRMATION_STATES)
    result = {"status": status}
    if "evidence_source" in raw:
        result["evidence_source"] = clean_text(raw["evidence_source"], "evidence_source", max_length=100)
    if "evidence_version" in raw:
        result["evidence_version"] = clean_text(raw["evidence_version"], "evidence_version", max_length=60)
    if "evidence_date" in raw:
        if not calendar_date(raw["evidence_date"]):
            raise FieldValueError("evidence_date")
        result["evidence_date"] = raw["evidence_date"]
    if "confirmed_by" in raw:
        result["confirmed_by"] = clean_positive_int(raw["confirmed_by"], "confirmed_by", maximum=2**63 - 1)
    if "note" in raw:
        result["note"] = clean_text(raw["note"], "note", max_length=200)

    if status in ("confirmed", "contraindicated"):
        if "confirmed_by" not in result:
            raise FieldValueError("confirmed_by")
        if "evidence_version" not in result:
            raise FieldValueError("evidence_version")
        if "evidence_date" not in result:
            raise FieldValueError("evidence_date")
    elif "confirmed_by" in result:
        raise FieldValueError("confirmed_by")
    return result


def clean_dates(raw, field, *, max_items=60):
    """Validate a non-empty list of unique calendar dates and return them sorted."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= max_items:
        raise FieldValueError(field)
    if any(not calendar_date(item) for item in raw) or len(set(raw)) != len(raw):
        raise FieldValueError(field)
    return sorted(raw)


def clean_weekdays(raw, field):
    """Validate a non-empty list of unique weekday codes and return them in Mon..Sun order."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(WEEKDAYS):
        raise FieldValueError(field)
    if any(not isinstance(day, str) or day not in _WEEKDAY_INDEX for day in raw) or len(set(raw)) != len(raw):
        raise FieldValueError(field)
    return sorted(raw, key=_WEEKDAY_INDEX.__getitem__)


def calendar_span(starts_on, ends_on):
    """Inclusive number of calendar days between two validated ISO dates."""
    return (date.fromisoformat(ends_on) - date.fromisoformat(starts_on)).days + 1


def count_weekdays(starts_on, ends_on, weekdays):
    """Count how many calendar days in [starts_on, ends_on] match the validated weekday codes."""
    first = date.fromisoformat(starts_on)
    last = date.fromisoformat(ends_on)
    span = (last - first).days + 1
    full_weeks, remainder = divmod(span, 7)
    start_wd = first.weekday()
    wanted = {_WEEKDAY_INDEX[name] for name in weekdays}
    extra = sum(1 for offset in range(remainder) if (start_wd + offset) % 7 in wanted)
    return full_weeks * len(wanted) + extra


def _target_count(scope, lines, groups, mixes):
    # 処方の検査からも呼ぶので、行数の上限はモジュールの初期化後に参照する。
    from pharmacy_prescriptions import MAX_LINES

    if not isinstance(lines, (list, tuple)) or not 1 <= len(lines) <= MAX_LINES:
        raise FieldValueError("lines")
    if scope == "prescription":
        return 1
    if scope == "rp":
        rows, field, limit = lines, "rp_no", rp.MAX_RP
    elif scope == "line":
        rows, field, limit = lines, "position", MAX_LINES
    elif scope == "group":
        rows, field, limit = groups, "group_no", rp.MAX_GROUPS
    elif scope == "mix":
        rows, field, limit = mixes, "mix_no", rp.MAX_MIXES
    else:
        raise FieldValueError("scope")
    if not isinstance(rows, (list, tuple)) or len(rows) > limit:
        raise FieldValueError("targets")

    # 正規化済みの薬品行は格納順が位置。旧行の用法から推定した RP 番号では指示を結ばない。
    count = 0
    for position, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise FieldValueError("targets")
        number = row.get(field, position if scope == "line" else None)
        if type(number) is not int or not 1 <= number <= limit:
            raise FieldValueError(field)
        if scope == "rp" and number == count:
            continue
        if number != count + 1:
            raise FieldValueError(field)
        count = number
    return count


def check_stored_rps(lines):
    """An absent row can leave gaps without breaking explicit line or group references."""
    if all(row.get("rp_no") is None for row in lines):
        return
    last = 1
    for row in lines:
        last = clean_positive_int(row.get("rp_no"), "rp_no", minimum=last, maximum=rp.MAX_RP)


def clean_targets(raw, lines, groups, mixes):
    """Keep the specified order within one scope. The surrounding instruction owns the patient and version."""
    if not isinstance(raw, list) or not raw or not isinstance(raw[0], dict):
        raise FieldValueError("targets")
    scope = raw[0].get("scope")
    count = _target_count(scope, lines, groups, mixes)
    if len(raw) > count:
        raise FieldValueError("targets")
    if scope == "prescription":
        if raw[0].keys() != {"scope"}:
            raise FieldValueError("targets")
        return [{"scope": scope}]
    seen = set()
    targets = []
    for item in raw:
        if not isinstance(item, dict) or item.keys() != {"scope", "number"} or item["scope"] != scope:
            raise FieldValueError("targets")
        number = item["number"]
        if type(number) is not int or not 1 <= number <= count or number in seen:
            raise FieldValueError("number")
        seen.add(number)
        targets.append({"scope": scope, "number": number})
    return targets


def clean_quantity(raw, *, units, bases, meanings, allow_fraction=False):
    """Validate the caller's exact choices without inferring a unit, converting or rounding the amount."""
    if not isinstance(raw, dict) or raw.keys() != {"amount", "unit", "basis", "meaning"}:
        raise FieldValueError("quantity")
    if type(allow_fraction) is not bool:
        raise FieldValueError("allow_fraction")
    amount = dosage._number(raw["amount"], single=allow_fraction)
    if not amount:
        raise FieldValueError("amount")
    result = {"amount": amount}
    for field, allowed in (("unit", units), ("basis", bases), ("meaning", meanings)):
        value = raw[field]
        if (not isinstance(value, str) or not value or not isinstance(allowed, (set, frozenset, tuple, list, dict))
                or value not in allowed):
            raise FieldValueError(field)
        result[field] = value
    return result
