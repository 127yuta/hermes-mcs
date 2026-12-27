"""Measure one patient search at two synthetic scales. No HTTP, external services or live data."""
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mcs"), str(ROOT / "tests/homecare")]
import _mcs_path  # noqa: E402,F401
from evidence_search_kit import read, seed  # noqa: E402

REPEATS = 20


def sample(server, source, query):
    selects = returned = 0
    scans = []
    connect = sqlite3.connect

    def trace(sql):
        nonlocal selects
        if sql.lstrip().upper().startswith(("SELECT", "WITH")):
            selects += 1
            if "FROM pharmacy_visit_records r" in sql or "SELECT m.project_id,m.message_id,m.posted_at_ts" in sql:
                scans.append(sql)

    def count(cursor, values):
        nonlocal returned
        returned += 1
        return sqlite3.Row(cursor, values)

    class Reader(sqlite3.Connection):
        def __setattr__(self, name, value):
            super().__setattr__(name, count if name == "row_factory" and value is sqlite3.Row else value)

    def observe(*args, **kwargs):
        db = connect(*args, **kwargs, factory=Reader)
        db.set_trace_callback(trace)
        return db

    with patch.object(sqlite3, "connect", observe):
        page = read(server, source, q=query, limit=6)
    path = server.snapshot if source == "chat" else server.homecare
    db = connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        plan = [row[3] for sql in scans for row in db.execute("EXPLAIN QUERY PLAN " + sql)]
    finally:
        db.close()
    assert plan and (bool(page["items"]) == (query == "合成薬"))
    return selects, returned, plan, page.get("indexed")


def measure(server, source, query):
    selects, returned, plan, indexed = sample(server, source, query)
    times, sizes = [], []
    for _ in range(REPEATS):
        start = perf_counter()
        result = read(server, source, q=query, limit=6)
        sizes.append(len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()))
        times.append(1000 * (perf_counter() - start))
    print(json.dumps(dict(source=source, matches=query == "合成薬", indexed=indexed, selects=selects,
                          rows_to_python=returned, plan=plan, max_bytes=max(sizes),
                          p95_ms=round(sorted(times)[math.ceil(.95 * REPEATS) - 1], 2)), ensure_ascii=False))


if __name__ == "__main__":
    for records, posts in ((30, 300), (1000, 10000)):
        with tempfile.TemporaryDirectory() as folder:
            server = seed(Path(folder), records=records, posts=posts)
            print(f"records={records}, posts={posts}, repeats={REPEATS}")
            for source in ("records", "chat"):
                for query in ("合成薬", "不在", "合成別名"):
                    measure(server, source, query)
