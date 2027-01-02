"""訪問の会話を録音することの同意（#1421）。患者ごとに行を足すだけで、最新の行が効く。

録音の同意（``recording``）は人が選び、既定の値は無い。会話は外の事業者へ送らないので、その同意の項目は持たない
（所有者の決定。要るようになったら列を足す）。録音中の仮字幕を説明したか（``live_preview_explained``）は同意する行にだけ持ち、
既定は説明していない（#2093）。取り消しは新しい行で表し、前の行は残す。同意を外す変更（同意→同意しない・取消し）で音声を消すのは
呼出元（``homecare_audio_routes``）が同じ取引で行う。ここは同意の行だけを扱う。
"""
from __future__ import annotations

import time

import homecare_links as links
import homecare_visits as visits
from homecare_records import InvalidFields, calendar_date, require_actor
from homecare_store import Conflict, audit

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


def has_column(db, table, column):
    """Whether this ledger has the column: an older copy is still read, and written to on a rollback, without it."""
    return any(row[1] == column for row in db.execute(f"PRAGMA table_info({table})"))


def live_preview_explained_versions(db, patient_id):
    """The consent versions whose explanation included the provisional text (#2093); none on an older ledger."""
    if not has_column(db, "audio_consents", "live_preview_explained"):
        return frozenset()
    return frozenset(row[0] for row in db.execute(
        "SELECT version FROM audio_consents WHERE patient_id=? AND live_preview_explained=1", (patient_id,)))


def explained_live_scope(db, patient_id):
    """The live uses (``live_preview``, ``live_speaker``) the patient's current explanation is known to cover (#2093).
    Only the latest recording consent counts, and only when it says so: an agreement to record, or a refusal of
    another use, is never read as one. Speakers are shown on the provisional text, so they also need the latest
    speaker-separation consent to say so."""
    holder = recording_consent(db, patient_id)
    if holder is None or holder["version"] not in live_preview_explained_versions(db, patient_id):
        return frozenset()
    import homecare_audio_diarization_store as diarization  # it imports this module
    speaker = diarization.diarization_consent(db, patient_id)
    if speaker is None or speaker["version"] not in diarization.live_speaker_explained_versions(db, patient_id):
        return frozenset({"live_preview"})
    return frozenset({"live_preview", "live_speaker"})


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
    # The new column is named only when true: its default covers the rest, and an older ledger is written as before.
    sql = ("INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,revoked_on,actor,created_at,"
           "live_preview_explained) VALUES(?,?,?,?,?,?,?,?,1)" if row.get("live_preview_explained") else
           "INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,revoked_on,actor,created_at) "
           "VALUES(?,?,?,?,?,?,?,?)")
    consent_id = db.execute(
        sql, (patient_id, version, row["explained_on"], row["recipient"], row["recording"], row.get("revoked_on"), actor,
              time.time())).lastrowid
    # Codes, dates and a yes/no only: who explained it to whom is a fixed category, never free text.
    after = {"patient_id": patient_id, "version": version, "recording": row["recording"],
             "recipient": row["recipient"]}
    if "live_preview_explained" in row:  # only where the screen asked
        after["live_preview_explained"] = row["live_preview_explained"]
    audit(db, actor, "audio_consent.record", consent_id, None, after)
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
    if "live_preview_explained" in values:
        explained = values["live_preview_explained"]
        if type(explained) is not bool or explained and (
                values.get("recording") != "agreed"
                or not has_column(db, "audio_consents", "live_preview_explained")):
            bad.append("live_preview_explained")
    if set(values) - {"explained_on", "recipient", "recording", "live_preview_explained"}:
        bad.append("values")
    if bad:
        raise InvalidFields(sorted(bad))
    current = _expected(db, patient_id, expected_version)
    row = dict(values)  # every key was checked above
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
    had taken back or declined since, nor lets a refused visit be recorded. Inside the caller's transaction, after
    the staff were carried (homecare_sessions.carry_access_ends), so every actor exists.

    An existing patient with no history starts at version zero. Keep the first decline or withdrawal since the
    copy, even if the patient agreed again later. Never import an agreement or replace an existing refusal.
    Read rows by position because ``newer`` may be a plain read-only connection. Return the patients and visits
    carried, with the staff member who acted, for the caller to delete their sound."""
    if not db.in_transaction:
        raise RuntimeError("consent write outside transaction")
    ended = newer.execute(
        "SELECT patient_id,version,explained_on,recipient,recording,revoked_on,actor,created_at FROM audio_consents "
        "WHERE recording<>'agreed' ORDER BY patient_id,version").fetchall()
    patients = []
    for patient_id, version, explained_on, recipient, recording, revoked_on, actor, created_at in ended:
        current = latest(db, patient_id)
        held_version = current["version"] if current else 0
        if version <= held_version or (current is not None and current["recording"] != "agreed"):
            continue
        if current is None and db.execute("SELECT 1 FROM patients WHERE patient_id=?", (patient_id,)).fetchone() is None:
            continue
        if db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
            raise RuntimeError("homecare_consent_actor_missing")  # never leave the consent standing
        db.execute("INSERT INTO audio_consents(patient_id,version,explained_on,recipient,recording,revoked_on,actor,"
                   "created_at) VALUES(?,?,?,?,?,?,?,?)",
                   (patient_id, held_version + 1, explained_on, recipient, recording, revoked_on, actor,
                    created_at))
        patients.append((patient_id, actor))
    visits_carried = []
    for visit_id, patient_id, actor, created_at in newer.execute(
            "SELECT visit_id,patient_id,actor,created_at FROM visit_audio_refusals ORDER BY visit_id"):
        if db.execute("SELECT 1 FROM visit_audio_refusals WHERE visit_id=?", (visit_id,)).fetchone() or \
                db.execute("SELECT 1 FROM visits WHERE visit_id=? AND patient_id=?",
                           (visit_id, patient_id)).fetchone() is None:
            continue  # already refused, or a visit made after the copy (nothing of it is in the copy)
        if db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
            raise RuntimeError("homecare_consent_actor_missing")
        db.execute("INSERT INTO visit_audio_refusals(visit_id,patient_id,actor,created_at) VALUES(?,?,?,?)",
                   (visit_id, patient_id, actor, created_at))
        visits_carried.append((visit_id, actor))
    return patients, visits_carried


def carry_meeting_refusals(db, newer):
    """Copy conference recording refusals recorded since the restored snapshot (``db``) from ``newer`` so an update
    rollback never re-enables recording for a refused conference. Returns ``[(meeting_id, actor), ...]``."""
    if not db.in_transaction:
        raise RuntimeError("consent write outside transaction")
    db_tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    newer_tables = {row[0] for row in newer.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "meeting_audio_refusals" not in newer_tables or "patient_meetings" not in db_tables:
        return []
    meetings_carried = []
    for meeting_id, patient_id, actor, created_at in newer.execute(
            "SELECT meeting_id,patient_id,actor,created_at FROM meeting_audio_refusals ORDER BY meeting_id"):
        if db.execute("SELECT 1 FROM patient_meetings WHERE meeting_id=? AND patient_id=?",
                      (meeting_id, patient_id)).fetchone() is None:
            continue
        # 0091 より前の台帳にも会議はある。拒否を残せないまま戻すと、再更新後に録音できてしまう。
        if "meeting_audio_refusals" not in db_tables:
            raise RuntimeError("homecare_meeting_audio_refusal_unsupported")
        if db.execute("SELECT 1 FROM meeting_audio_refusals WHERE meeting_id=?", (meeting_id,)).fetchone():
            continue
        if db.execute("SELECT 1 FROM staff WHERE staff_id=?", (actor,)).fetchone() is None:
            raise RuntimeError("homecare_consent_actor_missing")
        db.execute("INSERT INTO meeting_audio_refusals(meeting_id,patient_id,actor,created_at) VALUES(?,?,?,?)",
                   (meeting_id, patient_id, actor, created_at))
        meetings_carried.append((meeting_id, actor))
    return meetings_carried
