"""同じユニットで同じ種類の報告が重なったら施設単位の1件として数える横の集計（#574）。

入力は抽出済みの症状・出来事の構造と、入居者とユニットの対応。このモジュールは推論を呼ばない。
数え方: 主語が本人・否定でない・status が new/ongoing の症状と fall の出来事を、
入居者ごと・区分ごとに窓の中で1人1回と数える。同じ入居者の繰り返しは1人。
条件: 同じユニットで窓の中に同じ区分の報告がある入居者が N 人以上（既定3、設定で変える）。
ユニットの決まらない入居者は施設単位で数える。入居者ごとのシグナルを人数分出すことはしない。"""
from __future__ import annotations

from datetime import timedelta

CATEGORIES = {
    "発熱": ("発熱", "熱"),
    "消化器の症状": ("嘔吐", "下痢", "吐き気", "腹痛"),
    "呼吸器の症状": ("咳", "痰", "息苦しさ"),
    "皮膚の症状": ("発疹", "かゆみ"),
    "転倒": ("転倒",),
    "食事量の低下": ("食事量", "食欲"),
}
DEFAULT_MIN_PATIENTS = 3  # 窓は既定3日（72時間）。ユニットの人数が少ない場合の下限は実証先で決める


def classify(text):
    """症状の文字を固定の少数の区分に分ける。どれにも合わないものは None（集計に入れない）。"""
    if not text:
        return None
    for category, words in CATEGORIES.items():
        if any(w in text for w in words):
            return category
    return None


def clusters(symptom_rows, event_rows, residency, today, window_days=3, min_patients=DEFAULT_MIN_PATIENTS):
    """symptom_rows: [{patient_id, text, negated, status, subject, day}]。
    event_rows: [{patient_id, kind, day}]（fall のみ数える）。
    residency: {patient_id: {"facility_id":..., "unit_id":... or None}}。
    返り値は施設・ユニットごとの集まり。閾値に届かないものは出さない。"""
    start = today - timedelta(days=window_days - 1)
    hits = {}  # (facility, unit, category) -> {patient_id}
    for row in symptom_rows:
        if row.get("subject") != "self" or row.get("negated") or row.get("status") not in ("new", "ongoing"):
            continue
        day = row.get("day")
        if day is None or day < start or day > today:
            continue
        category = classify(row.get("text"))
        if category is None or row["patient_id"] not in residency:
            continue
        home = residency[row["patient_id"]]
        key = (home["facility_id"], home.get("unit_id"), category)
        hits.setdefault(key, set()).add(row["patient_id"])
    for row in event_rows:
        if row.get("kind") != "fall":
            continue
        day = row.get("day")
        if day is None or day < start or day > today or row["patient_id"] not in residency:
            continue
        home = residency[row["patient_id"]]
        key = (home["facility_id"], home.get("unit_id"), "転倒")
        hits.setdefault(key, set()).add(row["patient_id"])

    out = []
    for (facility, unit, category), patients in sorted(hits.items(), key=lambda kv: str(kv[0])):
        if len(patients) < min_patients:
            continue
        out.append({"facility_id": facility, "unit_id": unit, "category": category,
                    "patient_count": len(patients), "window_days": window_days,
                    "wording": f"{category}の報告が{len(patients)}人にあります",
                    "note": "入居者ごとの報告を人数分出すのではなく、施設・ユニットの1件として数えています。"
                            "患者の名前はこの集計には出しません。"})
    return {"items": out,
            "note": "数え上げは台帳の記録からの計算で、集団の発生の確定ではありません。"
                    "ユニットの決まらない入居者は施設の単位で数えています。"}
