"""訂正で処方量が変わった薬の、前の版から引き継いだ外用混合の原料を照合する(J05)。

今回の原料と前の版の原料を1対1で対応させ、値を残したまま薬の処方量か製品が変わった原料だけを対象にする。
同じ番号の原料を優先し、対応を決められない原料は対象にする。値を入れ直した原料は通常の検査に任せる。単位の換算と量の推定はしない。照合の値(binding)は訂正元の版にだけ使える。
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
    return dose.get("amount"), dose.get("unit"), dose.get("potency"), line.get("days"), line.get("times")


def _totals(component):
    """量と、チューブ欄から決まる総量。本数だけの欄は「本」の総量として別に扱う。"""
    quantity, tube, count = (component.get(key) for key in _AMOUNTS)
    stated = [(quantity, 1)] if quantity else []
    if tube and (tube["meaning"] != "container" or count):
        stated.append((tube, count if tube["meaning"] == "container" else 1))
    return [(value, Fraction(value["amount"]) * factor) for value, factor in stated]


def _evidence(component, unit):
    """(この原料が述べる値, 前の版の値として残り得る値)。根拠や意味の区分だけを変えた値は同じ値とみなす。"""
    amounts = {(value["unit"], str(total)) for value, total in _totals(component)}
    count, tube = component.get("tube_count"), component.get("tube_size")
    package = {(tube["unit"], str(Fraction(tube["amount"])))} if tube else set()
    counted = {("本", str(count))} if count else set()
    # 比の基準と濃度の記載は、入れ直しても同じ値になるため、残った値の根拠にしない。
    others = {("ratio", str(component["ratio"]))} if "ratio" in component else set()
    stated = amounts | (counted if unit == "本" else set())
    return frozenset(stated or package or others), frozenset(amounts | package | counted | others)


def _components(lines, instructions):
    """外用混合の原料を、番号(混合の番号と行番号)を付けて返す。指示ごとの内容の一覧も返す。"""
    parts, orders, seen = [], Counter(), Counter()
    for number, item in enumerate(instructions, 1):
        if item.get("kind") != "topical_mix":
            continue
        value = item.get("value", {})
        # 左右のように同じ混合を指す指示は、並んだ順で区別する。
        target = canonical(item.get("targets")).decode()
        seen[target] += 1
        order, contents = (target, seen[target]), []
        for component in value.get("components", ()):
            position = component.get("line_no")
            if not positive(position) or position > len(lines):
                continue
            line = lines[position - 1]
            primary, every = _evidence(component, (line.get("dosage") or {}).get("unit"))
            values = canonical({key: component[key] for key in _AMOUNTS + _OTHERS if key in component}).decode()
            content = _product(line), _prescribed(line), values
            parts.append({"instruction_no": number, "line_no": position, "component": component, "line": line,
                          "order": order, "number": (order, position), "product": content[0],
                          "prescribed": content[1], "values": values, "content": content,
                          "primary": primary, "every": every})
            contents.append(repr(content))
        context = canonical({key: entry for key, entry in value.items() if key != "components"}).decode()
        orders[context, tuple(sorted(contents))] += 1
    return parts, orders


def _match(previous, current):
    """照合が要る今回の原料と、その根拠になる前の原料を返す。前の原料は一度しか対応させない。"""
    unused, pending = list(previous), list(current)

    def pair(matches):
        for new in list(pending):
            old = next((entry for entry in unused if matches(new, entry)), None)
            if old is not None:
                unused.remove(old)
                pending.remove(new)
                yield new, old

    def same_number(new, old):
        return new["number"] == old["number"]

    def same_drug(new, old):
        return same_number(new, old) and new["product"] == old["product"]

    def retained(new, old):
        return bool(old["every"] & new["primary"])

    targets = []
    # 同じ番号で何も変わらない原料。
    list(pair(lambda new, old: same_number(new, old) and new["content"] == old["content"]))
    # 同じ番号の同じ薬に値が残る。処方量が変わっていれば、ほかの行に似た値があっても照合する。
    targets += [(new, [old]) for new, old in pair(lambda new, old: same_drug(new, old) and retained(new, old))
                if new["prescribed"] != old["prescribed"]]
    # 同じ混合の中で行が移った原料。
    list(pair(lambda new, old: new["order"] == old["order"] and new["content"] == old["content"]))
    # 同じ番号で薬だけが替わり、値が残る。
    targets += [(new, [old]) for new, old in pair(lambda new, old: same_number(new, old) and retained(new, old))]
    # 混合の番号が移った原料。
    list(pair(lambda new, old: new["content"] == old["content"]))
    # 同じ番号の薬で値を入れ直した原料。元の値は、ほかの原料の根拠にしない。
    list(pair(lambda new, old: same_drug(new, old) and not any(retained(new, entry) for entry in unused)))
    for new in pending:
        sources = [old for old in unused if retained(new, old)]
        if sources:
            targets.append((new, sources))
    return targets


def _compare(component, line, *, same_product):
    dose = line.get("dosage") or {}
    # 外用(101 の剤形区分 3)の製剤量(力価区分 1)だけが処方の総量。ほかは原文で照合する。
    if ((line.get("direction") or {}).get("form") != "3" or dose.get("potency") != "1"
            or not dose.get("amount")):
        return "unknown"
    unit, prescribed = dose.get("unit"), Fraction(dose["amount"])
    amounts = {total for value, total in _totals(component)
               if value["unit"] == unit and value["basis"] == "product"
               and value["meaning"] in ("preparation", "total", "container")}
    if unit == "本" and component.get("tube_count"):
        amounts.add(Fraction(component["tube_count"]))
    if any(amount > prescribed for amount in amounts):
        return "exceeds"
    # 別の製品に移った量は、部分使用や同量とは扱わない。
    if len(amounts) != 1 or not same_product:
        return "unknown"
    return "partial" if amounts.pop() < prescribed else "equal"


def required(before, lines, instructions):
    """この訂正で照合が要る原料を、今回の指示と原料の番号順に返す。"""
    previous, previous_orders = _components(before["lines"], before.get("instructions", ()))
    current, current_orders = _components(lines, instructions)
    # 指示と行を並べ替えただけなら、薬も量も値も変わっていない。
    if previous_orders == current_orders:
        return []
    result = []
    for part, sources in _match(previous, current):
        entry = {"instruction_no": part["instruction_no"], "line_no": part["line_no"],
                 "comparison": _compare(part["component"], part["line"],
                                        same_product=any(old["product"] == part["product"] for old in sources))}
        entry["binding"] = payload_hash([
            "topical-recheck", before["prescription_id"], before["version"], entry,
            sorted({repr(old["content"]) for old in sources}),
            part["values"], part["product"], part["prescribed"],
            # 示した混合の相手や部位が変わったら、同じ原料でも確認し直す。
            {key: instructions[part["instruction_no"] - 1].get(key) for key in ("targets", "value")},
            [other["content"] for other in current if other["instruction_no"] == part["instruction_no"]]])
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
        # exceeds のように判断のない結果は、何を指定しても拒否する。
        if (target is None or key in confirmed or item["binding"] != target["binding"]
                or target["comparison"] not in _DECISIONS or item["decision"] != _DECISIONS[target["comparison"]]):
            raise InvalidFields(["mix_recheck"])
        confirmed[key] = {"instruction_no": key[0], "line_no": key[1], "comparison": target["comparison"],
                          "decision": item["decision"]}
    if saving:
        for target in targets:
            if (target["instruction_no"], target["line_no"]) not in confirmed:
                raise InvalidFields([f"instructions.{target['instruction_no']}.mix_recheck"])
    return [confirmed[key] for key in sorted(confirmed)]
