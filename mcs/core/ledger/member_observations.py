"""Keep one verified daily comparison per room beside the immutable acquisition records."""

import os
import uuid

from mcs_values import canonical, payload_hash, positive, strict_json
from member_changes import compare, hold_reason
from project_metadata_contract import CARE_TEAM_DIRECTORY_KIND

_DAY = 86400
_VERSION = "members/1"


def _profile_id(alias):
    return f"""CASE WHEN json_valid({alias}.content) THEN CASE
        WHEN json_extract({alias}.content,'$.sender_id_source')='users/self'
        AND json_type({alias}.content,'$.sender_id')='integer'
        AND json_extract({alias}.content,'$.sender_id')>0
        THEN json_extract({alias}.content,'$.sender_id') END END"""


def _trigger_sql():
    # Keep the comparison epoch across ordinary profile refreshes, including a name change.
    triggers = {
        "member_reset": """AFTER DELETE ON member_directory_state WHEN OLD.project_id>0
            BEGIN DELETE FROM member_directory_missing WHERE project_id=OLD.project_id; END""",
        "member_account": f"""AFTER INSERT ON artifacts WHEN NEW.kind='self_profile_v1'
            AND NOT EXISTS (SELECT 1 FROM artifacts a WHERE a.artifact_id=(
              SELECT MAX(artifact_id) FROM artifacts WHERE kind='self_profile_v1'
              AND project_id IS NULL AND message_id IS NULL AND artifact_id<NEW.artifact_id)
              AND {_profile_id('a')}={_profile_id('NEW')})
            BEGIN DELETE FROM member_directory_state WHERE project_id>=0; END""",
        "member_room": """AFTER UPDATE OF project_id,karte_id,project_type,is_archived,fetch_state,fetch_reason
            ON patients WHEN NEW.karte_id IS NOT OLD.karte_id OR NEW.project_id IS NOT OLD.project_id
            OR NEW.project_type IS NOT OLD.project_type OR NEW.is_archived IS NOT OLD.is_archived
            OR COALESCE(NEW.fetch_state='forbidden',0) IS NOT COALESCE(OLD.fetch_state='forbidden',0)
            OR COALESCE(NEW.fetch_reason IN ('forbidden','permission_denied','access_revoked'),0)
               IS NOT COALESCE(OLD.fetch_reason IN ('forbidden','permission_denied','access_revoked'),0)
            BEGIN DELETE FROM member_directory_state WHERE project_id IN (0,OLD.project_id,NEW.project_id); END""",
        "member_remove": """AFTER DELETE ON patients
            BEGIN DELETE FROM member_directory_state WHERE project_id IN (0,OLD.project_id); END""",
        "member_insert": """AFTER INSERT ON patients
            BEGIN DELETE FROM member_directory_state WHERE project_id=NEW.project_id
            OR (project_id=0 AND NEW.project_type IN ('medical','patient') AND NEW.karte_id>0); END""",
        "member_census": """AFTER UPDATE OF patient_name ON patients
            WHEN OLD.patient_name IS NOT NEW.patient_name AND NEW.project_type IN ('medical','patient')
            AND NEW.karte_id>0
            BEGIN DELETE FROM member_directory_state WHERE project_id=0; END""",
    }
    return {name: f"CREATE TRIGGER {name} {body}" for name, body in triggers.items()}


MEMBER_TRIGGER_SQL = _trigger_sql()


def install_tx(db):
    """Invalidate derived comparisons on restoration, re-binding or loss of access."""
    db.execute("""CREATE TABLE IF NOT EXISTS member_directory_state(
        project_id INTEGER PRIMARY KEY, artifact_id INTEGER, content BLOB, digest TEXT) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS member_directory_missing(
        project_id INTEGER, member_id INTEGER, content BLOB NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY(project_id,member_id)) WITHOUT ROWID""")
    installed = dict(db.execute("SELECT lower(name),sql FROM main.sqlite_schema WHERE type='trigger'"))
    reset = False
    for name, sql in MEMBER_TRIGGER_SQL.items():
        if installed.get(name) != sql:
            reset = True
            db.execute(f"DROP TRIGGER IF EXISTS {name}")
            db.execute(sql)
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if path:
        info = os.stat(path)
        source = payload_hash([info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)])
        saved = db.execute("SELECT digest FROM member_directory_state WHERE project_id=-1").fetchone()
        if reset or not saved or saved[0] != source:
            db.execute("DELETE FROM member_directory_state")
            db.execute("INSERT INTO member_directory_state(project_id,digest) VALUES(-1,?)", (source,))
    elif reset:
        db.execute("DELETE FROM member_directory_state")


def disable_team(db):
    """Invalidate derived state only. Caller marks the snapshot dirty in this same transaction."""
    if not db.execute("SELECT 1 FROM member_directory_state WHERE project_id>=0 LIMIT 1").fetchone():
        return False
    return bool(db.execute("DELETE FROM member_directory_state WHERE project_id>=0").rowcount)


def account_generation(account_id):
    return payload_hash([_VERSION, account_id]) if positive(account_id) else None


def _current(db):
    row = db.execute(f"""SELECT {_profile_id('a')} FROM artifacts a WHERE kind='self_profile_v1'
        AND project_id IS NULL AND message_id IS NULL ORDER BY artifact_id DESC LIMIT 1""").fetchone()
    return account_generation(row[0]) if row else None


def _put(db, pid, aid, data):
    db.execute("""INSERT INTO member_directory_state(project_id,artifact_id,content,digest)
        VALUES(?,?,?,?) ON CONFLICT(project_id) DO UPDATE SET artifact_id=excluded.artifact_id,
        content=excluded.content,digest=excluded.digest""", (pid, aid, canonical(data), payload_hash([pid, aid, data])))


def _load(pid, aid, content, digest):
    try:
        data = strict_json(content)
        if isinstance(data, dict) and payload_hash([pid, aid, data]) == digest:
            return data
    except (TypeError, ValueError, RecursionError, OverflowError):
        pass
    return {}


def _state(db, pid, aid):
    row = db.execute("SELECT content,digest FROM member_directory_state WHERE project_id=? AND artifact_id IS ?",
                     (pid, aid)).fetchone()
    return _load(pid, aid, *row) if row else {}


def _evidence(content, digest):
    try:
        record = strict_json(content)
        if isinstance(record, dict) and payload_hash(record) == digest:
            return record
    except (ValueError, TypeError, RecursionError, OverflowError):
        pass
    return None


def _absences(db, pid, rows):
    """Probe only returning IDs, never the history or even the complete set of absentees."""
    if not rows:
        return []
    marks = ",".join("?" for _ in rows)
    return [_load(pid, uid, content, digest) for uid, content, digest in db.execute(
        f"""SELECT member_id,content,digest FROM member_directory_missing
            WHERE project_id=? AND member_id IN ({marks})""", (pid, *(r["id"] for r in rows)))]


def _advance(db, pid, basis, payload):
    changes, paused, contact_versions = compare(basis, payload)
    present = []
    for change in changes:
        uid = change["id"]
        if change["kind"] == "missing":
            db.execute("INSERT INTO member_directory_missing VALUES(?,?,?,?)",
                       (pid, uid, canonical(change), payload_hash([pid, uid, change])))
        else:
            if change["kind"] == "returned" and not change["continued"]:
                db.execute("DELETE FROM member_directory_missing WHERE project_id=? AND member_id=?", (pid, uid))
            present.append(change)
    return present, paused, contact_versions


def _scope(payload):
    return [payload["account_generation"], payload["project_type"], payload["karte_id"]]


def start_tx(db, payload, account_id, prior_id, append):
    """Commit an attempt marker and suspend the previous comparison before any GET."""
    pid = payload["entity_id"]
    generation = account_generation(account_id)
    if generation != _current(db):
        generation = None
    payload.update(acquisition_version=_VERSION, attempt_id=uuid.uuid4().hex, account_generation=generation)
    previous = _state(db, pid, prior_id)
    if previous:
        head = db.execute("SELECT CAST(content AS BLOB) FROM artifacts WHERE artifact_id=?", (prior_id,)).fetchone()
        if not head or _evidence(head[0], previous["evidence"]) is None:
            previous = {}
    if not generation or previous.get("scope") != _scope(payload):
        db.execute("DELETE FROM member_directory_missing WHERE project_id=?", (pid,))
        previous = {}
    elif previous["state"] == "failed":
        previous["last_failed_at"] = previous["attempted_at"]
    claim = append()
    basis = previous.get("basis")
    data = dict(scope=_scope(payload), attempt_id=payload["attempt_id"], attempted_at=payload["attempted_at"],
                state="failed", reason="interrupted", basis=basis, gap=bool(basis),
                previous_at=previous.get("previous_at"), last_failed_at=previous.get("last_failed_at"),
                attempt_finished_at=None, last_complete_at=previous.get("last_complete_at"),
                pending_zero=previous.get("pending_zero", False) if previous.get("state") == "held" else False,
                prior_gap=previous.get("state") in ("failed", "held"), evidence=payload_hash(payload))
    _put(db, pid, claim, data)
    return claim


def revoke_tx(db, pid, claim, finished):
    """Forget this room's basis even if a late refusal cannot be appended to the ledger."""
    data = _state(db, pid, claim)
    if not data:
        return
    db.execute("DELETE FROM member_directory_state WHERE project_id=? AND artifact_id=?", (pid, claim))
    data.update(basis=None, gap=False, pending_zero=False, prior_gap=False, reason="forbidden",
                attempt_finished_at=finished, previous_at=None, last_complete_at=None)
    _put(db, pid, claim, data)


def finish_tx(db, payload, claim, aid):
    """Record a completed attempt only when no scope transition intervened."""
    pid = payload["entity_id"]
    data = _state(db, pid, claim)
    if not data or _current(db) != payload["account_generation"]:
        return
    basis = data["basis"]
    pending = data.pop("pending_zero")
    gap = data.pop("prior_gap")
    data.update(evidence=payload_hash(payload), reason=payload["reason"],
                attempt_finished_at=payload["attempt_finished_at"])
    if not payload["account_generation"]:
        data.update(state="held", reason="account_unverified")
    elif payload["complete"]:
        data["last_complete_at"] = payload["attempted_at"]
        missing = _absences(db, pid, payload["rows"]) if basis else []
        previous = dict(basis, changes=basis["changes"] + missing) if basis else None
        reason = "identity_unknown" if not all(missing) else hold_reason(payload, previous, pending)
        if reason:
            data.update(state="held", reason=reason, pending_zero=reason == "empty_unconfirmed"
                        and payload["explicit_zero"])
        else:
            changes, paused, versions = _advance(db, pid, previous, payload) if previous else ([], [], {})
            basis_id = (basis or {}).get("basis_id") or payload["attempt_id"]
            data.update(state="compared" if basis else "baseline", gap=bool(basis and gap),
                        previous_at=basis["last_success_at"] if basis else None,
                        basis=dict(rows=payload["rows"], last_success_at=payload["attempted_at"],
                                   basis_id=basis_id, changes=changes, paused=paused, contact_versions=versions))
    _put(db, pid, aid, data)


def _advance_sweep(db, prior, generation, started, bindings, walked):
    """Only a committed outcome can complete a room. Repeated visits never count twice."""
    same_scope = (prior.get("generation") == generation and prior["started"] <= started
                  and len(prior["rooms"]) == len(bindings)
                  and all(prior["rooms"].get(key, [])[:2] == value[:2] for key, value in bindings.items()))
    sweep = prior.get("sweep", {}) if same_scope else {}
    if sweep.get("through", 0) > started:
        sweep = {}  # wall clock moved backwards between rounds
    pending = set(sweep.get("pending") or bindings)
    began = sweep["began"] if sweep.get("pending") else started
    through = sweep.get("through", began) if sweep.get("pending") else began
    last = sweep.get("last")
    # The GET budget bounds this lookup even when the directory contains thousands of rooms.
    for pid, aid, raw, digest, evidence in _read_heads(db, list(walked)):
        key = str(pid)
        data = _load(pid, aid, raw, digest)
        end = data.get("attempt_finished_at")
        if (key in pending and data.get("scope") == [generation, *bindings[key][:2]]
                and end is not None and started <= data["attempted_at"] <= end
                and _evidence(evidence, data["evidence"]) is not None):
            pending.remove(key)
            through = max(through, end)
    if not pending:
        last = dict(ended=through, seconds=through - began)
    return dict(began=began, pending=sorted(pending), through=through, last=last)


def record_round_tx(db, account_id, started, rooms, remaining, held, seconds, *, walked):
    """Record a changed deferral even without a GET, without rewriting an idle round."""
    generation = account_generation(account_id)
    if not generation or not rooms or _current(db) != generation:
        return False
    bindings = {str(pid): [kind, kid, (held in ("budget", "deadline") or None)
                           if pid in remaining else False] for pid, (kid, kind) in rooms.items()}
    previous = _state(db, 0, None)
    if (not walked and previous.get("generation") == generation and previous.get("rooms") == bindings
            and 0 <= started - previous["started"] < _DAY):
        return False
    sweep = _advance_sweep(db, previous, generation, started, bindings, walked)
    _put(db, 0, None, dict(generation=generation, started=started, rooms=bindings, seconds=seconds, sweep=sweep))
    return True


def _read_heads(db, ids):
    for start in range(0, len(ids), 400):
        chunk = ids[start:start+400]
        marks = ",".join("?" for _ in chunk)
        yield from db.execute(f"""SELECT p.project_id,a.artifact_id,s.content,s.digest,CAST(a.content AS BLOB)
            FROM patients p JOIN artifacts a ON a.artifact_id=(
                SELECT MAX(h.artifact_id) FROM artifacts h WHERE h.kind=? AND h.project_id=p.project_id
                AND h.message_id IS NULL)
            LEFT JOIN member_directory_state s ON s.project_id=p.project_id AND s.artifact_id=a.artifact_id
            WHERE p.project_id IN ({marks})""", (CARE_TEAM_DIRECTORY_KIND, *chunk))


def _retired_due(content, pid, scope, now):
    """After opt-out the collector still honours the last attempt. Recover only the scheduling boundary."""
    try:
        record = strict_json(content)
        if (not isinstance(record, dict) or record["contract"] != "project-metadata/1"
                or record["scope"] != "project" or record["dataset"] != "care_team"
                or record["scheduled"] is not True or record["names_retained"] is not False
                or record["item_id"] is not None or not positive(record["entity_id"]) or record["entity_id"] != pid
                or record["acquisition_version"] != _VERSION or not positive(record["karte_id"])
                or _scope(record) != scope or record.get("reason") == "forbidden" or record.get("http_status") == 403):
            return None
        attempted = record["attempted_at"]
        if type(attempted) in (int, float) and 0 <= attempted <= now:
            return attempted + _DAY
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError):
        pass
    return None


def verified_heads(db, rooms, *, generation, now, round_info=None):
    """Return current, scope-verified heads only. An invalid head masks all earlier successes."""
    db = getattr(db, "db", db)
    if not rooms or not db.execute(
            "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='member_directory_state'").fetchone():
        return
    actual = _current(db)
    if not actual or generation is not None and actual != generation:
        return
    latest = _state(db, 0, None) if round_info is not None else {}
    scopes = {}
    for pid, room in rooms.items():
        if not (positive(pid) and room["project_id"] == pid and positive(room["karte_id"])
                and room["project_type"] in ("medical", "patient")):
            continue
        scopes[pid] = [actual, room["project_type"], room["karte_id"]]
        if round_info is not None:
            # An authorised room without any acquisition record has never been attempted.
            round_info[pid]["waiting"] = True
        marker = latest.get("rooms", {}).get(str(pid))
        if (marker and latest["generation"] == actual and marker[:2] == scopes[pid][1:]
                and 0 <= now - latest["started"] < _DAY):
            round_info[pid].update(round_at=latest["started"], carryover=marker[2], round_seconds=latest["seconds"])
    last = latest.get("sweep", {}).get("last")
    full_scope = (last and latest["generation"] == actual and last["ended"] <= now
                  and len(rooms) == len(scopes) == len(latest["rooms"])
                  and all(latest["rooms"].get(str(pid), [])[:2] == scope[1:] for pid, scope in scopes.items()))
    # The saved sweep has its own verified scope. The next attempt may still be unfinished.
    if full_scope:
        for pid in scopes:
            round_info[pid]["sweep_seconds"] = last["seconds"]
    for pid, aid, raw, digest, evidence in _read_heads(db, list(scopes)):
        data = _load(pid, aid, raw, digest)
        record = _evidence(evidence, data["evidence"]) if data.get("scope") == scopes[pid] else None
        if round_info is not None:
            # A present but mismatched comparison is not a source of scheduling evidence.
            due = _retired_due(evidence, pid, scopes[pid], now) if raw is None else None
            round_info[pid]["waiting"] = due <= now if due is not None else None
            if due is not None and due > now:
                round_info[pid]["_waiting_due"] = due
        yield pid, data if record is not None else None, record


def read_team(db, rooms, *, now, generation=None):
    """Read verified latest observations for caller-authorized, currently linked rooms only."""
    db = getattr(db, "db", db)
    result = {pid: dict(state="unknown", reason=None, attempt_id=None, attempted_at=None, previous_at=None,
                        last_success_at=None, gap=False, changes=[], rows=[], waiting=None, carryover=None, round_at=None,
                        round_seconds=None, sweep_seconds=None, attempt_finished_at=None, last_failed_at=None, last_complete_at=None,
                        basis_id=None, historical_changes=[], suspended_changes=[])
              for pid in rooms}
    with_history = []
    for pid, data, _ in verified_heads(db, rooms, generation=generation, now=now, round_info=result):
        if not data:
            result[pid]["reason"] = "unverified_head"
            continue
        row = result[pid]
        age = now - data["attempted_at"]
        finished = data["attempt_finished_at"]
        if age < 0 or finished is not None and not data["attempted_at"] <= finished <= now:
            row.update(state="held", reason="clock_changed")
            continue
        row.update({key: data[key] for key in ("state", "reason", "attempt_id", "attempted_at", "gap")})
        row["waiting"] = age >= _DAY
        row["previous_at"] = data.get("previous_at")
        row["attempt_finished_at"] = finished
        row["last_complete_at"] = data["last_complete_at"]
        row["last_failed_at"] = data["attempted_at"] if data["state"] == "failed" else data["last_failed_at"]
        basis = data["basis"]
        if basis:
            row["last_success_at"] = basis["last_success_at"]
            row["basis_id"] = basis.get("basis_id")
            row["contact_versions"] = basis.get("contact_versions", {})
            row["suspended_changes"] = [item["change"] for item in basis.get("paused", ()) if item["change"]]
        if data["state"] in ("baseline", "compared"):
            if age >= _DAY:
                row.update(state="stale", reason="stale")
            else:
                row.update(rows=basis["rows"], changes=basis["changes"])
        if basis and row["reason"] not in ("identity_changed", "identity_unknown"):
            with_history.append(pid)
            if row["state"] in ("failed", "held", "stale"):
                row["historical_changes"] = basis["changes"]
    for start in range(0, len(with_history), 400):
        chunk = with_history[start:start+400]
        marks = ",".join("?" for _ in chunk)
        for pid, uid, content, digest in db.execute(f"""SELECT project_id,member_id,content,digest
                FROM member_directory_missing WHERE project_id IN ({marks}) ORDER BY project_id,member_id""", chunk):
            change = _load(pid, uid, content, digest)
            if change:
                row = result[pid]
                change["continued"] = row["last_success_at"] > change["occurred_at"]
                key = "changes" if row["state"] == "compared" else "historical_changes"
                row[key].append(change)
    return result
