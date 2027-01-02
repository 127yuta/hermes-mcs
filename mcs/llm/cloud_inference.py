"""Own the shared cloud-provider contract and guarded send lifecycle for LLM callers."""
from __future__ import annotations

import copy
from collections.abc import Mapping
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import time

import anthropic_client
import provider_registry
import cloud_backlog
import cloud_client
import cloud_policy
import cloud_profile_contract
import cloud_request_guard
import cloud_usage_accounting
import cloud_usage_record
import cloud_send_admission
from cloud_send_admission import CloudBusy, CloudFallback, CloudObservationIncomplete  # noqa: F401  (public names)
import mcs_util
import writer_lock
from mcs_util import HOME, load_config

COMMIT_MARGIN = 5
_HISTORY_ERROR_REASONS = frozenset({
    "cloud_result_missing", "cloud_result_discarded", "cloud_result_unsettled",
    "cloud_receipt_invalid", "cloud_answer_invalid", "cloud_answer_unresolved", "cloud_result_superseded",
})
_HISTORY_CLOUD_KINDS = frozenset({"budget_exceeded", "pricing_unverified", "contract_error"})
_HISTORY_CLOUD_REASONS = frozenset({
    "cloud_unit_unresolved", "cloud_profile_invalid", "model_not_allowed",
    "openai_price_contract_invalid", "input_binding_invalid", "window_tally_invalid",
    "pricing_unverified", "usage_invalid", "duplicate_reservation", "result_invalid",
})
_HISTORY_COMPARISONS = frozenset({'same', 'different', 'stored_absent', 'current_absent', 'unknown'})
_HISTORY_OBSERVATIONS = {
    **{key + '_cmp': _HISTORY_COMPARISONS for key in (
        'unit_key', 'binding', 'request_fp', 'model', 'effort', 'profile', 'max_tokens')},
    'guard_match': frozenset({'logical_equal', 'legacy_low_verified', 'legacy_unproven'}),
    'primary_reason': frozenset({'recovery_not_requested', 'unit_key_mismatch', 'stored_binding_missing',
        'input_binding_mismatch', 'request_envelope_mismatch', 'exact_keys_same_unexplained', 'observation_unknown'}),
    'recovery_path': frozenset({'skipped_binding', 'no_exact_rows', 'confirmed_rejection_only',
                                'settled_failure_only', 'unknown'}),
}

# Repeated backlog scans can hit the same fail-closed history state thousands of
# times a day. Keep the first observation exact, then aggregate duplicates per
# worker process instead of hiding the stop or changing retry semantics.
_EVENT_COALESCE_S = 300.0
_EVENT_LOG_STATE = {}
_EVENT_LOG_LOCK = threading.Lock()


def _coalesced_event(event, key, values):
    now = time.monotonic()
    with _EVENT_LOG_LOCK:
        count, last = _EVENT_LOG_STATE.get((event, key), (0, None))
        if last is not None and now - last < _EVENT_COALESCE_S:
            _EVENT_LOG_STATE[(event, key)] = (count + 1, last)
            return None
        _EVENT_LOG_STATE[(event, key)] = (0, now)
    if count:
        values = {**values, "suppressed_count": count, "coalesced_seconds": int(_EVENT_COALESCE_S)}
    return values


def _history_reason(error):
    reason = error.args[0] if type(error) is ValueError and len(error.args) == 1 else None
    return reason if type(reason) is str and reason in _HISTORY_ERROR_REASONS else None


def _history_read_error(phase, error, *, observation=None):
    try:
        if type(phase) is not str or phase not in ("recover_response", "request_send_block_reason"):
            return
        category = next((name for cls, name in (
            (sqlite3.Error, "sqlite_error"), (ValueError, "value_error"),
            (TypeError, "type_error"), (KeyError, "key_error"),
            (cloud_client.CloudError, "cloud_error")) if isinstance(error, cls)), "read_error")
        values = {"phase": phase, "error_category": category}
        if phase == "request_send_block_reason" and getattr(error, "shared_accounting", False) is True:
            # This unit's own history verified before the shared accounting check failed.
            values["history_scope"] = "shared_accounting"
        if isinstance(error, cloud_client.CloudError):
            for field, value, allowed in (
                    ("error_kind", error.kind, _HISTORY_CLOUD_KINDS),
                    ("error_reason", error.detail, _HISTORY_CLOUD_REASONS)):
                values[field] = value if type(value) is str and value in allowed else "unknown"
            refusal = getattr(error, "history_refusal", None)
            if refusal is not None:
                values["history_refusal"] = (refusal if type(refusal) is str
                                             and refusal in cloud_request_guard.HISTORY_REFUSALS else "unknown")
            compared = getattr(error, 'history_observation', None)
            if phase == 'request_send_block_reason' and type(compared) is dict:
                for key, allowed in _HISTORY_OBSERVATIONS.items():
                    source = observation if key == 'recovery_path' and type(observation) is dict else compared
                    value = source.get(key)
                    values[key] = (value if type(value) is str and value in allowed else
                                   'observation_unknown' if key == 'primary_reason' else 'unknown')
        if isinstance(error, ValueError):
            values["error_reason"] = _history_reason(error) or "ValueError"
        if isinstance(error, sqlite3.Error):
            code = cloud_backlog._exception_observation(error).get("sqlite_errorcode")
            values["sqlite_primary_code"] = code & 0xff if type(code) is int else "unknown"
        key = tuple(sorted((name, str(value)) for name, value in values.items()))
        values = _coalesced_event("cloud_history_read_error", key, values)
        if values is None:
            return
        print(json.dumps({"event": "cloud_history_read_error", "pid": os.getpid(),
                          "ts": time.time(), **values}), file=sys.stderr, flush=True)
    except Exception:
        pass  # Diagnostics must never replace the existing fail-closed refusal.


def _send_blocked(reason):
    """Name the policy code that refused a fresh send; the row itself defers."""
    try:
        # 許可集合の正規値だけを書く（env由来の生の理由文字列をそのまま出さない）
        verdict = next((code for code in cloud_send_admission.pre_send_verdicts()
                        if type(reason) is str and code == reason), "unknown")
        values = _coalesced_event("cloud_send_blocked", verdict, {"reason": verdict})
        if values is None:
            return
        print(json.dumps({"event": "cloud_send_blocked", "pid": os.getpid(), "ts": time.time(),
                          **values}),
              file=sys.stderr, flush=True)
    except Exception:
        pass


def _load_live_config():
    """Reject missing or synthesized settings. The caller classifies read errors by phase."""
    cfg = load_config()
    if not isinstance(cfg, dict) or not cfg:
        raise CloudObservationIncomplete("cloud_config_unverified")
    if cfg.get("provider_unavailable"):
        raise CloudObservationIncomplete("cloud_provider_unverified")
    return cfg


def live_config():
    """Read a fresh configuration for provider selection."""
    try:
        return _load_live_config()
    except mcs_util.ProviderSettingsUnreadable:
        raise CloudObservationIncomplete("cloud_config_unverified") from None


def _read_settings(resolve):
    try:
        return resolve(live_config())
    except CloudFallback:
        raise
    except Exception:
        raise CloudObservationIncomplete("cloud_config_unverified") from None


def _current_cloud_settings():
    return _read_settings(resolve_cloud_settings)


def _check_selected_view(cfg, settings):
    """A key or review change during a split-config read can invalidate its projection."""
    from provider_config_loader import AutomaticCloudView
    cloud = cfg.get("cloud_llm") if isinstance(cfg, dict) else None
    if isinstance(cloud, AutomaticCloudView) and cloud.selected_provider != settings["provider"]:
        raise CloudObservationIncomplete("cloud_profile_unverified")


_TRANSIENT_READ_RETRY_S = 1.0  # margin only, the connection retains its own lock timeout


def _sqlite_busy(error):
    return getattr(error, "sqlite_errorcode", 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _read_with_busy_retry(ledger, read, deadline):
    """Allow one fresh snapshot on the same connection after a transient lock."""
    try:
        return read(ledger)
    except sqlite3.OperationalError as first:
        # An open transaction might see its old snapshot. Reopening the path
        # might see another file. Only retry in autocommit on the original DB.
        if (not _sqlite_busy(first) or ledger.db.in_transaction
                or time.monotonic() + 2 * _TRANSIENT_READ_RETRY_S >= deadline):
            raise
        retried = read(ledger)
        if time.monotonic() >= deadline:
            raise first
        return retried


def _after_send_code(metadata):
    """The classifier's after-send code for one attempt's result metadata; None for a clean answer."""
    http_class, kind = metadata.get("http_class"), metadata.get("error_kind")
    if kind == cloud_client.RESPONSE_TOO_LARGE:
        return cloud_client.RESPONSE_TOO_LARGE
    if not isinstance(http_class, str):
        return "unknown"
    if http_class == "http_200":
        # A 200 whose usage could not be priced (the client's pricing_unverified) or is
        # absent (a failed generation too) is an unknown result, charged at its reserved maximum.
        if (kind in ("pricing_unverified", cloud_client.RESPONSE_FAILED)
                or kind is None and metadata.get("usage") is None):
            return "usage_unknown"
        if kind is not None:
            return kind if type(kind) is str else "unknown"
        return None
    if http_class in ("http_429", "http_529"):
        return http_class
    if re.fullmatch(r"http_5[0-9]{2}", http_class):
        return "http_5xx"
    if re.fullmatch(r"http_4[0-9]{2}", http_class):
        return "http_4xx"
    if http_class == "transport":
        return kind if kind in ("transport", "timeout") else "transport"
    return "unknown"


def _save_result(save):
    """Wait out a busy writer: until this write lands, the answer already paid
    for exists only in memory, and giving up loses it for good. Some lock
    conflicts return immediately despite SQLite's busy timeout. Space only
    those attempts out. The retry is an idempotent save, never another send."""
    delay = 0.01
    while True:
        started = time.monotonic()
        try:
            return save()
        except sqlite3.OperationalError as error:
            if not _sqlite_busy(error):
                raise
            remaining = delay - (time.monotonic() - started)
            if remaining > 0:
                time.sleep(remaining)
            delay = min(0.25, delay * 2)


def reservation_may_hold_paid_work(db, row):
    """Whether a reservation row is not proven to hold no paid work with the provider."""
    from types import SimpleNamespace
    ledger = SimpleNamespace(db=db)
    if cloud_request_guard.proven_no_paid_work(ledger, row):
        return False
    try:
        meta = mcs_util.strict_json(row["meta"])
    except (TypeError, ValueError, RecursionError, OverflowError):
        return True
    return not (isinstance(meta, dict) and cloud_usage_record._superseded_local_ended(db, meta, row))


def _receipt_profile(cfg, provider, route, purpose):
    """Reproduce a paid request's settings without granting another send.

    Read split settings under the original provider. Only its credential is
    relevant here. The guard checks that credential separately, and selection
    still applies the configured provider, order, mode and facility review.
    """
    view = cloud_profile_contract._contract_config(cfg, provider, HOME, wait=False)
    if view is None:
        raise CloudObservationIncomplete("cloud_config_unverified")
    settings, errors = cloud_policy.resolve_settings(view, HOME, available_providers=(provider,))
    if errors:
        raise CloudObservationIncomplete("cloud_config_unverified")
    chosen, errors = cloud_profile_contract.profile_for_settings(view, settings, route=route, purpose=purpose)
    if errors or chosen is None:
        raise CloudObservationIncomplete("cloud_profile_unverified")
    return settings, chosen


class _HistoryScopes:
    """Reconstruct possible contract scopes for one unit, newest reservation first.

    A reproducible scope can recover an answer even when it cannot make a
    new request. Only resolve_contract at send time decides the latter.
    """

    def __init__(self, cfg, route, purpose):
        self.cfg = cfg
        self.route = route
        self.purpose = purpose
        self._current = {}
        self._unpinned = None

    def _scope(self, pin):
        if pin is None:
            return None
        state = cloud_profile_contract.resolve_contract(
            self.cfg, pin, route=self.route, purpose=self.purpose, root=HOME, wait=False)
        if state.settings is None:
            return None
        return cloud_policy.scope_generation({**self.cfg, "cloud_llm": state.settings}, pin)

    def _pin(self, provider, stored):
        if self.route == "patient_context" and stored is not None:
            recorded = cloud_profile_contract.contract_provider(stored, route=self.route, purpose=self.purpose)
            if recorded is None or recorded != provider:
                # An explicit, unreadable pin is not a legacy reservation.
                raise CloudObservationIncomplete("cloud_profile_unverified")
            pin = {name: dict(stored[name]) for name in cloud_profile_contract.route_purposes(self.route)}
            return pin, self._scope(pin)
        if provider is None:
            return None, None
        if provider not in self._current:
            pin = cloud_profile_contract.route_contract(
                self.cfg, {"provider": provider}, route=self.route, purpose=self.purpose, root=HOME)
            self._current[provider] = pin, self._scope(pin)
        return self._current[provider]

    def candidates(self, meta, model):
        """Yield (scope, shape) in recovery order. Rebuild legacy pins only on a miss."""
        if self._unpinned is None:
            settings = resolve_cloud_settings(self.cfg)
            self._unpinned = (settings.get("provider"),
                              cloud_policy.scope_generation({**self.cfg, "cloud_llm": settings}, None))
        primary, unpinned_scope = self._unpinned
        provider = cloud_usage_accounting.model_provider(model)
        fields = {"model": model, "effort": meta.get("effort"), "profile": meta.get("profile"),
                  "max_tokens": meta.get("max_tokens")}
        selection = None
        if self.route == "patient_context" and provider is not None:
            selection = cloud_profile_contract.contract_selection(
                {"provider": provider, **fields}, provider, self.purpose)

        # Validate an explicit pin before considering even an unpinned candidate.
        stored = meta.get("pin")
        pin, scope = self._pin(provider, stored)
        yield unpinned_scope, ("unpinned", selection if provider == primary else None)
        if scope is not None:
            yield scope, ("pinned", pin)

        if (stored is None and provider is not None and provider != primary
                and cloud_policy.cloud_config(self.cfg)[0]["provider"] == "auto"):
            # The old automatic choice was unpinned. A new pin would change
            # its input binding, so only accept its exact original scope.
            settings, chosen = _receipt_profile(self.cfg, provider, self.route, self.purpose)
            if self.route == "patient_context":
                chosen = selection
            if settings["provider"] == provider and chosen is not None:
                yield cloud_policy.scope_generation(settings), ("unpinned", chosen, settings)

        if stored is not None or provider is None or self.route != "patient_context":
            return
        # A pre-pin reservation may match one historical combination of
        # profiles. A candidate still needs an exact input-binding digest.
        seen = {mcs_util.payload_hash(pin)} if scope is not None else set()
        for legacy in cloud_profile_contract.legacy_route_contracts(
                provider, route=self.route, purpose=self.purpose, **fields):
            digest = mcs_util.payload_hash(legacy)
            if digest in seen:
                continue
            seen.add(digest)
            scope = self._scope(legacy)
            if scope is not None:
                yield scope, ("pinned", legacy)


def _history_shape(ledger, cfg, *, route, purpose, project_id, unit_key, message_id, owner, raw_binding,
                   bound_reservation=None):
    """The contract shape this unit's own reservation history was written under, or None.

    A unit that already reached the cloud resumes the shape its paid work belongs to:
    ``('pinned', pin)`` when the newest reproducible reservation was written by a
    contract-pinned unit, ``('unpinned', recorded_selection)`` when an unpinned unit wrote it.
    If auto has moved on, the latter also carries the settings that reproduced the binding. Rows that
    reproduce under no current shape belong to a rebound or superseded input -- the
    guard judges their reuse as before -- so the unit is new work and None is returned.
    Only the scope the row's own binding reproduces is used, so adoption keeps exactly
    the validation the recovery path already performs. Keep the matching
    reservation in ``bound_reservation`` to verify the sender even when
    a checkpoint or an unanswered attempt leaves no answer to adopt."""
    # Read reservations and their settlement proofs from one accounting snapshot.
    # An older paid attempt still owns the unit after a later unsent reservation.
    with cloud_policy._accounting_snapshot(ledger.db):
        rows = ledger.db.execute(
            "SELECT artifact_id,kind,project_id,message_id,model,meta,created_at FROM artifacts "
            "WHERE kind=? AND project_id=? AND message_id IS ? "
            "AND CASE WHEN json_valid(meta) THEN json_extract(meta,'$.route')=? AND "
            "json_extract(meta,'$.unit_key')=? END ORDER BY artifact_id DESC",
            (cloud_usage_record.KINDS[0], project_id, message_id, route, unit_key)).fetchall()
        rows = [row for row in rows if not cloud_request_guard.proven_no_paid_work(ledger, row)]
    if not rows:
        return None
    scopes = _HistoryScopes(cfg, route, purpose)
    attachment = (route == "reextract" and message_id is None and isinstance(owner, dict)
                  and owner.get("source_type") == "attachment_ocr")
    source = None
    source_read = False
    for row in rows:
        try:
            meta = mcs_util.strict_json(row["meta"])
        except (ValueError, TypeError, RecursionError, OverflowError):
            continue
        if not isinstance(meta, dict):
            continue
        recorded = meta.get("input_binding")
        if not isinstance(recorded, str):
            continue
        model = meta.get("model") if isinstance(meta.get("model"), str) else row["model"]
        for scope, shape in scopes.candidates(meta, model):
            if mcs_util.payload_hash([raw_binding, scope]) == recorded:
                if bound_reservation is not None:
                    bound_reservation.update(artifact_id=row["artifact_id"], reservation=meta)
                return shape
            if not attachment:
                continue
            if not source_read:
                from attachment_cloud_identity import occurrence
                candidate = {"route": route, "project_id": project_id, "message_id": None,
                             "unit_key": unit_key, "owner": owner}
                found = occurrence(ledger.db, candidate)
                source = found[0] if found is not None else None
                source_read = True
            if source is not None and source is not False:
                from attachment_cloud_identity import compatible_receipt
                if compatible_receipt(ledger.db, meta, source, scope):
                    return shape
    return None


def _resolve_pin(cfg, pin, route, purpose):
    """Read live send authority and the stored request shape independently."""
    state = cloud_profile_contract.resolve_contract(cfg, pin, route=route, purpose=purpose, root=HOME)
    stored = pin.get(purpose) if isinstance(pin, dict) else None
    saved = (cloud_profile_contract.contract_selection(dict(stored), stored.get("provider"), purpose)
             if isinstance(stored, dict) else None)
    return state, saved


def _pin_refusal(live, pin, state):
    """Classify a pinned contract's stop without choosing a replacement provider."""
    provider = next((item.get("provider") for item in pin.values() if isinstance(item, dict)), None)
    loss = cloud_request_guard.terminal_loss_code(
        live, root=HOME, provider=provider, settings=state.settings, key_present=bool(state.key))
    if loss is not None or type(state.reason) is not str:
        return loss
    if state.reason in cloud_send_admission.refusal_codes():
        return state.reason
    if state.reason in ("contract_invalid", "contract_changed", "cost_limit_required"):
        return "profile_invalid"
    if state.reason == "provider_review_unverified":
        return "transfer_review_unreadable"
    if state.reason == "key_unverified" and provider is not None:
        module = provider_registry.provider_module(provider)
        problem = cloud_policy.private_env_problem(module.KEY_ENV, HOME) if module is not None else None
        if problem in cloud_send_admission.refusal_codes():
            return problem
    return None


class _UnitGuard:
    """Recheck the original grant before sending or adopting a paid answer."""

    def __init__(self, unit, changed_scope, current, dispatch_current, updater, *, fixed_selection):
        self.unit = unit
        self.ledger, self.route, self.purpose = unit.ledger, unit.route, unit.purpose
        self.pin, self.project_id, self.deadline = unit.pin, unit.project_id, unit.deadline
        self.changed_scope = changed_scope
        self.current = current
        self.dispatch_current = dispatch_current
        self.updater = updater
        self.fixed_selection = fixed_selection
        self.reserved_caps = {}

    def _pinned(self, live, pin, *, inference):
        # A send-only pin must not acquire a stored patient contract's right
        # to outlive an explicit change of provider, even after reservation.
        if self.pin is None and cloud_policy.cloud_config(live)[0]["provider"] != "auto":
            raise CloudObservationIncomplete("cloud_profile_changed")
        state, saved = _resolve_pin(live, pin, self.route, self.purpose)
        if state.state == "usable":
            return state.settings, state.key, state.selection
        code = _pin_refusal(live, pin, state)
        if inference:
            if code is None:
                raise CloudObservationIncomplete(f"cloud_contract_{state.state}")
            self.unit._refuse("pre_send", code)
            raise CloudFallback("cloud_send_blocked")
        # Recovery makes no transfer. A paid answer remains readable if we
        # can reproduce its original scope, even if new sends have stopped.
        recovered = state.selection or saved
        if state.settings is None or recovered is None:
            raise CloudObservationIncomplete(f"cloud_contract_{state.state}")
        return state.settings, state.key, recovered

    def _check_semantic_send(self, live):
        # A paid answer may still be adopted. Neither reopening the route nor
        # an old reservation authorizes a new prompt under a local judge.
        if self.route == "semantic_backlog" and (
                self.unit._semantic_send_blocked
                or cloud_policy.semantic_kept_local(live, root=HOME)):
            raise CloudFallback("cloud_send_blocked")

    def check_sender(self, settings):
        """New work needs a live opt-in for the very key bound to this client."""
        if not cloud_policy.requires_explicit_send(self.route):
            return
        if settings["mode"] != "on":
            self.unit._refuse("pre_send", "mode_off")
            raise CloudFallback("cloud_send_blocked")
        provider = self.unit.selection["provider"]
        if settings["provider"] != provider:
            raise CloudObservationIncomplete("cloud_profile_changed")
        key = cloud_policy.provider_key(provider, HOME, self.route)
        if not key or key != self.unit.client.api_key:
            name = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
            problem = cloud_policy.private_env_problem(name, HOME, require_explicit=True)
            self.unit._refuse("pre_send", problem or "env_file_unreadable")
            raise CloudObservationIncomplete("cloud_key_unverified")

    def current_settings(self, *, reserving=False, sending=False):
        pin = self.unit._send_pin
        check_sender = (reserving or sending) and cloud_policy.requires_explicit_send(self.route)
        if pin is None and not check_sender and not (reserving and self.route == "semantic_backlog"):
            return _current_cloud_settings()

        def resolve(live):
            if reserving:
                self._check_semantic_send(live)
            settings = (resolve_cloud_settings(live) if pin is None
                        else self._pinned(live, pin, inference=True)[0])
            if check_sender:
                self.check_sender(settings)
            return settings

        return _read_settings(resolve)

    def _live_profile(self, live, inference):
        if isinstance(live.get("cloud_llm"), dict) and live["cloud_llm"].get("mode") == "off":
            self.unit._refuse("pre_send", "mode_off")
            self.unit._denial_proven = True
            raise CloudFallback("cloud_unit_changed")
        provider = self.unit.selection["provider"]
        pin = self.unit._send_pin if inference else self.pin
        if pin is not None:
            now, live_key, chosen = self._pinned(live, pin, inference=inference)
        else:
            # Only new units may fail over. A different provider's profile
            # cannot validate this client's request when its cap is full.
            now, errors = cloud_policy.resolve_settings(live, HOME)
            _check_selected_view(live, now)
            chosen, profile_errors = cloud_profile_contract.profile_for_settings(
                live, now, route=self.route, purpose=self.purpose)
            errors = errors or profile_errors
            # Use the key of this unit's provider, even if auto would now choose another.
            live_key = cloud_policy.provider_key(provider, HOME)
        loss = cloud_request_guard.terminal_loss_code(
            live, root=HOME, provider=provider, settings=now, key_present=bool(live_key))
        if loss is not None and inference:
            self.unit._refuse("pre_send", loss)
            raise CloudFallback("cloud_send_blocked")
        if pin is None and (errors or chosen is None) and loss is None:
            raise CloudObservationIncomplete("cloud_profile_unverified")
        # Only a sent attempt or a reservation matched by _history_shape
        # may use the original automatic choice for settlement and recovery.
        paid = self.unit._possibly_sent or (self.pin is None and self.unit.provider_fixed)
        stopped = False
        if not live_key:
            name = provider_registry.PROVIDER_MODULES[provider].KEY_ENV
            stopped = not inference and paid and cloud_policy.private_env_problem(name, HOME) == "provider_disabled"
            if not stopped and loss is None:
                raise CloudObservationIncomplete("cloud_key_unverified")
        moved = (now["provider"] != provider
                 and cloud_policy.cloud_config(self.unit._profile_cfg)[0]["provider"] == "auto"
                 and cloud_policy.cloud_config(live)[0]["provider"] == "auto")
        if stopped or (paid and moved and live_key):
            if inference:
                # A retry under a different automatic choice must neither
                # send nor discard earlier answers of this unit.
                raise CloudObservationIncomplete("cloud_profile_changed")
            now, chosen = _receipt_profile(live, provider, self.route, self.purpose)
        return now, live_key, chosen, stopped

    def _refresh_selection(self, chosen, inference):
        # Transient prices may change. The client and body require the same
        # provider and model contract. Historical selections stay fixed.
        selected = self.unit.selection
        if self.fixed_selection or dict(chosen) == dict(selected):
            return
        keys = ("provider", "profile", "model", "effort", "max_tokens", "structured_output")
        if all(chosen.get(k) == selected.get(k) for k in keys):
            self.unit.selection = chosen
        elif inference:
            raise CloudObservationIncomplete("cloud_profile_changed")

    def _admit_send(self, now):
        # Only a new POST (including a retry) needs a live owner, time and budget.
        try:
            waiting = (not cloud_backlog.owner_alive() or time.monotonic() >= self.deadline
                       or cloud_send_admission.tightened(self.reserved_caps, cloud_send_admission.caps(now))
                       or cloud_policy.setting_block_reason(now)
                       or cloud_policy.block_reason(self.ledger, now, self.route, self.project_id,
                                                    model=self.unit.model, owner=self.unit.owner))
        except Exception:
            raise CloudObservationIncomplete("cloud_admission_unverified") from None
        if waiting:
            raise CloudObservationIncomplete("cloud_admission_unavailable")

    def _checkpoint(self):
        try:
            allowed = self.dispatch_current() is True
        except Exception:
            allowed = False
        if not allowed:
            self.unit._refuse("pre_send", "checkpoint_unverified")
            raise cloud_client.CloudNotSent("not_sent", "checkpoint_unverified")

    def _check_profile(self, *, inference):
        """Re-resolve the client's grant without running any caller-supplied input checks."""
        if self.unit.final_disposition is not None:
            # Restoring the old source or scope cannot revive a discarded answer.
            raise CloudFallback("cloud_unit_changed")
        try:
            live = _load_live_config()
            now, live_key, chosen, stopped = self._live_profile(live, inference)
            changed = self.changed_scope(now, live_key, stopped=stopped)
            denied = changed or writer_lock.updater_state() != self.updater or self.updater[0]
            if denied:
                try:
                    if not cloud_policy.in_scope(now, self.route, self.project_id):
                        self.unit._refuse("pre_send", self.unit._blocked_code("scope", live))
                except Exception:
                    pass   # naming the stop never changes the refusal
            else:
                self._refresh_selection(chosen, inference)
                if inference:
                    self._check_semantic_send(live)
                    self._admit_send(now)
        except CloudFallback:
            raise
        except Exception:
            raise CloudObservationIncomplete("cloud_guard_unverified") from None
        if denied:
            self.unit._denial_proven = changed
            raise CloudFallback("cloud_unit_changed")
        return now

    def verify_sender(self):
        """Neither a wait for the database nor an input check may outlive the grant."""
        self.check_sender(self._check_profile(inference=True))

    def __call__(self, *, inference=True):
        self._check_profile(inference=inference)
        try:
            if not self.current():
                self.unit._denial_proven = False
                raise CloudFallback("cloud_unit_changed")
        except CloudFallback:
            raise
        except Exception:
            raise CloudObservationIncomplete("cloud_guard_unverified") from None
        if inference and self.dispatch_current is not None:
            self._checkpoint()
        if inference and cloud_policy.requires_explicit_send(self.route):
            self.verify_sender()


class CloudInferenceUnit:
    """Bind one unit's guarded HTTP attempts to the ledger's owning thread."""

    def __init__(self, ledger, cfg, *, route, project_id, unit_key, deadline,
                 current, dispatch, message_id=None, owner=None, discard_reason=None,
                 max_attempts=None, on_reserved_tx=None, reserve_dispatch=None, transport=None,
                 purpose=None, selection=None, cache_heads=(), input_binding=None, dispatch_current=None,
                 changed=None, pin=None, scan_snapshot=None, semantic_send_open=True):
        purpose = purpose or ("patient_context" if route == "patient_context" else "backlog")
        raw_cfg = copy.deepcopy(cfg)

        self.ledger = ledger
        self.route, self.project_id, self.unit_key = route, project_id, unit_key
        self.purpose = purpose
        self._profile_cfg = raw_cfg
        # Preserve the original decision across credential changes. Live settings
        # are still checked before reserving costs and again before transmission.
        self._semantic_send_blocked = route == "semantic_backlog" and (
            not semantic_send_open or cloud_policy.semantic_kept_local(raw_cfg, root=HOME))
        history = None
        split = route in ("reextract", "semantic_backlog") and message_id is not None
        retry = route == "patient_context" and purpose == "patient_context"
        self._bound_reservation = {} if split or retry else None
        if input_binding is not None and ledger is not None and (purpose != "quality_repair" or pin is None):
            # Caller selections describe new work. A matching reservation takes precedence
            # even when the caller has already distributed the unit -- and over a caller's
            # pin: a pin says where new sends go, the reservation is the paid evidence of
            # what this unit already is, and only matching its scope keeps its answers
            # recoverable. A quality repair spawned with its parent's pin rides on the
            # parent's contract continuity instead; one standing alone (no pin passed)
            # owns its reservation history itself.
            history = dispatch(lambda: _history_shape(
                ledger, cfg, route=route, purpose=purpose, project_id=project_id,
                unit_key=unit_key, message_id=message_id, owner=owner,
                raw_binding=input_binding, bound_reservation=self._bound_reservation), result=True)
        settings, key, history_selection = self._bind_profile(cfg, pin, selection, history)
        # Keep the approved route, scope and profile fixed for the callbacks.
        pin, resolved = self.pin, self.selection
        self._send_pin = pin
        refuse = self._refuse

        def answer_current(contract):
            # A prior answer of this request is judged under the configuration in force now.
            return cloud_profile_contract.answer_current(load_config(), contract, route=route,
                                                         purpose=purpose, root=HOME)
        self._answer_current = answer_current

        self._cache_heads = cache_heads
        cfg = {**cfg, "cloud_llm": settings}
        self.model = resolved["model"]
        self.contract = cloud_provider_contract(cfg, route=route, purpose=purpose, selection=resolved)
        generation = cloud_policy.config_generation(cfg)
        scope = cloud_policy.scope_generation(cfg, pin)
        updater = writer_lock.updater_state()
        self.dispatch = dispatch
        self.generation = generation
        self.scope = scope
        self.completed_reservations = []
        self.answered_reservations = []
        self._children = []
        self.message_id = message_id
        self.owner = owner
        self.input_binding = input_binding
        self._input_binding = lambda: (mcs_util.payload_hash([self.input_binding, scope])
                                      if self.input_binding is not None else None)

        def credential_tag(reservation_id, request_fp, binding):
            # One proof per reservation. The key never enters the ledger or the input signature.
            if not key:
                raise CloudObservationIncomplete("cloud_key_unverified")
            message = mcs_util.canonical(["cloud-credential/1", resolved["provider"], reservation_id, request_fp, binding])
            return hmac.digest(key.encode(), message, "sha256").hex()

        self._credential_tag = credential_tag
        self._possibly_sent = False
        self._unresolved = False
        self._billed = False
        # Monotonic in-memory observations for a same-pass replacement: a verified
        # repeat refusal, and whether any effectful step (recovered answer used,
        # request slot / reservation / HTTP entered) ever began. Never reset.
        self._verified_repeat = False
        self._shared_accounting_refused = False   # the last call met unverifiable shared totals
        self._effect_started = False
        self.discard_reason = discard_reason
        self.deadline = deadline
        self.discarded = False
        self.final_disposition = None
        self._last_request = None
        # Why the latest call stopped, as (stage, code) for cloud_send_admission.classify_refusal;
        # None for a clean answer or a stop with no classified reason. Every call starts from
        # None. A guard denial also names its stop when commit_guard() runs outside a call, and
        # a paid answer discarded after sending (mode off mid-flight) keeps stage pre_send with
        # possibly_sent true; its verdict is the same.
        self.refusal = None
        # The stop a pre-send refusal was named from: a ``provider_failover`` hides whether its
        # provider's own stop clears by itself. Read only next to that refusal.
        self.provider_stop = None
        # ``changed`` proves the unit's input changed; without it every denial closes the unit.
        self._changed = changed
        self._denial_proven = False
        self._retryable_rejections = []

        def changed_scope(now, live_key, *, stopped):
            # Compare to the original approval. Never expose a disabled key to a client.
            if stopped:
                name = provider_registry.PROVIDER_MODULES[resolved["provider"]].KEY_ENV
                if not key:
                    raise CloudObservationIncomplete("cloud_key_unverified")
                same_key = mcs_util.saved_provider_key_matches(name, HOME, key)
                if not same_key and mcs_util.private_env_problem(name, HOME, stored=True) not in (
                        None, *cloud_request_guard.TERMINAL_KEY_LOSS_CODES):
                    raise CloudObservationIncomplete("cloud_key_unverified")
            else:
                same_key = live_key == key
            if (not same_key or now["provider"] != resolved["provider"]
                    or cloud_policy.scope_generation(now, pin) != scope
                    or not cloud_policy.in_scope(now, route, project_id)):
                return True
            if key and self._bound_reservation:
                self._verify_sender(self._bound_reservation["reservation"])
            return False

        guard = _UnitGuard(self, changed_scope, current, dispatch_current, updater,
                           fixed_selection=history_selection is not None and route == "patient_context")
        self._current_settings = guard.current_settings
        self.guard = lambda: dispatch(guard)

        def commit_guard():
            dispatch(lambda: guard(inference=False), result=True)
            for child in self._children:
                child.commit_guard()
        self.commit_guard = commit_guard

        def spawn_quality_repair():
            self._effect_started = True   # a started repair is work, even before its child sends
            if route != "reextract" or purpose != "backlog":
                raise CloudFallback("cloud_repair_invalid")
            # Preserve the parent's scope, including legacy unpinned reservations.
            repair = None
            if pin is None:
                repair, errors = cloud_profile_contract.profile_for_settings(
                    raw_cfg, settings, route=route, purpose="quality_repair",
                    provider=self.selection["provider"])
                if errors or repair is None:
                    raise CloudFallback("cloud_profile_invalid")
            child = CloudInferenceUnit(ledger, raw_cfg, route=route, project_id=project_id,
                unit_key=unit_key, deadline=deadline, current=current, dispatch=dispatch,
                message_id=message_id, owner=owner, discard_reason=discard_reason,
                max_attempts=max_attempts, reserve_dispatch=reserve_dispatch, transport=transport,
                purpose="quality_repair", selection=repair, cache_heads=self._cache_heads, input_binding=self.input_binding,
                dispatch_current=dispatch_current, pin=pin, on_reserved_tx=on_reserved_tx)
            self._children.append(child)
            return child
        self.spawn_quality_repair = spawn_quality_repair

        def reserve(body, timeout):
            self._effect_started = True   # before anything can commit and then fail to return
            # every new attempt (retry, repair, next chunk) is judged against the
            # budget in force now, not the one the unit started under
            try:
                current_cfg = {"cloud_llm": guard.current_settings(reserving=True)}
                current_caps = cloud_send_admission.caps(current_cfg["cloud_llm"])
            except CloudFallback:
                raise
            except Exception:
                raise CloudObservationIncomplete("cloud_config_unverified") from None
            guard.reserved_caps.clear()
            guard.reserved_caps.update(current_caps)
            hook = {"on_reserved_tx": on_reserved_tx} if on_reserved_tx is not None else {}
            if cloud_policy.requires_explicit_send(route):
                hook["verify_sender"] = guard.verify_sender
            try:
                return cloud_policy.usage_reserver(ledger, current_cfg, route=route, project_id=project_id,
                    unit_key=unit_key, message_id=self.message_id, owner=self.owner,
                    selection=self.selection, input_binding=self._input_binding(),
                    answer_current=answer_current, pin=pin, scan_snapshot=scan_snapshot,
                    credential_tag=credential_tag, verify_retry=self._verify_sender, **hook)(body, timeout)
            except cloud_client.CloudError as error:
                history = getattr(error, "history_refusal", None)
                if history is not None:
                    refuse("history", history if type(history) is str else "unknown")
                else:
                    # A kind shares names with block codes but not their meaning: only a
                    # declared detail, or an unverified price, names the stop.
                    detail = error.detail if type(error.detail) is str else None
                    code = (detail if detail in cloud_send_admission.pre_send_verdicts()
                            else error.kind if error.kind == "pricing_unverified" else "unknown")
                    refuse("pre_send", self._blocked_code(code, settings=current_cfg["cloud_llm"]), stop=code)
                raise
        self.reserve = lambda body, timeout: (reserve_dispatch or dispatch)(lambda: reserve(body, timeout))

        def record(reservation, metadata, *, answer=None):
            rejected = self._observe_attempt(metadata)

            def write():
                outcome = self._result_outcome(guard, metadata, rejected, discard_reason)
                value = _save_result(lambda: cloud_usage_record.record_result(ledger, reservation, outcome,
                    **({"answer": answer} if answer is not None else {})))
                self._complete_attempt(reservation, metadata, rejected, answer)
                return value
            return dispatch(write, result=True)
        self.result = record
        client_args = {} if max_attempts is None else {"max_attempts": max_attempts}
        if transport is not None:
            client_args["post_fn"] = lambda body, timeout: transport(
                self.client.request, "POST", body, timeout, deadline=self.deadline,
                max_bytes=cloud_client.response_limit(body.get("max_tokens", body.get("max_output_tokens"))))
            client_args["wait_fn"] = lambda delay: transport(time.sleep, delay)
        client = provider_registry.PROVIDER_MODULES[resolved["provider"]].client_class()
        self.client = client(key, model=self.model, effort=resolved["effort"], **client_args)

    def _bind_profile(self, cfg, pin, selection, history):
        """Prefer paid history to caller choices. Distribute only new work."""
        route, purpose = self.route, self.purpose
        # Paid history or a caller's pin keeps every later pass on this provider too;
        # the pin new work takes from its distribution below does not.
        self.provider_fixed = history is not None or pin is not None
        history_selection = None
        if history is not None and history[0] == "pinned":
            pin = history[1]
        elif history is not None:
            pin = None   # paid unpinned work keeps the scope its answers are bound to
            history_selection = history[1] if len(history) > 1 else None
        if pin is None:
            settings = history[2] if history and len(history) > 2 else resolve_cloud_settings(cfg)
            if history is None:
                _check_selected_view(cfg, settings)
            key = cloud_policy.selected_key(HOME, {**cfg, "cloud_llm": settings})
            resolved = selection
            if history_selection is not None:
                # Reconstruct the pre-pin reservation's recorded model/effort/profile so
                # saved answers remain recoverable even after default profiles change.
                resolved = history_selection
            elif history is not None:
                # Recreate the original scope without distribution *or* failover.
                resolved, _ = cloud_profile_contract.profile_for_settings(
                    cfg, settings, route=route, purpose=purpose)
            elif resolved is None:
                resolved, _ = cloud_profile_contract.resolve_profile(
                    cfg, route=route, purpose=purpose, root=HOME, ledger=self.ledger, ordered=True,
                    distribution_key=(route, self.project_id if route == "patient_context" else self.unit_key))
            if resolved is not None and history is None and resolved["provider"] != settings["provider"]:
                # Another provider took over for a stopped one or leads this unit's
                # distribution (resolve_profile): the unit sends under that provider's
                # own contract, settings and key, as a pinned unit does.
                pin = cloud_profile_contract.route_contract(
                    self._profile_cfg, resolved, route=route, purpose=purpose, root=HOME)
                if pin is None:
                    raise CloudFallback("cloud_profile_invalid")
        if pin is not None:
            state, saved = _resolve_pin(cfg, pin, route, purpose)
            # The guard will still check whether this historical shape may send.
            settings, key, resolved = state.settings, state.key, state.selection or saved or selection
        if resolved is None or settings is None:
            raise CloudFallback("cloud_profile_invalid")
        self.pin, self.selection = pin, resolved
        return settings, key, history_selection

    def _refuse(self, stage, code, *, stop=None):
        if stage == "after_send" and code is None:
            self.refusal = None   # a clean answer
            self.provider_stop = None
            return
        # A sent attempt carries the outcome of its call; a later pre-send stop in the same
        # call (a retry refused at reservation) does not replace it.
        if stage != "after_send" and self.refusal is not None and self.refusal[0] == "after_send":
            return
        self.refusal = (stage, code if type(code) is str and code in cloud_send_admission.refusal_codes() else "unknown")
        self.provider_stop = stop if type(stop) is str and stop in cloud_send_admission.refusal_codes() else None

    def _observe_attempt(self, metadata):
        """Remember a possible send even if owner dispatch or the accounting write fails."""
        not_sent = metadata.get("http_class") == "not_sent"
        rejected = cloud_usage_record._confirmed_rejection(metadata, True, self.model)
        if not not_sent:
            billed = self._billed
            self.possibly_sent = True
            if cloud_usage_accounting._confirmed_account_rejection(metadata, self.model):
                self._billed = billed   # this attempt adds no charge to any previous ones
            self._refuse("after_send", _after_send_code(metadata))
        return rejected

    def _result_outcome(self, guard, metadata, rejected, discard_reason):
        """Only discard an answer on a proven change, never on a failed observation."""
        try:
            guard(inference=False)
        except CloudObservationIncomplete:
            pass
        except CloudFallback:
            if not rejected and self._proven_change():
                if self.final_disposition is None:
                    self.final_disposition = discard_reason() if discard_reason else "discarded_scope"
                return {**metadata, "disposition": self.final_disposition}
        return dict(metadata)

    def _complete_attempt(self, reservation, metadata, rejected, answer):
        """Publish completion only after the accounting receipt has been saved."""
        status = metadata.get("http_class")
        # A 200 without usage is still unsettled, like a send with no response.
        if (isinstance(status, str) and re.fullmatch(r"http_[1-5][0-9]{2}", status)
                and not (status == "http_200" and metadata.get("usage") is None)):
            self._unresolved = False
        if rejected:
            self._retryable_rejections.append(reservation)
        self.completed_reservations.append(reservation)
        if answer is not None:
            self.answered_reservations.append(reservation)

    def _blocked_code(self, reason, cfg=None, *, settings=None):
        """A send-block code named for the classifier; ``cfg`` is the raw configuration the stop
        was observed under and ``settings`` the resolved settings it was judged under. Only the
        codes cloud_policy refines read them, loading the configuration when ``cfg`` is absent."""
        if type(reason) is not str:
            return "unknown"
        if reason not in cloud_policy.REFINED_CODES:
            return reason
        try:
            return cloud_policy.refusal_code(load_config() if cfg is None else cfg, reason,
                                             model=self.model, root=HOME, settings=settings,
                                             route=self.route, project_id=self.project_id, ledger=self.ledger)
        except Exception:
            return {"window_history_unverified": "window_history_pruned", "scope": "unknown"}.get(reason, reason)

    def discard(self):
        """Append the unit's final disposition without mutating financial results."""
        for child in self._children:
            child.discard()
        # A not-sent or confirmed-rejected reservation stays retryable, regardless of its cost.
        reservations = [r for r in self.completed_reservations if r not in self._retryable_rejections]
        if not reservations or self.discarded:
            return
        def write():
            if not self._proven_change():
                return
            if self.ledger.db.in_transaction:
                raise RuntimeError("cloud_disposition_owner_transaction_active")
            with self.ledger.db:
                self.ledger.db.execute("BEGIN IMMEDIATE")
                reason = self.final_disposition or (self.discard_reason() if self.discard_reason else "discarded_scope")
                for reservation in reservations:
                    cloud_usage_record.record_disposition_tx(self.ledger, reservation, reason)
            self.final_disposition = reason
            self.discarded = True
        return self.dispatch(write, result=True)

    def _proven_change(self):
        """Only a proven scope or input change closes a paid answer; an
        unverifiable currentness or an update fence leaves it recoverable."""
        if self._denial_proven or self._changed is None:
            return True
        try:
            return self._changed() is True
        except Exception:
            return False

    @property
    def possibly_sent(self):
        return self._possibly_sent or any(child.possibly_sent for child in self._children)

    @possibly_sent.setter
    def possibly_sent(self, value):
        self._possibly_sent = value
        self._unresolved = bool(value)
        self._billed = bool(value)

    @property
    def possibly_billed(self):
        """``possibly_sent``, unless every request the unit sent met a payment or quota stop
        the provider confirmed billed nothing: such a unit holds no paid work."""
        return self._billed or any(child.possibly_billed for child in self._children)

    @property
    def unresolved(self):
        """Keep ambiguous sends closed across local fallback and child repair calls."""
        return self._unresolved or any(child.unresolved for child in self._children)

    @property
    def effect_started(self):
        return self._effect_started or any(child.effect_started for child in self._children)

    def supersede_local(self, local_admits=None, restart_member=False, guard_previous_generations=False):
        """Record the request this unit's last call was refused for as replaced by local work.

        For semantic and reextract units after a ``history`` refusal, or a pre-send refusal
        for an account stop (:data:`cloud_send_admission.ACCOUNT_STOPS`) or the matching terminal
        cloud loss (while one holds, the guard also ends a request the send path would send
        again after a resume, but only when
        ``local_admits`` confirms in the same transaction that local work takes it over): the strict
        :func:`cloud_request_guard.supersede_local_tx` guard judges the same wire body the refused
        call built and writes a ``superseded_local`` row (with its reason) for each paid
        request of that prompt — or, after terminal cloud loss, of another chunk prompt
        bound to the same unit input — the send path will never send again, in its own transaction
        on the unit's owner. Returns the reservation ids of that request now ended by local
        replacement (written now or earlier); empty when nothing proves it ended. Raises, writing nothing, when any row may still be answered or sent:
        then the unit keeps its hold. Never sends, reserves or changes a total; on success
        no paid request of that prompt is left unresolved; the caller decides what else of the
        unit (other prompts, ``possibly_sent``) still holds before it takes its local path.
        ``restart_member`` (semantic) also ends the member's other facts requests with it, all
        or none, for a caller that redoes the member's facts from the first chunk."""
        if self.route not in ("semantic_backlog", "reextract") or (
                self.route == "semantic_backlog" and self.message_id is None):
            raise ValueError("cloud_supersede_route_invalid")
        terminal_loss = _terminal_loss(self)
        if (self.refusal is None or self.refusal[0] != "history"
                and not _account_stop_refusal(self.refusal)
                and not (_terminal_loss_refusal(self.refusal) and terminal_loss == self.refusal[1])
                or self._last_request is None):
            raise ValueError("cloud_supersede_scope_invalid")
        prompt, tokens, prefix, response_format = self._last_request
        def request():
            body = self._body(prompt, tokens, prefix, response_format)
            candidate = cloud_request_guard._request_identity(
                cloud_policy._cfg({"cloud_llm": _replacement_settings(self)}), body, route=self.route,
                project_id=self.project_id, message_id=self.message_id, unit_key=self.unit_key,
                owner=self.owner, selection=self.selection, input_binding=self._input_binding())
            return candidate, body
        def write():
            if self.ledger.db.in_transaction:
                raise RuntimeError("cloud_disposition_owner_transaction_active")
            ended = []
            with self.ledger.db:
                self.ledger.db.execute("BEGIN IMMEDIATE")
                cloud_request_guard.supersede_local_tx(self.ledger, route=self.route,
                    project_id=self.project_id, message_id=self.message_id, unit_key=self.unit_key,
                    request_factory=request, ended=ended, local_admits=local_admits,
                    cloud_lost=terminal_loss is not None, restart_member=restart_member,
                    guard_previous_generations=guard_previous_generations)
            return ended
        return self.dispatch(write, result=True)

    @property
    def replacement_eligible(self):
        """This whole unit (every chunk and repair child) only met the guard's verified
        refusal of an already settled same request and never began new work, so a
        same-pass runner may give its slot to the next candidate. Grants no resend."""
        return self._verified_repeat and not self.effect_started

    def _response_format(self, schema, name):
        """The structured-output request of this call: only a profile that sends schemas
        (the provider's ``structured_profile``) and a schema with a strict form get one."""
        module = provider_registry.provider_module(self.selection.get("provider"))
        if schema is None or module is None or not module.structured_profile(self.selection.get("profile")):
            return None
        return cloud_client.response_format(schema, name)

    def _body(self, prompt, tokens, prefix, response_format):
        """The request body this unit's client builds; every send, recovery and guard uses it."""
        if response_format is None:
            return self.client.body(prompt, tokens, prefix)
        return self.client.body(prompt, tokens, prefix, response_format=response_format)

    def _history_denial(self, refusal):
        # An unreadable history cannot rule out an earlier paid send.
        self._refuse("history", refusal if type(refusal) is str else "unknown")
        self.possibly_sent = True
        return cloud_client.CloudNotSent("budget_exceeded", "cloud_unit_unresolved")

    def _recover_answer(self, request, observation, http_deadline):
        if self.input_binding is None:
            cloud_usage_record._observe_recovery(observation, "skipped_binding")
            return None
        self.commit_guard()

        def may_adopt(reservation):
            # After terminal loss the settled request is superseded, not newly adopted.
            if _terminal_loss(self) is not None:
                return False
            self._verify_sender(reservation)
            return True

        def read_once(ledger):
            body = self._body(*request)
            return cloud_usage_record.recover_response(ledger, route=self.route,
                project_id=self.project_id, message_id=self.message_id, unit_key=self.unit_key,
                input_binding=self._input_binding(),
                request_fp=mcs_util.payload_hash(body),
                logical_request_fp=cloud_request_guard._logical_request_fp(body),
                model=self.selection["model"], effort=self.selection.get("effort"),
                owner=self.owner, scope=self.scope, may_adopt=may_adopt,
                **({"observation": observation} if observation is not None else {}))

        try:
            return _read_with_busy_retry(self.ledger, read_once, http_deadline)
        except cloud_client.CloudNotSent:
            raise
        except (ValueError, TypeError, KeyError, sqlite3.Error, cloud_client.CloudError) as error:
            _history_read_error("recover_response", error)
            raise self._history_denial(_history_reason(error)) from None

    def _verify_sender(self, reservation):
        # Missing (including legacy) proof is a hold, never a recovery miss or a new send.
        recorded = reservation.get("credential_tag_v1")
        if not mcs_util.valid_hash(recorded) or not hmac.compare_digest(
                recorded, self._credential_tag(reservation["reservation_id"], reservation["request_fp"],
                                               reservation.get("input_binding"))):
            raise CloudObservationIncomplete("cloud_key_unverified")

    def _adopt_answer(self, saved):
        self._effect_started = True   # a recovered paid answer is used
        evidence, answer = saved
        answer["reused_response"] = True
        self.possibly_sent = True
        self._unresolved = False
        self.refusal = self.provider_stop = None
        # Adoption and validation each use the last reservation of their list.
        reservation = evidence['reservation']
        for history in (self.completed_reservations, self.answered_reservations):
            if reservation in history:
                history.remove(reservation)
            history.append(reservation)
        return answer

    def _continuation_receipt(self, body):
        """An exact retry still goes through the retry guard. A new part needs a paid prefix."""
        bound = self._bound_reservation
        if bound is None:
            return None
        receipt = bound.get("reservation")
        if receipt and receipt.get("request_fp") == mcs_util.payload_hash(body):
            return receipt
        if self.route == "patient_context":
            return None
        if self.answered_reservations:
            return self.answered_reservations[-1]
        if receipt:
            # A checkpoint can skip answer recovery. An outstanding reservation
            # alone is not evidence that its part completed.
            try:
                proof = cloud_usage_accounting.reservation_evidence(self.ledger.db, bound["artifact_id"])
            except (ValueError, sqlite3.Error):
                raise CloudObservationIncomplete("cloud_receipt_unverified") from None
            if proof["reservation"] == receipt:
                return receipt
        return None

    def _continuation_settings(self, body):
        """Keep a split input or exact retry on its verified automatic sender."""
        receipt = self._continuation_receipt(body)
        if (self.pin is not None or not receipt or self.input_binding is None
                or receipt.get("input_binding") != self._input_binding()
                or cloud_policy.cloud_config(self._profile_cfg)[0]["provider"] != "auto"):
            raise CloudObservationIncomplete("cloud_profile_changed")
        pin = cloud_profile_contract.route_contract(
            self._profile_cfg, self.selection, route=self.route, purpose=self.purpose, root=HOME, wait=False)
        # A repair and its original work share an input but have distinct profiles.
        recorded = {**receipt, "provider": cloud_usage_accounting.model_provider(receipt["model"])}
        if (pin is None or pin[self.purpose] != cloud_profile_contract.selection_contract(self.selection)
                or cloud_profile_contract.selection_contract(recorded) not in pin.values()):
            raise CloudObservationIncomplete("cloud_profile_changed")
        # Do not change self.pin: earlier answers and checkpoints have an unpinned scope.
        self._send_pin = pin
        return self._current_settings()

    def _check_send_history(self, request, observation):
        judged = {}

        def send_block_reason():
            # An exact recovery miss is not proof of no prior send: old
            # envelopes and incomplete receipts use the reservation guard.
            self.commit_guard()
            try:
                # The previous prompt's temporary send authority ends with that prompt.
                self._send_pin = self.pin
                body = self._body(*request)
                judged["cloud_llm"] = self._current_settings()
                if judged["cloud_llm"]["provider"] != self.selection["provider"]:
                    judged["cloud_llm"] = self._continuation_settings(body)
                reason = cloud_policy.request_send_block_reason(self.ledger,
                    {"cloud_llm": judged["cloud_llm"]}, body,
                    route=self.route, project_id=self.project_id, message_id=self.message_id,
                    unit_key=self.unit_key, owner=self.owner, selection=self.selection,
                    input_binding=self._input_binding(), answer_current=self._answer_current,
                    verify_retry=self._verify_sender)
                if reason == "pricing_unverified":
                    # Naming this stop reads the ledger, which only its owner thread may do.
                    judged["code"] = self._blocked_code(reason, settings=judged["cloud_llm"])
                return reason
            except (ValueError, TypeError, KeyError, sqlite3.Error, cloud_client.CloudError) as error:
                _history_read_error("request_send_block_reason", error, observation=observation)
                # Only the guard's own classification names the stop; any other
                # error (a locked database, say) may be gone by the next pass.
                refusal = getattr(error, "history_refusal", None)
                self._shared_accounting_refused = getattr(error, "shared_accounting", False) is True
                blocked_error = self._history_denial(refusal)
                if getattr(error, "verified_repeat", False) is True:
                    self._verified_repeat = True
                blocked_error.history_refusal = refusal if type(refusal) is str else None
                blocked_error.retry_cap_reached = getattr(error, "retry_cap_reached", False) is True
                raise blocked_error from None

        blocked = self.dispatch(send_block_reason, result=True)
        if blocked:
            code = judged.get("code") or self._blocked_code(blocked, settings=judged.get("cloud_llm"))
            self._refuse("pre_send", code, stop=blocked)
            # Only a history-checked fresh request may use caller local fallback.
            self.commit_guard()
            _send_blocked(blocked)
            raise CloudFallback("cloud_send_blocked")

    def _send_fresh(self, request, http_deadline):
        prompt, tokens, prefix, response_format = request
        capacity = self._current_settings(sending=True)["max_concurrency"]
        self._effect_started = True   # admission to new request work
        with cloud_backlog.request_slot(HOME, capacity) as held:
            if not held:
                self._refuse("pre_send", "cloud_capacity")
                raise CloudBusy("cloud_capacity")
            return self.client.complete(prompt, deadline=http_deadline, max_tokens=tokens,
                before_attempt=self.guard, reserve_fn=self.reserve, after_result=self.result,
                cache_prefix=prefix,
                **({"response_format": response_format} if response_format is not None else {}))

    def __call__(self, prompt, *, deadline, max_tokens, response_schema=None, schema_name=None, **unused):
        """Answer ``prompt``; ``response_schema`` (the local JSON schema named ``schema_name``)
        is sent as structured output when the selected profile sends schemas."""
        observation = ({'recovery_path': 'unknown'}
                       if self.route == 'reextract' and self.message_id is not None else None)
        self.refusal = self.provider_stop = None
        self._shared_accounting_refused = False
        try:
            http_deadline = min(self.deadline, deadline) - COMMIT_MARGIN
            if time.monotonic() >= http_deadline:
                raise CloudObservationIncomplete("cloud_unit_deadline")
            # a prompt led by one of the caller's fixed heads (repair heads included) marks it
            # as the cache prefix; a head under the provider's minimum length is simply not cached
            prefix = next((head for head in self._cache_heads if prompt.startswith(head)), None)
            selected_tokens = self.selection["max_tokens"]
            tokens = max_tokens if selected_tokens is None else selected_tokens
            response_format = self._response_format(response_schema, schema_name)
            request = (prompt, tokens, prefix, response_format)
            self._last_request = request
            saved = self.dispatch(lambda: self._recover_answer(request, observation, http_deadline), result=True)
            if saved is not None:
                answer = self._adopt_answer(saved)
            else:
                self._check_send_history(request, observation)
                answer = self._send_fresh(request, http_deadline)
            self.commit_guard()
            return answer
        except CloudObservationIncomplete:
            raise
        except CloudFallback as error:
            if str(error) == "cloud_unit_changed":
                self.discard()
            raise
        except (writer_lock.RunLockLost, cloud_client.CloudNotSent):
            raise
        except Exception as exc:
            # Client errors contain fixed categories; no remote body enters local errors.
            raise CloudFallback("cloud_unit_failed") from exc


def _account_stop_refusal(refusal):
    """Whether ``refusal`` is a pre-send stop for a provider's account stop no other provider takes over."""
    return (type(refusal) is tuple and len(refusal) == 2 and refusal[0] == "pre_send"
            and refusal[1] in cloud_send_admission.ACCOUNT_STOPS)


def _terminal_loss(unit):
    """The installation's current permanent cloud-loss code for this unit's provider, or None."""
    try:
        settings = _replacement_settings(unit)
    except Exception:
        settings = None
    try:
        live = load_config()
    except Exception:
        live = getattr(unit, "_profile_cfg", None)
    provider = getattr(unit, "selection", {}).get("provider") \
        if isinstance(getattr(unit, "selection", None), Mapping) else None
    try:
        key_present = (bool(cloud_policy.provider_key(provider, HOME)) if provider is not None
                       else bool(cloud_policy.selected_key(HOME, live)))
    except Exception:
        key_present = None
    return cloud_request_guard.terminal_loss_code(live, root=HOME, provider=provider, settings=settings,
                                                  key_present=key_present)


def _replacement_settings(unit):
    """The settings a terminal-loss replacement receipt must bind to.

    A pinned unit's ordinary settings accessor raises the same terminal
    refusal this replacement is trying to record. The contract resolver's
    settings are still valid independently of the absent key, so use them
    without entering that refusal path."""
    if getattr(unit, "pin", None) is not None:
        state = cloud_profile_contract.resolve_contract(
            load_config(), unit.pin, route=unit.route, purpose=unit.purpose, root=HOME, wait=False)
        if state.settings is not None:
            return state.settings
    return unit._current_settings()


def _terminal_loss_refusal(refusal):
    return (type(refusal) is tuple and len(refusal) == 2 and refusal[0] == "pre_send"
            and refusal[1] in cloud_request_guard.TERMINAL_LOSS_CODES)


def supersede_refused(unit, local_admits=None, restart_member=False, guard_previous_generations=False):
    """Whether the request ``unit``'s last call was refused for is now ended by local replacement.

    Only a ``history`` refusal (the unit's own paid history stopped the send), an account
    stop or a matching terminal cloud-loss refusal is judged; the write is
    :meth:`CloudInferenceUnit.supersede_local`, which applies the
    account stop only where ``local_admits`` confirms local work takes the member over and,
    with ``restart_member``, ends the member's other facts requests too. Any
    refusal or read failure is False: the unit keeps its hold. A lost run lock propagates.
    Unverifiable shared totals refuse every replacement, so a call they refused is not judged
    again here: that would only re-read the period's history while holding the write lock."""
    if getattr(unit, "_shared_accounting_refused", False) is True:
        return False
    refusal = getattr(unit, "refusal", None)
    terminal_loss = _terminal_loss(unit)
    if not (type(refusal) is tuple and len(refusal) == 2
            and (refusal[0] == "history" or _account_stop_refusal(refusal)
                 or (_terminal_loss_refusal(refusal) and terminal_loss == refusal[1]))):
        return False
    try:
        ended = unit.supersede_local(local_admits=local_admits,
                                     **({'guard_previous_generations': True} if guard_previous_generations else {}),
                                     **({'restart_member': True} if restart_member else {}))
    except (cloud_client.CloudError, CloudFallback, ValueError, TypeError, KeyError,
            RuntimeError, sqlite3.Error, OSError, RecursionError, ArithmeticError):
        return False
    # Nothing ended (no history, or only free attempts) proves nothing: the refusal holds.
    return type(ended) is list and bool(ended)


def _client_class(selection):
    return provider_registry.PROVIDER_MODULES[selection['provider']].client_class()


def _context_local_request(ledger, cfg, prompt, *, project_id, message_id, unit_key, owner):
    """The wire body the selected profile's client would send for this patient-context prompt, built on demand."""
    def request():
        from types import SimpleNamespace
        settings = resolve_cloud_settings(cfg)
        selection, errors = cloud_profile_contract.resolve_profile(
            cfg, route='patient_context', purpose='patient_context', root=HOME,
            ledger=ledger, ordered=True, distribution_key=('patient_context', project_id))
        if selection is None:
            raise cloud_client.CloudError('budget_exceeded', 'cloud_unit_unresolved')
        settings = cloud_profile_contract.selection_settings(
            cfg, settings, selection, route='patient_context', purpose='patient_context', root=HOME)
        if settings is None:
            raise cloud_client.CloudError('budget_exceeded', 'cloud_unit_unresolved')
        tokens = cloud_policy.selection_max_tokens(selection)
        body = _client_class(selection).body(
            SimpleNamespace(model=selection['model'], effort=selection['effort']), prompt, tokens, None)
        candidate = cloud_request_guard._request_identity(settings, body, route='patient_context',
            project_id=project_id, message_id=message_id, unit_key=unit_key,
            owner=owner, selection=selection, input_binding=None)
        return candidate, body
    return request


def guard_context_local(ledger, cfg, prompt, *, project_id, message_id, unit_key, owner,
                        allow_supersede=False):
    """Check patient-context paid history against the wire body the selected profile's client would send.

    ``allow_supersede`` also passes what :func:`supersede_context_local` would record as
    replaced, and returns those reservation ids; the check itself writes nothing."""
    return cloud_request_guard.guard_local_fallback(ledger, route='patient_context', project_id=project_id,
        message_id=message_id, unit_key=unit_key, allow_supersede=allow_supersede,
        request_factory=_context_local_request(ledger, cfg, prompt, project_id=project_id,
            message_id=message_id, unit_key=unit_key, owner=owner))


def supersede_context_local(ledger, cfg, prompt, *, project_id, message_id, unit_key, owner):
    """Record this unit's paid requests of the same prompt as replaced by local work.

    Runs inside the caller's transaction, beside the local result it commits with; returns
    the newly written disposition rows (see :func:`cloud_request_guard.supersede_local_tx`)."""
    return cloud_request_guard.supersede_local_tx(ledger, route='patient_context', project_id=project_id,
        message_id=message_id, unit_key=unit_key,
        request_factory=_context_local_request(ledger, cfg, prompt, project_id=project_id,
            message_id=message_id, unit_key=unit_key, owner=owner))


def guard_reextract_local(ledger, cfg, prompt, *, project_id, message_id, unit_key,
                          owner, input_binding):
    """guard_local_fallback for the superseded local migration (reextract).

    The common path keeps its accounting snapshot, verified history, tally
    and repeated-request checks; this entry's stricter rule lives in the
    request factory: every retained request must carry a valid
    logical_request_fp that differs from this request's. A same, absent or
    malformed fingerprint always holds, even where the generic guard would
    allow a confirmed rejection. Empty verified history never builds a
    candidate, matching guard_local_fallback."""
    def request():
        rows = cloud_request_guard._verified_request_history(
            ledger, route='reextract', project_id=project_id,
            message_id=message_id, unit_key=unit_key)
        settings = resolve_cloud_settings(cfg)
        selection, errors = cloud_profile_contract.resolve_profile(
            cfg, route='reextract', purpose='backlog', root=HOME, ledger=ledger, ordered=True,
            distribution_key=('reextract', unit_key))
        if selection is None:
            raise cloud_client.CloudError('budget_exceeded', 'cloud_unit_unresolved')
        settings = cloud_profile_contract.selection_settings(
            cfg, settings, selection, route='reextract', purpose='backlog', root=HOME)
        if settings is None:
            raise cloud_client.CloudError('budget_exceeded', 'cloud_unit_unresolved')
        tokens = cloud_policy.selection_max_tokens(selection)
        from types import SimpleNamespace
        body = _client_class(selection).body(
            SimpleNamespace(model=selection['model'], effort=selection['effort']), prompt, tokens, None)
        candidate = cloud_request_guard._request_identity(
            settings, body, route='reextract', project_id=project_id,
            message_id=message_id, unit_key=unit_key, owner=owner,
            selection=selection, input_binding=input_binding)
        new_fp = candidate.get('logical_request_fp')
        for row in rows:
            meta = cloud_policy._receipt_meta(row['meta'])
            fp = meta.get('logical_request_fp') if isinstance(meta, dict) else None
            if (not isinstance(fp, str) or re.fullmatch(r'[0-9a-f]{64}', fp) is None
                    or fp == new_fp):
                raise cloud_client.CloudError('budget_exceeded', 'cloud_unit_unresolved')
        return candidate, body
    cloud_request_guard.guard_local_fallback(ledger, route='reextract', project_id=project_id,
        message_id=message_id, unit_key=unit_key, request_factory=request)


def resolve_cloud_settings(cfg, *, route=None, root=None):
    if not cfg:
        # an unreadable config (load_config's {}) never auto-enables the paid
        # route: a real config always carries mcs_login_id, so {} means unread
        return cloud_policy.cloud_config({})[0]
    return cloud_policy.resolve_settings(cfg, HOME if root is None else root, route=route)[0]


# Reuse key: the provider and its fixed request shape. The inference rule
# versions live in each caller's own contract (EXTRACT_VERSION, the context
# CONTRACT/plan/rule), so a rule change rebuilds every patient while code
# releases that leave the rules alone do not re-send or hide results.
_CLOUD_CONTRACT = anthropic_client.provider_contract(*anthropic_client.ORIGINAL_CONTRACT)


def cloud_provider_contract_keyless(cfg, *, route="reextract", purpose="backlog"):
    """Resolve the configured provider contract while treating every provider key as present."""
    settings, errors = cloud_policy.resolve_settings(
        cfg if cfg is not None else {}, HOME, available_providers=provider_registry.CLOUD_PROVIDERS)
    if errors:
        raise CloudFallback("cloud_profile_invalid")
    selection, errors = cloud_profile_contract.profile_for_settings(
        cfg if isinstance(cfg, dict) else {}, settings, route=route, purpose=purpose)
    if errors or selection is None:
        raise CloudFallback("cloud_profile_invalid")
    return cloud_provider_contract(selection=selection)


def cloud_provider_contract(cfg=None, *, route="reextract", purpose="backlog", selection=None):
    if selection is None:
        cfg = load_config() if cfg is None else cfg
        selection, errors = cloud_profile_contract.resolve_profile(cfg, route=route, purpose=purpose, root=HOME)
        if errors or selection is None:
            raise CloudFallback("cloud_profile_invalid")
    contract = cloud_profile_contract.request_contract(selection["provider"], selection["model"],
                                                      selection.get("effort"))
    if contract is None:
        raise CloudFallback("cloud_profile_invalid")
    return contract


def supported_cloud_contracts(model=None):
    """Enumerate the existing finite provider contracts, optionally for one model."""
    return tuple(module.provider_contract(selected, effort)
                 for module in provider_registry.PROVIDER_MODULES.values()
                 for selected, effort in sorted(module.VALID_MODEL_EFFORTS, key=lambda pair: (pair[0], pair[1] or ""))
                 if model is None or selected == model)


def is_supported_cloud_contract(contract):
    return isinstance(contract, dict) and contract in supported_cloud_contracts(contract.get("model"))


def verify_cloud_repair_evidence(db, *, reservation_artifact_id, reservation_id, route,
                                  project_id, message_id, unit_key, owner, prompt, answer_text, contract,
                                  purpose="quality_repair", finish_reason="stop"):
    """Validate one repaired answer against its settled request and exact response."""
    if (type(reservation_artifact_id) is not int or not isinstance(reservation_id, str)
            or not isinstance(unit_key, str) or not unit_key or not isinstance(owner, dict)
            or not isinstance(prompt, str) or not isinstance(answer_text, str)
            or purpose not in ("backlog", "patient_context", "quality_repair")
            or finish_reason not in ("stop", "length")
            or not is_supported_cloud_contract(contract)):
        raise ValueError("cloud_repair_evidence_invalid")
    try:
        encoded = answer_text.encode("utf-8")
        evidence = cloud_policy.reservation_evidence(db, reservation_artifact_id)
        reservation, result = evidence["reservation"], evidence["result"]
        if len(encoded) > cloud_client.response_limit(reservation["max_tokens"]):
            raise ValueError("cloud_repair_evidence_invalid")
        selected = {"provider": contract["backend"], "model": reservation["model"],
                    "effort": reservation["effort"]}
        profile = reservation["profile"]
        expected_request = cloud_request_guard._logical_request_fp({"instructions": cloud_client.SYSTEM, "input": prompt})
        if (reservation["reservation_id"] != reservation_id or reservation["route"] != route
                or reservation["project_id"] != project_id or reservation["message_id"] != message_id
                or reservation["unit_key"] != unit_key or reservation["owner"] != owner
                or reservation["logical_request_fp"] != expected_request
                or cloud_provider_contract(selection=selected) != contract
                or not cloud_policy.profile_contract_valid(
                    selected["provider"], selected["model"], selected["effort"], profile, reservation["max_tokens"])
                or profile is not None and reservation["max_tokens"] != cloud_policy.PURPOSE_MAX_TOKENS[purpose]
                or result.get("answer_text_sha256_v1") != hashlib.sha256(encoded).hexdigest()
                or result.get("answer_finish_reason_v1") != finish_reason):
            raise ValueError("cloud_repair_evidence_invalid")
        return evidence
    except (KeyError, TypeError, UnicodeError, sqlite3.Error, CloudFallback) as error:
        raise ValueError("cloud_repair_evidence_invalid") from error
