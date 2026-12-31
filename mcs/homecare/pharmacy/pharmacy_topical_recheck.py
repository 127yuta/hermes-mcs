"""訂正で処方量が変わった薬の、前の版から引き継いだ外用混合の原料を照合する(J05)。

前の版と同じ原料の値を残したまま、その薬の処方量か製品が変わった原料だけを対象にする。値を入れ直した原料は
通常の検査に任せる。単位の換算と量の推定はしない。照合の値(binding)は訂正元の版にだけ使える。
"""
from __future__ import annotations

from collections import Counter
from fractions import Fraction

from homecare_records import InvalidFields
from mcs_values import canonical, payload_hash, positive

_AMOUNTS = ("quantity", "tube_size", "tube_count")
_OTHERS = ("ratio", "ratio_basis", "strength")
_KEYS = {"instruction_no", "line_no", "binding", "decision"}
_DECISIONS = {"partial": "partial", "equal": "confirmed", "unknown": "confirmed"}


def _product(line):
    return line.get("drug_name"), line.get("code_system"), line.get("drug_code")


def _prescribed(line):
    """処方量の記載。並びや部位を変えても、この値が同じなら量は変わっていない。"""
    dose = line.get("dosage") or {}
    return dose.get("amount"), dose.get("unit"), line.get("days"), line.get("times")


def _carried(component):
    """前の版から残したかを見る値。量があれば量、なければ比と濃度。"""
    values = {key: component[key] for key in _AMOUNTS if key in component}
    values = values or {key: component[key] for key in _OTHERS if key in component}
    return canonical(values).decode() if values else None


def _components(lines, instructions):
    for number, item in enumerate(instructions, 1):
        if item.get("kind") != "topical_mix":
            continue
        for component in item.get("value", {}).get("components", ()):
            position = component.get("line_no")
            carried = _carried(component)
            if carried is not None and positive(position) and position <= len(lines):
                yield number, component, lines[position - 1], carried


def _stated_total(component):
    """製剤としての総量の記載。換算せず、書かれた単位のまま返す。"""
    quantity, tube, count = (component.get(key) for key in _AMOUNTS)
    stated = []
    if quantity:
        stated.append((quantity, 1))
    if tube and (tube["meaning"] != "container" or count):
        stated.append((tube, count if tube["meaning"] == "container" else 1))
    return [(value["unit"], Fraction(value["amount"]) * factor) for value, factor in stated
            if value["basis"] == "product" and value["meaning"] in ("preparation", "total", "container")]


def _compare(component, line, *, same_product):
    dose = line.get("dosage") or {}
    totals = _stated_total(component)
    # 外用(101 の剤形区分 3)の分量だけが処方の総量。ほかは原文で照合する。
    if (line.get("direction") or {}).get("form") != "3" or not dose.get("amount") or not totals:
        return "unknown"
    if any(unit != dose.get("unit") for unit, _ in totals) or len({amount for _, amount in totals}) != 1:
        return "unknown"
    amount, prescribed = totals[0][1], Fraction(dose["amount"])
    if amount > prescribed:
        return "exceeds"
    # 別の製品に移った量は、部分使用や同量とは扱わない。
    if not same_product:
        return "unknown"
    return "partial" if amount < prescribed else "equal"


def required(before, lines, instructions):
    """この訂正で照合が要る原料を、今回の指示と原料の番号順に返す。"""
    previous = list(_components(before["lines"], before.get("instructions", ())))
    unused = Counter((_product(line), _prescribed(line), carried) for _, _, line, carried in previous)
    current = list(_components(lines, instructions))
    changed = []
    # 変わっていない原料を先に対応させ、同じ薬の同じ量の行が並んでいても変えた行だけを残す。
    for entry in current:
        key = (_product(entry[2]), _prescribed(entry[2]), entry[3])
        if unused[key]:
            unused[key] -= 1
        else:
            changed.append(entry)
    result = []
    for number, component, line, carried in changed:
        product = _product(line)
        left = [key for key in unused if unused[key] and key[2] == carried]
        own = [key for key in left if key[0] == product]
        # 同じ薬に元の値がなく、対応の残っていない別の薬の値があれば、移した値として照合する。
        sources = sorted(own or left, key=repr)
        if not sources:
            continue
        comparison = _compare(component, line, same_product=bool(own))
        entry = {"instruction_no": number, "line_no": component["line_no"], "comparison": comparison}
        entry["binding"] = payload_hash(["topical-recheck", before["prescription_id"], before["version"], entry,
                                         sources, carried, product, _prescribed(line)])
        result.append(entry)
    return sorted(result, key=lambda entry: (entry["instruction_no"], entry["line_no"]))


def check(targets, decisions, *, saving):
    """指定された確認を対象と突き合わせる。保存では全対象の確認を求める。確認した内容を返す。"""
    if decisions is None:
        decisions = []
        if saving and targets:
            raise InvalidFields([f"instructions.{targets[0]['instruction_no']}.mix_recheck"])
    elif not isinstance(decisions, list) or not decisions:
        raise InvalidFields(["mix_recheck"])
    expected = {(t["instruction_no"], t["line_no"]): t for t in targets}
    confirmed = {}
    for item in decisions:
        if (not isinstance(item, dict) or item.keys() != _KEYS or not positive(item["instruction_no"])
                or not positive(item["line_no"])):
            raise InvalidFields(["mix_recheck"])
        key = item["instruction_no"], item["line_no"]
        target = expected.get(key)
        if (target is None or key in confirmed or item["binding"] != target["binding"]
                or item["decision"] != _DECISIONS.get(target["comparison"])):
            raise InvalidFields(["mix_recheck"])
        confirmed[key] = {"instruction_no": key[0], "line_no": key[1], "comparison": target["comparison"],
                          "decision": item["decision"]}
    if saving:
        for target in targets:
            if (target["instruction_no"], target["line_no"]) not in confirmed:
                raise InvalidFields([f"instructions.{target['instruction_no']}.mix_recheck"])
    return [confirmed[key] for key in sorted(confirmed)]
