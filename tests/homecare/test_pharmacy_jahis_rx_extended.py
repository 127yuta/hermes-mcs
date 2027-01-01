"""薬局QR 紙の院外処方箋 R01〜R05（#1621〜#1625）の完全合成テスト。"""
from __future__ import annotations

import json

import pytest

import pharmacy_dosage as dosage
import pharmacy_jahis as jahis
import pharmacy_jahis_rx as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_rp as rp
import pharmacy_rx_products as products
import rx_origin_cases as origin
from test_pharmacy_jahis_rx import HEAD, KNOWN, PATIENT, RP, raw


def _build(rows, *, known=None, patient=PATIENT, mappings=None, candidates=None):
    parsed = paper.parse_rx(raw(rows))
    built = paper.build(parsed, patient, KNOWN if known is None else known, mappings or {}, candidates=candidates)
    return parsed, built


# --- R01 (#1621): 版別検証、52期限・62残薬・63分割・64リフィル・82検証・互換用投影 ---


def test_r01_version_and_legacy_record_rejection():
    # 旧版、手帳レコード番号流用、改定履歴上の 67 を拒否する。
    for bad in (
        ["JAHIS10", *HEAD[1:], *RP],
        ["JAHIS12", *HEAD[1:], *RP],
        [*HEAD, "67,1", *RP],
        [*HEAD, "55,合成医師,内科,1", *RP],
        [*HEAD, *RP, "301,1,合成用法,8,日分,1,1,,1"],
        [*HEAD, *RP, "311,1,一包化,1"],
        [*HEAD, *RP, "911,1,1,1"],
    ):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(bad))


def test_r01_expiry_refill_residual_split_and_82_validation():
    # 52 同日は許可、51 より前は拒否、省略時は None。
    same_day = paper.parse_rx(raw([*HEAD, "52,5081217", *RP]))
    assert same_day["source"]["expires_on"] == "2026-12-17"
    no_expiry = paper.parse_rx(raw([*HEAD, *RP]))
    assert no_expiry["source"]["expires_on"] is None
    with pytest.raises(jahis.JahisError):
        paper.parse_rx(raw([*HEAD, "52,5081216", *RP]))

    # 62 の 1/2、63 の境界、64 の 2/3。
    r1 = paper.parse_rx(raw([*HEAD, "62,1", "64,2", *RP]))
    r2 = paper.parse_rx(raw([*HEAD, "62,2", "64,3", *RP]))
    assert r1["source"]["residual_instruction"] == "inquiry" and r1["source"]["refill_count"] == 2
    assert r2["source"]["residual_instruction"] == "reduce_inform" and r2["source"]["refill_count"] == 3
    for bad_row in ("62,3", "63,1,1", "63,2,0", "63,2,3", "64,1", "64,4"):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw([*HEAD, bad_row, *RP]))

    split_edge = paper.parse_rx(raw([*HEAD, "63,99,99", RP[0], "102,1,8,8", *RP[1:]]))
    assert split_edge["source"]["split"] == {"total": 99, "current": 99}

    # 82: 種別1・数字16桁のみ許可。番号を変えても parsed/source/digest に影響せず出力に含まれない。
    p_none = paper.parse_rx(raw([*HEAD, *RP]))
    p_a = paper.parse_rx(raw([*HEAD, "82,1,1234567890123456", *RP]))
    p_b = paper.parse_rx(raw([*HEAD, "82,1,9876543210987654", *RP]))
    assert p_none == p_a == p_b
    serialized = json.dumps([p_a, paper.build(p_a, PATIENT, KNOWN, {})], ensure_ascii=False)
    assert "1234567890123456" not in serialized
    for bad_82 in ("82,1,123456789012345", "82,1,12345678901234567", "82,2,1234567890123456", "82,1,", "82,,1234567890123456"):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw([*HEAD, bad_82, *RP]))


def test_r01_legacy_projection_keeps_q01_keys_and_distinguishes_52_and_64_in_source():
    cases = origin.cases(raw)
    for name, expected in origin.LEGACY_DIGESTS.items():
        case = cases[name]
        if case.format != "rx":
            continue
        parsed = paper.parse_rx([jahis.piece(d, a) for d, a in case.symbols])
        assert parsed["digest"] == expected

    legacy = paper.parse_rx([jahis.piece(d, a) for d, a in cases["legacy"].symbols])
    expiry = paper.parse_rx([jahis.piece(d, a) for d, a in cases["expiry"].symbols])
    refill = paper.parse_rx([jahis.piece(d, a) for d, a in cases["refill"].symbols])
    assert legacy["digest"] == expiry["digest"] == refill["digest"]
    assert legacy["source"]["expires_on"] == "2026-12-20" and expiry["source"]["expires_on"] == "2026-12-21"
    assert legacy["source"]["refill_count"] == 2 and refill["source"]["refill_count"] == 3
    assert legacy["source"] != expiry["source"] and legacy["source"] != refill["source"]

    # 52 使用期限・64 リフィル・63 分割・62 残薬の実日付・実回数が build() の checks に含まれること（R01）。
    _, built_full = _build([*HEAD, "52,5081224", "62,2", "63,3,1", "64,3", "101,1,1,,42", "102,1,14,42", RP[1], RP[2]])
    full_checks = built_full["drafts"][0]["checks"]
    assert {"kind": "expires_on", "date": "2026-12-24", "read": "2026-12-24"} in full_checks
    assert any(c["kind"] == "refill" and c["count"] == 3 and "3回" in c["read"] for c in full_checks)
    assert any(c["kind"] == "split" and c["total"] == 3 and c["current"] == 1 for c in full_checks)
    assert any(c["kind"] == "residual" and c["instruction"] == "reduce_inform" for c in full_checks)


# --- R02 (#1622): 分割調剤の今回量・外用総量・剤形不明の空欄 ---


def test_r02_split_dispensing_and_structural_errors():
    parsed, built = _build([*HEAD, "63,3,1", "101,1,1,,42", "102,1,14,42", RP[1], RP[2]])
    line, = built["drafts"][0]["record"]["lines"]
    assert line["days"] == 14
    assert parsed["source"]["rps"][0]["split_current"] == 14
    assert parsed["source"]["rps"][0]["split_total"] == 42

    # 総数違い、今回0・総数超、孤立102、RP欠番、一部RPのみ102欠落、231部分欠落を拒否。
    for bad in (
        [*HEAD, "63,3,1", "101,1,1,,42", "102,1,14,40", RP[1], RP[2]],
        [*HEAD, "63,3,1", "101,1,1,,42", "102,1,0,42", RP[1], RP[2]],
        [*HEAD, "63,3,1", "101,1,1,,42", "102,1,43,42", RP[1], RP[2]],
        [*HEAD, "101,1,1,,42", "102,1,14,42", RP[1], RP[2]],
        [*HEAD, "63,3,1", "101,1,1,,42", "102,1,14,42", RP[1], RP[2], "101,2,1,,14", "111,2,1,,合成用法,", "201,2,1,1,1,,合成薬,1,1,錠"],
        [*HEAD, "101,2,1,,8", "111,2,1,,合成用法,", "201,2,1,1,1,,合成薬,1,1,錠"],
        [*HEAD, *RP, "231,1,1,1,,,", "201,1,2,1,1,,合成薬B,1,1,錠"],
    ):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(bad))


def test_r02_topical_total_prn_and_unknown_form_without_split():
    # 外用 10g×2 と 20g×1 はともに 20g。頓服5回は times=5 で per_day にしない。
    _, b_topical = _build([
        *HEAD,
        "101,1,3,,2", "111,1,1,,合成外用,", "201,1,1,1,1,,合成軟膏A,10,1,g",
        "101,2,3,,1", "111,2,1,,合成外用,", "201,2,1,1,1,,合成軟膏B,20,1,g",
        "101,3,2,,5", "111,3,1,,合成頓服,", "201,3,1,1,1,,合成頓服錠,1,1,錠",
    ])
    a, b, prn = b_topical["drafts"][0]["record"]["lines"]
    assert a["dosage"]["amount"] == "20" and b["dosage"]["amount"] == "20"
    assert prn["times"] == 5 and prn["days"] is None and "per_day" not in prn

    # 剤形 9 は分割なしでも剤形・量・日数・回数を未解決にし、元の剤形名と単位を併記する。
    _, b_form9 = _build([*HEAD, "101,1,9,貼付,5", "111,1,1,,合成用法,", "201,1,1,1,1,,合成貼付薬,2,1,枚"])
    item9 = b_form9["drafts"][0]
    line9, = item9["record"]["lines"]
    assert line9["direction"]["form"] == "" and line9["dosage"]["amount"] == ""
    assert line9["days"] is None and line9["times"] is None
    assert {"kind": "form", "rp": 1, "read": "", "name": "貼付"} in item9["checks"]
    assert any(c["kind"] == "amount" and c["line"] == 1 and "2枚" in c["read"] and "貼付" in c["read"]
               for c in item9["checks"])
    # 剤形を選んだだけでは旧値が戻らず、通常検査で amount 必須エラーになる。
    line9["direction"].update(form="3", code="0X0XXXXXXXXX0000")
    line9["usage"] = "合成用法"
    errors = []
    prescriptions._clean_line(line9, errors, "lines.1")
    assert "lines.1.dosage.amount" in errors


# --- R03 (#1623): 211 換算先・係数・力価の検証と表示量の保持 ---


def test_r03_conversion_keeps_display_amount_and_validates_master_unit():
    known = {
        "690000010": {"name": "合成点眼液", "unit": "mL", "form_code": "6", "generic_name": "", "generic": False},
        "610444134": {"name": "合成酵素顆粒", "unit": "g", "form_code": "1", "generic_name": "", "generic": False},
        "621982201": {"name": "合成シート錠", "unit": "シート", "form_code": "1", "generic_name": "", "generic": False},
    }
    # 3容器 × 250mL → 表記量 3容器のまま standard_unit=mL, conversion=250。
    _, built = _build([*HEAD, "101,1,3,,1", "111,1,1,,合成外用,",
                       "201,1,1,1,2,690000010,合成点眼液,3,1,容器", "211,1,1,250"], known=known)
    item = built["drafts"][0]
    line, = item["record"]["lines"]
    assert line["drug_code"] == "690000010" and line["selection_digest"]
    assert line["dosage"]["amount"] == "3" and line["dosage"]["unit"] == "容器"
    assert line["dosage"]["standard_unit"] == "mL" and line["dosage"]["conversion"] == "250"
    assert not any(c["kind"] in ("drug_conflict", "conversion") for c in item["checks"])
    errs = []
    dosage.clean(line["dosage"], form="3", daily_count=None, errors=errs)
    assert not errs and products._unit_error(line, known["690000010"]) is None

    # 外用数量2倍でも表記量は 6容器（3×2）、係数は 250 のまま二重乗算しない。
    _, built2 = _build([*HEAD, "101,1,3,,2", "111,1,1,,合成外用,",
                        "201,1,1,1,2,690000010,合成点眼液,3,1,容器", "211,1,1,250"], known=known)
    line2, = built2["drafts"][0]["record"]["lines"]
    assert line2["dosage"]["amount"] == "6" and line2["dosage"]["conversion"] == "250"

    # 小数5桁 0.66667・下限 0.00001・上限 999999。
    for coef in ("0.66667", "0.00001", "999999"):
        _, b_coef = _build([*HEAD, "101,1,3,,1", "111,1,1,,合成外用,",
                            "201,1,1,1,2,690000010,合成点眼液,1,1,容器", f"211,1,1,{coef}"], known=known)
        assert b_coef["drafts"][0]["record"]["lines"][0]["dosage"]["conversion"] == coef

    for coef in ("0250", "250.0"):
        _, padded = _build([*HEAD, "101,1,3,,1", "111,1,1,,合成外用,",
                            "201,1,1,1,2,690000010,合成点眼液,1,1,容器", f"211,1,1,{coef}"], known=known)
        item, = padded["drafts"]
        assert item["record"]["lines"][0]["dosage"]["conversion"] == "250"
        assert any(c["kind"] == "instruction" and coef in c["read"] for c in item["checks"])

    # 酵素製剤（特殊品目）: g → 20000単位 係数 2 は許可、係数 3 は未解決。
    _, b_enz_ok = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,",
                          "201,1,1,1,2,610444134,合成酵素顆粒,1,1,g", "211,1,1,2"], known=known)
    enz_line = b_enz_ok["drafts"][0]["record"]["lines"][0]
    assert enz_line["dosage"]["standard_unit"] == "20000単位" and enz_line["dosage"]["conversion"] == "2"

    _, b_enz_ng = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,",
                          "201,1,1,1,2,610444134,合成酵素顆粒,1,1,g", "211,1,1,3"], known=known)
    assert b_enz_ng["drafts"][0]["record"]["lines"][0]["dosage"]["conversion"] == ""
    assert any(c["kind"] == "conversion" and c["reason"] == "conversion" for c in b_enz_ng["drafts"][0]["checks"])

    # シート品目は 211 禁止。
    _, b_sheet = _build([*HEAD, "101,1,1,,28", "111,1,1,,合成内服,1",
                         "201,1,1,1,2,621982201,合成シート錠,1,1,錠", "211,1,1,1"], known=known)
    assert b_sheet["drafts"][0]["record"]["lines"][0]["dosage"]["conversion"] == ""
    assert any(c["kind"] == "conversion" for c in b_sheet["drafts"][0]["checks"])


def test_r03_conversion_unresolved_and_structural_errors():
    known = {"690000010": {"name": "合成点眼液", "unit": "mL", "form_code": "6", "generic_name": "", "generic": False}}
    # 同単位変換、ゼロ係数、力価矛盾（数える単位＋力価2）、未収載品目はいずれも未解決（推定値・係数1を入れない）。
    cases = [
        (["201,1,1,1,2,690000010,合成点眼液,3,1,mL", "211,1,1,1"], "same_unit"),
        (["201,1,1,1,2,690000010,合成点眼液,3,1,容器", "211,1,1,0"], "invalid_conversion"),
        (["201,1,1,1,2,690000010,合成点眼液,3,2,容器", "211,1,1,250"], "potency_conflict"),
        (["201,1,1,1,2,690000999,未収載点眼,3,1,容器", "211,1,1,250"], "no_target"),
    ]
    for drug_rows, reason in cases:
        _, built = _build([*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", *drug_rows], known=known)
        line = built["drafts"][0]["record"]["lines"][0]
        assert line["dosage"]["conversion"] == "" and line["dosage"]["standard_unit"] == ""
        assert any(c["kind"] == "conversion" and c["reason"] == reason for c in built["drafts"][0]["checks"])

    # 211 重複、先行 201 なし、別 RP、小数6桁超過はパース拒否。
    for bad in (
        [*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", "201,1,1,1,1,,合成点眼,3,1,容器", "211,1,1,250", "211,1,1,250"],
        [*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", "211,1,1,250", "201,1,1,1,1,,合成点眼,3,1,容器"],
        [*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", "201,1,1,1,1,,合成点眼,3,1,容器", "211,2,1,250"],
        [*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", "201,1,1,1,1,,合成点眼,3,1,容器", "211,1,1,0.666667"],
        [*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", "201,1,1,1,1,,合成点眼,3,1,容器", "211,1,1,.5"],
        [*HEAD, "101,1,3,,1", "111,1,1,,合成外用,", "201,1,1,1,1,,合成点眼,3,1,容器", "211,1,1,２５０"],
    ):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(bad))


# --- R04 (#1624): 221 不均等用量・241 の 1 回量 ---


def test_r04_portions_and_single_dose():
    # 221 正常: 日量2・2回の 1.5 + 0.5（順序保持）および 5項目。portion_codes も record/checks へ引き渡す。
    p2, b2 = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2",
                     "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1.5,0.5,,,,C1,C2,,,"])
    line2 = b2["drafts"][0]["record"]["lines"][0]
    assert line2["dosage"]["portions"] == ["1.5", "0.5"]
    assert p2["source"]["rps"][0]["drugs"][0]["portion_codes"] == ["C1", "C2"]
    assert b2["drafts"][0]["record"]["portion_codes"] == {"1": ["C1", "C2"]}
    assert any(c["kind"] == "portions" and c["line"] == 1 and c.get("portion_codes") == ["C1", "C2"]
               for c in b2["drafts"][0]["checks"])
    errs = []
    dosage.clean(line2["dosage"], form="1", daily_count=2, errors=errs)
    assert not errs

    _, b5 = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,5",
                    "201,1,1,1,1,,合成錠,5,1,錠", "221,1,1,0.5,1,1.5,1,1,,,,,"])
    assert b5["drafts"][0]["record"]["lines"][0]["dosage"]["portions"] == ["0.5", "1", "1.5", "1", "1"]

    _, b_padded = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2",
                          "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1.50,0.50,,,,C1,C2,,,"])
    padded_line = b_padded["drafts"][0]["record"]["lines"][0]
    assert padded_line["dosage"]["amount"] == "2" and padded_line["dosage"]["portions"] == ["1.5", "0.5"]
    assert any(c["kind"] == "portions" and "reason" not in c and c["read"] == "1.50、0.50"
               for c in b_padded["drafts"][0]["checks"])

    # 221 合計矛盾（日量2に 1.5+1.5）は依存欄を未確定にし確定不可。
    _, b_bad = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2",
                       "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1.5,1.5,,,,,,,,"])
    bad_line = b_bad["drafts"][0]["record"]["lines"][0]
    assert bad_line["dosage"]["portions"] == [] and bad_line["dosage"]["amount"] == ""
    assert any(c["kind"] == "portions" and c["reason"] == "sum_mismatch" for c in b_bad["drafts"][0]["checks"])
    errs = []
    dosage.clean(bad_line["dosage"], form="1", daily_count=2, errors=errs)
    assert "dosage.amount" in errs

    for form, reason in (("1", "sum_mismatch"), ("3", "form")):
        _, conflict = _build([*HEAD, f"101,1,{form},,1", "111,1,1,,合成用法,2",
                              "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1.50,1.50,,,,,,,,"])
        item, = conflict["drafts"]
        dose = item["record"]["lines"][0]["dosage"]
        assert not dose["amount"] and not dose["portions"]
        assert any(c["kind"] == "portions" and c["reason"] == reason for c in item["checks"])

    for form in ("9", "4", "2", "3"):
        _, uncertain = _build([*HEAD, f"101,1,{form},,1", "111,1,1,,合成用法,2",
                               "201,1,1,1,1,,合成錠,2,1,錠", "241,1,1,1,2"])
        item, = uncertain["drafts"]
        assert not item["record"]["lines"][0]["dosage"]["single"]
        assert any(c["kind"] == "single" and c["reason"] == "form" for c in item["checks"])

    # 241 正常: 分数 1/2×2=1, 2/3×3=2、111省略・241省略、文字のみは未解決。
    _, b_half = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2",
                        "201,1,1,1,1,,合成錠,1,1,錠", "241,1,1,1/2,"])
    assert b_half["drafts"][0]["record"]["lines"][0]["dosage"]["single"] == "1/2"

    _, b_third = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,",
                         "201,1,1,1,1,,合成錠,2,1,錠", "241,1,1,2/3,3"])
    line_third = b_third["drafts"][0]["record"]["lines"][0]
    assert line_third["dosage"]["single"] == "2/3" and line_third["per_day"] == 3
    errs = []
    dosage.clean(line_third["dosage"], form="1", daily_count=3, errors=errs)
    assert not errs

    _, b_text = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2",
                        "201,1,1,1,1,,合成錠,1,1,錠", "241,1,1,半錠,2"])
    assert b_text["drafts"][0]["record"]["lines"][0]["dosage"]["single"] == ""
    assert any(c["kind"] == "single" and c["read"] == "半錠" and c["reason"] == "unparsed"
               for c in b_text["drafts"][0]["checks"])

    _, b_width = _build([*HEAD, "101,1,1,,7", "111,1,1,,合成内服,3",
                         "201,1,1,1,1,,合成錠,3,1,錠", "241,1,1,１．０,3"])
    assert b_width["drafts"][0]["record"]["lines"][0]["dosage"]["single"] == ""
    assert any(c["kind"] == "single" and c["read"] == "１．０" and c["reason"] == "unparsed"
               for c in b_width["drafts"][0]["checks"])

    # 表3-43の文字列は資料全体を拒否せず、原文を保って明示的な入力を求める。
    for text in (".5", "1.", "1/2/3", "１．２．３"):
        _, result = _build([*HEAD, *RP, f"241,1,1,{text},2"])
        draft, = result["drafts"]
        assert draft["record"]["lines"][0]["dosage"]["single"] == ""
        assert any(c["kind"] == "single" and c["read"] == text and c["reason"] == "unparsed"
                   for c in draft["checks"])

    # 構造破損・併記・近似値・ゼロ分母・回数不一致を拒否。
    for bad in (
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,2,,,,,,,,,"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1,,1,,,,,,,"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,2,0,,,,,,,,"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1,1,,,,,,C3,,"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,3", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1,1,,,,,,,,"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1,1,,,,,,,,", "241,1,1,1,2"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,3", "201,1,1,1,1,,合成錠,2,1,錠", "241,1,1,0.66667,3"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,1,1,錠", "241,1,1,1/0,2"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,", "201,1,1,1,1,,合成錠,1,1,錠", "241,1,1,0.5,"],
        [*HEAD, *RP, "241,1,1,1,2", "241,1,1,1,2"],
        [*HEAD, "101,1,1,,7", "111,1,1,,合成内服,2", "201,1,1,1,1,,合成錠,2,1,錠", "221,1,1,1,1,,,,全角＠,,,,"],
    ):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(bad))


# --- R05 (#1625): 81・181・281 の調剤方法範囲と変更制限 ---


def test_r05_prep_scopes_are_not_merged_and_81_does_not_expand_across_multiple_rps():
    # 81 全体備考だけでは複数内服 RP へ自動拡大しない。
    _, b_ambig = _build([
        *HEAD, "81,1,1,全体の一包化指示",
        "101,1,1,,7", "111,1,1,,合成内服A,", "201,1,1,1,1,,合成錠A,1,1,錠",
        "101,2,1,,7", "111,2,1,,合成内服B,", "201,2,1,1,1,,合成錠B,1,1,錠",
    ])
    assert "prep_groups" not in b_ambig["drafts"][0]["record"]
    prep_checks = [c for c in b_ambig["drafts"][0]["checks"]
                   if c["kind"] == "prep" and c["prep_kind"] == "one_pack" and c["reason"] == "ambiguous_scope"]
    assert len(prep_checks) == 1 and "一包化" in prep_checks[0].get("read", "")
    assert "全体の一包化指示" not in json.dumps(b_ambig, ensure_ascii=False)

    # 同じ種類でも別 RP の 181・別薬品の 281 は別群を維持する。
    _, b_sep = _build([
        *HEAD,
        "101,1,1,,7", "111,1,1,,合成内服A,", "181,1,1,2,一包化,,",
        "201,1,1,1,1,,合成錠A,1,1,錠", "281,1,1,1,2,粉砕,",
        "201,1,2,1,1,,合成錠B,1,1,錠", "281,1,2,1,2,粉砕,",
        "101,2,1,,7", "111,2,1,,合成内服B,", "181,2,1,2,一包化,,",
        "201,2,1,1,1,,合成錠C,1,1,錠",
    ])
    groups = b_sep["drafts"][0]["record"]["prep_groups"]
    assert [(g["kind"], g["positions"]) for g in groups] == [
        ("one_pack", [1, 2]),
        ("one_pack", [3]),
        ("crush", [1]),
        ("crush", [2]),
    ]
    # 通常の rp 検査を通ることを確認。
    bad = []
    cleaned_groups, _ = rp.clean_prep(groups, [], [
        {"rp_no": 1, "one_pack": False, "pack_exclusion": "", "mix_no": None},
        {"rp_no": 1, "one_pack": False, "pack_exclusion": "", "mix_no": None},
        {"rp_no": 2, "one_pack": False, "pack_exclusion": "", "mix_no": None},
    ], bad)
    assert not bad and len(cleaned_groups) == 4


def test_r05_supplement_codes_are_limited_to_type_x():
    rp_rows = ["101,1,1,,7", "111,1,1,,合成内服,3", "201,1,1,1,1,,合成錠,3,1,錠"]
    paper.parse_rx(raw([*HEAD, rp_rows[0], rp_rows[1], "181,1,100,1,漸減,,", rp_rows[2]]))
    for rows in (
        [*HEAD, rp_rows[0], rp_rows[1], "181,1,1,8,隔日,全角＠,", rp_rows[2]],
        [*HEAD, rp_rows[0], rp_rows[1], "181,1,1,9,左耳,,あいう", rp_rows[2]],
        [*HEAD, *rp_rows, "281,1,1,1,7,隔日,全角＠"],
    ):
        with pytest.raises(jahis.JahisError):
            paper.parse_rx(raw(rows))


def test_r05_same_code_different_meaning_and_change_restrictions_vs_brand_preference():
    # 種別番号 1/2/3/4 の意味が 81・181・281 で混同されないこと、281 の 3〜6 変更制限と 8 先発希望を区別すること。
    parsed, built = _build([
        *HEAD,
        "81,1,3,分割の自由文",
        "101,1,1,,14", "111,1,1,,合成内服,",
        "181,1,1,1,漸減指示,,",
        "181,1,2,3,隔日指示,,",
        "201,1,1,1,1,,合成錠A,1,1,錠",
        "281,1,1,1,3,後発不可,",
        "281,1,1,2,4,剤形不可,",
        "281,1,1,3,5,含量不可,",
        "281,1,1,4,6,剤形含量不可,",
        "201,1,2,1,1,,合成錠B,1,1,錠",
        "281,1,2,1,8,先発希望,",
        "281,1,2,2,,一包化と書いただけの自由文,",
    ])
    assert "prep_groups" not in built["drafts"][0]["record"]
    rp_src = parsed["source"]["rps"][0]
    assert [(s["kind"], s["label"]) for s in rp_src["usage_supplements"]] == [("1", "漸減"), ("3", "隔日")]
    d1, d2 = rp_src["drugs"]
    assert d1["change_restrictions"] == [
        "generic_prohibited", "form_prohibited", "strength_prohibited", "form_and_strength_prohibited",
    ]
    assert d1["brand_preference"] is False
    assert d2["change_restrictions"] == [] and d2["brand_preference"] is True
    assert "分割の自由文" not in json.dumps([parsed, built], ensure_ascii=False)
