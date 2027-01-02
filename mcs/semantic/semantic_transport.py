"""Local semantic inference transport and its process-local/durable retry state."""
import safe_io
import json
import os
import sys
import time
from collections.abc import Mapping, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial, wraps
from typing import NamedTuple

import local_llm
import semantic_runtime as runtime
from mcs_util import HOME, load_config, json_object

LLM_ENDPOINT = local_llm.ENDPOINT
LLM_MODEL = local_llm.MODEL
_LLM_EPIN, _LLM_MPIN = LLM_ENDPOINT, LLM_MODEL
_job_model = ContextVar("semantic_job_model", default=None)
_inference_trace = ContextVar("semantic_inference_trace", default=None)
_inference_requests_trace = ContextVar("semantic_inference_requests_trace", default=None)
_inference_target = ContextVar("semantic_inference_target", default=None)
_inference_generation = ContextVar("semantic_inference_generation", default=None)
_inference_purpose = ContextVar("semantic_inference_purpose", default="backlog")
_job_providers = ContextVar("semantic_job_providers", default=None)
_member_dispatch = ContextVar("semantic_member_dispatch", default=None)
_local_model_scope = ContextVar("semantic_local_model_scope", default=None)
_summary_request = ContextVar("semantic_summary_request", default=None)
_judging = ContextVar("semantic_local_judging", default=False)


@contextmanager
def local_judgment():
    """Keep the local judge's fixed call budget through direct and scheduled transports."""
    token = _judging.set(True)
    try:
        yield
    finally:
        _judging.reset(token)


@contextmanager
def quality_repair():
    """Select the repair profile only while executing a reserved QC repair."""
    purpose = _inference_purpose.set("quality_repair")
    model = _job_model.set(_job_model.get())
    try:
        # Summary partitioning needs the repair ceiling before the first request.
        _select_member_provider()
        yield
    finally:
        _job_model.reset(model)
        _inference_purpose.reset(purpose)


@contextmanager
def inference_targets(generation=None):
    token = _inference_target.set(None)
    generation_token = _inference_generation.set(generation)
    try:
        yield
    finally:
        _inference_generation.reset(generation_token)
        _inference_target.reset(token)


def set_inference_target(message_id, phase="facts"):
    _inference_target.set((message_id, phase))
    _select_member_provider()


def jev_request_target(body):
    """Bind a posting reservation to its own stage, independently of the thread root."""
    # Relation checks run after the summaries, so the last summary's target
    # is not the trigger. The relation request already names that message.
    if body.get("questions", {}).keys() == {"relation"}:
        trigger = body["state"]["target"]["id"]
        if not isinstance(trigger, str) or not trigger.startswith("m") or not trigger[1:].isdecimal():
            return None
        return int(trigger[1:]), "relation"
    return _inference_target.get()


def _select_member_provider():
    dispatch = _member_dispatch.get()
    if dispatch is not None:
        # The local/owned route is fixed at member selection — before any
        # persisted-chunk read — so expected_provider/contract reflect the
        # producer the member will actually use.
        dispatch()


@contextmanager
def trace_inference():
    """Capture accepted responses inside one source-bound stage."""
    providers = []
    token = _inference_trace.set(providers)
    try:
        yield providers
    finally:
        _inference_trace.reset(token)


def _record_inference(provider):
    providers = _inference_trace.get()
    if providers is not None and provider is not None:
        providers.append(provider)


@contextmanager
def trace_inference_requests():
    """Capture restored paid reservation ids and models from cached stage parts."""
    restored = {"requests": [], "models": []}
    token = _inference_requests_trace.set(restored)
    try:
        yield restored
    finally:
        _inference_requests_trace.reset(token)


def _record_restored_inference(requests, model=None):
    restored = _inference_requests_trace.get()
    if restored is None:
        return
    if isinstance(requests, list):
        for item in requests:
            if isinstance(item, str) and item not in restored["requests"]:
                restored["requests"].append(item)
    if isinstance(model, str) and model and model not in restored["models"]:
        restored["models"].append(model)


def llm_conf(cfg: dict | None = None) -> tuple[str, str]:
    """(endpoint, model) — local_llm.url/local_llm.model over the pinned
    defaults; patched module constants take precedence (test seam)."""
    ep, mdl = local_llm.resolve(
        cfg if cfg is not None else load_config())
    if LLM_ENDPOINT != _LLM_EPIN:
        ep = LLM_ENDPOINT
    if LLM_MODEL != _LLM_MPIN:
        mdl = LLM_MODEL
    return ep, mdl


def llm_model(cfg: dict | None = None) -> str:
    return llm_conf(cfg)[1]


@contextmanager
def local_model_scope(model: str | None = None):
    """Fix the local model for one operation; an unnamed one is read at most once, on first use.

    A nested unnamed scope shares the enclosing value."""
    outer = _local_model_scope.get()
    if model is None and outer is not None:
        yield
        return
    token = _local_model_scope.set({"model": model})
    try:
        yield
    finally:
        _local_model_scope.reset(token)


def config_model_scope(cfg: dict | None):
    """Scope the local model of a supplied config without opening host configuration.

    With no config the host's is read at most once, on first use."""
    return local_model_scope(None if cfg is None else llm_model(cfg))


def with_local_model_scope(fn):
    """Run one scan under a single lazily read local model."""
    @wraps(fn)
    def scoped(*args, **kwargs):
        with local_model_scope():
            return fn(*args, **kwargs)
    return scoped


def scoped_local_model() -> str:
    """The local model that decides whether a locally produced artifact is current."""
    holder = _local_model_scope.get()
    if holder is None:
        return llm_model()
    if holder["model"] is None:
        holder["model"] = llm_model()
    return holder["model"]


def inference_model() -> str:
    """Identify the actual backend without changing the shared source/cache contract."""
    provider = _job_model.get()
    return provider.model if provider is not None else llm_model()


def inference_contract():
    """Return the fixed request contract of the active cloud producer."""
    provider = _job_model.get()
    return dict(provider.contract) if provider is not None else None


def inference_generation():
    return _inference_generation.get()


def paid_answer_current(contract):
    import cloud_profile_contract
    return cloud_profile_contract.answer_current(load_config(), contract, route="semantic_backlog",
                                                 purpose=_inference_purpose.get(), root=HOME)


def inference_receipt():
    """Return the last completed cloud reservation for the active producer."""
    provider = _job_model.get()
    if provider is None or not provider.completed_reservations:
        return None
    return dict(provider.completed_reservations[-1])


def record_cloud_validation_failure(error):
    """Annotate the active paid cloud answer as rejected by local validation."""
    provider = _job_model.get()
    receipt = inference_receipt()
    ledger = getattr(provider, 'ledger', None)
    if provider is None or receipt is None or ledger is None:
        return
    import cloud_usage_record
    def write():
        cloud_usage_record.record_validation_failure_tx(ledger, receipt, failure_reason=error)
    if ledger.db.in_transaction:
        write()
    else:
        ledger.db.execute('BEGIN IMMEDIATE')
        with ledger.db:
            write()


def repair_answer_record(prompt, value, previous_requests):
    """Return the replay record of one new cloud answer, or None.

    The answer is kept up to the read bound of its own reservation, the bound
    the transport read it with and ``verify_cloud_repair_evidence`` checks,
    so a long answer the transport accepted stays provable."""
    receipt, contract = inference_receipt(), inference_contract()
    if (not isinstance(value, str) or receipt is None or contract is None
            or receipt.get('reservation_id') in previous_requests):
        return None
    import cloud_client
    import hashlib
    try:
        if len(value.encode('utf-8')) > cloud_client.response_limit(receipt.get('max_tokens')):
            return None
        prompt_sha256 = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    except (UnicodeError, ValueError):
        return None
    return {'text': value, 'prompt_sha256': prompt_sha256, 'reservation_id': receipt.get('reservation_id'),
            'contract': contract, 'unit_key': receipt.get('unit_key'), 'owner': receipt.get('owner')}


def local_repair_answer_record(prompt, value):
    """Return the replay record of one answer the local model gave, or None.

    Call it only when ``trace_inference`` saw exactly the local model accept this
    call. A cloud answer without a usable receipt must stay unproven, never local."""
    import bounded_http
    import hashlib
    try:
        text = value.encode('utf-8')
        if len(text) > bounded_http.MAX_RESPONSE_BYTES_CEILING:
            return None
        prompt_sha256 = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
    except (AttributeError, UnicodeError):
        return None
    return {'backend': 'local', 'text': value, 'text_sha256': hashlib.sha256(text).hexdigest(),
            'prompt_sha256': prompt_sha256, 'model': llm_model()}


def inference_provider() -> str:
    """Identify the current inference backend without inferring old provenance."""
    provider = _job_model.get()
    if provider is None:
        return 'local'
    return provider.selection['provider']


def inference_requests() -> list:
    """Keep actual paid calls distinct from reused local or cloud stage results."""
    providers = _job_providers.get()
    if providers is None:
        provider = _job_model.get()
        providers = [provider] if provider is not None else []
    else:
        current = _job_model.get()
        providers = [p for p in providers if p is not current] + ([current] if current is not None else [])
    return [r["reservation_id"] for provider in providers for r in provider.completed_reservations]


# LLMNotSent stages that prove nothing was dispatched — every CloudNotSent
# subclass lands here through not_sent_reason; settled chunks keep receipts.
# The local path only runs after every provider is proven not possibly_sent,
# so its refusals cannot taint cloud receipts either.  Admission verdicts are
# dynamic (llm_admission:<state>) and checked by prefix at the discard site.
_PRESEND_REFUSAL_STAGES = frozenset({
    "cloud_not_sent", "cloud_unit_unresolved", "cloud_superseded_local", "cloud_owner_transaction",
    "cloud_deadline", "cloud_budget_blocked", "cloud_pricing_unverified", "checkpoint_unverified",
    "cloud_capacity", "cloud_profile_unavailable", "realtime_target",
    "probe_unsent", "long_output_needs_budget", "llm_turn_busy",
    "llm_unreachable", "llm_unavailable"})
# An unreadable observation cannot prove scope loss even after a paid response.
_NON_DISCARD_STAGES = _PRESEND_REFUSAL_STAGES | {'cloud_guard'}

# Stage of a member whose local path is refused. The name alone proves no
# unsent call: the refusal carries ``unsent`` when this pass cannot have sent
# the member's request, ``parked`` when this pass proved that request ended
# for good while the local-path check (local_fallback_allowed: a live cloud chunk
# or an unproven chunk of the local model) still refuses it, and otherwise
# ``worker_wait`` when this process may not send the phase and the backlog
# worker may still lift it (the member's own paid unit, or its cloud prefix).
# ``restart_local`` marks no hold at all: the member's facts requests are all ended
# and its stage, which read cloud chunks, must run again from the first one, or a
# summary part sized for the cloud must be planned again for the local model.
LOCAL_REFUSED_STAGE = "cloud_fallback_unavailable"

# LLMNotSent stages bound to the member target being inferred — the member's
# own paid unit, possibly-sent trace, or local-fallback provenance held, not
# the job's generation/permission/lease. A member-level hold must not stop
# the other members' pass: the held member waits, the rest still run.
MEMBER_HOLD_STAGES = frozenset({
    "cloud_unit_unresolved", "cloud_superseded_local", "cloud_target_unverified", "realtime_target",
    LOCAL_REFUSED_STAGE, "cloud_capacity", "cloud_guard",
    "cloud_profile_unavailable"})

# Guard verdicts (cloud_request_guard.REPEAT_REFUSALS) whose earlier result of the
# same request is settled. ``repeat_unsettled`` also refuses the send, but its
# outcome may still settle without any input change.
_SETTLED_REPEAT_REFUSALS = frozenset({"repeat_success", "repeat_failed"})

# fetch_jobs.reason_code of a job a process that may not send left for the
# backlog worker: the worker selects it without waiting for next_try.
WORKER_WAIT_REASON = "cloud_worker_wait"

# fetch_jobs.reason_code of a job parked for the hour (``parked``): a member's
# cloud request was proven ended and the member still may not take the local
# path (refused chunk rows, or another request still owns it).
HANDOVER_REFUSED_REASON = "cloud_handover_refused"


class CloudLaneAdmission(NamedTuple):
    """The cloud backlog lane's shared send/scope decision and the settings it read."""
    open: bool
    settings: dict
    semantic: dict
    errors: tuple


def cloud_send_capabilities(cfg, *, settings=None, local_only=False) -> dict:
    """Which semantic cloud phases this process may send, from one configuration.

    ``semantic.judge=local`` keeps every semantic phase local, the summary stage included."""
    import cloud_policy
    if local_only or cloud_policy.semantic_kept_local(cfg, root=HOME):
        return {"worker": False, "summary": False, "any": False}
    cfg_dict = settings if isinstance(settings, dict) else cfg if isinstance(cfg, dict) else {}
    worker = cloud_policy.route_open("semantic_backlog", cfg_dict)
    summary = cloud_policy.semantic_summary_route_open(cfg if isinstance(cfg, dict) else {})
    return {"worker": worker, "summary": summary, "any": worker or summary}


def cloud_lane_admission(cfg, *, lane, project_id=None) -> CloudLaneAdmission:
    """The cloud-only lane's live admission, shared by selection and the job recheck."""
    import cloud_inference
    import cloud_policy
    from semantic_policy import local_judge, runtime_config
    settings = cloud_inference.resolve_cloud_settings(cfg)
    semantic, errors = runtime_config(cfg)
    open_ = (lane == "backlog" and not errors and semantic["mode"] != "off"
             and not local_judge(semantic)
             and settings["mode"] == "on" and "semantic_backlog" in settings["routes"]
             and cloud_send_capabilities(cfg, settings=settings)["worker"]
             and bool(cloud_policy.selected_key(cfg=cfg)))
    if project_id is not None:
        open_ = open_ and (
            (settings["project_ids"] is None or project_id in settings["project_ids"])
            and project_id not in settings["exclude_project_ids"]
            and (semantic["project_ids"] is None or project_id in semantic["project_ids"]))
    return CloudLaneAdmission(open_, settings, semantic, tuple(errors))


def _phase_source_occurrences(occurrences, message_id, phase):
    """The (member, source_binding) pairs a phase reads: its own member for facts, else the thread."""
    return [item for item in occurrences if item[0] == message_id] if phase == 'facts' else occurrences


def _generation_with_local_judge(cfg):
    """The one config change allowed for recovery from a Jev or omitted judge."""
    semantic = cfg.get("semantic", {})
    if not isinstance(semantic, dict) or semantic.get("judge", "jev") != "jev":
        return None
    return runtime.config_generation({**cfg, "semantic": {**semantic, "judge": "local"}})


def facts_restarted_at(db, project_id, message_id):
    """Artifact id from which a member's facts are local work only, or None.

    See cloud_request_guard.facts_ended_at; the source is the one a facts request binds."""
    import cloud_request_guard
    from inference_dependency_loss import source_binding
    from mcs_util import payload_hash
    binding = source_binding(db, project_id, message_id)
    if binding is None:
        return None
    return cloud_request_guard.facts_ended_at(
        db, route='semantic_backlog', project_id=project_id, target_id=message_id,
        source=payload_hash(_phase_source_occurrences([(message_id, binding)], message_id, 'facts')))


@contextmanager
def backlog_inference(ledger, cfg, job, deadline, current, transport, *, local_fallback=None,
                      fallback_current=None, restart_facts=False, local_only=False):
    """Route historical semantic inference through the existing cloud budget guards.

    ``restart_facts``: the caller runs a member's facts stage again from the first chunk when
    a refusal carries ``restart_local``. Only then may the member's paid facts requests be ended
    together for local work; without it a member with a paid prefix stays held."""
    import cloud_mode
    import cloud_inference
    import cloud_client
    import cloud_policy
    import cloud_request_guard
    import cloud_send_admission
    import sqlite3
    import writer_lock
    from mcs_util import payload_hash
    pl = runtime.parse_payload(job)
    cfg_dict = cfg if isinstance(cfg, dict) else {}
    # A key arriving mid-job must not enable a send the original judge excluded.
    send_capabilities = cloud_send_capabilities(cfg_dict, local_only=local_only)
    send_open = send_capabilities["any"]
    local_judge = local_only or not send_open and cloud_policy.semantic_kept_local(cfg_dict, root=HOME)
    targets = pl.get("targets") or [job["message_id"]]
    # Ownership is decided on the job's payload targets: reservations bind
    # the member target, never the thread root, so a root-only check misses
    # member units while a project-wide check would hold independent targets.
    # It reopens recovery only inside the configured scope: a revoked scope
    # still yields no transport for an owned target.
    # Ownership is durable and precedes settings: an owned target stays
    # held unless the config itself declares the retirement — explicit
    # off/dry_run or a verifiable route/project exclusion. A computed
    # 'off' (mode omitted, key unreadable) proves nothing.
    reserved = cloud_request_guard.owns_any_request(ledger.db, route="semantic_backlog",
                                                    project_id=job["project_id"], message_ids=targets)
    cloud_loss = cloud_request_guard.terminal_loss_code(cfg, root=HOME) if reserved else None
    decision = cloud_request_guard.owned_unit_decision(
        cfg, route="semantic_backlog", project_id=job["project_id"], owned=reserved,
        off_reason=cloud_loss, progress=True, history=True)
    owned = reserved and decision.keeps_cloud
    if not send_open and not owned:
        yield None
        return
    scope_snapshot = None
    if (cloud_policy.history_target_ready(ledger.db, job["project_id"], job["message_id"])
            and cloud_policy.history_thread_ready(ledger.db, job["project_id"], job["message_id"])):
        scope_snapshot = cloud_policy.history_thread_snapshot(ledger.db, job['project_id'], job['message_id'])
    if scope_snapshot is None:
        if owned:
            raise runtime.LLMNotSent('cloud_source_unverified')
        yield None
        return
    if cloud_mode._cloud_mode(ledger, cfg, "semantic_backlog", job["project_id"],
                              send_open=send_open) != "on" and not owned:
        # A closed send route retires new sends, never the unit a prior
        # reservation created: owned targets still reach recovery/hold.
        yield None
        return
    lock_lost = None

    def dispatch(call, **unused):
        # A lost run lock leaves the reservation held; callbacks must not write.
        if lock_lost is not None:
            raise lock_lost
        return call()

    def request(call, *args, **kwargs):
        nonlocal lock_lost
        try:
            return transport(call, *args, **kwargs)
        except writer_lock.RunLockLost as error:
            lock_lost = error
            raise

    def scoped_current():
        return current() and cloud_policy.history_thread_snapshot(
            ledger.db, job["project_id"], job["message_id"]) == scope_snapshot

    unit_key = f"semantic:{job['job_id']}:{pl.get('generation', '')}"
    generation = runtime.config_generation(cfg)
    local_generation = _generation_with_local_judge(cfg_dict) if owned else None
    providers = {}
    profile_errors = (cloud_inference.CloudFallback, TypeError, ValueError, KeyError, AttributeError, OSError)
    history_errors = (sqlite3.Error, cloud_client.CloudError, cloud_inference.CloudObservationIncomplete)

    def member_config(binding):
        # The initial automatic view may expose another provider's model and
        # profiles. Select each new member from a single current view.
        if _inference_target.get() is None:
            return cfg, False
        live = cloud_inference.live_config()
        live_generation = runtime.config_generation(live)
        if live_generation == generation:
            return live, False
        # Only a switch to or from local can admit a history lookup. The
        # original input binding still includes the execution generation.
        if (owned and binding is not None and
                (live_generation == local_generation or _generation_with_local_judge(live) == generation)):
            return live, True
        raise cloud_inference.CloudObservationIncomplete("cloud_config_unverified")

    def get_provider(purpose, mid, identity=None):
        # Construction restores the paid provider and its original scope. Bind
        # before reading chunks or planning parts, and share only this input's
        # unit across its calls. The durable job key stays the same.
        owner = {"semantic_target_id": mid, "semantic_thread_root": job["message_id"]}
        binding = None
        if identity is not None:
            _, source, phase = identity
            owner.update(semantic_source=source, semantic_generation=_inference_generation.get(),
                         semantic_phase=phase)
            binding = payload_hash(owner)
        key = purpose, mid, binding
        if key not in providers:
            import semantic_llm
            import semantic_summary_chunks
            unit_cfg, recovery_only = member_config(binding)
            selected = cloud_inference.CloudInferenceUnit(
                ledger, unit_cfg, route="semantic_backlog", purpose=purpose, project_id=job["project_id"],
                semantic_send_open=send_open and not recovery_only, message_id=mid, owner=owner, input_binding=binding,
                unit_key=unit_key,
                deadline=deadline, current=scoped_current, dispatch=dispatch, transport=request,
                cache_heads=(*semantic_llm._CLOUD_CACHE_HEADS,
                             semantic_summary_chunks.SUMMARY_SYSTEM))
            # No caller pin here: only a matching reservation fixes the sender.
            if recovery_only and not selected.provider_fixed:
                raise cloud_inference.CloudObservationIncomplete("cloud_config_unverified")
            providers[key] = selected
        return providers[key]

    try:
        provider = get_provider("backlog", job["message_id"])
    except profile_errors:
        # A member whose paid unit cannot even build a provider holds at its
        # own call; a member proven to own nothing on a closed route never
        # needs one — the job's entry must not fail for it. Config-shape or
        # key-read failures count like an unbuildable profile.
        provider = None

    switched = set()
    possibly_sent_targets = set()

    def send_capable():
        if send_capabilities["worker"]:
            return True
        target = _inference_target.get()
        return bool(send_capabilities["summary"] and target and target[1] == "summary")

    def switch_key(mid):
        target = _inference_target.get()
        return mid, target[1] if target else "facts"

    def target_id():
        target = _inference_target.get()
        return target[0] if target else job["message_id"]

    def thread_occurrences():
        # The thread's (member, source_binding) pairs, or None if any is unproven.
        from inference_dependency_loss import UnbindableSource, thread_source_bindings
        try:
            occurrences = thread_source_bindings(ledger.db, job["project_id"], job["message_id"])
        except UnbindableSource:
            return None
        if not occurrences or any(binding is None for _, binding in occurrences):
            return None
        return occurrences

    def current_unit_identity(mid, *, required=False):
        # The current request's verified (target, semantic_source, phase)
        # tuple — the same identity _semantic_financial_identity returns for
        # reservations. An unproven source keeps the broad ownership hold
        # and refuses the call itself with the specific source or target error.
        target = _inference_target.get()
        if not target or target[0] != mid or not _inference_generation.get():
            return None
        occurrences = thread_occurrences()
        selected = _phase_source_occurrences(occurrences, mid, target[1]) if occurrences is not None else None
        if not selected:
            if required:
                raise runtime.LLMNotSent('cloud_source_unverified' if occurrences is None else 'cloud_target_unverified')
            return None
        return (mid, payload_hash(selected), target[1])

    def target_owned(mid):
        # Per-actual-target ownership on the strict member binding: a member
        # reservation must never take the job-level local switch — its unit
        # still needs recovery or a hold. An alien reservation on the same
        # thread stays a send guard only and never forbids this target's local.
        reserved = cloud_request_guard.owns_member_request(ledger.db, route="semantic_backlog",
                                                           project_id=job["project_id"], target_id=mid,
                                                           identity=current_unit_identity(mid))
        decision = cloud_request_guard.owned_unit_decision(
            cfg, route="semantic_backlog", project_id=job["project_id"], owned=reserved,
            off_reason=cloud_loss if reserved else None, progress=True, history=True)
        return reserved and decision.keeps_cloud

    def member_unbound(mid):
        # The closed-route member may take the existing local() only when its
        # non-ownership is proven in one snapshot: a valid tally, the unit's
        # whole reservation/result history verified, and no live reservation
        # bound to it. Only local work can leave an already discarded phase behind.
        local_transition = local_judge and local_fallback is not None and mid not in possibly_sent_targets
        return cloud_request_guard.unbound_member_history(
            ledger, route="semantic_backlog", project_id=job["project_id"],
            message_id=job["message_id"],
            unit_key=unit_key, target_id=mid,
            identity=current_unit_identity(mid),
            local_generation=_inference_generation.get() if local_transition else None)

    def stays_local(mid):
        return switch_key(mid) in switched and not target_owned(mid)

    def facts_restarted(mid):
        return (restart_facts and _inference_target.get() == (mid, 'facts')
                and facts_restarted_at(ledger.db, job["project_id"], mid) is not None)

    def member_dispatch():
        mid = target_id()
        if facts_restarted(mid):
            # Local work replaced every paid facts request: the cloud never answers this
            # input again, and the stage must read local chunks only.
            switched.add(switch_key(mid))
        if stays_local(mid) or (not send_capable() and member_unbound(mid)):
            _job_model.set(None)
            return
        identity = current_unit_identity(mid)
        try:
            selected = get_provider(_inference_purpose.get(), mid, identity)
        except profile_errors + history_errors:
            _job_model.set(None)
            return
        # A judge change can invalidate every paid answer before the first
        # prompt. Select local before reading facts chunks or planning summary
        # parts, and leave any recoverable generation on the ordinary path.
        if (local_judge and local_fallback is not None and mid not in possibly_sent_targets
                and target_owned(mid)
                and cloud_request_guard.supersede_previous_generation(
                    ledger, project_id=job["project_id"], thread_root=job["message_id"],
                    unit_key=selected.unit_key, identity=identity,
                    generation=_inference_generation.get(),
                    local_admits=lambda: scoped_current() and local_open(mid))):
            switched.add(switch_key(mid))
            selected = None
        _job_model.set(selected)

    def local_refused(mid, *, ended=False, stage=LOCAL_REFUSED_STAGE):
        # ``ended``: this pass proved the member's own request ended for good,
        # so no worker send can continue its persisted cloud prefix.
        error = runtime.LLMNotSent(stage)
        error.unsent = mid not in possibly_sent_targets
        error.parked = (error.unsent and ended
                        and fallback_current is not None and not fallback_current(mid))
        error.worker_wait = (error.unsent and not error.parked and local_fallback is not None
                             and not send_capable()
                             and (target_owned(mid)
                                  or fallback_current is not None and not fallback_current(mid)))
        return error

    def guard_hold(provider=None):
        # A slot or a reservation alone is not a POST. Keep the drain from
        # charging an attempt when a pre-send check refused the member.
        error = runtime.LLMNotSent("cloud_guard")
        error.unsent = provider is None or not provider.possibly_sent
        return error

    def call_local(prompt, timeout, max_tokens=None):
        if not scoped_current():
            raise runtime.LLMNotSent('cloud_fallback_source_changed')
        kwargs = {}
        if timeout is not None:
            kwargs['timeout'] = timeout
        if max_tokens is not None and runtime.accepts_keyword(local_fallback, 'max_tokens'):
            kwargs['max_tokens'] = max_tokens
        result = local_fallback(prompt, **kwargs)
        if not scoped_current():
            error = runtime.LLMNotSent('cloud_fallback_source_changed')
            error.prior_send = True
            raise error
        return result

    def local_open(mid, *, sent=None):
        # local()'s gate apart from whether this lane runs the local model: nothing this
        # pass may have sent (``sent`` overrides the set), no request still owning the
        # member, its non-ownership proven on a closed route, no persisted cloud prefix.
        # Read-only on ledger.db, so it can also judge inside the replacement transaction.
        sent = mid in possibly_sent_targets if sent is None else sent
        if sent:
            return False
        unbound = not target_owned(mid) if send_capable() else member_unbound(mid)
        return unbound and (fallback_current is None or fallback_current(mid))

    def replace_refused(provider, *, sent=None):
        # On a judge transition only the whole-phase check may retire old work.
        # Keep ordinary expiry and account stops for the current generation.
        return cloud_inference.supersede_refused(
            provider, local_admits=lambda: local_open(provider.message_id, sent=sent),
            restart_member=restart_facts, guard_previous_generations=local_judge)

    def local(prompt, timeout, *, ended=False, max_tokens=None):
        nonlocal switched
        mid = target_id()
        if not scoped_current():
            raise runtime.LLMNotSent('cloud_fallback_source_changed')
        if local_fallback is None or not local_open(mid):
            raise local_refused(mid, ended=ended)
        # The stage selected the cloud and may already hold cloud chunks. Answering this
        # prompt would join a local result to them, so the stage starts over instead; its
        # next selection (member_dispatch) is local before any chunk is read. ``ended`` is
        # enough on its own: a request ended by this call may be one facts_restarted cannot
        # attribute to the member's source (a reservation from before that binding).
        # A summary part planned for the cloud's output ceiling is not asked locally
        # either: its caller plans the parts again for the local model (summary_request).
        restart = _job_model.get() is not None and (
            _summary_replans()
            or restart_facts and _inference_target.get() == (mid, 'facts') and (ended or facts_restarted(mid)))
        switched.add(switch_key(mid))
        _job_model.set(None)
        if restart:
            error = runtime.LLMNotSent('cloud_superseded_local')
            error.unsent = error.restart_local = True
            raise error
        return call_local(prompt, timeout, max_tokens=max_tokens)

    def chat(prompt, timeout=None, max_tokens=None):
        mid = target_id()
        if stays_local(mid):
            if local_fallback is None:
                # Only a restarted member is local here: the cloud-only lane hands it on.
                raise local_refused(mid, ended=True, stage='cloud_superseded_local')
            if not local_open(mid):
                raise local_refused(mid, ended=facts_restarted(mid))
            _job_model.set(None)
            return call_local(prompt, timeout, max_tokens=max_tokens)
        if not send_capable() and member_unbound(mid):
            # A member proven unbound on a closed route never builds a
            # CloudInferenceUnit: a missing key or unverifiable config cannot
            # hold its local path. local() re-checks the member binding,
            # persisted-chunk provenance and the source snapshot per call.
            return local(prompt, timeout, max_tokens=max_tokens)
        if not cloud_policy.history_target_ready(ledger.db, job["project_id"], mid):
            raise runtime.LLMNotSent('realtime_target')
        identity = current_unit_identity(mid, required=True)
        try:
            provider = get_provider(_inference_purpose.get(), mid, identity)
        except history_errors:
            raise guard_hold() from None
        except profile_errors as error:
            raise runtime.LLMNotSent('cloud_profile_unavailable') from error
        _job_model.set(provider)
        _failed(None)
        sent_before = provider.possibly_sent
        try:
            # A summary call carries the schema the local call would use; the cloud unit
            # sends it as structured output only when its profile does.
            schema = _cloud_summary_schema()
            response = provider(prompt, deadline=min(deadline, time.monotonic() + (timeout or LLM_TIMEOUT)),
                                max_tokens=provider.selection['max_tokens'] or LLM_LONG_MAX_TOKENS, **schema)
        except cloud_client.CloudNotSent as error:
            reason = cloud_client.not_sent_reason(error)
            held_before = mid in possibly_sent_targets
            # A prior attempt of this input may already have set the flag.
            # Keep the member held while its paid work remains unverified.
            if provider.possibly_sent:
                possibly_sent_targets.add(mid)
            # An account stop or terminal cloud loss ends a request only for a member a
            # local lane can take over; judged as it stands once the request ended.
            ended = reason == 'cloud_unit_unresolved' and replace_refused(provider, sent=held_before)
            if ended:
                # The member's own paid history ended this request for good (missing past
                # the stale threshold, or a failure never sent again): its rows now carry
                # superseded_local receipts, the send stays refused, and only local work
                # may answer. A target still owned by another live request keeps its hold.
                if not held_before:
                    possibly_sent_targets.discard(mid)
                if not target_owned(mid):
                    if local_fallback is None:
                        # The cloud-only lane cannot run it: it hands the slot on and
                        # leaves the job to a local lane, or parks it when a chunk of the
                        # member refuses that lane's local path too.
                        raise local_refused(mid, ended=True,
                                            stage='cloud_superseded_local') from error
                    return local(prompt, timeout, ended=True, max_tokens=max_tokens)
            if (reason == 'cloud_unit_unresolved' and local_fallback is not None
                    and mid not in possibly_sent_targets
                    and not target_owned(mid)):
                # The project-level accounting scan cannot prove this send is
                # fresh while an alien member's evidence is unverifiable — but
                # this target is provably unbound, so its local path cannot
                # replace any paid unit of its own. local() re-checks the same
                # member binding and persisted-chunk provenance.
                return local(prompt, timeout, max_tokens=max_tokens)
            not_sent = runtime.LLMNotSent("cloud_not_sent" if reason == "not_sent" else reason)
            # Only this call's guard verdict that the same request already
            # settled, with no unit work begun, proves a stop that lasts until
            # the input changes; a history read failure or an unsettled
            # earlier result may clear by itself. A request proven ended for
            # good on a member another of its requests still owns is refused
            # the same way on every retry, here and in the worker, and its
            # owned member never takes the local path: it is parked.
            refusal = getattr(provider, "refusal", None)
            not_sent.parked = ended and getattr(provider, "effect_started", True) is False
            not_sent.settled_repeat = (getattr(provider, "replacement_eligible", False) is True
                                       and type(refusal) is tuple and len(refusal) == 2
                                       and refusal[0] == "history"
                                       and refusal[1] in _SETTLED_REPEAT_REFUSALS)
            raise not_sent from error
        except cloud_inference.CloudObservationIncomplete:
            raise guard_hold(provider) from None
        except cloud_inference.CloudBusy:
            if provider.possibly_sent and not sent_before:
                possibly_sent_targets.add(mid)
            if local_fallback is not None and not target_owned(mid):
                return local(prompt, timeout, max_tokens=max_tokens)
            raise runtime.LLMNotSent("cloud_capacity") from None
        except cloud_inference.CloudFallback as error:
            if provider.possibly_sent and not sent_before:
                possibly_sent_targets.add(mid)
            if (local_fallback is not None and str(error) != 'cloud_unit_changed'
                    and mid not in possibly_sent_targets
                    and not target_owned(mid)):
                return local(prompt, timeout, max_tokens=max_tokens)
            if str(error) == 'cloud_send_blocked':
                # A history-checked fresh request denied before reservation is
                # a wait in the cloud-only lane, never a failed paid generation.
                # For an owned member the wait is bound to its own unit, not
                # the job: stage it so one member's hold cannot stop siblings.
                owned = target_owned(mid)
                if owned and local_fallback is not None and replace_refused(provider):
                    # An account stop or terminal cloud loss ends the member's own requests
                    # with superseded_local receipts and local work answers. The local model
                    # is the baseline and the cloud optional, so a paid prefix is given up and
                    # the facts redone when every request of them can be ended (restart_facts).
                    # A member local work cannot take over (a request that may still be
                    # answered, an unproven chunk) records nothing and stays held.
                    return local(prompt, timeout, ended=True, max_tokens=max_tokens)
                not_sent = runtime.LLMNotSent('cloud_unit_unresolved' if owned else 'cloud_not_sent')
                # This process may not send this phase at all, so no retry of
                # its own can settle the owned unit: only a process that may
                # send (the backlog worker) can.
                not_sent.worker_wait = owned and not send_capable()
                refusal = getattr(provider, "refusal", None)
                # For a provider_failover this holds only if the same provider refuses again:
                # the job processor confirms that before it counts the stop as lasting.
                not_sent.send_stopped = cloud_send_admission.lasting_stop(
                    refusal, provider_stop=getattr(provider, "provider_stop", None))
                not_sent.send_stop = (refusal[1] if type(refusal) is tuple and len(refusal) == 2
                                      and refusal[0] == "pre_send" else None)
                not_sent.send_provider = provider.selection["provider"]
                raise not_sent from error
            # Both new and restored units can lose their sender or approval
            # between selection and the first send or adoption.
            if str(error) == 'cloud_unit_changed' and not provider.possibly_sent and current():
                raise guard_hold(provider) from None
            return _failed("cloud_failed")
        error = local_llm.acceptance_error(response)
        if error:
            record_cloud_validation_failure(error)
            return _failed(error, {"backend": "cloud"})
        _record_inference(provider.selection['provider'])
        return response["text"]

    token = _job_model.set(provider)
    providers_token = _job_providers.set(providers.values())
    dispatch_token = _member_dispatch.set(member_dispatch)
    try:
        yield chat
    except runtime.RuntimeBudgetShort:
        # The next call did not start; previously persisted chunks keep their receipts.
        raise
    except runtime.RuntimeGuardError as error:
        # A definite pre-send refusal is a harmless budget wait: already
        # settled chunks/receipts stay. Scope or lease loss and every other
        # guard failure still discards the unit's dispositions.
        stage = getattr(error, "stage", None)
        if (lock_lost is None and stage not in _NON_DISCARD_STAGES
                and not (isinstance(stage, str) and stage.startswith("llm_admission:"))):
            for selected in providers.values():
                try:
                    selected.discard()
                except Exception:
                    # An undiscardable receipt stays settled and visible; a
                    # bookkeeping failure must not replace the guard error.
                    pass
        raise
    finally:
        _member_dispatch.reset(dispatch_token)
        _job_providers.reset(providers_token)
        _job_model.reset(token)
# The per-call timeout allows bounded fact documents to finish under
# shared load. The drain also uses this as timeout_cap, except in the
# backlog lane, where the job deadline bounds the call instead.
LLM_TIMEOUT = 600

# Fact documents and summaries can exceed the shared output default.
# A length-truncated document fails acceptance and must not become an
# endless model retry. The ceiling bounds output; timeout bounds wall time.
LLM_MAX_TOKENS = 4096
LLM_SUMMARY_MAX_TOKENS = 2048


# ---------- local LLM (existing endpoint, same isolation) ----------

# Constrained JSON output for every semantic prompt (facts v2, legacy
# facts, summary, repairs all end in "JSON:"): the server's json_object
# grammar removes prose-wrapped/unterminated replies that have no
# parseable summary. Same probe/cooldown/degrade ladder as
# extract_llm; the facts prompts have no schema rung, while the summary
# starts at its json_schema (_SUMMARY_FMT_CACHE). A rejected format
# degrades one rung for the retry and re-probes after the cooldown.
_FMT_MODE = None      # legacy newest verdict mirror: None=unprobed | "object" | "plain"
_FMT_TS = 0.0
_FMT_CACHE = local_llm.FormatMemory()
_FMT_MIRROR = None
_PROBE_RETRY_S = local_llm.FORMAT_PROBE_RETRY_S
_FMT_REJECT_STATUSES = local_llm.FORMAT_REJECT_STATUSES
_FMT_PATH = os.path.join(HOME, "data", "semantic_format_rejections.json")


def _format_key(endpoint: str, model: str) -> str:
    return local_llm.format_key(endpoint, model)


def _format_marks() -> dict:
    return local_llm.format_rejection_marks(_FMT_PATH, _PROBE_RETRY_S)


def _remember_plain(endpoint: str, model: str) -> None:
    local_llm.remember_plain_format(_FMT_PATH, endpoint, model, retry_s=_PROBE_RETRY_S)


def _mirror_format(mode, ts):
    """Update the legacy newest-verdict pair and remember it as internally synced."""
    global _FMT_MODE, _FMT_TS, _FMT_MIRROR
    _FMT_MODE, _FMT_TS = mode, ts
    _FMT_MIRROR = (mode, ts)


def _format_memory(endpoint: str, model: str) -> MutableMapping:
    """Keyed verdict memory, with the legacy newest pair as a compatibility seed."""
    global _FMT_MIRROR
    key = (endpoint, model)
    current = (_FMT_MODE, _FMT_TS) if _FMT_MODE is not None else None
    if current != _FMT_MIRROR:
        # The legacy pair was semantic's whole in-memory verdict before the
        # keyed cache. An outside change therefore resets/overrides the pair's
        # entry, while values written through _mirror_format do not leak
        # across endpoint/model keys.
        if current is None:
            _FMT_CACHE.clear()
        else:
            # An external strongest-mode seed becomes active on this first use.
            _FMT_CACHE[key] = ("object", time.monotonic()) if current[0] == "object" else current
        _FMT_MIRROR = current
    return _FMT_CACHE


def _cached_format(endpoint: str, model: str, memory: MutableMapping | None = None) -> str | None:
    """The endpoint/model pair's usable verdict, mirroring the probe's early returns."""
    if _format_key(endpoint, model) in _format_marks():
        return "plain"
    memory = _format_memory(endpoint, model) if memory is None else memory
    ladder = ("schema", "object", "plain") if memory is _SUMMARY_FMT_CACHE else ("object", "plain")
    return local_llm.cached_format(
        memory, endpoint, model, ladder, _PROBE_RETRY_S)


def _probe_format(endpoint: str, model: str, timeout: float = 10,
                  deadline: float | None = None,
                  error_out: dict | None = None) -> str | None:
    global _FMT_MODE, _FMT_TS
    memory = _format_memory(endpoint, model)
    mode = local_llm.probe_format_cached(
        endpoint, model, None, memory=memory, client_route="mcs.semantic",
        retry_s=_PROBE_RETRY_S, durable_path=_FMT_PATH,
        timeout=min(10, timeout), deadline=deadline,
        request_fn=local_llm.bounded_request, slot=local_llm.request_slot(),
        error_out=error_out, verify=lambda text: json_object(text) is not None,
        catch_exceptions=True)
    if mode is None:
        return None
    entry = _FMT_CACHE.get((endpoint, model))
    if entry is not None:
        _mirror_format(*entry)
    return mode


_SUMMARY_FMT_CACHE = local_llm.FormatMemory()
_SUMMARY_SCHEMA_NAME = "semantic_summary"
_SUMMARY_RESPONSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "claims": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "section": {"type": "string"},
                "text": {"type": "string", "minLength": 1},
                "claim_kind": {"type": "string"},
                "fact_refs": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "status": {"type": "string"},
                "polarity": {"type": "string"}},
            "required": ["section", "text", "claim_kind", "fact_refs", "status", "polarity"]}},
        "limitations": {"type": "array", "items": {"type": "string"}}},
    "required": ["claims", "limitations"]}


@contextmanager
def summary_request(*, system: str | None, schema: dict | None, replan: bool = False):
    """Shape of the summary requests sent inside: the fixed ``system`` part the
    prompt starts with (sent as its own leading message to the local model;
    a cloud send keeps the one prompt, whose cache head it is) and the
    response schema of this part. ``replan``: the caller plans its parts again
    when a refusal carries ``restart_local``, so a request the cloud refused is
    not answered by the local model at the cloud's part size."""
    token = _summary_request.set((system, schema, replan))
    try:
        yield
    finally:
        _summary_request.reset(token)


def _summary_replans() -> bool:
    request = _summary_request.get()
    return request is not None and request[2]


def summary_output_cap(local_llm_chars: int | None = None) -> int:
    """Output ceiling of one summary request for the producer this job uses.

    A cloud producer answers under its own selected ceiling. The local model
    keeps LLM_SUMMARY_MAX_TOKENS, lowered to what one slot can still hold
    when the prompt's size is given (local_llm.output_room)."""
    provider = _job_model.get()
    if provider is not None:
        selection = getattr(provider, "selection", None)
        cap = selection.get("max_tokens") if isinstance(selection, Mapping) else None
        return cap if type(cap) is int and cap > 0 else LLM_LONG_MAX_TOKENS
    if local_llm_chars is None:
        return LLM_SUMMARY_MAX_TOKENS
    return max(1, local_llm.output_room(None, local_llm_chars, LLM_SUMMARY_MAX_TOKENS))


def _cloud_summary_schema() -> dict:
    """The response schema keywords of a cloud summary call: the schema of the part being
    asked (summary_request) or else the whole-summary schema; none outside a summary."""
    if not _summary_target():
        return {}
    request = _summary_request.get()
    schema = request[1] if request is not None and request[1] is not None else _SUMMARY_RESPONSE_SCHEMA
    return {"response_schema": schema, "schema_name": _SUMMARY_SCHEMA_NAME}


def _summary_target() -> bool:
    target = _inference_target.get()
    return isinstance(target, tuple) and len(target) == 2 and target[1] == "summary"


# Fact-rich messages may exceed the normal output ceiling. Repeating
# the same request can reproduce the same length stop and waste a slot.
# A length stop retries ONCE with LLM_LONG_MAX_TOKENS in the remaining
# budget. The prompt is remembered (1 = start at the long ceiling,
# 2 = even that stopped on length: fail fast without a model call), so
# later attempts spend the long call only once. The retry ceiling is
# reduced to what one slot can hold (local_llm.output_room: the
# server-reported prompt tokens when available, a conservative
# one-token-per-character fallback when they are not).
LLM_LONG_MAX_TOKENS = 8192
_LONG_PATH = os.path.join(HOME, "data", "semantic_long_output.json")
_LONG_MAX = 500
# A long-ceiling call is deferred when its remaining budget is too
# short to complete. Deferral consumes no attempt; background lanes
# with sufficient time may take it, while a short tick lane cannot.
LONG_MIN_CALL_S = 620.0
# Least time a send may have left after the backlog GPU turn is won;
# capped at half the live window so a short job budget never reports
# busy uncontended, and a turn won with scraps is deferred, not sent.
_TURN_MIN_CALL_S = 60.0


def _long_key(model: str, prompt: str, variant: str | None = None) -> str:
    """Mark key of one request. ``variant`` names what else decides its output
    length (budget, output form, meaning generation); without one the key keeps
    its original spelling, so facts marks stay byte-identical."""
    import hashlib
    text = f"{model}\0{prompt}" if variant is None else f"{model}\0{prompt}\0{variant}"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _summary_long_variant(max_tokens: int, schema) -> str | None:
    """Budget and output-form identity of a summary request's length mark.

    Generation 1 keeps the original key. From generation 2 on a mark names the
    meaning generation, the output ceiling and the schema, so a mark left by
    an earlier budget or form never stops the corrected request."""
    import semantic_summary_chunks
    generation = semantic_summary_chunks.summary_meaning_generation()
    if generation == 1:
        return None
    from mcs_util import payload_hash
    form = "none" if schema is None else payload_hash(schema)[:16]
    return f"summary-meaning:{generation}|cap:{max_tokens}|schema:{form}"


def _long_marks() -> dict:
    try:
        with open(_LONG_PATH, encoding="utf-8") as f:
            marks = json.load(f)
    except (OSError, ValueError, RecursionError):
        marks = {}
    if not isinstance(marks, dict):
        marks = {}
    # hand-edited values (non-int) would raise at `level >= 2`
    out = {k: v for k, v in marks.items() if type(v) is int}
    # marks this process could not persist still apply here (T8)
    for k, v in _LONG_UNSAVED.items():
        out[k] = max(v, out.get(k, 0))
    return out


# Marks whose durable save failed (lock busy, disk/permission error):
# kept in-process so this worker does not repeat the doomed base-ceiling
# call, bounded like the file. Counted for the run record instead of
# being dropped silently (T8).
_LONG_UNSAVED: dict = {}
_LONG_MARK_FAILURES = {"busy": 0, "error": 0}


def long_mark_failures() -> dict:
    """Cumulative unsaved long-output marks of this process by cause."""
    return dict(_LONG_MARK_FAILURES)


def _long_mark(key: str, level: int) -> None:
    """Keep retry suppression monotonic without waiting for another worker.
    A failed save stays non-fatal but is logged, counted and remembered
    in-process."""
    import fcntl
    try:
        os.makedirs(os.path.dirname(_LONG_PATH), exist_ok=True)
        with open(_LONG_PATH + ".lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            marks = _long_marks()
            level = max(level, marks.pop(key, 0))
            marks[key] = level
            while len(marks) > _LONG_MAX:
                marks.pop(next(iter(marks)))
            safe_io.atomic_publish_text(_LONG_PATH, json.dumps(marks))
        _LONG_UNSAVED.clear()   # the merged write persisted them all
    except Exception as e:
        cause = "busy" if isinstance(e, BlockingIOError) else "error"
        _LONG_MARK_FAILURES[cause] += 1
        _LONG_UNSAVED[key] = max(level, _LONG_UNSAVED.pop(key, 0))
        while len(_LONG_UNSAVED) > _LONG_MAX:
            _LONG_UNSAVED.pop(next(iter(_LONG_UNSAVED)))
        # code and exception class only — never the prompt or its key
        print(json.dumps({"event": "semantic_long_mark_unsaved",
                          "cause": cause, "error": type(e).__name__,
                          "level": level}),
              file=sys.stderr, flush=True)


_LLM_FAILURE: str | None = None
_LLM_FAILURE_DETAIL: dict | None = None
_LLM_FAILURE_SEQ = 0


def llm_failure_state() -> tuple[int, str | None, dict | None]:
    """Monotonic failure-write generation, fixed code, and fixed backend detail."""
    return _LLM_FAILURE_SEQ, _LLM_FAILURE, _LLM_FAILURE_DETAIL


def last_llm_failure() -> str | None:
    """Failure code of the latest llm_chat call, or None after a success.

    Run records carry the code only — never model text."""
    return _LLM_FAILURE


def _failed(code: str | None, detail: dict | None = None):
    global _LLM_FAILURE, _LLM_FAILURE_DETAIL, _LLM_FAILURE_SEQ
    _LLM_FAILURE_SEQ += 1
    _LLM_FAILURE = code
    _LLM_FAILURE_DETAIL = detail
    return None


def _wire_metric_route() -> str:
    """Stable route label for the shared local-LLM wire metric."""
    if _inference_purpose.get() == "quality_repair":
        return "semantic.quality_repair"
    target = _inference_target.get()
    phase = target[1] if isinstance(target, tuple) and len(target) == 2 else "backlog"
    if not isinstance(phase, str) or not phase or len(phase) > 70 or not phase.isascii() \
            or not all(c.islower() or c.isdigit() or c in "._-" for c in phase):
        phase = "backlog"
    return "semantic." + phase


def llm_chat(prompt: str, timeout: int = LLM_TIMEOUT,
             max_tokens: int = LLM_MAX_TOKENS) -> str | None:
    """One local-llama.cpp chat call via the shared loopback adapter.
    The model gets no tools and no send capability; worker-isolated
    request, no proxy, no redirect, bounded bytes (INV-13, §15.3).
    Returns raw text or None (a model failure); raises
    ``semantic_runtime.LLMNotSent`` when the request never left — an
    admission hold/deferral or a refused connection — so callers can
    wait without consuming an attempt (mirrors extract_llm's
    ``_DEFERRED``)."""
    endpoint, model = llm_conf()
    err_out: dict = {}
    _failed(None)
    metric_route = _wire_metric_route()
    global _FMT_MODE, _FMT_TS
    # T20: under admission each send (retries included) takes its own
    # class permit; the loop below is otherwise identical
    send = partial(local_llm.admitted_chat, "mcs.semantic") \
        if local_llm.admission_enabled() else local_llm.chat
    # the probe spends the caller's budget, never adds to it: the
    # runtime sized ``timeout`` to the job deadline (absolute)
    call_deadline = time.monotonic() + timeout
    summary_target = _summary_target()
    schema = _SUMMARY_RESPONSE_SCHEMA if summary_target else None
    system = None
    if summary_target:
        max_tokens = min(max_tokens, LLM_SUMMARY_MAX_TOKENS)
        request = _summary_request.get()
        if request is not None:
            # a part request carries its own schema; its fixed head goes
            # as the system message so the server can keep that prefix
            schema = request[1]
            if request[0] and prompt.startswith(request[0]):
                system = request[0]
    key = _long_key(model, prompt, _summary_long_variant(max_tokens, schema)
                    if summary_target else None)
    level = _long_marks().get(key, 0)
    if summary_target:
        if level:
            if level < 2:
                _long_mark(key, 2)
            return _failed("long_ceiling")
    if level >= 2:
        return _failed("long_ceiling")   # even the long ceiling stopped on length
    # A judge gets at most 60 s. It can never meet the 620 s requirement
    # for a long fact extraction. Leave its single retry at its own ceiling,
    # with the usual turn, deadline, reservation and admission checks.
    judging = _judging.get()
    judge_retry = judging and level == 1
    if judge_retry:
        level = 0
    remaining = call_deadline - time.monotonic()
    # reserve the body floor for the real call: the probe's deadline
    # stops short of it; one physical turn covers probe+first body so
    # the body reuses the probed slot, while every resend re-acquires
    floor = LONG_MIN_CALL_S if level \
        else min(_TURN_MIN_CALL_S, remaining / 2)
    if level and 0 < remaining < LONG_MIN_CALL_S:
        _failed("long_output_needs_budget")
        raise runtime.LLMNotSent("long_output_needs_budget")
    # resolve the format cache once: a hit is used to completion and only a
    # miss pays the probe margin inside the shared turn — a TTL crossing
    # between two reads must not split probe and body turns
    format_memory = _SUMMARY_FMT_CACHE if summary_target else _format_memory(endpoint, model)
    schema_name = _SUMMARY_SCHEMA_NAME if summary_target else None
    cached = _cached_format(endpoint, model, format_memory)
    probe_due = cached is None and not summary_target
    margin = local_llm.PROBE_TURN_MIN_S if probe_due else 0.0
    fmt = cached if cached is not None or not summary_target else "schema"
    long_ceiling = LLM_LONG_MAX_TOKENS
    probe_err: dict = {}
    first_send = True
    first_call = True
    prior_send = False

    def _not_sent(stage):
        # Only the last attempt was held. Preserve earlier work for repair accounting.
        error = runtime.LLMNotSent(stage)
        error.prior_send = prior_send
        return error

    def _probe(probe_error):
        return _probe_format(endpoint, model, timeout,
                             call_deadline - floor, probe_error)

    def _probe_turn_fit(held):
        return held is not None and call_deadline - time.monotonic() >= floor + margin

    def _send_budget_open(_fmt, sends, downgrades):
        remaining = call_deadline - time.monotonic()
        if first_send:
            if not level and remaining < floor:
                # the probe's own elapsed time can spend the floor the turn
                # was acquired for — the first body never leaves below it
                return "deadline"
            if remaining <= 0:
                return "deadline"
            if level and remaining < LONG_MIN_CALL_S:
                return "long_output_needs_budget"
        elif remaining <= 0:
            return "deadline"
        return None

    def _retry_budget_open(_fmt, _response, _err, _downgrades):
        remaining = call_deadline - time.monotonic()
        if remaining <= 0 or (level and remaining < LONG_MIN_CALL_S):
            # A format refusal is not a plain-prompt rejection. Exhausted or
            # under-sized work stays retryable without another send.
            return "format_rejected"
        return None

    def _send_kwargs(_fmt, _response_format, _sends, _downgrades):
        nonlocal first_send
        first_send = False
        remaining = call_deadline - time.monotonic()
        return {"timeout": remaining,
                "max_tokens": max(max_tokens, long_ceiling) if level else max_tokens,
                "extra_payload": {"id_slot": local_llm.request_slot()},
                "turn_min_s": LONG_MIN_CALL_S if level
                else min(_TURN_MIN_CALL_S, remaining / 2)}

    def _format_downgraded(next_fmt, _response, _err, _count):
        nonlocal prior_send
        prior_send = True
        entry = (next_fmt, time.monotonic())
        format_memory[(endpoint, model)] = entry
        if not summary_target:
            _mirror_format(*entry)
        if next_fmt == "plain":
            _remember_plain(endpoint, model)

    while True:
        probing = probe_due and first_call
        with local_llm.call_route(metric_route):
            result = local_llm.formatted_chat(
                prompt[len(system):] if system else prompt, endpoint=endpoint, model=model, fmt=fmt,
                client_route="mcs.semantic", timeout=timeout, schema=schema,
                schema_name=schema_name,
                deadline=call_deadline, max_tokens=max_tokens,
                request_fn=local_llm.bounded_request, error_out=err_out,
                probe=_probe, probe_due=probing, probe_error=probe_err,
                hold_probe_turn=True, turn_deadline=call_deadline,
                floor_s=floor, probe_margin_s=margin,
                turn_slot=local_llm.request_slot() if probing else None,
                turn_fit=_probe_turn_fit,
                sender=send, prepare_send=_send_kwargs,
                before_send=_send_budget_open, before_retry=_retry_budget_open,
                on_downgrade=_format_downgraded, system=system)
        first_call = False
        response = result.response
        fmt = result.format

        if result.outcome == "turn_unfit":
            _failed("probe_unsent")
            raise _not_sent("probe_unsent")
        if result.outcome == "probe_unobserved":
            kind = probe_err.get("kind")
            if probe_err.get("status") == 503:
                _failed("unavailable")
                raise _not_sent("llm_unavailable")
            if kind == "unreachable":
                _failed("unreachable")
                raise _not_sent("llm_unreachable")
            if kind == "transport":
                # the probe left and died in transport — work was consumed;
                # a model failure, never a not-sent defer
                detail = {"congested": True} if probe_err.get("congested") else None
                return _failed("transport", detail)
            _failed("probe_unsent")
            raise _not_sent("probe_unsent")
        if result.outcome == "send_blocked":
            if result.detail == "long_output_needs_budget":
                _failed("long_output_needs_budget")
                raise _not_sent("long_output_needs_budget")
            return _failed("deadline")
        if result.outcome == "format_retry_blocked":
            return _failed("format_rejected")
        if result.outcome == "admission":
            # a denial/deferral never left — the verdict, never model text
            raise _not_sent(f"llm_admission:{response['admission']}")

        if response is not None and response.get("finish_reason") == "length":
            if summary_target or judge_retry:
                level = 2
                _long_mark(key, level)
            else:
                level += 1
                usage = response.get("usage")
                long_ceiling = local_llm.output_room(
                    usage.get("prompt_tokens") if isinstance(usage, dict) else None,
                    local_llm.message_chars(prompt), LLM_LONG_MAX_TOKENS)
                if level == 1 and long_ceiling <= max_tokens:
                    # The retry cannot add output room inside this slot. Treat it
                    # as the already-exhausted ceiling so later runs do not keep
                    # buying the same first length stop.
                    level = 2
                _long_mark(key, level)
                if level == 1 and not judging and call_deadline - time.monotonic() >= LONG_MIN_CALL_S:
                    prior_send = True
                    continue  # one long-ceiling retry in what is left
        break

    if response is None and err_out.get("kind") == "busy":
        # the other backlog lane held the GPU turn past the deadline:
        # nothing sent, endpoint healthy — a short defer, no backoff
        _failed("busy")
        raise _not_sent("llm_turn_busy")
    if response is None and err_out.get("kind") in ("unreachable", "not_sent"):
        _failed("unreachable")
        raise _not_sent("llm_unreachable")
    if response is not None and response.get("status") == 503:
        # llama-server answers 503 while it is still loading the model
        # (daily restart): no work was done, so defer like a refused connection
        _failed("unavailable")
        raise _not_sent("llm_unavailable")
    if response is not None and (response.get("rejection") == "context_overflow"
                                 or (response.get("status") == 400
                                     and not (summary_target and response.get("format_independent")))):
        # Preserve unknown 400s. Splitting a summary cannot fix a rejected
        # model name or an exhausted request quota.
        _failed("prompt_rejected")
        raise runtime.LLMRejected("prompt_rejected")
    acceptance = result.acceptance
    if acceptance is not None:
        detail = {"backend": "local"}
        if acceptance == "length_stop":
            detail["length_level"] = level
        if acceptance == "transport" and err_out.get("congested"):
            # /slots observed another slot mid-work during this send: the
            # timeout is congestion evidence, not model misbehavior — the
            # drain reads this detail to spare the attempt
            detail["congested"] = True
        return _failed(acceptance, detail)
    _record_inference("local")
    return response["text"]
