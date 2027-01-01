"""#2080 集約上限の外の範囲付き読取の検証。合成の行だけを使う。"""
import pytest

import rollup_beyond_limit as bl

H = "abcdef0123456789"


def row(n, *, key="pain", fp=None, corrects=None, unresolved=False):
    out = {"key": key, "message_id": n, "fingerprint": fp or f"{n:016x}"[:16].ljust(16, "0"),
           "unresolved": unresolved}
    if corrects:
        out["parent_fingerprint"] = corrects
    return out


def rows(count, **kw):
    # 新しい順（番号の大きい方が新しい）で count 件
    return [row(1000 - i, **kw) for i in range(count)]


def test_pages_cover_99_100_101_and_201_without_loss_or_duplication():
    for count in (99, 100, 101, 201):
        data = rows(count)
        seen, cursor, pages = [], None, 0
        while True:
            page = bl.read_page(data, version="v1", cursor=cursor, limit=50)
            seen.extend(page["items"])
            pages += 1
            cursor = page["continuation"]
            if cursor is None:
                break
            assert pages < 10  # 無制限読込でないこと: 頁は必ず進む
        assert len(seen) == count
        assert len({r["message_id"] for r in seen}) == count  # 二重計上なし


def test_a_cursor_invalidates_when_the_version_changes():
    data = rows(120)
    page = bl.read_page(data, version="v1", limit=50)
    assert page["continuation"] is not None
    with pytest.raises(ValueError, match="cursor_invalidated"):
        bl.read_page(data, version="v2", cursor=page["continuation"], limit=50)
    # 同じ版では続きを読める
    rest = bl.read_page(data, version="v1", cursor=page["continuation"], limit=50)
    assert rest["items"] and rest["range"]["start"] == 50


def test_corrections_supersede_the_antecedent_without_rebinding():
    data = rows(5)
    # 最新の行が3件前の行を訂正する: 先行の行は現行から外れ、訂正数に数える
    data[0] = row(2000, corrects=data[3]["fingerprint"])
    items, dropped = bl.resolve_corrections(data)
    assert dropped == 1
    assert data[3] not in items and data[0] in items
    page = bl.read_page(items, version="v1", limit=50)
    assert len(page["items"]) == 4  # 畳んだ流れを頁で読む


def test_absence_is_provable_only_after_a_complete_scan():
    empty = bl.read_page([], version="v1", limit=50)
    assert empty["complete"] and bl.absence_proof([empty])
    partial = bl.read_page(rows(120), version="v1", limit=50)
    assert not partial["complete"]
    # 走査し切るまで「ない」とは言えない
    assert not bl.absence_proof([partial])
    assert bl.absence_proof([]) is False
    missing = {**empty, "missing": "snapshot_incomplete"}
    assert not bl.absence_proof([missing])


def test_unresolved_visible_and_beyond_are_distinguished():
    state = {"items": [row(1, unresolved=True), row(2)], "total": 150, "truncated": True}
    out = bl.unresolved_in(state)
    assert len(out["visible"]) == 1
    assert out["beyond_possible"]  # 101件目の可能性を否定できない
    complete = {"items": [row(1)], "total": 1, "truncated": False}
    assert not bl.unresolved_in(complete)["beyond_possible"]


def test_key_and_unresolved_filters_scan_through_nonmatching_rows():
    data = rows(10) + [row(500, key="medication", unresolved=True)]
    page = bl.read_page(data, version="v1", limit=5, key="medication")
    assert all(r["key"] == "medication" for r in page["items"])
    flagged = bl.read_page(data, version="v1", limit=5, unresolved_only=True)
    assert all(r["unresolved"] for r in flagged["items"])


def test_page_limits_are_bounded():
    with pytest.raises(ValueError):
        bl.read_page([], version="v1", limit=0)
    with pytest.raises(ValueError):
        bl.read_page([], version="v1", limit=10000)
    with pytest.raises(ValueError):
        bl.make_cursor("", 0)
    assert not bl.valid_cursor({"version": "v1", "position": -1}, "v1")
