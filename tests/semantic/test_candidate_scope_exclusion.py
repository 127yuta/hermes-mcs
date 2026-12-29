"""The candidate fingerprint hashes interpretation but not selection-only extract keys (O-11 approved).

``upgrade_scope`` and the patient-context switches select which work runs, never
how a fact is read, so writing them no longer moves the fingerprint or drops an
approved canonical promotion. Meaning-preserving code edits do not move it either:
the fingerprint reacts to the meaning-contract version instead of module code
bytes (owner-approved #899). Synthetic configuration only."""
import pytest

import extract_llm
import mcs_config
import semantic_candidate as candidate
from candidate_testkit import approved_config
from semantic_policy import semantic_config

SELECTION_ONLY = [
    {"upgrade_scope": "none"}, {"upgrade_scope": {"project_ids": [3]}}, {"upgrade_scope": "all"},
    {"upgrade_scope": "invalid"}, {"patient_context": {"enabled": False}},
    {"patient_context": {"enabled": True, "publication": False}},
    {"patient_context_nightly": {"enabled": False}},
    {"upgrade_scope": "none", "patient_context": {"enabled": False}},
]
INTERPRETATION = [{"patient_state_context": True}, {"prefilter": False}]
MISMATCH = "config: semantic_fact_source_evidence_mismatch"


def test_only_the_three_selection_keys_are_named():
    assert candidate.SELECTION_ONLY_EXTRACT == ("upgrade_scope", "patient_context", "patient_context_nightly")


@pytest.mark.parametrize("extract", SELECTION_ONLY, ids=repr)
def test_the_active_fingerprint_ignores_selection_only_settings(extract):
    base = candidate.candidate_fingerprint({})
    assert candidate.candidate_fingerprint({"extract": extract}) == base
    with_state = {"extract": {"patient_state_context": True}}
    assert candidate.candidate_fingerprint({"extract": {**with_state["extract"], **extract}}) == (
        candidate.candidate_fingerprint(with_state))


@pytest.mark.parametrize("extract", INTERPRETATION, ids=repr)
def test_interpretation_settings_still_move_the_fingerprint(extract):
    assert candidate.candidate_fingerprint({"extract": extract}) != candidate.candidate_fingerprint({})


def test_the_meaning_contract_version_moves_the_fingerprint(monkeypatch):
    before = candidate.candidate_fingerprint({})
    monkeypatch.setattr(candidate, "MEANING_CONTRACT_VERSION", candidate.MEANING_CONTRACT_VERSION + 1)
    assert candidate.candidate_fingerprint({}) != before


@pytest.mark.parametrize("fingerprint", [candidate.evaluation_fingerprint, candidate.runtime_meaning_fingerprint])
def test_only_the_judge_selection_rule_matters_for_omitted_judges(fingerprint):
    explicit = {"mode": "assist", "project_ids": [1]}
    automatic = fingerprint({})
    local = fingerprint({"semantic": {"judge": "local"}})
    jev = fingerprint({"semantic": {"judge": "jev"}})
    assert len({automatic, local, jev}) == 3
    assert fingerprint({"semantic": explicit}) == jev
    assert fingerprint({"semantic": {**explicit, "judge": "local"}}) == local
    assert fingerprint({"semantic": {"mode": "off", "daily_request_budget": 8}}) == jev


@pytest.mark.parametrize("old_version", [4, 5])
def test_a_promotion_made_before_judge_separation_stays_closed(old_version, monkeypatch):
    with monkeypatch.context() as old:
        old.setattr(candidate, "MEANING_CONTRACT_VERSION", old_version)
        cfg = approved_config({"semantic": {"mode": "assist", "project_ids": [1], "fact_source": "canonical"}})
        assert not semantic_config(cfg)[1]
    policy, errors = semantic_config(cfg)
    assert errors == [MISMATCH] and policy["mode"] == "off" and policy["fact_source"] == "legacy"


@pytest.mark.parametrize("initial, same, changed", [
    ({"mode": "assist", "project_ids": [1]}, {"judge": "jev"}, {"judge": "local"}),
    ({"judge": "local"}, {"mode": "assist", "judge": "local", "project_ids": [1]}, {}),
    ({}, {"daily_request_budget": 2}, {"judge": "jev"}),
])
def test_only_matching_judge_rules_keep_the_same_promotion(initial, same, changed):
    cfg = approved_config({"semantic": {"fact_source": "canonical", **initial}})
    evidence = {key: value for key, value in cfg["semantic"].items() if key.startswith("fact_source")}
    scfg, errors = semantic_config({"semantic": {**evidence, **same}})
    assert not errors and scfg["fact_source"] == "canonical"
    scfg, errors = semantic_config({"semantic": {**evidence, **changed}})
    assert errors == [MISMATCH] and scfg["mode"] == "off" and scfg["fact_source"] == "legacy"


def test_v151_approval_survives_update_and_reporting_changes(tmp_path, monkeypatch):
    """Recreate the previous utility-module witness, then validate its receipt with a fresh worker."""
    import mcs_util
    monkeypatch.setattr(mcs_util, "HOME", str(tmp_path))
    previous = candidate.loaded_source_contract()
    # v1.5.1 _constants_witness()['mcs_util'], including the shared diagnostic vocabulary.
    previous["mcs_util"] = "39d92eccbddc0ec6363ec2dc6f12177b47186760e53629a3002ddfda269388ca"
    monkeypatch.setattr(candidate, "_LOADED_SOURCES", previous)
    cfg = approved_config({"semantic": {"fact_source": "canonical"}})
    monkeypatch.setattr(candidate, "_LOADED_SOURCES", None)
    policy, errors = semantic_config(cfg)
    assert policy["fact_source"] == "canonical" and not errors
    changed = {**cfg, "extract": {"patient_state_context": True}}
    policy, errors = semantic_config(changed)
    assert policy["mode"] == "off" and errors == [MISMATCH]


def test_meaning_preserving_code_edits_do_not_move_the_fingerprint(monkeypatch):
    """Rehashing the pipeline after a behaviour-preserving edit keeps the identity:
    only the contract version, prompts, schemas, models and interpretation
    settings feed it. The swap must stay behaviourally irrelevant by construction."""
    import types
    import extract_llm_call_context as context
    before = candidate.candidate_fingerprint({})
    code = compile('def _choose_slot():\n    return 987\n', '<synthetic-helper>', 'exec')
    function_code = next(value for value in code.co_consts if isinstance(value, types.CodeType))
    replacement = types.FunctionType(function_code, context._choose_slot.__globals__, '_choose_slot')
    monkeypatch.setattr(context, '_choose_slot', replacement)
    monkeypatch.setattr(candidate, '_LOADED_SOURCES', None)
    assert candidate.candidate_fingerprint({}) == before


def test_the_format_probe_memory_does_not_move_the_fingerprint(monkeypatch):
    """A local endpoint's learned format fallback is runtime evidence, not an interpretation input."""
    import patient_context_quality_controller as controller
    before = candidate.candidate_fingerprint({})
    monkeypatch.setitem(controller._FORMAT_MODES, ('synthetic-endpoint', 'synthetic-model'), ('plain', 0.0))
    monkeypatch.setattr(candidate, '_LOADED_SOURCES', None)
    assert candidate.candidate_fingerprint({}) == before


def test_function_constants_in_the_meaning_witness_ignore_code_bytes():
    """A callable kept as a declarative constant is versioned by the meaning contract,
    not by byte-identical implementation details; exact identity callers still pin bytes."""
    import types
    import extract_llm_call_context as context

    def function(source):
        code = compile(source, '<synthetic-helper>', 'exec')
        function_code = next(value for value in code.co_consts if isinstance(value, types.CodeType))
        return types.FunctionType(function_code, context._choose_slot.__globals__, 'helper')

    one = function('def helper():\n    return 1\n')
    two = function('def helper():\n    return 2\n')
    assert candidate._constant(one, meaning=True) == candidate._constant(two, meaning=True)
    assert candidate.constant_identity(one) != candidate.constant_identity(two)


@pytest.mark.parametrize("extract", SELECTION_ONLY, ids=repr)
def test_writing_a_selection_key_keeps_the_canonical_approval(extract):
    cfg = approved_config({"semantic": {"fact_source": "canonical"}})
    policy, errors = semantic_config(cfg)
    assert policy["fact_source"] == "canonical" and not errors
    changed = {**cfg, "extract": extract}
    policy, errors = semantic_config(changed)
    assert policy["fact_source"] == "canonical" and not errors, extract


@pytest.mark.parametrize("extract", INTERPRETATION, ids=repr)
def test_writing_an_interpretation_key_still_drops_the_canonical_approval(extract, monkeypatch):
    cfg = approved_config({"semantic": {"fact_source": "canonical"}})
    changed = {**cfg, "extract": extract}
    policy, errors = semantic_config(changed)
    assert errors == [MISMATCH] and policy["fact_source"] == "legacy" and policy["mode"] == "off"
    monkeypatch.setattr(extract_llm.semantic_policy, "runtime_key_present", lambda cfg, root: False)
    assert extract_llm.legacy_admissions(None, changed) == set()
    assert f"semantic: 意味解析の設定を確認してください（詳細: {MISMATCH}）" in mcs_config.validate_config(
        {"mcs_login_id": "synthetic", "notify_target": "slack:#synthetic", **changed})[0]
