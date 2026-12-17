"""Moving the Jev code default re-keys only an installation that runs on it (fully synthetic)."""
import patient_context_refresh_state
import semantic_audit as audit
import semantic_candidate as candidate
import semantic_jev as jev
import semantic_runtime
import semantic_store
from semantic_policy import policy_fingerprint, semantic_config
from test_patient_summary_audit import sample

PINNED = {"semantic": {"model": "jev-1.14.0"}}
CURRENT = jev.default_model()
MOVED = "jev-1.17.0"
MEMBERS = [{"message_id": 1}]


def _question_keys(assessment):
    keys = {}
    _, facts, sources = sample()
    for page in audit.patient_source_quality_pages(sources[0], facts, source_input_key="d" * 64,
                                                   assessment=assessment):
        keys.update(page["question_keys"])
    # Format 1 is how a repair accepted before the format was recorded was judged.
    _, facts, sources = sample()
    source = dict(sources[0], sender_id=7, parent_id=3, posted_at_ts=1.0)
    for fact in facts:
        fact.update(found_at=1.0, discovery="new_report")
    for page in audit.patient_source_quality_pages(source, facts, source_input_key="d" * 64,
                                                   assessment=assessment, question_format=1):
        keys.update({f"v1:{fid}": key for fid, key in page["question_keys"].items()})
    return keys


def _identities(cfg, monkeypatch):
    monkeypatch.setattr(candidate, "_LOADED_SOURCES", None)  # a fresh worker's witness
    scfg, errors = semantic_config(cfg)
    assert errors == []
    assessment = patient_context_refresh_state._quality_assessment(scfg)
    return {"model": scfg["model"], "policy": policy_fingerprint(scfg),
            "candidate": candidate.candidate_fingerprint(cfg),
            "generation": semantic_runtime.execution_generation(scfg),
            "bundle": semantic_store.bundle_fingerprint(MEMBERS),
            "quality_code": assessment["code"], "quality_policy": assessment["policy"],
            "question_keys": _question_keys(assessment)}


def test_a_pinned_installation_keeps_every_identity_when_the_default_moves(monkeypatch):
    # The release before this one: jev-1.14.0 was the default, so a pin to it named the default.
    monkeypatch.setattr(jev, "default_model", lambda: "jev-1.14.0")
    on_old_default = _identities({}, monkeypatch)
    before = _identities(PINNED, monkeypatch)
    for moved in (CURRENT, MOVED):
        monkeypatch.setattr(jev, "default_model", lambda moved=moved: moved)
        assert _identities(PINNED, monkeypatch) == before, moved
    # Pinning the old default after the move gives back exactly what the default produced,
    # so `jev-model --to jev-1.14.0` keeps every stored result, approval and quality PASS.
    assert before == on_old_default and before["model"] == "jev-1.14.0"


def test_an_installation_on_the_default_is_re_keyed_through_the_model_in_use(monkeypatch):
    default = jev.default_model()
    before = _identities({}, monkeypatch)
    monkeypatch.setattr(jev, "default_model", lambda: MOVED)
    after = _identities({}, monkeypatch)
    assert (before["model"], after["model"]) == (default, MOVED)
    for key in ("policy", "candidate", "generation", "quality_policy", "question_keys"):
        assert after[key] != before[key], key
    # The model is neither source input nor checking code: it re-keys through the policy alone.
    assert after["bundle"] == before["bundle"] and after["quality_code"] == before["quality_code"]
