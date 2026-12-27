"""患者のタグと開始日・終了日（#645）。合成の一時台帳だけを使う。"""
import json
from contextlib import contextmanager

import pytest

import homecare_api
import homecare_memos
import homecare_records as records
import homecare_store
import homecare_tags as tags
import homecare_visit_map
import homecare_visits as visits
import ledger
import mcs_view
import patient_directory
import pharmacy_memo_draft
import test_pharmacy_visit_report as reports
from homecare_testkit import REGISTRY, first_staff, patient, staff

TODAY = "2026-12-15"
KEY, EVERYWHERE = "合成の裏口の鍵", "合成の集金"
# The visit sheet, the workspace that carries the whole sheet, and the two screens that change tags.
# Every other answer leaves out what is limited to the sheet.
WITH_SHEET_TAGS = {"sheet", "patient-workspace", "patient-tags", "tags"}


@pytest.fixture
def world(db, monkeypatch):
    monkeypatch.setattr(visits, "site_today", lambda: TODAY)
    actor = first_staff(db)["staff_id"]
    return db, actor, patient(db, actor)["patient_id"]


def _write(db, op, body, *, allowed=None):
    return homecare_api.write(db, op, body, registry=REGISTRY, allowed=allowed, mcs_patients=list)


@contextmanager
def _no_rooms(_projects):
    yield (), None


def _read(db, route, *, allowed=None, **params):
    return homecare_api.read(db, route, params, registry=REGISTRY, allowed=allowed, mcs_patients=list,
                             sheet_reader=_no_rooms)


def _tag(db, actor, name, visibility="everywhere", category="other"):
    return _write(db, "tag.create", {"actor": actor, "values": {"name": name, "category": category,
                                                                "visibility": visibility}})["record"]


def _give(db, actor, pid, *ids):
    return tags.save_for_patient(db, pid, list(ids), actor=actor,
                                 expected_revision=tags.of_patient(db, pid)["revision"])


def _visit(db, actor, pid, day=TODAY, **values):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "pharmacy.home_visit",
                                        "visit_date": day, "start_time": "10:00", **values}, actor=actor)


def _refused(fields, call, *args, **kwargs):
    with pytest.raises(records.InvalidFields) as refusal:
        call(*args, **kwargs)
    assert refusal.value.fields == fields


def test_the_office_starts_with_four_tags_and_the_way_in_is_limited_to_the_sheet(db):
    assert {(row["name"], row["visibility"]) for row in tags.catalogue(db)} == {
        ("鍵・入り方", "visit_sheet_only"), ("家族への連絡", "everywhere"),
        ("薬の渡し方・置き場所", "everywhere"), ("集金・支払い", "everywhere")}


def test_only_an_administrator_changes_the_catalogue(world):
    db, actor, _pid = world
    clerk = staff(db, actor)["staff_id"]
    tag = _tag(db, actor, "合成の印")
    for op, body in (("tag.create", {"values": {"name": "別の印", "category": "other", "visibility": "everywhere"}}),
                     ("tag.update", {"id": tag["tag_id"], "values": {"active": False}, "expected_version": 1})):
        with pytest.raises(ValueError, match="admin_required"):
            _write(db, op, {"actor": clerk, **body})
    assert [row for row in tags.catalogue(db) if row["tag_id"] == tag["tag_id"]] == [tag]


def test_names_are_short_unique_and_where_a_tag_is_shown_stays_fixed(world):
    db, actor, _pid = world
    tag = _tag(db, actor, "あ" * tags.NAME_LIMIT)
    for name in ("あ" * (tags.NAME_LIMIT + 1), "", "　", "鍵・入り方", "改\n行", 5):
        _refused(["name"], tags.create, db, {"name": name, "category": "other", "visibility": "everywhere"}, actor=actor)
    _refused(["values"], tags.update, db, tag["tag_id"], {"visibility": "visit_sheet_only"},
             expected_version=1, actor=actor)
    _refused(["name"], tags.update, db, tag["tag_id"], {"name": "鍵・入り方"}, expected_version=1, actor=actor)
    changed = tags.update(db, tag["tag_id"], {"name": "合成の改名"}, expected_version=1, actor=actor)
    assert (changed["name"], changed["version"], changed["active"]) == ("合成の改名", 2, True)
    with pytest.raises(homecare_store.Conflict):
        tags.update(db, tag["tag_id"], {"active": False}, expected_version=1, actor=actor)


def test_staff_give_at_most_five_tags_and_ended_ones_stay_on_record(world):
    db, actor, pid = world
    clerk = staff(db, actor)["staff_id"]
    ids = [_tag(db, actor, f"合成{n}")["tag_id"] for n in range(6)]
    _refused(["tag_ids"], _give, db, clerk, pid, *ids)
    for wrong in ([ids[0], ids[0]], [True], ["1"], [999], None):
        _refused(["tag_ids"], tags.save_for_patient, db, pid, wrong, actor=clerk,
                 expected_revision=tags.of_patient(db, pid)["revision"])
    assert tags.of_patient(db, pid)["tag_ids"] == []
    assert _give(db, clerk, pid, *ids[:5])["tag_ids"] == ids[:5]
    assert _give(db, clerk, pid, ids[0], ids[5])["tags"] == ["合成0", "合成5"]
    rows = db.execute("SELECT tag_id,removed_by FROM patient_tags WHERE patient_id=? ORDER BY patient_tag_id", (pid,))
    assert [tuple(row) for row in rows] == [(ids[0], None), *((key, clerk) for key in ids[1:5]), (ids[5], None)]


def test_a_stale_screen_cannot_replace_the_tags_of_another(world):
    db, actor, pid = world
    ids = [_tag(db, actor, f"合成{n}")["tag_id"] for n in range(2)]
    seen = tags.of_patient(db, pid)["revision"]
    _give(db, actor, pid, ids[0])
    body = {"actor": actor, "patient": pid, "tag_ids": [ids[1]], "expected_revision": seen}
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "patient-tags.save", body)
    # A tag renamed while the form was open is a different choice too.
    seen = tags.of_patient(db, pid)["revision"]
    tags.update(db, ids[1], {"name": "別の意味"}, expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _write(db, "patient-tags.save", {**body, "expected_revision": seen})
    assert tags.of_patient(db, pid)["tag_ids"] == [ids[0]]


def test_tag_revision_is_patient_specific_and_tracks_restored_assignments(world):
    db, actor, pid = world
    other = patient(db, actor)["patient_id"]
    colleague = staff(db, actor)["staff_id"]
    tag = _tag(db, actor, "合成確認")["tag_id"]
    initial = tags.of_patient(db, pid)["revision"]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        tags.save_for_patient(db, other, [tag], expected_revision=initial, actor=actor)
    records.update(db, "patient", pid, {"contact_note": "合成メモ"}, actor=actor, expected_version=1, registry=REGISTRY)
    assert tags.of_patient(db, pid)["revision"] == initial
    held = _give(db, colleague, pid, tag)["revision"]
    _give(db, colleague, pid)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        tags.save_for_patient(db, pid, [tag], expected_revision=initial, actor=actor)
    _give(db, colleague, pid, tag)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        tags.save_for_patient(db, pid, [], expected_revision=held, actor=actor)
    latest = tags.of_patient(db, pid)["revision"]
    tags.update(db, tag, {"active": False}, expected_version=1, actor=actor)
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        tags.save_for_patient(db, pid, [], expected_revision=latest, actor=actor)
    assert records.get(db, "patient", pid)["version"] == 2


def test_a_disabled_tag_is_kept_where_it_was_and_not_given_again(world):
    db, actor, pid = world
    other = patient(db, actor)["patient_id"]
    tag = _tag(db, actor, "合成の印")["tag_id"]
    _give(db, actor, pid, tag)
    tags.update(db, tag, {"active": False}, expected_version=1, actor=actor)
    assert tags.of_patient(db, pid)["tags"] == ["合成の印"]
    assert tag not in [choice["tag_id"] for choice in tags.of_patient(db, other)["choices"]]
    _refused(["tag_ids"], _give, db, actor, other, tag)
    assert _give(db, actor, pid, tag)["tag_ids"] == [tag]
    _give(db, actor, pid)
    _refused(["tag_ids"], _give, db, actor, pid, tag)


def test_a_patient_outside_the_launch_is_neither_read_nor_changed(world):
    db, _actor, pid = world
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read(db, "patient-tags", patient=str(pid), allowed={11})
    with pytest.raises(ValueError, match="project_not_allowed"):
        _write(db, "patient-tags.save", {"actor": 1, "patient": pid, "tag_ids": [],
                                         "expected_revision": tags.of_patient(db, pid)["revision"]}, allowed={11})


@pytest.fixture
def marked(world):
    """A patient visited today who carries one tag of each visibility."""
    db, actor, pid = world
    _give(db, actor, pid, _tag(db, actor, KEY, "visit_sheet_only", "access")["tag_id"],
          _tag(db, actor, EVERYWHERE)["tag_id"])
    return db, actor, pid, _visit(db, actor, pid)


def test_the_sheet_shows_both_tags_and_the_lists_only_the_shared_one(marked, tmp_path):
    db, _actor, pid, _row = marked
    for part in ("overview", ""):
        assert _read(db, "sheet", patient=str(pid), **({"part": part} if part else {}))["patient"]["tags"] == [KEY, EVERYWHERE]
    assert [row["tags"] for row in _read(db, "schedule", date=TODAY)["visits"]] == [[EVERYWHERE]]
    assert [row["tags"] for row in _read(db, "patients", directory="1")["items"]] == [[EVERYWHERE]]
    store = ledger.Ledger(str(tmp_path / "ledger.db"))
    store.close()
    view = mcs_view.View(ledger.publish_snapshot(str(tmp_path / "ledger.db"), str(tmp_path / "snapshots")))
    try:
        found = patient_directory.people(view, None, db, registry=REGISTRY)
    finally:
        view.close()
    assert [row["tags"] for row in found["items"]] == [[EVERYWHERE]]


def test_no_answer_but_the_visit_sheet_carries_a_tag_limited_to_it(marked):
    db, actor, pid, row = marked
    params = {"patient": str(pid), "patient_id": str(pid), "id": str(pid), "visit": str(row["visit_id"]), "month": TODAY[:7],
              **dict.fromkeys(("day", "date", "from", "to", "start", "end", "week"), TODAY)}
    leaked, answered = set(), set()
    for route in homecare_api.READS:
        for values in (params, {}, {"directory": "1"}, {"date": TODAY}, {"actor": str(actor), "tab": "audit"}):
            try:
                answer = _read(db, route, **values)
            except ValueError:
                continue
            answered.add(route)
            if KEY in json.dumps(answer, ensure_ascii=False, default=str):
                leaked.add(route)
    assert {"schedule", "visits", "patients", "patient", "audit-log", *WITH_SHEET_TAGS} <= answered
    # The audit trail names the tag where an administrator added it, and never which patient carries it.
    assert leaked - {"audit-log"} == WITH_SHEET_TAGS
    # The chat screen asks for its own part of the workspace, which names no tag at all.
    assert "tags" not in _read(db, "patient-workspace", patient=str(pid), part="chat")["patient"]
    given = db.execute("SELECT after_json FROM audit_events WHERE kind='patient_tag.update'").fetchall()
    assert given and all(set(json.loads(event[0])) == {"patient_id", "tag_ids"} for event in given)

    for form in ("print", "csv"):
        printed = _write(db, "output", {"actor": actor, "report": "daily-visits", "format": form,
                                        "fieldset": "address", "scope": {"date": TODAY}})
        text = printed.data.decode("utf-8-sig") if form == "csv" else json.dumps(printed, ensure_ascii=False)
        assert "合成 花子" in text and KEY not in text
    located = homecare_visit_map.targets(db, REGISTRY, actor, TODAY, allowed=None)
    assert located and KEY not in json.dumps(located, ensure_ascii=False, default=str)
    # The morning brief reads the day through this function.
    assert KEY not in json.dumps([dict(visit) for visit in visits.for_day(db, TODAY)], ensure_ascii=False)


def test_a_patient_without_a_tag_is_left_unmarked(world):
    db, actor, pid = world
    _visit(db, actor, pid)
    assert "tags" not in _read(db, "schedule", date=TODAY)["visits"][0]
    assert "tags" not in _read(db, "patients", directory="1")["items"][0]
    assert _read(db, "sheet", patient=str(pid))["patient"]["tags"] == []


def _queries(db, call):
    seen = []
    db.set_trace_callback(seen.append)
    try:
        call()
    finally:
        db.set_trace_callback(None)
    return seen


def test_the_tags_of_a_long_day_are_read_in_one_query(world):
    db, actor, pid = world
    tag = _tag(db, actor, "合成の印")["tag_id"]

    def tag_reads(expected):
        counts = []
        for route, key, params in (("schedule", "visits", {"date": TODAY}), ("patients", "items", {"directory": "1"})):
            answer = []
            seen = _queries(db, lambda route=route, params=params, answer=answer: answer.append(_read(db, route, **params)))
            assert sum("tags" in row for row in answer[0][key]) == expected[key]
            counts.append(sum("patient_tags" in query for query in seen))
        return counts

    _give(db, actor, pid, tag)
    _visit(db, actor, pid)
    assert tag_reads({"visits": 1, "items": 1}) == [1, 1]
    with homecare_store.transaction(db):
        for n in range(299):
            key = db.execute("INSERT INTO patients(name,phone,created_at,updated_at) VALUES(?,'0',1,1)",
                             (f"合成 患者{n}",)).lastrowid
            db.execute("INSERT INTO patient_tags(patient_id,tag_id,added_by,added_at) VALUES(?,?,?,1)", (key, tag, actor))
            if n < 39:
                db.execute("INSERT INTO visits(patient_id,staff_id,kind,visit_date,status,created_at,updated_at) "
                           "VALUES(?,?,'pharmacy.home_visit',?,'planned',1,1)", (key, actor, TODAY))
    shown = len(_read(db, "patients", directory="1")["items"])
    assert shown > 1
    assert tag_reads({"visits": 40, "items": shown}) == [1, 1]


def test_no_material_for_a_model_reads_a_patients_tags(db):
    world = reports.World(db)
    _give(db, world.pharmacist, world.pid, _tag(db, world.pharmacist, KEY, "visit_sheet_only", "access")["tag_id"])
    visit = world.visit()
    world.record(visit)
    memo = homecare_memos.add(db, visit["visit_id"], "合成のメモ。", actor=world.pharmacist)
    document = world.open(visit)
    collected = []

    def collect():
        collected.append(pharmacy_memo_draft.collect(db, {"id": memo["memo_id"]}))
        job = reports.pipeline.begin(db, REGISTRY, document["document_id"], actor=world.clerk, today=reports.TODAY)
        collected.append((job.materials, job.texts))

    queries = _queries(db, collect)
    assert len(collected) == 2 and KEY not in repr(collected)
    assert [query for query in queries if "patient_tags" in query] == []


def test_the_first_visit_that_took_place_stands_in_for_the_start_date(world):
    db, actor, pid = world

    def start():
        return _read(db, "sheet", patient=str(pid))["patient"]["first_visit_on"]

    _visit(db, actor, pid, "2026-12-01", status="planned")
    _visit(db, actor, pid, "2026-12-02", kind="pharmacy.task.collection", status="done")
    assert start() is None
    _visit(db, actor, pid, "2026-12-10", status="done")
    _visit(db, actor, pid, "2026-12-03", status="done")
    assert start() == "2026-12-03"
    assert records.get(db, "patient", pid)["care_started_on"] is None, "it is shown, never written to the register"


def test_the_care_period_is_two_dates_in_order(world):
    db, actor, pid = world

    def save(**values):
        return records.update(db, "patient", pid, values, actor=actor, registry=REGISTRY,
                              expected_version=records.get(db, "patient", pid)["version"])

    for wrong in ("2026-02-30", "2026/01/01", 20260101, True):
        _refused(["care_started_on"], save, care_started_on=wrong)
    saved = save(care_started_on="2026-01-05", care_ended_on="2026-01-05")
    assert (saved["care_started_on"], saved["care_ended_on"]) == ("2026-01-05", "2026-01-05")
    _refused(["care_ended_on"], save, care_ended_on="2026-01-04")
    cleared = save(care_started_on="", care_ended_on="")
    assert (cleared["care_started_on"], cleared["care_ended_on"]) == (None, None)
    _visit(db, actor, pid, "2026-12-03", status="done")
    _refused(["care_ended_on"], save, care_ended_on="2026-12-02")
    assert save(care_ended_on="2026-12-03")["care_ended_on"] == "2026-12-03"
