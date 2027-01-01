"""読取り範囲の患者集合を接続ごとの一時表へ載せる。"""
import sqlite3

from mcs_values import payload_hash


def project_table(db: sqlite3.Connection, projects) -> str:
    """A temp table name holding ``projects`` as ``project_id`` rows for this connection.

    The immutable row set is part of the table name, so repeat reads of the same scope do not insert it again.
    Temp tables live outside the read-only snapshot file and vanish with the connection.
    """
    ids = sorted(set(projects))
    if any(type(project) is not int or project <= 0 for project in ids):
        raise ValueError("bad_project_scope")
    name = "scope_projects_" + payload_hash(ids)[:24]
    if db.execute("SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name=?", (name,)).fetchone():
        return "temp." + name
    db.execute("CREATE TEMP TABLE " + name + "(project_id INTEGER PRIMARY KEY)")
    db.executemany("INSERT INTO " + name + "(project_id) VALUES(?)", ((project,) for project in ids))
    return "temp." + name


def channel_table(db: sqlite3.Connection, pairs) -> str:
    """Index the visible medical/patient pairs once per connection and exact set of pairing decisions."""
    rows = sorted(ids for project, ids in pairs.items() if project == ids[0])
    name = "scope_channels_" + payload_hash(rows)[:24]
    if not db.execute("SELECT 1 FROM sqlite_temp_master WHERE type='table' AND name=?", (name,)).fetchone():
        db.execute("CREATE TEMP TABLE " + name + "(medical INTEGER PRIMARY KEY,patient INTEGER NOT NULL UNIQUE)")
        db.executemany("INSERT INTO temp." + name + "(medical,patient) VALUES(?,?)", rows)
    return "temp." + name


def project_filter(db: sqlite3.Connection, projects, column: str = "project_id") -> str:
    """An ``AND <column> IN (...)`` clause limiting a query to ``projects`` via :func:`project_table`."""
    return " AND " + column + " IN (SELECT project_id FROM " + project_table(db, projects) + ")"
