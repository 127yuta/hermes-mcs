"""#2057 介入の連鎖の検証。合成のイベントだけを使う。"""
import intervention_chain as ic


def test_events_stay_separate_on_one_timeline():
    events = [
        ic.event("first_actual_use", 3.0, drug="薬A", version="v1"),
        ic.event("prescription_change", 1.0, drug="薬A", version="v1"),
        ic.event("dispensed", 2.0, drug="薬A", version="v1"),
        ic.event("observation", 4.0, drug="薬A", version="v1"),
    ]
    tl = ic.timeline(events)
    assert [e["kind"] for e in tl] == ["prescription_change", "dispensed", "first_actual_use", "observation"]
    # 処方日(1.0)と実使用日(3.0)が違う場合は両方示される


def test_only_confirmed_start_points_are_selectable():
    events = [
        ic.event("prescription_change", 1.0, confirmed=True),
        ic.event("first_actual_use", 3.0, confirmed=False),  # 本人未確認
    ]
    points = ic.selectable_start_points(events)
    assert "prescribed" in points and "first_actual_use" not in points


def test_observation_window_follows_the_chosen_start():
    events = [
        ic.event("prescription_change", 1.0),
        ic.event("observation", 0.5),   # 開始前の観察（症状先行）
        ic.event("observation", 2.0),
        ic.event("patient_experience", 3.0),
    ]
    out = ic.observation_window(events, "prescribed")
    assert out["start"] == 1.0 and len(out["observations"]) == 2  # 開始前は入らない
    assert ic.observation_window(events, "first_actual_use")["start"] is None


def test_postponement_never_erases_re_evaluation():
    re = {"due": 100.0, "cancelled": False}
    out = ic.reevaluation_after_postponement(re, postponed=True)
    assert out["cancelled"] is False and out["due"] == 100.0  # 翌月評価を当月実績に混ぜない
    assert ic.reevaluation_after_postponement(None, postponed=True) is None


def test_no_causal_assertion_and_no_unconfirmed_completion():
    assert ic.assert_no_causality() is True
    assert ic.completion_allowed(ic.event("implementation", 1.0, confirmed=False)) is False
    assert ic.completion_allowed(ic.event("implementation", 1.0, confirmed=True)) is True


def test_invalid_events_are_rejected():
    for bad in (("bogus", 1.0), ("observation", "not-a-time")):
        try:
            ic.event(*bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


def test_chain_key_links_drug_and_version_separately():
    a = ic.event("implementation", 1.0, drug="薬A", version="v1")
    b = ic.event("implementation", 2.0, drug="薬A", version="v2")
    assert ic.chain_key(a) != ic.chain_key(b)  # 版の違う反映は別キー
