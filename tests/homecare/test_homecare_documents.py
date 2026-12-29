"""文書の下書きの保存（documents B02, #1104）。合成の職種モジュールと一時台帳だけを使う。"""
import json
import sqlite3
from types import SimpleNamespace

import pytest

import homecare_document_lifecycle as lifecycle
import homecare_document_pipeline as pipeline
import homecare_documents as documents
import homecare_links as links
import homecare_organizations as organizations
import homecare_records as records
import homecare_store
import homecare_visits as visits
from homecare_document_context import ContextRequest, Recipient
from homecare_document_contract import Confirmation, ContractError, Field, Schema
from homecare_modules import Module, Registry
from homecare_store import Conflict

TODAY = "2026-06-15"
NOTE = Schema("nursing.note", 1, "manual",
              (Field("visit_day", "date", generation="rule"), Field("memo", "multiline", max_length=200_000),
               Field("tasks", "lines", required=False), Field("count", "integer", required=False),
               Field("agreed", "boolean", required=False)),
              subjects=("patient", "encounter", "period"))
LETTER = Schema("nursing.letter", 1, "manual",
                (Field("visit_day", "date", generation="rule"), Field("memo", "multiline"),
                 Field("private_note", "multiline", required=False)),
                subjects=("patient", "encounter"),
                audiences={"physician": ("memo", "visit_day"), "caremanager": ("memo",)})
# 確定まで進められるように、必須の rule の項目を起こす最小の作り手を持つ。
DRAFTER = pipeline.Drafter(sources=(), collect=lambda db, reading: None,
                           compose=lambda materials, items: {"visit_day": "2026-06-10"})
NURSING = Module("nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職"},
                 visit_kinds={"nursing.visit": "合成の訪問"}, documents=(NOTE, LETTER),
                 drafters={"nursing.note": "合成の下書き"}, api=SimpleNamespace(DRAFTERS={"nursing.note": DRAFTER}))
REGISTRY = Registry([NURSING])


@pytest.fixture
def world(tmp_path):
    db = homecare_store.connect(tmp_path / "homecare.db", REGISTRY.modules)
    actor = records.create(db, "staff", {"name": "合成 職員", "qualifications": ["nursing.nurse"]},
                           actor=None, registry=REGISTRY)["staff_id"]
    yield db, actor, new_patient(db, actor, "合成 花子")
    db.close()


def new_patient(db, actor, name):
    return records.create(db, "patient", {"name": name, "phone": "0"}, actor=actor, registry=REGISTRY)["patient_id"]


def new_visit(db, actor, pid):
    return visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "kind": "nursing.visit",
                                        "visit_date": "2026-06-10", "start_time": "10:00"}, actor=actor)["visit_id"]


def new_recipient(db, actor, pid, relation, org=None):
    """患者と関係で結んだ事業所。org を渡すと、同じ事業所を別の関係でも結ぶ。"""
    if org is None:
        org = organizations.create(db, {"name": "合成 医院", "kind": "medical"}, actor=actor)["organization_id"]
    with homecare_store.transaction(db):
        organizations.link_tx(db, {"patient_id": pid, "organization_id": org, "relation": relation,
                                   "started_on": "2026-01-01"}, actor=actor)
    return org


def open_draft(db, actor, pid, *, registry=REGISTRY, allowed=None, **values):
    request = ContextRequest(**({"patient_id": pid, "kind": "nursing.note", "version": 1} | values))
    with homecare_store.transaction(db):
        return documents.open_draft_tx(db, registry, request, actor=actor, allowed=allowed, today=TODAY)


def save(db, actor, document, values, *, version=None, registry=REGISTRY, allowed=None):
    with homecare_store.transaction(db):
        return documents.save_draft_tx(db, registry, document["document_id"], values, actor=actor, allowed=allowed,
                                       expected_version=document["version"] if version is None else version)


def reject(fn, code):
    with pytest.raises(ContractError) as err:
        fn()
    assert err.value.code == code, f"{err.value.code} != {code}"


def count(db):
    return db.execute("SELECT count(*) FROM documents").fetchone()[0]


def discard(db, actor, document):
    with homecare_store.transaction(db):
        return lifecycle.discard_tx(db, REGISTRY, document["document_id"], expected_version=document["version"],
                                    actor=actor)


def confirm(db, actor, document):
    """必須の項目を埋めて確定する。"""
    save(db, actor, document, {"memo": "合成の所見"})
    ready = pipeline.generate(db, REGISTRY, document["document_id"], actor=actor)["document"]
    with homecare_store.transaction(db):
        return lifecycle.confirm_tx(db, REGISTRY, document["document_id"], expected_version=ready["version"],
                                    expected_digest=ready["digest"], actor=actor)


def start_correction(db, actor, document):
    with homecare_store.transaction(db):
        return lifecycle.start_correction_tx(db, REGISTRY, document["document_id"], "合成の理由",
                                             expected_version=document["version"], actor=actor)


# ---- 開く ----

def test_a_visit_document_is_opened_once(world):
    db, actor, pid = world
    visit = new_visit(db, actor, pid)
    first = open_draft(db, actor, pid, visit_id=visit)
    assert (first["status"], first["version"], first["values"], first["generated"], first["problems"]) == (
        "draft", 1, {}, False, [])
    assert (first["patient_id"], first["visit_id"], first["period"], first["recipient"]) == (pid, visit, None, None)
    assert first["items"] == ["visit_day", "memo", "tasks", "count", "agreed"]
    assert open_draft(db, actor, pid, visit_id=visit) == first
    confirm(db, actor, first)
    assert open_draft(db, actor, pid, visit_id=visit)["document_id"] == first["document_id"]
    assert count(db) == 1


def test_a_discarded_visit_document_makes_room_for_a_new_one(world):
    db, actor, pid = world
    visit = new_visit(db, actor, pid)
    first = open_draft(db, actor, pid, visit_id=visit)
    discard(db, actor, first)
    assert open_draft(db, actor, pid, visit_id=visit)["document_id"] != first["document_id"]


def test_a_period_document_is_opened_once_per_period(world):
    db, actor, pid = world
    june = open_draft(db, actor, pid, period=("2026-06-01", "2026-06-30"))
    assert june["period"] == ["2026-06-01", "2026-06-30"]
    [listed] = documents.of_patient(db, pid)
    assert listed["period"] == june["period"]
    assert listed["visit_date"] is None and listed["visit_created_at"] is None
    assert open_draft(db, actor, pid, period=("2026-06-01", "2026-06-30")) == june
    assert open_draft(db, actor, pid, period=("2026-07-01", "2026-07-31"))["document_id"] != june["document_id"]


def test_a_document_without_visit_or_period_has_one_draft_at_a_time(world):
    db, actor, pid = world
    first = open_draft(db, actor, pid)
    assert open_draft(db, actor, pid) == first
    confirm(db, actor, first)
    second = open_draft(db, actor, pid)
    assert second["document_id"] != first["document_id"] and count(db) == 2


def test_the_ledger_itself_refuses_a_second_document_for_one_purpose(world):
    """開く処理を通らずに行を足しても、同じ用途の2件目は一意索引が拒む。"""
    db, actor, pid = world
    columns = "patient_id,kind,schema_version,visit_id,period_start,period_end,draft_json,created_by,created_at,updated_at"

    def add_draft_like(document):
        """同じ用途の下書きをもう1件。状態は既定の draft になる。"""
        db.execute(f"INSERT INTO documents({columns}) SELECT {columns} FROM documents WHERE document_id=?",
                   (document["document_id"],))

    bound = open_draft(db, actor, pid, visit_id=new_visit(db, actor, pid))
    unbound = open_draft(db, actor, pid)
    for document in (bound, unbound):
        with pytest.raises(sqlite3.IntegrityError):
            add_draft_like(document)
    assert count(db) == 2
    discard(db, actor, bound)
    add_draft_like(bound)  # 取り下げた文書は場所を空ける
    assert count(db) == 3


def test_a_refused_context_keeps_its_own_code_and_writes_nothing(world):
    db, actor, pid = world
    foreign = new_visit(db, actor, new_patient(db, actor, "合成 次郎"))
    reject(lambda: open_draft(db, actor, pid, visit_id=foreign), "visit_other_patient")
    reject(lambda: open_draft(db, actor, pid, allowed={11}), "project_not_allowed")
    reject(lambda: open_draft(db, 9999, pid), "unknown_actor")
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    reject(lambda: open_draft(db, actor, pid), "unknown_actor")
    assert count(db) == 0


def test_a_save_by_someone_who_is_not_active_staff_is_refused_like_any_ledger_write(world):
    """人の保存は、台帳のほかの書込みと同じ符号（actor_required）で拒む。開くときと生成の unknown_actor とは別の符号。"""
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    with pytest.raises(ValueError, match="actor_required") as refused:
        save(db, 9999, draft, {"memo": "合成"})
    assert not isinstance(refused.value, ContractError)
    db.execute("UPDATE staff SET active=0 WHERE staff_id=?", (actor,))
    with pytest.raises(ValueError, match="actor_required"):
        save(db, actor, draft, {"memo": "合成"})
    assert documents.get(db, REGISTRY, draft["document_id"])["values"] == {}


def test_a_recipient_is_taken_only_as_the_kind_declares(world):
    db, actor, pid = world
    physician, nurse = new_recipient(db, actor, pid, "physician"), new_recipient(db, actor, pid, "nursing")
    letter = {"kind": "nursing.letter"}
    reject(lambda: open_draft(db, actor, pid, recipient=Recipient(physician, relation="physician")), "unsupported_context")
    reject(lambda: open_draft(db, actor, pid, **letter), "recipient_required")
    reject(lambda: open_draft(db, actor, pid, recipient=Recipient(physician), **letter), "recipient_relation_required")
    reject(lambda: open_draft(db, actor, pid, recipient=Recipient(nurse, relation="nursing"), **letter),
           "recipient_not_allowed")
    assert count(db) == 0


def test_a_document_holds_only_the_items_of_its_recipients_relation(world):
    db, actor, pid = world
    physician, manager = new_recipient(db, actor, pid, "physician"), new_recipient(db, actor, pid, "caremanager")
    to_physician = open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(physician, relation="physician"))
    assert to_physician["items"] == ["visit_day", "memo"]  # スキーマの順
    assert to_physician["recipient"] == {"organization_id": physician, "contact_id": None, "relation": "physician"}
    to_manager = open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(manager, relation="caremanager"))
    assert to_manager["items"] == ["memo"] and to_manager["document_id"] != to_physician["document_id"]
    reject(lambda: save(db, actor, to_physician, {"private_note": "合成"}), "item_not_allowed")


def test_one_organization_in_two_relations_holds_a_document_per_relation(world):
    """同じ事業所が2つの関係で結ばれていても、文書と項目の組は関係ごとに分かれる。"""
    db, actor, pid = world
    org = new_recipient(db, actor, pid, "physician")
    new_recipient(db, actor, pid, "caremanager", org)

    def letter(relation, subject):
        return open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(org, relation=relation), **subject)

    for subject in ({}, {"visit_id": new_visit(db, actor, pid)}):
        to_physician, to_manager = letter("physician", subject), letter("caremanager", subject)
        assert to_physician["document_id"] != to_manager["document_id"]
        assert (to_physician["items"], to_manager["items"]) == (["visit_day", "memo"], ["memo"])
        assert letter("caremanager", subject) == to_manager
    assert count(db) == 4
    created = [json.loads(row[0])["relation"] for row in db.execute(
        "SELECT after_json FROM audit_events WHERE kind='document.create' ORDER BY event_id")]
    assert created == ["physician", "caremanager"] * 2


def test_a_disabled_modules_document_is_read_but_not_written(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    disabled = Registry([Module("clinic", "合成の別職種")], bundled=[NURSING])
    with pytest.raises(ValueError, match="module_disabled"):
        open_draft(db, actor, pid, registry=disabled)
    with pytest.raises(ValueError, match="module_disabled"):
        save(db, actor, draft, {"memo": "合成"}, registry=disabled)
    shown = documents.get(db, disabled, draft["document_id"])
    assert shown["document_id"] == draft["document_id"] and shown["form"] == draft["form"]


# ---- 項目の定義（#1108）----

def labelled(version, label):
    return Schema("nursing.note", version, "manual",
                  (Field("visit_day", "date", generation="rule", label="訪問日"),
                   Field("memo", "multiline", max_length=200_000, label=label, group="合成の見出し")),
                  subjects=("patient", "encounter", "period"))


def labelled_registry(*schemas):
    module = Module("nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職"},
                    visit_kinds={"nursing.visit": "合成の訪問"}, documents=(*schemas, LETTER),
                    drafters={"nursing.note": "合成の下書き"}, api=SimpleNamespace(DRAFTERS={"nursing.note": DRAFTER}))
    return Registry([module])


def test_the_form_carries_only_the_items_of_the_recipients_relation(world):
    db, actor, pid = world
    manager = new_recipient(db, actor, pid, "caremanager")
    letter = open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(manager, relation="caremanager"))
    assert [entry["item"] for entry in letter["form"]] == letter["items"] == ["memo"]
    assert letter["form"][0] == {"item": "memo", "label": "", "group": "", "type": "multiline", "required": True,
                                 "choices": [], "max_length": 500, "method": "manual",
                                 "paper": "row", "qualification": ""}


def test_a_document_is_described_by_the_form_of_its_own_schema_version(world):
    """v2 を足した後も、v1 で開いて確定した文書は v1 の表示名で返る。確定版の読取りと出力も同じ。"""
    db, actor, pid = world
    first = labelled_registry(labelled(1, "合成の所見"))
    draft = open_draft(db, actor, pid, registry=first)
    save(db, actor, draft, {"memo": "合成の所見の本文"}, registry=first)
    ready = pipeline.generate(db, first, draft["document_id"], actor=actor)["document"]
    with homecare_store.transaction(db):
        lifecycle.confirm_tx(db, first, draft["document_id"], expected_version=ready["version"],
                             expected_digest=ready["digest"], actor=actor)
    both = labelled_registry(labelled(1, "合成の所見"), labelled(2, "合成の新しい名前"))
    shown = documents.get(db, both, draft["document_id"])
    assert [entry["label"] for entry in shown["form"]] == ["訪問日", "合成の所見"]
    assert shown["form"][1]["group"] == "合成の見出し"
    assert documents.version(db, both, draft["document_id"])["form"] == shown["form"]


def test_labels_do_not_enter_the_digest(world):
    """表示名は様式の版の一部で、文書の値ではない。同じ下書きは表示名が違っても同じ digest になる。"""
    db, actor, pid = world
    draft = save(db, actor, open_draft(db, actor, pid), {"memo": "合成の所見"})
    renamed = labelled_registry(labelled(1, "合成の別の名前"))
    again = documents.get(db, renamed, draft["document_id"])
    assert again["digest"] == draft["digest"]
    assert again["form"] != draft["form"]


# ---- 保存 ----

def test_saving_replaces_only_the_given_items(world):
    db, actor, pid = world
    draft = save(db, actor, open_draft(db, actor, pid), {"memo": "合成の所見", "count": 0, "agreed": False})
    assert draft["version"] == 2 and draft["values"] == {"memo": "合成の所見", "count": 0, "agreed": False}
    draft = save(db, actor, draft, {"tasks": ["合成の作業"]})
    assert draft["version"] == 3
    assert draft["values"] == {"memo": "合成の所見", "count": 0, "agreed": False, "tasks": ["合成の作業"]}
    assert documents.get(db, REGISTRY, draft["document_id"]) == draft


def test_empty_values_are_removed_from_the_draft(world):
    db, actor, pid = world
    draft = save(db, actor, open_draft(db, actor, pid), {"memo": "合成", "count": 3, "tasks": ["合成"]})
    assert save(db, actor, draft, {"memo": " \n", "count": None, "tasks": []})["values"] == {}


def test_unfilled_required_items_are_listed_while_the_draft_is_open(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    assert draft["missing"] == ["visit_day", "memo"]  # スキーマの順。必須でない項目は挙げない
    assert save(db, actor, draft, {"memo": "合成"})["missing"] == ["visit_day"]
    confirmed = confirm(db, actor, documents.get(db, REGISTRY, draft["document_id"]))
    assert confirmed["missing"] == []
    correcting = start_correction(db, actor, confirmed)
    assert save(db, actor, correcting, {"memo": ""})["missing"] == ["memo"]  # 訂正中も挙げる
    unfilled = open_draft(db, actor, pid, visit_id=new_visit(db, actor, pid))
    assert unfilled["missing"] and discard(db, actor, unfilled)["missing"] == []  # 未記入のままでも、もう直せない


def test_an_item_outside_the_recipients_set_is_not_missing(world):
    db, actor, pid = world
    manager = new_recipient(db, actor, pid, "caremanager")
    letter = open_draft(db, actor, pid, kind="nursing.letter", recipient=Recipient(manager, relation="caremanager"))
    assert letter["missing"] == ["memo"]  # 必須の visit_day は、この相手の組に無い


def test_a_stale_or_missing_version_is_refused(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    for version in (2, "1", True):
        with pytest.raises(Conflict, match="version_conflict"):
            save(db, actor, draft, {"memo": "合成"}, version=version)
    assert documents.get(db, REGISTRY, draft["document_id"]) == draft


@pytest.mark.parametrize("values,code", [
    ({"visit_day": "2026-06-10"}, "locked_item"), ({"visit_day": None}, "locked_item"),
    ({"unknown": "合成"}, "unknown_item"), ({"count": "3"}, "invalid_instance"),
    ({"memo": "\ud800"}, "invalid_instance"), ({"count": 10 ** 5000}, "invalid_instance"),
])
def test_an_item_a_person_may_not_write_is_refused(world, values, code):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    reject(lambda: save(db, actor, draft, {"memo": "合成", **values}), code)
    assert documents.get(db, REGISTRY, draft["document_id"]) == draft


def test_an_unknown_item_name_is_not_echoed(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    with pytest.raises(ContractError) as err:
        save(db, actor, draft, {"SYNTHETICNAME": "合成"})
    assert "SYNTHETICNAME" not in str(err.value)


def test_values_must_be_a_dict(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    with pytest.raises(records.InvalidFields) as err:
        save(db, actor, draft, ["memo"])
    assert err.value.fields == ["values"]


def test_a_draft_over_the_size_limit_is_refused(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    reject(lambda: save(db, actor, draft, {"memo": "x" * documents.MAX_DRAFT_CHARS}), "document_too_large")
    assert documents.get(db, REGISTRY, draft["document_id"]) == draft


@pytest.mark.parametrize("close", [confirm, discard])
def test_only_an_open_draft_is_editable(world, close):
    db, actor, pid = world
    closed = close(db, actor, open_draft(db, actor, pid))
    with pytest.raises(Conflict, match="document_not_editable"):
        save(db, actor, closed, {"memo": "合成"})
    assert documents.get(db, REGISTRY, closed["document_id"]) == closed


def test_the_audit_names_items_without_their_values(world):
    db, actor, pid = world
    save(db, actor, open_draft(db, actor, pid), {"tasks": ["SYNTHETICTASK"], "memo": "SYNTHETICMEMO"})
    events = [tuple(row) for row in db.execute(
        "SELECT kind,before_json,after_json FROM audit_events WHERE kind GLOB 'document.*' ORDER BY event_id")]
    assert [event[0] for event in events] == ["document.create", "document.save"]
    assert events[1][2] == '{"items": ["memo", "tasks"], "version": 2}'
    assert "SYNTHETIC" not in str(events)
    assert "SYNTHETICMEMO" in db.execute("SELECT draft_json FROM documents").fetchone()[0]


# ---- 範囲・一覧・transaction ----

def test_a_restricted_launch_reaches_only_its_patients_documents(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    links.link(db, pid, 11, actor=actor, reason="合成")
    assert documents.get(db, REGISTRY, draft["document_id"], allowed={11})["patient_id"] == pid
    for refused in (lambda: documents.get(db, REGISTRY, draft["document_id"], allowed={12}),
                    lambda: documents.of_patient(db, pid, allowed={12}),
                    lambda: save(db, actor, draft, {"memo": "合成"}, allowed={12})):
        with pytest.raises(ValueError, match="project_not_allowed"):
            refused()


def test_the_patients_list_has_no_text(world):
    db, actor, pid = world
    first = open_draft(db, actor, pid)
    second = save(db, actor, open_draft(db, actor, pid, visit_id=new_visit(db, actor, pid)), {"memo": "合成"})
    open_draft(db, actor, new_patient(db, actor, "合成 次郎"))
    listed = documents.of_patient(db, pid)
    assert [row["document_id"] for row in listed] == [second["document_id"], first["document_id"]]
    assert not {"values", "evidence", "problems", "items"} & set(listed[0])
    visit = visits.visit(db, second["visit_id"])
    assert listed[0].pop("visit_date") == visit["visit_date"]
    assert listed[0].pop("visit_created_at") == visit["created_at"]
    assert listed[1].pop("visit_date") is None
    assert listed[1].pop("visit_created_at") is None
    assert listed[0] == {key: second[key] for key in listed[0]}


def test_a_missing_document_is_not_found(world):
    db, _actor, _pid = world
    for document_id in (9999, None, "1", True):
        with pytest.raises(ValueError, match="not_found"):
            documents.get(db, REGISTRY, document_id)


def test_writes_need_a_transaction(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    held = documents.row(db, draft["document_id"])
    with pytest.raises(RuntimeError):
        documents.open_draft_tx(db, REGISTRY, ContextRequest(pid, "nursing.note", 1), actor=actor)
    with pytest.raises(RuntimeError):
        documents.save_draft_tx(db, REGISTRY, draft["document_id"], {"memo": "合成"}, expected_version=1, actor=actor)
    with pytest.raises(RuntimeError):
        documents.apply_generation_tx(db, REGISTRY, held, {}, None, {}, actor=actor, now=1.0)
    assert documents.get(db, REGISTRY, draft["document_id"]) == draft


def test_saving_a_qualified_or_candidate_item_requires_the_qualification(world):
    db, actor, pid = world
    schema = Schema("nursing.qualified", 1, "manual", (
        Field("memo", "multiline", required=False),
        Field("restricted", "multiline", required=False, qualification="nursing.nurse"),
        Field("summary", "multiline", required=False, generation="llm_candidate", checks=("core.excerpt",)),
    ), confirmation=Confirmation(qualification="nursing.nurse"))
    registry = Registry([Module("nursing", "合成職種", qualifications={"nursing.nurse": "合成看護職"},
                                documents=(NOTE, LETTER, schema))])
    draft = open_draft(db, actor, pid, kind="nursing.qualified", registry=registry)
    clerk = records.create(db, "staff", {"name": "合成 事務"}, actor=actor, registry=registry)["staff_id"]
    draft = save(db, clerk, draft, {"memo": "合成のメモ"}, registry=registry)
    for blocked in ({"restricted": "合成"}, {"summary": "合成"}):
        with pytest.raises(ValueError, match="not_qualified"):
            save(db, clerk, draft, blocked, registry=registry)
    draft = save(db, actor, draft, {"restricted": "合成の専門所見", "summary": "合成の要約"}, registry=registry)
    for blocked in ({"restricted": ""}, {"summary": None}):
        with pytest.raises(ValueError, match="not_qualified"):
            save(db, clerk, draft, blocked, registry=registry)
    cleared = save(db, actor, draft, {"restricted": "", "summary": None}, registry=registry)
    assert cleared["values"] == {"memo": "合成のメモ"}


def test_a_binding_with_malformed_choices_marks_changed_unknown(world):
    db, actor, pid = world
    draft = open_draft(db, actor, pid)
    pipeline.generate(db, REGISTRY, draft["document_id"], actor=actor)
    stored = json.loads(documents.row(db, draft["document_id"])["binding_json"])
    stored["choices"] = ["broken"]
    db.execute("UPDATE documents SET binding_json=? WHERE document_id=?", (json.dumps(stored), draft["document_id"]))
    shown = documents.get(db, REGISTRY, draft["document_id"])
    assert (shown["problems"], shown["changed"]) == (["invalid_binding"], None)
