"""Review and save one cloud LLM credential on this installation, with no secret in a receipt."""
from __future__ import annotations

from dataclasses import dataclass
import re
import secrets
import threading
import time

import access_log
import api_key_setup
import cloud_policy
import external_transfer
import local_chat_llm
import local_chat_models
import mcs_util
import setup_config_snapshot

PREVIEW = "api/ops/llm.key.preview"
SAVE = "api/ops/llm.key.save"
RESULT = "api/ops/llm.key.result"
ROUTES = frozenset((PREVIEW, SAVE, RESULT))
REVIEW_S = 600
_STORAGE_ERRORS = (OSError, ValueError, TypeError, OverflowError, RecursionError, KeyError)


@dataclass(repr=False)
class _Review:
    owner: str
    provider: str
    reason: str
    expires: float
    present: frozenset[str]
    settings: str
    base: tuple
    jev_override: bool | None = None
    state: str = "pending"


class Reviews:
    """Single-use, session-bound confirmations. A lost response can be checked without another write."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items = {}

    def issue(self, review):
        now = time.monotonic()
        with self._lock:
            self._items = {token: item for token, item in self._items.items() if item.expires > now}
            if len(self._items) >= 64:
                return None
            token = secrets.token_urlsafe(32)
            self._items[token] = review
            return token

    def lookup(self, token, owner, provider, *, claim=False):
        with self._lock:
            item = self._items.get(token) if isinstance(token, str) else None
            if (item is None or item.expires <= time.monotonic()
                    or item.owner != owner or item.provider != provider):
                return None
            if not claim:
                return item.state
            if item.state != "pending":
                return None
            item.state = "saving"
            return item

    def finish(self, item, state):
        with self._lock:
            item.state = state
            item.base = ()
            item.settings = ""


def _owner(handler):
    return mcs_util.payload_hash([local_chat_models.actor_of(handler), handler._csrf_token()])


def _audit(handler, root, provider, action, outcome):
    """Only actor, provider and fixed action/result codes. Refuse a write without the intent record."""
    if handler.server.tailnet_host:
        return handler._audit(action, "cloud_key", channel=provider, outcome=outcome)
    try:
        access_log.record(root / "data", via="local_chat", actor="local", op=action, kind="cloud_key",
                          channel=provider, outcome=outcome)
    except (access_log.AccessLogError, OSError, ValueError):
        return False
    return True


def _configuration(root, present, jev_override=None):
    """Bind the same trusted config, facility review and proposed post-save routes at every check."""
    path = root / "config.json"
    common, stamp = setup_config_snapshot._credential_config_snapshot(path)
    review = external_transfer.status(root)
    # Adding a secondary credential need not make it the primary service. Compose split
    # profiles for the provider that would actually be chosen after this change.
    selected = cloud_policy.select_settings(common, present.__contains__, lambda: review)[0]
    cfg = mcs_util.load_config_checked(path, provider=selected["provider"], wait=False)
    policy = local_chat_llm.destinations(root, cfg, present, review, time.time(), jev_override=jev_override)
    if policy is None or review.get("state") == "unreadable":
        raise ValueError("config_unreadable")
    # The digest and file identities stay in this process. Neither settings nor the key are echoed.
    return policy, mcs_util.payload_hash([common, stamp[:4], cfg, review, policy])


def _preview(handler, root, provider, enabled=None):
    if not _audit(handler, root, provider, "view", "ok"):
        return handler._error(503, "audit_unavailable")
    try:
        base = api_key_setup.edit_base(root / ".env")
    except _STORAGE_ERRORS:
        return handler._error(409, "key_storage_unavailable")
    keys = local_chat_llm.key_states(root)
    switches, other_uses = local_chat_llm.switches(root, keys)
    if switches[provider] is None:
        return handler._error(409, "key_storage_unavailable")
    previous = other_uses.get(provider)
    if enabled is None:
        reason = {"missing": "register", "saved": "replace", "invalid": "repair"}[keys[provider]]
    else:
        if enabled and (keys[provider] != "saved" or switches[provider]):
            return handler._error(409, "review_changed")
        if not enabled and not (switches[provider] or previous):
            return handler._error(409, "review_changed")
        reason = "enable" if enabled else "disable"
        switches[provider] = enabled
    if reason != "replace":
        other_uses.pop(provider, None)
    present = local_chat_llm.active_cloud_keys({**keys, provider: "saved"}, switches)
    jev_override = switches[provider] if provider == "jev" and reason != "replace" else None
    try:
        policy, digest = _configuration(root, present, jev_override)
        if base != api_key_setup.edit_base(root / ".env"):
            return handler._error(409, "review_changed")
    except _STORAGE_ERRORS:
        return handler._error(409, "key_config_unavailable")
    token = handler.server.llm_key_reviews.issue(_Review(
        _owner(handler), provider, reason, time.monotonic() + REVIEW_S, present, digest, base, jev_override))
    if token is None:
        return handler._error(429, "review_busy")
    preview = {"provider": provider, "reason": reason, "ticket": token,
               "current": keys[provider], "enabled": switches[provider], "policy": policy}
    if previous or other_uses:
        preview.update(previous=previous, other_uses=other_uses)
    return handler._json(200, preview)


def _entry_valid(key, value):
    # Jev has no documented prefix here. Reject known cloud formats and unsafe dotenv values.
    return (isinstance(value, str) and 0 < len(value) <= 4096
            and not (key == "TYPESAFE_API_KEY" and value.startswith("sk-"))
            and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", value) is not None
            and not api_key_setup.malformed_key(value) and api_key_setup._format_warning(key, value) is None)


def _result(handler, provider, state):
    return handler._json(200, {"ok": True, "provider": provider, "state": state})


def _save(handler, root, body, key):
    provider = body["provider"]
    switching = body["reason"] in ("enable", "disable")
    value = body.pop("api_key", None)
    if body["confirm_human"] is not True:
        return handler._error(400, "confirmation_required")
    if not switching and not _entry_valid(key, value):
        return handler._error(400, "key_format")
    reviews = handler.server.llm_key_reviews
    item = reviews.lookup(body["ticket"], _owner(handler), provider, claim=True)
    if item is None:
        return handler._error(409, "review_expired")
    action = "cloud_key_" + item.reason

    def admitted():
        return (local_chat_models.office(handler) == root and _owner(handler) == item.owner
                and handler._csrf_ok() and time.monotonic() < item.expires
                and _configuration(root, item.present, item.jev_override)[1] == item.settings)

    if body["reason"] != item.reason:
        reviews.finish(item, "rejected")
        return handler._error(409, "review_changed")
    try:
        current = admitted() and api_key_setup.edit_base(root / ".env") == item.base
    except _STORAGE_ERRORS:
        current = False
    if not current:
        reviews.finish(item, "rejected")
        return handler._error(409, "review_changed")
    if not _audit(handler, root, provider, action, "confirmed"):
        reviews.finish(item, "rejected")
        return handler._error(503, "audit_unavailable")
    parent, base = item.base
    try:
        if switching:
            updates = {mcs_util.provider_switches()[key]: "on" if item.reason == "enable" else "off"}
        else:
            updates = {key: value}
            if item.reason != "replace":
                updates[mcs_util.provider_switches()[key]] = "off"
        api_key_setup._save(root / ".env", updates, base, parent_identity=parent, admission=admitted)
    except (api_key_setup.EnvChangedBeforeReplace, api_key_setup.EnvLockError):
        state = "rejected"
    except _STORAGE_ERRORS:
        # An error after atomic replacement is possible. Do not invite a second submission.
        state = "unverified"
    else:
        state = "saved"
    if not _audit(handler, root, provider, action, state) and state == "saved":
        state = "saved_audit_missing"
    reviews.finish(item, state)
    return _result(handler, provider, state)


def handle(handler, route, query):
    """All three steps use same-origin JSON POST, including receipt lookup. Never put keys in URLs."""
    root = local_chat_models.office(handler)
    if root is None or not handler._csrf_ok():
        return handler._send(403)
    if query:
        return handler._error(400, "bad_request")
    body = handler.read_json()
    if body is None:
        return
    provider = body.get("provider") if isinstance(body, dict) else None
    if not isinstance(provider, str) or provider not in local_chat_llm.KEYS:
        return handler._error(400, "bad_request")
    if route == PREVIEW:
        if set(body) == {"provider"}:
            return _preview(handler, root, provider)
        if set(body) == {"provider", "enabled"} and type(body["enabled"]) is bool:
            return _preview(handler, root, provider, body["enabled"])
    if route == SAVE:
        expected = {"provider", "ticket", "confirm_human", "reason"}
        if body.get("reason") not in ("enable", "disable"):
            expected.add("api_key")
        if set(body) == expected:
            return _save(handler, root, body, local_chat_llm.KEYS[provider])
    if route == RESULT and set(body) == {"provider", "ticket"}:
        state = handler.server.llm_key_reviews.lookup(body["ticket"], _owner(handler), provider)
        if state is None:
            return handler._error(409, "review_expired")
        return _result(handler, provider, state)
    return handler._error(400, "bad_request")
