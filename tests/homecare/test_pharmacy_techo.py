"""お薬手帳の CSV 形式の解析と分割の組立（#1429）。データはすべて合成で、構造は JAHIS 24-104 の付録 1 に沿う。"""
from __future__ import annotations

import pytest

import pharmacy_techo as techo
from techo_testkit import INSTITUTION, PHARMACY, encode, example, oral_rp, split


def read(*raws):
    result = techo.assemble([techo.read_part(raw) for raw in raws])
    return result, [techo.parse(document) for document in result["documents"]]


def only(raw):
    result, parsed = read(raw)
    assert result["missing"] == {} and result["rejected"] == 0 and len(parsed) == 1
    return parsed[0]


def reason(raw):
    with pytest.raises(techo.TechoError) as caught:
        only(raw)
    assert caught.value.__cause__ is None and str(caught.value) == caught.value.reason
    return caught.value.reason


def test_appendix_example_3_structure_gives_one_prescription_with_both_rps():
    parsed = only(encode(example()))
    assert parsed["version"] == "08" and parsed["output_class"] == "1"
    assert parsed["patient"] == {"name": "合成 花子", "birth_date": "1955-01-01", "kana": "ゴウセイ ハナコ"}
    [rx] = parsed["prescriptions"]
    assert rx["dispensed_on"] == "2024-12-01"
    assert rx["pharmacy"] == {"name": "合成薬局 本店", "prefecture": "13", "table": "4", "code": "9000001"}
    assert rx["institution"]["code"] == "9100001" and (rx["prescriber"], rx["department"]) == ("合成 医師", "内科")
    first, second = rx["rps"]
    assert first["drugs"] == [{"name": "合成薬A錠5mg", "amount": "2", "unit": "錠", "code_type": "receipt",
                               "code": "690000001", "supplements": ["朝１錠、夕１錠"]}]
    assert first["usage"] == {"name": "【分２ 朝夕食後服用】", "quantity": 14, "unit": "日分", "form": "1",
                              "code_type": "1", "code": None, "supplements": ["一包化"]}
    assert [drug["amount"] for drug in second["drugs"]] == ["1.5", "3"]
    # 種別「コードなし」はコードを持たない
    assert second["drugs"][1]["code_type"] == "none" and second["drugs"][1]["code"] is None


def test_unused_patient_fields_are_dropped_while_parsing():
    parsed = only(encode(example()))
    text = repr(parsed)
    assert "合成県合成市" not in text and "000-0000-0000" not in text and "sex" not in text


@pytest.mark.parametrize("date", ["20241201", "R061201"])
def test_western_and_japanese_era_dates_read_the_same(date):
    assert only(encode(example(date=date)))["prescriptions"][0]["dispensed_on"] == "2024-12-01"


# 令和元年 1 月 1 日・平成 32 年は、その元号に無い日（別表 1 の元号の範囲の外）
@pytest.mark.parametrize("date", ["R061301", "R001201", "X061201", "2024121", "20240230", "R010101", "H320101"])
def test_impossible_dates_are_refused(date):
    assert reason(encode(example(date=date))) == "malformed"


def test_each_prescriber_is_a_separate_prescription_like_appendix_example_4():
    lines = example()[:7] + oral_rp(1) + oral_rp(2) + ["55,合成 皮膚科医,皮膚科,1"] + oral_rp(3, usage="【患部に塗布】")
    rxs = only(encode(lines))["prescriptions"]
    assert [(rx["prescriber"], [rp["rp_no"] for rp in rx["rps"]]) for rx in rxs] == [
        ("合成 医師", [1, 2]), ("合成 皮膚科医", [3])]
    assert rxs[0]["institution"] == rxs[1]["institution"]


def test_each_dispensing_date_is_separate_like_appendix_example_9():
    lines = ["JAHISTC08,1", "5,R061210,1", PHARMACY, INSTITUTION, *oral_rp(1),
             "5,R061201,1", PHARMACY, INSTITUTION, *oral_rp(1, days=28)]
    rxs = only(encode(lines))["prescriptions"]
    assert [(rx["dispensed_on"], rx["rps"][0]["usage"]["quantity"]) for rx in rxs] == [
        ("2024-12-10", 14), ("2024-12-01", 28)]


def test_a_split_data_set_reads_like_the_whole_only_when_every_part_is_there():
    whole = only(encode(example()))
    # 3.2.9 (3) の例のとおり、用法レコードが次の片の先頭に来る所で分ける。
    first, second = split(example(), 8)
    assert second.split(b"\r\n")[1].startswith(b"301,1,")
    result, _ = read(first)
    assert result == {"documents": [], "missing": {"12345678901234": 1}, "rejected": 0, "rejected_ids": [],
                      "rejected_digests": [], "rejected_too_large": 0}
    for order in ((first, second), (second, first), (second, first, second)):
        result, parsed = read(*order)
        assert result["missing"] == {} and result["rejected"] == 0 and parsed == [whole]


@pytest.mark.parametrize("seq", [1, 2])
def test_a_control_record_cannot_replace_a_missing_part(seq):
    pieces = split(example(), 9)
    assert read(*pieces)[1] == [only(encode(example()))]
    pieces[seq - 1] = encode([example()[0], f"911,12345678901234,2,{seq}"])
    with pytest.raises(techo.TechoError) as caught:
        read(*pieces)
    assert (caught.value.reason, caught.value.rule, caught.value.record) == ("split", "split_empty", "911")


def test_conflicting_parts_reject_the_whole_set():
    first, second = split(example(), 8)
    changed = second.replace(b"14,\x93\xfa\x95\xaa", b"28,\x93\xfa\x95\xaa")
    assert changed != second
    assert read(first, second, changed)[0] == {"documents": [], "missing": {}, "rejected": 1,
                                               "rejected_ids": ["12345678901234"], "rejected_digests": [],
                                               "rejected_too_large": 0}
    other_total = second.replace(b"911,12345678901234,2,2", b"911,12345678901234,3,2")
    assert read(first, other_total)[0]["rejected"] == 1
    older = second.replace(b"JAHISTC08,1", b"JAHISTC07,1")
    assert read(first, older)[0]["rejected"] == 1


def test_a_different_data_id_is_never_mixed_in():
    first, _ = split(example(), 8)
    _, other = split(example(), 8, data_id="99999999999999")
    result, parsed = read(first, other)
    assert parsed == [] and result["missing"] == {"12345678901234": 1, "99999999999999": 1}


def test_the_end_of_file_mark_is_optional():
    assert only(encode(example(), eof=True))["digest"] == only(encode(example()))["digest"]


def test_other_codes_are_recognised_without_reading_them():
    assert techo.is_techo(encode(example())) and not techo.is_techo(b"https://example.invalid/")
    with pytest.raises(techo.TechoError, match="^not_techo$"):
        techo.read_part(b"SYNTHETIC")


@pytest.mark.parametrize("head", ["JAHISTC01", "JAHISTC09,1", "JAHISTC12,2"])
def test_versions_without_a_table_here_are_refused(head):
    assert reason(encode([head, *example()[1:]])) == "unsupported_version"


@pytest.mark.parametrize("head", ["JAHISTC08", "JAHISTC02,1", "JAHISTC08,3", "JAHISTC8,1"])
def test_a_malformed_version_record_is_refused(head):
    assert reason(encode([head, *example()[1:]])) == "malformed"


def test_version_02_uses_the_ver_1_1_columns():
    lines = ["JAHISTC02", "1,合成 花子,2,S300101,,,,,,", "5,H300101", "11,合成薬局 本店,13,4,9000001,,,",
             "51,合成医療法人 合成病院,13,1,9100001", "55,合成 医師,内科",
             "201,1,合成薬A錠5mg,2,錠,2,690000001", "281,1,朝１錠、夕１錠", "301,1,【分２ 朝夕食後服用】,14,日分,1,1,",
             "311,1,一包化"]
    parsed = only(encode(lines))
    assert parsed["output_class"] == "1" and parsed["patient"]["kana"] == ""
    rp = parsed["prescriptions"][0]["rps"][0]
    assert rp["drugs"][0]["code"] == "690000001" and rp["usage"]["quantity"] == 14
    assert parsed["prescriptions"][0]["dispensed_on"] == "2018-01-01"
    assert parsed["prescriptions"][0]["creator_verified"] is None
    assert not rp["drugs"][0]["supplements"] and not rp["usage"]["supplements"]
    assert parsed["prescriptions"][0]["omitted"] == {"281": 1, "311": 1}
    # 02 の表に分割制御は無い
    with pytest.raises(techo.TechoError, match="^split$"):
        techo.read_part(encode([*lines, "911,12345678901234,2,1"]))


def before_generic_names(version):
    return [f"JAHISTC{version},1", "5,R061201,1", PHARMACY, INSTITUTION, "201,1,合成薬A錠5mg,2,錠,2,690000001,1",
            "301,1,【分２ 朝夕食後服用】,14,日分,1,1,,1"]


@pytest.mark.parametrize("version", ["03", "04", "05", "06", "07"])
@pytest.mark.parametrize("eof", [True, False])
def test_versions_before_the_generic_name_columns(version, eof):
    lines = before_generic_names(version)
    rx, = only(encode(lines, eof=eof))["prescriptions"]
    assert rx["rps"][0]["drugs"][0]["code"] == "690000001" and rx["creator_verified"] is True
    assert reason(encode([lines[0][:-2], *lines[1:]])) == "malformed"  # 区分のない版は02だけ。
    # 08 の 10 列はこの版では合わない
    assert reason(encode([lines[0], *example()[1:]])) == "malformed"


@pytest.mark.parametrize("number", ["5", "11", "51", "55", "201", "301"])
@pytest.mark.parametrize("creator", ["1", "2", "8", "9"])
def test_creator_marks_the_section_or_the_whole_dispensing_without_renumbering(number, creator):
    # 同一の調剤情報に医師2人、同じRPに2行。その後に別の調剤情報が続く。
    rows = [*example()[:7], oral_rp(1)[0], *oral_rp(1), "55,合成 第二医師,外科,1", *oral_rp(2),
            *example(date="R061202")[2:7], *oral_rp(1)]
    pos = next(i for i, row in enumerate(rows) if row.startswith(number + ",")) + int(number == "201")
    fields = rows[pos].split(",")
    fields[7 if number == "201" else -1] = creator
    rows[pos] = ",".join(fields)
    first, second, last = only(encode(rows))["prescriptions"]
    assert first["creator_verified"] is (creator == "1")
    assert second["creator_verified"] is (creator == "1" or number not in ("5", "11", "51"))
    assert last["creator_verified"] is True
    assert [(rx["dispensing_no"], rx["rps"][0]["rp_no"], len(rx["rps"][0]["drugs"]))
            for rx in (first, second, last)] == [(1, 1, 2), (1, 2, 1), (2, 1, 1)]


@pytest.mark.parametrize("number", ["5", "11", "51", "55", "201", "281", "301", "311"])
@pytest.mark.parametrize("missing", [False, True])
def test_both_an_empty_creator_and_a_missing_column_are_structural_errors(number, missing):
    rows = example()
    index = next(i for i, row in enumerate(rows) if row.startswith(number + ","))
    fields = rows[index].split(",")
    at = 7 if number == "201" else -1
    if missing:
        fields.pop(at)
    else:
        fields[at] = ""
    rows[index] = ",".join(fields)
    assert reason(encode(rows)) == "malformed"


@pytest.mark.parametrize("bad", [
    ["301,1,合成用法,7,日分,1,1,,1"],                             # 孤立した用法
    [*oral_rp(1), "55,合成 第二医師,内科,1", *oral_rp(1)],        # 同じ調剤情報で元番号を振り直した
    [oral_rp(1)[0], "55,合成 第二医師,内科,1", oral_rp(1)[1]],    # 薬と用法の間で医師が変わった
    ["5,R061202,1", "5,R061203,1", PHARMACY],                   # 薬局のない調剤情報
    [*oral_rp(1), "311,2,合成の補足,1"],                          # 直前の用法に属さない
    [oral_rp(1)[0], "281,2,合成の補足,1", oral_rp(1)[1]],          # 直前の薬に属さない
])
def test_an_unattributable_prescription_is_not_just_a_rejected_section(bad):
    assert reason(encode([*example()[:7], *bad])) == "malformed"


def test_known_unused_records_are_skipped_and_unknown_ones_counted():
    lines = [*example(), "421,合成の残薬,1", "999,合成,1", "501,合成の備考,1"]
    parsed = only(encode(lines))
    assert (parsed["skipped"], parsed["unknown"]) == (2, 1)
    assert parsed["prescriptions"][0]["omitted"] == {"421": 1, "501": 1}
    assert all(value not in repr(parsed) for value in ("合成の残薬", "合成の備考"))
    # 残薬確認は Ver.2.4（07）から。それより前の版では表に無い番号として数える。
    assert only(encode([*before_generic_names("06"), "421,合成の残薬,1"]))["unknown"] == 1


@pytest.mark.parametrize("number,limit", [("281", 100), ("291", 400), ("311", 100), ("391", 400)])
def test_rp_notes_require_their_reference_content_and_creator(number, limit):
    drug, usage = oral_rp()

    def data(note):
        rp = [drug, note, usage] if number in ("281", "291") else [drug, usage, note]
        return encode([*example()[:7], *rp])

    text = "あ" * (limit // 2)
    parsed = only(data(f"{number},1,{text},9"))
    assert parsed["prescriptions"][0]["omitted"] == {number: 1} and text not in repr(parsed)
    for invalid in (f"1,{text}A,1", "1,,1", "1,合成,3", "1,合成", "2,合成,1"):
        assert reason(data(f"{number},{invalid}")) == "malformed"


@pytest.mark.parametrize("note", [
    "401,合成", "401,合成,3", "411,合成,1", "411,合成,32,1", "411,合成,99,", "421,,1", "501,合成,1,",
    "601,合成,20240231", "601,合成,1", "601,合成", "601,,", "401," + "あ" * 200 + "A,1",
])
def test_omitted_notices_still_require_structurally_valid_fields(note):
    assert reason(encode([*example(), note])) == "malformed"


@pytest.mark.parametrize("provided", ["30", "31", "99"])
@pytest.mark.parametrize("entered", ["", "20241201", "R061201"])
def test_notices_leave_counts_without_their_contents_or_entry_dates(provided, entered):
    rows = [*example(), "401," + "あ" * 200 + ",1", f"411,非転記,{provided},2", "421,非転記,8", "501,非転記,9",
            f"601,非転記,{entered}"]
    parsed = only(encode(rows))
    rx, = parsed["prescriptions"]
    assert rx["creator_verified"] and parsed["skipped"] == 5
    assert rx["omitted"] == {"401": 1, "411": 1, "421": 1, "501": 1, "601": 1}
    assert "非転記" not in repr(parsed) and "あ" * 200 not in repr(parsed)


@pytest.mark.parametrize("kind,code", [("1", "1012040400000000"), ("2", ""), ("2", "1" * 17), ("3", "1")])
def test_a_prescribing_institution_must_use_a_valid_usage_code_pair(kind, code):
    assert reason(encode([*example()[:9], f"301,1,合成用法,14,日分,1,{kind},{code},1"])) == "malformed"


def test_a_patient_handover_may_omit_the_usage_code():
    rows = [*example(version="JAHISTC08,2")[:9], "301,1,合成用法,14,日分,1,2,,2"]
    parsed = only(encode(rows))
    assert parsed["output_class"] == "2" and parsed["prescriptions"][0]["rps"][0]["usage"]["code"] is None


@pytest.mark.parametrize("change", [
    lambda lines: lines[:7] + ["201,1,合成薬A錠5mg,2,錠,2,690000001,1,,"] + lines[8:],  # 列が 1 つ足りない
    lambda lines: lines[:7] + ["281,1,先に来た補足,1"] + lines[7:],  # 薬品より前の補足
    lambda lines: lines + ["201,1,合成薬D錠,1,錠,2,690000004,1,,,"],  # 離れた同じ RP
    lambda lines: lines + ["311,3,対応の無い補足,1"],
    lambda lines: [lines[0], *oral_rp(1), *lines[1:]],  # 調剤等年月日より前の薬品
    lambda lines: lines[:6] + oral_rp(9) + lines[6:],  # 医師より前の RP（パターン 1）
    lambda lines: lines + ["301,2,二つ目の用法,7,日分,1,1,,1"],
    lambda lines: lines[:12] + ["201,2,合成薬E,1,錠,5,690000005,1,,,"] + lines[12:],  # 種別 5 は表に無い
    lambda lines: lines[:-1] + ["301,2,【分３ 毎食後服用】,7,日分,8,1,,1"],  # 剤形 8 は別表 4 に無い
    lambda lines: lines + [techo_patient_again()],
    lambda lines: lines + ["911,12345678901234,1,1"] + ["501,合成,1"],  # 最後でない分割制御
])
def test_unattributable_or_malformed_records_are_refused(change):
    assert reason(encode(change(example()))) in ("malformed", "split")


def techo_patient_again():
    return example()[1]


def test_an_undecodable_byte_is_refused_without_echoing_it():
    raw = encode(example())[:-2] + b"\x81\r\n"
    assert reason(raw) == "encoding"


def test_a_control_character_or_blank_line_inside_is_refused():
    assert reason(encode([*example()[:3], "", *example()[3:]])) == "malformed"
    assert reason(encode([*example()[:-1], example()[-1] + "\x00"])) == "malformed"


def test_part_and_line_limits_are_inclusive():
    lines = ["JAHISTC08,1", "5,R061201,1"]
    while len(encode(lines)) + 1008 + 8 <= techo.MAX_PART_BYTES:
        lines.append("501," + "x" * 1000 + ",1")
    lines.append("501," + "x" * (techo.MAX_PART_BYTES - len(encode(lines)) - len("501,,1\r\n")) + ",1")
    fits = encode(lines)
    assert len(fits) == techo.MAX_PART_BYTES
    techo.read_part(fits.replace(b"x", b"", 1))
    techo.read_part(fits)
    with pytest.raises(techo.TechoError, match="^too_large$"):
        techo.read_part(fits + b"x")
    line = "501," + "x" * (techo.MAX_LINE_BYTES - len("501,,1")) + ",1"
    assert len(line) == techo.MAX_LINE_BYTES
    techo.read_part(encode(["JAHISTC08,1", "5,R061201,1", line.replace("x", "", 1)]))
    techo.read_part(encode(["JAHISTC08,1", "5,R061201,1", line]))
    with pytest.raises(techo.TechoError, match="^too_large$"):
        techo.read_part(encode(["JAHISTC08,1", "5,R061201,1", line + "x"]))


def test_too_many_parts_in_one_set_are_refused():
    with pytest.raises(techo.TechoError, match="^too_large$"):
        techo.read_part(encode([*example(), f"911,12345678901234,{techo.MAX_PARTS + 1},1"]))
    for count in (63, 64):
        techo.read_part(encode([*example(), f"911,12345678901234,{count},1"]))


@pytest.mark.parametrize("delta", [-1, 0, 1])
@pytest.mark.parametrize("limit", ["bytes", "lines"])
def test_911_applies_document_limits_after_removing_911_and_duplicate_headers(limit, delta):
    rows = example()
    if limit == "bytes":
        # 合成の全角文字は CP932 で 2 バイト。旧キー用の UTF-8 の長さで上限を判定しない。
        size = 128 * 1024 + delta
        while size - len(encode(rows)) > 1900:
            rows.append("998," + "合" * 750)
        rows.append("998," + "x" * (size - len(encode(rows)) - len("998,\r\n")))
        assert len(encode(rows)) == size
        chunk = 4
    else:
        rows.extend(["998,x"] * (2000 + delta - len(rows)))
        assert len(rows) == 2000 + delta
        chunk = 125
    parts = [rows[i:i + chunk] for i in range(1, len(rows), chunk)]
    raw = [encode([rows[0], *part, f"911,99999999999999,{len(parts)},{i}"]) for i, part in enumerate(parts, 1)]
    result, parsed = read(*reversed(raw))
    assert result["rejected"] == result["rejected_too_large"] == int(delta > 0)
    assert result["rejected_ids"] == result["rejected_digests"] == [] and not result["missing"]
    assert len(parsed) == int(delta <= 0)


def test_the_loose_layer_counts_records_even_when_the_columns_do_not_match():
    head, shape = techo.records(encode([*example(), "201,1,列の足りない行", "合成"]))
    assert head == "JAHISTC08,1"
    assert shape[0] == ("1", 10) and shape[-2] == ("201", 2) and shape[-1] == ("?", 0)
    assert techo.records(encode(["合成の先頭", "5,R061201,1"]))[0] == "?"


def test_era_boundaries_follow_each_era():
    assert only(encode(example(date="R010501")))["prescriptions"][0]["dispensed_on"] == "2019-05-01"
    assert only(encode(example(date="H310430")))["prescriptions"][0]["dispensed_on"] == "2019-04-30"
    assert reason(encode(example(date="H310501"))) == "malformed"


# 例（techo_testkit.example）の行: 0 版, 1 患者, 2 年月日, 3 調剤した薬局, 4 薬剤師, 5 処方元, 6 医師,
# 7 薬品, 8 薬品補足, 9 用法, 10 用法補足, 11・12 薬品, 13 用法。

@pytest.mark.parametrize("change", [
    lambda lines: [*lines[:3], *lines[4:9], lines[3], *lines[9:]],  # 調剤した薬局が薬の後ろ（表 3-6 の順）
    lambda lines: [*lines[:3], *lines[4:]],  # 調剤した薬局が無い（表 3-8 の必須）
    lambda lines: [*lines[:5], *lines[6:]],  # 薬局が調剤したのに処方元が無い（表 3-8 ※1）
    lambda lines: [*lines[:9], *lines[10:]],  # RP 1 の用法が無い（表 3-8 の必須）
    lambda lines: [*lines[:11], *(line.replace("201,2,", "201,3,").replace("301,2,", "301,3,")
                                   for line in lines[11:])],  # RP 番号が 1 から順でない（3.2.9 (1)）
    lambda lines: [*lines[:3], lines[4], lines[3], *lines[5:]],  # 薬剤師が調剤した薬局より前
    lambda lines: [*lines, "5,R061130,1", PHARMACY, INSTITUTION, *oral_rp(1)],  # パターン 1 なのに医師が無い
    lambda lines: [*lines, "5,R061130,1", PHARMACY, "55,合成 医師,内科,1"],  # 情報提供だけの調剤情報に医師
    lambda lines: [*lines[:6], "55,合成 医師,内科,1", *lines[6:]],  # 薬の無い医師の区切り
    lambda lines: [*lines, "701,合成 薬剤師,,,1", "501,合成,1"],  # かかりつけ薬剤師の後ろに調剤のレコード
    lambda lines: [lines[0], lines[2], lines[1], *lines[3:]],  # 患者情報が調剤情報の後ろ
])
def test_record_order_and_required_records_follow_the_tables(change):
    assert reason(encode(change(example()))) == "malformed"


def test_information_only_dispensing_has_no_prescription():
    lines = [*example(), "5,R061130,1", PHARMACY, "15,合成 薬剤師,,1", "411,合成の提供情報,99,1"]
    parsed = only(encode(lines))
    assert len(parsed["prescriptions"]) == 1 and parsed["dispensing_count"] == 2


@pytest.mark.parametrize("old, new", [
    (",13,4,9000001,", ",99,4,9000001,"),  # 都道府県 99 は別表 2 に無い
    (",13,4,9000001,", ",13,2,9000001,"),  # 点数表 2 は別表 3 に無い
    ("201,1,合成薬A錠5mg,", "201,1,,"),  # 薬品名称は必須
    (",1,,1\r\n311", ",0,,1\r\n311"),  # 用法コード種別 0
    ("15,合成 薬剤師,,1", "15,合成 薬剤師,,"),  # レコード作成者が無い
    ("15,合成 薬剤師,,1", "15,合成 薬剤師,,3"),
    ("1,合成 花子,2,", "1,合成 花子,3,"),  # 性別は 1・2
    (",2,690000001,1,,,", ",2,690000001,1,,3,"),  # 一般名コード種別 3
])
def test_values_outside_the_tables_are_refused(old, new):
    text = "\r\n".join(example()) + "\r\n"
    assert old in text
    assert reason(text.replace(old, new, 1).encode("cp932")) == "malformed"


def test_a_usage_name_over_100_bytes_is_refused():
    assert reason(encode([*example()[:9], "301,1," + "あ" * 51 + ",14,日分,1,1,,1", *example()[10:]])) == "malformed"
    assert only(encode([*example()[:9], "301,1," + "あ" * 50 + ",14,日分,1,1,,1", *example()[10:]]))


def test_a_usage_name_is_required_from_a_pharmacy_except_materials():
    assert reason(encode([*example()[:9], "301,1,,14,日分,1,1,,1", *example()[10:]])) == "malformed"


@pytest.mark.parametrize("char", ["①", "㈱", "髙"])
def test_characters_outside_jis_x_0208_are_refused(char):
    lines = example()
    lines[6] = f"55,合成 医師{char},内科,1"
    assert reason(encode(lines)) == "encoding"


def test_half_width_kana_and_the_replacement_mark_are_read():
    lines = example()
    lines[1] = lines[1].replace("合成 花子", "ｺﾞｳｾｲ ﾊﾅｺ")
    lines[6] = "55,合成 医■,内科,1"
    parsed = only(encode(lines))
    assert parsed["patient"]["name"] == "ｺﾞｳｾｲ ﾊﾅｺ" and parsed["prescriptions"][0]["prescriber"] == "合成 医■"


def test_a_broken_record_number_is_refused_but_an_unknown_one_is_counted():
    assert reason(encode([*example(), "2O1,合成,1"])) == "malformed"
    assert only(encode([*example(), "998,合成,1"]))["unknown"] == 1
