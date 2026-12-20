"""職種横断の文書レンダラ（documents A04, #1102）: 表組みのHTMLと「下書き」の透かし。

`pharmacy_document.py` として薬局で育った共有レンダラを core へ移したもの（A01 の棚卸し §7-3）。
職種固有の概念を持たず、画面内の印刷とHTMLへ同じ行を渡し、下書きを用紙にも明記する。
確定版の表示値は凍結された写しから渡し、このレンダラは現在の設定で再計算しない（呼出側の責務）。
"""
import hashlib
import html
import json


def review_digest(identity, rendered):
    """Bind a review to the document identity, displayed fields and draft watermark."""
    reviewed = json.dumps([identity, rendered["fields"], rendered["watermark"]], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(reviewed.encode()).hexdigest()


def document(title, fields, *, draft, missing="未登録"):
    """Render from text only. Keep the existing standalone HTML for other consumers."""
    watermark = "下書き" if draft else ""
    rows = []
    for label, value in fields:
        text = "" if value is None else str(value)
        rows.append((label, text if text.strip() else missing))
    content = "".join(f'<tr><th scope="row">{html.escape(label)}</th><td>{html.escape(value)}</td></tr>'
                      for label, value in rows)
    name = html.escape(title)
    mark = f'<div class="watermark">{watermark}</div>' if draft else ""
    status = "下書き" if draft else "確定済み"
    rendered = f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{name}（{status}）</title>
<style>
body{{font-family:sans-serif;margin:1rem auto;max-width:48rem;padding:0 1rem;overflow-wrap:anywhere}}
table{{width:100%;border-collapse:collapse;table-layout:fixed}}h1{{font-size:1.4rem}}
th,td{{border:1px solid #888;padding:.5rem;text-align:left;vertical-align:top;white-space:pre-wrap}}
col:first-child{{width:30%}}.watermark{{position:fixed;top:42%;left:25%;font-size:4rem;transform:rotate(-20deg);
color:#ead9d9;z-index:-1}}
@media print{{body{{margin:0;padding:0}}tbody{{orphans:3;widows:3}}.watermark{{color:#111;opacity:.09}}}}
</style></head><body>{mark}<h1>{name}</h1><table>
<colgroup><col><col></colgroup><thead><tr><th colspan="2">{status}</th></tr></thead>
<tbody>{content}</tbody></table></body></html>"""
    return {"title": title, "fields": rows, "watermark": watermark, "html": rendered}
