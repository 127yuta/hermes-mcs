"""処方の剤（Rp）・調剤のグループ・混合・包外の規則を1か所に持つ（#1084）。読めないものは推測で埋めない。"""
from __future__ import annotations

import json
import re
import unicodedata

from homecare_records import text_field
import pharmacy_usage

# The fields every line of one rp shares. usage_read, the daily quantity and the dose belong to each drug.
RP_SHARED = ("usage", "line_kind", "kind_source", "timings", "per_day", "interval_days", "days", "times",
             "started_on", "ended_on", "route", "administration")
MAX_RP = 60
MAX_GROUPS = 20
MAX_MIXES = 20
# Provisional list of injection routes (owner decision 2026-12-19): codes are stored, names are shown.
ROUTES = {"subcutaneous": "皮下", "intravenous": "静脈", "intramuscular": "筋肉", "continuous_sc": "持続皮下",
          "central_venous": "中心静脈", "other": "その他"}
PACK_EXCLUSIONS = {"moisture": "吸湿", "light": "遮光", "size": "大きさ", "shape": "形", "physician": "医師の指示",
                   "preference": "本人や家族の希望", "prn": "頓用", "other": "その他"}
KIND_SOURCES = ("", "master", "usage", "manual")
PREP_KINDS = {"one_pack": "一包化", "crush": "粉砕", "separate": "別包"}
# A total is written for what is not taken every day; a daily line's amount follows from its days.
TOTAL_KINDS = ("prn", "topical", "injection", "other")
GROUP_FIELDS = ("group_no", "kind", "label", "timings", "note", "positions")
MIX_FIELDS = ("mix_no", "rp_no", "ratio_text", "note")
# Only standalone units: suffixes such as 錠まで and mg/kg are not total units (pharmacy_lines.js).
_DOSE = re.compile(r"([0-9]+)(?:\.([0-9]+))?\s*([^\s0-9.]{1,10})")
_PLAIN_UNITS = frozenset("錠 包 枚 カプセル mg g mL ml 単位 本 瓶 袋 μg mcg 滴 管 個".split())


def dose_amount(dose, count=1, *, check_unit=None):
    """Suggest only a plain unit. For a manually entered total keep checking any identical unit."""
    if not isinstance(dose, str) or len(dose) > 60:
        return None
    match = _DOSE.fullmatch(unicodedata.normalize("NFKC", dose).strip())
    if not match or (match[3] not in _PLAIN_UNITS if check_unit is None else match[3] != check_unit):
        return None
    fraction = match[2] or ""
    digits = int(match[1] + fraction) * count
    return (float(f"{digits}e-{len(fraction)}"), match[3]) if digits > 0 or check_unit else None


def total_identity(line):
    """An unchanged total can survive an edit, including one rounded by an older screen."""
    return tuple(line[field] for field in ("drug_name", "code_system", "drug_code", "line_kind", "dose",
                                            "times", "total_quantity", "total_unit"))


def prn_times(line):
    """An as-needed line saved before 0020 kept its count in ``days``: read it as ``times``.

    Only a line marked as-needed is read this way; a line without a kind is never guessed."""
    if line.get("line_kind") == "prn" and line.get("times") is None and line.get("days") is not None:
        return {**line, "times": line["days"], "days": None}
    return line


def _shared(line):
    return tuple(tuple(value) if isinstance(value, list) else value for value in (line.get(field) for field in RP_SHARED))


def rp_numbers(lines):
    """The rp of each line: the stored numbers when every line has one, else neighbours with equal shared fields.

    The grouping of old data uses the same fields the save checks, so an old prescription saved with these numbers
    passes unchanged. Two rps of exactly the same usage and days read as one; no line is lost."""
    stored = [line.get("rp_no") for line in lines]
    if lines and all(type(number) is int for number in stored):
        return stored
    numbers, previous, current = [], None, 0
    for line in lines:
        shared = _shared(line)
        if current == 0 or shared != previous:
            current, previous = current + 1, shared
        numbers.append(current)
    return numbers


def is_rp_form(lines):
    """Whether every line carries a stored rp number (the form 0020 introduced)."""
    return bool(lines) and all(type(line.get("rp_no")) is int for line in lines)


def kind_errors(line, previous_totals=None):
    """Field names that a line of its kind may not carry, or that disagree with each other."""
    kind, errors = line["line_kind"], []
    if line["times"] is not None and kind != "prn":
        errors.append("times")
    if kind == "prn" and line["times"] is not None and line["days"] is not None:
        errors.append("days")
    if line["total_quantity"] is not None and kind not in TOTAL_KINDS:
        errors.append("total_quantity")
    if (line["total_quantity"] is None) != (not line["total_unit"]):
        errors.append("total_unit")
    if kind != "injection":
        errors.extend(field for field in ("route", "administration") if line[field])
    if line["route"] and line["route"] not in ROUTES:
        errors.append("route")
    if line["kind_source"] not in KIND_SOURCES:
        errors.append("kind_source")
    if line["pack_exclusion"] and line["pack_exclusion"] not in PACK_EXCLUSIONS:
        errors.append("pack_exclusion")
    if (line["pack_exclusion"] == "other" and not line["pack_exclusion_note"]) or (
            line["pack_exclusion_note"] and not line["pack_exclusion"]):
        errors.append("pack_exclusion_note")
    if line["times"] and line["total_quantity"] is not None:
        total = dose_amount(line["dose"], line["times"], check_unit=unicodedata.normalize("NFKC", line["total_unit"]))
        if total and total[0] != line["total_quantity"]:
            key = total_identity(line)
            if previous_totals and previous_totals[key]:
                previous_totals[key] -= 1
            else:
                errors.append("total_quantity")
    return errors


def rp_errors(lines):
    """``lines.N.<field>`` for rp numbers that are partly missing, out of order, or rps whose shared fields differ."""
    numbers = [line.get("rp_no") for line in lines]
    if all(number is None for number in numbers):
        return []
    missing = [f"lines.{index}.rp_no" for index, number in enumerate(numbers, 1) if number is None]
    if missing:
        return missing
    errors, heads, last = [], {}, 0
    for index, (line, number) in enumerate(zip(lines, numbers), 1):
        if number == last:
            errors.extend(f"lines.{index}.{field}" for field in RP_SHARED if line.get(field) != heads[number].get(field))
        elif number == last + 1:
            heads[number], last = line, number
        else:
            errors.append(f"lines.{index}.rp_no")
    return errors


def _numbered(raw, name, limit, bad):
    if not isinstance(raw, list) or len(raw) > limit:
        bad.append(name)
        return []
    return raw


def clean_timings(timings, errors):
    """Validate and normalize the same dosing slots for a drug and a preparation group."""
    if not isinstance(timings, list) or any(not isinstance(t, str) or t not in pharmacy_usage.TIMING_WORDS for t in timings):
        errors.append("timings")
        return []
    return sorted(set(timings))


def _clean_groups(raw, count, bad):
    groups = []
    for index, group in enumerate(_numbered(raw, "prep_groups", MAX_GROUPS, bad), 1):
        where = f"prep_groups.{index}"
        if not isinstance(group, dict) or any(key not in GROUP_FIELDS for key in group):
            bad.append(where)
            continue
        errors = []
        if type(group.get("group_no")) is not int or group["group_no"] != index:
            errors.append("group_no")  # numbered 1.. in order, without gaps
        if not isinstance(group.get("kind"), str) or group["kind"] not in PREP_KINDS:
            errors.append("kind")
        label = text_field(group, errors, "label", 20)
        note = text_field(group, errors, "note", 100)
        timings = clean_timings(group.get("timings", []), errors)
        positions = group.get("positions")
        if (not isinstance(positions, list) or not positions
                or any(type(position) is not int or not 1 <= position <= count for position in positions)
                or len(set(positions)) != len(positions)):
            errors.append("positions")
            positions = []
        bad.extend(f"{where}.{field}" for field in errors)
        groups.append({"group_no": index, "kind": group.get("kind"), "label": label, "timings": timings,
                       "note": note, "positions": sorted(positions)})
    return groups


def _clean_mixes(raw, bad):
    mixes = []
    for index, mix in enumerate(_numbered(raw, "mixes", MAX_MIXES, bad), 1):
        where = f"mixes.{index}"
        if not isinstance(mix, dict) or any(key not in MIX_FIELDS for key in mix):
            bad.append(where)
            continue
        errors = []
        if type(mix.get("mix_no")) is not int or mix["mix_no"] != index:
            errors.append("mix_no")
        if type(mix.get("rp_no")) is not int or not 1 <= mix["rp_no"] <= MAX_RP:
            errors.append("rp_no")
        ratio = text_field(mix, errors, "ratio_text", 40)
        note = text_field(mix, errors, "note", 100)
        bad.extend(f"{where}.{field}" for field in errors)
        mixes.append({"mix_no": index, "rp_no": mix.get("rp_no"), "ratio_text": ratio, "note": note})
    return mixes


def clean_prep(raw_groups, raw_mixes, lines, bad):
    """Checked groups and mixes for these cleaned lines; the server writes the marks of the lines inside them.

    A line outside every one-pack group, or without a mix number, keeps the mark it was sent with: an old mark
    never becomes a group or a mix by itself."""
    groups = _clean_groups(raw_groups, len(lines), bad)
    mixes = _clean_mixes(raw_mixes, bad)
    if not is_rp_form(lines):
        # Groups and mixes belong to the rp form; an old-form save carries none.
        if groups:
            bad.append("prep_groups")
        if mixes:
            bad.append("mixes")
        bad.extend(f"lines.{index}.mix_no" for index, line in enumerate(lines, 1) if line.get("mix_no") is not None)
        return [], []
    for group in groups:
        if group["kind"] != "one_pack":
            continue
        for position in group["positions"]:
            if lines[position - 1]["pack_exclusion"]:
                bad.append(f"lines.{position}.pack_exclusion")
            lines[position - 1]["one_pack"] = True
    numbers = {mix["mix_no"] for mix in mixes}
    for index, mix in enumerate(mixes, 1):
        members = [position for position, line in enumerate(lines, 1) if line["mix_no"] == mix["mix_no"]]
        if len(members) < 2:
            bad.append(f"mixes.{index}")
        rps = {lines[position - 1]["rp_no"] for position in members}
        if len(rps) > 1:  # a mix stays inside one rp (owner decision)
            bad.extend(f"lines.{position}.mix_no" for position in members if lines[position - 1]["rp_no"] != mix["rp_no"])
        elif rps and mix["rp_no"] not in rps:
            bad.append(f"mixes.{index}.rp_no")
        for position in members:
            lines[position - 1]["mixing"] = True
    bad.extend(f"lines.{index}.mix_no" for index, line in enumerate(lines, 1)
               if line["mix_no"] is not None and line["mix_no"] not in numbers)
    return groups, mixes


def group_rows(prescription_id, groups):
    """The rows of the group and member tables for one prescription."""
    return ([(prescription_id, group["group_no"], group["kind"], group["label"],
              json.dumps(group["timings"], ensure_ascii=False), group["note"]) for group in groups],
            [(prescription_id, group["group_no"], position) for group in groups for position in group["positions"]])
