"""OCR の文字から処方の入力の下書きを規則で作る部分（#710）。

保存しない下書きで、台帳の記録を自動で書き換えない。確定は人が行う。
- どの欄も元の文字からそのまま写す。OCR の文字に同じ表記で見つからない欄は空にする（推測で埋めない）
- 規格（mg など）は製品の名前の中の数字と合うものだけを残す
- 読んだ名前・生年月日が開いている患者と合わないときは保存の前に止める。
  読めなかった・台帳に生年月日がないときは止めずに「患者を確かめてください」
- 置けなかった表があるページは行数を画像で確かめるよう出す
- 31行以上・複数ページは読めた分を出し、超えた分があることを知らせる
- マスターが使えないときは「照合していません」と出し、名前は読んだ文字のまま"""
from __future__ import annotations

import re
import unicodedata

MAX_LINES = 30
_DATE = re.compile(r"(?:\d{4}年\d{1,2}月\d{1,2}日|(?:令和|平成)(?:元|\d{1,2})年\d{1,2}月\d{1,2}日)")
_NAME_LINE = re.compile(r"氏名[：:\s　]*(\S+)")
_BIRTH = re.compile(r"(\d{4}年\d{1,2}月\d{1,2}日)生|生年月日[：:\s　]*(\S+)")
_DRUGISH = re.compile(r"(錠|カプセル|散|液|mg|g|mL|日分|朝夕|食後|食前)")


def extract_fields(text):
    """規則で読める欄だけ。読めない欄は None（空にする。推測で埋めない）。"""
    if not isinstance(text, str):
        return {"issued_on_text": None, "patient_name": None, "birthdate_text": None, "drug_lines": []}
    norm = unicodedata.normalize("NFKC", text)
    issued = None
    for line in norm.splitlines():
        if "交付" in line:
            hit = _DATE.search(line)
            if hit:
                issued = hit.group(0)
                break
    name_hit = _NAME_LINE.search(norm)
    birth_hit = _BIRTH.search(norm)
    drug_lines = [line.strip() for line in norm.splitlines() if _DRUGISH.search(line) and line.strip()]
    return {"issued_on_text": issued,
            "patient_name": name_hit.group(1) if name_hit else None,
            "birthdate_text": (birth_hit.group(1) or birth_hit.group(2)) if birth_hit else None,
            "drug_lines": drug_lines}


def verbatim(value, ocr_text):
    """OCR の文字に同じ表記で見つからない欄は空にする。"""
    if not value or not isinstance(ocr_text, str):
        return None
    return value if unicodedata.normalize("NFKC", value) in unicodedata.normalize("NFKC", ocr_text) else None


def check_patient(draft, patient_row):
    """返り値: stop（保存の前に止める）・warn（確かめてください）・ok。"""
    if not draft.get("patient_name") and not draft.get("birthdate_text"):
        return {"result": "warn", "note": "患者を確かめてください"}
    name = patient_row.get("name") or ""
    if draft.get("patient_name") and name:
        if unicodedata.normalize("NFKC", draft["patient_name"]).replace(" ", "") not in unicodedata.normalize("NFKC", name).replace(" ", "") \
                and unicodedata.normalize("NFKC", name).replace(" ", "") not in unicodedata.normalize("NFKC", draft["patient_name"]).replace(" ", ""):
            return {"result": "stop", "note": "読んだ名前が開いている患者と合いません。保存の前に止めます"}
    birth = patient_row.get("birthdate")
    if draft.get("birthdate_text") and birth is None:
        return {"result": "warn", "note": "台帳に生年月日がありません。患者を確かめてください"}
    return {"result": "ok"}


def master_match(drug_name, master_rows):
    """一致・候補が複数・一致なしを分ける。規格が合わない候補は選ばない。
    master_rows: [{name}]。"""
    if master_rows is None:
        return {"state": "unverified", "name": drug_name, "note": "照合していません。名前は読んだ文字のままです"}
    if not drug_name:
        return {"state": "none", "name": drug_name}
    target = unicodedata.normalize("NFKC", drug_name)
    exact = [r for r in master_rows if unicodedata.normalize("NFKC", r["name"]) == target]
    if len(exact) == 1:
        return {"state": "matched", "name": drug_name, "row": exact[0]}
    partial = [r for r in master_rows if target in unicodedata.normalize("NFKC", r["name"])]
    if len(exact) > 1 or len(partial) > 1:
        return {"state": "multiple", "name": drug_name, "candidates": (exact or partial)[:5],
                "note": "候補が複数あります。規格・剤形の合わない候補は選ばないでください"}
    if len(partial) == 1:
        return {"state": "matched", "name": drug_name, "row": partial[0]}
    return {"state": "none", "name": drug_name, "note": "一致なし"}


def page_notes(pages, total_lines):
    """pages: [{page, text, tables_unrecovered}]。読めた分を出し、超えた分を知らせる。"""
    notes = []
    if any(p.get("tables_unrecovered") for p in pages):
        notes.append("表の一部が読めていません。行の数を画像で確かめてください")
    if len(pages) > 1:
        notes.append("複数のページがあります。読めた分だけを出しています")
    if total_lines > MAX_LINES:
        notes.append(f"行が{MAX_LINES}行を超えています。超えた分があることを確かめてください")
    return notes
