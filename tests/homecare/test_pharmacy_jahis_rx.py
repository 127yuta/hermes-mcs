"""完全合成の院外処方箋で版・連結・患者照合・下書きへの転記範囲を確かめる。"""
from dataclasses import replace
from functools import reduce
import json
from operator import xor

import pytest

import pharmacy_jahis as jahis
import pharmacy_jahis_rx as paper
import pharmacy_paper_lifecycle as lifecycle
import pharmacy_prescriptions as prescriptions
import pharmacy_read_context as read_context
import pharmacy_read_draft as draft
import pharmacy_techo as techo
from techo_testkit import encode, example, oral_rp

PATIENT = {"name": "合成 空", "birth_date": "1998-08-17"}
KNOWN = {"690000001": {"name": "合成薬A錠", "unit": "錠", "form_code": "1", "generic_name": "合成成分A", "generic": False}}
HEAD = ["JAHIS11", "1,1,9100003,12,合成診療所", "2,,合成住所", "3,000-000-0022,,",
        "4,1,,合成科", "5,,,合成 医師", "11,,合成 空,", "12,2", "13,4100817",
        "22,99989898", "23,TESTPOLICY,TESTID,1,01", "27,99000004,9988991", "51,5081217"]
RP = ["101,1,1,,8", "111,1,1,,１日２回朝夕食後　服用,2", "201,1,1,1,2,690000001,,2,1,錠"]


def raw(rows=None):
    return ("\r\n".join(HEAD + RP if rows is None else rows) + "\r\n\x1a").encode("shift_jis")


def build(data, patient=PATIENT):
    return paper.build(paper.parse_rx(data), patient, KNOWN, {})


def test_same_record_numbers_are_format_specific():
    book = encode(example())
    assert jahis.identify(book) == "techo"
    assert jahis.identify(raw()) == "rx"
    assert jahis.identify(b"other") is None
    document, = techo.assemble([techo.read_part(book)])["documents"]
    old, = techo.parse(document)["prescriptions"]
    assert old["institution"]["name"] == "合成医療法人 合成病院"  # 51
    with pytest.raises(techo.TechoError, match="not_techo"):
        techo.read_part(raw())
    with pytest.raises(jahis.JahisError, match="not_rx"):
        paper.parse_rx(book)
    result = build(raw())
    assert result["patient"] == "match" and result["blocked"] is None
    item, = result["drafts"]
    assert item["dispensed_on"] is None and item["blocked"] is None
    record = item["record"]
    assert record["issued_on"] == "2026-12-17" and record["institution"] == "合成診療所"
    assert record["department"] == "合成科" and record["prescriber"] == "合成 医師"
    line, = record["lines"]
    assert line["days"] == 8 and line["usage"] == "１日２回朝夕食後　服用"
    assert line["drug_name"] == "合成薬A錠" and line["dosage"]["amount"] == "2" and line["dosage"]["potency"] == "1"


def test_unused_fields_do_not_even_change_the_digest():
    rows = HEAD + ["61,,合成住所,000-000-0022", "81,1,,TESTPOLICY"] + RP
    data = raw(rows)
    parsed = paper.parse_rx(data)
    other = data.replace(b"99989898", b"99000000").replace(b"TESTPOLICY", b"TESTOTHER").replace(b"12,2", b"12,1")
    assert parsed == paper.parse_rx(other)
    text = json.dumps([parsed, build(data)], ensure_ascii=False)
    for marker in ("99989898", "TESTPOLICY", "TESTID", "99000004", "9988991", "合成住所", "000-000-0022", "sex"):
        assert marker not in text
    assert "合成 空" not in json.dumps(build(data), ensure_ascii=False)


def test_divided_dispensing_has_no_group_and_unmarked_rx_has_none():
    assert "prep_groups" not in build(raw())["drafts"][0]["record"]
    data = raw(HEAD + ["63,2,1", "81,1,3,合成の指示", RP[0], "102,1,3,8"] + RP[1:])
    item, = build(data)["drafts"]
    assert "prep_groups" not in item["record"]
    assert item["record"]["lines"][0]["days"] == 3
    assert any("分割" in c["read"] for c in item["checks"] if c["kind"] == "instruction")


def test_divided_dispensing_uses_current_split_or_blanks_when_102_is_absent():
    # 102 がある外用薬: 今回分（2）を総量の掛け数に使う（総数は 6）。
    topical = raw(HEAD + ["63,3,1", "101,1,3,,6", "102,1,2,6", "111,1,1,,合成用法,",
                          "201,1,1,1,1,,合成軟膏,10,1,g"])
    item, = build(topical)["drafts"]
    assert item["record"]["lines"][0]["dosage"]["amount"] == "20"
    assert {"kind": "amount", "line": 1, "read": "10g × 2 ＝ 20g"} in item["checks"]
    assert any("分割調剤 今回2／総数6" in c["read"] for c in item["checks"] if c["kind"] == "instruction")

    # 63・102 が無く 81（種別3）だけの分割: 日数・回数・総量は空欄にし、読んだ総数を注意に出す。
    note_only = raw(HEAD + [
        "81,1,03,分割日数14日",
        "101,1,1,,42", RP[1], RP[2],
        "101,2,2,,30", "111,2,1,,合成用法,", "201,2,1,1,1,,合成頓服,1,1,錠",
        "101,3,3,,3", "111,3,1,,合成用法,", "201,3,1,1,1,,合成軟膏,10,1,g",
    ])
    draft_item, = build(note_only)["drafts"]
    oral, prn, ext = draft_item["record"]["lines"]
    assert oral["days"] is None and prn["times"] is None and ext["dosage"]["amount"] == ""
    assert {"kind": "quantity", "rp": 1, "read": "42日分（分割の指示があります。今回分を入力してください）"} in draft_item["checks"]
    assert {"kind": "quantity", "rp": 2, "read": "30回分（分割の指示があります。今回分を入力してください）"} in draft_item["checks"]
    assert {"kind": "amount", "line": 3, "read": "10g × 3（分割の指示があります）＝ 総量を入力してください"} in draft_item["checks"]


@pytest.mark.parametrize("header,split,quantity", [
    ("81,1,3,分割", [], "6（分割の指示があります。今回分を入力してください）"),
    ("63,3,2", ["102,1,2,6"], "2"),
    ("63,3,3", ["102,1,1,6"], "1"),
])
def test_unknown_form_split_requires_amount_even_after_selecting_topical(header, split, quantity):
    data = raw(HEAD + [header, "101,1,9,,6", *split, "111,1,1,,合成用法,",
                       "201,1,1,1,2,690000001,,10,1,g", "201,1,2,1,1,,合成軟膏,5,1,g"])
    known = {"690000001": {**KNOWN["690000001"], "name": "合成外用薬A", "unit": "g", "form_code": "6"}}
    item, = paper.build(paper.parse_rx(data), PATIENT, known, {})["drafts"]
    first, second = item["record"]["lines"]
    assert first["dosage"]["amount"] == second["dosage"]["amount"] == ""
    assert {"kind": "quantity", "rp": 1, "read": quantity} in item["checks"]
    assert [(c["line"], c["read"]) for c in item["checks"] if c["kind"] == "amount"] == [
        (1, "10g（剤形を選び、今回分の分量を入力してください）"),
        (2, "5g（剤形を選び、今回分の分量を入力してください）")]
    first["direction"].update(form="3", code="0X0XXXXXXXXX0000")
    first["usage"] = "合成用法"
    errors = []
    prescriptions._clean_line(first, errors, "lines.1")
    assert errors == ["lines.1.dosage.amount"]


def test_pieces_are_told_apart_by_content_and_grouped_only_from_their_head():
    data = raw()
    cut = data.index("空".encode("shift_jis")) + 1
    parity = reduce(xor, data, 0)
    techo_data = encode(example())
    # 手帳も構造的連接の片なら組がそろうまで持つ。連接でない手帳の 1 個は手帳の側で読む。
    assert jahis.piece(techo_data, (0, 2, parity)) == jahis.Part(techo_data, 0, 2, parity)
    assert jahis.piece(techo_data, None) is None
    assert jahis.piece(b"https://example.invalid/", None) is None
    assert jahis.piece(data[cut:], None) is None and jahis.piece(data[cut:], "unknown") is None
    assert jahis.piece(data, None) == jahis.piece(data, "unknown") == jahis.Part(data)
    head, tail = jahis.piece(data[:cut], (0, 2, parity)), jahis.piece(data[cut:], (1, 2, parity))
    assert tail == jahis.Part(data[cut:], 1, 2, parity)
    # 先頭の片を撮るまでは不足数を断定しない。そろった別の組があっても、先頭待ちを伝える。
    assert jahis.collect([tail]) == {"documents": [], "missing": {}, "needs_head": True, "rejected": 0}
    assert jahis.collect([head]) == {"documents": [], "missing": {(2, parity): 1}, "needs_head": False, "rejected": 0}
    assert jahis.collect([jahis.Part(data), tail])["needs_head"]
    for conflict in (replace(tail, raw=tail.raw + b"x"), replace(tail, total=3)):
        assert jahis.collect([tail, conflict]) == {"documents": [], "missing": {}, "needs_head": False, "rejected": 1}
    whole, = jahis.collect([tail, head, head, jahis.Part(data), jahis.Part(data)])["documents"][1:]
    assert paper.parse_rx(whole) == paper.parse_rx(data)
    with pytest.raises(jahis.JahisError) as caught:
        paper.parse_rx([jahis.Part(techo_data)])
    assert caught.value.reason == "not_rx"


def test_a_refusal_names_the_rule_and_record_but_no_value():
    with pytest.raises(jahis.JahisError) as caught:
        paper.parse_rx(raw(HEAD + [RP[1], RP[0], RP[2]]))
    assert (str(caught.value), caught.value.record) == ("malformed", "111")
    with pytest.raises(jahis.JahisError) as caught:
        paper.parse_rx(raw().replace(b"JAHIS11\r\n", b"JAHIS11\r\n\x87\x40,1\r\n"))
    assert (caught.value.reason, caught.value.rule, caught.value.record) == ("encoding", "jis_x_0208", None)
    lines = example()
    usage, extra = lines.index(oral_rp(1)[1]), lines.index("311,1,一包化,1")
    lines[usage], lines[extra] = lines[extra], lines[usage]
    document, = techo.assemble([techo.read_part(encode(lines))])["documents"]
    with pytest.raises(techo.TechoError) as caught:
        techo.parse(document)
    assert isinstance(caught.value, jahis.JahisError) and str(caught.value) == "malformed"
    assert (caught.value.rule, caught.value.record) == ("usage_supplement_before_usage", "311")
    broken = example()
    broken[1] = "合成 花子,1,2"  # 番号の欄に名前が来た行は、番号を「?」にして値を持たない
    with pytest.raises(techo.TechoError) as caught:
        techo.parse(techo.assemble([techo.read_part(encode(broken))])["documents"][0])
    assert caught.value.record == "?" and "合成" not in repr(vars(caught.value))


@pytest.mark.parametrize("append", [(False, 2, 3), (0, True, 5), (0, 2, True), (0, 1, None), (1, 1, 0),
                                    (-1, 2, 4), (2, 2, 5), (0, 17, 0), (0, 2, 256), (0, 2, -1), (1,), "bad"])
def test_invalid_append_metadata_is_never_treated_as_standalone(append):
    with pytest.raises(jahis.JahisError, match="^split$"):
        jahis.piece(raw(), append)


def test_an_invalid_version_line_is_not_a_different_supported_format():
    for version, reason in ((b"JAHIS10", "unsupported_version"), (b"JAHIS11x", "malformed")):
        with pytest.raises(jahis.JahisError, match="^" + reason + "$"):
            paper.parse_rx(raw().replace(b"JAHIS11", version))


def test_qr_join_precedes_decoding_and_never_guesses_order():
    data = raw()
    cut = data.index("空".encode("shift_jis")) + 1
    parity = reduce(xor, data, 0)
    a, b = jahis.Part(data[:cut], 0, 2, parity), jahis.Part(data[cut:], 1, 2, parity)
    assert paper.parse_rx([b, a, a]) == paper.parse_rx(data)
    assert paper.parse_rx([jahis.piece(data[3:], (1, 2, parity)), jahis.piece(data[:3], (0, 2, parity))]) == paper.parse_rx(data)
    for bad in ([a], [a.raw, b.raw], [a, replace(b, total=3)], [a, replace(b, parity=parity ^ 1)],
                [a, replace(b, raw=b.raw + b"x")], [a, b, replace(b, raw=b"x")],
                [a, replace(b, raw=encode(example()))], [replace(a, index=-1), b]):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(bad)


@pytest.mark.parametrize("key,value", [("name", "合成 海"), ("birth_date", "1998-08-18")])
def test_patient_mismatch_blocks_before_drafting(key, value):
    result = build(raw(), {**PATIENT, key: value})
    assert result["blocked"] == "patient_mismatch" and result["drafts"] == []


@pytest.mark.parametrize("birth", ["1998", "41008", "199808"])
def test_partial_birth_is_not_a_mismatch_or_a_match(birth):
    result = build(raw().replace(b"4100817", birth.encode()))
    assert result["patient"] == "unknown"
    assert {"kind": "patient"} in result["drafts"][0]["checks"]


@pytest.mark.parametrize("birth", ["1997", "199708", "199809", "409", "41009"])
def test_known_birth_year_or_month_mismatch_blocks_the_draft(birth):
    result = build(raw().replace(b"4100817", birth.encode()))
    assert result["patient"] == "mismatch" and result["mismatch"] == ["birth_date"]
    assert result["drafts"] == []


@pytest.mark.parametrize("mapped", [False, True])
def test_explicit_daily_count_overrides_conflicting_official_or_remembered_usage(mapped):
    text = "合成用法" if mapped else "１日２回朝夕食後　服用"
    data = raw(HEAD + [RP[0], f"111,1,1,,{text},3", RP[2]])
    mappings = {text: {"code": "1012040400000000"}} if mapped else {}
    item, = paper.build(paper.parse_rx(data), PATIENT, KNOWN, mappings)["drafts"]
    line, = item["record"]["lines"]
    assert line["per_day"] == 3 and line["usage"] == line["direction"]["code"] == ""
    assert {"kind": "usage", "rp": 1, "source": None, "read": text, "per_day": 3,
            "reason": "frequency"} in item["checks"]


@pytest.mark.parametrize("text,code", [("合成用法", "1012040400000000"),
                                        ("１日２回朝夕食後　服用", "1013044400000000")])
def test_code_in_the_other_usage_system_cannot_set_or_override_a_direction(text, code):
    item, = build(raw(HEAD + [RP[0], f"111,1,2,{code},{text},", RP[2]]))["drafts"]
    line, = item["record"]["lines"]
    assert not line["usage"] and not line["direction"]["code"] and "per_day" not in line
    assert any(c.get("kind") == "usage" and c.get("code") == code for c in item["checks"])
    if text != "合成用法":
        assert any(c.get("reason") == "code" for c in item["checks"])


def test_daily_count_supplied_only_on_a_drug_also_requires_a_consistent_usage():
    rows = HEAD + [RP[0], RP[1][:-1], "201,1,1,1,2,690000001,,3,1,錠", "241,1,1,1,3"]
    item, = build(raw(rows))["drafts"]
    line, = item["record"]["lines"]
    assert line["per_day"] == 3 and line["direction"]["code"] == ""
    with pytest.raises(jahis.JahisError):
        paper.parse_rx(raw(rows + ["201,1,2,1,2,690000002,,2,1,錠", "241,1,2,1,2"]))


def test_daily_count_on_only_some_drugs_does_not_become_the_rp_frequency():
    rows = HEAD + [RP[0], RP[1][:-1],
                   "201,1,1,1,2,690000001,,3,1,錠", "241,1,1,1,3",
                   "201,1,2,1,1,,合成薬B,3,1,錠"]
    parsed = paper.parse_rx(raw(rows))
    assert parsed["prescriptions"][0]["rps"][0]["usage"]["frequency"] == ""
    item, = paper.build(parsed, PATIENT, KNOWN, {})["drafts"]
    assert all("per_day" not in line for line in item["record"]["lines"])

    # 旧版と同じキーで照合する。原本には241を明記した薬だけに回数を残す。
    for extra in ([], ["221,1,2,1,0.5,1.5,,,,,,,"]):
        partial = paper.parse_rx(raw(rows + extra))
        explicit = paper.parse_rx(raw(HEAD + [RP[0], RP[1][:-1] + "3", *rows[len(HEAD) + 2:], *extra]))
        assert lifecycle.paper_read_keys(partial) == lifecycle.paper_read_keys(explicit)
        assert partial["digest"] == explicit["digest"]
        assert [line["per_day"] for line in lifecycle.extract_paper_origin(partial)["lines"]] == [3, None]

    complete = rows + ["241,1,2,1,3"]
    parsed = paper.parse_rx(raw(complete))
    assert parsed["prescriptions"][0]["rps"][0]["usage"]["frequency"] == "3"
    item, = paper.build(parsed, PATIENT, KNOWN, {})["drafts"]
    assert [line["per_day"] for line in item["record"]["lines"]] == [3, 3]


def test_instructions_are_scoped_checks_and_unknown_drugs_stay_empty():
    data = raw(HEAD + ["63,2,1", "81,1,1,合成の指示", RP[0], "102,1,3,8", RP[1], "181,1,1,4,合成の指示,,",
                       RP[2], "281,1,1,1,1,合成の指示,", "101,2,2,,4", "102,2,2,4", "111,2,1,,合成の用法,",
                       "201,2,1,1,2,690000002,合成薬B,0.5,2,g"])
    item, = build(data)["drafts"]
    first, second = item["record"]["lines"]
    assert first["days"] == 3 and second["times"] == 2
    assert second["usage"] == second["drug_name"] == second["drug_code"] == ""
    assert second["dosage"]["potency"] == "2" and not first["comment"]  # 201 の力価フラグ（表3-39）
    # 一包化・粉砕の印は調剤グループの初期値にもなる。備考（処方全体）は内服の RP だけに当て、屯服の 2 行目には当てない。
    blank = {"label": "", "timings": [], "note": ""}
    assert item["record"]["prep_groups"] == [{"group_no": 1, "kind": "one_pack", **blank, "positions": [1]},
                                             {"group_no": 2, "kind": "crush", **blank, "positions": [1]}]
    instructions = {(c.get("rp"), c.get("line")): c["read"] for c in item["checks"] if c["kind"] == "instruction"}
    assert "一包化" in instructions[None, None] and "粉砕" in instructions[1, None]
    assert "今回3" in instructions[1, None] and "一包化" in instructions[None, 1]
    assert any(c["kind"] == "drug" and c["line"] == 2 for c in item["checks"])


@pytest.mark.parametrize("missing", [1, 5, 11, 12, 13, 22, 23, 51, 101, 111, 201])
def test_required_records(missing):
    with pytest.raises(jahis.JahisError):
        paper.parse_rx(raw([line for line in HEAD + RP if not line.startswith(str(missing) + ",")]))


def test_header_character_sets_and_receipt_type_are_checked():
    for receipt, doctor, patient in (
        ("1112", "ｺﾞｳｾｲ ｲｼ", "ｺﾞｳｾｲ ｿﾗ"), ("3112", "ｺﾞｳｾｲ.J", "ｺﾞｳｾｲ-ｿﾗ"),
        ("6112", "ゴウセイ", "ゴウセイ　ソラ"), ("6112", "A1", "GOSEI SORA"),
    ):
        rows = [f"5,,{doctor},合成 医師" if row.startswith("5,") else
                f"11,,合成 空,{patient}" if row.startswith("11,") else row for row in HEAD[:-1]]
        paper.parse_rx(raw([*rows, f"31,{receipt}", HEAD[-1], "61,ABC-123,合成住所,(03)-000-0000", *RP]))

    spaced = ["3,00 0000 0000,," if row.startswith("3,") else row for row in HEAD]
    paper.parse_rx(raw(spaced + ["61,,合成住所,00 0000 0000"] + RP))

    bad_rows = [
        [row if not row.startswith("4,") else "4,2,あいう," for row in HEAD] + RP,
        [row if not row.startswith("5,") else "5,,全角漢字,合成 医師" for row in HEAD] + RP,
        [row if not row.startswith("11,") else "11,,合成 空,全角漢字" for row in HEAD] + RP,
        [row if not row.startswith("3,") else "3,000-０00-0022,," for row in HEAD] + RP,
        HEAD[:-1] + ["31,999X", HEAD[-1]] + RP,
        HEAD[:-1] + ["31,119", HEAD[-1]] + RP,
        HEAD + ["61,全角免許,合成住所,03-0000-0000"] + RP,
        HEAD + ["61,ABC-123,合成住所,03-０000-0000"] + RP,
    ]
    for rows in bad_rows:
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(rows))


def test_encoding_version_order_and_conflicting_flags_are_refused():
    data = raw()
    for bad in (data.replace(b"JAHIS11", b"JAHIS10"), data[:-1], data.replace(b"\r\n", b"\n"),
                data.replace(b"TESTID", b"\xff"), data.replace(b"5081217", b"5080230"),
                raw(HEAD + [RP[1], RP[0], RP[2]]), raw(HEAD + ["63,2,3"] + RP),
                raw(HEAD + ["63,2,1"] + RP), raw(HEAD + [RP[0], "102,1,1,8"] + RP[1:]),
                raw(HEAD + ["63,2,1", RP[0], "102,1,3,7"] + RP[1:]),
                data.replace(b"201,1,1,1,", b"201,1,1,2,"), data.replace(b"111,1,", b"111,2,"),
                raw(HEAD + RP + ["241,1,1,1,3"]), raw(HEAD + RP + ["281,1,1,1,7,合成,"])):
        with pytest.raises(jahis.JahisError) as caught:
            paper.parse_rx(bad)
        assert str(caught.value) in ("malformed", "unsupported_version", "encoding")


def test_kanji_mismatch_overrides_matching_kana_and_birth():
    data = raw([row if not row.startswith("11,") else "11,,合成 空,ｺﾞｳｾｲ ｿﾗ" for row in HEAD + RP])
    assert build(data, {**PATIENT, "name": "合成 宙", "kana": "ゴウセイ ソラ"})["blocked"] == "patient_mismatch"
    assert {"kind": "patient"} in build(data, {"name": "合成 空"})["drafts"][0]["checks"]


def test_same_code_different_strength_is_not_selected():
    data = raw(HEAD + RP[:2] + ["201,1,1,1,2,690000001,合成薬A錠10mg,2,1,錠",
                               "201,1,2,1,2,690000001,合成薬A錠５ｍｇ,1,1,錠"])
    known = {"690000001": {**KNOWN["690000001"], "name": "合成薬A錠5mg"}}
    item, = paper.build(paper.parse_rx(data), PATIENT, known, {})["drafts"]
    a, b = item["record"]["lines"]
    assert not a["drug_name"] and not a["drug_code"] and "selection_digest" not in a
    assert b["drug_code"] == "690000001" and b["selection_digest"]
    check, = [c for c in item["checks"] if c["kind"] == "drug_conflict"]
    assert (check["line"], check["read"], check["master"]) == (1, "合成薬A錠10mg", "合成薬A錠5mg")


@pytest.mark.parametrize("name,listed,unit,form,reason", [
    ("合成薬B錠5mg", "合成薬A錠5mg", "錠", "1", "name"),
    ("合成錠1.0mg", "合成錠10mg", "錠", "1", "strength"),
    ("合成錠5μg", "合成錠5mg", "錠", "1", "strength"),
    ("合成錠5mg/10mg", "合成錠10mg/5mg", "錠", "1", "strength"),
    ("合成液0.5％", "合成液5％", "錠", "1", "strength"),
    ("合成錠5mg", "合成錠5mg", "mg", "1", "unit"),
    ("合成錠5mg", "合成錠5mg", "錠", "6", "form"),
    ("合成錠５ＭＧ", "合成錠5mg", "錠", "1", None),
])
def test_a_paper_receipt_code_must_agree_with_name_strength_unit_and_form(name, listed, unit, form, reason):
    data = raw(HEAD + RP[:2] + [f"201,1,1,1,2,690000001,{name},2,1,{unit}"])
    known = {"690000001": {**KNOWN["690000001"], "name": listed, "form_code": form}}
    item, = paper.build(paper.parse_rx(data), PATIENT, known, {})["drafts"]
    line, = item["record"]["lines"]
    if not reason:
        assert line["drug_name"] == listed and line["selection_digest"]
        return
    assert not line["drug_name"] and not line["drug_code"] and "selection_digest" not in line
    check, = [c for c in item["checks"] if c["kind"] == "drug_conflict"]
    assert (check["read"], check["master"], check["reason"], check["unit"]) == (name, listed, reason, unit)


@pytest.mark.parametrize("kind,code", [("3", "9990000F1111"), ("4", "9990000F1111"), ("7", "")])
def test_a_paper_price_code_mismatch_or_general_name_never_falls_back_to_a_brand(kind, code):
    data = raw(HEAD + RP[:2] + [f"201,1,1,1,{kind},{code},合成薬A錠,2,1,錠"])
    match = {"name": {"合成薬A錠": ("690000001", KNOWN["690000001"])}}
    item, = paper.build(paper.parse_rx(data), PATIENT, KNOWN, {}, candidates=match)["drafts"]
    line, = item["record"]["lines"]
    assert not line["drug_name"] and "selection_digest" not in line


def test_omitted_name_receipt_code_fills_strength_named_product_or_shows_code():
    data = raw(HEAD + RP[:2] + ["201,1,1,1,2,690000001,,2,1,錠",
                               "201,1,2,1,2,690000009,,1,1,錠"])
    known = {"690000001": {**KNOWN["690000001"], "name": "合成薬A錠5mg"}}
    item, = paper.build(paper.parse_rx(data), PATIENT, known, {})["drafts"]
    found, missing = item["record"]["lines"]
    assert found["drug_name"] == "合成薬A錠5mg" and found["drug_code"] == "690000001" and found["selection_digest"]
    assert not missing["drug_name"] and not missing["drug_code"] and "selection_digest" not in missing
    assert not any(c["kind"] == "drug_conflict" for c in item["checks"])
    assert {"kind": "drug_name", "line": 1, "read": "", "master": "合成薬A錠5mg",
            "code_type": "receipt", "code": "690000001"} in item["checks"]
    assert {"kind": "drug", "line": 2, "read": "", "code_type": "receipt", "code": "690000009"} in item["checks"]


def test_material_is_not_selected_but_its_total_is_filled():
    data = raw(HEAD + ["101,1,6,,5", "111,1,1,,合成用法,", "201,1,1,2,2,690000001,合成材料,1,1,本"])
    assert not draft.receipt_codes(paper.parse_rx(data))
    item, = build(data)["drafts"]
    assert {"kind": "amount", "line": 1, "read": "1本 × 5 ＝ 5本"} in item["checks"]
    assert item["record"]["lines"][0]["dosage"]["amount"] == "5"
    assert not item["record"]["lines"][0]["drug_name"]


def test_omitted_name_material_keeps_its_code_for_display():
    data = raw(HEAD + ["101,1,6,,1", "111,1,1,,合成用法,", "201,1,1,2,2,710010001,,1,1,本"])
    item, = build(data)["drafts"]
    assert not item["record"]["lines"][0]["drug_name"]
    assert {"kind": "material", "line": 1, "read": "", "code_type": "material", "code": "710010001"} in item["checks"]


@pytest.mark.parametrize("form_name, expected", [
    ("貼付", {"kind": "form", "rp": 1, "read": "", "name": "貼付"}),
    ("", {"kind": "form", "rp": 1, "read": ""}),
])
def test_unknown_form_carries_the_read_form_name_when_present(form_name, expected):
    data = raw(HEAD + [f"101,1,9,{form_name},1", "111,1,1,,合成用法,", "201,1,1,1,2,690000001,合成薬A錠,2,1,錠"])
    item, = build(data)["drafts"]
    assert item["record"]["lines"][0]["direction"]["form"] == ""
    assert expected in item["checks"]


@pytest.mark.parametrize("form", ["3", "4", "5"])
def test_each_total_is_the_exact_product_of_the_read_amount_and_count(form):
    data = raw(HEAD + [f"101,1,{form},,3", "111,1,1,,合成用法,", "201,1,1,1,1,,合成薬A,10,1,g",
                       "201,1,2,1,1,,合成薬B,0.15,1,mL"])
    item, = build(data)["drafts"]
    assert [line["dosage"]["amount"] for line in item["record"]["lines"]] == ["30", "0.45"]
    assert [c["read"] for c in item["checks"] if c["kind"] == "amount"] == ["10g × 3 ＝ 30g", "0.15mL × 3 ＝ 0.45mL"]
    assert not any(c["kind"] == "quantity" for c in item["checks"])


@pytest.mark.parametrize("amount", ["", "不明", "0", "999999", ".5", "1.", "1234567", "1.000000", "１"])
def test_unusable_total_requires_an_amount(amount):
    data = raw(HEAD + ["101,1,3,,3", "111,1,1,,合成用法,", f"201,1,1,1,1,,合成薬A,{amount},1,g"])
    item, = build(data)["drafts"]
    assert item["record"]["lines"][0]["dosage"]["amount"] == ""
    check, = [c for c in item["checks"] if c["kind"] == "amount"]
    assert check["line"] == 1


@pytest.mark.parametrize("amount", ["", ".5", "1.", "1234567", "1.000000", "１"])
def test_missing_or_malformed_daily_amount_is_rejected(amount):
    with pytest.raises(jahis.JahisError):
        paper.parse_rx(raw(HEAD + [RP[0], RP[1], f"201,1,1,1,2,690000001,,{amount},1,錠"]))


@pytest.mark.parametrize("amount,expected", [("01", "1"), ("1.0", "1"), ("1.50", "1.5"), ("0", "")])
def test_padded_daily_amount_retains_original_for_review(amount, expected):
    rows = HEAD + [RP[0], RP[1], f"201,1,1,1,2,690000001,,{amount},1,錠"]
    item, = build(raw(rows))["drafts"]
    line, = item["record"]["lines"]
    assert line["dosage"]["amount"] == expected
    assert {"kind": "amount", "line": 1, "read": amount + "錠"} in item["checks"]


@pytest.mark.parametrize("old,new", [("5081217", "5010430"), ("5081217", "4320101"),
                                     ("9100003,12", "9100003,99"), ("朝夕食後", "合" * 51),
                                     ("111,1,1,", "111,1,0,"), ("2,1,錠", "2,3,錠"),
                                     ("101,1,1,,8", "101,1,1,,1000")])
def test_bounds_and_era_transitions(old, new):
    with pytest.raises(jahis.JahisError):
        paper.parse_rx(raw().replace(old.encode("shift_jis"), new.encode("shift_jis")))


def test_reduction_and_information_is_not_the_legacy_information_flag():
    data = raw(HEAD + ["62,2"] + RP)
    assert paper.parse_rx(data)["prescriptions"][0]["residual_instruction"] == "reduce_inform"
    assert any("減量した上で" in c.get("read", "") for c in build(data)["drafts"][0]["checks"])


def test_supplement_kinds_are_normalized_and_named_without_repeating_same_text():
    rows = HEAD + [
        "81,1,01,合成の指示",
        RP[0], RP[1],
        "181,1,1,01,減量,,",
        "181,1,2,03,隔日,,",
        "181,1,3,08,1日おき,I1100000,",
        "181,1,4,09,左耳,,42L",
        "181,1,5,99,予備の指示,,",
        RP[2],
        "281,1,1,1,01,一包化,",
        "281,1,1,2,03,変更不可,",
        "281,1,1,3,3,後発品変更不可,",
        "281,1,1,4,06,変更不可,",
        "281,1,1,5,07,1日おき,I1100000",
        "281,1,1,6,08,先発希望,",
        "281,1,1,7,,自由記載,",
    ]
    item, = build(raw(rows))["drafts"]
    assert item["record"]["prep_groups"] == [{"group_no": 1, "kind": "one_pack", "label": "", "timings": [],
                                              "note": "", "positions": [1]}]
    by_scope = {(c.get("rp"), c.get("line")): c["read"] for c in item["checks"] if c["kind"] == "instruction"}
    assert by_scope[None, None] == "一包化"
    assert by_scope[1, None] == "漸減：減量、隔日、補足用法：1日おき、部位：左耳、補足：予備の指示"
    assert by_scope[None, 1] == ("一包化、後発品変更不可：変更不可、後発品変更不可、"
                                 "剤形変更不可及び含量規格変更不可：変更不可、補足用法：1日おき、"
                                 "先発医薬品患者希望：先発希望、補足：自由記載")
    for bad in (
        HEAD + RP[:2] + ["181,1,1,08,コード欠落,,", RP[2]],
        HEAD + RP[:2] + ["181,1,1,09,部位欠落,,", RP[2]],
        HEAD + RP + ["281,1,1,1,07,コード欠落,"],
    ):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(bad))


def test_usage_check_marks_non_packing_paper_supplements_for_reuse_exclusion():
    rows = HEAD + [
        "101,1,1,,14", "111,1,1,,合成略称,1", "181,1,1,05,2週間服用1週間休薬,,", "201,1,1,1,2,690000001,,1,1,錠",
        "101,2,1,,14", "111,2,1,,合成略称,1", "181,2,1,08,1日おき,I1100000,", "201,2,1,1,2,690000001,,1,1,錠",
        "101,3,1,,14", "111,3,1,,合成略称,1", "201,3,1,1,2,690000001,,1,1,錠", "281,3,1,1,07,1日おき,I1100000",
        "101,4,1,,14", "111,4,1,,合成略称,1", "181,4,1,02,袋に曜日を印字,,", "181,4,2,04,粉砕,,",
        "201,4,1,1,2,690000001,,1,1,錠", "281,4,1,1,01,一包化,", "281,4,1,2,03,後発品変更不可,", "281,4,1,3,08,先発希望,",
    ]
    item, = build(raw(rows))["drafts"]
    usage_checks = {c["rp"]: c for c in item["checks"] if c["kind"] == "usage"}
    assert usage_checks[1].get("has_special_supplement") is True
    assert usage_checks[2].get("has_special_supplement") is True
    assert usage_checks[3].get("has_special_supplement") is True
    assert "has_special_supplement" not in usage_checks[4]
    assert any(c.get("kind") == "instruction" and c.get("rp") == 4 and "一包化：袋に曜日を印字" in c.get("read", "")
               for c in item["checks"])


def test_free_instructions_separates_generated_display_notes_from_supplements():
    rows = HEAD + [
        "52,20261221",
        "101,1,1,,14", "111,1,1,,1日1回朝食後に服用,1", "201,1,1,1,2,690000001,,1,1,錠", "241,1,1,1,1",
        "101,2,1,,14", "111,2,1,,1日1回朝食後に服用,1", "201,2,1,1,2,690000002,,1,1,錠",
        "241,2,1,1,1", "281,2,1,1,05,隔日服用,",
    ]
    parsed = paper.parse_rx(raw(rows))
    item, = paper.build(parsed, PATIENT, KNOWN, {})["drafts"]
    assert any(c.get("kind") == "instruction" and "使用期限" in c.get("read", "") for c in item["checks"])
    assert any(c.get("kind") == "instruction" and c.get("line") == 1 and "1回服用量 1" in c.get("read", "")
               for c in item["checks"])
    expected = [{"line": 2, "text": "含量規格変更不可：隔日服用"}]
    assert item["free_instructions"] == expected
    prepared = read_context.Draft.prepare("0", None, item, "rx", parsed["version"], "match", parsed["prescriptions"][0])
    assert prepared.display({})["free_instructions"] == expected
