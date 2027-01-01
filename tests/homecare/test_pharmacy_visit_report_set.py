"""訪問の報告書の宛先のセットをそろえる処理と、作成前の材料の読取り（pharmacy_visit_report_set） — 完全合成。"""
import pytest

import homecare_api
import homecare_document_lifecycle as lifecycle
import homecare_documents as documents
import homecare_links
import homecare_organizations as organizations
import homecare_records
import homecare_store
import homecare_testkit
import pharmacy_copy as copying
import pharmacy_records_reports as records_reports
import pharmacy_visit_report_set as report_set
from homecare_document_context import ContextError
from homecare_document_contract import ContractError
from homecare_store import Conflict
from test_pharmacy_visit_report import REGISTRY, TODAY, World

OFFICE = "合成 薬局"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    db = homecare_testkit.connect(tmp_path / "homecare.db")
    made = World(db)
    made.setting("core.office.name", OFFICE)
    made.setting("pharmacy.report.document_form", True)
    yield made
    db.close()


def contact_of(world, organization_id):
    return world.db.execute("SELECT contact_id FROM patient_organizations WHERE patient_id=? AND organization_id=? "
                            "AND ended_on IS NULL", (world.pid, organization_id)).fetchone()["contact_id"]


def both(world):
    return [{"organization_id": world.physician, "contact_id": None, "relation": "physician"},
            {"organization_id": world.manager, "contact_id": contact_of(world, world.manager), "relation": "caremanager"}]


def transfer(recipient, shown):
    return dict(recipient, retarget={key: shown[key] for key in ("document_id", "version")})


def done_record(world, **visit):
    record = world.record(world.visit(**visit))
    return record


def prepare(world, record, recipients=None, **kwargs):
    visit = world.db.execute("SELECT version FROM visits WHERE visit_id=?", (record["visit_id"],)).fetchone()
    current = world.db.execute("SELECT version FROM pharmacy_visit_records WHERE record_id=?",
                               (record["record_id"],)).fetchone()
    options = {"expected_record_version": current["version"], "expected_visit_version": visit["version"],
               "recipients": both(world) if recipients is None else recipients, "actor": world.clerk, "today": TODAY}
    return report_set.prepare(world.db, REGISTRY, record["record_id"], **(options | kwargs))


def states(result):
    return {entry["relation"]: entry["state"] for entry in result["results"]}


def count(world):
    return world.db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]


def versions(world):
    return dict(world.db.execute("SELECT recipient_relation,version FROM documents").fetchall())


# ---- そろえる ----

def test_both_recipients_open_in_one_call_and_another_call_changes_nothing(world):
    world.coverage()
    record = done_record(world)
    first = prepare(world, record)
    assert states(first) == {"physician": "created", "caremanager": "created"}
    assert count(world) == 2
    before = versions(world)
    again = prepare(world, record)
    assert states(again) == {"physician": "kept", "caremanager": "kept"}
    assert {entry["document_id"] for entry in again["results"]} == {entry["document_id"] for entry in first["results"]}
    assert (count(world), versions(world)) == (2, before)



# ---- 一番伝えたいこと ----

KEY = "合成の伝えたいこと。家族が服薬を手伝い始めた。"


def key_messages(world):
    return {row["recipient_relation"]: documents.get(world.db, REGISTRY, row["document_id"], today=TODAY)["values"].get(
        "key_message") for row in world.db.execute("SELECT document_id,recipient_relation FROM documents")}


def test_one_key_message_goes_into_every_new_draft_and_never_over_an_existing_one(world):
    record = done_record(world)
    assert states(prepare(world, record, [both(world)[0]], key_message=KEY, actor=world.pharmacist)) == {
        "physician": "created"}
    assert key_messages(world) == {"physician": KEY}
    # 医師あては既にあるので変えず、新しく開いたケアマネジャーあてにだけ今回の文が入る。
    again = prepare(world, record, key_message="合成の別の文", actor=world.pharmacist)
    assert states(again) == {"physician": "kept", "caremanager": "created"}
    assert key_messages(world) == {"physician": KEY, "caremanager": "合成の別の文"}
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    assert {entry["relation"]: entry["document"]["key_message"] for entry in shown["recipients"]} == key_messages(world)


def test_both_recipients_receive_the_same_thousand_character_message(world):
    record = done_record(world)
    message = "合成" * 500
    assert states(prepare(world, record, key_message=message, actor=world.pharmacist)) == {
        "physician": "created", "caremanager": "created"}
    assert key_messages(world) == {"physician": message, "caremanager": message}


def test_a_key_message_from_someone_who_is_not_a_pharmacist_opens_nothing(world):
    record = done_record(world)
    with pytest.raises(ValueError, match="not_qualified"):
        prepare(world, record, key_message=KEY, actor=world.clerk)
    assert count(world) == 0
    with pytest.raises(homecare_records.InvalidFields):
        prepare(world, record, key_message="長" * 1001, actor=world.pharmacist)
    with pytest.raises(homecare_records.InvalidFields):
        prepare(world, record, key_message=None, actor=world.pharmacist)
    assert count(world) == 0
    # 空白だけの文は書かれていないのと同じで、誰でも作れる。
    assert states(prepare(world, record, key_message=" \n　", actor=world.clerk)) == {
        "physician": "created", "caremanager": "created"}
    assert key_messages(world) == {"physician": None, "caremanager": None}

def test_a_failed_generation_keeps_the_other_and_a_second_call_continues(world, monkeypatch):
    record = done_record(world)
    begin = report_set.pipeline.begin
    failing = {"physician"}

    def flaky(db, registry, document_id, **kwargs):
        if documents.row(db, document_id)["recipient_relation"] in failing:
            raise ContextError("evidence_missing")
        return begin(db, registry, document_id, **kwargs)

    monkeypatch.setattr(report_set.pipeline, "begin", flaky)
    first = prepare(world, record)
    assert states(first) == {"physician": "failed", "caremanager": "created"}
    assert [entry["code"] for entry in first["results"] if entry["state"] == "failed"] == ["evidence_missing"]
    assert count(world) == 2  # 開いた下書きは残る
    failing.clear()
    assert states(prepare(world, record)) == {"physician": "regenerated", "caremanager": "kept"}


@pytest.mark.parametrize("stale", ["expected_record_version", "expected_visit_version", "expected_visit_created_at"])
def test_a_stale_record_or_visit_version_opens_nothing(world, stale):
    record = done_record(world)
    for wrong in (99, None, "1"):
        with pytest.raises(Conflict, match="version_conflict"):
            prepare(world, record, **{stale: wrong})
    assert count(world) == 0


def test_an_unlinked_recipient_opens_none_of_the_set(world):
    record = done_record(world)
    other = organizations.create(world.db, {"name": "合成 別の医院", "kind": "medical"},
                                 actor=world.pharmacist)["organization_id"]
    with pytest.raises(ContextError, match="unlinked_recipient"):
        prepare(world, record, [both(world)[1], {"organization_id": other, "contact_id": None, "relation": "physician"}])
    assert count(world) == 0


def test_a_recipient_must_match_the_current_link_including_its_contact(world):
    record = done_record(world)
    with homecare_store.transaction(world.db):  # 医師の事業所に担当者は居るが、結びつきには担当者が無い
        stray = organizations.add_contact_tx(world.db, {"organization_id": world.physician, "name": "合成 別の担当"},
                                             actor=world.pharmacist)["contact_id"]
    physician, manager = both(world)
    for wrong in ([{**physician, "contact_id": stray}, manager], [physician, {**manager, "contact_id": None}]):
        with pytest.raises(ContextError, match="unlinked_recipient"):
            prepare(world, record, wrong)
    assert count(world) == 0


def succeed(world, organization_id, relation="caremanager"):
    """同じ事業所の中の担当交代: 今の結びつきを12月14日で終え、後任の担当者と12月15日から結び直す。"""
    link = world.db.execute("SELECT link_id,version FROM patient_organizations WHERE organization_id=? AND ended_on IS NULL",
                            (organization_id,)).fetchone()
    with homecare_store.transaction(world.db):
        organizations.end_link_tx(world.db, link["link_id"], "2026-12-14", expected_version=link["version"],
                                  actor=world.pharmacist)
        newer = organizations.add_contact_tx(world.db, {"organization_id": organization_id, "name": "合成 後任"},
                                             actor=world.pharmacist)["contact_id"]
        organizations.link_tx(world.db, {"patient_id": world.pid, "organization_id": organization_id,
                                         "relation": relation, "contact_id": newer, "started_on": "2026-12-15"},
                              actor=world.pharmacist)
    return newer


def document_of(result, relation):
    return next(entry["document_id"] for entry in result["results"] if entry["relation"] == relation)


def test_a_successor_in_the_same_office_takes_over_the_draft(world):
    record = done_record(world)
    first = prepare(world, record)
    newer = succeed(world, world.manager)
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    manager = next(entry for entry in shown["recipients"] if entry["relation"] == "caremanager")
    assert manager["document"]["retarget"] and not manager["former"]
    doctor, successor = both(world)
    again = prepare(world, record, [doctor, transfer(successor, manager["document"])])
    assert states(again)["caremanager"] == "regenerated" and count(world) == 2
    assert document_of(again, "caremanager") == document_of(first, "caremanager")
    assert documents.row(world.db, document_of(again, "caremanager"))["recipient_contact_id"] == newer


def test_a_report_confirmed_to_the_predecessor_is_read_only_and_a_new_one_goes_to_the_successor(world):
    record = done_record(world)
    first = prepare(world, record)
    held = document_of(first, "caremanager")
    confirmed = world.confirm(documents.get(world.db, REGISTRY, held, today=TODAY))
    succeed(world, world.manager)
    with pytest.raises(ContextError, match="unlinked_recipient"), homecare_store.transaction(world.db):
        lifecycle.start_correction_tx(world.db, REGISTRY, held, "合成の理由", expected_version=confirmed["version"],
                                      actor=world.pharmacist, today=TODAY)
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    manager = next(entry for entry in shown["recipients"] if entry["relation"] == "caremanager")
    assert manager["former"] == [{"document_id": held, "status": "confirmed", "contact": "合成 担当"}]
    assert manager["document"] is None and not manager["selected"]
    again = prepare(world, record)
    assert states(again)["caremanager"] == "created" and document_of(again, "caremanager") != held
    assert count(world) == 3 and documents.row(world.db, held)["version"] == confirmed["version"]


def test_a_predecessor_now_at_another_office_does_not_supply_a_contact_name(world):
    record = done_record(world)
    previous = contact_of(world, world.manager)
    held = document_of(prepare(world, record), "caremanager")
    world.confirm(documents.get(world.db, REGISTRY, held, today=TODAY))
    succeed(world, world.manager)
    world.db.execute("UPDATE organization_contacts SET organization_id=?,name='合成 別事業所' WHERE contact_id=?",
                     (world.physician, previous))
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    manager = next(entry for entry in shown["recipients"] if entry["relation"] == "caremanager")
    assert manager["former"] == [{"document_id": held, "status": "confirmed", "contact": ""}]
    assert not manager["selected"]


def test_an_existing_document_does_not_skip_the_check_of_its_recipient(world):
    record = done_record(world)
    first = prepare(world, record)
    world.confirm(documents.get(world.db, REGISTRY, document_of(first, "physician"), today=TODAY))
    link = world.db.execute("SELECT link_id,version FROM patient_organizations WHERE organization_id=?",
                            (world.physician,)).fetchone()
    with homecare_store.transaction(world.db):
        organizations.end_link_tx(world.db, link["link_id"], "2026-12-14", expected_version=link["version"],
                                  actor=world.pharmacist)
    succeed(world, world.manager)
    before = versions(world)
    with pytest.raises(ContextError, match="unlinked_recipient"):
        prepare(world, record)  # 医師あては結びつきが終わった。ケアマネジャーあても開かない
    assert (count(world), versions(world)) == (2, before)


@pytest.mark.parametrize("change", ["record_version", "visit_created_at"])
def test_a_correction_between_two_generations_fails_the_rest_and_the_made_one(world, monkeypatch, change):
    visit = world.visit()
    record = world.record(visit)
    complete = report_set.pipeline.complete

    def correcting(db, registry, job, **kwargs):
        made = complete(db, registry, job, **kwargs)
        if change == "record_version":
            db.execute("UPDATE pharmacy_visit_records SET version=version+1 WHERE record_id=?", (record["record_id"],))
        else:
            db.execute("UPDATE visits SET created_at=created_at+1 WHERE visit_id=?", (visit["visit_id"],))
        return made

    monkeypatch.setattr(report_set.pipeline, "complete", correcting)
    result = prepare(world, record, expected_visit_created_at=visit["created_at"])
    assert states(result) == {"caremanager": "failed", "physician": "failed"}
    assert [r["relation"] for r in result["results"] if r.get("attempted") is False] == ["caremanager"]
    codes = {entry["relation"]: entry["code"] for entry in result["results"]}
    assert codes["caremanager"] == "version_conflict"  # 医師あての後の訂正で、残りは作らない
    assert codes["physician"] == "version_conflict"  # 作った医師あても、最後の確かめで版が変わっている


def test_a_correction_while_the_materials_are_read_makes_nothing(world, monkeypatch):
    record = done_record(world)
    begin = report_set.pipeline.begin

    def late(db, registry, document_id, *, on_start, **kwargs):
        def corrected(session_id):
            # 材料を読んだ後、束縛を保存する直前に訂正が入った。
            db.execute("UPDATE pharmacy_visit_records SET version=version+1 WHERE record_id=?", (record["record_id"],))
            on_start(session_id)
        return begin(db, registry, document_id, on_start=corrected, **kwargs)

    monkeypatch.setattr(report_set.pipeline, "begin", late)
    result = prepare(world, record)
    assert states(result) == {"caremanager": "failed", "physician": "failed"}
    assert {entry["code"] for entry in result["results"]} == {"version_conflict"}
    assert [r["relation"] for r in result["results"] if r.get("attempted") is False] == ["caremanager"]
    assert not world.db.execute("SELECT 1 FROM document_sessions WHERE state='running'").fetchone()
    assert not any(documents.row(world.db, entry["document_id"])["binding_json"] for entry in result["results"])


def test_a_kept_document_tells_the_problems_it_still_has(world):
    record = done_record(world)
    first = prepare(world, record)
    physician = next(entry["document_id"] for entry in first["results"] if entry["relation"] == "physician")
    world.confirm(documents.get(world.db, REGISTRY, physician, today=TODAY))
    world.rx("2026-12-05")  # 確定の後に、この訪問で選ぶ処方が増えた
    again = prepare(world, record)
    kept, = [entry for entry in again["results"] if entry["relation"] == "physician"]
    assert kept["state"] == "kept" and "evidence_corrected" in kept["problems"]


def test_a_selection_saved_while_generating_is_not_answered_as_made(world, monkeypatch):
    dropped = world.rx("2026-12-01")
    record = done_record(world)
    complete = report_set.pipeline.complete

    def choosing(db, registry, job, **kwargs):
        made = complete(db, registry, job, **kwargs)
        if documents.row(db, job.document_id)["recipient_relation"] == "physician":
            world.save({"document_id": job.document_id}, {"prescription_excluded": [str(dropped["prescription_id"])]})
        return made

    monkeypatch.setattr(report_set.pipeline, "complete", choosing)
    result = prepare(world, record)
    assert states(result) == {"caremanager": "created", "physician": "failed"}
    assert [entry["code"] for entry in result["results"] if entry["relation"] == "physician"] == ["selection_changed"]


def test_confirmed_and_correcting_documents_are_not_touched(world):
    record = done_record(world)
    first = prepare(world, record)
    physician = next(entry["document_id"] for entry in first["results"] if entry["relation"] == "physician")
    confirmed = world.confirm(documents.get(world.db, REGISTRY, physician, today=TODAY))
    again = prepare(world, record)
    assert [entry for entry in again["results"] if entry["relation"] == "physician"][0]["status"] == "confirmed"
    assert documents.row(world.db, physician)["version"] == confirmed["version"]
    with homecare_store.transaction(world.db):
        correcting = lifecycle.start_correction_tx(world.db, REGISTRY, physician, "合成の理由",
                                                   expected_version=confirmed["version"], actor=world.pharmacist,
                                                   today=TODAY)
    third = prepare(world, record)
    assert [entry["state"] for entry in third["results"] if entry["relation"] == "physician"] == ["kept"]
    assert documents.row(world.db, physician)["version"] == correcting["version"]


# ---- 範囲と止める条件 ----

def test_materials_do_not_mix_another_patients_visit_or_another_offices_contact(world):
    record = done_record(world)
    world.db.execute("UPDATE patient_organizations SET contact_id=? WHERE organization_id=?",
                     (contact_of(world, world.manager), world.physician))
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    created_at, = world.db.execute("SELECT created_at FROM visits WHERE visit_id=?", (record["visit_id"],)).fetchone()
    assert shown["visit"]["created_at"] == created_at
    assert [candidate["relation"] for candidate in shown["recipients"]] == ["caremanager"]
    other = homecare_records.create(world.db, "patient", {"name": "合成 別人", "phone": "0"}, actor=world.pharmacist,
                                    registry=REGISTRY)["patient_id"]
    world.db.execute("UPDATE visits SET patient_id=? WHERE visit_id=?", (other, record["visit_id"]))
    with pytest.raises(ValueError, match="^not_found$"):
        report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    with pytest.raises(ValueError, match="^not_found$"):
        prepare(world, record)
    assert count(world) == 0


def test_outside_the_scope_and_a_missing_record_answer_the_same(world):
    record = done_record(world)
    for record_id, allowed in ((record["record_id"], frozenset()), (record["record_id"] + 99, None), ("1", None)):
        with pytest.raises(ValueError, match="^not_found$"):
            report_set.materials(world.db, REGISTRY, record_id, allowed=allowed, today=TODAY)
        with pytest.raises(ValueError, match="^not_found$"):
            report_set.prepare(world.db, REGISTRY, record_id, expected_record_version=1, expected_visit_version=1,
                               recipients=both(world), actor=world.clerk, allowed=allowed, today=TODAY)
    assert count(world) == 0


def test_an_unconfirmed_record_a_missing_office_name_and_bad_recipients_stop_the_set(world):
    unconfirmed = world.record(world.visit(), confirm=False)
    assert "not_confirmed" in report_set.materials(world.db, REGISTRY, unconfirmed["record_id"], today=TODAY)["blockers"]
    with pytest.raises(Conflict, match="not_confirmed"):
        prepare(world, unconfirmed)
    record = done_record(world, day="2026-12-11")
    world.setting("core.office.name", "")
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    assert shown["blockers"] == ["office_profile_missing"]
    assert shown["office_missing"] == ["name", "address", "phone", "fax"]
    with pytest.raises(Conflict, match="office_profile_missing"):
        prepare(world, record)
    world.setting("core.office.name", OFFICE)
    for recipients in ([], [{"organization_id": world.physician, "relation": "nursing"}],
                       [both(world)[0], both(world)[0]], "physician"):
        with pytest.raises(homecare_records.InvalidFields):
            prepare(world, record, recipients)
    assert count(world) == 0


def test_an_old_form_for_another_patient_cannot_be_shown_or_acknowledged(world):
    record = done_record(world)
    world.setting("pharmacy.report.document_form", False)
    with homecare_store.transaction(world.db):
        old = records_reports.draft_report_tx(world.db, REGISTRY, record["record_id"], "physician", actor=world.clerk)
    world.setting("pharmacy.report.document_form", True)
    other = homecare_records.create(world.db, "patient", {"name": "合成 別人", "phone": "0"}, actor=world.pharmacist,
                                    registry=REGISTRY)["patient_id"]
    world.db.execute("UPDATE pharmacy_reports SET patient_id=? WHERE report_id=?", (other, old["report_id"]))
    with pytest.raises(ValueError, match="^not_found$"):
        report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    with pytest.raises(ValueError, match="^not_found$"):
        prepare(world, record, seen_old_reports=[old["report_id"]])
    assert count(world) == 0


def test_an_old_form_report_for_the_same_recipient_must_be_seen_first(world):
    record = done_record(world)
    with homecare_store.transaction(world.db):
        world.setting("pharmacy.report.document_form", False)
        old = records_reports.draft_report_tx(world.db, REGISTRY, record["record_id"], "physician", actor=world.clerk)
    world.setting("pharmacy.report.document_form", True)
    blocked = prepare(world, record)
    assert blocked["results"] == [] and count(world) == 0
    assert blocked["old_reports"] == [{"report_id": old["report_id"], "recipient_kind": "physician", "status": "draft"}]
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    assert [len(entry["old_reports"]) for entry in shown["recipients"]] == [0, 1]  # 並びはケアマネジャー、医師
    checked = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY, preview_actor=world.clerk)
    assert [entry["relation"] for entry in checked["recipients"] if "preview" in entry] == ["caremanager"]
    assert states(prepare(world, record, seen_old_reports=[old["report_id"]])) == {
        "physician": "created", "caremanager": "created"}


# ---- 未保存の書面 ----

def _read_preview(world, record, *, allowed=None, context=None):
    params = {"record_id": str(record["record_id"]), "actor": str(world.clerk), "preview": "1"}
    return homecare_api.read(world.db, "pharmacy/visit-report-materials", params, registry=REGISTRY, allowed=allowed,
                             actor_context=context)


def test_preview_matches_new_drafts_without_a_write_or_suggestion(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    world.coverage()
    world.rx("2026-12-01")
    record = done_record(world)
    homecare_links.link(world.db, world.pid, 11, actor=world.pharmacist)
    params = {"record_id": str(record["record_id"])}
    before = world.db.total_changes

    def forbidden(*args, **kwargs):
        pytest.fail("a materials read must not start a job or ask for suggestions")

    with monkeypatch.context() as held:
        held.setattr(report_set.pipeline, "begin", forbidden)
        held.setattr(report_set.pipeline, "_candidates", forbidden)
        world.db.execute("PRAGMA query_only=ON")
        try:
            with monkeypatch.context() as default:
                default.setattr(report_set.pipeline, "preview", forbidden)
                normal = homecare_api.read(world.db, "pharmacy/visit-report-materials", params, registry=REGISTRY)
                assert all("preview" not in entry for entry in normal["recipients"])
            shown = _read_preview(world, record, allowed={11})
        finally:
            world.db.execute("PRAGMA query_only=OFF")
    previews = {entry["relation"]: entry.pop("preview") for entry in shown["recipients"]}
    assert shown == normal
    assert world.db.total_changes == before and count(world) == 0
    assert set(previews) == {"physician", "caremanager"}
    for result in prepare(world, record)["results"]:
        paper = previews[result["relation"]]
        draft = documents.get(world.db, REGISTRY, result["document_id"], today=TODAY)
        assert set(paper) == {"patient_id", "visit_id", "recipient", "status", "kind", "schema_version",
                              "form", "values", "header"}
        assert paper["form"] == [field for field in draft["form"] if field["paper"] != "none"]
        assert [field["item"] for field in paper["form"] if field["paper"] == "lead"] == ["key_message"]
        assert "key_message" not in paper["values"]
        assert all(paper[key] == draft[key] for key in paper if key != "form")
    assert all("preview" not in entry for entry in _read_preview(world, record)["recipients"])


def test_preview_checks_scope_operator_and_clinical_draft_permission(world):
    record = done_record(world)
    with pytest.raises(ValueError, match="project_not_allowed"):
        _read_preview(world, record, allowed=set())
    with pytest.raises(ValueError, match="actor_required"):
        _read_preview(world, record, context={"auth_method": "session", "staff_id": world.pharmacist})
    with pytest.raises(ValueError, match="auth_required"):
        _read_preview(world, record, context={"auth_method": "none", "resident": False})
    assert count(world) == 0


def test_preview_excludes_blocked_and_disabled_forms(world, monkeypatch):
    unconfirmed = world.record(world.visit(), confirm=False)
    record = done_record(world, day="2026-12-11")
    monkeypatch.setattr(report_set.pipeline, "preview", lambda *a, **kw: pytest.fail("ineligible draft"))
    assert all("preview" not in e for e in _read_preview(world, unconfirmed)["recipients"])
    world.setting("core.office.name", "")
    assert all("preview" not in e for e in _read_preview(world, record)["recipients"])
    world.setting("core.office.name", OFFICE)
    world.setting("pharmacy.report.document_form", False)
    assert all("preview" not in e for e in _read_preview(world, record)["recipients"])


@pytest.mark.parametrize("purpose", [None, "doctor", "care_manager"])
def test_preview_never_copies_a_personal_statement_even_to_a_permitted_recipient(world, purpose):
    from test_pharmacy_record_disclosure import QUOTE, SAFE, register, setup_record

    visit, key = setup_record(world)
    register(world, visit, purpose)
    shown = report_set.materials(world.db, REGISTRY, key, today=TODAY, preview_actor=world.clerk)
    assert len(shown["recipients"]) == 2
    for entry in shown["recipients"]:
        assert entry["preview"]["values"]["consultation"] == SAFE
        assert QUOTE not in str(entry["preview"])


def test_preview_withholds_only_the_recipient_whose_disclosure_check_fails(world, monkeypatch):
    record = done_record(world)
    checked = []

    def check(db, key, patient, relation, values, *, generating, source_version):
        assert generating and patient == world.pid and key == record["record_id"]
        checked.append(relation)
        return relation == "physician"

    monkeypatch.setattr(report_set.visit_report, "shareable", check)
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY, preview_actor=world.pharmacist)
    assert sorted(checked) == ["caremanager", "physician"]
    assert [entry["relation"] for entry in shown["recipients"] if "preview" in entry] == ["physician"]


# ---- 材料 ----

@pytest.mark.parametrize("visit, coverage, selected, reason", [
    ({}, {"kind": "care"}, {"physician", "caremanager"}, "care_insurance"),
    ({}, {"kind": "medical", "care_level": ""}, {"physician"}, "medical_insurance"),
    ({}, None, set(), "no_coverage"),
    ({"kind": "pharmacy.emergency_visit"}, {"kind": "care"}, set(), "emergency_visit"),
    ({"kind": "pharmacy.transition_initial"}, None, {"physician", "caremanager"}, "transition_initial"),
])
def test_the_first_selection_follows_the_visit_and_the_insurance(world, visit, coverage, selected, reason):
    if coverage is not None:
        world.coverage(**coverage)
    record = done_record(world, **visit)
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    assert shown["record"]["patient_id"] == world.pid
    assert shown["selection_reason"] == reason
    assert {entry["relation"] for entry in shown["recipients"] if entry["selected"]} == selected
    assert [entry["relation"] for entry in shown["recipients"]] == ["caremanager", "physician"]


def test_recipients_this_version_cannot_make_are_named_with_a_reason(world):
    world.link("合成 訪問看護", "nursing", "nursing")
    record = done_record(world)
    unsupported = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)["unsupported"]
    assert {entry["recipient"] for entry in unsupported} == {"other_physician", "dentist", "nursing"}
    assert {entry["code"] for entry in unsupported} == {"recipient_not_supported"}


def test_the_materials_list_the_prescriptions_and_a_moved_selection_makes_the_drafts_again(world):
    first = world.rx("2026-12-01")
    record = done_record(world)
    prepare(world, record)
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    assert [row["prescription_id"] for row in shown["prescriptions"]["items"]] == [first["prescription_id"]]
    assert [entry["document"]["problems"] for entry in shown["recipients"]] == [[], []]
    later = world.rx("2026-12-05")  # 下書きの後に登録した処方で、選び方の結果が変わる
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    assert all("evidence_corrected" in entry["document"]["problems"] for entry in shown["recipients"])
    assert states(prepare(world, record)) == {"physician": "regenerated", "caremanager": "regenerated"}
    shown = report_set.materials(world.db, REGISTRY, record["record_id"], today=TODAY)
    # 前の訪問が無いので、この訪問日までのいちばん新しい定期の処方だけが載る
    assert [row["prescription_id"] for row in shown["prescriptions"]["items"]] == [later["prescription_id"]]
    assert [entry["document"]["problems"] for entry in shown["recipients"]] == [[], []]


def test_a_report_to_a_replaced_care_manager_stays_readable_but_cannot_be_corrected(world):
    record = done_record(world)
    first = prepare(world, record)
    manager = next(entry["document_id"] for entry in first["results"] if entry["relation"] == "caremanager")
    confirmed = world.confirm(documents.get(world.db, REGISTRY, manager, today=TODAY))
    link = world.db.execute("SELECT link_id,version FROM patient_organizations WHERE organization_id=?",
                            (world.manager,)).fetchone()
    with homecare_store.transaction(world.db):
        organizations.end_link_tx(world.db, link["link_id"], "2026-12-15", expected_version=link["version"],
                                  actor=world.pharmacist)
    assert documents.get(world.db, REGISTRY, manager, today=TODAY)["status"] == "confirmed"
    with pytest.raises(ContextError, match="unlinked_recipient"), homecare_store.transaction(world.db):
        lifecycle.start_correction_tx(world.db, REGISTRY, manager, "合成の理由", expected_version=confirmed["version"],
                                      actor=world.pharmacist, today=TODAY)
    assert documents.row(world.db, manager)["status"] == "confirmed"


# ---- 設定と経路 ----

def request_for(world, record):
    shown = homecare_api.read(world.db, "pharmacy/visit-report-materials", {"record_id": str(record["record_id"])},
                              registry=REGISTRY)
    assert shown == report_set.materials(world.db, REGISTRY, record["record_id"])
    return {"record_id": record["record_id"], "expected_record_version": shown["record"]["version"],
            "expected_visit_version": shown["visit"]["version"], "recipients": both(world), "seen_old_reports": []}


def write(world, op, body, *, allowed=None, context=None):
    return homecare_api.write(world.db, op, {"actor": world.pharmacist, **body}, registry=REGISTRY,
                              allowed=allowed, actor_context=context)["record"]


def test_retarget_requires_the_displayed_draft_even_when_a_second_writer_edits_it(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    record = done_record(world)
    prepare(world, record, recipients=both(world)[1:])
    former = contact_of(world, world.manager)
    successor = succeed(world, world.manager)
    op = "pharmacy/visit-report.prepare"
    request = request_for(world, record)
    doctor, manager = request["recipients"]

    def displayed():
        data = homecare_api.read(world.db, "pharmacy/visit-report-materials",
                                 {"record_id": record["record_id"]}, registry=REGISTRY)
        return next(e["document"] for e in data["recipients"] if e["relation"] == "caremanager")

    old = displayed()
    did = old["document_id"]
    second = homecare_records.create(world.db, "staff", {"name": "合成 交代", "qualifications": ["pharmacy.pharmacist"]},
                                     actor=world.pharmacist, registry=REGISTRY)["staff_id"]
    with homecare_store.transaction(world.db):
        documents.save_draft_tx(world.db, REGISTRY, did, {"key_message": "合成の変更後の文"},
                                expected_version=old["version"], actor=second)
    latest = displayed()
    assert latest["version"] > old["version"] and latest["key_message"] == "合成の変更後の文"
    before = versions(world)
    for selected in (manager, transfer(manager, old), transfer(manager, dict(latest, document_id=did + 1))):
        with pytest.raises(Conflict, match="version_conflict"):
            write(world, op, dict(request, recipients=[doctor, selected]))
        assert count(world) == 1 and versions(world) == before
        assert documents.row(world.db, did)["recipient_contact_id"] == former
    invalid = transfer(manager, dict(latest, version=True))
    with pytest.raises(homecare_records.InvalidFields):
        write(world, op, dict(request, recipients=[invalid]))
    reviewed = dict(request, recipients=[doctor, transfer(manager, latest)])
    assert states(write(world, op, reviewed)) == {"physician": "created", "caremanager": "regenerated"}
    assert documents.row(world.db, did)["recipient_contact_id"] == successor
    assert displayed()["key_message"] == "合成の変更後の文"
    with pytest.raises(Conflict, match="version_conflict"):
        write(world, op, reviewed)


def test_switch_only_controls_new_drafts(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    setting = "pharmacy.report.document_form"
    world.db.execute("DELETE FROM homecare_settings WHERE key=?", (setting,))
    record = done_record(world)
    request = request_for(world, record)
    old_body = {"record_id": record["record_id"], "recipient_kind": "physician"}
    prepare_op = "pharmacy/visit-report.prepare"

    def meta():
        return homecare_api.read(world.db, "meta", {}, registry=REGISTRY)

    assert "open_documents" not in meta()
    with pytest.raises(Conflict, match="report_form_disabled"):
        write(world, prepare_op, request)
    assert count(world) == 0
    old = write(world, "pharmacy/report.draft", old_body)
    world.setting(setting, True)
    assert meta()["open_documents"] == ["pharmacy.visit_report"]
    with pytest.raises(Conflict, match="report_form_replaced"):
        write(world, "pharmacy/report.draft", old_body)
    report_id = old["report_id"]
    paper = homecare_api.read(world.db, "pharmacy/report-document", {"id": str(report_id)}, registry=REGISTRY)["document"]
    confirmed = write(world, "pharmacy/report.confirm", {"id": report_id, "expected_version": old["version"],
                                                        "expected_digest": paper["digest"]})
    provided = write(world, "pharmacy/report.provided", {"id": report_id, "expected_version": confirmed["version"],
                                                         "values": {"provided_on": TODAY, "provided_method": "fax"}})
    assert provided["provided_on"] == TODAY
    summary, = homecare_api.read(world.db, "pharmacy/reports", {"patient_id": str(world.pid), "summary": "1"},
                                 registry=REGISTRY)["reports"]
    assert (summary["report_id"], summary["status"], summary["provided_on"], summary["provided_method"]) == (
        report_id, "confirmed", TODAY, "fax")
    prior = homecare_api.read(world.db, "pharmacy/report-document", {"id": str(report_id), "patient_id": str(world.pid),
                              "version": str(summary["version"])}, registry=REGISTRY)["document"]
    assert prior["visit"]["visit_id"] == record["visit_id"] and prior["html"]
    assert write(world, prepare_op, request)["old_reports"][0]["report_id"] == report_id
    request["seen_old_reports"] = [report_id]
    made = write(world, prepare_op, request)
    assert states(made) == {"physician": "created", "caremanager": "created"}
    world.setting(setting, False)
    assert "open_documents" not in meta()
    with pytest.raises(Conflict, match="report_form_disabled"):
        write(world, prepare_op, request)
    key = made["results"][0]["document_id"]
    doc = homecare_api.read(world.db, "document", {"id": str(key)}, registry=REGISTRY)["record"]
    assert write(world, "document.confirm", {"id": key, "expected_version": doc["version"],
                                             "expected_digest": doc["digest"]})["status"] == "confirmed"


def test_prepare_route_checks_visit_creation_time_before_opening(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    visit = world.visit()
    request = request_for(world, world.record(visit))
    op = "pharmacy/visit-report.prepare"
    world.db.execute("UPDATE visits SET created_at=1 WHERE visit_id=?", (visit["visit_id"],))
    for wrong in (visit["created_at"], None, "1", True, {}):
        with pytest.raises(Conflict, match="version_conflict"):
            write(world, op, {**request, "expected_visit_created_at": wrong})
    assert count(world) == 0
    answer = write(world, op, {**request, "expected_visit_created_at": 1})
    assert states(answer) == {"physician": "created", "caremanager": "created"}


def test_prepare_route_scope_versions_sign_in_and_partial_retry(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    request = request_for(world, done_record(world))
    op = "pharmacy/visit-report.prepare"
    with pytest.raises(ValueError, match="auth_required"):
        write(world, op, request, context={"auth_method": "none", "staff_id": None, "resident": False})
    with pytest.raises(ValueError, match="project_not_allowed"):
        write(world, op, request, allowed=set())
    homecare_links.link(world.db, world.pid, 11, actor=world.pharmacist)
    for key in ("expected_visit_version", "expected_record_version"):
        with pytest.raises(Conflict, match="version_conflict"):
            write(world, op, {**request, key: 99})
    for invalid in (None, 1, []):
        with pytest.raises(homecare_records.InvalidFields) as error:
            write(world, op, {**request, "key_message": invalid})
        assert error.value.fields == ["key_message"]
    assert count(world) == 0
    begin = report_set.pipeline.begin

    def fail_first(db, registry, document_id, **kwargs):
        assert not db.in_transaction
        monkeypatch.setattr(report_set.pipeline, "begin", begin)
        raise ContextError("evidence_missing")

    monkeypatch.setattr(report_set.pipeline, "begin", fail_first)
    first = write(world, op, request, allowed={11})
    assert states(first) == {"physician": "failed", "caremanager": "created"}
    again = write(world, op, request, allowed={11})
    assert states(again) == {"physician": "regenerated", "caremanager": "kept"}
    assert [row["document_id"] for row in first["results"]] == [row["document_id"] for row in again["results"]]
    assert count(world) == 2


def test_prepare_route_passes_the_message_unchanged(world, monkeypatch):
    request = request_for(world, done_record(world))
    message = " 合成の伝達事項\n二行目 "

    def capture(db, registry, record_id, *, key_message, **kwargs):
        assert not db.in_transaction
        assert key_message == message
        return {"record_id": record_id}

    monkeypatch.setattr(report_set, "prepare", capture)
    assert write(world, "pharmacy/visit-report.prepare", dict(request, key_message=message)) == {
        "record_id": request["record_id"]}


# ---- 調剤方法の変更（#1426） ----

def test_materials_list_preparation_changes_since_the_previous_visit_only_for_reading(world, monkeypatch):
    seen = []
    real = report_set.pharmacy_prep.changes

    def spy(db, patient_id, limit, **window):
        seen.append(window)
        return real(db, patient_id, limit, **window)

    monkeypatch.setattr(report_set.pharmacy_prep, "changes", spy)
    first = done_record(world, day="2026-12-01")
    shown = report_set.materials(world.db, REGISTRY, first["record_id"], today=TODAY)
    # 前の訪問が無ければ、訪問日までの変更を読む。
    assert seen[-1] == {"start": None, "end": "2026-12-01"}
    assert shown["prep_changes"] == {"since": None, "items": [], "more": False, "unreadable": 0}
    later = done_record(world)
    shown = report_set.materials(world.db, REGISTRY, later["record_id"], today=TODAY)
    # 前の訪問の日は含めず、その翌日からこの訪問日まで。
    assert seen[-1] == {"start": "2026-12-02", "end": "2026-12-10"}
    assert shown["prep_changes"]["since"] == "2026-12-01"
    # 書面には入らない: 作った下書きの値に調剤方法の変更の欄は無い。
    document = documents.get(world.db, REGISTRY, prepare(world, later)["results"][0]["document_id"], today=TODAY)
    assert not any("prep" in item for item in document["values"])


def test_each_recipient_confirms_the_current_period_and_exclusions_before_the_report_is_frozen(world, monkeypatch):
    monkeypatch.setattr(report_set.visits, "site_today", lambda: TODAY)
    world.record(world.visit("2026-12-01"))
    earlier = world.record(world.visit("2026-12-07"), confirm=False)
    first = str(world.rx("2026-12-02")["prescription_id"])
    world.rx("2026-12-09")
    record = done_record(world)
    materials = report_set.materials(world.db, REGISTRY, record["record_id"], preview_actor=world.clerk)
    assert all("confirmation_notice" not in entry["preview"]["header"]["drafter"] for entry in materials["recipients"])
    period = materials["prescriptions"]
    assert period["previous_visit_on"] == "2026-12-01" and period["previous_done_on"] == "2026-12-07"
    assert [row["issued_on"] for row in period["items"]] == ["2026-12-02", "2026-12-09"]
    made = prepare(world, record)
    doctor, manager = [world.get({"document_id": document_of(made, key)}) for key in ("physician", "caremanager")]

    def confirm(doc, notice=None):
        return write(world, "document.confirm", {"id": doc["document_id"], "expected_version": doc["version"],
                                                 "expected_digest": doc["digest"], "expected_notice": notice})

    with pytest.raises(ContractError, match="check_required"):
        confirm(doctor)
    with pytest.raises(ContractError, match="check_required"):
        confirm(manager, doctor["digest"])
    world.save(doctor, {"prescription_excluded": [first]})
    edited = world.get(doctor)
    with pytest.raises(ContextError, match="selection_changed"):
        confirm(edited, edited["digest"])
    fresh = world.generate(edited)
    with pytest.raises(ContractError, match="check_required"):
        confirm(fresh, doctor["digest"])
    approved = confirm(fresh, fresh["digest"])
    assert confirm(fresh, fresh["digest"]) == approved
    assert approved["values"]["prescription_excluded"] == [first]
    assert not world.get(manager)["values"].get("prescription_excluded")
    with homecare_store.transaction(world.db):
        records_reports.confirm_tx(world.db, REGISTRY, earlier["record_id"], expected_version=earlier["version"],
                                   actor=world.pharmacist)
    with pytest.raises(Conflict, match="version_conflict"):
        confirm(manager, manager["digest"])
    assert "evidence_corrected" in world.get(manager)["problems"]
    assert world.confirm(world.generate(manager))["status"] == "confirmed"
    assert world.get(approved)["header"] == approved["header"]
    assert "evidence_corrected" in world.get(approved)["problems"]


def test_a_quote_for_a_former_contact_must_be_removed_before_retargeting(db, monkeypatch):
    from test_pharmacy_reuse import choice, reports, save

    world, args, drafts = reports(db, monkeypatch)
    actor, _, visit, _ = args
    record = db.execute("SELECT record_id,visit_id FROM pharmacy_visit_records WHERE visit_id=?", (visit,)).fetchone()
    selected = save(db, choice(db, args, "care_manager"))
    current = world.get(drafts[1])
    key = current["document_id"]
    successor = succeed(world, world.manager)

    def manager():
        shown = report_set.materials(db, REGISTRY, record["record_id"], today=TODAY)
        return next(entry for entry in shown["recipients"] if entry["relation"] == "caremanager")

    old = manager()
    assert old["document"]["remove_references_first"] and not old["selected"]
    assert not old["document"].get("retarget") and not old["document"]["key_message"]
    checked = report_set.materials(db, REGISTRY, record["record_id"], today=TODAY, preview_actor=actor)
    assert all("preview" not in entry for entry in checked["recipients"])
    with pytest.raises(Conflict, match="version_conflict"):
        prepare(world, record, recipients=[transfer(both(world)[1], old["document"])])
    assert documents.row(db, key)["recipient_contact_id"] != successor
    assert states(prepare(world, record, recipients=both(world)[:1])) == {"physician": "kept"}
    with homecare_store.transaction(db):
        documents.save_draft_tx(db, REGISTRY, key, {"key_message": ""}, expected_version=current["version"],
                                actor=actor, removed_hearing_uses=[selected["use_id"]])
    assert manager()["document"]["retarget"]
    updated = transfer(both(world)[1], manager()["document"])
    assert states(prepare(world, record, recipients=[updated])) == {"caremanager": "regenerated"}
    assert documents.row(db, key)["recipient_contact_id"] == successor
    assert not world.get(current)["values"].get("key_message")
