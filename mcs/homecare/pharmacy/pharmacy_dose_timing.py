"""服薬時点の集中度（#578）。

用法（usage）の文字列から服用時点を規則で読み、施設・ユニットごとに時点ごとの入居者の数と薬の行の数を
集計する。読めない行は「読めなかった」として数え、推定で埋めない。「朝だけ」「夕だけ」「朝夕」で
1日1回の薬が多い入居者を昼へまとめる検討の候補として並べるが、根拠は服用時点の数だけ——
薬の性質の判断は薬剤師が行う。候補の行に「薬学的な判断は含みません」と明記する。"""
from __future__ import annotations



def _plus_days(day, days):
    from datetime import date, timedelta
    return (date.fromisoformat(day) + timedelta(days=days - 1)).isoformat()

TIMEPOINTS = ("morning", "noon", "evening", "bedtime", "between_meals", "prn", "other")
TIMEPOINT_LABELS = {"morning": "朝", "noon": "昼", "evening": "夕", "bedtime": "眠前",
                    "between_meals": "食間", "prn": "頓用", "other": "その他"}

# 規則は明示的な言葉だけ。推定で埋めない——どれにも当たらない行は unreadable。
_RULES = (
    ("prn", ("頓用", "頓服", "疼痛時", "発作時", "必要時")),
    ("between_meals", ("食間",)),
    ("bedtime", ("眠前", "就寝前", "寝る前", "夕食後眠前")),
    ("noon", ("昼食後", "昼食前", "昼に", "昼、")),
    ("evening", ("夕食後", "夕食前", "夕に", "夕、")),
    ("morning", ("朝食後", "朝食前", "起床時", "朝に", "朝、")),
)
# 「毎食後」「1日3回」は朝・昼・夕の3時点、「朝夕」は朝と夕。
_EVERY_MEAL = ("毎食後", "毎食前", "1日3回")
_MORNING_EVENING = ("朝夕", "朝・夕", "1日2回")


def read_usage(usage):
    """用法の文字列から服用時点の集合を読む。読めなければ None（推定しない）。"""
    if not usage or not usage.strip():
        return None
    text = usage.strip()
    found = set()
    if any(word in text for word in _EVERY_MEAL):
        found.update(("morning", "noon", "evening"))
    if any(word in text for word in _MORNING_EVENING):
        found.update(("morning", "evening"))
    for point, words in _RULES:
        if any(word in text for word in words):
            found.add(point)
    # 「朝食後」だけの行で morning が入るのは規則どおり。何も読めなければ unreadable。
    if not found:
        return None
    return frozenset(found)


def daily_frequency(usage):
    """1日の回数を規則で読む。読めなければ None。"""
    if not usage:
        return None
    for mark, times in (("1日1回", 1), ("1日2回", 2), ("1日3回", 3), ("1日4回", 4)):
        if mark in usage:
            return times
    if "毎食" in usage:
        return 3
    return None


def concentration(db, facility_id=None, *, today):
    """施設・ユニットごとの時点の集計と、昼への集約の検討の候補。

    今日現在カバーする処方（発行日+日数が今日以降）の行だけを見る。日数のない行は
    終わりが分からないので対象にしない。入居は台帳の入居の期間が今日現在開いている患者。"""
    lines = [row for row in db.execute(
        "SELECT l.prescription_id, l.drug_name, l.usage, l.days, p.patient_id, p.issued_on"
        " FROM pharmacy_prescription_lines l"
        " JOIN pharmacy_prescriptions p ON p.prescription_id = l.prescription_id").fetchall()
        if row["days"] and row["issued_on"] <= today <= _plus_days(row["issued_on"], row["days"])]
    residencies = db.execute(
        "SELECT patient_id, facility_id, unit_id FROM patient_residencies WHERE ended_on IS NULL").fetchall()
    home = {row["patient_id"]: row for row in residencies}
    names = {row["unit_id"]: row["name"] for row in db.execute("SELECT unit_id, name FROM facility_units")}
    per_unit = {}
    unreadable = {}
    per_patient = {}
    for line in lines:
        place = home.get(line["patient_id"])
        if place is None or (facility_id is not None and place["facility_id"] != facility_id):
            continue
        key = (place["facility_id"], place["unit_id"] or 0)
        points = read_usage(line["usage"])
        if points is None:
            unreadable.setdefault(key, set()).add(line["patient_id"])
            continue
        entry = per_unit.setdefault(key, {point: {"patients": set(), "lines": 0} for point in TIMEPOINTS})
        for point in points:
            entry[point]["patients"].add(line["patient_id"])
            entry[point]["lines"] += 1
        patient = per_patient.setdefault((key, line["patient_id"]), {"points": set(), "once_daily": 0, "lines": 0})
        patient["points"].update(points)
        patient["lines"] += 1
        if daily_frequency(line["usage"]) == 1:
            patient["once_daily"] += 1
    units = []
    for (fac_id, unit_id), entry in sorted(per_unit.items()):
        units.append({"facility_id": fac_id, "unit_id": unit_id or None, "unit_name": names.get(unit_id, ""),
                      "timepoints": {point: {"patients": len(bucket["patients"]), "lines": bucket["lines"]}
                                     for point, bucket in entry.items() if bucket["lines"]},
                      "unreadable_patients": len(unreadable.get((fac_id, unit_id), set()))})
    candidates = []
    for (key, patient_id), patient in sorted(per_patient.items()):
        simple = patient["points"] <= {"morning", "evening"} and patient["points"]
        if simple and patient["once_daily"] >= 2:
            candidates.append({"patient_id": patient_id, "facility_id": key[0], "unit_id": key[1] or None,
                               "timepoints": sorted(patient["points"]), "once_daily_lines": patient["once_daily"],
                               "total_lines": patient["lines"],
                               "note": "服用時点の数だけを根拠にした候補です。薬学的な判断は含みません。"})
    return {"units": units, "candidates": candidates,
            "note": "読めなかった用法は推定で埋めていません。昼への集約の判断は薬剤師が行います。"}
