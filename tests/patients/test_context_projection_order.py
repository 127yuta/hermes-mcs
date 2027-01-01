"""Synthetic source-order checks for corrections and direct, opposing statements."""
from datetime import datetime
from itertools import permutations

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


def test_named_retraction_targets_each_extraction_of_one_clinical_occurrence():
    import rollup_builder

    for category, name, text in (("medications", "合成薬A", _USE), ("symptoms", "咳", "本人は本日咳があります。")):
        for evidence in (text, text[:-1]):
            message, reports = _message(1, text), {}
            if category == "medications":
                rollup_builder._med_states(message, {"medications": [{"name": name}]},
                                           {"meds": [{"name": name, "evidence": evidence}]}, reports)
            else:
                rollup_builder._symptom_ts(message, {"symptoms": [name]},
                                           {"symptoms": [{"text": name, "evidence": evidence}]}, reports)
            assert len(reports) == 2
            assert {row["evidence"] for row in reports.values()} == {text[:-1], evidence}
            for quote in {text[:-1], evidence}:
                body = f"投稿#1の「{quote}」を撤回しました。"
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
    # Grouping two extractors must not manufacture a matching quote.
    shortened = _med(2, f"投稿#1の「{_USE[:-1]}」を撤回しました。")
    _check_correction_orders([first, shortened], "unresolved", None)


def test_clinical_dose_correction_cannot_replace_a_frequency_only_report():
    text = "本人は本日合成薬Aを5mg服用しています。1日1回です。"
    rows = []
    for mid, attr in ((1, {"freq": "1日1回"}), (2, {"dose": "5mg"}), (3, {"dose": "5mg"})):
        body = f"前回の「{text}」を訂正しました。" if mid == 2 else text
        item = {"name": "合成薬A", "evidence": body, **attr}
        rows.append(state.clinical_state_fact(_message(mid, body), item, "medications"))
    _check_correction_orders(rows[:2], "unresolved", None)
    _check_correction_orders(rows, "unresolved", None)
    prior = state.clinical_state_fact(_message(4, text, when=1),
                                      {"name": "合成薬A", "evidence": text, "dose": "5mg"}, "medications")
    _check_correction_orders([*rows, prior], "corrects", prior["id"])


def test_wishes_and_conditions_are_not_completed_use():
    denial = _med(2, _DENIAL)
    for tail in ("服用したい", "服用したくない", "内服したいと希望しています", "使用した場合", "投与したとき"):
        uncertain = _med(1, f"本人は本日合成薬Aを{tail}。")
        for pair in permutations([denial, uncertain]):
            groups = state.project(pair)["groups"]
            assert groups["current"] == [denial["id"]]
            assert not groups["conflict"] and groups["unknown"] == [uncertain["id"]]
    for tail in ("服用した", "服用しました", "服用しています", "服用した、残薬は3錠です",
                 "服用した後に眠気があります"):
        taken = _med(1, f"本人は本日合成薬Aを{tail}。")
        assert state.project([taken, denial])["groups"]["conflict"] == [taken["id"], denial["id"]]


def test_request_or_condition_does_not_establish_either_polarity():
    taken, denial = _med(1), _med(2, _DENIAL)
    for tail in ("を服用しないことを希望します", "を服用することを希望します",
                 "を内服しないよう希望しています", "を使用することを希望します。明日は通院します",
                 "を服用しないことを希望していますが、今朝は服用しました",
                 "を投与しないことを希望します。明日からは投与します",
                 "の服用はしないことを希望します", "の内服もしないよう希望します",
                 "の使用をすることを希望します", "を服用しない場合、連絡してください",
                 "の服用をしない場合、連絡してください", "を投与していないとき、連絡してください",
                 "を服用している場合、連絡してください", "の服用はしたくない",
                 "を飲まない場合、連絡してください", "を使わないことを希望します",
                 "を服用しないでほしい", "を内服しないでください", "の投与はしないで下さい",
                 "を飲まないで欲しい", "を使用しないようにお願いします",
                 "を内服しないでいただきたい", "を使わないでいただけませんか"):
        uncertain = _med(3, f"本人は本日合成薬A{tail}。")
        assert state.project([uncertain])["groups"]["unknown"] == [uncertain["id"]], tail
        for actual in (taken, denial):
            for order in permutations([actual, uncertain]):
                groups = state.project(order)["groups"]
                assert groups["unknown"] == [uncertain["id"]], tail
                assert groups["current"] == [actual["id"]] and not groups["conflict"]


def test_later_wish_does_not_cancel_a_direct_report():
    for tail, other in (("服用していませんが、明日は服用することを希望します", _med(1)),
                        ("服用しない。明日の往診を希望します", _med(1)),
                        ("投与していないので連絡してほしい", _med(1)),
                        ("内服していません。確認してください", _med(1)),
                        ("服用しないで過ごしました。連絡をお願いします", _med(1)),
                        ("服用しないでいただけです", _med(1)),
                        ("服用しました。連絡してください", _med(1, _DENIAL)),
                        ("服用しましたが、明日は服用しないことを希望します", _med(1, _DENIAL))):
        report = _med(2, f"本人は本日合成薬Aを{tail}。")
        for order in permutations([report, other]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], tail


def test_denial_with_particle_is_still_a_report_before_an_unrelated_condition():
    taken = _med(1)
    for tail in ("服用はしない", "内服もしない。明日の往診を希望します",
                 "服用はしていません。発熱した場合、連絡してください", "服用はしないため連絡しました"):
        denial = _med(2, f"本人は本日合成薬Aの{tail}。")
        assert state.project([denial])["groups"]["current"] == [denial["id"]]
        for order in permutations([taken, denial]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], tail


def test_obligation_and_necessity_do_not_dispute_actual_use_or_nonuse():
    taken, denial = _med(1), _med(2, _DENIAL)
    for tail in ("を服用しないといけません", "を服用しないといけない", "を服用しないといけなかった",
                 "を内服はしないといけない", "を服用しないとならない", "を服用しないとなりません",
                 "を服用しないとだめです", "を服用しないと駄目", "を服用はしないといけません",
                 "の服用はしないといけません", "を服用しなくてはならない", "を服用しなくてはいけません",
                 "を服用しなくちゃいけない", "を服用しなきゃいけない", "を服用せねばなりません",
                 "を服用していないといけません", "を服用していなくてはいけません", "を服用すべきです",
                 "を服用するべきです", "を服用する必要があります", "を服用する必要はありません",
                 "を服用が必要です", "の服用が必要です", "の服用の必要があります",
                 "を服用は不要です", "を服用しなくてもよい", "を服用しなくていいです",
                 "を服用しないでよいです", "を内服しないでいいです", "を服用しないでいいと指示された",
                 "を服用しないで良いです", "を服用しないでもいいです", "を飲まないでいいです",
                 "を服用してはいけません", "を服用してはならない", "を服用しないほうがよい",
                 "を服用したほうがよい", "を飲まないといけません", "を飲まなくてはいけません",
                 "を飲まなきゃいけない", "を飲まねばなりません", "を飲む必要があります",
                 "を使わないといけない", "を使わないといけません", "を飲まなくてよい",
                 "を服用しないといけません。訪問時間を変更しました",
                 "を服用しないでよいです。デイサービスを中止しました"):
        obligation = _med(3, f"本人は本日合成薬A{tail}。")
        assert state.project([obligation])["groups"]["unknown"] == [obligation["id"]], tail
        for actual in (taken, denial):
            for order in permutations([actual, obligation]):
                groups = state.project(order)["groups"]
                assert groups["unknown"] == [obligation["id"]], tail
                assert groups["current"] == [actual["id"]] and not groups["conflict"]
    for tail in ("を服用しなければならない", "を服用しなければなりません", "を服用しなければいけない",
                 "を使用しなければならない", "を投与しなければいけません",
                 "の使用をしなければなりません", "を飲まなければなりません", "を使わなければならない"):
        obligation = _med(4, f"本人は本日合成薬A{tail}。")
        assert state._unconfirmed_use(obligation) is True, tail
        assert state.project([obligation])["groups"]["plan"] == [obligation["id"]], tail
        for actual in (taken, denial):
            for order in permutations([actual, obligation]):
                groups = state.project(order)["groups"]
                assert groups["plan"] == [obligation["id"]], tail
                assert groups["current"] == [actual["id"]] and not groups["conflict"]


def test_actual_nonuse_reports_with_to_or_node_still_dispute_use():
    taken, denial = _med(1), _med(2, _DENIAL)
    for tail in ("を服用しないので連絡した", "を服用しないと話した", "を服用しないと報告がありました",
                 "を服用しないとのことです", "を服用しないと言っています",
                 "を内服しないで過ごした", "を服用しないで過ごした", "を服用しないで良かった",
                 "を服用しないでよかった", "を服用しないでよくなりました",
                 "を服用しないで良い状態を維持しています", "を内服しないでよい結果が出ました",
                 "を服用していませんが、明日は検討します",
                 "を服用していないので受診が必要です", "を服用しないため必要な対応を連絡した",
                 "を服用しないと話したが、服用しないといけません",
                 "を飲まないと話した", "を飲まないので連絡した"):
        report = _med(3, f"本人は本日合成薬A{tail}。")
        assert state.project([report])["groups"]["current"] == [report["id"]], tail
        for order in permutations([taken, report]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], tail
    for tail in ("を服用しました。受診が必要です", "を服用したので受診しないといけません",
                 "を服用しています。今後も服用が必要です"):
        report = _med(4, f"本人は本日合成薬A{tail}。")
        for order in permutations([denial, report]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], tail


def _dose(mid, amount, predicate):
    body = f"本人は本日合成薬Aを{amount}{predicate}。"
    item = {"name": "合成薬A", "evidence": body, "dose": amount}
    return state.clinical_state_fact(_message(mid, body), item, "medications")


def test_unconfirmed_dose_is_preserved_without_disputing_an_actual_dose():
    actual = _dose(1, "5mg", "服用中です")
    for predicate in ("服用希望", "の服用を希望しています", "服用したい", "服用したくない",
                      "内服したいと希望しています", "使用した場合", "投与したとき",
                      "服用したかった", "服用したつもり", "服用したことはありません",
                      "服用しないことを希望します", "内服することを希望しています",
                      "の服用はしないことを希望します", "服用しない場合、連絡してください",
                      "服用しないでほしい", "内服しないでください",
                      "服用しないといけません", "服用しないとなりません", "服用はしないといけません",
                      "服用しなくてはいけません", "服用しなくちゃいけない", "服用しなきゃいけない",
                      "服用せねばなりません", "服用すべきです", "服用するべきです",
                      "服用する必要があります", "服用する必要はありません", "服用が必要です",
                      "の服用が必要です", "服用しなくてもよい", "服用しないでよいです",
                      "内服しないでいいです", "服用しないでいいと指示された",
                      "服用してはいけません", "服用しないほうがよい", "服用したほうがよい",
                      "飲まないといけません", "飲まなくてはいけません", "飲む必要があります",
                      "服用しないといけません。訪問時間を変更しました",
                      "服用しないといけません。服用前に訪問時間を変更しました",
                      "服用しないといけません。この薬の配達時間を変更しました",
                      "服用しないといけません。この薬の配達時間を午後に変更しました",
                      "服用しないといけません。この薬の配達時間をもう一度変更しました",
                      "服用しないといけません。この薬の配達時間を服用前に変更しました",
                      "服用しないといけません。この薬の配達時間を服用30分前に変更しました",
                      "服用しないといけません。この薬の配達時間を念のため変更しました",
                      "服用しないといけません。同薬の配送日程を来週へ変更しました",
                      "服用しないといけません。その薬の配達を中止しました",
                      "服用しないといけません。デイサービスは中止しました"):
        unconfirmed = _dose(2, "10mg", predicate)
        assert ("actual_dose", "10mg") in state.dependency_values(unconfirmed)
        for order in permutations([actual, unconfirmed]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [actual["id"]] and groups["unknown"] == [unconfirmed["id"]]
            assert not groups["conflict"]
        assert unconfirmed["reported"]["dose"] == "10mg"
    leading_other = state.clinical_state_fact(
        _message(4, "訪問時間を変更しました。本人は本日合成薬Aを10mg服用しないといけません。"),
        {"name": "合成薬A", "evidence": "訪問時間を変更しました。本人は本日合成薬Aを10mg服用しないといけません。",
         "dose": "10mg"}, "medications")
    for order in permutations([actual, leading_other]):
        groups = state.project(order)["groups"]
        assert groups["current"] == [actual["id"]] and groups["unknown"] == [leading_other["id"]]
        assert not groups["conflict"]
    planned = _dose(3, "10mg", "服用しなければなりません")
    for order in permutations([actual, planned]):
        groups = state.project(order)["groups"]
        assert groups["current"] == [actual["id"]] and groups["plan"] == [planned["id"]]
        assert not groups["conflict"]
    # Actions bound to the drug itself (same sentence or back-reference) stay protected.
    for kept in (_dose(5, "10mg", "に変更しました"),
                 _dose(6, "10mg", "服用しないといけないため変更しました"),
                 _dose(7, "10mg", "服用しないといけません。同薬を中止しました"),
                 _dose(8, "10mg", "服用しないといけません。同薬の服用を中止しました"),
                 _dose(9, "10mg", "服用しないといけません。当該薬は明日から中止します"),
                 _dose(10, "10mg", "服用しないといけません。同剤5mgへ変更しました"),
                 _dose(11, "10mg", "服用しないといけません。同薬の配達を待ち用量を変更しました")):
        assert state._unconfirmed_use(kept) is False, kept["evidence"]
    changed = _dose(5, "10mg", "に変更しました")
    for order in permutations([actual, changed]):
        assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order]
    for field in ("服用量", "投与量", "用量", "処方内容", "服用回数"):
        changed = _dose(12, "10mg", f"服用しないといけません。同薬の{field}を変更しました")
        for order in permutations([actual, changed]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], field
    for particle in ("を", "も", "は", "が", ""):
        changed = _dose(13, "10mg", f"服用しないといけません。同薬の配達を待ち用量{particle}変更しました")
        for order in permutations([actual, changed]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], particle
    for target in ("5mgへ", "投薬量は半量に", "処方内容も", "錠数も", "錠数は3錠に"):
        changed = _dose(14, "10mg", f"服用しないといけません。同薬の配達を待ち{target}変更しました")
        for order in permutations([actual, changed]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], target
    for other in ("医師が用量を5mgから変更しました。", "医師が用量を変更しました。",
                  "医師が同薬の配達を待ち1回5ミリグラムから10ミリグラムに変更しました。",
                  "同薬の配達を受けて1回半錠に変更しました。", "同薬の配達を待たず1回三滴に変更しました。",
                  "1回量は倍に変更しました。"):
        changed = _dose(15, "10mg", "服用しないといけません。" + other)
        for order in permutations([actual, changed]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], other
    # Multiple actions in one extraction are ambiguous. Do not turn either
    # dose into a confirmed current dose by dropping the other one.
    mixed = _dose(16, "10mg", "服用しないといけません。訪問時間を変更し、用量も変更しました。")
    for order in permutations([actual, mixed]):
        groups = state.project(order)["groups"]
        assert groups["unknown"] == [f["id"] for f in order]
        assert not groups["current"] and not groups["conflict"]


def test_following_report_of_taking_the_requested_dose_has_its_own_polarity():
    from copy import deepcopy

    actual = _dose(1, "5mg", "服用中です")
    same = _dose(2, "10mg", "服用しています")
    denial = _dose(3, "10mg", "服用していません")
    for suffix in ("服用しないといけません。同薬をその量で服用しました。配達時間を変更しました",
                   "服用しないといけません。\n同薬をその量で服用しました",
                   "服用しないといけません。\r\n　同薬をその量で服用しました。\n配達時間を変更しました",
                   "服用しないといけません。同薬をその量で内服しています。訪問時間を変更しました",
                   "服用しないといけません。この薬をその量で服用しました",
                   "服用しないといけません。本人はその量で服用しました",
                   "服用する必要があります。同薬をその量で服用しました。配達時間を変更しました",
                   "服用する必要があります。同薬をその量で服用しました。この薬の配達時間を変更しました",
                   "服用が必要です。同薬をその量で服用しました。訪問時間を午後に変更しました",
                   "服用すべきです。同薬をその量で服用しました。服用前に配達時間を変更しました"):
        reported = _dose(4, "10mg", suffix)
        original = deepcopy(reported)
        for other in (actual, denial):
            for order in permutations([other, reported]):
                assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], suffix
        for order in permutations([same, reported]):
            assert state.project(order)["groups"]["current"] == [f["id"] for f in order], suffix
        assert reported == original
    for words in ("服用したいが、医師の指示は5mgです。同薬をその量で服用しました",
                  "服用する必要がありますが、今日は別薬です。同薬をその量で服用しました",
                  "服用する必要があります。同薬をその量で服用しました。服用は要確認です",
                  "服用したい。同薬をその量で服用しました。実際の服用は未確認です",
                  "服用したいが本人は別の薬を希望しています。その量で服用しました",
                  "服用しないといけませんが、今は別薬です。同薬をその量で服用しました"):
        ambiguous = _dose(7, "10mg", words)
        for order in permutations([actual, ambiguous]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [actual["id"]] and groups["unknown"] == [ambiguous["id"]], words
    not_taken = _dose(6, "10mg", "服用しないといけません。同薬をその量で服用していません")
    for order in permutations([same, not_taken]):
        assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order]
    for order in permutations([denial, not_taken]):
        assert state.project(order)["groups"]["current"] == [f["id"] for f in order]
    for suffix in ("家族は同薬をその量で服用しました", "別の薬をその量で服用しました",
                   "同薬をその量で服用したいです", "同薬をその量で服用した場合は連絡",
                   "同薬をその量で服用してください", "同薬をその量で服用しましたか"):
        requested = _dose(5, "10mg", "服用しないといけません。" + suffix + "。配達時間を変更しました")
        for order in permutations([actual, requested]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [actual["id"]] and not groups["conflict"], suffix
            assert groups["unknown"] == [requested["id"]]


def test_different_intake_times_cannot_dispute_the_same_days_other_dose():
    from copy import deepcopy

    for morning, later, same in (("朝食後", "夕食後", "朝食後"), ("朝", "昼", "朝"),
                                 ("8時", "18時", "08:00"), ("8時10分", "8時30分", "08:10")):
        a = _med(11, f"本人は本日{morning}に合成薬Aを服用しました。")
        b = _med(12, f"本人は本日{later}に合成薬Aを服用していません。")
        c = _med(13, f"家族によると、本人は本日{same}に合成薬Aを服用していません。")
        before = deepcopy([a, b, c])
        for order in permutations([a, b]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [f["id"] for f in order], (morning, later)
            assert not groups["conflict"]
        for order in permutations([a, b, c]):
            groups = state.project(order)["groups"]
            assert groups["conflict"] == [f["id"] for f in order if f != b], (morning, same)
            assert groups["current"] == [b["id"]]
        assert [a, b, c] == before


def test_explicit_time_does_not_hide_a_request_or_borrow_a_different_medication():
    taken = _med(20, "本人は本日朝食後に合成薬Aを服用しています。")
    for tail in ("朝食後に服用しないといけません", "朝食後に服用したくないです", "朝食後に服用しないでください"):
        wish = _med(21, f"本人は本日合成薬Aを{tail}。")
        for order in permutations([taken, wish]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [taken["id"]] and groups["unknown"] == [wish["id"]], tail
    denied = _med(22, "本人は本日合成薬Aを朝食後に服用していません。")
    for order in permutations([taken, denied]):
        assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order]
    for other in (_med(23, "本人は本日夕食後に合成薬Aを服用していません。"),
                  _med(24, "本人は本日朝食後に合成薬Bを服用していません。", name="合成薬B"),
                  _med(25, "家族は本日朝食後に合成薬Aを服用していません。"),
                  _med(26, "本人は本日朝食後に合成薬Aを服用していません。", when=86400),
                  state.clinical_state_fact({**_message(27, denied["evidence"]), "project_id": 2},
                                            {"name": "合成薬A", "evidence": denied["evidence"]}, "medications")):
        for order in permutations([taken, other]):
            groups = state.project(order)["groups"]
            assert not groups["conflict"] and taken["id"] in groups["current"]


def test_an_unrelated_service_change_cannot_erase_an_actual_report():
    import rollup_builder

    taken, denied = _med(1), _med(2, _DENIAL)
    for previous, actual in ((taken, "服用していません"), (denied, "服用しました")):
        for service in ("訪問時間を変更しました", "配達を中止しました"):
            record = _med(3, f"本人は本日合成薬Aを{actual}。{service}。")
            for order in permutations([previous, record]):
                groups = state.project(order)["groups"]
                assert groups["conflict"] == [f["id"] for f in order], (actual, service)
                by_id = {fid: kind for kind, ids in groups.items() for fid in ids}
                assert len(rollup_builder._medication_rows(order, by_id, "unverified", 10)) == 2
                assert not rollup_builder._medication_rows(order, by_id, "current", 10)


def test_changed_instruction_cannot_turn_the_preceding_requested_amount_into_a_report():
    from copy import deepcopy

    import rollup_builder

    actual = _dose(1, "5mg", "服用しています")
    for requested in ("服用したいが、医師は指示を5mgに変更しました",
                      "服用する必要がありますが、指示量を5mgに変更しました",
                      "服用したい。医師は指示を5mgに変更しました"):
        mixed = _dose(2, "10mg", requested + "。同薬をその量で服用しました")
        original = deepcopy(mixed)
        for order in permutations([actual, mixed]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [actual["id"]] and groups["unknown"] == [mixed["id"]], requested
            by_id = {fid: kind for kind, ids in groups.items() for fid in ids}
            assert [r["dose"] for r in rollup_builder._medication_rows(order, by_id, "current", 10)] == ["5mg"]
            assert [r["dose"] for r in rollup_builder._medication_rows(order, by_id, "unverified", 10)] == ["10mg"]
            assert mixed == original
            assert ("actual_dose", "10mg") in state.dependency_values(mixed)


def test_a_service_change_cannot_suppress_or_confirm_a_lone_use_report():
    from copy import deepcopy

    import rollup_builder

    for predicate in ("服用しています", "服用しました", "服用していません"):
        for service in ("配達を中止しました", "訪問を保留しました", "配達を継続しました"):
            report = _med(1, f"本人は本日合成薬Aを{predicate}。{service}。")
            before = deepcopy(report)
            groups = state.project([report])["groups"]
            mapped = {fid: k for k, ids in groups.items() for fid in ids}
            assert not rollup_builder._medication_rows([report], mapped, "current", 10)
            rows = rollup_builder._medication_rows([report], mapped, "unverified", 10)
            assert len(rows) == 1 and rows[0]["name"] == "合成薬A", (predicate, service)
            assert report == before


def test_dose_disagreements_only_cover_the_reported_intake():
    def timed(mid, timing, amount):
        body = f"本人は本日{timing}に合成薬Aを{amount}服用しました。"
        return state.clinical_state_fact(_message(mid, body),
                                         {"name": "合成薬A", "dose": amount, "evidence": body}, "medications")

    for before, same, other in (("朝食後", "朝食後", "夕食後"), ("8時", "08:00", "18時")):
        earlier, later, dispute = timed(1, before, "5mg"), timed(2, other, "10mg"), timed(3, same, "15mg")
        for order in permutations([earlier, later]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [f["id"] for f in order] and not groups["conflict"]
        for order in permutations([earlier, later, dispute]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [later["id"]]
            assert groups["conflict"] == [f["id"] for f in order if f is not later]


def test_a_revised_instruction_alone_is_not_a_report_of_the_requested_amount():
    taken = _dose(1, "5mg", "服用しています")
    for wish in ("服用したいが、医師は指示を5mgに変更しました", "服用したい。指示量を5mgへ変更しました"):
        request = _dose(2, "10mg", wish)
        for order in permutations([taken, request]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [taken["id"]] and not groups["conflict"]
            assert groups["unknown"] == [request["id"]]


def _rollup_med(mid, phrase, *, name="合成薬A", speaker="本人は", when=None):
    import rollup_builder

    body = f"{speaker}本日{name}を{phrase}"
    reports = {}
    rollup_builder._med_states(_message(mid, body, when=when), {},
                                {"meds": [{"name": name, "evidence": body}]}, reports)
    report, = reports.values()
    assert report["evidence"] == body == report["reported"]["evidence"]
    return report


def _rollup_groups(order):
    import rollup_builder

    groups = state.project(order)["groups"]
    by_id = {fid: kind for kind, ids in groups.items() for fid in ids}
    return (groups, rollup_builder._medication_rows(order, by_id, "current", 10),
            rollup_builder._medication_rows(order, by_id, "unverified", 10))


def test_qualifiers_bound_through_particles_in_validated_reports():
    import extract_validation
    import rollup_builder
    import structured_view

    for ending, negative in (
        ("服用しているのか確認してください。", False),
        ("服用していないのか教えてください。", True),
        ("服用しているのでしょうか。", False),
        ("服用中の可能性があります。", False),
        ("服用中だと思います。", False),
        ("服用していると思います。", False),
        ("服用しないようにと指示されました。", True),
        ("服用していないことを確認していただけますか。", True),
        ("服用していないことをご確認いただけましたか。", True),
    ):
        body = "本人は本日合成薬Aを" + ending
        raw = {"name": "合成薬A", "status": "current", "subject": "patient",
               "negated": negative, "evidence": body, "action": "none"}
        validated = extract_validation.validate({"meds": [raw]}, body)
        item, = validated["meds"]
        assert item["evidence"] == body
        assert not structured_view.med_in_patient_scope(item, (body, None, "patient"))
        rows = {}
        rollup_builder._med_states(_message(1, body), {}, validated, rows)
        row, = rows.values()
        only, current, held = _rollup_groups([row])
        assert only["unknown"] == [row["id"]] and not current and len(held) == 1
        opposite = _rollup_med(2, "服用しています。" if negative else "服用していません。")
        for order in permutations([row, opposite]):
            groups, current, unverified = _rollup_groups(order)
            assert groups["unknown"] == [row["id"]] and not groups["conflict"]
            assert groups["current"] == [opposite["id"]]
            assert len(current) == int(negative) and len(unverified) == 2 - int(negative)


def test_completed_confirmation_by_someone_else_is_not_a_request():
    positive = _rollup_med(1, "服用しています。")
    for ending in ("確認していただけました。", "ご確認頂けた。", "ご確認いただけました。連絡をお願いします。"):
        negative = _rollup_med(2, "服用していないことを" + ending)
        for order in permutations([positive, negative]):
            groups, current, unverified = _rollup_groups(order)
            assert not current and len(unverified) == 2
            assert groups["conflict"] == [item["id"] for item in order]


def test_same_dose_occasion_survives_clipping_the_quote_at_the_medication():
    def timed(mid, timing, amount, clipped, predicate="服用しています"):
        snippet = f"合成薬Aを{amount}{predicate}。"
        body = f"本人は本日{timing}に{snippet}"
        item = {"name": "合成薬A", "evidence": snippet if clipped else body, "dose": amount}
        result = state.clinical_state_fact(_message(mid, body), item, "medications")
        assert result["evidence"] == result["reported"]["evidence"] == item["evidence"]
        return result

    for same in (True, False):
        for clipped in (True, False):
            rows = (timed(1, "朝食後", "5mg", clipped),
                    timed(2, "朝食後" if same else "夕食後", "10mg", True))
            for order in permutations(rows):
                groups = state.project(order)["groups"]
                assert groups["conflict" if same else "current"] == [item["id"] for item in order]

    # An occasion identifies a dose, not an event date. A clipped quote
    # about completed use alone lacks the date needed to assert it as current.
    undated = timed(1, "朝食後", "5mg", True, "服用しました")
    assert state.project([undated])["groups"]["unknown"] == [undated["id"]]
    quote = "合成薬Aを5mg服用しています。"
    for prefix in ("本日朝食後に合成薬Bを服用。", "本日朝食後に\n"):
        row = state.clinical_state_fact(_message(3, prefix + quote),
                                       {"name": "合成薬A", "evidence": quote, "dose": "5mg"}, "medications")
        assert not row.get("preceding_intake")


def test_question_or_instruction_does_not_conflict_with_confirmed_use():
    from copy import deepcopy

    taken = _rollup_med(1, "服用しています。")
    for tail in ("服用していないか確認してください。", "服用していませんか。", "服用していませんか？",
                 "服用しないよう指示されました。", "服用しないように指示がありました。",
                 "内服していないことを確認してください。", "服用していない可能性があります。",
                 "服用していないようです。", "服用していないかどうか、ご確認をお願いします。"):
        other = _rollup_med(2, tail)
        before = deepcopy(other)
        for order in permutations([taken, other]):
            groups, current, unverified = _rollup_groups(order)
            assert not groups["conflict"] and groups["current"] == [taken["id"]], tail
            assert groups["unknown"] == [other["id"]], tail
            assert [r["name"] for r in current] == ["合成薬A"] and len(unverified) == 1, tail
            assert other == before


def test_suspected_use_and_confirmation_request_are_never_current_medications():
    for tail in ("服用している可能性があります。", "服用中か確認してください。", "服用しているかご確認ください。",
                 "服用している可能性が高いです。", "内服中かどうか確認をお願いします。", "服用していますか？",
                 "服用しているかもしれません。", "服用していると思われます。"):
        report = _rollup_med(3, tail)
        groups, current, unverified = _rollup_groups([report])
        assert not current and len(unverified) == 1, tail
        assert groups["unknown"] == [report["id"]], tail
        for order in permutations([_rollup_med(4, "服用していません。"), report]):
            assert not _rollup_groups(order)[0]["conflict"], tail


def test_completed_confirmation_or_separate_request_keeps_both_actual_reports():
    for denied in ("服用していません。連絡をお願いします。", "服用していないことを確認しました。",
                   "服用していないから連絡しました。", "服用していませんが、残薬を確認してください。"):
        for taken in ("服用しています。", "服用しています。残薬を確認してください。", "服用しました。"):
            reports = [_rollup_med(5, taken), _rollup_med(6, denied)]
            for order in permutations(reports):
                groups, current, unverified = _rollup_groups(order)
                assert groups["conflict"] == [f["id"] for f in order], (taken, denied)
                assert not current and len(unverified) == 2


def test_questions_never_link_another_day_medicine_or_family_to_the_patient():
    taken = _rollup_med(1, "服用しています。")
    for options in ({"speaker": "家族は"}, {"name": "合成薬B"}, {"when": 86400}):
        for tail in ("服用していませんか。", "服用していません。"):
            other = _rollup_med(2, tail, **options)
            for order in permutations([taken, other]):
                groups, current, _ = _rollup_groups(order)
                assert not groups["conflict"] and taken["id"] in groups["current"]
                assert [r["name"] for r in current] == ["合成薬A"]
    family = _rollup_med(3, "服用していないことを確認しました。", speaker="家族によると、本人は")
    for order in permutations([taken, family]):
        assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order]


def test_dose_conflict_in_the_morning_cannot_confirm_an_uncertain_evening_dose():
    morning = _dose(1, "5mg", "朝食後に服用しています")
    evening = _dose(2, "10mg", "夕食後に服用しています")
    unclear = _dose(3, "15mg", "夕食後に服用しています")
    unclear["temporal"]["unknown"] = True
    dispute = _dose(4, "20mg", "朝食後に服用しています")
    for order in permutations([morning, evening, unclear, dispute]):
        groups = state.project(order)["groups"]
        assert groups["conflict"] == [f["id"] for f in order if f in (morning, dispute)]
        assert groups["unknown"] == [f["id"] for f in order if f in (evening, unclear)]
        assert not groups["current"]


def test_matching_intake_cues_preserve_punctuation_and_time_of_day():
    for a, b, conflict in (("朝食後に", "朝食後、", True), ("午前8時に", "午後8時に", False),
                           ("午前8時に", "08:00に", True), ("午後8時半に", "20:30に", True),
                           ("午後8時に", "午前8時に", False)):
        left = _med(1, f"本人は本日{a}合成薬Aを服用しています。")
        right = _med(2, f"本人は本日{b}合成薬Aを服用していません。")
        for order in permutations([left, right]):
            groups = state.project(order)["groups"]
            assert groups["conflict" if conflict else "current"] == [x["id"] for x in order], (a, b)


def test_a_service_predicate_does_not_erase_the_original_dependency_axis():
    fact = _med(1, "本人は本日朝食後に合成薬Aを服用しています。訪問時間を変更しました。")
    assert "action" in state.dependency_axes(fact)
    loss = {"entity": state.dependency_entity(fact), "axis": "action", "day": "2026-10-02",
            "origin": {"message_id": 2, "source_key": 2, "binding": "a" * 64, "revision": 1}}
    result = state.project([fact], dependency_losses=[loss])
    assert result["groups"]["unknown"] == [fact["id"]]
    assert result["relations"] == [{"type": "source_withdrawn", "source_fact_id": fact["id"], "target_fact_id": None}]


def test_delivery_continuation_cannot_turn_a_denial_into_ongoing_medication():
    for tail in ("服用していませんが、配達を継続しました。", "服用していません。配達は本日も継続しました。"):
        report = _rollup_med(1, tail)
        _, current, unverified = _rollup_groups([report])
        assert not current and len(unverified) == 1, tail
        for order in permutations([report, _med(2)]):
            assert state.project(order)["groups"]["conflict"] == [f["id"] for f in order], tail


def test_revised_doctor_instruction_does_not_promote_a_previous_wish():
    current = _dose(1, "5mg", "服用しています")
    for extra in ("", "。同薬をその量で服用しました"):
        wish = _dose(2, "10mg", "服用したいが、医師の指示で5mgに変更しました" + extra)
        for order in permutations([current, wish]):
            groups = state.project(order)["groups"]
            assert groups["current"] == [current["id"]] and groups["unknown"] == [wish["id"]]


def test_clipped_medication_quotes_cannot_drop_a_question_or_possibility():
    for suffix in ("可能性があります。", "か確認してください。", "と思われます。"):
        quote = "合成薬Aを服用している"
        body = f"本人は本日{quote}{suffix}合成薬Bを服用しています。"
        fact = state.clinical_state_fact(_message(1, body), {"name": "合成薬A", "evidence": quote}, "medications")
        other = state.clinical_state_fact(_message(1, body),
                                          {"name": "合成薬B", "evidence": "合成薬Bを服用しています"}, "medications")
        groups, current, unverified = _rollup_groups([fact, other])
        assert fact["evidence"] == quote and fact["reported"]["evidence"] == quote
        assert groups["unknown"] == [fact["id"]] and groups["current"] == [other["id"]]
        assert [row["name"] for row in current] == ["合成薬B"]
        assert [row["name"] for row in unverified] == ["合成薬A"]


def test_direct_medication_views_cannot_reconfirm_a_question_from_the_same_post():
    import post_summary
    import structured_view

    for tail in ("服用中か確認してください。", "服用している可能性があります。", "服用していないか確認してください。",
                 "服用しないよう指示されました。", "服用していますか？"):
        body = f"本人は本日合成薬Aを{tail}本人は本日合成薬Bを服用しています。"
        for quote in ("合成薬A", "合成薬Aを" + tail):
            items = [{"name": "合成薬A", "evidence": quote, "status": "current", "action": "none"},
                     {"name": "合成薬B", "evidence": "合成薬Bを服用しています。"}]
            doc = {"meds": items}
            context = (body, None, "patient")
            assert not structured_view.med_in_patient_scope(items[0], context), (tail, quote)
            assert structured_view.med_in_patient_scope(items[1], context)
            meds, _ = structured_view._med_entries(doc, {"medications": [{"name": "合成薬A"}]}, context=context)
            assert [label for label, _ in meds] == ["合成薬B"]
            held = post_summary._unverified_quotes(body, doc)
            assert post_summary._overlaps_unverified(body, (0, body.rfind("本人")), held)
            assert not post_summary._overlaps_unverified(body, (body.rfind("合成薬B"), len(body)), held)
            assert all("unverified" not in item for item in items)
    for tail in ("服用しました。連絡をお願いします。", "服用中です。配達時間を確認してください。"):
        body = "本人は本日合成薬Aを" + tail
        item = {"name": "合成薬A", "evidence": body}
        assert structured_view.med_in_patient_scope(item, (body, None, "patient"))
        assert not post_summary._unverified_quotes(body, {"meds": [item]})


def test_obligation_wish_and_condition_cannot_change_the_medication_list():
    import rollup_builder

    taken = _rollup_med(1, "服用しています。")
    # The existing timeline keeps explicit conditional wording in the plan
    # bucket. Neither that bucket nor an unconfirmed request is a dose taken.
    for tail, target in (("服用しないといけません。", "unknown"), ("飲まなければならない。", "plan"),
                         ("服用しないでください。", "unknown"), ("服用したくないです。", "unknown"),
                         ("服用しない場合は連絡。", "plan")):
        uncertain = _rollup_med(2, tail)
        for order in permutations([taken, uncertain]):
            groups, current, unverified = _rollup_groups(order)
            assert not groups["conflict"] and groups["current"] == [taken["id"]], tail
            assert groups[target] == [uncertain["id"]], tail
            rows = {fid: key for key, ids in groups.items() for fid in ids}
            planned = rollup_builder._medication_rows(order, rows, "planned", 10)
            assert (len(current), len(unverified), len(planned)) == (
                (1, 1, 0) if target == "unknown" else (1, 0, 1))


def test_completed_dose_still_disputes_current_dose_with_a_following_clause():
    actual = _dose(1, "5mg", "服用中です")
    for predicate in ("服用しました", "服用した後に眠気があります", "内服したので残薬は3錠です",
                      "使用したところ発赤があります", "投与したため経過を観察しています",
                      "服用したと報告がありました", "服用したが眠気はありません",
                      "服用しました。受診が必要です", "服用したので受診しないといけません",
                      "服用しないと話した", "服用しないので連絡した",
                      "服用しないで過ごした", "服用しないで良かった", "服用しないでよかった"):
        taken = _dose(2, "10mg", predicate)
        for order in permutations([actual, taken]):
            groups = state.project(order)["groups"]
            assert groups["conflict"] == [f["id"] for f in order], predicate
            assert not groups["current"] and not groups["unknown"]
