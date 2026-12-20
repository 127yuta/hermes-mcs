"""A local judge permits paid semantic recovery but no fresh cloud attempt."""
from copy import deepcopy
import time

import pytest

import cloud_policy
import semantic_transport as transport
from semantic_cloud_testkit import cloud as cloud, direct, rows


@pytest.mark.parametrize("local", ["initial", "live", "both"])
def test_owned_summary_only_recovers_exact_answer(cloud, monkeypatch, local):
    led, live, job, calls = cloud
    monkeypatch.setattr(cloud_policy, "send_route", lambda route: route == "semantic_backlog")
    deadline = time.monotonic() + 120
    with transport.inference_targets("synthetic-generation"):
        with transport.backlog_inference(led, live, job, deadline, lambda: True, direct) as chat:
            transport.set_inference_target(1, "summary")
            answer = chat("synthetic first")
            receipt = transport.inference_receipt()
        initial = deepcopy(live)
        if local in ("initial", "both"):
            initial["semantic"]["judge"] = "local"
        with transport.backlog_inference(led, initial, job, deadline, lambda: True, direct,
                                         local_fallback=lambda *a, **kw: pytest.fail("paid fallback")) as chat:
            if local in ("live", "both"):
                live["semantic"]["judge"] = "local"
            transport.set_inference_target(1, "summary")
            assert chat("synthetic first") == answer
            assert transport.inference_receipt() == receipt
            with pytest.raises(transport.runtime.LLMNotSent, match="cloud_unit_unresolved"):
                chat("synthetic second")
    assert len(calls) == len(rows(led, "cloud_usage_reserve")) == len(rows(led, "cloud_usage_result")) == 1
