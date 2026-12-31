"""処方元（医療機関・診療科）を1つの記録にまとめ、表記ゆれで数え方が割れないようにする。"""
from __future__ import annotations

from itertools import combinations
import json
import sqlite3
import time

from homecare_records import InvalidFields, require_actor, text_field
from homecare_store import Conflict, audit, in_values, transaction
from mcs_util import positive, search_fold
import pharmacy_fill_basis as fill_basis
import pharmacy_instruction_store as instruction_store

# Corporate forms and care-of words stripped only when pairing merge candidates; never merged automatically.
STRIP_WORDS = ("医療法人", "一般社団法人", "社団法人", "公益財団法人", "財団法人", "株式会社", "有限会社", "法人")


def _spelling_keys(name, department):
    """The write key, followed by the old ambiguous key only for spellings containing a pipe."""
    folded = search_fold(name or "")
    if not folded:
        return ()
    dept = search_fold(department or "")
    legacy = f"{folded}|{dept}"
    if legacy.count("|") == 1:
        return (legacy,)
    # Every old key has a literal pipe. Escaping it in JSON keeps the two formats disjoint.
    encoded = json.dumps([folded, dept], ensure_ascii=False, separators=(",", ":")).replace("|", r"\u007c")
    return encoded, legacy


def fold_of(name, department=""):
    """The key two spellings share when they mean the same source; empty name folds to empty."""
    keys = _spelling_keys(name, department)
    return keys[0] if keys else ""


def group_key(source_key, institution, department):
    """The series key one prescription belongs to: its surviving source, or the bare spelling while unlinked.

    Readers and writers must group by the same key — a correction written against one spelling must not
    collide with another institution's unlinked rows, and a merge must move every key with it."""
    if source_key is not None:
        return f"source:{source_key}"
    # Compared, never stored: the encoding keeps two spellings apart even when a pipe sits in the names.
    return "text:" + json.dumps([institution, department or ""], ensure_ascii=False, separators=(",", ":"))


def key_of(db, prescription):
    """The surviving source id of one prescription, following a merge by one hop, or None."""
    source_id = prescription.get("source_id") if isinstance(prescription, dict) else prescription["source_id"]
    if source_id is None:
        return None
    row = db.execute("SELECT merged_into FROM pharmacy_rx_sources WHERE source_id=?", (source_id,)).fetchone()
    return row["merged_into"] or source_id if row else source_id


def get(db, source_id):
    row = db.execute("SELECT * FROM pharmacy_rx_sources WHERE source_id=?", (source_id,)).fetchone()
    if row is None:
        raise ValueError("not_found")
    return dict(row)


def _spellings(db, keys, *, merged_names=False):
    if not keys:
        return {}
    marks, args = in_values(keys)
    name = ",target.name AS merged_institution" if merged_names else ""
    join = ("LEFT JOIN pharmacy_rx_sources target ON target.source_id=s.merged_into AND target.merged_into IS NULL "
            if merged_names else "")
    return {row["fold_key"]: row for row in db.execute(
        f"SELECT s.fold_key,s.source_id,s.merged_into,s.name,s.department{name} FROM pharmacy_rx_sources s "
        f"{join}WHERE s.fold_key IN ({marks})", args)}


def _matching_spelling(rows, keys):
    """An old joined key can refer to a different split between institution and department."""
    for key in keys:
        row = rows.get(key)
        if row and (key == keys[0] or fold_of(row["name"], row["department"]) == keys[0]):
            return row
    return None


def _spelling(db, keys):
    return _matching_spelling(_spellings(db, keys), keys)


def match_identities(db, spellings):
    """Resolve each exact spelling and its active merge target in one read, without inferring reverse aliases."""
    pairs = {pair: _spelling_keys(*pair) for pair in dict.fromkeys(spellings)}
    rows = _spellings(db, sorted({key for keys in pairs.values() for key in keys}), merged_names=True)
    result = {}
    for pair, keys in pairs.items():
        found = _matching_spelling(rows, keys)
        result[pair] = {"source_key": (found["merged_into"] or found["source_id"]) if found else None,
                        "merged_institution": found["merged_institution"] if found else None}
    return result


def find_many(db, spellings):
    """Resolve all (institution, department) pairs in one read, including old spellings with a pipe."""
    return {pair: item["source_key"] for pair, item in match_identities(db, spellings).items()}


def find(db, name, department=""):
    """The surviving source id of this spelling without creating one; None without a spelling or a record."""
    found = _spelling(db, _spelling_keys(name, department))
    return (found["merged_into"] or found["source_id"]) if found else None


def link_or_create_tx(db, name, department=""):
    """The source record for this spelling inside a caller's transaction: linked when folded equal, else created."""
    if not db.in_transaction:
        raise RuntimeError("source write outside transaction")
    keys = _spelling_keys(name, department)
    if not keys:
        return None
    # Store the entered spelling. Readers follow merged_into until the merge is undone.
    found = _spelling(db, keys)
    if found is not None:
        return found["source_id"]
    now = time.time()
    try:
        return db.execute("INSERT INTO pharmacy_rx_sources(name,department,fold_key,created_at,updated_at) VALUES(?,?,?,?,?)",
                          (name.strip(), (department or "").strip(), keys[0], now, now)).lastrowid
    except sqlite3.IntegrityError:
        # A concurrent write won the unique key; use its row.
        found = _spelling(db, keys)
        if found is None:
            raise
        return found["source_id"]


def for_office(db, *, patients=None):
    """Source records, unmerged ones first, newest first inside each group.

    When ``patients`` is given (a restricted launch), only sources referenced by
    effective prescriptions of those patients — and their merge targets — are returned."""
    if patients is None:
        return [dict(row) for row in db.execute(
            "SELECT * FROM pharmacy_rx_sources ORDER BY merged_into IS NOT NULL, source_id DESC")]
    if not patients:
        return []
    from pharmacy_prescriptions import EFFECTIVE  # deferred: prescriptions imports this module
    return [dict(row) for row in db.execute(
        "WITH used AS ("
        "  SELECT DISTINCT p.source_id AS sid FROM pharmacy_prescriptions p "
        f"  WHERE p.source_id IS NOT NULL AND {EFFECTIVE} "
        "    AND p.patient_id IN (SELECT value FROM json_each(?))"
        "), visible AS ("
        "  SELECT sid AS source_id FROM used "
        "  UNION SELECT s.merged_into FROM pharmacy_rx_sources s JOIN used u ON s.source_id=u.sid "
        "  WHERE s.merged_into IS NOT NULL"
        ") SELECT s.* FROM pharmacy_rx_sources s JOIN visible v ON s.source_id=v.source_id "
        "ORDER BY s.merged_into IS NOT NULL, s.source_id DESC",
        (json.dumps(sorted(patients)),))]


def for_patient(db, patient_id):
    """The sources one patient's effective prescriptions used, for picking first in the input."""
    from pharmacy_prescriptions import EFFECTIVE  # deferred: prescriptions imports this module
    return [dict(row) for row in db.execute(
        "SELECT DISTINCT s.* FROM pharmacy_prescriptions p JOIN pharmacy_rx_sources a ON p.source_id=a.source_id "
        "JOIN pharmacy_rx_sources s ON s.source_id=coalesce(a.merged_into, a.source_id) "
        f"WHERE p.patient_id=? AND {EFFECTIVE} ORDER BY s.source_id DESC", (patient_id,))]


def _usable_previous(db, items):
    """Check the selected editions, including preparation groups and mixes without an additional seal."""
    from pharmacy_prescriptions import unreadable_course_ids

    instruction_store.attach(db, "prescription", items)
    unreadable = unreadable_course_ids(db, items)
    for item in items:
        item.pop("instructions", None)
    return [item for item in items if item["prescription_id"] not in unreadable]


def previous_for_patient(db, patient_id, *, used=()):
    """Only copyable records can authorize an explicit source at registration."""
    return previous_choices(db, patient_id, used=used)["previous"]


def previous_choices(db, patient_id, *, used=(), regular_on=None, exclude_id=None):
    """Latest usable draft source per institution/department, even beyond the first history page.

    Follow merged sources in the same way as key_of. Unlinked history keeps the recorded spelling.
    Check only the latest edition of each source. Never replace an unusable edition with an older one.
    """
    def key(row):
        return group_key(row["effective_source_id"], row["institution"], row["department"])

    excluded = set()
    if used:
        # A source may have been merged since the last save. Its latest record need
        # not be one of the records used in this sitting. Resolve all of them at once.
        rows = db.execute("""
            SELECT coalesce(s.merged_into,p.source_id) AS effective_source_id,p.institution,p.department
            FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING (source_id)
            WHERE p.patient_id=? AND p.prescription_id IN (SELECT value FROM json_each(?))""",
                          (patient_id, json.dumps(sorted(used)))).fetchall()
        if len(rows) != len(used):
            raise ValueError("not_found")
        excluded = {key(row) for row in rows}
    headers = _previous_headers(db, patient_id, regular_on=regular_on, exclude_id=exclude_id)
    items = [dict(row) for row in headers if not excluded or key(row) not in excluded]
    return _checked_previous(db, patient_id, items, group_key)


def selected_regular(db, patient_id, ids, series_key):
    """処方日と診療科で選定済みの定期を、前回Doと同じ原本・可読性検査に通す。"""
    items = [dict(row) for row in _previous_headers(db, patient_id, regular_ids=ids)]
    return _checked_previous(db, patient_id, items, series_key)


def _previous_headers(db, patient_id, *, regular_on=None, exclude_id=None, regular_ids=None):
    """診療科ごとの最新を選定済みなら、通常の前回Doの順位で別科の候補を落とさない。"""
    from pharmacy_prescriptions import EFFECTIVE

    rank = """row_number() OVER (
        PARTITION BY coalesce(s.merged_into, p.source_id),
                     CASE WHEN p.source_id IS NULL THEN p.institution END,
                     CASE WHEN p.source_id IS NULL THEN p.department END
        ORDER BY p.issued_on DESC, p.prescription_id DESC
    )"""
    condition = "AND p.prescription_kind='regular' AND p.issued_on<=?" if regular_on else ""
    args = (patient_id, regular_on) if regular_on else (patient_id,)
    if regular_ids is not None:
        rank = "1"
        condition += " AND p.prescription_kind='regular' AND p.prescription_id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(regular_ids),)
    if exclude_id is not None:
        # 訂正中の自処方は順位を決める前に除く。直前の処方も同じ可読性検査に通す。
        condition += " AND p.prescription_id<>?"
        args += (exclude_id,)
    return db.execute(f"""
        SELECT patient_id, prescription_id, version, instruction_version, issued_on, dispensed_on,
               institution, department, prescription_kind, effective_source_id, merged_institution, merged_department
        FROM (
          SELECT p.*, coalesce(s.merged_into, p.source_id) AS effective_source_id,
                 target.name AS merged_institution, target.department AS merged_department,
                 {rank} AS rank
          FROM pharmacy_prescriptions p LEFT JOIN pharmacy_rx_sources s USING (source_id)
          LEFT JOIN pharmacy_rx_sources target ON target.source_id=s.merged_into AND target.merged_into IS NULL
          WHERE p.patient_id=? AND {EFFECTIVE} {condition}
        ) latest WHERE rank=1
        ORDER BY issued_on DESC, prescription_id DESC""", args)


def _checked_previous(db, patient_id, items, series_key):
    from pharmacy_prescriptions import course_counts

    # Keep the ordering before checking targets. A sole surviving source is not necessarily
    # the latest prescription, nor was it necessarily the only source to choose from.
    choices = _usable_previous(db, items)
    # 旧形式の剤数は明細を復号して数える。読めない処方を先にまとめて除く。
    fill_basis.attach_previous(db, patient_id, choices, series_key)
    counts = course_counts(db, [item["prescription_id"] for item in choices])
    for item in choices:
        rp_count, drug_count = counts.get(item["prescription_id"], (0, 0))
        item["rp_count"] = rp_count
        item["drug_count"] = drug_count
    result = {"previous": choices}
    if len(choices) < len(items):
        latest_available = choices and choices[0]["prescription_id"] == items[0]["prescription_id"]
        result["previous_omitted"] = "other" if latest_available else "latest"
    return result


def institution_names(db, patient_id):
    """Actual spellings used for this patient, including records predating the source directory."""
    from pharmacy_prescriptions import EFFECTIVE
    return [row[0] for row in db.execute(
        "SELECT institution FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND {EFFECTIVE} AND institution<>'' "
        "GROUP BY institution ORDER BY max(issued_on) DESC, institution", (patient_id,))]


def candidates(db):
    """Deterministic merge candidates: folded-equal after stripping corporate words, or one folded name inside the other."""
    records = for_office(db)
    if len(records) < 2:
        return []
    targets = {row["merged_into"] for row in records if row["merged_into"] is not None}
    words = tuple(search_fold(word) for word in STRIP_WORDS)
    rows = []
    for row in records:
        if row["merged_into"] is not None:
            continue
        name = search_fold(row["name"])
        if not name:
            continue
        stripped = name
        for word in words:
            stripped = stripped.replace(word, "")
        rows.append((row, name, stripped))

    pairs = []
    for (one, a, stripped_a), (other, b, stripped_b) in combinations(rows, 2):
        if a == b and one["department"] != other["department"]:
            continue
        if a in b or b in a or (stripped_a and stripped_a == stripped_b):
            # A source may have many spellings pointing at it, but a spelling only follows one hop.
            source, target = (other, one) if one["source_id"] in targets else (one, other)
            if source["source_id"] not in targets:
                pairs.append({"from": source, "into": target})
    return pairs


def merge_tx(db, from_id, into_id, note, *, expected_version, actor):
    """The checked merge inside a caller's transaction: only the merged_into mark moves, prescriptions are not rewritten."""
    if not db.in_transaction:
        raise RuntimeError("source write outside transaction")
    bad = []
    note = text_field({"note": note}, bad, "note", 200)
    if not note:
        bad.append("note")
    if type(expected_version) is not int:
        bad.append("expected_version")
    if bad:
        raise InvalidFields(bad)
    require_actor(db, actor)
    if not positive(from_id) or not positive(into_id) or from_id == into_id:
        raise InvalidFields(["into"])
    before, target = get(db, from_id), get(db, into_id)
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    if before["merged_into"] is not None:
        raise ValueError("source_merged")
    if target["merged_into"] is not None:
        raise InvalidFields(["into"])  # no chains: the target must be a surviving record
    if db.execute("SELECT 1 FROM pharmacy_rx_sources WHERE merged_into=? LIMIT 1", (from_id,)).fetchone():
        raise InvalidFields(["from"])  # moving a target would also create a second hop
    db.execute("UPDATE pharmacy_rx_sources SET merged_into=?,version=version+1,updated_at=? WHERE source_id=? AND version=?",
               (into_id, time.time(), from_id, expected_version))
    after = get(db, from_id)
    audit(db, actor, "pharmacy.source.merge", from_id, before, {**after, "note": note, "into": into_id})
    return after


def merge(db, from_id, into_id, note, *, expected_version, actor):
    """Merge two spellings of one source; counting treats them as one until unmerged."""
    with transaction(db):
        return merge_tx(db, from_id, into_id, note, expected_version=expected_version, actor=actor)


def unmerge_tx(db, source_id, note, *, expected_version, actor):
    """The checked undo of a merge inside a caller's transaction."""
    if not db.in_transaction:
        raise RuntimeError("source write outside transaction")
    bad = []
    note = text_field({"note": note}, bad, "note", 200)
    if not note:
        bad.append("note")
    if type(expected_version) is not int:
        bad.append("expected_version")
    if bad:
        raise InvalidFields(bad)
    require_actor(db, actor)
    before = get(db, source_id)
    if before["merged_into"] is None:
        raise ValueError("not_found")
    if before["version"] != expected_version:
        raise Conflict("version_conflict")
    db.execute("UPDATE pharmacy_rx_sources SET merged_into=NULL,version=version+1,updated_at=? WHERE source_id=? AND version=?",
               (time.time(), source_id, expected_version))
    after = get(db, source_id)
    audit(db, actor, "pharmacy.source.unmerge", source_id, before, {**after, "note": note})
    return after


def unmerge(db, source_id, note, *, expected_version, actor):
    """Undo a merge; the two spellings count separately again."""
    with transaction(db):
        return unmerge_tx(db, source_id, note, expected_version=expected_version, actor=actor)


def backfill_tx(db, *, actor):
    """Link every prescription with an institution but no source yet; audited with the count. Reads unchanged either way."""
    if not db.in_transaction:
        raise RuntimeError("source write outside transaction")
    require_actor(db, actor)
    linked = 0
    for row in db.execute("SELECT prescription_id, institution, department FROM pharmacy_prescriptions "
                          "WHERE source_id IS NULL AND institution<>''").fetchall():
        source_id = link_or_create_tx(db, row["institution"], row["department"])
        if source_id is not None:
            db.execute("UPDATE pharmacy_prescriptions SET source_id=? WHERE prescription_id=?", (source_id, row["prescription_id"]))
            linked += 1
    audit(db, actor, "pharmacy.source.backfill", 0, None, {"linked": linked})
    return {"linked": linked}


def backfill(db, *, actor):
    """An office operation: link the prescriptions recorded before sources existed."""
    with transaction(db):
        return backfill_tx(db, actor=actor)
