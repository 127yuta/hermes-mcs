"""訪問の報告書の新しい様式（pharmacy.visit_report）: 宣言・規則で起こす値・根拠・見出し — 完全合成。"""
import json
from dataclasses import replace

import pytest

import homecare_catalog
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_document_review as review
import homecare_documents as documents
import homecare_links as links
import homecare_organizations as organizations
import homecare_records
import homecare_store
import homecare_visits
import pharmacy_checklist as checklist
import pharmacy_checklist_rows as proposals
import pharmacy_report_review as report_review
import pharmacy_copy as copying
import pharmacy_coverages as coverages
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
import pharmacy_visit_report as visit_report
from homecare_document_context import ContextError, ContextRequest, Recipient
from homecare_document_contract import ContractError
from homecare_store import Conflict
from rx_separate_testkit import create_separate
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = "2026-12-20"
VISIT_DAY = "2026-12-10"
RECORD = {"adherence": "合成の服用", "storage": "合成の保管", "leftover": "合成薬A錠5mg 3錠", "concurrent": "",
          "condition_change": "合成の変化", "interactions": "合成の相互作用", "support": "合成の支援",
          "guidance": "合成の指導", "consultation": "合成の相談", "points": "合成の留意点",
          "patient_specific": "合成の確認結果", "contact_physician": "合成の提案", "contact_team": "合成の連絡"}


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

    def visit(self, day=VISIT_DAY, status="done", **values):
        return homecare_visits.create(self.db, REGISTRY, {"patient_id": self.pid, "staff_id": self.pharmacist,
                                                          "kind": "pharmacy.home_visit", "visit_date": day,
                                                          "start_time": "10:00", "status": status, **values},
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

    def rx(self, day, *lines, institution="合成 医院", kind="regular", note="", create=prescriptions.create):
        return create(self.db, {"patient_id": self.pid, "issued_on": day, "institution": institution,
                                "prescription_kind": kind, "note": note,
                                "lines": list(lines) or [line("合成薬A錠5mg", days=14)],
                                "prep_groups": [], "mixes": []}, actor=self.clerk)

    def save(self, document, values, actor=None):
        with homecare_store.transaction(self.db):
            return documents.save_draft_tx(self.db, REGISTRY, document["document_id"], values,
                                           actor=actor or self.pharmacist,
                                           expected_version=documents.row(self.db, document["document_id"])["version"])

    def save_event(self):
        """最後の保存の監査。"""
        return json.loads(self.db.execute("SELECT after_json FROM audit_events WHERE kind='document.save' "
                                          "ORDER BY event_id DESC").fetchone()[0])

    def setting(self, key, value):
        self.db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) "
                        "VALUES(?,?,?,0,0) ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                        (key, key.split(".")[0], json.dumps(value, ensure_ascii=False)))


@pytest.fixture
def world(db, monkeypatch):
    monkeypatch.setattr(copying, "generic_resolver", lambda: None)
    monkeypatch.setattr(report_review.pharmacy_drug_search, "config", lambda: {})
    return World(db)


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


def test_a_care_manager_gets_the_same_report_as_the_physician(world):
    world.rx("2026-12-01")
    visit = world.visit()
    world.record(visit)
    physician = world.generate(world.open(visit))
    manager = world.generate(world.open(visit, "caremanager"))
    assert set(manager["items"]) - set(physician["items"]) == {
        "guidance_excerpt", "consultation_excerpt", "points_excerpt"}
    assert manager["values"] == physician["values"]
    assert manager["values"]["interactions"] == "合成の相互作用" and manager["values"]["prescription_list"]


# ---- 値と根拠 ----

def test_the_record_fields_are_copied_as_recorded_and_blank_ones_stay_blank(world):
    visit, record, document = drafted(world)
    values = document["values"]
    for item in visit_report.RECORD_ITEMS:
        if item in ("adverse_event", "leftover_adjustment"):
            assert values[item] == "未記入"
            assert document["evidence"][item] == [["pharmacy.visit_record", record["record_id"]]]
        elif RECORD[item]:
            assert values[item] == RECORD[item]
            assert document["evidence"][item] == [["pharmacy.visit_record", record["record_id"]]]
        else:
            assert item not in values  # 空は空のまま。「なし」とは書かない
    assert (values["visit_date"], document["evidence"]["visit_date"]) == (
        VISIT_DAY, [["pharmacy.visit_day", visit["visit_id"]]])
    assert document["problems"] == [] and document["missing"] == []


@pytest.mark.parametrize("event,adjustment,shown_event,shown_adjustment", [
    ("yes", "needed", "あり", "要る"), ("no", "not_needed", "なし", "要らない"),
    ("unknown", "", "確かめられなかった", "未記入"), ("", "needed", "未記入", "要る")])
def test_the_two_selections_are_independent_of_leftover_amount(world, event, adjustment, shown_event, shown_adjustment):
    _visit, _record, document = drafted(world, adverse_event=event, leftover_adjustment=adjustment)
    assert document["values"]["adverse_event"] == shown_event
    assert document["values"]["leftover_adjustment"] == shown_adjustment
    assert world.confirm(document)["status"] == "confirmed"


def test_no_leftover_is_written_before_the_leftover_text(world):
    _visit, _record, document = drafted(world, leftover_none=1)
    assert document["values"]["leftover"] == "残薬なし　合成薬A錠5mg 3錠"
    _visit, _record, document = drafted(world, leftover_none=1, leftover="")
    assert document["values"]["leftover"] == "残薬なし"


def test_without_a_registered_coverage_the_title_is_plain_and_the_insurance_unregistered(world):
    visit, _record, document = drafted(world)
    assert (document["values"]["title"], document["values"]["insurance"]) == ("訪問の報告書", "未登録")
    # 保険が無いことも選び方の結果として固定する。後から登録すると、作り直しを求める。
    chosen = [["pharmacy.visit_report_selection", visit["visit_id"]]]
    assert document["evidence"]["title"] == document["evidence"]["insurance"] == chosen


@pytest.mark.parametrize("kind,level,title,insurance", [
    ("care", "要介護2", "居宅療養管理指導 報告書", "介護保険（要介護2）"),
    ("care", "", "居宅療養管理指導 報告書", "介護保険"),
    ("medical", "", "在宅患者訪問薬剤管理指導 報告書", "医療保険")])
def test_the_title_and_insurance_follow_the_coverage_on_the_visit_day(world, kind, level, title, insurance):
    world.coverage("medical" if kind == "care" else "care", "" if kind == "care" else "要介護1",
                   started_on="2026-01-01")
    db = world.db
    db.execute("UPDATE patient_coverages SET ended_on='2026-12-09'")
    covering = world.coverage(kind, level, started_on="2026-12-10")
    visit, _record, document = drafted(world)
    assert (document["values"]["title"], document["values"]["insurance"]) == (title, insurance)
    assert sorted(document["evidence"]["insurance"]) == [["pharmacy.coverage", covering["coverage_id"]],
                                                         ["pharmacy.visit_report_selection", visit["visit_id"]]]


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


def test_a_visit_put_back_to_planned_stops_its_draft_from_being_confirmed(world):
    visit, _record, document = drafted(world)
    homecare_visits.update(world.db, REGISTRY, visit["visit_id"], {"status": "planned"},
                           expected_version=homecare_visits.visit(world.db, visit["visit_id"])["version"],
                           actor=world.pharmacist)
    shown = world.get(document)
    assert "evidence_corrected" in shown["problems"]
    assert ["pharmacy.visit_day", visit["visit_id"]] in shown["changed"]
    with pytest.raises(ValueError, match="evidence_corrected"):
        world.confirm(shown)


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


def reported(world, relation="physician", excluded=None):
    visit = world.visit()
    world.record(visit)
    document = world.open(visit, relation)
    if excluded is not None:
        world.save(document, {"prescription_excluded": excluded})
    return visit, world.generate(document)


def test_the_selection_keeps_each_comparison_neighbourhood(world):
    before = world.rx("2026-11-20")
    visited_before(world)
    first = world.rx("2026-12-01")
    second = world.rx("2026-12-05", line("合成薬B錠10mg", days=14, drug_code="690000002"))
    visit = world.visit()
    source = before["source_id"]
    before_id, first_id, second_id = (row["prescription_id"] for row in (before, first, second))
    assert visit_report.SELECTION.read(world.db, visit["visit_id"]) == (world.pid, VISIT_DAY, {
        "state": "since_previous", "previous_visit_on": PREVIOUS_VISIT,
        "prescriptions": [first_id, second_id],
        "courses": [
            [first_id, source, [first_id], [[before_id, [before_id]]]],
            [second_id, source, [second_id], [[first_id, [first_id]], [before_id, [before_id]]]],
        ],
        "coverage": None,
    })


def test_the_prescriptions_since_the_previous_visit_are_listed_and_compared_with_their_own_previous_ones(world):
    before = world.rx("2026-11-20")
    visited_before(world)
    current = world.rx("2026-12-01", line("合成薬A錠5mg", days=14),
                       line("合成薬B錠10mg", days=14, drug_code="690000002"))
    world.rx("2026-12-15", line("合成薬C錠1mg", days=14))  # この訪問の後に出た処方は入らない
    visit, document = reported(world)
    values = document["values"]
    assert values["prescription_changes"][0] == "処方日 2026-12-01 の前回との違い"
    assert any(text.startswith("追加 合成薬B錠10mg") for text in values["prescription_changes"])
    assert values["prescription_list"][:2] == ["処方日 2026-12-01", "合成 医院"]
    assert any(text.startswith("合成薬B錠10mg") for text in values["prescription_list"])
    assert not any("合成薬C" in text for item in ("prescription_changes", "prescription_list") for text in values[item])
    chosen = [["pharmacy.visit_day", visit["visit_id"]], ["pharmacy.visit_report_selection", visit["visit_id"]]]
    assert sorted(document["evidence"]["prescription_changes"]) == sorted(
        [*chosen, ["pharmacy.prescription", current["prescription_id"]],
         ["pharmacy.prescription", before["prescription_id"]]])
    assert sorted(document["evidence"]["prescription_list"]) == sorted(
        [*chosen, ["pharmacy.prescription", current["prescription_id"]]])
    assert visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY) == {
        "state": "since_previous", "previous_visit_on": PREVIOUS_VISIT, "prescription_ids": [current["prescription_id"]]}


def test_every_prescription_since_the_previous_visit_is_shown_whatever_its_source_or_kind(world):
    visited_before(world)
    world.rx("2026-11-28")
    world.rx("2026-12-02", line("合成薬D錠", days=7), institution="合成 歯科")
    world.rx("2026-12-05", line("合成薬E錠", days=3), kind="temporary")
    values = reported(world)[1]["values"]
    assert [text for text in values["prescription_changes"] if text.endswith("の前回との違い")] == [
        "処方日 2026-11-28 の前回との違い", "処方日 2026-12-02 の前回との違い", "処方日 2026-12-05 の前回との違い"]
    assert "臨時の処方は定期の処方と内容が違うのが通常のため、前回の処方とは比べていません。" in values["prescription_changes"]
    assert [text for text in values["prescription_list"] if text.startswith("処方日")] == [
        "処方日 2026-11-28", "処方日 2026-12-02", "処方日 2026-12-05"]


@pytest.mark.parametrize("previous", [False, True])
def test_without_a_newer_prescription_the_latest_regular_one_is_shown_with_its_date(world, previous):
    kept = world.rx("2026-11-01")
    world.rx("2026-11-05", kind="temporary")
    voided = world.rx("2026-11-03")
    prescriptions.void(world.db, voided["prescription_id"], "entry_error", "", expected_version=voided["version"],
                       actor=world.pharmacist)
    if previous:
        visited_before(world)
    values = reported(world)[1]["values"]
    why = f"前の訪問（{PREVIOUS_VISIT}）の後に出た処方が無い" if previous else "前の訪問の確定した記録が無い"
    lead = f"{why}ため、この訪問日までのいちばん新しい定期の処方（処方日 2026-11-01）を載せています。"
    assert values["prescription_changes"][:2] == [lead, "処方日 2026-11-01 の前回との違い"]
    assert values["prescription_list"][:2] == [lead, "処方日 2026-11-01"]
    assert visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY)["prescription_ids"] == [
        kept["prescription_id"]]


@pytest.mark.parametrize("temporary_only", [False, True])
def test_no_regular_prescription_says_what_was_looked_for(world, temporary_only):
    if temporary_only:  # 臨時の処方だけでは、代わりに載せる定期の処方にならない
        world.rx("2026-12-01", kind="temporary")
    visit, document = reported(world)
    for item in ("prescription_changes", "prescription_list"):
        assert document["values"][item] == ["前の訪問の確定した記録が無く、この訪問日までの定期の処方の記録も見つかりません。"]
        assert sorted(document["evidence"][item]) == [["pharmacy.visit_day", visit["visit_id"]],
                                                      ["pharmacy.visit_report_selection", visit["visit_id"]]]


def test_two_regular_prescriptions_of_one_source_on_one_day_are_listed_but_not_compared(world):
    world.rx("2026-11-01")
    world.rx("2026-11-01", line("合成薬B錠10mg", days=14, drug_code="690000002"), create=create_separate)
    values = reported(world)[1]["values"]  # 前の訪問が無いので、同じ日の2件のうち1件だけが選ばれる
    assert "同じ処方元・同じ処方日の定期の処方が2件あるため、前回との違いは載せていません。" in values["prescription_changes"]
    assert not any(text.startswith("追加") for text in values["prescription_changes"])
    assert any(text.startswith("合成薬B錠10mg") for text in values["prescription_list"])


def test_a_same_day_prescription_without_a_kind_does_not_count_as_a_second_regular(world):
    world.rx("2026-10-01")
    world.rx("2026-11-01", line("合成薬A錠5mg", days=14), line("合成薬B錠10mg", days=14, drug_code="690000002"))
    world.rx("2026-11-01", line("合成薬C錠1mg", days=7, drug_code="690000003"), kind="", create=create_separate)
    changes = reported(world)[1]["values"]["prescription_changes"]
    assert not any("同じ処方元・同じ処方日" in text for text in changes)
    assert any(text.startswith("追加") and "合成薬B錠10mg" in text for text in changes)


def test_an_unreadable_direction_is_named_and_left_out(world):
    visited_before(world)
    broken = world.rx("2026-12-01")
    world.db.execute("PRAGMA ignore_check_constraints=ON")
    try:
        world.db.execute("UPDATE pharmacy_prescription_lines SET direction='{' WHERE prescription_id=?",
                         (broken["prescription_id"],))
    finally:
        world.db.execute("PRAGMA ignore_check_constraints=OFF")
    document = reported(world)[1]
    for item in ("prescription_changes", "prescription_list"):
        assert document["values"][item] == ["処方日 2026-12-01 の処方は、用法を読めない行があるため載せていません。"]
        assert ["pharmacy.prescription", broken["prescription_id"]] in document["evidence"][item]


def test_the_list_leaves_out_the_pharmacys_memo(world):
    world.rx("2026-12-01", note="合成の薬局のメモ")
    values = reported(world)[1]["values"]
    assert not any("メモ" in text for item in ("prescription_changes", "prescription_list") for text in values[item])


def test_sixty_long_drug_names_stay_one_line_each_and_the_report_confirms(world):
    names = [f"合成薬{index:02d}" + "長" * 56 for index in range(60)]  # 薬の名前の上限は180バイト
    drugs = [line(name, days=14, drug_code=f"6{index + 10:08d}") for index, name in enumerate(names)]
    world.rx("2026-11-01", *drugs[:30])
    visited_before(world)
    world.rx("2026-12-01", *drugs)
    _visit, document = reported(world)
    listed, changes = document["values"]["prescription_list"], document["values"]["prescription_changes"]
    assert [sum(name in text for text in listed) for name in names] == [1] * 60  # 薬1つが1行
    assert [sum(text.startswith(f"追加 {name}") for text in changes) for name in names] == [0] * 30 + [1] * 30
    assert max(map(len, listed + changes)) < 500  # どの行も薬の数で伸びない
    assert world.confirm(world.get(document))["status"] == "confirmed"


@pytest.mark.parametrize("relation", ["physician", "caremanager"])
def test_a_pharmacist_can_leave_out_one_prescription_and_a_later_change_stops_the_confirmation(world, relation):
    visited_before(world)
    kept = world.rx("2026-12-01")
    dropped = world.rx("2026-12-02", line("合成薬D錠", days=7), institution="合成 歯科")
    _visit, document = reported(world, relation, excluded=[str(dropped["prescription_id"])])
    values = document["values"]
    assert [text for text in values["prescription_list"] if text.startswith("処方日")] == ["処方日 2026-12-01"]
    assert ["pharmacy.prescription", dropped["prescription_id"]] not in document["evidence"]["prescription_list"]
    assert ["pharmacy.prescription", kept["prescription_id"]] in document["evidence"]["prescription_list"]
    moved = world.save(document, {"prescription_excluded": []})
    assert moved["problems"] == ["selection_changed"]
    with pytest.raises(ContextError, match="selection_changed"):
        world.confirm(moved)
    assert len([text for text in world.generate(document)["values"]["prescription_list"]
                if text.startswith("処方日")]) == 2


def test_leaving_out_every_prescription_does_not_read_as_no_prescription(world):
    visited_before(world)
    ids = [str(world.rx(day)["prescription_id"]) for day in ("2026-12-01", "2026-12-02")]
    values = reported(world, excluded=ids)[1]["values"]
    assert values["prescription_changes"] == values["prescription_list"] == ["処方は記載しません。"]


def test_saving_the_default_after_generation_is_no_change_of_selection(world):
    world.rx("2026-12-01")
    _visit, document = reported(world)
    assert world.save(document, {"prescription_excluded": []})["problems"] == []


def test_the_memo_and_the_periods_are_not_a_change_and_voiding_the_prescription_is(world):
    visited_before(world)
    current = world.rx("2026-12-01", line("合成薬A錠5mg", days=14, started_on="2026-12-01"))
    document = world.confirm(reported(world)[1])
    confirmed = prescriptions.confirm_periods(world.db, current["prescription_id"], expected_version=current["version"],
                                              actor=world.pharmacist, registry=REGISTRY)
    db = world.db
    db.execute("UPDATE pharmacy_prescriptions SET note='合成の後のメモ' WHERE prescription_id=?",
               (current["prescription_id"],))
    db.execute("UPDATE pharmacy_prescription_lines SET ended_on='2026-12-14' WHERE prescription_id=?",
               (current["prescription_id"],))
    assert world.get(document)["changed"] == []
    prescriptions.void(world.db, current["prescription_id"], "entry_error", "", expected_version=confirmed["version"],
                       actor=world.pharmacist)
    assert sorted(world.get(document)["changed"]) == [["pharmacy.prescription", current["prescription_id"]],
                                                      ["pharmacy.visit_report_selection", document["visit_id"]]]


def reviewed(world, document, **kwargs):
    return review.read(world.db, REGISTRY, document["document_id"], **kwargs)


def test_precheck_compares_only_the_record_text_with_the_selected_prescription(world, monkeypatch):
    world.rx("2026-11-20", line("合成薬A錠2mg", days=7))
    visited_before(world)
    world.rx("2026-12-01")
    _, _, document = drafted(world, guidance="合成薬A錠10mg 1日2錠 7日分。訪問12月10日（金）。",
                             concurrent="他院の合成薬B錠20mg。")
    assert document["values"]["prescription_changes"]
    result = reviewed(world, document)
    assert [(i["item"], i["kind"], i["found"]) for i in result["issues"]] == [
        ("guidance", "amount", "10mg"), ("guidance", "amount", "2錠"),
        ("guidance", "amount", "7日分"), ("guidance", "date", "12月10日（金）")]
    assert "5mg" in result["issues"][0]["against"] and "木" in result["issues"][-1]["against"]
    assert any("医薬品マスター" in n for n in result["notices"])
    check = review.precheck
    monkeypatch.setitem(check.OUTPUT_DECLARATIONS, "document", replace(check.declaration("document"), kinds=("date",)))
    assert [i["kind"] for i in reviewed(world, document)["issues"]] == ["date"]


def test_precheck_keeps_other_courses_out_and_only_checks_names_in_scope(world):
    other = homecare_records.create(world.db, "patient", {"name": "合成 別人", "phone": "1"},
                                    actor=world.pharmacist, registry=REGISTRY)["patient_id"]
    homecare_visits.create(world.db, REGISTRY, {"patient_id": other, "staff_id": world.pharmacist,
                                                "kind": "pharmacy.home_visit", "visit_date": VISIT_DAY,
                                                "start_time": "14:00"}, actor=world.pharmacist)
    foreign = prescriptions.create(world.db, {"patient_id": other, "issued_on": "2026-12-01",
                                             "institution": "合成 医院", "prescription_kind": "regular",
                                             "lines": [line("合成薬A錠10mg", days=14)], "prep_groups": [], "mixes": []},
                                   actor=world.clerk)
    links.link(world.db, world.pid, 11, actor=world.pharmacist, reason="合成")
    world.rx("2026-12-01")
    _, _, document = drafted(world, guidance="合成 別人。合成薬A錠10mg。")
    assert {i["kind"] for i in reviewed(world, document)["issues"]} == {"party", "amount"}
    assert [i["kind"] for i in reviewed(world, document, allowed={11})["issues"]] == ["amount"]
    document["evidence"]["prescription_list"].append(["pharmacy.prescription", foreign["prescription_id"]])
    materials = report_review.inputs(world.db, REGISTRY, document, allowed=None).material
    assert [drug.name for drug in materials.drugs] == ["合成薬A錠5mg"]


def test_precheck_of_confirmed_version_rechecks_identity_and_prescription(world):
    rx = world.rx("2026-12-01")
    document = world.confirm(reported(world)[1])
    before = reviewed(world, document, confirmed_version=1)
    assert not before["issues"]
    patient = world.db.execute("SELECT version FROM patients WHERE patient_id=?", (world.pid,)).fetchone()
    homecare_records.update(world.db, "patient", world.pid, {"name": "合成 新名", "birth_date": "1940-01-03"},
                            expected_version=patient["version"], actor=world.pharmacist, registry=REGISTRY)
    prescriptions.void(world.db, rx["prescription_id"], "entry_error", "", expected_version=rx["version"],
                       actor=world.pharmacist)
    after = reviewed(world, document, confirmed_version=1)
    assert after["digest"] != before["digest"]
    assert {(i["kind"], i["item"]) for i in after["issues"]} == {
        ("source_changed", ""), ("party", "header.patient.name"), ("party", "header.patient.birth_date")}
    assert any("照合していません" in n for n in after["notices"])


def test_precheck_counts_only_confirmed_recipients_for_an_approved_row(world, monkeypatch):
    world.coverage()
    visit, _, document = drafted(world)
    world.confirm(document)
    assert not reviewed(world, document)["issues"]
    row = replace(next(r for r in proposals.ROWS if r.code == "K2"), effective_from="2026-01-01")
    monkeypatch.setattr(proposals, "ROWS", (row,))
    checklist.decide(world.db, dict(code=row.code, edition=row.edition, row_digest=checklist.digest(row),
                                    expected_decision_id=0, state="approved", effective_from=row.effective_from),
                     actor=world.pharmacist, staff_id=world.pharmacist, registry=REGISTRY)
    manager = world.generate(world.open(visit, "caremanager"))
    assert not reviewed(world, manager)["issues"]
    first = reviewed(world, document)
    issue, = first["issues"]
    assert issue["row"] == "K2" and "ケアマネジャー" in issue["found"]
    answer = {"rows": {"K2": "meeting"}}
    assert review.receipt(first, first["digest"], answer)["checklist_rows"] == (("K2", row.edition),)
    world.confirm(manager)
    both = reviewed(world, document)
    assert not both["issues"]
    assert review.receipt(both, both["digest"], {})["checklist_rows"] == (("K2", row.edition),)
    monkeypatch.setattr(proposals, "ROWS", (replace(row, item="合成の改訂"),))
    changed = reviewed(world, document)
    assert not changed.get("checklist_rows") and changed["digest"] != both["digest"]
    with pytest.raises(Conflict, match="version_conflict"):
        review.receipt(changed, both["digest"], {})


def test_correction_keeps_only_uncancelled_provisions_for_current_version(world, monkeypatch):
    import homecare_document_delivery as delivery
    import pharmacy_statistics

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    did = doc["document_id"]

    def first_day():
        return db.execute(f"SELECT provided_on FROM {visit_report.report_rows(db)}").fetchone()[0]

    with homecare_store.transaction(db):
        def provide(day):
            return delivery.provide_tx(db, REGISTRY, did, 1, {"method": "hand", "provided_on": day},
                                       expected_version=doc["version"], actor=world.clerk)

        provide(TODAY)
        early = provide(VISIT_DAY)
        assert first_day() == VISIT_DAY
        delivery.reverse_provision_tx(db, REGISTRY, early["provision_id"], actor=world.clerk)
        correction = lifecycle.start_correction_tx(db, REGISTRY, did, "合成の訂正", expected_version=doc["version"],
                                                    actor=world.pharmacist, today=TODAY)
    assert first_day() == TODAY
    assert pharmacy_statistics.overview(db, TODAY, VISIT_DAY, TODAY)["records"]["rx_reports_draft"] == 1
    world.confirm(correction)
    assert first_day() is None


def test_provision_before_the_target_visit_is_refused_without_writing(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    before = db.total_changes
    with pytest.raises(Conflict) as refused:
        with homecare_store.transaction(db):
            delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": "2026-12-09"},
                                expected_version=doc["version"], actor=world.clerk)
    assert str(refused.value) == "provision_before_visit"
    assert refused.value.fields == ["provided_on"]
    assert refused.value.provision_target_date == VISIT_DAY
    assert db.total_changes == before
    assert db.execute("SELECT COUNT(*) FROM document_provisions WHERE document_id=?",
                      (doc["document_id"],)).fetchone()[0] == 0


def test_provision_date_refusal_serializes_the_target_date_for_the_same_date_field():
    import homecare_api

    error = Conflict("provision_before_visit")
    error.fields = ["provided_on"]
    error.provision_target_date = VISIT_DAY
    error.module_error = True
    assert homecare_api.error_body(error) == {"error": "provision_before_visit", "fields": ["provided_on"],
                                              "provision_target_date": VISIT_DAY}


def test_provision_accepts_the_visit_day_and_later_days_and_remains_idempotent(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])

    def provide(day):
        with homecare_store.transaction(db):
            return delivery.provide_tx(db, REGISTRY, doc["document_id"], 1,
                                       {"method": "fax", "provided_on": day},
                                       expected_version=doc["version"], actor=world.clerk)

    same_day = provide(VISIT_DAY)
    later = provide(TODAY)
    count = db.execute("SELECT COUNT(*) FROM document_provisions WHERE document_id=?",
                       (doc["document_id"],)).fetchone()[0]
    assert provide(VISIT_DAY)["provision_id"] == same_day["provision_id"]
    assert db.execute("SELECT COUNT(*) FROM document_provisions WHERE document_id=?",
                      (doc["document_id"],)).fetchone()[0] == count
    for row, day in ((same_day, VISIT_DAY), (later, TODAY)):
        assert (row["provided_on"], row["provision_target_date"], row["provided_date_state"]) == (day, VISIT_DAY, "valid")


def test_provision_date_boundary_follows_the_site_calendar_and_refuses_impossible_days(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    for day in ("2026-02-30", "2026-12-21"):
        with pytest.raises(homecare_records.InvalidFields) as refused:
            with homecare_store.transaction(db):
                delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": day},
                                    expected_version=doc["version"], actor=world.clerk)
        assert refused.value.fields == ["provided_on"]
    monkeypatch.setattr(homecare_visits, "site_today", lambda: "2026-12-21")
    with homecare_store.transaction(db):
        row = delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": "2026-12-21"},
                                  expected_version=doc["version"], actor=world.clerk)
    assert row["provided_date_state"] == "valid"


def test_recipients_and_same_day_visits_are_checked_as_their_own_targets(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    visit = world.visit()
    world.record(visit)
    physician = world.confirm(world.generate(world.open(visit, "physician")))
    manager = world.confirm(world.generate(world.open(visit, "caremanager")))
    other_visit = world.visit()
    world.record(other_visit)
    other = world.confirm(world.generate(world.open(other_visit, "physician")))
    assert physician["document_id"] != manager["document_id"] != other["document_id"]
    assert physician["evidence"]["visit_date"] != other["evidence"]["visit_date"]
    for doc in (physician, manager, other):
        with pytest.raises(Conflict, match="provision_before_visit"):
            with homecare_store.transaction(db):
                delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": "2026-12-09"},
                                    expected_version=doc["version"], actor=world.clerk)
        with homecare_store.transaction(db):
            row = delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": VISIT_DAY},
                                      expected_version=doc["version"], actor=world.clerk)
        assert row["provision_target_date"] == VISIT_DAY


def test_provision_uses_the_confirmed_target_even_when_the_visit_moves_later(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    visit, _, document = drafted(world)
    doc = world.confirm(document)
    homecare_visits.update(db, REGISTRY, visit["visit_id"], {"visit_date": "2026-12-11"},
                           expected_version=visit["version"], actor=world.pharmacist)
    with pytest.raises(Conflict, match="provision_before_visit"):
        with homecare_store.transaction(db):
            delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": "2026-12-09"},
                                expected_version=doc["version"], actor=world.clerk)
    with homecare_store.transaction(db):
        row = delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": VISIT_DAY},
                                  expected_version=doc["version"], actor=world.clerk)
    assert (row["provision_target_date"], row["provided_date_state"]) == (VISIT_DAY, "valid")


def test_each_confirmed_correction_version_uses_its_own_frozen_target_date(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    visit, _, document = drafted(world)
    first = world.confirm(document)
    moved = homecare_visits.update(db, REGISTRY, visit["visit_id"], {"visit_date": "2026-12-11"},
                                   expected_version=visit["version"], actor=world.pharmacist)
    with homecare_store.transaction(db):
        correction = lifecycle.start_correction_tx(db, REGISTRY, first["document_id"], "合成の訂正",
                                                   expected_version=first["version"], actor=world.pharmacist, today=TODAY)
    fresh = world.generate(correction)
    assert fresh["values"]["visit_date"] == moved["visit_date"] == "2026-12-11"
    second = world.confirm(fresh)
    assert second["confirmed_version"] == 2

    def provide(version, day):
        with homecare_store.transaction(db):
            return delivery.provide_tx(db, REGISTRY, first["document_id"], version,
                                       {"method": "fax", "provided_on": day},
                                       expected_version=second["version"], actor=world.clerk)

    with pytest.raises(Conflict, match="provision_before_visit"):
        provide(2, VISIT_DAY)
    assert provide(1, VISIT_DAY)["provision_target_date"] == VISIT_DAY
    assert provide(2, "2026-12-11")["provision_target_date"] == "2026-12-11"


def test_existing_document_date_mismatch_is_kept_but_not_counted_as_valid_evidence(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at)"
               " VALUES(?,?,?,?,?,NULL,?,?)",
               (doc["document_id"], 1, "fax", "2026-12-09", "合成の既存記録", world.clerk, 1.0))
    rows = delivery.provisions(db, doc["document_id"], registry=REGISTRY)
    assert [(row["provided_on"], row["provision_target_date"], row["provided_date_state"]) for row in rows] == [
        ("2026-12-09", VISIT_DAY, "before_visit")]
    shown = db.execute(f"SELECT provided_on,recorded_provided_on,provided_date_state FROM {visit_report.report_rows(db)}").fetchone()
    assert (shown["provided_on"], shown["recorded_provided_on"], shown["provided_date_state"]) == (
        None, "2026-12-09", "before_visit")


def test_communications_distinguish_a_document_provision_whose_date_needs_checking(world):
    import homecare_communications as communications

    db = world.db
    doc = world.confirm(drafted(world)[2])
    db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at)"
               " VALUES(?,?,?,?,?,NULL,?,?)",
               (doc["document_id"], 1, "fax", "2026-12-09", "合成の既存記録", world.clerk, 1.0))
    item, = communications.for_patient(db, REGISTRY, world.pid)["items"]
    assert item["target"] == "provision" and item["done_on"] == "2026-12-09"
    assert (item["provision_target_date"], item["provided_date_state"]) == (VISIT_DAY, "before_visit")


def test_a_later_valid_provision_is_evidence_even_when_an_earlier_date_needs_checking(world, monkeypatch):
    import pharmacy_change_documents as changes

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    for day, at in (("2026-12-09", 1.0), ("2026-12-11", 2.0)):
        db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at)"
                   " VALUES(?,?,?,?,?,NULL,?,?)",
                   (doc["document_id"], 1, "fax", day, "合成の既存記録", world.clerk, at))
    shown = db.execute(f"SELECT provided_on,recorded_provided_on,provided_date_state FROM {visit_report.report_rows(db)}").fetchone()
    assert (shown["provided_on"], shown["recorded_provided_on"], shown["provided_date_state"]) == (
        "2026-12-11", "2026-12-09", "valid")
    row = next(row for row in changes.editions(db, {world.pid}, {doc["document_id"]}, history=True)
               if row["confirmed_version"] == 1)
    assert (row["provided_on"], row["recorded_provided_on"], row["provided_date_state"]) == (
        "2026-12-11", "2026-12-09", "valid")


def test_change_impact_editions_keep_date_mismatch_out_of_valid_delivery_evidence(world, monkeypatch):
    import pharmacy_change_documents as changes

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    db.execute("INSERT INTO document_provisions(document_id,confirmed_version,method,provided_on,note,reverses,actor,created_at)"
               " VALUES(?,?,?,?,?,NULL,?,?)",
               (doc["document_id"], 1, "fax", "2026-12-09", "合成の既存記録", world.clerk, 1.0))
    row = next(row for row in changes.editions(db, {world.pid}, {doc["document_id"]}, history=True)
               if row["confirmed_version"] == 1)
    assert (row["provided_on"], row["recorded_provided_on"]) == (None, "2026-12-09")
    assert (row["provision_target_date"], row["provided_date_state"]) == (VISIT_DAY, "before_visit")


def test_unverifiable_document_version_keeps_history_and_cancellation_but_not_valid_evidence(world, monkeypatch):
    import homecare_document_delivery as delivery

    monkeypatch.setattr(homecare_visits, "site_today", lambda: TODAY)
    db = world.db
    doc = world.confirm(drafted(world)[2])
    with homecare_store.transaction(db):
        row = delivery.provide_tx(db, REGISTRY, doc["document_id"], 1, {"method": "fax", "provided_on": VISIT_DAY},
                                  expected_version=doc["version"], actor=world.clerk)
    db.execute("DROP TRIGGER document_versions_append_only_update")
    db.execute("UPDATE document_versions SET binding_json='{}' WHERE document_id=?", (doc["document_id"],))
    rows = delivery.provisions(db, doc["document_id"], registry=REGISTRY)
    assert [(row["provided_on"], row["provision_target_date"], row["provided_date_state"]) for row in rows] == [
        (VISIT_DAY, None, "unknown")]
    with homecare_store.transaction(db):
        reversal = delivery.reverse_provision_tx(db, REGISTRY, row["provision_id"], actor=world.clerk)
    assert reversal["reverses"] == row["provision_id"]
    rows = delivery.provisions(db, doc["document_id"], registry=REGISTRY)
    assert len(rows) == 2 and all(row["provided_date_state"] == "unknown" for row in rows)


def report_search(world, *, allowed=None, patients=None):
    from unittest.mock import Mock

    import homecare_search
    import pharmacy_search

    hits = Mock()
    search = homecare_search.LedgerSearch(world.db, hits, registry=REGISTRY, allowed=allowed, patients=patients,
                                          projects=None if patients is None else set(), actor=world.clerk)
    pharmacy_search.providers(search)["reports"]()
    return hits


def test_report_search_scopes_the_document_and_searches_only_displayed_values(world):
    doc = world.confirm(drafted(world)[2])
    report_search(world, allowed=set()).add.assert_not_called()
    match = report_search(world).add
    match.assert_called_once()
    fields = match.call_args.kwargs
    assert fields["document_id"] == doc["document_id"] and "report_id" not in fields
    assert fields["date"] == VISIT_DAY and f"{VISIT_DAY}の訪問" in fields["title"]
    assert fields["at"] == documents.row(world.db, doc["document_id"])["created_at"]
    assert RECORD["patient_specific"] in fields["text"] and "合成 医院" in fields["text"]
    world.db.execute("DROP TRIGGER document_versions_append_only_update")
    world.db.execute("UPDATE document_versions SET values_json='{}'")
    hidden = report_search(world, patients=set())
    hidden.add.assert_not_called()
    hidden.problem.assert_not_called()
    changed = report_search(world)
    changed.add.assert_not_called()
    changed.problem.assert_called_once_with("reports", "incomplete")


def test_report_search_reads_confirmed_versions_together_in_the_original_order(world):
    ids = []
    for day in range(1, 9):
        visit = world.visit(f"2026-12-{day:02d}")
        world.record(visit)
        ids.append(world.confirm(world.generate(world.open(visit)))["document_id"])
    world.db.execute("UPDATE documents SET created_at=1")  # ties must follow the document number, not the batch query
    reads = []
    world.db.set_trace_callback(lambda sql: reads.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
    try:
        hits = report_search(world, patients={world.pid})
    finally:
        world.db.set_trace_callback(None)
    hits.problem.assert_not_called()
    assert [call.kwargs["document_id"] for call in hits.add.call_args_list] == ids[::-1]
    assert len(reads) <= 4  # schema, scoped rows and a single batch of versions; no lookups per report


def test_report_search_skips_only_unverified_versions_and_keeps_drafts_and_old_reports(world):
    visit, record, draft = drafted(world)
    confirmed = world.confirm(draft)
    with homecare_store.transaction(world.db):
        old = records_reports.draft_report_tx(world.db, REGISTRY, record["record_id"], "physician",
                                              recipient="合成 旧様式", actor=world.clerk)
    manager = world.generate(world.open(visit, "caremanager"))
    extra = world.visit("2026-12-11")
    world.record(extra)
    missing = world.confirm(world.generate(world.open(extra)))
    intact = world.confirm(world.generate(world.open(extra, "caremanager")))
    with homecare_store.transaction(world.db):
        correction = lifecycle.start_correction_tx(world.db, REGISTRY, intact["document_id"], "合成の訂正",
                                                    expected_version=intact["version"], actor=world.pharmacist, today=TODAY)
    world.confirm(world.save(correction, {"key_message": "合成の訂正後の文"}))
    world.db.execute("DROP TRIGGER document_versions_append_only_update")
    world.db.execute("UPDATE document_versions SET header_json='{}' WHERE document_id=?", (confirmed["document_id"],))
    world.db.execute("DROP TRIGGER document_versions_append_only_delete")
    world.db.execute("DELETE FROM document_versions WHERE document_id=?", (missing["document_id"],))
    hits = report_search(world)
    hits.problem.assert_called_with("reports", "incomplete")
    items = [call.kwargs for call in hits.add.call_args_list]
    assert [item.get("document_id") for item in items] == [intact["document_id"], manager["document_id"], None]
    assert "合成の訂正後の文" in items[0]["text"]
    assert items[1]["status"] == "draft" and items[2]["report_id"] == old["report_id"]


def test_report_search_stops_before_verifying_the_next_report_when_time_runs_out(world):
    from unittest.mock import patch

    import care_search
    import homecare_search

    visit, _, draft = drafted(world)
    world.confirm(draft)
    newer = world.confirm(world.generate(world.open(visit, "caremanager")))
    hits = care_search.Results("合成", group="reports")
    search = homecare_search.LedgerSearch(world.db, hits, registry=REGISTRY, allowed=None, patients=None,
                                          projects=None, actor=world.clerk)
    add = search.patient_item

    def stop_after_one(*args, **kwargs):
        add(*args, **kwargs)
        search.deadline = 0

    search.patient_item = stop_after_one
    with (homecare_store.read_snapshot(world.db),
          patch.object(documents, "content_digest", wraps=documents.content_digest) as digest):
        search.run()
    digest.assert_called_once()
    result = hits.response()
    assert [item["document_id"] for item in result["items"]] == [newer["document_id"]]
    assert result["groups"] == [{"source": "reports", "count": 1, "more": False, "problem": "interrupted"}]


def test_report_search_keeps_the_old_form_without_document_tables(tmp_path):
    from contextlib import closing
    from types import SimpleNamespace

    import homecare_testkit as kit

    with closing(homecare_store.connect(tmp_path / "old.db", kit.before_documents(tmp_path))) as db:
        actor = kit.first_staff(db)["staff_id"]
        patient = kit.old_row(db, "patients", name="合成患者")
        visit = kit.old_row(db, "visits", staff_id=actor, patient_id=patient, visit_date=VISIT_DAY,
                            kind="pharmacy.home_visit", status="done")
        record = kit.old_row(db, "pharmacy_visit_records", patient_id=patient, visit_id=visit, status="confirmed",
                             confirmed_by=actor, confirmed_at=1)
        report = kit.old_row(db, "pharmacy_reports", record_id=record, patient_id=patient, recipient_kind="physician",
                             recipient="合成 旧様式", status="confirmed", snapshot_json=json.dumps(RECORD), created_by=actor)
        hits = report_search(SimpleNamespace(db=db, clerk=actor))
        hits.problem.assert_not_called()
        hits.add.assert_called_once()
        assert hits.add.call_args.kwargs["report_id"] == report
        assert RECORD["guidance"] in hits.add.call_args.kwargs["text"]


def test_report_search_rejects_missing_tables_after_document_migrations(world):
    import sqlite3

    record = world.record(world.visit())
    with homecare_store.transaction(world.db):
        old = records_reports.draft_report_tx(world.db, REGISTRY, record["record_id"], "physician",
                                              recipient="合成 旧様式", actor=world.clerk)
        records_reports.confirm_report_tx(world.db, REGISTRY, old["report_id"],
                                          expected_version=old["version"], actor=world.pharmacist)
    world.db.execute("DROP TABLE documents")
    world.db.execute("DROP TABLE document_versions")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        report_search(world)


# ---- 訪問の目的と依頼 ----

def test_an_empty_purpose_says_unfilled_and_no_request_is_written(world):
    values = reported(world)[1]["values"]
    assert values["purposes"] == ["未記入"]
    assert not {"purpose_note", "request_on", "request_note"} & set(values)


def test_the_purposes_are_written_main_first_with_the_note(world):
    visit = world.visit(purposes=["pharmacy.purpose.rx_change", "pharmacy.purpose.leftover"], purpose_note="合成の一言")
    world.record(visit)
    document = world.generate(world.open(visit))
    assert document["values"]["purposes"] == ["処方変更後の確認", "残薬の確認と調整"]
    assert document["values"]["purpose_note"] == "合成の一言"
    assert document["evidence"]["purposes"] == [["pharmacy.visit_purpose", visit["visit_id"]]]


def test_an_emergency_visit_carries_its_request_and_a_changed_request_is_a_changed_row(world):
    visit = world.visit(kind="pharmacy.emergency_visit", request_on="2026-12-09", request_note="合成の依頼")
    world.record(visit)
    document = world.confirm(world.generate(world.open(visit)))
    assert (document["values"]["request_on"], document["values"]["request_note"]) == ("2026-12-09", "合成の依頼")
    homecare_visits.update(world.db, REGISTRY, visit["visit_id"], {"request_note": "合成の直した依頼"},
                           expected_version=homecare_visits.visit(world.db, visit["visit_id"])["version"],
                           actor=world.pharmacist)
    assert ["pharmacy.visit_purpose", visit["visit_id"]] in world.get(document)["changed"]


# ---- 区分・同じ日・印・資格（レビューの指摘） ----

def test_a_prescription_without_its_kind_is_not_taken_as_regular(world):
    regular = world.rx("2026-11-01")
    world.rx("2026-11-02", kind="")
    assert visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY)["prescription_ids"] == [
        regular["prescription_id"]]
    visited_before(world)
    world.rx("2026-12-01", kind="")
    values = reported(world)[1]["values"]
    assert values["prescription_changes"] == ["処方日 2026-12-01 の前回との違い", visit_report.UNKNOWN_KIND]
    assert values["prescription_list"][:2] == ["処方日 2026-12-01", "定期・臨時の区分は未入力です。"]


def test_a_previous_prescription_without_its_kind_is_not_compared(world):
    world.rx("2026-11-20", kind="")
    visited_before(world)
    world.rx("2026-12-01")
    assert reported(world)[1]["values"]["prescription_changes"] == [
        "処方日 2026-12-01 の前回との違い",
        "比べる前回の処方（処方日 2026-11-20）の定期・臨時の区分が未入力のため、前回との違いは載せていません。"]


def test_two_previous_prescriptions_on_one_day_are_not_picked_between(world):
    world.rx("2026-11-20", line("合成薬A錠5mg", days=14))
    world.rx("2026-11-20", line("合成薬B錠10mg", days=14, drug_code="690000002"), create=create_separate)
    visited_before(world)
    world.rx("2026-12-01", line("合成薬A錠5mg", days=14))
    changes = reported(world)[1]["values"]["prescription_changes"]
    assert changes[1].startswith("比べる前回の処方（処方日 2026-11-20）と同じ処方元・同じ処方日の定期の処方が2件ある")
    assert len(changes) == 2


def test_a_changed_one_pack_or_mixing_mark_is_written(world):
    world.rx("2026-11-20", line("合成薬A錠5mg", days=14))
    visited_before(world)
    world.rx("2026-12-01", line("合成薬A錠5mg", days=14, one_pack=True, mixing=True))
    changes = reported(world)[1]["values"]["prescription_changes"]
    assert "一包化の印の変更 合成薬A錠5mg なし → あり" in changes
    assert "混合の印の変更 合成薬A錠5mg なし → あり" in changes
    assert visit_report.NO_CHANGE not in changes



def test_a_mark_changed_on_one_of_two_rows_of_one_drug_is_written_by_count(world):
    world.rx("2026-11-20", line("合成薬A錠5mg", 1, days=14), line("合成薬A錠5mg", 2, days=14))
    visited_before(world)
    world.rx("2026-12-01", line("合成薬A錠5mg", 1, days=14, one_pack=True), line("合成薬A錠5mg", 2, days=14))
    changes = reported(world)[1]["values"]["prescription_changes"]
    assert "一包化の印の変更 合成薬A錠5mg（2行のうち 0行 → 1行）" in changes
    assert visit_report.NO_CHANGE not in changes


def test_a_mark_moved_between_two_rows_of_one_drug_is_not_called_unchanged(world):
    world.rx("2026-11-20", line("合成薬A錠5mg", 1, days=14, one_pack=True), line("合成薬A錠5mg", 2, days=14))
    visited_before(world)
    world.rx("2026-12-01", line("合成薬A錠5mg", 1, days=14), line("合成薬A錠5mg", 2, days=14, one_pack=True))
    changes = reported(world)[1]["values"]["prescription_changes"]
    assert "一包化の印 合成薬A錠5mg: 同じ薬の行が2行あり、どの行の印が変わったかを決められません。" in changes
    assert visit_report.NO_CHANGE not in changes


def test_a_left_out_prescription_is_neither_the_partner_nor_counted_nor_read(world):
    older = world.rx("2026-11-20", line("合成薬A錠5mg", days=14))
    visited_before(world)
    dropped = world.rx("2026-12-01", line("合成薬B錠10mg", days=14, drug_code="690000002"))
    kept = world.rx("2026-12-05", line("合成薬A錠5mg", days=14))
    _visit, document = reported(world, excluded=[str(dropped["prescription_id"])])
    values, evidence = document["values"], document["evidence"]
    assert not any("合成薬B錠10mg" in text for item in ("prescription_changes", "prescription_list")
                   for text in values[item])
    assert visit_report.NO_CHANGE in values["prescription_changes"]  # 12月5日は11月20日と比べる
    pinned = {row for item in ("prescription_changes", "prescription_list") for code, row in evidence[item]
              if code == "pharmacy.prescription"}
    assert pinned == {older["prescription_id"], kept["prescription_id"]}


def test_a_latest_prescription_that_cannot_be_read_is_not_called_listed(world):
    broken = world.rx("2026-12-01")
    world.db.execute("PRAGMA ignore_check_constraints=ON")
    try:
        world.db.execute("UPDATE pharmacy_prescription_lines SET direction='{' WHERE prescription_id=?",
                         (broken["prescription_id"],))
    finally:
        world.db.execute("PRAGMA ignore_check_constraints=OFF")
    values = reported(world)[1]["values"]
    for item in ("prescription_changes", "prescription_list"):
        assert values[item] == ["処方日 2026-12-01 の処方は、用法を読めない行があるため載せていません。"]


def test_the_purpose_note_and_the_request_are_checked_too(world):
    world.rx("2026-12-01")
    visit = world.visit(purposes=["pharmacy.purpose.rx_change"], purpose_note="合成薬A錠10mg の確認")
    world.record(visit)
    document = world.generate(world.open(visit))
    issues = reviewed(world, document)["issues"]
    assert ("purpose_note", "amount", "10mg") in [(i["item"], i["kind"], i["found"]) for i in issues]
    urgent = world.visit("2026-12-11", kind="pharmacy.emergency_visit", request_on="2026-12-11",
                         request_note="合成薬A錠20mg への変更の依頼")
    world.record(urgent)
    issues = reviewed(world, world.generate(world.open(urgent)))["issues"]
    assert ("request_note", "amount", "20mg") in [(i["item"], i["kind"], i["found"]) for i in issues]

def test_a_delivery_or_a_visit_by_a_non_pharmacist_makes_no_report_and_names_no_pharmacist(world):
    assert visit_report.visit_problem(world.db, {"kind": "pharmacy.delivery", "status": "done",
                                                 "staff_id": world.clerk}) == "invalid_visit_kind"
    visit, _record, document = drafted(world)
    world.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (world.pharmacist,))
    assert visit_report.header(world.db, documents.request_of(documents.row(world.db, document["document_id"])))[
        "pharmacist"] == ""
    with pytest.raises(Conflict, match="pharmacist_required"):
        world.generate(document)


def test_only_a_pharmacist_can_save_which_prescriptions_to_leave_out(world):
    dropped = world.rx("2026-12-01")
    visit = world.visit()
    world.record(visit)
    document = world.open(visit)
    with pytest.raises(ValueError, match="not_qualified"):
        world.save(document, {"prescription_excluded": [str(dropped["prescription_id"])]}, actor=world.clerk)
    assert world.save(document, {"prescription_excluded": [str(dropped["prescription_id"])]})["values"][
        "prescription_excluded"] == [str(dropped["prescription_id"])]


def test_the_binding_keeps_a_digest_of_the_selection_not_the_value(world):
    dropped = world.rx("2026-12-01")
    _visit, document = reported(world, excluded=[str(dropped["prescription_id"])])
    choices = documents.binding_choices(documents.row(world.db, document["document_id"])["binding_json"])
    assert list(choices) == ["prescription_excluded"]
    assert len(choices["prescription_excluded"]) == 64 and int(choices["prescription_excluded"], 16) >= 0



# ---- 一番伝えたいこと ----

KEY = "合成の伝えたいこと。夜に眠れないと話していた。"


def test_the_key_message_opens_the_body_and_the_selection_stays_off_paper():
    form = visit_report.SCHEMA.form(visit_report.PHYSICIAN_ITEMS)
    assert [entry["item"] for entry in form[:3]] == ["title", "key_message", "visit_date"]
    key = form[1]
    assert (key["label"], key["type"], key["required"], key["max_length"], key["method"], key["paper"],
            key["qualification"]) == ("一番伝えたいこと", "multiline", False, 1000, "manual", "lead", "pharmacy.pharmacist")
    assert next(entry for entry in form if entry["item"] == "prescription_excluded")["paper"] == "none"
    assert {entry["paper"] for entry in form if entry["item"] not in ("key_message", "prescription_excluded")} == {"row"}
    assert visit_report.SCHEMA.provided_items("caremanager") == visit_report.CAREMANAGER_ITEMS


@pytest.mark.parametrize("omitted", [
    "合成薬A錠。", "テストミンを中止。", "朝は０．５ｍｇに変更。", "5ミリグラムを継続。", "朝に2吸入。", "一回２Ｔ。",
    "湿布を貼付。", "血圧の薬が増量。", "夕方から減量。", "本日より中止。",
])
def test_report_holds_omitted_medication_with_the_pinned_original(world, omitted):
    kept = "用紙を整理。"
    original = omitted + kept
    _, _, document = drafted(world, "caremanager", guidance=original)
    answer = visit_report.shorten.accept(dict(guidance=original, consultation="", points=""),
                                         dict(guidance=[2], consultation=[], points=[]))
    job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.pharmacist, today=TODAY)
    assert job.texts["guidance_excerpt"] == (original,)
    result = pipeline.complete(world.db, REGISTRY, job, actor=world.pharmacist, allowed=None, suggest=True,
                               ask=lambda data: {"candidates": {"guidance": kept}, "held": {}}, today=TODAY)
    expected = {"value": kept, "reason": "medication_omitted"}
    assert result["held"] == {"guidance_excerpt": expected}
    assert answer["held"] == {"guidance": expected}
    assert result["held_sources"] == {"guidance_excerpt": original}
    assert result["document"]["values"]["guidance"] == original


def test_report_excerpts_are_choices_from_the_current_record(world):
    original = "合成の説明。用紙を整理。"
    _, record, document = drafted(world, "caremanager", guidance=original)
    job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.pharmacist, today=TODAY)
    result = pipeline.complete(world.db, REGISTRY, job, actor=world.pharmacist, allowed=None, suggest=True,
                               ask=lambda data: {"candidates": {"guidance": "合成の説明。"}, "held": {}}, today=TODAY)
    assert result["candidates"] == {"guidance_excerpt": "合成の説明。"}
    assert "held_sources" not in result
    assert result["document"]["values"]["guidance"] == original
    for selection, expected in (("合成の説明。", "合成の説明。"), ("", original), ("言い換え。", original),
                                ("合成の説明。", "合成の説明。")):
        world.save(document, {"guidance_excerpt": selection})
        assert world.generate(document)["values"]["guidance"] == expected
    with homecare_store.transaction(world.db):
        records_reports.correct_tx(world.db, record["record_id"], {**RECORD, "guidance": "訂正した説明。"},
                                   reason="合成の理由", expected_version=record["version"], actor=world.pharmacist)
    assert world.generate(document)["values"]["guidance"] == "訂正した説明。"


def test_an_adopted_held_excerpt_counts_only_for_the_record_it_was_compared_with(world):
    """見出しの下の文は保留になる。薬剤師が採ったら書面に使い、記録が訂正されたら、採り直すまで全文に戻す。"""
    original, held = "合成の見出し\n合成の説明。用紙を整理。", "合成の説明。"
    _, record, document = drafted(world, "caremanager", guidance=original)

    def suggest():
        job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.pharmacist, today=TODAY)
        return pipeline.complete(
            world.db, REGISTRY, job, actor=world.pharmacist, allowed=None, suggest=True, today=TODAY,
            ask=lambda data: visit_report.shorten.accept(data, {"guidance": [2], "consultation": [], "points": []}))

    result = suggest()
    assert (result["candidates"], result["held"]) == (
        {}, {"guidance_excerpt": {"value": held, "reason": "unmarked_line"}})
    assert result["document"]["values"]["guidance"] == original
    assert result["held_sources"] == {"guidance_excerpt": original}
    world.save(document, {"guidance_excerpt": held})
    for _ in range(2):
        assert world.generate(document)["values"]["guidance"] == held
    corrected = "家族の話\n合成の説明。用紙を整理。"
    with homecare_store.transaction(world.db):
        records_reports.correct_tx(world.db, record["record_id"], {**RECORD, "guidance": corrected},
                                   reason="合成の理由", expected_version=record["version"], actor=world.pharmacist)
    for _ in range(2):
        assert world.generate(document)["values"]["guidance"] == corrected
    world.save(document, {"consultation_excerpt": ""})
    assert world.generate(document)["values"]["guidance"] == corrected  # ほかの欄の保存は採り直しでない
    refreshed = suggest()
    assert refreshed["held"] == {"guidance_excerpt": {"value": held, "reason": "unmarked_line"}}
    assert refreshed["held_sources"] == {"guidance_excerpt": corrected}
    readopted = world.save(document, {"guidance_excerpt": held})  # 保存済みと同じ文を採り直す
    assert readopted["problems"] == ["selection_changed"]
    assert world.save_event() == {"version": readopted["version"], "items": [], "resaved": ["guidance_excerpt"]}
    for _ in range(2):
        shown = world.generate(document)
        assert (shown["values"]["guidance"], shown["problems"]) == (held, [])
    assert world.save(document, {"guidance_excerpt": held})["problems"] == []  # 使っている選択の保存では求めない
    assert "resaved" not in world.save_event()


@pytest.mark.parametrize("seen", [True, False])
def test_a_held_excerpt_adopted_again_while_generating_counts_only_for_the_same_record(world, seen):
    """作成の途中の採り直しは、見比べた記録の版が作成の読んだ版と同じときだけ、次の作り直しで使う。"""
    held, corrected = "合成の説明。", "家族の話\n合成の説明。用紙を整理。"
    _, record, document = drafted(world, "caremanager", guidance="合成の見出し\n合成の説明。用紙を整理。")
    world.save(document, {"guidance_excerpt": held})
    world.generate(document)
    for text in (corrected, corrected + "合成の追記。"):
        with homecare_store.transaction(world.db):
            record = records_reports.correct_tx(
                world.db, record["record_id"], {**RECORD, "guidance": text}, reason="合成の理由",
                expected_version=record["version"], actor=world.pharmacist)
        if text == corrected or seen:
            world.generate(document)
    if not seen:  # 訂正の前の版と見比べた採り直しが、始める前から残っている
        world.save(document, {"guidance_excerpt": held})
    job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.clerk, today=TODAY)
    world.save(document, {"guidance_excerpt": held})
    done = pipeline.complete(world.db, REGISTRY, job, actor=world.clerk, allowed=None, suggest=False,
                             today=TODAY)["document"]
    assert (done["values"]["guidance"], done["problems"]) == (text, ["selection_changed"] if seen else [])
    for _ in range(2):
        shown = world.generate(document)
        assert (shown["values"]["guidance"], shown["problems"]) == (held if seen else text, [])


HELD, HELD_SOURCE = "合成の説明。", "合成の見出し\n合成の説明。用紙を整理。"


def saved_while_generating(world, document, *selections):
    """生成の開始と終了の間に、短縮文の選択を順に保存する。"""
    job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.clerk, today=TODAY)
    for selection in selections:
        world.save(document, {"guidance_excerpt": selection})
    return pipeline.complete(world.db, REGISTRY, job, actor=world.clerk, allowed=None, suggest=False,
                             today=TODAY)["document"]


def corrected_guidance(world, record, text):
    with homecare_store.transaction(world.db):
        records_reports.correct_tx(world.db, record["record_id"], {**RECORD, "guidance": text}, reason="合成の理由",
                                   expected_version=record["version"], actor=world.pharmacist)


@pytest.mark.parametrize("before,during", [("", [HELD]), ("用紙を整理。", [HELD]), ("", ["用紙を整理。", HELD])])
@pytest.mark.parametrize("corrected", [True, False])
def test_a_held_excerpt_first_adopted_while_generating_counts_only_for_the_same_record(world, before, during, corrected):
    """訂正の前の記録と見比べた文を、訂正の後の版を読む作成の途中で保存しても、書面に使わない。"""
    _, record, document = drafted(world, "caremanager", guidance=HELD_SOURCE)
    world.save(document, {"guidance_excerpt": before})
    world.generate(document)
    text = HELD_SOURCE
    if corrected:
        text = "家族の話\n合成の説明。用紙を整理。"
        corrected_guidance(world, record, text)
    assert saved_while_generating(world, document, *during)["problems"] == ["selection_changed"]
    for _ in range(2):
        shown = world.generate(document)
        assert (shown["values"]["guidance"], shown["problems"]) == (text if corrected else HELD, [])
    world.save(document, {"guidance_excerpt": HELD})  # 今の版と見比べて採り直す
    assert world.generate(document)["values"]["guidance"] == HELD


def test_a_held_excerpt_adopted_again_during_the_next_generation_is_used(world):
    """見比べた版を示せなかった採用も、作成の後の版と見比べて採り直せば、それが次の作成の途中でも使う。"""
    _, record, document = drafted(world, "caremanager", guidance=HELD_SOURCE)
    corrected_guidance(world, record, "家族の話\n合成の説明。用紙を整理。")
    saved_while_generating(world, document, HELD)
    assert saved_while_generating(world, document, HELD)["problems"] == ["selection_changed"]
    assert world.generate(document)["values"]["guidance"] == HELD


def test_a_held_excerpt_adopted_during_the_first_generation_was_compared_with_nothing(world):
    visit = world.visit()
    world.record(visit, guidance=HELD_SOURCE)
    document = world.open(visit, "caremanager")
    saved_while_generating(world, document, HELD)
    assert world.generate(document)["values"]["guidance"] == HELD_SOURCE


@pytest.mark.parametrize("first", [True, False])
def test_saving_the_same_held_excerpt_right_after_the_generation_is_audited_and_used(world, first):
    """見比べた版を示せなかった採用を、作り直さずに同じ文で保存し直したら、監査に残し、次の作成で使う。"""
    if first:
        visit = world.visit()
        world.record(visit, guidance=HELD_SOURCE)
        document = world.open(visit, "caremanager")
    else:
        _, record, document = drafted(world, "caremanager", guidance=HELD_SOURCE)
        corrected_guidance(world, record, "家族の話\n合成の説明。用紙を整理。")
    saved_while_generating(world, document, HELD)
    saved = world.save(document, {"guidance_excerpt": HELD})
    assert saved["problems"] == ["selection_changed"]
    assert world.save_event() == {"version": saved["version"], "items": [], "resaved": ["guidance_excerpt"]}
    shown = world.generate(document)
    assert (shown["values"]["guidance"], shown["problems"]) == (HELD, [])


def test_a_choice_without_a_source_row_is_never_marked_as_uncompared(world):
    """載せない処方の選択は見比べる行を持たない。作成の途中で変えても、同じ値の保存を採り直しと扱わない。"""
    dropped = world.rx("2026-12-01")
    _, _, document = drafted(world, "caremanager", guidance=HELD_SOURCE)
    chosen = {"prescription_excluded": [str(dropped["prescription_id"])]}
    job = pipeline.begin(world.db, REGISTRY, document["document_id"], actor=world.clerk, today=TODAY)
    world.save(document, chosen)
    done = pipeline.complete(world.db, REGISTRY, job, actor=world.clerk, allowed=None, suggest=False,
                             today=TODAY)["document"]
    assert done["problems"] == ["selection_changed"]
    assert "uncompared" not in json.loads(documents.row(world.db, document["document_id"])["binding_json"])
    assert world.save(document, chosen)["problems"] == ["selection_changed"]
    assert "resaved" not in world.save_event()


def test_a_passing_excerpt_changed_while_generating_expires_after_a_correction(world):
    """照合が通る短縮文でも、訂正前の記録を見て採った文は使わない。"""
    _, record, document = drafted(world, "caremanager", guidance="合成の説明。用紙を整理。")
    world.save(document, {"guidance_excerpt": HELD})
    world.generate(document)
    corrected_guidance(world, record, "合成の説明。用紙を整理。合成の追記。")
    assert saved_while_generating(world, document, "用紙を整理。")["problems"] == ["selection_changed"]
    assert world.generate(document)["values"]["guidance"] == "合成の説明。用紙を整理。合成の追記。"
    assert world.save(document, {"guidance_excerpt": HELD})["problems"] == ["selection_changed"]
    assert world.generate(document)["values"]["guidance"] == HELD
    world.save(document, {"guidance_excerpt": "用紙を整理。"})
    assert "resaved" not in world.save_event()
    assert world.generate(document)["values"]["guidance"] == "用紙を整理。"


def test_a_passing_excerpt_is_not_carried_across_confirmation_changes(world):
    original = "合成の説明。用紙を整理。"
    _, record, document = drafted(world, "caremanager", guidance=original)
    world.save(document, {"guidance_excerpt": HELD})
    assert world.generate(document)["values"]["guidance"] == HELD
    corrected = original + "合成の追記。"
    corrected_guidance(world, record, corrected)
    for _ in range(2):
        assert world.generate(document)["values"]["guidance"] == corrected
    world.save(document, {"guidance_excerpt": HELD})
    assert world.save_event()["resaved"] == ["guidance_excerpt"]
    assert world.generate(document)["values"]["guidance"] == HELD


@pytest.mark.parametrize("original", [HELD_SOURCE, "合成の説明。用紙を整理。"])
def test_a_held_excerpt_adopted_before_a_handover_can_be_adopted_again(world, original):
    """担当の交代で短縮は失効し、同じ文を採り直せば、また書面に使う。"""
    held = HELD
    _, _, document = drafted(world, "caremanager", guidance=original)
    world.save(document, {"guidance_excerpt": held})
    assert world.generate(document)["values"]["guidance"] == held
    contact = world.db.execute("SELECT contact_id FROM patient_organizations WHERE organization_id=?",
                               (world.manager,)).fetchone()[0]
    with homecare_store.transaction(world.db):
        lifecycle.retarget_draft_tx(world.db, REGISTRY, document["document_id"], contact, actor=world.pharmacist,
                                    expected_version=world.get(document)["version"], today=TODAY)
    for _ in range(2):
        assert world.generate(document)["values"]["guidance"] == original
    world.save(document, {"guidance_excerpt": held})
    assert world.generate(document)["values"]["guidance"] == held


def test_only_a_pharmacist_can_save_or_clear_report_excerpts_in_draft_and_correction(world):
    original = "合成の説明。用紙を整理。"
    _, _, document = drafted(world, "caremanager", guidance=original)
    with pytest.raises(ValueError, match="not_qualified"):
        world.save(document, {"guidance_excerpt": "合成の説明。"}, actor=world.clerk)
    world.save(document, {"guidance_excerpt": "合成の説明。"})
    with pytest.raises(ValueError, match="not_qualified"):
        world.save(document, {"guidance_excerpt": ""}, actor=world.clerk)
    generated = world.generate(document)
    assert generated["values"]["guidance"] == "合成の説明。"
    confirmed = world.confirm(generated)
    with homecare_store.transaction(world.db):
        lifecycle.start_correction_tx(world.db, REGISTRY, confirmed["document_id"], "合成の訂正理由",
                                      expected_version=confirmed["version"], actor=world.pharmacist, today=TODAY)
    with pytest.raises(ValueError, match="not_qualified"):
        world.save(document, {"guidance_excerpt": ""}, actor=world.clerk)
    with pytest.raises(ValueError, match="not_qualified"):
        world.save(document, {"guidance_excerpt": "合成の説明。"}, actor=world.clerk)
    world.save(document, {"guidance_excerpt": ""})
    assert world.generate(document)["values"]["guidance"] == original


def test_only_a_pharmacist_writes_the_key_message(world):
    visit = world.visit()
    world.record(visit)
    document = world.open(visit)
    with pytest.raises(ValueError, match="not_qualified"):
        world.save(document, {"key_message": KEY}, actor=world.clerk)
    assert world.save(document, {"key_message": KEY})["values"]["key_message"] == KEY


def test_the_key_message_survives_generation_other_saves_confirmation_and_correction(world):
    dropped = world.rx("2026-12-01")
    visit = world.visit()
    world.record(visit)
    document = world.open(visit)
    world.save(document, {"key_message": KEY})
    generated = world.generate(document)
    assert generated["values"]["key_message"] == KEY
    saved = world.save(generated, {"prescription_excluded": [str(dropped["prescription_id"])]})
    assert saved["values"]["key_message"] == KEY
    confirmed = world.confirm(world.generate(saved))
    assert documents.version(world.db, REGISTRY, document["document_id"], 1)["values"]["key_message"] == KEY
    with homecare_store.transaction(world.db):
        correcting = lifecycle.start_correction_tx(world.db, REGISTRY, document["document_id"], "合成の訂正",
                                                   expected_version=confirmed["version"], actor=world.pharmacist,
                                                   today=TODAY)
    assert correcting["values"]["key_message"] == KEY
    world.save(correcting, {"key_message": "合成の書き直し"})
    assert documents.version(world.db, REGISTRY, document["document_id"], 1)["values"]["key_message"] == KEY


def test_the_key_message_is_checked_like_the_record_text(world):
    world.rx("2026-12-01")
    visit = world.visit()
    world.record(visit)
    document = world.generate(world.open(visit))
    document = world.save(document, {"key_message": "合成薬A錠10mg を飲み忘れていた。"})
    issues = reviewed(world, document)["issues"]
    assert [(i["item"], i["kind"], i["found"]) for i in issues] == [("key_message", "amount", "10mg")]


def test_the_left_out_prescriptions_are_not_searched_but_the_key_message_is(world):
    from unittest.mock import Mock

    import homecare_search
    import pharmacy_search

    dropped = world.rx("2026-12-01")
    visit = world.visit()
    world.record(visit)
    document = world.open(visit)
    world.save(document, {"key_message": KEY, "prescription_excluded": [str(dropped["prescription_id"])]})
    world.confirm(world.generate(document))
    search = homecare_search.LedgerSearch(world.db, Mock(), registry=REGISTRY, allowed=None, patients=None,
                                          projects=None, actor=world.clerk)
    search.patient_item = Mock()
    pharmacy_search.providers(search)["reports"]()
    parts = search.patient_item.call_args.args[4:]
    assert KEY in parts
    assert str(dropped["prescription_id"]) not in parts


# ---- 選び方の境目 ----

def test_after_a_source_is_unmerged_the_other_source_is_no_longer_compared(world):
    import pharmacy_sources as sources
    old = world.rx("2026-11-20", institution="合成 旧医院")
    visited_before(world)
    current = world.rx("2026-12-01", institution="合成 医院")
    with homecare_store.transaction(world.db):
        merged = sources.merge_tx(world.db, old["source_id"], current["source_id"], "合成の統合",
                                  expected_version=sources.get(world.db, old["source_id"])["version"],
                                  actor=world.pharmacist)
    assert reported(world)[1]["values"]["prescription_changes"][1] == "前回から変わりはありません。"
    with homecare_store.transaction(world.db):
        sources.unmerge_tx(world.db, old["source_id"], "合成の解除", expected_version=merged["version"],
                           actor=world.pharmacist)
    visit = world.visit("2026-12-11")
    world.record(visit)
    changes = world.generate(world.open(visit))["values"]["prescription_changes"]
    assert "同じ処方元の前回の処方はありません。処方元の違う処方とは比べていません。" in changes


def test_unmerging_the_source_after_drafting_asks_for_a_new_draft_and_marks_the_confirmed_report(world):
    import pharmacy_sources as sources
    old = world.rx("2026-11-20", institution="合成 旧医院")
    visited_before(world)
    current = world.rx("2026-12-01", institution="合成 医院")
    with homecare_store.transaction(world.db):
        merged = sources.merge_tx(world.db, old["source_id"], current["source_id"], "合成の統合",
                                  expected_version=sources.get(world.db, old["source_id"])["version"],
                                  actor=world.pharmacist)
    visit, document = reported(world)
    confirmed = world.confirm(document)
    draft = world.generate(world.open(visit, "caremanager"))
    assert world.get(draft)["problems"] == []
    with homecare_store.transaction(world.db):
        sources.unmerge_tx(world.db, old["source_id"], "合成の解除", expected_version=merged["version"],
                           actor=world.pharmacist)
    shown = world.get(confirmed)
    assert shown["values"] == confirmed["values"]
    assert ["pharmacy.visit_report_selection", visit["visit_id"]] in shown["changed"]
    stale = world.get(draft)  # まだ確定していない下書きは、作り直すまで確定できない
    assert "evidence_corrected" in stale["problems"]
    with pytest.raises(ValueError, match="evidence_corrected"):
        world.confirm(stale)


def test_a_prescription_registered_after_drafting_asks_for_a_new_draft(world):
    world.rx("2026-12-01")
    visit, document = reported(world)
    assert world.get(document)["problems"] == []
    world.rx("2026-12-05")
    shown = world.get(document)
    assert "evidence_corrected" in shown["problems"]
    assert ["pharmacy.visit_report_selection", visit["visit_id"]] in shown["changed"]
    with pytest.raises(Exception):
        world.confirm(shown)


def test_recording_a_collection_alone_neither_stops_confirming_nor_marks_the_report(world):
    import homecare_document_delivery as delivery
    import pharmacy_visit_tasks as visit_tasks

    def collect(amount):  # 集金の記録（訪問時の用件の保存）。訪問の版だけが進む
        before = homecare_visits.visit(world.db, visit["visit_id"])["version"]
        visit_tasks.save(world.db, visit["visit_id"], {"collection": "pending", "method": "cash", "amount_yen": amount},
                         actor=world.clerk, expected_version=before, expected_review=None)
        assert homecare_visits.visit(world.db, visit["visit_id"])["version"] > before

    visit, _record, document = drafted(world)
    collect(1234)
    assert world.get(document)["problems"] == []
    confirmed = world.confirm(world.get(document))
    seen = reviewed(world, confirmed, confirmed_version=1)
    checked = {"kinds": sorted({issue["kind"] for issue in seen["issues"]} - {"required"}),
               "rows": {issue["row"]: issue["choices"][0][0] for issue in seen["issues"] if issue["kind"] == "required"}}
    with homecare_store.transaction(world.db):
        delivery.output_tx(world.db, REGISTRY, confirmed["document_id"], 1, expected_version=confirmed["version"],
                           expected_digest=confirmed["digest"], actor=world.clerk, today=TODAY,
                           expected_check=seen["digest"], checked=checked)
    collect(2345)
    shown = world.get(confirmed)
    assert (shown["problems"], shown["changed"]) == ([], [])



def test_a_visit_on_the_same_day_is_not_the_previous_visit(world):
    visited_before(world)
    world.rx("2026-12-05")
    world.record(world.visit())  # 同じ日の別の訪問
    chosen = visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY)
    assert (chosen["state"], chosen["previous_visit_on"]) == ("since_previous", PREVIOUS_VISIT)


def test_another_patients_prescription_is_never_chosen(world):
    other = homecare_records.create(world.db, "patient", {"name": "合成 太郎", "phone": "0"}, actor=world.pharmacist,
                                    registry=REGISTRY)["patient_id"]
    prescriptions.create(world.db, {"patient_id": other, "issued_on": "2026-12-01", "institution": "合成 医院",
                                    "prescription_kind": "regular", "lines": [line("合成薬Z錠", days=14)],
                                    "prep_groups": [], "mixes": []}, actor=world.clerk)
    assert visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY)["state"] == "none"


def test_the_prescription_day_not_the_start_day_decides_the_visit(world):
    before = world.rx("2026-11-25", line("合成薬A錠5mg", days=14, started_on="2026-12-01"))
    visited_before(world)
    chosen = visit_report.visit_prescriptions(world.db, world.pid, VISIT_DAY)
    assert (chosen["state"], chosen["prescription_ids"]) == ("latest", [before["prescription_id"]])


def test_report_checks_the_total_of_the_selected_course(world):
    world.rx("2026-12-01")
    _, _, document = drafted(world, guidance="合成薬A錠5mg、計82錠。")
    issue, = reviewed(world, document)["issues"]
    assert issue["found"] == "82錠" and issue["against"].endswith("錠")


def test_report_does_not_accept_an_issue_date_as_the_visit(world):
    world.rx("2026-12-01")
    _, _, document = drafted(world, guidance="訪問日12/1。処方日12/10。")
    issues = reviewed(world, document)["issues"]
    assert [i["found"] for i in issues] == ["12/1", "12/10"]
    assert "訪問日 2026-12-10" in issues[0]["against"]
    assert "処方日 2026-12-01" in issues[1]["against"]


@pytest.mark.parametrize("kind", ["pharmacy.physician_joint", "pharmacy.multi_staff"])
def test_next_visit_uses_the_earliest_pharmacist_visit(world, kind):
    world.visit("2026-12-11", status="planned", kind="pharmacy.delivery")
    world.visit("2026-12-12", status="cancelled")
    world.visit("2026-12-13", status="planned", kind=kind)
    world.visit("2026-12-14", status="planned")
    _, _, document = drafted(world, guidance="次回訪問予定日は12/13。次回訪問は12/14。")
    issue, = reviewed(world, document)["issues"]
    assert issue["found"] == "12/14" and "次回訪問日 2026-12-13" in issue["against"]


def test_preparation_and_problem_closure_do_not_adopt_references_into_the_report(world):
    """#926/#1415: previsit guidance and the report period are deliberately different."""
    from contextlib import contextmanager

    import homecare_api
    import homecare_suggestions
    import pharmacy_api
    import pharmacy_evidence

    db, actor, patient = world.db, world.pharmacist, world.pid
    links.link(db, patient, 11, actor=actor)
    guidance = world.visit("2026-11-20")
    world.record(guidance, guidance="合成検索結果のみ")
    world.rx("2026-11-24")
    world.record(world.visit(PREVIOUS_VISIT), guidance="")
    delivery = world.visit("2026-12-03", kind="pharmacy.delivery")
    current = world.rx("2026-12-01", line("合成薬B錠", days=7))
    visit = world.visit()
    draft = world.record(visit, confirm=False, guidance="合成の確認済み事項")

    @contextmanager
    def reader(projects):
        assert projects == [11]
        yield [{"project_id": 11, "patient_name": "合成 花子"}], lambda link, **_: {
            "snapshot": {}, "sections": [{"key": "changes", "items": [{"quotes": ["合成参照のみ"]}]}]}

    with homecare_store.transaction(db):
        homecare_suggestions.propose_tx(db, "pharmacy.medication_mention", patient, {"text": "合成未採用候補"},
                                        {"post_id": 17}, "synthetic-review", actor=actor)
    brief = homecare_api.read(db, "sheet-brief", {"patient": patient, "project": 11, "compare": "guidance",
                                                "visit": visit["visit_id"]}, registry=REGISTRY, sheet_reader=reader)
    assert brief["mcs"]["since_visit"]["visit_id"] == guidance["visit_id"]
    assert "合成参照のみ" in str(brief["data"])
    latest = homecare_api.read(db, "sheet-brief", {"patient": patient, "project": 11, "compare": "visit",
                                                 "visit": visit["visit_id"]}, registry=REGISTRY, sheet_reader=reader)
    assert latest["mcs"]["since_visit"]["visit_id"] == delivery["visit_id"]
    compared = pharmacy_api.read(db, "previsit-sheet", {"patient": patient}, registry=REGISTRY)
    assert compared["sheet"]["prescription_diff"]["evidence"][0]["prescription_id"] == current["prescription_id"]
    matches = list(pharmacy_evidence.rows(db, patient, "records", "2026-11-01", VISIT_DAY, (), detail=False))
    assert "合成検索結果のみ" in str(matches)
    assert "合成の確認済み事項" not in str(matches)

    problem = pharmacy_api.write(db, "problem.create", {"patient_id": patient, "values": {
        "title": "合成課題のみ", "assessment": "合成評価のみ", "precision": "unknown", "assignee": actor}},
        actor=actor, registry=REGISTRY)["record"]
    pharmacy_api.write(db, "problem.close", {"patient_id": patient, "id": problem["problem_id"],
                                            "expected_version": problem["version"], "reason": "合成終了理由"},
                       actor=actor, registry=REGISTRY)
    assert db.execute("SELECT status FROM pharmacy_visit_records WHERE record_id=?", (draft["record_id"],)).fetchone()[0] == "draft"
    assert not db.execute("SELECT 1 FROM documents").fetchone()
    with homecare_store.transaction(db):
        records_reports.confirm_tx(db, REGISTRY, draft["record_id"], expected_version=draft["version"], actor=actor)
    document = world.generate(world.open(visit))
    assert document["status"] == "draft"
    assert visit_report.visit_prescriptions(db, patient, VISIT_DAY) == {
        "state": "since_previous", "previous_visit_on": PREVIOUS_VISIT, "prescription_ids": [current["prescription_id"]],
        "previous_done_on": "2026-12-03", "visit_on": VISIT_DAY,
        "issued_on": {str(current["prescription_id"]): "2026-12-01"}}
    assert "合成の確認済み事項" in str(document["values"])
    for excluded in ("合成参照のみ", "合成未採用候補", "合成検索結果のみ", "合成課題のみ", "合成評価のみ", "合成終了理由"):
        assert excluded not in str(document["values"])


@pytest.mark.parametrize("has_regular", [True, False])
def test_only_a_completed_earlier_visit_needs_a_period_check_without_a_confirmed_record(world, has_regular):
    world.visit("2026-12-08", status="cancelled")
    world.visit("2026-12-09", status="planned")
    world.visit(VISIT_DAY)
    world.rx("2026-12-01", kind="temporary")
    if has_regular:
        world.rx("2026-11-25")
        chosen = world.rx("2026-11-25", create=create_separate)
    _, draft = reported(world)
    assert "confirmation_notice" not in draft["header"]["drafter"]
    original = world.confirm(draft)
    world.visit("2026-12-02", kind="pharmacy.delivery")
    assert world.get(original)["header"] == original["header"]
    assert "source_changed" in {i["kind"] for i in reviewed(world, original)["issues"]}
    with homecare_store.transaction(world.db):
        correction = lifecycle.start_correction_tx(
            world.db, REGISTRY, original["document_id"], "合成の訂正", expected_version=original["version"],
            actor=world.pharmacist, today=TODAY)
    fresh = world.generate(correction)
    notice = fresh["header"]["drafter"]["confirmation_notice"]
    assert notice["previous_visit_on"] is None and notice["previous_done_on"] == "2026-12-02"
    assert notice["state"] == ("latest" if has_regular else "none")
    assert notice["prescription_ids"] == ([chosen["prescription_id"]] if has_regular else [])
    with pytest.raises(ContractError, match="check_required"):
        world.confirm(fresh)
    assert documents.version(world.db, REGISTRY, original["document_id"], 1)["header"] == original["header"]
