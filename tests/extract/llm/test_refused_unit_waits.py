"""A refused unit waits instead of re-heading every pass; what may be sent or adopted is unchanged.

Fully synthetic: temporary ledgers, the routed transport stubs and stubbed refusals only."""
from contextlib import nullcontext
import json
import time

import pytest

import cloud_backlog
import cloud_client
import cloud_inference
import cloud_policy
import cloud_request_guard
import extract_llm as worker
import extract_llm_context
import extract_llm_runner
from anthropic_client import AnthropicError
from cloud_selection_progress_testkit import _cloud_pass, _select, cloud_candidates
from test_anthropic_runtime import old, routed
from test_cloud_response_recovery import legacy_cloud_routes
from test_commit_hold_fairness import claim_rows
from test_pending_superseded_contract import _frozen, _old_context, _persist

__all__ = ["routed", "cloud_candidates"]

SHORT = extract_llm_runner._PREPARE_HOLD_S
SETTLED = extract_llm_runner._SETTLED_REPEAT_HOLD_S


def _refuse_resume(monkeypatch, mid, kind):
    """The post-claim checkpoint capture refuses ``mid``'s saved resume evidence."""
    capture = extract_llm_runner._capture_checkpoint_state
    seen = []

    def refused(db, row, context):
        saved = capture(db, row, context)
        if row["message_id"] == mid:
            seen.append(mid)
            row["_resume_refused" if kind == "proven" else "_checkpoint_conflict"] = True
        return saved
    monkeypatch.setattr(extract_llm_runner, "_capture_checkpoint_state", refused)
    return seen


def _cloud_rows(ledger, *mids):
    """Cloud-eligible rows (project 1), newest first in the given order, under one history scope."""
    now = time.time()
    for mid in mids:
        old(ledger, mid, 1)
    with ledger.db:
        ledger.db.execute("UPDATE messages SET first_seen=?", (now - 1200,))
        for offset, mid in enumerate(mids):
            ledger.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=?", (now - 1200 - offset, mid))
        ledger.db.execute("UPDATE message_revisions SET observed_at=?", (now - 1200,))
        cloud_policy.capture_history_tx(ledger.db, "synthetic-refused-unit-waits", now)


def _local_pass(ledger, limit=1):
    with legacy_cloud_routes():
        return worker.run_pending(ledger, limit=limit, workers=1, budget_s=180,
                                  allow_cloud=True, background=True)


@pytest.mark.parametrize("kind", ["proven", "conflict"])
def test_local_resume_refusal_holds_the_unit_and_the_next_pass_runs_the_tail(routed, monkeypatch, kind):
    """E2: before the hold the refused head was released with no wait and took the
    single-job lane's only slot every pass (the second pass below did nothing). Both a
    proven refusal and a conflict wait the short unbound hold."""
    ledger, _cfg, calls, reserves, results = routed
    old(ledger, mid=1, pid=2)
    old(ledger, mid=2, pid=2)
    monkeypatch.setattr(extract_llm_runner, "llm_extract", lambda *args, **kwargs: {})
    seen = _refuse_resume(monkeypatch, 2, kind)
    first = worker.run_pending(ledger, limit=1, budget_s=180)
    assert first["done"] == 0 and first["deferred"] == 1
    assert first["defer_reasons"] == {"quality_checkpoint_unverified": 1}
    held, = claim_rows(ledger)
    now = time.time()
    assert held["message_id"] == 2
    assert now < held["next_try"] <= now + SHORT and "binding" not in json.loads(held["payload"])
    second = worker.run_pending(ledger, limit=1, budget_s=180)
    assert second["done"] == 1 and second["deferred"] == second["failed"] == 0
    assert seen == [2] and claim_rows(ledger) == [held]
    assert not calls and not reserves and not results


def test_cloud_resume_refusal_holds_the_head_for_the_following_passes(cloud_candidates, monkeypatch):
    """E2, cloud lane: before the hold the refused head stayed in the walk and was
    prepared, claimed and refused again on every pass."""
    led, _, calls, reservations, results = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    seen = _refuse_resume(monkeypatch, head, "proven")
    first = _cloud_pass(led)
    assert seen == [head] and first["done"] == 1
    assert first["defer_reasons"] == {"quality_checkpoint_unverified": 1}
    claim = led.db.execute("SELECT next_try FROM fetch_jobs WHERE kind='extract_claim' AND message_id=?",
                           (head,)).fetchone()
    now = time.time()
    assert claim and now < claim[0] <= now + SHORT
    second = _cloud_pass(led)
    assert seen == [head] and second["done"] == 1
    assert len(calls) == len(reservations) == len(results) == 2


def test_a_carried_resume_refusal_is_held_before_any_claim(routed, monkeypatch):
    """E2, pre-claim: a job that reaches the claim already refused gets the same hold
    in one claim write, before any rule write or provider."""
    ledger, *_ = routed
    old(ledger, mid=1, pid=2)
    old(ledger, mid=2, pid=2)
    prepare = extract_llm_runner._prepare_jobs

    def refused(led, rows, *args, **kwargs):
        jobs, skipped, blocked = prepare(led, rows, *args, **kwargs)
        for row, *_rest in jobs:
            if row["message_id"] == 2:
                row["_resume_refused"] = True
        return jobs, skipped, blocked
    monkeypatch.setattr(extract_llm_runner, "_prepare_jobs", refused)
    monkeypatch.setattr(extract_llm_runner, "_ensure_v1", lambda *args: pytest.fail("refused job wrote rules"))
    report = worker.run_pending(ledger, limit=1, budget_s=180)
    assert report["done"] == 0 and report["defer_reasons"] == {"quality_checkpoint_unverified": 1}
    held, = claim_rows(ledger)
    now = time.time()
    assert held["message_id"] == 2 and now < held["next_try"] <= now + SHORT
    assert "binding" not in json.loads(held["payload"])


def _refuse_history(monkeypatch, refused, refusal):
    """The shared send guard refuses ``refused`` messages with a fixed history classification."""
    real = cloud_policy.request_send_block_reason
    seen = []

    def guard(ledger, cfg, body, **kwargs):
        if kwargs.get("message_id") in refused:
            seen.append(kwargs["message_id"])
            raise cloud_request_guard._classified(AnthropicError("budget_exceeded", "cloud_unit_unresolved"), refusal)
        return real(ledger, cfg, body, **kwargs)
    monkeypatch.setattr(cloud_policy, "request_send_block_reason", guard)
    return seen


@pytest.mark.parametrize("refusal,hold", [
    ("repeat_success", SETTLED), ("repeat_failed", SETTLED), ("repeat_unsettled", SHORT),
    ("disposition", SHORT), ("result_missing", SHORT), ("receipt_inconsistent", SHORT),
])
def test_local_lane_holds_a_settled_repeat_longer(routed, monkeypatch, refusal, hold):
    """E3: the guard's refusal of a same request whose earlier result is settled (no work
    begun) meets the same refusal on every pass, so the local lane holds it longer; an
    unsettled repeat may settle by itself and any other history refusal keeps the short hold."""
    ledger, _cfg, calls, reservations, results = routed
    _cloud_rows(ledger, 1, 2)
    monkeypatch.setattr(cloud_backlog, "owner_alive", lambda: True)
    monkeypatch.setattr(cloud_backlog, "request_slot", lambda *args: nullcontext(True))
    seen = _refuse_history(monkeypatch, {1}, refusal)
    first = _local_pass(ledger)
    assert seen == [1] and first["done"] == 0
    assert first["defer_reasons"] == {"cloud_unit_unresolved": 1}
    held, = claim_rows(ledger)
    now = time.time()
    assert held["message_id"] == 1
    assert now + hold - 120 < held["next_try"] <= now + hold
    # The hold keeps its ownership rules: it binds no source binding.
    assert "binding" not in json.loads(held["payload"])
    second = _local_pass(ledger)
    assert seen == [1] and second["done"] == 1
    assert len(calls) == len(reservations) == len(results) == 1


@pytest.mark.parametrize("tail", [True, False])
def test_resident_walk_passes_multiple_unverifiable_paid_heads(routed, monkeypatch, tail):
    """Two 30-second waits outlast the first short claim. Keep walking without changing either receipt."""
    from datetime import datetime, timezone

    from test_anthropic_runtime import _current_artifacts, _use_real_cloud_accounting

    ledger, cfg, *_ = routed
    _cloud_rows(ledger, *range(1, 4 if tail else 3))
    _use_real_cloud_accounting(monkeypatch)
    monkeypatch.setattr(cloud_backlog, "owner_alive", lambda: True)
    monkeypatch.setattr(cloud_backlog, "request_slot", lambda *_: nullcontext(True))
    posts, local = [], []

    def request(self, method, body, timeout, **kwargs):
        posts.append(1)
        return 200, {}, json.dumps({"model": body["model"], "stop_reason": "end_turn",
            "content": [{"type": "text", "text": '{"symptoms":[]}'}],
            "usage": {"input_tokens": 10, "output_tokens": 2}}).encode()

    def extract(body, *, provider=None, deadline, **kwargs):
        if provider is None:
            local.append(1)
            return {"symptoms": []}
        answer = provider("synthetic prompt", deadline=deadline, max_tokens=100)
        return {"symptoms": []} if answer.get("reused_response") else worker._DEFERRED

    monkeypatch.setattr(worker.anthropic_client.AnthropicClient, "request", request)
    monkeypatch.setattr(extract_llm_runner, "llm_extract", extract)
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    cloud = cfg["cloud_llm"]
    cloud.update(max_concurrency=1, provider_order=["anthropic"],
                 provider_budgets={"anthropic": {"daily_cost_limit_usd": 1, "monthly_cost_limit_usd": 1}})
    end = datetime.fromtimestamp(clock + 10, timezone.utc).isoformat()
    cloud.update(reextract_backlog_until=end, semantic_backlog_until=end)

    def turn(limit=1):
        return worker.run_pending(ledger, limit=limit, workers=1, budget_s=180, background=True,
                                  prioritize_patients=True, approved_first=True, per_write_lock=True)

    with monkeypatch.context() as seed:
        seed.setenv(cloud_policy.BACKLOG_WORKER_ENV, "1")
        assert turn(2)["deferred"] == 2
    assert len(posts) == 2
    # Reproduce legacy receipts that predate the proof of the sender's key.
    with ledger.db:
        ledger.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.credential_tag_v1') "
                          "WHERE kind='cloud_usage_reserve'")

    def evidence():
        return [tuple(row) for row in ledger.db.execute(
            "SELECT * FROM artifacts WHERE kind IN ('cloud_usage_reserve','cloud_usage_result',"
            "'cloud_usage_disposition') ORDER BY artifact_id")]

    before = evidence()
    assert len(before) == 4
    clock += 11
    for _ in range(2):
        assert turn()["defer_reasons"] == {"cloud_guard": 1}
        clock += 31
    if tail:
        # Arrivals have their own turn. An empty one must not forget
        # the regular walk, even when the first lease has now expired.
        assert not worker.run_pending(ledger, limit=1, workers=1, budget_s=180, background=True,
                                      admitted_ids=set(), approved_fill=True)["done"]

        def selected():
            return [row["message_id"] for row in worker._select_pending(
                ledger, 1, None, None, False, guard_walk=ledger._extract_guard_walk)[0]]

        assert selected() == [3]
        # The order hint cannot mask a source change under the same hash.
        ledger.db.execute("BEGIN")
        try:
            ledger.db.execute("UPDATE messages SET sender_name='合成変更' WHERE message_id=1")
            assert selected() == [1]
        finally:
            ledger.db.rollback()
        assert turn()["done"] == 1
        assert [row["message_id"] for row in _current_artifacts(ledger)] == [3]
        assert not getattr(ledger, "_extract_guard_walk", None)
    # Progress or an exhausted walk returns the expired claim to normal selection.
    assert turn()["defer_reasons"] == {"cloud_guard": 1}
    assert evidence() == before and len(posts) == 2 and len(local) == int(tail)


def test_cloud_guard_refusal_holds_the_cloud_head_briefly(cloud_candidates, monkeypatch):
    """Cloud lane: an unverifiable observation (cloud_guard) left no claim and no discard,
    so the next pass gave its only claim to the same head again."""
    led, _, calls, reservations, results = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    real = extract_llm_runner.llm_extract
    attempted = []

    def extraction(body, **kwargs):
        provider = kwargs.get("provider")
        if provider is not None and provider.message_id == head:
            attempted.append(head)
            raise cloud_inference.CloudObservationIncomplete("synthetic observation unavailable")
        return real(body, **kwargs)
    monkeypatch.setattr(extract_llm_runner, "llm_extract", extraction)
    first = _cloud_pass(led)
    assert attempted == [head] and first["done"] == 0
    assert first["defer_reasons"] == {"cloud_guard": 1}
    claim = led.db.execute("SELECT next_try FROM fetch_jobs WHERE kind='extract_claim' AND message_id=?",
                           (head,)).fetchone()
    now = time.time()
    assert claim and now < claim[0] <= now + SHORT
    second = _cloud_pass(led)
    assert attempted == [head] and second["done"] == 1
    assert len(calls) == len(reservations) == len(results) == 1


_RESERVATION_REFUSALS = pytest.mark.parametrize("detail,reason", [
    ("daily_cap", "cloud_budget_blocked"), ("window_history_unverified", "cloud_pricing_unverified")])


def _refuse_reservation(monkeypatch, refused, detail):
    """``refused``'s cloud unit is refused at reservation; every other unit runs as before."""
    real = extract_llm_runner.llm_extract
    attempted = []

    def extraction(body, **kwargs):
        provider = kwargs.get("provider")
        if provider is not None and provider.message_id in refused:
            attempted.append(provider.message_id)
            raise cloud_client.CloudNotSent("budget_exceeded", detail)
        return real(body, **kwargs)
    monkeypatch.setattr(extract_llm_runner, "llm_extract", extraction)
    return attempted


@_RESERVATION_REFUSALS
def test_the_cloud_lane_moves_past_a_reservation_refused_head(cloud_candidates, monkeypatch, detail, reason):
    """Cloud lane: a budget or pricing refusal left no claim, so every following pass gave
    its only claim to the same head again. It now waits the short hold, and the next pass
    runs the row behind it without a request for the refused unit."""
    led, _, calls, reservations, results = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    attempted = _refuse_reservation(monkeypatch, {head}, detail)
    first = _cloud_pass(led)
    assert attempted == [head] and first["done"] == 0
    assert first["defer_reasons"] == {reason: 1}
    claim = led.db.execute("SELECT next_try, payload FROM fetch_jobs WHERE kind='extract_claim' AND message_id=?",
                           (head,)).fetchone()
    now = time.time()
    assert claim and now < claim[0] <= now + SHORT and "binding" not in json.loads(claim[1])
    assert not calls and not reservations and not results
    second = _cloud_pass(led)
    assert attempted == [head] and second["done"] == 1
    assert len(calls) == len(reservations) == len(results) == 1


@_RESERVATION_REFUSALS
def test_a_local_lane_keeps_no_hold_for_a_reservation_refusal(routed, monkeypatch, detail, reason):
    """Local lanes are unchanged: the refused unit keeps no claim and is asked again next pass."""
    ledger, _cfg, calls, reservations, results = routed
    _cloud_rows(ledger, 1, 2)
    attempted = _refuse_reservation(monkeypatch, {1}, detail)
    first = _local_pass(ledger)
    assert attempted == [1] and first["done"] == 0 and first["defer_reasons"] == {reason: 1}
    assert claim_rows(ledger) == []
    second = _local_pass(ledger)
    assert attempted == [1, 1] and second["defer_reasons"] == {reason: 1}
    assert not calls and not reservations and not results


def test_a_local_only_superseded_row_is_left_out_of_the_cloud_selection(routed, monkeypatch):
    """E5: a single-leaf row whose pending records are all retired-generation is always
    turned to its local attempt by preparation. The cloud selection now leaves it out,
    so neither the pass nor a restarted walk prepares it again; the local lane still runs it."""
    ledger, cfg, calls, reserved, results = routed
    cfg["cloud_llm"]["max_concurrency"] = 32
    row, frame = _frozen(ledger, mid=2)
    _persist(ledger, row, frame, _old_context(row, frame))
    old(ledger, 1)
    now = time.time()
    with ledger.db:
        ledger.db.execute("UPDATE messages SET first_seen=?,posted_at_ts=?", (now - 1200, now - 1200))
        ledger.db.execute("UPDATE messages SET posted_at_ts=? WHERE message_id=2", (now - 1100,))
        ledger.db.execute("UPDATE message_revisions SET observed_at=?", (now - 1200,))
        cloud_policy.capture_history_tx(ledger.db, "synthetic-local-only-superseded", now)
    monkeypatch.setattr(extract_llm_runner, "_probe_format", lambda **kw: pytest.fail("cloud probed local backend"))
    stored, = [r for r in worker._select_pending(ledger, 5, None, None, False)[0] if r["message_id"] == 2]
    assert extract_llm_context._superseded_local_only(ledger.db, stored) is True
    prepare, prepared = extract_llm_runner._prepare_jobs, []

    def spy(led, rows, *args, **kwargs):
        prepared.extend(r["message_id"] for r in rows)
        return prepare(led, rows, *args, **kwargs)
    monkeypatch.setattr(extract_llm_runner, "_prepare_jobs", spy)

    def cloud_pass():
        with legacy_cloud_routes():
            return worker.run_pending(ledger, limit=1, workers=1, budget_s=180,
                                      background=True, cloud_only=True, prioritize_patients=True)
    first = cloud_pass()
    # Before: the head was prepared and refused as prepare_cloud_disabled every walk.
    assert first["done"] == 1 and first["defer_reasons"] == {}
    assert prepared == [1] and len(calls) == 1
    ledger._cloud_priority_progress = None     # a restarted walk
    second = cloud_pass()
    assert second["selected"] == 0 and prepared == [1]
    # The local lane still selects it and prepares its current-contract local attempt.
    rows, _fresh = worker._select_pending(ledger, 5, None, None, False)
    assert [r["message_id"] for r in rows] == [2]
    jobs, _skipped, blocked = worker._prepare_jobs(ledger, rows, ("", "synthetic-model"), False,
                                                   load_checkpoints=False)
    assert blocked == 0 and jobs[0][0]["_superseded_local"] is True and jobs[0][0]["_cloud_mode"] == "off"


def test_only_a_bindable_superseded_row_is_local_only(routed):
    """The selection-side check agrees with preparation on a selected row."""
    ledger, *_ = routed
    row, frame = _frozen(ledger)
    stored, = worker._select_pending(ledger, 5, None, None, False)[0]
    # No pending record: nothing is superseded.
    assert extract_llm_context._superseded_local_only(ledger.db, stored) is False
    _persist(ledger, row, frame, _old_context(row, frame))
    assert extract_llm_context._superseded_local_only(ledger.db, stored) is True
    # A multi-piece body is local-only as well, as preparation migrates it.
    long_row, long_frame = _frozen(
        ledger, body="\n".join(f"合成の経過記録{i:03d}。" for i in range(800)), mid=2)
    _persist(ledger, long_row, long_frame, _old_context(long_row, long_frame))
    long_stored = next(candidate for candidate in worker._select_pending(ledger, 5, None, None, False)[0]
                       if candidate["message_id"] == 2)
    assert extract_llm_context._superseded_local_only(ledger.db, long_stored) is True
    # An unbindable value is left to preparation.
    assert extract_llm_context._superseded_local_only(ledger.db, {**dict(stored), "posted_at_ts": float("inf")}) is False


def _block_send(monkeypatch, mid, code):
    """The shared send check refuses ``mid`` before any reservation with a fixed stop code."""
    real, seen = cloud_policy.request_send_block_reason, []

    def guard(ledger, cfg, body, **kwargs):
        if kwargs.get("message_id") == mid:
            seen.append(mid)
            return code
        return real(ledger, cfg, body, **kwargs)
    monkeypatch.setattr(cloud_policy, "request_send_block_reason", guard)
    return seen


@pytest.mark.parametrize("code,lasting", [("monthly_cap", True), ("paused", True),
                                          ("daily_cap", False), ("circuit_open", False)])
def test_cloud_lane_holds_only_a_stop_that_waiting_does_not_lift(cloud_candidates, monkeypatch, code, lasting):
    """Before the hold every restarted walk selected the refused head again, whatever stopped it.
    A stop that clears by itself still does; no stop writes a claim, so the local view is unchanged."""
    led, _, calls, *_ = cloud_candidates
    # The fixture leaves ``provider: auto``: no other provider takes over here.
    monkeypatch.setattr(cloud_policy, "_failover_judge", lambda *args, **kwargs: False)
    head = _select(led, "extract")[0]["message_id"]

    def local_view():
        return [r["message_id"] for r in worker._select_pending(led, 64, None, None, False)[0]]
    before = local_view()
    seen = _block_send(monkeypatch, head, code)
    first = _cloud_pass(led)
    assert seen == [head] and not calls and first["done"] == 0
    assert first["defer_reasons"] == {"cloud_fallback": 1}
    assert first["fallback_codes"] == {"cloud_send_blocked": 1} and first["send_stops"] == {code: 1}
    assert first["cloud_held"] == (1 if lasting else 0)
    assert not claim_rows(led) and local_view() == before and head in before
    led._cloud_priority_progress = None            # a restarted walk
    second = _cloud_pass(led)
    if lasting:
        assert seen == [head] and second["done"] == 1 and len(calls) == 1
        led._cloud_priority_holds["until"][head] = 0.0      # the hold ends
        led._cloud_priority_progress = None
        _cloud_pass(led)
    assert seen == [head, head]


def test_a_changed_setting_ends_the_cloud_lane_hold(cloud_candidates, monkeypatch):
    led, cfg, *_ = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    seen = _block_send(monkeypatch, head, "monthly_cap")
    _cloud_pass(led)
    cfg["cloud_llm"]["max_concurrency"] = 31
    _cloud_pass(led)
    assert seen == [head, head]


def _fix_provider(monkeypatch, mid):
    """``mid`` is bound to its paid history, and another provider takes new work over."""
    real = cloud_inference._history_shape
    monkeypatch.setattr(cloud_inference, "_history_shape", lambda *args, **kwargs: (
        ("unpinned",) if kwargs["message_id"] == mid else real(*args, **kwargs)))
    monkeypatch.setattr(cloud_policy, "_failover_judge", lambda *args, **kwargs: True)


@pytest.mark.parametrize("fixed", [True, False])
def test_a_provider_takeover_passes_over_only_a_unit_that_stays_with_its_provider(
        cloud_candidates, monkeypatch, fixed):
    """Another provider takes new work over, never a unit bound to its paid history: the same
    pass serves the next candidate, and a restarted walk does not meet the refused unit again."""
    led, _, calls, *_ = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    _fix_provider(monkeypatch, head if fixed else None)
    seen = _block_send(monkeypatch, head, "provider_monthly_cap")
    first = _cloud_pass(led)
    assert seen == [head] and first["send_stops"] == {"provider_failover": 1}
    assert first["stops_held"] == first["cloud_held"] == int(fixed)
    assert first["refilled"] == first["done"] == len(calls) == int(fixed)
    assert head in [r["message_id"] for r in worker._select_pending(led, 64, None, None, False)[0]]
    led._cloud_priority_progress = None            # a restarted walk
    second = _cloud_pass(led)
    assert seen == ([head] if fixed else [head, head]) and second["done"] == int(fixed)


@pytest.mark.parametrize("stop", ["circuit_open", "http_429", "provider_daily_cap"])
def test_a_takeover_from_a_passing_stop_refills_but_holds_nothing(cloud_candidates, monkeypatch, stop):
    """The bound unit's provider may answer again in minutes: the next walk asks for it again."""
    led, _, calls, *_ = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    _fix_provider(monkeypatch, head)
    seen = _block_send(monkeypatch, head, stop)
    for asked in (1, 2):
        report = _cloud_pass(led)
        assert seen == [head] * asked and report["send_stops"] == {"provider_failover": 1}
        assert report["refilled"] == report["done"] == 1 and len(calls) == asked
        assert report["stops_held"] == report["cloud_held"] == 0
        led._cloud_priority_progress = None        # a restarted walk


def test_a_parallel_pass_gives_the_slot_of_a_provider_stop_away(cloud_candidates, monkeypatch):
    led, _, calls, *_ = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    _fix_provider(monkeypatch, head)
    _block_send(monkeypatch, head, "provider_monthly_cap")
    parallel, runs = extract_llm_runner._ExtractPass._run_parallel, []

    def run_parallel(self, units):
        runs.append(len(units))
        return parallel(self, units)
    monkeypatch.setattr(extract_llm_runner._ExtractPass, "_run_parallel", run_parallel)
    report = _cloud_pass(led, limit=2)
    assert runs == [2]                             # both claims went to the pool, not the serial path
    assert report["refilled"] == 1 and report["done"] == len(calls) == 2


@pytest.mark.parametrize("code", ["monthly_cap", "paused", "route_closed", "daily_cap"])
def test_a_stop_of_the_whole_lane_gives_no_slot_away(cloud_candidates, monkeypatch, code):
    led, _, calls, *_ = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    _fix_provider(monkeypatch, head)
    seen = _block_send(monkeypatch, head, code)
    report = _cloud_pass(led)
    assert seen == [head] and report["send_stops"] == {code: 1}
    assert report["refilled"] == report["done"] == 0 and not calls


@pytest.mark.parametrize("work", ["effect", "checkpoint"])
def test_a_provider_stop_after_work_began_gives_no_slot_away(cloud_candidates, monkeypatch, work):
    """A send, reservation or recovered answer of the unit, or a checkpoint of the row, keeps it."""
    led, _, calls, *_ = cloud_candidates
    head = _select(led, "extract")[0]["message_id"]
    _fix_provider(monkeypatch, head)
    seen = _block_send(monkeypatch, head, "provider_monthly_cap")
    if work == "effect":
        monkeypatch.setattr(cloud_inference.CloudInferenceUnit, "effect_started", property(lambda unit: True))
    else:
        owns = extract_llm_runner._owns_current_source

        def late_work(ledger, r, lease):
            if seen and r["message_id"] == head:
                r["_work_seen"] = True
            return owns(ledger, r, lease)
        monkeypatch.setattr(extract_llm_runner, "_owns_current_source", late_work)
    report = _cloud_pass(led)
    assert seen == [head] and report["send_stops"] == {"provider_failover": 1}
    assert report["refilled"] == report["done"] == 0 and not calls
