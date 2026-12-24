"""訪問の報告書の新しい様式（pharmacy.visit_report）: 宣言・規則で起こす値・根拠・見出し — 完全合成。"""
import json

import pytest

import homecare_catalog
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_organizations as organizations
import homecare_records
import homecare_store
import homecare_visits
import pharmacy_copy as copying
import pharmacy_coverages as coverages
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
import pharmacy_visit_report as visit_report
from homecare_document_context import ContextError, ContextRequest, Recipient
from homecare_document_contract import ContractError
from homecare_store import Conflict
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = "2026-12-20"
VISIT_DAY = "2026-12-10"
RECORD = {"adherence": "合成の服用", "storage": "合成の保管", "leftover": "合成薬A錠5mg 3錠", "concurrent": "",
          "condition_change": "合成の変化", "interactions": "合成の相互作用", "support": "合成の支援",
          "guidance": "合成の指導", "consultation": "合成の相談", "points": "合成の留意点",
          "patient_specific": "合成の確認結果"}


class World:
    def __init__(self, db):
        self.db = db
        self.pharmacist = homecare_records.create(db, "staff", {"name": "合成 薬剤師",
                                                                "qualifications": ["pharmacy.pharmacist"]},
                                                  actor=None, registry=REGISTRY)["staff_id"]
        self.clerk = homecare_records.create(db, "staff", {"name": "合成 事務", "qualifications": []},
                                             actor=self.pharmacist, registry=REGISTRY)["staff_id"]
        self.pid = homecare_records.create(db, "patient", {"name": "合成 花子", "phone": "0",
                                                           "birth_date": "1940-01-02"},
                                           actor=self.pharmacist, registry=REGISTRY)["patient_id"]
        self.physician = self.link("合成 医院", "medical", "physician")
        self.manager = self.link("合成 居宅", "caremanager", "caremanager", contact="合成 担当")

    def link(self, name, kind, relation, *, contact=None):
        org = organizations.create(self.db, {"name": name, "kind": kind}, actor=self.pharmacist)["organization_id"]
        with homecare_store.transaction(self.db):
            person = organizations.add_contact_tx(self.db, {"organization_id": org, "name": contact},
                                                  actor=self.pharmacist)["contact_id"] if contact else None
            organizations.link_tx(self.db, {"patient_id": self.pid, "organization_id": org, "relation": relation,
                                            "contact_id": person, "started_on": "2026-01-01"}, actor=self.pharmacist)
        return org

    def visit(self, day=VISIT_DAY, status="done"):
        return homecare_visits.create(self.db, REGISTRY, {"patient_id": self.pid, "staff_id": self.pharmacist,
                                                          "kind": "pharmacy.home_visit", "visit_date": day,
                                                          "start_time": "10:00", "status": status},
                                      actor=self.pharmacist)

    def record(self, visit, *, confirm=True, **values):
        with homecare_store.transaction(self.db):
            row = records_reports.create_tx(self.db, {"visit_id": visit["visit_id"], "patient_id": self.pid,
                                                      **RECORD, **values}, actor=self.clerk)
            if confirm:
                row = records_reports.confirm_tx(self.db, REGISTRY, row["record_id"], expected_version=row["version"],
                                                 actor=self.pharmacist)
        return row

    def coverage(self, kind="care", care_level="要介護2", started_on="2026-01-01"):
        return coverages.create(self.db, {"patient_id": self.pid, "kind": kind, "care_level": care_level,
                                          "started_on": started_on, "confirmed_on": started_on,
                                          "confirmed_method": "card"}, actor=self.clerk)

    def open(self, visit, relation="physician"):
        org = self.physician if relation == "physician" else self.manager
        request = ContextRequest(self.pid, visit_report.KIND, 1, visit_id=visit["visit_id"],
                                 recipient=Recipient(org, None, relation))
        with homecare_store.transaction(self.db):
            return documents.open_draft_tx(self.db, REGISTRY, request, actor=self.clerk, today=TODAY)

    def generate(self, document):
        return pipeline.generate(self.db, REGISTRY, document["document_id"], actor=self.clerk,
                                 today=TODAY)["document"]

    def get(self, document):
        return documents.get(self.db, REGISTRY, document["document_id"], today=TODAY)

    def confirm(self, document, actor=None):
        with homecare_store.transaction(self.db):
            return lifecycle.confirm_tx(self.db, REGISTRY, document["document_id"], expected_version=document["version"],
                                        expected_digest=document["digest"], actor=actor or self.pharmacist,
                                        today=TODAY)

    def rx(self, day, *lines, institution="合成 医院", kind="regular", note=""):
        return prescriptions.create(self.db, {"patient_id": self.pid, "issued_on": day, "institution": institution,
                                              "prescription_kind": kind, "note": note,
                                              "lines": list(lines) or [line("合成薬A錠5mg", days=14)],
                                              "prep_groups": [], "mixes": []}, actor=self.clerk)

    def save(self, document, values):
        with homecare_store.transaction(self.db):
            return documents.save_draft_tx(self.db, REGISTRY, document["document_id"], values, actor=self.clerk,
                                           expected_version=documents.row(self.db, document["document_id"])["version"])

    def setting(self, key, value):
        self.db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                        "VALUES(?,?,?,0,0) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                        (key, key.split(".")[0], json.dumps(value, ensure_ascii=False)))


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    yield World(db)
    db.close()


def drafted(world, relation="physician", **values):
    visit = world.visit()
    record = world.record(visit, **values)
    return visit, record, world.generate(world.open(visit, relation))


# ---- 宣言 ----

def test_the_kind_is_declared_with_its_drafter_and_confirmed_only_by_a_pharmacist():
    schema = REGISTRY.document_schema(visit_report.KIND, 1)
    assert schema.confirmation.qualification == "pharmacy.pharmacist"
    assert REGISTRY.document_drafters[visit_report.KIND] is visit_report.DRAFTER
    assert REGISTRY.describe()["documents"] == {visit_report.KIND: [1]}
    assert set(visit_report.LABELS) == {f.item for f in schema.fields}


def test_a_physician_gets_the_interaction_check_and_a_care_manager_does_not(world):
    visit = world.visit()
    world.record(visit)
    physician = world.generate(world.open(visit))
    manager = world.generate(world.open(visit, "caremanager"))
    assert "interactions" in physician["items"] and "interactions" not in manager["items"]
    assert physician["values"]["interactions"] == "合成の相互作用"
    assert "interactions" not in manager["values"] and "interactions" not in manager["evidence"]
    assert {item: value for item, value in physician["values"].items() if item != "interactions"} == manager["values"]


# ---- 値と根拠 ----

def test_the_record_fields_are_copied_as_recorded_and_blank_ones_stay_blank(world):
    visit, record, document = drafted(world)
    values = document["values"]
    for item in visit_report.RECORD_ITEMS:
        if RECORD[item]:
            assert values[item] == RECORD[item]
            assert document["evidence"][item] == [["pharmacy.visit_record", record["record_id"]]]
        else:
            assert item not in values  # 空は空のまま。「なし」とは書かない
    assert (values["visit_date"], document["evidence"]["visit_date"]) == (
        VISIT_DAY, [["pharmacy.visit_day", visit["visit_id"]]])
    assert document["problems"] == [] and document["missing"] == []


def test_no_leftover_is_written_before_the_leftover_text(world):
    _visit, _record, document = drafted(world, leftover_none=1)
    assert document["values"]["leftover"] == "残薬なし　合成薬A錠5mg 3錠"
    _visit, _record, document = drafted(world, leftover_none=1, leftover="")
    assert document["values"]["leftover"] == "残薬なし"


def test_without_a_registered_coverage_the_title_is_plain_and_the_insurance_unregistered(world):
    _visit, _record, document = drafted(world)
    assert (document["values"]["title"], document["values"]["insurance"]) == ("訪問の報告書", "未登録")
    assert "title" not in document["evidence"] and "insurance" not in document["evidence"]


@pytest.mark.parametrize("kind,level,title,insurance", [
    ("care", "要介護2", "居宅療養管理指導 報告書", "介護保険（要介護2）"),
    ("care", "", "居宅療養管理指導 報告書", "介護保険"),
    ("medical", "", "在宅患者訪問薬剤管理指導 報告書", "医療保険")])
def test_the_title_and_insurance_follow_the_coverage_on_the_visit_day(world, kind, level, title, insurance):
    world.coverage("medical" if kind == "care" else "care", "" if kind == "care" else "要介護1",
                   started_on="2026-01-01")
    db = world.db
    db.execute("UPDATE pharmacy_patient_coverages SET ended_on='2026-12-09'")
    covering = world.coverage(kind, level, started_on="2026-12-10")
    _visit, _record, document = drafted(world)
    assert (document["values"]["title"], document["values"]["insurance"]) == (title, insurance)
    assert document["evidence"]["insurance"] == [["pharmacy.coverage", covering["coverage_id"]]]


# ---- 作れないとき ----

def test_an_unconfirmed_or_missing_record_makes_nothing(world):
    visit = world.visit()
    document = world.open(visit)
    with pytest.raises(Conflict, match="not_confirmed"):
        world.generate(document)
    world.record(visit, confirm=False)
    with pytest.raises(Conflict, match="not_confirmed"):
        world.generate(document)
    assert world.get(document)["values"] == {}
    assert not world.db.execute("SELECT 1 FROM document_sessions").fetchone()


@pytest.mark.parametrize("status", ["planned", "cancelled"])
def test_a_visit_that_was_not_done_makes_nothing(world, status):
    visit = world.visit(status=status)
    world.record(visit)
    with pytest.raises(Conflict, match="visit_not_done"):
        world.generate(world.open(visit))


def test_only_a_pharmacist_confirms(world):
    _visit, _record, document = drafted(world)
    with pytest.raises(ValueError, match="not_qualified"):
        world.confirm(document, world.clerk)
    assert world.confirm(document)["status"] == "confirmed"


# ---- 見出し ----

def test_the_header_names_the_pharmacist_the_care_manager_and_the_note(world):
    world.setting("pharmacy.report.footer_note", "合成の注記")
    world.setting("core.office.name", "合成 薬局")
    _visit, _record, document = drafted(world)
    header = document["header"]
    assert header["patient"] == {"name": "合成 花子", "birth_date": "1940-01-02", "sex": "未登録", "postal_code": "",
                                 "address": "", "phone": "0"}
    assert header["office"]["name"] == "合成 薬局"
    assert header["drafter"] == {"pharmacist": "合成 薬剤師",
                                 "care_manager": {"organization": "合成 居宅", "contact": "合成 担当"},
                                 "footer_note": "合成の注記"}


def test_a_note_changed_after_the_draft_stops_the_confirmation_and_is_frozen_after_it(world):
    world.setting("pharmacy.report.footer_note", "合成の注記")
    _visit, _record, document = drafted(world)
    world.setting("pharmacy.report.footer_note", "合成の別の注記")
    with pytest.raises(Conflict, match="version_conflict"):
        world.confirm(document)
    confirmed = world.confirm(world.get(document))
    world.setting("pharmacy.report.footer_note", "合成のさらに別の注記")
    assert world.get(document)["header"]["drafter"]["footer_note"] == "合成の別の注記" == \
        confirmed["header"]["drafter"]["footer_note"]


# ---- 確定の後の変化 ----

def test_a_corrected_record_shows_on_the_confirmed_report_as_that_row(world):
    _visit, record, document = drafted(world)
    confirmed = world.confirm(document)
    with homecare_store.transaction(world.db):
        records_reports.correct_tx(world.db, record["record_id"], {**RECORD, "points": "合成の直した留意点"},
                                   reason="合成の理由", expected_version=record["version"], actor=world.pharmacist)
    shown = world.get(document)
    assert shown["values"] == confirmed["values"]  # 確定版は変わらない
    assert "evidence_corrected" in shown["problems"]
    assert shown["changed"] == [["pharmacy.visit_record", record["record_id"]]]


def test_saving_the_visit_without_changing_its_day_is_not_a_changed_row(world):
    visit, _record, document = drafted(world)
    world.confirm(document)
    homecare_visits.update(world.db, REGISTRY, visit["visit_id"], {"note": "合成の事務メモ"},
                           expected_version=homecare_visits.visit(world.db, visit["visit_id"])["version"],
                           actor=world.pharmacist)
    assert world.get(document)["changed"] == []
    moved = homecare_visits.visit(world.db, visit["visit_id"])
    homecare_visits.update(world.db, REGISTRY, visit["visit_id"], {"visit_date": "2026-12-11"},
                           expected_version=moved["version"], actor=world.pharmacist)
    assert world.get(document)["changed"] == [["pharmacy.visit_day", visit["visit_id"]]]


def test_a_document_without_a_visit_is_not_drafted(world):
    request = ContextRequest(world.pid, visit_report.KIND, 1, recipient=Recipient(world.physician, None, "physician"))
    with homecare_store.transaction(world.db):
        document = documents.open_draft_tx(world.db, REGISTRY, request, actor=world.clerk, today=TODAY)
    with pytest.raises(ContextError, match="unsupported_context"):
        world.generate(document)


# ---- 処方 ----

PREVIOUS_VISIT = "2026-11-26"


def visited_before(world):
    world.record(world.visit(PREVIOUS_VISIT))


def changes(world, relation="physician"):
    visit = world.visit()
    world.record(visit)
    return world.generate(world.open(visit, relation))


def test_the_prescriptions_since_the_previous_visit_are_compared_with_their_own_previous_ones(world):
    before = world.rx("2026-11-20")
    visited_before(world)
    current = world.rx("2026-12-01", line("合成薬A錠5mg", days=14), line("合成薬B錠10mg", days=14))
    world.rx("2026-12-15", line("合成薬C錠1mg", days=14))  # この訪問の後に出た処方は入らない
    document = changes(world)
    assert document["values"]["prescription_changes"][0] == "処方日 2026-12-01 の前回との違い"
    assert any(text.startswith("追加 合成薬B錠10mg") for text in document["values"]["prescription_changes"])
    assert not any("合成薬C" in text for text in document["values"]["prescription_changes"])
    assert sorted(document["evidence"]["prescription_changes"]) == sorted(
        [["pharmacy.prescription", current["prescription_id"]], ["pharmacy.prescription", before["prescription_id"]]])
    assert visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY) == {
        "state": "since_previous", "previous_visit_on": PREVIOUS_VISIT, "prescription_ids": [current["prescription_id"]]}


def test_every_prescription_since_the_previous_visit_is_listed_whatever_its_source_or_kind(world):
    visited_before(world)
    world.rx("2026-11-28", institution="合成 医院")
    world.rx("2026-12-02", line("合成薬D錠", days=7), institution="合成 歯科")
    world.rx("2026-12-05", line("合成薬E錠", days=3), kind="temporary")
    shown = changes(world)["values"]["prescription_changes"]
    heads = [text for text in shown if text.endswith("の前回との違い")]
    assert heads == ["処方日 2026-11-28 の前回との違い", "処方日 2026-12-02 の前回との違い",
                     "処方日 2026-12-05 の前回との違い"]
    assert "臨時の処方は定期の処方と内容が違うのが通常のため、前回の処方とは比べていません。" in shown


@pytest.mark.parametrize("previous", [False, True])
def test_without_a_newer_prescription_the_latest_regular_one_is_shown_with_its_date(world, previous):
    kept = world.rx("2026-11-01")
    world.rx("2026-11-05", kind="temporary")
    voided = world.rx("2026-11-03")
    prescriptions.void(world.db, voided["prescription_id"], "entry_error", "", expected_version=voided["version"],
                       actor=world.pharmacist)
    if previous:
        visited_before(world)
    shown = changes(world)["values"]["prescription_changes"]
    why = "前の訪問の後に出た処方が無い" if previous else "前の訪問の記録が無い"
    assert shown[0] == f"{why}ため、この訪問日までのいちばん新しい定期の処方（処方日 2026-11-01）を載せています。"
    assert shown[1] == "処方日 2026-11-01 の前回との違い"
    assert visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY)["prescription_ids"] == [
        kept["prescription_id"]]


def test_no_prescription_at_all_is_said_plainly_and_pins_nothing(world):
    document = changes(world)
    assert document["values"]["prescription_changes"] == ["処方の記録が見つかりません。"]
    assert "prescription_changes" not in document["evidence"]


def test_two_regular_prescriptions_of_one_source_on_one_day_are_not_compared(world):
    visited_before(world)
    world.rx("2026-12-01")
    world.rx("2026-12-01", line("合成薬B錠10mg", days=14))
    shown = changes(world)["values"]["prescription_changes"]
    assert shown.count("同じ処方元・同じ処方日の定期の処方が2件あるため、前回との違いは載せていません。") == 2
    assert not any(text.startswith("追加") for text in shown)


def test_an_unreadable_direction_is_named_and_left_out(world):
    visited_before(world)
    broken = world.rx("2026-12-01")
    world.db.execute("PRAGMA ignore_check_constraints=ON")
    try:
        world.db.execute("UPDATE pharmacy_prescription_lines SET direction='{' WHERE prescription_id=?",
                         (broken["prescription_id"],))
    finally:
        world.db.execute("PRAGMA ignore_check_constraints=OFF")
    document = changes(world)
    assert document["values"]["prescription_changes"] == [
        "処方日 2026-12-01 の処方（またはその前回の処方）は、用法を読めない行があるため載せていません。"]
    assert document["evidence"]["prescription_changes"] == [["pharmacy.prescription", broken["prescription_id"]]]


def test_the_list_is_the_prescription_without_the_pharmacys_memo(world):
    visited_before(world)
    world.rx("2026-12-01", note="合成の薬局のメモ")
    visit = world.visit()
    world.record(visit)
    document = world.open(visit)
    world.save(document, {"prescription_display": "list"})
    listed = world.generate(document)
    assert "prescription_changes" not in listed["values"]
    assert listed["values"]["prescription_list"][:2] == ["処方日 2026-12-01", "合成 医院"]
    assert not any("メモ" in text for text in listed["values"]["prescription_list"])


def test_sixty_long_drug_names_stay_one_line_each_and_the_report_confirms(world):
    names = [f"合成薬{index:02d}" + "長" * 172 for index in range(60)]
    world.rx("2026-11-01", *(line(name, days=14) for name in names[:30]))
    visited_before(world)
    world.rx("2026-12-01", *(line(name, days=14) for name in names))
    for day, display in (("2026-12-10", "changes"), ("2026-12-11", "list")):
        visit = world.visit(day)
        world.record(visit)
        document = world.open(visit)
        world.save(document, {"prescription_display": display})
        shown = world.generate(document)["values"]["prescription_changes" if display == "changes" else
                                                   "prescription_list"]
        if display == "list":  # 薬1つが1行で、どの行も薬の数で伸びない
            assert [sum(name in text for text in shown) for name in names] == [1] * 60
        assert len(shown) > 30
        assert max(map(len, shown)) < 500
        assert world.confirm(world.get(document))["status"] == "confirmed"


def test_none_reads_no_prescription_and_a_choice_changed_later_stops_the_confirmation(world):
    visited_before(world)
    world.rx("2026-12-01")
    visit = world.visit()
    world.record(visit)
    document = world.open(visit)
    world.save(document, {"prescription_display": "none"})
    drafted_none = world.generate(document)
    assert not {"prescription_changes", "prescription_list"} & set(drafted_none["values"])
    assert not {"prescription_changes", "prescription_list"} & set(drafted_none["evidence"])
    moved = world.save(document, {"prescription_display": "changes"})
    assert moved["problems"] == ["selection_changed"]
    with pytest.raises(ContextError, match="selection_changed"):
        world.confirm(moved)
    assert world.generate(document)["values"]["prescription_changes"][0] == "処方日 2026-12-01 の前回との違い"


def test_a_care_manager_gets_the_changes_and_cannot_choose_the_display(world):
    visited_before(world)
    world.rx("2026-12-01")
    document = changes(world, "caremanager")
    assert "prescription_display" not in document["items"] and "prescription_list" not in document["items"]
    assert document["values"]["prescription_changes"][0] == "処方日 2026-12-01 の前回との違い"
    with pytest.raises(ContractError) as refused:
        world.save(document, {"prescription_display": "list"})
    assert refused.value.code == "item_not_allowed"


def test_confirming_the_periods_is_not_a_change_and_voiding_the_prescription_is(world):
    visited_before(world)
    current = world.rx("2026-12-01", line("合成薬A錠5mg", days=14, started_on="2026-12-01"))
    document = world.confirm(changes(world))
    confirmed = prescriptions.confirm_periods(world.db, current["prescription_id"], expected_version=current["version"],
                                              actor=world.pharmacist, registry=REGISTRY)
    assert world.get(document)["changed"] == []
    prescriptions.void(world.db, current["prescription_id"], "entry_error", "", expected_version=confirmed["version"],
                       actor=world.pharmacist)
    assert world.get(document)["changed"] == [["pharmacy.prescription", current["prescription_id"]]]
