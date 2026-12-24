"""薬学的管理指導計画書を台帳から下書きし、書類として出す（#795）。

規則で埋め、推論は使わない。材料のない欄は空のまま「未登録」と出し、推測で埋めない。
確定した版だけを書類として出せる。下書きには「下書き」と入れる。出力は HTML（PDF のライブラリは足さない）。"""

import homecare_conditions as conditions
import homecare_outputs as outputs
import homecare_records as records
import homecare_visits
import pharmacy_care_plans as care_plans
import pharmacy_coverages as coverages
import pharmacy_prescriptions as prescriptions
from homecare_store import Conflict, transaction
from homecare_document_render import document, review_digest


def _pharmacists(db, patient_id):
    return [dict(row) for row in db.execute(
        "SELECT s.name,s.staff_id FROM care_team c JOIN staff s ON s.staff_id=c.staff_id "
        "WHERE c.patient_id=? AND c.role LIKE '%pharmacist%' AND c.ended_at IS NULL", (patient_id,))]


def material_availability(db, patient_id):
    """The register needs four presence flags, even when the latest five prescriptions are very large."""
    row = db.execute(
        "SELECT EXISTS(SELECT 1 FROM patient_conditions WHERE patient_id=:patient), "
        f"EXISTS(SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=:patient AND {prescriptions.EFFECTIVE}) "
        "FROM patients WHERE patient_id=:patient", {"patient": patient_id}).fetchone()
    if row is None:
        raise ValueError("not_found")
    return {"conditions": bool(row[0]), "prescriptions": bool(row[1]),
            "coverage": coverages.on_day(db, patient_id, homecare_visits.site_today()) is not None,
            "pharmacists": bool(_pharmacists(db, patient_id))}


def draft_materials(db, registry, patient_id):
    """What the document is built from: conditions, prescriptions, coverage, the pharmacist, the plan.

    Missing pieces stay empty and are shown as 未登録 — never guessed."""
    plan = care_plans.current(db, patient_id)
    drafts = care_plans.of_patient(db, patient_id)
    illness = conditions.for_patient(db, patient_id)
    meds = prescriptions.effective_for_patient(db, patient_id, limit=5)
    coverage = coverages.on_day(db, patient_id, homecare_visits.site_today())
    return {"plan": plan, "draft": next((row for row in drafts if row["status"] == "draft"), None),
            "conditions": illness, "prescriptions": meds, "coverage": coverage,
            "pharmacists": _pharmacists(db, patient_id)}


def _select_plan(db, patient_id, use_draft, plan_id, version, materials):
    if plan_id is None:
        return (materials["draft"] or materials["plan"]) if use_draft else materials["plan"]
    row = care_plans.versioned(db, plan_id, version, patient_id=patient_id)
    if (row["status"] == "draft") != use_draft:
        raise Conflict("version_conflict")
    return row


def render_html(db, registry, patient_id, *, use_draft=False, plan_id=None, expected_version=None):
    """Select the requested row; an unselected legacy preview defaults to the current plan."""
    materials = draft_materials(db, registry, patient_id)
    plan = _select_plan(db, patient_id, use_draft, plan_id, expected_version, materials) or {}
    patient = db.execute("SELECT name FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    conditions_text = "、".join(row["name"] + ("（終了）" if row["ended_on"] else "")
                               for row in materials["conditions"] if row.get("name"))
    meds = [line["drug_name"] for med in materials["prescriptions"] for line in med["lines"]]
    coverage = materials["coverage"]
    insurance = ""
    if coverage:
        insurance = " ・ ".join(filter(None, (coverages.KINDS[coverage["kind"]], coverage["care_level"])))
    pharmacists = "、".join(row["name"] for row in materials["pharmacists"])
    fields = [("患者", patient["name"]), ("台帳の病名", conditions_text), ("保険の別", insurance),
              ("指示した医師", plan.get("instructed_by")), ("薬剤の管理方法", plan.get("management")),
              ("指導の内容", plan.get("guidance")), ("訪問頻度", plan.get("frequency")),
              ("直近の処方\n（最大5件）", "\n".join(meds)), ("担当の薬剤師", pharmacists)]
    rendered = document("薬学的管理指導計画書", fields, draft=use_draft or plan.get("status") != "confirmed")
    identity = {"patient_id": patient_id, "plan_id": plan.get("plan_id"), "version": plan.get("version")}
    return {**rendered, **identity, "confirmed": not rendered["watermark"],
            "digest": review_digest(identity, rendered)}


def issue(db, registry, patient_id, *, actor, use_draft=False, plan_id=None, expected_version=None, expected_digest=None):
    """Check the exact row, status and reviewed document inside the transaction recording this output."""
    with transaction(db):
        records.require_actor(db, actor)
        if plan_id is None:
            # An old open tab cannot tell us which of several matching plans the user chose.
            count = db.execute("SELECT COUNT(*) FROM pharmacy_care_plans WHERE patient_id=? AND status=?",
                               (patient_id, "draft" if use_draft else "confirmed")).fetchone()[0]
            if count > 1:
                raise Conflict("version_conflict")
        rendered = render_html(db, registry, patient_id, use_draft=use_draft, plan_id=plan_id,
                               expected_version=expected_version)
        if (plan_id is not None or expected_digest is not None) and expected_digest != rendered["digest"]:
            raise Conflict("version_conflict")
        scope = {"patient_id": patient_id}
        if rendered["plan_id"]:
            scope.update(plan_id=rendered["plan_id"], version=rendered["version"])
        outputs.record_output(db, actor, "care-plan-document", scope, "print", "document", 1)
        return rendered
