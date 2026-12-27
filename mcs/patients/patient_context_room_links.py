"""Read staff decisions that invalidate a chart's interpretation, without changing its MCS scans."""
from contextlib import closing, contextmanager
from contextvars import ContextVar
import sqlite3
import stat

import homecare_store
import mcs_util


# A patient selection may open many independent ledger readers. Keep only the
# SQLite connection across those reads, never a transaction or a result.
_reader = ContextVar("patient_context_link_reader", default=None)


@contextmanager
def reading():
    """Bound the optional read-only connection's lifetime to one synchronous operation."""
    if _reader.get() is not None:
        yield
        return
    readers = {}
    token = _reader.set(readers)
    try:
        yield
    finally:
        _reader.reset(token)
        if readers:
            readers["db"].close()


def revision(pid):
    """Latest explicit link action for either room of the chart, including an unlink followed by a relink.

    No staff action preserves the old signature. An unreadable database must not be mistaken
    for a site without home care. Only indexed room IDs and monotonic decision IDs are used.
    """
    path = homecare_store.default_path(mcs_util.HOME)
    try:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("patient_context_link_unverified")
        identity = (info.st_dev, info.st_ino)
        readers = _reader.get()
        if readers is None:
            with closing(homecare_store.connect_readonly(path)) as db:
                return _revision(db, pid)
        if not readers:
            readers.update(db=homecare_store.connect_readonly(path), identity=identity)
        if readers["identity"] != identity:
            raise ValueError("patient_context_link_unverified")
        return _revision(readers["db"], pid)
    except (OSError, sqlite3.Error) as exc:
        raise ValueError("patient_context_link_unverified") from exc


def _revision(db, pid):
    import homecare_links
    db.execute("PRAGMA busy_timeout=0")
    db.execute("BEGIN")
    try:
        rooms = (homecare_links._channels(db, projects=(pid,)).get(pid, [pid])
                 if homecare_links._has_channels(db) else [pid])
        heads = homecare_links.room_history_heads(db, projects=rooms)
        return mcs_util.payload_hash(sorted(heads.items())) if heads else None
    finally:
        db.rollback()
