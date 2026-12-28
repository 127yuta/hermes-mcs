"""複雑処方追加指示（X06〜X12: 混合・軟膏・散液・注射・混注・持続注射・麻薬PCA）の検証を合成台帳で確認する。"""
from __future__ import annotations

from contextlib import closing

import pytest

from homecare_records import InvalidFields
from homecare_testkit import connect, first_staff, patient, staff
import pharmacy_instructions as instructions
import pharmacy_prescriptions as prescriptions
from rx_testkit import line


@pytest.fixture
def env(tmp_path):
    with closing(connect(tmp_path / "instructions_complex.db")) as db:
        pharmacist = first_staff(db)["staff_id"]
        pid = patient(db, pharmacist, birth_date="1950-04-01")["patient_id"]
        yield {"db": db, "actor": pharmacist, "patient": pid}


def _create_confirmed(db, values, *, actor):
    preview = prescriptions.draft(db, values)
    return prescriptions.create(db, values, actor=actor, expected_digest=preview["digest"])


def _rx(patient_id, lines, *, mixes=(), instructions_list=()):
    return {
        "patient_id": patient_id,
        "issued_on": "2026-12-20",
        "prescription_kind": "regular",
        "institution": "合成中央病院",
        "department": "在宅診療科",
        "lines": lines,
        "prep_groups": [],
        "mixes": list(mixes),
        "instructions": list(instructions_list),
    }


def _qty(amount, unit, basis="product", meaning="preparation"):
    return {"amount": amount, "unit": unit, "basis": basis, "meaning": meaning}


def _inst(kind, targets, value, *, status="confirmed", starts_on=None, ends_on=None, timings=None):
    item = {
        "kind": kind,
        "status": status,
        "origin": {"kind": "manual"},
        "targets": targets,
        "value": value,
    }
    if starts_on is not None:
        item["starts_on"] = starts_on
    if ends_on is not None:
        item["ends_on"] = ends_on
    if timings is not None:
        item["timings"] = timings
    return item


# --- X06 (#1636): mixing -----------------------------------------------------


def test_x06_mixing_components_finish_quantity_and_scopes(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成散A", 1, amount="1", unit="g", days=7, mix_no=1),
        line("合成散B", 1, amount="2", unit="g", days=7, mix_no=1),
        line("合成単剤C", 2, amount="1", unit="g", days=7),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "1:2", "note": ""}]
    items = [
        # 同一RPの2剤混合: 構成薬・配合量・仕上がりが厳密一致
        _inst("mixing", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "mix_scope": "same_rp",
            "components": [
                {"line_no": 1, "order": 1, "quantity": _qty("7", "g"), "ratio": "1", "ratio_basis": "mass"},
                {"line_no": 2, "order": 2, "quantity": _qty("14", "g"), "ratio": "2", "ratio_basis": "mass"},
            ],
            "finish_mode": "each_amount",
            "finish_quantity": _qty("21", "g"),
            "ratio_text": "1:2",
        }),
        # 単一薬の調製は single_agent として偽の2剤にしない
        _inst("mixing", [{"scope": "line", "number": 3}], {
            "method": "at_use",
            "mix_scope": "single_agent",
            "components": [
                {"line_no": 3, "quantity": _qty("7", "g")},
            ],
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, mixes=mixes, instructions_list=items), actor=actor)
    assert created["instructions"] == items


def test_x06_mixing_rejects_sum_mismatch_ratio_conflict_and_cross_rp_split(env):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成散A", 1, amount="1", unit="g", days=7, mix_no=1),
        line("合成散B", 1, amount="2", unit="g", days=7, mix_no=1),
        line("合成散C", 2, amount="1", unit="g", days=7),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    invalid_cases = [
        # 仕上がり量不一致（7g + 14g != 25g）
        [_inst("mixing", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "components": [
                {"line_no": 1, "quantity": _qty("7", "g")},
                {"line_no": 2, "quantity": _qty("14", "g")},
            ],
            "finish_mode": "each_amount",
            "finish_quantity": _qty("25", "g"),
        })],
        # 質量比と容量比の混在
        [_inst("mixing", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "components": [
                {"line_no": 1, "ratio": "1", "ratio_basis": "mass"},
                {"line_no": 2, "ratio": "1", "ratio_basis": "volume"},
            ],
        })],
        # mass 指定に mL 単位の矛盾
        [_inst("mixing", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "components": [
                {"line_no": 1, "quantity": _qty("10", "mL"), "ratio_basis": "mass"},
                {"line_no": 2, "quantity": _qty("10", "mL"), "ratio_basis": "mass"},
            ],
        })],
        # 同一行の重複
        [_inst("mixing", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "components": [
                {"line_no": 1, "quantity": _qty("7", "g")},
                {"line_no": 1, "quantity": _qty("7", "g")},
            ],
        })],
        # explicit_split で別RPを混ぜる
        [_inst("mixing", [{"scope": "line", "number": 1}, {"scope": "line", "number": 3}], {
            "method": "compound",
            "mix_scope": "explicit_split",
            "components": [
                {"line_no": 1, "quantity": _qty("7", "g")},
                {"line_no": 3, "quantity": _qty("7", "g")},
            ],
        })],
        # single_agent に2行を指定
        [_inst("mixing", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "mix_scope": "single_agent",
            "components": [{"line_no": 1, "quantity": _qty("7", "g")}],
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, mixes=mixes, instructions_list=bad))


# --- X07 (#1637): topical_mix ------------------------------------------------


def test_x07_topical_mix_components_base_site_and_containers(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成軟膏A 0.1%", 1, form="3", amount="10", unit="g", total_quantity=10, total_unit="g", mix_no=1),
        line("合成軟膏B 0.05%", 1, form="3", amount="20", unit="g", total_quantity=20, total_unit="g", mix_no=1),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    items = [
        # 合成軟膏A 10g + B 20g = 仕上がり30g を 15g×2容器、左右別部位で記録
        _inst("topical_mix", [{"scope": "mix", "number": 1}], {
            "method": "compound",
            "components": [
                {
                    "line_no": 1,
                    "strength": "0.1%",
                    "quantity": _qty("10", "g"),
                    "tube_size": _qty("5", "g", meaning="container"),
                    "tube_count": 2,
                },
                {"line_no": 2, "strength": "0.05%", "quantity": _qty("20", "g")},
            ],
            "finish_mode": "each_amount",
            "finish_quantity": _qty("30", "g"),
            "site": {"location": "前腕", "laterality": "left", "frequency": "1日2回"},
            "containers": {
                "count": 2,
                "per_container": _qty("15", "g", meaning="container"),
                "kind": "jar",
                "dispensing_changed": False,
            },
        }),
        # 基剤で全量まで（q_s_to_total）＋別部位（右前腕）
        _inst("topical_mix", [{"scope": "line", "number": 1}], {
            "method": "compound",
            "components": [{"line_no": 1, "strength": "0.1%", "quantity": _qty("10", "g")}],
            "base": {"name": "合成白色ワセリン", "mode": "q_s_to_total"},
            "finish_mode": "q_s_to_total",
            "finish_quantity": _qty("30", "g"),
            "site": {"location": "前腕", "laterality": "right", "condition": "発赤部位に薄く塗布"},
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, mixes=mixes, instructions_list=items), actor=actor)
    assert created["instructions"] == items


def test_x07_topical_mix_rejects_container_mismatch_and_unit_confusion(env):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成軟膏A", 1, form="3", amount="10", unit="g", total_quantity=10, total_unit="g", mix_no=1),
        line("合成軟膏B", 1, form="3", amount="20", unit="g", total_quantity=20, total_unit="g", mix_no=1),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    invalid_cases = [
        # 仕上がり30g に対し 15g×3容器=45g の矛盾
        [_inst("topical_mix", [{"scope": "mix", "number": 1}], {
            "components": [
                {"line_no": 1, "quantity": _qty("10", "g")},
                {"line_no": 2, "quantity": _qty("20", "g")},
            ],
            "finish_quantity": _qty("30", "g"),
            "containers": {"count": 3, "per_container": _qty("15", "g", meaning="container")},
        })],
        # 容器の単位（mL）と仕上がりの単位（g）の混同
        [_inst("topical_mix", [{"scope": "mix", "number": 1}], {
            "components": [
                {"line_no": 1, "quantity": _qty("10", "g")},
                {"line_no": 2, "quantity": _qty("20", "g")},
            ],
            "finish_quantity": _qty("30", "g"),
            "containers": {"count": 2, "per_container": _qty("15", "mL", meaning="container")},
        })],
        # チューブ1本量×本数（5g×3=15g）と成分量（10g）の不一致
        [_inst("topical_mix", [{"scope": "line", "number": 1}], {
            "components": [{
                "line_no": 1,
                "quantity": _qty("10", "g"),
                "tube_size": _qty("5", "g", meaning="container"),
                "tube_count": 3,
            }],
        })],
        # q_s_to_total なのに成分合計が仕上がり量を超過
        [_inst("topical_mix", [{"scope": "mix", "number": 1}], {
            "components": [
                {"line_no": 1, "quantity": _qty("20", "g")},
                {"line_no": 2, "quantity": _qty("20", "g")},
            ],
            "base": {"name": "合成基剤", "mode": "q_s_to_total"},
            "finish_mode": "q_s_to_total",
            "finish_quantity": _qty("30", "g"),
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, mixes=mixes, instructions_list=bad))


# --- X08 (#1638): powder_liquid_mix ------------------------------------------


def test_x08_powder_liquid_mix_separates_product_ingredient_excipient_and_packets(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成散剤A 10%", 1, amount="0.3", unit="g", days=3, mix_no=1),
        line("合成散剤B 10%", 1, amount="0.6", unit="g", days=3, mix_no=1),
        line("合成DS C", 2, amount="1", unit="g", days=3),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    items = [
        # 製剤A 0.9g + B 1.8g = 2.7g に賦形 0.3g → 仕上がり 3.0g（6包×0.5g）、原薬量は別項目で保持
        _inst("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
            "dosage_form": "powder",
            "method": "compound",
            "components": [
                {
                    "line_no": 1,
                    "strength": "10%",
                    "product_quantity": _qty("0.9", "g", basis="product", meaning="total"),
                    "ingredient_quantity": _qty("90", "mg", basis="ingredient", meaning="total"),
                },
                {
                    "line_no": 2,
                    "strength": "10%",
                    "product_quantity": _qty("1.8", "g", basis="product", meaning="total"),
                    "ingredient_quantity": _qty("180", "mg", basis="ingredient", meaning="total"),
                },
            ],
            "excipient": {
                "name": "合成乳糖",
                "quantity": _qty("0.3", "g", basis="product", meaning="total"),
                "mode": "added",
            },
            "finish_quantity": _qty("3", "g", basis="product", meaning="total"),
            "packets": {
                "count": 6,
                "per_packet": _qty("0.5", "g", basis="product", meaning="preparation"),
                "packets_per_dose": 1,
                "measure_unit": "包",
            },
        }),
        # ドライシロップの溶解後表記＋不均等分包（均等割を強制しない）
        _inst("powder_liquid_mix", [{"scope": "line", "number": 3}], {
            "dosage_form": "dry_syrup",
            "components": [{
                "line_no": 3,
                "product_quantity": _qty("3", "g", basis="product", meaning="total"),
                "reconstitution": "after",
            }],
            "finish_quantity": _qty("30", "mL", basis="product", meaning="total"),
            "packets": {"count": 6, "uneven": True, "measure_unit": "mL"},
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, mixes=mixes, instructions_list=items), actor=actor)
    assert created["instructions"] == items


@pytest.mark.parametrize("first,second,addition,finish,wrong", [
    (("0.3", "day"), ("0.6", "day"), ("0.3", "total"), ("3", "total"), "1.2"),
    (("3/10", "day"), ("1.8", "total"), ("0.1", "day"), ("3", "total"), "2.99999"),
    (("0.9", "total"), ("1.8", "total"), ("0.3", "total"), ("1", "day"), "3"),
])
def test_x08_powder_checks_daily_and_total_without_rewriting_source(env, first, second, addition, finish, wrong):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [line("合成散剤A", amount="0.3", unit="g", days=3), line("合成散剤B", amount="0.6", unit="g", days=3)]

    def quantity(pair):
        return _qty(pair[0], "g", meaning=pair[1])

    value = {
        "dosage_form": "powder",
        "components": [{"line_no": 1, "product_quantity": quantity(first)},
                       {"line_no": 2, "product_quantity": quantity(second)}],
        "excipient": {"name": "合成乳糖", "mode": "added", "quantity": quantity(addition)},
        "finish_quantity": quantity(finish),
    }
    item = _inst("powder_liquid_mix", [{"scope": "rp", "number": 1}], value)
    bad = {**item, "value": {**value, "finish_quantity": quantity((wrong, finish[1]))}}
    with pytest.raises(InvalidFields) as error:
        prescriptions.draft(db, _rx(pid, lines, instructions_list=[bad]))
    assert error.value.fields == ["instructions.1.finish_quantity"]
    created = _create_confirmed(db, _rx(pid, lines, instructions_list=[item]), actor=actor)
    assert created["instructions"] == [item]


def test_x08_powder_only_checks_comparable_products_and_excludes_separate_packets(env):
    db, pid = env["db"], env["patient"]
    lines = [line("合成散剤A", amount="0.3", unit="g", days=3), line("合成散剤B", amount="0.6", unit="g", days=3)]
    first = {"line_no": 1, "product_quantity": _qty("0.3", "g", meaning="day")}
    second = {"line_no": 2, "product_quantity": _qty("0.6", "g", meaning="day"), "separate_pack": True}
    value = {"dosage_form": "powder", "components": [first, second], "finish_quantity": _qty("0.9", "g", meaning="total")}
    item = _inst("powder_liquid_mix", [{"scope": "rp", "number": 1}], value)
    assert instructions.clean(db, [item], pid, lines, [], []) == [item]
    short = {**value, "finish_quantity": _qty("0.3", "g", meaning="total")}
    fill = {"name": "合成乳糖", "mode": "q_s_to_total", "quantity": short["finish_quantity"]}
    for bad in (short, {**short, "excipient": fill}):
        with pytest.raises(InvalidFields) as error:
            instructions.clean(db, [{**item, "value": bad}], pid, lines, [], [])
        assert error.value.fields == ["instructions.1.finish_quantity"]

    # Keep the actual entry when there is no unambiguous conversion to a full course.
    for source, values, period in (
        ([{**lines[0], "days": None}, lines[1]], short, {}),
        (lines, short, {"starts_on": "2026-12-22"}),
        (lines, {**short, "finish_quantity": _qty("0.3", "g", meaning="preparation")}, {}),
        (lines, {**short, "finish_quantity": _qty("300", "mg", meaning="total")}, {}),
        (lines, {**short, "components": [first, {"line_no": 2,
                 "ingredient_quantity": _qty("60", "mg", basis="ingredient", meaning="day")}]}, {}),
    ):
        entry = {**item, **period, "value": values}
        assert instructions.clean(db, [entry], pid, source, [], []) == [entry]


def test_x08_powder_keeps_an_old_omission_only_on_the_same_unchanged_targets(env):
    from homecare_store import transaction
    import pharmacy_instruction_store

    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [line("合成散剤A", amount="0.3", unit="g", days=3), line("合成散剤B", amount="0.6", unit="g", days=3)]
    value = {"dosage_form": "powder", "components": [
        {"line_no": 1, "product_quantity": _qty("0.3", "g", meaning="day")},
    ]}
    item = _inst("powder_liquid_mix", [{"scope": "rp", "number": 1}], value)
    prior = {"instructions": [item], "lines": lines[:1], "prep_groups": [], "mixes": []}
    with pytest.raises(InvalidFields) as error:
        instructions.clean(db, [item], pid, lines, [], [], before=prior)
    assert error.value.fields == ["instructions.1.components"]
    with pytest.raises(InvalidFields) as error:
        prescriptions.draft(db, _rx(pid, lines, instructions_list=[item]))
    assert error.value.fields == ["instructions.1.components"]

    # Seed one pre-fix edition without relaxing the public write API.
    created = _create_confirmed(db, _rx(pid, lines), actor=actor)
    key = created["prescription_id"]
    with transaction(db):
        pharmacy_instruction_store.append_tx(db, "prescription", key, created["version"], pid, actor, [item])
    preview = prescriptions.draft(db, {"note": "合成補足", "instructions": [item]}, prescription_id=key)
    assert preview["instructions"] == [item]
    for changed in (
        {"instructions": [{**item, "value": {**value, "method": "compound"}}]},
        {"instructions": [item], "lines": [*lines, line("合成散剤C", amount="1", unit="g", days=3)],
         "prep_groups": [], "mixes": []},
    ):
        with pytest.raises(InvalidFields) as error:
            prescriptions.draft(db, changed, prescription_id=key)
        assert error.value.fields == ["instructions.1.components"]


def test_x08_powder_liquid_mix_rejects_basis_confusion_and_double_counting(env):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成散剤A", 1, amount="0.3", unit="g", days=3, mix_no=1),
        line("合成散剤B", 1, amount="0.6", unit="g", days=3, mix_no=1),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    invalid_cases = [
        # product_quantity に ingredient 基準を混入
        [_inst("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
            "dosage_form": "powder",
            "components": [
                {"line_no": 1, "product_quantity": _qty("90", "mg", basis="ingredient", meaning="total")},
            ],
        })],
        # ingredient_quantity に product 基準を混入
        [_inst("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
            "dosage_form": "powder",
            "components": [
                {"line_no": 1, "ingredient_quantity": _qty("0.9", "g", basis="product", meaning="total")},
            ],
        })],
        # 製剤合計(2.7g) + 賦形(0.3g) = 3.0g に対し二重加算した 5.7g を拒否
        [_inst("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
            "dosage_form": "powder",
            "components": [
                {"line_no": 1, "product_quantity": _qty("0.9", "g", basis="product", meaning="total")},
                {"line_no": 2, "product_quantity": _qty("1.8", "g", basis="product", meaning="total")},
            ],
            "excipient": {"name": "合成乳糖", "quantity": _qty("0.3", "g", basis="product", meaning="total")},
            "finish_quantity": _qty("5.7", "g", basis="product", meaning="total"),
        })],
        # 均等分包で 1包量×包数 と仕上がりの不一致（単位 mg と g の暗黙換算も拒否）
        [_inst("powder_liquid_mix", [{"scope": "mix", "number": 1}], {
            "dosage_form": "powder",
            "components": [
                {"line_no": 1, "product_quantity": _qty("0.9", "g", basis="product", meaning="total")},
                {"line_no": 2, "product_quantity": _qty("1.8", "g", basis="product", meaning="total")},
            ],
            "finish_quantity": _qty("2.7", "g", basis="product", meaning="total"),
            "packets": {"count": 9, "per_packet": _qty("300", "mg", basis="product", meaning="preparation")},
        })],
        # 散剤に溶解前後（reconstitution）を指定
        [_inst("powder_liquid_mix", [{"scope": "line", "number": 1}], {
            "dosage_form": "powder",
            "components": [
                {"line_no": 1, "product_quantity": _qty("0.9", "g", basis="product", meaning="total"),
                 "reconstitution": "after"},
            ],
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, mixes=mixes, instructions_list=bad))


# --- X09 (#1639): injection --------------------------------------------------


@pytest.mark.parametrize("kind,fields", [
    ("injection", {"technique": "continuous"}),
    ("continuous_infusion", {"rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"}}),
    ("narcotic_pca", {"narcotic_status": "unknown", "pca_status": "unknown",
                      "delivery_form": {"container": "bag", "recipient": "unknown"},
                      "confirmation": {"status": "unconfirmed"}}),
])
def test_injection_instructions_check_every_target_kind_and_explicit_route(env, kind, fields):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成持続注A", 1, form="5", unit="袋", route="continuous_sc"),
        line("合成持続注B", 2, form="5", unit="袋", route="continuous_iv"),
        line("合成内服", 3, days=3),
        line("合成持続注C", 4, form="5", unit="袋"),
    ]
    for number, error_field in ((2, "route"), (3, "targets"), (4, None)):
        targets = [{"scope": "line", "number": n} for n in (1, number)]
        item = _inst(kind, targets, {"route": "continuous_sc", **fields})
        values = _rx(pid, lines, instructions_list=[item])
        if error_field:
            with pytest.raises(InvalidFields) as error:
                prescriptions.draft(db, values)
            assert error.value.fields == [f"instructions.1.{error_field}"]
        else:
            preview = prescriptions.draft(db, values)
            assert preview["instructions"] == [item]
            assert preview["lines"][3]["route"] == ""


def test_x09_injection_separates_dispensed_units_dose_route_technique_and_interval(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成インスリンペン", 1, form="5", amount="2", unit="本",
             total_quantity=2, total_unit="本", route="subcutaneous"),
        line("合成抗菌薬点滴", 2, form="5", amount="6", unit="袋",
             total_quantity=6, total_unit="袋", route="peripheral_iv_drip"),
    ]
    items = [
        # ペン2本交付（1本300単位=総量600単位）と1回10単位の自己注射を明確に分離
        _inst("injection", [{"scope": "line", "number": 1}], {
            "route": "subcutaneous",
            "technique": "self_injection",
            "device": "pen",
            "administrator": "patient",
            "dispensed_units": {
                "count": 2,
                "unit": "本",
                "per_unit": _qty("300", "単位", basis="potency", meaning="container"),
                "total_quantity": _qty("600", "単位", basis="potency", meaning="total"),
            },
            "dose": _qty("10", "単位", basis="potency", meaning="single"),
            "concentration": {"amount": "100", "unit": "単位/mL"},
            "interval": {"pattern": "daily", "times_per_day": 1, "condition": "血糖値確認後に施用"},
            "site": "腹部",
        }),
        # 末梢点滴静注（8時間おき）
        _inst("injection", [{"scope": "line", "number": 2}], {
            "route": "peripheral_iv_drip",
            "technique": "drip",
            "device": "bag",
            "administrator": "nurse",
            "interval": {"pattern": "every_n_hours", "every": 8},
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, instructions_list=items), actor=actor)
    assert created["instructions"] == items


def test_x09_injection_rejects_non_injection_line_route_conflicts_and_unit_mismatch(env):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成内服錠", 1, form="1", amount="1", unit="錠", days=7),
        line("合成注射液", 2, form="5", amount="1", unit="本", total_quantity=1, total_unit="本"),
    ]
    invalid_cases = [
        # 注射以外の剤形（内服）に注射指示を付与
        [_inst("injection", [{"scope": "line", "number": 1}], {
            "route": "subcutaneous", "technique": "single",
        })],
        # 持続皮下経路に単回手技の矛盾
        [_inst("injection", [{"scope": "line", "number": 2}], {
            "route": "continuous_sc", "technique": "single",
        })],
        # 自己注射に中心静脈経路の矛盾
        [_inst("injection", [{"scope": "line", "number": 2}], {
            "route": "central_venous", "technique": "self_injection",
        })],
        # 持続経路に daily 間隔の矛盾
        [_inst("injection", [{"scope": "line", "number": 2}], {
            "route": "continuous_iv", "technique": "continuous",
            "interval": {"pattern": "daily", "times_per_day": 1},
        })],
        # 交付1本量×本数 != 交付総量
        [_inst("injection", [{"scope": "line", "number": 2}], {
            "route": "subcutaneous", "technique": "single",
            "dispensed_units": {
                "count": 2,
                "unit": "本",
                "per_unit": _qty("3", "mL", meaning="container"),
                "total_quantity": _qty("5", "mL", meaning="total"),
            },
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, instructions_list=bad))


# --- X10 (#1640): injection_mix ----------------------------------------------


def test_x10_injection_mix_bags_diluent_components_and_single_fill(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成主薬原液10mg/mL", 1, form="5", amount="14", unit="本",
             total_quantity=14, total_unit="本", mix_no=1),
        line("合成添加剤", 1, form="5", amount="7", unit="本",
             total_quantity=7, total_unit="本", mix_no=1),
        line("合成単剤注射液", 2, form="5", amount="7", unit="本",
             total_quantity=7, total_unit="本"),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    items = [
        # 混注＋溶媒追加で 1バッグ50mL を 7バッグ調製
        _inst("injection_mix", [{"scope": "mix", "number": 1}], {
            "prep_mode": "admixture",
            "container": "bag",
            "bags": 7,
            "components": [
                {
                    "line_no": 1,
                    "role": "active",
                    "strength": "10mg/mL",
                    "withdraw_volume": _qty("10", "mL"),
                    "ingredient_amount": _qty("100", "mg", basis="ingredient"),
                    "dispensed_units_used": 2,
                },
                {
                    "line_no": 2,
                    "role": "additive",
                    "withdraw_volume": _qty("5", "mL"),
                },
            ],
            "diluent": {
                "name": "合成生理食塩液",
                "volume": _qty("35", "mL"),
                "mode": "added",
            },
            "total_volume": _qty("50", "mL"),
        }),
        # 単剤充填（single_fill）は1行のみで架空薬を要求しない
        _inst("injection_mix", [{"scope": "line", "number": 3}], {
            "prep_mode": "single_fill",
            "container": "syringe",
            "bags": 7,
            "components": [
                {"line_no": 3, "role": "active", "withdraw_volume": _qty("10", "mL")},
            ],
            "total_volume": _qty("10", "mL"),
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, mixes=mixes, instructions_list=items), actor=actor)
    assert created["instructions"] == items


def test_x10_injection_mix_rejects_volume_mismatch_invalid_role_and_double_count(env):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成主薬原液", 1, form="5", amount="1", unit="本", total_quantity=1, total_unit="本", mix_no=1),
        line("合成生食", 1, form="5", amount="1", unit="本", total_quantity=1, total_unit="本", mix_no=1),
    ]
    mixes = [{"mix_no": 1, "rp_no": 1, "ratio_text": "", "note": ""}]
    invalid_cases = [
        # 原液10mL + 溶媒35mL != 最終液量50mL
        [_inst("injection_mix", [{"scope": "mix", "number": 1}], {
            "prep_mode": "dilute_add",
            "bags": 1,
            "components": [{"line_no": 1, "role": "active", "withdraw_volume": _qty("10", "mL")}],
            "diluent": {"name": "合成生食", "volume": _qty("35", "mL"), "mode": "added"},
            "total_volume": _qty("50", "mL"),
        })],
        # single_fill に2成分
        [_inst("injection_mix", [{"scope": "mix", "number": 1}], {
            "prep_mode": "single_fill",
            "bags": 1,
            "components": [
                {"line_no": 1, "role": "active", "withdraw_volume": _qty("5", "mL")},
                {"line_no": 2, "role": "diluent", "withdraw_volume": _qty("5", "mL")},
            ],
        })],
        # admixture に1成分のみ
        [_inst("injection_mix", [{"scope": "line", "number": 1}], {
            "prep_mode": "admixture",
            "bags": 1,
            "components": [{"line_no": 1, "role": "active", "withdraw_volume": _qty("5", "mL")}],
        })],
        # フラッシュ用の行を誤って混注成分に混入
        [_inst("injection_mix", [{"scope": "line", "number": 1}], {
            "prep_mode": "single_fill",
            "bags": 1,
            "components": [{"line_no": 1, "role": "flush", "withdraw_volume": _qty("5", "mL")}],
        })],
        # diluent.line_no と components.line_no の二重計数
        [_inst("injection_mix", [{"scope": "mix", "number": 1}], {
            "prep_mode": "dilute_add",
            "bags": 1,
            "components": [
                {"line_no": 1, "role": "active", "withdraw_volume": _qty("10", "mL")},
                {"line_no": 2, "role": "diluent", "withdraw_volume": _qty("40", "mL")},
            ],
            "diluent": {"name": "合成生食", "line_no": 2, "volume": _qty("40", "mL"), "mode": "added"},
            "total_volume": _qty("50", "mL"),
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, mixes=mixes, instructions_list=bad))


# --- X11 (#1641): continuous_infusion ----------------------------------------


def test_x11_continuous_infusion_exact_checks_and_preserves_leading_zero(env):
    db, actor, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成持続注射液", 1, form="5", amount="1", unit="袋",
             total_quantity=1, total_unit="袋", route="continuous_sc"),
        line("合成持続静注液", 2, form="5", amount="1", unit="袋",
             total_quantity=1, total_unit="袋", route="continuous_iv"),
    ]
    items = [
        # 0.5 mL/hour × 24 hour = 12 mL、濃度 10 mg / 1 mL = 120 mg / 12 mL
        _inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_sc",
            "mode": "continuous",
            "applied_at": "2026-12-20T09:00",
            "change_kind": "initial",
            "target_ingredient": "合成成分X",
            "rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
            "concentration": {
                "numerator_amount": "10",
                "numerator_unit": "mg",
                "denominator_amount": "1",
                "denominator_unit": "mL",
            },
            "total_volume": _qty("12", "mL"),
            "total_drug": _qty("120", "mg", basis="ingredient"),
            "duration": {"amount": "24", "unit": "hour"},
        }),
        # 同一薬でも適用日時が異なる速度変更指示は別項目として併存（自動合算しない）
        _inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_sc",
            "applied_at": "2026-12-21T14:30",
            "change_kind": "rate_change",
            "rate": {"amount": "0.8", "numerator_unit": "mL", "time_unit": "hour"},
        }),
        # 体重基準で根拠体重未記載でも推定補完せずそのまま保持
        _inst("continuous_infusion", [{"scope": "line", "number": 2}], {
            "route": "continuous_iv",
            "applied_at": "2026-12-22T09:00",
            "rate": {"amount": "2", "numerator_unit": "μg", "time_unit": "minute", "per_kg": True},
            "duration": {"amount": "24", "unit": "hour"},
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, instructions_list=items), actor=actor)
    saved = created["instructions"]
    assert saved == items
    assert saved[0]["value"]["rate"]["amount"] == "0.5"


def test_x11_continuous_infusion_forbids_implicit_unit_conversion_and_tenfold_error(env):
    db, pid = env["db"], env["patient"]
    lines = [
        line("合成持続注射液", 1, form="5", amount="1", unit="袋", total_quantity=1, total_unit="袋"),
    ]
    invalid_cases = [
        # 暗黙の時間単位換算禁止: mL/hour と duration=1 day を ×24 して通さない
        [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_sc",
            "rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
            "total_volume": _qty("12", "mL"),
            "duration": {"amount": "1", "unit": "day"},
        })],
        # 暗黙の質量単位換算禁止: mg/hour と total_drug(μg) を ×1000 して通さない
        [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_iv",
            "rate": {"amount": "1", "numerator_unit": "mg", "time_unit": "hour"},
            "total_drug": _qty("24000", "μg", basis="ingredient"),
            "duration": {"amount": "24", "unit": "hour"},
        })],
        # 濃度の単位（mg/mL）と total_drug（μg）の暗黙換算禁止
        [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_sc",
            "rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"},
            "concentration": {
                "numerator_amount": "1",
                "numerator_unit": "mg",
                "denominator_amount": "1",
                "denominator_unit": "mL",
            },
            "total_volume": _qty("10", "mL"),
            "total_drug": _qty("10000", "μg", basis="ingredient"),
        })],
        # 小数点10倍差（5 mL/h × 24 h != 12 mL）を丸めで吸収しない
        [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_sc",
            "rate": {"amount": "5", "numerator_unit": "mL", "time_unit": "hour"},
            "total_volume": _qty("12", "mL"),
            "duration": {"amount": "24", "unit": "hour"},
        })],
        # 日付のみで時刻が欠落した applied_at は拒否（時刻を推定しない）
        [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_sc",
            "applied_at": "2026-12-20",
            "rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
        })],
        # per_kg 未指定なのに weight_kg だけ指定
        [_inst("continuous_infusion", [{"scope": "line", "number": 1}], {
            "route": "continuous_iv",
            "rate": {"amount": "2", "numerator_unit": "μg", "time_unit": "minute", "weight_kg": "50"},
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, instructions_list=bad))


# --- X12 (#1642): narcotic_pca -----------------------------------------------


def test_x12_narcotic_pca_separates_basal_pca_delivery_form_and_pharmacist_confirmation(env):
    db, pharmacist_id, pid = env["db"], env["actor"], env["patient"]
    lines = [
        line("合成麻薬持続注", 1, form="5", amount="1", unit="袋",
             total_quantity=1, total_unit="袋", route="continuous_sc"),
        line("合成麻薬持続注B", 2, form="5", amount="1", unit="袋",
             total_quantity=1, total_unit="袋", route="continuous_iv"),
    ]
    items = [
        # 持続＋PCA、薬液取り出し不可・流量制限確認済みポンプで薬剤師確認成立
        _inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "device_kind": "合成PCAポンプ",
            "applied_at": "2026-12-20T10:00",
            "basal_rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
            "concentration": {
                "numerator_amount": "10",
                "numerator_unit": "mg",
                "denominator_amount": "1",
                "denominator_unit": "mL",
            },
            "pca_status": "enabled",
            "bolus": {"amount": "0.5", "unit": "mL", "basis": "product"},
            "lockout_minutes": 15,
            "hourly_limit": {
                "max_boluses": 4,
                "max_amount": _qty("2", "mL", basis="product", meaning="total"),
                "window_hours": 1,
            },
            "delivery_form": {
                "container": "tamper_evident_pump",
                "recipient": "patient_or_family",
                "tamper_evident_checked": True,
                "flow_lock_checked": True,
            },
            "confirmation": {
                "status": "confirmed",
                "evidence_source": "処方原本・電子添文",
                "evidence_version": "第2版",
                "evidence_date": "2026-12-20",
                "confirmed_by": pharmacist_id,
            },
        }),
        # PCA不明・交付未確認の転記記録は保存できるが薬剤師確認は未成立のまま
        _inst("narcotic_pca", [{"scope": "line", "number": 2}], {
            "narcotic_status": "unknown",
            "route": "continuous_iv",
            "applied_at": "2026-12-20T11:00",
            "pca_status": "unknown",
            "delivery_form": {"container": "ampoule", "recipient": "unknown"},
            "confirmation": {"status": "unconfirmed"},
        }),
        # 看護師持参（患者依頼＋麻薬施用者指示確認済み）は薬剤師確認で成立可能
        _inst("narcotic_pca", [{"scope": "line", "number": 2}], {
            "narcotic_status": "narcotic",
            "route": "continuous_iv",
            "applied_at": "2026-12-20T12:00",
            "device_kind": "合成持続注入器",
            "basal_rate": {"amount": "1", "numerator_unit": "mL", "time_unit": "hour"},
            "concentration": {
                "numerator_amount": "5", "numerator_unit": "mg", "denominator_amount": "1", "denominator_unit": "mL",
            },
            "pca_status": "disabled",
            "delivery_form": {
                "container": "prefilled_syringe",
                "recipient": "nurse_proxy",
                "patient_request_confirmed": True,
                "prescriber_order_confirmed": True,
            },
            "confirmation": {
                "status": "confirmed",
                "evidence_version": "第2版",
                "evidence_date": "2026-12-20",
                "confirmed_by": pharmacist_id,
            },
        }),
    ]
    created = _create_confirmed(db, _rx(pid, lines, instructions_list=items), actor=pharmacist_id)
    saved = created["instructions"]
    assert saved == items
    assert instructions.is_narcotic_pca_confirmed(saved[0]) is True
    assert instructions.is_narcotic_pca_confirmed(saved[1]) is False
    assert instructions.is_narcotic_pca_confirmed(saved[2]) is True


def test_x12_narcotic_pca_rejects_clerk_direct_ampoule_and_pca_contradictions(env):
    db, pharmacist_id, pid = env["db"], env["actor"], env["patient"]
    clerk_id = staff(db, pharmacist_id, name="合成 事務", codes=("core.clerk",))["staff_id"]
    lines = [
        line("合成麻薬持続注", 1, form="5", amount="1", unit="袋", total_quantity=1, total_unit="袋"),
    ]
    confirm_ok = {
        "status": "confirmed",
        "evidence_version": "第2版",
        "evidence_date": "2026-12-20",
        "confirmed_by": pharmacist_id,
    }
    pump_ok = {
        "container": "tamper_evident_pump",
        "recipient": "patient_or_family",
        "tamper_evident_checked": True,
        "flow_lock_checked": True,
    }
    settings = {
        "applied_at": "2026-12-20T09:00",
        "device_kind": "合成ポンプ",
        "basal_rate": {"amount": "0.5", "numerator_unit": "mL", "time_unit": "hour"},
        "concentration": {
            "numerator_amount": "10", "numerator_unit": "mg", "denominator_amount": "1", "denominator_unit": "mL",
        },
    }
    invalid_cases = [
        # 事務職員による薬剤師確認の成立を拒否
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "disabled",
            "delivery_form": pump_ok,
            **settings,
            "confirmation": {**confirm_ok, "confirmed_by": clerk_id},
        })],
        # アンプルの患者・家族への直接交付を通常交付として確認確定させない
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "disabled",
            "delivery_form": {"container": "ampoule", "recipient": "patient_or_family"},
            **settings,
            "confirmation": confirm_ok,
        })],
        # ポンプの取り出し不可・流量制限確認なしで患者家族交付を確定させない
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "disabled",
            "delivery_form": {"container": "tamper_evident_pump", "recipient": "patient_or_family"},
            **settings,
            "confirmation": confirm_ok,
        })],
        # 看護師持参で患者依頼未確認のまま確定させない
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "disabled",
            "delivery_form": {
                "container": "prefilled_syringe",
                "recipient": "nurse_proxy",
                "prescriber_order_confirmed": True,
            },
            **settings,
            "confirmation": confirm_ok,
        })],
        # PCAありなのにロックアウト時間が欠落（0で補完しない）
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "enabled",
            "bolus": {"amount": "0.5", "unit": "mL", "basis": "product"},
            "delivery_form": pump_ok,
        })],
        # PCAなしなのに bolus を指定
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "disabled",
            "bolus": {"amount": "0.5", "unit": "mL", "basis": "product"},
            "delivery_form": pump_ok,
        })],
        # ロックアウト20分で1時間上限5回は物理的に収まらない（(5-1)*20=80 >= 60）
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "enabled",
            "bolus": {"amount": "0.5", "unit": "mL", "basis": "product"},
            "lockout_minutes": 20,
            "hourly_limit": {"max_boluses": 5, "window_hours": 1},
            "delivery_form": pump_ok,
        })],
        # 上限量の単位不一致（bolus=mL に対し max_amount=mg）
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "narcotic",
            "route": "continuous_sc",
            "pca_status": "enabled",
            "bolus": {"amount": "0.5", "unit": "mL", "basis": "product"},
            "lockout_minutes": 15,
            "hourly_limit": {
                "max_boluses": 4,
                "max_amount": _qty("2", "mg", basis="ingredient", meaning="total"),
                "window_hours": 1,
            },
            "delivery_form": pump_ok,
        })],
        # narcotic_status=unknown のまま確認確定を拒否
        [_inst("narcotic_pca", [{"scope": "line", "number": 1}], {
            "narcotic_status": "unknown",
            "route": "continuous_sc",
            "pca_status": "disabled",
            "delivery_form": pump_ok,
            **settings,
            "confirmation": confirm_ok,
        })],
    ]
    for bad in invalid_cases:
        with pytest.raises(InvalidFields):
            prescriptions.draft(db, _rx(pid, lines, instructions_list=bad))
