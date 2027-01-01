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


def due_entries(patient, computed_row, readings):
    """One patient's expectation dates that still count, per kind and basis (#1838).

    ``kind`` is ``next`` or ``runout``. The entries are the patient-wide leading date, the patient-wide
    valid first runout, and every source's ``standing_dates`` of both kinds — never cut at the overall
    earliest day, so a short line running out inside the holiday is found even when the next prescription
    is after it. Corrected values lead and their pre-correction days never reappear; the pickup trend
    adjusts ``next`` only. A patient-wide runout day a pharmacist corrected carries no drug name: the
    human judgment replaced the calculation, so the line it was calculated from cannot own it. Witnessed
    leftovers and dispensing plans are never re-added here.
    """
    patient_id, name = patient
    entries = []
    # The patient-wide row carries shaped corrections without their identity; the same live correction leads the
    # owning source's raw reading with it, on the same day. The identity keys the duplicate detection, so a
    # corrected day of one source is one entry however many readings reflect it — while another source's day,
    # even the same day, stays.
    correction_ids = {}
    for reading in readings:
        if reading.get("human_adjustment"):
            correction_ids[("next", expected.leading_date(reading))] = reading["human_adjustment"]["adjustment_id"]
        first = reading.get("first_runout") or {}
        if first.get("human_adjustment"):
            correction_ids[("runout", first.get("date"))] = first["human_adjustment"]["adjustment_id"]

    def add(kind, date, basis, corrected, **detail):
        if date:
            entries.append({"patient_id": patient_id, "name": name, "kind": kind, "date": date,
                            "basis": basis, "corrected": corrected, **detail})

    if computed_row is not None:
        correction = computed_row.get("human_adjustment")
        add("next", expected.leading_date(computed_row), (computed_row.get("basis") or {}).get("prescription_id"),
            bool(correction), row=computed_row, scope="patient",
            adjustment=correction_ids.get(("next", expected.leading_date(computed_row))))
        first = computed_row.get("first_runout")
        if first and first.get("date"):
            correction = first.get("human_adjustment")
            corrected = bool(correction)
            shaped = {key: value for key, value in first.items() if not (corrected and key in ("drug_name", "position"))}
            add("runout", first["date"], first.get("prescription_id"), corrected, first=shaped, scope="patient",
                adjustment=correction_ids.get(("runout", first["date"])))
    for item in expected.standing_dates(readings, "next"):
        reading = item["reading"]
        correction = reading.get("human_adjustment")
        add("next", item["date"], (reading.get("basis") or {}).get("prescription_id"), item["corrected"],
            row=_row(patient_id, name, reading), reading=reading, scope="source",
            adjustment=(correction or {}).get("adjustment_id"),
            source={field: reading["source"][field] for field in ("prescription_id", "version", "institution", "department")})
    for item in expected.standing_dates(readings, "runout"):
        reading = item["reading"]
        first = reading.get("first_runout") or {}
        correction = first.get("human_adjustment")
        # The runout's own owner, never the arrival's: the two can be different prescriptions of one source.
        owner = reading.get("runout_source") or reading["source"]
        add("runout", item["date"], first.get("prescription_id"), item["corrected"], reading=reading, first=first,
            scope="source",
            adjustment=(correction or {}).get("adjustment_id"),
            source={field: owner[field] for field in ("prescription_id", "version", "institution", "department")})
    return entries


def dedupe_entries(entries):
    """Drop only exact duplicates of kind+date+basis. Same-day entries of another kind or source stay.

    The basis of a corrected day is the correction itself, never the calculation it replaced: the correction
    of one source is one judgment however many readings reflect it, so a patient-wide row and its own source
    collapse, while another source's day — even the same day — stays. The calculation's prescription keys an
    uncorrected day, because a corrected runout names no prescription at all."""
    seen = set()
    out = []
    for entry in entries:
        basis = ("correction", entry["adjustment"]) if entry.get("adjustment") is not None else (
            ("prescription", entry["basis"]) if entry["basis"] is not None else None)
        if basis is not None:
            key = (entry["kind"], entry["date"], basis)
            if key in seen:
                continue
            seen.add(key)
        out.append(entry)
    return out


def select_due(entries, start, end):
    """The entries inside the inclusive period start〜end, oldest first. Never cut at the overall earliest."""
    return sorted((entry for entry in entries if start <= entry["date"] <= end),
                  key=lambda entry: (entry["date"], entry["kind"], entry["patient_id"]))


def selection_for(db, start, end):
    """All in-range expectation entries of every active patient, on the same ``reception_many`` read.

    This is the extraction later screens publish; ``due_during`` keeps listing one row per patient until then."""
    computed, _uncomputable, sources = _expectations(db)
    # #1850 患者ごとの参照は ``due_during_detail`` と同じく患者ID索引で行い、件数に対して線形に留める。
    by_patient = {row["patient_id"]: row for row in computed}
    entries = []
    for patient, readings in sources.items():
        entries.extend(dedupe_entries(due_entries(patient, by_patient.get(patient[0]), readings)))
    return select_due(entries, start, end)


def _due_patients(computed, sources, start, end):
    """DBや訪問取得から切り離して、患者ごとの期間内判定だけを行う。

    画面の既存の形は患者ごと次回1行のまま。runout を含む抽出は ``due_entries``/``selection_for`` に切り出し、
    既存画面への公開は後続に限定する (#1838)。"""
    own = {row["patient_id"]: row for row in computed}
    out = []
    for patient, readings in sources.items():
        entries = dedupe_entries(due_entries(patient, own.get(patient[0]), readings))
        rows = [entry["row"] for entry in entries
                if entry["kind"] == "next" and entry.get("row") is not None and start <= entry["date"] <= end]
        if rows:
            out.append(min(rows, key=expected.leading_date))
    return out


def _attach_visits(db, rows, start, end):
    """The planned visits of every listed patient in one read, however many patients are listed (#624):
    grouping in Python keeps the query count independent of the patient count."""
    visits_by_patient = {row["patient_id"]: [] for row in rows}
    if rows:
        marks = ",".join("?" * len(rows))
        for visit in db.execute(
                f"SELECT visit_id,patient_id,visit_date,start_time,status FROM {CARE_VISITS} WHERE patient_id IN ({marks}) "
                "AND visit_date>=? AND visit_date<=? AND status='planned' ORDER BY visit_date, start_time",
                (*visits_by_patient.keys(), start, end)):
            visits_by_patient[visit["patient_id"]].append(
                {"visit_id": visit["visit_id"], "visit_date": visit["visit_date"],
                 "start_time": visit["start_time"], "status": visit["status"]})
    return [{**row, "visits_in_period": visits_by_patient[row["patient_id"]]} for row in rows]


def _reason(entry):
    """One in-range reason of a patient row: kind, valid day, basis classification and correction only.

    Never the free-text of a correction, and never a reference outside what the patient's own row may carry."""
    reason = {"kind": entry["kind"], "date": entry["date"], "basis": entry["scope"], "corrected": entry["corrected"]}
    if entry.get("source"):
        reason["source"] = entry["source"]
    return reason


def due_during(db, start, end):
    """Patients with an expected next prescription date, of any source, inside the holiday period start〜end.

    Each row carries the expectation (with the width when known) and the patient's planned visits in the period
    so the office can ask for the prescription early and finish the delivery before the holiday. Patients whose
    prescriptions give no computable date are returned apart as `uncomputable`, never dropped silently; one whose
    newest prescription gives none is there too, beside the date of another source."""
    computed, uncomputable, sources = _expectations(db)
    inside = _due_patients(computed, sources, start, end)
    out = _attach_visits(db, inside, start, end)
    out.sort(key=expected.leading_date)
    return {"start": start, "end": end, "patients": out, "uncomputable": uncomputable}


def due_during_detail(db, start, end):
    """The extended read (#1839): one row per patient with every in-range reason and the first matching day.

    A patient whose own newest prescriptions give no computable day still appears when another source or a
    correction gives an in-range day — and stays in `uncomputable` too, because the lists answer different
    questions and neither counts the other. `expected` never carries a runout day. Rows sort by the first
    in-range day, then patient id, which also orders rows whose leading date is empty."""
    computed, uncomputable, sources = _expectations(db)
    own = {row["patient_id"]: row for row in computed}
    rows = []
    for patient, readings in sources.items():
        entries = dedupe_entries(due_entries(patient, own.get(patient[0]), readings))
        inside = select_due(entries, start, end)
        if not inside:
            continue
        base = own.get(patient[0]) or {"patient_id": patient[0], "name": patient[1], "expected": None,
                                       "adjusted": None, "label": "", "pairs": None, "basis": None,
                                       "first_runout": None}
        rows.append({**base, "first_date": inside[0]["date"], "reasons": [_reason(entry) for entry in inside]})
    rows.sort(key=lambda row: (row["first_date"], row["patient_id"]))
    return {"start": start, "end": end, "patients": _attach_visits(db, rows, start, end),
            "uncomputable": uncomputable}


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
