"""Validate stored values and encode JSON without loading configuration, storage or network code."""
from __future__ import annotations

import hashlib
import json
import math
import re


def text_sha256(text: str) -> str:
    """Hex sha256 of a string's UTF-8 bytes."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(value) -> bytes:
    """Canonical JSON bytes (sorted keys, compact, UTF-8, no NaN/inf) —
    the one serialization every stored payload hash is computed over."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def payload_hash(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def positive(value) -> bool:
    """A positive SQLite rowid-range int (bool excluded)."""
    return type(value) is int and 0 < value < 2**63


def valid_text(value, size, nullable=False):
    return (nullable and value is None) or (
        isinstance(value, str) and 0 < len(value) <= size
        and bool(value.strip()) and "\x00" not in value)


def valid_hash(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def loads_dict(raw) -> dict | None:
    """``json.loads(raw)`` when it yields a dict, else None — for stored
    JSON TEXT columns (not LLM output; that is ``json_object``)."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def unique_pairs(items):
    """``object_pairs_hook`` that rejects a repeated key as ``duplicate_key``."""
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def reject_constant(_):
    """``parse_constant`` hook that rejects NaN/Infinity as ``invalid_number``."""
    raise ValueError("invalid_number")


def _finite_json_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("nonfinite_json_number")
    return result


def strict_json(raw):
    """Parse JSON rejecting duplicate keys and nonfinite numbers, including overflowing floats."""
    # distinct codes from unique_pairs/reject_constant; semantic_candidate keeps its own copy
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def constant(_):
        raise ValueError("nonfinite_json_number")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant, parse_float=_finite_json_float)


def strict_json_object(text, *, max_depth: int) -> dict | None:
    """Read one model answer, counting nested objects and arrays (root is level 1)."""
    if not isinstance(text, str):
        return None
    try:
        value = strict_json(text)
    except (ValueError, RecursionError):
        return None

    # The decoder's recursion limit varies by Python version. Walk only as
    # far as the response schema permits, including fields a caller ignores.
    def fits(node, remaining):
        if not isinstance(node, (dict, list)):
            return True
        children = node.values() if isinstance(node, dict) else node
        return remaining > 0 and all(fits(child, remaining - 1) for child in children)

    return value if isinstance(value, dict) and fits(value, max_depth) else None
