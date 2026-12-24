"""訪問報告書の自由記述を同じ患者の処方・訪問と照合し、確定版には宛先の点検を加える。"""
from decimal import Decimal

import drug_map
import homecare_links as links
import homecare_precheck as check
import pharmacy_checklist_rules as rules
import pharmacy_drug_search
import pharmacy_episodes
import pharmacy_prescriptions as prescriptions
import pharmacy_visit_report as report
from homecare_document_review import Inputs
from homecare_store import in_values
from mcs_util import fold_map
from pharmacy_dosage import with_unit


def _recogniser():
    try:
        dictionary, _ = drug_map.approved_configured(pharmacy_drug_search.config())
    except (OSError, ValueError, RuntimeError):
        return None
    if dictionary is None:
        return None
    return lambda word: dictionary.resolve(word)["status"] in ("resolved", "ambiguous")


def _other_names(db, patient_id, day, allowed):
    scope = links.in_scope_patient_ids(db, allowed)
    where, args = links.patients_clause(scope, "v.patient_id")
    return tuple(row[0] for row in db.execute(
        "SELECT DISTINCT p.name FROM visits v JOIN patients p ON p.patient_id=v.patient_id "
        "WHERE v.visit_date=? AND v.patient_id<>? AND v.status<>'cancelled'" + where + " ORDER BY p.name",
        (day, patient_id, *args)))


def _drug(line, previous):
    daily = ()
    if line["daily_quantity"] is not None:
        daily = (with_unit(str(line["daily_quantity"]), line["quantity_unit"] or ""),)
    quantity, unit = line.get("total_quantity"), line.get("total_unit")
    if quantity is None and daily and line["days"] and not line.get("times"):
        quantity = Decimal(str(line["daily_quantity"])) * line["days"]
        unit = line["quantity_unit"]
    total = (with_unit(str(quantity), unit),) if quantity is not None and unit else ()
    return check.Drug(line["drug_name"], previous=previous, daily_dose=daily, total=total,
                      per_dose=(line["dose"],) if line["dose"] else (),
                      per_day=(f"{line['per_day']}回",) if line["per_day"] else (),
                      days=(f"{line['days']}日",) if line["days"] and not line.get("times") else ())


def _courses(db, patient_id, evidence):
    # 一覧の根拠が実際に選んだ処方。違いの欄だけに残る根拠は前回分で、選び直すと除外した処方が戻る。
    def ids(item):
        return {key for code, key in evidence.get(item, ()) if code == report.PRESCRIPTION.code}

    current = ids("prescription_list")
    wanted = current | ids("prescription_changes")
    if not wanted:
        return (), (), ()
    marks, args = in_values(wanted)
    owned = [row[0] for row in db.execute(
        f"SELECT prescription_id FROM pharmacy_prescriptions WHERE patient_id=? AND prescription_id IN ({marks}) "
        f"AND {prescriptions.EFFECTIVE} ORDER BY prescription_id", (patient_id, *args))]
    drugs, dates, notices = [], [], []
    courses = prescriptions.for_ids(db, owned)
    for key in owned:
        rx = courses[key]
        previous = rx["prescription_id"] not in current
        if not previous:
            dates.append(("処方日", rx["issued_on"]))
            if rx.get("dispensed_on"):
                dates.append(("調剤日", rx["dispensed_on"]))
        for line in rx["lines"]:
            if line.get("unreadable_direction"):
                notices.append("用法を読めない処方の行は照合していません。")
                continue
            drugs.append(_drug(line, previous))
            if not previous and line["started_on"]:
                dates.append(("開始日", line["started_on"]))
            if not previous and line.get("ended_on"):
                dates.append(("終了日", line["ended_on"]))
    return tuple(drugs), tuple(dict.fromkeys(dates)), tuple(dict.fromkeys(notices))


def _identity(document, patient):
    shown = document["header"]["patient"]
    for key, label in (("name", "患者氏名"), ("birth_date", "生年月日")):
        found, current = shown[key], patient[key] or ""
        if fold_map(found)[0] != fold_map(current)[0]:
            yield check.Issue("party", "header.patient." + key, 0, len(found), found,
                              label + "を確かめる（台帳では" + (current or "未登録") + "）")


def inputs(db, registry, document, *, allowed):
    """文書を読んだスナップショットと起動範囲を引き継ぐ。"""
    pid, visit_id = document["patient_id"], document["visit_id"]
    links.require_patient_scope(db, pid, allowed)
    patient = db.execute(
        "SELECT p.name,p.birth_date,p.contact_note,p.access_note,p.caution_note,v.visit_date,v.note "
        "FROM patients p JOIN visits v ON v.patient_id=p.patient_id WHERE p.patient_id=? AND v.visit_id=?",
        (pid, visit_id)).fetchone()
    if patient is None:
        raise ValueError("not_found")
    day = patient["visit_date"]
    drugs, dates, notices = _courses(db, pid, document["evidence"])
    marks, args = in_values(pharmacy_episodes.EPISODE_KINDS)
    next_day = db.execute(
        "SELECT MIN(visit_date) FROM visits WHERE patient_id=? AND visit_date>? "
        f"AND kind IN ({marks}) AND status<>'cancelled'", (pid, day, *args)).fetchone()[0]
    if next_day:
        dates += (("次回訪問日", next_day),)
    compare_drugs = any(not drug.previous for drug in drugs)
    if not compare_drugs:
        notices += ("照合できる処方がないため、薬の名前と用量は照合していません。",)
    request_on = document["values"].get("request_on")  # 緊急の訪問の依頼の日も、文の日付と照らす材料にする
    requested = (("依頼の日", request_on),) if isinstance(request_on, str) and request_on else ()
    recipient = document["header"]["recipient"] or {}
    names = tuple(recipient[key] for key in ("organization", "contact") if recipient.get(key))
    material = check.Material(
        drugs=drugs, dates=(("訪問日", day), *requested, *dates), own_names=(patient["name"],),
        other_patients=_other_names(db, pid, day, allowed), recipient_names=names,
        internal_texts=tuple(patient[key] or "" for key in ("contact_note", "access_note", "caution_note", "note")),
        recognise=_recogniser() if compare_drugs else None)
    texts = []
    # 記録から写した欄と、訪問の目的の補足・依頼の内容、薬剤師が報告書に直接書く「一番伝えたいこと」。
    for item in ("key_message", "purpose_note", "request_note", *report.RECORD_ITEMS):
        value = document["values"].get(item)
        if isinstance(value, str) and value:
            kinds = ("party", "date")
            if compare_drugs and item != "concurrent":
                kinds += ("drug", "amount")
            texts.append(check.Text(item, report.LABELS[item], value, kinds))
    if "current" not in document and document["status"] != "confirmed":
        return Inputs(tuple(texts), material, notices=notices)
    required = rules.review(db, visit_id, allowed=allowed)
    return Inputs(tuple(texts), material, (*_identity(document, patient), *required.issues),
                  notices + required.notices, required.version)
