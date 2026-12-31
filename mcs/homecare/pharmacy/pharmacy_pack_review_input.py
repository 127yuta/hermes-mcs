"""影響一覧用に、一包化後の見直し範囲へ渡す処方版と現物記録を組み立てる。"""
from collections import defaultdict
import json

from homecare_store import in_values
from mcs_util import positive
import pharmacy_change_impact as impact
import pharmacy_dispensing as dispensing
import pharmacy_dispensing_sources as sources
import pharmacy_home_observations as home
from pharmacy_medication_changes import load_courses
import pharmacy_pack_review_scope as pack_scope
import pharmacy_regular_history as history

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
    rows = db.execute(f"""
        SELECT o.patient_id,o.prescription_id,o.content_version,o.content_digest,
               min(o.status='cancelled') AS cancelled,
               CASE WHEN o.content_version=p.version THEN p.instruction_version ELSE (
                   SELECT max(v.version) FROM pharmacy_instruction_versions v
                   WHERE v.owner_kind='prescription' AND v.owner_id=p.prescription_id
                     AND v.patient_id=p.patient_id AND v.version<=o.content_version) END AS instruction_version
        FROM pharmacy_dispensing_orders o JOIN pharmacy_prescriptions p USING(patient_id,prescription_id)
        WHERE o.patient_id=? AND o.prescription_id IN ({marks})
        GROUP BY o.patient_id,o.prescription_id,o.content_version,o.content_digest
        ORDER BY o.prescription_id,o.content_version""", (patient, *args)).fetchall()
    # 登録時に作られた未着手の指図は、同じ処方の一部調剤で確かめた包の根拠を消さない。
    # 未着手しかない処方と、版か照合値の片方だけが欠けた指図は未確認のままにする。
    started = {r["prescription_id"] for r in rows if not r["cancelled"]
               and r["content_version"] is not None and r["content_digest"] is not None}
    return (r for r in rows if r["prescription_id"] not in started
            or r["content_version"] is not None or r["content_digest"] is not None)


def _content(course):
    """保存位置は観察用のキー。調剤時の内容を照合するときは除く。"""
    return dict(course, lines=[{k: v for k, v in line.items() if k != "position"} for line in course["lines"]])


def matches_course(db, course, order):
    return impact.matches_order(db, _content(course), order)


def _linked_positions(old, links):
    """照合先を省いた薬も含め、同じ版のすべての行が一致する調剤資料だけを使う。"""
    content = _content(old)
    digests = [sources.line_digest(line) for line in content["lines"]]
    digest = dispensing.content_digest(content)
    for link in links:
        if not link["eligible"] or link["content_digest"] != digest:
            continue
        pairs = [r for r in link["pairs"] if r["prescription_position"] is not None]
        rows = {r["prescription_position"]: r["prescription_line_digest"] for r in pairs}
        if len(rows) != len(pairs) or not all(map(positive, rows)):
            continue
        keys = sorted(rows)
        if [rows[k] for k in keys] == digests:
            yield keys


def _observed_positions(old, targets):
    """監査に保存位置がないとき、観察した薬ごとの照合値を当時の行と突き合わせる。"""
    lines = [home.archived_target(old, line) for line in old["lines"]]
    keys = [None] * len(lines)
    for stored, values in targets.items():
        if not positive(stored) or len(values) != 1 or not all(values):
            continue
        matches = [i for i, line in enumerate(lines[:stored])
                   if line and home._target_digest(dict(line, position=stored)) in values]
        if len(matches) == 1:
            i, = matches
            if keys[i] is not None:
                return []
            keys[i] = stored
    return keys


def _positions(old, following, links, targets, sparse):
    maps = []
    if "instruction_positions" in old:
        maps.append(old["instruction_positions"])
    if "_prior_positions" in following:
        maps.append(following["_prior_positions"])
    if links:
        maps.extend(_linked_positions(old, links))
    if maps:
        first = maps[0]
        if (not isinstance(first, list) or not all(map(positive, first))
                or any(keys != first for keys in maps)):
            return []
        return first
    if targets:
        return _observed_positions(old, targets)
    return [] if sparse else [line["position"] for line in old["lines"]]


def _same_instruction_groups(db, patient, key, live, records):
    """転院の追記だけが違う版の組を、過去の版を起点にしても調べる。判定は処方の指示の履歴と同じ。

    現行版からさかのぼるだけでは、後の訂正より前の版どうしを比べられない。"""
    proven = set()
    for latest in range(live["version"], 1, -1):
        head = live if latest == live["version"] else records.get(latest)
        if latest in proven or not head:
            continue
        # 直前の版から連続する区間は transfer_only_editions が一度にたどる。
        previous = {(key, latest - 1)}
        same = history.transfer_only_editions(db, patient, {key: head}, previous, audits={key: records})
        if same:
            group = frozenset({latest, *(version for _, version in same)})
            proven |= group
            yield group


def _mark_same_instructions(db, patient, courses, audits, editions):
    """転院の追記だけが違う版に、同じ指示の版番号を持たせる。"""
    for key, live in courses.items():
        if live.get("voided_at") is not None:
            continue
        for group in _same_instruction_groups(db, patient, key, live, audits.get(key, {})):
            for version in group & editions[key].keys():
                editions[key][version] = dict(editions[key][version], _same_instruction_versions=group)


def _instruction_content(records, version, live):
    """内容を比べられる版の処方内容。記録の欠落・破損・現行の行との食い違いは None。"""
    record = records.get(version)
    if (not record or not history.readable_changes({version: record})
            or any("timings" not in line or line.get("unreadable_direction") for line in record["lines"])):
        return None
    content = history._course_and_transfers(record)
    if version == live["version"] and content != history._course_and_transfers(live):
        return None
    return content[0]


def _mark_instruction_contents(courses, audits, editions):
    """版の違う調剤を外してよいかを呼出し側が判定できるように、各版の内容を現行版に持たせる。"""
    for key, live in courses.items():
        current = live["version"]
        if current > 1:
            contents = {v: _instruction_content(audits.get(key, {}), v, live) for v in range(1, current + 1)}
            editions[key][current] = dict(editions[key][current], _instruction_contents=contents)


def load_editions(db, patient, courses, observations):
    """調剤時の版の行だけを照合する。訂正で詰めた番号を観察の保存位置には使わない。"""
    limits = {key: item["version"] for key, item in courses.items() if item["version"] > 1}
    archives = impact.audit_batch(db, patient, limits, prior_positions=True)
    for records in archives.values():
        for version, record in list(records.items()):
            if (record.get("unreadable_targets") or not isinstance(record.get("paper_origin") or {}, dict)
                    or not record.keys() >= set(dispensing.CONTENT_FIELDS)):
                del records[version]
    links, targets = defaultdict(list), defaultdict(lambda: defaultdict(set))
    if limits:
        for link in sources.linked_editions(db, patient, prescription_ids=tuple(limits)).values():
            links[link["prescription_id"], link["prescription_version"]].append(link)
        for row in observations:
            if row["patient_id"] == patient:
                for t in row["targets"]:
                    targets[t.get("prescription_id"), t.get("prescription_version")][t.get("position")].add(t.get("digest"))
    result = {}
    for key, live in courses.items():
        result[key] = {live["version"]: live}
        records = archives.get(key, {})
        sparse = any(line["position"] != n for n, line in enumerate(live["lines"], 1))
        for version, record in records.items():
            if version >= live["version"]:
                continue
            old = impact.archived_course(record, include_void=True)
            if old is None:
                continue
            old["_packet_positions"] = _positions(old, records.get(version + 1, {}), links[key, version],
                                                   targets[key, version], sparse)
            result[key][version] = old
    _mark_same_instructions(db, patient, courses, archives, result)
    _mark_instruction_contents(courses, archives, result)
    return result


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
    editions = load_editions(db, patient, courses, observations)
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
        old = pack_scope.checked_course(dict(old, instruction_version=order["instruction_version"]))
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
