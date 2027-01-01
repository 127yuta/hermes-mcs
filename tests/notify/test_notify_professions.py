"""Notification surfaces carry the office's own profession, not a pharmacy copy (#2001)."""
import pytest

from notify_testkit import led

import notify_assignment
import notify_profession_configuration
import notify_profession_contract
from notify_profession_contract import NotifyProfession

__all__ = ["led"]

PHARMACY = notify_profession_configuration.primary(None)
CLINIC = NotifyProfession(
    "clinic",
    office_default_qualification="clinic.physician",
    clinical_icon="🩺",
    clinical_label="診療所",
    clinical_full="診療所に関係する内容",
    request_addressee="医師",
)
NURSING = NotifyProfession(
    "nursing",
    office_default_qualification="nursing.nurse",
    clinical_icon="🩹",
    clinical_label="訪問看護",
    clinical_full="訪問看護に関係する内容",
    request_addressee="看護師",
)
UNKNOWN_OFFICE = NotifyProfession(
    "unknownoffice",
    office_default_qualification=None,
    clinical_icon="🏢",
    clinical_label="事業所",
    clinical_full="事業所に関係する内容",
    request_addressee="職員",
)


def _facts(**overrides):
    facts = {"events": [], "meds": [], "requests": [], "patient_context": [], "summary": ""}
    facts.update(overrides)
    return facts


def _row(**overrides):
    row = {"body_text": "", "organization": "外部の病院"}
    row.update(overrides)
    return row


def test_declaration_shape_validation():
    with pytest.raises(ValueError, match="malformed"):
        NotifyProfession("", office_default_qualification=None, clinical_icon="x",
                         clinical_label="x", clinical_full="x", request_addressee="x")
    with pytest.raises(ValueError, match="malformed"):
        notify_profession_contract.validate_modules([CLINIC, CLINIC])


def test_bundled_pharmacy_declaration_is_exactly_the_historical_display():
    """薬局単独の既存表示: key, icon, label, addressee は従来の固定値と一字も変わらない。"""
    assert PHARMACY.owner == "pharmacy"
    assert PHARMACY.office_default_qualification == "pharmacy.pharmacist"
    assert PHARMACY.clinical_icon == "💊" and PHARMACY.clinical_label == "薬局"
    assert PHARMACY.clinical_full == "薬局に関係する内容"
    assert PHARMACY.request_addressee == "薬剤師"
    assert notify_assignment.office_default_qualifications(None) == ("pharmacy.pharmacist",)


def test_unknown_module_list_fails_closed():
    with pytest.raises(ValueError, match="unknown_module"):
        notify_profession_configuration.modules_from_config({"homecare": {"modules": [" Mars "]}}.copy()
                                                            | {"homecare": {"modules": ["martian"]}})


def test_clinical_section_keys_follow_the_office_profession():
    """医師・看護・薬剤師・対象不明で同じ入力を比較: 自職種宛の依頼は自職種の区分に入り、
    医師宛てが薬局区分（pharmacyキー）に誤分類されない。薬局では従来どおり pharmacy。"""
    import notify_morning_brief
    from addressee import TargetWords
    def words(*ws):
        return TargetWords(tuple(ws), ())
    facts = _facts(requests=[{"to": "医師", "text": "次回の処方を確認してください"}])
    row = _row()
    physician_words = words("医師")
    for profession, tw in ((PHARMACY, words("薬剤師")), (CLINIC, physician_words),
                           (NURSING, words("看護師")), (UNKNOWN_OFFICE, words("職員"))):
        own_request = {"to": {PHARMACY: "薬剤師", CLINIC: "医師", NURSING: "看護師",
                              UNKNOWN_OFFICE: "職員"}[profession], "text": "確認願います"}
        section = notify_morning_brief.clinical_section(
            _facts(requests=[own_request]), row, (), "", tw, profession=profession)
        assert section == profession.owner
        assert section != "pharmacy" or profession is PHARMACY
    # a physician-addressed request under a physician office is never the pharmacy bucket
    section = notify_morning_brief.clinical_section(
        facts, row, (), "", physician_words, profession=CLINIC)
    assert section == "clinic"
    # medication topics are not hidden from non-pharmacy offices: they classify under the
    # office profession bucket rather than disappearing or mislabeled as pharmacy
    meds_facts = _facts(events=["prescription_inquiry"],
                        meds=[{"patient_id": 1, "drug": "合成薬", "current": True}])
    empty = TargetWords((), ())
    for profession in (PHARMACY, CLINIC, NURSING):
        section = notify_morning_brief.clinical_section(
            meds_facts, row, (), "", empty, profession=profession)
        assert section == profession.owner


def test_office_default_qualifications_come_from_declarations(monkeypatch):
    monkeypatch.setattr(notify_profession_configuration, "modules_from_config",
                        staticmethod(lambda cfg=None, modules=None: (CLINIC,)))
    assert notify_assignment.office_default_qualifications({}) == ("clinic.physician",)
    monkeypatch.setattr(notify_profession_configuration, "modules_from_config",
                        staticmethod(lambda cfg=None, modules=None: (UNKNOWN_OFFICE,)))
    # 未設定を全医師へ自動拡大しない: 宣言のない職種は未割当を誰にも広げない
    assert notify_assignment.office_default_qualifications({}) == ()
    monkeypatch.setattr(notify_profession_configuration, "modules_from_config",
                        staticmethod(lambda cfg=None, modules=None: (CLINIC, NURSING)))
    assert notify_assignment.office_default_qualifications({}) == ("clinic.physician", "nursing.nurse")


def _homecare_db(tmp_path, qualifications=("pharmacy.pharmacist",)):
    """A synthetic ledger whose staff rows carry raw qualification codes.

    The codes are inserted directly: the registry validates record writes against the
    bundled occupations, but the assignment query must follow whatever codes the rows
    carry — a synthetic occupation's composition never passes through the registry here.
    """
    import homecare_catalog
    import homecare_records
    import homecare_store
    registry = homecare_catalog.registry(["pharmacy"])
    hc = homecare_store.connect(tmp_path / "homecare.db", registry.modules)
    me = homecare_records.create(hc, "staff", {"name": "合成 職員"}, actor=None, registry=registry)
    with hc:
        for code in qualifications:
            hc.execute("INSERT INTO staff_qualifications(staff_id,code) VALUES(?,?)", (me["staff_id"], code))
    patient = homecare_records.create(hc, "patient", {"name": "合成 患者", "phone": "000-0000-0000"},
                                      actor=me["staff_id"], registry=registry)
    with hc:
        hc.execute("INSERT INTO patient_mcs_links(patient_id,project_id,action,actor_staff_id,at) VALUES(?,?,?,?,?)",
                   (patient["patient_id"], 1, "link", me["staff_id"], 1000))
    return hc, me, patient


def test_unassigned_default_follows_the_declared_qualification(tmp_path):
    """未担当の既定は職種宣言に閉じる: 医師の資格コードでは医師だけ、薬剤師では薬剤師だけ。"""
    hc, me, patient = _homecare_db(tmp_path, qualifications=("clinic.physician",))
    ids = notify_assignment.assignee_staff_ids(hc, 1, default_qualifications=("clinic.physician",))
    assert ids == [me["staff_id"]]
    # 薬局の既定ではこの医師は拾わない — 未設定を全医師へ自動拡大しないの裏側
    assert notify_assignment.assignee_staff_ids(hc, 1, default_qualifications=("pharmacy.pharmacist",)) == []
    # 宣言なし（空）は誰にも広げない — 判断不能時は未割当のまま残す
    assert notify_assignment.assignee_staff_ids(hc, 1, default_qualifications=()) == []
    hc.close()


def test_ended_assignment_stays_unassigned_under_any_default(tmp_path):
    """担当終了は未登録と分離される: 一度でも行があれば既定は効かずアクティブ行だけが数える。"""
    hc, me, patient = _homecare_db(tmp_path, qualifications=("clinic.physician",))
    with hc:
        hc.execute("INSERT INTO care_team(patient_id,staff_id,role,started_at,started_by,ended_at,ended_by) "
                   "VALUES(?,?,?,?,?,?,?)",
                   (patient["patient_id"], me["staff_id"], "clinic.physician", 1000, me["staff_id"],
                    2000, me["staff_id"]))
    assert notify_assignment.assignee_staff_ids(hc, 1, default_qualifications=("clinic.physician",)) == []
    hc.close()


def test_periodic_summary_display_follows_the_profession(led):
    """定期まとめの表示名は宣言に従う: 医師の事業所では 💊 薬局 ではなく宣言の表示になる。"""
    import notify_periodic_summary
    from notify_testkit import _patient
    _patient(led, 1, name="合成 太郎")
    record = {"slot": "2026-12-01T08:00:00", "until": 1764000000, "total": 1, "other": 0,
              "attachment_only": 0, "unfetched": 0, "own": "合成診療所",
              "entries": [{"section": "clinic", "project_id": 1, "message_id": 1,
                           "posted_at": 1764000000, "summary": "合成の依頼"}],
              "project_counts": {}, "deferred": [], "content_ids": [1],
              "section_displays": {"clinic": ["🩺", "診療所", "診療所に関係する内容"]}}
    text = notify_periodic_summary.render_text(led.db, record)
    assert "🩺 診療所 1" in text
    assert "💊 薬局" not in text
    # 薬局の記録（過去分を含む）は従来どおり 💊 薬局 — section_displays が無くても静的既定に落ちる
    record["entries"][0]["section"] = "pharmacy"
    record.pop("section_displays")
    text = notify_periodic_summary.render_text(led.db, record)
    assert "💊 薬局 1" in text


def _previsit_schedule(records):
    return {"project_id": 1, "records": list(records),
            "coverage": {"state": "observed", "fetch_state": "complete",
                         "truncated": False, "records_truncated": False,
                         "incomplete": 0, "deleted": 0, "invalid_source": 0, "oversize": 0}}


def _previsit_planned(role="pharmacist", role_text="薬剤師", day="2026-06-02"):
    return {"project_id": 1, "role": role, "role_text": role_text,
            "state": "planned", "event_day": day, "assertion_only": True,
            "message_id": 1, "content_hash": "a" * 64, "span": [0, len("合成予定")],
            "quote": "合成予定"}


def test_previsit_fallback_never_reuses_pharmacist_records_for_other_professions():
    """訪問前準備: 薬剤師の記録は診療の準備日に転用しない。医師の予定だけでは推定日は立たず
    （出典が揃わない＝送信しない側に倒れる）、薬剤師の予定だけが従来どおり推定日になる。"""
    import datetime

    import private_previsit
    physician_only = _previsit_schedule([_previsit_planned(role="physician", role_text="医師")])
    with pytest.raises(private_previsit.PrevisitError, match="schedule_unknown"):
        private_previsit._fallback_day(physician_only)
    # mixed records keep using the pharmacist's day only; a conflicting physician day never enters
    mixed = _previsit_schedule([_previsit_planned(day="2026-06-02"),
                                _previsit_planned(role="physician", role_text="医師", day="2026-06-03")])
    assert private_previsit._fallback_day(mixed) == datetime.date(2026, 6, 2)
    # the pharmacy composition's own day is unchanged
    pharmacy_only = _previsit_schedule([_previsit_planned()])
    assert private_previsit._fallback_day(pharmacy_only) == datetime.date(2026, 6, 2)
