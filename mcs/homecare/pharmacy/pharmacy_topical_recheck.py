"""訂正で処方量が変わった薬の、前の版から引き継いだ外用混合の原料を照合する(J05)。

今回の指示に対応する前の版の指示を決め、そこから値を残したまま薬の処方量か製品が変わった原料だけを対象にする。
対応を一つに決められない原料は対象にする。値を入れ直した原料は通常の検査に任せる。単位の換算と量の推定はしない。照合の値(binding)は訂正元の版にだけ使える。
"""
from __future__ import annotations

from collections import Counter, defaultdict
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
    others = {(key, str(component[key])) for key in _OTHERS if key in component}
    stated = amounts | (counted if unit == "本" else set())
    return frozenset(stated or package or others), frozenset(amounts | package | counted | others)


def _orders(lines, instructions):
    """外用混合の指示ごとに、対応付けに使う情報と原料を取り出す。"""
    orders = []
    for number, item in enumerate(instructions, 1):
        if item.get("kind") != "topical_mix":
            continue
        value = item.get("value", {})
        parts = []
        for component in value.get("components", ()):
            position = component.get("line_no")
            if not positive(position) or position > len(lines):
                continue
            line = lines[position - 1]
            primary, every = _evidence(component, (line.get("dosage") or {}).get("unit"))
            values = {key: component[key] for key in _AMOUNTS + _OTHERS if key in component}
            parts.append({"instruction_no": number, "line_no": position, "component": component, "line": line,
                          "product": _product(line), "prescribed": _prescribed(line), "primary": primary,
                          "every": every, "values": canonical(values).decode()})
        context = canonical({key: entry for key, entry in value.items() if key != "components"}).decode()
        orders.append({"context": context, "drugs": Counter(part["product"] for part in parts), "parts": parts,
                       "signature": (context, tuple(sorted(
                           repr((part["product"], part["prescribed"], part["values"])) for part in parts)))})
    return orders


def _correspondents(previous, current):
    """今回の指示ごとに、薬の組、重なる薬の数、部位や容器の順で最も近い前の指示を返す。複数なら全部。"""
    before = Counter(old["signature"] for old in previous)
    after = Counter(order["signature"] for order in current)
    spare = before - after

    def nearest(order, pool):
        scored = [((old["drugs"] == order["drugs"], sum((old["drugs"] & order["drugs"]).values()),
                    old["context"] == order["context"]), old) for old in pool]
        best = max((score for score, _ in scored if score[1]), default=None)
        return [old for score, old in scored if score == best]

    result = []
    for order in current:
        found = nearest(order, previous)
        exact = [old for old in found if old["signature"] == order["signature"]]
        if not exact:
            # そのまま残った指示は、直した指示の元の候補から外す。候補がなくなる場合は全部を見る。
            found = nearest(order, [old for old in previous if spare[old["signature"]]]) or found
        # 全く同じ指示は対応が決まる。ただし近い指示が消えたり変わったりしていれば、どれの続きか決められない。
        elif not any(spare[old["signature"]] for old in found):
            found = exact
        result.append(found)
    return result


def _unchanged(current, correspondents):
    """対応する前の指示のすべてで、同じ薬の同じ処方量に同じ値が載っていた原料を返す。"""
    groups = defaultdict(list)
    for order, found in zip(current, correspondents):
        for part in order["parts"]:
            matches = [[old for old in other["parts"] if old["product"] == part["product"]
                        and old["prescribed"] == part["prescribed"] and old["every"] & part["primary"]]
                       for other in found]
            if matches and all(matches):
                groups[part["product"], part["prescribed"], part["primary"]].append(
                    (part, [old for rows in matches for old in rows]))
    kept, claimed = set(), set()
    for rows in groups.values():
        lines = {part["line_no"] for part, _ in rows}
        sources = {old["line_no"] for _, matches in rows for old in matches}
        # 同じ値の行が前より増えていれば、どの行の量を直したか決められないので、全部を確かめる。
        if len(lines) <= len(sources):
            kept.update((part["instruction_no"], part["line_no"]) for part, _ in rows)
            claimed.update((old["instruction_no"], old["line_no"]) for _, matches in rows for old in matches)
    return kept, claimed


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
    previous = _orders(before["lines"], before.get("instructions", ()))
    current = _orders(lines, instructions)
    correspondents = _correspondents(previous, current)
    kept, claimed = _unchanged(current, correspondents)
    result = []
    for order, found in zip(current, correspondents):
        for part in order["parts"]:
            if (part["instruction_no"], part["line_no"]) in kept:
                continue
            matched = [(old, other in found) for other in previous for old in other["parts"]
                       if old["every"] & part["primary"]]
            # 対応しない指示で今も使われている値は、この指示へ引き継いだ値とはみなさない。
            matched = [(old, near) for old, near in matched
                       if near or (old["instruction_no"], old["line_no"]) not in claimed]
            if not matched:
                continue
            sources = [old for old, near in matched if near] or [old for old, _ in matched]
            comparison = _compare(part["component"], part["line"],
                                  same_product=any(old["product"] == part["product"] for old in sources))
            entry = {"instruction_no": part["instruction_no"], "line_no": part["line_no"],
                     "comparison": comparison}
            entry["binding"] = payload_hash([
                "topical-recheck", before["prescription_id"], before["version"], entry,
                sorted({repr((old["product"], old["prescribed"], old["values"])) for old in sources}),
                part["values"], part["product"], part["prescribed"]])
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
