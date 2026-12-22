"""Discord markup escaping shared by renderers.

コアだけで起動する経路（mcs_update・notify_flush）と adapters の両方から
読むため、依存の末端である mcs 側に置く。adapters 側へ移すとコアのみの
起動が adapters を読めずに落ちる。
"""
import re

_MD_KEEP = re.compile(r"(<@[!&]?\w+>|https?://(?:\[[0-9A-Fa-f:.]+\](?!\()|[^\s<>\[\]|`\\]+)(?:[^\s<>\[\]|`\\]|\[[^\s<>\[\]|`\\]*\](?!\())*)")
_MD_INLINE = str.maketrans("*_~|`[]<\\", "＊＿～｜｀［］＜＼")
_MD_LINE = re.compile(r"^([ \t]*)(?:(\d+)\.|([#>+-]))", re.M)
_MD_LEAD = str.maketrans("#>+-", "＃＞＋－")


def escape_md(text: str) -> str:
    """User-authored text as literal Discord text with the same length:
    inline markup (``* _ ~ | ` [ ] < \\`` — no masked link, no tag)
    and the block markers at a line start (``#``/``-#`` headings, ``>``
    quote, ``-``/``+``/``1.`` lists) become fullwidth look-alikes.
    Mentions (``<@…>``) and URLs keep their original characters."""
    text = "".join(part if i % 2 else part.translate(_MD_INLINE)
                   for i, part in enumerate(_MD_KEEP.split(text)))
    return _MD_LINE.sub(
        lambda m: m.group(1) + (f"{m.group(2)}．" if m.group(2)
                                else m.group(3).translate(_MD_LEAD)), text)
