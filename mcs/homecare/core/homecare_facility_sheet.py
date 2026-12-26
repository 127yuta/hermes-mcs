"""施設の1枚: 入居者を並べ、有効な職種モジュールが返す項目を添える（#1184）。読むたびに作り、保存しない。

モジュールは省略できる hook ``api.facility_sheet(db, patient_ids, day)`` で ``{patient_id: [項目]}`` を返す。
項目は ``ITEM_FIELDS`` の5つだけを持つ。core は形と、返した患者が渡した患者に含まれることを検査する。
読めない・形が違うモジュールは ``unavailable`` に名前を出し、項目が無いことと区別する。
"""
from __future__ import annotations

import sqlite3

import homecare_facilities as facilities
from homecare_records import calendar_date
from mcs_util import positive

ITEM_FIELDS = frozenset({"label", "value", "started_on", "caution", "basis"})


def _valid_item(item, prefix):
    if not isinstance(item, dict) or set(item) != ITEM_FIELDS:
        return False
    basis = item["basis"]
    return (all(isinstance(item[key], str) and item[key].strip() for key in ("label", "value"))
            and (item["started_on"] is None or bool(calendar_date(item["started_on"])))
            and isinstance(item["caution"], str) and isinstance(basis, list)
            and all(isinstance(row, dict) and set(row) == {"kind", "id"} and isinstance(row["kind"], str)
                    and row["kind"].startswith(prefix) and positive(row["id"]) for row in basis))


def _contribution(hook, db, module, patient_ids, day):
    """One module's items by patient, or None when it could not be read or broke the contract.

    A partly malformed answer is dropped whole: showing the rest would hide that an item is missing."""
    try:
        found = hook(db, patient_ids, day)
    except (sqlite3.Error, ValueError, TypeError, KeyError, RuntimeError):
        return None
    if not isinstance(found, dict) or not set(found) <= set(patient_ids):
        return None
    if not all(isinstance(items, list) and all(_valid_item(item, f"{module.name}.") for item in items)
               for items in found.values()):
        return None
    return found


def _display_names(rows):
    """Names by patient id. Residents sharing a family name carry the room, and the reading or the birth date."""
    same = facilities.shared_surnames(rows)
    shared = [row for row in rows if row["patient_id"] in same]

    def distinct(field):
        values = [row[field] for row in shared]
        return {value for value in values if value and values.count(value) == 1}

    kana, births = distinct("kana"), distinct("birth_date")
    names = {row["patient_id"]: row["name"] for row in rows}
    for row in shared:
        mark = (row["kana"] if row["kana"] in kana else f"{row['birth_date']}生" if row["birth_date"] in births
                else f"患者ID {row['patient_id']}")
        names[row["patient_id"]] = f"{row['name']}（{row['room_label'] or '居室未登録'}・{mark}）"
    return names


def compose(db, registry, facility_id, unit_id, day, patients=None):
    """The residents of ``day`` in round order with each module's items; the hooks run once for all of them.

    ``patients`` is the launch scope (None includes the whole office). A resident outside it is only counted."""
    facility = facilities.require_facility(db, facility_id)
    if unit_id is not None and db.execute("SELECT 1 FROM facility_units WHERE facility_id=? AND unit_id=?",
                                          (facility_id, unit_id)).fetchone() is None:
        raise ValueError("not_found")
    residents = facilities.resident_rows(db, today=day, facility_id=facility_id, unit_id=unit_id)
    rows = [row for row in residents if patients is None or row["patient_id"] in patients]
    patient_ids = tuple(row["patient_id"] for row in rows)
    modules, unavailable, found = [], [], {}
    for module in registry.modules:
        hook = getattr(module.api, "facility_sheet", None)
        if hook is None:
            continue
        name = {"module": module.name, "label": module.label}
        items = _contribution(hook, db, module, patient_ids, day)
        if items is None:
            unavailable.append(name)
        else:
            modules.append(name)
            found[module.name] = items
    names = _display_names(rows)
    return {"day": day, "facility": {"facility_id": facility["facility_id"], "name": facility["name"]},
            "unit_id": unit_id, "modules": modules, "unavailable": unavailable, "outside": len(residents) - len(rows),
            "items": [{"patient_id": row["patient_id"], "display_name": names[row["patient_id"]],
                       "unit_id": row["unit_id"], "room_label": row["room_label"], "round_order": row["round_order"],
                       "modules": {name: items[row["patient_id"]] for name, items in found.items()
                                   if items.get(row["patient_id"])}} for row in rows]}
