"""Shared synthetic home-care test helpers and the v1.5.0 fixture loader.

Not a test module (no ``test_`` prefix); sibling tests import it through the
tests/ sys.path bootstrap.  Every name, room, prescription and post loaded here
comes from the fully synthetic evaluation fixture.
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import homecare_absences
import homecare_api
import homecare_catalog
import homecare_facilities as facilities
import homecare_links as links
import homecare_modules  # noqa: F401  kept beside REGISTRY for tests that inspect module declarations
import homecare_records as records
import homecare_rounds as rounds
import homecare_store
import homecare_visits as visits
import mcs_contract
import pharmacy_episodes as episodes
import pharmacy_prescriptions as prescriptions
from rx_testkit import line as rx_line

REGISTRY = homecare_catalog.registry(["pharmacy"])
FIXTURE_PATH = Path(__file__).resolve().parents[2] / "evaluation" / "v150_homecare" / "facility_synthetic.json"


@cache
def _empty_ledger():
    """Run the real migrations once per worker. Closing checkpoints the empty WAL database."""
    with TemporaryDirectory() as folder:
        path = Path(folder) / "homecare.db"
        homecare_store.connect(path, REGISTRY.modules).close()
        return path.read_bytes()


def connect(path):
    """Copy only the empty schema. Existing files still go through the normal upgrade path."""
    path = Path(path)
    if not path.exists():
        data = _empty_ledger()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(data)
    return homecare_store.connect(path, REGISTRY.modules)


def through(module, stem, folder, *, before=False):
    """``module`` with its migrations up to ``stem`` (or up to the one before it), copied into ``folder``."""
    entries = homecare_store._compiled_migrations(module.migrations)
    last = [name.split("_", 1)[1] for _number, name, _sql, _digest in entries].index(stem + ".sql") + (not before)
    folder.mkdir()
    for _number, name, sql, _digest in entries[:last]:
        (folder / name).write_text(sql, encoding="utf-8")
    return replace(module, migrations=folder)


def before_documents(folder):
    """Use the actual core and pharmacy migrations preceding the first document drafts."""
    return [through(REGISTRY.modules[0], "notification_system_notice", folder / "core"),
            through(REGISTRY.modules[1], "usage_presets_more", folder / "pharmacy")]


def pharmacy_before_core_coverages(folder):
    """The pharmacy as an older core runs with it: ``coverages_to_core`` writes the core's patient_coverages (#1186)."""
    return through(REGISTRY.modules[1], "coverages_to_core", folder / "pharmacy-before-coverages", before=True)


def first_staff(db, **values):
    return records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"], **values},
                          actor=None, registry=REGISTRY)


def staff(db, actor, name="合成 事務", codes=("core.clerk",), **values):
    return records.create(db, "staff", {"name": name, "qualifications": list(codes), **values},
                          actor=actor, registry=REGISTRY)


def patient(db, actor, **values):
    return records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000", **values},
                          actor=actor, registry=REGISTRY)


def staff_and_patient(db, *, name="合成 薬剤師", qualifications=("pharmacy.pharmacist",)):
    """The pharmacy tests use a patient with only the minimum registration fields."""
    actor = first_staff(db, name=name, qualifications=list(qualifications))["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    return actor, pid


def reach(db, actor, visit_id, *phases):
    """Record how far a visit has come, exactly as the visit screen does. Without phases its progress is "planned"."""
    row = episodes.create_episode(db, {"visit_id": visit_id}, actor=actor)
    for phase in phases:
        row = episodes.transition_episode(db, REGISTRY, row["episode_id"], phase, reason="合成の理由",
                                          expected_version=row["version"], actor=actor)
    return row


def confirm_place(db, actor, target, day, position=(139.79, 35.69)):
    """Register the entrance of a home (``p-ID``) or a facility (``f-ID``) as the map screen does."""
    place = {"actor": actor, "date": day, "population": "patients", "target": target}
    shown = homecare_api.write(db, "route.location", place, registry=REGISTRY, allowed=None)
    homecare_api.write(db, "route.location.save", {**place, "position": list(position), "purpose": "entrance",
                                                   "confirmed": True, "expected_version": shown["version"]},
                       registry=REGISTRY, allowed=None)


def day_route(db, actor, day, *, allowed=None, **values):
    """One staff member's route before any travel time is entered: ``choices`` are the stops of the day."""
    return homecare_api.write(db, "route.plan", {"actor": actor, "staff": actor, "date": day,
                                                 "options": {"mode": "manual"}, **values},
                              registry=REGISTRY, allowed=allowed)


def old_row(db, table, **values):
    """A row of a ledger at an older migration: today's writers also name the columns added later."""
    return db.execute(f"INSERT INTO {table}({','.join(values)},created_at,updated_at) VALUES"
                      f"({','.join('?' * len(values))},1,1)", tuple(values.values())).lastrowid


def load_fixture(path=FIXTURE_PATH):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("synthetic") is not True:
        raise ValueError("home-care fixture is not marked fully synthetic")
    return data


def room_project_id(room_ref, data):
    """A deterministic positive project id for a fixture room reference."""
    if room_ref.startswith("resident_room:R"):
        return 910000 + int(room_ref.rsplit("R", 1)[1])
    if room_ref.startswith("facility_group:"):
        facility_ref = room_ref.split(":", 1)[1]
        index = next(i for i, facility in enumerate(data["facilities"], 1) if facility["facility_id"] == facility_ref)
        return 900000 + index
    raise ValueError(f"unknown fixture room reference: {room_ref}")


def _residency_periods(resident, overall):
    periods = []
    for history in resident["room_history"]:
        started = max(history["started_on"], overall["started_on"])
        ends = [end for end in (history["ended_on"], overall["ended_on"]) if end]
        ended = min(ends) if ends else None
        if ended is None or ended >= started:
            periods.append({**history, "started_on": started, "ended_on": ended})
    return periods


def _post_message(post, data, *, body=None, body_state="full"):
    return mcs_contract.Message(
        message_id=int(post["post_id"][1:]),
        project_id=room_project_id(post["room_ref"], data),
        parent_id=None,
        sender_id=1,
        sender_name=f"合成投稿者-{post['author_role']}",
        sender_type="user",
        profession=post["author_role"],
        organization="合成施設",
        posted_at=f"{post['occurred_on']}T09:00:00+09:00",
        body_html=post["body"] if body is None else body,
        body_state=body_state,
        is_unread=False,
        reply_count=0,
    )


def _fixture_rooms(data):
    """The listed rooms and their identities, independent of which rooms have posts."""
    rooms = {}
    for group_id, facility in enumerate(data["facilities"], 1):
        for ref in facility["mcs_rooms"]:
            rooms[ref] = mcs_contract.UnreadPatient(
                project_id=room_project_id(ref, data), project_type="group",
                patient_name="", disease="", station_name="合成施設", url="",
                group_id=group_id, group_name=facility["name"], group_id_present=True, group_name_present=True)
    names = {resident["resident_id"]: resident["display_name"] for resident in data["residents"]}
    for link in data["resident_room_links"]:
        ref = link["room_ref"]
        rooms[ref] = mcs_contract.UnreadPatient(
            project_id=room_project_id(ref, data), project_type="medical",
            patient_name=names[link["resident_id"]], disease="", station_name="合成施設", url="")
    return rooms


def load_posts_into_ledger(ledger_db, data):
    """Load the fixture's synthetic posts into a temporary original ledger, grouped by room."""
    # As in a history import, listing a room says nothing about fetch completion.
    for room in _fixture_rooms(data).values():
        ledger_db.upsert_patient_info(room)
    grouped = {}
    for post in data["posts"]:
        message = _post_message(post, data)
        grouped.setdefault(message.project_id, []).append(message)
    for project_id, messages in grouped.items():
        ledger_db.save_messages(messages, project_id=project_id)
    return grouped


def apply_source_events(ledger_db, data):
    """Replay the fixture's later observations through the ledger's own capture paths.

    A correction or retraction re-saves the same message with the observed body state.  A fetch
    failure goes through ``save_patient`` with an incomplete patient block and the reason code,
    as the unread collection stage stores a room it could not fully read.  Call after
    ``load_posts_into_ledger``.
    """
    posts = {post["post_id"]: post for post in data["posts"]}
    rooms = _fixture_rooms(data)
    for event in data["source_events"]:
        if event["kind"] == "fetch_failure":
            # observed_on is a fixture label, not the ledger's observation time: no snapshot
            # timestamp or notify intent is passed, so nothing is announced or acknowledged.
            ledger_db.save_patient(replace(rooms[event["room_ref"]], fetch_state="incomplete",
                                           fetch_reason=event["fetch_reason"]))
            continue
        message = _post_message(posts[event["post_id"]], data, body=event["body"], body_state=event["body_state"])
        ledger_db.save_messages([message], project_id=message.project_id)


def load_facility_fixture(db, actor, *, ledger_db=None, fixture_path=FIXTURE_PATH):
    """Load the fully synthetic facility fixture through the public audited write paths.

    Returns the fixture plus deterministic mappings from fixture symbols to the integer
    ids assigned by the temporary databases.  No real patient, facility or MCS data is used.
    """
    data = load_fixture(fixture_path)
    facility_ids = {}
    unit_ids = {}
    patient_ids = {}
    prescription_ids = {}
    round_ids = []
    visit_ids = []

    for order, facility in enumerate(data["facilities"], 1):
        # The fixture's kind is a synthetic slug, so it registers as the free text of "other".
        created = facilities.create_facility(db, {
            "name": facility["name"],
            "kind": facility["kind"],
            "kind_code": "other",
            "address": f"合成市施設{order}-1",
            "visit_cycle": "隔週（合成）",
        }, actor=actor)
        facility_ids[facility["facility_id"]] = created["facility_id"]
        for unit in sorted(facility["units"], key=lambda row: row["display_order"]):
            made = facilities.create_unit(db, {
                "facility_id": created["facility_id"],
                "name": unit["name"],
                "sort_order": unit["display_order"],
            }, actor=actor)
            unit_ids[unit["unit_id"]] = made["unit_id"]

    overall_residencies = {row["resident_id"]: row for row in data["residencies"]}
    for resident in data["residents"]:
        created = patient(
            db,
            actor,
            name=resident["display_name"],
            kana=resident["kana"],
            address=f"合成市入居{resident['resident_id'][1:]}-1",
            status="active",
        )
        patient_ids[resident["resident_id"]] = created["patient_id"]
        overall = overall_residencies[resident["resident_id"]]
        for period in _residency_periods(resident, overall):
            stay = facilities.start_residency(db, {
                "patient_id": created["patient_id"],
                "facility_id": facility_ids[resident["facility_id"]],
                "unit_id": unit_ids[period["unit_id"]],
                "started_on": period["started_on"],
                "room_label": period["room"],
                "round_order": int(resident["resident_id"][1:]),
            }, actor=actor)
            if period["ended_on"] is not None:
                facilities.end_residency(db, stay["residency_id"], period["ended_on"], expected_version=1, actor=actor)

    absence_kinds = {"hospitalization": "hospital", "overnight_away": "overnight"}
    for period in data["resident_status_periods"]:
        homecare_absences.create(db, {
            "patient_id": patient_ids[period["resident_id"]],
            "kind": absence_kinds[period["kind"]],
            "started_on": period["started_on"],
            "ended_on": period["ended_on"],
        }, actor=actor)

    for index, prescription in enumerate(data["prescriptions"], 1):
        patient_id = patient_ids[prescription["resident_id"]]
        made = prescriptions.create(db, {
            "patient_id": patient_id,
            "issued_on": prescription["issued_on"],
            "institution": prescription["institution"],
            "prescriber": "医師記号D-01",
            "lines": [rx_line(f"合成薬F-{index:02d}", days=prescription["days"], started_on=prescription["issued_on"],
                              code_system="yj", drug_code=f"9999999Z{index:04d}",
                              usage="１日１回朝食後　服用", code="1011000400000000")],
        }, actor=actor)
        prescription_ids[f"{prescription['resident_id']}:{prescription['issued_on']}"] = made["prescription_id"]

    round_index = 0
    for fixture_visit in data["visits"]:
        facility_id = facility_ids[fixture_visit["facility_id"]]
        if fixture_visit["kind"] == "facility_round":
            units = [unit_ids[unit["unit_id"]]
                     for facility in data["facilities"] if facility["facility_id"] == fixture_visit["facility_id"]
                     for unit in sorted(facility["units"], key=lambda row: row["display_order"])]
            unit_id = units[round_index % len(units)]
            round_index += 1
            made = rounds.create(db, REGISTRY, {
                "facility_id": facility_id,
                "unit_id": unit_id,
                "staff_id": actor,
                "round_date": fixture_visit["date"],
                "kind": "pharmacy.home_visit",
                "start_time": "10:00" if round_index % 2 else "14:00",
            }, actor=actor)
            round_ids.append(made["round_id"])
            visit_ids.extend(row["visit_id"] for row in made["visits"])
        else:
            resident_rows = facilities.resident_rows(db, today=fixture_visit["date"], facility_id=facility_id)
            if resident_rows:
                kind = "pharmacy.delivery" if fixture_visit["kind"] == "delivery" else "pharmacy.home_visit"
                made = visits.create(db, REGISTRY, {
                    "patient_id": resident_rows[0]["patient_id"],
                    "staff_id": actor,
                    "kind": kind,
                    "visit_date": fixture_visit["date"],
                    "start_time": "15:00",
                }, actor=actor)
                visit_ids.append(made["visit_id"])

    individual_links = {row["resident_id"]: row["room_ref"] for row in data["resident_room_links"]}
    for resident in data["residents"]:
        if resident["resident_id"] in individual_links:
            room_ref = individual_links[resident["resident_id"]]
            kind = "patient_room"
        else:
            room_ref = f"facility_group:{resident['facility_id']}"
            kind = "facility_group"
        links.link(db, patient_ids[resident["resident_id"]], room_project_id(room_ref, data),
                   actor=actor, reason="完全合成 fixture", kind=kind)

    posts_by_project = load_posts_into_ledger(ledger_db, data) if ledger_db is not None else {}
    return {
        "data": data,
        "facility_ids": facility_ids,
        "unit_ids": unit_ids,
        "patient_ids": patient_ids,
        "prescription_ids": prescription_ids,
        "round_ids": round_ids,
        "visit_ids": visit_ids,
        "posts_by_project": posts_by_project,
    }
