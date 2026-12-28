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
    except sqlite3.OperationalError:
        # An early schema can lack columns. It must still prove the binding is absent.
        if db.execute(f"SELECT 1 {source} LIMIT 1", (key,)).fetchone() is None:
            return None
        raise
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
    """Return the sole binding, None if absent, or a fixed error for an ambiguous or unreadable store."""
    try:
        return _read(db, kind)
    except (ValueError, RecursionError, sqlite3.Error):
        raise ValueError(_ERROR) from None


def verify(db, kind, tenant_id) -> bool:
    """Accept only a valid, existing binding for this tenant, without starting a write."""
    try:
        return _valid_id(tenant_id) and read(db, kind) == tenant_id
    except ValueError:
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


def _legacy_account_matches(db, account_id, require_profile):
    tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    matched = False
    if "artifacts" in tables:
        for row in db.execute("SELECT content FROM main.artifacts WHERE kind='self_profile_v1'"):
            profile = _document(row[0])
            if profile.get("sender_id_source") != "users/self":
                continue
            sender = profile.get("sender_id")
            # Same direct-ID domain as self_identity.normalize_sender_id. Never infer it from a roster.
            if isinstance(sender, str) and re.fullmatch(r"[0-9]{1,19}", sender.strip()):
                sender = int(sender)
            if type(sender) is not int or sender != account_id:
                return False
            matched = True
    if matched:
        return True
    if require_profile:
        return False
    # A fresh ledger has schema and bookkeeping rows, but no acquisition records.
    for table in ("runs", "patients", "messages", "artifacts", "attachments", "notify_outbox",
                  "read_marks", "fetch_jobs", "message_metadata"):
        if table in tables and db.execute(f"SELECT 1 FROM main.{table} LIMIT 1").fetchone():
            return False
    return True


def check_legacy(db, kind, account_id, *, require_profile=False) -> bool:
    """Check an unbound database. Only the MCS ledger can establish the account for a legacy pair."""
    if account_id is not None and (type(account_id) is not int or not 0 < account_id < 2**63):
        return False
    try:
        return read(db, kind) is None and (kind == "homecare"
                                           or _legacy_account_matches(db, account_id, require_profile))
    except (ValueError, RecursionError, sqlite3.Error):
        return False
