"""#2089 監査欄の実施者の一括指定の検証。合成の項目だけを使う。"""
import audit_implementer_assign as aa


def item(i, implementer=None, result=None):
    return {"id": f"i{i}", "implementer": implementer, "result": result}


def test_operation_only_for_the_actual_confirmer():
    assert aa.operation_available("職員A", actually_confirms=True) is True
    assert aa.operation_available("職員A", actually_confirms=False) is False
    assert aa.operation_available("", actually_confirms=True) is False
    # 同一者監査が禁止されていて準備者なら置けない
    assert aa.operation_available("職員A", actually_confirms=True,
                                  same_person_prohibited=True, is_preparer=True) is False
    assert aa.operation_available("職員A", actually_confirms=True,
                                  same_person_prohibited=True, is_preparer=False) is True


def test_only_unspecified_items_are_targets_and_existing_assignees_kept():
    items = [item(1), item(2, implementer="職員B"), item(3)]
    assert [t["id"] for t in aa.targets(items)] == ["i1", "i3"]
    out = aa.apply(items, "職員A")
    assert out["items"][1]["implementer"] == "職員B"  # 既指定1人を保持
    assert out["items"][0]["implementer"] == "職員A"
    assert out["changed"] == ["i1", "i3"]


def test_items_with_result_only_are_not_touched():
    items = [item(1, result="done")]  # 結果だけ済で実施者未指定
    out = aa.apply(items, "職員A")
    assert out["changed"] == [] and out["items"][0]["implementer"] is None


def test_revert_restores_only_unchanged_entries_from_this_operation():
    applied = aa.apply([item(1), item(2)], "職員A")
    rows = applied["items"]
    rows[0]["implementer"] = "職員C"  # 適用後に人が修正
    out = aa.revert(rows, applied["changed"], "職員A")
    assert out[0]["implementer"] == "職員C"  # 修正済みは戻さない
    assert out[1]["implementer"] is None     # 未修正だけ戻す


def test_never_sets_final_auditor_and_never_saves_by_operation():
    assert aa.never_auto_final_auditor() is True
    assert aa.no_server_save_on_operation() is True
    assert "result" in aa.inputs_not_touched() and "recheck_time" in aa.inputs_not_touched()
