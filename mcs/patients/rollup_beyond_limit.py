"""集約の表示上限の外を範囲付きで読む契約（#2080）。

患者状態の集約は表示用に職種ごとの上限（既定100）で切るが、「概要にない」は「存在しない」
ではない。上限の外にある未解決・訂正・否定を、公開済みのスナップショットが供給する行の
流れからカーソルつきの頁で引き、取得範囲・続きの有無・未取得理由を返す。無制限読込はせず、
要約からの全件否定はせず、版や範囲が変わったカーソルは無効化する。読取だけで書込みはしない。
"""
from __future__ import annotations

import re

_HASH = re.compile(r"[0-9a-f]{16,64}")
PAGE_DEFAULT = 50
PAGE_MAX = 200


def make_cursor(version, position):
    """頁の続きを示すカーソル。版と読み進めた位置だけを持ち、行の内容は複製しない。"""
    if not isinstance(version, str) or not version or type(position) is not int or position < 0:
        raise ValueError("malformed cursor")
    return {"version": version, "position": position}


def valid_cursor(cursor, version):
    """版の変わったカーソルは無効。範囲の変化は呼出側が範囲の識別を版に含めることで無効になる。"""
    return (isinstance(cursor, dict) and set(cursor) == {"version", "position"}
            and cursor["version"] == version and type(cursor["position"]) is int
            and cursor["position"] >= 0)


def resolve_corrections(rows):
    """訂正・取消の連鎖を畳む。新しい行が parent_fingerprint で指す先行の行は現行から外す。

    入力は新しい順の行の列。戻り値は (現行の行, 訂正で外れた行数)。訂正の連鎖自体は
    各行の corrects/fingerprint の対でたどり、自動で別の事実へ結び替えない。
    """
    superseded = set()
    current = []
    dropped = 0
    for row in rows:
        fp = row.get("fingerprint")
        corrects = row.get("parent_fingerprint") or row.get("corrects")
        if isinstance(corrects, str) and _HASH.fullmatch(corrects):
            superseded.add(corrects)
        if isinstance(fp, str) and fp in superseded:
            dropped += 1
            continue
        current.append(row)
    return current, dropped


def read_page(rows, *, version, cursor=None, limit=PAGE_DEFAULT, key=None, unresolved_only=False):
    """上限の外の行を1頁読む。rows は新しい順の全候補で、訂正の連鎖は ``resolve_corrections``
    で流れ全体に対して先に畳むこと（頁をまたぐ訂正は頁ごとの走査では見えない）。

    返り値:
      items       : この頁の行
      range       : 走査した入力の範囲（start, end）。end は次に読む位置
      continuation: 続きがあればカーソル、なければ None
      complete    : 入力の終端まで走査し切ったか。False の間は「ない」とは言えない
      missing     : 未取得の理由（入力の欠損を呼出側が渡す）。なければ None
    """
    if type(limit) is not int or not 1 <= limit <= PAGE_MAX:
        raise ValueError("malformed page limit")
    if cursor is not None and not valid_cursor(cursor, version):
        raise ValueError("cursor_invalidated")
    start = cursor["position"] if cursor else 0
    items = []
    position = start
    while position < len(rows) and len(items) < limit:
        row = rows[position]
        position += 1
        if key is not None and row.get("key") != key:
            continue
        if unresolved_only and not row.get("unresolved"):
            continue
        items.append(row)
    complete = position >= len(rows)
    continuation = None if complete else make_cursor(version, position)
    return {"items": items, "range": {"start": start, "end": position},
            "continuation": continuation, "complete": complete, "missing": None}


def absence_proof(reads):
    """頁の列から「ない」と言えるか。全頁が complete で missing がなく1件も無ければ真。

    途中の頁が欠ける・入力が未取得・走査が終端へ達していない間は偽で、
    「概要にない」を「問題なし」と読み替えないための判定。"""
    if not reads:
        return False
    return all(read.get("complete") and read.get("missing") is None for read in reads) \
        and not any(read.get("items") for read in reads)


def unresolved_in(state):
    """集約の表示分にある未解決と、上限外の可能性の区別。

    state は集約の1職種分 ``{"items", "total", "truncated"}``。truncated なら表示外に
    行がある可能性を否定できず、「表示にない」を「なし」と読まないための目印を返す。
    """
    if not isinstance(state, dict):
        return {"visible": [], "beyond_possible": False}
    visible = [row for row in state.get("items") or [] if row.get("unresolved")]
    return {"visible": visible, "beyond_possible": bool(state.get("truncated"))}
