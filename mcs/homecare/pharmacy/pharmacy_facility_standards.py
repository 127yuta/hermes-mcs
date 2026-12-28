"""薬局の台帳で数えた事実と、基準日までに適用された制度の参考値（#1346）。

台帳に算定区分・回数はない。訪問と算定、報告書の通数と報告・連絡の回数を同一視せず、
台帳だけでは確認できない割合・差を返さない。職員ごとの数や算定・届出の可否は扱わない。
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta

import homecare_records as records
from homecare_visits import site_today
from pharmacy_staff import PHARMACIST
import pharmacy_visit_report as visit_report
from snapshot_access import table_exists

# 台帳上の実施記録。オンライン指導は内訳にも出す。配薬のみ・用件・中止・予定は除く。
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
    "台帳の件数は目安です。レセコンの算定回数や制度上の対象を確認できないため、基準との差は出していません。"
    "届出や算定の可否は事業所が確認します。"
)

# 出典・対象区分・期間の根拠は docs/specs/facility-home-care-primary-sources.md の #1346 を参照。
_HOME_1 = "homecare_system_1"
_HOME_2 = "homecare_system_2"
_REGIONAL = "regional_cooperation"
_GROUP_LABELS = {
    _HOME_1: "在宅薬学総合体制加算1",
    _HOME_2: "在宅薬学総合体制加算2",
    _REGIONAL: "地域連携薬局",
}
_SOURCE_2024 = "令和6年厚労省告示第59号・保医発0305第6号 第95"
_SOURCE_2026 = "令和8年厚労省告示第71号・保医発0305第8号 第95（12月2日訂正後）"
_SOURCE_REGIONAL = "令和8年医薬発0630第1号・医薬発1030第2号ほか 第1の1"
_YEAR = "届出時は直近1年間。届出後は前年5月1日〜当年4月末の実績を当年6月〜翌年5月に適用します。"
_YEAR_A = "届出時は直近1年間。届出後の実績期間は第95の「3」に明記がなく、確認が必要です。"
_VISITS = (
    "在宅患者の訪問・緊急訪問・緊急時等共同指導と、薬局薬剤師の居宅療養管理指導・介護予防分の算定回数。"
    "施設分を含み、オンラインを除きます。同一グループ以外への在宅協力薬局の実績と同等の業務も含みます。"
)
_RATIO = (
    "分子は訪問薬剤管理指導料1、緊急訪問、緊急時等共同指導、単一建物居住者1人の居宅療養管理指導・介護予防分と、"
    "対象の協力・同等業務です。分母は医療3区分と介護・予防の算定回数です。オンラインは除きます。"
    "協力分の記入方法は様式87の3の5と管轄の厚生局で確認してください。"
)


@dataclass(frozen=True)
class StandardCriterion:
    """通知上の数と、その照合の参考になる台帳の記録。両者の単位は異なり得る。"""
    code: str
    group: str
    label: str
    since: str
    threshold: int
    record_kind: str
    source: str
    period: str
    note: str
    min_ratio_percent: int | None = None


CRITERIA = (
    StandardCriterion("homecare_visits", _HOME_1, "訪問指導等の算定回数", "2024-06-01", 24,
                      "homecare_visits", _SOURCE_2024, _YEAR, _VISITS),
    StandardCriterion("homecare_visits", _HOME_1, "訪問指導等の算定回数", "2026-06-01", 48,
                      "homecare_visits", _SOURCE_2026, _YEAR, _VISITS),
    StandardCriterion("single_building_240", _HOME_2, "訪問指導等（ア）", "2026-06-01", 240,
                      "single_building_visits", _SOURCE_2026, _YEAR_A, _RATIO, 20),
    StandardCriterion("single_building_480", _HOME_2, "訪問指導等（イ）", "2026-06-01", 480,
                      "single_building_visits", _SOURCE_2026, _YEAR, _RATIO, 10),
    StandardCriterion("narcotic_guidance", _HOME_2, "麻薬管理指導等の加算", "2026-06-01", 10,
                      "narcotic_guidance", _SOURCE_2026, _YEAR,
                      "訪問・緊急訪問・緊急時等共同指導の麻薬管理指導と医療用麻薬持続注射療法、"
                      "居宅療養管理指導・介護予防分の注3、注7の加算の合計です。"),
    StandardCriterion("sterile_prep", _HOME_2, "無菌製剤処理加算", "2026-06-01", 1,
                      "sterile_prep", _SOURCE_2026, _YEAR, "薬剤調製料の注2の加算です。"),
    StandardCriterion("pediatric_guidance", _HOME_2, "乳幼児・小児特定加算", "2026-06-01", 6,
                      "pediatric_guidance", _SOURCE_2026, _YEAR,
                      "訪問・緊急訪問・緊急時等共同指導に係る乳幼児加算と小児特定加算の合計です。"),
    StandardCriterion("regional_meetings", _REGIONAL, "地域包括ケアの会議への薬剤師の参加", "2027-05-20", 3,
                      "regional_meetings", _SOURCE_REGIONAL, "年間",
                      "会議の対象範囲と会議当時の資格は未確認です。"),
    StandardCriterion("reports_and_contacts", _REGIONAL, "医療機関への報告・連絡", "2027-05-20", 60,
                      "reports_and_contacts", _SOURCE_REGIONAL, "年間",
                      "入退院時や居宅等で療養する方の薬剤・医薬品の使用情報を、地域の医療機関の関係者に伝えた回数です。"),
    StandardCriterion("regional_homecare_visits", _REGIONAL, "居宅等での調剤・指導等", "2027-05-20", 48,
                      "homecare_visits", _SOURCE_REGIONAL, "年間", "対象業務や同日の扱いは確認が必要です。"),
    StandardCriterion("inter_pharmacy_supply", _REGIONAL, "他の薬局への在庫医薬品の提供", "2027-05-20", 24,
                      "inter_pharmacy_supply", _SOURCE_REGIONAL, "年間", "地域の他の薬局開設者への提供です。"),
)


def default_period(end_date: str | None = None) -> tuple[str, str]:
    """12-month window ending on ``end_date`` (inclusive)."""
    end = date.fromisoformat(end_date) if end_date else date.fromisoformat(site_today())
    if end.year == 1:
        raise records.InvalidFields(["end"])
    # ちょうど12か月前（例: 2027-03-31 -> 2026-04-01）
    prev_year = end.year - 1
    prev_day = min(end.day, calendar.monthrange(prev_year, end.month)[1])
    start = date(prev_year, end.month, prev_day) + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def applicable_criteria(as_of: str) -> list[StandardCriterion]:
    """期間終了日までに適用された定義のうち、項目ごとに最新の行だけを選ぶ。"""
    chosen = {}
    for item in CRITERIA:
        if item.since <= as_of and (item.code not in chosen or chosen[item.code].since < item.since):
            chosen[item.code] = item
    return list(chosen.values())


def _count_visits(db, start_date: str, end_date: str) -> dict:
    """実施記録を患者・日ごとにまとめる。同日の追加訪問も記録件数には含む。"""
    marks = ",".join("?" for _ in COUNTED_VISIT_KINDS)
    total, days, online = db.execute(
        "SELECT COALESCE(SUM(n),0), COUNT(*), COALESCE(SUM(online),0) FROM ("
        "SELECT COUNT(*) AS n, SUM(kind='pharmacy.online') AS online FROM visits "
        f"WHERE status='done' AND visit_date BETWEEN ? AND ? AND kind IN ({marks}) "
        "GROUP BY patient_id,visit_date)", (start_date, end_date, *COUNTED_VISIT_KINDS),
    ).fetchone()
    return {
        "total_visits": total,
        "online_visits": online,
        "total_patient_days": days,
        "same_day_duplicate_visits": total - days,
        # 施設・同一建物の登録がないことは、算定時に単一建物1人だった根拠にならない。
        "single_building_visits": None,
        "single_building_patient_days": None,
        "single_same_day_duplicate_visits": None,
    }


def _count_reports_and_contacts(db, start_date: str, end_date: str) -> int | None:
    """訪問報告書に限り、新旧共通の読取りで提供済みの1通を1件に数える。"""
    if not table_exists(db, "pharmacy_reports"):
        return None
    return db.execute(
        f"SELECT COUNT(*) FROM {visit_report.report_rows(db)} "
        "WHERE status IN ('confirmed','correcting') AND provided_on BETWEEN ? AND ?",
        (start_date, end_date),
    ).fetchone()[0]


def _count_meetings(db, start_date: str, end_date: str) -> tuple[int | None, int] | None:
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
    return (row[0] if "attendance" in columns else None), row[1]


def _ledger_rows(visits, reports, meetings):
    attended, unknown = meetings if meetings is not None else (None, None)
    return [
        {"code": code, "label": label, "counted": counted, "unit": unit}
        for code, label, counted, unit in (
            ("homecare_visits", "実施した訪問・オンライン指導", visits["total_visits"], "件"),
            ("online", "うちオンライン指導", visits["online_visits"], "件"),
            ("same_day", "うち同じ患者の同日2件目以降", visits["same_day_duplicate_visits"], "件"),
            ("reports_and_contacts", "提供済みの訪問報告書", reports, "通"),
            ("regional_meetings", "会議の出席記録（薬剤師登録あり）", attended, "件"),
            ("attendance_unknown", "出欠未定の会議（薬剤師登録あり）", unknown, "件"),
        )
    ]


def _entry(crit, fact, visits, reference_status):
    verified = reference_status == "verified"
    count = fact["counted"] if fact else None
    status, status_label = "counted", "台帳から集計"
    if crit.record_kind == "single_building_visits":
        status, status_label = "unverified", "算定区分・割合は未確認"
    elif count is None:
        status, status_label = "not_recorded", "台帳に記録がありません"
    same_day_note = ""
    if crit.record_kind == "homecare_visits":
        same_day_note = (f"同じ患者の同日2件目以降が{visits['same_day_duplicate_visits']}件あります。"
                         f"患者ごとに1日1件とすると{visits['total_patient_days']}件です。")
    return {
        "code": crit.code, "group": crit.group, "group_label": _GROUP_LABELS[crit.group], "label": crit.label,
        "since": crit.since if verified else None,
        "planned_effective_on": crit.since if crit.group == _REGIONAL else None,
        "reference_status": reference_status, "reference_period": crit.period if verified else None,
        "threshold": crit.threshold if verified else None, "unit": "回",
        "threshold_operator": ">=" if verified else None,
        "min_ratio_percent": crit.min_ratio_percent if verified else None,
        "ratio_operator": ">" if verified and crit.min_ratio_percent is not None else None,
        "counted": count, "record_kind": crit.record_kind,
        "record_kind_label": fact["label"] if fact else status_label,
        "same_day_rule": "per_visit", "same_day_note": same_day_note,
        "difference": None, "ratio_percent": None, "ratio_difference": None,
        "status": status, "status_label": status_label,
        "source": crit.source if reference_status != "unverified" else "この期間の基準は未確認です。",
        "note": crit.note if verified else "",
    }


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

    rows = _ledger_rows(visits_tally, reports_count, meeting_counts)
    facts = {row["code"]: row for row in rows}
    effective = {row.code: row for row in applicable_criteria(end_date)}
    # 改定前も、記録だけは見られる。確認できた最古の基準をそれ以前に遡らせない。
    for item in CRITERIA:
        if item.group in (_HOME_1, _REGIONAL):
            effective.setdefault(item.code, item)
    groups = {}
    items = []
    for crit in effective.values():
        reference = "verified"
        if crit.since > end_date:
            reference = "not_effective" if crit.group == _REGIONAL else "unverified"
        entry = _entry(crit, facts.get(crit.record_kind), visits_tally, reference)
        group = groups.setdefault(crit.group, {
            "group": crit.group, "label": _GROUP_LABELS[crit.group], "items": [],
            "reference_status": reference, "source": entry["source"],
            "since": entry["since"], "planned_effective_on": entry["planned_effective_on"],
        })
        group["items"].append(entry)
        items.append(entry)

    return {
        "period": {"start": start_date, "end": end_date},
        "as_of": end_date,
        "visit_summary": visits_tally,
        "ledger_rows": rows,
        "groups": list(groups.values()),
        "items": items,
        "note": DISCLAIMER,
    }
