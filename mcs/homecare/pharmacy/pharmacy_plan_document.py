"""薬学的管理指導計画書を台帳から下書きし、書類として出す（#795）。

規則で埋め、推論は使わない。材料のない欄は空のまま「未登録」と出し、推測で埋めない。
確定した版だけを書類として出せる。下書きには「下書き」と入れる。出力は HTML（PDF のライブラリは足さない）。"""

import re
import uuid
from dataclasses import asdict

import homecare_document_review as review
import homecare_precheck as check
import homecare_profiles
import pharmacy_report_review as report_review
import homecare_conditions as conditions
import homecare_outputs as outputs
import homecare_records as records
import homecare_visits
import pharmacy_care_plans as care_plans
import pharmacy_plan_hearings as hearing
import pharmacy_coverages as coverages
import pharmacy_prescriptions as prescriptions
from homecare_store import Conflict, transaction
from homecare_document_render import document, review_digest


def _pharmacists(db, patient_id):
    return [dict(row) for row in db.execute(
        "SELECT s.name,s.staff_id,c.assignment_id,s.version FROM care_team c JOIN staff s ON s.staff_id=c.staff_id "
        "WHERE c.patient_id=? AND c.role LIKE '%pharmacist%' AND c.ended_at IS NULL ORDER BY c.assignment_id", (patient_id,))]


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


def _materials(db, patient_id):
    day = homecare_visits.site_today()
    coverage = coverages.on_day(db, patient_id, day)
    return {"patient_id": patient_id, "as_of": day, "coverage_label": _coverage_label(coverage),
            "conditions": conditions.for_patient(db, patient_id),
            "prescriptions": prescriptions.effective_for_patient(db, patient_id, limit=5),
            "coverage": coverage, "pharmacists": _pharmacists(db, patient_id)}


def draft_materials(db, registry, patient_id):
    """Full materials for legacy consumers. Missing pieces stay empty rather than being guessed."""
    draft = db.execute("SELECT * FROM pharmacy_care_plans WHERE patient_id=? AND status='draft' "
                       "ORDER BY created_at DESC,plan_id DESC LIMIT 1", (patient_id,)).fetchone()
    return {**_materials(db, patient_id), "plan": care_plans.current(db, patient_id),
            "draft": dict(draft) if draft else None}


def _coverage_label(coverage):
    if not coverage:
        return ""
    return " ・ ".join(filter(None, (coverages.KINDS[coverage["kind"]], coverage["care_level"])))


def review_materials(db, patient_id, *, registry):
    """Keep visit dates out of the printed paper and its digest."""
    materials = _materials(db, patient_id)
    day = materials["as_of"]
    current = care_plans.current(db, patient_id)
    dates = {
        "received": homecare_profiles.for_patient(db, patient_id, registry=registry).get("received_date"),
        "first_visit": homecare_visits.first_done_date(db, patient_id),
        "review": care_plans.review_status(db, patient_id, as_of=day).get("deadline"),
        "next_visit": homecare_visits.next_planned_dates(db, day, [patient_id]).get(patient_id),
    }
    # The editor needs neither other plans nor prescription directions, fees or insurance notes.
    return {"patient_id": patient_id, "as_of": day, "dates": dates, "coverage_label": materials["coverage_label"],
            "plan_id": current["plan_id"] if current else None,
            "conditions": [{"name": row["name"], "ended_on": row["ended_on"]} for row in materials["conditions"]],
            "pharmacists": [{"name": row["name"], "staff_id": row["staff_id"]} for row in materials["pharmacists"]],
            "prescriptions": [{**{key: rx.get(key) for key in ("prescription_id", "issued_on", "institution", "department")},
                               "lines": [{"drug_name": line["drug_name"]} for line in rx["lines"]]}
                              for rx in materials["prescriptions"]]}


def _inspection(db, patient, plan, materials, allowed):
    """Only the four fields transcribed from the plan are free text on this paper."""
    items = (("management", "薬剤の管理方法"), ("guidance", "指導の内容"), ("frequency", "訪問頻度"),
             ("instructed_by", "指示した医師"))
    texts = tuple(check.Text(key, label, plan[key]) for key, label in items if plan.get(key))
    meds = materials["prescriptions"]
    drugs = tuple(report_review.drug(line) for med in meds for line in med["lines"])
    dates = tuple(("処方日", med["issued_on"]) for med in meds if med.get("issued_on"))
    if plan.get("instructed_on"):
        dates += (("指示日", plan["instructed_on"]),)
    other = report_review.other_names(db, materials["patient_id"], materials["as_of"], allowed)
    result = check.compare_output("care-plan-document", texts, check.Material(
        own_names=(patient["name"],), dates=dates, drugs=drugs, other_patients=other,
        recognise=report_review.recogniser() if texts else None,
        collation=check.Collation("pharmacy.drug_master", "現在の処方") if drugs else None))
    return {"issues": [asdict(issue) for issue in result.issues], "notices": list(result.notices),
            "unread_dates": result.unread_dates, "table": 0, "v": review.VERSION}


def _select_plan(db, patient_id, use_draft, plan_id, version, materials):
    if plan_id is None:
        return (materials["draft"] or materials["plan"]) if use_draft else materials["plan"]
    row = care_plans.versioned(db, plan_id, version, patient_id=patient_id)
    if row["status"] != ("draft" if use_draft else "confirmed"):
        raise Conflict("version_conflict")
    return row


def render_html(db, registry, patient_id, *, use_draft=False, plan_id=None, expected_version=None, allowed=None):
    """Select the requested row; an unselected legacy preview defaults to the current plan."""
    materials = draft_materials(db, registry, patient_id) if plan_id is None else _materials(db, patient_id)
    plan = _select_plan(db, patient_id, use_draft, plan_id, expected_version, materials) or {}
    hearing.require_current(db, plan, printing=True)
    patient = db.execute("SELECT name,version FROM patients WHERE patient_id=?", (patient_id,)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    conditions_text = "、".join(row["name"] + ("（終了）" if row["ended_on"] else "")
                               for row in materials["conditions"] if row.get("name"))
    meds = [line["drug_name"] for med in materials["prescriptions"] for line in med["lines"]]
    insurance = materials["coverage_label"]
    pharmacists = "、".join(row["name"] for row in materials["pharmacists"])
    fields = [("患者", patient["name"]), ("台帳の病名", conditions_text), ("保険の別", insurance),
              ("指示した医師", plan.get("instructed_by")), ("薬剤の管理方法", plan.get("management")),
              ("指導の内容", plan.get("guidance")), ("訪問頻度", plan.get("frequency")),
              ("直近の処方\n（最大5件）", "\n".join(meds)), ("担当の薬剤師", pharmacists)]
    if plan.get("plan_id"):
        fields.insert(1, ("書面の作成方法", f"現在の資料で再作成（資料の基準日 {materials['as_of']}）"))
    rendered = document("薬学的管理指導計画書", fields, draft=use_draft or plan.get("status") != "confirmed")
    identity = {"patient_id": patient_id, "plan_id": plan.get("plan_id"), "version": plan.get("version")}
    inspection = _inspection(db, patient, plan, materials, allowed)
    # A replacement with the same printed name or quantity still invalidates the preview.
    sources = {key: materials[key] for key in ("conditions", "prescriptions", "coverage", "pharmacists", "as_of")}
    digest = review_digest({**identity, "patient_version": patient["version"], "sources": sources,
                            "plan": plan, "review": inspection}, rendered)
    return {**rendered, **identity, "confirmed": not rendered["watermark"], "as_of": materials["as_of"],
            "review": {**inspection, "digest": digest}, "digest": digest, "issue_key": uuid.uuid4().hex}


def _previous(db, key):
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("bad_request")
    return db.execute(
        "SELECT output_id,at,actor_staff_id,json_extract(scope_json,'$.patient_id') AS pid,"
        "json_extract(scope_json,'$.plan_id') AS plan,json_extract(scope_json,'$.version') AS version,"
        "json_extract(scope_json,'$.digest') AS digest FROM output_events WHERE report='care-plan-document' "
        "AND json_extract(scope_json,'$.issue_key')=? ORDER BY output_id DESC LIMIT 1", (key,)).fetchone()


def issue_status(db, patient_id, plan_id, version, actor, key):
    """A read after a lost response returns a receipt only, even when the plan has since changed."""
    if care_plans.get(db, plan_id)["patient_id"] != patient_id:
        raise ValueError("not_found")
    previous = _previous(db, key)
    if previous is None:
        return None
    if (previous["pid"], previous["plan"], previous["version"], previous["actor_staff_id"]) != (
            patient_id, plan_id, version, actor):
        raise Conflict("version_conflict")
    return {"output_id": previous["output_id"], "at": previous["at"], "digest": previous["digest"]}


def issue(db, registry, patient_id, *, actor, use_draft=False, plan_id=None, expected_version=None,
          expected_digest=None, expected_check=None, checked=None, issue_key=None, allowed=None):
    """Check the selected row, evidence and review within the same transaction as the output event."""
    with transaction(db):
        records.require_actor(db, actor)
        previous = None
        if issue_key is not None:
            if not plan_id or not expected_check:
                raise ValueError("bad_request")
            previous = issue_status(db, patient_id, plan_id, expected_version, actor, issue_key)
        if plan_id is None:
            # A legacy tab cannot identify which row was reviewed, even when draft falls back to confirmed.
            count = db.execute("SELECT COUNT(*) FROM pharmacy_care_plans WHERE patient_id=? AND status IN "
                               "('draft','confirmed')", (patient_id,)).fetchone()[0]
            if count > 1:
                raise Conflict("version_conflict")
        rendered = render_html(db, registry, patient_id, use_draft=use_draft, plan_id=plan_id,
                               expected_version=expected_version, allowed=allowed)
        if (plan_id is not None or expected_digest is not None) and expected_digest != rendered["digest"]:
            raise Conflict("version_conflict")
        receipt = review.receipt(rendered["review"], expected_check, checked)
        rendered.pop("issue_key")
        if previous:
            if expected_digest != previous["digest"]:
                raise Conflict("version_conflict")
            return {**rendered, "output_id": previous["output_id"]}
        scope = {"patient_id": patient_id}
        if rendered["plan_id"]:
            scope.update(plan_id=rendered["plan_id"], version=rendered["version"])
        if expected_check is not None:
            scope["review"] = receipt
        if issue_key:
            scope.update(issue_key=issue_key, digest=expected_digest)
        output_id = outputs.record_output(db, actor, "care-plan-document", scope, "print", "document", 1)
        return {**rendered, "output_id": output_id}


def revision_outputs(db, revision):
    """Only metadata for this patient's selected confirmation. No reconstruction from current records."""
    return [dict(row) for row in db.execute(
        "SELECT output_id,at,actor_staff_id FROM output_events WHERE report='care-plan-document' "
        "AND json_extract(scope_json,'$.patient_id')=? AND json_extract(scope_json,'$.plan_id')=? "
        "AND json_extract(scope_json,'$.version')=? ORDER BY output_id DESC",
        (revision["patient_id"], revision["plan_id"], revision["version"]))]
