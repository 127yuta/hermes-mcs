"""今回の処方日を基準に、前回の定期の版と薬ごとの引継ぎ元を特定する。"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from homecare_records import InvalidFields, calendar_date, record_id
from homecare_store import Conflict
from mcs_util import positive, search_fold
import pharmacy_care_transitions as transitions
from pharmacy_change_impact import audited_prescriptions
import pharmacy_copy as copying
import pharmacy_dosage as dosage
from pharmacy_expected import line_timings
import pharmacy_fill_basis as fill_basis
from pharmacy_instructions import course_line_keys
import pharmacy_medication_changes as medication
from pharmacy_paper_lifecycle import trace_positions
import pharmacy_prescriptions as prescriptions
from pharmacy_rx_products import valid_product_code
import pharmacy_sources as sources


def _used(db, headers, raw):
    """受付内の使用済み処方または版付きの元行。別の処方まで除外しない。"""
    if not isinstance(raw, str):
        raise ValueError("bad_request")
    versions = {row["prescription_id"]: row["version"] for row in headers}
    whole, rows = set(), defaultdict(set)
    for token in raw.split(",") if raw else ():
        key, *parts = map(record_id, token.split(":"))
        if key not in versions:
            raise ValueError("not_found")
        if not parts:
            whole.add(key)
        elif len(parts) == 2:
            version, position = parts
            if version != versions[key]:
                raise Conflict("version_conflict")
            rows[key].add(position)
        else:
            raise ValueError("bad_request")
    counts = prescriptions.course_counts(db, list(rows))
    if any(max(positions) > counts.get(key, (0, 0))[1] for key, positions in rows.items()):
        raise ValueError("bad_request")
    return whole, rows


def _reference(row, reason):
    return {"prescription_id": row["prescription_id"], "version": row["version"],
            "issued_on": row["issued_on"], "reason": reason}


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
        elif search_fold(row["department"]) != search_fold(item["department"]):
            yield _reference(row, "department_changed")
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
        key = sources.group_key(merged[source], row.get("institution"), row.get("department"))
        prior.add((key, row["issued_on"]))
    return prior


def choices(db, patient, headers, issued_on, on, through, used, current, editions):
    """同じスナップショットで直近の定期を検査し、読めない最新版を飛ばさない。"""
    whole, rows = _used(db, headers, used)
    cutoff = date.max
    if issued_on:
        cutoff = date.fromisoformat(issued_on)
        if cutoff == date.min:
            return {"previous": [], "unresolved": []}
        cutoff -= timedelta(days=1)
    last = cutoff.isoformat()
    result = sources.previous_choices(db, patient, regular_on=last, exclude_id=current)
    directory = {row["source_id"]: row for row in sources.for_patient(db, patient)}
    records, latest = defaultdict(list), {}
    unlinked = [(row["institution"], row["department"]) for row in headers if row["source_key"] is None]
    spellings = sources.find_many(db, unlinked)
    for row in headers:
        if row["prescription_id"] == current:
            continue
        key = sources.group_key(row["source_key"], row["institution"], row["department"])
        records[key].append(row)
        # 同じ表記でも紐付け前の記録を自動で統合しない。重なり得る系列には確認を求める。
        if row["source_key"] is None and (found := spellings.get((row["institution"], row["department"]))):
            records[sources.group_key(found, row["institution"], row["department"])].append(row)
        if row["prescription_kind"] == "regular" and row["issued_on"] <= last:
            latest[key] = row
    unresolved = [_reference(row, "same_day") for row in headers
                  if row["prescription_id"] != current and row["issued_on"] == issued_on
                  and sources.group_key(row["source_key"], row["institution"], row["department"]) not in latest]
    former_days = _former_regular_days(db, editions, latest)
    excluded = set()
    for key, row in list(latest.items()):
        if (key, row["issued_on"]) in former_days:
            excluded.add(row["prescription_id"])
            unresolved.append(_reference(latest.pop(key), "multiple_papers"))
    if excluded:
        result["previous"] = [item for item in result["previous"] if item["prescription_id"] not in excluded]
    for item in result["previous"]:
        key = sources.group_key(item["effective_source_id"], item["institution"], item["department"])
        latest.pop(key, None)
        item["issues"] = list(_series_issues(item, records[key], directory.get(item["effective_source_id"]),
                                             issued_on, on, through))
        ident = item["prescription_id"]
        item["used_positions"] = (list(range(1, item["drug_count"] + 1)) if ident in whole
                                  else sorted(rows.get(ident, ())))
    result["unresolved"] = unresolved + [_reference(row, "unreadable") for row in latest.values()]
    return result


def _source(db, values):
    """未統合の保存済み処方を表記から別の処方元に結び付けない。"""
    department = (values.get("department") or "").strip()
    if values.get("prescription_id"):
        key = sources.key_of(db, values)
    else:
        key = sources.find(db, (values.get("institution") or "").strip(), department)
    return key, search_fold(department)


def _matches(item, source):
    return (item["effective_source_id"] is not None
            and (item["effective_source_id"], search_fold(item["department"])) == source)


def _identities(lines):
    """日数と期間を外しても前後で一意な行だけを使う。重複の並び順は対応の根拠にならない。"""
    projected = [dict(line, days=None, started_on=None, ended_on=None, origin_position=None) for line in lines]
    for line, key in zip(lines, course_line_keys(projected), strict=True):
        direction = line.get("direction")
        if (line.get("code_system") not in ("mhlw_medicine", "yj")
                or not valid_product_code(line["code_system"], line.get("drug_code")) or not line.get("drug_name")):
            yield None, "product"
        elif (line.get("unreadable_direction") or not direction or direction.get("form") == "9"
              or not direction.get("code") or not line.get("usage") or not line_timings(line)
              or line.get("line_kind") == "injection" and not line.get("route")):
            yield None, "direction"
        elif len(key) != 1:
            # course_line_keys は重複にだけ位置と並びを付ける。この照合ではそれを使わない。
            yield None, "ambiguous_line"
        else:
            errors = []
            dosage.clean(line.get("dosage"), form=direction["form"], daily_count=line.get("per_day"), errors=errors)
            yield (None, "dosage") if errors else (key, None)


def correction_keys(rx):
    """同一処方の版を比べるときだけ、引継ぎのキーにその版の原本行を添える。"""
    lines = copying.registered_lines(rx)
    origins = trace_positions(rx.get("paper_origin"), lines)
    return [(key, origins[i] if origins else None) for i, (key, _) in enumerate(_identities(lines))]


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
            reasons.add("intervening_change")
            row["references"].add((event["prescription_id"], event["version"], event["number"]))
        for checks in row["checks"].values():
            checks.update(reasons)


def _pairs(previous, current):
    """用法・剤形・用量とその内訳、投与経路が同じ製品の一対一の対応だけを返す。"""
    by_key = {key: pos for pos, (key, _) in enumerate(_identities(previous), 1) if key}
    for key, issue in _identities(current):
        pos = by_key.get(key)
        yield pos, None if pos else issue or "no_unique_match"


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
    positions = list(range(1, len(previous) + 1))
    before = previous
    for record in records:
        after = copying.registered_lines(record)
        links = _copy_links(before, after, record)
        positions = [positions[pos - 1] if pos else None for pos in links]
        before = after
    return positions if len(positions) == len(lines) else [None] * len(lines)


def check_copy(db, item, origin, values):
    """保存される形で比較する。ここでは時点コードの由来を確定せず、後続の共通検査に渡す。"""
    if not _matches(item, _source(db, values)) or values.get("prescription_kind") != "regular":
        raise Conflict("version_conflict")
    positions = values["regular_copy"]["positions"]
    previous = copying.registered_lines(origin)
    current = []
    for pos, raw in zip(positions, values["lines"], strict=True):
        errors = []
        line = prescriptions._clean_line(raw, errors, "lines")
        if errors:
            raise InvalidFields(errors)
        if pos and (codes := previous[pos - 1].get("portion_codes")):
            line["portion_codes"] = raw.get("portion_codes", codes)
        current.append(line)
    if any(pos and pos != found for pos, (found, _) in zip(positions, _pairs(previous, current), strict=True)):
        raise InvalidFields(["regular_copy.positions"])


def conflicting_source(result, position, row):
    """別の元版・行を明示した場合は、同薬の一致や時点別の指示でも補わない。"""
    key = row["prescription_id"], row["version"], row["position"]
    return any(previous != key for previous in result["current_previous"].get(position, ()))


def references(db, result, current):
    """登録済みの処方とプレビューのどちらでも、比較相手や患者既定から引継ぎ元を補わない。"""
    series = _source(db, current)
    item = next((row for row in result["items"] if _matches(row, series)), None)
    issues = set()
    if not current["issued_on"]:
        issues.add("issued_on_required")
    elif not series[0]:
        issues.add("source_unknown")
    elif not item:
        issues.add("unreadable" if {"reason": "unreadable"} in result["unresolved"] else "no_previous_regular")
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
    previous = [row["line"] for row in item.get("rows", ())] if item else []
    lines = copying.registered_lines(current)
    declared = _copied_positions(result["current_editions"], previous, current, lines) if copied and not issues else None
    matches = []
    for index, (pos, issue) in enumerate(_pairs(previous, lines), 1):
        reasons = issues.copy()
        source = None
        if not reasons and issue:
            reasons.add(issue)
        if not reasons and declared is not None and (
                not positive(declared[index - 1]) or declared[index - 1] != pos):
            reasons.add("unlinked_copy_row")
        if not reasons:
            row = item["rows"][pos - 1]
            if conflicting_source(result, index, row):
                reasons.add("conflict")
            reasons.update(reason for check in row["checks"] for reason in check["reasons"])
            reasons.update(result["current_reasons"].get(index, ()))
            if not reasons:
                source = {field: row[field] for field in ("prescription_id", "version", "position", "stored_position")}
        matches.append({"position": index, "source": source, "reasons": sorted(reasons)})
    return matches
