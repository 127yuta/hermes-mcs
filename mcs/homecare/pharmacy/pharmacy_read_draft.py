"""読んだお薬手帳のデータを、患者・自分の薬局・薬・用法と照合し、処方登録の未保存の初期値にする（#1429）。

DB・設定・時計に依存しない。照合に要る値（台帳の患者・設定の医療機関等コード・薬のマスターの引いた結果・
用法の対応）は呼び出す側が渡す。結び付けられない値は空欄にし、「確かめる所」（``checks``）に出す。用法の文字から
時点・回数は推定しない。読んだ患者の情報は照合だけに使い、結果には載せない。
"""
from __future__ import annotations

import re
import unicodedata

import pharmacy_prescriptions as prescriptions
import pharmacy_rp as rp
import pharmacy_rx_products as products
import pharmacy_usage_master as master

# 別表 4 の剤形 → 台帳の剤形（pharmacy_directions.FORMS）。浸煎・湯（6・7）は扱いを決めていないので当てない。
FORMS = {"1": "1", "2": "4", "3": "2", "4": "5", "5": "3", "9": "6", "10": "9"}
# 表 3-23 の調剤単位。内服は日数、屯服は回数として入れる。ほかの剤形の調剤数量は「1」固定で使わない。
_QUANTITY = {"1": ("days", "日分"), "3": ("times", "回分")}
_KATAKANA = str.maketrans({i: i - 0x60 for i in range(0x30A1, 0x30F7)})
_TEXT_LIMITS = {"institution": 100, "department": 60, "prescriber": 60}
COMMENT_LIMIT = 200


def _name_key(text):
    """幅・空白・かなの表記をそろえる。漢字の異体字などはそろえない。"""
    folded = unicodedata.normalize("NFKC", text or "").translate(_KATAKANA)
    return "".join(folded.split())


def patient_match(read, ledger) -> str:
    """``match``・``unknown``（どちらかに比べる値が無い）・``mismatch``（比べられる項目が 1 つでも合わない）。

    氏名は、読んだ氏名か氏名カナが、台帳の氏名かカナのどれかと一致すれば合う（表 3-10: 外字を含む氏名は
    全部をカナで記録する）。"""
    if not read:
        return "unknown"
    names = {_name_key(read.get("name")), _name_key(read.get("kana"))} - {""}
    known = {_name_key(ledger.get("name")), _name_key(ledger.get("kana"))} - {""}
    results = []
    if names and known:
        results.append(bool(names & known))
    if read.get("birth_date") and ledger.get("birth_date"):
        results.append(read["birth_date"] == ledger["birth_date"])
    if False in results:
        return "mismatch"
    return "match" if len(results) == 2 else "unknown"


def own_code(setting):
    """設定の 10 桁（都道府県 2・点数表 1・薬局コード 7）。形が違えば未設定と同じに扱う。"""
    return setting if isinstance(setting, str) and re.fullmatch(r"[0-9]{2}4[0-9]{7}", setting) else None


def _is_own(pharmacy, code):
    return bool(pharmacy and code and (pharmacy["prefecture"], pharmacy["table"], pharmacy["code"])
                == (code[:2], code[2], code[3:]))


def receipt_codes(parsed) -> set:
    """薬のマスターで引くコード: 種別がレセプト電算コードで 9 桁の数字のものだけ。材料（剤形 9）は引かない。"""
    return {drug["code"] for rx in parsed["prescriptions"] for block in rx["rps"]
            if (block["usage"] or {}).get("form") != "9"
            for drug in block["drugs"]
            if drug["code_type"] == "receipt" and drug["code"] and re.fullmatch(r"[0-9]{9}", drug["code"])}


def _usage(block, form, mappings):
    """正式名と文字どおり 1 件に一致するか、人が結んだ対応。剤形に合わない用法は当てない。"""
    text = (block["usage"] or {}).get("name") or ""
    found, source = master.official_name(text), "name"
    if found is None and text in mappings:
        found, source = master.get(mappings[text]["code"]), "mapping"
    if found is None or not form or form not in found["forms"]:
        return None, None
    return found, source


def _drug(drug, form, known, excluded):
    """コードが合う薬はマスターの名前にする。合わない薬は空欄にし、読んだ表示は確かめる所にだけ出す。

    材料（台帳の剤形 6）は材料のマスターと照合していないので、コードがあっても当てない。"""
    code = drug["code"] if drug["code_type"] == "receipt" else None
    blank = {"drug_name": "", "code_system": "", "drug_code": ""}
    if form == "6":
        return blank, None, "material"
    item = known.get(code) if code and code not in excluded else None
    if item is None:
        return blank, None, "drug"
    line = {"drug_name": item["name"], "code_system": "mhlw_medicine", "drug_code": code,
            "selection_digest": products.selection_digest("mhlw_medicine", code, item)}
    return line, products.prescription_unit(code, item.get("unit")), None


def _comment(parts):
    return "、".join(part for part in parts if part)


def _draft(rx, known, excluded, mappings):
    lines, checks = [], [{"kind": "issued_on", "dispensed_on": rx["dispensed_on"]}]
    units = {}
    for number, block in enumerate(rx["rps"], 1):
        usage = block["usage"] or {}
        form = FORMS.get(usage.get("form") or "", "")
        if not form:
            checks.append({"kind": "form", "rp": number, "read": usage.get("form")})
        entry, source = _usage(block, form, mappings)
        checks.append({"kind": "usage", "rp": number, "read": usage.get("name") or "", "source": source})
        quantity_field, quantity_unit = _QUANTITY.get(usage.get("form") or "", (None, None))
        quantity = usage.get("quantity")
        if quantity_field and (quantity is None or usage.get("unit") != quantity_unit):
            # 単位が日分・回分でない数は意味が分からないので入れない。
            checks.append({"kind": "quantity", "rp": number})
            quantity = None
        for index, drug in enumerate(block["drugs"]):
            fields, unit, problem = _drug(drug, form, known, excluded)
            position = len(lines) + 1
            if problem:
                checks.append({"kind": problem, "line": position, "read": drug["name"],
                               "code_type": drug["code_type"], "code": drug["code"] or ""})
            if unit and unicodedata.normalize("NFKC", unit) != unicodedata.normalize("NFKC", drug["unit"]):
                checks.append({"kind": "unit", "line": position, "read": drug["unit"]})
            if unit:
                units[str(position)] = unit
            if not drug["amount"]:
                checks.append({"kind": "amount", "line": position})
            comment = _comment([*drug["supplements"], *(usage.get("supplements", []) if index == 0 else [])])
            if len(comment) > COMMENT_LIMIT:
                checks.append({"kind": "comment", "line": position})
            lines.append({**fields, "rp_no": number, "usage": entry["name"] if entry else "",
                          "direction": {"form": form, "form_name": "", "code": entry["code"] if entry else "",
                                        "edition": master.EDITION, "supplements": []},
                          "dosage": {"amount": drug["amount"] or "", "unit": drug["unit"], "potency": "",
                                     "standard_unit": "", "conversion": "", "portions": [], "single": ""},
                          "days": quantity if quantity_field == "days" else None,
                          "times": quantity if quantity_field == "times" else None,
                          "comment": comment})
    # 交付日はコードに無い（#1429）。調剤した日を仮に置き、人が確かめるまで保存させない。
    record = {"issued_on": rx["dispensed_on"], "prescription_kind": "",
              "institution": (rx["institution"] or {}).get("name") or "",
              "department": rx["department"] or "", "prescriber": rx["prescriber"] or "",
              "lines": lines, "product_units": units}
    for key, limit in _TEXT_LIMITS.items():
        if len(record[key]) > limit:
            checks.append({"kind": key})
    return record, checks


def build(parsed, patient, institution_code, known, mappings, excluded=frozenset()) -> dict:
    """読んだデータ 1 件から、処方元・医師の区切りごとの初期値を作る。何も保存しない。

    ``known`` は ``receipt_codes`` を薬のマスターで引いた結果（コード → 品目）、``mappings`` は用法の文字 →
    人が結んだ対応、``excluded`` は処方に使えないコード。患者が合わなければ初期値を作らない。"""
    match = patient_match(parsed["patient"], patient)
    result = {"patient": match, "blocked": None, "drafts": [], "digest": parsed["digest"]}
    code = own_code(institution_code)
    if match == "mismatch":
        result["blocked"] = "patient_mismatch"
    elif parsed["output_class"] != "1":
        # 表 3-9 出力区分 2 は患者等が渡すデータで、この薬局が調剤した記録ではない（併用薬の扱いは #718）。
        result["blocked"] = "not_dispensed_here"
    elif code is None:
        result["blocked"] = "institution_code_unset"
    if result["blocked"]:
        return result
    for rx in parsed["prescriptions"]:
        if not _is_own(rx["pharmacy"], code):
            result["drafts"].append({"record": None, "checks": [], "blocked": "not_own_pharmacy"})
            continue
        record, checks = _draft(rx, known, excluded, mappings)
        if len(record["lines"]) > prescriptions.MAX_LINES or len(rx["rps"]) > rp.MAX_RP:
            result["drafts"].append({"record": None, "checks": [], "blocked": "too_many_lines"})
        else:
            # 調剤した日は処方の記録に別の項目として残す（登録の段で使う）。
            result["drafts"].append({"record": record, "dispensed_on": rx["dispensed_on"], "checks": checks,
                                     "blocked": None})
    return result
