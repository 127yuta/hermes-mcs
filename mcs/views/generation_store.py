"""公開スナップショットの1世代から決まる読取り結果を、最新2世代の間だけスレッドセーフに保持する。

Values derived from one published snapshot alone are kept for at most two generations
(the current one and an in-flight previous one): older generations are dropped. Callers never
keep failed reads, and a value that also depends on the clock or the settings carries that in
its key or its own expiry.
"""
import copy
import hashlib
import json
import os
import threading
import time

from snapshot_access import snapshot_meta

_CACHE = {}
_LOCK = threading.Lock()
_MAX_GENERATIONS = 2
PROJECTION_REUSE_S = 60
PROJECTION_KEPT = 16


def _bucket(generation_id):
    bucket = _CACHE.get(generation_id)
    if bucket is not None:
        return bucket
    while len(_CACHE) >= _MAX_GENERATIONS:
        oldest = next(iter(_CACHE))
        del _CACHE[oldest]
    bucket = {}
    _CACHE[generation_id] = bucket
    return bucket


def store(generation_id):
    """The value store of ``generation_id``; reading beyond ``_MAX_GENERATIONS`` drops the oldest one."""
    with _LOCK:
        return _bucket(generation_id)


def get(generation_id, key, default=None):
    """Read ``key`` of ``generation_id`` under the store lock without evicting other generations."""
    with _LOCK:
        bucket = _CACHE.get(generation_id)
        if bucket is None:
            return default
        return bucket.get(key, default)


def set(generation_id, key, value):
    """Write ``key`` of ``generation_id`` under the store lock and return ``value``."""
    with _LOCK:
        _bucket(generation_id)[key] = value
        return value


def get_or_set(generation_id, key, loader):
    """Return the cached value for ``key`` or compute ``loader()`` outside the lock and store it."""
    with _LOCK:
        bucket = _CACHE.get(generation_id)
        if bucket is not None and key in bucket:
            return bucket[key]
    value = loader()
    with _LOCK:
        bucket = _bucket(generation_id)
        if key in bucket:
            return bucket[key]
        bucket[key] = value
        return value


def set_bounded(generation_id, key, value, *, group, limit):
    """On insertion, evict the oldest tuple keys prefixed with ``group`` to fit a positive integer ``limit``.

    Nonpositive limits disable eviction. Updating a key only moves it to the end.
    """
    with _LOCK:
        bucket = _bucket(generation_id)
        if key in bucket:
            bucket.pop(key)
            bucket[key] = value
            return value
        if limit > 0 and (type(limit) is not int or limit <= len(bucket)):
            # Tuple comparison checks identity before equality, even for NaN.
            group_keys = [name for name in bucket
                          if type(name) is tuple and name and (name[0] is group or name[0] == group)]
            for old in group_keys[:max(0, len(group_keys) + 1 - limit)]:
                bucket.pop(old, None)
        bucket[key] = value
        return value


def update(generation_id, fn):
    """Run ``fn(bucket)`` atomically under the store lock for ``generation_id``."""
    with _LOCK:
        return fn(_bucket(generation_id))


def projection_generation(db, cfg):
    """The shared reuse boundary for published projections. Never reuse a live or witnessed read."""
    if getattr(db, "read_witness", None) is not None:
        return None
    meta = snapshot_meta(db)
    if meta.get("published") is not True or db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
        return None
    # A published file is never written again; its identity keeps a reused result from outliving
    # any change to the file a caller reads.
    path = db.execute("PRAGMA database_list").fetchone()[2]
    try:
        stat = os.stat(path) if path else None
        settings = "none" if cfg is None else hashlib.sha256(json.dumps(
            cfg, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    if stat is None:
        return None
    return (meta["generation_id"], settings, path, stat.st_mtime_ns, stat.st_size)


def projection_key(db, tag, project_id, cfg):
    """Build the per-generation cache key for one patient projection, or None when uncacheable."""
    generation = projection_generation(db, cfg)
    if generation is not None:
        return (generation[0], tag, project_id, *generation[1:])


def reuse_projection(db, tag, project_id, cfg, loader, *, ttl_s=PROJECTION_REUSE_S,
                     limit=PROJECTION_KEPT, now=None):
    """Reuse a published per-patient projection copy for ``ttl_s`` seconds, bounded per ``tag``."""
    clock = time.monotonic if now is None else now
    key = projection_key(db, tag, project_id, cfg)
    if key is not None:
        kept = get(key[0], key)
        if kept is not None and clock() < kept[0]:
            return copy.deepcopy(kept[1])
    result = loader()
    if key is not None:
        try:
            copied = copy.deepcopy(result)
        except (TypeError, copy.Error, RecursionError):
            return result      # not kept: a value that cannot be copied could be changed by a caller
        stored_at = clock()

        def _store(bucket):
            # At most ``limit`` patients are kept per ``tag``, expired ones are dropped, and
            # updating an existing key never counts it twice toward eviction.
            live = []
            expired = []
            for name, entry in list(bucket.items()):
                if type(name) is tuple and name[1:2] == (tag,):
                    if entry[0] <= stored_at:
                        expired.append(name)
                    elif name != key:
                        live.append((entry[0], name))
            for name in expired:
                bucket.pop(name, None)
            live.sort(key=lambda item: item[0])
            for _, name in live[:max(0, len(live) + 1 - limit)]:
                bucket.pop(name, None)
            bucket[key] = (stored_at + ttl_s, copied)

        update(key[0], _store)
    return result
