"""患者既定を使った調剤グループと包外の行だけを、処方日の版に照らして登録する。"""
from collections import Counter

from homecare_records import InvalidFields, calendar_date
from mcs_util import payload_hash, positive
from pharmacy_directions import spacing
from pharmacy_expected import resolve_line_timings
import pharmacy_prep as prep


def _require(ok):
    if not ok:
        raise InvalidFields(["prep_default"])


def _numbers(values, count):
    _require(isinstance(values, list) and len(values) <= count
             and all(positive(n) and n <= count for n in values) and values == sorted(set(values)))
    return values


def _product(line):
    return line.get("code_system"), line.get("drug_code")


def _note(*parts):
    return "　".join(filter(None, parts))


def _check_group(group, members, settings, drugs):
    kind = group["kind"]
    products = {_product(line) for line in members}
    oral = all((line.get("direction") or {}).get("form") == "1" for line in members)
    if kind == "one_pack":
        printing = settings["print"]
        note = _note(settings["holder"], "印字 " + "・".join(printing) if printing else "", settings["note"])
        _require(oral and group["note"] == note)
        _require(not any((code, k) in drugs for code in products for k in ("separate", "exclude")))
        for line in members:
            slots = resolve_line_timings(line)
            _require(slots and not any(spacing(line))
                     and (not group["timings"] or set(slots).intersection(group["timings"])))
        return kind, group["label"], tuple(group["timings"])
    _require(not group["label"] and not group["timings"] and kind in ("crush", "separate"))
    if kind == "crush" and not group["note"]:
        _require(oral and settings["crush_all"] and not any((code, "crush") in drugs for code in products))
        return kind, None
    # 同じ指示文でも製品別の指定はまとめない。
    _require(len(products) == 1)
    product = next(iter(products))
    drug = drugs.get((product, kind))
    _require(drug and group["note"] == _note(drug["reason"], drug["note"]))
    return kind, product


def review(db, body, draft, read, ctx, *, base):
    """処方の作成取引で再実行する。既定の本文を応答や監査に複製しない。"""
    request = body["prep_default"]
    _require(base and read is None and not draft.get("prescription_id") and draft.get("issued_on"))
    _require(isinstance(request, dict) and request.keys() == {"revision", "effective_on", "group_nos", "exclusion_positions"}
             and positive(request["revision"]) and calendar_date(request["effective_on"]))
    groups, lines = draft["prep_groups"], draft["lines"]
    numbers = _numbers(request["group_nos"], len(groups))
    excluded = _numbers(request["exclusion_positions"], len(lines))
    _require(numbers or excluded)
    item = next(iter(prep.defaults(db, draft["patient_id"], 1, end=draft["issued_on"])), None)
    _require(item and item["revision"] == request["revision"] and item["effective_on"] == request["effective_on"])
    settings = item["values"]
    drugs = {(_product(row), row["kind"]): row for row in settings["drugs"]}
    # 一つの指定を複数の組に分割し、いずれも既定どおりとすることはできない。
    available = Counter(("one_pack", row["label"], tuple(row["timings"])) for row in settings["packs"])
    available.update((kind, product) for product, kind in drugs)
    available["crush", None] = int(settings["crush_all"])
    for number in numbers:
        group = groups[number - 1]
        source = _check_group(group, [lines[n - 1] for n in group["positions"]], settings, drugs)
        _require(available[source] > 0)
        available[source] -= 1
    for pos in excluded:
        line = lines[pos - 1]
        drug = drugs.get((_product(line), "exclude"))
        _require(drug and line["pack_exclusion"] == drug["reason"] and line["pack_exclusion_note"] == drug["note"])
    proof = dict(revision=item["revision"], effective_on=item["effective_on"], group_nos=numbers,
                 exclusion_positions=excluded)
    actor = ctx.actor if ctx.actor is not None else ctx.staff_id
    digest = payload_hash([base, "prep_default", actor, proof])
    return digest, proof, {"prep_default": proof}
