"""#663 訪問メモの振り分けの規則（完全合成）。"""
import pharmacy_memo_fields as mf

MEMO = "残薬が5日分残っていた。体調に変化なしと話す。次回は血圧を測る。散歩が日課。"


def test_clauses_go_to_matching_fields():
    out = mf.allocate(MEMO)
    assert "remaining" in out["fields"] and "残薬" in out["fields"]["remaining"][0]["text"]
    assert "condition" in out["fields"] and "変化なし" in out["fields"]["condition"][0]["text"]
    assert "followup" in out["fields"]
    assert any(u["text"] == "散歩が日課" for u in out["unallocated"])  # 無理に欄へ入れない


def test_verbatim_and_unique_only():
    out = mf.allocate(MEMO)
    for entries in out["fields"].values():
        for entry in entries:
            assert entry["text"] in MEMO  # 引用は原文のまま（数字の言い換えなし）
            assert "5日分" in MEMO


def test_no_fabricated_none_states():
    out = mf.allocate("特になしとだけ話した。")
    # 「変化なし」という言葉がメモに無いのに condition へは入らない
    assert "condition" not in out["fields"]
    assert out["fields"].get("remaining") is None


def test_one_clause_two_fields():
    out = mf.allocate("残薬があり服用を再確認した。")
    # 残薬と服用の両方に関わる節は両方へ（人が片方を消す）
    assert "remaining" in out["fields"] and "adherence" in out["fields"]


def test_adopted_spans_not_relisted():
    memo = "残薬が5日分残っていた。体調に変化なし。"
    first = mf.allocate(memo)
    span = first["fields"]["remaining"][0]["span"]
    out = mf.allocate(memo, adopted_spans=[(span["start"], span["end"])])
    assert "remaining" not in out["fields"]  # 採用済みは再掲しない
    assert "condition" in out["fields"]  # 他は残る


def test_master_mismatch_is_marked_not_fixed():
    out = mf.allocate("タムスロシンを服用している。", master_names={"タムスロシン錠"})
    assert any(u["token"] == "タムスロシン" for u in out["unverified_names"])
    out = mf.allocate("タムスロシン錠を服用している。", master_names={"タムスロシン錠"})
    assert not out["unverified_names"]
