"""読んだお薬手帳のデータを、患者・自分の薬局・薬・用法と照合し、処方登録の未保存の初期値にする（#1429）。

DB・設定・時計に依存しない。照合に要る値（台帳の患者・設定の医療機関等コード・薬のマスターの引いた結果・
用法の対応）は呼び出す側が渡す。結び付けられない値は空欄にし、読んだ文字を注意（``checks``）として返す。画面は
それを入力欄のそばに出すだけで、確認の操作は求めない（空欄は手入力の処方と同じ必須の確認で止まる）。用法の文字から
時点・回数は推定しない。読んだ患者の情報は照合だけに使い、結果には載せない。

``checks`` の種類: ``patient``・``unknown``（版の表に無いレコードの件数）・``form``・``usage``・``quantity``・``drug``・
``drug_conflict``・``drug_candidate``・``drug_name``・``material``・``amount``・``comment``・``institution``・
``department``・``prescriber``・``creator_unavailable``・``not_transcribed``。明細のものは ``line``、RP のものは ``rp`` を持つ。
"""
from __future__ import annotations

import re
import unicodedata

from drug_catalog import exact_name_key, preserve_number_gaps
import pharmacy_dosage as dosage
import pharmacy_instruction_diff as instruction_diff
import pharmacy_prescriptions as prescriptions
import pharmacy_rp as rp
import pharmacy_rx_products as products
from pharmacy_techo import FORMS as TECHO_FORMS, PREFECTURES
import pharmacy_usage_master as master

# 別表 4 の剤形 → 台帳の剤形（pharmacy_directions.FORMS）。浸煎・湯（6・7）は扱いを決めていないので当てない。
FORMS = {"1": "1", "2": "4", "3": "2", "4": "5", "5": "3", "9": "6", "10": "9"}
# 表 3-23 の調剤単位。内服は日数、屯服は回数として入れる。浸煎・湯は日分か（屯服なら）回分で、台帳の剤形が
# 決まらないので入れない。ほかの剤形は「1」「調剤」の固定で、違えば読んだ値を注意に出す。
_QUANTITY = {"1": ("days", "日分"), "3": ("times", "回分")}
_UNDECIDED = frozenset({"6", "7"})
_FIXED_UNIT = "調剤"
_KATAKANA = str.maketrans({i: i - 0x60 for i in range(0x30A1, 0x30F7)})
# 薬名の表記の揺れ: 長音・ハイフン・ダッシュの類は 1 つにそろえる。「」で囲んだ屋号は分けて比べる。
_DASHES = str.maketrans({char: "-" for char in "ー－‐‑‒–—―−ｰ"})
_MAKER = re.compile(r"「[^「」]+」\Z")
# 薬名全体を照合した上で、規格や配合順の違いと名前の違いを区別して知らせる。
_STRENGTH = re.compile(r"([0-9]+(?:\.[0-9]+)?)(万単位|単位|mg|μg|ug|mcg|g|ml|l|%|iu|meq|mmol|cm|mm)?")
_TEXT_LIMITS = {"institution": 100, "department": 60, "prescriber": 60}
# 検索用ファイルの薬価基準コードと文字どおりに比べる種別（24-104 表 3-20・26-101 表3-39）。規約はこれらと
# 薬価基準コードの関係を定めていないので、桁を切る・変換するなどはせず、完全に同じ文字のときだけ候補にする。
# HOT コードとコードなしは名前の完全一致だけで探す。
PRICE_CODE_TYPES = frozenset({"mhlw", "yj"})
CANDIDATE_CODE_TYPES = frozenset({"mhlw", "yj", "hot", "none"})
COMMENT_LIMIT = 200
_COUNTED_UNITS = dosage.COUNTED_UNITS


def _name_key(text):
    """幅・空白・かなの表記をそろえる。漢字の異体字などはそろえない。"""
    folded = unicodedata.normalize("NFKC", text or "").translate(_KATAKANA)
    return "".join(folded.split())


def drug_name_key(name):
    """薬名を比べる形（「」の屋号を除いた名前, 屋号）。幅・空白・大文字小文字・かなの表記・長音やハイフンをそろえる。"""
    folded = preserve_number_gaps(name or "").rstrip().translate(_DASHES)
    return (_name_key(_MAKER.sub("", folded)).casefold(),
            _name_key("".join(_MAKER.findall(folded))).casefold())


def drug_name_conflict(name, listed):
    """屋号を除いた薬名から規格を比べる。屋号は両方にあるときだけ照合し、薬名だけで品目は決めない。"""
    (base, maker), (listed_base, listed_maker) = drug_name_key(name), drug_name_key(listed)
    if base != listed_base:
        return "strength" if _STRENGTH.findall(base) != _STRENGTH.findall(listed_base) else "name"
    if maker and listed_maker and maker != listed_maker:
        return "name"
    return None


def _same_drug(read, master):
    """読んだ薬名とマスターの薬名が同じか。"""
    return drug_name_conflict(read, master) is None


def _kana_only(text):
    folded = unicodedata.normalize("NFKC", text or "")
    return bool(folded.strip()) and all(char.isspace() or "\u3040" <= char <= "\u30ff" for char in folded)


def _same_name(read, ledger):
    """漢字の氏名が両方にあれば漢字だけで比べる。どちらかがカナだけ（表 3-10: 外字を含む氏名は全部カナで記録
    する）なら、カナ同士で比べる。比べる値が無ければ None。"""
    read_name, ledger_name = read.get("name") or "", ledger.get("name") or ""
    # 代用記号に当たる文字は比較できない。別の照合項目（生年月日等）の矛盾は引き続き調べる。
    if any(c in "■□〓�" for text in (read_name, ledger_name) for c in text):
        return None
    if read_name and ledger_name and not _kana_only(read_name) and not _kana_only(ledger_name):
        # 薬名用の NFKC は一部の互換漢字を同字にしてしまう。漢字は異体字を保って空白だけを除く。
        return "".join(read_name.split()) == "".join(ledger_name.split())
    # 読んだ側・台帳の側のカナ（氏名がカナだけならそれも）が、どれも同じときだけ合う。どれかが違えば合わない
    # （氏名とカナの欄が食い違うデータを、どちらかが合えばよいとは扱わない）。
    read_kana = {_name_key(read.get("kana")), _name_key(read_name) if _kana_only(read_name) else ""} - {""}
    ledger_kana = {_name_key(ledger.get("kana")), _name_key(ledger_name) if _kana_only(ledger_name) else ""} - {""}
    if any(c in "■□〓�" for text in read_kana | ledger_kana for c in text):
        return None
    return len(read_kana | ledger_kana) == 1 if read_kana and ledger_kana else None


def patient_match(read, ledger) -> tuple:
    """（``match``・``unknown``・``mismatch``, 合わなかった項目）。

    ``unknown`` はどちらかに比べる値が無いこと。``mismatch`` は比べられた項目が 1 つでも合わないことで、合わない
    項目（``name``・``birth_date``）を返す。漢字の字体の違い（異体字）も ``name`` になるので、人が台帳を直すか
    手入力に進む。"""
    if not read:
        return "unknown", ()
    results = {"name": _same_name(read, ledger)}
    if read.get("birth_date") and ledger.get("birth_date"):
        birth = read["birth_date"]
        known = ledger["birth_date"]
        width = min(len(known), len(birth))
        if birth[:width] != known[:width]:
            results["birth_date"] = False
        elif width == 10:
            results["birth_date"] = True
    differs = tuple(key for key, same in results.items() if same is False)
    if differs:
        return "mismatch", differs
    return ("match" if [results.get("name"), results.get("birth_date")] == [True, True] else "unknown"), ()


def own_code(setting):
    """設定の 10 桁（都道府県 2・点数表 1・薬局コード 7）。形が違えば未設定と同じに扱う。"""
    return setting if (isinstance(setting, str) and setting[:2] in PREFECTURES
                       and re.fullmatch(r"[0-9]{2}4[0-9]{7}", setting)) else None


def _source_block(rx, code):
    """出力区分 1 の処方を採用できない理由。調剤した薬局だけを照合し、処方元では代用しない。"""
    if rx["creator_verified"] is False:
        return "creator_unverified"
    pharmacy = rx["pharmacy"]
    if pharmacy and pharmacy["table"] in ("1", "3"):
        return "in_hospital"
    if not pharmacy or not pharmacy["code"]:
        return "pharmacy_unverified"
    if (pharmacy["prefecture"], pharmacy["table"], pharmacy["code"]) != (code[:2], code[2], code[3:]):
        return "not_own_pharmacy"
    return None


def for_lookup(parsed, institution_code):
    """不採用の手帳の薬名・用法は検索に使わない。元の処方の並びは読取キーと採否の表示に残す。"""
    if parsed.get("format") == "rx":
        return parsed
    code = own_code(institution_code)
    return {"prescriptions": [rx for rx in parsed["prescriptions"]
                              if code and parsed["output_class"] == "1" and not _source_block(rx, code)]}


def receipt_codes(parsed) -> set:
    """薬のマスターで引くコード: 種別がレセプト電算コードで 9 桁の数字のものだけ。材料（剤形 9）は引かない。"""
    return {drug["code"] for rx in parsed["prescriptions"] for block in rx["rps"]
            if (block["usage"] or {}).get("form") != "9"
            for drug in block["drugs"]
            if drug["code_type"] == "receipt" and drug["code"] and re.fullmatch(r"[0-9]{9}", drug["code"])}


def candidate_queries(parsed) -> tuple[set, set]:
    """（薬価基準コードと比べるコード, 名前で探す薬名）。レセプト電算コードの薬と材料は含めない。"""
    codes, names = set(), set()
    for rx in parsed["prescriptions"]:
        for block in rx["rps"]:
            if (block["usage"] or {}).get("form") == "9":
                continue
            for drug in block["drugs"]:
                if drug["code_type"] in PRICE_CODE_TYPES:
                    if drug["code"]:
                        codes.add(drug["code"])
                elif drug["code_type"] in CANDIDATE_CODE_TYPES and drug["name"]:
                    names.add(drug["name"])
    return codes, names


def _candidate(drug, candidates):
    """種別ごとに許される一つの根拠で探す。薬価基準コードが合わない時は名前で代用しない。"""
    if drug["code_type"] not in CANDIDATE_CODE_TYPES:
        return None
    basis = "code" if drug["code_type"] in PRICE_CODE_TYPES else "name"
    key = drug[basis]
    found = key and candidates.get(basis, {}).get(key)
    return (*found, basis) if found else None


def usage_rules(usage, source=None):
    """手帳と紙の剤形を台帳の区分にそろえる。原本に明示された回数とコードだけを保持する。"""
    return (FORMS.get(usage.get("form"), ""), int(usage["frequency"]) if usage.get("frequency") else None,
            (source if source is not None else usage).get("code"))


def usage_conflict(entry, form, per_day, code):
    """読み取りと、人の選択を次回用に覚える時に、同じ元の条件と照合する。"""
    if not form or form not in entry["forms"]:
        return "form"
    if per_day and (entry["per_day"] not in (None, per_day) or entry["variable"]
                    or entry["as_needed"] or (entry["specify_count"] and per_day <= 10)):
        return "frequency"
    if code and code != entry["code"]:
        return "code"
    return None


def _usage(text, form, per_day, code, mappings):
    """正式名の一意一致か、職員が結んだ対応。異なる体系のコードだけで用法を引かない。"""
    found, source = master.official_name(text), "name"
    if found is None and text in mappings:
        found, source = master.get(mappings[text]["code"]), "mapping"
    if found is None:
        return None, None, None
    reason = usage_conflict(found, form, per_day, code)
    return (None, None, reason) if reason else (found, source, None)


def _conflict(drug, form, item, basis, unit):
    name, listed = drug["name"], item["name"]
    if name:
        if reason := drug_name_conflict(name, listed):
            return reason
        if basis == "name" and exact_name_key(name) != exact_name_key(listed):
            return "name"
    # 手帳08の一般名は矛盾を検出するためだけに使い、調剤銘柄を探す名前にはしない。
    if (drug.get("generic_name") and item.get("generic_name")
            and exact_name_key(drug["generic_name"]) != exact_name_key(item["generic_name"])):
        return "generic_name"
    if (not unit or not drug["unit"]
            or unicodedata.normalize("NFKC", unit) != unicodedata.normalize("NFKC", drug["unit"])):
        return "unit"
    if products.form_conflicts(form, item):
        return "form"
    return None


def _drug(drug, form, known, excluded, candidates):
    """正式品目と単位、欄の注意を返す。候補の根拠と原本の他の欄が食い違えば選択を残さない。"""
    blank = {"drug_name": "", "code_system": "", "drug_code": ""}
    original = {"read": drug["name"], "code_type": drug["code_type"], "code": drug["code"] or ""}
    if form == "6" or drug["code_type"] == "material":
        return blank, None, {"kind": "material", **original}
    if drug["code_type"] == "generic" or (drug["name"] or "").startswith(("【般】", "【一般名】")):
        return blank, None, {"kind": "drug", **original, "unit": drug["unit"], "reason": "generic"}
    if drug["code_type"] == "receipt":
        code, item, basis = drug["code"], known.get(drug["code"]), None
    else:
        code, item, basis = _candidate(drug, candidates) or (None, None, None)
    if code and (code in excluded or not products.valid_product_code("mhlw_medicine", code)):
        return blank, None, {"kind": "drug", **original, "unit": drug["unit"], "reason": "excluded"}
    if not code or not item or not item.get("name") or item.get("code", code) != code:
        return blank, None, {"kind": "drug", **original}
    unit = products.prescription_unit(code, item.get("unit"))
    original["master"] = item["name"]
    reason = _conflict(drug, form, item, basis, unit)
    if reason:
        if reason == "generic_name":
            original.update(generic_name=drug["generic_name"], master_generic_name=item["generic_name"])
        return blank, None, {"kind": "drug_conflict", **original, "reason": reason,
                             "unit": drug["unit"], "master_unit": unit}
    line = {"drug_name": item["name"], "code_system": "mhlw_medicine", "drug_code": code,
            "selection_digest": products.selection_digest("mhlw_medicine", code, item)}
    check = None
    if basis:
        check = {"kind": "drug_candidate", **original, "basis": basis}
    elif not drug["name"]:
        check = {"kind": "drug_name", **original}
    return line, unit, check


def _quantity(usage):
    """（日数か回数の欄, 入れる値）と、注意に出す読んだ値（表 3-23 の調剤数量と調剤単位）。"""
    form, quantity, unit = usage.get("form") or "", usage.get("quantity"), usage.get("unit") or ""
    read = f"{quantity if quantity is not None else ''}{unit}"
    if form in _QUANTITY:
        field, expected = _QUANTITY[form]
        if quantity is not None and unit == expected:
            return field, quantity, None
        return field, None, read
    if form in _UNDECIDED or form not in TECHO_FORMS:
        return None, None, read
    return None, None, (None if quantity == 1 and unit == _FIXED_UNIT else read)


def _potency(drug):
    """力価区分の初期値。処方箋のコードは区分を持つ（表3-39）。手帳のコードは持たないので、数で数える単位だけ
    非力価とし、重さや容量の薬は人が選ぶ。"""
    if "potency" in drug:
        return "2" if drug["potency"] else "1"
    return "1" if unicodedata.normalize("NFKC", drug["unit"] or "") in _COUNTED_UNITS else ""


def _comment(parts):
    return "、".join(part for part in parts if part)


def _paper_parsed_view(rx, source_rps):
    """Build the parsed-rx structure expected by instruction_diff.extract_from_paper_rx."""
    note_prep = [{"seq": idx, "kind": kind} for idx, kind in enumerate(rx.get("prep") or (), 1)]
    note_divided = any("divided_total" in block for block in rx.get("rps") or ())
    return {
        "format": "rx",
        "digest": None,
        "prescriptions": [rx],
        "source": {
            "rps": list(source_rps),
            "note_prep": note_prep,
            "note_divided": note_divided,
            "split": None,
        },
    }


def extract_paper_draft(parsed, lines=()):
    """Extract X17 complex instruction drafts and required detail sections from a parsed paper prescription."""
    extracted = instruction_diff.extract_from_paper_rx(parsed)
    details = instruction_diff.required_detail_sections(list(lines), extracted["instructions"])
    return {"extracted": extracted, "required_detail_sections": details}


def _detail_lines(lines):
    return [{**row, **({"line_kind": "injection"} if (row.get("direction") or {}).get("form") == "5" else {})}
            for row in lines]


def _attach_complex_draft(rx, source_rps, lines, record, checks):
    """Attach complex instruction drafts and detail sections without fabricating from notebook free text."""
    detail_lines = _detail_lines(lines)
    if source_rps:
        draft = extract_paper_draft(_paper_parsed_view(rx, source_rps), detail_lines)
        extracted = draft["extracted"]
        inst_drafts = extracted["instructions"]
        details = draft["required_detail_sections"]
        if inst_drafts:
            record["instruction_drafts"] = inst_drafts
        if details["has_complex_details"]:
            record["required_detail_sections"] = details
        if (extracted["unresolved"] or extracted["change_restrictions"]
                or extracted["sites"] or extracted["dosage_details"]):
            record["paper_instruction_extract"] = {
                "unresolved": extracted["unresolved"],
                "change_restrictions": extracted["change_restrictions"],
                "sites": extracted["sites"],
                "dosage_details": extracted["dosage_details"],
            }
        for item in extracted["unresolved"]:
            check = {
                "kind": "instruction_unresolved",
                "instruction_kind": item["kind"],
                "scope": item["scope"],
                "reason": item["reason"],
            }
            if item.get("scope") == "rp" and item.get("number") is not None:
                check["rp"] = item["number"]
            elif item.get("scope") == "line" and item.get("number") is not None:
                check["line"] = item["number"]
            checks.append(check)
        return
    # お薬手帳の自由文から確定指示を捏造しない。行属性から必要な詳細欄だけを投影する。
    details = instruction_diff.required_detail_sections(detail_lines, [])
    if details["has_complex_details"]:
        record["required_detail_sections"] = details


_SAFE_PAPER_USAGE_SUPPLEMENTS = frozenset({"2", "4"})
_SAFE_PAPER_DRUG_SUPPLEMENTS = frozenset({"1", "2", "3", "4", "5", "6", "8"})


def _has_special_paper_usage_supplement(source_rp):
    if not source_rp:
        return False
    if any(item.get("kind") not in _SAFE_PAPER_USAGE_SUPPLEMENTS
           for item in source_rp.get("usage_supplements") or ()):
        return True
    return any(item.get("kind") not in _SAFE_PAPER_DRUG_SUPPLEMENTS
               for drug in source_rp.get("drugs") or ()
               for item in drug.get("supplements") or ())


def carryover_guards(rx, source_rps, pending_prep):
    """原本の補足を元行に固定する。本文は残さず、対象不明の指示は処方全体を保護する。"""
    guards = [("81", None, kind) for kind in pending_prep]
    if source_rps and ("備考" in rx.get("instructions", ())
                       or rx.get("prep") and any(not (b["usage"] or {}).get("form") for b in rx["rps"])):
        # 備考の本文や、剤形不明の薬が内服かどうかは分からない。今回の手入力には条件を足さない。
        guards.append(("81", None, ""))
    if rx.get("omitted", {}).get("281"):
        # 転記対象外の手帳281は件数しか残っていない。
        guards.append(("281", None, ""))
    position = 0
    for index, block in enumerate(rx["rps"]):
        scope = []
        if source_rps:
            source = source_rps[index]
            if (block["usage"] or {}).get("form") == "1":
                scope.extend(("81", kind) for kind in rx.get("prep", ()) if kind not in pending_prep)
            if source.get("usage_supplements") or block.get("prep"):
                scope.extend(("181", kind) for kind in (block.get("prep") or [""]))
            if "divided_total" in block or (block.get("unresolved_amount") and source.get("split_current") is not None):
                scope.append(("63", "split_dispensing"))
        elif block.get("has_usage_supplement") or (block["usage"] or {}).get("supplements"):
            scope.append(("311", ""))
        for offset, drug in enumerate(block["drugs"]):
            position += 1
            guards.extend((code, position, kind) for code, kind in scope)
            original = source["drugs"][offset] if source_rps else drug
            if original.get("supplements") or drug.get("prep"):
                guards.extend(("281", position, kind) for kind in (drug.get("prep") or [""]))
    return tuple(guards)


def _draft(rx, known, excluded, mappings, notes, candidates=None, *, source_rps=()):
    lines, checks = [], [*notes]
    units = {}
    for number, block in enumerate(rx["rps"], 1):
        usage = block["usage"] or {}
        source_rp = source_rps[number - 1] if source_rps else None
        form, per_day, code = usage_rules(usage, source_rp)
        if not form:
            checks.append({"kind": "form", "rp": number, "read": usage.get("form") or "",
                           **({"name": usage["form_name"]} if usage.get("form_name") else {})})
        text = usage.get("name") or ""
        entry, source, reason = _usage(text, form, per_day, code, mappings)
        special_supplement = _has_special_paper_usage_supplement(source_rp)
        checks.append({"kind": "usage", "rp": number, "read": text, "source": source,
                       **({"per_day": per_day} if per_day else {}),
                       **({"code": code} if code else {}),
                       **({"has_special_supplement": True} if special_supplement else {}),
                       **({"reason": reason} if reason else {})})
        quantity_field, quantity, quantity_read = _quantity(usage)
        if quantity_read is not None:
            # 単位や値が表 3-23 に合わない数は意味が分からないので入れない。
            checks.append({"kind": "quantity", "rp": number, "read": quantity_read})
        # 手帳の外用・内滴・注射・材料・その他は 1 調剤固定。それ以外は総量を決められないので分量を空欄にする。
        fixed_mismatch = (usage.get("form") in TECHO_FORMS and usage.get("form") not in _QUANTITY
                          and usage.get("form") not in _UNDECIDED and quantity_read is not None)
        for index, drug in enumerate(block["drugs"]):
            fields, unit, check = _drug(drug, form, known, excluded, candidates or {})
            position = len(lines) + 1
            if check:
                checks.append({**check, "line": position})
            if unit:
                units[str(position)] = unit
            if not drug["amount"]:
                amount = ""
                checks.append({"kind": "amount", "line": position})
            elif usage.get("form") in _UNDECIDED:
                amount = ""
                checks.append({"kind": "amount", "line": position, "read": dosage.with_unit(drug["amount"], drug["unit"])})
            elif fixed_mismatch:
                amount = ""
                checks.append({"kind": "amount", "line": position,
                               "read": f"{dosage.with_unit(drug['amount'], drug['unit'])}（原本で全量を確認してください）"})
            else:
                amount = drug["amount"]
            comment = _comment([*drug["supplements"], *(usage.get("supplements", []) if index == 0 else [])])
            if len(comment) > COMMENT_LIMIT:
                checks.append({"kind": "comment", "line": position})
            lines.append({**fields, "rp_no": number, "usage": entry["name"] if entry else "",
                          **({"per_day": per_day} if per_day else {}),
                          "direction": {"form": form, "form_name": "", "code": entry["code"] if entry else "",
                                        "edition": master.EDITION, "supplements": []},
                          "dosage": {"amount": amount, "unit": drug["unit"], "potency": _potency(drug),
                                     "standard_unit": "", "conversion": "", "portions": [], "single": ""},
                          "days": quantity if quantity_field == "days" else None,
                          "times": quantity if quantity_field == "times" else None,
                          "comment": comment})
    # 手帳の 5 は調剤日だけを表す。紙の処方箋は呼出元で 51 の交付日を入れる。
    record = {"issued_on": "", "prescription_kind": "",
              "institution": (rx["institution"] or {}).get("name") or "",
              "department": rx["department"] or "", "prescriber": rx["prescriber"] or "",
              "lines": lines, "product_units": units}
    masters = master.direction_masters(lines)
    if masters:
        record["direction_masters"] = masters
    for key, limit in _TEXT_LIMITS.items():
        if len(record[key]) > limit:
            checks.append({"kind": key})
    _attach_complex_draft(rx, source_rps, lines, record, checks)
    return record, checks


def build(parsed, patient, institution_code, known, mappings, excluded=frozenset(), candidates=None) -> dict:
    """読んだデータ 1 件から、処方元・医師の区切りごとの初期値を作る。何も保存しない。

    ``known`` は ``receipt_codes`` を薬のマスターで引いた結果（コード → 品目）、``mappings`` は用法の文字 →
    人が結んだ対応（``read_mappings.applicable``）、``excluded`` は処方に使えないコード、``candidates`` は
    ``candidate_queries`` を引いて 1 件に決まった品目（{``code``: {コード: (品目のコード, 品目)}, ``name``: {薬名: …}}）。
    患者が合わなければ初期値を作らない。戻り値は {``patient``: 照合の結果, ``mismatch``: 合わなかった項目, ``blocked``, ``drafts``, ``digest``}。
    ``drafts`` の各要素は {``record``, ``dispensed_on``, ``dispensing_no``, ``checks``, ``blocked``}。"""
    match, differs = patient_match(parsed["patient"], patient)
    result = {"patient": match, "mismatch": list(differs), "blocked": None, "drafts": [], "digest": parsed["digest"]}
    # 患者を照合できない・版の表に無いレコードがある、はどの下書きの注意にも出す。
    notes = ([{"kind": "patient"}] if match == "unknown" else []) + (
        [{"kind": "unknown", "count": parsed["unknown"]}] if parsed.get("unknown") else [])
    code = own_code(institution_code)
    if match == "mismatch":
        result["blocked"] = "patient_mismatch"
    elif parsed["output_class"] != "1":
        # 表 3-9 出力区分 2 は患者等が渡すデータで、この薬局が調剤した記録ではない（併用薬の扱いは #718）。
        result["blocked"] = "not_dispensed_here"
    elif code is None and parsed["prescriptions"]:
        result["blocked"] = "institution_code_unset"
    if result["blocked"]:
        return result
    # 薬品行のない情報提供も同じ薬局・作成者の条件で照合し、下書きは作らない。
    if count := sum(item["omitted"]["421"] for item in parsed.get("information_only", ())
                    if code and not _source_block(item, code)):
        result["information_only_421"] = count
    for rx in parsed["prescriptions"]:
        blocked = _source_block(rx, code)
        if blocked:
            result["drafts"].append({"record": None, "checks": [], "blocked": blocked})
            continue
        source_notes = [{"kind": "creator_unavailable"}] if rx["creator_verified"] is None else []
        source_notes.extend({"kind": "not_transcribed", "record": number, "count": count}
                            for number, count in rx["omitted"].items())
        record, checks = _draft(rx, known, excluded, mappings, [*notes, *source_notes], candidates)
        if len(record["lines"]) > prescriptions.MAX_LINES or len(rx["rps"]) > rp.MAX_RP:
            result["drafts"].append({"record": None, "checks": [], "blocked": "too_many_lines"})
        else:
            # 調剤した日は処方の記録に別の項目として残す（登録の段で使う）。
            result["drafts"].append({"record": record, "dispensed_on": rx["dispensed_on"],
                                     "dispensing_no": rx["dispensing_no"], "checks": checks,
                                     "blocked": None})
    return result
