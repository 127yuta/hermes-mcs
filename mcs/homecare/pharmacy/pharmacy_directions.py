"""処方編2.5の剤形・用法・用法補足。用量は薬品単位で照合し、日数と回数を混同しない。"""
from __future__ import annotations

from decimal import Decimal
import re
import unicodedata

import pharmacy_dosage as dosage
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


def _supplements(items, errors):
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
            supplements.append({"kind": item["kind"], "text": item["text"]})
    return supplements


# Reject clear placeholders, not unrecognised free text. These checks cannot establish clinical validity.
_UNRESOLVED = re.compile(r"^(?:部位|左右|左|右|両|条件|時刻|時間|用法|投与時刻)?[:(]?"
                         r"(?:未確認|未定|未記入|未入力|未指定|未選択|不明|不詳|要確認|確認中|指定なし|なし)[)]?$"
                         r"|[○〇?□]|^[-ー・.]+$")
_UNDECIDED_SIDE = re.compile(r"[左右](?:か|または|又は|あるいは|もしくは)[左右]|どちらか|いずれか|未確認|不明|未定")
_CLOCK = re.compile(r"(?<![0-9])(?:[01]?[0-9]|2[0-3])(?::[0-5][0-9](?![0-9])|時(?!間|[6-9][0-9]分)(?:[0-5]?[0-9]分|半)?)"
                    r"|(?<![0-9])24(?::00(?![0-9])|時(?!間|[1-9]))|[零一二三四五六七八九十]+時(?!間)|正午")
_CLOCK_LIKE = re.compile(r"(?:午[前後])?[0-9]+(?::[0-9:]*|時[0-9分半]*)")


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def _has_clock_details(extra, count):
    # A malformed item must not turn a plain list into unrestricted prose. Do not
    # expand a written interval or guess when a meal takes place.
    clocks = 0
    prose = False
    for text in extra:
        has_time = bool(_CLOCK.search(text))
        for slot in re.split(r"[、・/]|(?<!ご)と", text):
            if _CLOCK.fullmatch(re.sub(r"^午[前後]", "", slot)):
                clocks += 1
            elif _CLOCK_LIKE.fullmatch(slot) or _UNRESOLVED.search(slot) or (has_time and not slot):
                return False
            elif _CLOCK.search(slot):
                prose = True
    return prose or clocks == count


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
    extra = [_compact(item["text"]) for item in supplements if item["kind"] == "5"]
    usable = [text for text in extra if text != _compact(entry["name"]) and not _UNRESOLVED.search(text)]
    if entry["condition"]:
        # Repeating the same placeholder or a preparation instruction alone does not specify a condition.
        prompt = _compact(entry["name"].split("　", 1)[0])
        usable = [text for text in usable if text not in (prompt, "必要時", "適宜", "粉砕", "一包化", "隔日", "漸減")]
    if not usable or (entry["clock"] and not _has_clock_details(usable, entry["per_day"])):
        errors.append("direction.extra")


def _check_consistency(entry, row, errors):
    if row["direction"]["form"] not in entry["forms"]:
        errors.append("direction.form")
    route = row.get("route")
    if route and route != "other" and entry["routes"] and route not in entry["routes"]:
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
    supplements = _supplements(raw.get("supplements", []), errors)
    code = raw.get("code")
    entry = master.get(code)
    if not valid_text(name, 150):
        errors.append("usage")
    if code == master.DUMMY_CODE:
        # A specific official name cannot become a local alias of the dummy code.
        if isinstance(name, str) and master.match_name(name):
            errors.append("direction.code")
    elif entry is None:
        errors.append("direction.code")
    else:
        if entry["name"] != name:
            errors.append("usage")
        _check_details(entry, supplements, errors)
    return {"form": form, "form_name": label, "code": code, "edition": master.EDITION, "supplements": supplements}, entry


def _daily_count(entry, supplements, count, errors):
    if count is not None and (type(count) is not int or not 1 <= count <= 99):
        errors.append("per_day")
        return None
    # Only standalone counts in 181, never an upper limit, a condition or a clock time.
    declared = []
    for item in supplements:
        if item["kind"] == "5":
            match = re.fullmatch(r"(1日)?([0-9]{1,2})回", _compact(item["text"]))
            if match and (match[1] or entry and entry["specify_count"]):
                declared.append(int(match[2]))
    if not entry:
        # An unlisted 111 still cannot disagree with an explicit count. Never
        # turn a supplement into a value for an omitted field.
        if len(set(declared)) > 1 or any(n == 0 or count is not None and n != count for n in declared):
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


def check_supplements(lines, errors):
    """Check unambiguous 181 values only. A group instruction is not a dose per drug."""
    for pos, row in enumerate(lines, 1):
        if pos > 1 and lines[pos - 2]["rp_no"] == row["rp_no"]:
            continue  # Already checked the shared fields on the first line.
        multiple = pos < len(lines) and lines[pos]["rp_no"] == row["rp_no"]
        for n, item in enumerate(row["direction"]["supplements"], 1):
            if item["kind"] == "3" and row["interval_days"] not in (None, 2):
                if _compact(item["text"]) in ("隔日", "1日おき", "2日ごと"):
                    errors.append(f"lines.{pos}.interval_days")
                    break
            if item["kind"] == "7" and not multiple and dosage.single_conflicts(row, item["text"]):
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
