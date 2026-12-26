"""The pharmacy module's declaration: qualification, roles, visit kinds, settings, migrations, routes and statistics."""
from __future__ import annotations

from pathlib import Path

from homecare_modules import Module, Role, SystemActor
import pharmacy_api
import pharmacy_care_plans
import pharmacy_episodes
import pharmacy_inquiries
import pharmacy_prescriptions
import pharmacy_read_session
import pharmacy_records_reports
import pharmacy_settings
import pharmacy_statistics
import pharmacy_tables
import pharmacy_visit_report

TASKS = {"pharmacy.task.collection": "集金のみ", "pharmacy.task.contract": "契約",
         "pharmacy.task.correction": "過誤対応", "pharmacy.task.shortage": "不足薬対応"}

MODULE = Module(
    "pharmacy", "薬局",
    migrations=Path(__file__).resolve().parent / "migrations",
    qualifications={"pharmacy.pharmacist": "薬剤師"},
    roles={"pharmacy.primary_pharmacist": Role("担当薬剤師", ("pharmacy.pharmacist",))},
    # The kinds of the fee schedule, insurance-neutral; points and units are read off the insurance tables, never coded.
    visit_kinds={"pharmacy.home_visit": "定期の訪問", "pharmacy.emergency_visit": "緊急の訪問",
                 "pharmacy.physician_joint": "訪問診療同行（医師と同時の訪問）", "pharmacy.emergency_joint": "緊急時等の共同指導",
                 "pharmacy.multi_staff": "複数名での訪問", "pharmacy.transition_initial": "在宅移行の初期",
                 "pharmacy.online": "情報通信機器での指導", "pharmacy.leftover_check": "残薬の確認の訪問",
                 "pharmacy.delivery": "配薬のみ", **TASKS,
                 "pharmacy.task.bereavement": "集金のみ（ご逝去後）"},
    urgent_kinds=("pharmacy.emergency_visit", "pharmacy.emergency_joint"),
    regular_kinds=("pharmacy.home_visit",),
    # Every care visit but a bare delivery is expected to leave a visit record; errands (TASKS) never are.
    record_kinds=("pharmacy.home_visit", "pharmacy.emergency_visit", "pharmacy.physician_joint",
                  "pharmacy.emergency_joint", "pharmacy.multi_staff", "pharmacy.transition_initial",
                  "pharmacy.online", "pharmacy.leftover_check"),
    # Declared ahead of what produces them: the notice rules (#627) and the outlook dates (#625).
    notices={"pharmacy.rx_overdue": {"label": "見込み日を過ぎて処方の記録がない", "priority": "high"},
             "pharmacy.runout_before_visit": {"label": "次の訪問より前に薬が切れる見込み", "priority": "high"},
             "pharmacy.rx_without_visit": {"label": "処方のあとの訪問の予定がない", "priority": "high"}},
    outlook_kinds={"pharmacy.rx_expected": "次回処方の見込み", "pharmacy.runout": "薬が切れる見込み",
                   "pharmacy.rx_last": "直近の処方"},
    visit_purposes={
        "pharmacy.purpose.routine": "定期の確認（服薬・残薬・保管・体調）",
        "pharmacy.purpose.rx_change": "処方変更後の確認",
        "pharmacy.purpose.leftover": "残薬の確認と調整",
        "pharmacy.purpose.set": "薬のセット・配置",
        "pharmacy.purpose.adherence": "服薬支援の見直し",
        "pharmacy.purpose.condition": "体調の変化・副作用の確認",
        "pharmacy.purpose.discharge": "退院後・在宅への移行の確認",
        "pharmacy.purpose.narcotics": "麻薬の確認",
        "pharmacy.purpose.injection": "注射薬・輸液・医療材料の確認",
        "pharmacy.purpose.request": "ほかの職種からの依頼への対応",
    },
    manual_destinations=("pharmacy.task.bereavement",),
    # 緊急の訪問は月・週の回数に入らない: 点数表で回数の決まりは定期の訪問にだけ掛かる（#790 の完了条件）。
    visit_counting={"pharmacy.monthly": ("pharmacy.home_visit", "pharmacy.physician_joint",
                                         "pharmacy.multi_staff", "pharmacy.transition_initial", "pharmacy.online",
                                         "pharmacy.leftover_check"),
                    "pharmacy.weekly": ("pharmacy.home_visit",)},
    week_first_day=6,  # 調剤報酬の「週」は日曜〜土曜（保医発0305第6号 別添3 通則9。令和8年度）
    event_kinds={"pharmacy.counter_shift": "店内の調剤当番", **TASKS, "pharmacy.task.collection": "集金"},
    unavailable_events=("pharmacy.counter_shift", *TASKS),
    importers={"pharmacy.cooperation_import": "在宅協力薬局のMCS取込"},
    system_actors={"pharmacy.cooperation_import": SystemActor(
        "在宅協力薬局のMCS取込", ("pharmacy.cooperation.",))},
    # 訪問薬剤管理 done is a pharmacist's clinical record; clerks plan it, enter prescriptions and deliver.
    # Staff may handle collection, contract and delivery. Clinical follow-up requires a pharmacist.
    done_requires={kind: ("pharmacy.pharmacist",) for kind in
                   ("pharmacy.home_visit", "pharmacy.emergency_visit", "pharmacy.emergency_joint", "pharmacy.physician_joint",
                    "pharmacy.multi_staff", "pharmacy.transition_initial", "pharmacy.online", "pharmacy.leftover_check",
                    "pharmacy.task.correction", "pharmacy.task.shortage")},
    report_words=("薬剤師", "薬", "配薬", "服薬"),
    tables=pharmacy_tables.TABLES,
    transitions={"pharmacy.prescription": pharmacy_prescriptions.TRANSITIONS,
                 "pharmacy.inquiry": pharmacy_inquiries.TRANSITIONS,
                 "pharmacy.visit_record": pharmacy_records_reports.TRANSITIONS,
                 "pharmacy.report": pharmacy_records_reports.TRANSITIONS,
                 "pharmacy.care_plan": pharmacy_care_plans.TRANSITIONS,
                 "pharmacy.episode": pharmacy_episodes.EPISODE_TRANSITIONS,
                 "pharmacy.work_item": pharmacy_episodes.WORK_ITEM_TRANSITIONS},
    code_labels={"pharmacy.prescription.void_kind": pharmacy_prescriptions.VOID_KINDS},
    settings=pharmacy_settings.SETTINGS,
    # The browser sees these codes as they have always been spelled (#1025).
    errors=frozenset({"residual_duplicate", "residual_recounted", "order_exists", "same_person_audit", "audit_incomplete",
                      "prescription_voided", "not_voided", "pharmacist_required", "copy_not_allowed",
                      "coverage_overlap", "source_merged", "episode_exists", "invalid_visit_kind", "visit_not_planned",
                      "billing_on_hold", "visit_settled", "bad_transition", "episode_closed",
                      "supply_adjustment_exists", "already_cancelled", "visit_not_done", "drug_already_linked",
                      "cause_already_linked", "office_profile_missing", "report_form_disabled",
                      "report_form_replaced", *pharmacy_read_session.ERRORS}),
    # The finding kinds pharmacy_checks writes; stored by these strings, so they keep the ``pharmacy_`` spelling (#1025).
    check_rules={"pharmacy_weekly_limit": "週の訪問回数が目安を超過", "pharmacy_no_coverage": "保険の別が未登録",
                 "pharmacy_spacing_medical_weekly": "訪問の間隔を確認（医療）",
                 "pharmacy_spacing_care_six_days": "訪問の間隔を確認（介護）",
                 "pharmacy_spacing_six_days": "訪問の間隔を確認",
                 "pharmacy_spacing_exception": "例外対象者の週の回数を確認"},
    documents=(pharmacy_visit_report.SCHEMA,),
    document_open_settings={pharmacy_visit_report.KIND: pharmacy_settings.DOCUMENT_FORM},
    drafters={pharmacy_visit_report.KIND: "訪問の報告書"},
    api=pharmacy_api,
    statistics=pharmacy_statistics)
