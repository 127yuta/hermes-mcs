"""Shared GitHub API rate-limit detection and safe deferral helpers for CI controllers."""
from __future__ import annotations

import json
import os
import re
import sys

RATE_LIMIT_DEFERRED = "rate_limit_deferred"
DEFAULT_MIN_REMAINING = 50
_RATE_LIMIT_PHRASES = (
    "api rate limit exceeded",
    "secondary rate limit",
    "abuse detection",
    "rate limit exhausted",
    "rate_limit_deferred",
    "exceeded a secondary rate limit",
)
_HTTP_STATUS = re.compile(r"\bHTTP\s+(\d{3})\b", re.IGNORECASE)


class RateLimitDeferred(RuntimeError):
    """Signal that GitHub API quota is exhausted or below the safety floor."""

    def __init__(self, reason: str, *, remaining: int | None = None,
                 reset_at: int | None = None, retry_after: int | None = None,
                 status: int | None = None):
        super().__init__(reason)
        self.reason = reason
        self.remaining = remaining
        self.reset_at = reset_at
        self.retry_after = retry_after
        self.status = status


def min_remaining_threshold(default: int = DEFAULT_MIN_REMAINING) -> int:
    """Read the minimum remaining GitHub REST core quota from environment or use the default."""
    raw = os.environ.get("GH_RATE_LIMIT_MIN_REMAINING", "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(0, value)


def _header_int(headers, name: str) -> int | None:
    if headers is None:
        return None
    raw = headers.get(name) if hasattr(headers, "get") else None
    if raw is None and hasattr(headers, "items"):
        lowered = name.lower()
        for key, value in headers.items():
            if str(key).lower() == lowered:
                raw = value
                break
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        return None


def rate_limit_headers(headers) -> tuple[int | None, int | None, int | None]:
    """Extract (remaining, reset_at, retry_after) integer values from HTTP response headers."""
    return (
        _header_int(headers, "X-RateLimit-Remaining"),
        _header_int(headers, "X-RateLimit-Reset"),
        _header_int(headers, "Retry-After"),
    )


def parse_rate_limit_payload(payload) -> tuple[int | None, int | None]:
    """Extract (remaining, reset_at) from a GitHub /rate_limit response body."""
    if not isinstance(payload, dict):
        return None, None
    core = ((payload.get("resources") or {}).get("core")
            if isinstance(payload.get("resources"), dict) else None)
    if not isinstance(core, dict):
        core = payload.get("rate") if isinstance(payload.get("rate"), dict) else None
    if not isinstance(core, dict):
        return None, None
    remaining = core.get("remaining")
    reset_at = core.get("reset")
    return (
        remaining if isinstance(remaining, int) and not isinstance(remaining, bool) else None,
        reset_at if isinstance(reset_at, int) and not isinstance(reset_at, bool) else None,
    )


def is_rate_limit_error(exc_or_text, *, status: int | None = None, headers=None) -> bool:
    """Return True when an exception, status, or response indicates GitHub rate limiting."""
    if isinstance(exc_or_text, RateLimitDeferred):
        return True
    if status is None:
        status = getattr(exc_or_text, "status", None)
    if headers is None:
        headers = getattr(exc_or_text, "headers", None)
    remaining, _, retry_after = rate_limit_headers(headers)
    if status in (403, 429):
        if remaining == 0 or retry_after is not None:
            return True
    text = str(exc_or_text or "")
    lowered = text.lower()
    if any(phrase in lowered for phrase in _RATE_LIMIT_PHRASES):
        return True
    if status is None:
        match = _HTTP_STATUS.search(text)
        if match:
            status = int(match.group(1))
    if status == 429:
        return True
    if status == 403 and "rate limit" in lowered:
        return True
    return False


def check_remaining_quota(remaining: int | None, *, threshold: int | None = None,
                          reset_at: int | None = None) -> RateLimitDeferred | None:
    """Return a RateLimitDeferred error if remaining quota is at or below threshold."""
    if remaining is None:
        return None
    floor = min_remaining_threshold() if threshold is None else max(0, threshold)
    if remaining <= floor:
        return RateLimitDeferred(
            f"GitHub API rate limit remaining ({remaining}) <= threshold ({floor})",
            remaining=remaining,
            reset_at=reset_at,
        )
    return None


def deferred_result(source: str, reason: str, *, remaining: int | None = None,
                    reset_at: int | None = None, retry_after: int | None = None,
                    extra: dict | None = None) -> dict:
    """Build a structured deferral payload so callers and logs record why a pass was skipped."""
    payload = {
        "state": RATE_LIMIT_DEFERRED,
        "deferred": True,
        "source": source,
        "reason": str(reason),
        "action": "defer_to_next_schedule",
    }
    if remaining is not None:
        payload["remaining"] = remaining
    if reset_at is not None:
        payload["reset_at"] = reset_at
    if retry_after is not None:
        payload["retry_after"] = retry_after
    if extra:
        payload.update(extra)
    return payload


def log_deferred(source: str, reason: str, *, remaining: int | None = None,
                 reset_at: int | None = None, retry_after: int | None = None,
                 stream=None) -> None:
    """Write a clear, machine-greppable deferral log line to stderr."""
    target = sys.stderr if stream is None else stream
    details = [f"source={source}", f"reason={reason}"]
    if remaining is not None:
        details.append(f"remaining={remaining}")
    if reset_at is not None:
        details.append(f"reset_at={reset_at}")
    if retry_after is not None:
        details.append(f"retry_after={retry_after}")
    print(f"{RATE_LIMIT_DEFERRED} (次回定期実行へ見送り): " + ", ".join(details), file=target)


def check_api_quota(api, *, threshold: int | None = None) -> None:
    """Raise RateLimitDeferred if an API client reports remaining quota at or below threshold."""
    if api is None:
        return
    check_method = getattr(api, "check_rate_limit", None)
    if callable(check_method):
        check_method(threshold=threshold)
        return
    remaining = getattr(api, "rate_limit_remaining", None)
    reset_at = getattr(api, "rate_limit_reset", None)
    deferred = check_remaining_quota(remaining, threshold=threshold, reset_at=reset_at)
    if deferred is not None:
        raise deferred


def format_deferred_json(payload: dict) -> str:
    """Serialize a deferral payload deterministically."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)
