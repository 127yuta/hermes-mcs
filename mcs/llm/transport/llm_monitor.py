"""Tenant-local numeric telemetry. No prompts, case IDs, responses or request URLs."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import re
import sqlite3
import time

DAY = 86400


def home():
    return Path(os.environ.get("MCS_ROOT", "~/.mcs")).expanduser().resolve()


def owner(settings):
    return Path(settings.get("tenant_home", "~/.mcs")).expanduser().resolve() == home()


def name(settings, model):
    if model and model == settings.get("qwen"):
        return "qwen"
    if model and model == settings.get("inkling"):
        return settings.get("preset", "inkling")
    return None


@contextmanager
def database():
    folder = home() / "data" / "llm-monitor"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise ValueError("private metrics directory required")
    path = folder / "metrics.sqlite3"
    if path.is_symlink():
        raise ValueError("invalid metrics file")
    with closing(sqlite3.connect(path, timeout=0.1)) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS calls(
          hour INTEGER, model TEXT, n INTEGER, bad INTEGER, seconds REAL,
          tokens INTEGER, ms REAL, PRIMARY KEY(hour,model));
        CREATE TABLE IF NOT EXISTS samples(
          at INTEGER PRIMARY KEY, pressure INTEGER, swap INTEGER, pending INTEGER,
          observed INTEGER, model TEXT);
        CREATE TABLE IF NOT EXISTS quality(
          at INTEGER, model TEXT, n INTEGER, errors INTEGER, forbidden INTEGER,
          recall REAL, precision REAL, p95 REAL, PRIMARY KEY(at, model));
        """)
        yield db


def record(settings, model, record):
    key = name(settings, model)
    if not key or not re.fullmatch(r"[a-z0-9_-]{1,40}", key):
        return
    now = int(record["ts"])
    bad = int(record.get("status") != 200 or record.get("finish_reason") != "stop")
    tokens, ms = record.get("predicted_n"), record.get("predicted_ms")
    if bad or not tokens or not ms:
        tokens, ms = 0, 0
    with database() as db:
        db.execute("""INSERT INTO calls VALUES(?,?,1,?,?,?,?)
            ON CONFLICT(hour,model) DO UPDATE SET n=n+1,bad=bad+excluded.bad,
            seconds=seconds+excluded.seconds,tokens=tokens+excluded.tokens,ms=ms+excluded.ms""",
                   (now // 3600 * 3600, key, bad, record["seconds"], tokens, ms))
        db.execute("DELETE FROM calls WHERE hour < ?", (now - 30 * DAY,))


def quality(settings, summary):
    with database() as db:
        for key in ("qwen", "inkling"):
            row = summary[key]
            db.execute("INSERT OR REPLACE INTO quality VALUES(?,?,?,?,?,?,?,?)",
                       (summary["recorded"], name(settings, settings[key]),
                        *(row.get(k) for k in ("n", "errors", "forbidden", "recall", "precision", "p95"))))
        db.execute("DELETE FROM quality WHERE at < ?", (summary["recorded"] - 90 * DAY,))


def sample(now, pressure, swap, report, model):
    queues = report.get("queues") or {}
    counts = [(queues.get(k) or {}).get("pending") for k in ("semantic_jobs", "extract_qc_jobs")]
    valid = (report.get("status") in ("ok", "degraded", "failed")
             and all(type(n) is int and n >= 0 for n in counts))
    with database() as db:
        db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)",
                   (int(now), pressure, swap, sum(counts) if valid else None,
                    report.get("recorded_at") if valid else None, model))
        db.execute("DELETE FROM samples WHERE at < ?", (now - 30 * DAY,))


def eta(rows):
    if not rows or rows[-1][3] is None:
        return None
    if rows[-1][3] == 0:
        return 0
    unique = {}
    for _, _, _, n, at, model in reversed(rows):
        if not at or n is None or not model or model != rows[-1][5]:
            break
        unique[at] = n
    if len(unique) < 3:
        return None
    start, end = min(unique), max(unique)
    drop = unique[start] - unique[end]
    if end - start < 600 or drop <= 0:
        return None
    return round(unique[end] * (end - start) / drop)


def rates(rows):
    n = sum(row[2] for row in rows)
    ms = sum(row[6] for row in rows)
    return dict(n=n, failure=sum(row[3] for row in rows) / n if n else None,
                seconds=sum(row[4] for row in rows) / n if n else None,
                tps=sum(row[5] for row in rows) * 1000 / ms if ms else None)


def snapshot(active, now=None):
    now = int(now or time.time())
    with database() as db:
        calls = db.execute("SELECT * FROM calls WHERE hour>=? ORDER BY hour DESC", (now - 7 * DAY,)).fetchall()
        samples = db.execute("SELECT * FROM samples WHERE at>=? ORDER BY at", (now - 3600,)).fetchall()
        scores = db.execute("SELECT * FROM quality ORDER BY at DESC,model LIMIT 20").fetchall()
    series = [dict(at=row[0], model=row[1], **rates([row])) for row in calls[:48]]
    last = samples[-1] if samples and now - samples[-1][0] <= 600 else None
    delta = None
    if last and last[2] is not None and samples[0][2] is not None and last[0] - samples[0][0] >= 600:
        delta = last[2] - samples[0][2]
    recent = rates([r for r in calls if r[1] == active and r[0] >= now - 3600])
    base = rates([r for r in calls if r[1] == active and r[0] < now - 3600])
    flags = []
    if last and last[1] in (2, 4):
        flags.append("pressure")
    if delta is not None and delta >= 512 * 1024**2:
        flags.append("swap")
    if recent["n"] >= 10 and recent["failure"] >= .1:
        flags.append("errors")
    if (recent["n"] >= 10 and base["n"] >= 30 and recent["tps"] and base["tps"]
            and recent["tps"] < .65 * base["tps"]):
        flags.append("speed")
    return dict(series=series, scores=scores, flags=flags, sampled=last and last[0],
                swap_delta=delta, pressure=last and last[1], pending=last and last[3],
                eta=eta(samples) if last and last[5] == active else None,
                suggest=bool(active and active != "qwen" and flags))


def track(body, metric):
    import llm_switch as sw
    if sw.evaluation_owner.get() or os.environ.get("MCS_SYNTHETIC_EVALUATION") == "1":
        return
    path = sw.ROOT / "profile.json"
    if not os.path.isfile(str(path)):
        return
    settings = sw.read_profile()
    if settings.get("monitor") is True and owner(settings):
        record(settings, body.get("model"), metric)
