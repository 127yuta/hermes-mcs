"""文書の確定版の出力と提供の記録（documents B04, #1106）。合成の職種の作り手と一時台帳だけを使う。"""
import contextlib
import json
import sqlite3
from types import SimpleNamespace

import pytest

import backup_evidence
import homecare_document_delivery as delivery
import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_document_review as review
import homecare_precheck as precheck
import homecare_documents as documents
import homecare_links as links
import homecare_organizations as organizations
import homecare_output_chain as output_chain
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_document_context import CORE_VISIT, ContextError, ContextRequest, Recipient
from homecare_document_contract import ContractError, Field, Schema
from homecare_modules import Module, Registry
from homecare_store import Conflict

NOW = 1_780_000_000.0
NOTE = Schema("nursing.note", 1, "manual", (Field("visit_day", "date", generation="rule"), Field("memo", "multiline")),
              subjects=("patient", "encounter"))
LETTER = Schema("nursing.letter", 1, "manual",
                (Field("memo", "multiline"), Field("assessment", "multiline", required=False)),
                audiences={"caremanager": ("memo",)})


def collect(db, reading):
    reading.pin(CORE_VISIT, reading.visit_id, items=("visit_day",))
    return "2026-06-10"


DRAFTER = pipeline.Drafter(sources=(CORE_VISIT,), collect=collect, compose=lambda day, items: {"visit_day": day})
REGISTRY = Registry([Module(
    "nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職"}, visit_kinds={"nursing.visit": "合成の訪問"},
    documents=(NOTE, LETTER), drafters={"nursing.note": "合成の下書き"},
    api=SimpleNamespace(DRAFTERS={"nursing.note": DRAFTER}))])
DISABLED = Registry([Module("clinic", "合成の別職種")], bundled=REGISTRY.modules[1:])
HANDED = {"method": "fax", "provided_on": "2026-06-12", "note": "合成の備考"}


@pytest.fixture
def world(tmp_path):
    """台帳・職員・訪問の行・確定した訪問の文書・ケアマネジャー宛の確定した文書。患者は部屋11と結んである。"""
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["nursing.nurse"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, pid, 11, actor=actor, reason="合成")
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "nursing.visit",
                                         "visit_date": "2026-06-10", "start_time": "10:00"}, actor=actor)
    note = open_draft(db, actor, pid, visit_id=visit["visit_id"])
    save(db, actor, note, "合成の所見")
    note = confirm(db, actor, pipeline.generate(db, REGISTRY, note["document_id"], actor=actor, now=NOW)["document"])
    org = organizations.create(db, {"name": "合成 居宅", "kind": "medical"}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "relation": "caremanager",
                                   "started_on": "2026-01-01"}, actor=actor)
    letter = open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(org, relation="caremanager"))
    letter = confirm(db, actor, save(db, actor, letter, "合成の連絡"))
    yield db, actor, visit, note, letter
    db.close()


# ---- 土台 ----

def run(db, step, *args, registry=REGISTRY, **kwargs):
    with homecare_store.transaction(db):
        return step(db, registry, *args, **kwargs)


def open_draft(db, actor, pid, *, kind="nursing.note", **values):
    return run(db, documents.open_draft_tx, ContextRequest(pid, kind, 1, **values), actor=actor)


def save(db, actor, document, memo):
    return run(db, documents.save_draft_tx, document["document_id"], {"memo": memo}, actor=actor,
               expected_version=document["version"])


def confirm(db, actor, document):
    return run(db, lifecycle.confirm_tx, document["document_id"], expected_version=document["version"],
               expected_digest=document["digest"], actor=actor)


def confirm_again(db, actor, document, memo):
    """訂正して次の版を確定する。"""
    correcting = run(db, lifecycle.start_correction_tx, document["document_id"], "合成の理由",
                     expected_version=document["version"], actor=actor)
    return confirm(db, actor, save(db, actor, correcting, memo))


def output(db, actor, document, number=1, **kwargs):
    """画面が document を見た職員の出力。"""
    kwargs = {"expected_version": document["version"], "expected_digest": document["digest"]} | kwargs
    return run(db, delivery.output_tx, document["document_id"], number, actor=actor, **kwargs)


def provide(db, actor, document, number=1, *, registry=REGISTRY, version=None, allowed=None, **values):
    return run(db, delivery.provide_tx, document["document_id"], number, HANDED | values, actor=actor, allowed=allowed,
               registry=registry, expected_version=document["version"] if version is None else version)


def reverse(db, actor, provision_id, **kwargs):
    return run(db, delivery.reverse_provision_tx, provision_id, actor=actor, **kwargs)


def ledger(db):
    """出力と提供の操作が書き得る表の全行。"""
    return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
            for table in ("documents", "document_versions", "document_provisions", "audit_events", "output_events",
                          "output_event_chain")}


def refuse(db, fn, error, code):
    """fn が、ちょうどその型と符号で拒み、台帳を変えないこと。"""
    before = ledger(db)
    with pytest.raises(error) as err:
        fn()
    assert type(err.value) is error and getattr(err.value, "code", str(err.value)) == code
    assert ledger(db) == before
    return err.value


# ---- 出力 ----

def test_an_output_is_recorded_without_text_and_returns_the_confirmed_version(world):
    db, actor, visit, note, _letter = world
    result = output(db, actor, note)
    [event] = db.execute("SELECT * FROM output_events").fetchall()
    assert (event["report"], event["format"], event["fieldset"], event["row_count"], event["actor_staff_id"]) == (
        "document", "print", "document", 1, actor)
    assert json.loads(event["scope_json"]) == {
        "document_id": note["document_id"], "confirmed_version": 1, "patient_id": visit["patient_id"],
        "kind": "nursing.note", "digest": note["digest"],
        "check": {"v": 2, "n": {}, "ok": [], "table": 0, "rows": {}}}
    assert result == documents.version(db, REGISTRY, note["document_id"]) | {"output_id": event["output_id"]}
    assert (result["values"], result["header"], result["current"], result["problems"]) == (
        note["values"], note["header"], True, [])
    chain = output_chain.verify(db)
    assert (chain["ok"], chain["records"]) == (True, 1)
    assert documents.get(db, REGISTRY, note["document_id"]) == note  # 文書は変わらない


def test_an_output_alone_marks_nothing_as_provided_or_confirmed(world):
    """#943: 出力は記録だけ。提供済みにも確認済みにもならない。"""
    db, actor, _visit, note, letter = world
    output(db, actor, letter)
    output(db, actor, note)
    assert db.execute("SELECT count(*) FROM document_provisions").fetchone()[0] == 0
    assert delivery.provisions(db, letter["document_id"]) == []
    assert db.execute("SELECT count(*) FROM audit_events WHERE kind='document.provided'").fetchone()[0] == 0


def test_each_output_is_one_record(world):
    db, actor, _visit, note, _letter = world
    assert output(db, actor, note)["output_id"] != output(db, actor, note)["output_id"]
    assert db.execute("SELECT count(*) FROM output_events").fetchone()[0] == 2


def test_only_the_confirmed_version_that_was_shown_is_output(world):
    db, actor, visit, note, _letter = world
    refuse(db, lambda: output(db, actor, note, expected_version=note["version"] - 1), Conflict, "version_conflict")
    refuse(db, lambda: output(db, actor, note, expected_digest="0" * 64), Conflict, "version_conflict")
    for number in (2, 0, None, "1", True):
        refuse(db, lambda: output(db, actor, note, number), ValueError, "not_found")
    draft = open_draft(db, actor, visit["patient_id"])
    refuse(db, lambda: output(db, actor, draft), ValueError, "not_found")


def test_an_earlier_version_is_output_as_not_current(world):
    db, actor, _visit, note, _letter = world
    second = confirm_again(db, actor, note, "合成の追記")
    old = output(db, actor, second, 1, expected_digest=note["digest"])
    assert (old["current"], old["confirmed_version"], old["values"]) == (False, 1, note["values"])
    refuse(db, lambda: output(db, actor, second, 1), Conflict, "version_conflict")  # 2版目の digest
    assert output(db, actor, second, 2)["current"]


def test_evidence_corrected_after_confirmation_requires_current_review(world):
    db, actor, visit, note, _letter = world
    visits.update(db, REGISTRY, visit["visit_id"], {"note": "合成の訂正"}, expected_version=visit["version"], actor=actor)
    refuse(db, lambda: output(db, actor, note), ContractError, "check_required")
    first = review.read(db, REGISTRY, note["document_id"], 1)
    assert [issue["kind"] for issue in first["issues"]] == ["source_changed"]
    checked = {"kinds": ["source_changed"]}
    visits.update(db, REGISTRY, visit["visit_id"], {"note": "合成の再訂正"}, expected_version=visit["version"] + 1, actor=actor)
    refuse(db, lambda: output(db, actor, note, expected_check=first["digest"], checked=checked),
           Conflict, "version_conflict")
    latest = review.read(db, REGISTRY, note["document_id"], 1)
    result = output(db, actor, note, expected_check=latest["digest"], checked=checked)
    assert (result["problems"], result["values"]) == (["visit_changed", "evidence_corrected"], note["values"])


def test_an_item_outside_the_recipients_set_is_not_output(world):
    """確定を通らずに組の外の項目が入った確定版は、digest が合っていても出さない。"""
    db, actor, _visit, _note, letter = world
    row = documents.row(db, letter["document_id"])
    values = {"memo": "合成", "assessment": "SYNTHETICVALUE"}
    digest = documents.content_digest(row, values, letter["header"], None)
    db.execute("DROP TRIGGER document_versions_append_only_update")
    db.execute("UPDATE document_versions SET values_json=?,digest=? WHERE document_id=?",
               (json.dumps(values), digest, letter["document_id"]))
    refused = refuse(db, lambda: output(db, actor, letter, expected_digest=digest), ContractError, "item_not_allowed")
    assert "SYNTHETIC" not in str(refused)


def test_an_output_that_cannot_be_recorded_returns_nothing(world):
    db, actor, _visit, note, _letter = world
    db.execute("CREATE TRIGGER reject_output BEFORE INSERT ON output_events BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    refuse(db, lambda: output(db, actor, note), sqlite3.IntegrityError, "synthetic")


# ---- 提供の記録 ----

def test_a_provision_is_recorded_and_audited_without_its_note(world):
    db, actor, _visit, _note, letter = world
    record = provide(db, actor, letter, note=" SYNTHETICNOTE ")
    assert {key: value for key, value in record.items() if key != "created_at"} == {
        "provision_id": record["provision_id"], "document_id": letter["document_id"], "confirmed_version": 1,
        "method": "fax", "provided_on": "2026-06-12", "note": "SYNTHETICNOTE", "reverses": None, "actor": actor,
        "reversed": False, "superseded": False,
        "recipient": documents.version(db, REGISTRY, letter["document_id"], 1)["header"]["recipient"]}
    assert record["recipient"]["organization"], "the recipient of the version handed over"
    assert delivery.provisions(db, letter["document_id"]) == [record]
    [event] = db.execute("SELECT * FROM audit_events WHERE kind='document.provided'").fetchall()
    assert (event["entity_id"], event["before_json"]) == (letter["document_id"], None)
    assert json.loads(event["after_json"]) == {"provision_id": record["provision_id"], "confirmed_version": 1,
                                               "method": "fax", "on": "2026-06-12", "reverses": None}
    assert documents.get(db, REGISTRY, letter["document_id"]) == letter  # 文書は変わらない


def test_only_a_document_with_a_recipient_is_provided(world):
    db, actor, _visit, note, letter = world
    refuse(db, lambda: provide(db, actor, note), ContextError, "recipient_required")
    refuse(db, lambda: provide(db, actor, letter, 2), ValueError, "not_found")
    refuse(db, lambda: provide(db, actor, letter, version=letter["version"] - 1), Conflict, "version_conflict")


@pytest.mark.parametrize("values,fields", [
    ({"method": "phone"}, ["method"]), ({"method": None}, ["method"]), ({"method": ["fax"]}, ["method"]),
    ({"provided_on": "2999-01-01"}, ["provided_on"]), ({"provided_on": "2026-02-30"}, ["provided_on"]),
    ({"provided_on": None}, ["provided_on"]), ({"note": "あ" * 201}, ["note"]), ({"note": 3}, ["note"]),
    ({"method": "", "provided_on": "", "note": "あ" * 201}, ["method", "note", "provided_on"]),
    ({"unknown": "合成"}, ["values"]),
])
def test_a_provision_with_wrong_values_names_the_fields(world, values, fields):
    db, actor, _visit, _note, letter = world
    refused = refuse(db, lambda: provide(db, actor, letter, **values), records.InvalidFields, "invalid_fields")
    assert refused.fields == fields


def test_provision_values_must_be_a_dict(world):
    db, actor, _visit, _note, letter = world
    refused = refuse(db, lambda: run(db, delivery.provide_tx, letter["document_id"], 1, ["fax"], actor=actor,
                                     expected_version=letter["version"]), records.InvalidFields, "invalid_fields")
    assert refused.fields == ["values"]


def test_a_resent_provision_is_recorded_once(world):
    db, actor, _visit, _note, letter = world
    record = provide(db, actor, letter)
    before = ledger(db)
    assert provide(db, actor, letter) == record
    assert ledger(db) == before
    refuse(db, lambda: provide(db, actor, letter, note="合成の別の備考"), Conflict, "already_provided")
    other = records.create(db, "staff", {"name": "合成 別職員"}, actor=actor, registry=REGISTRY)["staff_id"]
    refuse(db, lambda: provide(db, other, letter), Conflict, "already_provided")
    provide(db, actor, letter, method="mail")
    provide(db, actor, letter, provided_on="2026-06-13")
    assert len(delivery.provisions(db, letter["document_id"])) == 3


def test_a_mistaken_provision_is_reversed_once_and_may_be_recorded_again(world):
    db, actor, _visit, _note, letter = world
    record = provide(db, actor, letter)
    reversal = reverse(db, actor, record["provision_id"])
    assert (reversal["reverses"], reversal["method"], reversal["provided_on"], reversal["note"]) == (
        record["provision_id"], "fax", "2026-06-12", f"記録 {record['provision_id']} の打ち消し")
    assert delivery.provisions(db, letter["document_id"]) == [record | {"reversed": True}, reversal]
    after = [json.loads(row[0])["reverses"] for row in db.execute(
        "SELECT after_json FROM audit_events WHERE kind='document.provided' ORDER BY event_id")]
    assert after == [None, record["provision_id"]]
    refuse(db, lambda: reverse(db, actor, record["provision_id"]), Conflict, "already_reversed")
    refuse(db, lambda: reverse(db, actor, reversal["provision_id"]), Conflict, "not_reversible")
    for missing in (9999, None, "1", True):
        refuse(db, lambda: reverse(db, actor, missing), ValueError, "not_found")
    again = provide(db, actor, letter)
    assert again["provision_id"] not in (record["provision_id"], reversal["provision_id"])
    assert [row["reversed"] for row in delivery.provisions(db, letter["document_id"])] == [True, False, False]


def test_a_provision_of_an_earlier_version_is_shown_as_superseded(world):
    db, actor, _visit, _note, letter = world
    provide(db, actor, letter)
    second = confirm_again(db, actor, letter, "合成の追記")
    assert [row["superseded"] for row in delivery.provisions(db, letter["document_id"])] == [True]
    assert provide(db, actor, second, 1, method="hand")["superseded"]  # 前の版への記録も残せる
    assert not provide(db, actor, second, 2)["superseded"]


def test_each_provision_names_the_recipient_of_the_version_it_handed_over(world):
    db, actor, _visit, _note, letter = world
    provide(db, actor, letter)
    first = documents.version(db, REGISTRY, letter["document_id"], 1)["header"]["recipient"]
    assert first and first["organization"]
    # 事業所の名前を後から直すと、次の確定版の見出しだけが新しい名前になる。前の版への記録は前の名前のまま。
    db.execute("UPDATE organizations SET name=? WHERE organization_id=?",
               ("合成 改名後の居宅", letter["recipient"]["organization_id"]))
    second = confirm_again(db, actor, letter, "合成の追記")
    provide(db, actor, second, 2, method="hand")
    rows = delivery.provisions(db, letter["document_id"])
    assert [row["recipient"]["organization"] for row in rows] == [first["organization"], "合成 改名後の居宅"]
    assert rows[0]["recipient"] == first


def test_unverifiable_recipient_preserves_provisions_and_reversals(world):
    db, actor, _visit, _note, letter = world
    first = provide(db, actor, letter)
    reverse(db, actor, first["provision_id"])
    second = confirm_again(db, actor, letter, "合成の追記")
    current = provide(db, actor, second, 2)
    assert current["recipient"]
    db.execute("DROP TRIGGER document_versions_append_only_update")
    db.execute("UPDATE document_versions SET header_json=json_set(header_json,'$.recipient.organization',?) "
               "WHERE document_id=? AND confirmed_version=1", ("合成 別の宛先", letter["document_id"]))
    rows = delivery.provisions(db, letter["document_id"])
    assert [row["recipient"] for row in rows] == [None, None, current["recipient"]]
    assert rows[0]["reversed"] and rows[1]["reverses"] == first["provision_id"]


def test_a_provision_whose_audit_fails_is_undone(world):
    db, actor, _visit, _note, letter = world
    record = provide(db, actor, letter)
    db.execute("CREATE TRIGGER reject_audit BEFORE INSERT ON audit_events WHEN NEW.kind='document.provided' "
               "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    refuse(db, lambda: provide(db, actor, letter, method="hand"), sqlite3.IntegrityError, "synthetic")
    refuse(db, lambda: reverse(db, actor, record["provision_id"]), sqlite3.IntegrityError, "synthetic")


def test_a_provision_is_append_only(world):
    db, actor, _visit, _note, letter = world
    provide(db, actor, letter)
    for sql in ("UPDATE document_provisions SET note=''", "DELETE FROM document_provisions"):
        refuse(db, lambda: db.execute(sql), sqlite3.IntegrityError, "append_only")


@pytest.mark.parametrize(("table", "lost"), [
    ("document_versions", "document_id=(SELECT document_id FROM documents WHERE kind='nursing.note') AND confirmed_version=1"),
    ("document_provisions", "reverses IS NOT NULL")])
def test_a_backup_that_lost_a_confirmed_version_or_a_reversal_is_refused(world, tmp_path, table, lost):
    """古い確定版や打ち消しの行の欠落は、最新の確定版の読取りでは分からない。件数の照合で見つける。"""
    db, actor, _visit, note, letter = world
    confirm_again(db, actor, note, "合成の追記")
    reverse(db, actor, provide(db, actor, letter)["provision_id"])
    copy = tmp_path / "copy.db"
    with contextlib.closing(sqlite3.connect(copy)) as other:
        db.backup(other)
        other.execute("PRAGMA journal_mode=DELETE")
        inventory = backup_evidence.homecare_inventory_snapshot(copy)
        assert backup_evidence.homecare_inventory_matches(copy, inventory)
        other.execute(f"DROP TRIGGER {table}_append_only_delete")
        assert other.execute(f"DELETE FROM {table} WHERE {lost}").rowcount == 1
        other.commit()
    assert not backup_evidence.homecare_inventory_matches(copy, inventory)


# ---- 共通の確認 ----

def test_every_operation_needs_active_staff_the_scope_and_the_module(world):
    db, actor, _visit, _note, letter = world
    record = provide(db, actor, letter)
    steps = (lambda who, **kwargs: output(db, who, letter, **kwargs),
             lambda who, **kwargs: provide(db, who, letter, method="hand", **kwargs),
             lambda who, **kwargs: reverse(db, who, record["provision_id"], **kwargs))
    for step in steps:
        refuse(db, lambda: step(9999), ValueError, "actor_required")
        refuse(db, lambda: step(actor, allowed={12}), ValueError, "project_not_allowed")
        refuse(db, lambda: step(actor, registry=DISABLED), ValueError, "module_disabled")
    refuse(db, lambda: reverse(db, 9999, 9999), ValueError, "actor_required")
    refuse(db, lambda: delivery.provisions(db, letter["document_id"], allowed={12}), ValueError, "project_not_allowed")
    refuse(db, lambda: delivery.provisions(db, 9999), ValueError, "not_found")
    for step in steps:
        step(actor, allowed={11})


def test_the_operations_need_a_transaction(world):
    db, actor, _visit, _note, letter = world
    record = provide(db, actor, letter)
    document_id, seen = letter["document_id"], {"expected_version": letter["version"], "actor": actor}
    for step in (lambda: delivery.output_tx(db, REGISTRY, document_id, 1, expected_digest=letter["digest"], **seen),
                 lambda: delivery.provide_tx(db, REGISTRY, document_id, 1, HANDED, **seen),
                 lambda: delivery.reverse_provision_tx(db, REGISTRY, record["provision_id"], actor=actor)):
        refuse(db, step, RuntimeError, "document write outside transaction")


def test_review_requires_current_kinds_and_rows_even_after_a_finding_disappears():
    kinds = ["party", "date", "drug", "amount", "source_changed"]
    issues = [{"kind": kind} for kind in kinds]
    issues.append({"kind": "required", "row": "K2", "choices": [["meeting", "合成の選択"]]})
    shown = {"digest": "a" * 64, "issues": issues, "table": 42}
    answers = {"kinds": kinds, "rows": {"K2": "meeting"}}
    assert review.receipt(shown, shown["digest"], answers)["ok"] == sorted(kinds)
    for missing in kinds:
        with pytest.raises(ContractError, match="check_required"):
            review.receipt(shown, shown["digest"], {**answers, "kinds": [kind for kind in kinds if kind != missing]})
    for mismatch in ({"rows": {}}, {"rows": {"K2": "meeting", "M1": "meeting"}},
                     {"kinds": [*kinds, "required"]}, {"kinds": [*kinds, "date"]}):
        with pytest.raises(ContractError, match="check_required"):
            review.receipt(shown, shown["digest"], {**answers, **mismatch})
    cleared = {**shown, "issues": [], "digest": "b" * 64}
    with pytest.raises(Conflict, match="version_conflict"):
        review.receipt(cleared, shown["digest"], None)
    assert review.receipt(cleared, cleared["digest"], None)["n"] == {}


def test_module_review_requires_the_exact_answers_and_records_only_codes(world, monkeypatch):
    db, actor, _, note, _letter = world

    def provider(db, registry, document, *, allowed):
        assert allowed == {11}
        return review.Inputs(
            (precheck.Text("memo", "所見", document["values"]["memo"], ("party",)),),
            precheck.Material(other_patients=("合成の所見",)),
            (precheck.Issue("required", "", 0, 0, "合成の事項", "合成の根拠", "K2", (("meeting", "合成の選択"),)),),
            table=42, checklist_rows=(("K2", 1),))

    monkeypatch.setitem(REGISTRY.document_reviews, "nursing.note", provider)
    shown = review.read(db, REGISTRY, note["document_id"], 1, allowed={11})
    assert [issue["kind"] for issue in shown["issues"]] == ["party", "required"]

    def submit(checked):
        return output(db, actor, note, allowed={11}, expected_check=shown["digest"], checked=checked)

    for answer in ({}, {"kinds": ["party"]}, {"rows": {"K2": "meeting"}},
                   {"kinds": ["party"], "rows": {"K2": "合成の自由記述"}}):
        refuse(db, lambda: submit(answer), ContractError, "check_required")
    submit({"kinds": ["party"], "rows": {"K2": "meeting"}})
    scope, = db.execute("SELECT scope_json FROM output_events").fetchone()
    assert len(scope) <= 1000 and "合成" not in scope
    assert json.loads(scope)["check"] == {"v": 2, "table": 42, "n": {"party": 1, "required": 1},
                                          "ok": ["party"], "rows": {"K2": "meeting"},
                                          "checklist_rows": [["K2", 1]]}


@pytest.mark.parametrize("read", [documents.get, documents.version])
def test_review_observes_each_bound_row_once(world, read, monkeypatch):
    db, actor, visit, note, _letter = world
    visits.update(db, REGISTRY, visit["visit_id"], {"note": "合成の訂正"}, expected_version=visit["version"], actor=actor)
    source = type(CORE_VISIT)
    observe = source.observe
    calls = []

    def counted(self, db, row_id, *, allowed=None):
        calls.append((self.code, row_id))
        return observe(self, db, row_id, allowed=allowed)

    monkeypatch.setattr(source, "observe", counted)
    observations = []
    record = read(db, REGISTRY, note["document_id"], observations=observations)
    assert calls == [(CORE_VISIT.code, visit["visit_id"])]
    assert record["changed"] == [[CORE_VISIT.code, visit["visit_id"]]]
    assert record["problems"] == ["visit_changed", "evidence_corrected"]
    assert observations[-1][:2] == calls[0]
    assert record["digest"] == note["digest"]


def test_recipient_changes_invalidate_confirmation_even_without_generated_evidence(world):
    db, actor, _, _, letter = world
    document_id = letter["document_id"]
    before = review.read(db, REGISTRY, document_id, 1)
    assert not before["issues"]
    db.execute("UPDATE patient_organizations SET version=version+1")
    refuse(db, lambda: output(db, actor, letter, expected_check=before["digest"]), Conflict, "version_conflict")
    db.execute("UPDATE organizations SET name='合成 変更後',version=version+1")
    shown = review.read(db, REGISTRY, document_id, 1)
    assert [(item["item"], item["kind"]) for item in shown["issues"]] == [("header.recipient.organization", "party")]
    refuse(db, lambda: output(db, actor, letter), ContractError, "check_required")
    db.execute("UPDATE patient_organizations SET ended_on='2026-02-02'")
    refuse(db, lambda: output(db, actor, letter, expected_check=shown["digest"], checked={"kinds": ["party"]},
                              today="2026-02-03"), ContextError, "unlinked_recipient")
    assert provide(db, actor, letter)["confirmed_version"] == 1


def test_cross_patient_evidence_cannot_be_accepted_as_a_text_difference(world):
    db, _, _, note, _ = world
    with pytest.raises(ContextError) as error:
        review.inspect(db, REGISTRY, {**note, "problems": ["evidence_other_patient"]}, allowed=None)
    assert error.value.code == "evidence_other_patient"


def test_bundle_cannot_print_a_previous_or_correcting_version(world):
    db, actor, _, note, _ = world
    key = note["document_id"]

    def bundle(current):
        return run(db, delivery.output_bundle_tx, [{"id": key, "confirmed_version": 1,
                    "expected_digest": note["digest"], "expected_version": current["version"]}], actor=actor)

    draft = run(db, lifecycle.start_correction_tx, key, "合成の訂正", expected_version=note["version"], actor=actor)
    refuse(db, lambda: bundle(draft), Conflict, "version_conflict")
    second = confirm(db, actor, save(db, actor, draft, "合成の追記"))
    refuse(db, lambda: bundle(second), Conflict, "version_conflict")
    assert not output(db, actor, second, 1, expected_digest=note["digest"])["current"]
