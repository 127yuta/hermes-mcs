"""計画書の書類: 規則で埋め・未登録は空のまま・確定だけ透かしなし — 完全合成。"""
import json

import pytest

import homecare_catalog
import homecare_records
import homecare_store
import pharmacy_care_plans as care_plans
import pharmacy_plan_document as plan_document
from rx_testkit import line

REGISTRY = homecare_catalog.registry(["pharmacy"])


@pytest.fixture
def world(db):
    pharmacist = homecare_records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"]},
                                         actor=None, registry=REGISTRY)["staff_id"]
    pid = homecare_records.create(db, "patient", {"name": "合成 患者", "phone": "0"}, actor=pharmacist, registry=REGISTRY)["patient_id"]
    return db, pharmacist, pid


def test_draft_watermarked_confirmed_clean(world):
    db, pharmacist, pid = world
    # 計画がなくても書類は作れるが「下書き」入りで材料のない欄は未登録
    rendered = plan_document.render_html(db, REGISTRY, pid)
    assert rendered["watermark"] == "下書き" and "未登録" in rendered["html"] and "合成 患者" in rendered["html"]
    with homecare_store.transaction(db):
        plan = care_plans.create_tx(db, {"patient_id": pid, "management": "一包化", "frequency": "週1回"}, actor=pharmacist)
    with homecare_store.transaction(db):
        care_plans.confirm_tx(db, REGISTRY, plan["plan_id"], expected_version=plan["version"], actor=pharmacist)
    rendered = plan_document.render_html(db, REGISTRY, pid)
    assert rendered["watermark"] == "" and "一包化" in rendered["html"] and "watermark" not in rendered["html"].split("<body>")[1][:200]


def test_issue_records_output(world):
    db, pharmacist, pid = world
    plan_document.issue(db, REGISTRY, pid, actor=pharmacist)
    row = db.execute("SELECT report,format FROM output_events ORDER BY output_id DESC LIMIT 1").fetchone()
    assert row["report"] == "care-plan-document"


def test_current_prescriptions_leave_out_voided_ones(world):
    import pharmacy_prescriptions as prescriptions
    db, pharmacist, pid = world
    kept = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-11-01", "lines": [line("合成錠A", days=14)]},
                                actor=pharmacist)
    voided = prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-11-20", "lines": [line("合成錠Z", days=14)]},
                                  actor=pharmacist)
    prescriptions.void(db, voided["prescription_id"], "entry_error", "", expected_version=1, actor=pharmacist)
    materials = plan_document.draft_materials(db, REGISTRY, pid)
    assert [row["prescription_id"] for row in materials["prescriptions"]] == [kept["prescription_id"]]
    rendered = plan_document.render_html(db, REGISTRY, pid)["html"]
    assert "合成錠A" in rendered and "合成錠Z" not in rendered


def _pair(db, actor, pid, *, draft):
    plans = []
    for title in ("合成 <計画> A", "別の合成計画 B"):
        with homecare_store.transaction(db):
            row = care_plans.create_tx(db, {"patient_id": pid, "management": title}, actor=actor)
            if not draft:
                row = care_plans.confirm_tx(db, REGISTRY, row["plan_id"], expected_version=1, actor=actor)
            plans.append(row)
    return plans


@pytest.mark.parametrize("draft", [True, False])
def test_issue_checks_the_row_and_contents_the_user_selected(world, draft):
    db, actor, pid = world
    selected, other = _pair(db, actor, pid, draft=draft)
    selection = dict(plan_id=selected["plan_id"], use_draft=draft, expected_version=selected["version"])
    doc = plan_document.render_html(db, REGISTRY, pid, **selection)
    assert "合成 &lt;計画&gt; A" in doc["html"] and other["management"] not in doc["html"]
    assert ["薬剤の管理方法", selected["management"]] in [list(field) for field in doc["fields"]]
    notice = f"現在の資料で再作成（資料の基準日 {doc['as_of']}）"
    assert dict(doc["fields"])["書面の作成方法"] == notice
    assert notice in doc["html"]
    assert bool(doc["watermark"]) is draft
    reviewed = dict(actor=actor, expected_digest=doc["digest"], **selection)
    with pytest.raises(homecare_store.Conflict):
        plan_document.issue(db, REGISTRY, pid, actor=actor, use_draft=draft)
    for change in ({"plan_id": other["plan_id"]}, {"use_draft": not draft}, {"expected_version": 78},
                   {"expected_digest": None}):
        with pytest.raises(homecare_store.Conflict):
            plan_document.issue(db, REGISTRY, pid, **{**reviewed, **change})
    patient = homecare_records.create(db, "patient", {"name": "別の合成患者", "phone": "0"}, actor=actor, registry=REGISTRY)
    with pytest.raises(ValueError, match="not_found"):
        plan_document.issue(db, REGISTRY, patient["patient_id"], **reviewed)
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 0
    assert plan_document.issue(db, REGISTRY, pid, **reviewed)["digest"] == doc["digest"]
    scope = json.loads(db.execute("SELECT scope_json FROM output_events").fetchone()[0])
    assert scope == {"patient_id": pid, "plan_id": selected["plan_id"], "version": selected["version"]}
    # A new prescription changes the printout without touching the plan's version.
    import pharmacy_prescriptions
    pharmacy_prescriptions.create(db, {"patient_id": pid, "issued_on": "2026-11-02",
                                       "lines": [line("合成変更", days=14)]}, actor=actor)
    with pytest.raises(homecare_store.Conflict):
        plan_document.issue(db, REGISTRY, pid, **reviewed)
    assert db.execute("SELECT COUNT(*) FROM output_events").fetchone()[0] == 1
