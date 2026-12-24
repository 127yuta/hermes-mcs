"""訪問会話の発言を分け、原文で確かめられる事実だけを記録の下書きに戻す。"""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable

import homecare_audio as audio
import homecare_audio_consent as consent
import homecare_transcription as transcription
from homecare_inference_contract import Purpose
from homecare_visits import CARE_VISITS
from mcs_util import canonical, strict_json
from pharmacy_records_reports import CONTACT_FIELDS

CODE = "pharmacy.visit_conversation"
SETTING = "pharmacy.inference.visit_conversation"
_FIELDS = ("adherence", "storage", "leftover", "concurrent", "condition_change",
           "support", "guidance", "consultation", "points", *CONTACT_FIELDS)
_CORRECTION = re.compile(r"\s*(?:いえ|いや|違|訂正|間違|ではなく|じゃなく|さっき|今のは)")
_CONTEXT = re.compile(r"別の|家族|他人|指示|訂正|言い直")
_UNIT = r"(?:月|日|錠|包|回|時|枚|個|mg|mL)"
_NUMBER = re.compile(rf"\d+(?:[.．]\d+)?{_UNIT}?|[〇零一二三四五六七八九十百千]+{_UNIT}")
_SYNTHETIC = re.compile(r"合成薬[A-Z]+")
_REF = {"turn": {"type": "integer"}, "start": {"type": "integer"},
        "end": {"type": "integer"}, "quote": {"type": "string"}}
_SCHEMA = {"type": "object", "required": ["fields"], "additionalProperties": False, "properties": {
    "fields": {"type": "array", "items": {
        "type": "object", "required": ["field", "refs"], "additionalProperties": False,
        "properties": {"field": {"type": "string", "enum": list(_FIELDS)},
                       "refs": {"type": "array", "minItems": 1, "items": {
                           "type": "object", "properties": _REF, "required": list(_REF),
                           "additionalProperties": False}}}}}}}


def _material(rows, drugs, background, issues=()):
    return {"turns": canonical(rows).decode(), "drugs": canonical(drugs).decode(),
            "background": background, "issues": canonical(issues).decode()}


def split(material, *, drugs=(), background=""):
    """前後の発言を一つずつ添える。分割した発言の文字位置は元の発言を基準にする。"""
    if isinstance(material, dict):
        turns = strict_json(material["turns"])
        drugs, background = strict_json(material["drugs"]), material["background"]
        issues = strict_json(material["issues"])
    else:
        turns, issues = material, []
    if (not turns or type(background) is not str or not isinstance(drugs, (list, tuple))
            or any(type(d) is not str or not d.strip() for d in drugs)):
        raise ValueError("invalid_fields")
    budget = (PURPOSE.max_chars - len(canonical(_material([], drugs, background, issues)).decode())) // 3
    if budget < 160:
        raise ValueError("invalid_fields")
    rows = []
    last, end = -1, 0
    for index, turn in enumerate(turns):
        if index and isinstance(turn, dict) and turn.get("audio_id") != turns[index - 1].get("audio_id"):
            end = 0
        if (type(turn) is not dict or type(turn.get("text")) is not str
                or any(type(turn.get(k)) is not int for k in ("n", "start_sample", "end_sample"))
                or turn["n"] <= last or not end <= turn["start_sample"] < turn["end_sample"]):
            raise ValueError("invalid_fields")
        last, end = turn["n"], turn["end_sample"]
        text = turn["text"]
        tokens = [(pos, pos + len(word)) for _, pos, word in _tokens(text, drugs)]
        metadata = {k: turn[k] for k in ("audio_id", "version", "segment") if k in turn}
        context = _CONTEXT.search(text)
        if index + 1 < len(turns):
            following = turns[index + 1]
            if (isinstance(following, dict) and following.get("audio_id") == turn.get("audio_id")
                    and _CORRECTION.match(str(following.get("text", "")))):
                metadata["corrected"] = True
        start = 0
        while start < len(text):
            size = min(len(text) - start, budget)
            while size:
                if start + size < len(text):
                    boundary = text.rfind("。", start, start + size)
                    if boundary >= start:
                        size = boundary + 1 - start
                    for left, right in tokens:
                        if left < start + size < right:
                            size = left - start
                            break
                    if not size:
                        raise ValueError("invalid_fields")
                row = dict(metadata, n=last, offset=start, length=len(text), text=text[start:start + size],
                           sentence_start=start == 0 or text[start - 1] == "。")
                if context and context.start() < start:
                    row["unsafe_prefix"] = True
                if len(canonical(canonical(row).decode()).decode()) <= budget:
                    break
                size //= 2
            if not size:
                raise ValueError("invalid_fields")
            rows.append(row)
            start += size
    if not rows:
        raise ValueError("invalid_fields")
    parts = []
    first = 0
    while first < len(rows):
        stop = first + 1
        while stop < len(rows):
            trial = _material(rows[max(first - 1, 0):stop + 2], drugs, background, issues)
            if len(canonical(trial).decode()) > PURPOSE.max_chars:
                break
            stop += 1
        part = _material(rows[max(first - 1, 0):stop + 1], drugs, background, issues)
        if len(canonical(part).decode()) > PURPOSE.max_chars:
            raise ValueError("invalid_fields")
        parts.append(part)
        issues = []
        first = stop
    return parts


def _evidence(rows, refs):
    if not isinstance(refs, list) or not 1 <= len(refs) <= 2:
        return None
    found = []
    for ref in refs:
        if (type(ref) is not dict or ref.keys() != _REF.keys()
                or any(type(ref[k]) is not int for k in ("turn", "start", "end"))):
            return None
        for i, row in enumerate(rows):
            start, end = ref["start"] - row["offset"], ref["end"] - row["offset"]
            if (row["n"] == ref["turn"] and 0 <= start < end <= len(row["text"])
                    and row["text"][start:end] == ref["quote"]):
                # 途中で切れた発言から否定や主語を落として採用しない。
                boundary = row["text"][start - 1] == "。" if start else row.get("sentence_start", True)
                if (row.get("unsafe_prefix") or row.get("corrected")
                        or not boundary or ref["end"] != row["length"] or (found and i != found[-1] + 1)
                        or (ref["start"] and _CONTEXT.search(row["text"][:start]))):
                    return None
                found.append(i)
                break
        else:
            return None
    if rows[found[0]].get("audio_id") != rows[found[-1]].get("audio_id"):
        return None
    following = found[-1] + 1
    if (following < len(rows) and rows[following].get("audio_id") == rows[found[-1]].get("audio_id")
            and _CORRECTION.match(rows[following]["text"])):
        return None
    if len(refs) == 2 and not refs[0]["quote"].endswith("、"):
        return None
    return "".join(ref["quote"] for ref in refs).rstrip("。")


def _fact(field, source, drugs):
    """自由文の生成は許さず、発言全体に一致する文型からだけ要点を組み立てる。"""
    names = "|".join(map(re.escape, drugs))
    drug = rf"(?:合成薬[A-Z]+|{names})" if names else r"合成薬[A-Z]+"
    count = r"\d+(?:錠|包|枚|個)"
    date = r"\d+月\d+日"
    when = r"(?:朝|昼|夕方|夜|起床後|朝食前|昼食後|夕食後|就寝前|外出前)"
    patterns = {
        "adherence": (rf"({when}に)?({drug})を({count})?飲みました", r"\1\2を\3服用"),
        "storage": (r"(?:本人の)?薬は(引き出し|棚|箱|机の上|戸棚|かばん|寝室|居間|台所|ポーチ)に置いています", r"\1に保管"),
        "leftover": (rf"({drug})が({count})(?:です|残っています)?", r"\1が\2"),
        "concurrent": (rf"({date})から({drug})も飲んでいます", r"\1から\2を併用"),
        "condition_change": (r"(眠気|吐き気|ふらつき|かゆみ|痛み|だるさ|めまい|しびれ|むくみ|息切れ)が(?:あります|出ました)", r"\1あり"),
        "support": (rf"(?:今日は)?({count})を袋にまとめました", r"\1を袋にまとめた"),
        "guidance": (r"(袋の印|薬の飲み方|保管方法)(の見方)?を説明しました", r"\1\2を説明した"),
        "consultation": (rf"相談したいのは({drug})の保管場所です", r"\1の保管場所を相談"),
        "points": (rf"({date})に、?({drug})の残りを数える予定です", r"\1に\2の残りを数える予定"),
    }
    if field == "adherence" and re.fullmatch(rf"(?:{drug}は|薬は)?飲めて(?:いる|いない|います|いません)", source):
        return source
    if field == "contact_team":
        recipient = r"(?:ケアマネジャー|訪問看護師|看護師|介護職員)"
        topic = r"(?:残薬|服薬状況|保管場所|体調の変化)"
        return source if re.fullmatch(rf"{recipient}に{topic}を(?:連絡|共有)し(?:ます|ました)", source) else None
    if field == "contact_physician":
        if not re.fullmatch(
                rf"{drug}の(?:減量|増量|中止|変更|処方変更)を処方医に相談します", source):
            return None
        return f"処方医へ相談する事項「{source}」"
    pattern, template = patterns[field]
    match = re.fullmatch(pattern, source)
    return match.expand(template) if match else None


def _tokens(text, drugs):
    for match in _NUMBER.finditer(text):
        yield "number", match.start(), match.group()
    names = "|".join(map(re.escape, sorted(drugs, key=len, reverse=True)))
    for match in re.finditer(rf"合成薬[A-Z]+|{names}" if names else _SYNTHETIC, text):
        yield "drug", match.start(), match.group()


def _used(fields, drugs):
    used = set()
    for item in fields:
        remaining = Counter((kind, word) for kind, _, word in _tokens(item["text"], drugs))
        for ref in item["refs"]:
            for kind, start, word in _tokens(ref["quote"], drugs):
                if remaining[kind, word]:
                    used.add((ref["turn"], ref["start"] + start, kind))
                    remaining[kind, word] -= 1
    return used


def _result(rows, drugs, fields, incomplete):
    used = _used(fields, drugs)
    omissions = []
    for row in rows:
        for kind, pos, word in sorted(_tokens(row["text"], drugs), key=lambda t: t[1]):
            start = row.get("offset", 0) + pos
            if (row["n"], start, kind) not in used:
                omissions.append(dict(turn=row["n"], start=start, end=start + len(word), quote=word, kind=kind))
    return dict(fields=fields, omissions=omissions, incomplete=incomplete)


def accept(material, answer):
    """推論が選んだ根拠を照合し、背景や推論の自由文を本文に使わない。"""
    if type(answer) is not dict or answer.keys() != {"fields"} or type(answer["fields"]) is not list:
        return None
    rows, drugs = strict_json(material["turns"]), strict_json(material["drugs"])
    issues = strict_json(material["issues"])
    result = _checked(rows, drugs, answer["fields"], bool(issues))
    result["issues"] = issues
    sources = {row["n"]: row for row in rows if "audio_id" in row}
    if sources:
        for field in result["fields"]:
            field["refs"] = [dict(ref, **{k: sources[ref["turn"]][k] for k in ("audio_id", "version", "segment")})
                             for ref in field["refs"]]
    return result


def _checked(rows, drugs, candidates, incomplete):
    fields = []
    for item in candidates:
        if type(item) is not dict or item.keys() != {"field", "refs"} or item["field"] not in _FIELDS:
            continue
        source = _evidence(rows, item["refs"])
        text = source and _fact(item["field"], source, drugs)
        if text:
            field = dict(item, text=text)
            if field not in fields:
                fields.append(field)
    fields.sort(key=lambda f: (f["refs"][0]["turn"], f["refs"][0]["start"]))
    return _result(rows, drugs, fields, incomplete)


def draft(turns, ask, *, drugs=(), background=""):
    """ask は共通の推論入口に用途と1片を渡し、状態と検査済みの値を返す。"""
    results = []
    incomplete = False
    for part in split(turns, drugs=drugs, background=background):
        state, value = ask(CODE, part)
        if state != "done" or value is None:
            incomplete = True
            value = accept(part, {"fields": []})
        results.append(value)
    result = merge(results)
    result["incomplete"] |= incomplete
    return result


def merge(results):
    """重なった根拠は1回だけ数え、異なる発言は食い違っても両方残す。"""
    if not results:
        raise ValueError("invalid_fields")
    fields, omissions = {}, {}
    issues = []
    for result in results:
        issues.extend(result["issues"])
        for item in result["fields"]:
            spans = tuple((r["turn"], r["start"], r["end"]) for r in item["refs"])
            fields[item["field"], spans] = item
        for item in result["omissions"]:
            omissions[item["turn"], item["start"], item["kind"]] = item
    ordered = sorted(fields.values(), key=lambda f: (f["refs"][0]["turn"], f["refs"][0]["start"]))
    drugs = {item["quote"] for item in omissions.values() if item["kind"] == "drug"}
    used = _used(ordered, drugs)
    return dict(fields=ordered, omissions=[omissions[k] for k in sorted(omissions) if k not in used],
                issues=issues, incomplete=any(r["incomplete"] for r in results))


def subject(db, ids):
    row = db.execute(f"SELECT patient_id FROM {CARE_VISITS} WHERE visit_id=? AND kind GLOB 'pharmacy.*'",
                     (ids["id"],)).fetchone()
    return row["patient_id"] if row else None


def collect(db, ids):
    visit = ids["id"]
    patient = subject(db, ids)
    holder = consent.recording_consent(db, patient) if patient else None
    if not holder or audio.refused(db, visit):
        raise ValueError("not_found")
    clips = db.execute(
        "SELECT a.audio_id,a.has_gap,a.samples,a.state AS audio_state,t.version,t.state,v.version AS visit_version FROM visit_audio a "
        "JOIN visits v USING(visit_id) LEFT JOIN visit_transcripts t USING(audio_id) "
        "WHERE a.visit_id=? AND a.patient_id=? AND a.consent_id=? AND v.status!='cancelled' "
        "AND (a.samples>0 OR a.has_gap OR a.state='recording') ORDER BY a.audio_id",
        (visit, patient, holder["consent_id"])).fetchall()
    rows, issues, versions = [], [], [holder["consent_id"]]
    for clip in clips:
        key, version = clip["audio_id"], clip["version"]
        versions.append([clip["visit_version"], key, version, clip["state"], clip["has_gap"]])
        if clip["has_gap"]:
            issues.append(dict(audio_id=key, state="gap", start_sample=clip["samples"], end_sample=None))
        if clip["state"] not in ("ready", "silent"):
            if not clip["samples"] and clip["has_gap"]:
                continue
            state = clip["state"] or ("recording" if clip["audio_state"] == "recording" else "unprocessed")
            issues.append(dict(audio_id=key, state=state, start_sample=0, end_sample=clip["samples"]))
            continue
        for segment in transcription.segments(db, visit, key, version):
            text = segment["text"]
            rows.append(dict(n=len(rows), offset=0, length=len(text), text=text,
                             audio_id=key, version=version, segment=segment["n"],
                             start_sample=segment["start_sample"], end_sample=segment["end_sample"]))
    if not rows:
        raise ValueError("not_found")
    return _material(rows, [], "", issues), versions


@dataclass(frozen=True)
class ConversationPurpose(Purpose):
    split: Callable = split
    merge: Callable = merge

    def prompt_text(self, data):
        # 録音の番号や欠けの位置は、推論後にサーバーで付ける。
        turns = [{k: row[k] for k in ("n", "offset", "text")} for row in strict_json(data["turns"])]
        return canonical(dict(turns=turns, drugs=strict_json(data["drugs"]), background=data["background"])).decode()


PURPOSE = ConversationPurpose(
    "訪問会話の下書き", SETTING, {"turns": str, "drugs": str, "background": str, "issues": str},
    subject, collect,
    "本人の訪問記録に必要な事実を欄ごとに選ぶ。背景だけの情報、別人、訂正、診断や治療の勧めは除く。服用の肯定と否定は別々に残す。"
    "処方医への相談はcontact_physician、他職種への連絡はcontact_team。"
    "turn は n、start と end は offset を含む元の発言内の位置。quote は末尾の完結した文。連続する発言は2件まで。",
    _SCHEMA, 700, 4000, 3, accept)
