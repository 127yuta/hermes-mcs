"""訪問前の1枚（#654）の決まった並べ方の部分。推論は使わない。材料はすべて既にある読取りから。

出すのは事実の指摘だけで、薬学的な判断・提案の文は作らない。読むたびに材料から作り、保存しない。
MCS の変化の節は MCS 側の visit_brief が持つので、ここでは台帳の材料を束ねる。
"""
import homecare_links
import homecare_records
import homecare_visits as visits
import pharmacy_copy as copying
import pharmacy_discharge
import pharmacy_expected as expected
import pharmacy_prescriptions as prescriptions
import pharmacy_records_reports as records_reports
import pharmacy_requirements as requirements


def _prescription_diff(db, patient_id, target=None):
    before = target["visit_date"] if target else None
    current = copying.newest_comparable(db, patient_id, before)
    empty = "none_before_visit" if before else "none"
    if before and current is None and db.execute(
            f"SELECT 1 FROM pharmacy_prescriptions WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
            "AND issued_on<=? AND prescription_kind='temporary' LIMIT 1", (patient_id, before)).fetchone():
        empty = "temporary_only"
    diff_section = {"items": [], "state": empty, "evidence": [], "unchosen": None}
    if current is not None:
        selection = copying.select_comparison(db, current)
        if selection["state"] == "unreadable_direction":
            return {"items": [], "state": selection["state"], "evidence": [], "unchosen": None,
                    "comparison_basis": {key: current[key] for key in ("prescription_id", "version")}}
        previous = selection["previous"]
        diff_section = {"items": [], "state": selection["state"], "evidence": [copying.reference(current)],
                        "unchosen": selection["unchosen"]}
        if previous is not None:
            lines = copying.display_differences(copying.course_details(previous, current))
            diff_section = {"items": lines, "state": "ok" if lines else "no_change",
                            "evidence": [copying.reference(current), copying.reference(previous)], "unchosen": None}
    return diff_section


def comparison_visit(db, patient_id, params, allowed):
    """Use the selected visit's own clock, never a date passed in from a different page."""
    if "visit" not in params and "visit_version" not in params:
        return None
    if params.get("part") not in ("primary", "prescription_diff"):
        raise ValueError("bad_request")
    key = homecare_records.record_id(params.get("visit"))
    version = homecare_records.record_id(params.get("visit_version"))
    homecare_links.require_row_patient_scope(db, "visits", "visit_id", key, allowed)
    target = visits.visit(db, key)
    if target["patient_id"] != patient_id or visits.is_errand(target["kind"]) or target["status"] == "cancelled":
        raise ValueError("not_found")
    homecare_records.require_same_version(target, version)
    return {name: target[name] for name in ("visit_id", "version", "visit_date", "start_time", "actual_start_time")}


def sheet(db, patient_id, *, diff_only=False, primary=False, target=None):
    """The deterministic one-pager before a visit: prescription difference, expected day, carryovers.

    Every item carries its evidence (prescription id, record id) so the screen can open it. Sections with no
    material say so plainly — 「該当なし」 — instead of guessing."""
    diff_section = _prescription_diff(db, patient_id, target)
    base = {"patient_id": patient_id, "prescription_diff": diff_section}
    if target:
        # The forecast belongs to the patient's present. Keep its basis separate from
        # the comparison pinned to the selected visit so a later prescription neither
        # replaces nor repeatedly invalidates the historical view.
        base.update({"comparison_visit": target, "current_comparison_basis": copying.comparison_basis(db, patient_id)})
    if diff_only:
        return base
    # The interactive view reads forecast_details independently. The original complete API
    # keeps both the basic forecast and its exhaustive validation of historical record text.
    forecast = {} if primary else {"expected_next": expected.expected_next(db, patient_id)}
    carryover = {"items": [], "state": "none", "evidence": []}
    before = visits.comparison_limit(target) if target else None
    record = records_reports.latest_confirmed_of_patient(db, patient_id, primary=primary, before=before)
    if record is not None:
        items = []
        if record["patient_specific"]:
            items.append({"label": "前回の留意点", "field": "patient_specific", "text": record["patient_specific"]})
        if record["points"]:
            items.append({"label": "今後の留意点", "field": "points", "text": record["points"]})
        if record["leftover"] and not record["leftover_none"]:
            items.append({"label": "前回の残薬", "text": record["leftover"]})
        if record["condition_change"]:
            items.append({"label": "前回の体調の変化", "text": record["condition_change"]})
        carryover = {"items": items, "state": "ok" if items else "empty",
                     "evidence": [{key: record[key] for key in
                                      ("record_id", "visit_id", "visit_date", "start_time", "visit_status", "visit_version", "version")}]}
        if primary:
            carryover["evidence"][0].update({key: record[key] for key in
                                             ("visit_kind", "staff_id", "staff_name", "order_uncertain")})
        if record["actual_start_time"]:
            carryover["evidence"][0]["actual_start_time"] = record["actual_start_time"]
    return {**base,
            "discharge": pharmacy_discharge.counts(db, patient_id),
            "contact_document": requirements.contact_document_status(db, None, patient_id),
            **forecast,
            "carryover": carryover,
            "note": "訪問の記録は入力した順ではなく、訪問日と時刻の順に確認できます。"}
