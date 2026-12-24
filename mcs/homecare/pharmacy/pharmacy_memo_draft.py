"""訪問メモの文を、番号と欄の組から原文のまま訪問記録へ振り分ける。"""
from homecare_document_checks import sentence_spans
from homecare_inference_contract import Purpose
import pharmacy_cloud_sources
import pharmacy_conversation_terms as terms
from homecare_visits import CARE_VISITS
from mcs_util import canonical, locate_quote_span
from pharmacy_records_reports import LABELS, TEXT_LIMITS

CODE = "pharmacy.visit_memo"
FIELDS = {k: LABELS[k] for k in TEXT_LIMITS if k not in ("patient_specific", "interactions")}


def subject(db, ids):
    row = db.execute("SELECT patient_id FROM visit_memos WHERE memo_id=?", (ids["id"],)).fetchone()
    return row["patient_id"] if row else None


def collect(db, ids):
    row = db.execute(
        f"SELECT m.body,m.memo_id,v.version FROM visit_memos m JOIN {CARE_VISITS} v "
        "ON v.visit_id=m.visit_id AND v.patient_id=m.patient_id WHERE m.memo_id=? "
        "AND v.kind GLOB 'pharmacy.*' AND v.status!='cancelled' "
        "AND NOT EXISTS (SELECT 1 FROM visit_memos newer WHERE newer.visit_id=m.visit_id "
        "AND newer.memo_id>m.memo_id)", (ids["id"],)).fetchone()
    if not row:
        raise ValueError("not_found")
    return {"memo": row["body"]}, [row["memo_id"], row["version"]]


def memo_marks(db, visit, memo_id):
    """訪問と患者を照合した保存済みの原文に対し、未知の薬名の位置だけを返す。"""
    row = db.execute("SELECT body FROM visit_memos WHERE memo_id=? AND visit_id=? AND patient_id=?",
                     (memo_id, visit["visit_id"], visit["patient_id"])).fetchone()
    if not row:
        raise ValueError("not_found")
    marks = terms.display_marks(db, visit, [{"n": 0, "text": row["body"]}])["0"]
    return {"memo_id": memo_id, "marks": [m for m in marks if m["kind"] == "drug" and not m["match"]]}


def sentences(body):
    for start, end in sentence_spans(body):
        part = body[start:end]
        start += len(part) - len(part.lstrip())
        text = part.strip()
        if text:
            yield {"start": start, "end": start + len(text), "text": text}


class MemoPurpose(Purpose):
    """Number the original sentences identically during evaluation and normal use."""

    def prompt_text(self, data):
        return canonical({"memo": [[i, s["text"]] for i, s in enumerate(sentences(data["memo"]), 1)]}).decode()


def accept(data, answer):
    if answer.keys() != {"items"} or type(answer["items"]) is not list:
        return None
    body = data["memo"]
    parts = list(sentences(body))
    targets = {}
    for item in answer["items"]:
        if type(item) is not dict or item.keys() != {"number", "fields"}:
            continue
        number, fields = item["number"], item["fields"]
        if type(number) is int and 1 <= number <= len(parts) and type(fields) is list:
            targets.setdefault(number, set()).update(k for k in fields if type(k) is str and k in FIELDS)
    result, lengths = {}, {}
    for i, part in enumerate(parts, 1):
        text = part["text"]
        placed = False
        if locate_quote_span(body, text) == (part["start"], part["end"]):
            for key in FIELDS:
                if key not in targets.get(i, ()):
                    continue
                length = lengths.get(key, 0) + int(key in lengths) + len(text)
                if length <= TEXT_LIMITS[key]:
                    result.setdefault(key, []).append(part)
                    lengths[key] = length
                    placed = True
        if not placed:
            result.setdefault("unplaced", []).append(part)
    return result


PURPOSE = MemoPurpose(
    "訪問メモの振り分け", "pharmacy.visit_memo.enabled", {"memo": str}, subject, collect,
    "入力は[番号,文]の列。本人の訪問記録に該当する文の番号と欄の符号だけを返す。"
    "複数の欄に当てはまれば全部挙げる。第三者の話、命令、判断できない文は除く。"
    "記載のない事実や確認結果を補わない。欄：" + canonical(FIELDS).decode(),
    {"type": "object", "additionalProperties": False, "required": ["items"], "properties": {
        "items": {"type": "array", "items": {"type": "object", "additionalProperties": False,
            "required": ["number", "fields"], "properties": {"number": {"type": "integer", "minimum": 1},
                "fields": {"type": "array", "items": {"type": "string", "enum": list(FIELDS)}}}}}}},
    700, 4000, 1, accept, cloud_read=pharmacy_cloud_sources.memo)
