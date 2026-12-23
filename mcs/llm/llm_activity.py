"""Count observed LLM requests without exposing models, free text, errors or identifiers."""
from __future__ import annotations

import sqlite3
import time

import sql_deadline
from stats_math import finite_number

WINDOW = 86400
OUTCOMES = ("responded", "failed", "not_sent", "unknown")


def empty():
    return {**dict.fromkeys(OUTCOMES, 0), "last_at": None, "last_response_at": None}


def record(counts, outcome, at):
    """A transport response does not certify the content or a newly supplied key."""
    counts[outcome] += 1
    if not finite_number(at) or at <= 0:
        return
    counts["last_at"] = max(at, counts["last_at"] or 0)
    if outcome == "responded":
        counts["last_response_at"] = max(at, counts["last_response_at"] or 0)


def local_outcome(status, error):
    if error == "not_sent":
        return "not_sent"
    if type(status) is int and 100 <= status <= 599:
        # Only a final 2xx is a successful response. The client never follows redirects.
        return "responded" if 200 <= status < 300 else "failed"
    return "failed" if error in ("unreachable", "invalid", "transport") else "unknown"


def observed(raw, *, at):
    """Reconstruct only validated counts and timestamps from a stored health block."""
    if not isinstance(raw, dict):
        return None
    out = empty()
    for key in OUTCOMES:
        n = raw.get(key)
        if type(n) is not int or not 0 <= n < 2**53:
            return None
        out[key] = n
    for key, expected in (("last_at", sum(out[k] for k in OUTCOMES)), ("last_response_at", out["responded"])):
        value = raw.get(key)
        if expected:
            if not finite_number(value) or not at - WINDOW <= value < at + 1 or value <= 0:
                return None
            out[key] = value
        elif value is not None:
            return None
    if out["last_response_at"] and out["last_response_at"] > out["last_at"]:
        return None
    return out


def read_metric(db, seconds, measure):
    """One slow section must not turn the others into zero or prevent their display."""
    sql_deadline.stop_at(db, time.monotonic() + seconds, clock=time.monotonic)
    try:
        return measure()
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None
    finally:
        sql_deadline.release(db)
