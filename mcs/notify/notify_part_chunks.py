"""通知本文をスレッドの投稿上限に収まる空行のないチャンクへ分ける。"""
from __future__ import annotations

from array import array


THREAD_PART_LIMIT = 1900


def split_body_chunks(text: str, limit: int = THREAD_PART_LIMIT, *,
                      wire_limit: int | None = None, wire_size=None) -> list:
    """Lossless chunks <= limit for the durable thread plan —
    ``"".join(chunks) == text`` holds: lines keep their trailing
    newline and overlong lines hard-wrap, so planned parts reassemble
    byte-exact into the sealed body (the plugin sends these verbatim)."""
    if type(limit) is not int or limit <= 0:
        raise ValueError("chunk_limit_must_be_positive")
    chunks, cur = [], ""
    for seg in text.splitlines(keepends=True):
        start = 0
        while len(seg) - start > limit:
            take = limit - len(cur)
            if take <= 0:
                chunks.append(cur)
                cur = ""
                take = limit
            cur += seg[start:start + take]
            start += take
        seg = seg[start:]
        if cur and len(cur) + len(seg) > limit:
            if len(cur) >= limit // 2:
                chunks.append(cur)
                cur = ""
            else:
                # a short head (header / 📋 summary / stamps / 📄 label) never
                # becomes a post of its own — fill it with the body start
                take = limit - len(cur)
                chunks.append(cur + seg[:take])
                cur, seg = "", seg[take:]
        cur += seg
    if cur:
        chunks.append(cur)
    chunks = _no_blank_chunks(chunks, limit)
    if wire_limit is None:
        return chunks
    if type(wire_limit) is not int or wire_limit <= 0 or not callable(wire_size):
        raise ValueError("invalid_wire_budget")
    # Keep existing character/line boundaries whenever their encoded wire
    # form fits. Subdivide only oversized chunks without cutting an escape
    # entity or source character. Rebalance newly isolated whitespace using
    # the same lossless adjustment as the character-bounded plan.
    bounded = []
    for chunk in chunks:
        start, used = 0, 0
        for end, char in enumerate(chunk):
            size = wire_size(char)
            if type(size) is not int or not 0 < size <= wire_limit:
                raise ValueError("unrepresentable_wire_character")
            if used + size > wire_limit:
                bounded.append(chunk[start:end])
                start, used = end, 0
            used += size
        if start < len(chunk):
            bounded.append(chunk[start:])
    return _no_blank_chunks(bounded, limit, wire_limit=wire_limit, wire_size=wire_size)


def _no_blank_chunks(chunks: list, limit: int, *,
                     wire_limit: int | None = None, wire_size=None) -> list:
    """A whitespace-only chunk would be an empty post (Discord rejects
    it): move its whitespace next to a visible character when possible.
    Otherwise keep the lossless chunks; the manifest holds an unrepresentable
    body rather than dropping source whitespace or sending an empty post."""
    if all(chunk.strip() for chunk in chunks):
        return chunks

    text = "".join(chunks)
    # previous[end] is a valid cut before the last post covering text[:end],
    # or -1 if that prefix cannot be split. The empty prefix is reachable.
    previous = array("q", [0])
    start = used = 0
    visible = -1
    for end, char in enumerate(text, 1):
        if not char.isspace():
            visible = end - 1
        if wire_limit is not None:
            used += wire_size(char)
        # An unreachable or over-budget start can never work at a later end.
        # Both ends advance monotonically, even across long whitespace runs.
        while start < end and (previous[start] < 0 or end - start > limit
                               or (wire_limit is not None and used > wire_limit)):
            if wire_limit is not None:
                used -= wire_size(text[start])
            start += 1
        previous.append(start if start <= visible else -1)
        if start == end:
            return chunks

    end = len(text)
    if previous[end] < 0:
        return chunks
    out = []
    while end:
        start = previous[end]
        out.append(text[start:end])
        end = start
    return out[::-1]
