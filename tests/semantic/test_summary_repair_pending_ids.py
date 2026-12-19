"""A pending summary repair names its facts by a positive integer artifact id (fully synthetic)."""
import pytest

import semantic_summary_stages


class _NoQuery:
    def execute(self, *_args, **_kwargs):
        pytest.fail("a malformed facts reference reached the ledger")


@pytest.mark.parametrize("facts_id", ["7", True, 7.0, 0, -1, None, [7], {"id": 7}])
def test_a_malformed_facts_reference_is_refused_before_any_read(facts_id):
    bundle = {"source_fingerprint": "fp", "members": [{"message_id": 2, "revision": "r1"}]}
    evidence = {"project_id": 1, "message_id": 2, "fact_kind": semantic_summary_stages.KIND_FACTS_V2,
                "facts_id": facts_id}
    assert semantic_summary_stages._summary_repair_pending(
        _NoQuery(), bundle, {"audit_status": "PENDING"}, evidence, "fp", "policy", "r1",
        completed_id=3) is False
