"""影響一覧用に、一包化後の見直し範囲へ渡す処方版と現物記録を組み立てる。"""
from collections import defaultdict
import json

from homecare_store import in_values
from mcs_util import positive
import pharmacy_change_impact as impact
from pharmacy_medication_changes import load_courses
import pharmacy_pack_review_scope as pack_scope

_EDITION = ("prescription_id", "version")


def _related(db, patient, key):
    """現行と監査の明示参照を両方向にたどる。別の変更処方を経由して範囲を広げない。"""
    kinds = json.dumps(["pharmacy.prescription." + name for name in impact._EVENTS])
    rows = db.execute("""
        WITH changes(id,items) AS (
            SELECT prescription_id,medication_changes FROM pharmacy_prescriptions WHERE patient_id=?
            UNION ALL
            SELECT a.entity_id,json_extract(a.after_json,'$.medication_changes')
            FROM pharmacy_prescriptions p JOIN audit_events a ON a.entity_id=p.prescription_id
            WHERE p.patient_id=? AND a.kind IN (SELECT value FROM json_each(?))
              AND CASE WHEN json_valid(a.after_json) THEN json_extract(a.after_json,'$.patient_id')=p.patient_id
                   AND json_extract(a.after_json,'$.prescription_id')=p.prescription_id END)
        SELECT DISTINCT changes.id,json_extract(item.value,'$.previous.prescription_id') AS prior
        FROM changes,json_each(items) item WHERE changes.id=? OR prior=?""", (patient, patient, kinds, key, key))
    origins, changes = set(), set()
    for change, prior in rows:
        if change == key:
            origins.add(prior if positive(prior) else key)
        if prior == key:
            changes.add(change)
            origins.add(key)
    return origins, changes | {key}


def _orders(db, patient, origins):
    marks, args = in_values(sorted(origins))
    return db.execute(f"""
        SELECT o.patient_id,o.prescription_id,o.content_version,o.content_digest,
               min(o.status='cancelled') AS cancelled,
               CASE WHEN o.content_version=p.version THEN p.instruction_version ELSE (
                   SELECT max(v.version) FROM pharmacy_instruction_versions v
                   WHERE v.owner_kind='prescription' AND v.owner_id=p.prescription_id
                     AND v.patient_id=p.patient_id AND v.version<=o.content_version) END AS instruction_version
        FROM pharmacy_dispensing_orders o JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        WHERE o.patient_id=? AND o.prescription_id IN ({marks})
        GROUP BY o.patient_id,o.prescription_id,o.content_version,o.content_digest
        ORDER BY o.prescription_id,o.content_version""", (patient, *args))


def matches_course(db, course, order):
    """保存位置は観察用のキー。調剤時の内容を照合するときは除く。"""
    content = dict(course, lines=[{k: v for k, v in line.items() if k != "position"} for line in course["lines"]])
    return impact.matches_order(db, content, order)


def _editions(live, records):
    """旧版に行番号を補う。保存時の欠番を復元できない場合は対象を確定させない。"""
    editions = {live["version"]: live}
    for version, record in records.items():
        course = impact.archived_course(record, include_void=True)
        if course is None:
            continue
        if "instruction_positions" not in record and any(
                line["position"] != n for n, line in enumerate(live["lines"], 1)):
            course["instruction_positions"] = []
        editions[version] = course
    return editions


def _reference(ref):
    return {
        "change": dict(zip(_EDITION, ref.change, strict=True)),
        "origin": dict(zip(_EDITION, ref.origin, strict=True)),
        "observation": {"observation_id": ref.observation[0], "version": ref.observation[1]},
        "date": ref.moment[0],
        "timing": ref.moment[1],
        "place_kind": ref.place[0],
        "place": ref.place[1],
    }


def _change_details(old, change, observation):
    """同じ変更版でも場所・時点・日ごとに該当した指示だけを返す。"""
    active, resumes = pack_scope._changes(old, change)
    details = defaultdict(list)
    for day, entries in pack_scope._by_day(old, active, resumes, observation).items():
        for position, item, bound, _, _ in entries:
            if bound is False:
                continue
            detail = {k: item[k] for k in ("relation", "role", "previous", "timings", "starts_on", "first_timing",
                                           "ends_on", "last_timing", "evidence", "confirmation", "pending_reason") if k in item}
            if "position" in item:
                detail["current_position"] = item["position"]
            detail["origin_position"] = position
            if positive(position) and position <= len(old["lines"]):
                detail["drug_name"] = old["lines"][position - 1]["drug_name"]
            if detail not in details[day]:
                details[day].append(detail)
    return details


def collect(db, rx, observations):
    """観察ごとに見直し範囲を束ねる。回収・抜薬・再セット・受取・服用は推定しない。"""
    patient, key = rx["patient_id"], rx["prescription_id"]
    origins, changes = _related(db, patient, key)
    if not origins:
        return {}, False
    courses = load_courses(db, patient, origins | changes)
    archives = impact.audit_batch(db, patient, {k: live["version"] - 1 for k, live in courses.items()})
    editions = {k: _editions(live, archives.get(k, {})) for k, live in courses.items()}
    incomplete = any(len(editions[k]) != live["version"] for k, live in courses.items())
    entries = {(row["observation_id"], row["version"]): row for row in observations}
    reviews = defaultdict(list)
    for order in _orders(db, patient, origins & courses.keys()):
        origin, version = order["prescription_id"], order["content_version"]
        old = editions[origin].get(version)
        if not old:
            incomplete = True
            continue
        if not matches_course(db, old, order):
            incomplete = True
            continue
        old = dict(old, instruction_version=order["instruction_version"])
        if courses[origin]["voided_at"] is not None:
            old["voided_at"] = courses[origin]["voided_at"]
        selected = changes if origin == key else {key}
        sources = {(k, v): course for k in selected & courses.keys() for v, course in editions[k].items()}
        details = {}
        for row in pack_scope.review_scope(old, sources.values(), observations):
            ref = row["reference"]
            pair = ref.change, ref.observation
            if pair not in details:
                details[pair] = _change_details(old, sources[ref.change], entries[ref.observation])
            if order["cancelled"]:
                row.update(group="history", observed_set=False)
            row["reference"] = _reference(ref)
            row["medication_changes"] = details[pair][ref.moment[0]]
            reviews[ref.observation].append(row)
    return dict(reviews), incomplete
