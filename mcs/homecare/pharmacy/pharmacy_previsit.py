"""訪問前の1枚（#654）の決まった並べ方の部分。推論は使わない。材料はすべて既にある読取りから。

出すのは事実の指摘だけで、薬学的な判断・提案の文は作らない。読むたびに材料から作り、保存しない。
MCS の変化の節は MCS 側の visit_brief が持つので、ここでは台帳の材料を束ねる。
"""
import pharmacy_copy as copying
import pharmacy_directions
import pharmacy_discharge
import pharmacy_expected as expected
import pharmacy_records_reports as records_reports


def _rx_source(rx):
    return {key: rx[key] for key in ("prescription_id", "issued_on", "institution", "department", "version")}


def _prescription_diff(db, patient_id):
    current = copying.newest_comparable(db, patient_id)
    diff_section = {"items": [], "state": "none", "evidence": [], "unchosen": None}
    if current is not None:
        selection = copying.select_comparison(db, current)
        previous = selection["previous"]
        diff_section = {"items": [], "state": selection["state"], "evidence": [_rx_source(current)],
                        "unchosen": selection["unchosen"]}
        if previous is not None:
            lines = copying.compare_course(previous, current)
            diff_section = {"items": lines, "state": "ok" if lines else "no_change",
                            "evidence": [_rx_source(current), _rx_source(previous)], "unchosen": None}
    return diff_section


def sheet(db, patient_id, *, diff_only=False, primary=False):
    """The deterministic one-pager before a visit: prescription difference, expected day, carryovers.

    Every item carries its evidence (prescription id, record id) so the screen can open it. Sections with no
    material say so plainly — 「該当なし」 — instead of guessing."""
    try:
        diff_section = _prescription_diff(db, patient_id)
    except pharmacy_directions.UnreadableDirection:
        diff_section = {"items": [], "state": "unreadable_direction", "evidence": [], "unchosen": None}
    if diff_only:
        return {"patient_id": patient_id, "prescription_diff": diff_section}
    # The interactive view reads forecast_details independently. The original complete API
    # keeps both the basic forecast and its exhaustive validation of historical record text.
    forecast = {} if primary else {"expected_next": expected.expected_next(db, patient_id)}
    carryover = {"items": [], "state": "none", "evidence": []}
    record = records_reports.latest_confirmed_of_patient(db, patient_id, primary=primary)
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
    return {"patient_id": patient_id,
            "prescription_diff": diff_section,
            "discharge": pharmacy_discharge.counts(db, patient_id),
            **forecast,
            "carryover": carryover,
            "note": "訪問の記録は入力した順ではなく、訪問日と時刻の順に確認できます。"}
