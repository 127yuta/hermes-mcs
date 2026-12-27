"""患者の訪問歴。通常の一覧とモジュールが絞り込む一覧に同じ付随情報を載せる。"""
import homecare_carryovers as carryovers
import homecare_conditions
import homecare_contacts
import homecare_facilities
import homecare_memos
import homecare_records as records
import homecare_visits as visits


def attach_tasks(db, items, registry, *, schedule=False):
    """Only enabled modules may attach a checklist to already scoped appointments."""
    for row in items:
        if row["kind"] in registry.manual_destinations:
            row.update(address="", residence="", current_residency=None, manual_destination=True,
                       primary_condition=None, allergies=None, absence_kind=None, caution_note="")
    for module in registry.modules:
        tasks = getattr(module.api, "visit_tasks", None)
        if tasks is not None:
            tasks.attach(db, items)
            if schedule and (prepare := getattr(tasks, "attach_preparation", None)) is not None:
                prepare(db, items)
    return items


def page(db, registry, patient_id, params, fetch, *, visit_id=None):
    conditions = homecare_conditions.primary_of(db, [patient_id])
    allergies = homecare_conditions.allergies_of(db, [patient_id])

    def _visit_page(limit, offset):
        rows = fetch(limit, offset)
        memos = homecare_memos.for_visits(db, [row["visit_id"] for row in rows])
        # Each visit shows where the patient lived on that visit's day (#787), not where they live today.
        residencies = homecare_facilities.residencies_by_date(db, patient_id, (row["visit_date"] for row in rows))
        return [{**row, "current_residency": residencies[row["visit_date"]],
                 "primary_condition": conditions.get(patient_id), "allergies": allergies.get(patient_id),
                 "memo": memos.get(row["visit_id"])} for row in rows]
    result = records.page(_visit_page, params, size=50)
    carryovers.attach(db, patient_id, result["items"])
    homecare_contacts.attach_visit_contacts(db, result["items"])
    attach_tasks(db, result["items"], registry)
    if visit_id is None:
        result["history_revision"] = visits.history_revision(db, patient_id)
    if visit_id is None and str(params.get("offset", 0)) == "0":
        # The first page carries the next planned visit, whatever day the list is narrowed to.
        upcoming = visits.upcoming(db, patient_id, visits.site_today(), limit=1)
        result["next_visit"] = ({"visit_date": upcoming[0]["visit_date"], "start_time": upcoming[0]["start_time"]}
                                if upcoming else None)
    return result
