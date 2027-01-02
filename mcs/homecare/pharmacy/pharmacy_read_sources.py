"""処方と調剤資料の読取元。ひとつの資料の有効なキーを、患者をまたいで一度だけ取得する。"""
from __future__ import annotations

import json
import re

from homecare_records import InvalidFields, calendar_date
from homecare_store import Conflict

_KEY = re.compile(r"[0-9a-f]{64}")
_EDITIONS = {"techo": ("02", "03", "04", "05", "06", "07", "08"), "rx": ("11",)}


def check_issue_date(issued_on, dispensed_on):
    """処方の交付日は、同じ資料の調剤日まで。交付日の必須・実在日は処方の通常検査で確かめる。"""
    if dispensed_on is not None and (not calendar_date(dispensed_on) or issued_on > dispensed_on):
        raise InvalidFields(["issued_on"])


def _issue_basis(read, issued_on):
    """日付が一致しただけでは、手帳の調剤日を使う操作をしたとはみなさない。"""
    kind, dispensed = read.get("source_kind"), read["dispensed_on"]
    same = read.get("use_dispensed_on", False)
    if type(same) is not bool or same and (kind != "techo" or issued_on != dispensed):
        raise InvalidFields(["issued_on"])
    check_issue_date(issued_on, dispensed)
    if kind == "techo":
        if not dispensed:
            raise InvalidFields(["read"])
        return "same_as_dispensed" if same else "manual"
    if kind == "rx":
        original = read.get("source_issued_on")
        if not calendar_date(original) or dispensed is not None:
            raise InvalidFields(["read"])
        return "rx_51" if issued_on == original else "corrected"
    return None


def source_fields(read):
    """処方と調剤資料で共通の読取元。由来を記録していなかった旧行の形式と版は補わない。"""
    kind, edition = read.get("source_kind"), read.get("source_version")
    key, version, legacy = read.get("read_key"), read.get("read_key_version"), read.get("legacy_read_key")
    if ((kind, edition) != (None, None) and (not isinstance(kind, str) or edition not in _EDITIONS.get(kind, ()))
            or not isinstance(key, str) or not _KEY.fullmatch(key)
            or (version is not None or legacy is not None) and (
                kind != "rx" or type(version) is not int or version != 2
                or not isinstance(legacy, str) or not _KEY.fullmatch(legacy))):
        raise InvalidFields(["read"])
    return {"read_source_kind": kind, "read_source_version": edition,
            "read_key": key, "read_key_version": version, "legacy_read_key": legacy}


def prescription_fields(read, issued_on):
    """処方を登録する場合だけ、確認した交付日と原本を照合する。"""
    return {**source_fields(read), "dispensed_on": read["dispensed_on"],
            "issued_on_basis": _issue_basis(read, issued_on)}


def _matches(db, requested):
    """Map primary keys to their optional legacy projections in one indexed lookup.

    The old paper has no way to distinguish different new papers with the same projection.
    In either direction an old/new match blocks acquisition. Two new papers compare primary
    keys here; a shared projection alone is for the separate review of possible duplicates.
    """
    return db.execute("""
        WITH wanted AS (SELECT key AS requested,value AS legacy FROM json_each(?))
        SELECT w.requested,s.read_key=w.requested AS exact,s.patient_id,s.released_at,p.prescription_id,p.issued_on,p.version
        FROM wanted w JOIN pharmacy_read_sources s ON s.read_key=w.requested
            OR (s.read_key_version IS NULL AND s.read_key=w.legacy)
            OR (w.legacy IS NULL AND s.legacy_read_key=w.requested)
        LEFT JOIN pharmacy_read_prescriptions b USING(read_source_id)
        LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=b.prescription_id
            AND p.patient_id=s.patient_id AND p.voided_at IS NULL""", (json.dumps(requested),))


def registered(db, keys, *, patient_id, legacy_keys=None):
    """Return active marks and only this patient's released marks. Never disclose a foreign owner."""
    if not keys:
        return {}, set()
    legacy = legacy_keys or {}
    effective, voided = {}, set()
    for row in _matches(db, {key: legacy.get(key) for key in keys}):
        key = row["requested"]
        own = row["patient_id"] == patient_id
        if row["released_at"] is not None:
            if own:
                voided.add(key)
            continue
        # An old paper can match more than one newer edition. Do not pick a prescription arbitrarily.
        if not own or key in effective:
            effective[key] = {"patient_id": None, "shown": None}
        elif not row["exact"]:
            # A legacy projection blocks acquisition in either direction but cannot identify the original paper.
            effective[key] = {"patient_id": patient_id, "shown": None, "legacy_only": True}
        else:
            shown = ({"prescription_id": row["prescription_id"], "issued_on": row["issued_on"]}
                     if row["prescription_id"] is not None else None)
            effective[key] = {"patient_id": patient_id, "shown": shown}
            if shown:
                effective[key]["registered_version"] = row["version"]
    return effective, voided - effective.keys()


def _require_available(db, fields):
    if not db.in_transaction:
        raise RuntimeError("read source outside transaction")
    if any(row["released_at"] is None for row in _matches(db, {fields["read_key"]: fields["legacy_read_key"]})):
        raise Conflict("read_registered")


def acquire_tx(db, patient_id, fields, *, now):
    """Reserve an origin under the caller's write lock. Only a conflict on the active key is a duplicate."""
    _require_available(db, fields)
    row = db.execute("""
        INSERT INTO pharmacy_read_sources(patient_id,read_source_kind,read_source_version,
            read_key,read_key_version,legacy_read_key,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(read_key) WHERE released_at IS NULL DO NOTHING RETURNING read_source_id""",
                     (patient_id, fields["read_source_kind"], fields["read_source_version"], fields["read_key"],
                      fields["read_key_version"], fields["legacy_read_key"], now, now)).fetchone()
    if row is None:
        raise Conflict("read_registered")
    return row[0]


def _set_active_tx(db, row, *, active, now):
    """Release after the last owner is voided, or reacquire before restoring the first."""
    if not db.in_transaction:
        raise RuntimeError("read source outside transaction")
    if row["read_source_id"] is None or (row["released_at"] is None) == active:
        raise Conflict("version_conflict")
    if active:
        _require_available(db, row)
    db.execute("UPDATE pharmacy_read_sources SET released_at=?,updated_at=?,version=version+1 "
               "WHERE read_source_id=?", (None if active else now, now, row["read_source_id"]))


def set_prescription_active_tx(db, prescription_id, *, active, now):
    """The original binding does not move when a dispensing document is linked to a different prescription."""
    if not db.in_transaction:
        raise RuntimeError("read source outside transaction")
    row = db.execute("""
        SELECT s.read_source_id,s.read_key,s.legacy_read_key,s.released_at,d.state,v.prescription_id AS linked
        FROM pharmacy_prescriptions p LEFT JOIN pharmacy_read_prescriptions b USING(prescription_id)
        LEFT JOIN pharmacy_read_sources s ON s.read_source_id=b.read_source_id
            AND s.patient_id=p.patient_id AND s.read_key=p.read_key
        LEFT JOIN pharmacy_dispensing_sources d ON d.read_source_id=s.read_source_id
            AND d.patient_id=p.patient_id AND d.state!='voided'
        LEFT JOIN pharmacy_dispensing_source_versions v ON v.read_source_id=d.read_source_id AND v.version=d.version
        WHERE p.prescription_id=? AND p.read_key IS NOT NULL""", (prescription_id,)).fetchone()
    if row is None:
        return
    if row["state"] is not None:
        if row["released_at"] is not None:
            raise Conflict("version_conflict")
        if active and row["state"] == "linked" and row["linked"] != prescription_id:
            raise Conflict("read_registered")
        return
    _set_active_tx(db, row, active=active, now=now)


def document_key(db, patient_id, read_source_id, *, restoring, prescription_id=None):
    """Check the immutable owner, not a later clinical link. Never expose the key to a client."""
    row = db.execute("""
        SELECT s.read_source_id,s.read_key,s.legacy_read_key,s.released_at,p.prescription_id AS owner
        FROM pharmacy_read_sources s LEFT JOIN pharmacy_read_prescriptions b USING(read_source_id)
        LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=b.prescription_id AND p.patient_id=s.patient_id
            AND p.read_key=s.read_key AND p.voided_at IS NULL
        WHERE s.read_source_id=? AND s.patient_id=? AND s.read_source_kind='techo'""",
                     (read_source_id, patient_id)).fetchone()
    if row is None or row["released_at"] is not None and (not restoring or row["owner"] is not None):
        raise Conflict("version_conflict")
    if prescription_id is not None and row["owner"] not in (None, prescription_id):
        raise Conflict("read_registered")
    if restoring and row["released_at"] is not None:
        _require_available(db, row)
    return row


def set_document_active_tx(db, row, *, active, now):
    """A live original prescription retains the key. Old voided documents may still hold their own key."""
    if row["owner"] is None and (row["released_at"] is None) != active:
        _set_active_tx(db, row, active=active, now=now)


def paper_conflicts(db, key_pairs, *, patient_id):
    """紙の新方式キーと旧互換キーの競合を分類する。他患者の有効行の詳細は開示しない。

    ``key_pairs`` は ``{v2_key: legacy_key}``。有効行（``released_at IS NULL``）に対して
    ``exact_v2``（主キー一致・拒否）、``legacy_row``（旧行との互換キー一致・拒否）、
    ``legacy_projection_only``（別新行と旧投影のみ一致・要選択）を返す。
    """
    return paper_matches(db, key_pairs, patient_id=patient_id)[0]


def paper_matches(db, key_pairs, *, patient_id):
    """競合表示と、同じ旧投影を持つこの患者の比較先を一緒に求める。複数なら表示を伏せても比較先は残す。"""
    if not key_pairs:
        return {}, {}
    if not isinstance(key_pairs, dict):
        raise InvalidFields(["read"])
    for key, legacy in key_pairs.items():
        if (not isinstance(key, str) or not _KEY.fullmatch(key)
                or not isinstance(legacy, str) or not _KEY.fullmatch(legacy)):
            raise InvalidFields(["read"])
    rows = db.execute("""
        WITH wanted AS (SELECT key AS requested, value AS legacy FROM json_each(?))
        SELECT w.requested, s.patient_id, s.read_key, s.read_key_version,
               p.prescription_id, p.issued_on
        FROM wanted w JOIN pharmacy_read_sources s
            ON s.released_at IS NULL AND (
                s.read_key=w.requested
                OR (s.read_key_version IS NULL AND s.read_key=w.legacy)
                OR (s.read_key_version=2 AND s.legacy_read_key=w.legacy AND s.read_key<>w.requested)
            )
        LEFT JOIN pharmacy_read_prescriptions b ON b.read_source_id=s.read_source_id AND s.patient_id=?
        LEFT JOIN pharmacy_prescriptions p ON p.prescription_id=b.prescription_id
            AND p.patient_id=s.patient_id AND p.voided_at IS NULL""", (json.dumps(key_pairs), patient_id))
    rank = {"exact_v2": 3, "legacy_row": 2, "legacy_projection_only": 1}
    found, projected = {}, {}
    for row in rows:
        key = row["requested"]
        if row["read_key"] == key:
            kind = "exact_v2"
        elif row["read_key_version"] is None:
            kind = "legacy_row"
        else:
            kind = "legacy_projection_only"
        own = row["patient_id"] == patient_id
        shown = ({"prescription_id": row["prescription_id"], "issued_on": row["issued_on"]}
                 if own and row["prescription_id"] is not None else None)
        if kind == "legacy_projection_only" and shown:
            projected.setdefault(key, {})[row["prescription_id"]] = row["issued_on"]
        prev = found.get(key)
        if prev is None or rank[kind] > rank[prev["kind"]]:
            found[key] = {
                "kind": kind,
                "blocked": kind in ("exact_v2", "legacy_row"),
                "requires_selection": kind == "legacy_projection_only",
                "own": own,
                "shown": shown,
                "match_count": 1,
            }
        elif rank[kind] == rank[prev["kind"]]:
            prev["match_count"] += 1
            if not own or prev["match_count"] > 1:
                prev["own"] = prev["own"] and own
                prev["shown"] = None
    return found, projected
