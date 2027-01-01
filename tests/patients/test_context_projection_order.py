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
