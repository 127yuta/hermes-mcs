"""1人の患者の月のカレンダーに出す印（api/hc/marks）の handler と登録（#628）。読取りだけで、保存の経路は持たない。

訪問の印は core が返し、職種の日付は各モジュールの ``api.calendar_marks(db, patient_id, start, end)`` が返す。
core は種類の意味を持たず、印の字・表示名をそのまま渡す。
"""
import datetime
import sqlite3

import homecare_links as links
import homecare_records as records
import homecare_registry
import homecare_visits as visits

MAX_DAYS = 93  # 3か月
VISIT_MARKS = {"planned": ("予", "訪問の予定"), "done": ("済", "訪問の実施"), "cancelled": ("中", "訪問の中止")}


def _visit_marks(db, registry, patient_id, start, end):
    """The patient's visits as marks: planned, done and cancelled never share a sign."""
    for row in visits.between(db, patient_id, start, end):
        sign, label = VISIT_MARKS[row["status"]]
        yield {"date": row["visit_date"], "kind": f"core.visit.{row['status']}", "sign": sign, "label": label,
               "detail": " ".join(filter(None, (row["start_time"], registry.visit_kinds.get(row["kind"], row["kind"])))),
               "forecast": False}


def _checked(row, module, start, end):
    """One hook row, or None when it breaks the module contract."""
    if not isinstance(row, dict) or not all(isinstance(row.get(key), str) for key in ("kind", "sign", "label", "detail")):
        return None
    if (not records.calendar_date(row.get("date")) or not start <= row["date"] <= end or len(row["sign"]) != 1
            or not row["label"] or not row["kind"].startswith(f"{module.name}.") or type(row.get("forecast")) is not bool):
        return None
    return {key: row[key] for key in ("date", "kind", "sign", "label", "detail", "forecast")}


def read_marks(db, params, ctx):
    """The visits and every enabled module's dates of one patient, at most three months at once.

    ``unavailable`` names the modules whose dates could not all be read: a failed read never looks like no date."""
    patient_id, start, end = records.record_id(params.get("patient")), params.get("from"), params.get("to")
    links.require_patient_scope(db, patient_id, ctx.allowed)
    records.get(db, "patient", patient_id)
    if not records.calendar_date(start) or not records.calendar_date(end) or end < start:
        raise ValueError("bad_request")
    if (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(start)).days >= MAX_DAYS:
        raise ValueError("period_too_long")
    marks, unavailable = list(_visit_marks(db, ctx.registry, patient_id, start, end)), []
    for module in ctx.registry.modules:
        hook = getattr(module.api, "calendar_marks", None)
        if hook is None:
            continue
        try:
            found = [_checked(row, module, start, end) for row in hook(db, patient_id, start, end)]
        except (sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError):
            unavailable.append(module.label)
            continue
        if None in found:
            unavailable.append(module.label)
        marks += [row for row in found if row]
    marks.sort(key=lambda row: row["date"])  # stable: visits first, then each module's own order
    return {"patient_id": patient_id, "from": start, "to": end, "marks": marks, "unavailable": unavailable}


READS = {"marks": homecare_registry.read(read_marks, subject="patient")}
WRITES = {}
ROW_REFS = {}
DIRECT = frozenset()
ERRORS = frozenset()
