"""#1344: 汎用交付文書台帳（core 共通基盤）と薬局連絡先文書の交付点検・渡し直し候補 — 完全合成。"""
from __future__ import annotations

from contextlib import closing
from datetime import date

import pytest

import homecare_api
import homecare_catalog
import homecare_delivered_documents as delivered_docs
from homecare_modules import DeliveredKind, Module, Registry
import homecare_records as records
import homecare_settings as settings
import homecare_store
import homecare_testkit
import homecare_visits as visits
import office_report
import pharmacy_api
import pharmacy_care_plans as care_plans
import pharmacy_cooperation as cooperation
import pharmacy_cooperation_templates as templates
import pharmacy_previsit as previsit
import pharmacy_requirements as requirements
import pharmacy_settings
import pharmacy_statistics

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


def _deliver(db, actor, patient, *, registry=REGISTRY, kind=pharmacy_settings.CONTACT_DOC_KIND, **fields):
    return homecare_api.write(db, "delivered-document.record", {
        "actor": actor, "values": {"patient_id": patient, "doc_kind": kind, "delivered_on": TODAY, **fields},
    }, registry=registry, allowed=None)["record"]


def _reverse(db, actor, delivery):
    homecare_api.write(db, "delivered-document.reverse", {"actor": actor, "id": delivery["delivery_id"]},
                       registry=REGISTRY, allowed=None)


def test_delivery_keeps_the_reviewed_version_when_the_template_changes(world):
    db, actor, patient, _ = world
    kind = pharmacy_settings.CONTACT_DOC_KIND
    reviewed = requirements.contact_document_status(db, REGISTRY, patient)["current_version"]
    result = _update_setting(db, actor, "pharmacy.contact_doc.emergency_notes", "合成の注意事項")
    assert result["updated"] == [{"key": "pharmacy.contact_doc.emergency_notes", "version": 1}]
    saved = _deliver(db, actor, patient, template_version=reviewed)
    assert saved["template_version"] == reviewed == 1
    state = delivered_docs.for_patient(db, REGISTRY, patient)["summary"][kind]
    assert state["redelivery_needed"] and state["current_version"] == 2
    assert state["latest"]["template_version"] == reviewed
    assert requirements.contact_document_status(db, REGISTRY, patient)["status"] == "redelivery_candidate"
    # 版を送らない旧クライアントは、従来どおり登録時の最新版を使う。
    assert _deliver(db, actor, patient)["template_version"] == 2
    assert not delivered_docs.redelivery_candidates(db, REGISTRY, kind)


@pytest.mark.parametrize("version", [0, -1, 2, 2**63, True, 1.0, "1"])
def test_new_versioned_deliveries_refuse_unknown_or_future_versions(world, version):
    db, actor, patient, _ = world
    with pytest.raises(records.InvalidFields) as rejected:
        _deliver(db, actor, patient, template_version=version)
    assert rejected.value.fields == ["template_version"]
    assert not db.execute("SELECT 1 FROM delivered_documents").fetchone()
    assert not db.execute("SELECT 1 FROM audit_events WHERE kind='delivered_document.record'").fetchone()


def test_unversioned_kind_and_disabled_history_keep_zero(world):
    db, actor, patient, _ = world
    kind = "nursing.guide"
    module = Module("nursing", "合成訪問看護", delivered_kinds={kind: DeliveredKind("合成の案内", methods=("hand", "mail", "other"))})
    enabled, disabled = Registry([module]), Registry([], bundled=[module])
    assert _deliver(db, actor, patient, registry=enabled, kind=kind)["template_version"] == 0
    saved = _deliver(db, actor, patient, registry=enabled, kind=kind, template_version=0)
    with pytest.raises(records.InvalidFields):
        _deliver(db, actor, patient, registry=enabled, kind=kind, template_version=1)
    with pytest.raises(ValueError, match="module_disabled"):
        _deliver(db, actor, patient, registry=disabled, kind=kind, template_version=0)
    history = delivered_docs.for_patient(db, disabled, patient)
    assert history["summary"] == {}
    assert len(history["items"]) == 2
    assert all(not item["enabled"] and item["template_version"] == 0 for item in history["items"])
    with homecare_store.transaction(db):
        reversal = delivered_docs.reverse_tx(db, enabled, saved["delivery_id"], actor=actor)
    assert reversal["template_version"] == 0


def test_declared_delivery_methods_limit_choices_defaults_writes_and_history(world):
    db, actor, patient, _ = world
    kind = "clinic.note"
    module = Module("clinic", "合成診療", delivered_kinds={
        kind: DeliveredKind("合成の診療連絡", methods=("mail", "hand")),
    })
    enabled, disabled = Registry([module]), Registry([], bundled=[module])

    projection = delivered_docs.for_patient(db, enabled, patient, doc_kind=kind)
    expected_methods = {"mail": "郵送", "hand": "手渡し"}
    assert projection["methods"] == expected_methods
    assert projection["kinds"][kind]["methods"] == expected_methods
    assert "bag" not in projection["methods"]

    with pytest.raises(records.InvalidFields) as rejected:
        _deliver(db, actor, patient, registry=enabled, kind=kind, method="bag")
    assert rejected.value.fields == ["method"]
    assert not db.execute("SELECT 1 FROM delivered_documents").fetchone()

    first = _deliver(db, actor, patient, registry=enabled, kind=kind)
    assert first["method"] == "mail"
    with homecare_store.transaction(db):
        delivered_docs.reverse_tx(db, enabled, first["delivery_id"], actor=actor)
    with pytest.raises(records.InvalidFields) as rejected_after_reversal:
        _deliver(db, actor, patient, registry=enabled, kind=kind, method="bag")
    assert rejected_after_reversal.value.fields == ["method"]
    replacement = _deliver(db, actor, patient, registry=enabled, kind=kind, method="hand")
    assert replacement["method"] == "hand"

    history = delivered_docs.for_patient(db, disabled, patient, doc_kind=kind)
    assert history["methods"] == {}
    assert history["kinds"] == {}
    assert [(row["method"], row["method_label"]) for row in history["items"]] == [
        ("hand", "手渡し"), ("mail", "郵送"),
    ]


@pytest.mark.parametrize("methods", [(), ("hand", "hand"), ("hand", "fax"), ("hand", ["mail"]), "hand", ["hand"], None])
def test_delivered_kind_requires_a_valid_ordered_method_declaration(methods):
    with pytest.raises(ValueError, match="malformed delivered kind"):
        DeliveredKind("合成の案内", methods=methods)


def test_delivered_kind_does_not_supplement_methods_when_undeclared():
    with pytest.raises(TypeError):
        DeliveredKind("合成の案内")


def test_contact_document_status_exposes_the_pharmacy_method_declaration(world):
    db, _, patient, _ = world
    status = requirements.contact_document_status(db, REGISTRY, patient)
    assert status["methods"] == {"hand": "手渡し", "bag": "薬袋に記載", "mail": "郵送", "other": "その他"}


def test_a_disabled_contact_document_exposes_no_current_method_choices(world):
    db, _, patient, _ = world
    pharmacy = homecare_catalog.AVAILABLE["pharmacy"]
    disabled = Registry([], bundled=[pharmacy])
    assert requirements.contact_document_status(db, disabled, patient)["methods"] == {}


@pytest.mark.parametrize("invalid", [
    {"default": 0}, {"default": True}, {"default": 11}, {"nullable": True}, {"min": 0},
    {"min": 2}, {"max": 2**63}, {"max": 1.5}, {"type": "str"},
])
def test_template_version_requires_a_positive_non_nullable_integer_setting(invalid):
    key = "nursing.guide.version"
    spec = {"label": "案内の版", "type": "int", "min": 1, "max": 10, "default": 1, **invalid}
    with pytest.raises(ValueError, match="template version"):
        Module("nursing", "合成訪問看護", settings={key: spec},
               delivered_kinds={"nursing.guide": DeliveredKind("合成の案内", methods=("hand", "mail", "other"), version_setting=key)})


def test_invalid_current_version_keeps_delivery_history_without_guessing_the_first_edition(world):
    db, actor, patient, other = world
    key = pharmacy_settings.CONTACT_DOC_VERSION_KEY
    assert requirements.contact_document_draft(db, REGISTRY)["template_version"] == 1
    assert previsit.sheet(db, patient)["contact_document"]["current_version"] == 1
    _update_setting(db, actor, key, 4)
    delivery = _deliver(db, actor, patient, template_version=4)

    for raw in ("200000", "false", '"4"', "not-json"):
        db.execute("UPDATE homecare_settings SET value_json=? WHERE key=?", (raw, key))
        report = requirements.check(db, REGISTRY, patient, TODAY[:7])
        doc = report["contact_document"]
        assert doc == previsit.sheet(db, patient)["contact_document"]
        assert doc["status"] == "version_unknown" and doc["level"] == "confirm"
        assert doc["current_version"] == requirements.contact_document_draft(db, REGISTRY)["template_version"] == 0
        assert (doc["delivery_id"], doc["delivered_on"], doc["delivered_version"]) == (delivery["delivery_id"], TODAY, 4)
        assert "版を確認できません" in doc["label"] and "第1版" not in doc["label"]
        assert {"code": "contact_doc_version_unknown", "level": "confirm", "label": doc["label"]} in report["items"]
        assert requirements.contact_document_status(db, REGISTRY, other)["status"] == "version_unknown"
        with pytest.raises(records.InvalidFields):
            _deliver(db, actor, patient)

    _update_setting(db, actor, key, 5, expected_version=1)
    repaired = requirements.contact_document_status(db, REGISTRY, patient)
    assert repaired["status"] == "redelivery_candidate" and repaired["delivered_version"] == 4


def test_repair_requires_a_new_version_even_after_a_reversal(world):
    db, actor, patient, _ = world
    key = pharmacy_settings.CONTACT_DOC_VERSION_KEY
    _update_setting(db, actor, key, 4)
    db.execute("UPDATE homecare_settings SET value_json='200000' WHERE key=?", (key,))
    assert settings.read(db, REGISTRY)["settings"][key]["invalid"]
    with pytest.raises(ValueError, match="invalid_fields"):
        _update_setting(db, actor, "core.office.phone", "000")
    with pytest.raises(ValueError, match="invalid_fields"):
        _update_setting(db, actor, key, 4, expected_version=1)
    # 設定の履歴より大きな旧交付記録。打ち消しても第7版は再利用できない。
    delivery_id = db.execute(
        "INSERT INTO delivered_documents(patient_id,doc_kind,template_version,delivered_on,actor,created_at) "
        "VALUES(?,?,7,?,?,0)", (patient, pharmacy_settings.CONTACT_DOC_KIND, TODAY, actor),
    ).lastrowid
    with homecare_store.transaction(db):
        delivered_docs.reverse_tx(db, REGISTRY, delivery_id, actor=actor)
    for proposed in (6, 7):
        with pytest.raises(ValueError, match="invalid_fields"):
            _update_setting(db, actor, key, proposed, expected_version=1)
    _update_setting(db, actor, key, 8, expected_version=1)
    changed = settings.history(db, REGISTRY)["items"][0]
    assert changed["before_invalid"] and changed["before"] == 200000 and changed["after"] == 8
    assert settings.value(db, REGISTRY, "core.office.phone") == ""
    assert _deliver(db, actor, patient)["template_version"] == 8


def test_past_delivery_at_limit_prevents_reset_after_corruption(world):
    db, actor, patient, _ = world
    key = pharmacy_settings.CONTACT_DOC_VERSION_KEY
    maximum = pharmacy_settings.SETTINGS[key]["max"]
    _update_setting(db, actor, key, maximum)
    _deliver(db, actor, patient)
    db.execute("UPDATE homecare_settings SET value_json='200000' WHERE key=?", (key,))
    with pytest.raises(ValueError, match="invalid_fields"):
        _update_setting(db, actor, key, maximum, expected_version=1)
    assert settings.read(db, REGISTRY)["settings"][key]["invalid"]


def test_office_name_on_draft_updates_enabled_document_only(world):
    db, actor, patient, _ = world
    _deliver(db, actor, patient)
    _update_setting(db, actor, "core.office.name", "合成事業所")
    draft = requirements.contact_document_draft(db, REGISTRY)
    assert draft["office_name"] == "合成事業所" and draft["template_version"] == 2
    assert requirements.contact_document_status(db, REGISTRY, patient)["status"] == "redelivery_candidate"
    _update_setting(db, actor, "core.office.name", "合成事業所B", expected_version=1,
                    registry=Registry([], bundled=homecare_catalog.AVAILABLE.values()))
    assert settings.value(db, REGISTRY, pharmacy_settings.CONTACT_DOC_VERSION_KEY) == 2


def test_explicit_template_version_advances_once_with_multiple_changed_fields(world):
    db, actor, _, _ = world
    key = pharmacy_settings.CONTACT_DOC_VERSION_KEY
    changes = [{"key": key, "value": 4, "expected_version": 0},
               {"key": "core.office.phone", "value": "000", "expected_version": 0},
               {"key": "pharmacy.contact_doc.emergency_notes", "value": "合成", "expected_version": 0}]
    result = homecare_api.write(db, "settings.update", {
        "actor": actor, "reason": "合成の版更新", "changes": changes,
    }, registry=REGISTRY, allowed=None)
    assert result["updated"] == [{"key": change["key"], "version": 1} for change in changes]
    assert settings.value(db, REGISTRY, key) == 4
    history = [row for row in settings.history(db, REGISTRY)["items"] if row["key"] == key]
    assert [(row["before"], row["after"]) for row in history] == [(1, 4)]
    with pytest.raises(homecare_store.Conflict, match="version_conflict"):
        _update_setting(db, actor, key, 5, expected_version=0)


@pytest.mark.parametrize("proposed", [1, 3, None])
def test_non_increasing_or_exhausted_version_rolls_back_the_entire_settings_update(world, proposed):
    db, actor, _, _ = world
    key = pharmacy_settings.CONTACT_DOC_VERSION_KEY
    maximum = pharmacy_settings.SETTINGS[key]["max"]
    _update_setting(db, actor, key, maximum if proposed is None else 3)
    before = settings.read(db, REGISTRY), settings.history(db, REGISTRY)
    changes = [{"key": "core.office.phone", "value": "000", "expected_version": 0}]
    if proposed is not None:
        changes.append({"key": key, "value": proposed, "expected_version": 1})
    with pytest.raises(ValueError, match="invalid_fields"):
        homecare_api.write(db, "settings.update", {
            "actor": actor, "reason": "合成の版更新", "changes": changes,
        }, registry=REGISTRY, allowed=None)
    assert (settings.read(db, REGISTRY), settings.history(db, REGISTRY)) == before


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
    _reverse(db, actor, saved)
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

    # 緊急文書の記録は計画書からだけ引き継ぐ。協力薬局の初回文書は別に残す。
    s1 = requirements.contact_document_status(db, REGISTRY, p1)
    s2 = requirements.contact_document_status(db, REGISTRY, p2)
    assert s1["status"] == "delivered" and s1["source"] == "care_plan" and s1["delivered_on"] == TODAY
    assert (s2["status"], s2["source"], s2["delivered_on"]) == ("missing", "", "")
    assert "contact_doc_missing" in [i["code"] for i in requirements.check(db, REGISTRY, p2, TODAY[:7])["items"]]

    # 協力薬局の連絡先で版が進んでも、初回文書だけの人は緊急文書の渡し直し候補にしない。
    _update_setting(db, actor, "pharmacy.cooperation.default_backup_pharmacy_phone", "093-000-1111")
    assert requirements.contact_document_status(db, REGISTRY, p1)["status"] == "redelivery_candidate"
    assert requirements.contact_document_status(db, REGISTRY, p2)["status"] == "missing"
    assert care_plans.of_patient(db, p1)[0]["emergency_doc_on"] == TODAY
    assert cooperation.enrollment_of(db, p2)["initial_document_delivered"] == 1
    assert cooperation.enrollment_of(db, p2)["initial_document_delivered_on"] == TODAY

    db.execute("UPDATE homecare_settings SET value_json='200000' WHERE key=?", (pharmacy_settings.CONTACT_DOC_VERSION_KEY,))
    historical = requirements.contact_document_status(db, REGISTRY, p1)
    assert historical["status"] == "version_unknown" and historical["source"] == "care_plan"
    assert historical["delivered_on"] == TODAY and historical["delivered_version"] == 0
    unknown = requirements.contact_document_status(db, REGISTRY, p2)
    assert unknown["status"] == "version_unknown" and unknown["source"] == ""
    assert unknown["delivered_on"] == "" and unknown["delivered_version"] is None


def _cooperation_progress(db, pid, *, recorded, ready):
    """初回文書の記録と登録の進捗を照合し、別枠の緊急文書を返す。"""
    detail = pharmacy_api.read(db, "cooperation/enrollment", {"patient": str(pid)}, registry=REGISTRY)
    assert detail["record"] == cooperation.enrollment_of(db, pid)
    doc = detail["contact_document"]
    assert doc == pharmacy_api.read(db, "care-plans", {"patient_id": str(pid)}, registry=REGISTRY)["contact_document"]
    assert doc == previsit.sheet(db, pid)["contact_document"]
    assert doc == requirements.check(db, REGISTRY, pid, TODAY[:7])["contact_document"]
    [row] = pharmacy_api.read(db, "cooperation/enrollments", {"status": "active"}, registry=REGISTRY)["items"]
    assert row["patient_id"] == pid
    assert bool(row["contact_document_recorded"]) is recorded
    assert bool(pharmacy_api.sheet(db, pid)["cooperation_enrollment"]["contact_document_recorded"]) is recorded
    assert pharmacy_statistics.office_counts(db)["coop_doc"] == int(not recorded)
    day = date.fromisoformat(TODAY)
    report = office_report.Report((day, day), "", 0)
    pharmacy_statistics.cooperation(report, db)
    current = {label: value for label, value, _ in report.sections["協力薬局・現在"]}
    assert current["契約・説明・文書が揃う登録"] == int(ready)
    assert current["登録のうち手続き完了率"] == (100 if ready else 0)
    return doc


def test_emergency_delivery_and_reversal_keep_cooperation_progress_consent_and_sharing_separate(world):
    db, actor, pid, other = world
    original = cooperation.save_enrollment(db, {"patient_id": pid, "status": "active", "contracted": True,
                                                "patient_explained": True, "professions_explained": True}, actor=actor)
    shared = templates.render(db, "plan_share", patient_id=pid)
    _deliver(db, actor, other)
    assert pharmacy_api.sheet(db, other)["cooperation_enrollment"] is None
    kind = "nursing.guide"
    other_module = Module("nursing", "合成訪問看護", delivered_kinds={kind: DeliveredKind("合成の案内", methods=("hand", "mail", "other"))})
    _deliver(db, actor, pid, registry=Registry([other_module]), kind=kind)
    assert _cooperation_progress(db, pid, recorded=False, ready=False)["status"] == "before_first_visit"
    _done_visit(db, actor, pid, TODAY)
    first = _deliver(db, actor, pid, method="bag", recipient="合成の家族")
    assert _cooperation_progress(db, pid, recorded=False, ready=False)["status"] == "delivered"
    assert cooperation.enrollment_of(db, pid) == original
    assert templates.render(db, "plan_share", patient_id=pid) == shared
    _update_setting(db, actor, "pharmacy.contact_doc.emergency_notes", "合成の注意事項")
    assert _cooperation_progress(db, pid, recorded=False, ready=False)["status"] == "redelivery_candidate"
    latest = _deliver(db, actor, pid)
    assert _cooperation_progress(db, pid, recorded=False, ready=False)["delivered_version"] == 2
    _reverse(db, actor, latest)
    assert _cooperation_progress(db, pid, recorded=False, ready=False)["delivery_id"] == first["delivery_id"]
    changed = cooperation.save_enrollment(db, {"patient_id": pid, "patient_explained": False,
                                               "initial_document_delivered_on": TODAY}, actor=actor,
                                          expected_version=original["version"])
    assert _cooperation_progress(db, pid, recorded=True, ready=False)["status"] == "redelivery_candidate"
    cooperation.save_enrollment(db, {"patient_id": pid, "patient_explained": True}, actor=actor,
                                expected_version=changed["version"])
    _reverse(db, actor, first)
    assert _cooperation_progress(db, pid, recorded=True, ready=True)["status"] == "missing"


def test_cooperation_respects_legacy_dates_before_and_after_delivery_ledger_upgrade(tmp_path):
    core = homecare_testkit.through(REGISTRY.modules[0], "delivered_documents", tmp_path / "core", before=True)
    path = tmp_path / "homecare.db"
    with closing(homecare_store.connect(path, [core, REGISTRY.modules[1]])) as db:
        actor, pid = homecare_testkit.staff_and_patient(db)
        row = cooperation.save_enrollment(db, {"patient_id": pid, "status": "active", "contracted": True,
                                               "patient_explained": True, "professions_explained": True}, actor=actor)
        # Older records may only have the flag or only the date. Reading either must not normalize it.
        db.execute("UPDATE pharmacy_cooperation_enrollments SET initial_document_delivered=1")
        assert _cooperation_progress(db, pid, recorded=True, ready=True)["status"] == "before_first_visit"
        db.execute("UPDATE pharmacy_cooperation_enrollments SET initial_document_delivered=0,"
                   "initial_document_delivered_on='2025-02-01'")
        assert _cooperation_progress(db, pid, recorded=True, ready=True)["delivered_on"] == ""
        assert cooperation.enrollment_of(db, pid) == {**row, "initial_document_delivered_on": "2025-02-01"}
        db.execute("UPDATE pharmacy_cooperation_enrollments SET initial_document_delivered_on=NULL")
        with homecare_store.transaction(db):
            care_plans.create_tx(db, {"patient_id": pid, "emergency_doc_on": "2025-02-02"}, actor=actor)
        assert _cooperation_progress(db, pid, recorded=False, ready=False)["source"] == "care_plan"
        db.execute("UPDATE pharmacy_cooperation_enrollments SET initial_document_delivered_on='2025-02-03'")
        original = {**row, "initial_document_delivered_on": "2025-02-03"}
        before = _cooperation_progress(db, pid, recorded=True, ready=True)
        assert (before["source"], before["delivered_on"]) == ("care_plan", "2025-02-02")
    with closing(homecare_store.connect(path, REGISTRY.modules)) as db:
        assert _cooperation_progress(db, pid, recorded=True, ready=True) == before
        delivery = _deliver(db, actor, pid, delivered_on="2025-02-01")
        assert _cooperation_progress(db, pid, recorded=True, ready=True)["delivered_on"] == "2025-02-01"
        _reverse(db, actor, delivery)
        assert _cooperation_progress(db, pid, recorded=True, ready=True) == before
        assert cooperation.enrollment_of(db, pid) == original
        assert care_plans.of_patient(db, pid)[0]["emergency_doc_on"] == "2025-02-02"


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
                methods=("hand", "mail", "other"),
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
