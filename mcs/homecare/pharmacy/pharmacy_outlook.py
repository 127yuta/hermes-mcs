"""薬局の見込み日: 患者の一覧に並べる、次回処方の見込み・薬が切れる見込み・直近の処方日（#625）。

一覧へは日付だけを返し、薬剤名・処方元・補正の理由は返さない。次の訪問との前後は pharmacy_notices の規則が決める。
1人の月のカレンダー（#628）には、同じ計算の日付を処方元の名前と一緒に返す。"""
from __future__ import annotations

import json

import pharmacy_expected as expected
import pharmacy_notices as notices
from pharmacy_prescriptions import EFFECTIVE


def _row(patient, kind, dates, adjusted="", date=None, **marks):
    return {"patient_id": patient, "kind": kind, "date": date or min(dates), "more": len(dates) - 1,
            "adjusted": adjusted, **marks}


def _others(width, issued, correction=None):
    """The sources whose supply still counts beside the leading one: the corrected source, else the calculation's.

    A correction names its source's newest prescription, which need not be the one its longest supply came from.
    A course already over by the newest issue day is followed by that prescription, not overdue."""
    lead = correction["source_key"] if correction else next(
        item["key"] for item in width["by_source"]
        if item["basis"]["prescription_id"] == width["basis"]["prescription_id"])
    return [item for item in width["by_source"] if item["key"] != lead and item["expected"] > issued]


def _next(patient, width, issued):
    """The nearest next-prescription date; a live pharmacist's correction leads whatever else is counted."""
    lead = expected.leading_date(width)
    if not lead:
        return []
    correction = width.get("human_adjustment")
    dates = [lead, *(item["expected"] for item in _others(width, issued, correction))]
    if correction:
        return [_row(patient, "pharmacy.rx_expected", dates, "薬剤師が補正", lead)]
    bent = min(dates) == lead != width["expected"]
    return [_row(patient, "pharmacy.rx_expected", dates, "傾向で補正" if bent else "")]


def _runout(patient, width, issued, noticed):
    """The first day a supply can be out, never later than the date the notice about it names."""
    dates, adjusted = [], ""
    if width and (first := width["first_runout"]):
        dates = [first["date"]]
        if first.get("human_adjustment"):  # it answers for every source
            adjusted = "薬剤師が補正"
        else:
            dates += [day for item in _others(width, issued)
                      if (day := item["basis"]["first_runout"]["date"]) > issued]
    if noticed and (not dates or noticed < min(dates)):
        dates, adjusted = [noticed, *dates], ""
    return [_row(patient, "pharmacy.runout", dates, adjusted, **({"mark": "次の訪問より前"} if noticed else {}))] if dates else []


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
    for patient, width in expected.expected_with_width_many(db, last).items():
        issued = width["basis"]["issued_on"] if width and width["basis"] else last[patient]
        out += _next(patient, width, issued) if width else []
        out += _runout(patient, width, issued, noticed.get(patient))
        out.append(_row(patient, "pharmacy.rx_last", [last[patient]], recorded=True))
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


def _corrected_marks(sources):
    """Each source's own correction, beside the calculated day it replaced."""
    out = []
    for source in sources:
        for which, date in source["dates"].items():
            if correction := date["correction"]:
                out.append(_forecast(which, correction["adjusted_on"], source["institution"], "corrected"))
                if date["calculated"] not in (None, correction["adjusted_on"]):
                    out.append(_forecast(which, date["calculated"], source["institution"], "calculated"))
    return out


def _counted_marks(width, issued, sources, noticed):
    """The dates no pharmacist corrected, chosen as the patient list chooses them."""
    out, basis = [], width["basis"]
    corrected = {which: {source["key"] for source in sources if source["dates"][which]["correction"]}
                 for which in _FORECASTS}
    lead = None
    if width["expected"] and not width.get("human_adjustment"):
        lead, date = basis["prescription_id"], expected.leading_date(width)
        bent = date != width["expected"]
        out.append(_forecast("next", date, basis["institution"], "傾向で補正" if bent else ""))
        if bent:
            out.append(_forecast("next", width["expected"], basis["institution"], "calculated"))
    out += [_forecast("next", item["expected"], item["institution"]) for item in _others(width, issued, lead)
            if item["key"] not in corrected["next"]]
    first = width["first_runout"]
    if first and not first.get("human_adjustment"):
        out.append(_forecast("runout", first["date"], first["institution"]))
        out += [_forecast("runout", other["date"], item["institution"])
                for item in _others(width, issued, basis["prescription_id"])
                if (other := item["basis"]["first_runout"])["date"] > issued]
    if noticed and (not first or noticed < min([first["date"], *(row["date"] for row in out
                                                                 if row["kind"] == "pharmacy.runout")])):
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
    width = expected.expected_with_width(db, patient_id)
    if width:
        sources = expected.correctable(db, patient_id)
        latest = width["basis"]["issued_on"] if width["basis"] else issued[-1]["date"]
        noticed = _noticed(db, today, [patient_id]).get(patient_id)
        out += _corrected_marks(sources) + _counted_marks(width, latest, sources, noticed)
    return [row for row in out if start <= row["date"] <= end]
