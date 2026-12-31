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
