"""今回の処方日を基準に、前回の定期の版と薬ごとの引継ぎ元を特定する。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
import json

from homecare_records import InvalidFields, calendar_date, record_id
from homecare_store import Conflict
from mcs_util import positive, search_fold
import pharmacy_care_transitions as transitions
from pharmacy_change_impact import _EVENTS, archived_prescriptions, audit_batch, audited_prescriptions
import pharmacy_copy as copying
import pharmacy_directions as directions
from pharmacy_expected import line_timings, resolve_line_timings
import pharmacy_fill_basis as fill_basis
from pharmacy_instructions import course_line_keys
import pharmacy_medication_changes as medication
from pharmacy_paper_lifecycle import trace_positions
import pharmacy_prescriptions as prescriptions
from pharmacy_rx_products import product_key, valid_product_code
import pharmacy_sources as sources


def _series(key, department):
    """統合後の処方元と、処方に記録された診療科を組にする。"""
    return key, search_fold(department or "")


def series_key(key, institution, department):
    """紐付け済みの処方は診療科ごと、未紐付けの記録は従来どおり記載の表記ごとに分ける。"""
    if key is None:
        return None, sources.group_key(key, institution, department)
    return _series(key, department)


def _item_series(item):
    return series_key(item["effective_source_id"], item["institution"], item["department"])


def _used(db, patient, headers, raw):
    """受付内の使用済み処方または版付きの元行。別の処方まで除外しない。"""
    if not isinstance(raw, str):
        raise ValueError("bad_request")
    whole, requested = set(), defaultdict(set)
    for token in raw.split(",") if raw else ():
        key, *parts = map(record_id, token.split(":"))
        if not parts:
            whole.add(key)
        elif len(parts) == 2:
            version, position = parts
            requested[key, version].add(position)
        else:
            raise ValueError("bad_request")
    # 有効な見出しにない取消分も、同じ患者で取り違えのない記録だけを確認する。
    by_id = {row["prescription_id"]: row for row in headers}
    missing = (whole | {key for key, _ in requested}) - by_id.keys()
    voided = medication.load_courses(db, patient, missing)
    if missing != voided.keys():
        raise ValueError("not_found")
    rows, changed = defaultdict(set), defaultdict(dict)
    for (key, version), positions in requested.items():
        header = by_id.get(key) or voided[key]
        if key in by_id and version == header["version"]:
            rows[key].update(positions)
            continue
        # 使用時の版を一度だけ読み、名称を消した後も元の系列を保留する。行番号を現行版に移さない。
        prior = archived_prescriptions(db, dict(header), version).get(version)
        if not prior or prior.get("voided_at") is not None:
            raise Conflict("version_conflict")
        if max(positions) > len(prior["lines"]):
            raise ValueError("bad_request")
        original = _source(db, prior)
        if original[0] is None:
            raise Conflict("version_conflict")
        changed[original][key] = header
        if key in by_id and header["source_key"] is not None:
            changed[_series(header["source_key"], header["department"])][key] = header
    counts = prescriptions.course_counts(db, list(rows))
    if any(max(positions) > counts.get(key, (0, 0))[1] for key, positions in rows.items()):
        raise ValueError("bad_request")
    return whole, rows, changed


def _reference(row, reason):
    return {"prescription_id": row["prescription_id"], "version": row["version"],
            "issued_on": row["issued_on"], "reason": reason}


def _unresolved(rows, directory):
    """受付と登録前後で同じ処方元・診療科を照合できるようにする。"""
    for row, reason in rows:
        ref = dict(_reference(row, reason), institution=row["institution"], department=row["department"],
                   effective_source_id=row["source_key"])
        target = directory.get(row["source_key"])
        if target and sources.fold_of(target["name"], target["department"]) != sources.fold_of(
                row["institution"], row["department"]):
            ref.update(merged_institution=target["name"], merged_department=target["department"])
        yield ref


def renewals(records, issues):
    """開始案の途中でも定期を発行日ごとに特定する。従来の on だけの照会は同日の最終登録を使う。"""
    by_day = defaultdict(list)
    for row in records:
        by_day[row["issued_on"]].append(row)
    selected = {}
    for day, papers in by_day.items():
        if issues is not None and len(papers) > 1:
            # 選べない日も全件の版を照合結果と revision に残す。
            issues.extend(_reference(row, "multiple_papers") for row in papers)
        else:
            selected[day] = papers[-1]["prescription_id"], papers[-1]["version"]
    return selected


def readable_changes(courses):
    """保存時の形式と自処方の行番号を検査してから、変更指示を時点別に照合する。"""
    for rx in courses.values():
        if "medication_changes" not in rx:
            continue
        changes = rx["medication_changes"]
        if not isinstance(changes, list) or not changes:
            return False
        for item in changes:
            try:
                if medication._shape(item, "medication_changes") != item:
                    return False
            except InvalidFields:
                return False
            previous = item.get("previous", {})
            if (item.get("position", 0) > len(rx["lines"])
                    or "prescription_id" not in previous and previous.get("position", 0) > len(rx["lines"])):
                return False
    return True


def _series_issues(item, records, source, issued_on, on, through):
    """同じ交付日のID順を選択の根拠にしない。別紙だけでは別系列とは限らない。"""
    if not issued_on:
        yield _reference(item, "issued_on_required")
    elif item["issued_on"] > on:
        yield _reference(item, "source_after_start")
    if not source:
        yield _reference(item, "source_unknown")
    elif search_fold(source["department"]) != search_fold(item["department"]):
        yield _reference(item, "department_changed")
    basis = item.get("fill_basis", {})
    if basis.get("review") or any(peer["relation"] == "same_document" for peer in basis.get("same_day", ())):
        yield _reference(item, "fill_review")
    for row in records:
        issued = row["issued_on"]
        if (row["prescription_id"] == item["prescription_id"] or issued < item["issued_on"]
                or issued_on and issued > max(through, issued_on)):
            continue
        if row["source_key"] is None:
            yield _reference(row, "source_unknown")
        elif issued == issued_on:
            yield _reference(row, "same_day")
        elif issued == item["issued_on"]:
            yield _reference(row, "multiple_papers")
        elif issued <= on and row["prescription_kind"] == "regular":
            yield _reference(row, "newer_regular")
        elif not row["prescription_kind"]:
            yield _reference(row, "kind_unknown")


def current_editions(db, current):
    """複製元の行と訂正前の処方日を、同じ患者・処方の一意な保存記録で照合する。"""
    if not current or not current.get("prescription_id"):
        return {}
    corrected = current.get("issued_on_basis") == "corrected"
    if not corrected and not current.get("copied_from"):
        return {}
    version = current.get("version", current.get("current_version"))
    editions = audited_prescriptions(db, current, version, retained_rows=True)
    if corrected and (len(editions) != version or any(not calendar_date(rx.get("issued_on")) for rx in editions.values())):
        return None
    return editions


def _former_regular_days(db, editions, latest):
    """訂正前の定期と同日に出た別紙は、処方日を後ろへ移しても自動で引継ぎ元にしない。"""
    days = {row["issued_on"] for row in latest.values()}
    merged, prior = {}, set()
    for row in editions.values():
        if (row.get("voided_at") is not None or row.get("prescription_kind") != "regular"
                or row.get("issued_on") not in days):
            continue
        source = row.get("source_id")
        if source not in merged:
            merged[source] = sources.key_of(db, row)
        key = series_key(merged[source], row.get("institution"), row.get("department"))
        prior.add((key, row["issued_on"]))
    return prior


def choices(db, patient, headers, issued_on, on, through, used, current, editions):
    """同じスナップショットで直近の定期を検査し、読めない最新版を飛ばさない。"""
    whole, rows, changed = _used(db, patient, headers, used)
    cutoff = date.max
    if issued_on:
        cutoff = date.fromisoformat(issued_on)
        if cutoff == date.min:
            if changed:
                raise Conflict("version_conflict")
            return {"previous": [], "unresolved": []}
        cutoff -= timedelta(days=1)
    last = cutoff.isoformat()
    current_id = current.get("prescription_id") if current else None
    directory = {row["source_id"]: row for row in sources.for_patient(db, patient)}
    records, latest = defaultdict(list), {}
    names = defaultdict(dict)
    unlinked = [(row["institution"], row["department"]) for row in headers if row["source_key"] is None]
    spellings = sources.find_many(db, unlinked)
    for row in headers:
        if row["prescription_id"] == current_id:
            continue
        key = series_key(row["source_key"], row["institution"], row["department"])
        records[key].append(row)
        if row["source_key"] is not None and row["institution"]:
            names[key][search_fold(row["institution"])] = row["institution"]
        # 同じ表記でも紐付け前の記録を自動で統合しない。重なり得る系列には確認を求める。
        if row["source_key"] is None and (found := spellings.get((row["institution"], row["department"]))):
            records[series_key(found, row["institution"], row["department"])].append(row)
        if row["prescription_kind"] == "regular" and row["issued_on"] <= last:
            latest[key] = row
    unresolved = [(row, "same_day") for row in headers
                  if row["prescription_id"] != current_id and row["issued_on"] == issued_on
                  and series_key(row["source_key"], row["institution"], row["department"]) not in latest]
    former_days = _former_regular_days(db, editions, latest)
    withheld = {}
    for key, row in list(latest.items()):
        if (key, row["issued_on"]) in former_days:
            unresolved.append((latest.pop(key), "multiple_papers"))
            # 訂正前の処方日と重なる全ての定期を、試算時の中止照合用に限って残す。
            withheld[key] = {peer["prescription_id"] for peer in records[key]
                             if peer["issued_on"] == row["issued_on"] and peer["prescription_kind"] == "regular"
                             and peer["source_key"] is not None}
    result = sources.selected_regular(db, patient, [row["prescription_id"] for row in latest.values()], series_key)
    for item in result["previous"]:
        key = _item_series(item)
        latest.pop(key, None)
        item["issues"] = list(_series_issues(item, records[key], directory.get(item["effective_source_id"]),
                                             issued_on, on, through))
        for row in changed.get(key, {}).values():
            item["issues"].append(_reference(row, "previous_changed"))
        ident = item["prescription_id"]
        item["used_positions"] = (list(range(1, item["drug_count"] + 1)) if ident in whole
                                  else sorted(rows.get(ident, ())))
    unresolved.extend((row, "unreadable") for row in latest.values())
    if withheld and current:
        result["withheld_regulars"] = withheld.get(_source(db, current), set())
    result["unresolved"] = list(_unresolved(unresolved, directory))
    entries = result["previous"] + result["unresolved"]
    if changed:
        # 対象の処方を指定した照合はその系列だけを検査。一覧では別系列の候補や保留理由を残す。
        targets = [_source(db, current)] if current else map(_item_series, entries)
        if not any(series[0] is not None and series not in changed for series in targets):
            raise Conflict("version_conflict")
    for item in entries:
        known = {search_fold(item["institution"]), search_fold(item.get("merged_institution"))}
        aliases = [name for fold, name in names.get(_item_series(item), {}).items() if fold not in known]
        if aliases:
            item["source_aliases"] = aliases
    return result


def _source(db, values):
    """未統合の保存済み処方を表記から別の処方元に結び付けない。"""
    department = (values.get("department") or "").strip()
    if values.get("prescription_id"):
        key = sources.key_of(db, values)
    else:
        key = sources.find(db, (values.get("institution") or "").strip(), department)
    return _series(key, department)


def _matches(item, source):
    return item["effective_source_id"] is not None and _item_series(item) == source


def _series_holds(result, current, series, item):
    """処方全体の保留を集める。未紐付けの表記一致は保留の根拠に限り、元行を選ぶ根拠にしない。"""
    spelling = sources.fold_of(current["institution"], current["department"])

    def applies(row):
        if row["effective_source_id"] is not None:
            return _matches(row, series)
        return (spelling and sources.fold_of(row["institution"], row["department"]) == spelling
                and (not item or row["issued_on"] >= item["issued_on"]))

    for ref in result["unresolved"]:
        if "prescription_id" not in ref:
            yield ref
        elif applies(ref):
            yield _reference(ref, ref["reason"])
    for row in result["items"]:
        if applies(row):
            yield from row["issues"]


def shared_rps(lines):
    """同じ処方版の中で、用法補足を複数の薬が共有する剤番号を返す。"""
    counts = Counter(line["rp_no"] for line in lines if positive(line.get("rp_no")))
    return {number for number, count in counts.items() if count > 1}


def dosage_issue(line, slots, *, shared):
    """定期候補と今回の入力を、旧指示と同じ用量・回数の条件で照合する。"""
    if not copying.comparable(line):
        return "dosage"
    if not directions.timing_count_matches(line, slots, shared=shared):
        return "timing_count"
    return None


def comparison_line(line):
    """用法マスタで確かめた時点は照合にだけ使い、原本や保存用の明細は変更しない。"""
    direction = line.get("direction")
    if line.get("timings") or not isinstance(direction, dict) or not direction.get("form"):
        return line
    slots = resolve_line_timings(line)
    return dict(line, timings=sorted(slots)) if slots else line


def continuation_keys(lines):
    """日数・期間・原本の行番号を外し、継続候補と採用後の再確認で同じ条件を比べる。"""
    projected = [dict(comparison_line(line), days=None, started_on=None, ended_on=None, origin_position=None)
                 for line in lines]
    return course_line_keys(projected)


def _identities(lines, *, untimed=False):
    """日数と期間を外しても前後で一意な行だけを使う。重複の並び順は対応の根拠にならない。

    untimed は転院の引継ぎ用。服用時点の指定がない行も、同じ内容で一意なら対応させる。
    """
    shared = shared_rps(lines)
    for line, key in zip(lines, continuation_keys(lines), strict=True):
        direction = line.get("direction")
        if (line.get("code_system") not in ("mhlw_medicine", "yj")
                or not valid_product_code(line["code_system"], line.get("drug_code")) or not line.get("drug_name")):
            yield None, "product"
        elif (line.get("unreadable_direction") or not direction or direction.get("form") == "9"
              or not direction.get("code") or not line.get("usage")
              or (slots := resolve_line_timings(line)) is None or not (slots or untimed)
              or line.get("line_kind") == "injection" and not line.get("route")):
            yield None, "direction"
        elif len(key) != 1:
            # course_line_keys は重複にだけ位置と並びを付ける。この照合ではそれを使わない。
            yield None, "ambiguous_line"
        elif issue := dosage_issue(line, slots, shared=line.get("rp_no") in shared):
            yield None, issue
        else:
            yield key, None


def correction_keys(rx, *, untimed=False):
    """同一処方の版を比べるときだけ、引継ぎのキーにその版の原本行を添える。"""
    lines = copying.registered_lines(rx)
    origins = trace_positions(rx.get("paper_origin"), lines)
    return [(key, origins[i] if origins else None) for i, (key, _) in enumerate(_identities(lines, untimed=untimed))]


def _needs_fill_review(rx):
    paper = rx.get("paper_origin") or {}
    corrected = rx.get("paper_origin_basis", paper.get("basis")) == "corrected"
    return fill_basis.needs_review(paper, corrected=corrected)


def check_fills(item, records, courses):
    """処方日の指定にかかわらず、複製元と開始日の候補範囲にある定期の原指示を確かめる。"""
    for row in (item, *records):
        if _needs_fill_review(courses[row["prescription_id"]]):
            issue = _reference(row, "fill_review")
            if issue not in item.get("issues", ()):
                item.setdefault("issues", []).append(issue)


def _confirmed_anchor_positions(rx):
    """当該処方で継続（元の行を指す総量変更を含む）・新規・再開を確認した行番号を返す。"""
    return {
        c["position"] for c in rx.get("medication_changes", ())
        if positive(c.get("position")) and c.get("confirmation") == "confirmed"
        and (c.get("role") in ("continue", "new") and c.get("relation") in ("none", "resume")
             or c.get("role") == "continue" and c.get("relation") == "total" and c.get("previous"))
    }


def _non_continuable_source_positions(db, source):
    """全行複製元でそのまま定期継続とみなせない行番号を返す。"""
    src_lines = copying.registered_lines(source)
    all_positions = set(range(1, len(src_lines) + 1))
    if source.get("prescription_kind") != "regular" or source.get("unreadable_targets"):
        return all_positions
    sid, sver = source["prescription_id"], source["version"]
    older_refs = {
        (sid, prev["version"]) for c in source.get("medication_changes", ())
        if isinstance(prev := c.get("previous"), dict) and prev.get("prescription_id") == sid
        and positive(prev.get("version")) and prev["version"] != sver
    }
    older = medication.source_editions(db, {sid: source}, older_refs) if older_refs else {}
    flagged = set()
    for c in source.get("medication_changes", ()):
        pos = c.get("position")
        if positive(pos) and (
                c.get("role") in ("temporary", "bridge", "unknown")
                or c.get("relation") in ("stop", "hold", "replace", "switch", "unknown")
                or c.get("ends_on")
                or c.get("confirmation") != "confirmed"):
            flagged.add(pos)
        prev = c.get("previous")
        if isinstance(prev, dict) and positive(prev.get("position")) and (
                c.get("relation") in ("stop", "hold", "replace", "switch", "total", "unknown")
                or c.get("confirmation") != "confirmed"):
            if "prescription_id" not in prev or (prev.get("prescription_id") == sid and prev.get("version") == sver):
                flagged.add(prev["position"])
            elif prev.get("prescription_id") == sid:
                old_rx = older.get((sid, prev.get("version")))
                old_lines = copying.registered_lines(old_rx) if old_rx else ()
                if not old_rx or not (1 <= prev["position"] <= len(old_lines)):
                    return all_positions
                target_prod = medication.product(old_lines[prev["position"] - 1])
                if target_prod is None:
                    return all_positions
                flagged.update(i for i, line in enumerate(src_lines, 1) if medication.product(line) == target_prod)
    return flagged


# 元の行の量や継続を別の行へ移すか外す指示。併用追加は元の行を残す。
_CHANGING = ("stop", "hold", "switch", "replace", "total", "resume", "none", "unknown")


def _row_key(ref):
    return ref["prescription_id"], ref["version"], ref["position"]


def _same_row(source, position, before, editions):
    """指示が指す行と系譜の行を比べる。版が違い、同じ製品の行を一つに決められなければ時点の重なる行を含める。"""
    if before["prescription_id"] != source["prescription_id"]:
        return False
    if before["version"] == source["version"]:
        return before["position"] == position
    other = editions.get((before["prescription_id"], before["version"]))
    if not other:
        return False
    mine, theirs = copying.registered_lines(source), copying.registered_lines(other)
    line, named = mine[position - 1], theirs[before["position"] - 1]
    drug = medication.product(line)
    if drug is None or drug != medication.product(named):
        return False
    keys, peers = correction_keys(source), correction_keys(other)
    (old, origin), (new, target) = keys[position - 1], peers[before["position"] - 1]
    if origin and target and origin != target:
        return False
    if old and old == new or all(sum(medication.product(row) == drug for row in rows) == 1 for rows in (mine, theirs)):
        return True
    # どちらかの版にそのまま残る行は別の行。用量などが変わって残らない行は、時点が重なれば確認する。
    if new and any(key == new for key, _ in keys) or old and any(key == old for key, _ in peers):
        return False
    slots, named_slots = set(line_timings(line)), set(line_timings(named))
    return not slots or not named_slots or bool(slots & named_slots)


def _moment(item, before, after):
    """指示が効力を持つ時点。開始日が未記入の指示は、どの継続よりも古いと決めつけない。"""
    if not item.get("starts_on"):
        return "9999-99-99", -1
    slots = item.get("timings") or [*after, *(() if item["relation"] == "resume" else before)]
    first = item.get("first_timing") or min(slots, key=medication.SLOTS.index, default=None)
    return item["starts_on"], medication.SLOTS.index(first) if first else -1


def continuations(rx):
    """継続・再開・新規を確認した行番号と、その指示の全件。指示は (指定した元の行、指示)で、新規は元の行がない。"""
    confirmed = _confirmed_anchor_positions(rx)
    found = defaultdict(list)
    for change in medication.dose_changes(rx.get("medication_changes")):
        if (pos := change.get("position")) in confirmed and change.get("confirmation") == "confirmed":
            previous = change.get("previous") if change.get("role") == "continue" else None
            ref = previous and {"prescription_id": rx["prescription_id"], "version": rx["version"], **previous}
            found[pos].append((ref, change))
    return dict(found)


# 系譜は (今回の行の服用時点, 辿っている行の服用時点) の組で辿る。None は時点を特定できないことを表す。
def own_slots(line):
    return frozenset((slot, slot) for slot in line_timings(line) or (None,))


def carried_slots(pairs, here, there):
    """行の時点 here で辿っている組を、引き継ぎ元の行の時点 there へ移す。

    同じ時点があればその時点だけに対応させる。無い時点は、元の行にだけある時点から移したとみなし、
    それも無ければ(時点を増やした)元の行の全時点に対応させる。
    """
    there = frozenset(there)
    if not there:
        return frozenset((slot, None) for slot, _ in pairs)
    moved = there - frozenset(here)
    found = set()
    for slot, at in pairs:
        if at in there:
            found.add((slot, at))
        else:
            found.update((slot, other) for other in (at and moved) or there)
    return frozenset(found)


def carried_to_rows(pairs, here, rows, declared=None):
    """引き継ぎ元の候補 rows(行番号と服用時点)ごとに、対応する組を返す。

    候補全体の時点と対応させるので、同じ時点を持つ行がある時点は別の時点の行へ結び付けない。同じ時点の
    候補が複数あればすべてに、時点の無い候補には全部の組に対応させる。元の番号で申告された行 declared の
    時点が今回の行に残っていなければ、移した時点はその行にも対応させる。
    """
    mapped = carried_slots(pairs, here, {slot for slots in rows.values() for slot in slots})
    found = {key: frozenset(pair for pair in mapped if pair[1] in slots) if slots
             else carried_slots(pairs, here, ()) for key, slots in rows.items()}
    if declared is not None and set(rows[declared]) - set(here):
        found[declared] |= carried_slots(pairs, here, rows[declared])
    return {key: matched for key, matched in found.items() if matched}


def split_changes(changes, pairs):
    """確認した指示が受け持つ時点と、どの指示も及ばない時点に分ける。

    時点を指定した指示は、その時点の組だけを受け持つ。指定する時点は保存時の検査で今回の行に含まれる。
    """
    parts = [(ref, change, frozenset(pair for pair in pairs
                                     if not (times := change.get("timings")) or pair[1] in (None, *times)))
             for ref, change in changes]
    return ([part for part in parts if part[2]],
            pairs - frozenset().union(*(covered for _, _, covered in parts)))


def since_continued(change, before, after):
    """継続・再開の指示が元の行から引き継ぎ始めた時点。直接の照合と同じく両方の行の時点から決める。"""
    return _moment(change, line_timings(before) if before else (), line_timings(after))


def stops_after(events, index, since, pair=()):
    """同じ日なら最初の時点だけでなく、継続の対象になった時点にも指示が及ぶかを見る。"""
    event = events[index]
    item = event["item"]
    start = _moment(item, event["slots"]["before"], event["slots"]["after"])
    if start >= since[:2]:
        return True
    if start[0] != since[0]:
        return False
    times = item.get("timings")
    # 朝から夕へ移った薬などは、元の時点を指定した中止も移動後の時点で照合する。
    if times and not any(slot in times for slot in pair):
        return False
    # 写しで時点が再び動いても、継続した行の当日の時点を忘れない。
    # ここでだけ参照し、中止に明記された時点の範囲は広げない。
    return any(slot and medication.SLOTS.index(slot) >= since[1] for slot in (*pair, *since[2:]))


def _continued_slots(pairs, since, change, before, line):
    """継続の境界を決めた行の時点と、さらに元へ辿る時点を分けて残す。"""
    start = since_continued(change, before, line)
    here, there = line_timings(line), line_timings(before)
    for pair in pairs:
        if start < since[:2]:
            boundary = since
        elif start == since[:2]:
            boundary = (*start, *sorted(set(since[2:]) | {pair[1]}, key=lambda s: s or ""))
        else:
            boundary = (*start, pair[1])
        yield boundary, carried_slots((pair,), here, there)


def _copy_stops(ancestors, unread, mine, events, editions):
    """系譜の行に及び得る別の処方の指示を、今回の行番号、指示の添字、元の行、今回の時点と元の行の時点で返す。

    指示が直接指した行と、継続などで判断を引き継いだ行の両方を、時点別の判定で後から絞る。
    """
    for anchor in ancestors.keys() | unread.keys():
        reached = defaultdict(lambda: defaultdict(set))

        def add(key, pairs, since):
            for pair in pairs:
                reached[key][pair].add(since)

        def add_named(before, pairs, slots, since):
            add(_row_key(before), carried_slots(pairs, slots, line_timings(before["line"])), since)

        for source, position, since, pairs in ancestors.get(anchor, ()):
            slots = line_timings(source["lines"][position - 1])
            add((source["prescription_id"], source["version"], position), pairs, since)
            for event in events:
                before = event["before"]
                if before and _same_row(source, position, before, editions):
                    add_named(before, pairs, slots, since)
        for drug, slots, since, pairs in unread.get(anchor, ()):
            # 系譜を読めない行は、同じ製品の行への指示を時点に限って確認する。
            for event in events:
                if event["before"] and medication.product(event["before"]["line"]) == drug:
                    add_named(event["before"], pairs, slots, since)
        for index, event in enumerate(events):
            relation, after = event["item"]["relation"], event["after"]
            if event["prescription_id"] in mine or relation not in _CHANGING:
                continue
            # 系譜の行そのものが指示の変更後の行なら、その指示は今回の薬を止めていない。
            if after and relation not in ("stop", "hold") and (_row_key(after) in reached or any(
                    _same_row(source, position, after, editions)
                    for source, position, *_ in ancestors.get(anchor, ()))):
                continue
            for key, pairs in reached.items():
                for (slot, at), starts in pairs.items():
                    if any(stops_after(events, index, when, (slot, at)) for when in starts):
                        yield anchor, index, key, slot, at


def adopted_rows(rx, targets):
    """日付の採用が検証済みの行だけに、採用元の行番号を対応させる。"""
    rows = {item["target"]: item["source"] for item in targets}
    return [rows.get(n) for n in range(1, len(rx["lines"]) + 1)]


def _adopted(db, rx, first):
    """作成監査の引継ぎで日付を採用した行と、登録時点の採用元の版。手入力の行は None。"""
    carried = first.get("carryover")
    targets = carried.get("targets") if isinstance(carried, dict) else None
    source = carried.get("prescription_id") if targets else None
    if not positive(source):
        return None
    edition = adoption_edition(db, rx, source)
    return edition and (*edition, adopted_rows(first, targets))


def adoption_edition(db, rx, source):
    """採用元の版を保存しなかった監査では、今回の登録直前の版を同じ患者の履歴から読む。"""
    found = db.execute("""
        SELECT json_extract(s.after_json,'$.version') FROM audit_events c JOIN audit_events s
          ON s.kind IN (SELECT value FROM json_each(?)) AND s.entity_id=? AND s.event_id<c.event_id
        WHERE c.entity_id=? AND c.kind='pharmacy.prescription.create'
          AND CASE WHEN json_valid(s.after_json) THEN json_extract(s.after_json,'$.patient_id')=? END
        ORDER BY s.event_id DESC LIMIT 1""",
        (json.dumps(["pharmacy.prescription." + name for name in _EVENTS]), source, rx["prescription_id"],
         rx["patient_id"])).fetchone()
    return found and (source, found[0])


def holds(decisions, timing, index, row):
    """指示 index が、その服用時点で元の行を外すか判断待ちにしているか。"""
    state = decisions[timing].get(row)
    return bool(state and (index in state.blocked or index in state.pending))


def _edition(db, patient, prescription_id, version):
    live = medication.load_courses(db, patient, {prescription_id}).get(prescription_id)
    return live and medication.source_editions(db, {prescription_id: live},
                                               {(prescription_id, version)}).get((prescription_id, version))


def _match_rows(src_lines, cur_lines, links, raw_ids, created, copied):
    """申告と一意な一致で対応しなかった行に、同じ製品の写し元の行を足す。links を書き換える。"""
    new = set()
    for index, line in enumerate(cur_lines):
        first_pos = created[index]
        if not isinstance(raw_ids, list) or first_pos is None or first_pos > len(raw_ids):
            continue
        cand = raw_ids[first_pos - 1]
        if cand is None:
            new.add(index)
        elif (links[index] is None and positive(cand) and cand <= len(src_lines)
                and medication.product(line) == medication.product(src_lines[cand - 1])):
            links[index] = cand
    # 写し元の行に対応済みの行があれば、後から足した同じ薬の行をその行へは結び付けない。
    claimed = {pos for pos in links if pos is not None}
    spare = defaultdict(set)
    for index, line in enumerate(src_lines, 1):
        # 日付の引継ぎで対応が切れた行は、採用元として記録した行だけから探す。
        if (copied or index in raw_ids) and index not in claimed and (key := medication.product(line)) is not None:
            spare[key].add(index)
    for index, line in enumerate(cur_lines):
        drug = medication.product(line)
        if (linked := links[index]) is None:
            if index not in new:
                links[index] = spare.get(drug, set()) if drug is not None else "unknown"
            continue
        # 前回Doで行をまとめると番号は1行しか残らないので、その行に無い時点は持っている行で補う。
        lacking = set(line_timings(line)) - set(line_timings(src_lines[linked - 1]))
        if not lacking or drug not in spare:
            continue
        slots = {n: set(line_timings(src_lines[n - 1])) for n in spare[drug]}
        # 消した行の時点を新しい時点へ移した場合も、番号を残した行だけが元とは限らない。
        # どの行から移せるかは、番号を送らない場合と同じ carried_to_rows で時点ごとに絞る。
        if lacking.difference(*slots.values()):
            others = sorted(slots)
        else:
            others = sorted(n for n, times in slots.items() if lacking & times)
        if others:
            links[index] = linked, *others


def _links(db, cur, stopping, *, correcting=False):
    """指示のない引継ぎ(複製と日付の引継ぎ)で、各行が写し元の何行目かを作成監査から特定する。

    戻り値は (状態, 写し元の版, 行ごとの写し元の行, 行指定の写しか)。状態は "linked"・"lost"(監査や写し元を
    確認できない)・"end"。行の値は行番号、写していない行は None、対応を特定できない行は同じ製品の候補の集合、
    製品も分からない行は "unknown"。元の番号の行にない時点があれば、元の番号を先頭に、
    その時点を持つ行や、移動前の候補となる同じ製品の行を並べた組。
    """
    through = cur["version"] - 1 if correcting else cur["version"]
    versions = audited_prescriptions(db, cur, through, retained_rows=True)
    if not through or len(versions) != through or not all(n in versions for n in range(1, through + 1)):
        return "lost", None, None, False
    if correcting:
        # 訂正も保存後と同様に作成時の写し元と照合する。直前の版を別処方とみなさない。
        versions[cur["version"]] = cur
    first = versions[1]
    if "regular_copy" in first and not stopping:
        return "end", None, None, False
    copied = cur.get("copied_from") is not None
    if copied:
        origin = first.get("copy_origin") or cur.get("copy_origin")
        src_id = cur["copied_from"]
        src_ver = origin.get("source_version") if isinstance(origin, dict) else None
        request = first.get("regular_copy")
        raw_ids = request.get("positions") if isinstance(request, dict) else first.get("copy_row_ids")
    elif adopted := _adopted(db, cur, first):
        src_id, src_ver, raw_ids = adopted
    else:
        return "end", None, None, False
    src = _edition(db, cur["patient_id"], src_id, src_ver) if positive(src_id) and positive(src_ver) else None
    if not src:
        return "lost", None, None, False
    src_lines = copying.registered_lines(src)
    cur_lines = copying.registered_lines(cur)
    # 作成時の行番号を訂正・期間確定の後にも追い、手入力と指定した行を独立させる。
    created = _followed([versions[n] for n in range(2, cur["version"] + 1)], copying.registered_lines(first))
    if len(created) != len(cur_lines):
        created = [None] * len(cur_lines)
    if copied:
        cur_with_origin = dict(cur, copy_origin=origin) if "copy_origin" not in cur else cur
        links = _copied_positions(versions, src_lines, cur_with_origin, cur_lines)
    else:
        links = [raw_ids[n - 1] if n else None for n in created]
    _match_rows(src_lines, cur_lines, links, raw_ids, created, copied)
    return "linked", src, links, "regular_copy" in first


def draft_links(source, draft):
    """登録前の下書きの各行が、写し元の何行目かを保存済みの版と同じ規則で返す。"""
    previous, current = copying.registered_lines(source), copying.registered_lines(draft)
    request = draft.get("regular_copy")
    raw_ids = request.get("positions") if isinstance(request, dict) else draft.get("copy_row_ids")
    links = _copy_links(previous, current, draft)
    _match_rows(previous, current, links, raw_ids, list(range(1, len(current) + 1)), True)
    return links


@dataclass(frozen=True, slots=True)
class Transfer:
    starts_on: str
    reference: tuple[int, int, int]  # 処方、版、変更の番号


def _course_and_transfers(rx):
    """転院の追記・訂正・撤回と、処方自体の変更を分ける。行は保存当時の順番で比べる。

    監査の写しには登録の根拠なども残るため、処方の欄と原本・写し元との対応だけを比べる。"""
    compared = (prescriptions._PUBLIC_FIELDS | prescriptions._PROVENANCE_FIELDS
                | {"copy_origin", "unreadable_targets"}) - {"version", "updated_at", "medication_changes"}
    course = {k: v for k, v in rx.items() if k in compared}
    course["lines"] = [{k: v for k, v in line.items() if k != "position"} for line in rx["lines"]]
    changes = rx.get("medication_changes", ())
    course["medication_changes"] = medication.dose_changes(changes)
    return course, [item for item in changes if item.get("relation") == medication.CARE_TRANSFER]


def transfer_only_editions(db, patient, live, previous, *, audits=None):
    """元の指示を現行の行にも適用できる版を返す。途中に別の訂正・取消・監査の欠落があれば止める。

    ``audits`` は呼出し側が同じ患者の現行版まで読み終えた ``audit_batch`` の結果。渡せば読み直さない。"""
    limits = {key: live[key]["version"] for key, version in previous
              if version < live[key]["version"] and live[key].get("voided_at") is None}
    unchanged = set()
    if audits is None:
        audits = audit_batch(db, patient, limits)
    for key, latest in limits.items():
        records, current = audits.get(key, {}), live[key]
        if latest not in records or not readable_changes({key: current}):
            continue
        course, marks = _course_and_transfers(current)
        if not readable_changes({key: records[latest]}) or _course_and_transfers(records[latest]) != (course, marks):
            continue
        newer = records[latest]
        for version in range(latest - 1, 0, -1):
            prior = records.get(version)
            if not prior or not readable_changes({key: prior}):
                break
            old, earlier = _course_and_transfers(prior)
            # 訂正が行の対応を申告した版は、すべての行が同じ番号の行を引き継ぐ場合だけ同じ指示とする。
            rows = newer.get("copy_row_ids")
            if course != old or earlier == marks or rows not in (None, list(range(1, len(course["lines"]) + 1))):
                break
            unchanged.add((key, version))
            marks, newer = earlier, prior
    return unchanged


def transfers_by_course(courses):
    """現在有効な明示記録を行ごとに取り出す。変更番号は投与の指示と共通。"""
    result = defaultdict(dict)
    for key, rx in courses.items():
        if rx.get("voided_at"):
            continue
        for n, change in enumerate(rx.get("medication_changes", ()), 1):
            if change.get("relation") == medication.CARE_TRANSFER:
                item = medication._shape(change, "medication_changes")
                if item["position"] in result[key]:
                    raise ValueError("duplicate_transfer")
                result[key][item["position"]] = Transfer(item["starts_on"], (key, rx["version"], n))
    return result


@dataclass(slots=True)
class RowHistory:
    held: set[int]
    stops: list
    transfers: dict[int, Transfer]


def _transfer(source, position, records, editions):
    """途中で訂正された転院の記録は最新の版を見る。薬の名前や処方元の変更からは推定しない。"""
    key = source["prescription_id"]
    for pos, transfer in records.get(key, {}).items():
        _, version, _ = transfer.reference
        if version == source["version"]:
            if pos == position:
                return transfer
            continue
        latest = editions[key, version]
        original = correction_keys(source, untimed=True)[position - 1]
        if original[0] and correction_keys(latest, untimed=True)[pos - 1] == original:
            return transfer
    return None


def check_copied_rows(db, rx, events, editions, *, transfers=None, preset=None, own=(), include_direct=False,
                      correcting=False):
    """全行複製で引き継いだ臨時薬・変更対象行の行番号と、引き継いだ元の行への中止を照合する対象を返す。

    行ごとに、確認した継続・再開は指定した元の行へ、指示のない行は複製や日付の引継ぎの写し元へ辿る。
    通常は写しを経由した先の行だけを対象にする。継続だけで結ぶ行を別に判定しない根拠の再照合では、
    include_direct でその行も同じ経路に含める。
    全行複製の区間だけは元の処方自身の指示も見直し、ほかの区間では後から届いた指示のために系譜を辿る。
    新規登録前には preset で写し元を渡す。訂正前の確認では今回の案を監査の続きとして照合する。
    """
    mine = {rx["prescription_id"], *own}
    start = rx["prescription_id"], rx["version"]
    stopping = any(event["before"] and event["prescription_id"] not in mine
                   and event["item"]["relation"] in _CHANGING for event in events)
    # 後から指示が届いた処方。系譜だけを辿る区間は、すべて調べ終えれば打ち切る。
    targets = {event["before"]["prescription_id"] for event in events if event["before"]
               and event["prescription_id"] not in mine and event["item"]["relation"] in _CHANGING}
    transfers = transfers or {}
    result = RowHistory(set(), [], dict(transfers.get(rx["prescription_id"], {})))
    targets.update(transfers.keys() - {rx["prescription_id"]})
    tracing = stopping or bool(targets)
    if preset is None and not rx.get("copied_from") and not tracing:
        return result
    flagged_anchor, ancestors, unread = result.held, defaultdict(list), defaultdict(set)
    links_of, continued_of, flagged_of, unique_of = {} if preset is None else {start: preset}, {}, {}, {}
    def matches(src, prior, current, pos):
        """複製でも継続の明示でも、転院を渡すには両方の版で同じ内容の行を一意に特定できる必要がある。"""
        if not transfers:
            return True
        pair = (src["prescription_id"], src["version"], current["prescription_id"], current["version"])
        if pair not in unique_of:
            unique_of[pair] = dict(enumerate(
                (i for i, _ in _pairs(copying.registered_lines(src), copying.registered_lines(current),
                                      untimed=True)), 1))
        return unique_of[pair].get(pos) == prior

    # 中止の照合は同じ製品の候補も見る。転院の発効日は一意に辿れる行だけに付ける。
    # (今回の行, 版, 行, 全行複製の区間か, 写しを経由したか, 一意か, 継続の時点, 時点の組, 辿った処方)
    pending = [(pos, rx, pos, True, False, True, ("", -1), own_slots(line), frozenset({rx["prescription_id"]}))
               for pos, line in enumerate(copying.registered_lines(rx), 1)]
    seen = set()
    while pending:
        anchor, cur, pos, strict, via_copy, unique, since, pairs, path = pending.pop()
        key = cur["prescription_id"], cur["version"]
        # 訂正前の行を直接指した別処方の変更も、写し元を経由する指示と同じ時点で照合する。
        if correcting and key == start and key[0] in targets:
            ancestors[anchor].append((cur, pos, since, pairs))
        if (state := (anchor, key, pos, strict, via_copy, unique, since, pairs)) in seen:
            continue
        seen.add(state)
        line = copying.registered_lines(cur)[pos - 1]
        drug = medication.product(line)
        # 当該行の明示を優先する。古い版で撤回済みの記録は対象外。
        # 転院の発効日は日単位。発効の後日に継続を確認したときだけ、古い記録を引き継がない。
        if (unique and anchor not in result.transfers and key[0] in transfers
                and (transfer := _transfer(cur, pos, transfers, editions))
                and transfer.starts_on >= since[0]):
            result.transfers[anchor] = transfer
        if key not in continued_of:
            continued_of[key] = continuations(cur)
        if pos in continued_of[key]:
            # 継続・再開は指定した元の行をすべて辿り、確認した時点以後の指示を見る。新規はそこで終わる。
            if not tracing:
                continue
            followed, pairs = split_changes(continued_of[key][pos], pairs)
            for ref, change, covered in followed:
                if not ref:
                    continue
                ref_key = ref["prescription_id"], ref["version"]
                src = (cur if ref_key == key else editions.get(ref_key)
                       or _edition(db, cur["patient_id"], *ref_key))
                if not src or ref["position"] > len(src["lines"]):
                    if (via_copy or include_direct) and drug:
                        unread[anchor].add((drug, tuple(line_timings(line)), since, covered))
                    continue
                before = src["lines"][ref["position"] - 1]
                linked = unique and matches(src, ref["position"], cur, pos)
                for started, moved in _continued_slots(covered, since, change, before, line):
                    if via_copy or include_direct:
                        ancestors[anchor].append((src, ref["position"], started, moved))
                    pending.append((anchor, src, ref["position"], False, via_copy, linked, started, moved,
                                    path | {ref["prescription_id"]}))
            if not pairs:
                continue
            # どの指示も及ばない時点は、指示のない行と同じく写し元を辿る。元の指示の見直しはしない。
            strict = False
        # 下書き自身の行は元の処方の指示を見直す対象ではない。写し元の区間から見直す。
        unsaved = preset is not None and key == start
        copied = preset[0] == "linked" if unsaved else cur.get("copied_from") is not None
        strict = strict and copied
        if not (copied or tracing) or not strict and targets <= path:
            continue
        if key not in links_of:
            links_of[key] = _links(db, cur, tracing, correcting=correcting and key == start)
        status, src, links, row_copy = links_of[key]
        if status == "linked" and src["prescription_id"] in path:
            status = "lost"
        if status == "lost":
            # 写し元を確認できない行。全行複製は保留し、系譜だけの区間は指示がある薬に限る。
            if strict:
                flagged_anchor.add(anchor)
            elif stopping and copied and drug:
                unread[anchor].add((drug, tuple(line_timings(line)), since, pairs))
        if status != "linked":
            continue
        strict = strict and not row_copy
        found = links[pos - 1] if pos <= len(links) else None
        if found == "unknown":
            # 製品を特定できない未対応の行は、別の薬と決めつけない。
            if strict:
                flagged_anchor.add(anchor)
            continue
        declared = found[0] if isinstance(found, tuple) else None
        positions = {found} if isinstance(found, int) else set(found or ())
        if strict and not unsaved:
            src_key = src["prescription_id"], src["version"]
            if src_key not in flagged_of:
                flagged_of[src_key] = _non_continuable_source_positions(db, src)
            if positions & flagged_of[src_key]:
                flagged_anchor.add(anchor)
                continue
        candidates = {src_pos: line_timings(src["lines"][src_pos - 1]) for src_pos in sorted(positions)}
        for src_pos, moved in carried_to_rows(pairs, line_timings(line), candidates, declared).items():
            ancestors[anchor].append((src, src_pos, since, moved))
            linked = unique and matches(src, src_pos, cur, pos)
            pending.append((anchor, src, src_pos, strict, True, linked, since, moved, path | {src["prescription_id"]}))
    if stopping:
        result.stops = list(_copy_stops(ancestors, unread, mine, events, editions))
    return result


def check_rows(item, rx, events, through, source_ends):
    """元の版の全行で一意性を調べる。期間を過ぎた明示変更も古い量の継続を裏付けない。"""
    if (not rx["lines"] or rx.get("unreadable_targets")
            or any(line.get("unreadable_direction") for line in rx["lines"])):
        item["issues"].append(_reference(item, "unreadable"))
    lines = copying.registered_lines(rx)
    for row, line, (_, issue) in zip(item["rows"], lines, _identities(lines), strict=True):
        row["stored_position"] = line["position"]
        row["line"].update({key: line[key] for key in ("route", "administration", "portion_codes") if key in line})
        reasons = set()
        if issue:
            reasons.add(issue)
        if row["position"] in item["used_positions"]:
            reasons.add("already_used")
        last = source_ends.get((item["prescription_id"], item["version"], row["position"]), through)
        for event in events:
            change = event["item"]
            before = event["before"]
            if (not before or event["prescription_id"] == item["prescription_id"]
                    or before["prescription_id"] != item["prescription_id"] or before["version"] != item["version"]
                    or before["position"] != row["position"] or change.get("starts_on", "") > last
                    or change["relation"] == "none"):
                continue
            # 一部の時点に限った指示を他の時点に広げない。時点の対応が読めない場合は全体を保留する。
            times = change.get("timings")
            scoped = set(times or ()) & row["checks"].keys()
            if event["issues"] or not scoped:
                scoped = row["checks"]
            for slot in scoped:
                row["checks"][slot].add("intervening_change")
            row["references"].add((event["prescription_id"], event["version"], event["number"]))
        for checks in row["checks"].values():
            checks.update(reasons)


def _pairs(previous, current, *, untimed=False):
    """用法・剤形・用量とその内訳、投与経路が同じ製品の一対一の対応だけを返す。"""
    by_key = {key: pos for pos, (key, _) in enumerate(_identities(previous, untimed=untimed), 1) if key}
    for key, issue in _identities(current, untimed=untimed):
        pos = by_key.get(key)
        yield pos, None if pos else issue or "no_unique_match"


def _drug_shape(line):
    """製品コードと剤形等。用量・日数・用法は比べない。薬名や、登録に使えないコードでは同じ製品にしない。"""
    return (product_key(line.get("code_system"), line.get("drug_code")),
            line.get("line_kind"), line.get("route"), (line.get("direction") or {}).get("form"))


def _stop_positions(previous, lines):
    """試算の中止照合に使う元行の番号。一対一で対応しない行には、服用時点が重なる同じ製品の行を全て返す。

    照合先を広げるだけで、元行の採用・引継ぎには使わない。中止や判断待ちがなければ保留にならない。
    """
    for line, (pos, _) in zip(lines, _pairs(previous, lines), strict=True):
        if pos:
            yield (pos,)
            continue
        shape, slots = _drug_shape(line), set(line_timings(line))
        same = [i for i, old in enumerate(previous, 1) if shape[0] and _drug_shape(old) == shape]
        yield tuple(i for i in same
                    if not slots or not (old := set(line_timings(previous[i - 1]))) or slots & old)


def _add_stop_sources(result, sources_by_line, rows, previous, lines):
    """元の版・行を明示した行には、同じ製品の別の行の中止を広げない。"""
    for index, positions in enumerate(_stop_positions(previous, lines), 1):
        for pos in positions:
            row = rows[pos - 1]
            if not conflicting_source(result, index, row):
                sources_by_line[index].append((row["prescription_id"], row["version"], row["position"]))


@dataclass(frozen=True, slots=True)
class CourseWindow:
    """今回の通常期間と、その行に一意に対応する前回の処方・版・表示行。"""
    start: str | None
    end: str | None
    following: str | None
    source: tuple[int, int, int]


def course_windows(previous, current, links):
    """一意に対応した行の通常期間を照合用に求める。日付の自動入力可否は別に判定する。"""
    courses = transitions._by_position(transitions._courses(previous))
    windows = {}
    for old, pos in links.items():
        prior = courses[previous["lines"][old - 1]["position"]]
        ends = {c.end for c in prior if c.confirmed}
        following = prescriptions.period_end(ends.pop(), 2) if len(ends) == 1 and all(c.confirmed for c in prior) else None
        line = current["lines"][pos - 1]
        start = line.get("started_on") or following
        end = line.get("ended_on") or prescriptions.period_end(start, line.get("days"))
        windows[pos] = CourseWindow(start, end, following, (previous["prescription_id"], previous["version"], old))
    return courses, windows


def current_windows(db, items, courses, current):
    """重複の検査前に元行を照合する。元行の採用には references の全検査が必要。"""
    series = _source(db, current)
    item = next((row for row in items if _matches(row, series)), None)
    if not item or current["prescription_kind"] != "regular":
        return {}
    previous = courses[item["prescription_id"]]
    pairs = _pairs(copying.registered_lines(previous), copying.registered_lines(current))
    links = {old: pos for pos, (old, _) in enumerate(pairs, 1) if old}
    return course_windows(previous, current, links)[1]


def _copy_links(before, after, record):
    """作成・訂正とも、申告した元行と明細の一致を確かめる。時点付きの旧版で申告がなければ保留する。"""
    if "regular_copy" in record:
        request = record["regular_copy"]
        links = request.get("positions") if isinstance(request, dict) else None
    elif "copy_row_ids" in record:
        links = record["copy_row_ids"]
    elif any(any(line.get("portion_codes") or ()) for line in before):
        return [None] * len(after)
    else:
        # 時点コードのない履歴複製・訂正では行番号を指定できない。
        return [pos for pos, _ in _pairs(before, after)]
    if not isinstance(links, list) or len(links) != len(after):
        return [None] * len(after)
    return [pos if positive(link) and link == pos else None
            for link, (pos, _) in zip(links, _pairs(before, after), strict=True)]


def _copied_positions(editions, previous, current, lines):
    """作成時に写した行を、各版の訂正と入力中の明細を通して追う。"""
    version = current.get("version", current.get("current_version", 0))
    if len(editions) != version or any(
            rx.get(k) != current[k] for rx in editions.values() for k in ("copied_from", "copy_origin")):
        return [None] * len(lines)
    records = [editions[number] for number in range(1, version + 1)]
    if "version" not in current:
        records.append(current)
    positions = _followed(records, previous)
    return positions if len(positions) == len(lines) else [None] * len(lines)


def _followed(records, before):
    """版を順に追い、最後の版の各行が元の明細の何行目かを返す。"""
    positions = list(range(1, len(before) + 1))
    for record in records:
        after = copying.registered_lines(record)
        links = _copy_links(before, after, record)
        positions = [positions[pos - 1] if pos else None for pos in links]
        before = after
    return positions


def check_copy(db, item, origin, values, cleaned):
    """保存される形で比較する。ここでは時点コードの由来を確定せず、後続の共通検査に渡す。"""
    if not _matches(item, _source(db, values)) or values.get("prescription_kind") != "regular":
        raise Conflict("version_conflict")
    positions = values["regular_copy"]["positions"]
    previous = copying.registered_lines(origin)
    current = []
    for pos, raw, line in zip(positions, values["lines"], cleaned, strict=True):
        if pos and (codes := previous[pos - 1].get("portion_codes")):
            line = dict(line, portion_codes=raw.get("portion_codes", codes))
        current.append(line)
    if any(pos and pos != found for pos, (found, _) in zip(positions, _pairs(previous, current), strict=True)):
        raise InvalidFields(["regular_copy.positions"])


def conflicting_source(result, position, row):
    """別の元版・行を明示した場合は、同薬の一致や時点別の指示でも補わない。"""
    key = row["prescription_id"], row["version"], row["position"]
    return any(previous != key for previous in result["current_previous"].get(position, ()))


def _schedule_peers(db, result, item, series, lines, sources_by_line):
    """同日に複数の定期があるとき、最後に登録した処方だけで中止の有無を決めない。"""
    peers = result.get("withheld_regulars", set())
    if item:
        peers = {ref["prescription_id"] for ref in item["issues"] if ref["reason"] == "multiple_papers"
                 and ref["issued_on"] == item["issued_on"] and ref["prescription_id"] != item["prescription_id"]}
    for pid, rx in sorted(medication.load_courses(db, result["patient_id"], peers).items()):
        if (rx["prescription_kind"] != "regular" or rx["voided_at"]
                or _source(db, rx) != series):
            continue
        previous = copying.registered_lines(rx)
        rows = [{"prescription_id": pid, "version": rx["version"], "position": i} for i in range(1, len(previous) + 1)]
        _add_stop_sources(result, sources_by_line, rows, previous, lines)


def references(db, result, current, *, for_schedule=False):
    """登録済みの処方とプレビューのどちらでも、比較相手や患者既定から引継ぎ元を補わない。"""
    series = _source(db, current)
    item = next((row for row in result["items"] if _matches(row, series)), None)
    # 未紐付けの処方は、同じ表記の候補にも自身にも保留理由が付くことがある。
    holds = {(ref.get("prescription_id"), ref["reason"]): ref for ref in _series_holds(result, current, series, item)}
    issues = {ref["reason"] for ref in holds.values()}
    if not current["issued_on"]:
        issues.add("issued_on_required")
    elif not item and not issues:
        issues.add("no_previous_regular" if series[0] else "source_unknown")
    copied = "copy_origin" in current or current.get("copied_from") is not None
    if item and copied and (
            current.get("copied_from") != item["prescription_id"]
            or current.get("copy_origin", {}).get("source_version") != item["version"]):
        issues.add("other_copy_origin")
    if current.get("unreadable_targets"):
        issues.add("unreadable")
    if _needs_fill_review(current):
        issues.add("fill_review")
    if current.get("prescription_kind") != "regular":
        issues.add("not_regular")
    rows = item.get("rows", ()) if item else ()  # 処方日がない照合では、元行を読み出さない。
    previous = [row["line"] for row in rows]
    lines = copying.registered_lines(current)
    declared = _copied_positions(result["current_editions"], previous, current, lines) if copied and not issues else None
    check_stops = for_schedule and current["issued_on"] and current.get("prescription_kind") == "regular"
    matches, schedule_sources = [], defaultdict(list)
    for index, (pos, issue) in enumerate(_pairs(previous, lines), 1):
        reasons = issues.copy()
        source = None
        if not reasons and issue:
            reasons.add(issue)
        if not reasons and declared is not None and (
                not positive(declared[index - 1]) or declared[index - 1] != pos):
            reasons.add("unlinked_copy_row")
        row = rows[pos - 1] if pos else None
        # 複製や日付の候補を保留しても、同じ処方元の中止・休止は照合する。
        conflict = row is not None and conflicting_source(result, index, row)
        if not reasons:
            if conflict:
                reasons.add("conflict")
            reasons.update(reason for check in row["checks"] for reason in check["reasons"])
            reasons.update(result["current_reasons"].get(index, ()))
            if not reasons:
                source = {field: row[field] for field in ("prescription_id", "version", "position", "stored_position")}
        matches.append({"position": index, "source": source, "reasons": sorted(reasons)})
    refs = {"matches": matches, "unresolved": list(holds.values())}
    if for_schedule:
        if check_stops:
            _add_stop_sources(result, schedule_sources, rows, previous, lines)
            _schedule_peers(db, result, item, series, lines, schedule_sources)
        refs["schedule_sources"] = dict(schedule_sources)
    return refs
