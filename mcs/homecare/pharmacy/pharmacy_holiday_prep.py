"""休みの前のまとめ: 休みの間に見込み日が来る患者と、前倒しで要る処方・訪問（#685）。

規則だけで出し、推論は使わない。見込み日は #624/#714 の読取り。前倒しの依頼は人が行う。
見込み日を計算できない患者は黙って除かず、人数と名前を別に返す。"""

import datetime

from homecare_visits import CARE_VISITS
import pharmacy_expected as expected
from pharmacy_prescriptions import EFFECTIVE


def _row(patient_id, name, expectation):
    row = {"patient_id": patient_id, "name": name, "expected": expectation["expected"],
           "adjusted": expectation.get("adjusted"), "label": expectation.get("label", ""),
           "pairs": expectation.get("pairs"), "basis": expectation.get("basis"),
           "first_runout": expectation.get("first_runout")}
    # Keep the calculated basis of either correction, without the patient record's free-text reason.
    first = row["first_runout"]
    if first and first.get("human_adjustment"):
        row["first_runout"] = {**first, "human_adjustment": {"calculated": first["human_adjustment"]["calculated"]}}
    if correction := expectation.get("human_adjustment"):
        row["human_adjustment"] = {"calculated": correction["calculated"]}
    return row


def _expectations(db):
    """Active patients with an effective prescription: computed rows, uncomputable patients, and the source readings.

    The expectations are read for every patient in a constant number of queries: asking over 300 patients
    costs no more queries than asking over 50 (#624). A patient without any effective prescription has
    nothing to expect and is in neither list."""
    with_rx = {row[0] for row in db.execute(f"SELECT DISTINCT patient_id FROM pharmacy_prescriptions WHERE {EFFECTIVE}")}
    active = [(row["patient_id"], row["name"]) for row in db.execute(
        "SELECT patient_id,name FROM patients WHERE status='active' ORDER BY patient_id")
        if row["patient_id"] in with_rx]
    expectations = expected.reception_many(db, [patient_id for patient_id, _name in active])
    sources = {}
    computed, uncomputable = [], []
    for patient_id, name in active:
        expectation, sources[patient_id, name] = expectations[patient_id]
        if expectation is None or expected.leading_date(expectation) is None:
            uncomputable.append({"patient_id": patient_id, "name": name})
        else:
            computed.append(_row(patient_id, name, expectation))
    return computed, uncomputable, sources


def _due_rows(patient, computed, readings):
    """行ごとの見込みと処方元ごとの次回見込みを、判定対象の行だけに投影する。"""
    return [*computed, *(_row(*patient, item["reading"]) for item in expected.standing_dates(readings, "next"))]


def _first_inside(rows, start, end):
    """両端を含む期間内の最早日だけを選ぶ。期間外の行は後続判定へ渡さない。"""
    return min((item for item in rows if start <= expected.leading_date(item) <= end),
               key=expected.leading_date, default=None)


def _due_patients(computed, sources, start, end):
    """DBや訪問取得から切り離して、患者ごとの期間内判定だけを行う。"""
    own = {row["patient_id"]: [row] for row in computed}
    return [due for patient, readings in sources.items()
            if (due := _first_inside(_due_rows(patient, own.get(patient[0], ()), readings), start, end))]


def due_during(db, start, end):
    """Patients with an expected next prescription date, of any source, inside the holiday period start〜end.

    Each row carries the expectation (with the width when known) and the patient's planned visits in the period
    so the office can ask for the prescription early and finish the delivery before the holiday. Patients whose
    prescriptions give no computable date are returned apart as `uncomputable`, never dropped silently; one whose
    newest prescription gives none is there too, beside the date of another source."""
    computed, uncomputable, sources = _expectations(db)
    inside = _due_patients(computed, sources, start, end)
    # The planned visits of every listed patient in one read, however many patients are listed (#624):
    # grouping in Python keeps the query count independent of the patient count.
    visits_by_patient = {row["patient_id"]: [] for row in inside}
    if inside:
        marks = ",".join("?" * len(inside))
        for visit in db.execute(
                f"SELECT visit_id,patient_id,visit_date,start_time,status FROM {CARE_VISITS} WHERE patient_id IN ({marks}) "
                "AND visit_date>=? AND visit_date<=? AND status='planned' ORDER BY visit_date, start_time",
                (*visits_by_patient.keys(), start, end)):
            visits_by_patient[visit["patient_id"]].append(
                {"visit_id": visit["visit_id"], "visit_date": visit["visit_date"],
                 "start_time": visit["start_time"], "status": visit["status"]})
    out = [{**row, "visits_in_period": visits_by_patient[row["patient_id"]]} for row in inside]
    out.sort(key=expected.leading_date)
    return {"start": start, "end": end, "patients": out, "uncomputable": uncomputable}


def overdue(db, today):
    """Patients whose expected next prescription date is already before today, oldest first.

    The same expectation as due_during; a newer prescription would have moved it, so these have none registered.
    Patients whose prescriptions give no computable date are returned apart as `uncomputable`, as in due_during."""
    computed, uncomputable, by_patient = _expectations(db)
    sources = [{**_row(*patient, reading), "source": reading["source"]}
               for patient, readings in by_patient.items() for reading in readings if reading["expected"]]
    start = datetime.date.fromisoformat(today)

    def past(items):
        late = [row for row in items if expected.leading_date(row) < today]
        return [{**row, "days_past": (start - datetime.date.fromisoformat(expected.leading_date(row))).days}
                for row in sorted(late, key=lambda item: (expected.leading_date(item), item["patient_id"]))]

    upcoming = [row for row in sources if 0 <= (datetime.date.fromisoformat(expected.leading_date(row)) - start).days <= 14]
    upcoming.sort(key=lambda row: (expected.leading_date(row), row["patient_id"]))
    return {"today": today, "patients": past(computed), "uncomputable": uncomputable,
            "upcoming": upcoming, "past_by_source": past(sources)}
