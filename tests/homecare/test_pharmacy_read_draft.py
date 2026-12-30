"""読んだお薬手帳のデータから処方登録の初期値を作る照合（#1429 の G3）。データ・薬・コードはすべて合成。"""
from __future__ import annotations

import pytest

import pharmacy_prescriptions as prescriptions
import pharmacy_read_draft as draft
import pharmacy_rx_products as products
import pharmacy_techo as techo
import pharmacy_usage_master as master
from techo_testkit import INSTITUTION, PATIENT, PHARMACY, encode, example, oral_rp

OWN = "1349000001"
LEDGER = {"name": "合成 花子", "kana": "ごうせい はなこ", "birth_date": "1955-01-01"}
OFFICIAL = "１日２回朝夕食後　服用"
ITEM = {"name": "合成薬A錠５ｍｇ", "unit": "錠", "form_code": "1", "generic_name": "合成成分A", "generic": False}
KNOWN = {"690000001": ITEM}


def parsed(lines):
    result = techo.assemble([techo.read_part(encode(lines))])
    [document] = result["documents"]
    return techo.parse(document)


def build(lines, *, patient=LEDGER, code=OWN, known=KNOWN, mappings=None, excluded=frozenset()):
    return draft.build(parsed(lines), patient, code, known, mappings or {}, excluded)


def one(lines, **kwargs):
    result = build(lines, **kwargs)
    assert result["blocked"] is None
    [item] = result["drafts"]
    assert item["blocked"] is None
    return item


def kinds(item):
    return [check["kind"] for check in item["checks"]]


def simple(*rps, patient=PATIENT, head="JAHISTC08,1", pharmacy=PHARMACY):
    prescribed = [] if pharmacy.split(",")[3] in ("1", "3") else [INSTITUTION, "55,合成 医師,内科,1"]
    return [head, *([patient] if patient else []), "5,R061201,1", pharmacy, *prescribed,
            *[line for block in rps for line in block]]


@pytest.mark.parametrize("read, ledger, expected", [
    ({"name": "ごうせい はなこ", "birth_date": "1955-01-01"}, LEDGER, ("match", ())),
    ({"name": "合成 ■子", "kana": "ゴウセイ ハナコ", "birth_date": "1955-01-01"}, LEDGER, ("unknown", ())),
    ({"name": "合成 〓子", "birth_date": "1955-01-01"}, {**LEDGER, "name": "合成 〓子"}, ("unknown", ())),
    ({"name": "合成 □子", "birth_date": "1954"}, LEDGER, ("mismatch", ("birth_date",))),
    ({"name": "合成 花子", "birth_date": "1955"}, LEDGER, ("unknown", ())),
    ({"name": "合成 花子", "birth_date": "1955-01"}, LEDGER, ("unknown", ())),
    ({"name": "合成 花子", "birth_date": "1955-02"}, LEDGER, ("mismatch", ("birth_date",))),
    ({"name": "合成 花子", "birth_date": "1955-01-02"}, {**LEDGER, "birth_date": "1955-01"}, ("unknown", ())),
    ({"name": "合成 神子", "birth_date": "1955-01-01"}, {**LEDGER, "name": "合成 神子"}, ("mismatch", ("name",))),
    ({"name": "合成 花子", "kana": "", "birth_date": "1955-01-01"}, LEDGER, ("match", ())),
    ({"name": "合成　花子", "kana": "", "birth_date": "1955-01-01"}, LEDGER, ("match", ())),  # 全角の空白
    ({"name": "ｺﾞｳｾｲ ﾊﾅｺ", "kana": "", "birth_date": "1955-01-01"}, LEDGER, ("match", ())),  # 外字のため全部カナ
    # 漢字の氏名が両方にあれば漢字を優先する。カナと生年月日が同じでも、字が違えば合わない（異体字も同じ）
    ({"name": "合成 華子", "kana": "ゴウセイ ハナコ", "birth_date": "1955-01-01"}, LEDGER, ("mismatch", ("name",))),
    ({"name": "合成 華子", "kana": "", "birth_date": "1955-01-01"}, LEDGER, ("mismatch", ("name",))),
    ({"name": "合成 花子", "kana": "", "birth_date": "1955-01-02"}, LEDGER, ("mismatch", ("birth_date",))),
    ({"name": "合成 華子", "kana": "", "birth_date": "1955-01-02"}, LEDGER, ("mismatch", ("name", "birth_date"))),
    ({"name": "合成 華子", "kana": "", "birth_date": None}, LEDGER, ("mismatch", ("name",))),
    ({"name": "合成 花子", "kana": "", "birth_date": None}, LEDGER, ("unknown", ())),
    ({"name": "合成 花子", "kana": "", "birth_date": "1955-01-01"}, {**LEDGER, "birth_date": None}, ("unknown", ())),
    # 台帳の氏名がカナだけなら、読んだカナと比べる
    ({"name": "合成 花子", "kana": "ゴウセイ ハナコ", "birth_date": "1955-01-01"},
     {**LEDGER, "name": "ゴウセイ ハナコ", "kana": ""}, ("match", ())),
    ({"name": "合成 花子", "kana": "", "birth_date": "1955-01-01"},
     {**LEDGER, "name": "ゴウセイ ハナコ", "kana": ""}, ("unknown", ())),
    (None, LEDGER, ("unknown", ())),
    # 読んだ氏名がカナだけなら、そのカナも台帳のカナと比べる。カナの欄が合っても氏名のカナが違えば合わない
    ({"name": "ゴウセイ ジロウ", "kana": "ゴウセイ ハナコ", "birth_date": "1955-01-01"}, LEDGER, ("mismatch", ("name",))),
    ({"name": "ゴウセイ ハナコ", "kana": "ｺﾞｳｾｲ ﾊﾅｺ", "birth_date": "1955-01-01"}, LEDGER, ("match", ())),
])
def test_the_patient_is_compared_by_name_or_kana_and_birth_date(read, ledger, expected):
    assert draft.patient_match(read, ledger) == expected


def test_a_patient_who_does_not_match_stops_before_any_draft():
    result = build(example(), patient={**LEDGER, "birth_date": "1955-01-02"})
    assert result == {"patient": "mismatch", "mismatch": ["birth_date"], "blocked": "patient_mismatch", "drafts": [],
                      "digest": parsed(example())["digest"]}


def test_without_patient_information_the_draft_is_made_and_says_the_patient_was_not_matched():
    result = build(simple(oral_rp(1), patient=None))
    assert result["patient"] == "unknown" and result["blocked"] is None and result["drafts"][0]["record"]
    assert result["drafts"][0]["checks"][0] == {"kind": "patient"}
    assert "patient" not in kinds(one(simple(oral_rp(1))))


def test_patient_details_read_from_the_code_never_reach_the_result():
    text = repr(build(example()))
    assert "1955-01-01" not in text and "ゴウセイ" not in text and "合成 花子" not in text


@pytest.mark.parametrize("setting", ["", "134900000", "1319000001", "13490000011", "0049000001", "4849000001", None])
def test_without_a_valid_office_code_nothing_can_be_registered(setting):
    assert build(example(), code=setting)["blocked"] == "institution_code_unset"


@pytest.mark.parametrize("pharmacy,reason", [
    ("11,合成薬局 支店,13,4,9000002,,,,1", "not_own_pharmacy"),
    ("11,合成薬局 本店,14,4,9000001,,,,1", "not_own_pharmacy"),
    ("11,合成病院,13,1,9000001,,,,1", "in_hospital"),
    ("11,合成歯科,13,3,9000001,,,,1", "in_hospital"),
    ("11,合成薬局 本店,13,4,,,,,1", "pharmacy_unverified"),
    ("11,合成薬局 本店,13,4,9000001,,,,9", "creator_unverified"),
])
def test_only_a_confirmed_dispensing_from_this_pharmacy_is_accepted(pharmacy, reason):
    result = build(simple(oral_rp(1), pharmacy=pharmacy))
    assert result["drafts"] == [{"record": None, "checks": [], "blocked": reason}]


def test_a_pharmacy_code_is_compared_including_leading_zeros():
    lines = simple(oral_rp(1), pharmacy="11,合成薬局 支店,01,4,0000123,,,,1")
    assert one(lines, code="0140000123")["record"]["institution"] == "合成医療法人 合成病院"
    assert build(lines, code="0140000124")["drafts"][0]["blocked"] == "not_own_pharmacy"


@pytest.mark.parametrize("code", [None, OWN])
def test_provision_without_medicine_gives_no_prescription_even_without_an_office_code(code):
    result = build([*example()[:5], "411,合成の情報,99,1"], code=code)
    assert result["blocked"] is None and result["drafts"] == []


def test_legacy_creator_is_unknown_and_supplement_text_is_not_adopted():
    item = one(["JAHISTC02", "1,合成 花子,2,S300101,,,,,,", "5,H300101", PHARMACY[:-2], INSTITUTION[:-2],
                "201,1,合成薬A錠5mg,2,錠,2,690000001", "281,1,合成の記入",
                "301,1,【分２ 朝夕食後服用】,14,日分,1,1,", "311,1,合成の記入"])
    assert "creator_unavailable" in kinds(item)
    assert [c for c in item["checks"] if c["kind"] == "not_transcribed"] == [
        {"kind": "not_transcribed", "record": "281", "count": 1},
        {"kind": "not_transcribed", "record": "311", "count": 1}]
    assert not item["record"]["lines"][0]["comment"] and "合成の記入" not in repr(item)


def test_dispensing_staff_and_pharmacy_are_not_the_prescriber_and_institution():
    rows = [*example()[:4], "15,合成 薬剤師,,2", INSTITUTION, *oral_rp(1), *oral_rp(2)]
    record = one(rows)["record"]
    assert record["institution"] == "合成医療法人 合成病院"
    assert record["prescriber"] == record["department"] == ""
    assert "合成 薬剤師" not in repr(record) and "合成薬局" not in repr(record)
    assert [line["rp_no"] for line in record["lines"]] == [1, 2]


def test_data_a_patient_hands_over_is_not_registered_as_dispensed_here():
    assert build(simple(oral_rp(1), head="JAHISTC08,2"))["blocked"] == "not_dispensed_here"


@pytest.mark.parametrize("kind,code", [("2", "690000001"), ("4", "9990000F9999"), ("1", "")])
def test_generic_name_disagreement_blocks_code_and_name_candidates_without_replacing_the_brand(kind, code):
    drug, usage = oral_rp(1, usage=OFFICIAL, code_type=kind, code=code)
    data = parsed(simple([drug[:-3] + ",合成成分B,,", usage]))
    candidates = {"code": {code: ("690000001", ITEM)}, "name": {"合成薬A錠5mg": ("690000001", ITEM)}}
    item, = draft.build(data, LEDGER, OWN, KNOWN, {}, candidates=candidates)["drafts"]
    line, = item["record"]["lines"]
    assert not line["drug_code"] and not line["drug_name"] and "selection_digest" not in line
    assert not item["record"]["product_units"]
    check, = [c for c in item["checks"] if c["kind"] == "drug_conflict"]
    assert (check["read"], check["master"], check["reason"]) == ("合成薬A錠5mg", ITEM["name"], "generic_name")
    assert (check["generic_name"], check["master_generic_name"]) == ("合成成分B", ITEM["generic_name"])


def test_the_generic_name_never_replaces_an_agreeing_dispensed_brand():
    drug, usage = oral_rp(1)
    item = one(simple([drug[:-3] + ",合成成分Ａ,,", usage]))
    line, = item["record"]["lines"]
    assert (line["drug_name"], line["drug_code"]) == (ITEM["name"], "690000001")
    assert "drug_conflict" not in kinds(item)


def test_a_receipt_code_in_the_master_fills_the_product_with_its_selection():
    item = one(simple(oral_rp(1, usage=OFFICIAL)))
    [line] = item["record"]["lines"]
    assert (line["drug_name"], line["code_system"], line["drug_code"]) == ("合成薬A錠５ｍｇ", "mhlw_medicine", "690000001")
    assert line["selection_digest"] == products.selection_digest("mhlw_medicine", "690000001", ITEM)
    assert item["record"]["product_units"] == {"1": "錠"}
    assert line["dosage"]["amount"] == "2" and line["days"] == 14 and line["times"] is None
    assert "drug" not in kinds(item)


@pytest.mark.parametrize("code_type, code, known, excluded", [
    ("2", "690000009", KNOWN, frozenset()),  # マスターに無い
    ("2", "690000001", KNOWN, frozenset({"690000001"})),  # 処方に使えないコード
    ("2", "690000001", {}, frozenset()),  # 承認済みの辞書が無い
    ("4", "9990000F9999", KNOWN, frozenset()),  # YJ コードは候補が無ければ当てない
    ("6", "999000001", KNOWN, frozenset()),
    ("1", "", KNOWN, frozenset()),
])
def test_a_drug_that_cannot_be_linked_stays_blank_for_a_person_to_choose(code_type, code, known, excluded):
    item = one(simple(oral_rp(1, code_type=code_type, code=code)), known=known, excluded=excluded)
    [line] = item["record"]["lines"]
    assert (line["drug_name"], line["code_system"], line["drug_code"]) == ("", "", "")
    assert "selection_digest" not in line
    [check] = [check for check in item["checks"] if check["kind"] == "drug"]
    assert check["read"] == "合成薬A錠5mg" and check["line"] == 1


@pytest.mark.parametrize("read", ["合成薬A錠5mg", "合成薬Ａ錠 ５ｍｇ", "合成薬A錠5mg「合成」", "ごうせいやくA錠5mg"])
def test_spelling_differences_of_the_same_name_are_not_asked_again(read):
    known = {"690000001": {**ITEM, "name": "ゴウセイヤクA錠5mg"}} if read.startswith("ご") else KNOWN
    item = one(simple(oral_rp(1, name=read)), known=known)
    assert item["record"]["lines"][0]["drug_code"] == "690000001"
    assert "drug_name" not in kinds(item) and "drug_conflict" not in kinds(item)


@pytest.mark.parametrize("read, master", [("合成薬B錠5mg", "合成薬A錠５ｍｇ"),
                                          ("合成薬A錠5mg「合成」", "合成薬A錠５ｍｇ「見本」")])  # 屋号が両方にあって違う
def test_another_name_with_the_same_strength_is_left_unselected_with_both_names(read, master):
    item = one(simple(oral_rp(1, name=read)), known={"690000001": {**ITEM, "name": master}})
    [line] = item["record"]["lines"]
    assert not line["drug_name"] and not line["drug_code"] and "selection_digest" not in line
    [check] = [c for c in item["checks"] if c["kind"] == "drug_conflict"]
    assert (check["line"], check["read"], check["master"], check["reason"]) == (1, read, master, "name")


CANDIDATE = {"code": {"9990000F9999": ("690000001", ITEM)}, "name": {"合成薬A錠5mg": ("690000001", ITEM)}}


@pytest.mark.parametrize("code_type, code, basis", [("4", "9990000F9999", "code"), ("3", "9990000F9999", "code"),
                                                   ("6", "999000001", "name"),
                                                   ("1", "", "name")])
def test_a_single_exact_candidate_is_filled_and_always_shown_for_checking(code_type, code, basis):
    item = one(simple(oral_rp(1, code_type=code_type, code=code, usage=OFFICIAL)), known={})
    item_with = draft.build(parsed(simple(oral_rp(1, code_type=code_type, code=code, usage=OFFICIAL))), LEDGER, OWN,
                            {}, {}, frozenset(), CANDIDATE)["drafts"][0]
    assert [c for c in item["checks"] if c["kind"] == "drug"]  # 候補が無ければ「薬を選んでください」のまま
    [line] = item_with["record"]["lines"]
    assert (line["drug_name"], line["code_system"], line["drug_code"]) == ("合成薬A錠５ｍｇ", "mhlw_medicine", "690000001")
    assert line["selection_digest"] == products.selection_digest("mhlw_medicine", "690000001", ITEM)
    [check] = [c for c in item_with["checks"] if c["kind"] in ("drug", "drug_candidate", "drug_conflict")]
    assert (check["kind"], check["basis"], check["master"], check["read"]) == (
        "drug_candidate", basis, "合成薬A錠５ｍｇ", "合成薬A錠5mg")


@pytest.mark.parametrize("code_type, code, excluded, expected", [
    ("2", "690000009", frozenset(), "drug"),  # レセプト電算コードの薬は名前で探さない
    ("4", "9990000F9999", frozenset({"690000001"}), "drug"),  # 処方に使えない品目
])
def test_a_candidate_is_not_used_for_receipt_codes_or_excluded_products(code_type, code, excluded, expected):
    result = draft.build(parsed(simple(oral_rp(1, code_type=code_type, code=code))), LEDGER, OWN, {}, {}, excluded,
                         CANDIDATE)
    [line] = result["drafts"][0]["record"]["lines"]
    assert line["drug_code"] == "" and expected in kinds(result["drafts"][0])
    assert "drug_candidate" not in kinds(result["drafts"][0])


def test_a_code_candidate_with_another_strength_is_shown_as_a_conflict():
    lines = simple(oral_rp(1, name="合成薬A錠10mg", code_type="4", code="9990000F9999"))
    result = draft.build(parsed(lines), LEDGER, OWN, {}, {}, frozenset(), CANDIDATE)
    [check] = [c for c in result["drafts"][0]["checks"] if c["kind"] == "drug_conflict"]
    assert (check["read"], check["master"]) == ("合成薬A錠10mg", "合成薬A錠５ｍｇ")
    assert result["drafts"][0]["record"]["lines"][0]["drug_code"] == ""


@pytest.mark.parametrize("kind", ["3", "4"])
def test_price_code_lookup_never_falls_back_to_a_name_even_for_a_unique_name(kind):
    item = parsed(simple(oral_rp(1, code_type=kind, code="9990000F1111")))
    assert draft.candidate_queries(item) == ({"9990000F1111"}, set())
    result, = draft.build(item, LEDGER, OWN, {}, {}, candidates=CANDIDATE)["drafts"]
    line, = result["record"]["lines"]
    assert not line["drug_code"] and "selection_digest" not in line and "drug" in kinds(result)


@pytest.mark.parametrize("code", ["000000000", "666660000", "630011001", "69000000"])
def test_a_retired_or_invalid_receipt_code_cannot_be_resurrected_by_a_catalog_row(code):
    result = one(simple(oral_rp(1, code=code)), known={code: ITEM})
    line, = result["record"]["lines"]
    assert not line["drug_code"] and "selection_digest" not in line
    assert any(c.get("reason") == "excluded" and c["code"] == code for c in result["checks"])


@pytest.mark.parametrize("unit,listed,form,reason", [
    ("mg", "μg", "1", "unit"), ("g", "錠", "1", "unit"), ("錠", "錠", "6", "form"),
])
def test_unit_and_dosage_form_disagreements_keep_the_raw_amount_without_selecting_a_product(unit, listed, form, reason):
    item = one(simple(oral_rp(1, unit=unit)), known={"690000001": {**ITEM, "unit": listed, "form_code": form}})
    line, = item["record"]["lines"]
    check, = [c for c in item["checks"] if c["kind"] == "drug_conflict"]
    assert not line["drug_name"] and not line["drug_code"] and "selection_digest" not in line
    assert item["record"]["product_units"] == {}
    assert (line["dosage"]["amount"], line["dosage"]["unit"]) == ("2", unit)
    assert (check["reason"], check["unit"], check["master_unit"]) == (reason, unit, listed)


def test_a_name_only_candidate_needs_the_entire_name_including_the_maker():
    data = parsed(simple(oral_rp(1, code_type="1", code="")))
    exact = {"name": {"合成薬A錠5mg": ("690000001", {**ITEM, "name": "合成薬A錠5mg「合成」"})}}
    item, = draft.build(data, LEDGER, OWN, {}, {}, candidates=exact)["drafts"]
    assert not item["record"]["lines"][0]["drug_code"] and "drug_conflict" in kinds(item)


def test_receipt_codes_lists_only_nine_digit_receipt_codes_of_non_materials():
    lines = simple(oral_rp(1), oral_rp(2, code_type="4", code="9990000F9999"), oral_rp(3, code="12345"),
                   oral_rp(4, code="790000001", form="9", usage=""))
    assert draft.receipt_codes(parsed(lines)) == {"690000001"}


def test_a_material_is_left_blank_with_its_read_name_and_code_for_a_person():
    item = one(simple(["201,1,合成材料,60,本,2,690000001,1,,,", "301,1,,1,調剤,9,1,,1"]))
    [line] = item["record"]["lines"]
    assert (line["code_system"], line["drug_code"], line["drug_name"]) == ("", "", "")
    assert line["direction"]["form"] == "6"
    [check] = [check for check in item["checks"] if check["kind"] == "material"]
    assert (check["read"], check["code"]) == ("合成材料", "690000001") and "drug" not in kinds(item)


def test_the_official_usage_applies_only_on_an_exact_name_matching_the_form():
    exact = one(simple(oral_rp(1, usage=OFFICIAL)))
    [line] = exact["record"]["lines"]
    assert (line["usage"], line["direction"]["code"]) == (OFFICIAL, "1012040400000000")
    assert [c for c in exact["checks"] if c["kind"] == "usage"] == [
        {"kind": "usage", "rp": 1, "read": OFFICIAL, "source": "name"}]
    # 幅や空白の違いは当てない。屯服の剤形に内服の用法も当てない
    for item in (one(simple(oral_rp(1, usage="1日2回朝夕食後 服用"))),
                 one(simple(oral_rp(1, usage=OFFICIAL, form="3")))):
        [line] = item["record"]["lines"]
        assert (line["usage"], line["direction"]["code"]) == ("", "")


def test_a_mapping_a_person_chose_applies_and_is_shown_for_checking():
    mappings = {"【分２ 朝夕食後服用】": {"mapping_id": 1, "code": "1012040400000000", "name": OFFICIAL}}
    item = one(simple(oral_rp(1)), mappings=mappings)
    [line] = item["record"]["lines"]
    assert line["direction"]["code"] == "1012040400000000" and line["usage"] == OFFICIAL
    assert {"kind": "usage", "rp": 1, "read": "【分２ 朝夕食後服用】", "source": "mapping"} in item["checks"]
    # 頓服の剤形の行には当てない
    tonpuku = one(simple(oral_rp(1, form="3", days=10)), mappings=mappings)
    assert tonpuku["record"]["lines"][0]["direction"]["code"] == ""


def test_without_a_usage_the_field_is_blank_and_no_timing_is_guessed():
    item = one(simple(oral_rp(1)))
    [line] = item["record"]["lines"]
    assert line["usage"] == "" and line["direction"]["code"] == "" and "timings" not in line and "per_day" not in line
    assert {"kind": "usage", "rp": 1, "read": "【分２ 朝夕食後服用】", "source": None} in item["checks"]


def test_an_ambiguous_official_label_is_not_automatically_resolved(monkeypatch):
    monkeypatch.setattr(master, "_by_official_name", lambda: {OFFICIAL: ["1012040400000000", "1013044400000000"]})
    item = one(simple(oral_rp(1, usage=OFFICIAL)))
    line, = item["record"]["lines"]
    assert not line["usage"] and not line["direction"]["code"] and "per_day" not in line


@pytest.mark.parametrize("text,code", [("合成未登録", "1012040400000000"), (OFFICIAL, "1013044400000000")])
def test_a_handbook_usage_code_alone_cannot_supply_or_overrule_the_official_usage(text, code):
    drug, _ = oral_rp(1)
    item = one(simple([drug, f"301,1,{text},14,日分,1,2,{code},1"]))
    line, = item["record"]["lines"]
    assert not line["usage"] and not line["direction"]["code"] and "per_day" not in line
    if text == OFFICIAL:
        assert any(c.get("reason") == "code" for c in item["checks"])


@pytest.mark.parametrize("form, ledger, days, times", [
    ("1", "1", 14, None), ("2", "4", None, None), ("3", "2", None, 14), ("4", "5", None, None),
    ("5", "3", None, None), ("10", "9", None, None)])
def test_dosage_forms_map_to_the_ledger_and_only_oral_and_prn_carry_a_count(form, ledger, days, times):
    # 表 3-23: 内服は日分、屯服は回分。ほかの剤形の調剤数量は「1」「調剤」の固定。
    unit, quantity = {"1": ("日分", 14), "3": ("回分", 14)}.get(form, ("調剤", 1))
    item = one(simple(["201,1,合成薬A錠5mg,2,錠,2,690000001,1,,,", f"301,1,合成用法,{quantity},{unit},{form},1,,1"]))
    [line] = item["record"]["lines"]
    assert (line["direction"]["form"], line["days"], line["times"]) == (ledger, days, times)
    assert "form" not in kinds(item) and "quantity" not in kinds(item)


@pytest.mark.parametrize("form, unit", [("6", "日分"), ("7", "日分"), ("6", "回分")])
def test_decoction_forms_are_left_for_a_person_with_the_read_quantity(form, unit):
    item = one(simple(["201,1,合成生薬,3,g,2,690000001,1,,,", f"301,1,合成用法,7,{unit},{form},1,,1"]))
    [line] = item["record"]["lines"]
    assert line["direction"]["form"] == "" and "form" in kinds(item) and (line["days"], line["times"]) == (None, None)
    assert {"kind": "quantity", "rp": 1, "read": f"7{unit}"} in item["checks"]
    assert {"kind": "amount", "line": 1, "read": "3g"} in item["checks"]
    assert line["dosage"]["amount"] == line["dosage"]["potency"] == ""
    errors = []
    prescriptions._clean_line(line, errors, "lines.1")
    assert "lines.1.direction.form" in errors and "lines.1.dosage" in errors


@pytest.mark.parametrize("form", ["2", "4", "5", "9", "10"])
def test_a_fixed_quantity_other_than_one_is_flagged(form):
    item = one(simple(["201,1,合成薬A錠5mg,2,錠,2,690000001,1,,,", f"301,1,合成用法,14,調剤,{form},1,,1"]))
    assert item["record"]["lines"][0]["dosage"]["amount"] == ""
    assert {"kind": "quantity", "rp": 1, "read": "14調剤"} in item["checks"]
    assert {"kind": "amount", "line": 1, "read": "2錠（原本で全量を確認してください）"} in item["checks"]


@pytest.mark.parametrize("form,amount,unit,quantity,count_unit,days,times,potency", [
    ("1", "2", "錠", 14, "日分", 14, None, "1"),
    ("3", "1", "錠", 5, "回分", None, 5, "1"),
    ("5", "20", "g", 1, "調剤", None, None, ""),
    ("5", "20", "mL", 1, "調剤", None, None, ""),
])
def test_daily_single_and_total_amounts_are_not_multiplied(form, amount, unit, quantity, count_unit,
                                                            days, times, potency):
    drug = oral_rp(1, amount=amount, unit=unit)[0]
    item = one(simple([drug, f"301,1,合成用法,{quantity},{count_unit},{form},1,,1"]))
    line, = item["record"]["lines"]
    assert (line["dosage"]["amount"], line["dosage"]["potency"]) == (amount, potency)
    assert (line["days"], line["times"]) == (days, times)
    assert "amount" not in kinds(item) and "quantity" not in kinds(item)


def test_a_quantity_in_another_unit_is_flagged():
    item = one(simple(["201,1,合成薬A錠5mg,2,錠,2,690000001,1,,,", "301,1,合成用法,14,回分,1,1,,1"]))
    assert {"kind": "quantity", "rp": 1, "read": "14回分"} in item["checks"]
    assert (item["record"]["lines"][0]["days"], item["record"]["lines"][0]["times"]) == (None, None)


@pytest.mark.parametrize("given, dispensed", [
    ("R061201", "2024-12-01"), ("H310430", "2019-04-30"), ("R010501", "2019-05-01")])
def test_the_notebook_has_no_issue_date_even_after_era_conversion(given, dispensed):
    item = one(example(date=given))
    # 手帳の 5 は調剤日。原本を見て選ぶまで、同じ日でも交付日を決められない。
    assert item["record"]["issued_on"] == "" and item["dispensed_on"] == dispensed
    assert "dispensed_on" not in item["record"]


def test_supplements_become_line_comments_without_marks():
    item = one(example())
    first, second, third = item["record"]["lines"]
    assert first["comment"] == "朝１錠、夕１錠、一包化"
    assert second["comment"] == "" and third["comment"] == ""
    assert "one_pack" not in first and "mixing" not in first


@pytest.mark.parametrize("length", [200, 201])
def test_line_comment_limit_requires_editing_without_silent_truncation(length):
    first, second = "A" * 100, "B" * (length - 101)
    drug, usage = oral_rp(usage=OFFICIAL)
    item = one(simple([drug, f"281,1,{first},1", usage, f"311,1,{second},1"]))
    line, = item["record"]["lines"]
    assert line["comment"] == f"{first}、{second}" and len(line["comment"]) == length
    assert ("comment" in kinds(item)) is (length > 200)
    errors = []
    prescriptions._clean_line(line, errors, "lines.1")
    assert errors == (["lines.1.comment"] if length > 200 else [])


@pytest.mark.parametrize("creator", ["2", "8", "9"])
def test_only_attributable_supplements_are_transcribed_and_other_records_are_counted_locally(creator):
    first, usage = oral_rp()
    second = oral_rp(name="合成薬B", code="690000002")[0]
    rows = [*example()[:7], first, "281,1,薬の記入,1", f"281,1,非転記,{creator}", "291,1,非転記,1",
            second, "281,1,別の薬の記入,1", "291,1,非転記,1", usage, "311,1,用法の記入,1",
            f"311,1,非転記,{creator}", "391,1,非転記,1", "55,合成 第二医師,外科,1", *oral_rp(2),
            "401,非転記,1", "421,非転記,1", *example(date="R061130")[2:]]
    result = build(rows)
    first_rx, second_rx, next_date = result["drafts"]
    assert [line["comment"] for line in first_rx["record"]["lines"]] == ["薬の記入、用法の記入", "別の薬の記入"]
    assert "非転記" not in repr(result)
    counts = [{c["record"]: c["count"] for c in rx["checks"] if c["kind"] == "not_transcribed"}
              for rx in (first_rx, second_rx, next_date)]
    assert counts == [{"281": 1, "291": 2, "311": 1, "391": 1, "401": 1, "421": 1}, {"401": 1, "421": 1}, {}]


def test_each_prescriber_becomes_its_own_draft_with_rps_numbered_from_one():
    lines = example()[:7] + oral_rp(1) + ["55,合成 皮膚科医,皮膚科,1"] + oral_rp(2) + oral_rp(3)
    result = build(lines)
    assert [(d["record"]["prescriber"], [line["rp_no"] for line in d["record"]["lines"]]) for d in result["drafts"]] == [
        ("合成 医師", [1]), ("合成 皮膚科医", [1, 2])]
    assert {d["record"]["institution"] for d in result["drafts"]} == {"合成医療法人 合成病院"}


def test_too_many_lines_for_one_prescription_are_refused():
    many = [line for n in range(1, prescriptions.MAX_LINES + 2) for line in oral_rp(n)]
    result = build(simple(many))
    assert result["drafts"] == [{"record": None, "checks": [], "blocked": "too_many_lines"}]


def test_a_fully_resolved_line_passes_the_save_validation_as_read():
    [line] = one(simple(oral_rp(1, usage=OFFICIAL)))["record"]["lines"]
    errors = []
    prescriptions._clean_line(line, errors, "lines.1")
    assert errors == []


def test_an_undecided_potency_is_left_for_the_editor_to_require():
    known = {"690000001": {**ITEM, "name": "合成散", "unit": "g"}}
    [line] = one(simple(oral_rp(1, name="合成散", usage=OFFICIAL, unit="g")), known=known)["record"]["lines"]
    assert line["selection_digest"]
    errors = []
    prescriptions._clean_line(line, errors, "lines.1")
    assert errors == ["lines.1.dosage.potency"]
    assert master.official_name(OFFICIAL)["code"] == "1012040400000000"


def test_a_matching_code_with_another_strength_is_left_for_a_person_with_both_names():
    item = one(simple(oral_rp(1, name="合成薬A錠10mg", usage=OFFICIAL)))
    [line] = item["record"]["lines"]
    assert (line["drug_name"], line["code_system"], line["drug_code"]) == ("", "", "")
    assert "selection_digest" not in line and item["record"]["product_units"] == {}
    assert {"kind": "drug_conflict", "line": 1, "read": "合成薬A錠10mg", "master": "合成薬A錠５ｍｇ",
            "code_type": "receipt", "code": "690000001", "unit": "錠", "master_unit": "錠",
            "reason": "strength"} in item["checks"]


@pytest.mark.parametrize("read, listed", [("5mg/10mg", "10mg/5mg"), ("１　25mg", "125mg"),
                                         ("1.0mg", "10mg"), ("5mg", "5μg"), ("0.5％", "5％"),
                                         ("1mg/mL", "1mg/2mL")])
def test_strength_order_and_numeric_boundaries_must_match(read, listed):
    item = one(simple(oral_rp(1, name="合成薬A錠" + read)), known={"690000001": {**ITEM, "name": "合成薬A錠" + listed}})
    line, = item["record"]["lines"]
    assert not line["drug_code"] and "selection_digest" not in line and "drug_conflict" in kinds(item)


@pytest.mark.parametrize("name", ["合成薬A錠５ｍｇ", "合成薬Ａ錠 5 mg", "合成薬A錠5MG"])
def test_width_space_and_case_differences_in_the_strength_are_allowed(name):
    [line] = one(simple(oral_rp(1, name=name)))["record"]["lines"]
    assert line["drug_code"] == "690000001"


@pytest.mark.parametrize("unit, potency", [("錠", "1"), ("カプセル", "1"), ("包", "1"), ("g", ""), ("ｇ", ""),
                                           ("mL", ""), ("単位", "")])
def test_only_a_counted_unit_settles_the_potency(unit, potency):
    """手帳のコードは力価の区分を持たない。数で数える薬だけ非力価とし、重さや容量の薬は人が選ぶ。"""
    [line] = one(simple(oral_rp(1, unit=unit)))["record"]["lines"]
    assert line["dosage"]["potency"] == potency


def test_unknown_records_are_counted_on_every_draft_without_their_text():
    item = one([*example(), "998,合成の拡張,1"])
    assert {"kind": "unknown", "count": 1} in item["checks"] and "合成の拡張" not in repr(item)


def test_the_official_usage_hint_is_attached_like_the_saved_records():
    record = one(simple(oral_rp(1, usage=OFFICIAL)))["record"]
    assert record["direction_masters"] == master.direction_masters(record["lines"])
    assert record["direction_masters"]["1012040400000000"]["name"] == OFFICIAL
    assert "direction_masters" not in one(simple(oral_rp(1)))["record"]
