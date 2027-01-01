"""Split complete source text without loading configuration or transport helpers."""
from __future__ import annotations

import re


def text_chunks(text: str, size: int = 3000) -> list:
    """Split into <=size chunks at line/sentence boundaries, hard-
    splitting only as a last resort. The concatenation of all chunks is
    the original text — full coverage, never head-only processing
    (§12.3, AT-017)."""
    if type(size) is not int or size < 1:
        raise ValueError("chunk_size_must_be_positive_integer")
    if not text:
        return []
    if len(text) <= size:
        return [text]
    out, buf = [], ""
    for seg in re.split(r"(?<=\n)", text):
        if len(buf) + len(seg) <= size:
            buf += seg
            continue
        if buf:
            out.append(buf)
            buf = ""
        start = 0
        while len(seg) - start > size:
            cut = max(seg.rfind("。", start, start + size),
                      seg.rfind("\n", start, start + size)) + 1
            if cut <= start:
                cut = start + size
            out.append(seg[start:cut])
            start = cut
        buf = seg[start:]
    if buf:
        out.append(buf)
    return out
