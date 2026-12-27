"""院外処方箋の JAHIS11（26-101 第2・3章）を照合用の未保存データにする。"""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
import hashlib
import json
import re

import pharmacy_dosage as dosage
import pharmacy_jahis as jahis
import pharmacy_read_draft as draft
import pharmacy_prescriptions as prescriptions
import pharmacy_rp as rp
from pharmacy_jahis import JahisError, assemble

# 表3-6〜44。手帳と同じ番号でも列・意味が異なる。
# 表3-35 → 手帳の剤形。9（不明）は人が選ぶ。
_FORMS = {"1": "1", "2": "3", "3": "5", "4": "2", "5": "4", "6": "9", "9": ""}
_CODES = {"1": "none", "2": "receipt", "3": "mhlw", "4": "yj", "6": "hot", "7": "generic"}
_DECIMAL = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,5})?")
# 調剤方法の印 → 調剤グループの種類（pharmacy_rp.PREP_KINDS）。表3-33 備考種別・表3-38 用法補足区分・
# 表3-44 薬品補足区分の番号はそれぞれ違う。分割（備考種別 3）は分割調剤の指示で、調剤グループに当たる欄が無い。
_PREP_NOTES = {"1": "one_pack", "2": "crush"}
_PREP_USAGE = {"2": "one_pack", "4": "crush"}
_PREP_DRUG = {"1": "one_pack", "2": "crush"}
_USAGE_NOTES = {"1": "漸減", "2": "一包化", "3": "隔日", "4": "粉砕", "5": "用法の続き",
                "6": "部位", "7": "1回使用量", "8": "補足用法", "9": "部位"}
_DRUG_NOTES = {"1": "一包化", "2": "粉砕", "3": "後発品変更不可", "4": "剤形変更不可",
               "5": "含量規格変更不可", "6": "剤形変更不可及び含量規格変更不可",
               "7": "補足用法", "8": "先発医薬品患者希望"}


def _require(valid, rule="values"):
    if not valid:
        raise JahisError("malformed", rule=rule)


def _count(value, digits=3):
    _require(0 < len(value) <= digits and value.isascii() and value.isdecimal() and int(value) > 0)
    return int(value)


def _date(value, *, partial=False):
    # 表3-15・27、別表2。年月・年だけならその範囲で照合し、欠けた日付を補わない。
    size = len(value)
    _require(size in ((3, 4, 5, 6, 7, 8) if partial else (7, 8)) and value.isascii() and value.isdecimal())
    if size % 2:
        _require(value[0] in "12345")
        value = "MTSHR"[int(value[0]) - 1] + value[1:]
    return jahis.date(value, partial=partial)


# 各欄の最大桁。N 欄は全角でも2倍のバイト上限内に収まる。
_LIMITS = {
    1: (1, 7, 2, 60), 2: (8, 50), 3: (13, 13, 50), 4: (1, 6, 40), 5: (15, 40, 20),
    11: (15, 20, 40), 12: (1,), 13: (8,), 14: (1,), 21: (1,), 22: (14,), 23: (20, 20, 1, 2),
    24: (3, 3), 25: (1,), 27: (8, 7), 28: (8, 7), 29: (8, 7), 30: (20, 20), 31: (4,),
    51: (8,), 52: (8,), 61: (15, 50, 13), 62: (1,), 63: (2, 2), 64: (1,), 81: (3, 2, 50), 82: (1, 16),
    101: (3, 1, 2, 3), 102: (3, 3, 3), 111: (3, 1, 16, 50, 2), 181: (3, 3, 2, 50, 8, 3),
    201: (3, 2, 1, 1, 13, 40, 12, 1, 6), 211: (3, 2, 12), 221: (3, 2) + (12,) * 5 + (8,) * 5,
    231: (3, 2, 1, 1, 1, 1), 241: (3, 2, 12, 2), 281: (3, 2, 3, 2, 50, 8),
}


def _records(lines, where):
    # 表3-5。101 と201だけが新しいグループを開始できる。``where`` に読んでいるレコードの番号を置く。
    prev = 0
    for line in lines:
        number, comma, rest = line.partition(",")
        where["record"] = number
        _require(comma and re.fullmatch(r"[1-9][0-9]{0,2}", number), "record_number")
        n = int(number)
        _require(n in _LIMITS and (n > prev or n in (101, 201) or (n == prev and n in (81, 181, 281))), "record_order")
        values = jahis.fields(rest, len(_LIMITS[n]))
        _require(all(len(v) <= limit and v == v.strip(" 　") for v, limit in zip(values, _LIMITS[n])), "column_limits")
        yield n, values
        prev = n


def _header(rows, source):
    seen, notes = set(), set()
    note_divided = False
    patient = {}
    rx = {"department": "", "rps": [], "instructions": [], "prep": []}
    for n, f in rows:
        if n >= 101:
            _require(n == 101)
            break
        seen.add(n)
        if n in (14, 21, 25):
            _require(1 <= _count(f[0], 1) <= {14: 5, 21: 7, 25: 3}[n])
        elif n in (27, 28, 29):
            _require(re.fullmatch(r"[0-9]{8}", f[0]) and (not f[1] or re.fullmatch(r"[0-9]{7}", f[1])))
        elif n == 31:
            _require(re.fullmatch(r"[0-9]{4}", f[0]))
        elif n in (3, 30):
            _require(f[0])
        elif n == 2:
            _require(any(f) and (not f[0] or re.fullmatch(r"[0-9]{3}-[0-9]{4}", f[0])))
        elif n == 22:
            _require(re.fullmatch(r"[A-Za-z0-9.-]*", f[0]))
        elif n == 24:
            _require(all(re.fullmatch(r"[0-9]{1,3}", v) and int(v) <= 100 for v in f))
        elif n == 61:
            _require(f[1] and f[2])
        elif n == 82:
            _require(f[0] == "1" and re.fullmatch(r"[0-9]{16}", f[1]))
        elif n == 1:
            _require(f[0] in ("", "1", "3", "6") and re.fullmatch(r"[A-Za-z0-9.-]{7}", f[1])
                     and re.fullmatch(r"[0-9]{2}", f[2]) and 1 <= int(f[2]) <= 47)
            rx["institution"] = {"name": f[3]}
            source["institution_code"] = f[2] + f[0] + f[1] if f[0] else None
        elif n == 4:
            _require((f[0] in ("", "1") and not f[1] and f[2]) or (f[0] == "2" and f[1]))
            rx["department"] = f[2]
        elif n == 5:
            _require(f[2] and re.fullmatch(r"[A-Za-z0-9.-]*", f[0]) and len(f[1].encode("cp932")) <= 40)
            rx["prescriber"] = f[2]
        elif n == 11:
            _require((f[1] or f[2]) and re.fullmatch(r"[A-Za-z0-9.-]*", f[0]) and len(f[2].encode("cp932")) <= 40)
            patient.update(name=f[1], kana=f[2])
        elif n == 12:
            _require(f[0] in ("1", "2"))
        elif n == 13:
            patient["birth_date"] = _date(f[0], partial=True)
        elif n == 23:
            _require(f[2] in ("1", "2") and (not f[3] or re.fullmatch(r"[A-Za-z0-9]{2}", f[3])))
        elif n == 51:
            rx["issued_on"] = _date(f[0])
        elif n == 52:
            _require(51 in seen and _date(f[0]) >= rx["issued_on"])
            rx["instructions"].append("使用期限")
        elif n == 62:
            _require(f[0] in ("1", "2"))
            rx["residual_instruction"] = "inquiry" if f[0] == "1" else "reduce_inform"
            rx["instructions"].append("保険医療機関へ疑義照会した上で調剤" if f[0] == "1" else
                                      "調剤する薬剤を減量した上で、保険医療機関へ情報提供")
        elif n == 63:
            total, current = (_count(v, 2) for v in f)
            _require(1 <= current <= total and total > 1)
            rx["instructions"].append(f"分割調剤 {total}回中{current}回目")
        elif n == 64:
            _require(f[0] in ("2", "3"))
            rx["instructions"].append("リフィル")
        elif n == 81:
            # 備考には公費・住所・電話が入る場合がある。自由文を一切転記しない。
            seq = _count(f[0])
            kind = str(_count(f[1], 2)) if f[1] else ""
            _require(seq not in notes and f[2])
            notes.add(seq)
            rx["instructions"].append({"1": "一包化", "2": "粉砕", "3": "分割"}.get(kind, "備考"))
            _mark(rx["prep"], _PREP_NOTES.get(kind))
            if kind == "3":
                note_divided = True
    else:
        raise JahisError("malformed", rule="rp_missing")
    _require({1, 5, 11, 12, 13, 22, 23, 51} <= seen, "required_records")
    return patient, rx, 63 in seen, note_divided, f


def _drug(f, form):
    info, kind, code, name, amount, potency, unit = f[2:]
    _require(info in ("", "1", "2", "3") and kind in _CODES and potency in ("1", "2"))
    _require(unit and len(unit) <= 6)
    if not _DECIMAL.fullmatch(amount):
        # 総量を計算できないときは明細を残し、人が入力する。
        _require(form in ("3", "4", "5", "6"))
    _require(re.fullmatch(r"[A-Za-z0-9.-]{0,13}", code))
    _require(not code if kind == "1" else (code or kind == "7"))
    if kind == "2":
        _require(re.fullmatch(r"[0-9]{9}", code))
    _require(name or (kind == "2" and code != "777770000"))
    material = info == "2" or code == "777770000"
    if material:
        _require(form in ("6", "9"))
    if form == "6":
        _require(info not in ("1", "3"))
    return {"name": name, "code": code, "code_type": "material" if material else _CODES[kind],
            "amount": amount,
            "unit": unit, "supplements": [], "instructions": [], "potency": potency == "2", "prep": []}


def _supplement(f, labels, seen, instructions):
    seq, kind, text, code, *site = f
    number = _count(seq)
    kind = str(_count(kind, 2)) if kind else ""
    _require(number not in seen and text)
    seen.add(number)
    _require(bool(code) == (kind == ("8" if site else "7")))
    if site:
        _require(bool(site[0]) == (kind == "9"))
    label = labels.get(kind, "補足")
    instructions.append(text if text == label else f"{label}：{text}")
    return kind


def _mark(marks, kind):
    if kind and kind not in marks:
        marks.append(kind)


def _rp(first, rows, number, divided, note_divided, source):
    _require(_count(first[0]) == number and first[1] in _FORMS)
    form, quantity = first[1], _count(first[3])
    _require(form == "9" or not first[2])
    # 手帳の形（1調剤）で渡し、元の調剤数量は下書きで各薬の総量に反映する。
    # 剤形を決められない 9 は、読んだ数のまま渡して注意に出させる。
    unit = {"1": "日分", "2": "回分", "9": ""}.get(form, "調剤")
    original = {"form": form, "quantity": quantity}
    source["rps"].append(original)
    effective = quantity
    usage = {"form": _FORMS[form], "quantity": 1 if unit == "調剤" else quantity, "unit": unit,
             **({"form_name": first[2]} if first[2] else {})}
    block = {"usage": usage, "drugs": [], "instructions": [], "prep": []}
    notes, split, covered = set(), False, 0
    dose_counts, portion_counts = set(), set()
    next_rp = None
    for n, f in rows:
        if n == 101:
            next_rp = f
            break
        _require(f[0] == first[0])
        if n == 102:
            per_split = _count(f[1])
            _require(divided and _count(f[2]) == quantity and per_split <= quantity)
            split = True
            effective = per_split
            block["instructions"].append(f"分割調剤 今回{per_split}／総数{quantity}")
        elif n == 111:
            _require(f[1] in ("1", "2") and bool(f[2]) == (f[1] == "2") and f[3])
            _require(not f[2] or re.fullmatch(r"[A-Za-z0-9.-]{16}", f[2]))
            _require(not f[4] or _count(f[4], 2))
            usage["name"] = f[3]
            usage["frequency"] = f[4]
            original.update(code_type=f[1], code=f[2] or None)
        elif n == 181:
            _require("name" in usage)
            kind = _supplement(f[1:], _USAGE_NOTES, notes, block["instructions"])
            _mark(block["prep"], _PREP_USAGE.get(kind))
        elif n == 201:
            _require("name" in usage and _count(f[1], 2) == len(block["drugs"]) + 1)
            drug = _drug(f, form)
            block["drugs"].append(drug)
            drug_notes = set()
            unequal = False
        else:
            _require(block["drugs"] and _count(f[1], 2) == len(block["drugs"]))
            if n == 211:
                _require(_DECIMAL.fullmatch(f[2]))
                drug["instructions"].append("単位変換係数 " + f[2])
            elif n == 221:
                _require(f[2] and f[3] and all(not v or _DECIMAL.fullmatch(v) for v in f[2:7]))
                portions = [v for v in f[2:7] if v]
                _require(f[2:2 + len(portions)] == portions)
                portion_counts.add(len(portions))
                _require(all(not code or portion for code, portion in zip(f[7:], f[2:7])))
                unequal = True
                drug["instructions"].append("不均等服用 " + "、".join(v for v in f[2:7] if v))
            elif n == 231:
                _require(all(v in ("", "0", "1") for v in f[2:]))
                covered += 1
            elif n == 241:
                _require(not unequal and f[2] and (f[3] or usage["frequency"]))
                count = _count(f[3] or usage["frequency"], 2)
                dose_counts.add(count)
                if re.fullmatch(r"[0-9]+(?:[.][0-9]+|/[0-9]+)?", f[2]):
                    _require("/" not in f[2] or int(f[2].split("/")[1]) > 0)
                    if _DECIMAL.fullmatch(drug["amount"]):
                        _require(Fraction(f[2]) * count == Fraction(drug["amount"]))
                drug["instructions"].append("1回服用量 " + f[2])
            elif n == 281:
                kind = _supplement(f[2:], _DRUG_NOTES, drug_notes, drug["instructions"])
                _mark(drug["prep"], _PREP_DRUG.get(kind))
    _require(block["drugs"] and divided == split)
    # 表3-43。111で省略されても241に明記された回数は同じ剤の用法に照合する。
    if usage["frequency"]:
        dose_counts.add(int(usage["frequency"]))
    if dose_counts:
        _require(len(dose_counts | portion_counts) == 1)
        if not usage["frequency"]:
            usage["frequency"] = str(next(iter(dose_counts)))
    if not unit and (split or note_divided):
        # 剤形が決まるまで、201 の用量が1日量・1回量・総量のどれか分からない。
        block["unresolved_amount"] = True
    if not split and note_divided:
        # 様式第二号の分割（81種別3のみ）は今回分の欄が無い。総数を初期値にせず下書き側で空欄・注意にする。
        block["divided_total"] = str(quantity)
    else:
        usage["quantity"] = 1 if unit == "調剤" else effective
        if unit == "調剤" and effective != 1:
            block["unresolved_quantity"] = str(effective)
    return block, next_rp, covered


def parse_rx(parts):
    """1処方を読む。保険欄や連結方法を含めず、照合に使う値だけで同一性を判定する。"""
    raw = assemble([parts] if isinstance(parts, (bytes, bytearray)) else parts)
    return parse_lines(read_lines(raw))


def read_lines(raw):
    """連接を復元した 1 処方の形式・版・終端・行の上限を、ほかの組の続き待ちでも検査する。"""
    if jahis.identify(raw) != "rx":
        raise JahisError("not_rx", rule="prefix")
    version = raw.partition(b"\r\n")[0]
    _require(re.fullmatch(rb"JAHIS[0-9]{2}", version), "version_head")
    if version != b"JAHIS11":
        raise JahisError("unsupported_version", rule="version")
    return jahis.text_lines(raw, jahis.MAX_TEXT_BYTES)


def parse_lines(lines):
    """read_lines で形式を確認した行を読む。"""
    where = {"record": None}
    source = {"rps": []}
    try:
        rows = _records(lines[1:], where)
        patient, rx, divided, note_divided, first = _header(rows, source)
        covered = 0
        while first:
            block, first, count = _rp(first, rows, len(rx["rps"]) + 1, divided, note_divided, source)
            rx["rps"].append(block)
            covered += count
        where["record"] = None
        _require(covered in (0, sum(len(block["drugs"]) for block in rx["rps"])), "covered_flags")
    except JahisError as error:
        raise error.at(where["record"]) from None
    result = {"format": "rx", "version": "11", "patient": patient, "prescriptions": [rx]}
    result["digest"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    # 0047 の既存キーに元の剤形・数量や処方元コードを混ぜない。
    result["source"] = source
    return result


def _instructions(checks, item, **target):
    if item["instructions"]:
        checks.append({"kind": "instruction", **target, "read": "、".join(item["instructions"])})


def _total(block, drug, line, checks, position):
    """表3-35。内服・頓服と違い、台帳には調剤数量を掛けた総量を入れる。"""
    amount, unit = drug["amount"], drug["unit"]
    if block.get("unresolved_amount"):
        line["dosage"]["amount"] = ""
        checks.append({"kind": "amount", "line": position,
                       "read": f"{dosage.with_unit(amount, unit)}（剤形を選び、今回分の分量を入力してください）"})
        return
    if block["usage"]["unit"] != "調剤":
        return
    if "divided_total" in block:
        line["dosage"]["amount"] = ""
        if amount:
            read = f"{dosage.with_unit(amount, unit)} × {block['divided_total']}（分割の指示があります）＝ 総量を入力してください"
            checks.append({"kind": "amount", "line": position, "read": read})
        return
    count = int(block.get("unresolved_quantity", 1))
    total = ""
    if _DECIMAL.fullmatch(amount):
        value = Decimal(amount) * count
        if 0 < value < 1000000:
            total = format(value.normalize(), "f")
    line["dosage"]["amount"] = total
    if amount and (count != 1 or not total):  # 用量自体が空なら共通の下書きに入力必須の項目がある。
        read = f"{dosage.with_unit(amount, unit)} × {count} ＝ "
        checks.append({"kind": "amount", "line": position,
                       "read": read + (dosage.with_unit(total, unit) if total else "総量を入力してください")})


def _prep_groups(rx):
    """一包化・粉砕の印を調剤グループの初期値にする（#1424 範囲4）。

    薬品補足（281）はその明細、用法補足（181）はその RP の明細に当てる。備考（81）は薬を名指ししないので、
    内服の RP の明細に当てる。種類ごとに 1 つのグループにまとめ、服用時点・名前・メモは空のまま人が選ぶ。"""
    positions = {kind: set() for kind in rp.PREP_KINDS}
    line = 0
    for block in rx["rps"]:
        whole = [*block["prep"], *(rx["prep"] if (block["usage"] or {}).get("form") == "1" else [])]
        for drug in block["drugs"]:
            line += 1
            for kind in (*whole, *drug["prep"]):
                positions[kind].add(line)
    kinds = [kind for kind in rp.PREP_KINDS if positions[kind]]
    return [{"group_no": number, "kind": kind, "label": "", "timings": [], "note": "",
             "positions": sorted(positions[kind])} for number, kind in enumerate(kinds, 1)]


def build(parsed, patient, known, mappings, excluded=frozenset(), candidates=None):
    """処方箋用の下書き。手帳の調剤日と自局照合は適用せず、患者・薬・用法の照合は手帳と同じにする。

    ``candidates`` は手帳と同じ（``pharmacy_read_draft.build``）。"""
    _require(parsed.get("format") == "rx")
    match, differs = draft.patient_match(parsed["patient"], patient)
    result = {"patient": match, "mismatch": list(differs), "blocked": None, "drafts": [], "digest": parsed["digest"]}
    if match == "mismatch":
        result["blocked"] = "patient_mismatch"
        return result
    rx, = parsed["prescriptions"]
    drugs = [drug for block in rx["rps"] for drug in block["drugs"]]
    if len(drugs) > prescriptions.MAX_LINES or len(rx["rps"]) > rp.MAX_RP:
        result["drafts"].append({"record": None, "checks": [], "blocked": "too_many_lines"})
        return result

    # 薬名・規格の照合は手帳と同じ（pharmacy_read_draft._drug）。
    record, checks = draft._draft({**rx, "dispensed_on": None}, known, excluded, mappings,
                                  [{"kind": "patient"}] if match == "unknown" else [], candidates,
                                  source_rps=parsed["source"]["rps"])
    record["issued_on"] = rx["issued_on"]
    groups = _prep_groups(rx)
    if groups:
        record["prep_groups"] = groups
    _instructions(checks, rx)
    position = 0
    for number, block in enumerate(rx["rps"], 1):
        _instructions(checks, block, rp=number)
        divided_total = block.get("divided_total")
        unit = block["usage"]["unit"]
        if divided_total and unit != "調剤":
            note = f"{divided_total}{unit}（分割の指示があります。今回分を入力してください）"
            existing = next((c for c in checks if c["kind"] == "quantity" and c.get("rp") == number), None)
            if existing is not None:
                existing["read"] = note
            else:
                checks.append({"kind": "quantity", "rp": number, "read": note})
        for drug in block["drugs"]:
            position += 1
            line = record["lines"][position - 1]
            if divided_total and unit != "調剤":
                line["days"] = None
                line["times"] = None
            _total(block, drug, line, checks, position)
            _instructions(checks, drug, line=position)
    result["drafts"].append({"record": record, "dispensed_on": None, "checks": checks, "blocked": None})
    return result
