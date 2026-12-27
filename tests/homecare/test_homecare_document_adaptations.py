"""文書の表し方の改善候補（documents D03, #1113）: 集約の条件、承認と見送り、権限、期限。すべて合成で、一時台帳だけを使う。"""
import json
import sqlite3
import time

import pytest

import homecare_api
import homecare_document_adaptations as adaptations
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_history
import homecare_modules
import homecare_records as records
import homecare_schema_contract as contract
import homecare_store
import homecare_visits as visits
from homecare_document_context import ContextRequest
from test_homecare_document_pipeline import registry_with

KEY = "nursing.sentence_end"
PLAIN, POLITE = "合成の所見がある。", "合成の所見があります。"
DAY = 24 * 3600


def sentence_end(text):
    return "polite" if text.endswith("ます。") else "plain" if text.endswith("ある。") else None


ENTRY = {"label": "文末", "type": "enum", "default": "plain", "enum": {"plain": "常体", "polite": "敬体"},
         "documents": ("nursing.note",), "level": "L0", "observe": sentence_end}


def registry_of(declared, *, before=PLAIN):
    registry = registry_with(candidates=lambda materials, items: {"assessment": before})
    api = next(module for module in registry.modules if module.name == "nursing").api
    api.DOCUMENT_TERMS = {"nursing.note": lambda text: []}
    api.DOCUMENT_ADAPTATIONS = declared
    return registry


REGISTRY = registry_of({KEY: ENTRY})


class Desk:
    """収集を有効にした台帳と、管理者・職員2人。"""

    def __init__(self, db):
        self.db = db
        self.admin = self.staff("合成 管理者", first=True)
        self.nurses = [self.staff(f"合成 職員{n}", qualifications=["nursing.nurse"]) for n in (1, 2)]

    def staff(self, name, *, first=False, **values):
        return records.create(self.db, "staff", {"name": name, **values}, actor=None if first else self.admin,
                              registry=REGISTRY)["staff_id"]

    def patient(self):
        return records.create(self.db, "patient", {"name": "合成 花子", "phone": "0"}, actor=self.admin,
                              registry=REGISTRY)["patient_id"]

    def edit(self, actor, patient=None, *, after=POLITE, registry=REGISTRY):
        """候補を after に直して確定する。"""
        patient = patient or self.patient()
        visit = visits.create(self.db, registry, {"patient_id": patient, "staff_id": actor, "kind": "nursing.visit",
                                                  "visit_date": "2026-06-10", "start_time": "10:00"}, actor=actor)
        with homecare_store.transaction(self.db):
            document_id = documents.open_draft_tx(self.db, registry, ContextRequest(
                patient, "nursing.note", 1, visit_id=visit["visit_id"]), actor=actor)["document_id"]
        self.confirm(document_id, actor, after, registry)
        return document_id

    def correct(self, document_id, actor, after, *, memo="合成の所見", suggest=False):
        """訂正を始めて after で確定する。suggest が無ければ候補を作り直さない。"""
        with homecare_store.transaction(self.db):
            lifecycle.start_correction_tx(self.db, REGISTRY, document_id, "合成の訂正", actor=actor,
                                          expected_version=documents.row(self.db, document_id)["version"])
        self.confirm(document_id, actor, after, memo=memo, suggest=suggest)

    def confirm(self, document_id, actor, after, registry=REGISTRY, *, memo="合成の所見", suggest=True):
        if suggest:
            pipeline.generate(self.db, registry, document_id, actor=actor, suggest=True)
        with homecare_store.transaction(self.db):
            documents.save_draft_tx(self.db, registry, document_id, {"memo": memo, "assessment": after},
                                    actor=actor, expected_version=documents.row(self.db, document_id)["version"])
        draft = documents.get(self.db, registry, document_id)
        with homecare_store.transaction(self.db):
            lifecycle.confirm_tx(self.db, registry, document_id, expected_version=draft["version"],
                                 expected_digest=draft["digest"], actor=actor)

    def enable(self, value=True):
        version = homecare_api.homecare_settings.read(self.db, REGISTRY)["settings"][adaptations.COLLECT_KEY]["version"]
        self.write("settings.update", changes=[{"key": adaptations.COLLECT_KEY, "value": value,
                                                "expected_version": version}], reason="合成の理由")

    def write(self, op, *, actor=None, resident=True, member=None, allowed=None, **body):
        actor = actor or self.admin
        context = {"resident": resident, "staff_id": member or actor, "auth_method": "session"}
        return homecare_api.write(self.db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                                  actor_context=context if resident else None)

    def collect(self, *, now=None, registry=REGISTRY):
        with homecare_store.transaction(self.db):
            return adaptations.collect_tx(self.db, registry, self.admin, admin=True, resident=True, now=now)

    def decide(self, step, proposal_id, *, now=None, version=1, registry=REGISTRY):
        with homecare_store.transaction(self.db):
            return step(self.db, registry, proposal_id, actor=self.admin, admin=True, resident=True,
                        expected_version=version, reason="合成の理由", now=now)

    def page(self, **params):
        return homecare_api.read(self.db, "document-adaptations", {"actor": str(self.admin), **params}, registry=REGISTRY)

    def rows(self):
        return [tuple(row) for row in self.db.execute(
            "SELECT scope,scope_value,value_json,evidence_count,patient_count,status FROM document_adaptation_proposals "
            "ORDER BY proposal_id")]

    def dump(self):
        """候補・根拠・設定・監査のすべての行。"""
        return {table: [tuple(row) for row in self.db.execute(f"SELECT * FROM {table}")] for table in (
            "document_adaptation_proposals", "document_adaptation_evidence", "homecare_settings", "audit_events")}


@pytest.fixture
def desk(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    made = Desk(db)
    made.enable()
    yield made
    db.close()


@pytest.fixture
def proposed(desk):
    """職員1人の範囲の候補が1件ある台帳。"""
    for _ in range(3):
        desk.edit(desk.nurses[0])
    assert desk.collect() == 1
    return desk


# ---- 集約 ----

def test_nothing_is_collected_while_the_setting_keeps_its_default(desk):
    assert homecare_modules.CORE.settings[adaptations.COLLECT_KEY]["default"] is False
    desk.db.execute("DELETE FROM homecare_settings")
    for _ in range(3):
        desk.edit(desk.nurses[0])
    with pytest.raises(ValueError, match="module_disabled"):
        desk.write("document-adaptation.collect")
    assert desk.rows() == [] and desk.page() == {
        "available": True, "collecting": False, "items": [], "applying": False, "rules": []}


def test_a_staff_members_edits_become_one_proposal_for_that_person(desk):
    for expected in (0, 0, 1):
        desk.edit(desk.nurses[0])
        assert desk.collect() == expected
    assert desk.rows() == [("staff", str(desk.nurses[0]), '"polite"', 3, 3, "proposed")]
    # 同じ記録から何度集めても、根拠が増えても、決まるまでは1件のまま。
    desk.edit(desk.nurses[0])
    assert desk.write("document-adaptation.collect") == {"created": 0} and len(desk.rows()) == 1
    (item,) = desk.page()["items"]
    assert {name: item[name] for name in ("status", "scope_label", "document_label", "label", "value_label",
                                          "default_label", "patient_count")} == {
        "status": "proposed", "scope_label": "合成 職員1", "document_label": "合成の下書き", "label": "文末",
        "value_label": "敬体", "default_label": "常体", "patient_count": 3}


def test_repeated_edits_for_one_patient_count_once(desk):
    patient = desk.patient()
    for _ in range(4):
        desk.edit(desk.nurses[0], patient)
    desk.edit(desk.nurses[0])
    assert desk.collect() == 0
    desk.edit(desk.nurses[0])
    assert desk.collect() == 1 and desk.rows()[0][3:5] == (6, 3)


def test_one_persons_habit_is_not_proposed_for_everyone(desk):
    first, second = desk.nurses
    desk.edit(first), desk.edit(first), desk.edit(second)
    assert desk.collect() == 2
    assert {row[:2] for row in desk.rows()} == {("office", ""), ("qualification", "nursing.nurse")}


def test_a_scope_whose_edits_disagree_gets_no_proposal(desk):
    first, second = desk.nurses
    for _ in range(3):
        desk.edit(first)
    mixed = registry_of({KEY: ENTRY}, before=POLITE)
    desk.edit(second, after=PLAIN, registry=mixed)
    assert desk.collect() == 1 and desk.rows()[0][0] == "staff"


def test_the_standard_way_of_writing_is_never_proposed(desk):
    mixed = registry_of({KEY: ENTRY}, before=POLITE)
    for _ in range(3):
        desk.edit(desk.nurses[0], after=PLAIN, registry=mixed)
    assert desk.collect() == 0


@pytest.mark.parametrize("after", ["合成の所見がない。", "合成の所見があるかもしれない。", PLAIN])
def test_only_style_and_format_edits_are_evidence(desk, after):
    always = {KEY: {**ENTRY, "observe": lambda text: "polite"}}
    for _ in range(3):
        desk.edit(desk.nurses[0], after=after)
    assert desk.collect(registry=registry_of(always)) == 0


def test_a_later_correction_replaces_the_earlier_edit(proposed):
    desk = proposed
    document_id = desk.edit(desk.nurses[1])
    desk.edit(desk.nurses[1]), desk.edit(desk.nurses[1])
    desk.correct(document_id, desk.nurses[1], PLAIN, suggest=True)
    assert desk.collect() == 2  # 2人の合計では5人分なので資格と事業所だけ。2人目だけでは2人分しかない
    assert [row[0] for row in desk.rows()].count("staff") == 1


@pytest.mark.parametrize("after,memo,created", [(PLAIN, "合成の所見", 0), (POLITE, "合成の別の所見", 1)],
                         ids=["the_edited_text_is_replaced", "only_another_item_is_corrected"])
def test_a_correction_without_new_candidates_counts_only_the_text_that_remains(desk, after, memo, created):
    nurse = desk.nurses[0]
    for document_id in [desk.edit(nurse) for _ in range(3)]:
        desk.correct(document_id, nurse, after, memo=memo)
    assert desk.db.execute("SELECT count(*),max(confirmed_version) FROM document_feedback").fetchone()[:] == (3, 1)
    assert desk.collect() == created


@pytest.mark.parametrize("change", [
    {"observe": lambda text: 1 / 0}, {"observe": lambda text: "formal"}, {"observe": lambda text: ["polite"]},
    {"level": "L1"}, {"documents": ("nursing.letter",)},
], ids=["raises", "unlisted_value", "wrong_type", "other_level", "other_kind"])
def test_a_reading_that_does_not_fit_the_declaration_is_no_evidence(desk, change):
    for _ in range(3):
        desk.edit(desk.nurses[0])
    assert desk.collect(registry=registry_of({KEY: {**ENTRY, **change}})) == 0


def test_a_declaration_can_name_the_items_it_reads(desk):
    for _ in range(3):
        desk.edit(desk.nurses[0])
    assert desk.collect(registry=registry_of({KEY: {**ENTRY, "items": ("memo",)}})) == 0
    assert desk.collect(registry=registry_of({KEY: {**ENTRY, "items": ("assessment",)}})) == 1


def test_a_declaration_with_no_items_reads_every_item(desk):
    for _ in range(3):
        desk.edit(desk.nurses[0])
    assert desk.collect(registry=registry_of({KEY: {**ENTRY, "items": None}})) == 1


def test_edits_of_someone_who_left_are_not_evidence(desk):
    for _ in range(3):
        desk.edit(desk.nurses[0])
    desk.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (desk.nurses[0],))
    assert desk.collect() == 0


def test_another_offices_ledger_is_not_read(proposed, tmp_path):
    other = homecare_store.connect(tmp_path / "other.db", REGISTRY.modules)
    try:
        desk = Desk(other)
        desk.enable()
        assert desk.collect() == 0 and desk.page()["items"] == [] and len(proposed.page()["items"]) == 1
    finally:
        other.close()


# ---- 許可リスト ----

@pytest.mark.parametrize("change", [
    {"type": "str", "enum": None}, {"type": "str"}, {"default": "formal"}, {"default": ["plain"]}, {"enum": ("plain", "polite")},
    {"enum": {"plain": "常体"}}, {"label": " "}, {"level": "L3"}, {"level": "undetermined"}, {"documents": ()},
    {"documents": ("pharmacy.visit_report",)}, {"observe": None}, {"items": ()}, {"items": ("unknown",)}, {"items": "memo"}, {"prompt": "自由な指示"}, {"type": "bool"},
])
def test_a_malformed_declaration_is_refused(change):
    with pytest.raises(ValueError, match="invalid document adaptation"):
        adaptations.declarations(registry_of({KEY: {**ENTRY, **change}}))


@pytest.mark.parametrize("key", ["pharmacy.sentence_end", "sentence_end", 1])
def test_a_key_outside_the_module_is_refused(key):
    with pytest.raises(ValueError, match="invalid document adaptation"):
        adaptations.declarations(registry_of({key: ENTRY}))


def test_typed_settings_other_than_free_text_can_be_declared():
    flag = {**{name: ENTRY[name] for name in ("label", "documents", "observe")}, "type": "bool", "default": False, "level": "L1"}
    count = {**flag, "type": "int", "default": 1, "min": 1, "max": 3}
    assert set(adaptations.declarations(registry_of({"nursing.list": flag, "nursing.lines": count}))) == {
        "nursing.list", "nursing.lines"}
    assert adaptations.declarations(registry_of(None)) == {}


# ---- 承認と見送り ----

def test_an_approval_changes_only_the_proposal_and_the_audit(proposed):
    before = proposed.dump()
    out = proposed.write("document-adaptation.approve", id=1, expected_version=1, reason=" 合成の理由 ")
    after = proposed.dump()
    assert out == {"record": {"proposal_id": 1, "status": "approved", "version": 2}}
    assert after["homecare_settings"] == before["homecare_settings"]
    assert after["document_adaptation_evidence"] == before["document_adaptation_evidence"]
    kind, saved = proposed.db.execute("SELECT kind,after_json FROM audit_events ORDER BY event_id DESC").fetchone()
    assert kind == "document_adaptation.approve"
    assert json.loads(saved) == {"status": "approved", "version": 2, "reason": "合成の理由"}
    assert proposed.collect() == 0  # 承認済みと同じ候補は出し直さない
    assert [item["status"] for item in proposed.page()["items"]] == ["approved"]


@pytest.mark.parametrize("op", ["collect", "approve", "dismiss"])
def test_only_an_administrator_signed_in_to_the_resident_board_decides(proposed, op):
    body = {} if op == "collect" else {"id": 1, "expected_version": 1, "reason": "合成の理由"}
    before = proposed.dump()
    for refused, code in (({"actor": proposed.nurses[0]}, "admin_required"), ({"resident": False}, "resident_required"),
                          ({"member": proposed.nurses[0]}, "actor_required"), ({"allowed": {1}}, "project_not_allowed")):
        with pytest.raises(ValueError, match=code):
            proposed.write(f"document-adaptation.{op}", **refused, **body)
    assert proposed.dump() == before


def test_only_an_administrator_of_the_whole_office_reads_the_proposals(proposed):
    with pytest.raises(ValueError, match="admin_required"):
        proposed.page(actor=str(proposed.nurses[0]))
    with pytest.raises(ValueError, match="project_not_allowed"):
        homecare_api.read(proposed.db, "document-adaptations", {"actor": str(proposed.admin)}, registry=REGISTRY, allowed={1})


@pytest.mark.parametrize("change,code", [
    ({"expected_version": 2}, "version_conflict"), ({"expected_version": None}, "version_conflict"),
    ({"reason": " "}, "reason_required"), ({"reason": None}, "reason_required"),
    ({"reason": "あ" * 201}, "invalid_fields"), ({"id": 9}, "not_found"),
])
def test_a_stale_or_unexplained_decision_is_refused(proposed, change, code):
    before = proposed.dump()
    for op in ("approve", "dismiss"):
        with pytest.raises(ValueError, match=code):
            proposed.write(f"document-adaptation.{op}", **{"id": 1, "expected_version": 1, "reason": "合成の理由", **change})
    assert proposed.dump() == before


def test_a_decided_proposal_is_not_decided_again(proposed):
    proposed.write("document-adaptation.dismiss", id=1, expected_version=1, reason="合成の理由")
    for op, version, code in (("approve", 1, "version_conflict"), ("approve", 2, "already_decided"),
                              ("dismiss", 2, "already_decided")):
        with pytest.raises(homecare_store.Conflict, match=code):
            proposed.write(f"document-adaptation.{op}", id=1, expected_version=version, reason="合成の理由")


@pytest.mark.parametrize("declared", [None, {KEY: {**ENTRY, "enum": {"plain": "常体", "formal": "合成"}}},
                                      {KEY: {**ENTRY, "documents": ("nursing.letter",)}}])
def test_a_proposal_no_longer_on_the_list_is_neither_shown_nor_approved(proposed, declared):
    registry = registry_of(declared)
    assert adaptations.page(proposed.db, registry)["items"] == []
    with pytest.raises(ValueError, match="module_disabled"):
        proposed.decide(adaptations.approve_tx, 1, registry=registry)


# ---- 期限 ----

def test_an_undecided_proposal_expires_and_needs_new_evidence(proposed):
    later = time.time() + adaptations.RETENTION + 60
    assert adaptations.page(proposed.db, REGISTRY, now=later)["items"] == []
    with pytest.raises(homecare_store.Conflict, match="already_decided"):
        proposed.decide(adaptations.approve_tx, 1, now=later)
    assert proposed.collect(now=later) == 0
    assert [row[-1] for row in proposed.rows()] == ["expired"]


def test_a_dismissed_value_stays_away_until_its_own_deadline(proposed):
    start = time.time()
    proposed.decide(adaptations.dismiss_tx, 1, now=start + 60 * DAY)
    assert proposed.collect(now=start + 61 * DAY) == 0
    # 見送りから90日までは、新しい修正があっても出さない。
    with homecare_store.transaction(proposed.db):
        assert adaptations._is_blocked(proposed.db, ("staff", str(proposed.nurses[0]), "nursing.note", KEY, '"polite"'),
                                       start + 149 * DAY)
        assert not adaptations._is_blocked(proposed.db, ("staff", str(proposed.nurses[0]), "nursing.note", KEY, '"polite"'),
                                           start + 151 * DAY)


# ---- 監査と本文 ----

def test_a_failed_audit_takes_everything_back(proposed):
    for _ in range(3):
        proposed.edit(proposed.nurses[1])
    proposed.db.execute("CREATE TEMP TRIGGER refuse BEFORE INSERT ON audit_events WHEN NEW.kind LIKE 'document_adaptation.%' "
                        "BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
    before = proposed.dump()
    for op, body in (("collect", {}), ("approve", {"id": 1, "expected_version": 1, "reason": "合成の理由"}),
                     ("dismiss", {"id": 1, "expected_version": 1, "reason": "合成の理由"})):
        with pytest.raises(sqlite3.Error, match="synthetic"):
            proposed.write(f"document-adaptation.{op}", **body)
    assert proposed.dump() == before


def test_no_document_text_or_patient_reaches_the_tables_the_audit_or_the_answer(proposed):
    kept = proposed.dump()
    seen = json.dumps([kept["document_adaptation_proposals"], kept["document_adaptation_evidence"], proposed.page(),
                       [row for row in kept["audit_events"] if "document_adaptation." in str(row)]], ensure_ascii=False)
    assert "polite" in seen and not any(text in seen for text in ("所見", "合成 花子", "patient_id"))


def test_the_tables_follow_the_schema_contract_and_the_audit_has_names(desk):
    assert contract.lint_tables(desk.db, REGISTRY.modules) == []
    labels = {homecare_history.kind_label(f"document_adaptation.{verb}") for verb in ("propose", "approve", "dismiss", "expire")}
    assert len(labels) == 4 and "その他の操作" not in labels
