"""薬局1事業所の所属印を既存の台帳で照合する。設定やファイルを開くのは呼び出し元。"""

import json
import re
import sqlite3
import time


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
    if (marker.keys() != {"industry", "tenant_id"} or marker["industry"] != "pharmacy"
            or not _valid_id(marker["tenant_id"])):
        raise ValueError(_ERROR)
    return marker["tenant_id"]


def read(db, kind) -> str | None:
    """Read the sole binding. Keep I/O and locking errors distinct from invalid ownership data."""
    try:
        return _read(db, kind)
    except (ValueError, RecursionError):
        raise ValueError(_ERROR) from None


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


def verify(db, kind, tenant_id) -> bool:
    """Accept only a valid, existing binding for this tenant, without starting a write."""
    try:
        return _valid_id(tenant_id) and read(db, kind) == tenant_id
    except (ValueError, sqlite3.Error):
        return False


def _insert_if_absent(db, kind, tenant_id):
    # The existence check runs inside the INSERT, after SQLite has reserved the writer.
    content = json.dumps({"industry": "pharmacy", "tenant_id": tenant_id}, separators=(",", ":"))
    now = time.time()
    if kind == "ledger":
        db.execute("INSERT INTO main.artifacts(kind,content,created_at) "
                   "SELECT ?,?,? WHERE NOT EXISTS(SELECT 1 FROM main.artifacts WHERE kind=?)",
                   (_LEDGER_KIND, content, now, _LEDGER_KIND))
    else:
        db.execute("INSERT INTO main.homecare_settings(key,module,value_json,updated_at,created_at) "
                   "SELECT ?,'internal',?,?,? WHERE NOT EXISTS(SELECT 1 FROM main.homecare_settings WHERE key=?)",
                   (_HOMECARE_KEY, content, now, now, _HOMECARE_KEY))


def bind(db, kind, tenant_id) -> None:
    """Bind only at initialization or after the caller's legacy checks. Never replace an existing mark."""
    if not _valid_id(tenant_id):
        raise ValueError(_ERROR)
    existing = read(db, kind)
    if existing is not None:
        if existing != tenant_id:
            raise ValueError(_ERROR)
        return
    # A savepoint owns only this insert, including when a migration already owns the transaction.
    try:
        db.execute("SAVEPOINT tenant_database_bind")
        try:
            _insert_if_absent(db, kind, tenant_id)
            if read(db, kind) != tenant_id:
                raise ValueError(_ERROR)
            db.execute("RELEASE tenant_database_bind")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK TO tenant_database_bind")
                db.execute("RELEASE tenant_database_bind")
            raise
    except sqlite3.Error:
        raise ValueError(_ERROR) from None


def _startup_discovery_matches(db, discovery, last_deep):
    """Only the global retry deferred during the last failed discovery can be pending."""
    if discovery is None:
        return db.execute("SELECT 1 FROM main.fetch_jobs LIMIT 1").fetchone() is None
    jobs = db.execute(
        "SELECT kind='discovery' AND project_id=0 AND message_id=0 AND parent_id IS NULL "
        "AND payload='{}' AND state='pending' AND attempts=0 AND reason_code IS NULL "
        "AND updated_at BETWEEN ? AND ? AND typeof(next_try) IN ('integer','real') "
        "AND next_try>updated_at AND next_try>? "
        "FROM main.fetch_jobs LIMIT 2", (*discovery, last_deep)).fetchall()
    return len(jobs) == 1 and jobs[0][0] == 1


def _startup_failures_only(db):
    """Recognize the scheduler's pre-login failures, including its unsent system alerts."""
    failed_ticks = {}
    discovery = None
    last_deep = None
    for run_id, kind, status, error, started, finished, snapshot in db.execute(
            "SELECT run_id,kind,status,error,started_at,finished_at,snapshot_ts FROM main.runs ORDER BY run_id"):
        if (snapshot is not None or type(run_id) is not int or run_id <= 0
                or not isinstance(started, (int, float)) or not isinstance(finished, (int, float))
                or not 0 < started <= finished):
            return False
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

    if not _startup_discovery_matches(db, discovery, last_deep):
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
        return table in tables and db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone() is not None

    # Older ledgers can predate direct self IDs. Their records justify preserving
    # the unregistered state, never assigning the supplied login to their owner.
    if populated("patients") or populated("messages"):
        return True, None

    # A fresh ledger may have bookkeeping rows, but never acquisition records.
    records = ("artifacts", "attachments", "read_marks", "message_metadata",
               "message_acquisition", "thread_read_marks", "message_revisions", "message_reaction_actors",
               "message_reaction_actor_fetch")
    if any(populated(table) for table in records):
        raise ValueError(_ERROR)
    if populated("runs"):
        if not _startup_failures_only(db):
            raise ValueError(_ERROR)
    elif populated("notify_outbox") or populated("fetch_jobs"):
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
