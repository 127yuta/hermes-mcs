"""休みの前のまとめ: 休みの間に見込み日が来る患者と、前倒しで要る処方・訪問（#685）。

規則だけで出し、推論は使わない。見込み日は #624/#714 の読取り。前倒しの依頼は人が行う。
見込み日を計算できない患者は黙って除かず、人数と名前を別に返す。"""

import datetime

import pharmacy_expected as expected
from pharmacy_prescriptions import EFFECTIVE


def _basis(expectation):
    """The one date the screens lead with: the trend-adjusted day when the history gives one, else the calculation."""
    return expectation.get("adjusted") or expectation["expected"]


def _row(patient_id, name, expectation):
    return {"patient_id": patient_id, "name": name, "expected": expectation["expected"],
            "adjusted": expectation.get("adjusted"), "label": expectation.get("label", ""),
            "pairs": expectation.get("pairs"), "basis": expectation.get("basis")}


def _expectations(db):
    """Active patients with an effective prescription, split into (computed rows, uncomputable patients).

    A patient without any effective prescription has nothing to expect and is in neither list."""
    with_rx = {row[0] for row in db.execute(f"SELECT DISTINCT patient_id FROM pharmacy_prescriptions WHERE {EFFECTIVE}")}
    computed, uncomputable = [], []
    for patient_id, name in db.execute("SELECT patient_id,name FROM patients WHERE status='active' ORDER BY patient_id"):
        if patient_id not in with_rx:
            continue
        expectation = expected.expected_with_width(db, patient_id)
        if expectation is None:
            uncomputable.append({"patient_id": patient_id, "name": name})
        else:
            computed.append(_row(patient_id, name, expectation))
    return computed, uncomputable


def due_during(db, start, end):
    """Patients whose expected next prescription date falls inside the holiday period start〜end.

    Each row carries the expectation (with the width when known) and the patient's planned visits in the period
    so the office can ask for the prescription early and finish the delivery before the holiday. Patients whose
    prescriptions give no computable date are returned apart as `uncomputable`, never dropped silently."""
    computed, uncomputable = _expectations(db)
    out = []
    for row in computed:
        if start <= _basis(row) <= end:
            visits = [dict(visit) for visit in db.execute(
                "SELECT visit_id,visit_date,start_time,status FROM visits WHERE patient_id=? AND visit_date>=? "
                "AND visit_date<=? AND status='planned'", (row["patient_id"], start, end))]
            out.append({**row, "visits_in_period": visits})
    out.sort(key=_basis)
    return {"start": start, "end": end, "patients": out, "uncomputable": uncomputable}


def overdue(db, today):
    """Patients whose expected next prescription date is already before today, oldest first.

    The same expectation as due_during; a newer prescription would have moved it, so these have none registered.
    Patients whose prescriptions give no computable date are returned apart as `uncomputable`, as in due_during."""
    computed, uncomputable = _expectations(db)
    rows = []
    for row in computed:
        basis = _basis(row)
        if basis < today:
            days = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(basis)).days
            rows.append({**row, "days_past": days})
    rows.sort(key=lambda row: (_basis(row), row["patient_id"]))
    return {"today": today, "patients": rows, "uncomputable": uncomputable}
