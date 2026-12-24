"""Deterministic test-file shards for parallel CI pytest processes.

Every shard process lists the same test files and computes the same plan
before collection, then imports the files it runs or cross-checks. The plan balances
recorded per-file seconds with longest-processing-time-first assignment;
files missing from the table weigh the table's median, every file weighs at
least MIN_SECONDS so no shard is left empty while there are files for it, and
an empty table weighs every file the same.
Oversized files listed under "split" go to several shards. Each of them
collects the whole file and keeps its share of the sorted node ids, spread so
that adjacent expensive parameter groups are shared. The plan digest and the
per-file sums let the runner prove that the shards together ran every test of
every planned file once.
Standard library only; loaded by path from the root conftest.py.
"""
import fnmatch
import hashlib
import json
import math
import os
from pathlib import Path
import statistics


# Half the 0.1 s rounding of ci/update_pytest_durations.py.
MIN_SECONDS = 0.05


def parse_spec(text):
    """Return (index, count) for a 1-based "I/N" shard spec, or raise ValueError."""
    index, sep, count = str(text).partition("/")
    if not sep or not index.isdigit() or not count.isdigit():
        raise ValueError(f"--mcs-shard must look like I/N, got {text!r}")
    index, count = int(index), int(count)
    if count < 1 or not 1 <= index <= count:
        raise ValueError(f"--mcs-shard needs 1 <= I <= N, got {text!r}")
    return index, count


def load_durations(path):
    """Return ({file: seconds}, {split files}); a missing or unreadable table is empty."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, OverflowError):
        return {}, set()
    if not isinstance(data, dict):
        return {}, set()
    files = data.get("files", {})
    split = data.get("split", [])
    files = {str(key): seconds for key, seconds in
             ((key, _seconds(value)) for key, value in files.items()) if seconds is not None} \
        if isinstance(files, dict) else {}
    split = {str(name) for name in split} if isinstance(split, list) else set()
    return files, split


def _seconds(value):
    """A finite, non-negative number of seconds, else None (inf, NaN, huge ints, text, bools)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        seconds = float(value)
    except OverflowError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def file_of(nodeid):
    return nodeid.split("::", 1)[0]


def is_test_file(config, path):
    """Match pytest's python_files patterns against file names or paths."""
    if path.suffix != ".py" or not path.is_file():
        return False
    for pattern in config.getini("python_files"):
        pattern = pattern.replace("/", os.sep)
        if os.sep not in pattern:
            if fnmatch.fnmatch(path.name, pattern):
                return True
        else:
            if not os.path.isabs(pattern):
                pattern = "*" + os.sep + pattern
            if fnmatch.fnmatch(str(path), pattern):
                return True
    return False


def nodeid_path(config, path):
    """The file part of the node ids that pytest gives to tests in `path`."""
    return os.path.relpath(path, config.rootpath).replace(os.sep, "/")


def find_test_files(config):
    """Return (prefixes of the directory arguments, files under them, files named by other arguments).

    Nothing is imported: pytest's own ignore hook decides (collect_ignore_glob,
    --ignore, norecursedirs), and the caller later compares the files under the
    directories with those that pytest really came across there."""
    prefixes, found, named, pending = [], set(), set(), []
    for arg in config.args:
        path = config.invocation_params.dir / arg.split("::", 1)[0]
        name = nodeid_path(config, path)
        if path.is_dir():
            prefixes.append("" if name == "." else name + "/")
            pending.append(path)
        else:
            named.add(name)
    while pending:
        for path in pending.pop().iterdir():
            if config.hook.pytest_ignore_collect(collection_path=path, config=config):
                continue
            if path.is_dir():
                pending.append(path)
            elif is_test_file(config, path):
                found.add(nodeid_path(config, path))
    return tuple(prefixes), found, named


def id_sum(ids):
    """Order-independent sum of per-id hashes; shard sums add up to the whole run's sum."""
    total = 0
    for nodeid in ids:
        total += int.from_bytes(hashlib.sha256(nodeid.encode()).digest(), "big")
    return total % (1 << 256)


def plan(files, count, durations=None, split=()):
    """Assign test files to `count` shards (0-based) without collecting them.

    Returns (owners, info). owners is {file: [shard of each chunk]}, one chunk
    unless the file is in `split`; info holds the weight unit, per-shard
    planned load and the heaviest single unit."""
    durations = durations or {}
    names = sorted(set(files))
    if durations:
        unit = "seconds"
        default = statistics.median(durations.values())
        # Recorded 0.0 s (fast files are rounded to 0.1 s) still needs a positive
        # weight, or LPT would stack every such file on the same lightest shard
        # and leave the others empty.
        weight = {name: max(durations.get(name, default), MIN_SECONDS) for name in names}
    else:
        unit = "files"
        weight = dict.fromkeys(names, 1.0)
    target = sum(weight.values()) / count
    units = []   # (weight, file, chunk, chunks)
    for name in names:
        chunks = max(1, min(count, math.ceil(weight[name] / target))) if name in split else 1
        units += [(weight[name] / chunks, name, chunk, chunks) for chunk in range(chunks)]
    units.sort(key=lambda u: (-u[0], u[1], u[2]))
    loads = [0.0] * count
    owners = {name: [] for name in names}
    for size, name, _, _ in units:   # a file's chunks come in order
        shard = min(range(count), key=lambda i: (loads[i], i))
        loads[shard] += size
        owners[name].append(shard)
    heaviest = max(units, key=lambda u: (u[0], u[1]), default=None)
    info = {
        "unit": unit,
        "planned": [round(load, 3) for load in loads],
        "target": round(target, 3),
        "heaviest": None if heaviest is None else
        {"file": heaviest[1], "weight": round(heaviest[0], 3), "chunks": heaviest[3]},
    }
    return owners, info


def collectors(owners, count):
    """Also collect each file half a lane away, on a different runner in multi-slice CI."""
    return set(owners) | {(owners[0] + count // 2) % count}


def plan_digest(count, owners):
    return hashlib.sha256(json.dumps([count, owners], sort_keys=True).encode()).hexdigest()


def share(nodeids, owners, shard):
    """The node ids of one file that `shard` (0-based) runs, given the file's owners."""
    # Selection only. The collection hook preserves pytest order within each shard.
    return {nodeid for position, nodeid in enumerate(sorted(nodeids)) if owners[position % len(owners)] == shard}


def report(index, count, owners, info, collected, collect_not_passed):
    """Collection-time report of shard `index` (1-based).

    `collected` maps each file to the node ids that this shard collected from
    it; a file without tests (a skipped module) may be missing."""
    files = {}
    for name, shards in sorted(owners.items()):
        if index - 1 in collectors(shards, count):
            nodeids = collected.get(name, [])
            mine = share(nodeids, shards, index - 1)
            files[name] = {"owners": shards, "total": len(nodeids), "total_sum": format(id_sum(nodeids), "064x"),
                           "selected": len(mine), "selected_sum": format(id_sum(mine), "064x")}
    return {
        "index": index,
        "count": count,
        "plan_digest": plan_digest(count, owners),
        "files_total": len(owners),
        "files": files,
        "selected": sum(entry["selected"] for entry in files.values()),
        "collect_not_passed": collect_not_passed,
        "unit": info["unit"],
        "planned": info["planned"][index - 1],
        "target": info["target"],
        "heaviest": info["heaviest"],
        "finished": False,
    }
