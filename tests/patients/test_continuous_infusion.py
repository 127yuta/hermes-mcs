"""#2073 持続投与の突合の検証。合成の設定だけを使う。"""
import continuous_infusion as ci


def test_operations_and_actual_doses_are_separate():
    entries = [{"kind": "pca_operation", "at": 1.0}, {"kind": "actual_dose", "at": 1.5}]
    out = ci.separate_facts(entries)
    assert len(out["pca_operation"]) == 1 and len(out["actual_dose"]) == 1  # 混ぜない


def test_estimate_requires_verified_calculator_and_confirmed_settings():
    settings = {"rate": 2.0, "volume": 48.0, "confirmed": True}
    out = ci.exchange_estimate(settings, calculator_verified=True)
    assert out["state"] == "estimate" and out["hours"] == 24.0
    assert out["basis"] == {"rate": 2.0, "volume": 48.0}  # 根拠を示す
    assert ci.exchange_estimate(settings, calculator_verified=False)["state"] == "hold"
    assert ci.exchange_estimate({"rate": 2.0, "volume": 48.0}, calculator_verified=True)["reason"] == "unconfirmed"


def test_unknown_settings_are_hold_not_guessed():
    assert ci.exchange_estimate({"rate": None}, calculator_verified=True)["reason"] == "settings_unknown"
    assert ci.exchange_estimate({"volume": 10.0}, calculator_verified=True)["state"] == "hold"
    assert ci.exchange_estimate(None, calculator_verified=True)["state"] == "hold"


def test_narcotics_are_reference_only_and_no_device_control():
    ref = ci.narcotics_reference_only()
    assert ref["reference_only"] is True and ref["ledger_auto_update"] is False
    assert ci.no_device_control_or_dosing() is True
