"""調剤時の版から変更対象の予定を求め、患者内の現物記録と一括照合する。"""
from collections import defaultdict
import json

from mcs_util import positive
import pharmacy_expected as expected
import pharmacy_home_observations as home
import pharmacy_pack_review_input as review_input
import pharmacy_pack_review_scope as scope
from pharmacy_packet_calendar import checked_course, dose_calendar
import pharmacy_packet_evidence as evidence
import pharmacy_residual_counts as counts


def _stock_bindings(patient, rows):
    """同じ残薬を複数箇所で選んだ場合や複数日分の現物は、特定の包に割り振らない。"""
    selected = defaultdict(list)
    for row in rows:
        if (row["patient_id"] != patient or not row["current"] or row["cancelled"] or row["visit_cancelled"]
                or row["recorded_visit_date"] != row["visit_date"]):
            continue
        for target in row["targets"]:
            if positive(target.get("item_key")):
                selected[target["item_key"]].append((row, target))
    for key, entries in selected.items():
        if len(entries) != 1:
            continue
        (row, item), = entries
        packet = row.get("packet")
        if (not packet or row["source"] != "direct" or row["result"] != "set" or not evidence._place_key(row)
                or packet["starts_on"] != packet["ends_on"] or not positive(item.get("item_version"))
                or not item.get("drug_code") or not item.get("code_system") or not packet.get("packet_id")):
            continue
        product = item["code_system"], item["drug_code"]
        matching = [t for t in row["targets"] if (t.get("code_system"), t.get("drug_code")) == product]
        lines = [t for t in matching if t.get("prescription_id")]
        if (len(matching) != 2 or len(lines) != 1 or lines[0]["stale"]
                or lines[0]["drug_name"] != item["drug_name"]):
            continue
        member = {k: lines[0].get(k) for k in evidence._LINE_KEYS}
        if packet["members"].count(member) == 1:
            yield key, row, item, member


def linked_stock(db, patient, rows):
    """同じ観察に結んだ現物の現在版をまとめて読む。観察自体の有効性は変更しない。"""
    bindings = list(_stock_bindings(patient, rows))
    if not bindings:
        return []
    snapshot = counts.Counts(db, patient)
    actions = dict(db.execute("""SELECT item_key,action FROM pharmacy_residual_items
        WHERE patient_id=? AND item_key IN (SELECT value FROM json_each(?))""",
                              (patient, json.dumps([key for key, *_ in bindings]))))
    result = []
    for key, row, target, line in bindings:
        item = snapshot.rows.get(key)
        if (not item or item["removed"] or item["visit_id"] != row["visit_id"] or item["visit_status"] == "cancelled"
                or item["version"] < target["item_version"] or not item["unit"]
                or any(item[k] != target[k] for k in ("drug_code", "code_system", "drug_name"))):
            continue
        review = snapshot.review(key)
        result.append(dict(target=line, observation_id=row["observation_id"], observation_version=row["version"],
                           day=row["packet"]["starts_on"], timing=row["timing"], place=row["place"].strip(),
                           place_kind=row["place_kind"], item_key=key, item_version=item["version"], unit=item["unit"],
                           planned=not item["taken_at"] and actions[key] in ("return", "take_back"),
                           taken_at=item["taken_at"], taken_quantity=item["taken_quantity"],
                           recounted_on=review["recounted_on"], used_quantity=review["used_quantity"]))
    return result


def _window(old, number, period, timing, target):
    """予定の境界だけを見直し判定に渡す。現物照合には渡さない。"""
    row = dict(patient_id=old["patient_id"], observation_id=0, version=0, targets=[target],
               timing=timing, starts_on=period.start, ends_on=period.end, place="", place_kind="",
               current=True, stale=False, witnessed=False, source="", result="unclear")
    if not period.rules or period.rules[0]["value"]["pattern"] == "daily":
        return old, row
    # 非連日の実施日は dose_calendar で絞る。見直し側にはこの行の確定した外枠だけを渡す。
    rules = [r for r in old["instructions"] if r is not period.rules[0]]
    others = [dict(scope="line", number=n) for n, line in enumerate(old["lines"], 1)
              if n != number and expected.line_schedules(period.rules, n, line.get("rp_no"))]
    if others:
        rules.append(dict(period.rules[0], targets=others))
    rules.append(dict(kind="schedule", status="confirmed", targets=[dict(scope="line", number=number)],
                      timings=[timing], starts_on=period.start, ends_on=period.end, value={"pattern": "daily"}))
    return dict(old, instructions=rules), row


def _moments(old, change, items, number, target, source, pending):
    def unresolved(entries):
        # 変更元と時点を共有する指示が複数なら、未確定の対象をどれか一つに決めない。
        if len(entries) == 1 and positive(entries[0].get("change_no")):
            return dict(source, number=entries[0]["change_no"])
        return source

    candidates = [item for n, item in items if n == number]
    line = old["lines"][number - 1]
    slots = expected.line_timings(line)
    if not slots:
        pending.append(dict(reason="timing_unknown", change=unresolved(candidates), target=target))
        return
    for period in expected.timing_periods(old, number, slots):
        active = dose_calendar(period, line, slots)
        for timing in [period.timing] if period.timing else slots:
            affected = [item for item in candidates if timing in (item.get("timings") or slots)]
            if not affected:
                continue
            if active is None:
                pending.append(dict(reason="schedule_unknown", change=unresolved(affected), target=target, timing=timing))
                continue
            course, window = _window(old, number, period, timing, target)
            for review in scope.review_scope(course, [change], [window], with_change_numbers=True):
                day, slot = review["reference"].moment
                if review["group"] == "history":
                    continue
                # 対象薬の日程を確かめられないときは、指示上の休薬日も「対象なし」と数えない。
                # 同包薬だけの日程が不明なら、対象薬の確かな休薬日は除く。
                unknown = not review["changed"] and "schedule_unknown" in review["reasons"]
                if day and not unknown and not active(day):
                    continue
                if not day or not review["changed"] or "target_unknown" in review["reasons"]:
                    reason = "schedule_unknown" if "schedule_unknown" in review["reasons"] else "change_unknown"
                    pending.append(dict(reason=reason, change=unresolved(affected), target=target, day=day, timing=slot))
                    continue
                for index in review["change_numbers"]:
                    if "schedule_unknown" in review["reasons"]:
                        # 変更薬の予定と現物は残し、同包の未確認を該当する変更と時点に限って返す。
                        pending.append(dict(reason="schedule_unknown", change=dict(source, number=index),
                                            target=target, day=day, timing=slot))
                    item = change["medication_changes"][index - 1]
                    n, lines = item.get("position"), change.get("lines", ())
                    current = lines[n - 1] if positive(n) and n <= len(lines) else {}
                    ref = dict(source, number=index, relation=item["relation"], current_position=current.get("position"),
                               current_drug_name=current.get("drug_name") if positive(current.get("position")) else None)
                    yield (day, slot), review["planned_companions"], ref


def _plan(old, changes, targets, details, pending, names):
    old = checked_course(old)
    positions = scope.stored_positions(old)
    origin = old["prescription_id"], old["version"], old["instruction_version"]
    if not positions:
        pending.append(dict(reason="target_unknown", prescription_id=origin[0], prescription_version=origin[1]))
        return

    def key(n):
        return origin[0], origin[1], positions[n - 1], origin[2]

    for n, line in enumerate(old["lines"], 1):
        if positions[n - 1] is not None:
            names[key(n)].add(line["drug_name"])
    for change in changes:
        if change["patient_id"] != old["patient_id"] or change.get("voided_at") or change.get("void_kind") == "wrong_patient":
            continue
        items, _ = scope._changes(old, change)
        source = dict(prescription_id=change["prescription_id"], version=change["version"])
        for number in sorted({n for n, _ in items}, key=lambda n: n or 0):
            if not positive(number) or number > len(positions) or positions[number - 1] is None:
                pending.append(dict(reason="target_unknown", change=source, prescription_id=origin[0], prescription_version=origin[1]))
                continue
            target = evidence._line_dict(key(number))
            incomplete = False
            for moment, companions, ref in _moments(old, change, items, number, target, source, pending):
                targets[moment].add(key(number))
                known = [evidence._line_dict(key(d["position"])) for d in companions
                         if positions[d["position"] - 1] is not None]
                incomplete |= len(known) != len(companions)
                details[moment].append(dict(change=ref, target=target, drug_name=old["lines"][number - 1]["drug_name"],
                                            planned_companions=known))
            if incomplete:
                pending.append(dict(reason="target_unknown", change=source, prescription_id=origin[0], prescription_version=origin[1]))


def project(patient, editions, observations, *, incomplete=False, for_order=False):
    """同時点の変更を処方横断でまとめる。回収、再セット、服用の事実は補わない。"""
    targets, details, pending = defaultdict(set), defaultdict(list), []
    names = defaultdict(set)
    for old, changes in editions:
        if old["patient_id"] == patient and not old.get("voided_at") and old.get("void_kind") != "wrong_patient":
            if for_order:
                changes = [scope.numbered_change(change) for change in changes]
            _plan(old, changes, targets, details, pending, names)
    for item in pending:
        if "target" in item:
            item["observations"] = evidence.pending_observations(patient, observations, item)
    result = evidence.evaluate_schedule(patient, observations, targets)
    for slot in result["slots"]:
        slot["changes"] = details[slot["day"], slot["timing"]]
    for place in result["places"]:
        by_slot = defaultdict(list)
        for row in place["candidates"] + place["unconfirmed"]:
            by_slot[row["day"], row["timing"]].extend(row.get("matched_targets", row.get("target_lines")))
        for slot in place["slots"]:
            moment = slot["day"], slot["timing"]
            slot["changes"] = [d for d in details[moment] if d["target"] in by_slot[moment]]
    if incomplete or pending:
        result["complete"] = False
        result["scheduled_dose_count"] = None
    companions = {evidence._try_line_key(line) for line in result["confirmed_copacked_lines"]}
    companions.update(evidence._try_line_key(line) for entries in details.values()
                      for entry in entries for line in entry["planned_companions"])
    labels = [dict(evidence._line_dict(key), drug_name=next(iter(names[key])))
              for key in sorted(companions & names.keys(), key=evidence._line_sort) if len(names[key]) == 1]
    return dict(result, pending=pending, incomplete_history=incomplete, handling={}, companion_names=labels)


def _order_origins(rx):
    """指図の差分では、今回の変更が参照する処方だけを照合する。同じ処方内の参照は調剤した版で解決する。"""
    required, incomplete = set(), False
    for item in rx.get("medication_changes") or ():
        if item.get("relation") not in scope._CHANGE_RELS:
            continue
        if item["relation"] == "resume" or not (prior := item.get("previous")):
            # 再開は休薬の範囲を区切る情報で、単独では旧包の対象時点を決められない。
            incomplete = True
            continue
        required.add((prior.get("prescription_id", rx["prescription_id"]), prior.get("version")))
    return required, incomplete


def _versions(version, old):
    """調剤した版と、指示が同じと確かめた版。版の記録を読めないときは調剤した版だけ。"""
    return {version, *(old or {}).get("_same_instruction_versions", ())}


def _unjudged(version, live, required):
    """同じ指示と確かめられない調剤のうち、内容が違うとも言えないものがあるかを返す。"""
    contents = live.get("_instruction_contents")
    if contents is None:
        return False
    own = contents.get(version)
    for v in required:
        other = contents.get(v)
        if own is None or other is None:
            return True
        # 古い履歴にない調剤日や受付時刻、写し元は違いの根拠にならない。
        # 指示・原本・今回だけの包装は、記録がないときに欄自体を省く。
        fields = (own.keys() & other.keys()) | {"instructions", "paper_origin", "onetime"}
        if all(own.get(key) == other.get(key) for key in fields):
            return True
    return False


def collect(db, rx, *, for_order=False):
    """認可済み処方と明示参照で結ばれ、調剤時の内容を検証できる版だけを使う。"""
    patient, key = rx["patient_id"], rx["prescription_id"]
    required, incomplete = _order_origins(rx) if for_order else (set(), False)
    if for_order:
        origins, changes = {pid for pid, _ in required}, {key}
        if not origins:
            return project(patient, [], [], incomplete=incomplete)
    else:
        origins, changes = review_input._related(db, patient, key)
    courses = review_input.load_courses(db, patient, origins | changes)
    origins &= courses.keys()
    if not origins:
        return project(patient, [], [], incomplete=bool(required))
    rows = home._rows(db, "o.patient_id=?", (patient,), include_packet=True)
    archives = review_input.load_editions(db, patient, {k: courses[k] for k in origins}, rows)
    editions = []
    for order in review_input._orders(db, patient, origins):
        if order["cancelled"]:
            continue
        origin = order["prescription_id"]
        old = archives[origin].get(order["content_version"])
        live = courses[origin]
        if live.get("voided_at"):
            continue
        # 版が違うというだけでは除外しない。調剤時の指示との一致を先に照合する。
        if not old or not review_input.matches_course(db, old, order):
            incomplete = True
            continue
        if for_order and required.isdisjoint((origin, v) for v in (None, *_versions(order["content_version"], old))):
            incomplete |= _unjudged(order["content_version"], archives[origin][live["version"]],
                                    [v for pid, v in required if pid == origin])
            continue
        selected = changes if origin == key else {key}
        editions.append((dict(old, instruction_version=order["instruction_version"]),
                         [courses[k] for k in sorted(selected & courses.keys())]))
    verified = {(old["prescription_id"], v) for old, _ in editions for v in (None, *_versions(old["version"], old))}
    result = project(patient, editions, rows, incomplete=incomplete or not required <= verified, for_order=for_order)
    if for_order:
        result["linked_stock"] = linked_stock(db, patient, rows)
        # 指図詳細の内部の照合用。参照の版と旧包の版が違っても同じ指示と確かめた組で、公開応答には載せない。
        result["same_instruction_editions"] = sorted(
            (old["prescription_id"], v, old["version"]) for old, _ in editions
            for v in _versions(old["version"], old) if v != old["version"])
    return result
