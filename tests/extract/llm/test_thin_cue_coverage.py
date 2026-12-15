"""Cue-kind thinness behind extract.thin_cue_coverage (fully synthetic bodies)."""
import json

import pytest

import extract_quality
import mcs_config
import mcs_util
import semantic_candidate

# Short synthetic bodies the length rule (300 chars, <2 facts) never calls thin.
VITALS_AND_MED = "本日の訪問で血圧150/90、BT37.8℃でした。アムロジピン5mgは継続中です。"
LABS = "本日Cr1.8、カリウム値:5.6でした。"
SCHEDULE = "次回訪問12/20予定です。"
REQUEST = "残薬の確認をお願いします。"


@pytest.fixture
def cue_mode(monkeypatch):
    monkeypatch.setattr(extract_quality, "_thin_cue_coverage_enabled", lambda: True)


@pytest.mark.parametrize("body, output, kinds", [
    (VITALS_AND_MED, {"symptoms": [], "urgency": "routine"}, ["vitals", "meds"]),
    (LABS, {"symptoms": []}, ["labs"]),
    (SCHEDULE, {"symptoms": []}, ["schedule"]),
    (REQUEST, {"symptoms": []}, ["requests"]),
])
def test_cue_mode_catches_sparse_output_the_length_rule_misses(cue_mode, monkeypatch, body, output, kinds):
    assert extract_quality.thin_cue_gaps(output, body) == kinds
    assert extract_quality.is_thin(output, body)
    monkeypatch.setattr(extract_quality, "_thin_cue_coverage_enabled", lambda: False)
    assert not extract_quality.is_thin(output, body)


@pytest.mark.parametrize("body, output", [
    # every cue kind has an item of its own
    (VITALS_AND_MED, {"symptoms": [], "vitals": {"sbp": 150, "dbp": 90, "bt": 37.8},
                      "meds": [{"name": "アムロジピン", "dose": "5mg"}]}),
    (LABS, {"symptoms": [], "labs": [{"name": "Cr", "value": 1.8}]}),
    (SCHEDULE, {"symptoms": [], "event_records": [
        {"kind": "visit", "subject": "patient", "status": "planned", "negated": False,
         "evidence": "次回訪問12/20予定"}]}),
    (REQUEST, {"symptoms": [], "requests": [{"to": None, "from": None, "kind": "request",
                                             "action": "残薬の確認"}]}),
    # another person's reading, a count after a lab-like spelling, a dose unit, no cue at all
    ("奥様の血圧は160/100でした。", {"symptoms": []}),
    ("PT2回/週で継続しています。", {"symptoms": []}),
    ("Hb 9.8g/dL（前回10.6g/dL）", {"symptoms": [], "labs": [{"name": "Hb", "value": 9.8}]}),
    ("ご連絡ありがとうございました。様子をみます。", {"symptoms": []}),
])
def test_cue_mode_keeps_covered_or_cueless_output(cue_mode, body, output):
    assert extract_quality.thin_cue_gaps(output, body) == []
    assert not extract_quality.is_thin(output, body)


def test_cue_mode_only_adds_to_the_length_rule(cue_mode):
    body = "あ" * 400
    assert extract_quality.is_thin({"urgency": "routine"}, body)
    assert not extract_quality.is_thin({"events": ["visit", "exam"]}, body)
    assert not extract_quality.is_thin(None, VITALS_AND_MED)


def test_flag_reads_only_a_true_extract_setting(monkeypatch):
    for cfg, expected in (({}, False), ({"extract": {"thin_cue_coverage": False}}, False),
                          ({"extract": {"thin_cue_coverage": "true"}}, False),
                          ({"extract": {"thin_cue_coverage": True}}, True)):
        monkeypatch.setattr(extract_quality, "load_config", lambda cfg=cfg: cfg)
        assert extract_quality._thin_cue_coverage_enabled() is expected

    def unreadable():
        raise mcs_util.ProviderSettingsUnreadable("provider_settings_unreadable")
    monkeypatch.setattr(extract_quality, "load_config", unreadable)
    assert extract_quality._thin_cue_coverage_enabled() is False
    assert not extract_quality.is_thin({"symptoms": []}, VITALS_AND_MED)


def test_config_rejects_a_non_bool_setting():
    errors, _ = mcs_config.validate_config({"extract": {"thin_cue_coverage": "yes"}})
    assert any(error.startswith("extract.thin_cue_coverage:") for error in errors)
    errors, _ = mcs_config.validate_config({"extract": {"thin_cue_coverage": True}})
    assert not any(error.startswith("extract.thin_cue_coverage:") for error in errors)


def test_off_setting_keeps_the_candidate_fingerprint(monkeypatch):
    monkeypatch.setattr(semantic_candidate, "loaded_source_contract", lambda: {})
    base = {"extract": {"patient_state_context": False}}
    unset = semantic_candidate.candidate_fingerprint(base)
    off = semantic_candidate.candidate_fingerprint(
        json.loads(json.dumps({"extract": {"patient_state_context": False, "thin_cue_coverage": False}})))
    on = semantic_candidate.candidate_fingerprint(
        {"extract": {"patient_state_context": False, "thin_cue_coverage": True}})
    assert unset == off != on
