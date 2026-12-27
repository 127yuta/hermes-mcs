"""薬局QR 複雑処方統合 X13〜X17（版別差分照合・詳細欄投影・変更要約・紙処方せん抽出・K01〜K16通し試験）。"""
from __future__ import annotations

from copy import deepcopy

import pytest

from homecare_testkit import REGISTRY
import pharmacy_dispensing_comparison as comparison
import pharmacy_instruction_diff as diff_mod
from pharmacy_instruction_fields import FieldValueError
import pharmacy_jahis_rx as paper
import pharmacy_prescriptions as prescriptions
import pharmacy_techo as techo
import rx_origin_cases as origin
from rx_testkit import line
from techo_testkit import INSTITUTION, PATIENT, PHARMACY, encode, oral_rp
import test_pharmacy_dispensing_sources as source_data
from test_pharmacy_jahis_rx import raw


def _qty(amount, unit, basis="product", meaning="preparation"):
    return {"amount": amount, "unit": unit, "basis": basis, "meaning": meaning}


def _inst(kind, targets, value=None, *, status="confirmed", starts_on=None, ends_on=None, timings=None):
    item = {
        "kind": kind,
        "status": status,
        "origin": {"kind": "manual"},
        "targets": targets,
    }
    if value is not None:
        item["value"] = value
    if starts_on is not None:
        item["starts_on"] = starts_on
    if ends_on is not None:
        item["ends_on"] = ends_on
    if timings is not None:
        item["timings"] = timings
    return item


def _confirmed_block(actor_id=1):
    return {
        "status": "confirmed",
        "evidence_source": "合成インタビューフォーム",
        "evidence_version": "2026.12",
        "evidence_date": "2026-12-20",
        "confirmed_by": actor_id,
    }


def _narcotic_pca_value(*, confirmed=True, lockout=15, basal="0.5", bolus_amount="0.5",
                        bolus_unit="mL", bolus_basis="product", rate_time="hour",
                        conc_num="10", conc_unit="mg", applied_at="2026-12-20T09:00"):
    val = {
        "narcotic_status": "narcotic",
        "route": "continuous_sc",
        "device_kind": "合成PCAポンプ",
        "applied_at": applied_at,
        "basal_rate": {"amount": basal, "numerator_unit": "mL", "time_unit": rate_time},
        "concentration": {
            "numerator_amount": conc_num,
            "numerator_unit": conc_unit,
            "denominator_amount": "1",
            "denominator_unit": "mL",
        },
        "pca_status": "enabled",
        "bolus": {"amount": bolus_amount, "unit": bolus_unit, "basis": bolus_basis},
        "lockout_minutes": lockout,
        "delivery_form": {
            "container": "tamper_evident_pump",
            "recipient": "patient_or_family",
            "tamper_evident_checked": True,
            "flow_lock_checked": True,
        },
    }
    val["confirmation"] = _confirmed_block() if confirmed else {"status": "unconfirmed"}
    return val


def _paper_head():
    return [
        "JAHIS11",
        "1,1,1234567,13,合成病院",
        "5,D01,コウセイタロウ,合成太郎",
        "11,P01,合成花子,コウセイハナコ",
        "12,2",
        "13,19500401",
        "22,12345678",
        "23,1111,2222,1,",
        "51,20261220",
    ]


# --- X13 (#1643): 複雑処方と調剤の版別差分照合 --------------------------------


def test_x13_same_total_different_ratio_detects_components_axis():
    a = [_inst("mixing", [{"scope": "mix", "number": 1}], {
        "method": "compound",
        "components": [
            {"line_no": 1, "order": 1, "quantity": _qty("10", "g"), "ratio": "1", "ratio_basis": "mass"},
            {"line_no": 2, "order": 2, "quantity": _qty("10", "g"), "ratio": "1", "ratio_basis": "mass"},
        ],
        "finish_mode": "each_amount",
        "finish_quantity": _qty("20", "g"),
    })]
    b = deepcopy(a)
    b[0]["value"]["components"][0]["quantity"] = _qty("5", "g")
    b[0]["value"]["components"][0]["ratio"] = "1"
    b[0]["value"]["components"][1]["quantity"] = _qty("15", "g")
    b[0]["value"]["components"][1]["ratio"] = "3"

    res = diff_mod.compare_instructions(a, b)
    assert res["status"] == "different"
    assert res["items"][0]["changed_axes"] == ["components"]
    assert res["items"][0]["axes"]["finish_quantity"]["status"] == "same"
    # 確認ダイジェストは配合変更で必ず変化する
    same_res = diff_mod.compare_instructions(a, a)
    assert same_res["status"] == "same"
    assert res["digest"] != same_res["digest"]


def test_x13_forbids_implicit_unit_and_basis_conversions():
    # 1. 製剤量 vs 原薬量（散剤）
    powder_prod = [_inst("powder_liquid_mix", [{"scope": "line", "number": 1}], {
        "dosage_form": "powder",
        "components": [{"line_no": 1, "product_quantity": _qty("1", "g", basis="product", meaning="day")}],
    })]
    powder_ing = [_inst("powder_liquid_mix", [{"scope": "line", "number": 1}], {
        "dosage_form": "powder",
        "components": [{"line_no": 1, "ingredient_quantity": _qty("100", "mg", basis="ingredient", meaning="day")}],
    })]
    res_basis = diff_mod.compare_instructions(powder_prod, powder_ing)
    assert res_basis["status"] == "uncomparable"
    assert res_basis["items"][0]["axes"]["components"]["reason"] == "different_basis"

    # 2. mg vs μg の濃度・時間単位 hour vs day（暗黙換算禁止）
    inf_mg = [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
        "route": "continuous_sc",
        "applied_at": "2026-12-20T09:00",
        "rate": {"amount": "1", "numerator_unit": "mg", "time_unit": "hour"},
        "concentration": {"numerator_amount": "1", "numerator_unit": "mg",
                          "denominator_amount": "1", "denominator_unit": "mL"},
    })]
    inf_ug = [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
        "route": "continuous_sc",
        "applied_at": "2026-12-20T09:00",
        "rate": {"amount": "1000", "numerator_unit": "μg", "time_unit": "hour"},
        "concentration": {"numerator_amount": "1000", "numerator_unit": "μg",
                          "denominator_amount": "1", "denominator_unit": "mL"},
    })]
    res_unit = diff_mod.compare_instructions(inf_mg, inf_ug)
    assert res_unit["status"] == "uncomparable"
    assert res_unit["items"][0]["axes"]["rate"]["reason"] == "different_unit"
    assert res_unit["items"][0]["axes"]["concentration"]["reason"] == "different_unit"

    inf_day = deepcopy(inf_mg)
    inf_day[0]["value"]["rate"] = {"amount": "24", "numerator_unit": "mg", "time_unit": "day"}
    res_time = diff_mod.compare_instructions(inf_mg, inf_day)
    assert res_time["status"] == "uncomparable"
    assert res_time["items"][0]["axes"]["rate"]["reason"] == "different_time_unit"


def test_x13_detects_decimal_10x_timing_site_and_pca_single_axis_diffs():
    # 小数点10倍差
    pca_a = [_inst("narcotic_pca", [{"scope": "line", "number": 1}], _narcotic_pca_value(basal="0.5"))]
    pca_10x = [_inst("narcotic_pca", [{"scope": "line", "number": 1}], _narcotic_pca_value(basal="5"))]
    res_10x = diff_mod.compare_instructions(pca_a, pca_10x)
    assert res_10x["status"] == "different"
    assert res_10x["items"][0]["changed_axes"] == ["basal_rate"]

    # ロックアウト間隔のみ変更
    pca_lock = [_inst("narcotic_pca", [{"scope": "line", "number": 1}], _narcotic_pca_value(lockout=30))]
    res_lock = diff_mod.compare_instructions(pca_a, pca_lock)
    assert res_lock["status"] == "different"
    assert res_lock["items"][0]["changed_axes"] == ["lockout_minutes"]

    # 朝のみ粉砕 vs 夕のみ粉砕
    crush_am = [_inst("processing", [{"scope": "line", "number": 1}],
                      {"method": "crush", "confirmation": _confirmed_block()}, timings=["morning"])]
    crush_pm = [_inst("processing", [{"scope": "line", "number": 1}],
                      {"method": "crush", "confirmation": _confirmed_block()}, timings=["evening"])]
    res_timing = diff_mod.compare_instructions(crush_am, crush_pm)
    assert res_timing["status"] == "different"
    assert res_timing["items"][0]["changed_axes"] == ["timings"]

    # 2部位（左腕・右腕）の同薬外用混合は部位ごとに突き合わせる
    topical_presc = [
        _inst("topical_mix", [{"scope": "rp", "number": 1}], {
            "components": [{"line_no": 1, "quantity": _qty("10", "g")}],
            "site": {"location": "前腕", "laterality": "left"},
        }),
        _inst("topical_mix", [{"scope": "rp", "number": 1}], {
            "components": [{"line_no": 1, "quantity": _qty("20", "g")}],
            "site": {"location": "前腕", "laterality": "right"},
        }),
    ]
    topical_disp = deepcopy(topical_presc)
    topical_disp[1]["value"]["components"][0]["quantity"] = _qty("25", "g")
    res_sites = diff_mod.compare_instructions(topical_presc, topical_disp)
    assert res_sites["status"] == "different"
    assert res_sites["summary"]["same"] == 1
    assert res_sites["summary"]["different"] == 1


def test_x13_never_equates_unconfirmed_or_omitted_items():
    # 未確認の粉砕同士は same にしない
    unconf_crush = [_inst("processing", [{"scope": "line", "number": 1}],
                          {"method": "crush", "confirmation": {"status": "unconfirmed"}})]
    res_crush = diff_mod.compare_instructions(unconf_crush, unconf_crush)
    assert res_crush["status"] == "uncomparable"
    assert res_crush["summary"]["unconfirmed"] == 1

    # 未確認の麻薬PCA同士も same にしない
    unconf_pca = [_inst("narcotic_pca", [{"scope": "line", "number": 1}], _narcotic_pca_value(confirmed=False))]
    res_pca = diff_mod.compare_instructions(unconf_pca, unconf_pca)
    assert res_pca["status"] == "uncomparable"
    assert res_pca["summary"]["unconfirmed"] == 1

    # unknown / omitted 同士も same にしない
    unk = [_inst("packing", [{"scope": "line", "number": 1}], status="unknown")]
    assert diff_mod.compare_instructions(unk, unk)["status"] == "uncomparable"

    # 調剤側未記載は指示解除とみなさず prescribed_only
    presc = [_inst("packing", [{"scope": "line", "number": 1}], {"method": "one_pack"})]
    res_missing = diff_mod.compare_instructions(presc, [])
    assert res_missing["status"] == "uncomparable"
    assert res_missing["summary"]["prescribed_only"] == 1
    assert res_missing["items"][0]["reason"] == "prescribed_only"


def test_x13_line_pairs_mapping_and_ambiguous_rejection():
    presc = [_inst("packing", [{"scope": "line", "number": 1}], {"method": "one_pack"})]
    disp = [_inst("packing", [{"scope": "line", "number": 2}], {"method": "one_pack"})]
    # 1:1 対応を渡せば一致
    mapped = diff_mod.compare_instructions(presc, disp, line_pairs=[{"prescription_position": 1, "source_position": 2}])
    assert mapped["status"] == "same"
    # 1:N の曖昧対応は uncomparable
    amb = diff_mod.compare_instructions(
        presc, disp,
        line_pairs=[
            {"prescription_position": 1, "source_position": 1},
            {"prescription_position": 1, "source_position": 2},
        ],
    )
    assert amb["status"] == "uncomparable"


def test_x13_dispensing_comparison_attaches_instruction_comparison(db, monkeypatch):
    with source_data.synthetic_ledger(db, monkeypatch) as w:
        rx_values = {
            "patient_id": w["patient"],
            "issued_on": origin.ISSUED,
            "lines": [line("合成先発錠５ｍｇ", drug_code="690000011", days=14, usage=origin.USAGE,
                           code="1012040400000000", per_day=2)],
            "instructions": [
                _inst("packing", [{"scope": "line", "number": 1}], {"method": "one_pack"}),
            ],
        }
        rx_preview = prescriptions.draft(w["db"], rx_values)
        rx = prescriptions.create(
            w["db"],
            rx_values,
            actor=w["actor"],
            expected_digest=rx_preview["digest"],
        )
        rows = source_data._book()[:7] + oral_rp(name="合成後発錠５ｍｇ", code="690000012", days=14, usage=origin.USAGE)
        rid = source_data._scan(w, rows)
        before_changes = w["db"].total_changes
        result = comparison.compare(
            w["db"], REGISTRY, w["patient"],
            **w["access"],
            expected_patient_version=1,
            prescription_id=rx["prescription_id"],
            prescription_version=rx["version"],
            read_id=rid,
            store=w["store"],
        )
        assert w["db"].total_changes == before_changes
        ic = result["instruction_comparison"]
        assert ic["status"] == "uncomparable"
        assert ic["summary"]["prescribed_only"] == 1


# --- X14 (#1644): 必要な詳細欄だけを開く投影 -----------------------------------


def test_x14_simple_rx_opens_zero_sections():
    lines = [line("合成通常錠５ｍｇ", 1, amount="1", unit="錠", days=14)]
    proj = diff_mod.required_detail_sections(lines, [])
    assert proj["open_sections"] == []
    assert proj["section_names"] == []
    assert proj["has_complex_details"] is False
    assert proj["unconfirmed_count"] == 0


def test_x14_complex_rx_opens_only_required_sections_and_flags_reconfirm_fields():
    # 60行複合でも必要なセクションだけ開き、前回Doの安定構成は再利用可・危険項目は再確認必須
    lines = [line(f"合成薬{i}錠", 1, amount="1", unit="錠", days=14, one_pack=(i <= 12)) for i in range(1, 61)]
    prev = [
        _inst("packing", [{"scope": "rp", "number": 1}], {"method": "one_pack"}),
        _inst("narcotic_pca", [{"scope": "line", "number": 60}], _narcotic_pca_value(confirmed=True)),
    ]
    curr = deepcopy(prev)
    proj = diff_mod.required_detail_sections(lines, curr, previous_instructions=prev)
    assert proj["section_names"] == ["packing", "narcotic_pca"]
    by_name = {s["section"]: s for s in proj["open_sections"]}
    assert by_name["packing"]["reusable_from_previous"] is True
    assert by_name["packing"]["needs_confirmation"] is False
    assert by_name["narcotic_pca"]["reusable_from_previous"] is False
    assert by_name["narcotic_pca"]["needs_confirmation"] is True
    assert "basal_rate" in by_name["narcotic_pca"]["must_reconfirm_fields"]
    assert "lockout_minutes" in by_name["narcotic_pca"]["must_reconfirm_fields"]
    assert "confirmation" in by_name["narcotic_pca"]["must_reconfirm_fields"]

    # 手帳側に差分がある場合も該当欄を開く
    book = [_inst("processing", [{"scope": "line", "number": 1}],
                  {"method": "crush", "confirmation": {"status": "unconfirmed"}})]
    proj_book = diff_mod.required_detail_sections([line("合成薬1錠", 1)], [], book_instructions=book)
    assert proj_book["section_names"] == ["processing"]
    assert "diff_from_book" in proj_book["open_sections"][0]["reasons"]


# --- X15 (#1645): 調剤ボード・訪問票・報告・薬歴向けの変更サマリ ---------------


def test_x15_unconfirmed_processing_and_pca_block_dispensing_and_mark_all_views():
    before = []
    after = [
        _inst("processing", [{"scope": "line", "number": 1}],
              {"method": "crush", "confirmation": {"status": "unconfirmed"}}),
        _inst("narcotic_pca", [{"scope": "line", "number": 2}], _narcotic_pca_value(confirmed=False)),
    ]
    summary = diff_mod.summarize_instruction_changes(before, after)
    assert summary["has_changes"] is True
    assert summary["has_unconfirmed"] is True
    assert len(summary["unconfirmed_items"]) == 2
    assert summary["dispensing_board"]["blocked_steps"] == ["packaging", "audit", "set"]
    assert summary["dispensing_board"]["requires_recheck"] is True
    assert summary["visit_sheet"]["auto_generated_administration"] is False
    assert summary["report"]["preserves_past_records"] is True
    assert summary["report"]["has_unconfirmed"] is True
    for view_key in ("dispensing_board", "visit_sheet", "report", "drug_timeline"):
        texts = [item["summary"] for item in summary[view_key]["items"]]
        assert all("未確認" in t for t in texts)


def test_x15_confirmed_change_does_not_block_steps_and_reports_changed_axes():
    before = [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
        "route": "continuous_sc",
        "applied_at": "2026-12-20T09:00",
        "rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
    })]
    after = [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
        "route": "continuous_sc",
        "applied_at": "2026-12-20T09:00",
        "rate": {"amount": "0.8", "numerator_unit": "mL", "time_unit": "hour"},
    })]
    summary = diff_mod.summarize_instruction_changes(before, after)
    assert summary["has_changes"] is True
    assert summary["has_unconfirmed"] is False
    assert summary["dispensing_board"]["blocked_steps"] == []
    assert summary["dispensing_board"]["items"][0]["changed_axes"] == ["rate"]
    assert summary["visit_sheet"]["items"][0]["check_required"] is True
    assert summary["drug_timeline"]["has_changes"] is True


# --- X17 (#1647): 紙の院外処方せんからの抽出と手帳との比較 ---------------------


def test_x17_extracts_explicit_paper_records_and_never_fabricates_free_text():
    rows = [
        *_paper_head(),
        "63,3,1",
        "81,1,1,一包化",
        "101,1,1,,14",
        "102,1,7,14",
        "111,1,1,,１日２回朝夕食後,2",
        "181,1,1,3,隔日,,",
        "181,1,2,1,漸減,,",
        "181,1,3,5,麻薬PCA持続0.5mL/hロックアウト15分,,",
        "201,1,1,1,2,690000001,合成薬A錠５ｍｇ,2,1,錠",
        "221,1,1,0.5,1.5,,,,,,,,",
        "281,1,1,1,2,粉砕,",
        "281,1,1,2,3,後発品変更不可,",
        "281,1,1,3,8,先発医薬品患者希望,",
        "101,2,3,,1",
        "102,2,1,1",
        "111,2,1,,１日２回塗布,",
        "181,2,1,6,左前腕,,",
        "181,2,2,5,軟膏1:1混合,,",
        "201,2,1,1,2,690000002,合成軟膏０．１％,10,1,g",
    ]
    parsed = paper.parse_rx(raw(rows))
    extracted = diff_mod.extract_from_paper_rx(parsed)

    assert extracted["digest"] == parsed["digest"]
    # 81 一包化は単一内服RP(rp=1)に限定して確定
    one_packs = [i for i in extracted["instructions"] if i["kind"] == "packing" and i["status"] == "confirmed"]
    assert one_packs and one_packs[0]["targets"] == [{"scope": "rp", "number": 1}]
    # 281 粉砕は該当行のみかつ必ず未確認
    crushes = [i for i in extracted["instructions"] if i["kind"] == "processing"]
    assert len(crushes) == 1
    assert crushes[0]["targets"] == [{"scope": "line", "number": 1}]
    assert crushes[0]["value"]["confirmation"] == {"status": "unconfirmed"}
    # 181 隔日は every_other_day、漸減は steps を捏造せず unknown
    schedules = [i for i in extracted["instructions"] if i["kind"] == "schedule"]
    assert any(s["status"] == "confirmed" and s["value"]["pattern"] == "every_other_day" for s in schedules)
    assert any(s["status"] == "unknown" for s in schedules)
    # 自由文から PCA・持続・軟膏混合を自動確定しない（自動確定 0）
    assert not any(i["kind"] in ("narcotic_pca", "continuous_infusion", "topical_mix", "mixing")
                   for i in extracted["instructions"])
    unresolved_reasons = {(u["kind"], u["reason"]) for u in extracted["unresolved"]}
    assert ("processing", "processing_unconfirmed") in unresolved_reasons
    assert ("schedule", "titration_steps_missing") in unresolved_reasons
    assert ("narcotic_pca", "free_text_requires_review") in unresolved_reasons
    assert ("topical_mix", "free_text_requires_review") in unresolved_reasons
    # 変更制限・分割調剤・部位・221不均等用量が独立保持される
    assert extracted["change_restrictions"] == [{
        "line": 1, "rp_no": 1, "restrictions": ["generic_prohibited"], "brand_preference": True,
    }]
    assert extracted["split_dispensing"]["total"] == 3 and extracted["split_dispensing"]["current"] == 1
    assert extracted["sites"] == [{"rp_no": 2, "text": "左前腕", "site_code": None}]
    assert extracted["dosage_details"][0]["portions"] == ["0.5", "1.5"]


def test_x17_ambiguous_rx_level_81_prep_stays_unknown():
    rows = [
        *_paper_head(),
        "81,1,1,一包化",
        "101,1,1,,7",
        "111,1,1,,１日１回朝食後,1",
        "201,1,1,1,2,690000001,合成薬A錠,1,1,錠",
        "101,2,1,,7",
        "111,2,1,,１日１回夕食後,1",
        "201,2,1,1,2,690000002,合成薬B錠,1,1,錠",
    ]
    parsed = paper.parse_rx(raw(rows))
    extracted = diff_mod.extract_from_paper_rx(parsed)
    assert extracted["instructions"][0]["status"] == "unknown"
    assert extracted["instructions"][0]["targets"] == [{"scope": "prescription"}]
    assert any(u["reason"] == "ambiguous_rx_scope" for u in extracted["unresolved"])


def test_x17_compare_paper_and_book_preserves_paper_and_does_not_fabricate_from_techo():
    paper_rows = [
        *_paper_head(),
        "101,1,1,,7",
        "111,1,1,,１日１回朝食後,1",
        "181,1,1,2,一包化,,",
        "201,1,1,1,2,690000001,合成薬A錠,1,1,錠",
        "281,1,1,1,3,後発品変更不可,",
    ]
    parsed_paper = paper.parse_rx(raw(paper_rows))

    book_rows = [
        "JAHISTC08,1",
        PATIENT,
        "5,20261220,1",
        PHARMACY,
        INSTITUTION,
        "201,1,合成薬A錠,1,錠,2,690000001,1,,,",
        "281,1,一包化・粉砕済み,1",
        "301,1,１日１回朝食後,7,日分,1,1,,1",
        "311,1,PCA0.5mL/h,1",
    ]
    doc, = techo.assemble([techo.read_part(encode(book_rows))])["documents"]
    parsed_book = techo.parse(doc)

    compared = diff_mod.compare_paper_and_book_instructions(parsed_paper, parsed_book)
    assert compared["paper_preserved"] is True
    # 手帳の281/311自由文から確定指示を捏造しないため book_instructions は空、補足は別保持
    assert compared["book_instructions"] == []
    assert len(compared["book_supplements"]) == 2
    assert compared["status"] == "uncomparable"
    assert compared["paper"]["change_restrictions"][0]["restrictions"] == ["generic_prohibited"]


# --- X16 (#1646): K01〜K16 複雑症例 6系統＋複合の通し検証 ---------------------


@pytest.mark.parametrize("family,lines,before,after,expected_status,expect_blocked", [
    (
        "crush_unconfirmed",
        [line("合成徐放錠", 1)],
        [],
        [_inst("processing", [{"scope": "line", "number": 1}],
               {"method": "crush", "confirmation": {"status": "unconfirmed"}})],
        "uncomparable",
        True,
    ),
    (
        "one_pack_and_exclude",
        [line("合成薬A", 1, one_pack=True), line("合成薬B", 1, pack_exclusion="humidity")],
        [_inst("packing", [{"scope": "line", "number": 1}], {"method": "one_pack"})],
        [_inst("packing", [{"scope": "line", "number": 1}], {"method": "separate", "reason": "timing"})],
        "different",
        False,
    ),
    (
        "topical_two_sites",
        [line("合成軟膏A", 1), line("合成軟膏B", 1)],
        [_inst("topical_mix", [{"scope": "rp", "number": 1}], {
            "components": [{"line_no": 1, "quantity": _qty("10", "g")}, {"line_no": 2, "quantity": _qty("10", "g")}],
            "site": {"location": "体幹", "laterality": "bilateral"},
        })],
        [_inst("topical_mix", [{"scope": "rp", "number": 1}], {
            "components": [{"line_no": 1, "quantity": _qty("5", "g")}, {"line_no": 2, "quantity": _qty("15", "g")}],
            "site": {"location": "体幹", "laterality": "bilateral"},
        })],
        "different",
        False,
    ),
    (
        "powder_mix_excipient",
        [line("合成散A", 1)],
        [_inst("powder_liquid_mix", [{"scope": "line", "number": 1}], {
            "dosage_form": "powder",
            "components": [{"line_no": 1, "product_quantity": _qty("1", "g", meaning="day")}],
            "excipient": {"name": "乳糖", "quantity": _qty("0.5", "g", meaning="day"), "mode": "added"},
        })],
        [_inst("powder_liquid_mix", [{"scope": "line", "number": 1}], {
            "dosage_form": "powder",
            "components": [{"line_no": 1, "product_quantity": _qty("1", "g", meaning="day")}],
            "excipient": {"name": "乳糖", "quantity": _qty("1", "g", meaning="day"), "mode": "added"},
        })],
        "different",
        False,
    ),
    (
        "general_injection_device_change",
        [line("合成自己注射", 1, line_kind="injection", route="sc")],
        [_inst("injection", [{"scope": "line", "number": 1}], {
            "route": "sc", "technique": "self_injection", "device": "pen",
            "dose": _qty("10", "単位", basis="potency", meaning="single"),
        })],
        [_inst("injection", [{"scope": "line", "number": 1}], {
            "route": "sc", "technique": "self_injection", "device": "cartridge",
            "dose": _qty("10", "単位", basis="potency", meaning="single"),
        })],
        "different",
        False,
    ),
    (
        "narcotic_pca_and_rescue",
        [line("合成麻薬注", 1, line_kind="injection", route="continuous_sc"), line("合成頓用内服", 2)],
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], _narcotic_pca_value(confirmed=True, lockout=15))],
        [
            _inst("narcotic_pca", [{"scope": "line", "number": 1}], _narcotic_pca_value(confirmed=False, lockout=10)),
            _inst("schedule", [{"scope": "line", "number": 2}], {
                "pattern": "prn_conditional", "condition": "突出痛時", "min_interval_hours": 1,
            }),
        ],
        "different",
        True,
    ),
])
def test_x16_six_families_end_to_end_pipeline(family, lines, before, after, expected_status, expect_blocked):
    diff = diff_mod.compare_instructions(before, after)
    assert diff["status"] == expected_status, family
    sections = diff_mod.required_detail_sections(lines, after, previous_instructions=before)
    assert sections["has_complex_details"] is True
    summary = diff_mod.summarize_instruction_changes(before, after)
    assert bool(summary["dispensing_board"]["blocked_steps"]) is expect_blocked


def test_x13_x17_invalid_inputs_raise_field_value_error():
    with pytest.raises(FieldValueError):
        diff_mod.compare_instructions("bad", [])
    with pytest.raises(FieldValueError):
        diff_mod.required_detail_sections("bad", [])
    with pytest.raises(FieldValueError):
        diff_mod.extract_from_paper_rx({"format": "techo"})
    with pytest.raises(FieldValueError):
        diff_mod.compare_paper_and_book_instructions(123, [])
    with pytest.raises(FieldValueError):
        diff_mod.compare_paper_and_book_instructions([], 123)


# --- 下流モジュール本配線（X02/X03/X05/X07/X09/X11/X12/X13/X14/X15/X17） ------


def test_x02_x13_dispensing_source_stores_attaches_and_compares_instructions(db, monkeypatch):
    import pharmacy_dispensing_sources as disp_sources
    from homecare_store import transaction

    with source_data.synthetic_ledger(db, monkeypatch) as w:
        rx_values = {
            "patient_id": w["patient"],
            "issued_on": origin.ISSUED,
            "lines": [line("合成先発錠５ｍｇ", drug_code="690000011", days=14, usage=origin.USAGE,
                           code="1012040400000000", per_day=2)],
            "instructions": [
                _inst("packing", [{"scope": "line", "number": 1}], {"method": "one_pack"}),
            ],
        }
        rx_preview = prescriptions.draft(w["db"], rx_values)
        rx = prescriptions.create(w["db"], rx_values, actor=w["actor"], expected_digest=rx_preview["digest"])

        rows = source_data._book()[:7] + oral_rp(name="合成後発錠５ｍｇ", code="690000012", days=14, usage=origin.USAGE)
        rid = source_data._scan(w, rows)
        disp_inst = [_inst("packing", [{"scope": "line", "number": 1}], {"method": "separate", "reason": "timing"})]
        with transaction(w["db"]):
            created = disp_sources.create_tx(
                w["db"], REGISTRY, w["patient"], rid,
                **w["access"], expected_patient_version=1, store=w["store"], instructions=disp_inst,
            )
        active = disp_sources.active_for_patient(w["db"], w["patient"], **w["access"])
        assert len(active) == 1 and active[0]["instructions"] == disp_inst
        hist = disp_sources.history(w["db"], w["patient"], created["read_source_id"], **w["access"])
        assert hist["instructions"] == disp_inst

        compared = comparison.compare(
            w["db"], REGISTRY, w["patient"],
            **w["access"], expected_patient_version=1,
            prescription_id=rx["prescription_id"], prescription_version=rx["version"],
            read_source_id=created["read_source_id"], expected_version=1,
        )
        ic = compared["instruction_comparison"]
        assert ic["status"] == "different"
        assert ic["paper_preserved"] is True
        assert ic["items"][0]["changed_axes"] == ["method"]


def test_x03_schedule_instructions_flow_into_expected_and_drug_timeline(db):
    from homecare_testkit import first_staff, patient
    import pharmacy_drug_timeline as drug_timeline
    import pharmacy_expected as expected_mod

    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor, birth_date="1950-04-01")["patient_id"]

    # 1. 隔日で終了日・暦日数なし → 見込み日は推測せず None、年表は mark=unknown(schedule_uncertain)
    uncertain_values = {
        "patient_id": pid,
        "issued_on": "2026-12-01",
        "prescription_kind": "regular",
        "institution": "合成医院",
        "lines": [line("合成隔日薬A", 1, days=7, usage="合成隔日用法")],
        "instructions": [
            _inst("schedule", [{"scope": "line", "number": 1}], {"pattern": "every_other_day"}),
        ],
    }
    p1 = prescriptions.draft(db, uncertain_values)
    prescriptions.create(db, uncertain_values, actor=actor, expected_digest=p1["digest"])
    assert expected_mod.expected_next(db, pid) is None
    tl1 = drug_timeline.timeline(db, pid, start="2026-12-01", end="2026-12-31", today="2026-12-20")
    assert tl1["rows"][0]["items"][0]["mark"] == "unknown"
    assert tl1["rows"][0]["items"][0]["reason"] == "schedule_uncertain"
    assert tl1["rows"][0]["items"][0]["schedules"][0]["pattern"] == "every_other_day"

    # 2. 明示的な適用期間（starts_on〜ends_on）を持つ隔日 → 見込み日は終了日の翌日、年表にも反映
    explicit_values = {
        "patient_id": pid,
        "issued_on": "2026-12-10",
        "prescription_kind": "regular",
        "institution": "合成医院",
        "lines": [line("合成隔日薬A", 1, days=7, usage="合成隔日用法")],
        "instructions": [
            _inst("schedule", [{"scope": "line", "number": 1}],
                  {"pattern": "every_other_day", "start_basis": "specified_date", "calendar_days": 14, "dose_days": 7},
                  starts_on="2026-12-10", ends_on="2026-12-23"),
        ],
    }
    p2 = prescriptions.draft(db, explicit_values)
    prescriptions.create(db, explicit_values, actor=actor, expected_digest=p2["digest"])
    assert expected_mod.expected_next(db, pid) == "2026-12-24"
    tl2 = drug_timeline.timeline(db, pid, start="2026-12-01", end="2026-12-31", today="2026-12-20")
    latest_item = max(tl2["rows"][0]["items"], key=lambda i: i["issued_on"])
    assert latest_item["mark"] == "period" and latest_item["end"] == "2026-12-23"


def test_x05_x12_x14_x15_dispensing_board_blocks_unconfirmed_processing_and_pca(db):
    from types import SimpleNamespace
    from homecare_store import Conflict
    from homecare_testkit import first_staff, patient
    import pharmacy_dispensing as disp

    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor, birth_date="1950-04-01")["patient_id"]
    ctx = SimpleNamespace(actor=actor, allowed=None, registry=REGISTRY)

    unconfirmed_rx = {
        "patient_id": pid,
        "issued_on": "2026-12-20",
        "prescription_kind": "regular",
        "institution": "合成病院",
        "lines": [
            line("合成粉砕錠", 1, days=7),
            line("合成麻薬注", 2, form="5", amount="1", unit="袋", total_quantity=1, total_unit="袋",
                 route="continuous_sc"),
        ],
        "instructions": [
            _inst("processing", [{"scope": "line", "number": 1}],
                  {"method": "crush", "confirmation": {"status": "unconfirmed"}}),
            _inst("narcotic_pca", [{"scope": "line", "number": 2}], _narcotic_pca_value(confirmed=False)),
        ],
    }
    preview = prescriptions.draft(db, unconfirmed_rx)
    rx = prescriptions.create(db, unconfirmed_rx, actor=actor, expected_digest=preview["digest"])

    created = disp.write(db, {"prescription": rx["prescription_id"], "expected_version": rx["version"]},
                         "dispensing.create", ctx)["record"]
    assert len(created["blocked_reasons"]) == 2
    assert {b["reason"] for b in created["blocked_reasons"]} == {"processing_unconfirmed", "narcotic_pca_unconfirmed"}
    assert created["instruction_summary"]["blocked_steps"] == ["packaging", "audit", "set"]
    assert set(created["required_detail_sections"]["section_names"]) >= {"processing", "narcotic_pca"}

    # input 完了 → packaging へ移った後、未確認のままでは packaging 工程進行がサーバー側で拒否される
    step1 = disp.write(db, {"id": created["order_id"], "expected_version": created["version"],
                            "step": "input", "action": "done"}, "dispensing.step", ctx)["record"]
    assert step1["step"] == "packaging"
    with pytest.raises(Conflict, match="unconfirmed_instruction"):
        disp.write(db, {"id": step1["order_id"], "expected_version": step1["version"],
                        "step": "packaging", "action": "done"}, "dispensing.step", ctx)


def test_x15_visit_report_and_records_project_instruction_changes(db):
    from homecare_testkit import first_staff, patient
    import pharmacy_records_reports as rec_rep
    import pharmacy_visit_report as visit_rep

    actor = first_staff(db)["staff_id"]
    pid = patient(db, actor, birth_date="1950-04-01")["patient_id"]
    rx_values = {
        "patient_id": pid,
        "issued_on": "2026-12-20",
        "prescription_kind": "regular",
        "institution": "合成病院",
        "lines": [line("合成粉砕錠", 1, days=7)],
        "instructions": [
            _inst("processing", [{"scope": "line", "number": 1}],
                  {"method": "crush", "confirmation": {"status": "unconfirmed"}}),
        ],
    }
    p = prescriptions.draft(db, rx_values)
    rx = prescriptions.create(db, rx_values, actor=actor, expected_digest=p["digest"])

    inst_ctx = rec_rep.instruction_summary_for_visit(db, pid, "2026-12-21")
    assert inst_ctx is not None
    assert inst_ctx["prescription_id"] == rx["prescription_id"]
    assert inst_ctx["has_unconfirmed"] is True
    assert inst_ctx["report"]["preserves_past_records"] is True

    # 訪問報告書側の根拠内容と処方変更投影にも未確認の複雑指示が載る
    contents = visit_rep.prescription_contents(db, [rx["prescription_id"]])
    assert contents[rx["prescription_id"]][2]["instructions"] == rx["instructions"]
    lines_out = visit_rep._instruction_report_lines(None, rx)
    assert len(lines_out) == 1 and "薬剤師未確認" in lines_out[0] and f"処方#{rx['prescription_id']}" in lines_out[0]


def test_x07_x09_x17_read_draft_wires_paper_extract_and_keeps_book_safe():
    import pharmacy_read_draft as read_draft

    # 紙の院外処方せん: extract_from_paper_rx と required_detail_sections が自動配線される
    rows = [
        *_paper_head(),
        "101,1,1,,14",
        "111,1,1,,１日２回朝夕食後,2",
        "201,1,1,1,2,690000001,合成薬A錠５ｍｇ,2,1,錠",
        "281,1,1,1,2,粉砕,",
        "101,2,5,,1",
        "111,2,1,,持続皮下注射,",
        "181,2,1,5,麻薬PCA持続0.5mL/h,,",
        "201,2,1,1,2,690000002,合成麻薬持続注,1,1,袋",
    ]
    parsed_paper = paper.parse_rx(raw(rows))
    built = paper.build(parsed_paper, {"name": "合成花子", "birth_date": "1950-04-01"}, {}, {})
    draft_item = built["drafts"][0]
    rec = draft_item["record"]
    assert any(i["kind"] == "processing" for i in rec["instruction_drafts"])
    assert not any(i["kind"] == "narcotic_pca" for i in rec["instruction_drafts"])
    assert "processing" in rec["required_detail_sections"]["section_names"]
    assert "injection" in rec["required_detail_sections"]["section_names"]
    assert any(c["kind"] == "instruction_unresolved" and c["reason"] == "processing_unconfirmed"
               for c in draft_item["checks"])
    assert any(c["kind"] == "instruction_unresolved" and c["instruction_kind"] == "narcotic_pca"
               for c in draft_item["checks"])

    # お薬手帳: 自由文補足から確定指示を捏造しない
    book_rows = [
        "JAHISTC08,1",
        PATIENT,
        "5,20261220,1",
        PHARMACY,
        INSTITUTION,
        "201,1,合成薬A錠,1,錠,2,690000001,1,,,",
        "281,1,粉砕・PCA0.5mL/h,1",
        "301,1,１日１回朝食後,7,日分,1,1,,1",
    ]
    doc, = techo.assemble([techo.read_part(encode(book_rows))])["documents"]
    parsed_book = techo.parse(doc)
    book_built = read_draft.build(parsed_book, {"name": "合成 花子", "birth_date": "1955-01-01"},
                                  "1349000001", {}, {})
    assert "instruction_drafts" not in book_built["drafts"][0]["record"]
