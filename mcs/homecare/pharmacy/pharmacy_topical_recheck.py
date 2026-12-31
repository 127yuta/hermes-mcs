"""訂正で処方量が変わった薬の、前の版から引き継いだ外用混合の原料を照合する(J05)。

混合の指示ごと前の版の指示を特定し、値を残したまま薬の処方量か製品が変わった原料だけを対象にする。
内容が丸ごと同じ指示だけを特定し、行番号は使わない。特定できない原料は、候補のすべてで変わっていない場合だけ
対象から外す。処方量を直した薬は、値を入れ直していても超過を対象にする。単位の換算と量の推定はしない。照合の値(binding)は訂正元の版にだけ使える。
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
# 処方行の臨床条件のうち量でないもの。行や Rp の番号は含めない。
_LINE_CONTEXT = ("usage", "direction", "timings", "per_day", "interval_days", "started_on", "ended_on",
                 "route", "administration")
OMITTED = object()  # 要求に mix_recheck がない。明示の null とは区別する。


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
    # 1本の量は総量と別の名前で持つ。10gが2本から10gが1本に直した値を、前の1本の量とみなさない。
    size = (tube["unit"], str(Fraction(tube["amount"]))) if tube else None
    package = {("tube", *size)} if size else set()
    counted = {("本", str(count))} if count else set()
    # 比の基準と濃度の記載は、入れ直しても同じ値になるため、残った値の根拠にしない。
    others = {("ratio", str(Fraction(component["ratio"])))} if "ratio" in component else set()
    stated = amounts | (counted if unit == "本" else set())
    # 1本の量しか書かれていなければ、前の版の総量が残った可能性も見る。
    alone = package | {size} if size else set()
    return frozenset(stated or alone or others), frozenset(amounts | package | counted | others)


def _mixes(lines, instructions, mixes):
    """確定した外用混合の指示ごとに、特定に使う内容と原料を返す。行番号と Rp の番号は内容に含めない。"""
    notes = {mix.get("mix_no"): (mix.get("ratio_text") or "", mix.get("note") or "") for mix in mixes}
    result, seen = [], Counter()
    for number, item in enumerate(instructions, 1):
        if item.get("kind") != "topical_mix" or item.get("status") != "confirmed":
            continue
        value = item.get("value", {})
        parts, written = [], set()
        for component in value.get("components", ()):
            position = component.get("line_no")
            if not positive(position) or position > len(lines):
                continue
            line = lines[position - 1]
            context = canonical({key: line.get(key) or None for key in _LINE_CONTEXT}).decode()
            primary, every = _evidence(component, (line.get("dosage") or {}).get("unit"))
            values = canonical({key: component[key] for key in _AMOUNTS + _OTHERS if key in component}).decode()
            identity = _product(line), context
            parts.append({"instruction_no": number, "line_no": position, "component": component, "line": line,
                          "product": identity[0], "identity": identity, "prescribed": _prescribed(line),
                          "values": values, "content": (identity, _prescribed(line), values),
                          "primary": primary, "every": every})
            if line.get("mix_no") in notes:
                written.add(notes[line["mix_no"]])
        order = canonical({**{key: item.get(key) or None for key in ("starts_on", "ends_on", "timings")},
                           "value": {key: entry for key, entry in value.items() if key != "components"},
                           "mixes": sorted(written)}).decode()
        # 左右のように同じ混合を指す指示は、並んだ順で区別する。
        target = canonical(item.get("targets")).decode()
        seen[target] += 1
        drugs = Counter(part["product"] for part in parts)
        result.append({"number": (target, seen[target]), "order": order, "drugs": drugs, "parts": parts,
                       "full": (order, tuple(sorted(repr(part["content"]) for part in parts)))})
    return result


def _identified(previous, current):
    """内容が丸ごと同じで、続きと言い切れる指示の組を、今回の順番から前の指示の順番への対応で返す。"""
    found = {}

    def take(accepts):
        used = set(found.values())
        pairs = [(new, old) for new in range(len(current)) if new not in found
                 for old in range(len(previous)) if old not in used
                 and current[new]["full"] == previous[old]["full"] and accepts(current[new], previous[old])]
        news, olds = Counter(new for new, _ in pairs), Counter(old for _, old in pairs)
        found.update((new, old) for new, old in pairs if news[new] == olds[old] == 1)

    # 番号も同じ。
    take(lambda new, old: new["number"] == old["number"])
    # 番号が移った指示。次のどちらかに当たると、その場で直した別の指示かもしれないので特定しない。
    matched = {new for new, order in enumerate(current) if any(order["full"] == old["full"] for old in previous)}
    in_place = {old["number"]: (old["order"], old["drugs"]) for old in previous}
    reused = {order["number"]: order["drugs"] for new, order in enumerate(current) if new not in matched}
    take(lambda new, old: in_place.get(new["number"]) != (new["order"], new["drugs"])
         and not reused.get(old["number"], Counter()) & old["drugs"])
    return found


def _candidates(previous, current):
    """今回の指示ごとに、続きでありうる前の指示を返す。特定できれば1件。"""
    found = _identified(previous, current)
    unused = [old for index, old in enumerate(previous) if index not in found.values()]
    result = []
    for index, new in enumerate(current):
        if index in found:
            result.append([previous[found[index]]])
        else:
            # 特定できないときは順位を付けず、薬の重なる指示を全部候補にする。
            result.append([old for old in unused if old["drugs"] & new["drugs"]]
                          or [old for old in previous if old["drugs"] & new["drugs"]])
    return result


def _group(mix, part):
    """混合の中で同じ薬の行。用法などで区別できる行があれば、その行だけにする。"""
    return ([other for other in mix["parts"] if other["identity"] == part["identity"]]
            or [other for other in mix["parts"] if other["product"] == part["product"]])


def _verdict(old, new, part):
    """この前の指示の続きと見たときの判定。
    "kept" は変わっていない。"reentered" は同じ処方量の薬の値を書き直した。一覧は確かめる根拠の原料。
    """
    before, after = _group(old, part), _group(new, part)
    if sorted(repr(other["content"]) for other in before) == sorted(repr(other["content"]) for other in after):
        return "kept"
    moved = [other for other in before
             if other["prescribed"] != part["prescribed"] and other["every"] & part["primary"]]
    same = [other for other in before if other["prescribed"] == part["prescribed"]]
    if moved or not same:
        return moved
    return "kept" if any(other["every"] & part["primary"] for other in same) else "reentered"


def _match(previous, current):
    """照合が要る今回の原料と(同じ指示にあった根拠, すべての根拠)、処方量の変わった原料の位置を返す。"""
    unused = [part for mix in previous for part in mix["parts"]]
    kept, reentered, doubtful, amount_changed = [], [], [], set()
    for new, candidates in zip(current, _candidates(previous, current)):
        near = [other for old in candidates for other in old["parts"]]
        for part in new["parts"]:
            having = [old for old in candidates if _group(old, part)]
            found = [_verdict(old, new, part) for old in having]
            if any(all(other["prescribed"] != part["prescribed"] for other in _group(old, part)) for old in having):
                amount_changed.add((part["instruction_no"], part["line_no"]))
            # その薬がない指示は、この原料について何も言えない。ただし同じ番号の指示になければ、差し替えかもしれない。
            replaced = any(old["number"] == new["number"] and not _group(old, part) for old in candidates)
            if found and not replaced and all(verdict == "kept" for verdict in found):
                kept.append((part, near))
            elif found and not replaced and all(verdict in ("kept", "reentered") for verdict in found):
                reentered.append((part, near))
            else:
                doubtful.append((part, near, [other for verdict in found if isinstance(verdict, list)
                                              for other in verdict]))

    def consume(entries):
        # 対応の決まった元の値は、ほかの原料の根拠にしない。同じ内容の行から先に使う。
        for same in (lambda part, old: old["content"] == part["content"],
                     lambda part, old: (old["product"], old["prescribed"]) == (part["product"], part["prescribed"])):
            for entry in list(entries):
                part, near = entry
                old = next((other for other in near if other in unused and same(part, other)), None)
                if old is not None:
                    unused.remove(old)
                    entries.remove(entry)

    consume(list(kept))
    # 書き直した値でも、ほかの行にあった値が入っていれば確かめる(行番号の直し忘れなど)。
    doubtful += [(part, near, []) for part, near in reentered
                 if any(old["every"] & part["primary"] for old in unused)]
    consume([entry for entry in reentered if not any(old["every"] & entry[0]["primary"] for old in unused)])
    targets = []
    for part, near, moved in doubtful:
        sources = moved + [old for old in unused if old not in moved and old["every"] & part["primary"]]
        if sources:
            targets.append((part, [old for old in sources if old in near], sources))
    return targets, amount_changed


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


def _line_key(line):
    return _product(line), _prescribed(line)


def required(before, lines, prep):
    """この訂正で照合が要る原料を、今回の指示と原料の番号順に返す。"""
    previous = _mixes(before["lines"], before.get("instructions", ()), before.get("mixes", ()))
    current = _mixes(lines, prep.get("instructions", ()), prep.get("mixes", ()))
    # 混合が丸ごと並べ替わっただけなら、薬も量も値も変わっていない。
    if Counter(mix["full"] for mix in previous) == Counter(mix["full"] for mix in current):
        return []
    targets, amount_changed = _match(previous, current)
    listed = {(part["instruction_no"], part["line_no"]) for part, _, _ in targets}
    # 処方量を直した薬は、原料を入れ直していても超過を通さない。
    increased = Counter(map(_line_key, lines)) - Counter(map(_line_key, before["lines"]))
    for mix in current:
        for part in mix["parts"]:
            position = part["instruction_no"], part["line_no"]
            line = part["line"]
            changed = position in amount_changed or _line_key(line) in increased and any(
                old.get("drug_name") == line.get("drug_name")
                or (old.get("code_system"), old.get("drug_code")) == (line.get("code_system"), line.get("drug_code"))
                for old in before["lines"])
            if position not in listed and changed and _compare(part["component"], line, same_product=True) == "exceeds":
                targets.append((part, [], []))
    shown = {part["instruction_no"]: mix for mix in current for part in mix["parts"]}
    result = []
    for part, near, sources in targets:
        entry = {"instruction_no": part["instruction_no"], "line_no": part["line_no"],
                 "comparison": _compare(part["component"], part["line"],
                                        # 別の薬の値かもしれないときは、部分使用や同量と言い切らない。
                                        same_product=all(old["product"] == part["product"]
                                                         for old in near or sources))}
        mix = shown[part["instruction_no"]]
        entry["binding"] = payload_hash([
            "topical-recheck", before["prescription_id"], before["version"], entry,
            sorted({repr(old["content"]) for old in sources}), repr(part["content"]),
            # 示した混合の相手、部位、用法、日付、時点が変わったら、同じ原料でも確認し直す。
            mix["number"], mix["full"]])
        result.append(entry)
    return sorted(result, key=lambda entry: (entry["instruction_no"], entry["line_no"]))


def check(targets, decisions, *, saving):
    """指定された確認を対象と突き合わせる。保存では全対象の確認を求める。確認した内容を返す。"""
    if decisions is OMITTED:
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
