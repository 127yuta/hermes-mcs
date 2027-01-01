"""#2052 患者情報のローカル限定：送出直前と再開時の共通判定。

施設が inference.local_only を明示したとき、提供元キー・経路・対象範囲の設定が揃っていても
外部推論へ送らないこと、既存の予約が外部送信へ再開されないこと、未限定の構成を無断移行
しないことを合成入力だけで確かめる。"""
import pytest

import cloud_mode
import cloud_policy
import inference_boundary
import cloud_send_admission


def restricted(**cloud):
    return {"inference": {"local_only": True},
            "cloud_llm": {"mode": "on", "project_ids": [1], **cloud}}


def open_cfg(**cloud):
    return {"cloud_llm": {"mode": "on", "project_ids": [1], **cloud}}


def test_the_restriction_is_read_only_from_an_explicit_true():
    assert inference_boundary.local_only({"inference": {"local_only": True}})
    # 無断移行しない: 未設定・false・オブジェクトでない値は限定にならない
    for cfg in ({}, {"inference": {}}, {"inference": {"local_only": False}},
                {"inference": {"local_only": "true"}}, {"inference": None}, {"inference": 1}, None, []):
        assert not inference_boundary.local_only(cfg)


def test_no_route_opens_for_a_restricted_facility_even_with_every_permission():
    cfg = restricted()
    for route in ("patient_context", "homecare", "reextract", "semantic_backlog"):
        assert not cloud_policy.route_open(route, cfg)
    assert not cloud_policy.semantic_summary_route_open(cfg)
    assert not cloud_policy.eligible(cfg, "patient_context", 1)


def test_unrestricted_configurations_keep_their_routes():
    cfg = open_cfg()
    assert cloud_policy.route_open("patient_context", cfg)
    assert cloud_policy.eligible(cfg, "patient_context", 1)


def test_the_unit_mode_stops_as_local_only_and_goes_local():
    mode, reason = cloud_mode.cloud_route_mode(None, restricted(), "patient_context", 1)
    assert (mode, reason) == ("off", "local_only")
    # 確定的な停止: 待つのではなくローカルへ進む（分類表の契約どおり）
    verdict = cloud_send_admission.PRE_SEND_VERDICTS["local_only"]
    assert verdict == ("local", "local")


def test_an_unrestricted_unit_reports_no_local_only_reason():
    mode, _ = cloud_mode.cloud_route_mode(None, open_cfg(), "patient_context", 1)
    assert mode != "off" or cloud_mode.cloud_off_reason(None, open_cfg(), "patient_context", 1) != "local_only"


def test_a_stored_unit_never_resumes_into_an_external_send():
    # 再開時の共通判定: 限定を宣言した施設では既存の予約も対象範囲を外れる。
    # 予約は未送信として精算され、重複実行されない（guard の既存契約）。
    assert cloud_policy.scope_revoked(restricted(), "patient_context", 1)
    # 限定のない同じ構成では対象範囲は生きている
    assert not cloud_policy.scope_revoked(open_cfg(), "patient_context", 1)


def test_malformed_inference_blocks_are_config_errors_not_silent_choices():
    import mcs_config
    errors, _ = mcs_config.validate_config({"inference": 1})
    assert any("inference" in e for e in errors)
    errors, _ = mcs_config.validate_config({"inference": {"local_only": "yes"}})
    assert any("local_only" in e for e in errors)
    # true は受理され、収集などほかの設定へ影響しない
    errors, _ = mcs_config.validate_config({"inference": {"local_only": True}})
    assert not any("inference" in e for e in errors)


def test_every_named_use_falls_back_to_manual_input_with_the_reason():
    for use in inference_boundary.uses():
        text = inference_boundary.manual_path(use)
        assert "inference.local_only" in text and "手入力" in text
    with pytest.raises(AssertionError):
        inference_boundary.manual_path("undeclared_use")


def test_normal_collection_is_not_inference():
    # MCS の正規収集は推論ではない: 限定の有無で収集の設定検証は変わらない
    import mcs_config
    with_block, _ = mcs_config.validate_config({"inference": {"local_only": True}, "projects": {"1": {"name": "合成"}}})
    without, _ = mcs_config.validate_config({"projects": {"1": {"name": "合成"}}})
    assert [e for e in with_block if "inference" not in e] == without
