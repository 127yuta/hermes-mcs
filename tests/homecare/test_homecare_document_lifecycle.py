"""文書の確定・訂正・取り下げ（documents B04, #1106）。合成の職種の作り手と一時台帳だけを使う。"""
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_auth
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links as links
import homecare_organizations as organizations
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_document_context import CORE_VISIT, ContextError, ContextRequest, Recipient
from homecare_document_contract import Confirmation, ContractError, Field, Schema
from homecare_modules import Module, Registry, Role
from homecare_store import Conflict

NOW = 1_780_000_000.0
TODAY = "2026-06-15"
NOTE = Schema("nursing.note", 1, "manual",
              (Field("visit_day", "date", generation="rule"),
               Field("tasks", "lines", required=False, generation="rule"),
               Field("memo", "multiline"), Field("count", "integer", required=False)),
              subjects=("patient", "encounter"))
LETTER = Schema("nursing.letter", 1, "manual",
                (Field("visit_day", "date", generation="rule"), Field("memo", "multiline"),
                 Field("assessment", "multiline", required=False)),
                audiences={"caremanager": ("memo",)})
PLAN = Schema("nursing.plan", 1, "manual", (Field("memo", "multiline"),),
              confirmation=Confirmation(qualification="nursing.nurse", role="nursing.lead"))


def collect(db, reading):
    """訪問の日付を読み、根拠として固定する。訪問の無い文書では何も読まない。"""
    if reading.visit_id is None:
        return {"day": "2026-06-10"}
    reading.pin(CORE_VISIT, reading.visit_id, items=("visit_day",))
    found = db.execute("SELECT visit_date FROM visits WHERE visit_id=?", (reading.visit_id,)).fetchone()
    return {"day": found["visit_date"]}


def compose(materials, items):
    return {"visit_day": materials["day"]} if "visit_day" in items else {}


DRAFTER = pipeline.Drafter(sources=(CORE_VISIT,), collect=collect, compose=compose)
DRAFTED = ("nursing.note", "nursing.letter")
REGISTRY = Registry([Module(
    "nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職"},
    roles={"nursing.lead": Role("合成リーダー", ("nursing.nurse",))}, visit_kinds={"nursing.visit": "合成の訪問"},
    documents=(NOTE, LETTER, PLAN), drafters={kind: "合成の下書き" for kind in DRAFTED},
    api=SimpleNamespace(DRAFTERS={kind: DRAFTER for kind in DRAFTED}))])
NO_OFFICE = {"name": "", "address": "", "phone": "", "fax": ""}
# 見出しの患者。性別が未登録なら「未登録」と出す。
PATIENT = {"name": "合成 花子", "birth_date": "", "sex": "未登録", "postal_code": "", "address": "", "phone": "0"}
DISABLED = Registry([Module("clinic", "合成の別職種")], bundled=REGISTRY.modules[1:])


@pytest.fixture
def world(tmp_path):
    """台帳・職員・訪問の行・その訪問の文書（空の下書き）。"""
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["nursing.nurse"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "nursing.visit",
                                         "visit_date": "2026-06-10", "start_time": "10:00"}, actor=actor)
    yield db, actor, visit, open_draft(db, actor, pid, visit_id=visit["visit_id"])["document_id"]
    db.close()


# ---- 土台 ----

def run(db, step, *args, registry=REGISTRY, **kwargs):
    with homecare_store.transaction(db):
        return step(db, registry, *args, **kwargs)


def get(db, document_id, **kwargs):
    return documents.get(db, REGISTRY, document_id, **kwargs)


def open_draft(db, actor, pid, *, kind="nursing.note", **values):
    return run(db, documents.open_draft_tx, ContextRequest(pid, kind, 1, **values), actor=actor, today=TODAY)


def save(db, actor, document_id, values):
    return run(db, documents.save_draft_tx, document_id, values, actor=actor,
               expected_version=documents.row(db, document_id)["version"])


def generate(db, actor, document_id, **kwargs):
    return pipeline.generate(db, REGISTRY, document_id, actor=actor, now=NOW, **kwargs)["document"]


def ready(db, actor, document_id, memo="合成の所見"):
    """必須が埋まり、確定できる下書き。"""
    save(db, actor, document_id, {"memo": memo})
    return generate(db, actor, document_id)


def confirm(db, actor, document, **kwargs):
    """画面が document を見た職員の確定。"""
    kwargs = {"expected_version": document["version"], "expected_digest": document["digest"]} | kwargs
    return run(db, lifecycle.confirm_tx, document["document_id"], actor=actor, **kwargs)


def start(db, actor, document, reason="合成の理由", **kwargs):
    return run(db, lifecycle.start_correction_tx, document["document_id"], reason, actor=actor,
               **{"expected_version": document["version"]} | kwargs)


def cancel(db, actor, document, **kwargs):
    return run(db, lifecycle.cancel_correction_tx, document["document_id"], actor=actor,
               **{"expected_version": document["version"]} | kwargs)


def discard(db, actor, document, **kwargs):
    return run(db, lifecycle.discard_tx, document["document_id"], actor=actor,
               **{"expected_version": document["version"]} | kwargs)


def correct_visit(db, actor, visit):
    return visits.update(db, REGISTRY, visit["visit_id"], {"note": "合成の訂正"}, expected_version=visit["version"],
                         actor=actor)


def new_staff(db, actor, *codes):
    return records.create(db, "staff", {"name": "合成 別職員", "qualifications": list(codes)}, actor=actor,
                          registry=REGISTRY)["staff_id"]


def lead(db, actor, pid, staff):
    db.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by) VALUES(?,?,'nursing.lead',0,?)",
               (pid, staff, actor))


def manager_letter(db, actor, pid, *, contact=False):
    """ケアマネジャー宛の文書。持てる項目は memo だけ。"""
    org = organizations.create(db, {"name": "合成 居宅", "kind": "medical"}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "relation": "caremanager",
                                   "started_on": "2026-01-01"}, actor=actor)
        person = organizations.add_contact_tx(db, {"organization_id": org, "name": "合成 担当", "role": "合成の役割"},
                                              actor=actor)["contact_id"] if contact else None
    return open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(org, person, "caremanager"))


def ledger(db):
    """文書の操作が書き得る表の全行。"""
    return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
            for table in ("documents", "document_versions", "audit_events")}


def refuse(db, fn, error, code):
    """fn が、ちょうどその型と符号で拒み、台帳を変えないこと。"""
    before = ledger(db)
    with pytest.raises(error) as err:
        fn()
    assert type(err.value) is error and getattr(err.value, "code", str(err.value)) == code
    assert ledger(db) == before
    return err.value


def set_draft(db, document_id, values):
    """契約を通らない下書きを台帳に直接作り、それを見た画面の文書を返す。"""
    db.execute("UPDATE documents SET draft_json=? WHERE document_id=?", (json.dumps(values), document_id))
    return get(db, document_id)


def reject_audit(db):
    db.execute("CREATE TRIGGER reject_audit BEFORE INSERT ON audit_events WHEN NEW.kind LIKE 'document.%' "
               "BEGIN SELECT RAISE(ABORT,'synthetic'); END")


# ---- 確定 ----

def test_confirming_fixes_the_values_the_header_the_schema_and_the_binding(world):
    db, actor, visit, document_id = world
    draft = ready(db, actor, document_id)
    held = documents.row(db, document_id)
    assert (draft["confirmed"], draft["correction_reason"]) == (None, "")
    assert draft["header"] == {"patient": PATIENT, "office": NO_OFFICE, "recipient": None}
    document = confirm(db, actor, draft)
    [stored] = db.execute("SELECT * FROM document_versions").fetchall()
    assert json.loads(stored["values_json"]) == {"visit_day": "2026-06-10", "memo": "合成の所見"} == draft["values"]
    assert json.loads(stored["header_json"]) == draft["header"]
    assert (stored["confirmed_version"], stored["schema_version"], stored["draft_version"]) == (1, 1, draft["version"])
    assert (stored["binding_json"], stored["digest"]) == (held["binding_json"], draft["digest"])
    assert (stored["reason"], stored["confirmed_by"]) == ("", actor)
    row = documents.row(db, document_id)
    assert (row["status"], row["draft_json"], row["binding_json"], row["confirmed_version"]) == ("confirmed", None, None, 1)
    assert row["version"] == draft["version"] + 1
    assert document == get(db, document_id)
    [listed] = documents.of_patient(db, visit["patient_id"])
    # 一覧だけが訪問日と訪問の作成時刻を持つ。ほかの項目は1件の読取りと同じ。
    assert listed.pop("visit_date") == visit["visit_date"]
    assert listed.pop("visit_created_at") == visit["created_at"]
    assert document["generated"] and listed == {key: document[key] for key in listed}  # 束縛は確定版が持つ
    assert (document["values"], document["header"], document["digest"], document["evidence"]) == (
        draft["values"], draft["header"], draft["digest"], {"visit_day": [["core.visit", visit["visit_id"]]]})
    assert (document["missing"], document["problems"]) == ([], [])
    assert document["confirmed"] == {"confirmed_version": 1, "digest": draft["digest"], "confirmed_by": actor,
                                     "confirmed_at": stored["confirmed_at"], "reason": ""}


def test_the_audit_of_each_operation_has_no_text(world):
    db, actor, _visit, document_id = world
    document = confirm(db, actor, ready(db, actor, document_id, "SYNTHETICMEMO"))
    document = cancel(db, actor, start(db, actor, document, "SYNTHETICREASON"))
    other = open_draft(db, actor, document["patient_id"])
    discard(db, actor, other)
    events = {row["kind"]: (row["entity_id"], json.loads(row["before_json"]), json.loads(row["after_json"]))
              for row in db.execute("SELECT * FROM audit_events WHERE kind IN ('document.confirm','document.correct',"
                                    "'document.correct_cancel','document.withdraw')")}
    assert events == {
        "document.confirm": (document_id, {"status": "draft", "confirmed_version": 0},
                             {"status": "confirmed", "confirmed_version": 1, "version": 4, "digest": document["digest"]}),
        "document.correct": (document_id, {"status": "confirmed"}, {"status": "correcting", "version": 5}),
        "document.correct_cancel": (document_id, {"status": "correcting"}, {"status": "confirmed", "version": 6}),
        "document.withdraw": (other["document_id"], {"status": "draft"}, {"status": "discarded", "version": 2})}
    text = "".join(str(tuple(row)) for row in db.execute("SELECT * FROM audit_events WHERE kind GLOB 'document.*'"))
    assert "SYNTHETIC" not in text and "花子" not in text


def test_the_header_names_the_recipient_and_its_contact(world):
    db, actor, visit, _document_id = world
    letter = manager_letter(db, actor, visit["patient_id"], contact=True)
    letter = save(db, actor, letter["document_id"], {"memo": "合成の所見"})
    header = {"patient": PATIENT, "office": NO_OFFICE,
              "recipient": {"organization": "合成 居宅", "contact": "合成 担当", "contact_role": "合成の役割"}}
    assert letter["header"] == header
    confirm(db, actor, letter)
    db.execute("UPDATE organizations SET name='合成 改称'")
    db.execute("UPDATE organization_contacts SET name='合成 後任'")
    assert get(db, letter["document_id"])["header"] == header  # 確定版は、確定のときの表示名のまま


def test_a_stale_version_or_digest_is_not_confirmed(world):
    db, actor, visit, document_id = world
    draft = ready(db, actor, document_id)
    for wrong in ({"expected_version": draft["version"] - 1}, {"expected_version": str(draft["version"])},
                  {"expected_version": None}, {"expected_digest": "0" * 64}, {"expected_digest": None}):
        refuse(db, lambda: confirm(db, actor, draft, **wrong), Conflict, "version_conflict")
    patient = records.get(db, "patient", visit["patient_id"])
    records.update(db, "patient", patient["patient_id"], {"name": "合成 改名"}, expected_version=patient["version"],
                   actor=actor, registry=REGISTRY)
    refuse(db, lambda: confirm(db, actor, draft), Conflict, "version_conflict")  # 見た氏名と違う
    assert confirm(db, actor, get(db, document_id))["header"]["patient"] == {**PATIENT, "name": "合成 改名"}


def test_only_an_open_draft_is_confirmed(world):
    db, actor, visit, document_id = world
    document = confirm(db, actor, ready(db, actor, document_id))
    refuse(db, lambda: confirm(db, actor, document), Conflict, "document_not_editable")
    discarded = discard(db, actor, open_draft(db, actor, visit["patient_id"]))
    refuse(db, lambda: confirm(db, actor, discarded), Conflict, "document_not_editable")


def test_unfilled_required_items_are_named_in_the_schemas_order(world):
    db, actor, _visit, document_id = world
    refused = refuse(db, lambda: confirm(db, actor, get(db, document_id)), ContractError, "document_incomplete")
    assert str(refused) == "document_incomplete: visit_day、memo"
    draft = generate(db, actor, document_id)
    refused = refuse(db, lambda: confirm(db, actor, draft), ContractError, "document_incomplete")
    assert str(refused) == "document_incomplete: memo"


def test_a_required_item_outside_the_recipients_set_is_not_asked_for(world):
    db, actor, visit, _document_id = world
    letter = manager_letter(db, actor, visit["patient_id"])
    refused = refuse(db, lambda: confirm(db, actor, letter), ContractError, "document_incomplete")
    assert str(refused) == "document_incomplete: memo"  # 必須の visit_day は、この相手の組に無い
    letter = save(db, actor, letter["document_id"], {"memo": "合成の所見"})
    assert confirm(db, actor, letter)["values"] == {"memo": "合成の所見"}


def test_evidence_corrected_after_the_generation_must_be_generated_again(world):
    db, actor, visit, document_id = world
    draft = ready(db, actor, document_id)
    correct_visit(db, actor, visit)
    refuse(db, lambda: confirm(db, actor, draft), ContextError, "visit_changed")
    assert confirm(db, actor, generate(db, actor, document_id))["status"] == "confirmed"


def test_an_unlinked_recipient_is_refused_even_without_a_generation(world):
    db, actor, visit, _document_id = world
    letter = manager_letter(db, actor, visit["patient_id"])
    letter = save(db, actor, letter["document_id"], {"memo": "合成の所見"})
    assert not letter["generated"]
    link = db.execute("SELECT link_id,version FROM patient_organizations").fetchone()
    with homecare_store.transaction(db):
        organizations.end_link_tx(db, link["link_id"], "2026-06-20", expected_version=link["version"], actor=actor)
    refuse(db, lambda: confirm(db, actor, letter, today="2026-06-21"), ContextError, "unlinked_recipient")
    confirmed = confirm(db, actor, letter, today="2026-06-20")
    assert (confirmed["status"], confirmed["generated"]) == ("confirmed", False)


def test_a_rule_value_must_be_the_output_of_the_binding(world):
    db, actor, _visit, document_id = world
    values = {"visit_day": "2026-06-10", "memo": "合成の所見"}
    unbound = set_draft(db, document_id, values)
    refuse(db, lambda: confirm(db, actor, unbound), ContextError, "invalid_binding")
    generate(db, actor, document_id)
    for changed in (values | {"visit_day": "2026-06-11"}, values | {"tasks": ["合成"]}, {"memo": "合成の所見"}):
        document = set_draft(db, document_id, changed)
        refuse(db, lambda: confirm(db, actor, document), ContextError, "invalid_binding")
    assert confirm(db, actor, set_draft(db, document_id, values))["values"] == values


def test_a_draft_outside_the_contract_is_not_confirmed(world):
    """下書きの保存を通らずに入った、組にない項目・知らない項目・型の違う値・空の値。"""
    db, actor, visit, _document_id = world
    letter = manager_letter(db, actor, visit["patient_id"])["document_id"]
    for values, code in (({"memo": "合成", "assessment": "SYNTHETICVALUE"}, "item_not_allowed"),
                         ({"memo": "合成", "SYNTHETICNAME": 1}, "item_not_allowed"),
                         ({"memo": 3}, "invalid_instance"), ({"memo": " "}, "invalid_instance")):
        document = set_draft(db, letter, values)
        refused = refuse(db, lambda: confirm(db, actor, document), ContractError, code)
        assert "SYNTHETIC" not in str(refused)


# ---- 確定する人 ----

def test_a_declared_qualification_and_role_are_both_required(world):
    db, actor, visit, _document_id = world
    pid = visit["patient_id"]
    plan = open_draft(db, actor, pid, kind="nursing.plan")
    plan = save(db, actor, plan["document_id"], {"memo": "合成の計画"})
    refuse(db, lambda: confirm(db, actor, plan), ValueError, "not_qualified")  # 資格はあるが役割が無い
    unqualified = new_staff(db, actor)
    lead(db, actor, pid, unqualified)
    refuse(db, lambda: confirm(db, unqualified, plan), ValueError, "not_qualified")
    lead(db, actor, pid, actor)
    db.execute("UPDATE care_team SET ended_at=1,ended_by=? WHERE staff_id=?", (actor, actor))
    refuse(db, lambda: confirm(db, actor, plan), ValueError, "not_qualified")  # 役割が終わっている
    other = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor, registry=REGISTRY)
    lead(db, actor, other["patient_id"], actor)
    refuse(db, lambda: confirm(db, actor, plan), ValueError, "not_qualified")  # 別の患者の役割
    lead(db, actor, pid, actor)
    assert confirm(db, actor, plan)["confirmed"]["confirmed_by"] == actor


def test_a_write_without_a_session_confirms_only_a_kind_that_declares_nothing(world):
    db, actor, visit, document_id = world
    pid = visit["patient_id"]
    plan = open_draft(db, actor, pid, kind="nursing.plan")
    plan = save(db, actor, plan["document_id"], {"memo": "合成の計画"})
    lead(db, actor, pid, actor)
    note, other = ready(db, actor, document_id), new_staff(db, actor)
    with homecare_auth.bounded("clinical_draft"):
        refuse(db, lambda: confirm(db, actor, plan), ValueError, "auth_required")
        assert confirm(db, other, note)["status"] == "confirmed"
    assert confirm(db, actor, plan)["status"] == "confirmed"


def test_every_operation_needs_active_staff_the_scope_and_the_module(world):
    db, actor, visit, document_id = world
    links.link(db, visit["patient_id"], 11, actor=actor, reason="合成")
    draft = ready(db, actor, document_id)
    confirmed = confirm(db, actor, ready(db, actor, open_draft(db, actor, visit["patient_id"])["document_id"]))
    correcting = start(db, actor, confirmed)
    for step, document in ((confirm, draft), (discard, draft), (start, correcting), (cancel, correcting)):
        refuse(db, lambda: step(db, 9999, document), ValueError, "actor_required")
        refuse(db, lambda: step(db, actor, document, allowed={12}), ValueError, "project_not_allowed")
        refuse(db, lambda: step(db, actor, document, registry=DISABLED), ValueError, "module_disabled")
        refuse(db, lambda: step(db, actor, document | {"document_id": 9999}), ValueError, "not_found")
    assert documents.get(db, DISABLED, document_id)["values"] == draft["values"]
    assert confirm(db, actor, draft, allowed={11})["status"] == "confirmed"
    read = documents.get(db, DISABLED, document_id)
    assert (read["values"], read["problems"]) == (draft["values"], ["drafter_unavailable"])
    assert documents.version(db, DISABLED, document_id)["values"] == draft["values"]
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    refuse(db, lambda: cancel(db, actor, correcting), ValueError, "actor_required")


def test_the_operations_need_a_transaction(world):
    db, actor, _visit, document_id = world
    draft = ready(db, actor, document_id)
    seen = {"expected_version": draft["version"], "actor": actor}
    for step in (lambda: lifecycle.confirm_tx(db, REGISTRY, document_id, expected_digest=draft["digest"], **seen),
                 lambda: lifecycle.start_correction_tx(db, REGISTRY, document_id, "合成", **seen),
                 lambda: lifecycle.cancel_correction_tx(db, REGISTRY, document_id, **seen),
                 lambda: lifecycle.discard_tx(db, REGISTRY, document_id, **seen)):
        refuse(db, step, RuntimeError, "document write outside transaction")


# ---- 再送・並行・監査の失敗・改ざん ----

def test_a_resent_confirmation_returns_the_same_answer_and_writes_nothing(world):
    db, actor, _visit, document_id = world
    draft = ready(db, actor, document_id)
    document = confirm(db, actor, draft)
    before = ledger(db)
    assert confirm(db, actor, draft) == document
    assert ledger(db) == before
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='document.confirm'").fetchone()[0] == 1
    other = new_staff(db, actor)
    refuse(db, lambda: confirm(db, other, draft), Conflict, "version_conflict")
    start(db, actor, document)
    before = ledger(db)
    late = confirm(db, actor, draft)  # 訂正が始まった後に届いた再送
    assert (late["status"], late["confirmed"]["confirmed_version"]) == ("correcting", 1)
    assert ledger(db) == before


def test_two_staff_members_confirming_one_draft_make_one_version(world):
    db, actor, _visit, document_id = world
    second = new_staff(db, actor)
    ready(db, actor, document_id)
    other = homecare_store.connect(db.execute("PRAGMA database_list").fetchone()["file"], REGISTRY.modules)
    try:
        seen, seen_too = get(db, document_id), get(other, document_id)
        confirm(db, actor, seen)
        refuse(other, lambda: confirm(other, second, seen_too), Conflict, "version_conflict")
        assert [row["confirmed_by"] for row in other.execute("SELECT confirmed_by FROM document_versions")] == [actor]
    finally:
        other.close()


def test_an_operation_whose_audit_fails_is_undone(world):
    db, actor, visit, document_id = world
    draft = ready(db, actor, document_id)
    confirmed = confirm(db, actor, ready(db, actor, open_draft(db, actor, visit["patient_id"])["document_id"]))
    reject_audit(db)
    for step, document in ((confirm, draft), (discard, draft), (start, confirmed)):
        refuse(db, lambda: step(db, actor, document), sqlite3.IntegrityError, "synthetic")
    assert (get(db, document_id), get(db, confirmed["document_id"])) == (draft, confirmed)


def test_a_cancelled_correction_whose_audit_fails_is_undone(world):
    db, actor, _visit, document_id = world
    correcting = start(db, actor, confirm(db, actor, ready(db, actor, document_id)))
    reject_audit(db)
    refuse(db, lambda: cancel(db, actor, correcting), sqlite3.IntegrityError, "synthetic")


def test_a_confirmed_version_is_append_only(world):
    db, actor, _visit, document_id = world
    confirm(db, actor, ready(db, actor, document_id))
    for sql in ("UPDATE document_versions SET values_json='{}'", "DELETE FROM document_versions"):
        refuse(db, lambda: db.execute(sql), sqlite3.IntegrityError, "append_only")


@pytest.mark.parametrize("change", [
    "values_json='{}'", "values_json='{'", "header_json='{\"patient\":{\"name\":\"合成 別人\"},\"recipient\":null}'",
    "binding_json=NULL", "schema_version=2", f"digest='{'0' * 64}'",
])
def test_an_altered_version_is_not_read(world, change):
    db, actor, _visit, document_id = world
    document = confirm(db, actor, ready(db, actor, document_id))
    db.execute("DROP TRIGGER document_versions_append_only_update")
    db.execute(f"UPDATE document_versions SET {change}")
    for read in (lambda: get(db, document_id), lambda: documents.version(db, REGISTRY, document_id),
                 lambda: documents.version(db, REGISTRY, document_id, 1), lambda: documents.versions(db, document_id),
                 lambda: start(db, actor, document)):
        refuse(db, read, ContextError, "version_altered")


def test_a_missing_latest_version_is_not_read_as_unconfirmed(world):
    db, actor, _visit, document_id = world
    confirm(db, actor, ready(db, actor, document_id))
    db.execute("DROP TRIGGER document_versions_append_only_delete")
    db.execute("DELETE FROM document_versions")
    refuse(db, lambda: get(db, document_id), ContextError, "version_altered")


# ---- 訂正 ----

def test_a_correction_is_confirmed_as_the_next_version_with_its_reason(world):
    db, actor, visit, document_id = world
    first = confirm(db, actor, ready(db, actor, document_id))
    kept = documents.version(db, REGISTRY, document_id)
    correcting = start(db, actor, first, "  合成の理由 ")
    assert (correcting["status"], correcting["correction_reason"]) == ("correcting", "合成の理由")
    assert (correcting["values"], correcting["evidence"], correcting["confirmed"]) == (
        first["values"], first["evidence"], first["confirmed"])
    assert documents.version(db, REGISTRY, document_id)["values"] == first["values"]  # 訂正中も確定版は読める
    save(db, actor, document_id, {"memo": "合成の追記"})
    second = confirm(db, actor, generate(db, actor, document_id))
    assert (second["status"], second["confirmed_version"], second["correction_reason"]) == ("confirmed", 2, "")
    assert second["values"] == {"visit_day": "2026-06-10", "memo": "合成の追記"}
    assert second["confirmed"]["reason"] == "合成の理由"
    assert [(row["confirmed_version"], row["reason"], row["current"]) for row in documents.versions(db, document_id)] == [
        (2, "合成の理由", True), (1, "", False)]
    assert set(documents.versions(db, document_id)[0]) == {
        "confirmed_version", "digest", "reason", "confirmed_by", "confirmed_at", "current"}
    old = documents.version(db, REGISTRY, document_id, 1)
    assert kept["current"] and not old["current"]
    for key in ("confirmed_version", "values", "header", "digest", "reason", "confirmed_by", "confirmed_at", "evidence",
                "problems", "items", "generated"):
        assert old[key] == kept[key]
    assert (old["evidence"], old["problems"]) == ({"visit_day": [["core.visit", visit["visit_id"]]]}, [])
    assert documents.version(db, REGISTRY, document_id)["confirmed_version"] == 2


def test_a_version_that_does_not_exist_is_not_found(world):
    db, actor, _visit, document_id = world
    draft = ready(db, actor, document_id)
    refuse(db, lambda: documents.version(db, REGISTRY, document_id), ValueError, "not_found")
    assert documents.versions(db, document_id) == []
    confirm(db, actor, draft)
    for number in (0, 2, "1", True):
        refuse(db, lambda: documents.version(db, REGISTRY, document_id, number), ValueError, "not_found")


def test_versions_are_read_only_inside_the_launch_scope(world):
    db, actor, visit, document_id = world
    links.link(db, visit["patient_id"], 11, actor=actor, reason="合成")
    confirm(db, actor, ready(db, actor, document_id))
    assert documents.version(db, REGISTRY, document_id, allowed={11})["problems"] == []
    for read in (lambda: documents.version(db, REGISTRY, document_id, allowed={12}),
                 lambda: documents.versions(db, document_id, allowed={12})):
        refuse(db, read, ValueError, "project_not_allowed")


@pytest.mark.parametrize("reason", ["", " \n", None, 3, "あ" * 201])
def test_a_correction_needs_a_reason(world, reason):
    db, actor, _visit, document_id = world
    document = confirm(db, actor, ready(db, actor, document_id))
    refused = refuse(db, lambda: start(db, actor, document, reason), records.InvalidFields, "invalid_fields")
    assert refused.fields == ["reason"]
    assert start(db, actor, document, " " + "あ" * 200)["correction_reason"] == "あ" * 200


def test_only_a_confirmed_document_is_corrected_and_only_a_correction_is_cancelled(world):
    db, actor, visit, document_id = world
    draft = ready(db, actor, document_id)
    refuse(db, lambda: start(db, actor, draft), Conflict, "not_confirmed")
    refuse(db, lambda: cancel(db, actor, draft), Conflict, "not_correcting")
    discarded = discard(db, actor, open_draft(db, actor, visit["patient_id"]))
    refuse(db, lambda: start(db, actor, discarded), Conflict, "not_confirmed")
    document = confirm(db, actor, draft)
    refuse(db, lambda: cancel(db, actor, document), Conflict, "not_correcting")
    refuse(db, lambda: start(db, actor, draft), Conflict, "version_conflict")
    correcting = start(db, actor, document)
    refuse(db, lambda: start(db, actor, document), Conflict, "version_conflict")  # 再送
    refuse(db, lambda: cancel(db, actor, document), Conflict, "version_conflict")
    cancel(db, actor, correcting)
    refuse(db, lambda: cancel(db, actor, correcting), Conflict, "version_conflict")


def test_cancelling_a_correction_returns_to_the_confirmed_version(world):
    db, actor, _visit, document_id = world
    first = confirm(db, actor, ready(db, actor, document_id))
    start(db, actor, first)
    edited = save(db, actor, document_id, {"memo": "捨てる追記"})
    back = cancel(db, actor, edited)
    assert back["version"] == edited["version"] + 1
    assert back == first | {"version": back["version"], "updated_at": back["updated_at"]}
    assert len(documents.versions(db, document_id)) == 1


def test_evidence_corrected_after_the_confirmation_shows_without_changing_the_version(world):
    db, actor, visit, document_id = world
    first = confirm(db, actor, ready(db, actor, document_id))
    correct_visit(db, actor, visit)
    read = get(db, document_id)
    assert read == first | {"problems": ["visit_changed", "evidence_corrected"],
                            "changed": [["core.visit", visit["visit_id"]]]}
    assert documents.version(db, REGISTRY, document_id)["problems"] == ["visit_changed", "evidence_corrected"]
    correcting = start(db, actor, read)
    assert correcting["problems"] == ["visit_changed", "evidence_corrected"]
    refuse(db, lambda: confirm(db, actor, correcting), ContextError, "visit_changed")
    second = confirm(db, actor, generate(db, actor, document_id))
    assert (second["confirmed_version"], second["problems"]) == (2, [])


def test_a_correction_leaves_room_for_a_new_draft_of_the_same_purpose(world):
    """訪問も期間もない文書。訂正中の文書があっても、別の下書きを開ける。"""
    db, actor, visit, _document_id = world
    first = open_draft(db, actor, visit["patient_id"])
    correcting = start(db, actor, confirm(db, actor, ready(db, actor, first["document_id"])))
    second = open_draft(db, actor, visit["patient_id"])
    assert (second["status"], second["document_id"] != first["document_id"]) == ("draft", True)
    assert confirm(db, actor, correcting)["confirmed_version"] == 2


# ---- 取り下げ ----

def test_a_discarded_draft_is_still_read_and_makes_room(world):
    db, actor, visit, document_id = world
    draft = ready(db, actor, document_id)
    refuse(db, lambda: discard(db, actor, draft, expected_version=1), Conflict, "version_conflict")
    discarded = discard(db, actor, draft)
    assert (discarded["status"], discarded["digest"], discarded["confirmed"]) == ("discarded", None, None)
    assert (discarded["values"], discarded["evidence"]) == (draft["values"], draft["evidence"])
    refuse(db, lambda: discard(db, actor, draft), Conflict, "version_conflict")  # 再送
    refuse(db, lambda: discard(db, actor, discarded), Conflict, "document_not_editable")
    again = open_draft(db, actor, visit["patient_id"], visit_id=visit["visit_id"])
    assert again["document_id"] != document_id and again["values"] == {}


def test_a_document_once_confirmed_is_not_discarded(world):
    db, actor, _visit, document_id = world
    document = confirm(db, actor, ready(db, actor, document_id))
    refuse(db, lambda: discard(db, actor, document), Conflict, "already_confirmed")
    correcting = start(db, actor, document)
    refuse(db, lambda: discard(db, actor, correcting), Conflict, "already_confirmed")


# ---- 見出し ----

def put_setting(db, key, value):
    """設定の行を直接置く。見出しが読むのは保存した値だけ。"""
    db.execute("INSERT INTO homecare_settings(key,module,value_json,updated_at,created_at) VALUES(?,?,?,0,0) "
               "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,version=version+1",
               (key, "core", json.dumps(value, ensure_ascii=False)))


def test_the_header_holds_the_patients_details_and_the_office_until_confirmed(world):
    db, actor, visit, document_id = world
    office = {"name": "合成 薬局", "address": "合成市1-1", "phone": "000-0000-0000", "fax": "000-0000-0001"}
    for part, value in office.items():
        put_setting(db, f"core.office.{part}", value)
    patient = records.get(db, "patient", visit["patient_id"])
    details = {"birth_date": "1940-01-02", "sex": "female", "postal_code": "000-0000", "address": "合成市3-3",
               "phone": "000-0000-0002"}
    records.update(db, "patient", patient["patient_id"], details,
                   expected_version=patient["version"], actor=actor, registry=REGISTRY)
    draft = ready(db, actor, document_id)
    assert draft["header"] == {"patient": {**PATIENT, **details, "sex": "女性"}, "office": office, "recipient": None}
    put_setting(db, "core.office.fax", "000-0000-0009")
    refuse(db, lambda: confirm(db, actor, draft), Conflict, "version_conflict")  # 見た FAX 番号と違う
    patient = records.get(db, "patient", visit["patient_id"])
    records.update(db, "patient", patient["patient_id"], {"birth_date": "1940-01-03"},
                   expected_version=patient["version"], actor=actor, registry=REGISTRY)
    seen = get(db, document_id)
    put_setting(db, "core.office.fax", "000-0000-0001")
    refuse(db, lambda: confirm(db, actor, seen), Conflict, "version_conflict")
    document = confirm(db, actor, get(db, document_id))
    frozen = document["header"]
    assert (frozen["patient"]["birth_date"], frozen["office"]) == ("1940-01-03", office)
    put_setting(db, "core.office.address", "合成市2-2")
    assert get(db, document_id)["header"] == frozen  # 確定版は、確定のときの見出しのまま


def test_a_drafters_own_header_is_added_and_frozen_and_absent_without_the_drafter(world, monkeypatch):
    db, actor, visit, document_id = world

    def own(db, request):
        found = db.execute("SELECT kana FROM patients WHERE patient_id=?", (request.patient_id,)).fetchone()
        return {"kana": found["kana"], "visit_id": request.visit_id}

    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note", pipeline.Drafter(
        sources=DRAFTER.sources, collect=DRAFTER.collect, compose=DRAFTER.compose, header=own))
    draft = ready(db, actor, document_id)
    assert draft["header"]["drafter"] == {"kana": "", "visit_id": visit["visit_id"]}
    assert documents.get(db, DISABLED, document_id)["header"].keys() == {"patient", "office", "recipient"}
    db.execute("UPDATE patients SET kana='ゴウセイ' WHERE patient_id=?", (visit["patient_id"],))
    refuse(db, lambda: confirm(db, actor, draft), Conflict, "version_conflict")
    document = confirm(db, actor, get(db, document_id))
    assert document["header"]["drafter"] == {"kana": "ゴウセイ", "visit_id": visit["visit_id"]}
    db.execute("UPDATE patients SET kana='ゴウセイ ベツ' WHERE patient_id=?", (visit["patient_id"],))
    assert get(db, document_id)["header"] == document["header"]


# ---- 変わった根拠の行 ----

def test_changed_names_only_the_evidence_rows_that_moved(world, monkeypatch):
    db, actor, visit, document_id = world
    other = visits.create(db, REGISTRY, {"patient_id": visit["patient_id"], "staff_id": actor, "kind": "nursing.visit",
                                         "visit_date": "2026-06-01", "start_time": "10:00"}, actor=actor)

    def both(db, reading):
        reading.pin(CORE_VISIT, other["visit_id"])
        return collect(db, reading)

    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note", pipeline.Drafter(
        sources=DRAFTER.sources, collect=both, compose=DRAFTER.compose))
    assert get(db, document_id)["changed"] == []  # 生成していない文書
    draft = ready(db, actor, document_id)
    assert draft["changed"] == []
    correct_visit(db, actor, other)
    assert get(db, document_id)["changed"] == [["core.visit", other["visit_id"]]]
    document = confirm(db, actor, ready(db, actor, document_id))
    assert document["changed"] == []
    correct_visit(db, actor, visits.visit(db, visit["visit_id"]))
    assert get(db, document_id)["changed"] == [["core.visit", visit["visit_id"]]]
    assert documents.version(db, REGISTRY, document_id)["changed"] == [["core.visit", visit["visit_id"]]]


def test_changed_is_unknown_without_the_drafter_or_a_usable_binding(world):
    db, actor, _visit, document_id = world
    ready(db, actor, document_id)
    shown = documents.get(db, DISABLED, document_id)
    assert (shown["changed"], shown["problems"]) == (None, ["drafter_unavailable"])
    db.execute("UPDATE documents SET binding_json='{}' WHERE document_id=?", (document_id,))
    shown = get(db, document_id)
    assert (shown["changed"], shown["problems"]) == (None, ["invalid_binding"])


# ---- 作り手が読んだ人の選択 ----

def chooser(monkeypatch):
    """memo（人が書く項目）の値を読み、tasks（規則の項目）に写す作り手。"""
    def collect_choice(db, reading):
        return {**collect(db, reading), "memo": reading.choice("memo")}

    def compose_choice(materials, items):
        return {**compose(materials, items), "tasks": [materials["memo"] or "未選択"]}

    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note", pipeline.Drafter(
        sources=DRAFTER.sources, collect=collect_choice, compose=compose_choice))


def test_a_selection_changed_after_generation_stops_the_confirmation_until_regenerated(world, monkeypatch):
    db, actor, _visit, document_id = world
    chooser(monkeypatch)
    draft = ready(db, actor, document_id, "合成の選択A")
    assert (draft["values"]["tasks"], draft["problems"]) == (["合成の選択A"], [])
    assert "合成の選択A" not in documents.row(db, document_id)["binding_json"]  # 束縛は人の文面を持たない
    draft = save(db, actor, document_id, {"memo": "合成の選択B"})
    assert draft["problems"] == ["selection_changed"]
    refuse(db, lambda: confirm(db, actor, draft), ContextError, "selection_changed")
    draft = generate(db, actor, document_id)
    assert (draft["values"]["tasks"], draft["problems"]) == (["合成の選択B"], [])
    document = confirm(db, actor, draft)
    assert document["problems"] == []  # 確定版の値と、読んだ選択は同じ
    assert documents.version(db, REGISTRY, document_id)["problems"] == []
    assert start(db, actor, document)["problems"] == []


@pytest.mark.parametrize("value", [None, "", "  ", [], False])
def test_a_default_value_is_the_same_selection_as_no_selection(value):
    assert documents.chosen_value(value) is None


@pytest.mark.parametrize("value", [True, 0, "合成", ["1"]])
def test_a_chosen_value_is_kept_as_it_is(value):
    assert documents.chosen_value(value) == value


def test_a_selection_saved_while_generating_is_not_taken_as_read(world, monkeypatch):
    db, actor, _visit, document_id = world
    chooser(monkeypatch)
    save(db, actor, document_id, {"memo": "合成の選択A"})
    job = pipeline.begin(db, REGISTRY, document_id, actor=actor, now=NOW)
    save(db, actor, document_id, {"memo": "合成の選択B"})
    drafter = REGISTRY.document_drafters["nursing.note"]
    done = pipeline.finish(db, REGISTRY, job.session_id, drafter.compose(job.materials, job.items), actor=actor,
                           now=NOW)["document"]
    assert (done["values"]["tasks"], done["problems"]) == (["合成の選択A"], ["selection_changed"])


def test_only_an_item_the_document_holds_is_read_as_a_selection(world, monkeypatch):
    db, actor, visit, _document_id = world

    def outside(db, reading):
        reading.choice("assessment")

    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.letter", pipeline.Drafter(
        sources=DRAFTER.sources, collect=outside, compose=DRAFTER.compose))
    letter = manager_letter(db, actor, visit["patient_id"])
    with pytest.raises(ContextError) as err:
        generate(db, actor, letter["document_id"])
    assert err.value.code == "item_not_allowed"


def test_the_digest_binds_the_confirmed_version_and_correction_reason(world):
    db, actor, _visit, document_id = world
    draft = ready(db, actor, document_id)
    first = confirm(db, actor, draft)
    assert first["digest"] == draft["digest"]
    correcting = start(db, actor, first, "合成の理由1")
    assert correcting["digest"] != first["digest"]  # 同じ値でも確定版番号と訂正理由が変わる
    db.execute("UPDATE documents SET correction_reason='合成の改変理由' WHERE document_id=?", (document_id,))
    refuse(db, lambda: confirm(db, actor, correcting), Conflict, "version_conflict")
    correcting = get(db, document_id)
    second = confirm(db, actor, correcting)
    assert (second["confirmed_version"], second["digest"]) == (2, correcting["digest"])
    # 訂正2回目（3版目）も確定の前後で digest が一致し、全版を読める
    second_correction = start(db, actor, second, "合成の理由2")
    save(db, actor, document_id, {"memo": "合成の訂正2"})
    ready3 = generate(db, actor, document_id)
    third = confirm(db, actor, ready3)
    assert (third["confirmed_version"], third["digest"], third["confirmed"]["reason"]) == (3, ready3["digest"], "合成の理由2")
    assert [row["confirmed_version"] for row in documents.versions(db, document_id)] == [3, 2, 1]
    assert [documents.version(db, REGISTRY, document_id, n)["confirmed_version"] for n in (1, 2, 3)] == [1, 2, 3]
    assert second_correction["digest"] != third["digest"]
    # 確定版の訂正理由・版番号の改変は version_altered で拒む
    db.execute("DROP TRIGGER document_versions_append_only_update")
    db.execute("UPDATE document_versions SET reason='合成の書き換え' WHERE document_id=? AND confirmed_version=2",
               (document_id,))
    for read in (lambda: documents.version(db, REGISTRY, document_id, 2), lambda: documents.versions(db, document_id)):
        refuse(db, read, ContextError, "version_altered")
    db.execute("UPDATE document_versions SET reason='合成の改変理由' WHERE document_id=? AND confirmed_version=2",
               (document_id,))
    db.execute("UPDATE document_versions SET confirmed_version=4 WHERE document_id=? AND confirmed_version=3",
               (document_id,))
    db.execute("UPDATE documents SET confirmed_version=4 WHERE document_id=?", (document_id,))
    for read in (lambda: get(db, document_id), lambda: documents.version(db, REGISTRY, document_id, 4),
                 lambda: documents.versions(db, document_id), lambda: start(db, actor, third)):
        refuse(db, read, ContextError, "version_altered")


def test_retarget_draft_updates_contact_clears_binding_and_retires_running_generation(world):
    db, actor, visit, document_id = world
    pid = visit["patient_id"]
    org = organizations.create(db, {"name": "合成 居宅", "kind": "medical"}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        c1 = organizations.add_contact_tx(db, {"organization_id": org, "name": "合成 前任", "role": "ケアマネ"},
                                          actor=actor)["contact_id"]
        c2 = organizations.add_contact_tx(db, {"organization_id": org, "name": "合成 後任", "role": "ケアマネ"},
                                          actor=actor)["contact_id"]
        link = organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "contact_id": c1,
                                          "relation": "caremanager", "started_on": "2026-01-01"}, actor=actor)
    letter = open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(org, c1, "caremanager"))
    letter = save(db, actor, letter["document_id"], {"memo": "合成の連絡"})
    letter = generate(db, actor, letter["document_id"], today=TODAY)
    assert letter["generated"]
    running = pipeline.begin(db, REGISTRY, letter["document_id"], actor=actor, now=NOW + 60, today=TODAY)
    db.execute("UPDATE patient_organizations SET contact_id=? WHERE link_id=?", (c2, link["link_id"]))
    retargeted = run(db, lifecycle.retarget_draft_tx, letter["document_id"], c2,
                     expected_version=letter["version"], actor=actor, today=TODAY)
    assert retargeted["recipient"] == {"organization_id": org, "contact_id": c2, "relation": "caremanager"}
    assert retargeted["values"] == {"memo": "合成の連絡"} and not retargeted["generated"]
    assert documents.row(db, letter["document_id"])["binding_json"] is None
    assert db.execute("SELECT state FROM document_sessions WHERE session_id=?", (running.session_id,)).fetchone()[0] == "stale"
    event = db.execute("SELECT before_json,after_json FROM audit_events WHERE kind='document.retarget'").fetchone()
    assert json.loads(event["before_json"]) == {"contact_id": c1}
    assert json.loads(event["after_json"]) == {"contact_id": c2, "version": retargeted["version"]}
    assert "前任" not in str(tuple(event)) and "後任" not in str(tuple(event))
    # 拒否系: 版不一致・旧担当者・不明担当者・提供先なし・確定済み/訂正中/取り下げ済み
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, letter["document_id"], c2,
                           expected_version=letter["version"], actor=actor, today=TODAY), Conflict, "version_conflict")
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, letter["document_id"], c1,
                           expected_version=retargeted["version"], actor=actor, today=TODAY), ContextError, "unlinked_recipient")
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, letter["document_id"], 9999,
                           expected_version=retargeted["version"], actor=actor, today=TODAY), ContextError, "unknown_recipient")
    note = get(db, document_id)
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, document_id, c2,
                           expected_version=note["version"], actor=actor, today=TODAY), ContextError, "invalid_context")
    confirmed = confirm(db, actor, retargeted, today=TODAY)
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, letter["document_id"], c2,
                           expected_version=confirmed["version"], actor=actor, today=TODAY), Conflict, "document_not_editable")
    correcting = start(db, actor, confirmed, today=TODAY)
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, letter["document_id"], c2,
                           expected_version=correcting["version"], actor=actor, today=TODAY), Conflict, "document_not_editable")
    discarded = discard(db, actor, open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(org, c2, "caremanager")))
    refuse(db, lambda: run(db, lifecycle.retarget_draft_tx, discarded["document_id"], c2,
                           expected_version=discarded["version"], actor=actor, today=TODAY), Conflict, "document_not_editable")


def test_changed_evidence_lists_a_row_moved_to_another_patient(world):
    db, actor, visit, document_id = world
    ready(db, actor, document_id)
    other = records.create(db, "patient", {"name": "合成 次郎", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    db.execute("UPDATE visits SET patient_id=? WHERE visit_id=?", (other, visit["visit_id"]))
    shown = get(db, document_id)
    assert "evidence_other_patient" in shown["problems"]
    assert shown["changed"] == [["core.visit", visit["visit_id"]]]
    assert documents.changed_evidence(db, REGISTRY, documents.row(db, document_id)) == [["core.visit", visit["visit_id"]]]
