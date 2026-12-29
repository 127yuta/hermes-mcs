"""Invalidate older directory publications across a collection opt-out and restart."""
from pathlib import Path
import stat
import uuid

from member_observations import disable_team
from mcs_util import UnreadableConfig
from safe_io import atomic_write
from snapshot_generation import mark_snapshot_dirty


DEFAULT_ENABLED = True


def enabled(cfg):
    """Apply the directory default only to an omitted choice in readable settings."""
    return (isinstance(cfg, dict) and not isinstance(cfg, UnreadableConfig)
            and cfg.get("care_team_metadata", DEFAULT_ENABLED) is True)


def _marker(path):
    return Path(path).with_name("." + Path(path).name + ".member-epoch")


def _read(path):
    try:
        with _marker(path).open("rb") as handle:
            raw = handle.read(33)
    except FileNotFoundError:
        return None
    if len(raw) != 32 or not all(ch in b"0123456789abcdef" for ch in raw):
        raise OSError("invalid_member_epoch")
    return raw.decode("ascii")


def _epoch(db):
    row = db.execute("SELECT digest FROM member_directory_state WHERE project_id=-2").fetchone()
    return row[0] if row else None


def contact_epoch(db, path):
    """Require a fresh call check after opt-in, opt-out or replacement of the source ledger."""
    from snapshot_access import table_exists
    from mcs_util import payload_hash
    if not table_exists(db, "member_directory_state"):
        return None
    try:
        marker = _read(path)
    except OSError:
        return None
    state = dict(db.execute("SELECT project_id,digest FROM member_directory_state WHERE project_id IN (-1,-2)"))
    if marker != state.get(-2):
        return None
    return payload_hash([state.get(-1), marker])


def matches(db, path):
    """Consult a non-identifying marker only, never open the source ledger from the UI."""
    from snapshot_access import table_exists
    try:
        return table_exists(db, "member_directory_state") and _read(path) == _epoch(db)
    except OSError:
        return False


def invalidate(path):
    """Rotate the non-identifying token before a collection setting changes under the settings lock."""
    marker = uuid.uuid4().hex
    atomic_write(str(_marker(path)), lambda f: f.write(marker), mode=0o600, makedirs=False)
    return marker


def before_settings_save(config_path, was_enabled, cfg):
    """Fence existing publications before either transition under the config lock.

    Never roll back a published marker after a failed save. Readers cannot tell
    whether the new settings became visible before the error.
    """
    if was_enabled == enabled(cfg):
        return
    ledger = Path(config_path).parent / "data" / "ledger.db"
    try:
        directory = ledger.parent.lstat()
    except FileNotFoundError:
        return  # A fresh installation has no publication to invalidate.
    if not stat.S_ISDIR(directory.st_mode):
        raise OSError("invalid_member_directory")
    invalidate(ledger)


def synchronize(db, *, enabled):
    """Publish the invalidation first. A crash between stores leaves older copies ineligible."""
    if db.in_transaction:
        raise RuntimeError("member_epoch_in_transaction")
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if not path:
        return
    marker = _read(path)
    saved = _epoch(db)
    if enabled and saved == marker:
        return
    with db:
        changed = disable_team(db)
        if not changed and saved == marker:
            return
        if (changed and saved == marker) or marker is None:
            marker = invalidate(path)
        db.execute("INSERT INTO member_directory_state(project_id,digest) VALUES(-2,?) "
                   "ON CONFLICT(project_id) DO UPDATE SET digest=excluded.digest", (marker,))
        mark_snapshot_dirty(db)
