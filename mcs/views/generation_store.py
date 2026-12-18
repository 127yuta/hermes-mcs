"""公開スナップショットの1世代から決まる読取り結果を、最新の世代の間だけ保持する。

Values derived from one published snapshot alone are kept for the latest generation read
only: a new generation starts empty. Callers never keep failed reads, and a value that also
depends on the clock or the settings carries that in its key or its own expiry.
"""
import threading

_CACHE = {}
_LOCK = threading.Lock()


def store(generation_id):
    """The value store of ``generation_id``; reading a newer generation drops the older one."""
    with _LOCK:
        if generation_id not in _CACHE:
            _CACHE.clear()
            _CACHE[generation_id] = {}
        return _CACHE[generation_id]
