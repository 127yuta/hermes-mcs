"""用法の候補: 薬局が番号を付けて持つ用法の一覧と、処方の用法の欄に出す候補の並び。外しても行は消さず、変更を監査に残す。"""
from __future__ import annotations

from contextlib import nullcontext
import csv
from datetime import date, timedelta
import hashlib
import json
import re
import time
import unicodedata

from homecare_records import InvalidFields
import homecare_records as records
from homecare_store import Conflict, audit, read_snapshot, transaction
from mcs_util import positive
from patient_name_search import patient_name_key
import pharmacy_prescriptions as prescriptions
from pharmacy_staff import require_master_editor

KIND_CREATE = "pharmacy.usage-preset.create"
KIND_UPDATE = "pharmacy.usage-preset.update"  # a restore is recorded as an update
KIND_REMOVE = "pharmacy.usage-preset.remove"
KIND_REORDER = "pharmacy.usage-preset.reorder"
FIELDS = ("number", "text", "reading")
_RETIRED = ("line_kind", "timings", "per_day", "interval_days")
_RECORD_FIELDS = ("preset_id", *FIELDS, "sort_order", "active", "version", "created_at", "updated_at", "created_by", "updated_by")
LIST_FIELDS = ("preset_id", *FIELDS, "sort_order", "active", "version", "updated_at", "updated_by_name")
MAX_NUMBER = 999
MAX_TEXT = 100
MAX_READING = 40
# One CSV import: at most this many lines, each at most this long (design 3.7, as the adopted drugs' 3.12).
MAX_LINES = 500
MAX_LINE = 100
MAX_QUERY = 150
LIMIT = 20
RECENT_DAYS = 90
# The use counts read the prescription lines of 90 days; they are kept this long per ledger and day.
RECENT_SECONDS = 300
_KATAKANA_ONLY = re.compile(r"[\u30a1-\u30fa\u30fc]+")
_clock = time.monotonic
_RECENT: dict = {}  # (ledger file, first day) -> (read at, {usage key: prescriptions using it})


def _key(text):
    """One usage however it is spaced or widened, kana in katakana: used for counts and matching."""
    return patient_name_key(text) or ""


def _shown(row):
    return {field: row[field] for field in _RECORD_FIELDS}


def get(db, preset_id):
    row = db.execute("SELECT * FROM pharmacy_usage_presets WHERE preset_id=?", (preset_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return _shown(row)


def _trimmed(value):
    # SQLite length() stops at NUL and unpaired surrogates cannot be written or returned as UTF-8.
    if not isinstance(value, str) or re.search(r"[\x00\ud800-\udfff]", value):
        return None
    return value.strip()


def clean(values):
    """The stored fields of one preset; every bad field is named at once (invalid_fields)."""
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = records.unknown_fields(values, (*FIELDS, *_RETIRED))
    bad.extend(key for key in _RETIRED if key in values)
    number = values.get("number")
    if type(number) is not int or not 1 <= number <= MAX_NUMBER:
        bad.append("number")
    text = _trimmed(values.get("text")) or ""
    if not 1 <= len(text) <= MAX_TEXT:
        bad.append("text")
    reading = _trimmed(values.get("reading", ""))
    if reading is None or len(reading) > MAX_READING:
        bad.append("reading")
    if bad:
        raise InvalidFields(bad)
    return {"number": number, "text": text, "reading": reading}


def _require_free_number(db, number, preset_id=None):
    # Removed presets keep their number: a number is never reused while the row exists.
    row = db.execute("SELECT preset_id FROM pharmacy_usage_presets WHERE number=?", (number,)).fetchone()
    if row is not None and row[0] != preset_id:
        raise InvalidFields(["number"])


def _insert(db, row, actor, now):
    return db.execute(
        "INSERT INTO pharmacy_usage_presets(number,text,reading,sort_order,"
        "created_at,updated_at,created_by,updated_by) VALUES(?,?,?,"
        "(SELECT COALESCE(MAX(sort_order),0)+1 FROM pharmacy_usage_presets),?,?,?,?)",
        (*(row[field] for field in FIELDS), now, now, actor, actor)).lastrowid


def _rewrite(db, preset_id, row, actor, now):
    db.execute("UPDATE pharmacy_usage_presets SET number=?,text=?,reading=?,"
               "version=version+1,updated_at=?,updated_by=? WHERE preset_id=?",
               (*(row[field] for field in FIELDS), now, actor, preset_id))


def _checked(db, preset_id, expected_version):
    if not positive(preset_id):
        raise InvalidFields(["id"])
    if type(expected_version) is not int:
        raise InvalidFields(["expected_version"])
    before = get(db, preset_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    return before


def create(db, values, *, actor):
    """Add one preset at the end of the order; its number must be free."""
    with transaction(db):
        require_master_editor(db, actor)
        row = clean(values)
        _require_free_number(db, row["number"])
        preset_id = _insert(db, row, actor, time.time())
        after = get(db, preset_id)
        audit(db, actor, KIND_CREATE, preset_id, None, after)
        return after


def update(db, preset_id, values, *, expected_version, actor):
    """Replace one preset's fields at the version the screen showed."""
    with transaction(db):
        require_master_editor(db, actor)
        before = _checked(db, preset_id, expected_version)
        row = clean(values)
        _require_free_number(db, row["number"], preset_id)
        _rewrite(db, preset_id, row, actor, time.time())
        after = get(db, preset_id)
        audit(db, actor, KIND_UPDATE, preset_id, before, after)
        return after


def _set_active(db, preset_id, expected_version, active, actor):
    with transaction(db):
        require_master_editor(db, actor)
        before = _checked(db, preset_id, expected_version)
        if before["active"] == active:
            raise Conflict("version_conflict")
        now = time.time()
        # A restored preset goes back at the end of the order.
        db.execute("UPDATE pharmacy_usage_presets SET active=?,version=version+1,updated_at=?,updated_by=?,"
                   "sort_order=CASE WHEN ?=1 THEN (SELECT COALESCE(MAX(sort_order),0)+1 FROM pharmacy_usage_presets) "
                   "ELSE sort_order END WHERE preset_id=?", (active, now, actor, active, preset_id))
        after = get(db, preset_id)
        audit(db, actor, KIND_UPDATE if active else KIND_REMOVE, preset_id, before, after)
        return after


def remove(db, preset_id, *, expected_version, actor):
    """Stop offering one preset; the row stays with who removed it and when."""
    return _set_active(db, preset_id, expected_version, 0, actor)


def restore(db, preset_id, *, expected_version, actor):
    """Offer a removed preset again."""
    return _set_active(db, preset_id, expected_version, 1, actor)


def _ordered(db):
    return [dict(row) for row in db.execute(
        "SELECT u.*, s.name AS updated_by_name FROM pharmacy_usage_presets u LEFT JOIN staff s ON s.staff_id=u.updated_by "
        "ORDER BY u.active DESC, u.sort_order, u.number")]


def _order_digest(rows):
    """The order and versions the screen showed: any edit, removal or reorder since changes it."""
    raw = json.dumps([[row["preset_id"], row["version"]] for row in rows], separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _ledger_file(db):
    return next((row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"), "")


def _today(today):
    if today is None:
        import homecare_visits  # deferred: the site's calendar day only matters for the recent window
        today = date.fromisoformat(homecare_visits.site_today())
    return today


def _days(today):
    """The first day of the recent window and today: a prescription dated after today is still to come."""
    today = _today(today)
    return (today - timedelta(days=RECENT_DAYS - 1)).isoformat(), today.isoformat()


def use_counts(db, *, today=None):
    """{usage key: effective prescriptions of the last 90 days using it}, kept five minutes per ledger and day."""
    first_day, last_day = _days(today)
    key = (_ledger_file(db), first_day)
    kept = _RECENT.get(key)
    if kept is not None and _clock() - kept[0] < RECENT_SECONDS:
        return kept[1]
    users: dict = {}
    for prescription_id, usage in db.execute(
            "SELECT DISTINCT l.prescription_id, l.usage FROM pharmacy_prescription_lines l "
            "JOIN pharmacy_prescriptions p ON p.prescription_id=l.prescription_id "
            f"WHERE p.{prescriptions.EFFECTIVE} AND p.issued_on BETWEEN ? AND ? AND l.usage<>''", (first_day, last_day)):
        usage_key = _key(usage)
        if usage_key:
            users.setdefault(usage_key, set()).add(prescription_id)
    counts = {usage_key: len(ids) for usage_key, ids in users.items()}
    # This ledger's older days and any expired set are dropped when the set is read again.
    now = _clock()
    for entry, (read_at, _) in list(_RECENT.items()):
        if entry[0] == key[0] or now - read_at >= RECENT_SECONDS:
            _RECENT.pop(entry, None)
    _RECENT[key] = (now, counts)
    return counts


def listing(db, *, today=None):
    """Every preset, removed ones last, with its use in the last 90 days and the digest a reorder sends back."""
    rows = _ordered(db)
    counts = use_counts(db, today=today)
    items = [{**{field: row[field] for field in LIST_FIELDS},
              "use_count": counts.get(_key(row["text"]), 0)} for row in rows]
    return {"items": items, "digest": _order_digest(rows)}


def reorder(db, ids, digest, *, actor, today=None):
    """Put the active presets in the order given; the order the screen showed must still be the current one."""
    with transaction(db):
        require_master_editor(db, actor)
        if not isinstance(digest, str) or len(digest) != 64:
            raise InvalidFields(["digest"])
        rows = _ordered(db)
        if _order_digest(rows) != digest:
            raise Conflict("version_conflict")
        active = [row["preset_id"] for row in rows if row["active"]]
        # Integers only (True is not 1 here), and exactly the active presets, each once.
        if not isinstance(ids, list) or any(not positive(item) for item in ids) or sorted(ids) != sorted(active):
            raise InvalidFields(["ids"])
        now = time.time()
        for order, preset_id in enumerate(ids, 1):
            db.execute("UPDATE pharmacy_usage_presets SET sort_order=?,version=version+1,updated_at=?,updated_by=? "
                       "WHERE preset_id=? AND sort_order<>?", (order, now, actor, preset_id, order))
        audit(db, actor, KIND_REORDER, 0, {"order": active}, {"order": ids})
        return listing(db, today=today)


# ---- candidates for one usage field ----

def _matcher(query):
    """Digits call a number, kana the head of a reading, anything else a part of the text."""
    text = query.strip()
    if not text:
        return lambda item: True
    digits = unicodedata.normalize("NFKC", text)
    if digits.isdecimal():
        number = int(digits)
        return lambda item: item["number"] == number
    folded = _key(text)
    if _KATAKANA_ONLY.fullmatch(folded):
        return lambda item: _key(item["reading"]).startswith(folded)
    return lambda item: folded in _key(item["text"])


def candidates(db, query):
    """Active search shortcuts only. Neither past prescriptions nor stored details are suggested."""
    query = "" if query is None else query
    if not isinstance(query, str) or len(query) > MAX_QUERY:
        raise ValueError("bad_request")
    match = _matcher(query)
    rows = db.execute("SELECT number, text, reading FROM pharmacy_usage_presets WHERE active=1 "
                      "ORDER BY sort_order, number")
    items = [item for item in map(dict, rows) if match(item)]
    return {"items": items[:LIMIT], "more": max(0, len(items) - LIMIT)}


# ---- CSV import ----

def _import_digest(db, rows):
    """The summary a review and its import share: the rows in order and every preset's version."""
    raw = json.dumps({"rows": rows, "presets": [list(row) for row in db.execute(
        "SELECT preset_id, version FROM pharmacy_usage_presets ORDER BY preset_id")]},
        ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _csv_fields(number, text, reading):
    """(number, text, reading, error): the first field to correct, or None."""
    number = unicodedata.normalize("NFKC", number.strip()) if isinstance(number, str) else number
    if isinstance(number, str) and number.isdecimal():
        number = int(number)
    text = _trimmed(text) or ""
    reading = _trimmed(reading)
    if type(number) is not int or not 1 <= number <= MAX_NUMBER:
        return None, text, reading or "", "number"
    if not 1 <= len(text) <= MAX_TEXT:
        return number, text, reading or "", "text"
    if reading is None or len(reading) > MAX_READING:
        return number, text, reading or "", "reading"
    return number, text, reading, None


def preview(db, lines):
    """What an import of these CSV lines (番号,用法,読み) would write, without saving.

    Blank lines and a heading line (first field 番号) are skipped but keep their numbers. A line already
    numbered in the file is a duplicate; ``existing`` marks a number the office uses, which the import overwrites."""
    if not isinstance(lines, list) or len(lines) > MAX_LINES or any(
            not isinstance(line, str) or len(line) > MAX_LINE for line in lines):
        raise InvalidFields(["lines"])
    # The numbers in use and the digest come from one read, so a row added meanwhile is never shown as new yet
    # counted in the digest (the import would then overwrite a row nobody reviewed).
    with nullcontext(db) if db.in_transaction else read_snapshot(db):
        return _preview_rows(db, lines)


def _preview_rows(db, lines):
    used = {row[0] for row in db.execute("SELECT number FROM pharmacy_usage_presets")}
    rows, numbers = [], set()
    for line_no, raw in enumerate(lines, start=1):
        if not raw.strip():
            continue
        try:
            # strict: a quote never closed is a bad line, not two fields.
            fields = next(csv.reader([raw], strict=True))
        except csv.Error:
            fields = []
        if fields and fields[0].strip() == "番号":
            continue
        if len(fields) not in (2, 3):
            rows.append({"line": line_no, "number": None, "text": "", "reading": "", "error": "columns"})
            continue
        number, text, reading, error = _csv_fields(*fields, *([""] if len(fields) == 2 else []))
        row = {"line": line_no, "number": number, "text": text, "reading": reading}
        if error is None and number in numbers:
            error = "duplicate"
        if error is not None:
            row["error"] = error
        else:
            numbers.add(number)
            row["existing"] = number in used
        rows.append(row)
    valid = [[row["number"], row["text"], row["reading"]] for row in rows if "error" not in row]
    return {"rows": rows, "digest": _import_digest(db, valid)}


def import_rows(db, rows, digest, *, actor):
    """Write the reviewed rows in one transaction, an audit row per change; a changed list or table is refused.

    The three shortcut fields never overwrite historical dosage instructions."""
    with transaction(db):
        require_master_editor(db, actor)
        if not isinstance(rows, list) or len(rows) > MAX_LINES or any(
                not isinstance(row, dict) or row.keys() - {*FIELDS, "line", "existing"} for row in rows):
            raise InvalidFields(["rows"])
        checked = [_csv_fields(row.get("number"), row.get("text"), row.get("reading", "")) for row in rows]
        numbers = [number for number, _text, _reading, _error in checked]
        if any(error is not None for *_fields, error in checked) or len(set(numbers)) != len(numbers):
            raise InvalidFields(["rows"])
        if not isinstance(digest, str) or len(digest) != 64:
            raise InvalidFields(["digest"])
        values = [[number, text, reading] for number, text, reading, _error in checked]
        if _import_digest(db, values) != digest:
            raise Conflict("version_conflict")
        result = {"created": 0, "updated": 0, "unchanged": 0}
        now = time.time()
        for number, text, reading in values:
            existing = db.execute("SELECT * FROM pharmacy_usage_presets WHERE number=?", (number,)).fetchone()
            row = clean({"number": number, "text": text, "reading": reading})
            if existing is None:
                preset_id = _insert(db, row, actor, now)
                audit(db, actor, KIND_CREATE, preset_id, None, get(db, preset_id))
                result["created"] += 1
                continue
            before = _shown(existing)
            if before["text"] == text and before["reading"] == reading:
                result["unchanged"] += 1
                continue
            _rewrite(db, before["preset_id"], row, actor, now)
            audit(db, actor, KIND_UPDATE, before["preset_id"], before, get(db, before["preset_id"]))
            result["updated"] += 1
        return result
