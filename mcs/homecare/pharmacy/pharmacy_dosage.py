"""電子処方箋の薬品ごとの分量・単位換算・不均等量・1回量を文字列のまま検証する。"""
from __future__ import annotations

from decimal import Context, Decimal, ROUND_HALF_UP
from fractions import Fraction
import re
import unicodedata

# 医薬品マスターの単位のうち、数で数えるもの。力価で量を書くことはない。
COUNTED_UNITS = frozenset(("錠", "カプセル", "丸", "包", "枚", "個", "本", "瓶", "管", "筒", "袋", "缶", "容器", "キット", "組",
                           "セット", "シート", "カセット", "シリンジ", "ブリスター"))

# Only width variants: general NFKC would turn, for instance, a superscript into another digit.
_WIDTH = str.maketrans("０１２３４５６７８９．／", "0123456789./")


def with_unit(amount: str, unit: str) -> str:
    """Separate a package size or decimal prefix from the quantity it describes."""
    gap = " " if unit[:1].isdigit() or unit.startswith((".", "．", ",", "，")) else ""
    return amount + gap + unit


def _number(value, *, coefficient=False, single=False):
    """201/211/221 use up to 6 integer and 5 decimal places. Only 241 permits a fraction."""
    if not isinstance(value, str):
        return ""
    text = value.strip(" 　").translate(_WIDTH)
    if single and re.fullmatch(r"[0-9]+/[0-9]+", text):
        top, bottom = (part.lstrip("0") for part in text.split("/"))
        return f"{top}/{bottom}" if top and bottom and len(top) + len(bottom) <= 11 else ""
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
        return ""
    whole, _, decimals = text.partition(".")
    whole, decimals = whole.lstrip("0") or "0", decimals.rstrip("0")
    if len(whole) > 6 or (len(decimals) > 5 and not coefficient):
        return ""
    if len(decimals) > 5:
        # The sixth digit alone determines ROUND_HALF_UP for positive coefficients.
        number = Decimal(whole + "." + decimals[:6]).quantize(
            Decimal("0.00001"), context=Context(prec=12, rounding=ROUND_HALF_UP))
        if not 0 < number < 1000000:
            return ""
        return format(number, "f").rstrip("0").rstrip(".")
    if decimals:
        return whole + "." + decimals
    return whole if whole != "0" else ""


def _unit(value):
    if not isinstance(value, str) or len(value) > 128:
        return ""
    text = unicodedata.normalize("NFKC", value).strip(" ")
    if any(c in ",\"'" or c.isspace() or unicodedata.category(c).startswith("C") for c in text):
        return ""
    return text if len(text.encode("utf-8")) <= 18 and not re.fullmatch(r"[0-9.]+", text) else ""


def _single_matches(amount, single, count):
    # 201 is the daily amount for oral drugs. Even without a count in 111, one dose cannot exceed it.
    daily, dose = Fraction(amount), Fraction(single)
    return dose <= daily if count is None else dose * count == daily


def count_conflicts(row, count):
    """Check an explicit daily frequency without filling in the saved frequency."""
    values = row["dosage"]
    if row["direction"]["form"] != "1" or count is None:
        return False
    if values["portions"]:
        return len(values["portions"]) != count
    return bool(values["single"]) and not _single_matches(values["amount"], values["single"], count)


def _units(values):
    yield values["unit"], "1"
    if values["conversion"]:
        yield values["standard_unit"], values["conversion"]


def _oral_single_matches(values, amount, count):
    if values["portions"]:
        return all(amount == Fraction(part) for part in values["portions"])
    if values["single"]:
        return amount == Fraction(values["single"])
    return amount > 0 and _single_matches(values["amount"], amount, count)


_SINGLE_LABEL = r"1\s*回(?:\s*量|\s*につき)?"
_SINGLE_AMOUNT = rf"(?:{_SINGLE_LABEL} *:? *)?([0-9]+(?:[./][0-9]+)?)"
_DOSE_UNITS = COUNTED_UNITS | {"粒", "滴", "単位", "mg", "g", "μg", "mL", "ml"}


_NOTE_AMOUNT = re.compile(
    rf"(?<![0-9./])(?:(?<!日)(?<!日に){_SINGLE_LABEL}:?)?([0-9]+(?:[./][0-9]+)?)"
    rf"(?:{'|'.join(map(re.escape, sorted(_DOSE_UNITS, key=lambda u: (-len(u), u))))})(?:ずつ)?")


def without_note_amounts(text):
    """時点照合用に分量だけを外す。「1日1回」の回数は「1回量」の見出しと区別する。"""
    return _NOTE_AMOUNT.sub(lambda m: "" if _number(m[1], single=True) else m[0], text)


def single_amount_only(text):
    """幅と空白をそろえた補足の全体が、既知の単位を使う1回量かを判定する。"""
    match = re.fullmatch(_SINGLE_AMOUNT + r"([^0-9./]+)", text)
    return bool(match and match[2] in _DOSE_UNITS and _number(match[1], single=True))


def single_conflicts(row, text, *, daily_count=None):
    """Compare a standalone dose in the recorded unit or its explicit equivalent."""
    form, values = row["direction"]["form"], row["dosage"]
    if form not in ("1", "2", "3"):
        return False
    text = unicodedata.normalize("NFKC", text).strip()
    for unit, factor in _units(values):
        # A package size starting with a digit needs a separator.
        separator = r" +" if unit[:1].isdigit() or unit.startswith(".") else r" *"
        match = re.fullmatch(_SINGLE_AMOUNT + separator + re.escape(unit) + r"(?: *[。.])?", text)
        if match:
            try:
                amount = Fraction(match[1]) / Fraction(factor)
            except ZeroDivisionError:
                return True
            break
    else:
        return False
    if form == "3":
        return not amount or amount > Fraction(values["amount"])
    if form == "2":
        return amount != Fraction(values["amount"])
    return not _oral_single_matches(values, amount, row["per_day"] or daily_count)


def quantity_matches(row, quantity, count, *, whole):
    """Require positive evidence for a first dose, using the original number of slots on the line."""
    values = row.get("dosage") or {}
    basis = {"1": "product", "2": "potency"}.get(values.get("potency"))
    if (row.get("direction") or {}).get("form") != "1" or not basis or quantity["basis"] != basis:
        return False
    for unit, factor in _units(values):
        if quantity["unit"] == unit:
            amount = Fraction(quantity["amount"]) / Fraction(factor)
            break
    else:
        return False
    if quantity["meaning"] == "day":
        return whole and amount == Fraction(values["amount"])
    # A partial schedule does not establish equal doses at the other slots.
    if quantity["meaning"] != "single" or not (whole or values["single"] or values["portions"]):
        return False
    return _oral_single_matches(values, amount, count)


def supplement_matches(row, text, count, *, single):
    """A 181 single dose can omit its label. A continuation must identify the amount's meaning."""
    # Preserve digit boundaries. NFKC on the whole note could turn a superscript into another digit.
    match = re.fullmatch(rf"(?:({_SINGLE_LABEL}|1\s*日\s*量)\s*[:：]?\s*)?"
                         r"([0-9]+(?:[./][0-9]+)?)(\s*)(\S+?)\s*。?", text.translate(_WIDTH))
    if not match or not (single or match[1]):
        return False
    daily = "日" in (match[1] or "")
    amount, unit = _number(match[2], single=True), _unit(match[4])
    if (single and daily) or not amount or not unit or (not match[3] and (unit[0].isdigit() or unit[0] == ".")):
        return False
    quantity = {"amount": amount, "unit": unit, "basis": "product", "meaning": "day" if daily else "single"}
    return quantity_matches(row, quantity, count, whole=True)


def clean(raw, *, form, daily_count, errors):
    """Normalize one drug. Report invalid fields to the enclosing line; never infer a missing dose."""
    result = {"amount": "", "unit": "", "potency": "", "standard_unit": "", "conversion": "", "portions": [], "single": ""}
    if not isinstance(raw, dict):
        errors.append("dosage")
        return result
    if raw.keys() - result.keys() or form not in ("1", "2", "3", "4", "5", "6", "9") or (
            daily_count is not None and (type(daily_count) is not int or not 1 <= daily_count <= 99)):
        errors.append("dosage")
        return result

    amount = result["amount"] = _number(raw.get("amount"))
    unit = result["unit"] = _unit(raw.get("unit"))
    potency = raw.get("potency")
    if isinstance(potency, str) and potency.translate(_WIDTH) in ("1", "2"):
        result["potency"] = potency.translate(_WIDTH)
    for key in ("amount", "unit", "potency"):
        if not result[key]:
            errors.append("dosage." + key)

    standard = result["standard_unit"] = _unit(raw.get("standard_unit", ""))
    if raw.get("standard_unit", "") != "" and not standard:
        errors.append("dosage.standard_unit")
    conversion = raw.get("conversion", "")
    if standard and unit and standard != unit:
        result["conversion"] = _number(conversion, coefficient=True)
        if not result["conversion"]:
            errors.append("dosage.conversion")
    elif conversion != "":
        errors.append("dosage.conversion")

    portions = raw.get("portions", [])
    single = raw.get("single", "")
    if portions != []:
        if not isinstance(portions, list) or form != "1" or not 2 <= len(portions) <= 5:
            errors.append("dosage.portions")
        else:
            values = [_number(part) for part in portions]
            if (not all(values) or (daily_count is not None and len(values) != daily_count)
                    or (amount and sum(map(Fraction, values)) != Fraction(amount))):
                errors.append("dosage.portions")
            else:
                result["portions"] = values
    if single != "":
        value = _number(single, single=True)
        if (form != "1" or portions != [] or not value
                or (amount and not _single_matches(amount, value, daily_count))):
            errors.append("dosage.single")
        else:
            result["single"] = value
    return result
