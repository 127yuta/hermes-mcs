"""薬局の見込み日: 患者の一覧に並べる、次回処方の見込み・薬が切れる見込み・直近の処方日（#625）。

日付だけを返し、薬剤名・処方元・補正の理由は返さない。次の訪問との前後は pharmacy_notices の規則が決める。"""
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


def rows(db, patient_ids, today):
    """The dates of the given patients, in a number of queries that does not depend on how many there are."""
    last = dict(db.execute(
        f"SELECT patient_id,max(issued_on) FROM pharmacy_prescriptions WHERE {EFFECTIVE} "
        "AND patient_id IN (SELECT value FROM json_each(?)) GROUP BY patient_id", (json.dumps(patient_ids),)).fetchall())
    noticed = {}
    for notice in notices.rows(db, today):
        if notice["rule"] == notices.RUNOUT:
            patient = notice["patient_id"]
            noticed[patient] = min(notice["due"], noticed.get(patient, notice["due"]))
    out = []
    for patient, width in expected.expected_with_width_many(db, last).items():
        issued = width["basis"]["issued_on"] if width and width["basis"] else last[patient]
        out += _next(patient, width, issued) if width else []
        out += _runout(patient, width, issued, noticed.get(patient))
        out.append(_row(patient, "pharmacy.rx_last", [last[patient]], recorded=True))
    return out
