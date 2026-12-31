"""保存済み処方の採用根拠を同じ読取範囲から集める。スナップショットはサーバー内専用。"""
from collections import defaultdict
from contextlib import nullcontext
import sqlite3

import homecare_links
from homecare_records import record_id
from homecare_store import read_snapshot
from mcs_util import payload_hash, positive
import pharmacy_carryover as carryover
import pharmacy_evidence_recheck as recheck
import pharmacy_expected as expected
import pharmacy_home_observations as home
from pharmacy_instructions import _signature, positions
from pharmacy_medication_changes import CARE_TRANSFER, dose_changes
import pharmacy_medication_review as review
import pharmacy_pack_review_input as pack_input
import pharmacy_pack_review_scope as pack
import pharmacy_packet_evidence as packets
import pharmacy_prep as prep
import pharmacy_prescriptions as prescriptions
import pharmacy_regular_history as history
import pharmacy_residual_dispensing as dispensing
import pharmacy_residual_evidence as residual
import pharmacy_sources as sources
import pharmacy_staff as staff


def _pick(row, fields):
    return {name: row[name] for name in fields.split()}


def _targets(rx):
    for n, (line, rp) in enumerate(zip(rx["lines"], rx["rp_numbers"], strict=True), 1):
        groups = [g["group_no"] for g in rx["prep_groups"] if n in g["positions"]]
        if line.get("mix_no"):
            groups.append(f"mix:{line['mix_no']}")
        yield dict(target_id=line["position"], position=line["position"], line_no=n,
                   prescription_id=rx["prescription_id"], shared_group_ids=groups, shared_rp_ids=[rp] if rp else [])


def _counts(data, targets):
    for row in data["counts"]:
        lines = set(row["candidate_lines"])
        uses = []
        for use in row["uses"]:
            if use["scope"] == "unknown":
                raise ValueError
            if use["scope"] == "selected":
                # A display ordinal belongs to the edition recorded at use.
                if use["prescription_version"] != data["version"]:
                    raise ValueError
                lines.add(use["line_no"])
            uses.append(dict(use_id=use["use_id"], cancelled_at=use["cancelled_at"], digest=payload_hash(use)))
        if not lines or any(not positive(n) or n > len(targets) for n in lines):
            raise ValueError
        item = _pick(row, "item_key version visit_id visit_version visit_date visit_status recorded_at reasons")
        item.update(candidate_lines=[{"position": targets[n - 1]["position"]} for n in sorted(lines)],
                    uses=uses, removed="removed" in row["reasons"])
        for field in "storage quantity remaining unit reuse taken_at taken_quantity recounted_on removals".split():
            item[field] = payload_hash(row[field])
        yield item


def _inquiries(basis, scope):
    effective = basis["effective_after_inquiry"]["lines"]
    for row in basis["inquiries"]["items"]:
        if any(key is not None and key not in scope for key in (row["prescription_id"], row["reflected_prescription_id"])):
            raise ValueError
        item = _pick(row, "inquiry_id version status answered_at reflected_version reflected_prescription_id")
        matched = [line["position"] for line in effective if line["applied_inquiry_id"] == row["inquiry_id"]
                   or row["inquiry_id"] in line["conflicting_inquiry_ids"]]
        yield dict(item, prescription_id=basis["prescription_id"], answer_digest=payload_hash(row),
                   **({"target_ids": matched} if matched else {}))


def _supply(data):
    supply = data["supply"]
    for field, key in (("observations", "observation_id"), ("adjustments", "adjustment_id")):
        for row in supply[field]:
            yield {key: row[key], "prescription_id": data["prescription_id"], "digest": payload_hash(row)}
    # A note-only prescription revision is a registration check, not a new forecast.
    forecast = supply["forecast"] or {}
    dates = {k: v for k, v in forecast.items() if k not in ("version", "issue_versions")}
    yield dict(observation_id="forecast", prescription_id=data["prescription_id"], digest=payload_hash(dates))


def _same_instructions(db, rx, courses, rows):
    """転院の追記だけが違う版は同じ指示として、今回の版と観察の版番号を合わせる。判定は旧包の見直しと同じ。"""
    pid, version = rx["prescription_id"], rx["version"]
    editions = {pid: {version: rx}}
    pack_input._mark_same_instructions(db, rx["patient_id"], {pid: courses[pid]}, editions)
    old = editions[pid][version]
    same = old.get("_same_instruction_versions", ())

    def current(refs):
        return [dict(ref, prescription_version=version)
                if ref.get("prescription_id") == pid and ref.get("prescription_version") in same else ref
                for ref in refs]

    return old, [dict(row, targets=current(row["targets"]),
                      packet=row["packet"] and dict(row["packet"], members=current(row["packet"]["members"])))
                 for row in rows]


def _observations(db, data, rx, courses):
    # Use the same packet-bearing rows as packet_evidence.collect, retaining superseded and cancelled records.
    rows = home._rows(db, "o.patient_id=?", (data["patient_id"],), include_old=True, include_packet=True)
    places = {p["observation_id"]: p for p in data["places"]}
    selected = [r for r in rows if r["observation_id"] in places]
    if len(selected) != len(places):
        raise ValueError
    old, seen = _same_instructions(db, rx, courses, selected)
    impacts = {}
    for result in pack.review_scope(old, courses.values(), seen):
        ref = result["reference"]
        impacts.setdefault(ref.observation[0], []).append(result)
    for row in selected:
        key = row["observation_id"]
        place = places[key]
        if not place["targets"]:
            if row["current"]:
                raise ValueError
            continue
        item = _pick(place, "observation_id version visit_id visit_date current_visit_version recorded_visit_date "
                     "visit_cancelled observed_at source place_kind result starts_on ends_on timing supersedes "
                     "current stale witnessed cancelled targets")
        packet = row["packet"]
        if packet:
            item["packet"] = packet
            item["targets"] = [m for m in packet["members"] if m["prescription_id"] == rx["prescription_id"]]
        reviews = impacts.get(key, [])
        slots = [r["reference"].moment for r in reviews
                 if r["reference"].moment[0] and r["reference"].moment[1] in home.TIMING_WORDS]
        members = [_pick(t, "prescription_id prescription_version position instruction_version")
                   for t in row["targets"] if t["prescription_id"] == rx["prescription_id"] and "instruction_version" in t]
        evaluated = packets.evaluate(data["patient_id"], rows, members, slots) if members and slots and row["current"] else None
        yield dict(item, place=payload_hash(row["place"]), impact_digest=payload_hash([reviews, evaluated]))


_PACKING = ("one_pack", "mixing", "pack_exclusion", "pack_exclusion_note")
_AMOUNT = ("days", "times", "total_quantity", "total_unit")
# 剤と混合の番号は並べ替えで変わるため、行の同一性に含めない。
_IDENTITY = tuple(k for k in prescriptions.LINE_FIELDS
                  if k not in (*_PACKING, *_AMOUNT, "started_on", "ended_on", "rp_no", "mix_no"))


# 指示の種類ごとの影響軸。ここにない注射系の指示は投与方法なので、3軸すべてで比べる。
_ORDER_AXES = {"schedule": ("dates", "current_quantity"),
               **dict.fromkeys(("packing", "processing", "mixing", "topical_mix", "powder_liquid_mix"), ("packaging",))}
_AXES = ("packaging", "dates", "current_quantity")


def _edition(previous):
    """前回版の行と指示を、番号でなく中身で表す。"""
    lines, groups, mixes = previous["lines"], previous["prep_groups"], previous["mixes"]
    keys = [payload_hash([line.get(k) for k in _IDENTITY]) for line in lines]
    orders = [(item["kind"], positions(item["targets"], lines, groups),
               payload_hash(_signature(item, lines, groups, mixes, keys))) for item in previous["instructions"]]
    return previous, keys, orders


def _source_row(edition, n):
    """引継ぎ元の1行を軸ごとの中身で表す。版番号と、混合の外の行や指示の並び順は変化にしない。"""
    previous, keys, orders = edition
    line = previous["lines"][n - 1]
    groups = sorted(payload_hash([g.get("kind"), g.get("label"), g.get("timings"), g.get("note"),
                                  sorted(keys[m - 1] for m in g["positions"])])
                    for g in previous["prep_groups"] if n in g["positions"])
    mix = previous["mixes"][line["mix_no"] - 1] if line.get("mix_no") else {}
    # 混合の比率は構成薬の並び順に対応する。
    partners = [key for key, other in zip(keys, previous["lines"], strict=True)
                if mix and other.get("mix_no") == line["mix_no"]]
    parts = dict(packaging=[[line.get(k) for k in _PACKING], groups, partners, mix.get("ratio_text"), mix.get("note")],
                 dates=[previous["issued_on"], [line.get(k) for k in ("days", "started_on", "ended_on")]],
                 current_quantity=[[line.get(k) for k in _AMOUNT]])
    return {axis: [previous["prescription_id"], keys[n - 1], parts[axis],
                   sorted(sig for kind, members, sig in orders
                          if n in members and axis in _ORDER_AXES.get(kind, _AXES))] for axis in _AXES}


def _carried(db, rx, refs, rows):
    """引継ぎの行ごとの照合値と、参照した前回版。出所を公開しない行も、対応した前回行と比べる。"""
    # 引継ぎの計算と同じ呼出しで、前回版と行の対応を1組だけ受け取る。
    previous, links = carryover._bindings(db, rx, refs)
    edition = _edition(previous) if previous else None
    linked = {new: _source_row(edition, old) for old, new in links.items()}

    def packing(parts, source):
        for part in parts:
            numbers = part["previous_instructions"]
            if numbers and not source:
                raise ValueError
            yield dict(part, source=part["source"] is not None,
                       previous_instructions=sorted(edition[2][n - 1][2] for n in numbers))

    changes = []
    for row in rows:
        pos, source = row["row_key"], linked.get(row["position"])
        if row["source"] and not source:
            raise ValueError
        for field, axis in zip(("packing", "period", "quantity"), _AXES, strict=True):
            value = list(packing(row[field], source)) if field == "packing" else row[field]
            changes.append(dict(change_id=f"carry:{pos}:{axis}", target_ids=[pos], axes=[axis],
                                digest=payload_hash([source and source[axis], row["source"] is not None, value])))
    return changes, [(previous["prescription_id"], previous["version"])] if previous else []


_NO_DEFAULTS = dict(packs=[], drugs=[], holder="", crush_all=False, print=[], note="")


def _default_rows(rx, targets, defaults):
    """行ごとの患者既定。版番号・適用日・理由は影響に数えない(版そのものは照合値に含める)。

    患者共通の設定は全行に、製品ごとの指定はその製品の行と、調剤群・混合・剤でつながる行に当てる。
    """
    settings = dict(_NO_DEFAULTS, **(defaults[0]["values"] if defaults else {}))
    products = {line["position"]: (line.get("code_system"), line.get("drug_code")) for line in rx["lines"]}
    linked, digests = recheck.linked_positions(targets), {}
    for pos in products:
        group = linked[pos]
        if group not in digests:
            codes = {products[k] for k in group}
            drugs = sorted((d for d in settings["drugs"] if (d["code_system"], d["drug_code"]) in codes),
                           key=lambda d: (d["code_system"], d["drug_code"], d["kind"]))
            digests[group] = payload_hash(dict(settings, drugs=drugs))
        yield dict(change_id=f"defaults:{pos}", prescription_id=rx["prescription_id"], target_ids=[pos],
                   axes=["packaging"], digest=digests[group])


def _lineage(rx, editions):
    """確認した継続で辿れる元の行を、今回の行ごとに(版, 行番号, 引き継ぎ始め, 服用時点の組)で返す。

    時点の組の受け持ちと移し替えは、定期の系譜の照合と同じ関数を使う。同じ元の行でも、開始と時点が違う
    経路はそれぞれ残すので、辿る順で結果は変わらない。
    """
    pending = [(n, rx, n, ("", -1), history.own_slots(line)) for n, line in enumerate(rx["lines"], 1)]
    ancestors, seen = defaultdict(list), set()
    while pending:
        anchor, current, pos, since, pairs = pending.pop()
        changes = history.continuations(current).get(pos)
        if not changes:
            continue
        line = current["lines"][pos - 1]
        for ref, change, covered in history.split_changes(changes, pairs)[0]:
            key = ref and (ref["prescription_id"], ref["version"])
            source = ref and editions.get(key)
            if not source or ref["position"] > len(source["lines"]):
                continue
            before = source["lines"][ref["position"] - 1]
            started = max(since, history.since_continued(change, before, line))
            moved = history.carried_slots(covered, expected.line_timings(line), expected.line_timings(before))
            if (state := (anchor, key, ref["position"], started, moved)) not in seen:
                seen.add(state)
                ancestors[anchor].append((source, ref["position"], started, moved))
                pending.append((anchor, source, ref["position"], started, moved))
    return ancestors


def _reaches(times, pairs):
    """時点を指定した指示が、引き継いだ時点に及ぶか。時点を移した行と時点の分からない行は及ぶ側にする。"""
    return not times or any(slot is None or at is None or slot in times or at in times for slot, at in pairs)


def _inherited(rx, events, editions):
    """確認した継続で引き継いだ元の行への、別の処方の指示を(今回の行番号, 指示の添字)で返す。"""
    pid = rx["prescription_id"]
    ancestors = _lineage(rx, editions)

    def same(rows, ref):
        return any(history._same_row(source, pos, ref, editions) for source, pos, *_ in rows)

    for index, event in enumerate(events):
        relation, before, after = event["item"]["relation"], event["before"], event["after"]
        if event["prescription_id"] == pid or relation not in history._CHANGING or not before:
            continue
        for anchor, rows in ancestors.items():
            # 系譜の行を変更後の行にする指示(途中の継続など)は、今回の薬を止めていない。
            if after and relation not in ("stop", "hold") and same(rows, after):
                continue
            if any(history._same_row(source, pos, before, editions) and history.stops_after(events, index, since)
                   and _reaches(event["item"].get("timings"), pairs) for source, pos, since, pairs in rows):
                yield anchor, index


def _change_id(course, event):
    """転院の記録を足したり外したりしても、指示の番号がずれないようにする。"""
    ident, item = course["prescription_id"], event["item"]
    if item["relation"] == CARE_TRANSFER:
        return f"transfer:{ident}:{item['position']}"
    return f"rx:{ident}:{len(dose_changes(course['medication_changes'][:event['number']]))}"


def _changes(db, rx, courses, ctx, basis, editions):
    pid = rx["prescription_id"]
    for row in (*basis["dispensing_records"], *basis["stale_unmatched"]):
        pos = row.get("position")
        edge_pos = pos if pos is not None else row.get("reviewed_position")
        edge_src = row.get("source_position")
        if edge_pos is None and edge_src is None:
            raise ValueError
        pos_key = edge_pos if edge_pos is not None else 0
        src_key = edge_src if edge_src is not None else 0
        item = dict(change_id=f"dispensing:{row['read_source_id']}:{pos_key}:{src_key}",
                    prescription_id=pid, axes=["current_quantity"], digest=payload_hash(row))
        if pos is not None:
            item["target_ids"] = [pos]
        yield item
    events, referenced = review._events(db, rx["patient_id"], courses, include_transfers=True)
    inherited = defaultdict(set)
    for n, index in _inherited(courses[pid], events, {**referenced, **{
            (key, course["version"]): course for key, course in courses.items()}}):
        inherited[index].add(n)
    for index, event in enumerate(events):
        item, ident, before = event["item"], event["prescription_id"], event["before"]
        prior = item.get("previous", {})
        if prior.get("prescription_id", ident) == pid and prior and (not before or before["version"] != rx["version"]):
            # The ordinal on a historical edition cannot be applied to a newly ordered prescription.
            # 転院を足しただけの版は、共通の履歴判定が現行の行に結び付けている。
            raise ValueError
        lines = {ref["position"] for ref in (before, event["after"]) if ref and ref["prescription_id"] == pid}
        lines |= inherited.get(index, set())
        if lines:
            yield dict(change_id=_change_id(courses[ident], event), kind=item["relation"],
                       digest=payload_hash([item, event["issues"], event["slots"]]),
                       target_ids=sorted(rx["lines"][n - 1]["position"] for n in lines))
    if rx["prescription_kind"] != "regular":
        return
    refs = review.regular_references(db, rx["patient_id"], rx)
    keys = [r["position"] for r in rx["lines"]]
    carried = carryover.read(db, rx, refs, ctx, row_keys=keys)
    if "failed" in carried["history"].values():
        raise ValueError
    changes, used = _carried(db, rx, refs, carried["rows"])
    editions.extend(used)
    yield from changes


def _read(db, patient, pid, ctx):
    session = ctx.actor_context or {}
    actor = session.get("staff_id")
    if session.get("auth_method") != "session" or not positive(actor):
        raise ValueError
    staff.require_pharmacist(db, actor, ctx.registry)
    homecare_links.require_patient_scope(db, patient, ctx.allowed)
    data = residual.read(db, patient, pid, allowed=ctx.allowed)
    rx = prescriptions.prescription(db, pid, for_review=True, positions=True, include_instruction_state=True,
                                    include_empty_instructions=True)
    if (not rx["lines"] or rx.get("unreadable_targets") or rx["instruction_state"] not in ("empty", "cleared", "present")
            or any(line.get("unreadable_direction") for line in rx["lines"])):
        raise ValueError
    basis = dispensing.read_basis(db, patient, pid, actor=actor, allowed=ctx.allowed, expected_version=data["version"])
    series = history.series_key(sources.key_of(db, rx), rx["institution"], rx["department"])
    scope = {h["prescription_id"]: h for h in prescriptions.history_headers(db, patient)
             if history.series_key(h["source_key"], h["institution"], h["department"]) == series}
    if pid not in scope:
        raise ValueError
    # A different institution can discontinue a line of this prescription.
    courses = review._active(db, patient, {pid})
    if not history.readable_changes(courses):
        raise ValueError
    receipts = [tuple(r) for r in db.execute(
        "SELECT receipt_id,version,cancelled_at FROM pharmacy_rx_receipts "
        "WHERE patient_id=? AND prescription_id=? ORDER BY receipt_id", (patient, pid))]
    lines = []
    for n, line in enumerate(rx["lines"], 1):
        instructions = [i for i in rx["instructions"] if n in positions(i["targets"], rx["lines"], rx["prep_groups"])]
        groups = [g for g in rx["prep_groups"] if n in g["positions"]]
        mix = rx["mixes"][line["mix_no"] - 1] if line.get("mix_no") else None
        lines.append(dict(position=line["position"], digest=payload_hash([line, instructions, groups, mix])))
    paper = dict(prescription_id=pid, issued_on=rx["issued_on"], lines=lines,
                 receipt_instruction=payload_hash([receipts, basis["original_instructions"]]),
                 instruction_digest=payload_hash([rx.get(k) for k in ("prescription_kind", "paper_origin", "received_at")]))
    papers = [paper, *(dict(prescription_id=k, issued_on=h["issued_on"], version=h["version"],
                           target_ids=[line["position"] for line in lines])
                       for k, h in scope.items() if k != pid and h["issued_on"] == rx["issued_on"])]
    targets = list(_targets(rx))
    defaults = prep.defaults(db, patient, 1, end=rx["issued_on"])
    editions = []
    changes = [*_default_rows(rx, targets, defaults), *_changes(db, rx, courses, ctx, basis, editions)]
    return dict(patient_id=patient, prescription_id=pid, version=data["version"], staff_id=actor,
                staff_role=staff.PHARMACIST, source_key=payload_hash(series),
                authorized=True, source_in_scope=True, registered=True, fetch_status="ok",
                revision=payload_hash([data["revision"], basis["revision"], editions, defaults]), targets=targets, prescriptions=papers,
                counts=list(_counts(data, targets)), visits=data["visits"], supply=list(_supply(data)),
                inquiries=list(_inquiries(basis, scope)), observations=list(_observations(db, data, rx, courses)),
                changes=changes)


def read(db, patient, prescription, *, ctx):
    """Return a trusted in-memory snapshot or None. Never serialize this as an API response."""
    try:
        with nullcontext() if db.in_transaction else read_snapshot(db):
            return _read(db, record_id(patient), record_id(prescription), ctx)
    except (sqlite3.Error, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RuntimeError):
        return None


def compare(adopted, current):
    """Only accept snapshots produced by read in the server's trusted context."""
    if (adopted and current and adopted["prescription_id"] == current["prescription_id"]
            and current["version"] >= adopted["version"]):
        result = recheck.compare_snapshots(adopted, current)
        if result["comparable"]:
            return result
    return dict(status="uncomparable", comparable=False, revision_changed=None,
                boundary_reasons=["fetch_failed"], targets={}, groups={}, shared_rps={})
