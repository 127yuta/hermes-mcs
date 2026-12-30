"""Verify home-care attachment bytes for storage, backup, restoration and viewing."""
import hashlib

from mcs_values import valid_hash
from safe_io import read_regular_nofollow

MAX_SIZE = 10 * 1024 * 1024


def read_verified(root, digest, size):
    """Return only a regular file matching the recorded name, size and SHA-256."""
    if not valid_hash(digest) or type(size) is not int or not 0 <= size <= MAX_SIZE:
        raise ValueError("file_missing")
    try:
        content = read_regular_nofollow(root / digest, size, ValueError)
    except (OSError, ValueError):
        raise ValueError("file_missing") from None
    if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("file_missing")
    return content
