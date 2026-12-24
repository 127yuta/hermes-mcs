"""A model's flat vitals keep only the patient's current reading, on wholly synthetic bodies."""
import extract_llm_engine
import extract_llm_runner
import clinical_display
import extract_quality
import extract_validation
import pytest

import clinical_values
import extract_llm

FAMILY = "本人の脈拍は72です。同居の娘さんの血圧は180/110でした。"
SUPERSEDED = "午前の血圧120/80。現在の収縮期血圧は90、拡張期血圧は測定できませんでした。"


def _validated(body, vitals):
    return extract_validation.validate({"summary": "合成の要約", "vitals": vitals}, body).get("vitals", {})


def test_a_family_members_blood_pressure_is_not_the_patients():
    drops = {}
    assert clinical_values.grounded_vitals(FAMILY, {"hr": 72, "sbp": 180, "dbp": 110}, drops) == {"hr": 72}
    assert any("本人以外" in note for note in drops["vitals"])
    assert _validated(FAMILY, {"hr": 72, "sbp": 180, "dbp": 110}) == {"hr": 72.0}


def test_dated_family_measurement_keeps_the_original_rule_input_only_for_published_replay():
    import copy
    import json

    import extract_llm_prompts as prompts
    import rules_message

    body = "妻の2026-09-19測定でSpO2 88%。"
    hints = rules_message.extract_message(body, "")
    original = copy.deepcopy(hints)
    block = prompts._hint_block(hints, body=body)
    current = json.loads(block)
    assert "vitals" not in current and current["vital_mentions"][0]["scope"] == "family"
    assert block in extract_llm_engine.first_request_prompt(
        body, context=None, hints=hints, medication_hints=None, references=None, feedback=None, posted_at=None)
    assert block in prompts._batch_prompt([(body, None, hints)])
    assert block in prompts._repair_prompt(None, [], {}, hints, body=body)
    assert prompts._hint_coverage({}, hints, body)["remaining_hint_candidates"] == 0
    assert "vitals" not in extract_quality.thin_cue_gaps({}, body)
    raw = {"vitals": {"spo2": 88}, "summary": "SpO2 88%"}
    result = extract_validation.validate(raw, body) or {}
    assert "vitals" not in result and "summary" not in result
    assert not clinical_values.vital_threshold_flags(raw["vitals"], body, {"spo2_lte": 90})
    # The stored v1 artifact and both paid prompts have to reproduce exactly.
    assert hints == original and hints["vitals"] == raw["vitals"]
    legacy = prompts._hint_block(hints)
    assert legacy in prompts._repair_prompt(None, [], {}, hints, body=body, published_v12=True)
    assert prompts._hint_coverage({}, hints, body, published_v12=True)["remaining_hint_candidates"] == 1
    assert "vitals" in extract_quality.thin_cue_gaps({}, body, published_v12=True)
    saved = extract_validation.validate(raw, body, published_v12=True)
    assert saved["vitals"] == raw["vitals"] and saved["summary"] == raw["summary"]
    extract_validation.apply_vital_policy(saved, body, {"mode": "high", "thresholds": {"spo2_lte": 90}},
                                          published_v12=True)
    assert saved["urgency"] == "high"


@pytest.mark.parametrize("day", ["２０２６／９／１９", "２０２６－０９－１９", "2026年9月19日"])
def test_current_dated_hints_use_the_same_width_as_validation_without_rewriting_quotes(day):
    import copy
    import json

    import extract_llm_prompts as prompts
    import rules_message

    for reading in ("SpO2 89%", "ＳｐＯ２ ８９％"):
        body = f"本人の{reading}。妻の{day}測定でSpO2 88%。"
        hints = rules_message.extract_message(body, "")
        saved = copy.deepcopy(hints)
        current = json.loads(prompts._hint_block(hints, body=body))
        assert current["vitals"] == {"spo2": 89}
        patient, family = current["vital_mentions"]
        assert patient == {"scope": "patient", "evidence": reading, "values": {"spo2": 89}}
        assert family == {"scope": "family", "evidence": "SpO2 88%", "values": {"spo2": 88}}
        assert _validated(body, {"spo2": 89}) == {"spo2": 89}
        assert not _validated(body, {"spo2": 88})
        missing, = extract_quality.completeness_issues({}, hints, body)
        assert "spo2=89" in missing
        assert hints == saved and hints["vitals"] == {"spo2": 88}
        assert json.loads(prompts._hint_block(hints))["vitals"] == hints["vitals"]


def test_dated_patient_measurement_can_follow_the_same_value_in_a_family_report():
    import rules_message

    body = "母のSpO2 88%。本人の2026-09-19測定でSpO2 88%。"
    hints = rules_message.extract_message(body, "")
    vitals = {"spo2": 88}
    assert _validated(body, vitals) == vitals
    assert rules_message.scoped_vital_hints(hints, body)["vitals"] == vitals
    assert extract_quality.completeness_issues({}, hints, body)
    assert not extract_quality.completeness_issues({"vitals": vitals}, hints, body)
    assert clinical_values.vital_threshold_flags(vitals, body, {"spo2_lte": 90})
    assert not clinical_values.vital_threshold_flags(vitals, body, {"spo2_lte": 90}, published_v12=True)


@pytest.mark.parametrize(("body", "flagged"), [
    ("昨日のSpO2 88%は未確認。本日のSpO2 88%。", True),
    ("昨日のSpO2 88%。本日のSpO2 88%は未確認。", False),
    ("合成例甲さんの2026-09-19測定でSpO2 88%は未確認です。", False),
    ("合成例甲さんの2026-09-19測定でSpO2 88%。先ほどのSpO2は誤りです。", False),
    ("合成例甲さんの2026-09-19測定でSpO2 88%。妻のSpO2 88%は未確認です。", True),
    ("合成例乙さんの2026-09-19測定でSpO2 88%。合成例甲さんの2026-09-19測定でSpO2 88%。", True),
    ("合成例甲さんの2026-09-19測定でSpO2 88%。合成例乙さんの2026-09-19測定でSpO2 88%。", True),
    ("合成例乙さんの2026-09-19測定でSpO2 88%。", False),
])
def test_only_the_current_supported_reading_can_raise_urgency(body, flagged):
    values = {"spo2": 88}
    result = clinical_display.scoped_vitals(values, (body, "合成例甲", "patient"))
    output = {"vitals": values, "urgency": "routine"}
    policy = {"mode": "high", "thresholds": {"spo2_lte": 90}}
    extract_validation.apply_vital_policy(output, body, policy, patient_name="合成例甲")
    assert bool(result) == bool(output.get("vital_flags")) == flagged
    assert output["urgency"] == ("high" if flagged else "routine")


def test_published_threshold_does_not_use_new_registration_or_retraction_rules():
    old = {"vitals": {"spo2": 88}, "urgency": "routine"}
    policy = {"mode": "high", "thresholds": {"spo2_lte": 90}}
    extract_validation.apply_vital_policy(old, "本人のSpO2 88%。先ほどのSpO2は誤りです。", policy, published_v12=True)
    assert old["urgency"] == "high"
    assert old["urgency_evidence"] == ["本人のSpO2 88%。先ほどのSpO2は誤りです。"]


def test_threshold_quote_does_not_include_the_next_dated_owner():
    body = "本人のＳｐＯ２ ８８％ 妻の２０２６／９／１９測定でＳｐＯ２ ９８％で安定。"
    out = {"vitals": {"spo2": 88}, "urgency": "routine"}
    extract_validation.apply_vital_policy(out, body, {"mode": "high", "thresholds": {"spo2_lte": 90}})
    assert out["urgency"] == "high"
    assert out["urgency_evidence"] == [out["vital_flags"][0]["evidence"]] == ["本人のＳｐＯ２ ８８％"]


@pytest.mark.parametrize("vitals,expected", [
    ({"sbp": 120, "dbp": 80}, {}),
    ({"sbp": 90, "dbp": 80}, {"sbp": 90}),
    ({"sbp": 90}, {"sbp": 90}),
])
def test_an_earlier_reading_does_not_pass_as_the_current_one(vitals, expected):
    assert clinical_values.grounded_vitals(SUPERSEDED, dict(vitals)) == expected


def test_a_missing_current_value_is_never_filled_in():
    assert "dbp" not in _validated(SUPERSEDED, {"sbp": 90})


def test_current_vitals_cannot_leak_a_rejected_old_value_through_prose():
    drops = {}
    out = extract_validation.validate({"vitals": {"sbp": 90, "dbp": 80},
        "summary": "血圧測定結果の記録。収縮期90、拡張期80。",
        "points": ["収縮期血圧90", "拡張期血圧80"]}, SUPERSEDED, drops)
    assert out["vitals"] == {"sbp": 90}
    assert "summary" not in out and out["points"] == ["収縮期血圧90"]
    assert out["_items_dropped"] == 2
    assert any("要約・要点" in issue for issue in extract_quality.repair_issues(drops, out))


@pytest.mark.parametrize("body,text", [
    (SUPERSEDED, "午前の血圧120/80。現在は収縮期90。"),
    (SUPERSEDED, "収縮期血圧90"),
    (FAMILY, "本人の脈拍72。同居娘さんの血圧180/110"),
    (FAMILY, "娘さんの血圧180/110と高値"),
    (FAMILY, "本人の脈拍72"),
    ("血圧160を超えたら連絡してください。", "血圧160を超えたら連絡"),
    ("現在の血圧140/90です。", "血圧140/90"),
    ("以前の血圧120/80。現在は140/90です。", "以前の血圧120/80"),
    ("現在の体温36.5℃です。", "体温36度5分"),
    (FAMILY, "血圧安定、合成薬180mgを確認"),
    (SUPERSEDED, "血圧は未測定、体重80kg"),
])
def test_qualified_or_uncontradicted_vital_prose_survives(body, text):
    assert clinical_values.prose_preserves_current_readings(text, body)
    out = extract_validation.validate({"summary": text, "points": [text]}, body)
    assert out["summary"] == text and out["points"] == [text]
    assert "_items_dropped" not in out


@pytest.mark.parametrize("body,text", [
    (FAMILY, "血圧180/110"),
    ("家族の体温38.5℃、本人の体温36.5℃。", "体温38.5℃"),
    ("もしSpO2が90を下回れば連絡してください。", "SpO2は90です"),
    ("過去の脈拍は110でした。現在の脈拍は70です。", "脈拍110"),
])
def test_unqualified_prose_cannot_recast_another_person_or_noncurrent_value(body, text):
    assert not clinical_values.prose_preserves_current_readings(text, body)
    out = extract_validation.validate({"summary": text, "points": [text], "urgency": "routine"}, body)
    assert "summary" not in out and out["points"] == []


@pytest.mark.parametrize("repair_correctly", [False, True])
def test_vital_prose_uses_at_most_one_repair_and_never_saves_the_rejected_value(monkeypatch, repair_correctly):
    calls = []
    invalid = {"symptoms": [], "summary": "拡張期血圧80", "points": ["拡張期血圧80"], "vitals": {"sbp": 90}}
    valid = {"symptoms": [], "summary": "収縮期血圧90、拡張期は未測定", "points": ["収縮期血圧90"], "vitals": {"sbp": 90}}

    def model(prompt, **kwargs):
        calls.append(prompt)
        return valid if repair_correctly and len(calls) == 2 else invalid

    monkeypatch.setattr(extract_llm, "_llm_call", model)
    monkeypatch.setattr(extract_llm_engine, '_llm_call', extract_llm._llm_call)
    monkeypatch.setattr(extract_llm_runner, '_llm_call', extract_llm._llm_call)
    meta = {}
    out = extract_llm.llm_extract(SUPERSEDED, meta_out=meta)
    assert len(calls) == 2 and meta["repairs"] == 1
    assert "80" not in out.get("summary", "") and all("80" not in p for p in out.get("points", []))
    assert out["vitals"] == {"sbp": 90}
    if repair_correctly:
        assert out["summary"] == valid["summary"]


@pytest.mark.parametrize("body,vitals", [
    ("本人の血圧180/110でした。", {"sbp": 180, "dbp": 110}),
    ("母の血圧は180/110、本人の血圧も180/110でした。", {"sbp": 180, "dbp": 110}),
    ("血圧120/80、脈拍72。", {"sbp": 120, "dbp": 80, "hr": 72}),
    ("本人の朝BP180/100、夕BP120/80", {"sbp": 120, "dbp": 80}),
    ("昨日の体温は37.8でした。", {"bt": 37.8}),
    ("本人の収縮期血圧は90でした。", {"sbp": 90}),
])
def test_the_patients_own_or_unscoped_readings_are_kept(body, vitals):
    assert clinical_values.grounded_vitals(body, dict(vitals)) == vitals


@pytest.mark.parametrize("body,vitals", [
    ("夫の体温は38.5でした。本人は落ち着いています。", {"bt": 38.5}),
    ("他の利用者の血圧が180/110でした。", {"sbp": 180, "dbp": 110}),
    ("もし体温が38.5を超えたら連絡してください。", {"bt": 38.5}),
])
def test_another_persons_or_conditional_reading_is_dropped(body, vitals):
    assert clinical_values.grounded_vitals(body, dict(vitals)) == {}


def test_cached_readers_agree_with_the_writer_on_family_and_superseded_readings():
    assert clinical_values.patient_vitals({"hr": 72, "sbp": 180, "dbp": 110}, FAMILY) == {"hr": 72}
    assert clinical_values.patient_current_vitals({"sbp": 120, "dbp": 80}, SUPERSEDED) == {}


@pytest.mark.parametrize("body", [
    "午前の血圧120/80。現在の血圧90/60で脈拍120です。",          # same number, another vital
    "午前の血圧120/80。現在の血圧は測定できませんでした。",        # current reading not taken
    "現在の脈拍64、午前の血圧120/80。現在の血圧は90/60です。",    # current mark of another clause
])
def test_an_earlier_reading_cannot_borrow_another_current_mark(body):
    assert clinical_values.grounded_vitals(body, {"sbp": 120, "dbp": 80}) == {}
    assert clinical_values.patient_current_vitals({"sbp": 120, "dbp": 80}, body) == {}


def test_another_named_persons_current_reading_does_not_supersede_the_patients():
    body = "本人の午前の血圧120/80。現在の田中さんの血圧90/60です。"
    assert clinical_values.patient_current_vitals({"sbp": 120, "dbp": 80}, body, patient_name="佐藤") == {
        "sbp": 120, "dbp": 80}


def test_a_named_patients_current_reading_supersedes_the_earlier_one():
    body = "午前の血圧120/80。現在の佐藤さんの血圧90/60です。"
    assert clinical_values.patient_current_vitals({"sbp": 120, "dbp": 80}, body, patient_name="佐藤") == {}


def test_an_unknown_named_persons_equal_current_value_cannot_revive_the_patients_old_reading():
    body = "本人の午前の血圧120/80。現在の本人の血圧90/60。現在の田中さんの血圧120/80。"
    old = {"sbp": 120, "dbp": 80}
    assert clinical_values.grounded_vitals(body, old) == {}
    assert clinical_values.patient_current_vitals(old, body, patient_name="佐藤") == {}


def test_an_unknown_named_patients_own_current_value_still_has_writer_compatibility():
    body = "現在の田中さんの血圧120/80です。"
    assert clinical_values.grounded_vitals(body, {"sbp": 120, "dbp": 80}) == {"sbp": 120, "dbp": 80}


def test_a_current_word_after_the_label_still_marks_the_current_reading():
    body = "午前の血圧120/80。血圧は現在90/60です。"
    assert clinical_values.grounded_vitals(body, {"sbp": 120, "dbp": 80}) == {}
    assert clinical_values.patient_current_vitals({"sbp": 120, "dbp": 80}, body) == {}
    assert clinical_values.grounded_vitals(body, {"sbp": 90, "dbp": 60}) == {"sbp": 90, "dbp": 60}


def test_a_family_members_current_equal_value_does_not_make_the_patients_old_one_current():
    body = "本人の午前の血圧120/80。現在の本人の血圧90/60。同居の娘さんの現在の血圧120/80。"
    assert clinical_values.grounded_vitals(body, {"sbp": 120, "dbp": 80}) == {}
    assert clinical_values.patient_current_vitals({"sbp": 120, "dbp": 80}, body) == {}


def test_every_reader_of_stored_vitals_leaves_out_the_superseded_reading():
    stored = {"sbp": 120, "dbp": 80}
    assert clinical_values.patient_vitals(dict(stored), SUPERSEDED) == {}
    assert clinical_values.patient_current_vitals(dict(stored), SUPERSEDED) == {}
    assert clinical_display.scoped_vitals(dict(stored), (SUPERSEDED, None, "patient")) == {}


@pytest.mark.parametrize("body", ["本人の血圧120/80。", "本人の血圧120 / 80。"])
def test_validation_rejects_an_inverted_pair_whatever_the_spacing(body):
    assert "sbp" not in _validated(body, {"sbp": 80, "dbp": 120})
    assert "dbp" not in _validated(body, {"sbp": 80, "dbp": 120})
    assert _validated(body, {"sbp": 120, "dbp": 80}) == {"sbp": 120.0, "dbp": 80.0}
