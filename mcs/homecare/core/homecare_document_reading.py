"""書類の文字から項目を拾い候補にする規則の部分（#662）。

- 拾った項目は候補で、根拠（ページと範囲）を必ず付ける。根拠のない項目は出さない
- 既に台帳にある値と同じなら候補にしない。違う場合は「台帳と違う」として並べる
- 臨床の内容（病名・検査値）は台帳の項目にしない
- 項目は元の文字からそのまま写し、見つからない欄は空にする（推測で埋めない）
- 文字は台帳の側に置き、原本DB の保存先に入れない（#708 と同じ隔離）"""
from __future__ import annotations

import re
import unicodedata

KINDS = {"direction": "指示書", "careplan": "ケアプラン", "contact_list": "担当者の一覧",
         "discharge": "退院時の文書", "other": "その他"}
_KIND_KEYS = {"direction": ("指示書", "訪問看護指示", "療養上の指示"),
              "careplan": ("ケアプラン", "居宅サービス計画", "サービス計画"),
              "contact_list": ("担当者一覧", "サービス担当者", "担当者の一覧"),
              "discharge": ("退院時", "退院サマリー", "退院調整")}
_PHONE = re.compile(r"0\d{1,4}[-ー]?\d{1,4}[-ー]?\d{4}")
_DATE = re.compile(r"(?:\d{4}年\d{1,2}月\d{1,2}日|(?:令和|平成)(?:元|\d{1,2})年\d{1,2}月\d{1,2}日)")
_WEEKDAY = re.compile(r"([月火水木金土日])曜日")
_CLINICAL = ("病名", "疾患", "検査値", "HbA1c", "eGFR")  # 臨床の内容は項目にしない


def classify(text):
    """書類の種類を規則で見分ける。決まらないものは other。"""
    if not isinstance(text, str):
        return "other"
    norm = unicodedata.normalize("NFKC", text)
    scores = {kind: sum(1 for key in keys if key in norm) for kind, keys in _KIND_KEYS.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "other"


def extract(text, kind, page=1):
    """種類ごとに拾う項目。根拠（ページと範囲）つき。臨床の内容は拾わない。"""
    if not isinstance(text, str):
        return []
    norm = unicodedata.normalize("NFKC", text)
    out = []

    def _add(field, match, value):
        out.append({"field": field, "value": value, "evidence": {"page": page, "span": list(match.span())},
                    "kind": kind})

    for match in _PHONE.finditer(norm):
        _add("phone", match, match.group(0))
    for match in _WEEKDAY.finditer(norm):
        _add("weekday", match, match.group(1))
    dates = list(_DATE.finditer(norm))
    if dates:
        _add("document_date", dates[0], dates[0].group(0))
        if len(dates) > 1:
            _add("deadline", dates[-1], dates[-1].group(0))
    return out


def filter_candidates(items, ledger_values):
    """ledger_values: {field: 現在の台帳の値の集合}。
    同じ値は候補にしない。違う値は「台帳と違う」。台帳にない項目は新しい候補。"""
    out = []
    for item in items:
        existing = ledger_values.get(item["field"], set())
        norm_value = unicodedata.normalize("NFKC", str(item["value"])).replace(" ", "").replace("-", "").replace("ー", "")
        norm_existing = {unicodedata.normalize("NFKC", str(v)).replace(" ", "").replace("-", "").replace("ー", "") for v in existing}
        if norm_value in norm_existing:
            continue  # 台帳と同じ値は候補にしない
        state = "different" if existing else "new"
        out.append({**item, "state": state,
                    "note": "台帳と違う値があります" if state == "different" else None})
    return {"items": out,
            "note": "候補です。確定は人が行います。根拠の場所（ページと範囲）を開けます。"
                    "臨床の内容は台帳の項目にしません。"}


def is_clinical(field_text):
    return any(x in (field_text or "") for x in _CLINICAL)
