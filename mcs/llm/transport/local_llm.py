"""Loopback local-LLM transport and response metadata.

One stdlib-only adapter shared by the canonical semantic path and the
legacy ``extract_llm`` path.  It returns the response text plus
``finish_reason`` and token ``usage`` so callers can apply their own
acceptance policy: canonical callers reject ``length`` stops and empty
or malformed structured output, while legacy callers keep their current
behaviour and only record bounded integrity metadata.

Transport rules are inherited unchanged: loopback-only endpoint, no
proxy, no redirects, bounded response size, absolute deadlines, and no
tool access.  There is no cloud fallback and no service change.
"""
from __future__ import annotations

from collections.abc import MutableMapping
import fcntl
import json
import math
import os
import re
import sys
import time
from threading import Lock
from typing import NamedTuple
import urllib.error
import urllib.parse
from contextlib import contextmanager, nullcontext, suppress
from contextvars import ContextVar

import bounded_http
from llm_switch import selected_model
from mcs_util import strict_json

ENDPOINT = "http://127.0.0.1:8080/v1/chat/completions"
MODEL = "Qwen3.5-9B"
MAX_TOKENS = 1400
TIMEOUT = 90


def resolve(cfg: dict | None) -> tuple[str, str]:
    """(endpoint, model) — ``local_llm.url``/``local_llm.model`` keys in
    config.json override the pinned defaults (a self-hosted
    OpenAI-compatible server on another port, a different GGUF), while
    absent or malformed values keep the built-in llama.cpp pin. The
    loopback-only wire gate in ``chat``/``bounded_http`` still applies
    to whatever the config points at."""
    endpoint, model = ENDPOINT, MODEL
    ll = (cfg or {}).get("local_llm")
    if isinstance(ll, dict):
        url = ll.get("url")
        if isinstance(url, str) and url.strip():
            endpoint = url.strip()
        m = ll.get("model")
        if isinstance(m, str) and m.strip():
            model = m.strip()
    return endpoint, selected_model(endpoint, model)


def probe_urls(endpoint: str) -> tuple[str, str]:
    """(models, slots) probe URLs for an OpenAI-compatible endpoint —
    derived from the endpoint's authority so a configured port is
    honoured."""
    try:
        parts = urllib.parse.urlsplit(endpoint)
    except ValueError:
        parts = None
    if parts and parts.netloc:
        base = f"{parts.scheme}://{parts.netloc}"
    else:  # malformed endpoint — degrade to a still-probeable default
        base = ENDPOINT.split("/v1/", 1)[0]
    return f"{base}/v1/models", f"{base}/slots"

# Three fixed lanes, named 1/2/3 for operators; the llama.cpp wire
# id_slot is lane - 1. Lane 1 (wire 0) is realtime: the 10-min tick's
# new arrivals and interactive commands. Lanes 2 and 3 (wire 1, 2) are
# backlog: past posts, semantic/QC and (lane 3 first) patient context.
# Background workers borrow realtime only through the scheduled slot turn. An out-of-range wire value
# is UNPINNED on llama.cpp and could land on realtime, so only wire
# values from this table ever reach a request.
LANES = {1: 0, 2: 1, 3: 2}
REALTIME_SLOT = LANES[1]
BACKGROUND_SLOTS = (LANES[2], LANES[3])
BACKGROUND_SLOT = LANES[2]
SLOT_COUNT = 3
ROLLBACK_SLOT_COUNT = 2


def lane_slot(lane) -> int:
    """Wire id_slot of a lane name (1/2/3); ValueError for anything else."""
    if type(lane) is not int or lane not in LANES:
        raise ValueError("invalid_llm_lane")
    return LANES[lane]


# Legacy callers keep their shared-GPU exclusive turn. Scheduled MCS
# callers hold physical slot locks and a shared legacy turn for draining.
TURN_LOCK_ENV = "MCS_LLM_TURN_LOCK"
SCHEDULE_ENV = "MCS_LLM_SCHEDULE_DIR"
WORK_CLASS_ENV = "MCS_LLM_WORK_CLASS"
_OWNED_TURN = ContextVar('local_llm_owned_turn', default=None)
_BACKGROUND_SCOPE = ContextVar('local_llm_background_scope', default=None)
_CALL_ROUTE = ContextVar('local_llm_call_route', default=None)
# The synthetic evaluation sees each generation request as it was sent and answered. Production never sets it.
call_observer = ContextVar('local_llm_call_observer', default=None)
TURN_LOCK_POLL_S = 0.2
# A probe turn won with less than this left is reported busy, not sent:
# a reaped probe would be cached as "plain" for the whole cooldown.
PROBE_TURN_MIN_S = 2.0
# After a SENT request dies in transport (timeout/reset) llama.cpp may
# keep decoding on our pinned slot until it notices the disconnect; the
# turn is held while /slots is polled so the other lane does not start
# into a still-busy GPU.
SLOT_WAIT_MAX_S = 10.0
# A timeout spends the caller's whole deadline, so the idle check keeps
# this short budget of its own when the deadline leaves less than it.
SLOT_WAIT_GRACE_S = 2.0
SLOT_WAIT_POLL_S = 0.5
SLOT_WAIT_IDLE_SAMPLES = 2
# A generation is only stuck once it outlasts what its own workload needs
# at congested rates; the wire timeout must at least cover that floor or
# every busy period kills healthy calls mid-decode. Coefficients are
# production-measured — the basis lives in the 1.4.3 change record.
WIRE_GEN_TOK_S = 7.0
WIRE_PROMPT_TOK_S = 50.0
WIRE_CHARS_PER_TOKEN = 2.0
WIRE_TIMEOUT_CAP = 900.0
# One deployed llama-server slot (-c 49152 -np 3) holds this many tokens of
# prompt plus output. It is the one shared copy of the slot length; the
# reserve keeps the chat template's own tokens out of the output room.
SLOT_CTX_TOKENS = 16384
SLOT_TOKEN_RESERVE = 256


def wire_floor(prompt: str, max_tokens) -> float:
    """Seconds the wire must allow for one call's own work under
    congestion: prompt evaluation plus a full-length generation. The
    caller's deadline still caps the wait independently; this floor only
    keeps the socket from giving up on healthy but slow work, and the cap
    keeps a stuck generation detectable."""
    est_prompt_tokens = math.ceil(len(prompt) / WIRE_CHARS_PER_TOKEN)
    gen_tokens = max_tokens if type(max_tokens) is int else MAX_TOKENS
    return min(est_prompt_tokens / WIRE_PROMPT_TOK_S
               + gen_tokens / WIRE_GEN_TOK_S, WIRE_TIMEOUT_CAP)


# The smallest n_ctx in the last usable /slots answer (None until one is
# read). It only ever lowers the output room and feeds the health mismatch
# check; it never sizes prompts or chunks, so no stored result depends on it.
_SLOT_CTX_SEEN: int | None = None


def observed_slot_ctx() -> int | None:
    """Per-slot n_ctx the live server last reported to this process, or None."""
    return _SLOT_CTX_SEEN


def _note_slot_ctx(answer) -> None:
    """Remember the slot length of one /slots answer, raw bytes or parsed
    (all slots must report a positive int n_ctx; anything else leaves the
    last value in place)."""
    global _SLOT_CTX_SEEN
    slots = answer
    if isinstance(answer, bytes | bytearray):
        try:
            slots = strict_json(answer.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return
    if not isinstance(slots, list) or not slots:
        return
    sizes = [s.get("n_ctx") if isinstance(s, dict) else None for s in slots]
    if all(type(n) is int and 0 < n <= 1 << 24 for n in sizes):
        _SLOT_CTX_SEEN = min(sizes)


def output_room(prompt_tokens, prompt_chars: int, cap: int) -> int:
    """Output tokens one request may ask for inside one slot, at most *cap*.

    ``prompt_tokens`` is the server-reported prompt size when known; otherwise
    ``prompt_chars`` (:func:`message_chars`: system, history and prompt) stands in (one token per character, the CJK worst case,
    not a tokenizer measurement). A smaller slot the live server reported
    lowers the room; a larger one never raises it above SLOT_CTX_TOKENS."""
    if type(cap) is not int or cap < 0:
        raise ValueError("output_cap_invalid")
    if type(prompt_tokens) is not int or prompt_tokens < 0:
        if type(prompt_chars) is not int or prompt_chars < 0:
            raise ValueError("prompt_chars_invalid")
        prompt_tokens = prompt_chars
    ctx = SLOT_CTX_TOKENS
    seen = _SLOT_CTX_SEEN
    if seen is not None and seen < ctx:
        ctx = seen
    return max(0, min(cap, ctx - prompt_tokens - SLOT_TOKEN_RESERVE))


@contextmanager
def _turn(deadline: float | None, min_s: float = 0.0):
    """Hold the backlog GPU turn for one request; yields False when the
    caller's deadline expires while waiting, or fewer than ``min_s``
    seconds remain once the turn is ours (nothing was sent either way)."""
    path = _turn_path()
    if not path:
        yield True
        return
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if deadline is not None \
                        and time.monotonic() + min_s + TURN_LOCK_POLL_S >= deadline:
                    yield False  # even a won turn could not fit min_s now
                    return
                time.sleep(TURN_LOCK_POLL_S)
        if deadline is not None and time.monotonic() + min_s > deadline:
            yield False  # the wait ate the time a send needs
            return
        yield True
    finally:
        os.close(fd)  # closing the descriptor drops the flock


def _env_slot() -> int | None:
    """The ``MCS_LLM_SLOT`` override when it names a deployed slot, else
    ``None``. Slot 0 is a valid pin, not "unset"."""
    v = os.environ.get("MCS_LLM_SLOT")
    if v is None:
        return None
    digits = v.strip()
    if digits and digits.isascii() and digits.isdecimal():
        try:
            slot = int(digits)
        except ValueError:
            return None
        if 0 <= slot < SLOT_COUNT:
            return slot
    return None


def request_slot() -> int:
    """Wire id_slot selected for this process. ``MCS_LLM_SLOT`` (decimal
    wire value, lane - 1) overrides the default — scoped to whatever
    process the operator sets it on; the check uses realtime (lane 1)
    and the resident workers one of the two backlog lanes. Unset keeps
    the lane-2 default. An override at or beyond the deployed slot
    count is invalid — llama.cpp treats out-of-range id_slot as
    UNPINNED, which could land on the real-time slot; fall back to the
    background slot instead."""
    scoped = _BACKGROUND_SCOPE.get()
    if scoped is not None:
        return scoped[0]
    slot = _env_slot()
    return slot if slot is not None else BACKGROUND_SLOT


def _turn_path():
    scoped = _BACKGROUND_SCOPE.get()
    return scoped[1] if scoped is not None else os.environ.get(TURN_LOCK_ENV)


def scheduling_enabled():
    return bool(os.environ.get(SCHEDULE_ENV))


@contextmanager
def scheduling_scope(data_root, *, realtime=False):
    """Route this MCS process and its extraction threads through physical slot locks."""
    previous = {key: os.environ.get(key) for key in (SCHEDULE_ENV, WORK_CLASS_ENV)}
    os.environ[SCHEDULE_ENV] = os.fspath(data_root)
    os.environ[WORK_CLASS_ENV] = "RT" if realtime else "BACKLOG"
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextmanager
def _request_turn(deadline, min_s, slot, *, held_slots=None):
    owned = _OWNED_TURN.get()
    if owned is not None:
        # A probe or an earlier request on this turn may have spent the
        # remaining budget. Holding the lock does not extend a deadline.
        yield owned if deadline is None or time.monotonic() + min_s < deadline else None
        return
    directory = os.environ.get(SCHEDULE_ENV)
    if directory:
        import llm_slot_schedule
        with llm_slot_schedule.turn(directory, realtime=os.environ.get(WORK_CLASS_ENV) == "RT",
                                    preferred=slot, deadline=deadline, min_s=min_s,
                                    held_slots=held_slots, legacy_path=_turn_path(),
                                    reserve_realtime=os.environ.get("MCS_LLM_RESERVE_REALTIME") == "1") as selected:
            yield selected
    else:
        with _turn(deadline, min_s) as acquired:
            yield slot if acquired else None


@contextmanager
def background_scope(data_root):
    """Schedule this context as background work with the existing legacy-turn drain."""
    slot = request_slot()
    token = _BACKGROUND_SCOPE.set((slot if slot in BACKGROUND_SLOTS else BACKGROUND_SLOT,
                                  _turn_path() or os.path.join(data_root, 'llm_turn.lock')))
    try:
        with scheduling_scope(data_root):
            yield
    finally:
        _BACKGROUND_SCOPE.reset(token)


@contextmanager
def pinned_slot(slot):
    """Scope process routing to a valid fixed slot and restore it on exit."""
    if type(slot) is not int or not 0 <= slot < SLOT_COUNT:
        raise ValueError("invalid_llm_slot")
    previous = os.environ.get("MCS_LLM_SLOT")
    os.environ["MCS_LLM_SLOT"] = str(slot)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("MCS_LLM_SLOT", None)
        else:
            os.environ["MCS_LLM_SLOT"] = previous


@contextmanager
def call_turn(deadline: float | None, min_s: float,
               slot: int | None = None, *, held_slots=None):
    """Hold one physical turn across a caller's probe+body send sequence.

    Sends inside the block reuse the held slot through ``_OWNED_TURN``
    instead of re-queueing for it; each send still takes its own permit
    and honours its own deadline. ``held_slots=None`` resolves the
    admission broker's held slots when the shared boundary is enabled,
    matching ``admitted_chat``'s avoidance. Yields the held slot, or
    ``None`` when no slot fit before ``deadline`` — the block then runs
    with each send acquiring its own turn exactly as before."""
    if held_slots is None and scheduling_enabled() and admission_enabled():
        broker = _broker()
        held_slots = broker.held_slots if broker.is_open() else None
    with _request_turn(deadline, min_s,
                       slot if slot is not None else request_slot(),
                       held_slots=held_slots) as selected:
        if selected is None:
            yield None
            return
        token = _OWNED_TURN.set(selected)
        try:
            yield selected
        finally:
            _OWNED_TURN.reset(token)


# ---------- cross-client admission boundary (T20, default off) ----------

def admission_enabled() -> bool:
    """The shared RT/BACKLOG admission boundary is opt-in until a
    staged rollout proves direct-connection rejection on the deployed
    topology. ``MCS_LLM_ADMISSION`` carries the broker SQLite path (or
    ``1`` for the default location)."""
    return admission_setting()[0]


def admission_setting(cfg: dict | None = None) -> tuple[bool, str]:
    """(enabled, source): config.json local_llm.admission overrides the legacy
    env; ``source`` is "config", "env" or "default"."""
    configured = _configured_admission() if cfg is None else _configured_admission(cfg)
    if configured is not None:
        return configured, "config"
    v = os.environ.get("MCS_LLM_ADMISSION")
    return (bool(v and v != "0"), "env") if v is not None else (False, "default")


def _configured_admission(cfg: dict | None = None) -> bool | None:
    """config.json local_llm.admission (bool) when set; it overrides the legacy env."""
    if cfg is None:
        from mcs_util import load_config
        cfg = load_config()
    ll = cfg.get("local_llm") if isinstance(cfg, dict) else None
    value = ll.get("admission") if isinstance(ll, dict) else None
    return value if type(value) is bool else None


def _admission_db_path() -> str:
    v = os.environ.get("MCS_LLM_ADMISSION") or ""
    if _configured_admission() is True and v in ("", "0"):
        v = "1"            # config enabled it: the default broker location
    if v == "1":
        from mcs_util import HOME
        return os.path.join(HOME, "data",
                            "llm_admission.db")
    return v


def admission_state_dir() -> str:
    """The fixed directory that records sends outside the admission store."""
    from mcs_util import HOME
    return os.path.join(HOME, "data")


def _note_direct_send(body) -> None:
    """Leave evidence of a request without a permit, so that no open admission
    epoch from before it is continued. Runs with admission off as well."""
    if body.get("admission_token") is None:
        import llm_admission
        with suppress(OSError):   # no data directory: nothing was ever admitted here
            llm_admission.note_direct_send(admission_state_dir())


_BROKERS: dict = {}
_BROKERS_LOCK = Lock()


def _broker(path: str | None = None):
    """Process-cached broker handle — one SQLite connection per path."""
    import llm_admission
    p = path or _admission_db_path()
    if not p:
        # "" means admission is off: Broker("") would open a throwaway database and a
        # ".owner.lock" in the current directory instead of the configured store
        raise ValueError("llm_admission_path_unset")
    b = _BROKERS.get(p)
    if b is not None and not getattr(b, "_closed", False):
        return b
    with _BROKERS_LOCK:
        b = _BROKERS.get(p)
        if b is None or getattr(b, "_closed", False):
            b = llm_admission.Broker(p, slots=SLOT_COUNT,
                                     state_dir=admission_state_dir())
            _BROKERS[p] = b
        return b


def _slots_snapshot(endpoint: str, deadline: float | None, request=None):
    """One parsed /slots sample, or ``None`` when the probe fails or the
    payload is not the expected list."""
    # resolved per call: tests monkeypatch module-level bounded_request
    request = request or bounded_request
    try:
        status, _headers, raw = request(
            probe_urls(endpoint)[1], "GET", None, 2, deadline)
        if status != 200 or len(raw) > bounded_http.MAX_RESPONSE_BYTES:
            return None
        slots = strict_json(raw.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(slots, list) or not slots:
        return None
    _note_slot_ctx(slots)
    return slots


# Only known server states may leave the probe. A token-shaped string can
# still be an arbitrary value, even when the HTTP status is 200.
REPORTED_HEALTH_CODES = ("ok",)


def probe_status(endpoint: str, deadline: float | None = None, request=None) -> dict:
    """Fixed point-in-time gauges of the configured loopback llama.cpp server:
    ``health`` (machine code) and ``slots_total``/``slots_busy`` (counts). Each key
    is absent when the endpoint is not loopback, the probe fails, or the answer is
    malformed — never guessed. No request or response content leaves this function."""
    out = {}
    if not bounded_http.loopback_endpoint_allowed(endpoint):
        return out
    request = request or bounded_request
    try:
        parts = urllib.parse.urlsplit(endpoint)
        base = f"{parts.scheme}://{parts.netloc}" if parts.netloc else None
    except ValueError:
        base = None
    if base is not None:
        try:
            status, _headers, raw = request(f"{base}/health", "GET", None, 2, deadline)
            if status == 200 and len(raw) <= bounded_http.MAX_RESPONSE_BYTES:
                body = json.loads(raw.decode("utf-8"))
                value = body.get("status") if isinstance(body, dict) else None
                if isinstance(value, str) and value in REPORTED_HEALTH_CODES:
                    out["health"] = value
        except Exception:
            pass   # an unavailable endpoint is unknown, not evidence of health
    slots = _slots_snapshot(endpoint, deadline, request)
    if slots is not None and all(isinstance(s, dict) and type(s.get("is_processing")) is bool for s in slots):
        out["slots_total"] = len(slots)
        out["slots_busy"] = sum(1 for s in slots if s["is_processing"])
    return out


def slot_activity(endpoint: str, deadline: float | None, request=None) -> dict[int, bool] | None:
    """Return physical slot states only for a single unambiguous observation.

    Health counters can use anonymous rows. An admission or a retry decision
    needs an integer id per row, with no aliases, duplicates or coerced flags.
    """
    return _slot_activity(_slots_snapshot(endpoint, deadline, request))


def _slot_activity(slots):
    if slots is None:
        return None
    activity = {}
    for item in slots:
        if not isinstance(item, dict):
            return None
        index, busy = item.get("id"), item.get("is_processing")
        # A server may run more slots than this system has lanes; those rows are still evidence.
        if type(index) is not int or index < 0 or index in activity or type(busy) is not bool:
            return None
        activity[index] = busy
    return activity


def _slots_idle(endpoint: str, deadline: float | None, request=None,
                slot: int | None = None, *, managed_serial=False) -> bool:
    slots = _slots_snapshot(endpoint, deadline, request)
    if managed_serial:
        # Only the admission opener, under the switch and serial locks, can
        # attest the selected Strata server. It receives no physical id_slot.
        import llm_switch
        if slot is not None or not slots or not all(
                isinstance(s, dict) and llm_switch.sufficient_context(s.get("n_ctx")) for s in slots):
            return False
        if len(slots) == 1:
            index = slots[0].get("id", 0)
            return type(index) is int and index == 0 and slots[0].get("is_processing") is False
    activity = _slot_activity(slots)
    if activity is None:
        return False
    if slot is not None:
        return type(slot) is int and activity.get(slot) is False
    # Reopening the broker needs proof for every lane, and for any extra slot the server runs.
    return all(index in activity for index in range(SLOT_COUNT)) and not any(activity.values())


def _wait_slot_idle(request, endpoint: str, slot: int,
                    deadline: float | None, error_out: dict | None) -> bool:
    """Hold the turn until the pinned slot reports idle in
    SLOT_WAIT_IDLE_SAMPLES consecutive samples, or SLOT_WAIT_MAX_S / the
    caller's deadline passes — the deadline caps the wait but never below
    SLOT_WAIT_GRACE_S, since a spent deadline is exactly the timeout case
    this check exists for. A single idle sample, a missing slot, bad
    JSON or a failed GET resets the run. Expiry is UNCONFIRMED but still
    releases the turn — it is never held forever. Idle is a stop
    observation, not a cancel receipt: a slot-pinned request the server
    still queues may decode after the next send (that sender's own
    transport path handles it)."""
    start = time.monotonic()
    until = start + SLOT_WAIT_MAX_S
    if deadline is not None:
        until = min(until, max(deadline, start + SLOT_WAIT_GRACE_S))
    idle = 0
    congested = False
    while idle < SLOT_WAIT_IDLE_SAMPLES and time.monotonic() < until:
        activity = slot_activity(endpoint, until, request)
        if activity is None or type(slot) is not int or slot not in activity:
            idle = 0
        else:
            idle = 0 if activity[slot] else idle + 1
            # a generation spans far longer than this post-failure wait, so
            # another slot still decoding now was already decoding while the
            # failed call ran — the only admissible congestion evidence
            if any(busy for index, busy in activity.items() if index != slot):
                congested = True
        if idle < SLOT_WAIT_IDLE_SAMPLES:
            if time.monotonic() + SLOT_WAIT_POLL_S >= until:
                break
            time.sleep(SLOT_WAIT_POLL_S)
    if error_out is not None:
        error_out["slot_wait_ms"] = int((time.monotonic() - start) * 1000)
        error_out["slot_wait_confirmed"] = int(idle >= SLOT_WAIT_IDLE_SAMPLES)
        if congested:
            error_out["congested"] = 1
    return idle >= SLOT_WAIT_IDLE_SAMPLES


def _scheduled_route(route):
    return route in ("mcs.extract", "mcs.semantic", "mcs.patient_context", "mcs.qc", "mcs.bench",
                     "mcs.realtime", "mcs.homecare")


def admitted_chat(client_route: str, prompt: str, *,
                  broker_path: str | None = None,
                  wait_s: float = 0, deadline: float | None = None,
                  error_out: dict | None = None, **kw) -> dict | None:
    """Preserve optional admission while binding scheduled MCS calls to physical slots."""
    broker = _broker(broker_path)
    if (scheduling_enabled() and client_route in broker.routes
            and _scheduled_route(client_route)
            and broker.is_open()):
        _validate_chat_args(prompt, kw.get("endpoint", ENDPOINT), kw.get("timeout", TIMEOUT),
                            kw.get("max_tokens", MAX_TOKENS), deadline, kw.get("history"),
                            kw.get("system"))
        _validate_wait(wait_s)
        if "extra_payload" in kw:
            kw["extra_payload"] = dict(kw["extra_payload"] or {})
        if os.environ.get(WORK_CLASS_ENV) == "RT":
            client_route = "mcs.realtime"
        slot_deadline = deadline if deadline is not None else time.monotonic() + kw.get("timeout", TIMEOUT)
        with _request_turn(slot_deadline, kw.get("turn_min_s", 0.0), request_slot(),
                           held_slots=broker.held_slots) as slot:
            if slot is None:
                unresolved = broker.status()["unresolved"]
                return {"text": None, "status": None,
                        "admission": "completion_unproven" if unresolved else "slot_busy"}
            token = _OWNED_TURN.set(slot)
            try:
                return _admitted_chat(client_route, prompt, broker_path=broker_path, wait_s=wait_s,
                                      deadline=deadline, error_out=error_out, **kw)
            finally:
                _OWNED_TURN.reset(token)
    return _admitted_chat(client_route, prompt, broker_path=broker_path, wait_s=wait_s,
                          deadline=deadline, error_out=error_out, **kw)


def _admitted_chat(client_route: str, prompt: str, *,
                  broker_path: str | None = None,
                  wait_s: float = 0, deadline: float | None = None,
                  error_out: dict | None = None,
                  **kw) -> dict | None:
    """One chat call through the RT/BACKLOG admission boundary.

    ``client_route`` is a route name registered with the broker — its
    bound class (never a caller value) decides RT vs BACKLOG. This
    function does not authenticate the caller. Returns ``chat()``'s response on a sent request;
    on admission denial/deferral returns
    ``{"admission": <reason>, "status": None, "text": None, ...}`` —
    a distinct, honest outcome the caller must not confuse with a
    model answer. A transport failure is ``mark_unknown`` — the
    permit keeps occupying its class until reconciled, never
    optimistically retired."""
    broker = _broker(broker_path)
    cls = broker.routes.get(client_route)
    if cls is None:
        return {"text": None, "finish_reason": None, "usage": None,
                "status": None, "admission": "unknown_client"}
    # invalid arguments fail before a permit exists — never recorded
    # as a backend-uncertain ``unknown`` permit that holds a slot
    _validate_chat_args(prompt, kw.get("endpoint", ENDPOINT),
                        kw.get("timeout", TIMEOUT),
                        kw.get("max_tokens", MAX_TOKENS), deadline, kw.get("history"),
                        kw.get("system"))
    _validate_wait(wait_s)
    # Building caller input can fail before transport. Do it before a
    # permit exists so a malformed mapping cannot strand a sent slot.
    extra = dict(kw.pop("extra_payload", None) or {})
    extra.setdefault("id_slot", request_slot())
    owned = _OWNED_TURN.get()
    if owned is not None:
        extra["id_slot"] = owned
    acq = broker.acquire(client_route, cls, **({"physical_slot": owned} if owned is not None else {}))
    pid = acq.get("permit_id")
    if not acq.get("admitted") and acq.get("reason") == "waiting" \
            and wait_s > 0 and pid is not None:
        # an RT caller may wait out the protected-BG window — bounded
        # by wait_s AND the caller deadline; the permit stays waiting
        # (occupied) the whole time and never overlaps BACKLOG
        until = time.monotonic() + wait_s
        if deadline is not None:
            until = min(until, deadline)
        state = "waiting"
        try:
            while time.monotonic() < until:
                state = broker.poll(pid).get("state", "waiting")
                if state != "waiting":
                    break
                time.sleep(0.05)
        except BaseException:
            # never let a failing cancel mask the original interruption
            with suppress(Exception):
                broker.cancel(pid)
            raise
        if state == "admitted":
            acq = {"admitted": True, "permit_id": pid,
                   "epoch": acq.get("epoch")}
        else:
            if state == "waiting":
                # wait timed out — retire the never-sent intent so the
                # RT-waiting flag does not hold BACKLOG shut
                broker.cancel(pid)
            return {"text": None, "finish_reason": None,
                    "usage": None, "status": None,
                    "admission": f"wait_{state}",
                    "permit_id": pid, "epoch": acq.get("epoch")}
    if not acq.get("admitted"):
        # waiting RT or held backlog — honest deferral, no send; a
        # waiting RT intent the caller will not wait out is retired
        if acq.get("reason") == "waiting" and pid is not None:
            broker.cancel(pid)
        return {"text": None, "finish_reason": None, "usage": None,
                "status": None,
                "admission": acq.get("reason", "held"),
                "permit_id": acq.get("permit_id"),
                "epoch": acq.get("epoch")}
    pid = acq["permit_id"]
    sent = broker.sent(pid)
    if not sent.get("sent"):
        broker.terminal(pid, "not_sent",
                        proof=sent.get("reason"))
        return {"text": None, "finish_reason": None, "usage": None,
                "status": None, "admission": sent.get("reason"),
                "permit_id": pid}
    if deadline is not None and time.monotonic() >= deadline:
        # an expired deadline is rejected before any byte is sent —
        # retire the permit instead of holding a slot as ``unknown``
        broker.terminal(pid, "not_sent", proof="deadline")
        return {"text": None, "finish_reason": None, "usage": None,
                "status": None, "admission": "deadline",
                "permit_id": pid}
    extra["admission_token"] = sent["token"]
    # the caller's error_out still receives unreachable/transport so
    # its deferral policy survives the gate
    err_out = error_out if error_out is not None else {}
    try:
        response = chat(prompt, deadline=deadline, extra_payload=extra,
                        error_out=err_out, **kw)
    except BaseException:
        with suppress(Exception):
            broker.mark_unknown(pid, "interrupted")
        raise
    if response is None:
        _retire_failed_send(broker, pid, err_out.get("kind"), "",
                            congested=bool(err_out.get("congested")))
    else:
        broker.terminal(pid,
                        "done" if response.get("status") == 200
                        else f"http_{response.get('status')}")
    return response


def admitted_probe_format(client_route: str, endpoint: str, model: str,
                          schema: dict | None, *, broker_path: str | None = None,
                          **kw) -> str | None:
    """Pin each admitted format-probe ladder to one scheduled physical slot."""
    broker = _broker(broker_path)
    if (scheduling_enabled() and client_route in broker.routes
            and _scheduled_route(client_route)
            and broker.is_open()):
        deadline = kw.get("deadline")
        _validate_chat_args('Reply with {"ok": true}', endpoint, kw.get("timeout", 10), 20, deadline)
        if os.environ.get(WORK_CLASS_ENV) == "RT":
            client_route = "mcs.realtime"
        slot_deadline = deadline if deadline is not None else time.monotonic() + kw.get("timeout", 10)
        with _request_turn(slot_deadline, PROBE_TURN_MIN_S, request_slot(), held_slots=broker.held_slots) as slot:
            if slot is None:
                return None
            token = _OWNED_TURN.set(slot)
            try:
                return _admitted_probe_format(client_route, endpoint, model, schema,
                                              broker_path=broker_path, **kw)
            finally:
                _OWNED_TURN.reset(token)
    return _admitted_probe_format(client_route, endpoint, model, schema, broker_path=broker_path, **kw)


def _admitted_probe_format(client_route: str, endpoint: str, model: str,
                          schema: dict | None, *,
                          broker_path: str | None = None,
                          **kw) -> str | None:
    """``probe_format`` through the admission boundary — the probe's
    ladder sends real inference POSTs, so it acquires one class permit
    for the whole bounded probe (≤2 sequential sends, same class) and
    injects the token into each. Returns the mode from ``probe_format``
    or ``None`` to defer. A deferral can precede a send or follow a
    partial probe, including a 408, 429 or 503 reply. Use the probe's
    send evidence and the permit ledger to distinguish them."""
    broker = _broker(broker_path)
    cls = broker.routes.get(client_route)
    if cls is None:
        return None   # unregistered route: nothing sent — unobserved, not a plain verdict
    _validate_chat_args('Reply with {"ok": true}', endpoint,
                        kw.get("timeout", 10), 20, kw.get("deadline"))
    owned = _OWNED_TURN.get()
    acq = broker.acquire(client_route, cls, **({"physical_slot": owned} if owned is not None else {}))
    if not acq.get("admitted"):
        if acq.get("reason") == "waiting" and acq.get("permit_id") is not None:
            broker.cancel(acq["permit_id"])
        return None
    pid = acq["permit_id"]
    sent = broker.sent(pid)
    if not sent.get("sent"):
        broker.terminal(pid, "not_sent", proof=sent.get("reason"))
        return None
    deadline = kw.get("deadline")
    if deadline is not None and time.monotonic() >= deadline:
        broker.terminal(pid, "not_sent", proof="deadline")
        return None
    err_out = kw.pop("error_out", None)
    if err_out is None:
        err_out = {}
    try:
        mode = probe_format(endpoint, model, schema,
                            admission_token=sent["token"], error_out=err_out, **kw)
    except BaseException:
        with suppress(Exception):
            broker.mark_unknown(pid, "probe_error")
        raise
    # Plain mode can also mean an interrupted transport. It proves
    # neither completion nor that the backend stopped decoding.
    p = broker._permit(pid)
    if p is not None and p["state"] == "sent":
        if err_out.get("kind"):
            _retire_failed_send(broker, pid, err_out["kind"], "probe_",
                                congested=bool(err_out.get("congested")))
        else:
            broker.terminal(pid, "done", proof="probe_returned")
    return mode


def _retire_failed_send(broker, pid: int, kind: str | None,
                        proof_prefix: str, congested: bool = False) -> None:
    """Retire a sent permit whose request produced no usable answer.

    Only a refused connection proves the backend never saw the request,
    and only an HTTP 200 with an unusable body proves it finished; any
    other failure leaves the permit ``unknown`` so it keeps occupying
    its class (the module's fail-closed rule)."""
    if kind in ("unreachable", "busy", "not_sent"):
        # refused connection, pre-send deadline, or the GPU turn never
        # came: never sent
        broker.terminal(pid, "not_sent", proof=kind)
    elif kind == "protocol":
        broker.terminal(pid, "done", proof=f"{proof_prefix}malformed_200")
    else:
        # the backend may still be decoding — never assumed free; a
        # congestion-observed timeout is the same unknown, only labelled
        broker.mark_unknown(pid, f"{proof_prefix}transport_congested" if congested
                            else f"{proof_prefix}transport")


def _validate_wait(wait_s):
    if isinstance(wait_s, bool) or not isinstance(wait_s, int | float) \
            or not math.isfinite(wait_s) or wait_s < 0:
        raise ValueError("wait_s_invalid")


def _valid_route(route) -> bool:
    return isinstance(route, str) and 1 <= len(route) <= 80 and route.isascii() \
        and all(c.islower() or c.isdigit() or c in "._-" for c in route)


@contextmanager
def call_route(route: str, *, inherit: bool = False):
    """Scope local-LLM wire metrics to one caller route.

    ``inherit=True`` leaves an outer route in place, so a specific caller
    (for example OCR) is not overwritten by a generic nested extraction
    scope. Routes are internal metric labels, never payload text."""
    if not _valid_route(route):
        raise ValueError("llm_metric_route_invalid")
    if inherit and _CALL_ROUTE.get() is not None:
        yield
        return
    token = _CALL_ROUTE.set(route)
    try:
        yield
    finally:
        _CALL_ROUTE.reset(token)


def _metric_route() -> str:
    route = _CALL_ROUTE.get()
    return route if _valid_route(route) else "unscoped"


# The finish reasons a call record keeps; any other value the server sends is logged as null.
_FINISH_REASONS = frozenset({"stop", "length", "tool_calls", "function_call", "content_filter"})


def _emit_call_record(record: dict) -> None:
    """Append one allowlisted JSON metric line to mcs.log.

    In captured worker processes stdout is already the durable private
    log; outside capture append through the same run-log boundary. A
    logging failure must never change an inference result."""
    line = json.dumps(record, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"))
    try:
        import run_log
        if run_log.is_captured():
            print(line, flush=True)
        else:
            from mcs_util import HOME
            run_log.append(os.path.join(HOME, "data"),
                           (line + "\n").encode("utf-8"))
    except Exception:
        with suppress(Exception):
            print("local_llm_call_log_failed", file=sys.stderr, flush=True)


_METRIC_TIMINGS = ("prompt_n", "cache_n", "predicted_n", "prompt_ms", "predicted_ms")
# Request-shape fields of a call record: numbers and fixed codes taken from
# the sent body, never its text. A schema name is kept only when it has the
# shape of the code constants that name schemas; any other name is "other".
_METRIC_SHAPE = ("cap", "fmt", "schema", "prompt_chars", "slot", "slot_ctx")
_SCHEMA_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_FORMAT_CODES = {"json_schema": "schema", "json_object": "object"}
# repeat_ratio: the share of aligned REPEAT_CHUNK-character pieces of a
# length-stopped answer that already occur earlier in it. A runaway loop of
# any period scores near 1, a long but varied answer near 0.
REPEAT_CHUNK = 64
REPEAT_TEXT_MAX = 65536


def _request_shape(body: dict) -> dict:
    """Allowlisted numbers and codes describing one sent chat body."""
    cap = body.get("max_tokens")
    response_format = body.get("response_format")
    if response_format is None:
        fmt, schema = "plain", None
    elif isinstance(response_format, dict):
        kind = response_format.get("type")
        fmt = _FORMAT_CODES.get(kind, "other") if isinstance(kind, str) else "other"
        schema = None
        if fmt == "schema":
            spec = response_format.get("json_schema")
            name = spec.get("name") if isinstance(spec, dict) else None
            schema = name if isinstance(name, str) and _SCHEMA_NAME.match(name) else "other"
    else:
        fmt, schema = "other", None
    slot = body.get("id_slot")
    texts = [m.get("content") if isinstance(m, dict) else None for m in body["messages"]]
    return {"cap": cap if type(cap) is int and cap > 0 else None,
            "fmt": fmt, "schema": schema,
            # a non-text part (an image) has no character length: unobserved, not short
            "prompt_chars": (sum(len(t) for t in texts)
                             if texts and all(isinstance(t, str) for t in texts) else None),
            "slot": slot if type(slot) is int and 0 <= slot < SLOT_COUNT else None,
            "slot_ctx": _SLOT_CTX_SEEN}


def repeat_ratio(text: str) -> float:
    """Share of aligned REPEAT_CHUNK pieces that occur earlier in *text* (0..1)."""
    text = text[:REPEAT_TEXT_MAX]
    starts = range(0, len(text) - REPEAT_CHUNK + 1, REPEAT_CHUNK)
    if not starts:
        return 0.0
    repeated = sum(1 for start in starts
                   if text.find(text[start:start + REPEAT_CHUNK], 0, start + REPEAT_CHUNK - 1) != -1)
    return round(repeated / len(starts), 3)


def _record_wire_call(start: float, body, status=None, raw: bytes | None = None,
                      error: str | None = None, *, endpoint: str | None = None) -> None:
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        return  # /slots and /models probes are not LLM generations
    record = {"event": "local_llm_call", "ts": round(time.time(), 3),
              "route": _metric_route(), "seconds": round(time.monotonic() - start, 3),
              "status": status if type(status) is int else None,
              **dict.fromkeys(_METRIC_TIMINGS), "finish_reason": None,
              **_request_shape(body)}
    if error is not None:
        record["error"] = error
    if raw is not None:
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            timings = _timings_dict(payload.get("timings")) or {}
            for key in _METRIC_TIMINGS:
                record[key] = timings.get(key)
            choices = payload.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                finish = choices[0].get("finish_reason")
                record["finish_reason"] = (finish if isinstance(finish, str)
                                          and finish in _FINISH_REASONS else None)
                message = choices[0].get("message")
                text = message.get("content") if isinstance(message, dict) else None
                if record["finish_reason"] == "length" and isinstance(text, str):
                    # a number only: no piece of the answer leaves this function
                    record["repeat_ratio"] = repeat_ratio(text)
    with suppress(Exception):
        import llm_monitor
        llm_monitor.track(body, record, endpoint=endpoint)
    try:
        _emit_call_record(record)
    except Exception:
        pass


def _wire_failure_kind(error: BaseException) -> str:
    """Metric label of a failed ``bounded_http_request``.

    ``not_sent``/``unreachable``/``transport`` match the kinds ``chat``
    reports on its exception path (its text is pinned, so it keeps its
    own copy). ``invalid`` is a request ``bounded_http`` rejected while
    validating it, before any worker started, so nothing was sent."""
    if isinstance(error, bounded_http.NotSentTimeout):
        return "not_sent"
    if isinstance(getattr(error, "reason", error), ConnectionRefusedError):
        return "unreachable"
    if isinstance(error, ValueError):
        return "invalid"
    return "transport"


def _observe_call(started: float, body, deadline, *, status=None, raw=None, error=None) -> None:
    observer = call_observer.get()
    if observer is not None:
        observer({"started": started, "ended": time.monotonic(), "deadline": deadline, "route": _metric_route(),
                  "body": body, "status": status, "raw": raw, "error": error})


def bounded_request(endpoint: str, method: str, body, timeout: float,
                    deadline: float | None = None):
    """Pre-wired ``bounded_http.bounded_http_request`` for
    unauthenticated loopback calls — worker isolation, byte bound,
    absolute deadline."""
    start = time.monotonic()
    try:
        status, headers, raw = bounded_http.bounded_http_request(
            endpoint, method, body, timeout, api_key=None, deadline=deadline)
    except Exception as error:
        if method == "POST":
            _observe_call(start, body, deadline, error=_wire_failure_kind(error))
            with suppress(Exception):
                _record_wire_call(start, body, endpoint=endpoint, error=_wire_failure_kind(error))
        raise
    if method == "POST":
        _observe_call(start, body, deadline, status=status, raw=raw)
        with suppress(Exception):
            _record_wire_call(start, body, endpoint=endpoint, status=status, raw=raw)
    elif status == 200 and endpoint.endswith("/slots"):
        with suppress(Exception):
            _note_slot_ctx(raw)
    return status, headers, raw


def _usage_dict(usage) -> dict | None:
    if not isinstance(usage, dict):
        return None
    out = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = usage.get(key)
        if type(value) is int and value >= 0:
            out[key] = value
    return out or None


def _timings_dict(timings) -> dict | None:
    """llama.cpp `timings` block — numeric fields only. prompt_n/
    cache_n expose the per-slot prefix-cache hit (cache_n tokens were
    already in KV and skipped re-evaluation); predicted_ms/prompt_ms
    split decode time from prompt evaluation so throughput tuning is
    measured, not guessed. Missing/absent fields stay absent."""
    if not isinstance(timings, dict):
        return None
    out = {}
    for key in ("prompt_n", "prompt_ms", "predicted_n", "predicted_ms",
                "cache_n"):
        value = timings.get(key)
        if (type(value) in (int, float)
                and 0 <= value <= sys.float_info.max and math.isfinite(value)):
            out[key] = value
    return out or None


# Earlier turns one request may carry before its prompt (a conversation
# continued, e.g. a repair that reuses the first prompt as a cached prefix).
HISTORY_MAX_TURNS = 16


def _history_messages(history) -> list:
    """The chat messages of *history*: alternating user/assistant turns that
    start with the user and end with the assistant, each non-empty text.
    ``None`` is no history; anything else raises before a request exists."""
    if history is None:
        return []
    if not isinstance(history, list | tuple) or not history \
            or len(history) > HISTORY_MAX_TURNS or len(history) % 2:
        raise ValueError("history_invalid")
    out = []
    for index, turn in enumerate(history):
        role = "user" if index % 2 == 0 else "assistant"
        if not isinstance(turn, dict) or set(turn) != {"role", "content"} \
                or turn["role"] != role or not isinstance(turn["content"], str) \
                or not turn["content"]:
            raise ValueError("history_invalid")
        out.append({"role": role, "content": turn["content"]})
    return out


def _system_messages(system) -> list:
    """The leading system message of a fixed instruction part, or none."""
    if system is None:
        return []
    if not isinstance(system, str) or not system:
        raise ValueError("system_invalid")
    return [{"role": "system", "content": system}]


def message_chars(prompt: str, *, system: str | None = None, history=None) -> int:
    """Characters of every message one ``chat`` call sends (system, history
    and prompt): the prompt length its wire floor and output room count."""
    return sum(len(m["content"]) for m in (*_system_messages(system),
                                           *_history_messages(history))) + len(prompt)


def _validate_chat_args(prompt, endpoint, timeout, max_tokens,
                        deadline=None, history=None, system=None) -> None:
    """Pre-send argument checks shared by ``chat`` and ``admitted_chat``
    — a request rejected here provably never reached the backend."""
    if not isinstance(prompt, str) or not prompt:
        raise ValueError("prompt_invalid")
    _system_messages(system)
    _history_messages(history)
    if not bounded_http.loopback_endpoint_allowed(endpoint):
        raise ValueError("local_endpoint_not_allowed")
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) \
            or abs(timeout) > sys.float_info.max \
            or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout_invalid")
    if max_tokens is not None and (type(max_tokens) is not int
                                 or max_tokens <= 0):
        raise ValueError("max_tokens_invalid")
    if deadline is not None and (
            isinstance(deadline, bool) or not isinstance(deadline, int | float)
            or abs(deadline) > sys.float_info.max
            or not math.isfinite(deadline)):
        raise ValueError("deadline_invalid")


def chat(prompt: str, *, endpoint: str = ENDPOINT, model: str = MODEL,
         max_tokens: int = MAX_TOKENS, timeout: float = TIMEOUT,
         deadline: float | None = None, response_format=None,
         extra_payload: dict | None = None,
         request_fn=None, error_out: dict | None = None,
         turn_min_s: float = 0.0, history: list | None = None,
         system: str | None = None, send_allowed=None) -> dict | None:
    """One chat-completions round trip.

    Returns ``{"text", "finish_reason", "usage", "status"}`` on a parsed
    HTTP 200, or ``None`` on transport/protocol failure.  ``request_fn``
    is the ``(endpoint, method, body, timeout, deadline) ->
    (status, headers, raw)`` seam — tests inject a fake loopback here
    and ``semantic.llm_chat`` passes ``bounded_request`` to keep
    worker isolation.  ``error_out``, when given, receives
    ``{"kind": "unreachable"|"not_sent"|"transport"}`` on the exception
    path, or
    ``{"kind": "protocol"}`` when an HTTP 200 body is unusable —
    "unreachable" means the server refused the connection outright
    (never started / down), which callers may treat as free-of-cost
    unlike a timeout that consumed real server work.
    ``system`` sends a fixed instruction part as a leading system message
    (the server can checkpoint and reuse it across calls); ``history`` (see
    :func:`_history_messages`) puts earlier turns before the prompt. Without
    both the body is the single user message.
    """
    _validate_chat_args(prompt, endpoint, timeout, max_tokens, deadline, history, system)
    messages = [*_system_messages(system), *_history_messages(history),
                {"role": "user", "content": prompt}]
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
        # No tools: the model cannot act, only answer.
    }
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if response_format is not None:
        body["response_format"] = response_format
    if extra_payload:
        body.update(extra_payload)
    # a reaped worker, so a slow response cannot extend the deadline
    send = request_fn or bounded_request
    selected_slot = body.get("id_slot", request_slot())
    # Only an explicitly chosen slot — caller payload, scheduler path,
    # scoped/env override or a turn already held by the caller — holds
    # the turn after a transport failure; a request that fell back to
    # the default slot releases it at once.
    caller_pinned_slot = type(body.get("id_slot")) is int
    wait_for_idle = (scheduling_enabled() or caller_pinned_slot
                     or _BACKGROUND_SCOPE.get() is not None
                     or _OWNED_TURN.get() is not None
                     or _env_slot() is not None)
    if type(selected_slot) is not int or not 0 <= selected_slot < SLOT_COUNT:
        selected_slot = request_slot()
    slot_deadline = (time.monotonic() + timeout
                     if scheduling_enabled() and deadline is None else deadline)
    with _request_turn(slot_deadline, turn_min_s, selected_slot) as turn:
        if turn is None:
            # the deadline passed while another backlog lane held the
            # GPU: nothing was sent and the server is fine, so callers
            # defer without charging an attempt or the breaker
            if error_out is not None:
                error_out["kind"] = "busy"
            return None
        # The acquired turn owns the wire slot, including legacy and nested calls.
        body["id_slot"] = turn
        from llm_switch import wire
        outgoing = None
        sent_slot = None
        try:
            with wire(endpoint, body) as outgoing:
                # The slot and the backend switch can each block. Recheck the
                # caller's permission after both waits, before marking a send.
                if send_allowed is not None and not send_allowed():
                    if error_out is not None:
                        error_out["kind"] = "not_sent"
                    return None
                sent_slot = outgoing.get("id_slot")
                _note_direct_send(outgoing)
                try:
                    status, _headers, raw = send(
                        endpoint, "POST", outgoing,
                        max(timeout, wire_floor(
                            "".join(m["content"] for m in messages), max_tokens)),
                        deadline)
                except urllib.error.HTTPError as error:
                    status = error.code
                    try:
                        raw = error.read(4096)
                    except Exception:
                        raw = b""
        except Exception as error:
            if error.__class__.__name__ == "RuntimeGuardError":
                raise
            # A failed switch check (including its own HTTP probe) never
            # entered the generation request. Retire the admission permit.
            if outgoing is None:
                if error_out is not None:
                    error_out["kind"] = "busy"
                return None
            reason = getattr(error, "reason", error)
            kind = ("not_sent" if isinstance(error, bounded_http.NotSentTimeout)
                    else "unreachable"
                    if isinstance(reason, ConnectionRefusedError)
                    else "transport")
            if error_out is not None:
                error_out["kind"] = kind
            # a sent request that died in transport may still be decoding
            # on our slot: keep the turn until the slot reports idle
            if kind == "transport" and isinstance(error, OSError) \
                    and (_turn_path() or scheduling_enabled()) \
                    and wait_for_idle and sent_slot is not None:
                confirmed = _wait_slot_idle(send, endpoint, sent_slot,
                                            deadline, error_out)
                if scheduling_enabled():
                    import llm_slot_schedule
                    directory = os.environ[SCHEDULE_ENV]
                    if confirmed:
                        llm_slot_schedule.clear_stuck(directory,
                                                      sent_slot)
                    else:
                        llm_slot_schedule.mark_stuck(directory,
                                                     sent_slot)
            return None
        if status == 200 and sent_slot is not None and scheduling_enabled():
            # proven usable while the turn still holds the slot lock, so a
            # later call's failure record cannot be erased by this release
            import llm_slot_schedule
            llm_slot_schedule.clear_stuck(os.environ[SCHEDULE_ENV],
                                          sent_slot)
    if status != 200 or len(raw) > bounded_http.MAX_RESPONSE_BYTES:
        return {"text": None, "finish_reason": None, "usage": None,
                "status": status, **_rejection_details(status, raw)}
    # An HTTP 200 proves the backend finished the request even when the
    # body is unusable — report "protocol" so admission retires the
    # permit instead of holding it as an unknown transport failure.
    try:
        out = strict_json(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return _malformed(error_out)
    if not isinstance(out, dict) \
            or not isinstance(out.get("choices"), list) \
            or not out["choices"] \
            or not isinstance(out["choices"][0], dict):
        return _malformed(error_out)
    choice = out["choices"][0]
    message = choice.get("message")
    if not isinstance(message, dict):
        return _malformed(error_out)
    text = message.get("content")
    if text is not None:
        if not isinstance(text, str):
            return _malformed(error_out)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return _malformed(error_out)
    finish = choice.get("finish_reason")
    if finish is not None and not isinstance(finish, str):
        finish = str(finish)
    return {"text": text, "finish_reason": finish,
            "usage": _usage_dict(out.get("usage")),
            "timings": _timings_dict(out.get("timings")),
            "status": status}


# The codes llama.cpp and OpenAI-compatible servers give an over-long prompt.
_OVERFLOW_CODE = re.compile(r"exceed_context_size|context_length_exceeded", re.I)
# A refused response format also speaks of limits ("number of repetitions exceeds
# sane defaults"): these words keep it a format rejection, so the ladder still steps down.
_FORMAT_REFUSAL = re.compile(
    r"grammar|gbnf|schema|response.?format|json_object|structured.?output|guided|"
    r"repetition|nest(?:ed|ing)|complexity|pattern|regex|sampler", re.I)
# A format diagnostic may quote multiple sentences. Keep ordinary request
# labels and provider messages intact, including quotes around a real refusal.
_FORMAT_EXAMPLE = re.compile(
    rf"(\b(?:(?:invalid|unsupported|malformed) (?:json[ _-]?)?(?:{_FORMAT_REFUSAL.pattern})|"
    rf"(?:{_FORMAT_REFUSAL.pattern}) error|grammar|gbnf)\s*:\s*)"
    r'''(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`[^`]*`)''', re.I | re.S)
_REQUEST_LABEL = re.compile(
    r"^\s*(?:(?:your|the|for) )?(?:structured[ _-]?output|json[ _-]?(?:schema|object)|response[ _-]?format)"
    r"(?= requests?\b|\s*[:,–—-])", re.I)
_NEGATED_LIMIT = re.compile(r"(?:\bnot|n't|\bnever)\s+exceeded\b", re.I)
# Length and quota complaints can concern unrelated fields. Require a
# context bound or a prompt/input length complaint before splitting the input.
_RATE_LIMIT = re.compile(
    r"\b(?:quota|rate[ _-]?limit(?:ed|ing)?|[rt]p[ms])\b|"
    r"(?:\bper\s+|/\s*)(?:\d+\s*)?(?:s|sec|second|m|min|minute|h|hr|hour|day|week|month)s?\b",
    re.I)
_MODEL_OR_QUOTA_REFUSAL = re.compile(
    r"\b(?:model[ _-]name (?:is )?too long|(?:quota|rate limit) exceeded|"
    r"exceeded (?:your |the )?(?:current )?quota|insufficient quota)\b", re.I)
_TOKEN_RATE = re.compile(
    r"\b(?:too many (?:input |prompt )?(?:requests?|tokens?)|"
    r"(?:requests?|token count|tokens?|input length|prompt length)(?: \([\d,]+ tokens?\))? exceeds?|"
    r"(?:input|prompt) \([\d,]+ tokens?\) (?:is )?too long)\b", re.I)
_CONTEXT_BOUND = r"(?:context (?:size|length|window|limit)|n_ctx)"
_TOKEN_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_CONTEXT_REQUEST = re.compile(
    rf"\b{_CONTEXT_BOUND} (?:is |of )?({_TOKEN_NUMBER}) tokens?[\s.,;]+"
    rf"(?:however,? )?(?:you )?requested ({_TOKEN_NUMBER}) tokens?\b",
    re.I)
_OVERFLOW_TEXT = re.compile(
    rf"\b(?:context overflow|max(?:imum)? {_CONTEXT_BOUND} (?:is |of )?{_TOKEN_NUMBER} tokens?|"
    rf"{_CONTEXT_BOUND}(?: is| was| has been)? exceeded|"
    rf"exceed(?:s|ed)? (?:the )?(?:model's )?(?:available |maximum |max )?{_CONTEXT_BOUND}|"
    r"(?:input|prompt)(?: length| token count| \([\d,]+ tokens?\))?(?: is)? too long|"
    r"(?:input|prompt) (?:length|token count)(?: \([\d,]+ tokens?\))? "
    rf"exceeds? (?:the )?(?:max(?:imum)?|limit|{_TOKEN_NUMBER} tokens?)|"
    r"too many (?:input|prompt) tokens|too many tokens (?:in|for) (?:the )?(?:input|prompt|context))\b",
    re.I)


def _refusal_causes(detail: str):
    # "Your structured output request ..." can introduce a real refusal.
    # Keep a diagnostic's quoted examples out of the evidence for both limits.
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", detail):
        if not _NEGATED_LIMIT.search(sentence):
            sentence = _REQUEST_LABEL.sub("", sentence, 1)
        yield _FORMAT_REFUSAL.split(sentence, 1)[0]


def _context_overflow(detail: str, causes: tuple[str, ...]) -> bool:
    if _RATE_LIMIT.search(detail):
        return False
    pair = _CONTEXT_REQUEST.search("\n".join(causes))
    if pair:
        # A capacity alone can be incidental to a format error. A stated
        # request above that capacity is direct evidence of an oversized input.
        try:
            limit, requested = (int(value.replace(",", "")) for value in pair.groups())
        except ValueError:
            return False
        return requested > limit
    return not _FORMAT_REFUSAL.search(detail) and bool(_OVERFLOW_TEXT.search(detail))


def _rejection_kind(status, raw) -> str | None:
    """Classify a bounded local-server rejection without retaining response text."""
    return _rejection_details(status, raw)["rejection"]


def _rejection_details(status, raw) -> dict:
    """Keep the persisted rejection categories; only the live call needs retry advice."""
    if status not in (400, 404, 422):
        return {"rejection": None}
    detail = ""
    try:
        body = json.loads(raw.decode("utf-8"))
        if isinstance(body, dict):
            error = body.get("error", body)
            if isinstance(error, dict):
                # A model or quota code takes precedence over the description of the request.
                if any(error.get(key) in ("rate_limit_exceeded", "insufficient_quota", "model_not_found")
                       for key in ("code", "type")):
                    return {"rejection": "http_rejection", "format_independent": True}
                detail = "\n".join(str(error.get(key) or "") for key in ("code", "message", "type"))
            elif error is not None:
                detail = str(error)
            elif body.get("message") is not None:
                detail = str(body["message"])
    except (UnicodeDecodeError, ValueError, RecursionError):
        detail = ""
    # Isolate an example before looking for codes, sentences or token counts.
    detail = _FORMAT_EXAMPLE.sub(r"\1\n", detail)
    if _OVERFLOW_CODE.search(detail):
        return {"rejection": "context_overflow"}
    causes = tuple(_refusal_causes(detail))
    for cause in causes:
        if _MODEL_OR_QUOTA_REFUSAL.search(cause) or (_RATE_LIMIT.search(cause) and _TOKEN_RATE.search(cause)):
            return {"rejection": "http_rejection", "format_independent": True}
    if _context_overflow(detail, causes):
        return {"rejection": "context_overflow"}
    return {"rejection": "http_rejection"}


def _format_independent(response: dict) -> bool:
    return response.get("rejection") == "context_overflow" or response.get("format_independent") is True


def _malformed(error_out: dict | None) -> None:
    if error_out is not None:
        error_out["kind"] = "protocol"
    return None


def acceptance_error(response: dict | None) -> str | None:
    """Canonical acceptance policy — ``None`` means acceptable.

    ``length`` stops and empty text are explicit incompletes, never a
    success payload.  Structural validation stays with the caller; this
    layer only rules out transport-level and truncation outcomes.
    """
    if response is None:
        return "transport"
    if response.get("status") != 200:
        return "http_status"
    if response.get("finish_reason") == "length":
        return "length_stop"
    if response.get("finish_reason") != "stop":
        return "finish_reason_invalid"
    text = response.get("text")
    if not isinstance(text, str) or not text.strip():
        return "empty"
    return None


def probe_format(endpoint: str, model: str, schema: dict | None,
                 timeout: float = 10, verify=None,
                 deadline: float | None = None, request_fn=None,
                 slot: int | None = None,
                 admission_token: str | None = None,
                 error_out: dict | None = None) -> str | None:
    """Detect the best ``response_format`` the server accepts.

    Ladder: json_schema (if *schema* given) -> json_object -> plain.
    A mode is accepted only when the probe reply parses as a JSON object
    — a 200 with prose means the constraint silently failed open.
    Returns the accepted mode, or ``"plain"`` when every constraint was
    rejected; transport failure after the request left aborts probing
    and also yields ``"plain"`` with ``error_out["kind"] == "transport"``,
    which callers must treat as unconfirmed rather than cache, while a probe
    deferred by admission (``busy``), whose
    deadline expired before the request was handed to the wire
    (``not_sent``), refused by the connection (``unreachable``) or
    answered 408, 429 or 503 returns ``None`` so callers can defer.
    A known context, model-name or quota refusal also defers the body:
    the server has not established that any format is unsupported.
    A deadline between candidate formats also leaves the probe incomplete.
    *slot* pins the probe's wire ``id_slot``; ``None`` resolves it via
    :func:`request_slot`, so the per-process ``MCS_LLM_SLOT`` override —
    or the caller's own slot decision — governs probes exactly as it
    does the calls they precede.
    """
    if scheduling_enabled() and deadline is not None and _OWNED_TURN.get() is None:
        _validate_chat_args('Reply with {"ok": true}', endpoint, timeout, 20, deadline)
        preferred = slot if type(slot) is int and 0 <= slot < SLOT_COUNT else request_slot()
        with _request_turn(deadline, PROBE_TURN_MIN_S, preferred) as selected:
            if selected is None:
                return None
            token = _OWNED_TURN.set(selected)
            try:
                return probe_format(endpoint, model, schema, timeout, verify, deadline,
                                    request_fn, selected, admission_token, error_out)
            finally:
                _OWNED_TURN.reset(token)
    verify = verify or (lambda text: isinstance(_json_obj(text), dict))
    if error_out is None:
        error_out = {}
    # A malformed OR out-of-range caller slot must not become an
    # unpinned request — llama.cpp treats out-of-range id_slot as
    # unpinned, which could land the probe on the real-time slot.
    # Fall back to the default resolver.
    id_slot = slot if type(slot) is int \
        and 0 <= slot < SLOT_COUNT else request_slot()
    candidates = []
    if schema is not None:
        # A server that ignores json_schema will echo the prompt's "ok"
        # instead of this marker; that response must not select schema.
        candidates.append(("schema", {"type": "json_schema",
                                      "json_schema": {
                                          "name": "mcs_format_probe",
                                          "schema": {
                                              "type": "object",
                                              "properties": {"probe": {
                                                  "type": "string",
                                                  "enum": ["schema"]}},
                                              "required": ["probe"],
                                              "additionalProperties": False}}}))
    candidates.append(("object", {"type": "json_object"}))
    operation_deadline = time.monotonic() + timeout
    if deadline is not None:
        operation_deadline = min(operation_deadline, deadline)
    for mode, rf in candidates:
        remaining = operation_deadline - time.monotonic()
        if remaining <= 0:
            # Earlier replies remain send evidence, never a rejection
            # of a constraint we had no time to try.
            return None
        try:
            payload = {"id_slot": id_slot}
            if admission_token is not None:
                payload["admission_token"] = admission_token
            response = chat(
                'Reply with {"ok": true}', endpoint=endpoint, model=model,
                max_tokens=20, timeout=remaining, deadline=operation_deadline,
                response_format=rf, extra_payload=payload,
                request_fn=request_fn, error_out=error_out,
                turn_min_s=PROBE_TURN_MIN_S)
            if response is None:
                if error_out.get("kind") in ("busy", "not_sent", "unreachable"):
                    return None  # nothing sent: probe again next call
                # transport/protocol death: the wire was reached or the
                # outcome is uncertain — per-call send evidence, never a
                # global timestamp another worker could have moved
                error_out["sent"] = True
                error_out.setdefault("kind", "transport")
                break
            error_out["sent"] = True
            # every HTTP status is evidence: a pure format-rejection
            # streak can only be told apart when unusable 200s and 5xx
            # appear beside the rejections, never filtered out
            sts = error_out.setdefault("statuses", [])
            if response["status"] not in sts and len(sts) < 8:
                sts.append(response["status"])
            if response["status"] in (408, 429, 503) or _format_independent(response):
                # A refusal unrelated to the format cannot establish a
                # weaker verdict. Defer before any further probe or body.
                error_out["status"] = response["status"]
                return None
            if response["status"] != 200:
                continue
            # endpoint health evidence is a completed answer, not any 200:
            # empty/length-truncated bodies stay unproven, while a valid
            # completion that merely fails the format verify still proves
            # the endpoint alive (the verify outcome picks the mode)
            if acceptance_error(response) is None:
                error_out["answered"] = True
            else:
                # A usable answer at the next rung proves the endpoint
                # alive, but cannot confirm that this format failed.
                error_out["incomplete"] = True
                continue
            content = response["text"]
            if (isinstance(content, str) and verify(content)
                    and (mode != "schema"
                         or _json_obj(content) == {"probe": "schema"})):
                return mode
        except (OSError, ValueError):
            error_out["sent"] = True
            error_out.setdefault("kind", "transport")
            break                   # transport dead — stop probing
    return "plain"


# Shared response-format ladder state. The first rung a caller probes needs
# no retry; lower rungs are retried upward after the cooldown so a server
# restart/model swap can recover the stronger constraint.
FORMAT_PROBE_RETRY_S = 600
FORMAT_REJECT_STATUSES = (400, 404, 422)
NEXT_FORMAT = {"schema": "object", "object": "plain"}
# A probe is small but unforgiving: fired into a busy GPU it dies at its
# short timeout and the caller defers anyway, so firing it never buys
# anything under congestion. Defer unprobed while every observed slot is decoding —
# but not forever: past the starvation horizon the probe goes out even
# into a busy server rather than never learning the format again.
PROBE_DEFER_STARVATION_S = 300.0
_probe_defer_since: dict = {}
# Keep several concurrent targets, but forget retired settings on subsequent
# lookups. The idle horizon exceeds both the probe wait and the retry interval.
_FORMAT_MEMORY_LIMIT = 64
_FORMAT_IDLE_S = 3600
_format_lock = Lock()


def _make_recent(memory, key):
    """Reserve the newest position under _format_lock, dropping the least recently used pair."""
    memory.pop(key, None)
    if len(memory) >= _FORMAT_MEMORY_LIMIT:
        memory.pop(next(iter(memory)))


class FormatMemory(MutableMapping):
    """Expose (mode, verdict time) pairs while tracking idle time separately."""

    def __init__(self):
        self._entries = {}

    def __len__(self):
        return len(self._entries)

    def __iter__(self):
        with _format_lock:
            return iter(tuple(self._entries))

    def __getitem__(self, key):
        with _format_lock:
            return self._entries[key][0]

    def __delitem__(self, key):
        with _format_lock:
            del self._entries[key]

    def clear(self):
        with _format_lock:
            self._entries.clear()

    def __setitem__(self, key, entry):
        with _format_lock:
            _make_recent(self._entries, key)
            self._entries[key] = (entry, entry[1])

    def cached(self, key, strongest, retry_s, now):
        with _format_lock:
            for pair, ((mode, stamp), touched) in tuple(self._entries.items()):
                fresh = (now - touched < _FORMAT_IDLE_S if mode == strongest
                         else mode is not None and now - stamp < retry_s)
                if not fresh:
                    del self._entries[pair]
            hit = self._entries.pop(key, None)
            if hit is None:
                return None
            # A hit must not rebase a later extraction downgrade on the access time.
            entry, _ = hit
            self._entries[key] = (entry, now)
            return entry[0]


def _defer_probe(key, now, busy):
    """Consume a mature wait once. A missing or evicted pair starts a fresh busy interval."""
    with _format_lock:
        since = _probe_defer_since.get(key, now)
        if not busy or now - since >= PROBE_DEFER_STARVATION_S:
            _probe_defer_since.pop(key, None)
            return False
        _make_recent(_probe_defer_since, key)
        _probe_defer_since[key] = since
        return True


def format_key(endpoint: str, model: str) -> str:
    """Stable opaque key of one endpoint/model pair for durable format marks."""
    import hashlib
    return hashlib.sha256(f"{endpoint}\0{model}".encode("utf-8")).hexdigest()


def format_rejection_marks(path: str, retry_s: float = FORMAT_PROBE_RETRY_S) -> dict:
    """Live durable plain-format rejection marks in ``path`` (hashes and times only)."""
    try:
        with open(path, encoding="utf-8") as f:
            marks = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(marks, dict):
        return {}
    now = time.time()
    return {k: v for k, v in marks.items()
            if type(v) in (int, float) and now - retry_s < v <= now}


def remember_plain_format(path: str, endpoint: str, model: str, *,
                          retry_s: float = FORMAT_PROBE_RETRY_S,
                          max_marks: int = 500) -> None:
    """Persist one plain-format rejection without storing prompt or response text."""
    import safe_io
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            marks = format_rejection_marks(path, retry_s)
            key = format_key(endpoint, model)
            marks.pop(key, None)
            marks[key] = time.time()
            while len(marks) > max_marks:
                marks.pop(next(iter(marks)))
            safe_io.atomic_publish_text(path, json.dumps(marks))
    except OSError:
        # Persistence is an optimization; the same-call retry and the
        # in-memory cooldown still work on read-only/full disks.
        pass


def cached_format(memory: MutableMapping, endpoint: str, model: str, ladder: tuple,
                  retry_s: float = FORMAT_PROBE_RETRY_S, clock=None):
    """The pair's usable cached verdict, or ``None`` when absent/stale."""
    now = (clock or time.monotonic)()
    if _probe_defer_since:
        with _format_lock:
            for pair, started in tuple(_probe_defer_since.items()):
                if now - started >= _FORMAT_IDLE_S:
                    del _probe_defer_since[pair]
    if isinstance(memory, FormatMemory):
        return memory.cached((endpoint, model), ladder[0], retry_s, now)
    entry = memory.get((endpoint, model))
    if entry is None:
        return None
    mode, ts = entry
    if mode == ladder[0]:
        return mode
    if mode is not None and now - ts < retry_s:
        return mode
    return None


def probe_format_cached(endpoint: str, model: str, schema: dict | None, *,
                        memory: MutableMapping, client_route: str,
                        retry_s: float = FORMAT_PROBE_RETRY_S,
                        durable_path: str | None = None,
                        timeout: float = 10,
                        deadline: float | None = None,
                        request_fn=None, slot: int | None = None,
                        verify=None, error_out: dict | None = None,
                        catch_exceptions: bool = False, clock=None) -> str | None:
    """Probe and remember the strongest response format one endpoint/model accepts.

    ``memory`` is keyed by ``(endpoint, model)`` and holds ``(mode, monotonic_ts)``.
    The probe returns ``None`` when it is unobserved or its plain answer is
    unconfirmed by transport, so a stale verdict cannot wave a body through.
    A fallback after a server error or a malformed or incomplete answer
    applies only to this call. It expires immediately so the next call probes again.
    A durable plain rejection short-circuits probing until its cooldown ends."""
    if durable_path is not None and format_key(endpoint, model) in format_rejection_marks(durable_path, retry_s):
        return "plain"
    ladder = ("schema", "object", "plain") if schema is not None else ("object", "plain")
    cached = cached_format(memory, endpoint, model, ladder, retry_s, clock)
    if cached is not None:
        return cached
    err_out = error_out if error_out is not None else {}
    kw = dict(timeout=timeout, deadline=deadline, request_fn=request_fn,
              slot=slot, error_out=err_out, verify=verify)
    try:
        key = (endpoint, model)
        if admission_enabled():
            # a permit already gates the admitted probe's share of the
            # server; deferring on top would only delay the format verdict
            mode = admitted_probe_format(client_route, endpoint, model, schema, **kw)
            if mode is not None or err_out.get("sent"):
                with _format_lock:
                    _probe_defer_since.pop(key, None)
        else:
            now = (clock or time.monotonic)()
            activity = slot_activity(endpoint, deadline, request_fn)
            if _defer_probe(key, now, activity and all(activity.values())):
                err_out["probe_deferred"] = 1
                return None
            mode = probe_format(endpoint, model, schema, **kw)
    except Exception:
        if not catch_exceptions:
            raise
        return None
    if mode is None or (mode == "plain" and err_out.get("kind") == "transport"):
        return None
    unproven = err_out.get("incomplete") or err_out.get("kind") == "protocol" or any(
        type(status) is int and status >= 500 for status in err_out.get("statuses", ()))
    memory[(endpoint, model)] = (mode, -math.inf if unproven else (clock or time.monotonic)())
    return mode


def response_format_payload(fmt: str, schema: dict | None, schema_name: str | None):
    """The wire ``response_format`` of one ladder rung."""
    if fmt == "schema" and schema is not None:
        return {"type": "json_schema",
                "json_schema": {"name": schema_name or "mcs_response", "schema": schema}}
    if fmt == "object":
        return {"type": "json_object"}
    return None


class FormattedResult(NamedTuple):
    """Fixed outcome codes of one structured local-LLM invocation."""
    outcome: str
    response: dict | None
    format: str | None
    acceptance: str | None
    error: dict
    downgrades: int
    sends: int
    detail: str | None = None
    probe_error: dict | None = None


def formatted_chat(prompt: str, *, endpoint: str, model: str, fmt: str | None = None,
                   client_route: str, schema: dict | None = None,
                   schema_name: str | None = None,
                   timeout: float = TIMEOUT,
                   deadline: float | None = None,
                   max_tokens: int = MAX_TOKENS,
                   extra_payload: dict | None = None,
                   request_fn=None, error_out: dict | None = None,
                   turn_min_s: float = 0.0,
                   probe=None, probe_due: bool = False,
                   probe_error: dict | None = None,
                   hold_probe_turn: bool = False,
                   turn_deadline: float | None = None,
                   floor_s: float = 0.0,
                   probe_margin_s: float = 0.0,
                   turn_slot: int | None = None,
                   turn_fit=None,
                   sender=None, prepare_send=None, before_send=None,
                   interrupt_response=None,
                   on_downgrade=None, before_retry=None,
                   reset_error_each_send: bool = False,
                   history: list | None = None,
                   system: str | None = None) -> FormattedResult:
    """Run one structured local-LLM invocation through the shared state machine.

    This is the single local invocation: optional probe and probe+first-body
    turn ownership, the transport/admission send, response-format downgrade,
    retry loop and :func:`acceptance_error` result code. Budget and failure
    policy stay outside through small hooks: ``probe`` performs the caller's
    cached probe, ``turn_fit`` judges a won probe turn, ``prepare_send``
    adjusts one send, ``before_send``/``before_retry`` stop work with a
    caller-owned detail, ``on_downgrade`` records format memory, and
    ``reset_error_each_send`` reproduces callers whose retry loop used a
    fresh transport-error mapping for every send. ``system`` and ``history``
    (see :func:`chat`) reach the sender only when given."""
    if fmt is None and not probe_due:
        raise ValueError("local_llm_format_unprobed")
    err = error_out if error_out is not None else {}
    probe_err = probe_error if probe_error is not None else {}
    if sender is None:
        sender = ((lambda text, **kw: admitted_chat(client_route, text, **kw))
                  if admission_enabled() else chat)
    downgrades = 0
    sends = 0
    first = True
    while True:
        hold = first and probe_due and hold_probe_turn
        with (call_turn(turn_deadline, floor_s + probe_margin_s, slot=turn_slot)
              if hold else nullcontext()) as held:
            if first:
                first = False
                if probe_due:
                    if (hold and held is None) or (turn_fit is not None and not turn_fit(held)):
                        return FormattedResult("turn_unfit", None, fmt, None,
                                               err, downgrades, sends,
                                               "turn_unfit", probe_err)
                    fmt = probe(probe_err) if probe is not None else None
                    if fmt is None:
                        return FormattedResult("probe_unobserved", None, None,
                                               None, err, downgrades, sends,
                                               "probe_unobserved", probe_err)
            block = (before_send(fmt, sends, downgrades)
                     if before_send is not None else None)
            if block is not None:
                return FormattedResult("send_blocked", None, fmt, None,
                                       err, downgrades, sends, str(block), probe_err)
            if reset_error_each_send:
                err.clear()
            response_format = response_format_payload(fmt, schema, schema_name)
            kw = dict(endpoint=endpoint, model=model, timeout=timeout,
                      max_tokens=max_tokens, deadline=deadline,
                      response_format=response_format,
                      extra_payload=extra_payload, request_fn=request_fn,
                      error_out=err, turn_min_s=turn_min_s)
            if history is not None:
                kw["history"] = history
            if system is not None:
                kw["system"] = system
            if prepare_send is not None:
                override = prepare_send(fmt, response_format, sends, downgrades)
                if override:
                    kw.update(override)
            response = sender(prompt, **kw)
            sends += 1
            if response is not None and response.get("admission"):
                return FormattedResult("admission", response, fmt,
                                       acceptance_error(response), err,
                                       downgrades, sends, None, probe_err)
            interruption = (interrupt_response(response, err, sends)
                            if interrupt_response is not None else None)
            if interruption is not None:
                return FormattedResult("send_interrupted", response, fmt,
                                       acceptance_error(response), err,
                                       downgrades, sends, str(interruption), probe_err)
            if (response_format is not None and response is not None
                    and response.get("status") in FORMAT_REJECT_STATUSES
                    and not _format_independent(response)
                    and fmt in NEXT_FORMAT):
                fmt = NEXT_FORMAT[fmt]
                downgrades += 1
                if on_downgrade is not None:
                    on_downgrade(fmt, response, err, downgrades)
                block = (before_retry(fmt, response, err, downgrades)
                         if before_retry is not None else None)
                if block is None:
                    continue
                return FormattedResult("format_retry_blocked", response, fmt,
                                       acceptance_error(response), err,
                                       downgrades, sends, str(block), probe_err)
            acceptance = acceptance_error(response)
            if response is not None and response.get("admission"):
                outcome = "admission"
            elif response is None:
                outcome = {"busy": "busy", "unreachable": "unreachable",
                           "not_sent": "not_sent"}.get(err.get("kind"), "transport")
            elif response.get("status") == 503:
                outcome = "unavailable"
            elif acceptance is None:
                outcome = "answered"
            else:
                outcome = acceptance
            return FormattedResult(outcome, response, fmt, acceptance, err,
                                   downgrades, sends, None, probe_err)


def _json_obj(text: str):
    try:
        return strict_json(text)
    except (ValueError, RecursionError):
        return None
