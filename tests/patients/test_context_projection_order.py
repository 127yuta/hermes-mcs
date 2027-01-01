"""Synthetic source-order checks for corrections and direct, opposing statements."""
from datetime import datetime
from itertools import permutations

import patient_context_plan as plan
import patient_context_projection as state


_DAY = datetime.fromisoformat("2026-10-01T09:00:00+09:00").timestamp()
_USE = "本人は本日合成薬Aを服用しています。"
_DENIAL = "本人は本日合成薬Aを服用していません。"


def _message(mid, body, *, when=None):
    return {"project_id": 1, "message_id": mid, "content_hash": f"{mid:064x}",
            "body_text": body, "body_state": "full", "source": "chat",
            "posted_at_ts": _DAY + (mid if when is None else when)}


def _med(mid, body=_USE, *, when=None, name="合成薬A"):
    return state.clinical_state_fact(_message(mid, body, when=when),
                                     {"name": name, "evidence": body}, "medications")


def _check_correction_orders(rows, kind, target):
    for order in permutations(rows):
        result = state.project(order)
        relation, = result["relations"]
        assert (relation["type"], relation["target_fact_id"]) == (kind, target)
        assert result["groups"]["history"] == ([target] if target else [])
        assert relation["source_fact_id"] in result["groups"]["unknown"]


def test_only_reports_strictly_before_the_correction_count_in_any_order():
    correction = _med(3, f"前回の「{_USE}」を訂正しました。")
    first, second, later = _med(1), _med(2), _med(4)
    _check_correction_orders([first, second, correction, later], "unresolved", None)
    _check_correction_orders([first, _med(2, when=3), correction, later], "corrects", first["id"])
    _check_correction_orders([_med(2, when=3), correction, later], "unresolved", None)
    _check_correction_orders([first, first, correction, later], "corrects", first["id"])
    named = _med(3, f"投稿#2の「{_USE}」を訂正しました。")
    _check_correction_orders([first, second, named, later], "corrects", second["id"])


def test_explicit_retraction_removes_only_the_named_denial_before_comparison():
    denial = _med(2, _DENIAL)
    retract = _med(4, f"投稿#2の「{_DENIAL}」を撤回しました。")
    use = _med(1)
    for order in permutations([use, denial, retract]):
        result = state.project(order)
        assert result["groups"]["current"] == [use["id"]]
        assert result["groups"]["history"] == [denial["id"]]
        assert result["relations"][0]["type"] == "retracts"


def test_direct_denial_disputes_use_on_that_day_without_becoming_a_stop():
    use, denial = _med(1), _med(2, _DENIAL)
    assert denial["temporal"]["negated"] is True
    assert denial["temporal"]["use_state"] is None
    assert state.dependency_axes(denial) == []
    assert state.project([denial])["groups"]["current"] == [denial["id"]]
    for order in permutations([use, denial]):
        result = state.project(order)
        assert result["groups"]["conflict"] == [row["id"] for row in order]
        assert not result["groups"]["current"] and not result["relations"]
    assert state.dependency_axes(use) == ["use_state"]
    stop = _med(3, "本人は本日合成薬Aを中止しました。")
    assert stop["temporal"]["use_state"] == "stopped"
    assert not state.project([stop, denial])["groups"]["conflict"]
    later_stop = _med(4, stop["evidence"], when=86400)
    groups = state.project([use, later_stop])["groups"]
    assert groups["current"] == [later_stop["id"]] and groups["history"] == [use["id"]]


def test_only_comparable_direct_evidence_can_dispute_use():
    use = _med(1)
    open_quote = state.clinical_state_fact(_message(9, _DENIAL[:-1] + "という理解ですか？"),
                                           {"name": "合成薬A", "evidence": _DENIAL[:-1]}, "medications")
    assert open_quote["open_medication_quote"]
    for other in (_med(2, _DENIAL, when=86400), _med(3, _DENIAL.replace("本人", "家族")),
                  _med(4, _DENIAL.replace("合成薬A", "合成薬B"), name="合成薬B"),
                  _med(5, "本人は本日合成薬Aを中止していません。"),
                  _med(6, "本人は本日合成薬Aを服用していませんか？"),
                  _med(7, _DENIAL.replace("本日", "明日")), dict(_med(8, _DENIAL), historical=True), open_quote):
        groups = state.project([use, other])["groups"]
        assert use["id"] in groups["current"] and not groups["conflict"]


def _overview(mid, body, category, **details):
    source = _message(mid, body)
    item = {"category": category, "text": body, "evidence": body, "subject": "patient",
            "details": [{"key": key, "value": value, "evidence": body} for key, value in details.items()]}
    rows = plan.source_facts(source, [item], workday_id="synthetic", discovery="new_report", found_at=1)
    fact, = plan.validated_source_facts(source, rows)
    assert "temporal" not in fact
    return state.with_temporal(fact, body)


def test_unbound_overview_corrections_also_count_all_prior_reports():
    text = "本日、食事は半量。"
    rows = [_overview(i, text if i != 3 else f"前回の「{text}」を撤回しました。", "nutrition")
            for i in range(1, 5)]
    _check_correction_orders(rows, "unresolved", None)


def test_attribute_scope_still_disambiguates_only_one_prior_match():
    text = "本人は本日合成薬Aを5mg服用しています。残薬は3錠です。"
    dose = {"drug_name": "合成薬A", "actual_dose": "5mg"}
    first = _overview(1, text, "medication_management", **dose)
    other = _overview(2, text, "medication_management", drug_name="合成薬A", residual_quantity="3錠")
    fix = _overview(3, f"前回の「{text}」を訂正しました。", "medication_management", **dose)
    later = _overview(4, text, "medication_management", **dose)
    _check_correction_orders([first, other, fix, later], "corrects", first["id"])
    second = _overview(2, text, "medication_management", **dose)
    _check_correction_orders([first, second, fix, later], "unresolved", None)


def test_overview_compares_direct_opposites_only_for_the_same_named_item():
    use, denial = [_overview(i, body, "medication_management", drug_name="合成薬A")
                   for i, body in enumerate((_USE, _DENIAL), 1)]
    present, absent = [_overview(i, f"本人は本日浮腫が{tail}。", "observations", observation_name="浮腫")
                       for i, tail in enumerate(("あります", "ありません"), 3)]
    other = _overview(5, "本人は本日左足に浮腫があります。", "observations", observation_name="浮腫", body_site="左足")
    for order in permutations([use, denial, present, absent]):
        groups = state.project([other, *order])["groups"]
        assert groups["current"] == [other["id"]]
        assert groups["conflict"] == [row["id"] for row in order]


def test_named_retraction_targets_each_extraction_of_one_clinical_occurrence():
    import rollup_builder

    for category, name, text in (("medications", "合成薬A", _USE[:-1]), ("symptoms", "咳", "本人は本日咳があります")):
        message, reports = _message(1, text), {}
        if category == "medications":
            rollup_builder._med_states(message, {"medications": [{"name": name}]},
                                       {"meds": [{"name": name, "evidence": text}]}, reports)
        else:
            rollup_builder._symptom_ts(message, {"symptoms": [name]},
                                       {"symptoms": [{"text": name, "evidence": text}]}, reports)
        assert len(reports) == 2
        body = f"投稿#1の「{text}」を撤回しました。"
        item = {"name" if category == "medications" else "text": name, "evidence": body}
        retract = state.clinical_state_fact(_message(2, body), item, category)
        for order in permutations([*reports.values(), retract]):
            result = state.project(order)
            assert set(result["groups"]["history"]) == set(reports)
            assert not result["groups"]["current"]
            assert {(rel["type"], rel["target_fact_id"]) for rel in result["relations"]} == {
                ("retracts", fid) for fid in reports}


def test_named_retraction_does_not_merge_distinct_spans_or_revisions():
    message = _message(1, _USE * 2)
    item = {"name": "合成薬A", "evidence": _USE}
    first = state.clinical_state_fact(message, dict(item, evidence_span=[0, len(_USE)]), "medications")
    later = state.clinical_state_fact(message, dict(item, evidence_span=[len(_USE), 2 * len(_USE)]),
                                     "medications", "extract_v1")
    revised = state.clinical_state_fact(dict(message, content_hash="a" * 64),
                                       dict(item, evidence_span=[0, len(_USE)]), "medications", "extract_v1")
    retract = _med(2, f"投稿#1の「{_USE}」を撤回しました。")
    for other in (later, revised):
        _check_correction_orders([first, other, retract], "unresolved", None)


def test_correction_cannot_switch_attributes_when_future_reports_arrive():
    text = "本人は本日合成薬Aを5mg服用しています。残薬は3錠です。"
    dose = {"drug_name": "合成薬A", "actual_dose": "5mg"}
    first = _overview(1, text, "medication_management", drug_name="合成薬A", residual_quantity="3錠")
    fix = _overview(2, f"前回の「{text}」を訂正しました。", "medication_management", **dose)
    later = _overview(3, text, "medication_management", **dose)
    _check_correction_orders([first, fix], "unresolved", None)
    _check_correction_orders([first, fix, later], "unresolved", None)


def test_clinical_dose_correction_cannot_replace_a_frequency_only_report():
    text = "本人は本日合成薬Aを5mg服用しています。1日1回です。"
    rows = []
    for mid, attr in ((1, {"freq": "1日1回"}), (2, {"dose": "5mg"}), (3, {"dose": "5mg"})):
        body = f"前回の「{text}」を訂正しました。" if mid == 2 else text
        item = {"name": "合成薬A", "evidence": body, **attr}
        rows.append(state.clinical_state_fact(_message(mid, body), item, "medications"))
    _check_correction_orders(rows[:2], "unresolved", None)
    _check_correction_orders(rows, "unresolved", None)


def test_wishes_and_conditions_are_not_completed_use():
    for make in (_med, lambda i, body: _overview(i, body, "medication_management", drug_name="合成薬A")):
        denial = make(2, _DENIAL)
        for tail in ("服用したい", "内服したいと希望しています", "使用した場合", "投与したとき"):
            uncertain = make(1, f"本人は本日合成薬Aを{tail}。")
            for pair in permutations([denial, uncertain]):
                groups = state.project(pair)["groups"]
                assert groups["current"] == [denial["id"]]
                assert not groups["conflict"] and groups["unknown"] == [uncertain["id"]]
        for tail in ("服用した", "服用しました", "服用しています"):
            taken = make(1, f"本人は本日合成薬Aを{tail}。")
            assert state.project([taken, denial])["groups"]["conflict"] == [taken["id"], denial["id"]]
