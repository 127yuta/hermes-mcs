"""追加指示の対象と数量を、呼出元が確認した処方の版と許可した単位・意味に限定する。"""
import pharmacy_dosage as dosage
import pharmacy_rp as rp


class FieldValueError(ValueError):
    """Internal field validation error converted to InvalidFields by callers."""


def _target_count(scope, lines, groups, mixes):
    # 処方の検査からも呼ぶので、行数の上限はモジュールの初期化後に参照する。
    from pharmacy_prescriptions import MAX_LINES

    if not isinstance(lines, (list, tuple)) or not 1 <= len(lines) <= MAX_LINES:
        raise FieldValueError("lines")
    if scope == "prescription":
        return 1
    if scope == "rp":
        rows, field, limit = lines, "rp_no", rp.MAX_RP
    elif scope == "line":
        rows, field, limit = lines, "position", MAX_LINES
    elif scope == "group":
        rows, field, limit = groups, "group_no", rp.MAX_GROUPS
    elif scope == "mix":
        rows, field, limit = mixes, "mix_no", rp.MAX_MIXES
    else:
        raise FieldValueError("scope")
    if not isinstance(rows, (list, tuple)) or len(rows) > limit:
        raise FieldValueError("targets")

    # 正規化済みの薬品行は格納順が位置。旧行の用法から推定した RP 番号では指示を結ばない。
    count = 0
    for position, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise FieldValueError("targets")
        number = row.get(field, position if scope == "line" else None)
        if type(number) is not int or not 1 <= number <= limit:
            raise FieldValueError(field)
        if scope == "rp" and number == count:
            continue
        if number != count + 1:
            raise FieldValueError(field)
        count = number
    return count


def clean_targets(raw, lines, groups, mixes):
    """Keep the specified order within one scope. The surrounding instruction owns the patient and version."""
    if not isinstance(raw, list) or not raw or not isinstance(raw[0], dict):
        raise FieldValueError("targets")
    scope = raw[0].get("scope")
    count = _target_count(scope, lines, groups, mixes)
    if len(raw) > count:
        raise FieldValueError("targets")
    if scope == "prescription":
        if raw[0].keys() != {"scope"}:
            raise FieldValueError("targets")
        return [{"scope": scope}]
    seen = set()
    targets = []
    for item in raw:
        if not isinstance(item, dict) or item.keys() != {"scope", "number"} or item["scope"] != scope:
            raise FieldValueError("targets")
        number = item["number"]
        if type(number) is not int or not 1 <= number <= count or number in seen:
            raise FieldValueError("number")
        seen.add(number)
        targets.append({"scope": scope, "number": number})
    return targets


def clean_quantity(raw, *, units, bases, meanings, allow_fraction=False):
    """Validate the caller's exact choices without inferring a unit, converting or rounding the amount."""
    if not isinstance(raw, dict) or raw.keys() != {"amount", "unit", "basis", "meaning"}:
        raise FieldValueError("quantity")
    if type(allow_fraction) is not bool:
        raise FieldValueError("allow_fraction")
    amount = dosage._number(raw["amount"], single=allow_fraction)
    if not amount:
        raise FieldValueError("amount")
    result = {"amount": amount}
    for field, allowed in (("unit", units), ("basis", bases), ("meaning", meanings)):
        value = raw[field]
        if (not isinstance(value, str) or not value or not isinstance(allowed, (set, frozenset, tuple, list, dict))
                or value not in allowed):
            raise FieldValueError(field)
        result[field] = value
    return result
