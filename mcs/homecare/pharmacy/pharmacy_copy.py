"""処方の内容を決まった書式の文字にする。同じ処方からは同じ文字が出る。推論は使わない。"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, time as day_time
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import re
import unicodedata

from homecare_records import InvalidFields, require_actor
from homecare_store import Conflict, transaction
import homecare_outputs
import pharmacy_directions as directions
import pharmacy_dosage
from pharmacy_dosage import with_unit
import pharmacy_instruction_diff as instruction_diff
from pharmacy_medication_changes import product as medication_product
import pharmacy_expected as expected
import pharmacy_paper_lifecycle as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_rp as rp
import pharmacy_sources as sources
import pharmacy_usage
from site_time import JST
import drug_catalog
import drug_map

_RECEIPT_PRODUCTS = {"mhlw_medicine": "薬品", "mhlw_material": "材料"}
FORMATS = {"full": "処方の全体", "diff": "前回との違い", "line": "1行だけ"}


def _voided_head(rx):
    return f"取消し済み（{prescriptions.VOID_KINDS.get(rx['void_kind'], rx['void_kind'])}）"


def _quantity(quantity, unit):
    if quantity is None:
        return ""
    # The text also determines whether two quantities differ. Preserve the stored precision without exponents.
    amount = format(Decimal(str(quantity)), "f").removesuffix(".0")
    return with_unit(amount, unit or "")


def _form(direction):
    name = directions.FORMS[direction["form"]]
    return f"{name}（{direction['form_name']}）" if direction["form_name"] else name


def _supplements(direction):
    def shown(item):
        label, text = directions.SUPPLEMENTS[item["kind"]], item["text"]
        if label == text:
            return label
        # A separator inside one instruction must not look like the start of the next 181 record.
        return f"{label} 「{text}」" if "、" in text else f"{label} {text}"

    return "、".join(map(shown, direction["supplements"]))


def registered_lines(rx):
    """旧版は同じ版の紙と一意に照合できた内訳だけに、保存行を変えずに時点を添える。"""
    lines = rx["lines"]
    if not rx.get("paper_origin"):
        return lines
    return [{**line, "portion_codes": codes} if any(codes) and not line.get("portion_codes") else line
            for line, codes in zip(lines, paper.registered_codes(rx), strict=True)]


def _portion_codes(line):
    codes = line.get("portion_codes") or ()
    return tuple(codes) if any(codes) and (line.get("dosage") or {}).get("portions") else ()


def _portion_text(amount, code):
    # A literal code may itself be the word we use to mark an empty slot.
    if code == "空欄":
        return f"{amount}（時点コード「空欄」）"
    return f"{amount}（時点コード {code or '空欄'}）"


def _dose_fields(line):
    """Keep the recorded decimal/fraction and unit together. Do not infer anything from the usage text."""
    dosage = line["dosage"]
    form = line["direction"]["form"]
    unit = dosage["unit"]
    fields = {}
    fields[{"1": "daily", "2": "single"}.get(form, "total")] = with_unit(dosage["amount"], unit)
    if dosage["single"]:
        fields["single"] = with_unit(dosage["single"], unit)
    if dosage["portions"]:
        amounts = [with_unit(part, unit) for part in dosage["portions"]]
        # 221 の各欄は同じ位置の量に対応する。空欄を詰めたり用法から時点名を推定したりしない。
        if codes := _portion_codes(line):
            amounts = [_portion_text(amount, code) for amount, code in zip(amounts, codes, strict=True)]
        fields["portions"] = "・".join(amounts)
    if dosage["potency"] == "2":
        fields["potency"] = "力価"
    if dosage["conversion"]:
        fields["conversion"] = with_unit("1", unit) + "＝" + with_unit(dosage["conversion"], dosage["standard_unit"])
    # A legacy free entry may carry instructions beyond the projected 1回量.
    if line.get("dose") and line["dose"] != fields.get("single"):
        fields["dose"] = line["dose"]
    return fields


def _total(line):
    return _quantity(line.get("total_quantity"), line.get("total_unit"))


def _copy_total(line):
    total = _total(line)
    if total and line.get("dosage"):
        fields = _dose_fields(line)
        if fields.get("total") == total or (line.get("times") == 1 and fields.get("single") == total):
            return ""
    return total


def _count(line):
    """An as-needed line counts times, others days; the two never mix in one text (design 2.12)."""
    if line.get("times"):
        return f"{line['times']}回分"
    form = (line.get("direction") or {}).get("form")
    suffix = "日間" if form in ("3", "4", "5", "6", "9") else "日分"
    return f"{line['days']}{suffix}" if line.get("days") else ""


def _amount(count, totals):
    return f"{count}（{totals}）" if count and totals else count or totals


def _injection(line):
    if line.get("line_kind") != "injection":
        return []
    route = line.get("route") or ""
    return [part for part in (rp.ROUTES.get(route, route), line.get("administration") or "") if part]


def _usage_details(line, usage):
    """Match only displayed words, as in rxUsageDetails. Never derive instructions from the text."""
    electronic = bool(line.get("direction"))
    words = re.split(r"[、\s]+", unicodedata.normalize("NFKC", usage) if electronic else usage)
    at = [word for word in words if re.search(r"朝|昼|夕|眠前|起床時", word)]
    counts = [word for word in words if "回" in word]
    count = f"1日{line['per_day']}回" if line.get("per_day") else ""
    # Official names can join the daily count to the first meal, e.g. １日３回朝昼夕食後.
    tail = counts[0][len(count):] if electronic and count and len(counts) == 1 and counts[0].startswith(count) else ""
    same_count = len(counts) == 1 and (counts[0] == count or re.fullmatch(r"[朝昼夕就寝起床][^回]*", tail))
    if same_count and tail and at and at[0] == counts[0]:
        at[0] = tail
    meal = re.sub(r"食(直前|前|後|間)$", "", at[0]) if len(at) == 1 else ""
    timings = _timings(line.get("timings") or [])
    extra = []
    if timings and meal != timings and not (electronic and meal == timings.replace("・", "")):
        extra.append("服用時点 " + timings)
    if count and not same_count:
        extra.append(count)
    if line.get("interval_days"):
        extra.append(f"間隔 {line['interval_days']}日")
    return extra


def _copy_usage(line):
    """Keep the entered text, and identify stored details it does not already express."""
    usage = line["usage"] or ""
    extra = _usage_details(line, usage)
    if extra:
        details = "、".join(extra)
        usage = f"{usage}［内訳 {details}］" if usage else details
    if direction := line.get("direction"):
        return " ".join(part for part in (_form(direction), usage, _supplements(direction)) if part)
    return usage


def _copy_dose(line):
    if line.get("dosage"):
        labels = {"daily": "1日量 ", "single": "1回量 ", "total": "総量 ", "portions": "不均等 ", "conversion": "換算 "}
        fields = _dose_fields(line)
        if "single" in fields and fields["single"] == fields.get("daily"):
            labels["daily"] = "1日量・1回量 "
            del fields["single"]
        return " ".join(labels.get(field, "") + value for field, value in fields.items())
    dose = line["dose"] or ""
    daily = _quantity(line.get("daily_quantity"), line.get("quantity_unit"))
    if not daily:
        return dose
    return f"{dose}（1日量 {daily}）" if dose else f"1日量 {daily}"


def _line_text(line):
    parts = [line["drug_name"]]
    for value in (_copy_dose(line), _copy_usage(line)):
        if value:
            parts.append(value)
    parts.extend(_injection(line))
    amount = _amount(_count(line), _copy_total(line))
    if amount:
        parts.append(amount)
    return " ".join(parts)


def _rp_text(number, lines):
    """One rp: its drugs and doses, then what they share — 「Rp2 見本錠 1錠、見本錠B 1錠／朝食後 14日分」."""
    drugs = "、".join(" ".join(part for part in (line["drug_name"], _copy_dose(line)) if part) for line in lines)
    head = lines[0]
    usage = _copy_usage(head)
    rest = ([usage] if usage else []) + _injection(head)
    totals = _copy_total(head) if len(lines) == 1 else "、".join(
        f"{line['drug_name']} {total}" for line in lines if (total := _copy_total(line)))
    amount = _amount(_count(head), totals)
    if amount:
        rest.append(amount)
    return f"Rp{number} {drugs}／{' '.join(rest)}" if rest else f"Rp{number} {drugs}"


def _timings(timings):
    return "・".join(word for key, word in pharmacy_usage.TIMING_WORDS.items() if key in timings)


def _exclusion(line):
    reason = line.get("pack_exclusion")
    label = rp.PACK_EXCLUSIONS.get(reason, reason)
    return "・".join(part for part in (label, line.get("pack_exclusion_note")) if part)


def _prep_parts(rx):
    """The preparation texts: [(kind label, [one text per group])], the drugs kept out of the pack, the mixes."""
    names = {position: line["drug_name"] for position, line in enumerate(rx["lines"], 1)}
    groups = []
    for kind, label in rp.PREP_KINDS.items():
        texts = []
        for group in (group for group in rx.get("prep_groups", []) if group["kind"] == kind):
            name = group["label"] or f"{label}{group['group_no']}"
            if group["timings"]:
                name += f"({_timings(group['timings'])})"
            texts.append(" ".join(part for part in (name, "・".join(names[p] for p in group["positions"]), group["note"])
                                  if part))
        if texts:
            groups.append((label, texts))
    kept_out = [f"{line['drug_name']}（{_exclusion(line)}）" for line in rx["lines"] if line.get("pack_exclusion")]
    mixes = []
    for mix in rx.get("mixes", []):
        members = "＋".join(line["drug_name"] for line in rx["lines"] if line.get("mix_no") == mix["mix_no"])
        mixes.append(" ".join(part for part in (f"混{mix['mix_no']}", members, mix["ratio_text"], mix["note"]) if part))
    return groups, kept_out, mixes


def _prep_texts(rx):
    """One line per kind of preparation group, then the drugs kept out of the pack, then the mixes."""
    groups, kept_out, mixes = _prep_parts(rx)
    out = [f"{label}: {' ／ '.join(texts)}" for label, texts in groups]
    if kept_out:
        out.append(f"包外: {'、'.join(kept_out)}")
    if mixes:
        out.append(f"混合: {' ／ '.join(mixes)}")
    return out


def _prepared_line(rx, position, line, *, single=False):
    """Preserve standalone marks. A single line never includes other drugs, group names, notes or ratios."""
    groups = [g for g in rx.get("prep_groups", []) if position in g["positions"]]
    marks = []
    if line.get("one_pack") and not any(g["kind"] == "one_pack" for g in groups):
        marks.append("一包化")
    if line.get("mixing") and not line.get("mix_no"):
        marks.append("混合")
    if single:
        for group in groups:
            label = f"{rp.PREP_KINDS[group['kind']]}{group['group_no']}"
            marks.append(f"{label}({_timings(group['timings'])})" if group["timings"] else label)
        if line.get("mix_no"):
            marks.append(f"混合{line['mix_no']}")
        if line.get("pack_exclusion"):
            marks.append("包外")
    if not marks:
        return line
    return {**line, "drug_name": f"{line['drug_name']}［{'・'.join(marks)}］"}


def _number_duplicates(lines):
    counts = Counter(_comparison_key(line["drug_name"]) for line in lines)
    return [{**line, "drug_name": f"{line['drug_name']}［{pos}行目］"}
            if counts[_comparison_key(line["drug_name"])] > 1 else line
            for pos, line in enumerate(lines, 1)]


def _rps(rx, lines):
    """The rp-form lines grouped by rp, prepared and with duplicates numbered, and those numbered lines."""
    # Keep references in preparation instructions and the corresponding drug rows identical.
    named = _number_duplicates(lines)
    rps = {}
    for pos, line in enumerate(named, 1):
        rps.setdefault(line["rp_no"], []).append(_prepared_line(rx, pos, line))
    return rps, named


def _body_texts(rx):
    """The drug part: rp by rp for the rp form, else one drug per line as before 0020."""
    lines = registered_lines(rx)
    if not rp.is_rp_form(lines):
        return [_line_text(_prepared_line(rx, pos, line)) for pos, line in enumerate(lines, 1)]
    rps, named = _rps(rx, lines)
    return [_rp_text(number, lines) for number, lines in rps.items()] + _prep_texts({**rx, "lines": named})


def _head_texts(rx):
    lines = []
    if rx["voided_at"] is not None:
        lines.append(_voided_head(rx))
    lines.append(f"処方日 {rx['issued_on']}")
    source = "　".join(part for part in (rx["institution"], rx["department"], rx["prescriber"]) if part)
    if source:
        lines.append(source)
    return lines


def full_text(rx):
    """The whole prescription as copyable text; a voided one says so first. The patient's name is added at the copy boundary."""
    lines = _head_texts(rx) + _body_texts(rx)
    if rx["note"]:
        lines.append(f"メモ {rx['note']}")
    return "\n".join(lines)


def _rp_document_lines(number, lines):
    """One rp for a document: what its drugs share, then one drug per line with its own total."""
    head = lines[0]
    usage, count = _copy_usage(head), _count(head)
    shared = ([usage] if usage else []) + _injection(head) + ([count] if count else [])
    drugs = [" ".join(part for part in (line["drug_name"], _copy_dose(line), _copy_total(line)) if part)
             for line in lines]
    return [f"Rp{number} {' '.join(shared)}" if shared else f"Rp{number}"] + drugs


def document_lines(rx):
    """The whole prescription for a document, one line per element so that no element grows with the number of
    drugs: the head, each rp's shared directions and its drugs, then each preparation group, kept-out drug and mix.

    The note is left out: it is the pharmacy's own memo, not part of what was prescribed."""
    out = _head_texts(rx)
    lines = registered_lines(rx)
    if not rp.is_rp_form(lines):
        return out + [_line_text(_prepared_line(rx, pos, line)) for pos, line in enumerate(lines, 1)]
    rps, named = _rps(rx, lines)
    for number, lines in rps.items():
        out.extend(_rp_document_lines(number, lines))
    groups, kept_out, mixes = _prep_parts({**rx, "lines": named})
    out.extend(f"{label}: {text}" for label, texts in groups for text in texts)
    out.extend(f"包外: {text}" for text in kept_out)
    out.extend(f"混合: {text}" for text in mixes)
    return out


def _selected_line(rx, position):
    if type(position) is not int or not 1 <= position <= len(rx["lines"]):
        raise ValueError("not_found")
    return rx["lines"][position - 1]


def line_text(rx, position):
    """One drug line of the prescription as copyable text; ``position`` counts the lines from 1."""
    _selected_line(rx, position)
    line = _number_duplicates(registered_lines(rx))[position - 1]
    text = _line_text(_prepared_line(rx, position, line, single=True))
    return f"{_voided_head(rx)}\n{text}" if rx["voided_at"] is not None else text


def _shown(value):
    return value if value not in (None, "") else "（空）"


def generic_resolver():
    """generic-name lookup for the matching stages, or None when the approved dictionary cannot answer.

    The dictionary entry of the pharmacy module is drug_catalog (issue #630). Any config or dictionary
    failure degrades to None: the text stages still run, and a brand change then simply cannot be seen.
    """
    try:
        from mcs_util import load_config
        cfg = load_config()
        if drug_catalog.status(cfg) != "active":
            return None
    except Exception:
        return None
    cache = {}

    def resolve(code):
        if not code:
            return None
        if code not in cache:
            try:
                item = drug_catalog.lookup(cfg, code)
            except Exception:
                item = None
            cache[code] = (item or {}).get("generic_name") or None
        return cache[code]
    return resolve


# The compared fields and their names; a line identical in all of them is no difference. The rp form adds the
# count, the total, the route, the administration and the exclusion (design 2.11); old lines have them empty.
_COMPARED = (("dose", "用量"), ("usage", "用法"), ("line_kind", "区分"), ("daily", "1日量"),
             ("timings", "服用時点"), ("per_day", "1日の回数"), ("interval_days", "間隔"),
             ("days", "日数"), ("times", "回数"), ("total", "総量"),
             ("route", "経路"), ("administration", "投与方法"), ("pack_exclusion", "包外"),
             ("usage_code", "用法コード"), ("supplements", "用法補足"),
             ("portions", "不均等"), ("potency", "力価区分"), ("conversion", "換算"))


def comparable(line):
    """保存済みの用法・用量を比較できるか。旧形式の文字だけの行と、読めなかった行は区別する。"""
    if line.get("unreadable_direction"):
        return False
    direction, dosage = line.get("direction"), line.get("dosage")
    if direction is None:
        return dosage is None
    code = direction.get("code")
    if code is not None and not isinstance(code, str):
        return False
    if not code and not (line.get("usage") or "").strip():
        return False
    errors = []
    clean = pharmacy_dosage.clean(dosage, form=direction["form"], daily_count=line.get("per_day"), errors=errors)
    # 比較は保存値をそのまま分数などに変換するため、入力時の正規化が必要な値も除く。
    return not errors and clean == dosage


def _compared(line, field):
    if direction := line.get("direction"):
        if field == "line_kind":
            return _form(direction)
        if field == "usage_code":
            return direction.get("code")
        if field == "supplements":
            return _supplements(direction)
    if field == "line_kind":
        return pharmacy_usage.LINE_KINDS.get(line.get(field) or "", line.get(field))
    if field == "timings":
        return _timings(line.get(field) or [])
    if field in ("per_day", "interval_days"):
        unit = "回" if field == "per_day" else "日"
        return f"{line[field]}{unit}" if line.get(field) is not None else ""
    if field == "daily":
        if line.get("daily_quantity") is None and line.get("quantity_unit"):
            return f"数量未入力（{line['quantity_unit']}）"
        return _quantity(line.get("daily_quantity"), line.get("quantity_unit"))
    if field == "total":
        return _total(line)
    if field == "route":
        return rp.ROUTES.get(line.get("route") or "", line.get("route"))
    if field == "pack_exclusion":
        return _exclusion(line)
    return line.get(field)


def _comparison_key(text):
    """Keep numeric boundaries that drug-name folding erases, e.g. 1・11 and 11・1."""
    text = " ".join(unicodedata.normalize("NFKC", str(text or "")).split())
    parts = re.split(r"(?<=\d)([ ・()]+)(?=\d)", text)
    key = tuple(part.replace(" ", "") if index % 2 else drug_map.fold(part) for index, part in enumerate(parts))
    return key if any(key) else ()


_WIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


def _instruction_supplements(direction):
    """Fold digit width only for matching. Preserve type, order, punctuation and source text."""
    return tuple({**item, "text": item["text"].translate(_WIDTH_DIGITS)}
                 for item in (direction or {}).get("supplements", ()))


def _same_direction(old, line, *, normalize_usage=False):
    # Names distinguish instructions sharing the fallback code. Counts of days or doses
    # may change independently of the directions, so leave those for the comparison.
    left, right = old.get("usage"), line.get("usage")
    prior, current = old.get("direction"), line.get("direction")
    if not prior or not current:
        return False
    if normalize_usage:
        left, right = _comparison_key(left), _comparison_key(right)
        prior = {**prior, "supplements": _instruction_supplements(prior)}
        current = {**current, "supplements": _instruction_supplements(current)}
    return (prior == current and _portion_codes(old) == _portion_codes(line)
            and left == right and all(old.get(key) == line.get(key) for key in
                                     ("timings", "per_day", "interval_days", "route", "administration")))


def _unique_pairs(pairs):
    """A match must be the only option for both the old and the new row."""
    left = Counter(i for i, j in pairs)
    right = Counter(j for i, j in pairs)
    return {(i, j) for i, j in pairs if left[i] == right[j] == 1}


def _same_strength_spelling(left, right):
    """Only a decimal spelling may differ. Never convert units or infer compound strengths."""
    def key(surface):
        strength = surface["strength"]
        match = re.fullmatch(r"([0-9]+(?:[.][0-9]+)?)(mg|μg|mcg|g|ml|%)", strength or "")
        name = drug_map.fold(surface["surface"])
        if match and name.count(strength) == 1:
            return name.partition(strength)[::2], Decimal(match[1]), match[2]
        return None

    first = key(left)
    return first is not None and first == key(right)


def _mix_groups(rows, mixes, identities, uncertain):
    """Keep member order because the ratio follows it. Mix numbers are local to one prescription."""
    result = {}
    for mix in mixes:
        members = [i for i, row in enumerate(rows) if row.get("mix_no") == mix["mix_no"]]
        key = tuple(identities[i] for i in members)
        names = "＋".join(f"{i + 1}行目 {rows[i]['drug_name']}" for i in members)
        if uncertain.intersection(members):
            names += "（対応未確定）"
        result[key] = (f"混合{mix['mix_no']}　{names}", {**mix, "positions": [i + 1 for i in members]})
    return result


def _field(key, label, before, after):
    return {"key": key, "label": label, "before": str(_shown(before)), "after": str(_shown(after))}


def _prep_mark(old, new, fields, uncertain_before, uncertain_after, ambiguous=False):
    """Positions on each side refer only to that prescription, even when numbers are reused."""
    previous = old.get("positions", [])
    current = new.get("positions", [])
    state = "changed" if old and new else "added" if new else "missing"
    if ambiguous or uncertain_before.intersection(previous) or uncertain_after.intersection(current):
        state = "uncertain"

    def shown(item, key):
        return _timings(item[key]) if key == "timings" and item else item.get(key)

    return {"state": state, "kind": (new or old).get("kind", "mix"), "positions": current, "previous_positions": previous,
            "number": new.get("mix_no", new.get("group_no")),
            "previous_number": old.get("mix_no", old.get("group_no")),
            "fields": [_field(key, label, shown(old, key), shown(new, key))
                       for key, label in fields if old.get(key) != new.get(key)]}


def _mix_changes(prior, present, mark):
    fields = (("ratio_text", "比率"), ("note", "指示"))
    for key, (head, old) in prior.items():
        if key not in present:
            mark(old, {}, fields)
            yield "前回の" + "　".join([head] + [f"{label} {old[k]}" for k, label in fields if old[k]])
            continue
        title, new = present[key]
        changes = [f"{label} {_shown(old[k])} → {_shown(new[k])}" for k, label in fields if old[k] != new[k]]
        if changes:
            mark(old, new, fields)
            yield f"{title}（{'、'.join(changes)}）"
    for key, (head, new) in present.items():
        if key not in prior:
            mark({}, new, fields)
            yield "今回の" + "　".join([head] + [f"{label} {new[k]}" for k, label in fields if new[k]])


def _prep_diff_groups(rows, groups, identities, uncertain):
    """Preparation groups keyed by kind and member identities, like mixes: numbers are local to one prescription.
    Same-kind groups can share their members (a morning pack and an evening pack over the same lines), so the
    key is not unique — entries stay a list and the pairing decides."""
    entries = []
    for group in groups:
        members = [position - 1 for position in group["positions"]]
        key = (group["kind"], tuple(sorted(identities[i] for i in members)))
        exact = key + (tuple(group["timings"]), group["note"], group["label"])
        names = "・".join(f"{i + 1}行目 {rows[i]['drug_name']}" for i in members)
        if uncertain.intersection(members):
            names += "（対応未確定）"
        kind = rp.PREP_KINDS.get(group["kind"], group["kind"])
        head = f"{kind}{group['group_no']}" + (f"［{group['label']}］" if group["label"] else "")
        entries.append({"key": key, "exact": exact, "head": f"{head}　{names}", "group": group})
    return entries


def _prep_changes(prior, present, mark):
    """Pair identical groups first (no output), then the remaining by kind+members when the key is unique on
    both sides (attribute changes). Anything still unpaired is a removal or an addition — never a guess."""
    fields = (("timings", "服用時点"), ("note", "指示"), ("label", "名前"))

    def shown(group, field):
        return _shown(_timings(group[field]) if field == "timings" else group[field])

    def attrs(group):
        # The head already carries the label as ［名前］; repeating it as 名前 … would say it twice.
        return [f"{label} {shown(group, k)}" for k, label in fields if group[k] and k != "label"]

    pool = {}
    for j, entry in enumerate(present):
        pool.setdefault(entry["exact"], []).append(j)
    partner = {}
    used = set()
    for i, entry in enumerate(prior):
        if pool.get(entry["exact"]):
            partner[i] = pool[entry["exact"]].pop(0)
            used.add(partner[i])
    left = Counter(entry["key"] for i, entry in enumerate(prior) if i not in partner)
    right = Counter(entry["key"] for j, entry in enumerate(present) if j not in used)
    for i, entry in enumerate(prior):
        if i in partner or left[entry["key"]] != 1 or right[entry["key"]] != 1:
            continue
        match = next(j for j, other in enumerate(present) if j not in used and other["key"] == entry["key"])
        partner[i] = match
        used.add(match)
    for i, entry in enumerate(prior):
        if i not in partner:
            mark(entry["group"], {}, fields, bool(right[entry["key"]]))
            yield "前回の" + "　".join([entry["head"]] + attrs(entry["group"]))
            continue
        if entry["exact"] == present[partner[i]]["exact"]:
            continue
        title, new = present[partner[i]]["head"], present[partner[i]]["group"]
        changes = [f"{label} {shown(entry['group'], k)} → {shown(new, k)}" for k, label in fields
                   if entry["group"][k] != new[k]]
        if changes:
            mark(entry["group"], new, fields)
            yield f"{title}（{'、'.join(changes)}）"
    for j, entry in enumerate(present):
        if j not in used:
            mark({}, entry["group"], fields, bool(left[entry["key"]]))
            yield "今回の" + "　".join([entry["head"]] + attrs(entry["group"]))


def compare_lines(previous, current, generics=None, **prep):
    """Return only the original review text for copy, timeline and visit callers."""
    return compare_details(previous, current, generics, **prep)["differences"]


def compare_details(previous, current, generics=None, *, previous_mixes=(), current_mixes=(),
                    previous_groups=(), current_groups=(), ignored=(), include_line_pairs=False):
    """Compare drug rows and preparations, optionally returning proven pairs for the drug timeline."""
    return _course_details({"lines": previous, "mixes": previous_mixes, "prep_groups": previous_groups},
                           {"lines": current, "mixes": current_mixes, "prep_groups": current_groups}, generics, ignored,
                           include_line_pairs=include_line_pairs)


# The drug timeline displays the duration and totals separately from changes in directions.
COURSE_LENGTH_FIELDS = ("days", "times", "total")


def _match_course_lines(before, after, exact, same_code, same_generic, same_fold, same_base):
    """Reserve exact and unique candidates before considering less certain matches."""
    used = [False] * len(before)
    partner = [None] * len(after)

    def identical(old, line):
        return (old.get("code_system") == line.get("code_system")
                and old.get("drug_code") == line.get("drug_code") and exact(old, line))

    def pair(i, j):
        used[i] = True
        partner[j] = i

    # Reserve same-code matches (including ambiguous ones) before matching across systems.
    uncertain_before, uncertain_after = set(), set()
    for stage in (identical, same_code, exact, same_generic, same_fold, same_base):
        if stage is identical or stage is exact:
            for j, line in enumerate(after):
                if partner[j] is not None or j in uncertain_after:
                    continue
                for i, old in enumerate(before):
                    if not used[i] and i not in uncertain_before and stage(old, line):
                        pair(i, j)
                        break
            continue
        candidates = [(i, j) for j, line in enumerate(after) if partner[j] is None and j not in uncertain_after
                      for i, old in enumerate(before) if not used[i] and i not in uncertain_before and stage(old, line)]
        if not candidates:
            continue
        for i, j in _unique_pairs([(i, j) for i, j in candidates if _same_direction(before[i], after[j])]):
            pair(i, j)
        remaining = [(i, j) for i, j in candidates if not used[i] and partner[j] is None]
        unique = _unique_pairs(remaining)
        for i, j in remaining:
            if (i, j) not in unique and before[i].get("direction") and after[j].get("direction"):
                # Do not let a weaker spelling match turn an unresolved dose into a change.
                uncertain_before.add(i)
                uncertain_after.add(j)
        for i, j in remaining:
            if not used[i] and partner[j] is None and i not in uncertain_before and j not in uncertain_after:
                pair(i, j)
    return used, partner, uncertain_before, uncertain_after


def _uncertain_members(before, after, exact, partner, uncertain_before, uncertain_after):
    # A line with an exact twin on its own side pairs interchangeably: which twin was chosen is arbitrary,
    # so membership built on such a pairing is never certain. The line-level diff is unaffected because
    # identical lines read the same either way; the uncertainty concerns preparations and instructions. A pair shares the
    # uncertainty of either side, one step — the matching never chains further.
    twin_before = {i for i, line in enumerate(before)
                   if any(k != i and exact(line, before[k]) for k in range(len(before)))}
    twin_after = {j for j, line in enumerate(after)
                  if any(k != j and exact(line, after[k]) for k in range(len(after)))}
    member_uncertain_before = uncertain_before | twin_before
    member_uncertain_after = uncertain_after | twin_after
    for j, i in enumerate(partner):
        if i is not None and (i in twin_before or j in twin_after):
            member_uncertain_before.add(i)
            member_uncertain_after.add(j)
    return member_uncertain_before, member_uncertain_after


def _instruction_pairs(before, after, same_fold, exact):
    """Match the same product without the brand substitutions and row-order ties of the visual diff."""
    candidates = [(i, j) for i, old in enumerate(before) for j, line in enumerate(after)
                  if same_fold(old, line) and all(old.get(key) == line.get(key)
                                                 for key in ("code_system", "drug_code"))]
    pairs = {}
    notes = {id(row): _instruction_supplements(row.get("direction")) for row in (*before, *after)}

    def same_course(old, line, exclude=()):
        return notes[id(old)] == notes[id(line)] and exact(old, line, (*exclude, "supplements"))

    def same_dose(old, line):
        # Only regular and PRN oral courses multiply a dose by the duration or count.
        # Topical and injected amounts are independent totals, even when a duration is recorded.
        multiplied = all((row.get("direction") or {}).get("form") in ("1", "2") for row in (old, line))
        return same_course(old, line, COURSE_LENGTH_FIELDS if multiplied else ("days", "times"))

    # Resolve whole courses first, even on a timeline with separately drawn durations.
    # Then prefer the unchanged dose to wording that differs only in typography.
    for matches in (same_course,
                    same_dose,
                    lambda a, b: _same_direction(a, b, normalize_usage=True),
                    lambda a, b: True):
        if not candidates:
            break
        found = _unique_pairs([(i, j) for i, j in candidates if matches(before[i], after[j])])
        if found:
            pairs.update(found)
            taken = set(pairs.values())
            candidates = [(i, j) for i, j in candidates if i not in pairs and j not in taken]
    return {i + 1: j + 1 for i, j in pairs.items() if comparable(before[i]) and comparable(after[j])}


def _preparation_members(course, lines, field):
    """Return known members whose line mark comes from a preparation, or None when unread."""
    if course.get("unreadable_targets"):
        return None
    if field == "one_pack":
        groups = course.get("prep_groups")
        if not isinstance(groups, (list, tuple)):
            return None
        return {pos for group in groups if group["kind"] == "one_pack" for pos in group["positions"]}
    mixes = course.get("mixes")
    if not isinstance(mixes, (list, tuple)):
        return None
    numbers = {mix["mix_no"] for mix in mixes}
    if any(line.get("mix_no") is not None and line["mix_no"] not in numbers for line in lines):
        return None
    return {pos for pos, line in enumerate(lines, 1) if line.get("mix_no") in numbers}


def _standalone_preparation_comparison(previous, current, before, after, pairs, partner):
    """Expose standalone marks only on proved row pairs, without adding synthetic groups."""
    patient_id = previous.get("patient_id")
    if (type(patient_id) is not int or patient_id <= 0 or type(current.get("patient_id")) is not int
            or current["patient_id"] != patient_id):
        return {}
    inverse = {new: old for old, new in pairs.items()}
    items, unavailable = [], []
    for field, collection in (("one_pack", "prep_groups"), ("mixing", "mixes")):
        old_members = _preparation_members(previous, before, field)
        new_members = _preparation_members(current, after, field)
        unread = old_members is None or new_members is None
        if unread:
            unavailable.append(collection)
        for j, new_line in enumerate(after, 1):
            old_pos = inverse.get(j)
            visual_pos = partner[j - 1]
            if old_pos is None and visual_pos is None:
                continue
            old_line = before[old_pos - 1] if old_pos is not None else before[visual_pos]
            old_mark, new_mark = bool(old_line.get(field)), bool(new_line.get(field))
            if unread or (old_pos is None and (old_mark or new_mark)):
                items.append({"kind": field, "status": "uncomparable",
                              "reason": "preparation_not_loaded" if unread else "line_correspondence_unproven",
                              "previous_positions": [old_pos] if old_pos else [], "current_positions": [j]})
            elif old_pos is None:
                continue
            elif old_pos not in old_members and j not in new_members and old_mark != new_mark:
                items.append({"kind": field, "status": "different", "before": old_mark, "after": new_mark,
                              "previous_positions": [old_pos], "current_positions": [j]})
    return {"items": items, "unavailable_collections": unavailable} if items or unavailable else {}


def _course_details(previous, current, generics, ignored=(), *, include_line_pairs=False, include_instruction_numbers=False):
    """Line-level difference: added / not written this time / changed (before → after).

    ``ignored`` names compared fields (keys of ``_COMPARED``) a caller reads elsewhere — the drug timeline draws
    days and totals as the bar's length — so they neither block a match nor make a change. Lines are never
    rewritten for it: an added or missing line is still described with everything it records.

    Match identical rows first, then reserve the same official code before matching unchanged
    rows across systems. What remains pairs by the same generic name in the approved dictionary (``generics``, a brand
    change), the same folded name, and finally the same base of the surface (a strength or form change —
    a product's code differs per strength, so code-only matching would report those as stop+add).
    The folded name pairs before the base surface: it is strictly stronger evidence, and pairing a
    strength variant first would invent a false change. For electronic rows, prefer unique matching
    instructions within a stage. Show the unresolved alternatives instead of guessing a change."""
    before, after = list(registered_lines(previous)), list(registered_lines(current))
    previous_mixes, current_mixes = previous.get("mixes") or (), current.get("mixes") or ()
    previous_groups, current_groups = previous.get("prep_groups") or (), current.get("prep_groups") or ()
    with_instructions = (previous.get("patient_id") == current.get("patient_id")
                         and (previous.get("instructions") or current.get("instructions")))
    surfaces = {}
    lines = before + after
    folded = {id(line): _comparison_key(line["drug_name"]) for line in lines}

    def surface_of(line):
        key = id(line)
        if key not in surfaces:
            try:
                surfaces[key] = drug_map.split_surface((line.get("drug_name") or "").strip())
            except Exception:
                surfaces[key] = None
        return surfaces[key]

    def comparable_codes(old, line):
        return bool(old.get("drug_code") and line.get("drug_code") and old.get("code_system")
                    and old["code_system"] == line.get("code_system"))

    def same_code(old, line):
        return comparable_codes(old, line) and old["drug_code"] == line["drug_code"]

    def changed_code(old, line):
        return comparable_codes(old, line) and old["drug_code"] != line["drug_code"]

    def same_generic(old, line):
        # The dictionary is the mhlw medicine master: a code of any other system means nothing to it,
        # however the strings happen to overlap.
        if not generics or not old.get("drug_code") or not line.get("drug_code"):
            return False
        if old.get("code_system") != drug_catalog.CODE_SYSTEM or line.get("code_system") != drug_catalog.CODE_SYSTEM:
            return False
        known = generics(old["drug_code"])
        return bool(known) and known == generics(line["drug_code"])

    def same_fold(old, line):
        return old["drug_name"] == line["drug_name"] or bool(folded[id(old)]) and folded[id(old)] == folded[id(line)]

    def identified(line, position=""):
        # Keep changes to two products with the same name distinguishable, including stops and additions.
        if any(same_fold(other, line) and changed_code(other, line) for other in lines):
            if product := _RECEIPT_PRODUCTS.get(line["code_system"]):
                label = "・".join(part for part in (position, f"同名の別{product}") if part)
            else:
                label = f"薬剤コード {line['drug_code']}"
            return {**line, "drug_name": f"{line['drug_name']}［{label}］"}
        return line

    def same_base(old, line):
        left, right = surface_of(old), surface_of(line)
        return bool(left and right and left["base"]) and left["base"] == right["base"]

    # One projection per line, shared by matching and output. Electronic fields supersede their legacy mirrors.
    doses = {}
    single_keys = {}
    for item in lines:
        if item.get("dosage"):
            fields = _dose_fields(item)
            if "single" in fields:
                dosage = item["dosage"]
                amount = dosage["single"] or dosage["amount"]
                single_keys[id(item)] = (Fraction(amount), dosage["unit"], fields.get("dose"))
                fields["dose"] = " ".join(fields[k] for k in ("single", "dose") if k in fields)
            doses[id(item)] = {"potency": "力価以外", **fields}

    def value(item, field):
        dose = doses.get(id(item))
        return dose[field] if dose and field in dose else _compared(item, field)

    def differs(old, line, field, excluded=ignored):
        """One compared field under its own rule: the free-text dose and usage fold, structured values compare as shown."""
        if field in excluded:
            return False
        if field == "usage_code" and not (value(old, field) and value(line, field)):
            # コードが片側にしかなければ用法の文字で比べ、コードの有無を変更としない。
            return False
        if field == "supplements":
            return (old.get("direction") or {}).get("supplements", []) != (line.get("direction") or {}).get("supplements", [])
        if field == "dose" and id(old) in single_keys and id(line) in single_keys:
            return single_keys[id(old)] != single_keys[id(line)]
        if field == "usage" or (field == "dose" and not (old.get("dosage") and line.get("dosage"))):
            return _comparison_key(value(old, field)) != _comparison_key(value(line, field))
        return _shown(value(old, field)) != _shown(value(line, field))

    def exact(old, line, excluded=ignored):
        return (not changed_code(old, line) and same_fold(old, line)
                and not any(differs(old, line, field, excluded) for field, _label in _COMPARED))

    def name_change(old, line):
        """How the drug name itself changed inside a pair; None when it did not in any way that matters."""
        if same_fold(old, line):
            return None
        # Surface parsing joins separate numbers, so it cannot classify this change.
        if drug_map.fold(old["drug_name"]) == drug_map.fold(line["drug_name"]):
            return "変更"
        left, right = surface_of(old), surface_of(line)
        if left and right and left["base"] and left["base"] == right["base"]:
            try:
                compared = drug_map.compare_surfaces(old["drug_name"], line["drug_name"])
                reasons = set(compared["reasons"])
            except ValueError:
                reasons = set()
            if reasons == {"strength_difference"}:
                if same_code(old, line) and _same_strength_spelling(left, right):
                    return "薬品名の表記変更"
                return "規格の変更"
            if reasons == {"form_difference"}:
                return "剤形の変更"
            # both differ, or the surface parse could not separate them: the names still differ
            return "規格・剤形の変更"
        if same_generic(old, line):
            return "銘柄の変更"
        return "変更"

    used, partner, uncertain_before, uncertain_after = _match_course_lines(
        before, after, exact, same_code, same_generic, same_fold, same_base)

    def repeated(rows, index):
        line = rows[index]
        return any(k != index and (same_code(line, other) or (same_fold(line, other) and not changed_code(line, other)))
                   for k, other in enumerate(rows))

    out = []
    marks = {"lines": [], "missing": [], "groups": [], "mixes": []}
    for j, line in enumerate(after):
        if partner[j] is None:
            label = f"対応未確定　今回{j + 1}行目" if j in uncertain_after else "追加"
            added = identified(line, "" if j in uncertain_after else f"今回{j + 1}行目")
            out.append(f"{label} {_line_text(added)}")
            marks["lines"].append({"position": j + 1, "state": "uncertain" if j in uncertain_after else "added",
                                   "text": out[-1], "fields": []})
            continue
        fields = []
        old = before[partner[j]]
        changes = []
        for field, label in _COMPARED:
            if not differs(old, line, field) or (field == "usage_code" and differs(old, line, "usage")):
                continue
            if field == "dose" and all("single" in doses.get(id(item), {}) for item in (old, line)):
                label = "1回量"
            fields.append(_field(field, label, value(old, field), value(line, field)))
            changes.append(f"{label} {_shown(value(old, field))} → {_shown(value(line, field))}")
        renamed = name_change(old, line)
        product = None
        if not renamed and changed_code(old, line):
            product = _RECEIPT_PRODUCTS.get(line["code_system"])
            changes.insert(0, f"{product}の変更" if product else f"薬剤コード {old['drug_code']} → {line['drug_code']}")
        if renamed and renamed != "変更":
            changes.insert(0, renamed)
        if changes or renamed:
            if changed_code(old, line):
                fields.insert(0, _field("drug_code", "薬剤コード", old["drug_code"], line["drug_code"]))
            if renamed:
                fields.insert(0, _field("drug_name", "薬品名", old["drug_name"], line["drug_name"]))
            i = partner[j]
            marks["lines"].append({"position": j + 1, "previous_position": i + 1,
                                   "state": "changed", "fields": fields})
            position = ""
            if old.get("direction") and line.get("direction"):
                position = f"今回{j + 1}行目" if repeated(after, j) else f"前回{i + 1}行目" if repeated(before, i) else ""
            name = line["drug_name"]
            if not renamed and same_code(old, line):
                name = identified(line, "" if position else f"今回{j + 1}行目")["drug_name"]
            elif product and not position:
                if any(k != j and same_fold(item, line) for k, item in enumerate(after)):
                    name += f"［今回{j + 1}行目］"
                elif any(k != i and same_fold(item, old) for k, item in enumerate(before)):
                    name += f"［前回{i + 1}行目］"
            head = f"変更 {name}" if not renamed else f"変更 {old['drug_name']} → {name}"
            if position:
                details = [position]
                if not differs(old, line, "usage"):
                    details.append(line["usage"])
                if not differs(old, line, "supplements"):
                    details.extend(item["text"] for item in line["direction"]["supplements"]
                                   if item["kind"] in ("3", "5", "6"))
                head += f"［{'・'.join(details)}］"
            out.append(f"{head}（{'、'.join(changes)}）" if changes else f"{head}")
    for i, old in enumerate(before):
        if not used[i]:
            label = f"対応未確定　前回{i + 1}行目" if i in uncertain_before else "今回の処方に記載なし"
            removed = identified(old, "" if i in uncertain_before else f"前回{i + 1}行目")
            out.append(f"{label} {_line_text(removed)}")
            marks["missing"].append({"position": i + 1, "state": "uncertain" if i in uncertain_before else "missing",
                                     "text": out[-1]})
    result = {"differences": out, "marks": marks}
    if not (previous_groups or current_groups or previous_mixes or current_mixes or with_instructions or include_line_pairs):
        return result

    # Unmatched members have no previous index. Never infer a pairing from a shared mix or group number.
    identities = [i if i is not None else -j - 1 for j, i in enumerate(partner)]
    member_uncertain_before, member_uncertain_after = _uncertain_members(
        before, after, exact, partner, uncertain_before, uncertain_after)

    if with_instructions or include_line_pairs:
        pairs = _instruction_pairs(before, after, same_fold, exact)
        if include_line_pairs:
            result["line_pairs"] = pairs
            # Additional read-only context; keep legacy review text and marks unchanged.
            standalone = _standalone_preparation_comparison(previous, current, before, after, pairs, partner)
            if standalone:
                result["standalone_preparation_comparison"] = standalone
        if with_instructions:
            result["instruction_comparison"] = instruction_diff.compare_prior_instructions(
                {**previous, "prep_groups": previous_groups, "mixes": previous_mixes},
                {**current, "prep_groups": current_groups, "mixes": current_mixes},
                pairs, include_numbers=include_instruction_numbers)

    # Both marks include interchangeable members. Preserve the original wording for the review digest.
    left = {i + 1 for i in member_uncertain_before}
    right = {j + 1 for j in member_uncertain_after}

    def record(bucket):
        def add(old, new, fields, ambiguous=False):
            marks[bucket].append(_prep_mark(old, new, fields, left, right, ambiguous))
        return add

    if (previous_groups or current_groups) and all(c.get("prep_groups", ()) is not None for c in (previous, current)):
        prior_groups = _prep_diff_groups(before, previous_groups, range(len(before)), member_uncertain_before)
        present_groups = _prep_diff_groups(after, current_groups, identities, member_uncertain_after)
        out.extend(_prep_changes(prior_groups, present_groups, record("groups")))
    if (previous_mixes or current_mixes) and all(c.get("mixes", ()) is not None for c in (previous, current)):
        prior = _mix_groups(before, previous_mixes, range(len(before)), uncertain_before)
        present = _mix_groups(after, current_mixes, identities, uncertain_after)
        out.extend(_mix_changes(prior, present, record("mixes")))
    return result


def compare_course(previous, current):
    """Only line and preparation changes. Reports assemble their own instruction section."""
    return course_details(previous, current)["differences"]


def display_differences(comparison):
    """Keep notices visible in capped histories without changing the one-to-one review marks."""
    notices = [text for text, _ in instruction_diff.prior_notices(comparison)]
    return notices + comparison["differences"]


_UNSET = object()


def course_details(previous, current, *, generics=_UNSET, include_line_pairs=False,
                   include_instruction_numbers=False):
    """Use the same matching and wording for review and display."""
    if not previous:
        return {"differences": [], "marks": {"lines": [], "missing": [], "groups": [], "mixes": []}}
    if generics is _UNSET:
        generics = generic_resolver()
    return _course_details(previous, current, generics, include_line_pairs=include_line_pairs,
                           include_instruction_numbers=include_instruction_numbers)


def _previous(db, rx, key, skip=(), *, regular_only=False):
    """The patient's effective non-temporary prescription issued just before this one.

    ``key`` limits the candidates to one surviving source id and the sources merged into it;
    None looks at every source. A temporary prescription never replaces the regular course,
    so it is never a comparison partner. ``skip`` names prescriptions a caller left out (the
    visit report's 「載せない処方」); the partner is then the next older one."""
    current = rx["prescription_id"] or 2 ** 62  # New drafts follow saved entries on the same day.
    kind = "prescription_kind='regular'" if regular_only else "prescription_kind<>'temporary'"
    source = (" AND (source_id=? OR source_id IN (SELECT source_id FROM pharmacy_rx_sources WHERE merged_into=?))"
              if key is not None else "")
    skip = tuple(skip)
    source += f" AND prescription_id NOT IN ({','.join('?' * len(skip))})" if skip else ""
    return db.execute(
        "SELECT prescription_id, issued_on, institution, department, version FROM pharmacy_prescriptions "
        f"WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
        f"AND {kind} "
        f"AND prescription_id<>? AND (issued_on<? OR (issued_on=? AND prescription_id<?)){source} "
        "ORDER BY issued_on DESC, prescription_id DESC LIMIT 1",
        (rx["patient_id"], current, rx["issued_on"], rx["issued_on"], current,
         *((key, key) if key is not None else ()), *skip)).fetchone()


def medication_previous(db, draft):
    """臨時処方の同薬照合に限り、同じ処方元の直近の明示定期を参照する。差分や複製には使わない。"""
    if draft["prescription_kind"] != "temporary" or not draft["source_id"]:
        return None
    # A validated draft already carries the surviving source id.
    found = _previous(db, draft, draft["source_id"], regular_only=True)
    if not found:
        return None
    prior = prescriptions.prescription(db, found["prescription_id"], for_review=True)
    drugs = {medication_product(line) for line in draft["lines"]} - {None}
    if comparison_problem(prior) or not any(medication_product(line) in drugs for line in prior["lines"]):
        return None
    return reference(prior)


def partner_id(db, rx, skip=()):
    """The id of the same-source partner select_comparison would pick, without reading it; None when there is
    none (a temporary prescription, no source, or no older one)."""
    if rx["prescription_kind"] == "temporary" or not rx["source_id"]:
        return None
    key = sources.key_of(db, rx)
    found = _previous(db, rx, key, skip) if key is not None else None
    return None if found is None else found["prescription_id"]


def comparison_problem(course):
    """Describe why an already selected edition cannot supply a comparison."""
    if course is None:
        return None
    if course.get("unreadable_targets"):
        return "unreadable_targets"
    if not course["lines"] or not all(map(comparable, course["lines"])):
        return "unreadable_direction"
    return None


def select_comparison(db, rx, skip=()):
    """The comparison partner of one prescription by the rule every route （詳細・訪問前・写し） shares.

    The partner is the newest effective non-temporary prescription of the same source — merges followed —
    issued strictly before this one. Cross-source history is never used silently: when there is no partner
    the state says why, and ``unchosen`` references the nearest declined prescription of another source
    so the screen can show both grounds instead of comparing. An unreadable same-source partner also stays
    in ``unchosen``, never as a partial comparison or a reason to try an older one. Only the visit report
    supplies ``skip`` for prescriptions explicitly left out."""
    if rx["prescription_kind"] == "temporary":
        return {"previous": None, "state": "temporary", "unchosen": None}
    # Drafts pass only a header after their own validation. Stored courses may carry a failed review.
    if "lines" in rx and (problem := comparison_problem(rx)):
        return {"previous": None, "state": problem, "unchosen": None}
    key = sources.key_of(db, rx) if rx["source_id"] else None
    found = _previous(db, rx, key, skip) if key is not None else None
    previous = prescriptions.prescription(db, found["prescription_id"], for_review=True) if found else None
    if problem := comparison_problem(previous):
        # Only the optional comparison can be omitted. The copy source is checked separately.
        return {"previous": None, "state": problem, "unchosen": reference(found)}
    other = _previous(db, rx, None, skip) if previous is None else None
    return _selection_result(key, previous, other, rx=rx)


def partner_reference(selection):
    """Bind the selected same-source edition even when only a warning can be shown."""
    if selection["previous"] is not None:
        return reference(selection["previous"])
    if selection["state"] in ("unreadable_targets", "unreadable_direction"):
        return selection["unchosen"]
    return None


def _untranscribed_positions(rx):
    """紙の特殊日程（隔日・曜日指定・漸増減・休薬・指定日）の転記が未確認の行の位置（#1933）。

    既存の未転記判定（pharmacy_paper_lifecycle.has_untranscribed_special_schedule）を再利用し、
    紙との対応が取れる行だけを調べる。対応の取れない行は未転記とは決めず、自由文から新しく用法を分類しない。"""
    if not rx or not rx.get("paper_origin") or not rx.get("lines"):
        return []
    try:
        targets = paper._paper_targets(rx["paper_origin"], rx["lines"])
    except (ValueError, TypeError, KeyError, AttributeError):
        return []
    out = []
    for pos, line in enumerate(rx["lines"], 1):
        target = targets[pos - 1] if pos - 1 < len(targets) else None
        if not target:
            continue
        slots = expected.resolve_line_timings(line)
        rules = [rule for _, _, items in expected.timing_schedules(rx, pos, slots) for rule in items]
        # 服用期限は薬品行だけでなく確定済みの追加指示にも入力できる。どちらかに写されていれば転記済みとみなす。
        ends = tuple(dict.fromkeys(filter(None, [line.get("ended_on"),
                                                     *(rule.get("ends_on") for rule in rules if not rule.get("timings"))])))
        if paper.has_untranscribed_special_schedule(target, line, rules, slots=slots, ends=ends):
            out.append(pos)
    return out


def _selection_result(key, previous, other, rx=None):
    if previous is not None:
        result = {"previous": previous, "state": "ok", "unchosen": None}
        untranscribed = {"current": _untranscribed_positions(rx), "previous": _untranscribed_positions(previous)}
        if any(untranscribed.values()):
            result["untranscribed"] = untranscribed
        return result
    if other is None:
        return {"previous": None, "state": "first", "unchosen": None}
    state = "unlinked" if key is None else "no_same_source"
    return {"previous": None, "state": state, "unchosen": reference(other)}


def _comparison_caution(previous, rx):
    if not previous or len(rx["lines"]) >= len(previous["lines"]):
        return ""
    if not rx["prescription_kind"] or not previous["prescription_kind"]:
        return "定期・臨時の区別が未入力の処方を含む比較です。行が減っているのは、比べる相手が違うためかもしれません。"
    return ""


def _order_timestamp(day):
    """The end of a date-only event's day, for ordering only; it is not a recorded time."""
    try:
        date = datetime.strptime(day, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    return datetime.combine(date, day_time(23, 59, 59), tzinfo=JST).timestamp()


def compared_courses(db, patient_id, limit):
    """Keep each selected partner. A missing comparison is distinct from one with no changes."""
    total, page = prescriptions.effective_history(db, patient_id, limit)

    def comparisons():
        for rx, key, previous, other in page:
            selection = (select_comparison(db, rx) if rx["prescription_kind"] == "temporary"
                         else _selection_result(key, previous, other, rx=rx))
            # Keep the selected edition even when it is outside the page and cannot be compared.
            current_problem = comparison_problem(rx)
            reason = current_problem or comparison_problem(previous)
            if reason:
                selection["state"] = reason
            yield rx, selection, current_problem is None, None if reason else course_details(previous, rx)

    return total, comparisons()


def _history_differences(previous, current, comparison, limit=8):
    """履歴の上限を超えるときも、追加指示の案内と各回の時点の変更を優先して残す。"""
    texts = display_differences(comparison)
    count = len(texts)
    if count <= limit:
        return texts, count
    # Only select rows for this short view. The complete review keeps one text per mark in its original order.
    offset = count - len(comparison["differences"])
    keep = set(range(offset))
    before, after = registered_lines(previous), registered_lines(current)
    for i, mark in enumerate(comparison["marks"]["lines"], offset):
        if any(field["key"] == "portions" for field in mark["fields"]):
            old = before[mark["previous_position"] - 1]
            new = after[mark["position"] - 1]
            if _portion_codes(old) != _portion_codes(new):
                keep.add(i)
    selected = sorted(range(count), key=lambda i: i not in keep)[:limit]
    return [texts[i] for i in sorted(selected)], count


def _unreadable_caution(state, previous, *, current_readable):
    which = f"前回（{previous['issued_on']}）" if current_readable else "今回"
    if state == "unreadable_targets":
        caution = f"{which}の処方で指示の対象の薬を特定できません。"
    else:
        caution = f"{which}の処方に読めない行があります。"
    if previous:
        caution += "今回と比べられません。" if current_readable else f"前回（{previous['issued_on']}）と比べられません。"
    return caution + "原本を確認してください。"


def timeline_events(db, patient_id, *, limit=14):
    """A patient's prescription history as date-precision events for a chronological care-board view.

    Comparison rows use the same source and matching rules as the prescription detail, visit sheet and
    copy preview. A date-only event carries an ``order_ts`` so a caller can interleave it with timed posts;
    the timestamp is a display ordering aid, never a recorded time."""
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("bad_request")
    events = []
    total, page = compared_courses(db, patient_id, limit)
    for rx, selection, current_readable, comparison in page:
        previous = selection["previous"]
        if comparison is None:
            differences, difference_count = [], 0
            caution = _unreadable_caution(selection["state"], previous, current_readable=current_readable)
        else:
            differences, difference_count = _history_differences(previous, rx, comparison)
            caution = _comparison_caution(previous, rx)
        body = _body_texts(rx) if current_readable else []
        events.append({
            "kind": "prescription",
            "prescription_id": rx["prescription_id"],
            "version": rx["version"],
            "issued_on": rx["issued_on"],
            "received_at": rx["received_at"],
            "order_ts": _order_timestamp(rx["issued_on"]),
            "time_precision": "day",
            "institution": rx["institution"],
            "department": rx["department"],
            "prescriber": rx["prescriber"],
            "prescription_kind": rx["prescription_kind"],
            "voided_at": rx["voided_at"],
            "void_kind": rx["void_kind"],
            "line_count": len(rx["lines"]),
            "comparison_state": selection["state"],
            "previous": reference(previous),
            "unchosen": selection["unchosen"],
            "comparison_caution": caution,
            "differences": differences,
            "difference_count": difference_count,
            "lines": body[:3] if selection["state"] != "ok" or not differences else [],
            "body_line_count": len(body),
        })
    return {"items": events, "total": total, "truncated": total > len(events), "limit": limit}


def comparison_basis(db, patient_id, before=None):
    """Identify the newest effective non-temporary prescription without decoding directions.

    ``before`` is an inclusive issue-date boundary used by a selected visit. It is not a fallback:
    a later prescription never answers a question about that earlier day."""
    boundary = "AND issued_on<=? " if before else ""
    args = (patient_id, before) if before else (patient_id,)
    row = db.execute(
        f"SELECT prescription_id,version FROM pharmacy_prescriptions WHERE patient_id=? AND {prescriptions.EFFECTIVE} "
        f"AND prescription_kind<>'temporary' {boundary}ORDER BY issued_on DESC, prescription_id DESC LIMIT 1",
        args).fetchone()
    return dict(row) if row else None


def newest_comparable(db, patient_id, before=None):
    """The patient's newest effective non-temporary prescription: comparisons of the course start here."""
    row = comparison_basis(db, patient_id, before)
    return prescriptions.prescription(db, row["prescription_id"], for_review=True) if row else None


def reference(rx):
    return {key: rx[key] for key in ("prescription_id", "issued_on", "institution", "department", "version")} if rx else None


def comparison(db, rx):
    """Use the same two prescription identities for the displayed dates and the actual comparison."""
    selection = select_comparison(db, rx)
    return {"prescription_diff": _diff_text(rx, selection), "prescription": reference(rx),
            "previous": reference(selection["previous"]), "comparison_state": selection["state"]}


def _diff_text(rx, selection):
    return "\n".join(diff_lines(rx, selection, include_instructions=True))


def diff_lines(rx, selection, *, include_instructions=False):
    """The difference from the comparison partner ``selection`` (select_comparison), one line per element."""
    head = []
    if rx["voided_at"] is not None:
        head.append(_voided_head(rx))
    head.append(f"処方日 {rx['issued_on']} の前回との違い")
    state = selection["state"]
    if state in ("unreadable_targets", "unreadable_direction"):
        prior = partner_reference(selection)
        return head + [_unreadable_caution(state, prior, current_readable=prior is not None)]
    if state == "temporary":
        return head + ["臨時の処方は定期の処方と内容が違うのが通常のため、前回の処方とは比べていません。"]
    if state == "unlinked":
        return head + ["処方元が記録されていないため、同じ処方元の前回の処方を確かめられません。",
                       "処方元が違う可能性のある処方とは比べていません。"]
    if state == "no_same_source":
        return head + ["同じ処方元の前回の処方はありません。処方元の違う処方とは比べていません。"]
    previous = selection["previous"]
    if previous is None:
        return head + ["比べる前回の処方はありません。"]
    rows = (display_differences(course_details(previous, rx)) if include_instructions
            else compare_course(previous, rx))
    caution = _comparison_caution(previous, rx)
    untranscribed = selection.get("untranscribed") or {}
    if untranscribed.get("current") or untranscribed.get("previous"):
        # 転記前の『変更なし』を防ぐ（#1933）。計算できた併用薬の差分は載せ、未転記の行だけを保留とする。
        note = ("紙の特殊日程（隔日・曜日指定・漸増減・休薬・指定日）の転記が未確認の行があります。"
                "原本で確認してください。")
        if not rows:
            return head + ([caution] if caution else []) + [
                "特殊日程の転記が未確認のため、前回と同じとは断定できません。原本で確認してください。"]
        return head + ([caution] if caution else []) + rows + [note]
    return head + ([caution] if caution else []) + (rows or ["前回から変わりはありません。"])


def _selection(db, prescription_id, fmt, position):
    """Resolve a choice including the comparison prescription. No formatted output leaves the review read."""
    if not isinstance(fmt, str) or fmt not in FORMATS:
        raise InvalidFields(["format"])
    rx = prescriptions.prescription(db, prescription_id)
    if fmt == "line":
        position = 1 if position is None else position
        _selected_line(rx, position)
    else:
        position = None
    patient = dict(db.execute("SELECT patient_id,name,version FROM patients WHERE patient_id=?",
                              (rx["patient_id"],)).fetchone())
    selection = select_comparison(db, rx) if fmt == "diff" else {"previous": None, "state": None, "unchosen": None}
    previous = partner_reference(selection)
    # Bind the review to the versions of all records it used. No names, drug text or notes in the digest.
    key = [prescription_id, rx["version"], fmt, position, patient["patient_id"], patient["version"],
           [previous["prescription_id"], previous["version"]] if previous else None]
    if fmt == "diff":
        key.append(selection["state"])
    digest = hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()
    return rx, patient, selection, digest


def review(db, prescription_id, fmt, position=None):
    """Only identity and comparison metadata. Generating the actual text requires a recorded output."""
    rx, patient, selection, digest = _selection(db, prescription_id, fmt, position)
    prior = reference(selection["previous"])
    return {"prescription_id": prescription_id, "version": rx["version"], "patient": patient,
            "format": fmt, "position": position if fmt == "line" else None,
            "previous": prior, "digest": digest, "comparison_state": selection["state"], "unchosen": selection["unchosen"]}


def copy_text_tx(db, prescription_id, fmt, position=None, *, actor, expected_digest=None):
    """The copyable text inside a caller's transaction, written only with its output record."""
    if not db.in_transaction:
        raise RuntimeError("copy outside transaction")
    require_actor(db, actor)
    rx, patient, selection, digest = _selection(db, prescription_id, fmt, position)
    if expected_digest is not None and expected_digest != digest:
        raise Conflict("version_conflict")
    if fmt == "full":
        text = full_text(rx)
    elif fmt == "line":
        text = line_text(rx, position if position is not None else 1)
    else:
        text = _diff_text(rx, selection)
    text = f"患者名 {patient['name']}\n" + text
    # The record writes the patient, prescription, copy format (as the fieldset), actor and time; the text itself
    # is not kept. The output format column only knows print and csv: a copy is a print-like output.
    homecare_outputs.record_output(db, actor, "pharmacy.prescription.copy-text",
                                   {"patient_id": rx["patient_id"], "prescription_id": prescription_id, "copy_format": fmt},
                                   "print", fmt, len(rx["lines"]))
    return {"text": text, "format": fmt, "prescription_id": prescription_id}


def copy_text(db, prescription_id, fmt, position=None, *, actor, expected_digest=None):
    """Copyable text of one prescription; if the output record cannot be written, no text comes back."""
    with transaction(db):
        return copy_text_tx(db, prescription_id, fmt, position, actor=actor, expected_digest=expected_digest)
