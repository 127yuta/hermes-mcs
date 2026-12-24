"""Audit repro: the vital threshold family-marker exclusion matches 夫 inside
common words (大丈夫/工夫), silencing the patient's own current reading."""
import json

import extract_llm_engine
import extract_llm_runner
import extract_validation
import pytest

import clinical_values
import extract_llm
from extract_testkit import _ledger, _message

TH = extract_validation._VITAL_THRESHOLDS_DEFAULT


def test_readings_within_thresholds_do_not_lookup_the_name_or_scan_the_body(monkeypatch):
    import clinical_measurements
    import extract_llm_proofs

    def unexpected(*args, **kwargs):
        raise AssertionError("no candidate needs source verification")

    monkeypatch.setattr(clinical_measurements, "unretracted_vitals", unexpected)
    row = {"project_id": 1, "body_text": "合成例甲さんの2026-09-19測定で体温36.5℃、脈拍72、血圧120/80、SpO2 98%、血糖110。"}
    values = {"bt": 36.5, "hr": 72, "sbp": 120, "dbp": 80, "spo2": 98, "bs": 110}
    out = {"vitals": values.copy(), "urgency": "routine"}
    policy = {"mode": "high", "thresholds": TH}
    extract_llm_proofs._apply_bound_vital_policy(None, row, out, policy)
    extract_validation.apply_vital_policy(out, row["body_text"], policy)
    assert out == {"vitals": values, "urgency": "routine"}


@pytest.mark.parametrize("batch_k,mode,suffix", [
    (0, "high", ""), (2, "high", ""), (2, "flag", ""), (2, "off", ""),
    (0, "high", "妻のＳｐＯ２ ８８％は未確認です。"),
    (2, "high", "妻のＳｐＯ２ ８８％は未確認です。"),
])
def test_named_measurement_checks_only_its_own_registration_after_inference(tmp_path, monkeypatch, batch_k, mode, suffix):
    import clinical_urgency

    body = "合成例甲さんの２０２６／９／１９測定でＳｐＯ２ ８８％。" + suffix
    policy = extract_validation.vital_threshold_policy({"vital_urgency": {"mode": mode}})
    prompts = []

    def answer(prompt, **kw):
        prompts.append(prompt)
        doc = {"symptoms": [], "vitals": {"spo2": 88}, "urgency": "routine"}
        return {"items": [dict(doc, i=i) for i in range(batch_k)]} if batch_k else doc

    for module in (extract_llm, extract_llm_engine, extract_llm_runner):
        monkeypatch.setattr(module, "_llm_call", answer)
    led = _ledger(tmp_path)
    try:
        with led.db:
            led.db.executemany("INSERT INTO patients(project_id,patient_name) VALUES (?,?)",
                               [(1, "合成例甲"), (2, "合成例乙")])
        led.save_messages([_message(mid=i, project_id=i, body=body) for i in (1, 2)])
        report = extract_llm.run_pending(led, limit=2, budget_s=300, batch_k=batch_k, vital_policy=policy)
        assert report["done"] == 2 and len(prompts) == (1 if batch_k else 2)
        assert all("合成例乙" not in prompt for prompt in prompts)
        for mid in (1, 2):
            row, = led.artifacts("extract_llm", message_id=mid)
            value = json.loads(row["content"])
            assert value["urgency"] == ("high" if mid == 1 and mode == "high" else "routine")
            details = clinical_urgency.message_urgency_details(led.db, mid)
            if mid == 1 and mode == "high":
                assert details["source"] == "llm" and details["reasons"] == value["urgency_evidence"]
            else:
                assert details["source"] is None and not details["reasons"]
            assert "合成例乙" not in row["content"] + row["meta"]
            if mid == 1 and mode != "off":
                flag, = value["vital_flags"]
                assert flag["key"] == "spo2" and flag["evidence"] in body and "８８％" in flag["evidence"]
                assert "妻" not in flag["evidence"]
            else:
                assert "vital_flags" not in value
    finally:
        led.close()


def test_daijoubu_does_not_mark_reading_as_family():
    # synthetic: patient's own current SpO2 below threshold
    body = "SpO2 88%まで低下しています。大丈夫ではない様子です"
    flags = clinical_values.vital_threshold_flags({"spo2": 88.0}, body, TH)
    assert [f["key"] for f in flags] == ["spo2"], flags


def test_kufuu_does_not_mark_reading_as_family():
    body = "体位を工夫しましたがSpO2 87%のままです"
    flags = clinical_values.vital_threshold_flags({"spo2": 87.0}, body, TH)
    assert [f["key"] for f in flags] == ["spo2"], flags


def test_high_policy_raises_urgency_despite_daijoubu(monkeypatch):
    body = "SpO2 88%です。大丈夫と言っていますが呼吸が苦しそうです"
    monkeypatch.setattr(extract_llm, "_llm_call",
                        lambda *a, **k: {"symptoms": [{"text": "呼吸が苦しそう",
                            "negated": False, "subject": "patient", "evidence": "呼吸が苦しそうです"}],
                                         "vitals": {"spo2": 88},
                                         "urgency": "routine"})
    monkeypatch.setattr(extract_llm_engine, '_llm_call', extract_llm._llm_call)
    monkeypatch.setattr(extract_llm_runner, '_llm_call', extract_llm._llm_call)
    high = extract_validation.vital_threshold_policy({"vital_urgency": {"mode": "high"}})
    out = extract_llm.llm_extract(body, vital_policy=high)
    assert out["urgency"] == "high", out


def test_control_same_bodies_without_fu_flag():
    # identical sentences minus the 夫 substring do flag — isolates the cause
    for body, val in (("SpO2 88%まで低下しています。問題ない様子ではないです", 88.0),
                      ("体位を変えましたがSpO2 87%のままです", 87.0)):
        flags = clinical_values.vital_threshold_flags({"spo2": val}, body, TH)
        assert [f["key"] for f in flags] == ["spo2"], body


def test_successful_measurement_is_not_unmeasurable():
    # 測れ is meant for 測れない, but also matches a successful 測れた
    body = "再検でSpO2 86%と測れたので報告します"
    flags = clinical_values.vital_threshold_flags({"spo2": 86.0}, body, TH)
    assert [f["key"] for f in flags] == ["spo2"], flags


def test_successful_sokuteidekita_is_not_unmeasurable():
    body = "SpO2 86%と測定できたので報告します"
    assert clinical_values.vital_threshold_flags({"spo2": 86}, body, TH)


def test_family_and_unmeasurable_markers_still_exclude_flags():
    for body in ("夫のSpO2 86%です", "妻のSpO2 86%です", "SpO2 86%と測れない",
                 "SpO2 86%と測れません", "SpO2 86%と測れず", "SpO2 86%と測定できない"):
        assert clinical_values.vital_threshold_flags({"spo2": 86}, body, TH) == []


def test_family_kanji_inside_a_word_at_the_context_boundary_is_not_excluded():
    for word in ("大丈夫", "工夫"):
        body = word + "あ" * 34 + "SpO2 88%"
        assert clinical_values.vital_threshold_flags({"spo2": 88}, body, TH)


@pytest.mark.parametrize("body", ["本人の血圧80/60。", "本人の血圧80 / 60。",
                                  "本人の血圧80/60.", "本人の血圧80 / 60．"])
def test_a_spaced_blood_pressure_pair_reaches_its_configured_threshold_flag(body):
    flags = clinical_values.vital_threshold_flags({"sbp": 80, "dbp": 60}, body, {"sbp_lte": 90})
    assert [f["key"] for f in flags] == ["sbp"], flags
    assert flags[0]["rule"] == "sbp_lte_90"
    assert "血圧80" in flags[0]["evidence"]


@pytest.mark.parametrize("body", ["本人の血圧140/90。", "本人の血圧140 / 90。"])
def test_the_gte_rule_flags_a_spaced_pair_the_same_way(body):
    flags = clinical_values.vital_threshold_flags({"sbp": 140, "dbp": 90}, body, {"sbp_gte": 130})
    assert [f["key"] for f in flags] == ["sbp"], flags
    assert flags[0]["rule"] == "sbp_gte_130"
