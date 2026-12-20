"""薬局の書面の互換経路。本体は core の `homecare_document_render`（documents A04, #1102）。

画面内の印刷とHTMLへ同じ行を渡し、下書きを用紙にも明記する共有レンダラは core へ移り、
ここは既存の呼出元のための re-export だけを持つ。新しい利用は core 側を直接 import する。
"""
from homecare_document_render import document  # noqa: F401
