"""薬局保管の残薬の受渡し照合（#1953）— 完全合成の一時台帳で固定する。"""
import pytest

import homecare_testkit as kit
import pharmacy_handover as handover
from test_pharmacy_residuals import world, write  # noqa: F401  (world is a fixture)


def _kept(db, actor, pid, name="合成薬A", quantity=6):
    row = write(db, actor, "save", values={"patient_id": pid, "drug_name": name, "quantity": quantity, "unit": "錠"})
    return write(db, actor, "take-back", row, values={
        "taken_at": "2026-12-10T09:00", "taken_by": actor, "taken_quantity": quantity,
        "disposition": "kept_at_office", "disposition_to": "合成 薬局"})


def _confirm(db, pharmacist, pid, row, result="match", **extra):
    return handover.confirm(db, {"patient_id": pid, "item_key": row["item_key"],
                                 "expected_item_version": row["version"], "result": result, **extra},
                            actor=pharmacist, registry=kit.REGISTRY)


def test_match_mismatch_and_unconfirmed_of_three_lines(world):  # noqa: F811
    """受入の中心: 3明細で合致・差異・未照合が各1。数量は持ち帰り時の1回だけ引かれる。"""
    db, actor, pid, _, _, pharmacist = world
    a, b, c = (_kept(db, actor, pid, f"合成薬{x}") for x in "ABC")
    _confirm(db, pharmacist, pid, a)
    _confirm(db, pharmacist, pid, b, result="mismatch", actual_quantity=4, reason="合成 差異")
    rows = handover.unconfirmed(db, [pid])
    keys = {row["item_key"]: row for row in rows}
    assert a["item_key"] not in keys  # 合致は未照合に残らない
    assert b["item_key"] in keys and keys[b["item_key"]]["confirmation"]["result"] == "mismatch"  # 差異は未解決のまま
    assert c["item_key"] in keys and keys[c["item_key"]]["confirmation"] is None
    # 確認は数量を一切更新しない
    after = db.execute("SELECT quantity,taken_quantity FROM pharmacy_residual_items WHERE item_key=?",
                       (b["item_key"],)).fetchone()
    assert after["quantity"] == 6 and after["taken_quantity"] == 6


def test_confirmation_is_append_only_and_carries_who_when_corrects(world):  # noqa: F811
    db, actor, pid, _, _, pharmacist = world
    row = _kept(db, actor, pid)
    first = _confirm(db, pharmacist, pid, row)
    _confirm(db, pharmacist, pid, row, corrects=first["confirmation_id"])
    hist = handover.history(db, row["item_key"])
    assert len(hist) == 2 and hist[1]["corrects"] == first["confirmation_id"]
    with pytest.raises(Exception):
        db.execute("UPDATE pharmacy_handover_confirmations SET result='mismatch' WHERE confirmation_id=?",
                   (first["confirmation_id"],))
    assert hist[0]["confirmed_by"] == pharmacist and hist[0]["item_version"] == row["version"]


def test_source_correction_reopens_the_comparison(world):  # noqa: F811
    """元の明細が訂正されれば版が進み、旧確認を保持したまま未照合へ戻る。"""
    db, actor, pid, _, _, pharmacist = world
    row = _kept(db, actor, pid)
    _confirm(db, pharmacist, pid, row)
    assert not handover.unconfirmed(db, [pid])
    # 持ち帰り後の明細は現行の書込みモデルでは訂正できない（take-back は終端の事実）。
    # 版比較が再照合の契約なので、将来の訂正経路を版の前進として合成する。
    db.execute("UPDATE pharmacy_residual_items SET version=version+1 WHERE item_key=?", (row["item_key"],))
    rows = handover.unconfirmed(db, [pid])
    assert len(rows) == 1 and rows[0]["version"] == row["version"] + 1 and rows[0]["prior"] is not None


def test_returned_disposed_removed_or_untaken_are_never_subjects(world):  # noqa: F811
    db, actor, pid, _, _, pharmacist = world
    kept = _kept(db, actor, pid)
    returned = write(db, actor, "save", values={"patient_id": pid, "drug_name": "合成返納", "quantity": 2, "unit": "錠"})
    returned = write(db, actor, "take-back", returned, values={"taken_at": "2026-12-10T10:00", "taken_by": actor,
                     "taken_quantity": 2, "disposition": "returned_to", "disposition_to": "合成先"})
    untaken = write(db, actor, "save", values={"patient_id": pid, "drug_name": "合成未持帰", "quantity": 3, "unit": "錠"})
    rows = handover.unconfirmed(db, [pid])
    assert [row["item_key"] for row in rows] == [kept["item_key"]]
    for row in (returned, untaken):
        with pytest.raises(Exception, match="invalid_fields"):
            _confirm(db, pharmacist, pid, row)


def test_mismatch_requires_actual_and_reason_match_forbids_them(world):  # noqa: F811
    db, actor, pid, _, _, pharmacist = world
    row = _kept(db, actor, pid)
    with pytest.raises(Exception, match="invalid_fields"):
        _confirm(db, pharmacist, pid, row, result="mismatch", reason="合成 理由なし数量")
    with pytest.raises(Exception, match="invalid_fields"):
        _confirm(db, pharmacist, pid, row, result="mismatch", actual_quantity=4)
    with pytest.raises(Exception, match="invalid_fields"):
        _confirm(db, pharmacist, pid, row, result="mismatch", actual_quantity=6, reason="合成 同数")
    with pytest.raises(Exception, match="invalid_fields"):
        _confirm(db, pharmacist, pid, row, actual_quantity=6)


def test_version_conflict_and_foreign_patient(world):  # noqa: F811
    db, actor, pid, other, _, pharmacist = world
    row = _kept(db, actor, pid)
    with pytest.raises(Exception, match="version_conflict"):
        _confirm(db, pharmacist, pid, {**row, "version": 99})
    with pytest.raises(Exception, match="invalid_fields"):
        handover.confirm(db, {"patient_id": other, "item_key": row["item_key"],
                              "expected_item_version": row["version"], "result": "match"},
                         actor=pharmacist, registry=kit.REGISTRY)
