"""承認した表し方の適用（documents D04, #1114）: 既定の停止、範囲、食い違い、失効、前の版、生成の束縛。すべて合成。"""
import dataclasses
import json
import sqlite3
import time

import pytest

import homecare_adaptation_rules as rules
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
from homecare_document_context import ContextError, ContextRequest
from homecare_document_contract import ContractError
from homecare_modules import Registry
from test_homecare_document_adaptations import ENTRY, KEY
from test_homecare_document_pipeline import collect as standard_collect
from test_homecare_document_pipeline import registry_with

COUNT = "nursing.count"
COUNT_ENTRY = {"label": "行の数", "type": "int", "default": 1, "min": 1, "max": 3, "documents": ("nursing.note",),
               "level": "L1", "observe": lambda text: None}
TASKS = {"plain": "合成の記録がある。", "polite": "合成の記録があります。"}


def styled_collect(db, reading):
    return {**standard_collect(db, reading), "style": reading.style}


def styled_compose(materials, items):
    """表し方で変えるのは、作業の欄の言い回しだけ。"""
    values = {"visit_day": materials["day"], "tasks": [TASKS[materials["style"].get(KEY, "plain")]]}
    return {item: value for item, value in values.items() if item in items}


def registry_of(declared, **steps):
    registry = registry_with(**({"collect": styled_collect, "compose": styled_compose} | steps))
    next(module for module in registry.modules if module.name == "nursing").api.DOCUMENT_ADAPTATIONS = declared
    return registry


REGISTRY = registry_of({KEY: ENTRY, COUNT: COUNT_ENTRY})
DISABLED = Registry([], bundled=REGISTRY.modules[1:])


class Desk:
    """適用を有効にした台帳と、管理者・看護の職員2人。"""

    def __init__(self, db):
        self.db = db
        self.admin = self.staff("合成 管理者", first=True)
        self.nurse, self.other = (self.staff(f"合成 職員{n}", qualifications=["nursing.nurse"]) for n in (1, 2))

    def staff(self, name, *, first=False, **values):
        return records.create(self.db, "staff", {"name": name, **values}, actor=None if first else self.admin,
                              registry=REGISTRY)["staff_id"]

    def enable(self, value=True):
        version = homecare_api.homecare_settings.read(self.db, REGISTRY)["settings"][rules.APPLY_KEY]["version"]
        self.write("settings.update", changes=[{"key": rules.APPLY_KEY, "value": value, "expected_version": version}],
                   reason="合成の理由")

    def write(self, op, *, actor=None, resident=True, allowed=None, **body):
        actor = actor or self.admin
        context = {"resident": True, "staff_id": actor, "auth_method": "session"} if resident else None
        return homecare_api.write(self.db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                                  actor_context=context)

    def approved(self, value="polite", *, scope="office", scope_value="", kind="nursing.note", key=KEY):
        """承認済みの候補。集約と承認は test_homecare_document_adaptations が確かめる。"""
        now = time.time()
        return self.db.execute(
            "INSERT INTO document_adaptation_proposals(scope,scope_value,document_kind,setting_key,value_json,"
            "evidence_count,patient_count,status,expires_at,created_by,decided_by,decided_at,created_at,updated_at) "
            "VALUES(?,?,?,?,?,3,3,'approved',?,?,?,?,?,?)",
            (scope, scope_value, kind, key, json.dumps(value), now + adaptations.RETENTION, self.admin, self.admin, now,
             now, now)).lastrowid

    def change(self, step, target, version, *, now=None, registry=REGISTRY):
        with homecare_store.transaction(self.db):
            return step(self.db, registry, target, actor=self.admin, admin=True, resident=True, expected_version=version,
                        reason="合成の理由", now=now)

    def rule(self, value="polite", *, version=0, now=None, **scope):
        return self.change(rules.apply_tx, self.approved(value, **scope), version, now=now)

    def resolve(self, actor=None, kind="nursing.note", *, now=None, registry=REGISTRY):
        return rules.resolve(self.db, registry, kind, actor or self.nurse, now=now)

    def draft(self, actor=None, registry=REGISTRY):
        actor = actor or self.nurse
        patient = records.create(self.db, "patient", {"name": "合成 花子", "phone": "0"}, actor=self.admin,
                                 registry=REGISTRY)["patient_id"]
        visit = visits.create(self.db, registry, {"patient_id": patient, "staff_id": actor, "kind": "nursing.visit",
                                                  "visit_date": "2026-06-10", "start_time": "10:00"}, actor=actor)
        with homecare_store.transaction(self.db):
            return documents.open_draft_tx(self.db, registry, ContextRequest(
                patient, "nursing.note", 1, visit_id=visit["visit_id"]), actor=actor)["document_id"]

    def generate(self, document_id, actor=None, *, registry=REGISTRY):
        return pipeline.generate(self.db, registry, document_id, actor=actor or self.nurse)["document"]

    def save(self, document_id, values):
        with homecare_store.transaction(self.db):
            return documents.save_draft_tx(self.db, REGISTRY, document_id, values, actor=self.nurse,
                                           expected_version=documents.row(self.db, document_id)["version"])

    def confirm(self, document_id):
        draft = documents.get(self.db, REGISTRY, document_id)
        with homecare_store.transaction(self.db):
            return lifecycle.confirm_tx(self.db, REGISTRY, document_id, expected_version=draft["version"],
                                        expected_digest=draft["digest"], actor=self.nurse)

    def binding(self, document_id):
        return json.loads(documents.row(self.db, document_id)["binding_json"])

    def page(self):
        return homecare_api.read(self.db, "document-adaptations", {"actor": str(self.admin)}, registry=REGISTRY)

    def rows(self):
        return [tuple(row) for row in self.db.execute("SELECT * FROM document_adaptation_rules ORDER BY rule_id")]


@pytest.fixture
def desk(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    made = Desk(db)
    made.enable()
    yield made
    db.close()


# ---- 既定の停止 ----

def test_while_applying_is_off_the_draft_and_its_binding_are_the_standard_ones(desk):
    assert homecare_modules.CORE.settings[rules.APPLY_KEY]["default"] is False
    document_id = desk.draft()
    standard = desk.generate(document_id)
    fields = set(desk.binding(document_id))
    desk.rule()
    desk.enable(False)
    assert desk.resolve() == rules.Style()
    again = desk.generate(document_id)
    assert again["values"] == standard["values"] == {"visit_day": "2026-06-10", "tasks": [TASKS["plain"]]}
    assert set(desk.binding(document_id)) == fields == {"session", "evidence"} and set(again) == set(standard)
    desk.enable()
    assert desk.generate(document_id)["values"]["tasks"] == [TASKS["polite"]]


def test_nothing_is_applied_or_restored_while_applying_is_off_but_a_rule_can_be_stopped(desk):
    made = desk.rule()
    waiting = desk.approved(3, key=COUNT)
    desk.enable(False)
    for step, target, version in ((rules.apply_tx, waiting, 0), (rules.rollback_tx, made["rule_id"], 1)):
        with pytest.raises(ValueError, match="module_disabled"):
            desk.change(step, target, version)
    assert desk.change(rules.stop_tx, made["rule_id"], 1)["applied"] is False
    desk.enable()
    assert desk.resolve() == rules.Style()


def test_an_approval_alone_changes_no_document(desk):
    desk.approved()
    assert desk.resolve() == rules.Style()


# ---- 範囲 ----

def test_a_rule_reaches_only_its_staff_member_qualification_and_document_kind(desk):
    unqualified = desk.staff("合成 事務")
    desk.rule(scope="staff", scope_value=str(desk.nurse))
    assert [desk.resolve(actor).values for actor in (desk.nurse, desk.other)] == [{KEY: "polite"}, {}]
    desk.rule(3, key=COUNT, scope="qualification", scope_value="nursing.nurse")
    assert [desk.resolve(actor).values.get(COUNT) for actor in (desk.nurse, desk.other, unqualified)] == [3, 3, None]
    assert desk.resolve(kind="nursing.letter") == rules.Style()
    assert desk.generate(desk.draft(desk.other), desk.other)["values"]["tasks"] == [TASKS["plain"]]


def test_a_rule_off_the_allowed_list_is_dropped(desk):
    desk.rule()
    desk.rule(3, key=COUNT)
    narrowed = registry_of({KEY: {**ENTRY, "enum": {"plain": "常体", "formal": "合成"}}, COUNT: {**COUNT_ENTRY, "max": 2}})
    for registry in (DISABLED, narrowed, registry_of(None), registry_of({KEY: {**ENTRY, "type": "str"}})):
        assert desk.resolve(registry=registry) == rules.Style()
        assert not rules.still_applies(desk.db, registry, desk.resolve().stored(), desk.nurse)


@pytest.mark.parametrize("registry", [registry_of({KEY: {**ENTRY, "enum": {"plain": "常体", "formal": "合成"}}}),
                                      registry_of(None), DISABLED], ids=["value", "key", "module"])
def test_a_rule_that_is_unusable_for_now_stays_listed_and_can_be_stopped(desk, registry):
    made = desk.rule()
    shown = rules.page(desk.db, registry)
    assert shown["available"] is True
    assert [(rule["rule_id"], rule["state"], rule["value_label"]) for rule in shown["rules"]] == [
        (made["rule_id"], "unavailable", None)]
    assert rules.page(desk.db, registry, now=time.time() + rules.LIFETIME + 1)["rules"] == []
    desk.change(rules.stop_tx, made["rule_id"], 1, registry=registry)
    assert desk.resolve() == rules.Style()  # 宣言が元に戻っても効かない


# ---- 食い違い ----

def test_scopes_that_disagree_leave_the_standard_and_say_so(desk):
    office = desk.rule()
    mine = desk.rule("plain", scope="staff", scope_value=str(desk.nurse))
    assert desk.resolve() == rules.Style(conflicts=(KEY,)) and desk.resolve(desk.other).values == {KEY: "polite"}
    document_id = desk.draft()
    shown = desk.generate(document_id)
    assert shown["values"]["tasks"] == [TASKS["plain"]] and shown["problems"] == []
    assert shown["adaptations"] == [{"label": "文末", "value_label": "常体", "conflict": True, "versions": []}]
    assert {rule["rule_id"]: rule["state"] for rule in desk.page()["rules"]} == {
        office["rule_id"]: "conflict", mine["rule_id"]: "conflict"}
    desk.change(rules.stop_tx, mine["rule_id"], 1)
    assert desk.resolve().values == {KEY: "polite"}


def test_different_people_with_different_rules_are_no_conflict(desk):
    desk.rule(scope="staff", scope_value=str(desk.nurse))
    desk.rule("plain", scope="staff", scope_value=str(desk.other))
    assert [rule["state"] for rule in desk.page()["rules"]] == ["applied", "applied"]


def test_scopes_that_agree_keep_every_rule_they_used(desk):
    first, second = desk.rule(), desk.rule(scope="staff", scope_value=str(desk.nurse))
    style = desk.resolve()
    assert style.values == {KEY: "polite"} and style.rules == {KEY: [[first["rule_id"], 1], [second["rule_id"], 1]]}


def test_a_second_value_approved_for_one_scope_waits_until_the_first_is_stopped(desk):
    first, second = desk.approved(2, key=COUNT), desk.approved(3, key=COUNT)
    assert desk.resolve() == rules.Style()
    assert [(item["conflict"], item["applicable"]) for item in desk.page()["items"]] == [(True, True)] * 2
    made = desk.change(rules.apply_tx, first, 0)
    for proposal in (first, second):
        with pytest.raises(homecare_store.Conflict, match="adaptation_in_effect"):
            desk.change(rules.apply_tx, proposal, 1)
    assert {item["proposal_id"]: (item["conflict"], item["applicable"]) for item in desk.page()["items"]} == {
        first: (False, False), second: (True, False)}
    desk.change(rules.stop_tx, made["rule_id"], 1)
    assert desk.change(rules.apply_tx, second, 2)["rule_version"] == 3 and desk.resolve().values == {COUNT: 3}


# ---- 失効と前の版 ----

def test_a_rule_expires_and_can_be_applied_again(desk):
    start = time.time()
    proposal = desk.approved()
    desk.change(rules.apply_tx, proposal, 0, now=start)
    assert desk.resolve(now=start + rules.LIFETIME - 1).values == {KEY: "polite"}
    later = start + rules.LIFETIME
    assert desk.resolve(now=later) == rules.Style()
    assert [rule["state"] for rule in rules.page(desk.db, REGISTRY, now=later)["rules"]] == ["expired"]
    assert desk.change(rules.apply_tx, proposal, 1, now=later)["rule_version"] == 2


def test_going_back_adds_a_version_with_the_earlier_value(desk):
    first = desk.rule(2, key=COUNT)
    with pytest.raises(ValueError, match="not_found"):
        desk.change(rules.rollback_tx, first["rule_id"], 1)
    desk.change(rules.stop_tx, first["rule_id"], 1)
    second = desk.rule(3, key=COUNT, version=2)
    before = desk.rows()
    assert desk.page()["rules"][0]["earlier_label"] == "2"
    back = desk.change(rules.rollback_tx, second["rule_id"], 3)
    assert desk.resolve().values == {COUNT: 2} and desk.rows()[:-1] == before
    row = desk.db.execute("SELECT * FROM document_adaptation_rules WHERE rule_id=?", (back["rule_id"],)).fetchone()
    assert (row["rule_version"], row["value_json"], row["restores"]) == (4, "2", first["rule_id"])


def test_an_old_screen_changes_nothing(desk):
    made = desk.rule()
    desk.change(rules.stop_tx, made["rule_id"], 1)
    before = desk.rows()
    for step, target, version, code in (
            (rules.stop_tx, made["rule_id"], 1, "version_conflict"), (rules.stop_tx, made["rule_id"], 2, "version_conflict"),
            (rules.rollback_tx, made["rule_id"], 1, "version_conflict"), (rules.apply_tx, 1, 0, "version_conflict"),
            (rules.apply_tx, 1, None, "version_conflict"), (rules.stop_tx, made["rule_id"] + 1, 2, "already_ended"),
            (rules.stop_tx, 99, 1, "not_found"), (rules.apply_tx, 99, 0, "not_found")):
        with pytest.raises(ValueError, match=code):
            desk.change(step, target, version)
    assert desk.rows() == before


def test_an_undecided_proposal_is_not_applied(desk):
    proposal = desk.approved()
    desk.db.execute("UPDATE document_adaptation_proposals SET status='proposed',decided_by=NULL,decided_at=NULL")
    with pytest.raises(homecare_store.Conflict, match="not_confirmed"):
        desk.change(rules.apply_tx, proposal, 0)


# ---- 生成の束縛 ----

def test_the_binding_and_the_document_keep_the_rule_that_was_used(desk):
    made = desk.rule()
    document_id = desk.draft()
    shown = desk.generate(document_id)
    assert desk.binding(document_id)["style"] == {
        "values": {KEY: "polite"}, "rules": {KEY: [[made["rule_id"], 1]]}, "conflicts": []}
    assert shown["adaptations"] == [{"label": "文末", "value_label": "敬体", "conflict": False, "versions": [1]}]
    desk.save(document_id, {"memo": "合成の所見"})
    assert desk.binding(document_id)["style"]["values"] == {KEY: "polite"}


@pytest.mark.parametrize("change", ["stop", "setting"])
def test_a_rule_stopped_during_the_generation_stops_the_confirmation_until_regenerated(desk, change):
    made = desk.rule()
    document_id = desk.draft()
    desk.save(document_id, {"memo": "合成の所見"})
    job = pipeline.begin(desk.db, REGISTRY, document_id, actor=desk.nurse)
    if change == "stop":
        desk.change(rules.stop_tx, made["rule_id"], 1)
    else:
        desk.enable(False)
    done = pipeline.complete(desk.db, REGISTRY, job, actor=desk.nurse, allowed=None, suggest=False)["document"]
    assert (done["values"]["tasks"], done["problems"]) == ([TASKS["polite"]], ["adaptation_changed"])
    with pytest.raises(ContextError, match="adaptation_changed"):
        desk.confirm(document_id)
    assert desk.generate(document_id)["values"]["tasks"] == [TASKS["plain"]]
    assert desk.confirm(document_id)["problems"] == []


def test_a_draft_is_made_again_after_its_maker_leaves_the_scope(desk):
    desk.rule(scope="qualification", scope_value="nursing.nurse")
    document_id = desk.draft()
    assert desk.generate(document_id)["values"]["tasks"] == [TASKS["polite"]]
    desk.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (desk.other,))
    assert documents.get(desk.db, REGISTRY, document_id)["problems"] == []
    desk.db.execute("DELETE FROM staff_qualifications WHERE staff_id=?", (desk.nurse,))
    assert documents.get(desk.db, REGISTRY, document_id)["problems"] == ["adaptation_changed"]
    again = desk.generate(document_id)
    assert (again["values"]["tasks"], again["problems"]) == ([TASKS["plain"]], [])


def test_a_rule_applied_during_the_generation_waits_for_the_next_one(desk):
    document_id = desk.draft()
    job = pipeline.begin(desk.db, REGISTRY, document_id, actor=desk.nurse)
    desk.rule()
    done = pipeline.complete(desk.db, REGISTRY, job, actor=desk.nurse, allowed=None, suggest=False)["document"]
    assert (done["values"]["tasks"], done["problems"]) == ([TASKS["plain"]], []) and "adaptations" not in done
    assert desk.generate(document_id)["values"]["tasks"] == [TASKS["polite"]]


def test_a_confirmed_document_stays_as_it_is_after_the_rule_ends(desk):
    made = desk.rule()
    document_id = desk.draft()
    desk.generate(document_id)
    desk.save(document_id, {"memo": "合成の所見"})
    confirmed = desk.confirm(document_id)
    desk.change(rules.stop_tx, made["rule_id"], 1)
    assert documents.get(desk.db, REGISTRY, document_id) == confirmed and confirmed["problems"] == []
    assert documents.version(desk.db, REGISTRY, document_id)["problems"] == []
    # 訂正の下書きは確定前なので、作り直しを促す。
    with homecare_store.transaction(desk.db):
        draft = lifecycle.start_correction_tx(desk.db, REGISTRY, document_id, "合成の訂正", actor=desk.nurse,
                                              expected_version=confirmed["version"])
    assert draft["problems"] == ["adaptation_changed"]
    assert documents.version(desk.db, REGISTRY, document_id, 1)["problems"] == []


def test_a_disabled_module_leaves_the_document_readable(desk):
    desk.rule()
    document_id = desk.draft()
    desk.generate(document_id)
    shown = documents.get(desk.db, DISABLED, document_id)
    assert shown["problems"] == ["drafter_unavailable"] and shown["adaptations"] == []


def test_a_binding_made_before_the_field_existed_is_read_as_the_standard_one(desk):
    document_id = desk.draft()
    desk.generate(document_id)
    text = documents.row(desk.db, document_id)["binding_json"]
    session, evidence = documents.load_binding(text)
    assert "style" not in json.loads(text) and documents.binding_style(text) is None
    assert documents.dump_binding(session, evidence) == text


@pytest.mark.parametrize("style", [[], {}, {"values": {KEY: "polite"}, "rules": {}, "conflicts": []},
                                   {"values": {KEY: "polite"}, "rules": {KEY: [["1", 1]]}, "conflicts": []}])
def test_a_damaged_record_of_the_rules_is_an_invalid_binding(desk, style):
    document_id = desk.draft()
    desk.generate(document_id)
    desk.db.execute("UPDATE documents SET binding_json=? WHERE document_id=?",
                    (json.dumps({**desk.binding(document_id), "style": style}), document_id))
    assert documents.get(desk.db, REGISTRY, document_id)["problems"] == ["invalid_binding"]


def test_a_way_of_writing_cannot_lift_what_the_document_requires(desk):
    desk.rule()
    document_id = desk.draft()
    seen = {}

    def tampering(db, reading):
        with pytest.raises(TypeError):
            reading.style["required"] = False
        seen.update(reading.style)
        return styled_collect(db, reading)

    desk.generate(document_id, registry=registry_of({KEY: ENTRY, COUNT: COUNT_ENTRY}, collect=tampering))
    assert seen == {KEY: "polite"}
    assert documents.get(desk.db, REGISTRY, document_id)["missing"] == ["memo"]
    with pytest.raises(ContractError) as error:
        desk.confirm(document_id)
    assert error.value.code == "document_incomplete"
    with pytest.raises(dataclasses.FrozenInstanceError):
        REGISTRY.document_schema("nursing.note", 1).fields[0].required = False


# ---- 権限・監査・表 ----

@pytest.mark.parametrize("op", ["apply", "stop", "rollback"])
def test_only_an_administrator_signed_in_to_the_resident_board_changes_a_rule(desk, op):
    made = desk.rule()
    body = {"id": made["rule_id"], "expected_version": 1, "reason": "合成の理由"}
    before = desk.rows()
    for refused, code in (({"actor": desk.nurse}, "admin_required"), ({"resident": False}, "resident_required"),
                          ({"allowed": {1}}, "project_not_allowed"), ({"reason": " "}, "reason_required"),
                          ({"reason": "あ" * 201}, "invalid_fields")):
        with pytest.raises(ValueError, match=code):
            desk.write(f"document-adaptation.{op}", **{**body, **refused})
    assert desk.rows() == before


def test_the_routes_apply_stop_and_restore_with_an_audit(desk):
    reason = {"reason": " 合成の理由 "}
    made = desk.write("document-adaptation.apply", id=desk.approved(2, key=COUNT), expected_version=0, **reason)["record"]
    assert made == {"rule_id": 1, "rule_version": 1, "applied": True}
    desk.write("document-adaptation.stop", id=1, expected_version=1, **reason)
    back = desk.write("document-adaptation.rollback", id=2, expected_version=2, **reason)["record"]
    assert back == {"rule_id": 3, "rule_version": 3, "applied": True}
    page = desk.page()
    assert page["applying"] is True and [(rule["state"], rule["value_label"]) for rule in page["rules"]] == [("applied", "2")]
    events = [(row["kind"], json.loads(row["after_json"])) for row in desk.db.execute(
        "SELECT kind,after_json FROM audit_events WHERE kind LIKE 'document_adaptation.%' ORDER BY event_id")]
    assert [(kind.split(".")[1], after["value"], after["rule_version"], after["reason"]) for kind, after in events] == [
        ("apply", 2, 1, "合成の理由"), ("stop", None, 2, "合成の理由"), ("rollback", 2, 3, "合成の理由")]
    assert all(homecare_history.kind_label(kind) != "その他の操作" for kind, _after in events)


def test_a_failed_audit_takes_the_rule_back(desk):
    desk.db.execute("CREATE TEMP TRIGGER refuse BEFORE INSERT ON audit_events WHEN NEW.kind LIKE 'document_adaptation.%' "
                    "BEGIN SELECT RAISE(ABORT, 'synthetic'); END")
    with pytest.raises(sqlite3.Error, match="synthetic"):
        desk.rule()
    assert desk.rows() == []


@pytest.mark.parametrize("sql", ["UPDATE document_adaptation_rules SET value_json='\"plain\"'",
                                 "DELETE FROM document_adaptation_rules"])
def test_a_rule_is_never_rewritten(desk, sql):
    desk.rule()
    with pytest.raises(sqlite3.IntegrityError, match="append_only"):
        desk.db.execute(sql)
    assert contract.lint_tables(desk.db, REGISTRY.modules) == []
