"""#1344: 汎用交付文書台帳（core 共通基盤）と薬局連絡先文書の交付点検・渡し直し候補 — 完全合成。"""
from __future__ import annotations

import pytest

import homecare_api
import homecare_catalog
import homecare_delivered_documents as delivered_docs
from homecare_modules import DeliveredKind, Module, Registry
import homecare_records as records
import homecare_settings as settings
import homecare_store
import homecare_visits as visits
import pharmacy_api
import pharmacy_care_plans as care_plans
import pharmacy_cooperation as cooperation
import pharmacy_previsit as previsit
import pharmacy_requirements as requirements
import pharmacy_settings

REGISTRY = homecare_catalog.registry(["pharmacy"])
TODAY = visits.site_today()


@pytest.fixture
def world(db):
    actor = records.create(db, "staff", {"name": "合成 薬剤師", "qualifications": ["pharmacy.pharmacist"], "admin": True},
                           actor=None, registry=REGISTRY)["staff_id"]
    p1 = records.create(db, "patient", {"name": "合成 患者A", "phone": "0", "address": "合成市1-1"},
                        actor=actor, registry=REGISTRY)["patient_id"]
    p2 = records.create(db, "patient", {"name": "合成 患者B", "phone": "0", "address": "合成市2-2"},
                        actor=actor, registry=REGISTRY)["patient_id"]
    return db, actor, p1, p2


def _done_visit(db, actor, pid, day):
    v = visits.create(db, REGISTRY, {"patient_id": pid, "staff_id": actor, "visit_date": day,
                                     "kind": "pharmacy.home_visit"}, actor=actor)
    visits.update(db, REGISTRY, v["visit_id"], {"status": "done"}, expected_version=v["version"], actor=actor)


def _update_setting(db, actor, key, value, *, expected_version=0, registry=REGISTRY):
    with homecare_store.transaction(db):
        return settings.update_tx(
            db, registry, actor,
            [{"key": key, "value": value, "expected_version": expected_version}],
            reason="合成テスト", admin=True, resident=True,
        )


def test_before_first_visit_and_missing_after_visit_and_delivery_clears(world):
    db, actor, p1, _ = world
    # 初回訪問前は「初回の訪問で渡します」
    before = requirements.check(db, REGISTRY, p1, TODAY[:7])
    assert before["contact_document"]["status"] == "before_first_visit"
    assert before["contact_document"]["label"] == "初回の訪問で渡します"
    assert "contact_doc_before_first_visit" in [i["code"] for i in before["items"]]
    assert previsit.sheet(db, p1)["contact_document"]["status"] == "before_first_visit"

    # 訪問実施後は確定を止めず「連絡先の文書を渡した記録が見つかりません」
    _done_visit(db, actor, p1, TODAY)
    after_visit = requirements.check(db, REGISTRY, p1, TODAY[:7])
    assert after_visit["contact_document"]["status"] == "missing"
    assert after_visit["contact_document"]["label"] == "連絡先の文書を渡した記録が見つかりません"
    assert "contact_doc_missing" in [i["code"] for i in after_visit["items"]]
    assert previsit.sheet(db, p1)["contact_document"]["status"] == "missing"

    # 共通交付台帳へ薬袋記載で交付を記録すると未交付が消える
    saved = homecare_api.write(db, "delivered-document.record", {
        "actor": actor,
        "values": {
            "patient_id": p1,
            "doc_kind": pharmacy_settings.CONTACT_DOC_KIND,
            "delivered_on": TODAY,
            "method": "bag",
            "recipient": "合成 家族",
            "note": "薬袋へ記載し説明",
        },
    }, registry=REGISTRY, allowed=None)["record"]
    assert saved["template_version"] == 1
    assert saved["method"] == "bag"

    cleared = requirements.check(db, REGISTRY, p1, TODAY[:7])
    assert cleared["contact_document"]["status"] == "delivered"
    assert all(not i["code"].startswith("contact_doc_") for i in cleared["items"])
    assert previsit.sheet(db, p1)["contact_document"]["status"] == "delivered"

    # 打ち消すと再び未交付に戻る
    homecare_api.write(db, "delivered-document.reverse", {"actor": actor, "id": saved["delivery_id"]},
                       registry=REGISTRY, allowed=None)
    reverted = requirements.check(db, REGISTRY, p1, TODAY[:7])
    assert reverted["contact_document"]["status"] == "missing"


def test_contact_setting_change_bumps_version_and_extracts_only_outdated_patients(world):
    db, actor, p1, p2 = world
    _done_visit(db, actor, p1, TODAY)
    _done_visit(db, actor, p2, TODAY)

    # p1 のみ第1版で交付済み、p2 は未交付
    homecare_api.write(db, "delivered-document.record", {
        "actor": actor,
        "values": {"patient_id": p1, "doc_kind": pharmacy_settings.CONTACT_DOC_KIND, "delivered_on": TODAY, "method": "hand"},
    }, registry=REGISTRY, allowed=None)

    # 事業所の緊急連絡先番号を変更すると自動で版が 2 に進む
    _update_setting(db, actor, "pharmacy.contact_doc.office_phone", "090-0000-0000")
    assert delivered_docs.current_template_version(db, REGISTRY, pharmacy_settings.CONTACT_DOC_KIND) == 2

    # 同じ値で再保存しても版は増えない
    _update_setting(db, actor, "pharmacy.contact_doc.office_phone", "090-0000-0000", expected_version=1)
    assert delivered_docs.current_template_version(db, REGISTRY, pharmacy_settings.CONTACT_DOC_KIND) == 2

    # 渡し直し候補には旧版で渡した p1 のみが出、未交付の p2 は出ない
    redelivery = homecare_api.read(db, "delivered-documents.redelivery",
                                   {"doc_kind": pharmacy_settings.CONTACT_DOC_KIND}, registry=REGISTRY, allowed=None)
    assert redelivery["current_version"] == 2
    assert [row["patient_id"] for row in redelivery["items"]] == [p1]
    assert redelivery["items"][0]["delivered_version"] == 1

    # 算定要件補助でも p1 は渡し直し候補、p2 は未交付
    c1 = requirements.check(db, REGISTRY, p1, TODAY[:7])
    c2 = requirements.check(db, REGISTRY, p2, TODAY[:7])
    assert c1["contact_document"]["status"] == "redelivery_candidate"
    assert "contact_doc_redelivery" in [i["code"] for i in c1["items"]]
    assert c2["contact_document"]["status"] == "missing"

    # p1 へ第2版で再交付を記録すると渡し直し候補から消える
    homecare_api.write(db, "delivered-document.record", {
        "actor": actor,
        "values": {"patient_id": p1, "doc_kind": pharmacy_settings.CONTACT_DOC_KIND, "delivered_on": TODAY, "method": "hand"},
    }, registry=REGISTRY, allowed=None)
    redelivery_after = homecare_api.read(db, "delivered-documents.redelivery",
                                         {"doc_kind": pharmacy_settings.CONTACT_DOC_KIND}, registry=REGISTRY, allowed=None)
    assert redelivery_after["items"] == []
    assert requirements.check(db, REGISTRY, p1, TODAY[:7])["contact_document"]["status"] == "delivered"

    # 下書きは事業所の連絡先と協力薬局情報のみ（個人名・個人番号なし）
    draft = pharmacy_api.read(db, "contact-document-draft", {}, registry=REGISTRY)["draft"]
    assert draft["office_phone"] == "090-0000-0000"
    assert draft["template_version"] == 2
    assert "staff" not in draft


def test_legacy_columns_compatibility_without_data_loss(world):
    db, actor, p1, p2 = world
    _done_visit(db, actor, p1, TODAY)
    _done_visit(db, actor, p2, TODAY)

    # 旧列1: 薬学的管理指導計画書の emergency_doc_on
    with homecare_store.transaction(db):
        care_plans.create_tx(db, {"patient_id": p1, "emergency_doc_on": TODAY}, actor=actor)
    # 旧列2: 在宅協力薬局の initial_document_delivered
    cooperation.save_enrollment(db, {"patient_id": p2, "status": "active",
                                     "initial_document_delivered": True,
                                     "initial_document_delivered_on": TODAY}, actor=actor)

    # 初期版(1)のままなら旧列を引き継いで交付済み扱い
    s1 = requirements.contact_document_status(db, REGISTRY, p1)
    s2 = requirements.contact_document_status(db, REGISTRY, p2)
    assert s1["status"] == "delivered" and s1["source"] == "care_plan" and s1["delivered_on"] == TODAY
    assert s2["status"] == "delivered" and s2["source"] == "cooperation" and s2["delivered_on"] == TODAY

    # 協力薬局連絡先を変更して版が2に進むと旧列の2人も渡し直し候補になり、旧列の値も消えない
    _update_setting(db, actor, "pharmacy.cooperation.default_backup_pharmacy_phone", "093-000-1111")
    assert requirements.contact_document_status(db, REGISTRY, p1)["status"] == "redelivery_candidate"
    assert requirements.contact_document_status(db, REGISTRY, p2)["status"] == "redelivery_candidate"
    assert care_plans.of_patient(db, p1)[0]["emergency_doc_on"] == TODAY
    assert cooperation.enrollment_of(db, p2)["initial_document_delivered"] == 1


def test_second_occupation_module_uses_same_delivered_documents_ledger(db):
    """合成の第2職種 nursing が同じコア交付台帳・自動版管理・渡し直し候補抽出をそのまま使えること。"""
    nursing = Module(
        "nursing", "合成訪問看護",
        settings={
            "nursing.contact_doc.phone": {"label": "看護緊急連絡先", "type": "str", "default": "", "admin_only": True},
            "nursing.contact_doc.version": {"label": "看護連絡先版", "type": "int", "default": 1, "min": 1, "max": 10000, "admin_only": True},
        },
        delivered_kinds={
            "nursing.emergency_contact_doc": DeliveredKind(
                "訪問看護緊急連絡先文書",
                version_setting="nursing.contact_doc.version",
                version_triggers=("nursing.contact_doc.phone",),
            ),
        },
    )
    reg = Registry([nursing])
    actor = records.create(db, "staff", {"name": "合成 管理者", "admin": True}, actor=None, registry=reg)["staff_id"]
    pid = records.create(db, "patient", {"name": "合成 利用者", "phone": "0"}, actor=actor, registry=reg)["patient_id"]

    rec = homecare_api.write(db, "delivered-document.record", {
        "actor": actor,
        "values": {"patient_id": pid, "doc_kind": "nursing.emergency_contact_doc", "delivered_on": TODAY, "method": "hand"},
    }, registry=reg, allowed=None)["record"]
    assert rec["template_version"] == 1

    _update_setting(db, actor, "nursing.contact_doc.phone", "080-1111-2222", registry=reg)
    assert delivered_docs.current_template_version(db, reg, "nursing.emergency_contact_doc") == 2

    cands = homecare_api.read(db, "delivered-documents.redelivery",
                              {"doc_kind": "nursing.emergency_contact_doc"}, registry=reg, allowed=None)["items"]
    assert [row["patient_id"] for row in cands] == [pid]
    assert cands[0]["delivered_version"] == 1 and cands[0]["current_version"] == 2
