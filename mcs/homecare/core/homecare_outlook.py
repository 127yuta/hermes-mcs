"""患者の一覧に並べる日付: 次の訪問と、職種モジュールが返す見込み日を患者ごとに合わせる（#625）。

core は種類の意味を持たない。印の判定もモジュールが返した語をそのまま渡す。"""
from __future__ import annotations

import json
import sqlite3

import homecare_received_documents as received
from homecare_records import calendar_date
import homecare_visits as visits


def _checked(item, module, wanted):
    """One hook row as (patient_id, answer), or None when it breaks the module contract."""
    if (not isinstance(item, dict) or type(item.get("patient_id")) is not int or item["patient_id"] not in wanted
            or not isinstance(item.get("kind"), str) or item["kind"] not in module.outlook_kinds):
        return None
    more, adjusted, mark = item.get("more", 0), item.get("adjusted", ""), item.get("mark", "")
    if (not calendar_date(item.get("date")) or type(more) is not int or more < 0
            or not isinstance(adjusted, str) or not isinstance(mark, str)):
        return None
    return item["patient_id"], {"kind": item["kind"], "date": item["date"],
                                **({"recorded": True} if item.get("recorded") is True else {}),
                                **({"more": more} if more else {}), **({"adjusted": adjusted} if adjusted else {}),
                                **({"mark": mark} if mark else {})}


def for_patients(db, registry, patient_ids, today):
    """``({patient_id: {"next_visit", "outlook"}}, unavailable)`` for the given patients only.

    A patient without a date has no entry. Modules are asked about active patients, each once however many
    there are. ``unavailable`` names the modules whose read failed: no date and an unreadable one never look alike."""
    ids = sorted(set(patient_ids))
    out = {patient: {"next_visit": {"visit_date": day}}
           for patient, day in visits.next_planned_dates(db, today, ids).items()}
    hooks = [(module, module.api.outlook) for module in getattr(registry, "modules", ())
             if module.outlook_kinds and hasattr(module.api, "outlook")]
    dated = getattr(registry, "received_kinds", None)
    if not ids or not (hooks or dated):
        return out, []
    active = {row[0] for row in db.execute(
        "SELECT p.patient_id FROM patients p JOIN json_each(?) ids ON ids.value=p.patient_id WHERE p.status='active'",
        (json.dumps(ids),))}
    if dated:  # the core's own date: the end of a received document's period (#1181)
        for item in received.outlook(db, registry, sorted(active), today):
            out.setdefault(item.pop("patient_id"), {}).setdefault("outlook", []).append(
                {key: value for key, value in item.items() if value})
    unavailable = []
    for module, hook in hooks:
        try:
            items = list(hook(db, sorted(active), today))
        except (sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError):
            unavailable.append(module.label)
            continue
        rows = [row for item in items if (row := _checked(item, module, active))]
        if len(rows) != len(items):
            unavailable.append(module.label)
        for patient, answer in rows:
            out.setdefault(patient, {}).setdefault("outlook", []).append(answer)
    return out, unavailable


def nearest(dates):
    """The nearest forecast among one patient's dates, or None; a recorded past date is not a forecast."""
    return min((row["date"] for row in dates or () if not row.get("recorded")), default=None)
