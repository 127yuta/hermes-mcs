"""#1906 患者コンテキスト設定読取の一本化: 省略・旧設定のみ・新旧併存・明示停止・設定不正の診断。"""
import patient_context_refresh_state as state


def test_omitted_is_enabled_by_default():
    d = state.config_diagnosis({"extract": {}})
    assert d["source"] == "omitted"
    assert d["effective"] == {"enabled": True, "publication": True}
    assert not d["invalid"] and not d["stopped_explicitly"] and not d["legacy_stop_shadowed"]


def test_publication_false_generates_without_publication():
    d = state.config_diagnosis({"extract": {"patient_context": {"publication": False}}})
    assert d["source"] == "current"
    assert d["effective"] == {"enabled": True, "publication": False}


def test_string_true_and_unknown_keys_are_invalid():
    for bad in ({"enabled": "true"}, {"enabled": True, "unknown": True}, "yes", None):
        d = state.config_diagnosis({"extract": {"patient_context": bad}})
        assert d["invalid"], bad
        assert d["effective"] == {"enabled": False, "publication": False}, bad


def test_legacy_only_stop_is_diagnosed():
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"enabled": False}}})
    assert d["source"] == "legacy_only"
    assert d["stopped_explicitly"]
    assert d["effective"]["enabled"] is False


def test_legacy_stop_shadowed_by_empty_current():
    # 旧設定だけが停止の時に新しい空辞書があると、既定値で再有効化され停止の意思が見えなくなる。
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"enabled": False}, "patient_context": {}}})
    assert d["source"] == "both"
    assert d["legacy_stop_shadowed"]
    # 解決は従来どおり新しい辞書が勝つが、診断は停止意思の喪失を明示する。
    assert d["effective"]["enabled"] is True
    assert not d["stopped_explicitly"]


def test_both_prefers_current():
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"enabled": True},
                                            "patient_context": {"enabled": False}}})
    assert d["source"] == "both"
    assert d["effective"]["enabled"] is False
    assert d["stopped_explicitly"]


def test_options_matches_diagnosis_effective():
    for cfg in ({}, {"extract": {}}, {"extract": {"patient_context": {"enabled": False}}},
                {"extract": {"patient_context_nightly": {"publication": False}}},
                {"extract": {"patient_context": {"bogus": 1}}}):
        assert state.options(cfg) == state.config_diagnosis(cfg)["effective"]


# #2036 生成停止と公開停止を別々に診断する側面表。省略・{}・片側false・両側false・明示true・不正型。
def test_aspects_separate_generation_and_publication():
    # 旧公開停止＋新空: 公開側だけ引継ぎなし（省略による既定値で上書き）。生成側は旧の指定なし。
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"publication": False}, "patient_context": {}}})
    pub, gen = d["aspects"]["publication"], d["aspects"]["enabled"]
    assert pub["legacy_stop_not_carried"] and pub["legacy_loss_reason"] == "new_omitted"
    assert pub["effective"] is True and not pub["explicitly_stopped"]
    assert not gen["legacy_stop_not_carried"] and gen["effective"] is True
    assert gen["source"] == "current" and pub["source"] == "current"


def test_aspects_legacy_generation_stop_with_new_publication_stop():
    # 旧生成停止＋新公開停止: 生成側だけ引継ぎなし（新は生成を省略）。公開側は新の明示停止。
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"enabled": False},
                                            "patient_context": {"publication": False}}})
    gen, pub = d["aspects"]["enabled"], d["aspects"]["publication"]
    assert gen["legacy_stop_not_carried"] and gen["legacy_loss_reason"] == "new_omitted"
    assert gen["effective"] is True
    assert not pub["legacy_stop_not_carried"]
    assert pub["explicitly_stopped"] and pub["effective"] is False


def test_aspects_same_stop_on_both_sides_loses_nothing():
    # 新旧で同じ停止なら引継ぎ漏れはない。
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"enabled": False},
                                            "patient_context": {"enabled": False}}})
    for aspect in d["aspects"].values():
        assert not aspect["legacy_stop_not_carried"], aspect
    assert d["aspects"]["enabled"]["explicitly_stopped"] and d["aspects"]["enabled"]["effective"] is False


def test_aspects_legacy_stop_with_new_explicit_true_reports_the_difference():
    # 旧停止＋新明示trueは意図を推測せず、指定の差として返す。
    d = state.config_diagnosis({"extract": {"patient_context_nightly": {"publication": False},
                                            "patient_context": {"publication": True}}})
    pub = d["aspects"]["publication"]
    assert pub["legacy_stop_not_carried"] and pub["legacy_loss_reason"] == "new_explicit_true"
    assert pub["explicitly_enabled"] and not pub["explicitly_stopped"]


def test_aspects_omitted_and_defaults():
    d = state.config_diagnosis({"extract": {}})
    for key in ("enabled", "publication"):
        aspect = d["aspects"][key]
        assert aspect["source"] == "default" and aspect["effective"] is True
        assert not aspect["explicitly_stopped"] and not aspect["legacy_stop_not_carried"]


def test_aspects_invalid_shape_stays_closed_without_guessing():
    d = state.config_diagnosis({"extract": {"patient_context": {"enabled": "true"},
                                            "patient_context_nightly": {"enabled": False}}})
    assert d["invalid"]
    for aspect in d["aspects"].values():
        assert aspect["effective"] is False
        # 不正なら引継ぎの成否を診断しない（値を推測しない）。
        assert not aspect["legacy_stop_not_carried"] and aspect["legacy_loss_reason"] is None


def test_aspects_do_not_change_options_resolution():
    # 診断の追加は解決を変えない: 代表表で options の戻りが従来の規則どおり。
    cases = [
        ({"extract": {}}, {"enabled": True, "publication": True}),
        ({"extract": {"patient_context": {"publication": False}}}, {"enabled": True, "publication": False}),
        ({"extract": {"patient_context_nightly": {"enabled": False}, "patient_context": {}}},
         {"enabled": True, "publication": True}),
        ({"extract": {"patient_context_nightly": {"enabled": False}}}, {"enabled": False, "publication": True}),
    ]
    for cfg, expected in cases:
        assert state.options(cfg) == expected, cfg
        # 診断は入力の設定を破壊しない。
    cfg = {"extract": {"patient_context_nightly": {"enabled": False}, "patient_context": {"publication": False}}}
    before = {"extract": {"patient_context_nightly": {"enabled": False}, "patient_context": {"publication": False}}}
    state.config_diagnosis(cfg)
    assert cfg == before
