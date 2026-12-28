"""ケアマネジャーへの報告で確定記録の原文から短い候補を選ぶ。"""
import re
import unicodedata

import clinical_medication_text as medication
import homecare_document_checks as checks
from homecare_precheck import DOSE_UNIT
from homecare_inference_contract import Purpose
from homecare_store import Conflict
import pharmacy_cloud_sources
from mcs_util import canonical, positive
from pharmacy_hearing_evidence import report_fields
from pharmacy_memo_draft import sentences

CODE = "pharmacy.report_shorten"
FIELDS = ("guidance", "consultation", "points")
EXCERPTS = {key: key + "_excerpt" for key in FIELDS}
_MEDICATION = re.compile(
    rf"(?:\d|半)\s*(?:{DOSE_UNIT}|本|単位|回|日分|日間|吸入|T(?![a-z]))"
    rf"|[一-龠々ァ-ヶーa-z0-9](?:{medication.MED_FORMS})|湿布|増量|減量|中止",
    re.I)


def subject(db, ids):
    row = db.execute("SELECT patient_id FROM pharmacy_visit_records WHERE record_id=?", (ids["id"],)).fetchone()
    return row[0] if row else None


def collect(db, ids):
    row = db.execute(
        "SELECT r.guidance,r.consultation,r.points,r.version,v.version AS visit_version "
        "FROM pharmacy_visit_records r JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id "
        "WHERE r.record_id=? AND r.status='confirmed' AND v.status='done'", (ids["id"],)).fetchone()
    if row is None:
        raise Conflict("not_confirmed")
    row = report_fields(db, ids["id"], row)
    return {key: row[key] or "" for key in FIELDS}, [ids["id"], row["version"], row["visit_version"]]


def _parts(text):
    return [part["text"] for part in sentences(text)]


def _medication_sentences(text):
    for part in _parts(text):
        folded = unicodedata.normalize("NFKC", part)
        if _MEDICATION.search(folded) or any(medication.written_medication_mentions(folded)):
            yield part


def _medication_check(value, texts):
    """抜粋で薬名や用量を含む文が抜けたときは、同じ欄の確定原文との比較を求める。"""
    if len(texts) != 1 or not texts[0].strip():
        return checks.Finding("no_source")
    if list(_medication_sentences(value)) != list(_medication_sentences(texts[0])):
        return checks.Finding("medication_omitted", held=True)
    return None


DOCUMENT_CHECKS = {"pharmacy.medication": _medication_check}
EXCERPT_CHECKS = ("core.excerpt", "pharmacy.medication")


def _screen(value, original):
    return checks.screen(checks.CORE_CHECKS | DOCUMENT_CHECKS, EXCERPT_CHECKS, value, (original,))


class ReportPurpose(Purpose):
    """Number sentences within each field, never across fields."""

    def prompt_text(self, data):
        return canonical({key: list(enumerate(_parts(data[key]), 1)) for key in FIELDS}).decode()

    def evaluation(self, value):
        return value["candidates"]


def accept(data, answer):
    if type(answer) is not dict or answer.keys() != set(FIELDS):
        return None
    candidates, held, dropped = {}, {}, {}
    for key in FIELDS:
        original, numbers = data[key], answer[key]
        parts = _parts(original)
        if (type(numbers) is not list or any(not positive(n) or n > len(parts) for n in numbers)
                or numbers != sorted(set(numbers))):
            dropped[key] = "invalid_selection"
            continue
        if not numbers or len(numbers) == len(parts):
            continue
        value = "\n".join(parts[n - 1] for n in numbers)
        if len(value) >= len(original):
            continue
        finding = _screen(value, original)
        if finding is None:
            candidates[key] = value
        elif finding.held:
            held[key] = {"value": value, "reason": finding.code}
        else:
            dropped[key] = finding.code
    return dict(candidates=candidates, held=held, dropped=dropped,
                candidate_state="ok" if candidates or held else "none")


def candidates(materials, items, *, ask):
    """Document worker callback. Only pass the three pinned values to the inference entry point."""
    if not set(EXCERPTS.values()).issubset(items):
        return {}
    result = ask({key: materials["record"][key] or "" for key in FIELDS})
    # 保留も候補として返す。項目の検査が同じ原文から理由を付け直す。
    held = {key: found["value"] for key, found in result["held"].items()}
    return {EXCERPTS[key]: value for key, value in (result["candidates"] | held).items()}


def selections(reading, source, record):
    """Revalidate even a manually saved selection against the current confirmed record.

    Every selection expires on a correction or a change of recipient, even when its text still matches."""
    chosen = {}
    for key, item in EXCERPTS.items():
        if item not in reading.items:
            continue
        text = record[key] or ""
        reading.pin(source, record["record_id"], items=(item,), text=text)
        value = reading.choice(item)
        if not value or len(value) >= len(text):
            continue
        parts = iter(_parts(text))
        if not all(line in parts for line in value.split("\n")):
            continue
        finding = _screen(value, text)
        if (finding is None or finding.held) and reading.chosen_against(item, source, record["record_id"], applied_to=key):
            chosen[key] = value
    return chosen


PURPOSE = ReportPurpose(
    "報告の文を短くする", "pharmacy.report_shorten.enabled", dict.fromkeys(FIELDS, str), subject, collect,
    "ケアマネジャーへの報告で残す文の番号を欄ごとに元の順で返す。否定・訂正・数値・薬名・日付を保ち、"
    "別人の話、引用や予定を本人の現状としない。判断できない欄は空配列にする。",
    {"type": "object", "additionalProperties": False, "required": list(FIELDS),
     "properties": {key: {"type": "array", "items": {"type": "integer", "minimum": 1}} for key in FIELDS}},
    512, 4000, 1, accept, cloud_read=pharmacy_cloud_sources.report)
