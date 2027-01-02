"""A context reset must leave active cloud reservations available for settlement."""
from decimal import Decimal
import os
from uuid import uuid4

import pytest

import anthropic_client
import cloud_client
import cloud_policy
import cloud_request_guard
import cloud_usage_record
import patient_context_reset as reset
from test_context_cloud_update_identity import cloud, real_cloud, receipts, runtime  # noqa: F401
from test_patient_context_reset import BACKUP, _apply, _disabled, _request, _usage


@pytest.fixture
def pending(runtime, real_cloud, tmp_path):  # noqa: F811
    ledger, clock, _ = runtime
    cfg, posts = real_cloud
    body = anthropic_client.AnthropicClient("synthetic").body("synthetic", 100, None)
    reserve = cloud_policy.usage_reserver(ledger, cfg, route=reset.ROUTE, project_id=1,
                                          unit_key="synthetic-unit", owner={"source_sig": "synthetic"})
    reservation = reserve(body, 120)
    assert not posts
    cloud_policy.stop(ledger)
    backup = tmp_path / BACKUP["name"]
    backup.write_bytes(b"backup!")
    os.utime(backup, (clock.wall, clock.wall))
    return ledger, clock, _disabled(cfg), reservation


def _attempt(ledger, clock, cfg, tmp_path, preview_hash):
    request = _request(preview_hash, command_id=str(uuid4()))
    return _apply(ledger, cfg, request, clock.wall, tmp_path)


def _refused(ledger, clock, cfg, tmp_path):
    before = receipts(ledger)
    plan = reset.preview(ledger.db, cfg=cfg, now=clock.wall)
    assert plan["refusal"] == "cloud_in_flight" and plan["unsettled_reservations"] == 1
    assert _attempt(ledger, clock, cfg, tmp_path, plan["preview_hash"]) == ("cloud_in_flight", {})
    assert receipts(ledger) == before and not ledger.artifacts(cloud_policy.CARRYOVER_KIND)
    return plan["preview_hash"]


def test_late_result_settles_after_refusal_and_reset_requires_a_new_preview(pending, tmp_path):
    ledger, clock, cfg, reservation = pending
    clock.wall += 601
    previous = _refused(ledger, clock, cfg, tmp_path)
    clock.wall += 1
    result = {"model": reservation["model"], "request_fp": reservation["request_fp"],
              "http_class": "http_200", "usage": {"input_tokens": 10, "output_tokens": 2}}
    cloud_usage_record.record_result(ledger, reservation, result)
    cloud_usage_record.record_result(ledger, reservation, result)
    assert len(ledger.artifacts("cloud_usage_result")) == 1
    before = _usage(ledger)
    assert before["day"]["unresolved_requests"] == 0
    assert 0 < Decimal(before["day"]["settled_cost_usd"]) < Decimal(reservation["max_cost_usd"])
    assert _attempt(ledger, clock, cfg, tmp_path, previous) == ("preview_changed", {})
    plan = reset.preview(ledger.db, cfg=cfg, now=clock.wall)
    assert plan["refusal"] is None and plan["unsettled_reservations"] == 0
    assert _attempt(ledger, clock, cfg, tmp_path, plan["preview_hash"])[0] is None
    assert not receipts(ledger) and _usage(ledger) == before


@pytest.mark.parametrize("case", ["missing", "timeout", "legacy"])
def test_unsettled_reservation_keeps_its_maximum_through_the_recovery_deadline(pending, tmp_path, case):
    ledger, clock, cfg, reservation = pending
    timeout = reservation["timeout_seconds"]
    if case == "timeout":
        cloud_usage_record.record_result(ledger, reservation, {
            "model": reservation["model"], "request_fp": reservation["request_fp"],
            "http_class": "timeout", "error_kind": "timeout", "usage": None})
    elif case == "legacy":
        with ledger.db:
            ledger.db.execute("UPDATE artifacts SET meta=json_remove(meta,'$.timeout_seconds') "
                              "WHERE kind='cloud_usage_reserve'")
        timeout = cloud_client.ATTEMPT_TIMEOUT_CEILING
    clock.wall += timeout + cloud_request_guard.RESULT_STALE_MARGIN_S - 1
    _refused(ledger, clock, cfg, tmp_path)
    clock.wall += 1
    before = _usage(ledger)
    plan = reset.preview(ledger.db, cfg=cfg, now=clock.wall)
    assert plan["refusal"] is None and plan["unsettled_reservations"] == 1
    assert _attempt(ledger, clock, cfg, tmp_path, plan["preview_hash"])[0] is None
    assert not receipts(ledger) and _usage(ledger) == before
    assert Decimal(before["day"]["max_reserved_cost_usd"]) == Decimal(reservation["max_cost_usd"])
