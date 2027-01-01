"""薬局1事業所の所属印を既存の台帳で照合する。設定やファイルを開くのは呼び出し元。"""

from datetime import date
import json
import re
import sqlite3
import time


# Plain account_unverified also covers unreadable settings and failed identity checks.
INITIAL_ACCOUNT_WAIT = "account_unverified: initial_setup_pending"
_ERROR = "tenant_database_mismatch"
_LEDGER_KIND = "tenant_binding_v1"
# No module declares this key. It is neither visible nor writable through the settings API.
_HOMECARE_KEY = "internal.tenant_binding_v1"
_STORAGE = {
    "ledger": ("artifacts", "kind", _LEDGER_KIND,
               "content, project_id IS NULL AND message_id IS NULL AND model IS NULL AND meta IS NULL"),
    "homecare": ("homecare_settings", "key", _HOMECARE_KEY,
                 "value_json, module='internal' AND version=1 AND updated_by IS NULL AND updated_at=created_at"),
}


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def valid_industry(value):
    """The shape of an installation-type identifier; the value itself is opaque to the binding.

    The tenant record decides which occupations an installation may register as. The binding only
    ever compares the stored value for equality, so adding an occupation never edits this file."""
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9]{1,30}", value) is not None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError(_ERROR)
    return obj


def _document(raw):
    if not isinstance(raw, str):
        raise ValueError(_ERROR)
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict):
        raise ValueError(_ERROR)
    return obj


def _read(db, kind):
    if not isinstance(kind, str) or kind not in _STORAGE:
        raise ValueError(_ERROR)
    table, column, key, projection = _STORAGE[kind]
    stores = db.execute("SELECT name,type FROM main.sqlite_master "
                        "WHERE name COLLATE NOCASE IN ('artifacts','homecare_settings')").fetchall()
    if not stores:  # Before the corresponding migration.
        return None
    if len(stores) != 1 or tuple(stores[0]) != (table, "table"):
        raise ValueError(_ERROR)
    source = f"FROM main.{table} WHERE {column}=?"
    try:
        rows = db.execute(f"SELECT {projection} AND typeof(created_at) IN ('integer','real') "
                          f"AND created_at>0 {source} LIMIT 2", (key,)).fetchall()
    except sqlite3.OperationalError as error:
        # An early schema can lack columns. It must still prove the binding is absent.
        if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_ERROR:
            raise
        if db.execute(f"SELECT 1 {source} LIMIT 1", (key,)).fetchone() is None:
            return None
        raise ValueError(_ERROR) from None
    if not rows:
        return None
    if len(rows) != 1 or rows[0][1] != 1:
        raise ValueError(_ERROR)
    marker = _document(rows[0][0])
    if (marker.keys() != {"industry", "tenant_id"} or not valid_industry(marker["industry"])
            or not _valid_id(marker["tenant_id"])):
        raise ValueError(_ERROR)
    return marker


def marker(db, kind) -> dict | None:
    """The sole binding document (industry and tenant id), or None when the database is unmarked."""
    try:
        return _read(db, kind)
    except (ValueError, RecursionError):
        raise ValueError(_ERROR) from None


def read(db, kind) -> str | None:
    """Read the sole binding's tenant id. Keep I/O and locking errors distinct from invalid ownership data."""
    found = marker(db, kind)
    return None if found is None else found["tenant_id"]


def require_binding_schema(db, kind):
    """A legacy database must already have the columns needed to store and verify a mark."""
    table, column, _, projection = _STORAGE[kind]
    db.execute(f"SELECT {column},created_at,{projection} FROM main.{table} LIMIT 0")
    if kind == "ledger":
        from ledger_static_contract import STATIC_SOURCE_COLUMNS
        tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
        for name, required in STATIC_SOURCE_COLUMNS.items():
            if name not in tables or not required <= {row[1] for row in db.execute(f'PRAGMA main.table_info("{name}")')}:
                raise ValueError(_ERROR)


def verify(db, kind, tenant_id, industry=None) -> bool:
    """Accept only a valid, existing binding for this tenant, without starting a write.

    With ``industry`` the stored installation type must match as well; the caller passes the
    office record's profession, so the check never names an occupation itself."""
    try:
        found = marker(db, kind)
        return (_valid_id(tenant_id) and found is not None and found["tenant_id"] == tenant_id
                and (industry is None or found["industry"] == industry))
    except (ValueError, sqlite3.Error):
        return False


def _insert_if_absent(db, kind, tenant_id, industry):
    # The existence check runs inside the INSERT, after SQLite has reserved the writer.
    content = json.dumps({"industry": industry, "tenant_id": tenant_id}, separators=(",", ":"))
    now = time.time()
    if kind == "ledger":
        db.execute("INSERT INTO main.artifacts(kind,content,created_at) "
                   "SELECT ?,?,? WHERE NOT EXISTS(SELECT 1 FROM main.artifacts WHERE kind=?)",
                   (_LEDGER_KIND, content, now, _LEDGER_KIND))
    else:
        db.execute("INSERT INTO main.homecare_settings(key,module,value_json,updated_at,created_at) "
                   "SELECT ?,'internal',?,?,? WHERE NOT EXISTS(SELECT 1 FROM main.homecare_settings WHERE key=?)",
                   (_HOMECARE_KEY, content, now, now, _HOMECARE_KEY))


def bind(db, kind, tenant_id, industry) -> None:
    """Bind only at initialization or after the caller's legacy checks. Never replace an existing mark.

    ``industry`` is the office record's installation type; an existing mark with the same tenant id
    but a different type is a mismatch, never a re-stamp."""
    if not _valid_id(tenant_id) or not valid_industry(industry):
        raise ValueError(_ERROR)
    existing = marker(db, kind)
    if existing is not None:
        if existing["tenant_id"] != tenant_id or existing["industry"] != industry:
            raise ValueError(_ERROR)
        return
    # A savepoint owns only this insert, including when a migration already owns the transaction.
    try:
        db.execute("SAVEPOINT tenant_database_bind")
        try:
            _insert_if_absent(db, kind, tenant_id, industry)
            if not verify(db, kind, tenant_id, industry):
                raise ValueError(_ERROR)
            db.execute("RELEASE tenant_database_bind")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK TO tenant_database_bind")
                db.execute("RELEASE tenant_database_bind")
            raise
    except sqlite3.Error:
        raise ValueError(_ERROR) from None


def _empty_semantic_schedule(raw):
    """Recognize only the empty scans written by semantic_reprocess, including a later idle pass."""
    from inference_version import CURRENT_VERSION, VERSION_KEY
    from mcs_util import valid_hash

    def timestamp(obj, key):
        value = obj.pop(key, None) if isinstance(obj, dict) else None
        return type(value) in (int, float) and 0 < value < 1e12

    state = _document(raw)
    if not state or type(state.pop("reprocess_archive_turn", False)) is not bool:
        return False
    if not state:  # Backlog selection before the next maintenance pass.
        return True
    progress = state.pop("inference_reprocess", None)
    if not isinstance(progress, dict):
        return False
    phase = progress.pop("phase", None)
    if phase not in ("verify", "verify_patients", "waiting"):
        return False
    if "inference_reprocess_idle" in state:
        idle = state.pop("inference_reprocess_idle")
        if not timestamp(idle, "since") or not timestamp(idle, "observed_at"):
            return False
        passes = idle.pop("passes", None)
        if type(passes) is not int or not 0 < passes < 2**31 or idle != {"status": phase} or phase == "waiting":
            return False
    day = progress.pop("cap_day", None)
    try:
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            return False
    except ValueError:
        return False
    if (state or not all(valid_hash(progress.pop(k, None)) for k in (
                "execution_generation", "proof_generation", "scope_generation"))
            or not timestamp(progress.get("priority_scan"), "observed_at")):
        return False

    # No cursor, count, per-patient limit or generation counter may indicate earlier work.
    epochs = dict.fromkeys(("analysis_epoch", "intake_hold_epoch", "intake_unstored_epoch",
                            "job_state_epoch", "source_epoch"), 0)
    empty = {VERSION_KEY: CURRENT_VERSION, **epochs, "verify_epochs": epochs,
             "upper": 0, "future_upper": 0, "cursor": 0, "seed_cursor": 0, "counts": {},
             "complete": False, "tail_pending": False, "dirty": False, "cap_total": 0,
             "cap_patients": {}, "cap_resume": {}, "cap_wait_until": None,
             "priority_scan": {"status": "ok", "candidates": 0},
             "remaining_stages": ["patient_context", "rollup", "karte"]}
    if phase != "verify":
        if (not timestamp(progress, "proof_started_at") or not timestamp(progress, "proof_checked_at")
                or not timestamp(progress.get("coverage"), "observed_at")):
            return False
        empty.update(patient_counts={}, patient_cursor=0, patient_upper=0, proof_contract=1,
                     proof_valid_until=None, coverage={**epochs, "upper": 0, "counts": {}})
    if phase == "waiting":
        if not timestamp(progress, "verified_at"):
            return False
        empty.update(waiting_reasons={"messages": {}, "patients": {}}, proof_status="rollup_freshness_unverified",
                     proof_reason="患者集約の現行性を確認できません", remaining_stages=["rollup_freshness_witness"])
    # Compare the JSON types too. Unknown fields, including nonempty hold lists, fail closed.
    return json.dumps(progress, sort_keys=True) == json.dumps(empty, sort_keys=True)


def _startup_jobs_match(db, discovery, last_deep):
    """Only a proven discovery retry may be pending. Maintenance must be global and empty."""
    allowed = {"extract_stale_gc", "semantic_sched"}
    if discovery is not None:
        allowed.add("discovery")
    for kind, state, raw, updated, retry, valid in db.execute(
            "SELECT kind,state,CASE WHEN length(CAST(payload AS BLOB))<=4096 THEN payload END,updated_at,next_try,"
            "job_id>0 AND project_id=0 AND message_id=0 AND parent_id IS NULL AND attempts=0 AND reason_code IS NULL "
            "AND typeof(created_at) IN ('integer','real') AND typeof(updated_at) IN ('integer','real') "
            "AND created_at>0 AND updated_at>=created_at AND updated_at<1e12 AND typeof(next_try) IN ('integer','real') "
            "FROM main.fetch_jobs"):
        if not valid or kind not in allowed:
            return False
        allowed.remove(kind)
        if kind == "discovery":
            # The legacy collector schedules a failed discovery for 30 minutes
            # later and then stamps updated_at (job_defer). A longer deferral
            # cannot be attributed to this pre-login failure.
            if (state != "pending" or raw != "{}" or not discovery[0] <= updated <= discovery[1]
                    or not max(updated, last_deep) < retry <= updated + 30 * 60):
                return False
        elif state != "done" or retry != 0:
            return False
        elif kind == "extract_stale_gc":
            if raw != '{"version":1,"cursor":0,"highwater":0}':
                return False
        elif not _empty_semantic_schedule(raw):
            return False
    return "discovery" not in allowed


def _startup_failures_only(db):
    """Recognize the scheduler's pre-login failures, including its unsent system alerts."""
    failed_ticks = {}
    discovery = None
    last_deep = None
    for run_id, kind, status, error, started, finished, snapshot in db.execute(
            "SELECT run_id,kind,status,error,started_at,finished_at,snapshot_ts FROM main.runs ORDER BY run_id"):
        if (snapshot is not None or type(run_id) is not int or run_id <= 0
                or not isinstance(started, (int, float)) or not isinstance(finished, (int, float))
                or not 0 < started <= finished < 1e12):
            return False
        if kind in ("tick", "deep") and status == "failed" and error == INITIAL_ACCOUNT_WAIT:
            # Stopped before discovery or delivery. No retry or alert belongs to this run.
            continue
        if kind == "tick" and status == "failed" and error in (
                "bootstrap_error: token bootstrap failed: MCSError",
                "bootstrap_error: token bootstrap failed: BootstrapError"):
            failed_ticks[run_id] = error
        elif kind == "deep" and status == "partial":
            # A jobs-only run defers discovery before attempting the profile. Until the
            # retry is due, only the profile failure recurs. Alone it proves nothing.
            if error == "discovery: bootstrap_error; self_profile: MCSError":
                discovery = (started, finished)
            elif discovery is None or error != "self_profile: MCSError":
                return False
            last_deep = started
        else:
            return False

    if not _startup_jobs_match(db, discovery, last_deep):
        return False

    # Alerts are throttled, so not every failure has one. Never accept a patient,
    # orphaned or already delivered event, even when its kind says "run_failed".
    for raw, unsent_failure in db.execute(
            "SELECT payload,kind='run_failed' AND project_id IS NULL AND route='text' "
            "AND state IN ('pending','suppressed') AND attempts=0 AND progress IS NULL "
            "AND accepted_ref IS NULL FROM main.notify_outbox"):
        if not unsent_failure:
            return False
        alert = _document(raw)
        run_id = alert.get("run_id")
        if type(run_id) is not int or run_id not in failed_ticks:
            return False
        if alert != {"run_id": run_id, "detail": failed_ticks.pop(run_id),
                     "stop": {"stage": "unread", "category": "browser"}}:
            return False
    return True


# Only these bookkeeping rows can accompany the separately verified startup work.
# New or legacy business tables must be empty even if their parent rows have gone.
_STARTUP_ROWS = {
    "sqlite_sequence": "seq=0 OR name IN ('runs','artifacts','fetch_jobs','notify_outbox')",
    "messages_fts_data": "id IN (1,10)",  # FTS5 averages and structure, never posting lists.
    "messages_fts_config": "k='version'",
    "ledger_relation_audit": "relation IN ('artifacts','attachments')",
    "ledger_relation_guards": "relation IN ('artifacts','attachments') AND existing_count=0 AND shadow_count=0",
    "ledger_relation_recount": "singleton=1 AND marker='0:None:0'",
    "cloud_usage_guard": "singleton=1 AND verified=1 AND mutations=0",
    "message_acquisition_state": "state_id=1 AND boundary_message_id=0",
    "member_directory_state": (
        "project_id IN (-1,-2) AND artifact_id IS NULL AND content IS NULL AND typeof(digest)='text' "
        "AND length(digest)=CASE project_id WHEN -1 THEN 64 ELSE 32 END "
        "AND length(CAST(digest AS BLOB))=length(digest) AND digest NOT GLOB '*[^0-9a-f]*'"),
    "notification_meta": "singleton=1 AND typeof(notify_dirty)='integer' AND notify_dirty>=0",
    "notify_recovery_state": "singleton=1 AND last_run_at>0 AND last_run_at<1e12",
    "notification_outbox_idempotency_scan": (
        "scan_id=1 AND (last_event_id=0 OR last_event_id IN (SELECT event_id FROM main.notify_outbox))"),
    "notification_task_reminders": (
        "request_id=0 AND stage='baseline' AND event_id IS NULL AND date(due_date,'+0 days')=due_date "
        "AND created_at>0 AND created_at<1e12"),
}


def _empty_context_progress(progress):
    """An empty scan advances the turn, never the activity or patient cursors."""
    import patient_context_schedule

    if not progress or progress.keys() - {"patient_scan", "patient_scan_local"}:
        return False
    initial = patient_context_schedule._bookmark(None)
    for scan in progress.values():
        # The scheduler treats a missing bookmark as a default, but never stores null.
        if not isinstance(scan, dict):
            return False
        bookmark = patient_context_schedule._bookmark(scan)
        if bookmark != {**initial, "turn": bookmark["turn"]}:
            return False
    return True


def _empty_context_counts(report, created):
    """A worker left running during setup can publish its first all-zero status count."""
    from patient_context_status import WORK_COUNTS, valid_work_count_time

    stamp = report.get("computed_at")
    if type(stamp) not in (int, float) or not 0 < stamp < 1e12 or not valid_work_count_time(stamp, created):
        return False
    counts = dict.fromkeys(WORK_COUNTS, 0)
    empty = {"computed_at": stamp, "patients": 0, "counts": counts, "archived": {"patients": 0, **counts}}
    # JSON distinguishes zero from false and 0.0, unlike Python dictionary equality.
    return json.dumps(report, sort_keys=True) == json.dumps(empty, sort_keys=True)


def _startup_artifacts_match(db):
    """Check global housekeeping records only. Each context writer replaces its single current row."""
    from inference_version import CURRENT_VERSION, VERSION_KEY
    from mcs_util import valid_hash

    context = {"patient_context_progress_v1", "patient_context_work_counts_v1"}
    for kind, project, raw, meta, created, valid in db.execute(
            "SELECT kind,project_id,CASE WHEN length(CAST(content AS BLOB))<=4096 THEN content END,"
            "CASE WHEN length(CAST(meta AS BLOB))<=256 THEN meta END,created_at,"
            "typeof(artifact_id)='integer' AND artifact_id>0 AND message_id IS NULL AND model='' "
            "AND typeof(created_at) IN ('integer','real') AND created_at>0 AND created_at<1e12 "
            "FROM main.artifacts"):
        if not valid:
            return False
        if kind == "semantic_policy":
            if project is not None or meta != "{}" or not valid_hash(raw):
                return False
            continue
        if (kind not in context or type(project) is not int or project != 0
                or _document(meta) != {VERSION_KEY: CURRENT_VERSION}):
            return False
        context.remove(kind)
        if kind == "patient_context_progress_v1":
            if not _empty_context_progress(_document(raw)):
                return False
        elif not _empty_context_counts(_document(raw), created):
            return False
    return True


def _collection_history(db):
    """Separate an empty startup ledger from collected data and its optional direct proof."""
    tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    direct = None
    if "artifacts" in tables:
        for row in db.execute("SELECT content FROM main.artifacts WHERE kind='self_profile_v1'"):
            profile = _document(row[0])
            if profile.get("sender_id_source") != "users/self":
                continue
            sender = profile.get("sender_id")
            # Same direct-ID domain as self_identity.normalize_sender_id. Never infer it from a roster.
            if isinstance(sender, str) and re.fullmatch(r"[0-9]{1,19}", sender.strip()):
                sender = int(sender)
            if (type(sender) is not int or not 0 < sender < 2**63
                    or direct is not None and sender != direct):
                raise ValueError(_ERROR)
            direct = sender
    if direct is not None:
        return True, direct

    def populated(table):
        """Look only for rows that initialization cannot explain."""
        if table not in tables:
            return False
        name = table.replace('"', '""')
        allowed = _STARTUP_ROWS.get(table)
        where = f" WHERE ({allowed}) IS NOT 1" if allowed else ""
        return db.execute(f'SELECT 1 FROM main."{name}"{where} LIMIT 1').fetchone() is not None

    # Older ledgers can predate direct self IDs. Their records justify preserving
    # the unregistered state, never assigning the supplied login to their owner.
    if populated("patients") or populated("messages"):
        return True, None

    # SQLite may have analyzed a fresh database. All other populated tables need proof.
    jobs = ("runs", "notify_outbox", "fetch_jobs")
    if any(populated(t) for t in tables - {"patients", "messages", "artifacts", *jobs, "sqlite_stat1", "sqlite_stat4"}):
        raise ValueError(_ERROR)
    if populated("artifacts") and not _startup_artifacts_match(db):
        raise ValueError(_ERROR)
    if any(populated(t) for t in jobs) and not _startup_failures_only(db):
        raise ValueError(_ERROR)
    return False, None


def has_collection(db, account_id):
    """Detect earlier use without deriving a new account setting from ledger content."""
    collected, direct = _collection_history(db)
    if account_id is not None and direct is not None and account_id != direct:
        raise ValueError(_ERROR)
    return collected


def _legacy_account_matches(db, account_id, require_profile):
    collected, direct = _collection_history(db)
    if collected:
        return direct is not None and direct == account_id
    return not require_profile


def check_legacy(db, kind, account_id, *, require_profile=False) -> bool:
    """Check an unbound database. Only the MCS ledger can establish the account for a legacy pair."""
    if account_id is not None and (type(account_id) is not int or not 0 < account_id < 2**63):
        return False
    try:
        return read(db, kind) is None and (kind == "homecare"
                                           or _legacy_account_matches(db, account_id, require_profile))
    except (ValueError, RecursionError, sqlite3.Error):
        return False
