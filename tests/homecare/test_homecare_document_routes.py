"""文書の経路（api/hc/document…、#1098）。合成の職種の作り手と一時台帳だけを使う。規則の細部は各関数のテストが持つ。

範囲外の文書と存在しない文書の応答がそろうことは test_scope_guard_remaining.py、段階の一覧は test_write_levels.py が持つ。
"""
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_inference_runs as runs
import homecare_links as links
import homecare_organizations as organizations
import homecare_records as records
import homecare_settings
import homecare_store
import homecare_visits as visits
from homecare_document_context import CORE_VISIT, ContextError, ContextRequest, Recipient
from homecare_document_contract import ContractError, Field, Schema
from homecare_modules import Module, Registry
from homecare_store import Conflict

NORMAL = {"staff_id": None, "resident": False, "auth_method": "none"}
HANDED = {"method": "fax", "provided_on": "2026-06-12", "note": "合成の備考"}
NOTE = Schema("nursing.note", 1, "manual", (Field("visit_day", "date", generation="rule"), Field("memo", "multiline",
                generation="llm_candidate", checks=("core.excerpt",))),
              subjects=("patient", "encounter"))
LETTER = Schema("nursing.letter", 1, "manual",
                (Field("visit_day", "date", generation="rule"), Field("memo", "multiline")),
                audiences={"caremanager": ("visit_day", "memo")})
PLAN = Schema("nursing.plan", 1, "manual", (Field("memo", "multiline"),))


def collect(db, reading):
    """訪問の文書では訪問の行を根拠に固定する。訪問の無い文書では何も読まない。"""
    if reading.visit_id is not None:
        reading.pin(CORE_VISIT, reading.visit_id, items=("visit_day", "memo"), text="合成の候補")
    return "2026-06-10"


DRAFTER = pipeline.Drafter(sources=(CORE_VISIT,), collect=collect, compose=lambda day, items: {"visit_day": day},
                           candidates=lambda day, items: {"memo": "合成の候補", "visit_day": day})
DRAFTED = ("nursing.note", "nursing.letter")
REGISTRY = Registry([Module(
    "nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職"}, visit_kinds={"nursing.visit": "合成の訪問"},
    documents=(NOTE, LETTER, PLAN), drafters={kind: "合成の下書き" for kind in DRAFTED},
    api=SimpleNamespace(DRAFTERS={kind: DRAFTER for kind in DRAFTED}))])


@pytest.fixture
def world(tmp_path):
    """台帳・職員・患者。患者は部屋11と結んである。"""
    db = homecare_store.connect(homecare_store.default_path(tmp_path), REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["nursing.nurse"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]
    links.link(db, pid, 11, actor=actor, reason="合成")
    yield db, actor, pid
    db.close()


# ---- 土台 ----

def write(db, actor, op, *, allowed=None, context=None, **body):
    return homecare_api.write(db, op, {"actor": actor, **body}, registry=REGISTRY, allowed=allowed,
                              actor_context=context)


def read(db, route, *, allowed=None, **params):
    """問合せの値は文字列で届く。"""
    return homecare_api.read(db, route, {key: str(value) for key, value in params.items()}, registry=REGISTRY,
                             allowed=allowed)


def open_draft(db, actor, pid, kind, **values):
    """職種の経路の代わりに、文書を直接開く。"""
    with homecare_store.transaction(db):
        return documents.open_draft_tx(db, REGISTRY, ContextRequest(pid, kind, 1, **values), actor=actor)


def open_letter(db, actor, pid):
    org = organizations.create(db, {"name": "合成 居宅", "kind": "medical"}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "relation": "caremanager",
                                   "started_on": "2026-01-01"}, actor=actor)
    return open_draft(db, actor, pid, "nursing.letter", recipient=Recipient(org, relation="caremanager"))


def open_note(db, actor, pid):
    visit = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "nursing.visit",
                                         "visit_date": "2026-06-10", "start_time": "10:00"}, actor=actor)
    return open_draft(db, actor, pid, "nursing.note", visit_id=visit["visit_id"])


def seen(document, *, digest=False):
    """画面が見た文書を指す引数。"""
    shown = {"id": document["document_id"], "expected_version": document["version"]}
    return {**shown, "expected_digest": document["digest"]} if digest else shown


def confirmed_plan(db, actor, pid, memo="合成の計画"):
    plan = open_draft(db, actor, pid, "nursing.plan")
    plan = write(db, actor, "document.save", **seen(plan), values={"memo": memo})["record"]
    return write(db, actor, "document.confirm", **seen(plan, digest=True))["record"]


def refused(error, call):
    """call がちょうどその型で拒んだときの、画面へ返る応答。"""
    with pytest.raises(error) as raised:
        call()
    assert type(raised.value) is error
    return homecare_api.error_body(raised.value)


# ---- 一巡 ----

@pytest.mark.parametrize("allowed", [None, {11}])
def test_a_document_goes_through_every_route_from_the_draft_to_a_reversed_provision(world, allowed):
    db, actor, pid = world
    letter = open_letter(db, actor, pid)
    document_id = letter["document_id"]

    def post(op, **body):
        return write(db, actor, op, allowed=allowed, **body)

    def show(route, **params):
        return read(db, route, allowed=allowed, **params)

    saved = post("document.save", **seen(letter), values={"memo": "合成の連絡"})["record"]
    made = post("document.generate", id=document_id)
    draft = made.pop("document")
    assert made == {"candidates": {}, "held": {}, "dropped": {}, "candidate_state": "none"}
    assert draft["version"] == saved["version"] + 1
    assert draft["values"] == {"visit_day": "2026-06-10", "memo": "合成の連絡"}  # 候補は保存しない
    assert show("document-review", id=document_id)["issues"] == []
    assert show("document-review", id=document_id, expected_version=draft["version"])["issues"] == []
    with pytest.raises(Conflict, match="version_conflict"):
        show("document-review", id=document_id, expected_version=saved["version"])
    confirmed = post("document.confirm", **seen(draft, digest=True))["record"]
    assert show("document-review", id=document_id, confirmed_version=1)["issues"] == []
    assert confirmed["status"] == "confirmed"
    printed = post("document.output", **seen(confirmed, digest=True), confirmed_version=1)["record"]
    assert printed.pop("output_id") and printed["values"] == draft["values"]
    handed = post("document.provided", **seen(confirmed), confirmed_version=1, values=HANDED)["record"]
    undone = post("document.provision-reverse", id=handed["provision_id"])["record"]
    assert undone["reverses"] == handed["provision_id"]

    assert show("document", id=document_id) == {"record": confirmed}
    assert show("document-version", id=document_id) == {"record": printed}
    assert show("document-version", id=document_id, confirmed_version=1) == {"record": printed}
    assert show("document-versions", id=document_id) == {"versions": [{**confirmed["confirmed"], "current": True}]}
    assert show("document-provisions", id=document_id)["provisions"] == [{**handed, "reversed": True}, undone]
    [listed] = show("documents", patient_id=pid)["documents"]
    assert listed.pop("visit_date") is None
    assert listed.pop("visit_created_at") is None
    assert listed == {key: confirmed[key] for key in listed}


def test_a_correction_is_cancelled_or_confirmed_as_the_next_version(world):
    db, actor, pid = world
    first = confirmed_plan(db, actor, pid)
    assert refused(records.InvalidFields, lambda: write(db, actor, "document.correct", **seen(first), reason=" ")) == {
        "error": "invalid_fields", "fields": ["reason"]}
    correcting = write(db, actor, "document.correct", **seen(first), reason="合成の理由")["record"]
    assert (correcting["status"], correcting["correction_reason"]) == ("correcting", "合成の理由")
    back = write(db, actor, "document.correct-cancel", **seen(correcting))["record"]
    assert (back["status"], back["confirmed_version"]) == ("confirmed", 1)
    correcting = write(db, actor, "document.correct", **seen(back), reason="合成の理由")["record"]
    correcting = write(db, actor, "document.save", **seen(correcting), values={"memo": "合成の追記"})["record"]
    second = write(db, actor, "document.confirm", **seen(correcting, digest=True))["record"]
    assert (second["confirmed_version"], second["confirmed"]["reason"]) == (2, "合成の理由")
    old = read(db, "document-version", id=first["document_id"], confirmed_version=1)["record"]
    assert (old["current"], old["values"]) == (False, {"memo": "合成の計画"})


def test_a_draft_is_discarded(world):
    db, actor, pid = world
    plan = open_draft(db, actor, pid, "nursing.plan")
    assert write(db, actor, "document.discard", **seen(plan))["record"]["status"] == "discarded"


# ---- 一括の出力 ----

def bundled(document, number=None):
    """一括の出力で画面が送る1件。"""
    return {"id": document["document_id"], "confirmed_version": number or document["confirmed_version"],
            "expected_version": document["version"], "expected_digest": document["digest"]}


def outputs(db):
    return db.execute("SELECT count(*) FROM output_events").fetchone()[0]


def test_a_bundle_outputs_every_confirmed_version_in_one_transaction(world):
    db, actor, pid = world
    plans = [confirmed_plan(db, actor, pid, memo=f"合成の計画{n}") for n in range(3)]
    made = write(db, actor, "document.output-bundle", documents=[bundled(plan) for plan in plans])["records"]
    assert [record["document_id"] for record in made] == [plan["document_id"] for plan in plans]
    assert len({record.pop("output_id") for record in made}) == 3 == outputs(db)
    assert made == [read(db, "document-version", id=plan["document_id"])["record"] for plan in plans]


def test_bundle_limits_and_last_row_conflict_do_not_leave_output_events(world):
    db, actor, pid = world
    entries = [bundled(confirmed_plan(db, actor, pid, memo=f"合成の計画{n}")) for n in range(31)]

    def submit(rows):
        return write(db, actor, "document.output-bundle", documents=rows)["records"]

    for invalid in ([], entries, [entries[0], {**entries[0], "confirmed_version": 2}]):
        assert refused(ValueError, lambda: submit(invalid)) == {"error": "bad_request"}
    stale = {**entries[29], "expected_version": entries[29]["expected_version"] - 1}
    assert refused(Conflict, lambda: submit([*entries[:29], stale])) == {"error": "version_conflict", "batch_index": 30}
    assert outputs(db) == 0
    assert len(submit(entries[:30])) == outputs(db) == 30
    assert len(submit(entries[30:])) == 1 and outputs(db) == 31


def test_a_bundle_binds_each_review_and_never_accepts_answers(world):
    db, actor, pid = world
    entries = []
    for n in range(2):
        plan = confirmed_plan(db, actor, pid, memo=f"合成の点検{n}")
        check = read(db, "document-review", id=plan["document_id"], confirmed_version=plan["confirmed_version"])
        entries.append({**bundled(plan), "expected_check": check["digest"]})

    def submit(last):
        return write(db, actor, "document.output-bundle", documents=[entries[0], last])

    assert refused(ValueError, lambda: submit({**entries[1], "checked": {}})) == {"error": "bad_request"}
    assert refused(Conflict, lambda: submit({**entries[1], "expected_check": entries[0]["expected_check"]})) == {
        "error": "version_conflict", "batch_index": 2}
    assert outputs(db) == 0
    assert len(submit(entries[1])["records"]) == outputs(db) == 2


def test_a_bundle_records_nothing_when_one_document_has_changed(world):
    db, actor, pid = world
    first, second = confirmed_plan(db, actor, pid), confirmed_plan(db, actor, pid)
    stale = {**bundled(second), "expected_digest": "0" * 64}
    assert refused(Conflict, lambda: write(db, actor, "document.output-bundle",
                                           documents=[bundled(first), stale])) == {"error": "version_conflict", "batch_index": 2}
    draft = open_draft(db, actor, pid, "nursing.plan")
    assert refused(ValueError, lambda: write(db, actor, "document.output-bundle", documents=[
        bundled(first), {**bundled(draft, 1), "expected_digest": draft["digest"]}])) == {"error": "not_found", "batch_index": 2}
    assert outputs(db) == 0


@pytest.mark.parametrize("op", ["document.output", "document.output-bundle"])
def test_a_previewed_version_is_not_output_once_the_launch_or_the_person_may_not(world, op):
    db, admin, pid = world
    printer = records.create(db, "staff", {"name": "合成 印刷"}, actor=admin, registry=REGISTRY)
    plan = confirmed_plan(db, admin, pid)
    check = read(db, "document-review", id=plan["document_id"], confirmed_version=1)["digest"]
    entry = {**bundled(plan), "expected_check": check}
    body = {"documents": [entry]} if op == "document.output-bundle" else entry

    def refused_unchanged(allowed):
        before = list(db.iterdump())
        answer = refused(ValueError, lambda: write(db, printer["staff_id"], op, allowed=allowed, **body))
        assert list(db.iterdump()) == before
        return answer["error"]

    assert refused_unchanged({12}) == "project_not_allowed"
    write(db, printer["staff_id"], op, allowed={11}, **body)  # 同じ要求は、範囲の中では出力できる
    assert outputs(db) == 1
    records.update(db, "staff", printer["staff_id"], {"active": False}, expected_version=printer["version"],
                   actor=admin, registry=REGISTRY)
    assert refused_unchanged({11}) == "actor_required"


@pytest.mark.parametrize("shape", ["empty", "too_many", "duplicate", "extra_key", "not_a_list"])
def test_a_bundle_of_the_wrong_shape_is_refused(world, shape):
    db, actor, pid = world
    entry = bundled(confirmed_plan(db, actor, pid))
    sent = {"empty": [], "too_many": [entry] * 31, "duplicate": [entry, entry],
            "extra_key": [{**entry, "values": HANDED}], "not_a_list": entry}[shape]
    assert refused(ValueError, lambda: write(db, actor, "document.output-bundle", documents=sent)) == {
        "error": "bad_request"}
    assert outputs(db) == 0


def test_the_provisions_answer_carries_the_method_names_and_the_note_limit(world):
    db, actor, pid = world
    plan = confirmed_plan(db, actor, pid)
    answer = read(db, "document-provisions", id=plan["document_id"])
    assert answer == {"provisions": [], "note_limit": 200, "methods": {
        "hand": "手渡し", "fax": "FAX", "mail": "郵送", "electronic": "電磁的方法", "other": "その他"}}


# ---- 段階 ----

def test_a_launch_without_a_session_drafts_by_the_setting_and_records_but_never_confirms(world):
    db, actor, pid = world
    letter = open_letter(db, actor, pid)
    document_id = letter["document_id"]

    def post(op, **body):
        return write(db, actor, op, context=NORMAL, **body)

    save = {**seen(letter), "values": {"memo": "合成の連絡"}}
    assert refused(ValueError, lambda: post("document.save", **save)) == {"error": "auth_required"}
    with homecare_store.transaction(db):
        homecare_settings.update_tx(db, REGISTRY, actor, [
            {"key": "core.security.normal_mode_write_level", "value": "clinical_draft", "expected_version": 0}],
            reason="合成の理由", admin=True, resident=True)
    post("document.save", **save)
    draft = post("document.generate", id=document_id)["document"]
    # この種別は確定する人の資格も役割も宣言していない。それでも経路はサインインを求める。
    assert refused(ValueError, lambda: post("document.confirm", **seen(draft, digest=True))) == {"error": "auth_required"}
    assert documents.row(db, document_id)["status"] == "draft"
    confirmed = write(db, actor, "document.confirm", **seen(draft, digest=True))["record"]
    post("document.output", **seen(confirmed, digest=True), confirmed_version=1)
    handed = post("document.provided", **seen(confirmed), confirmed_version=1, values=HANDED)["record"]
    post("document.provision-reverse", id=handed["provision_id"])


# ---- 生成 ----

def test_a_generation_that_cannot_start_is_refused_with_its_code(world):
    db, actor, pid = world
    note = open_note(db, actor, pid)
    generate = {"op": "document.generate", "id": note["document_id"]}
    assert refused(ValueError, lambda: write(db, None, **generate)) == {"error": "actor_required"}
    pipeline.begin(db, REGISTRY, note["document_id"], actor=actor)  # 別の要求の生成が動いている
    assert refused(Conflict, lambda: write(db, actor, **generate)) == {"error": "generation_running"}
    plan = open_draft(db, actor, pid, "nursing.plan")
    assert refused(ContextError, lambda: write(db, actor, "document.generate", id=plan["document_id"])) == {
        "error": "drafter_unavailable"}


# ---- 拒否の応答 ----

def test_a_refusal_answers_its_code_without_the_detail(world):
    db, actor, pid = world
    note = open_note(db, actor, pid)

    def save(values):
        return lambda: write(db, actor, "document.save", **seen(note), values=values)

    assert refused(ContractError, save({"visit_day": "2026-06-11"})) == {"error": "locked_item"}
    assert refused(ContractError, save({"memo": 3})) == {"error": "invalid_instance"}
    assert refused(ContractError, save({"SYNTHETICNAME": "合成"})) == {"error": "bad_request"}  # 一覧に無い符号
    assert refused(ContractError, lambda: write(db, actor, "document.confirm", **seen(note, digest=True))) == {
        "error": "document_incomplete"}
    write(db, actor, "document.save", **seen(note), values={"memo": "合成の所見"})
    draft = write(db, actor, "document.generate", id=note["document_id"])["document"]
    links.unlink(db, pid, 11, actor=actor, reason="合成")
    assert refused(ContextError, lambda: write(db, actor, "document.confirm", **seen(draft, digest=True))) == {
        "error": "link_changed"}


def test_an_error_body_never_carries_the_detail_of_a_document_refusal():
    assert homecare_api.error_body(ContractError("document_incomplete", "SYNTHETIC")) == {"error": "document_incomplete"}
    assert homecare_api.error_body(ContextError("unknown_recipient", "SYNTHETIC")) == {"error": "unknown_recipient"}
    assert homecare_api.error_body(ContractError("invalid_schema", "SYNTHETIC")) == {"error": "bad_request"}


def test_a_request_that_names_no_document_or_version_is_refused(world):
    db, actor, pid = world
    plan = confirmed_plan(db, actor, pid)
    for route in ("documents", "document", "document-review", "document-version", "document-versions", "document-provisions"):
        assert refused(ValueError, lambda: read(db, route)) == {"error": "bad_request"}, route
    for op in (op for op in homecare_api.WRITES if op.startswith("document.")):
        assert refused(ValueError, lambda: write(db, actor, op)) == {"error": "bad_request"}, op
    for op in ("document.output", "document.provided"):
        assert refused(ValueError, lambda: write(db, actor, op, **seen(plan, digest=True), values=HANDED)) == {
            "error": "bad_request"}, op
    shown = {"route": "document-version", "id": plan["document_id"]}
    assert refused(ValueError, lambda: read(db, **shown, confirmed_version="")) == {"error": "bad_request"}
    assert refused(ValueError, lambda: read(db, **shown, confirmed_version=2)) == {"error": "not_found"}


@pytest.fixture
def deferred(world, tmp_path, monkeypatch):
    db, actor, pid = world
    note = open_note(db, actor, pid)
    code = "nursing.suggest"
    queue, calls = [], []

    def thread(*, target, args, daemon):
        return SimpleNamespace(start=lambda: queue.append(lambda: target(*args)))

    def candidates(day, items, *, ask):
        return {"memo": ask({"day": day}), "visit_day": day}

    def ask(worker, registry, purpose, data, cfg, **kw):
        calls.append((worker is not db, worker.in_transaction, purpose, data))
        return "done", "合成の候補"

    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note",
                        replace(DRAFTER, candidates=candidates, candidate_purpose=code))
    monkeypatch.setitem(REGISTRY.inferences, code, SimpleNamespace(fields={"day": str}, digest=lambda: "synthetic"))
    monkeypatch.setattr(runs, "threading", SimpleNamespace(Thread=thread, Lock=runs.threading.Lock,
                                                          Timer=runs.threading.Timer))
    monkeypatch.setattr(runs, "load_config_checked", lambda **kw: {})
    monkeypatch.setattr(runs.contract, "readiness", lambda *a, **kw: "ready")
    monkeypatch.setattr(runs.local_llm, "resolve", lambda cfg: ("", "合成"))
    actual_ask = runs.inference.ask
    monkeypatch.setattr(runs.inference, "ask", ask)
    manager = runs.Runs(homecare_store.default_path(tmp_path), REGISTRY, root=tmp_path)
    shared = dict(registry=REGISTRY, inference_runs=manager, allowed={11})

    def start():
        return homecare_api.write(db, "document.suggest", dict(actor=actor, id=note["document_id"]), **shared)

    def poll(token):
        return homecare_api.read(db, "inference-run", dict(actor=str(actor), patient=str(pid), run=token), **shared)

    def state():
        return db.execute("SELECT state FROM document_sessions ORDER BY opened_at DESC").fetchone()[0]

    yield SimpleNamespace(**locals())
    manager.close()


def test_document_suggestion_uses_the_shared_run_and_rechecks_the_draft(deferred):
    w = deferred
    first = w.start()
    token = first["run"]
    assert first["request"] and w.poll(token) == first and first["state"] == w.state() == "running"
    assert not w.calls and not w.db.in_transaction
    with pytest.raises(Conflict, match="generation_running"):
        w.start()
    w.queue.pop()()
    assert w.calls == [(True, False, w.code, {"day": "2026-06-10"})]
    result = w.poll(token)
    assert result["state"] == "done" and w.state() == "closed"
    made = result["value"]
    assert made["candidates"] == {"memo": "合成の候補"} and made["dropped"] == {"visit_day": "not_candidate_item"}
    assert made["document"]["values"] == {"visit_day": "2026-06-10"}
    assert all("合成の候補" not in str(row[0]) for row in w.db.execute("SELECT after_json FROM audit_events"))
    write(w.db, w.actor, "document.save", **seen(made["document"]), values={"memo": "合成の追記"})
    assert w.poll(token)["state"] == "stale" and "value" not in w.poll(token)


@pytest.mark.parametrize("change", ["visit_changed", "version_conflict", "unknown_actor", "cancel"])
def test_change_during_suggestion_prevents_the_result(deferred, change):
    w = deferred
    token = w.start()["run"]
    if change == "visit_changed":
        visits.update(w.db, REGISTRY, w.note["visit_id"], {"note": "合成の訂正"}, expected_version=1, actor=w.actor)
    elif change == "version_conflict":
        write(w.db, w.actor, "document.save", **seen(w.note), values={"memo": "合成の追記"})
    elif change == "unknown_actor":
        w.db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (w.actor,))
    else:
        homecare_api.write(w.db, "inference.cancel", dict(actor=w.actor, patient=w.pid, run=token), **w.shared)
        assert w.state() == "cancelled"
    w.queue.pop()()
    assert "visit_day" not in documents.get(w.db, REGISTRY, w.note["document_id"])["values"]
    if change == "cancel":
        assert w.state() == "cancelled" and w.poll(token) == {"state": "gone"} and not w.calls
    else:
        assert w.state() == "stale"
        if change != "unknown_actor":
            assert w.poll(token)["reason"] == change and "value" not in w.poll(token)


def test_suggestion_failure_and_shared_limits(deferred, monkeypatch):
    w = deferred
    monkeypatch.setattr(runs, "DAILY", 1)

    def broken(*args, **kw):
        raise RuntimeError("合成の例外")

    monkeypatch.setattr(runs.inference, "ask", broken)
    token = w.start()["run"]
    w.queue.pop()()
    assert w.state() == "failed" and w.poll(token)["state"] == "unavailable"
    assert w.start() == {"state": "daily_limit"} and w.state() == "failed"


def test_unavailable_inference_keeps_only_rule_values(deferred, monkeypatch):
    w = deferred
    monkeypatch.setattr(runs.inference, "ask", lambda *a, **kw: ("busy", None))
    token = w.start()["run"]
    w.queue.pop()()
    made = w.poll(token)["value"]
    assert made["candidate_state"] == "unavailable" and made["candidates"] == {}
    assert made["document"]["values"] == {"visit_day": "2026-06-10"}


def test_restart_only_retires_an_orphaned_suggestion(deferred, monkeypatch):
    w = deferred
    w.start()
    runs._recover(w.db)
    assert w.state() == "running"

    def dead(pid, signal):
        raise ProcessLookupError

    monkeypatch.setattr(runs, "os", SimpleNamespace(kill=dead))
    runs._recover(w.db)
    assert w.state() == "failed"


def test_document_purpose_requires_the_document_route_and_its_owner(deferred):
    w = deferred
    body = dict(actor=w.actor, patient=w.pid, id=w.note["document_id"], purpose=w.code)
    assert homecare_api.write(w.db, "inference.start", body, **w.shared) == {"state": "unavailable"}
    with pytest.raises(ValueError, match="actor_required"):
        homecare_api.write(w.db, "document.suggest", body, **w.shared,
                           actor_context={"auth_method": "session", "staff_id": w.actor + 1})
    assert not w.queue and not w.db.execute("SELECT 1 FROM document_sessions").fetchone()


@pytest.mark.parametrize("stage", ["composing", "before_spawn", "busy", "closed", "session_cancelled", "normal"])
def test_document_suggestion_serializes_only_the_launch_with_cancellation(deferred, monkeypatch, stage):
    from contextlib import contextmanager
    import owned_process

    w = deferred
    events = []
    purpose = runs.contract.Purpose(
        "合成", "nursing.suggest.enabled", {"day": str}, lambda db, ids: w.pid,
        lambda db, ids: ({"day": "2026-06-10"}, [1]), "合成", {"type": "object"}, 20, 100, 1,
        lambda data, answer: "合成の候補")
    monkeypatch.setitem(REGISTRY.inferences, w.code, purpose)
    monkeypatch.setattr(runs.inference, "ask", w.actual_ask)

    def cancel():
        homecare_api.write(w.db, "inference.cancel", dict(actor=w.actor, patient=w.pid, run=token), **w.shared)

    def compose(day, items):
        cancel()
        return DRAFTER.compose(day, items)

    if stage == "composing":
        monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note",
                            replace(REGISTRY.document_drafters["nursing.note"], compose=compose))
    token = w.start()["run"]

    @contextmanager
    def fds():
        events.append("prepared")
        if stage == "before_spawn":
            cancel()
        elif stage == "closed":
            w.manager.close()
        elif stage == "session_cancelled":
            pipeline.cancel(w.db, w.manager.jobs[token].session, actor=w.actor)
        elif stage == "busy":
            w.db.execute("BEGIN IMMEDIATE")
        yield {}

    def wait_for_writer(delay):
        events.append(("wait", w.manager.lock.locked()))
        w.db.execute("ROLLBACK")
        cancel()

    def communicate(**kw):
        events.append(("reply", w.manager.lock.locked()))
        return '{"state":"answered","answer":{}}', ""

    def launch(*args, **kw):
        events.append(("launch", w.manager.lock.locked()))
        return SimpleNamespace(returncode=0, communicate=communicate)

    monkeypatch.setattr(owned_process, "_inherited_fds", fds)
    monkeypatch.setattr(owned_process.subprocess, "Popen", launch)
    if stage == "busy":
        monkeypatch.setattr(runs, "time", SimpleNamespace(monotonic=runs.time.monotonic, time=runs.time.time,
                                                         sleep=wait_for_writer))
    try:
        w.queue.pop()()
    finally:
        if w.db.in_transaction:
            w.db.execute("ROLLBACK")
    if stage == "normal":
        assert events == ["prepared", ("launch", True), ("reply", False)]
        assert w.poll(token)["state"] == "done" and w.state() == "closed"
    else:
        expected = [] if stage == "composing" else ["prepared"]
        if stage == "busy":
            expected.append(("wait", False))
        assert events == expected
        assert w.state() == ("failed" if stage == "closed" else "cancelled")
        assert documents.row(w.db, w.note["document_id"])["version"] == w.note["version"]


def test_cancellation_while_waiting_for_inference_discards_the_late_answer(deferred, monkeypatch):
    w = deferred
    token = w.start()["run"]

    def cancel(*args, **kw):
        homecare_api.write(w.db, "inference.cancel", dict(actor=w.actor, patient=w.pid, run=token), **w.shared)
        return "done", "合成の候補"

    monkeypatch.setattr(runs.inference, "ask", cancel)
    w.queue.pop()()
    assert w.poll(token) == {"state": "gone"} and w.state() == "cancelled"
    assert documents.row(w.db, w.note["document_id"])["version"] == w.note["version"]


def test_cloud_suggest_refusal_consumes_no_session_version_or_daily_count(deferred, monkeypatch):
    w = deferred
    cfg = {"cloud_llm": {"mode": "on", "project_ids": [12], "routes": ["homecare"]}}
    monkeypatch.setattr(runs, "load_config_checked", lambda **kw: cfg)
    monkeypatch.setattr(runs.contract, "uses_cloud", lambda *a, **kw: True)
    monkeypatch.setattr(runs.contract, "resolve", lambda *a, **kw: ("cloud", {"model": "合成"}))
    purpose = runs.contract.Purpose(
        "合成", "nursing.suggest.enabled", {"day": str}, lambda db, ids: w.pid,
        lambda db, ids: ({"day": "2026-06-10"}, [1]), "合成", {"type": "object"}, 20, 100, 1, dict,
        cloud_read=lambda *a: (_ for _ in ()).throw(ValueError("invalid_fields")))
    monkeypatch.setitem(REGISTRY.inferences, w.code, purpose)
    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note", replace(
        REGISTRY.document_drafters["nursing.note"],
        collect=lambda db, reading: {"candidate_target": 1}))
    with monkeypatch.context() as blocked:
        blocked.setitem(REGISTRY.inferences, w.code, replace(
            purpose, cloud_read=lambda *a: pytest.fail("対象外の部屋")))
        assert w.start() == {"state": "unavailable"}
    cfg["cloud_llm"]["project_ids"] = [11]
    assert w.start() == {"state": "unavailable"}
    assert not w.queue
    assert w.db.execute("SELECT count(*) FROM document_sessions").fetchone()[0] == 0
    assert w.db.execute("SELECT count(*) FROM audit_events WHERE kind='inference.request'").fetchone()[0] == 0
    assert documents.row(w.db, w.note["document_id"])["version"] == w.note["version"]
    links.unlink(w.db, w.pid, 11, actor=w.actor, reason="合成")
    assert homecare_api.write(w.db, "document.suggest", dict(actor=w.actor, id=w.note["document_id"]),
                              registry=REGISTRY, allowed=None, inference_runs=w.manager) == {"state": "unavailable"}
    assert w.db.execute("SELECT count(*) FROM document_sessions").fetchone()[0] == 0


def test_conflict_during_suggestion_fails_and_releases_the_session(deferred, monkeypatch):
    w = deferred

    def conflicting(day, items, *, ask):
        raise Conflict("version_conflict")

    monkeypatch.setitem(REGISTRY.document_drafters, "nursing.note",
                        replace(REGISTRY.document_drafters["nursing.note"], candidates=conflicting))
    token = w.start()["run"]
    w.queue.pop()()
    assert w.state() == "failed"
    polled = w.poll(token)
    assert polled["state"] == "failed" and polled["reason"] == "version_conflict" and "value" not in polled
    assert "visit_day" not in documents.get(w.db, REGISTRY, w.note["document_id"])["values"]


@pytest.mark.parametrize("op", ["document.output", "document.output-bundle"])
def test_same_print_request_records_only_the_first_attempt_and_never_stores_a_paper(world, op):
    db, actor, pid = world
    plan = confirmed_plan(db, actor, pid)
    entry = bundled(plan)
    body = {"documents": [entry]} if op == "document.output-bundle" else entry
    stamp = int(time.time() * 1000)
    key = f"{stamp}-synthetic-print-1"

    def send(token):
        return write(db, actor, op, request_key=token, **body)

    send(key)
    receipt, = db.execute("SELECT answer_json FROM write_requests WHERE request_key=?", (key,)).fetchone()
    assert json.loads(receipt) == [{"output_ids": [1]}, None]
    assert refused(Conflict, lambda: send(key)) == {"error": "output_already_recorded"}
    assert outputs(db) == 1
    with pytest.raises(records.InvalidFields):
        send(f"{stamp - 86400000}-synthetic-print-2")
    assert outputs(db) == 1
    send(f"{stamp}-synthetic-print-3")
    assert outputs(db) == 2
