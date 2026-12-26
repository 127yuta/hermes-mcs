"""会議の種類ごとの項目をモジュールの子の表へ結ぶ口（#1183） — 合成の第2モジュールで確かめる。"""
from contextlib import closing
import dataclasses
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_modules
from homecare_modules import MeetingField, MeetingForm
import homecare_records as records
import homecare_schema_contract as contract
import homecare_store
import pharmacy_module

KIND = "nursing.service_meeting"
SQL = """CREATE TABLE nursing_meeting_replies (
  meeting_id INTEGER PRIMARY KEY REFERENCES patient_meetings(meeting_id),
  invitee TEXT NOT NULL CHECK (length(invitee) <= 60),
  reply TEXT NOT NULL,
  replied_on TEXT NOT NULL,
  urgent INTEGER NOT NULL
);
"""
FIELDS = (MeetingField("invitee", "招集の相手", limit=60, required=True),
          MeetingField("reply", "回答", "select", {"attend": "出席", "absent": "欠席"}),
          MeetingField("replied_on", "回答した日", "date"),
          MeetingField("urgent", "急ぎ", "checkbox"))
ENTERED = {"invitee": "合成の事業所", "reply": "attend", "replied_on": "2026-01-08", "urgent": True}
CORE_VALUES = {"meeting_date": "2026-01-10", "place": "合成の会場"}


def clean(db, values):
    if values["replied_on"] and not values["reply"]:
        raise records.InvalidFields(["reply"])
    return values


def save_tx(db, meeting_id, row, *, actor):
    db.execute("INSERT INTO nursing_meeting_replies VALUES(:id,:invitee,:reply,:replied_on,:urgent) "
               "ON CONFLICT(meeting_id) DO UPDATE SET invitee=:invitee,reply=:reply,replied_on=:replied_on,urgent=:urgent",
               {"id": meeting_id, **row})
    homecare_store.audit(db, actor, "nursing.meeting_reply.save", meeting_id, None, {"reply": row["reply"]})


def load(db, meeting_ids):
    marks, params = homecare_store.in_values(meeting_ids)
    return {row["meeting_id"]: {"invitee": row["invitee"], "reply": row["reply"], "replied_on": row["replied_on"],
                                "urgent": bool(row["urgent"])}
            for row in db.execute(f"SELECT * FROM nursing_meeting_replies WHERE meeting_id IN ({marks})", params)}


FORM = MeetingForm(FIELDS, clean, save_tx, load)


def nursing(folder, form=FORM, **slots):
    return homecare_modules.Module("nursing", "合成職種", migrations=folder, **{
        "meeting_kinds": {KIND: "合成 <会議>", "nursing.plain": "項目のない会議"},
        "tables": {"nursing_meeting_replies": contract.Table(contract.CHILD)},
        "api": SimpleNamespace(MEETING_FORMS={KIND: form}), **slots})


@pytest.fixture
def world(tmp_path):
    folder = tmp_path / "nursing_migrations"
    folder.mkdir()
    (folder / "0001_meeting_replies.sql").write_text(SQL, encoding="utf-8")
    registry = homecare_modules.Registry([pharmacy_module.MODULE, nursing(folder)])
    with closing(homecare_store.connect(tmp_path / "homecare.db", registry.modules)) as db:
        actor = records.create(db, "staff", {"name": "合成 事務", "qualifications": ["core.clerk"]}, actor=None,
                               registry=registry)["staff_id"]
        patient = records.create(db, "patient", {"name": "合成 花子", "kana": "ゴウセイ ハナコ", "phone": "000-0000-0000"},
                                 actor=actor, registry=registry)["patient_id"]
        yield SimpleNamespace(db=db, registry=registry, folder=folder, actor=actor, patient=patient)


def post(world, op, *, registry=None, allowed=None, **body):
    return homecare_api.write(world.db, "meeting." + op, {"actor": world.actor, **body},
                              registry=registry or world.registry, allowed=allowed, mcs_patients=list)


def create(world, kind=KIND, **values):
    return post(world, "create", patient=world.patient, values={**CORE_VALUES, "kind": kind, **values})["record"]


def update(world, row, *, registry=None, allowed=None, version=None, **values):
    return post(world, "update", id=row["meeting_id"], expected_version=version or row["version"], values=values,
                registry=registry, allowed=allowed)["record"]


def listed(world, route="meetings", registry=None, **params):
    return homecare_api.read(world.db, route, params or {"patient": world.patient},
                             registry=registry or world.registry, mcs_patients=list)["items"]


def refused(world, fields, write, *args, **values):
    """The write is refused naming ``fields`` and leaves every row as it was."""
    def state():
        return [[tuple(row) for row in world.db.execute(f"SELECT * FROM {table}")]
                for table in ("patient_meetings", "nursing_meeting_replies", "audit_events")]
    before = state()
    with pytest.raises(records.InvalidFields) as caught:
        write(world, *args, **values)
    assert caught.value.fields == fields
    assert state() == before


def with_form(world, **steps):
    """The same module with some step of its form replaced."""
    return homecare_modules.Registry([nursing(world.folder, dataclasses.replace(FORM, **steps))])


def test_the_items_are_saved_and_read_with_the_meeting(world):
    assert contract.lint_tables(world.db, world.registry.modules) == []
    row = create(world, module_values=ENTERED)
    plain = create(world, "core.care_team_meeting")
    assert row["module_part"] == ENTERED and row["place"] == "合成の会場"
    for rows in (listed(world), listed(world, "meetings-on", day="2026-01-10")):
        parts = {item["meeting_id"]: item.get("module_part") for item in rows}
        assert parts == {row["meeting_id"]: ENTERED, plain["meeting_id"]: None}
        assert all("module_part" in item or item["meeting_id"] == plain["meeting_id"] for item in rows)
    assert world.db.execute("SELECT count(*) FROM audit_events WHERE kind='nursing.meeting_reply.save'").fetchone()[0] == 1


@pytest.mark.parametrize("kind", sorted(homecare_modules.CONFERENCES))
def test_the_core_kinds_answer_as_they_do_without_the_module(world, kind):
    pharmacy_only = homecare_modules.Registry([pharmacy_module.MODULE])
    columns = {row["name"] for row in world.db.execute("PRAGMA table_info(patient_meetings)")} | {"staff_ids"}
    row = create(world, kind, conveyed_note="合成の要点", staff_ids=[world.actor])
    assert set(row) == columns and row["staff_ids"] == [world.actor] and row["conveyed_note"] == "合成の要点"
    changed = update(world, row, place="別の会場")
    assert changed == {**row, "place": "別の会場", "version": row["version"] + 1, "updated_at": changed["updated_at"]}
    for route, params, joined in (("meetings", {}, "organization_name"),
                                  ("meetings-on", {"day": "2026-01-10"}, "patient_name")):
        items = listed(world, route, **params)
        assert items == listed(world, route, registry=pharmacy_only, **params)
        assert [set(item) for item in items] == [columns | {joined}]


def test_an_update_shares_the_version_and_keeps_what_it_leaves_out(world):
    row = create(world, module_values=ENTERED)
    # Only the module's items change: the meeting's version still moves, so an older screen cannot overwrite them.
    changed = update(world, row, module_values={"reply": "absent"})
    assert changed["version"] == row["version"] + 1
    assert changed["module_part"] == {**ENTERED, "reply": "absent"}
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        update(world, row, module_values={"reply": "attend"})
    # Only the core's items change: the module's stay.
    moved = update(world, changed, place="別の会場")
    assert moved["place"] == "別の会場" and moved["module_part"] == changed["module_part"]


def test_a_meeting_reserved_without_the_items_takes_them_later(world):
    row = create(world)
    assert "module_part" not in row and "module_part" not in listed(world)[0]
    assert update(world, row, module_values=ENTERED)["module_part"] == ENTERED


@pytest.mark.parametrize("given, fields", [
    ({}, [f"{KIND}.invitee"]), ({"invitee": "　"}, [f"{KIND}.invitee"]), ({"invitee": "長" * 61}, [f"{KIND}.invitee"]),
    ({"invitee": 3, "reply": "unknown", "replied_on": "2026-02-30", "urgent": 1},
     [f"{KIND}.invitee", f"{KIND}.replied_on", f"{KIND}.reply", f"{KIND}.urgent"]),
    ({"invitee": "合成", "replied_on": "2026-01-08"}, [f"{KIND}.reply"]),   # the module's own rule
    ({"invitee": "合成", "other": "x"}, ["module_values"]), (None, ["module_values"]), ([], ["module_values"]),
])
def test_refused_items_store_nothing(world, given, fields):
    refused(world, fields, create, module_values=given)


def test_items_are_refused_for_a_kind_without_a_form(world):
    for kind in ("core.discharge_conference", "core.care_team_meeting", "core.death_conference", "nursing.plain"):
        refused(world, ["module_values"], create, kind, module_values={})


def test_a_failed_save_takes_the_meeting_back(world):
    def broken(db, meeting_id, row, *, actor):
        save_tx(db, meeting_id, row, actor=actor)
        raise sqlite3.IntegrityError("synthetic")

    row = create(world, module_values=ENTERED)
    registry = with_form(world, save_tx=broken)
    with pytest.raises(sqlite3.IntegrityError):
        update(world, row, registry=registry, place="別の会場", module_values={"reply": "absent"})
    with pytest.raises(sqlite3.IntegrityError):
        post(world, "create", registry=registry, patient=world.patient,
             values={**CORE_VALUES, "kind": KIND, "module_values": ENTERED})
    assert [(item["place"], item["version"], item["module_part"]) for item in listed(world)] == [
        ("合成の会場", row["version"], ENTERED)]


def test_a_kind_with_stored_items_cannot_change(world):
    row = create(world, module_values=ENTERED)
    refused(world, ["kind"], update, row, kind="core.care_team_meeting")
    # The same while the module is disabled: its record would be left where no screen shows it.
    disabled = homecare_modules.Registry([pharmacy_module.MODULE], bundled=world.registry.modules[1:])
    refused(world, ["kind"], update, row, registry=disabled, kind="core.care_team_meeting")
    empty = create(world)
    assert update(world, empty, kind="core.care_team_meeting")["kind"] == "core.care_team_meeting"


def test_a_disabled_module_leaves_the_core_items_only(world):
    create(world, module_values=ENTERED)
    disabled = homecare_modules.Registry([pharmacy_module.MODULE], bundled=world.registry.modules[1:])
    item = listed(world, registry=disabled)[0]
    assert item["place"] == "合成の会場" and not {"module_part", "module_part_unavailable"} & set(item)
    assert "meeting_forms" not in disabled.describe()


@pytest.mark.parametrize("answer", [
    lambda db, ids: db.execute("SELECT * FROM nursing_absent"), lambda db, ids: None,
    lambda db, ids: {ids[0]: {"invitee": "合成"}}, lambda db, ids: {ids[0] + 1: ENTERED},
])
def test_an_unreadable_part_is_not_shown_as_missing(world, answer):
    row = create(world, module_values=ENTERED)
    registry = with_form(world, load=answer)
    item = listed(world, registry=registry)[0]
    assert item["module_part_unavailable"] is True and "module_part" not in item
    assert update(world, row, registry=registry, place="別の会場")["place"] == "別の会場"
    # What depends on the stored items is refused by name instead of failing or overwriting them.
    row = listed(world)[0]
    refused(world, ["kind"], update, row, registry=registry, kind="core.care_team_meeting")
    refused(world, ["module_values"], update, row, registry=registry, module_values={"reply": "absent"})
    assert listed(world)[0]["module_part"] == ENTERED


@pytest.mark.parametrize("answer", [None, [], "invitee"])
def test_a_clean_that_returns_no_row_is_not_taken_as_untouched(world, answer):
    registry = with_form(world, clean=lambda db, values: answer)
    with pytest.raises(ValueError, match="malformed meeting form row"):
        post(world, "create", registry=registry, patient=world.patient,
             values={**CORE_VALUES, "kind": KIND, "module_values": ENTERED})
    assert listed(world) == []


def test_the_items_are_read_once_per_kind(world):
    asked = []
    registry = with_form(world, load=lambda db, ids: asked.append(ids) or load(db, ids))
    ids = {create(world, module_values=ENTERED)["meeting_id"] for _ in range(3)}
    create(world, "core.care_team_meeting")
    assert len(listed(world, registry=registry)) == 4
    assert len(asked) == 1 and set(asked[0]) == ids


def test_a_patient_outside_the_scope_is_refused(world):
    row = create(world, module_values=ENTERED)
    with pytest.raises(ValueError, match="project_not_allowed"):
        update(world, row, allowed={99}, module_values={"reply": "absent"})
    with pytest.raises(ValueError, match="project_not_allowed"):
        post(world, "create", allowed={99}, patient=world.patient,
             values={**CORE_VALUES, "kind": KIND, "module_values": ENTERED})
    assert homecare_api.read(world.db, "meetings-on", {"day": "2026-01-10"}, registry=world.registry, allowed={99},
                             mcs_patients=list)["items"] == []
    assert [item["module_part"] for item in listed(world)] == [ENTERED]


def test_the_answer_document_names_the_modules_kind(world):
    row = create(world)
    document = post(world, "answer-document", id=row["meeting_id"], expected_version=row["version"])["document"]
    assert document["title"] == "合成 <会議> 照会回答書"
    assert "<h1>合成 &lt;会議&gt; 照会回答書</h1>" in document["html"]


def test_the_browser_gets_the_declared_items(world):
    form = homecare_api.read(world.db, "meta", {}, registry=world.registry)["meeting_forms"][KIND]
    assert [item["key"] for item in form] == ["invitee", "reply", "replied_on", "urgent"]
    assert form[0] == {"key": "invitee", "label": "招集の相手", "type": "text", "options": {}, "limit": 60,
                       "required": True}
    assert "meeting_forms" not in homecare_modules.Registry([pharmacy_module.MODULE]).describe()


@pytest.mark.parametrize("forms", [
    [], {"nursing.unknown": FORM}, {"core.care_team_meeting": FORM}, {KIND: FIELDS},
])
def test_the_registry_refuses_a_form_its_module_does_not_declare(forms):
    broken = nursing(None, api=SimpleNamespace(MEETING_FORMS=forms))
    with pytest.raises(ValueError, match="meeting forms|do not declare"):
        homecare_modules.Registry([], bundled=[broken])


@pytest.mark.parametrize("declare", [
    lambda: MeetingField("Bad.key", "合成", limit=10), lambda: MeetingField("note", "", limit=10),
    lambda: MeetingField("note", "合成"), lambda: MeetingField("note", "合成", limit=2001),
    lambda: MeetingField("day", "合成", "date", limit=10), lambda: MeetingField("pick", "合成", "select"),
    lambda: MeetingField("pick", "合成", "number"), lambda: MeetingField("flag", "合成", "checkbox", required=True),
    lambda: MeetingForm((), clean, save_tx, load), lambda: MeetingForm((FIELDS[0], FIELDS[0]), clean, save_tx, load),
    lambda: MeetingForm(FIELDS, clean, None, load),
])
def test_a_malformed_declaration_is_refused(declare):
    with pytest.raises(ValueError, match="malformed meeting"):
        declare()
