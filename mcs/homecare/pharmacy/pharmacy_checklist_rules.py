"""訪問ごとに新旧の確定報告を照合し、承認済みの宛先のうち確かめるものを返す。"""
from dataclasses import dataclass

import homecare_links as links
from homecare_precheck import Issue
from homecare_records import record_id
import pharmacy_checklist as checklist
import pharmacy_coverages as coverages
from pharmacy_records_reports import RECIPIENTS


@dataclass(frozen=True)
class Review:
    issues: tuple[Issue, ...]
    notices: tuple[str, ...]
    version: int


def confirmed_recipients(db, visit_id, *, allowed=None):
    """訂正中は直前の確定版が残る。提供した事実はここでは扱わない。"""
    visit_id = record_id(visit_id)
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, allowed)
    rows = db.execute(
        "SELECT d.recipient_relation FROM documents d JOIN document_versions v "
        "ON v.document_id=d.document_id AND v.confirmed_version=d.confirmed_version "
        "JOIN visits t ON t.visit_id=d.visit_id AND t.patient_id=d.patient_id "
        "WHERE d.visit_id=? AND d.kind='pharmacy.visit_report' AND d.status IN ('confirmed','correcting') "
        "UNION SELECT p.recipient_kind FROM pharmacy_reports p JOIN pharmacy_visit_records r "
        "ON p.record_id=r.record_id AND p.patient_id=r.patient_id "
        "JOIN visits t ON t.visit_id=r.visit_id AND t.patient_id=r.patient_id "
        "WHERE r.visit_id=? AND p.status='confirmed'", (visit_id, visit_id))
    return frozenset(row[0] for row in rows)


def review(db, visit_id, *, allowed=None):
    """読取りまたは出力と同じスナップショットで呼ぶ。"""
    visit_id = record_id(visit_id)
    links.require_row_patient_scope(db, "visits", "visit_id", visit_id, allowed)
    visit = db.execute("SELECT patient_id,visit_date,kind FROM visits WHERE visit_id=?", (visit_id,)).fetchone()
    if not visit:
        raise ValueError("not_found")
    version = db.execute("SELECT COALESCE(MAX(decision_id),0) FROM pharmacy_checklist_decisions").fetchone()[0]
    coverage = coverages.on_day(db, visit["patient_id"], visit["visit_date"]) or {}
    selection = checklist.applicable(db, day=visit["visit_date"], insurance=coverage.get("kind"),
                                     care_level=coverage.get("care_level"), visit_kind=visit["kind"])
    confirmed = confirmed_recipients(db, visit_id, allowed=allowed) if selection.rows else ()
    issues = []
    for row in selection.rows:
        missing = [RECIPIENTS[relation] for relation in row.relations if relation not in confirmed]
        if missing:
            message = "・".join(missing) + "あての確定した報告の記録が見つかりません。"
            issues.append(Issue("required", "", 0, 0, message, row.item, row.code, row.choices))
    return Review(tuple(issues), selection.notices, version)
