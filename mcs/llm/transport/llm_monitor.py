"""Tenant-local numeric telemetry. No prompts, case IDs, responses or request URLs."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import tempfile
import time

DAY = 86400
COMPARISONS = 60        # comparisons of several models kept, besides the limit in days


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


def _read(kind):
    path = home() / "data" / "llm-monitor" / (kind + ".json")
    try:
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("invalid metrics file")
        with path.open("rb") as stream:
            return json.loads(stream.read(2 * 1024**2))
    except FileNotFoundError:
        return []


@contextmanager
def edit(kind, cutoff):
    folder = home() / "data" / "llm-monitor"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise ValueError("private metrics directory required")
    with (folder / (kind + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = [row for row in _read(kind) if row[0] >= cutoff]
        yield rows
        with tempfile.TemporaryDirectory(dir=folder) as directory:
            path = Path(directory) / "metrics"
            path.write_text(json.dumps(rows[-14000:], allow_nan=False, separators=(",", ":")))
            path.chmod(0o600)
            if path.stat().st_size > 2 * 1024**2:
                raise ValueError("metrics too large")
            path.replace(folder / (kind + ".json"))


def record(settings, model, record):
    key = name(settings, model)
    if not key or not re.fullmatch(r"[a-z0-9_-]{1,40}", key):
        return
    now = int(record["ts"])
    bad = int(record.get("status") != 200 or record.get("finish_reason") != "stop")
    tokens, ms = record.get("predicted_n"), record.get("predicted_ms")
    if bad or not tokens or not ms:
        tokens, ms = 0, 0
    bucket = [now // 3600 * 3600, key]
    with edit("calls", now - 30 * DAY) as rows:
        item = next((row for row in reversed(rows) if row[:2] == bucket), None)
        if item is None:
            item = bucket + [0] * 5
            rows.append(item)
        for index, value in enumerate((1, bad, record["seconds"], tokens, ms), 2):
            item[index] += value


def quality(settings, summary):
    with edit("quality", summary["recorded"] - 90 * DAY) as rows:
        for key in ("qwen", "inkling"):
            row = summary[key]
            rows.append([summary["recorded"], name(settings, settings[key]),
                         *(row.get(k) for k in ("n", "errors", "forbidden", "recall", "precision", "p95"))])


def comparison(entry):
    """Add one published comparison of several models. A run that is already there is not added again.

    It has a file of its own: ``quality`` rows name two fixed sides and are shown as such."""
    with edit("comparisons", int(time.time()) - 90 * DAY) as rows:
        if all(row[1] != entry["run"] for row in rows):
            rows.append([entry["recorded"], entry["run"], entry])
            rows.sort(key=lambda row: row[0])
            del rows[:-COMPARISONS]


def comparisons(now=None):
    """The kept comparisons, newest first."""
    now = int(now or time.time())
    return [row[2] for row in reversed(_read("comparisons")) if row[0] >= now - 90 * DAY]


def sample(now, pressure, swap, report, model):
    queues = report.get("queues") or {}
    counts = [(queues.get(k) or {}).get("pending") for k in ("semantic_jobs", "extract_qc_jobs")]
    valid = (report.get("status") in ("ok", "degraded", "failed")
             and all(type(n) is int and n >= 0 for n in counts))
    with edit("samples", now - 30 * DAY) as rows:
        rows.append([int(now), pressure, swap, sum(counts) if valid else None,
                     report.get("recorded_at") if valid else None, model])


def eta(rows, now=None):
    if not rows:
        return None
    observed, _, _, pending, recorded, active = rows[-1]
    if now is None:
        now = observed
    if (not active or pending is None or not recorded
            or not now - 600 <= observed <= now or not now - 600 <= recorded < observed + 1):
        return None
    # Observation times are truncated to seconds. A report already seen by
    # the previous model is ambiguous even when the switch is in that second.
    first = len(rows) - 1
    while first and rows[first - 1][5] == active:
        first -= 1
    cutoff = now - 3600
    previous = None
    if first:
        cutoff = max(cutoff, rows[first][0])
        previous = rows[first - 1][4]
    unique = {}
    for observed, _, _, n, at, _ in reversed(rows[first:]):
        if (not at or n is None or observed < cutoff or not cutoff <= at < observed + 1
                or at == previous):
            break
        unique.setdefault(at, n)
    if pending == 0 and unique:
        return 0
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
    calls = [r for r in reversed(_read("calls")) if r[0] >= now - 7 * DAY]
    samples = [r for r in _read("samples") if now - 3600 <= r[0] <= now]
    scores = [r for r in reversed(_read("quality")) if r[0] >= now - 90 * DAY][:20]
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
                eta=eta(samples, now) if last and last[5] == active else None,
                suggest=bool(active and active != "qwen" and flags))


def track(body, metric, *, endpoint):
    import llm_switch as sw
    if not sw.manages(endpoint):
        return
    if sw.evaluation_owner.get() or os.environ.get("MCS_SYNTHETIC_EVALUATION") == "1":
        return
    path = sw.ROOT / "profile.json"
    if not os.path.isfile(str(path)):
        return
    settings = sw.read_profile()
    if settings.get("monitor") is True and owner(settings):
        record(settings, body.get("model"), metric)
