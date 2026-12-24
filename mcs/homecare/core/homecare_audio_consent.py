"""訪問の会話を録音することの同意（#1421）。患者ごとに行を足すだけで、最新の行が効く。

録音の同意（``recording``）は人が選び、既定の値は無い。会話は外の事業者へ送らないので、その同意の項目は持たない
（所有者の決定。要るようになったら列を足す）。取り消しは新しい行で表し、前の行は残す。同意を外す変更（同意→同意しない・取消し）で音声を消すのは
呼出元（``homecare_audio_routes``）が同じ取引で行う。ここは同意の行だけを扱う。
"""
from __future__ import annotations

import time

import homecare_links as links
import homecare_visits as visits
from homecare_records import InvalidFields, calendar_date, require_actor
from homecare_store import Conflict, audit, transaction

RECIPIENTS = {"self": "本人", "family": "家族", "other": "その他の代理の方"}
DECISIONS = {"agreed": "同意する", "declined": "同意しない"}
_COLUMNS = "consent_id,patient_id,version,explained_on,recipient,recording,revoked_on,actor,created_at"


def latest(db, patient_id):
    """The consent row in effect for the patient, or None when none was ever recorded."""
    row = db.execute(f"SELECT {_COLUMNS} FROM audio_consents WHERE patient_id=? ORDER BY version DESC LIMIT 1",
                     (patient_id,)).fetchone()
    return dict(row) if row is not None else None


def history(db, patient_id):
    """Every consent row of the patient, newest first."""
    return [dict(row) for row in db.execute(
        f"SELECT {_COLUMNS} FROM audio_consents WHERE patient_id=? ORDER BY version DESC", (patient_id,))]
def recording_consent(db, patient_id):
    """The row that allows recording this patient now, or None: only the latest row counts."""
    row = latest(db, patient_id)
    return row if row is not None and row["recording"] == "agreed" else None


def _expected(db, patient_id, expected_version):
    """The version the screen showed must still be the latest; 0 stands for "nothing recorded yet"."""
    current = latest(db, patient_id)
    if type(expected_version) is not int or expected_version != (current["version"] if current else 0):
        raise Conflict("version_conflict")
    return current


def _patient(db, patient_id, allowed):
    if type(patient_id) is not int or patient_id <= 0:
        raise InvalidFields(["patient"])
    links.require_patient_scope(db, patient_id, allowed)
    if db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
        raise ValueError("not_found")


def _insert(db, patient_id, current, row, actor):
    version = (current["version"] if current else 0) + 1
    consent_id = db.execute(
        "INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,revoked_on,actor,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (patient_id, version, row["explained_on"], row["recipient"], row["recording"], row.get("revoked_on"), actor,
         time.time())).lastrowid
    # Codes and dates only: who explained it to whom is a fixed category, never free text.
    audit(db, actor, "audio_consent.record", consent_id, None,
          {"patient_id": patient_id, "version": version, "recording": row["recording"], "recipient": row["recipient"]})
    return dict(db.execute(f"SELECT {_COLUMNS} FROM audio_consents WHERE consent_id=?", (consent_id,)).fetchone())


def record_tx(db, patient_id, values, *, expected_version, actor, allowed=None):
    """Record what was explained and decided; ``(new row, previous row)``. Nothing is chosen for the person."""
    if not db.in_transaction:
        raise RuntimeError("consent write outside transaction")
    require_actor(db, actor)
    _patient(db, patient_id, allowed)
    if not isinstance(values, dict):
        raise InvalidFields(["values"])
    bad = []
    explained_on = values.get("explained_on")
    if not calendar_date(explained_on) or explained_on > visits.site_today():
        bad.append("explained_on")
    # A list or a mapping is refused as a wrong value, never looked up (it cannot be a key of the choices).
    for field, choices in (("recipient", RECIPIENTS), ("recording", DECISIONS)):
        if not isinstance(values.get(field), str) or values[field] not in choices:
            bad.append(field)
    if set(values) - {"explained_on", "recipient", "recording"}:
        bad.append("values")
    if bad:
        raise InvalidFields(sorted(bad))
    current = _expected(db, patient_id, expected_version)
    row = {"explained_on": explained_on, "recipient": values["recipient"], "recording": values["recording"]}
    return _insert(db, patient_id, current, row, actor), current


def revoke_tx(db, patient_id, *, revoked_on, expected_version, actor, allowed=None):
    """Withdraw a recording consent; ``(new row, previous row)``. The earlier rows stay as they were."""
    if not db.in_transaction:
        raise RuntimeError("consent write outside transaction")
    require_actor(db, actor)
    _patient(db, patient_id, allowed)
    if not calendar_date(revoked_on) or revoked_on > visits.site_today():
        raise InvalidFields(["revoked_on"])
    current = _expected(db, patient_id, expected_version)
    if current is None or current["recording"] != "agreed":
        raise Conflict("already_ended")
    if revoked_on < current["explained_on"]:
        raise InvalidFields(["revoked_on"])  # taken back before it was explained
    row = {"explained_on": current["explained_on"], "recipient": current["recipient"], "recording": "revoked",
           "revoked_on": revoked_on}
    return _insert(db, patient_id, current, row, actor), current


def carry_withdrawals(db, newer):
    """Going back to an older copy of the ledger (an update's rollback) never gives back a consent that ``newer``
    had taken back or declined since, nor a visit's refusal. Each is carried as a new row of the older copy, with
    the date and the staff member of the original. ``db`` may be of a form without the recording tables."""
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    newer_tables = {row[0] for row in newer.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"audio_consents", "visit_audio_refusals"} <= tables & newer_tables:
        return
    ended = newer.execute(
        f"SELECT {_COLUMNS} FROM audio_consents c WHERE recording<>'agreed' AND version=(SELECT max(version) "
        "FROM audio_consents WHERE patient_id=c.patient_id)").fetchall()
    refusals = newer.execute("SELECT visit_id,patient_id,actor,created_at FROM visit_audio_refusals").fetchall()
    with transaction(db):
        for row in ended:
            current = latest(db, row["patient_id"])
            if current is None or current["recording"] != "agreed" or db.execute(
                    "SELECT 1 FROM staff WHERE staff_id=?", (row["actor"],)).fetchone() is None:
                continue
            db.execute(
                "INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,revoked_on,actor,"
                "created_at) VALUES(?,?,?,?,?,?,?,?)",
                (row["patient_id"], current["version"] + 1, row["explained_on"], row["recipient"], row["recording"],
                 row["revoked_on"], row["actor"], row["created_at"]))
        db.executemany(
            "INSERT OR IGNORE INTO visit_audio_refusals(visit_id,patient_id,actor,created_at) SELECT ?,?,?,? "
            "WHERE EXISTS (SELECT 1 FROM visits WHERE visit_id=? AND patient_id=?) "
            "AND EXISTS (SELECT 1 FROM staff WHERE staff_id=?)",
            [(r["visit_id"], r["patient_id"], r["actor"], r["created_at"], r["visit_id"], r["patient_id"], r["actor"])
             for r in refusals])
