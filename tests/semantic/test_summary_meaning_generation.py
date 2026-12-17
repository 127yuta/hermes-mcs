"""The summary meaning generation stays outside the input fingerprint (synthetic only)."""
import hashlib

import semantic_jev
import semantic_llm
import semantic_policy
import semantic_runtime
import semantic_store
import semantic_summary_chunks
from inference_version import CURRENT_VERSION, VERSION_KEY
from mcs_util import payload_hash
from semantic_extraction import v2_generation
from semantic_testkit import _cfg

# Digests of the generation-1 literals every stored bundle fingerprint was built from.
GENERATION1_DIGESTS = {
    "_SUMMARY_PROMPT": "0b999d79e1eb7a43ebf375fa68eed093a7cc6b52e4adf7e8e4e2f59491f46bb4",
    "_REPAIR_SUFFIX": "6883151541aa3928e0fa95c9e58eddce21b886733108623c992e90d63ee06c75",
}

MEMBERS = [{"message_id": 11, "parent_id": None, "revision": "rev-a", "role": "target",
            "body_original": "合成の投稿本文。", "posted_at": "2026-01-01T09:00:00+09:00",
            "sender": {"name": "合成スタッフ"}, "attachments": []}]


def _legacy_execution_generation(scfg):
    """The execution identity recipe as shipped before the summary meaning generation."""
    identity = {VERSION_KEY: CURRENT_VERSION, "schema": semantic_policy.SCHEMA_VERSION,
                "policy": semantic_policy.policy_fingerprint({**scfg, "candidate_fingerprint": None}),
                "extraction": v2_generation(None)}
    if semantic_jev.REGISTRY_VERSION != semantic_jev.UNRECORDED_REGISTRY_VERSION:
        identity["registry"] = semantic_jev.REGISTRY_VERSION
    return payload_hash(identity)


def test_generation_one_summary_literals_are_frozen():
    for name, digest in GENERATION1_DIGESTS.items():
        assert hashlib.sha256(getattr(semantic_llm, name).encode("utf-8")).hexdigest() == digest


def test_generation_one_keeps_the_recorded_identities(monkeypatch):
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    scfg = semantic_policy.runtime_config(_cfg("shadow"))[0]
    assert semantic_runtime.execution_generation(scfg) == _legacy_execution_generation(scfg)
    assert semantic_summary_chunks.generation_meta() == {}
    assert semantic_summary_chunks.row_current({})


def test_a_later_generation_requeues_without_touching_the_input_fingerprint(monkeypatch):
    scfg = semantic_policy.runtime_config(_cfg("shadow"))[0]
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 1)
    fingerprint = semantic_store.bundle_fingerprint(MEMBERS)
    execution = semantic_runtime.execution_generation(scfg)
    interpretation = semantic_runtime.interpretation_generation(scfg)
    monkeypatch.setattr(semantic_summary_chunks, "SUMMARY_MEANING_GENERATION", 2)
    assert semantic_store.bundle_fingerprint(MEMBERS) == fingerprint
    assert semantic_runtime.execution_generation(scfg) != execution
    assert semantic_runtime.interpretation_generation(scfg) != interpretation
    assert semantic_summary_chunks.generation_meta() == {"summary_meaning_generation": 2}
    assert not semantic_summary_chunks.row_current({})
    assert semantic_summary_chunks.row_current({"summary_meaning_generation": 2})
    # A malformed stored value reads as generation 1, never as current.
    assert semantic_summary_chunks.row_generation({"summary_meaning_generation": True}) == 1
