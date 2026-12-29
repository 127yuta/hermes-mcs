"""薬局の見込み日: 患者の一覧に並べる、次回処方の見込み・薬が切れる見込み・直近の処方日（#625）。

一覧へは日付だけを返し、薬剤名・処方元・補正の理由は返さない。次の訪問との前後は pharmacy_notices の規則が決める。
1人の月のカレンダー（#628）には、同じ計算の日付を処方元の名前と一緒に返す。"""
from __future__ import annotations

import json

import pharmacy_expected as expected
import pharmacy_notices as notices
from pharmacy_prescriptions import EFFECTIVE


def _row(patient, kind, dates, date, adjusted="", **marks):
    return {"patient_id": patient, "kind": kind, "date": date, "more": len(dates) - 1, "adjusted": adjusted, **marks}


def _next(patient, readings):
    """The nearest next-prescription date; a live pharmacist's correction leads whatever else is counted."""
    dates = expected.standing_dates(readings, "next")
    if not dates:
        return []
    lead = min(dates, key=lambda item: (not item["corrected"], item["date"]))
    how = "薬剤師が補正" if lead["corrected"] else "傾向で補正" if lead["date"] != lead["calculated"] else ""
    return [_row(patient, "pharmacy.rx_expected", dates, lead["date"], how)]


def _runout(patient, readings, noticed):
    """The first day a supply can be out, never later than the date the notice about it names."""
    dates = expected.standing_dates(readings, "runout")
    if noticed and all(noticed < item["date"] for item in dates):
        dates.append({"date": noticed, "corrected": False})
    if not dates:
        return []
    lead = min(dates, key=lambda item: (item["date"], not item["corrected"]))
    return [_row(patient, "pharmacy.runout", dates, lead["date"], "薬剤師が補正" if lead["corrected"] else "",
                 **({"mark": "次の訪問より前"} if noticed else {}))]


def _noticed(db, today, patient_ids):
    """The earliest date the notice about a runout names, per given patient."""
    noticed = {}
    for notice in notices.runout_rows(db, today, patient_ids):
        patient = notice["patient_id"]
        noticed[patient] = min(notice["due"], noticed.get(patient, notice["due"]))
    return noticed


def rows(db, patient_ids, today):
    """The dates of the given patients, in a number of queries that does not depend on how many there are."""
    last = dict(db.execute(
        f"SELECT patient_id,max(issued_on) FROM pharmacy_prescriptions WHERE {EFFECTIVE} "
        "AND patient_id IN (SELECT value FROM json_each(?)) GROUP BY patient_id", (json.dumps(patient_ids),)).fetchall())
    noticed = _noticed(db, today, patient_ids)
    out = []
    for patient, (_whole, readings) in expected.reception_many(db, last).items():
        out += _next(patient, readings) + _runout(patient, readings, noticed.get(patient))
        out.append(_row(patient, "pharmacy.rx_last", [last[patient]], last[patient], recorded=True))
    return out


_FORECASTS = {"next": ("pharmacy.rx_expected", "見", "次回処方の見込み", "次回処方の計算日"),
              "runout": ("pharmacy.runout", "切", "薬が切れる見込み", "薬が切れる計算日")}


def _forecast(which, date, institution, how=""):
    """One forecast of the calendar; ``how`` is 'corrected', 'calculated' or the word said after the label."""
    kind, sign, label, calculated = _FORECASTS[which]
    if how == "corrected":
        sign, label = "補", f"{label}（薬剤師が補正）"
    elif how == "calculated":
        sign, label = "計", calculated
    elif how:
        label = f"{label}（{how}）"
    return {"date": date, "kind": kind, "sign": sign, "label": label, "detail": institution or "", "forecast": True}


def _marks(readings, noticed):
    """The dates the patient list counts, each corrected or bent one beside the calculated day it replaced."""
    out = []
    for which in _FORECASTS:
        for item in expected.standing_dates(readings, which):
            institution, moved = item["reading"]["source"]["institution"], item["date"] != item["calculated"]
            out.append(_forecast(which, item["date"], institution,
                                 "corrected" if item["corrected"] else "傾向で補正" if moved else ""))
            if moved and item["calculated"]:
                out.append(_forecast(which, item["calculated"], institution, "calculated"))
    if noticed and all(noticed < item["date"] for item in expected.standing_dates(readings, "runout")):
        out.append(_forecast("runout", noticed, ""))
    return out


def calendar(db, patient_id, start, end, today):
    """One patient's prescription days and forecasts from ``start`` to ``end``, the forecasts by the list's own rules."""
    issued = db.execute(
        "SELECT issued_on AS date,institution,prescription_kind FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND {EFFECTIVE} ORDER BY issued_on,prescription_id", (patient_id,)).fetchall()
    out = [{"date": row["date"], "kind": "pharmacy.rx_issued", "sign": "処",
            "label": "処方日（臨時）" if row["prescription_kind"] == "temporary" else "処方日",
            "detail": row["institution"] or "", "forecast": False} for row in issued]
    _whole, readings = expected.reception_many(db, [patient_id])[patient_id]
    out += _marks(readings, _noticed(db, today, [patient_id]).get(patient_id))
    return [row for row in out if start <= row["date"] <= end]
