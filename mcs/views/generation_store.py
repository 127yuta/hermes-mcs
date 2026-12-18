"""公開スナップショットの1世代から決まる読取り結果を、最新2世代の間だけスレッドセーフに保持する。

Values derived from one published snapshot alone are kept for at most two generations
(the current one and an in-flight previous one): older generations are dropped. Callers never
keep failed reads, and a value that also depends on the clock or the settings carries that in
its key or its own expiry.
"""
import threading

_CACHE = {}
_LOCK = threading.Lock()
_MAX_GENERATIONS = 2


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
    """Store ``value`` under ``key`` while keeping at most ``limit`` tuple keys prefixed with ``group``."""
    with _LOCK:
        bucket = _bucket(generation_id)
        if key in bucket:
            bucket.pop(key)
            bucket[key] = value
            return value
        if limit > 0:
            group_keys = [name for name in bucket if type(name) is tuple and name[:1] == (group,)]
            for old in group_keys[:max(0, len(group_keys) + 1 - limit)]:
                bucket.pop(old, None)
        bucket[key] = value
        return value


def update(generation_id, fn):
    """Run ``fn(bucket)`` atomically under the store lock for ``generation_id``."""
    with _LOCK:
        return fn(_bucket(generation_id))
