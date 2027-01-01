"""持続投与の指示版・ポンプ残量・交換予定と麻薬の残数・回収を突合する契約（#2073）。

指示の適用時刻・薬剤構成・濃度と単位・設定履歴・実測時刻・休止と再開・交換実績・PCAの
操作と実投与を分離する。確認済みの条件と検証された計算だけで交換目安と必要な準備を提示し、
前提・根拠・不確実性を表示する。変動量や設定が不明なら保留とし、麻薬の残数・回収実績は
照合参照だけで正式台帳を自動更新しない。機器制御・投与指示・用量や処方の提案・不明な
追加投与の推測はしない。
"""
from __future__ import annotations

# 分離する事実。操作と実投与を混ぜない。
FACT_KINDS = ("instruction_applied_at", "drug_composition", "concentration", "setting_history",
              "measured_at", "pause", "resume", "exchange_record", "pca_operation", "actual_dose")


def separate_facts(entries):
    """種別ごとに分ける。PCAの操作は実投与にしない。"""
    out = {}
    for entry in entries or ():
        kind = entry.get("kind") if isinstance(entry, dict) else None
        if kind in FACT_KINDS:
            out.setdefault(kind, []).append(entry)
    return out


def exchange_estimate(settings, *, calculator_verified):
    """交換目安。確認済みの条件と検証された計算だけ。前提・根拠・不確実性を返す。

    変動量や設定が不明なら保留（hold）。"""
    if calculator_verified is not True:
        return {"state": "hold", "reason": "calculator_unverified"}
    if not isinstance(settings, dict):
        return {"state": "hold", "reason": "settings_unknown"}
    if type(settings.get("rate")) not in (int, float) or type(settings.get("volume")) not in (int, float):
        return {"state": "hold", "reason": "settings_unknown"}  # 不明なら保留
    if settings.get("confirmed") is not True:
        return {"state": "hold", "reason": "unconfirmed"}
    rate = settings["rate"]
    if rate <= 0:
        return {"state": "hold", "reason": "settings_unknown"}
    hours = settings["volume"] / rate
    return {"state": "estimate", "hours": hours,
            "basis": {"rate": rate, "volume": settings["volume"]},
            "uncertainty": settings.get("uncertainty")}


def narcotics_reference_only():
    """麻薬の残数・回収実績は照合参照だけ。正式台帳の自動更新をしない明示。"""
    return {"reference_only": True, "ledger_auto_update": False}


def no_device_control_or_dosing():
    """機器制御・投与指示・用量や処方の提案・不明な追加投与の推測をしない明示。"""
    return True
