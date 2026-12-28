"""体制基準に関わる年間実績の集計と基準並列表示（#1346）。

台帳から数えた件数と、適用開始日つきの基準の数字・差を並べて返す。
算定や届出の可否は断定せず、レセコンの実績と差が出得る「目安」として扱う。
職員ごとの数は出さない。台帳に記録の種類がない項目は 0 回にせず「台帳に記録がありません」とする。
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

from homecare_facilities import RESIDENT_ON_VISIT
import homecare_records as records
from homecare_visits import site_today
from pharmacy_staff import PHARMACIST
from snapshot_access import table_exists

# 訪問薬剤管理指導の実績に数える訪問種別（配薬のみ・集金等の用件・中止・予定は除外）。
COUNTED_VISIT_KINDS = (
    "pharmacy.home_visit",
    "pharmacy.emergency_visit",
    "pharmacy.physician_joint",
    "pharmacy.emergency_joint",
    "pharmacy.multi_staff",
    "pharmacy.transition_initial",
    "pharmacy.online",
    "pharmacy.leftover_check",
)

# 地域包括ケアに関する会議の種別（patient_meetings）。
REGIONAL_MEETING_KINDS = ("core.discharge_conference", "core.care_team_meeting")

DISCLAIMER = (
    "台帳の記録から数えた目安です。レセコンの算定回数と差が出ることがあります。"
    "届出や算定の可否は事業所が確認します。"
)


@dataclass(frozen=True)
class StandardCriterion:
    """適用開始日つきの体制基準の定義。改定で定義が変わっても過去年度を当時の定義で再集計できる。"""
    code: str
    group: str
    group_label: str
    label: str
    since: str | None
    threshold: int
    unit: str
    record_kind: str
    record_kind_label: str
    source: str
    note: str = ""
    min_ratio_percent: float | None = None
    same_day_rule: str = "per_visit"  # "per_visit" or "per_patient_day"
    tracked: bool = True
    planned_effective_on: str | None = None


# 適用開始日つきの基準表。同一 (group, code) で複数時期の定義を持つ場合、期間終了日時点で最新の行を選ぶ。
CRITERIA: tuple[StandardCriterion, ...] = (
    # ---- 在宅薬学総合体制加算1 ----
    StandardCriterion(
        code="homecare_visits",
        group="homecare_system_1",
        group_label="在宅薬学総合体制加算1（目安）",
        label="訪問薬剤管理指導の実績（年）",
        since=None,
        threshold=24,
        unit="回",
        record_kind="homecare_visits",
        record_kind_label="実施済みの薬局訪問（中止・配薬のみ・用件を除外）",
        source="令和6年度調剤報酬改定（参考値・告示通知の原文は要確認）",
        note="同日に複数回の実施記録がある場合は1訪問ごとに数え、同日重複件数を併記します。",
    ),
    StandardCriterion(
        code="homecare_visits",
        group="homecare_system_1",
        group_label="在宅薬学総合体制加算1（目安）",
        label="訪問薬剤管理指導の実績（年）",
        since="2026-06-01",
        threshold=48,
        unit="回",
        record_kind="homecare_visits",
        record_kind_label="実施済みの薬局訪問（中止・配薬のみ・用件を除外）",
        source="令和8年度診療報酬改定の概要【調剤】（概要確認・告示通知の原文は要確認）",
        note="同日に複数回の実施記録がある場合は1訪問ごとに数え、同日重複件数を併記します。",
    ),
    # ---- 在宅薬学総合体制加算2 ----
    StandardCriterion(
        code="single_building_240",
        group="homecare_system_2",
        group_label="在宅薬学総合体制加算2（目安）",
        label="個人宅等への訪問実績（基準A：240回以上かつ20%以上）",
        since="2026-06-01",
        threshold=240,
        unit="回",
        min_ratio_percent=20.0,
        record_kind="single_building_visits",
        record_kind_label="施設入居登録なし・同一建物確認なしの患者への実施済み薬局訪問",
        source="令和8年度診療報酬改定の概要【調剤】（概要確認・告示通知の原文は要確認）",
        note="個人宅等の厳密な範囲は告示・通知の原文で確認してください。分母は期間内の全薬局訪問件数です。",
    ),
    StandardCriterion(
        code="single_building_480",
        group="homecare_system_2",
        group_label="在宅薬学総合体制加算2（目安）",
        label="個人宅等への訪問実績（基準B：480回以上かつ10%以上）",
        since="2026-06-01",
        threshold=480,
        unit="回",
        min_ratio_percent=10.0,
        record_kind="single_building_visits",
        record_kind_label="施設入居登録なし・同一建物確認なしの患者への実施済み薬局訪問",
        source="令和8年度診療報酬改定の概要【調剤】（概要確認・告示通知の原文は要確認）",
        note="基準A（240回・20%）または基準B（480回・10%）の目安です。",
    ),
    StandardCriterion(
        code="narcotic_guidance",
        group="homecare_system_2",
        group_label="在宅薬学総合体制加算2（目安）",
        label="医療用麻薬の指導実績（年）",
        since="2026-06-01",
        threshold=10,
        unit="回",
        record_kind="narcotic_guidance",
        record_kind_label="台帳に記録の種類なし",
        source="令和8年度診療報酬改定の概要【調剤】（概要確認・告示通知の原文は要確認）",
        note="算定加算ごとの記録は台帳にないため、レセコンで確認してください。",
        tracked=False,
    ),
    StandardCriterion(
        code="sterile_prep",
        group="homecare_system_2",
        group_label="在宅薬学総合体制加算2（目安）",
        label="無菌製剤処理加算の実績（年）",
        since="2026-06-01",
        threshold=1,
        unit="回",
        record_kind="sterile_prep",
        record_kind_label="台帳に記録の種類なし",
        source="令和8年度診療報酬改定の概要【調剤】（概要確認・告示通知の原文は要確認）",
        note="算定加算ごとの記録は台帳にないため、レセコンで確認してください。",
        tracked=False,
    ),
    StandardCriterion(
        code="pediatric_guidance",
        group="homecare_system_2",
        group_label="在宅薬学総合体制加算2（目安）",
        label="小児（小児特定加算・乳幼児加算の合計）の実績（年）",
        since="2026-06-01",
        threshold=6,
        unit="回",
        record_kind="pediatric_guidance",
        record_kind_label="台帳に記録の種類なし",
        source="令和8年度診療報酬改定の概要【調剤】（概要確認・告示通知の原文は要確認）",
        note="算定加算ごとの記録は台帳にないため、レセコンで確認してください。",
        tracked=False,
    ),
    # ---- 地域連携薬局（目安基準・令和9年5月20日施行） ----
    StandardCriterion(
        code="regional_meetings",
        group="regional_cooperation",
        group_label="地域連携薬局の目安基準",
        label="地域包括ケアに関する会議への参加（出欠未定を含む。薬剤師の資格は現在の登録を参照）",
        since=None,
        planned_effective_on="2027-05-20",
        threshold=3,
        unit="回",
        record_kind="regional_meetings",
        record_kind_label="退院前カンファレンス・サービス担当者会議",
        source="医薬発0630第1号（令和9年5月20日施行・都道府県知事が定める回数以上の但し書きあり）",
        note="会議当時の資格は未確認です。都道府県の運用および対象会議の範囲を確認してください。",
    ),
    StandardCriterion(
        code="reports_and_contacts",
        group="regional_cooperation",
        group_label="地域連携薬局の目安基準",
        label="医療機関等への報告・連絡の実績（年）",
        since=None,
        planned_effective_on="2027-05-20",
        threshold=60,
        unit="回",
        record_kind="reports_and_contacts",
        record_kind_label="確定・提供済みの医師報告書・ケアマネ情報提供書",
        source="医薬発0630第1号（令和9年5月20日施行・都道府県知事が定める回数以上の但し書きあり）",
        note="入院・退院時や居宅療養者の情報提供の範囲は通知と都道府県の運用を確認してください。",
    ),
    StandardCriterion(
        code="regional_homecare_visits",
        group="regional_cooperation",
        group_label="地域連携薬局の目安基準",
        label="居宅等での調剤・指導の実績（年）",
        since=None,
        planned_effective_on="2027-05-20",
        threshold=48,
        unit="回",
        record_kind="homecare_visits",
        record_kind_label="実施済みの薬局訪問（中止・配薬のみ・用件を除外）",
        source="医薬発0630第1号（令和9年5月20日施行・都道府県知事が定める回数以上の但し書きあり）",
        note="同日に複数回の実施記録がある場合は1訪問ごとに数え、同日重複件数を併記します。",
    ),
    StandardCriterion(
        code="inter_pharmacy_supply",
        group="regional_cooperation",
        group_label="地域連携薬局の目安基準",
        label="地域のほかの薬局への医薬品の提供（年）",
        since=None,
        planned_effective_on="2027-05-20",
        threshold=24,
        unit="回",
        record_kind="inter_pharmacy_supply",
        record_kind_label="台帳に記録の種類なし",
        source="医薬発0630第1号（令和9年5月20日施行・都道府県知事が定める回数以上の但し書きあり）",
        note="他薬局への医薬品提供の記録は台帳にないため、自局の記録で確認してください。",
        tracked=False,
    ),
)


def default_period(end_date: str | None = None) -> tuple[str, str]:
    """12-month window ending on ``end_date`` (inclusive)."""
    end = date.fromisoformat(end_date) if end_date else date.fromisoformat(site_today())
    # ちょうど12か月前（例: 2027-03-31 -> 2026-04-01）
    prev_year = end.year - 1
    prev_day = min(end.day, calendar.monthrange(prev_year, end.month)[1])
    start = date(prev_year, end.month, prev_day) + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def applicable_criteria(as_of: str) -> list[StandardCriterion]:
    """Select the effective criterion row for each ``(group, code)`` on ``as_of``."""
    chosen: dict[tuple[str, str], StandardCriterion] = {}
    order: list[tuple[str, str]] = []
    for item in CRITERIA:
        if item.since is not None and item.since > as_of:
            continue
        key = (item.group, item.code)
        if key not in chosen:
            order.append(key)
            chosen[key] = item
        elif (item.since or "") >= (chosen[key].since or ""):
            chosen[key] = item
    return [chosen[key] for key in order]


def _same_building_confirmed_patients(db) -> set[int]:
    """Active patients confirmed to share a building with at least one other active patient."""
    if not table_exists(db, "pharmacy_building_confirmations"):
        return set()
    rows = db.execute(
        "SELECT c.patient_a,c.patient_b FROM pharmacy_building_confirmations c "
        "JOIN patients pa ON pa.patient_id=c.patient_a AND pa.status='active' "
        "JOIN patients pb ON pb.patient_id=c.patient_b AND pb.status='active' "
        "WHERE c.same_building=1"
    ).fetchall()
    shared: set[int] = set()
    for row in rows:
        shared.add(row["patient_a"])
        shared.add(row["patient_b"])
    return shared


def _count_visits(db, start_date: str, end_date: str) -> dict:
    """Count completed pharmacy clinical visits (excluding cancelled, planned, delivery, errands)."""
    marks = ",".join("?" for _ in COUNTED_VISIT_KINDS)
    has_res = table_exists(db, "patient_residencies")
    res_expr = (
        f"EXISTS(SELECT 1 FROM patient_residencies r WHERE r.patient_id=v.patient_id AND {RESIDENT_ON_VISIT})"
        if has_res else "0"
    )
    rows = db.execute(
        f"SELECT v.visit_id,v.patient_id,v.visit_date,v.kind,{res_expr} AS is_resident "
        f"FROM visits v "
        f"WHERE v.status='done' AND v.visit_date BETWEEN ? AND ? AND v.kind IN ({marks}) "
        f"ORDER BY v.visit_date,v.visit_id",
        (start_date, end_date, *COUNTED_VISIT_KINDS),
    ).fetchall()
    shared_building = _same_building_confirmed_patients(db)
    total_visits = len(rows)
    patient_days: set[tuple[int, str]] = set()
    single_visits = 0
    single_patient_days: set[tuple[int, str]] = set()
    for row in rows:
        key = (row["patient_id"], row["visit_date"])
        patient_days.add(key)
        is_single = not bool(row["is_resident"]) and row["patient_id"] not in shared_building
        if is_single:
            single_visits += 1
            single_patient_days.add(key)
    same_day_extra = total_visits - len(patient_days)
    single_same_day_extra = single_visits - len(single_patient_days)
    return {
        "total_visits": total_visits,
        "total_patient_days": len(patient_days),
        "same_day_duplicate_visits": same_day_extra,
        "single_building_visits": single_visits,
        "single_building_patient_days": len(single_patient_days),
        "single_same_day_duplicate_visits": single_same_day_extra,
    }


def _count_reports_and_contacts(db, start_date: str, end_date: str) -> int:
    """Confirmed and provided reports (legacy pharmacy_reports + new documents/document_provisions)."""
    total = 0
    if table_exists(db, "pharmacy_reports"):
        row = db.execute(
            "SELECT COUNT(*) FROM pharmacy_reports "
            "WHERE status IN ('confirmed','correcting') AND provided_on IS NOT NULL "
            "AND provided_on BETWEEN ? AND ?",
            (start_date, end_date),
        ).fetchone()
        total += row[0] if row else 0
    if table_exists(db, "documents") and table_exists(db, "document_provisions"):
        row = db.execute(
            "SELECT COUNT(*) FROM document_provisions p "
            "JOIN documents d USING(document_id) "
            "WHERE d.kind LIKE 'pharmacy.%' AND p.reverses IS NULL "
            "AND NOT EXISTS(SELECT 1 FROM document_provisions u WHERE u.reverses=p.provision_id) "
            "AND p.provided_on BETWEEN ? AND ?",
            (start_date, end_date),
        ).fetchone()
        total += row[0] if row else 0
    return total


def _count_meetings(db, start_date: str, end_date: str) -> tuple[int, int] | None:
    """Count meetings listing a currently registered pharmacist, split by recorded and unknown attendance."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(patient_meetings)")}
    if not columns:
        return None
    # 0033 added the roster. Until 0034 there was no attendance field.
    attendance = "m.attendance" if "attendance" in columns else "''"
    marks = ",".join("?" for _ in REGIONAL_MEETING_KINDS)
    row = db.execute(
        f"SELECT COUNT(*) FILTER (WHERE {attendance}='attend'), COUNT(*) FILTER (WHERE {attendance}='') "
        "FROM patient_meetings m "
        f"WHERE m.kind IN ({marks}) AND m.meeting_date BETWEEN ? AND ? "
        "AND EXISTS (SELECT 1 FROM patient_meeting_staff ms JOIN staff_qualifications q USING(staff_id) "
        "WHERE ms.meeting_id=m.meeting_id AND q.code=?)",
        (*REGIONAL_MEETING_KINDS, start_date, end_date, PHARMACIST),
    ).fetchone()
    return row[0], row[1]


def evaluate(db, *, end_date: str | None = None, start_date: str | None = None) -> dict:
    """Evaluate 12-month pharmacy facility standards from the ledger. Never asserts billing/filing eligibility."""
    if end_date is not None and not records.calendar_date(end_date):
        raise records.InvalidFields(["end"])
    if start_date is not None and not records.calendar_date(start_date):
        raise records.InvalidFields(["start"])
    if start_date is None:
        start_date, end_date = default_period(end_date)
    else:
        end_date = end_date or site_today()
    if start_date > end_date:
        raise records.InvalidFields(["start", "end"])

    visits_tally = _count_visits(db, start_date, end_date)
    reports_count = _count_reports_and_contacts(db, start_date, end_date)
    meeting_counts = _count_meetings(db, start_date, end_date)

    criteria = applicable_criteria(end_date)
    groups_map: dict[str, dict] = {}
    items = []
    for crit in criteria:
        record_kind_label = crit.record_kind_label
        if not crit.tracked:
            counted = None
            diff = None
            ratio_percent = None
            same_day_note = ""
            status = "not_recorded"
            status_label = "台帳に記録がありません"
        elif crit.record_kind == "homecare_visits":
            counted = (
                visits_tally["total_patient_days"]
                if crit.same_day_rule == "per_patient_day"
                else visits_tally["total_visits"]
            )
            diff = counted - crit.threshold
            ratio_percent = None
            dup = visits_tally["same_day_duplicate_visits"]
            same_day_note = (
                f"同日2回以上の重複訪問が{dup}件あります（患者・日ベース: {visits_tally['total_patient_days']}回）"
                if dup > 0 else "同日重複訪問はありません"
            )
            status = "counted"
            status_label = "台帳から集計"
        elif crit.record_kind == "single_building_visits":
            counted = (
                visits_tally["single_building_patient_days"]
                if crit.same_day_rule == "per_patient_day"
                else visits_tally["single_building_visits"]
            )
            denom = (
                visits_tally["total_patient_days"]
                if crit.same_day_rule == "per_patient_day"
                else visits_tally["total_visits"]
            )
            diff = counted - crit.threshold
            ratio_percent = round(counted * 100.0 / denom, 1) if denom > 0 else None
            dup = visits_tally["single_same_day_duplicate_visits"]
            same_day_note = (
                f"同日2回以上の重複訪問が{dup}件あります（患者・日ベース: {visits_tally['single_building_patient_days']}回）"
                if dup > 0 else "同日重複訪問はありません"
            )
            status = "counted"
            status_label = "台帳から集計"
        elif crit.record_kind == "reports_and_contacts":
            counted = reports_count
            diff = counted - crit.threshold
            ratio_percent = None
            same_day_note = ""
            status = "counted"
            status_label = "台帳から集計"
        elif crit.record_kind == "regional_meetings" and meeting_counts is not None:
            attended, unknown = meeting_counts
            counted = attended + unknown
            record_kind_label = f"{crit.record_kind_label}（出席{attended}件、出欠未定{unknown}件）"
            diff = counted - crit.threshold
            ratio_percent = None
            same_day_note = ""
            status = "counted"
            status_label = "台帳から集計"
        else:
            counted = None
            diff = None
            ratio_percent = None
            same_day_note = ""
            status = "not_recorded"
            status_label = "台帳に記録がありません"

        entry = {
            "code": crit.code,
            "group": crit.group,
            "group_label": crit.group_label,
            "label": crit.label,
            "since": crit.since,
            "planned_effective_on": crit.planned_effective_on,
            "counted": counted,
            "threshold": crit.threshold,
            "difference": diff,
            "unit": crit.unit,
            "ratio_percent": ratio_percent,
            "min_ratio_percent": crit.min_ratio_percent,
            "ratio_difference": (
                round(ratio_percent - crit.min_ratio_percent, 1)
                if ratio_percent is not None and crit.min_ratio_percent is not None
                else None
            ),
            "record_kind": crit.record_kind,
            "record_kind_label": record_kind_label,
            "same_day_rule": crit.same_day_rule,
            "same_day_note": same_day_note,
            "status": status,
            "status_label": status_label,
            "source": crit.source,
            "note": crit.note,
        }
        items.append(entry)
        grp = groups_map.setdefault(crit.group, {"group": crit.group, "label": crit.group_label, "items": []})
        grp["items"].append(entry)

    return {
        "period": {"start": start_date, "end": end_date},
        "as_of": end_date,
        "visit_summary": visits_tally,
        "groups": list(groups_map.values()),
        "items": items,
        "note": DISCLAIMER,
    }
