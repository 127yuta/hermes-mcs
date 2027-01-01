"""合成2職種（看護とケアマネ）の文書を1つの Registry に入れ、共通の経路だけで一巡させる受入（#1110）。

職種の側が足すのは Module の宣言と作り手だけで、core には手を入れない。完全合成の値と一時台帳だけを使う。
"""
from types import SimpleNamespace

import pytest

import homecare_api
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links as links
import homecare_organizations as organizations
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_document_context import CORE_VISIT, ContextError, ContextRequest, Recipient
from homecare_document_contract import Confirmation, Field, Schema
from homecare_modules import Module, Registry

JUNE, JULY = ("2026-06-01", "2026-06-30"), ("2026-07-01", "2026-07-31")
HANDED = {"method": "fax", "provided_on": "2026-07-02", "note": ""}
# 月間報告は期間の文書で、期間内の訪問をすべて根拠に固定する。連絡票は訪問にも期間にも結ばない。
MONTHLY = Schema("nursing.monthly_report", 1, "manual",
                 (Field("visit_days", "lines", generation="rule"), Field("summary", "multiline")),
                 confirmation=Confirmation("nursing.nurse"), subjects=("patient", "period"),
                 audiences={"physician": ("visit_days", "summary")})
NOTICE = Schema("caremanager.notice", 1, "manual",
                (Field("subject", "text", generation="rule"), Field("body", "multiline")),
                confirmation=Confirmation("caremanager.manager"), audiences={"physician": ("subject", "body")})


def pin_visits(db, reading, days):
    """days の間の看護の訪問を固定し、訪問日を返す。他職種の訪問は根拠にしない（#1110）。"""
    found = db.execute("SELECT visit_id,visit_date FROM visits WHERE patient_id=? AND kind='nursing.visit' "
                       "AND visit_date BETWEEN ? AND ? ORDER BY visit_date", (reading.patient_id, *days)).fetchall()
    for row in found:
        reading.pin(CORE_VISIT, row["visit_id"], items=("visit_days",))
    return [row["visit_date"] for row in found]


def nursing(collect=lambda db, reading: pin_visits(db, reading, reading.period)):
    drafter = pipeline.Drafter(sources=(CORE_VISIT,), collect=collect,
                               compose=lambda days, items: {"visit_days": days})
    return Module("nursing", "合成看護", qualifications={"nursing.nurse": "合成看護職"},
                  visit_kinds={"nursing.visit": "合成の訪問"}, documents=(MONTHLY,),
                  drafters={MONTHLY.kind: "合成の月間報告"},
                  api=SimpleNamespace(DRAFTERS={MONTHLY.kind: drafter},
                                      DOCUMENT_CHECKS={"nursing.short": lambda value, texts: None}))


def caremanager(**changed):
    drafter = pipeline.Drafter(sources=(), collect=lambda db, reading: None,
                               compose=lambda materials, items: {"subject": "合成の件名"})
    declared = {"qualifications": {"caremanager.manager": "合成ケアマネジャー"}, "documents": (NOTICE,),
                "visit_kinds": {"caremanager.visit": "合成のケアマネ訪問"},
                "drafters": {NOTICE.kind: "合成の連絡票"}, "api": SimpleNamespace(DRAFTERS={NOTICE.kind: drafter})}
    return Module("caremanager", "合成ケアマネ", **{**declared, **changed})


NURSING, CAREMANAGER = nursing(), caremanager()
REGISTRY = Registry([NURSING, CAREMANAGER])
WITHOUT_NURSING = Registry([CAREMANAGER], bundled=[NURSING, CAREMANAGER])


@pytest.fixture
def world(tmp_path):
    """台帳・看護職・ケアマネジャー・患者・主治医の事業所・6月2件と7月1件の訪問。患者は部屋11と結んである。"""
    db = homecare_store.connect(homecare_store.default_path(tmp_path), REGISTRY.modules)
    nurse = new_staff(db, "nursing.nurse", None)
    manager = new_staff(db, "caremanager.manager", nurse)
    pid = records.create(db, "patient", {"name": "合成 花子", "phone": "0"}, actor=nurse, registry=REGISTRY)["patient_id"]
    links.link(db, pid, 11, actor=nurse, reason="合成")
    org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=nurse)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "relation": "physician",
                                   "started_on": "2026-01-01"}, actor=nurse)
    first, *_ = [visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": nurse, "kind": "nursing.visit",
                                              "visit_date": day, "start_time": "10:00"}, actor=nurse)
                 for day in ("2026-06-03", "2026-06-24", "2026-07-01")]
    yield SimpleNamespace(db=db, nurse=nurse, manager=manager, pid=pid, org=org, visit=first)
    db.close()


# ---- 土台 ----

def new_staff(db, qualification, actor):
    return records.create(db, "staff", {"name": "合成 職員", "qualifications": [qualification]}, actor=actor,
                          registry=REGISTRY)["staff_id"]


def write(w, actor, op, *, registry=REGISTRY, **body):
    return homecare_api.write(w.db, op, {"actor": actor, **body}, registry=registry, allowed={11})


def read(w, route, *, registry=REGISTRY, **params):
    return homecare_api.read(w.db, route, {key: str(value) for key, value in params.items()}, registry=registry,
                             allowed={11})


def shown(w, document, **kwargs):
    return read(w, "document", id=document["document_id"], **kwargs)["record"]


def open_draft(w, actor, schema, **values):
    """職種の経路の代わりに、主治医あての文書を直接開く。"""
    request = ContextRequest(w.pid, schema.kind, 1, recipient=Recipient(w.org, relation="physician"), **values)
    with homecare_store.transaction(w.db):
        return documents.open_draft_tx(w.db, REGISTRY, request, actor=actor)


def seen(document, *, digest=False):
    """画面が見た文書を指す引数。"""
    found = {"id": document["document_id"], "expected_version": document["version"]}
    return {**found, "expected_digest": document["digest"]} if digest else found


def refused(code, call, error=ValueError):
    with pytest.raises(error) as raised:
        call()
    assert homecare_api.error_body(raised.value) == {"error": code}


def ready(w, actor, document, item, text="合成の文"):
    """記録から下書きを作り、人の欄を埋める。"""
    made = write(w, actor, "document.generate", id=document["document_id"])["document"]
    return write(w, actor, "document.save", **seen(made), values={item: text})["record"]


def confirm(w, actor, document):
    return write(w, actor, "document.confirm", **seen(document, digest=True))["record"]


def confirmed_report(w):
    return confirm(w, w.nurse, ready(w, w.nurse, open_draft(w, w.nurse, MONTHLY, period=JUNE), "summary"))


# ---- 一巡 ----

def test_both_professions_documents_go_from_a_draft_to_a_correction_through_the_core_routes(world):
    w = world
    meta = read(w, "meta")
    assert meta["documents"] == {NOTICE.kind: [1], MONTHLY.kind: [1]}
    assert meta["document_subjects"] == {NOTICE.kind: ["patient"], MONTHLY.kind: ["patient", "period"]}
    for actor, schema, item, about, values in (
            (w.nurse, MONTHLY, "summary", {"period": JUNE}, {"visit_days": ["2026-06-03", "2026-06-24"]}),
            (w.manager, NOTICE, "body", {}, {"subject": "合成の件名"})):
        draft = ready(w, actor, open_draft(w, actor, schema, **about), item)
        assert draft["values"] == {**values, item: "合成の文"}
        final = confirm(w, actor, draft)
        assert (final["status"], final["problems"], final["visit_id"]) == ("confirmed", [], None)
        assert final["period"] == (list(JUNE) if about else None)
        printed = write(w, actor, "document.output", **seen(final, digest=True), confirmed_version=1)["record"]
        assert printed["output_id"] and printed["values"] == draft["values"]
        handed = write(w, actor, "document.provided", **seen(final), confirmed_version=1, values=HANDED)["record"]
        assert read(w, "document-provisions", id=final["document_id"])["provisions"] == [{**handed, "reversed": False}]
        correcting = write(w, actor, "document.correct", **seen(final), reason="合成の理由")["record"]
        correcting = write(w, actor, "document.save", **seen(correcting), values={item: "合成の追記"})["record"]
        assert confirm(w, actor, correcting)["confirmed_version"] == 2
    listed = {row["kind"]: (row["visit_id"], row["period"]) for row in read(w, "documents", patient_id=w.pid)["documents"]}
    assert listed == {MONTHLY.kind: (None, list(JUNE)), NOTICE.kind: (None, None)}


# ---- 期間の根拠 ----

def test_a_visit_outside_the_period_is_refused_and_leaves_the_draft_as_it_was(world):
    w = world
    draft = open_draft(w, w.nurse, MONTHLY, period=JULY)
    careless = Registry([nursing(lambda db, reading: pin_visits(db, reading, (JUNE[0], JULY[1]))), CAREMANAGER])
    refused("evidence_outside_period",
            lambda: write(w, w.nurse, "document.generate", registry=careless, id=draft["document_id"]), ContextError)
    assert shown(w, draft) == draft
    assert ready(w, w.nurse, draft, "summary")["values"]["visit_days"] == ["2026-07-01"]


def test_a_changed_visit_stops_the_monthly_report_until_it_is_made_again(world):
    w = world
    notice = confirm(w, w.manager, ready(w, w.manager, open_draft(w, w.manager, NOTICE), "body"))
    draft = ready(w, w.nurse, open_draft(w, w.nurse, MONTHLY, period=JUNE), "summary")
    visits.update(w.db, REGISTRY, w.visit["visit_id"], {"start_time": "11:00"}, expected_version=w.visit["version"],
                  actor=w.nurse)
    stale = shown(w, draft)
    assert stale["problems"] == ["evidence_corrected"]
    refused("evidence_corrected", lambda: confirm(w, w.nurse, stale), ContextError)
    made = write(w, w.nurse, "document.generate", id=draft["document_id"])["document"]
    assert (made["problems"], made["values"]) == ([], draft["values"])
    assert confirm(w, w.nurse, made)["status"] == "confirmed"
    assert shown(w, notice) == notice  # 訪問を根拠にしないもう一方の職種の文書は動かない


# ---- モジュールの取外しと再導入 ----

def test_a_removed_module_keeps_its_confirmed_report_readable_and_returns_it_unchanged(world):
    w = world
    report = confirmed_report(w)
    version = read(w, "document-version", id=report["document_id"])["record"]
    held = shown(w, report, registry=WITHOUT_NURSING)
    assert (held["values"], held["problems"]) == (report["values"], ["drafter_unavailable"])
    kept = read(w, "document-version", registry=WITHOUT_NURSING, id=report["document_id"])["record"]
    assert (kept["digest"], kept["values"]) == (version["digest"], version["values"])
    meta = read(w, "meta", registry=WITHOUT_NURSING)
    assert (meta["documents"], meta["document_subjects"]) == ({NOTICE.kind: [1]}, {NOTICE.kind: ["patient"]})
    for op, body in (("document.correct", {**seen(report), "reason": "合成の理由"}),
                     ("document.output", {**seen(report, digest=True), "confirmed_version": 1}),
                     ("document.provided", {**seen(report), "confirmed_version": 1, "values": HANDED})):
        refused("module_disabled", lambda: write(w, w.nurse, op, registry=WITHOUT_NURSING, **body))
    assert shown(w, report) == report
    assert read(w, "document-version", id=report["document_id"])["record"] == version
    assert write(w, w.nurse, "document.correct", **seen(report), reason="合成の理由")["record"]["status"] == "correcting"


# ---- 職種固有の根拠を混ぜない ----

def test_a_nursing_report_never_pins_the_other_professions_visits(world):
    w = world
    visits.create(w.db, REGISTRY, {"patient_id": w.pid, "staff_id": w.manager, "kind": "caremanager.visit",
                                   "visit_date": "2026-06-10", "start_time": "10:00"}, actor=w.manager)
    # ケアマネの訪問は看護の月間報告の根拠に入らない。混ざるなら visit_days が3件になる
    draft = ready(w, w.nurse, open_draft(w, w.nurse, MONTHLY, period=JUNE), "summary")
    assert draft["values"]["visit_days"] == ["2026-06-03", "2026-06-24"]


# ---- 提供履歴は取外しと訂正を越えて残る ----

def test_provisions_of_a_confirmed_version_survive_module_removal_and_correction(world):
    w = world
    report = confirmed_report(w)
    write(w, w.nurse, "document.output", **seen(report, digest=True), confirmed_version=1)
    write(w, w.nurse, "document.provided", **seen(report), confirmed_version=1, values=HANDED)
    before = read(w, "document-provisions", id=report["document_id"])["provisions"]
    assert len(before) == 1 and before[0]["confirmed_version"] == 1
    # モジュールを外しても提供履歴は読める
    held = read(w, "document-provisions", registry=WITHOUT_NURSING, id=report["document_id"])["provisions"]
    assert held == before
    # 訂正して版2を確定しても版1の提供履歴は残り、版2の提供は別に記録する
    correcting = write(w, w.nurse, "document.correct", **seen(report), reason="合成の理由")["record"]
    correcting = write(w, w.nurse, "document.save", **seen(correcting), values={"summary": "合成の追記"})["record"]
    final = confirm(w, w.nurse, correcting)
    write(w, w.nurse, "document.output", **seen(final, digest=True), confirmed_version=2)
    write(w, w.nurse, "document.provided", **seen(final), confirmed_version=2,
          values={**HANDED, "provided_on": "2026-07-05"})
    after = read(w, "document-provisions", id=report["document_id"])["provisions"]
    assert [row["confirmed_version"] for row in after] == [1, 2]
    # 版1の提供の事実は変わらず読める。superseded は保存値でなく読み出し時の表示で、新しい確定版のあることを示す
    keys = ("method", "provided_on", "note", "reversed")
    assert {key: after[0][key] for key in keys} == {key: before[0][key] for key in keys}
    assert (after[0]["superseded"], after[1]["superseded"]) == (True, False)


# ---- 職種の独立 ----

def test_only_staff_who_hold_the_kinds_own_qualification_now_can_confirm_it(world):
    w = world
    report = ready(w, w.nurse, open_draft(w, w.nurse, MONTHLY, period=JUNE), "summary")
    notice = ready(w, w.manager, open_draft(w, w.manager, NOTICE), "body")
    refused("not_qualified", lambda: confirm(w, w.manager, report))
    refused("not_qualified", lambda: confirm(w, w.nurse, notice))
    held = w.db.execute("SELECT version FROM staff WHERE staff_id=?", (w.nurse,)).fetchone()["version"]
    records.update(w.db, "staff", w.nurse, {"qualifications": []}, expected_version=held, actor=w.nurse,
                   registry=REGISTRY)
    refused("not_qualified", lambda: confirm(w, w.nurse, report))
    assert confirm(w, w.manager, notice)["status"] == "confirmed"


def test_fields_declaring_a_qualification_refuse_another_professions_save(world):
    """書換えの拒否は項目ごとの資格宣言で効く: 看護の資格を要する項目をケアマネは保存できない（#1110）。"""
    w = world
    guarded = Schema("nursing.guarded_report", 1, "manual",
                     (Field("note", "multiline", qualification="nursing.nurse"),),
                     confirmation=Confirmation("nursing.nurse"), subjects=("patient", "period"),
                     audiences={"physician": ("note",)})
    drafter = pipeline.Drafter(sources=(), collect=lambda db, reading: None,
                               compose=lambda materials, items: {})
    module = Module("nursing", "合成看護", qualifications={"nursing.nurse": "合成看護職"},
                    visit_kinds={"nursing.visit": "合成の訪問"}, documents=(guarded,),
                    drafters={guarded.kind: "合成の報告"},
                    api=SimpleNamespace(DRAFTERS={guarded.kind: drafter}, DOCUMENT_CHECKS={}))
    registry = Registry([module, CAREMANAGER])
    request = ContextRequest(w.pid, guarded.kind, 1, recipient=Recipient(w.org, relation="physician"), period=JUNE)
    with homecare_store.transaction(w.db):
        draft = documents.open_draft_tx(w.db, registry, request, actor=w.nurse)
    made = write(w, w.nurse, "document.generate", registry=registry, id=draft["document_id"])["document"]
    refused("not_qualified",
            lambda: write(w, w.manager, "document.save", registry=registry, **seen(made), values={"note": "合成"}))
    saved = write(w, w.nurse, "document.save", registry=registry, **seen(made), values={"note": "合成"})["record"]
    assert saved["values"]["note"] == "合成"


def test_a_care_manager_module_cannot_take_the_nursing_kinds_drafters_or_checks():
    checked = Schema(NOTICE.kind, 1, "manual", (Field("body", "multiline", generation="llm_candidate",
                                                      checks=("nursing.short",)),))
    for declare, reason in (
            (lambda: caremanager(documents=(MONTHLY,)), "namespace"),
            (lambda: caremanager(drafters={MONTHLY.kind: "合成"}), "namespace"),
            (lambda: caremanager(qualifications={"nursing.nurse": "合成"}), "namespace"),
            (lambda: Registry([NURSING, caremanager(api=SimpleNamespace(DRAFTERS=NURSING.api.DRAFTERS))]),
             "does not declare"),
            (lambda: Registry([NURSING, caremanager(api=SimpleNamespace(DOCUMENT_CHECKS=NURSING.api.DOCUMENT_CHECKS))]),
             "not a name in its namespace"),
            (lambda: Registry([NURSING, caremanager(documents=(checked,), api=None)]), "unregistered check")):
        with pytest.raises(ValueError, match=reason):
            declare()
