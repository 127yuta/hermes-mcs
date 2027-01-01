"""職種固有の照合は提供元・対象・実行結果を伴う寄与になる（#2003）。"""
import pytest

import homecare_precheck as check

A = check.Drug("合成薬A錠", ("5mg",), ("1錠",), ("2回",), ("7日",))
MED_TEXT = "合成薬C錠5mgを開始。合成薬A錠は1日3回。"


def run(value, material, kind="document"):
    return check.compare_output(kind, [check.Text("memo", "メモ", value)], material)


def test_no_contribution_never_shows_a_prescription_mismatch():
    """薬局なしの合成構成: 薬剤情報を含む文でも、照合していない処方の不一致表示は0。
    言及そのもの（原文）は維持され、照合の案内も出ない。"""
    material = check.Material(dates=(("訪問", "2026-05-03"),))
    result = run(MED_TEXT, material)
    assert not [i for i in result.issues if i.kind in ("drug", "amount")]
    assert not any("処方" in n or "薬" in n for n in result.notices)


def test_executed_contribution_collates_as_before():
    """照合実行の寄与: 従来どおり不一致を出す（薬局の動作は変わらない）。"""
    material = check.Material(
        drugs=(A,), dates=(("訪問", "2026-05-03"),),
        collation=check.Collation("pharmacy.drug_master", "現在の処方", "executed"))
    result = run(MED_TEXT, material)
    kinds = {i.kind for i in result.issues}
    assert "drug" in kinds  # 合成薬C錠は処方にない


def test_material_with_drugs_but_no_explicit_contribution_still_collates():
    """互換: 処方材料を載せた Material は従来どおり照合済みとして動く。"""
    material = check.Material((A,), (("訪問", "2026-05-03"),))
    result = run(MED_TEXT, material)
    assert any(i.kind == "drug" for i in result.issues)


def test_failed_contribution_never_emits_mismatch_and_returns_to_reconfirmation():
    """材料未取得: 不一致は出さず黙って省略もしない。再確認の案内が残る。"""
    material = check.Material(
        dates=(("訪問", "2026-05-03"),),
        collation=check.Collation("pharmacy.drug_master", "現在の処方", "failed"))
    result = run(MED_TEXT, material)
    assert not [i for i in result.issues if i.kind in ("drug", "amount")]
    assert any("照合できていません" in n and "原文で確認" in n for n in result.notices)


def test_collation_shape_validation():
    with pytest.raises(ValueError):
        check.Collation("", "現在の処方", "executed")
    with pytest.raises(ValueError):
        check.Collation("pharmacy.drug_master", "現在の処方", "unknown")


def test_audio_and_transcript_collation_live_inside_the_pharmacy_module():
    """録音確認の照合（会話の marks）は薬局モジュールの寄与に閉じている:
    共通業務側に職種名を比較する分岐を持たないことを構成で確認する。"""
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2] / "mcs" / "homecare" / "core"
    for path in root.glob("*.py"):
        assert "pharmacy_conversation_terms" not in path.read_text(encoding="utf-8"), path.name
