"""処方編2.5の剤形・用法・用法補足。用量は薬品単位で照合し、日数と回数を混同しない。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
import unicodedata

from mcs_values import strict_json
import pharmacy_dosage as dosage
from pharmacy_rp import read_stored_timings
import pharmacy_usage_master as master

FORMS = {"1": "内服", "2": "頓服", "3": "外用", "4": "内服滴剤", "5": "注射", "6": "医療材料", "9": "不明"}
SUPPLEMENTS = {"1": "漸減", "2": "一包化", "3": "隔日", "4": "粉砕", "5": "用法の続き", "6": "部位", "7": "1回使用量"}
# Retain the ledger's grouping for the visit sheet and the next-date calculation. These are not drug-master form codes.
KINDS = {"1": "regular", "2": "prn", "3": "topical", "4": "other", "5": "injection", "6": "other", "9": "other"}
_FIELDS = {"form", "form_name", "code", "edition", "supplements"}


def valid_text(value, limit):
    """N fields have UTF-8 byte limits. Reject separators, line breaks, unpaired surrogates and empty values."""
    return (isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
            and not any(c in ",\u2028\u2029" or unicodedata.category(c).startswith("C") for c in value)
            and len(value.encode("utf-8")) <= limit)


# Match only standalone site labels. Never interpret an instruction or infer a site from a side.
_SITE_PREFIX = {"耳": "2G", "眼": "2H", "目": "2H", "鼻": "2J", "鼻腔": "2J", "鼻孔": "2J"}
_SITE_LABEL = re.compile(r"[左右両]側?の?(" + "|".join(_SITE_PREFIX) + ")")


def _supplements(items, entry, errors):
    # 181 follows the order on the form. Kinds 5 and 6 carry text without a JAMI supplement or site code.
    if not isinstance(items, list) or len(items) > 99:
        errors.append("direction.supplements")
        return []
    supplements = []
    for index, item in enumerate(items, 1):
        if (not isinstance(item, dict) or set(item) != {"kind", "text"} or not isinstance(item["kind"], str)
                or item["kind"] not in SUPPLEMENTS or not valid_text(item["text"], 150) or item in supplements):
            errors.append(f"direction.supplements.{index}")
        else:
            if item["kind"] == "6" and entry and entry["site"] == 2:
                label = _SITE_LABEL.fullmatch(_compact(item["text"]))
                if label and _SITE_PREFIX[label[1]] != entry["code"][:2]:
                    errors.append(f"direction.site_mismatch.{index}")
            supplements.append({"kind": item["kind"], "text": item["text"]})
    return supplements


# Reject clear placeholders, not unrecognised free text. These checks cannot establish clinical validity.
_UNRESOLVED = re.compile(r"^(?:部位|左右|左|右|両|条件|時刻|時間|用法|投与時刻)?[:(]?"
                         r"(?:未確認|未定|未記入|未入力|未指定|未選択|不明|不詳|要確認|確認中|指定なし|なし)[)]?$"
                         r"|[○〇?□]|^[-ー・.]+$")
_UNDECIDED_SIDE = re.compile(r"[左右](?:か|または|又は|あるいは|もしくは)[左右]|どちらか|いずれか|未確認|不明|未定")
# Read the whole clock token before checking bounds. A valid prefix (24時 in
# 24時01分) or an explanatory word must not turn a malformed time into prose.
_NUM = r"[0-9零一二三四五六七八九十百千万億兆]"
_CLOCK = re.compile(
    rf"正午|(?P<period>午前|午後|朝|昼|夕|夜)?(?P<hour>{_NUM}+)"
    rf"(?::(?P<colon>[0-9:]*)|時(?!間)(?P<minute>(?:半|{_NUM}+分)+|{_NUM}+(?=$|に|から|まで|ごろ|頃|[。.]))?)")
_DIGITS = str.maketrans("零一二三四五六七八九", "0123456789")


class UnreadableDirection(ValueError):
    """A stored electronic direction cannot safely be interpreted as a dosing schedule."""


class UnreadableTimings(UnreadableDirection):
    """A stored timing list cannot be projected onto a prescription editor without losing information."""


def read_stored(raw, *, decoded=False):
    """Read stored instructions without looking them up against a newer usage master."""
    try:
        data = raw if decoded else strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        raise UnreadableDirection("invalid_direction") from None
    code = data.get("code") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or not isinstance(data.get("form"), str) or data["form"] not in FORMS
            or not isinstance(data.get("form_name"), str)
            or code is not None and (not isinstance(code, str) or not code.strip())):
        raise UnreadableDirection("invalid_direction")
    errors = []
    _supplements(data.get("supplements"), None, errors)
    if errors:
        raise UnreadableDirection("invalid_direction")
    return data


def read_line(line, *, allow_unreadable=False, decoded=False):
    """明細列と展開済みの監査記録で同じ検査を行う。旧形式では構造化用法がなくても時点を調べる。"""
    if line.get("direction") is not None:
        try:
            line["direction"] = read_stored(line["direction"], decoded=decoded)
        except UnreadableDirection:
            if not allow_unreadable:
                raise
            line["direction"] = None
            line["unreadable_direction"] = True
    if decoded and "timings" not in line:
        return  # 欄のない旧形式に、指定なしを意味する空配列を補わない。
    line["timings"] = read_stored_timings(line["timings"], decoded=decoded)
    if line["timings"] is None:
        if not allow_unreadable:
            raise UnreadableTimings("invalid_direction")
        line["unreadable_direction"] = True


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _clock_number(text):
    digits = text.translate(_DIGITS)
    if re.fullmatch("[0-9]{1,2}", digits):
        return int(digits)
    if re.fullmatch("[1-9]?十[1-9]?", digits):
        tens, ones = digits.split("十")
        return int(tens or 1) * 10 + int(ones or 0)
    return -1


def _clock_key(match):
    if match[0] == "正午":
        return "", 12, 0
    hour = _clock_number(match["hour"])
    period = match["period"] or ""
    if match["colon"] is not None:
        if not re.fullmatch("[0-9]{2}", match["colon"]):
            return None
        minute = int(match["colon"])
    else:
        part = match["minute"] or "0分"
        if part != "半" and not part.endswith("分"):
            return None
        minute = 30 if part == "半" else _clock_number(part[:-1])
    if not 0 <= hour <= 24 or not 0 <= minute < 60 or (hour == 24 and minute):
        return None
    if period in ("午前", "午後"):
        if hour > 12:
            return None
        hour = hour % 12 + (12 if period == "午後" else 0)
        period = ""
    # Keep informal labels distinct without inferring the hour from a meal or time of day.
    return period, hour, minute


def _compact_clock_text(text):
    # Preserve whitespace only between clocks. Joining first would merge 8:00 20:00.
    parts = unicodedata.normalize("NFKC", text).split()
    compact = "".join(parts)
    cuts = [0]
    offset = 0
    for part in parts[:-1]:
        offset += len(part)
        if (re.search(r"(?:時|分|半|正午|:[0-9]{2})$", compact[:offset])
                and _CLOCK.match(compact, offset)):
            cuts.append(offset)
    cuts.append(len(compact))
    return "、".join(compact[a:b] for a, b in zip(cuts, cuts[1:]))


def _has_clock_details(extra, count):
    clocks = set()
    prose = False
    for text in extra:
        has_time = bool(_CLOCK.search(text))
        for slot in re.split(r"[、・/]|(?<!ご)と", text):
            slot = slot.rstrip("。.")
            if _UNRESOLVED.search(slot) or (has_time and not slot):
                return False
            for match in _CLOCK.finditer(slot):
                if match["colon"] is not None and slot[:match.start()].endswith("比"):
                    continue
                key = _clock_key(match)
                if key is None:
                    return False
                if match[0] != slot:
                    # Do not expand written intervals or infer times from free text.
                    prose = True
                elif key in clocks:
                    return False
                else:
                    clocks.add(key)
    return prose or len(clocks) == count


def _check_details(entry, supplements, errors):
    sites = [_compact(item["text"]) for item in supplements if item["kind"] == "6"]
    if entry["site"] >= 2 and not sites:
        errors.append("direction.site")
    elif entry["site"] == 2:
        if any(_UNRESOLVED.search(site) or _UNDECIDED_SIDE.search(site) or not re.search("[左右両]", site)
               for site in sites):
            errors.append("direction.side")
    elif entry["site"] == 3 and any(_UNRESOLVED.search(site) for site in sites):
        errors.append("direction.site")
    if not any(entry[key] for key in ("guide", "condition", "timing", "clock", "interval")):
        return
    normalize = _compact_clock_text if entry["clock"] else _compact
    extra = [normalize(item["text"]) for item in supplements if item["kind"] == "5"]
    usable = [text for text in extra if text != _compact(entry["name"]) and not _UNRESOLVED.search(text)]
    if entry["condition"]:
        # Repeating the same placeholder or a preparation instruction alone does not specify a condition.
        prompt = _compact(entry["name"].split("　", 1)[0])
        usable = [text for text in usable if text not in (prompt, "必要時", "適宜", "粉砕", "一包化", "隔日", "漸減")]
    if not usable or (entry["clock"] and not _has_clock_details(usable, entry["per_day"])):
        errors.append("direction.extra")


def route_conflicts(row, route, *, entry=None):
    """Check an explicit route from either the line or its additional instruction."""
    if not route or route == "other":
        return False
    if entry is None:
        # Only a matching name and edition can bind a stored line to the current master.
        code = (row.get("direction") or {}).get("code")
        entry = master.direction_masters([row]).get(code)
    return bool(entry and (route in entry["forbidden_routes"] or entry["routes"] and route not in entry["routes"]))


def _check_consistency(entry, row, errors):
    if row["direction"]["form"] not in entry["forms"]:
        errors.append("direction.form")
    if route_conflicts(row, row.get("route"), entry=entry):
        errors.append("route")
    slots = row.get("timings")
    if slots and entry["timings"] and set(slots) != set(entry["timings"]):
        errors.append("timings")


def _direction(raw, name, errors):
    if not isinstance(raw, dict) or raw.keys() - _FIELDS:
        errors.append("direction")
        return {}, None
    form, label = raw.get("form"), raw.get("form_name", "")
    if not isinstance(form, str) or form not in FORMS:
        errors.append("direction.form")
        form = ""
    if label != "" and (form != "9" or not valid_text(label, 6)):
        errors.append("direction.form_name")
    if raw.get("edition") != master.EDITION:
        errors.append("direction.edition")
    code = raw.get("code")
    entry = master.get(code)
    supplements = _supplements(raw.get("supplements", []), entry, errors)
    if not valid_text(name, 150):
        errors.append("usage")
    if code == master.DUMMY_CODE:
        if master.is_listed(name):
            errors.append("direction.code")
    elif entry is None:
        errors.append("direction.code")
    else:
        if entry["name"] != name:
            errors.append("usage")
        _check_details(entry, supplements, errors)
    return {"form": form, "form_name": label, "code": code, "edition": master.EDITION, "supplements": supplements}, entry


# 末尾の句点は許す。「まで」など条件の続く表現は回数とみなさない。
_DAILY_COUNT = re.compile(r"([1１]\s*日|毎日)?\s*([0-9０-９]{1,2})\s*回\s*[。.．]?")


def _declared_counts(entry, supplements):
    # Only standalone counts in 181, never an upper limit, a condition or a clock time.
    declared = []
    for item in supplements:
        if item["kind"] == "5":
            match = _DAILY_COUNT.fullmatch(_compact(item["text"]))
            if match and (match[1] or entry and entry["specify_count"]):
                declared.append(int(match[2]))
    return declared


def _declared_count_matches(count, declared):
    if count is None and declared:
        count = declared[0]
    return all(n > 0 and n == count for n in declared)


def _single_conflicts(row, item, count, *, shared):
    # 同じ剤の複数の薬に共通する補足から、個々の薬の1回量を決めない。
    return not shared and item["kind"] == "7" and dosage.single_conflicts(row, item["text"], daily_count=count)


def timing_count_matches(row, timings, *, shared):
    """旧指示の時点数を明記された回数と用量に照らす。回数欄の欠落と空欄は区別する。"""
    if "per_day" not in row:
        return False
    supplements = row["direction"]["supplements"]
    declared = _declared_counts(None, supplements)
    count = len(timings) or row["per_day"]
    if not _declared_count_matches(count, declared):
        return False
    if declared:
        count = declared[0]
    return not dosage.count_conflicts(row, count) and not any(
        _single_conflicts(row, item, count, shared=shared) for item in supplements)


def _daily_count(entry, supplements, count, errors):
    if count is not None and (type(count) is not int or not 1 <= count <= 99):
        errors.append("per_day")
        return None
    declared = _declared_counts(entry, supplements)
    if not entry:
        # An unlisted 111 still cannot disagree with an explicit count. Never
        # turn a supplement into a value for an omitted field.
        if not _declared_count_matches(count, declared):
            errors.append("direction.extra")
        return count
    fixed = entry["per_day"]
    if fixed is not None and count is not None and count != fixed:
        errors.append("per_day")
    if (entry["variable"] or entry["as_needed"]) and count is not None:
        errors.append("per_day")
    # Guide 2(エ) reserves the free-count Z code for frequencies outside 1–10.
    if entry["specify_count"] and (count is None or count <= 10):
        errors.append("per_day")
    if ((entry["specify_count"] and not declared)
            or any(value != (fixed or count) for value in declared)):
        errors.append("direction.extra")
    return fixed or count


def spacing(line):
    """Return the recorded spacing that can change a dosing period. Do not infer dates from 181 text."""
    days = line.get("interval_days") or 1
    supplemental = (line.get("direction") or {}).get("supplements", ())
    return days if days > 1 else None, tuple(item["text"] for item in supplemental if item["kind"] == "3")


def first_dose_matches(row, count, *, shared, rules):
    """Require structured doses and check the directions against this slot's confirmed dates."""
    direction = row.get("direction")
    if not direction or not row.get("dosage") or dosage.count_conflicts(row, count):
        return False
    for item in direction.get("supplements", ()):
        kind, text = item["kind"], item["text"]
        if kind in ("1", "5"):
            # Compare complete statements only. Never schedule a dose from the note.
            if (match := _DAILY_COUNT.fullmatch(text)) and match[1]:
                if int(match[2]) != count or (match[1] == "毎日" and any(
                        r["value"]["pattern"] != "daily" for r in rules)):
                    return False
                continue
            if match := re.fullmatch(r"([月火水木金土日])曜日のみ服用[。.．]?", text):
                weekday = "月火水木金土日".index(match[1])
                if any(r["value"]["pattern"] != "specific_dates" or not r["value"].get("dates") or any(
                        date.fromisoformat(day).weekday() != weekday for day in r["value"]["dates"]) for r in rules):
                    return False
                continue
        elif kind != "7":
            continue
        # A shared 181 amount cannot be assigned to each drug in the group.
        if shared or not dosage.supplement_matches(row, text, count, single=kind == "7"):
            return False
    return True


def check_supplements(lines, errors):
    """Check unambiguous 181 values only. A group instruction is not a dose per drug."""
    for pos, row in enumerate(lines, 1):
        if pos > 1 and lines[pos - 2]["rp_no"] == row["rp_no"]:
            continue  # Already checked the shared fields on the first line.
        multiple = pos < len(lines) and lines[pos]["rp_no"] == row["rp_no"]
        supplements = row["direction"]["supplements"]
        declared = _declared_counts(None, supplements) if not multiple and row["per_day"] is None else []
        count = declared[0] if declared else None
        if count is not None and dosage.count_conflicts(row, count):
            errors.append(f"lines.{pos}.direction.extra")
        for n, item in enumerate(supplements, 1):
            if item["kind"] == "3" and row["interval_days"] not in (None, 2):
                if _compact(item["text"]) in ("隔日", "1日おき", "2日ごと"):
                    errors.append(f"lines.{pos}.interval_days")
                    break
            if _single_conflicts(row, item, count, shared=multiple):
                errors.append(f"lines.{pos}.direction.single.{n}")


def dispensing_quantity(line):
    """101 counts days or administrations. For a total already given in 201 the multiplier is exactly one."""
    form = line["direction"]["form"]
    return line.get("days") if form == "1" else line.get("times") if form == "2" else 1


def _compatibility_values(row):
    """Non-editable views for existing readers, derived from one authoritative set of quantities."""
    amount = row["dosage"]
    form = row["direction"]["form"]
    value, unit = amount["amount"], amount["unit"]
    single = value if form == "2" else amount["single"]
    daily = form == "1"
    return {"dose": dosage.with_unit(single, unit) if single else "",
            "daily_quantity": float(value) if daily else None, "quantity_unit": unit if daily else "",
            "total_quantity": None if daily else float(Decimal(value) * dispensing_quantity(row)),
            "total_unit": "" if daily else unit}


def clean(line, row, errors):
    """Validate shared 101/111/181 values and the current drug. No free-text interpretation on the write path."""
    direction, entry = _direction(line.get("direction"), line.get("usage"), errors)
    row["direction"] = direction
    if entry:
        _check_consistency(entry, row, errors)
    form = direction.get("form")
    kind = row["line_kind"] = KINDS.get(form, "")
    if "line_kind" in line and line["line_kind"] != kind:
        errors.append("line_kind")
    if not row["rp_no"]:
        errors.append("rp_no")
    if form == "1" and not row["days"]:
        errors.append("days")
    if form == "2" and not row["times"]:
        errors.append("times")
    row["per_day"] = _daily_count(entry, direction.get("supplements", []), line.get("per_day"), errors)
    row["dosage"] = dosage.clean(line.get("dosage"), form=form, daily_count=row["per_day"], errors=errors)
    if errors:
        return
    for key, projected in _compatibility_values(row).items():
        # A read record may be sent back verbatim. Reject stale projections after a field was edited.
        if key in line and (isinstance(line[key], bool) or line[key] != projected):
            errors.append(key)
        row[key] = projected
