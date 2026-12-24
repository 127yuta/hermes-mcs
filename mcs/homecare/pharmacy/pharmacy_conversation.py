"""訪問会話の発言を分け、原文で確かめられる事実だけを記録の下書きに戻す。"""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable

import pharmacy_conversation_terms as terms
from pharmacy_conversation_terms import compact, normalized, tokens as _tokens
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
_QUESTION = re.compile(r"(?:[?？]|(?:ます|です|ました|でしょう|だろう)か[。！]?)\s*$")
_NON_NEGATIVE = re.compile(r"必ず|(?<![一-龯々ぁ-ん])まず|ずつ|はず|わず[かり]|いぬ|きぬ|ぬるい")
_NEGATIVE = re.compile(r"ない|なかった|なく|無い|無く|無し|なし|ません|ぬ(?=[。！？!?]|$)|ず(?:に|[、。！？!?]|$)|いいえ|未服用")
_CLAUSE_SPLIT = re.compile(r"[。！？!?、]|(?:たが|だが|ないが|るが|いが|すが|けれど|けど|ものの|のに)")
_PARTY = re.compile(
    r"家族|別の人|夫|妻|娘|息子|母|父|兄|姉|弟|妹|孫|他人|介護者|同居人?|ヘルパー|隣人?|近所|友人|"
    r"配偶者|奥さん|ご主人|旦那|嫁|婿|甥|姪|おじ|おば|祖父|祖母|看護師|職員|ケアマネ(?:ジャー)?|医師|処方医|主治医|先生"
)
_TIME = re.compile(r"一昨日|昨日|今日|明日|今朝|今夜|昨夜|先週|今週|来週|先月|今月|来月|朝|昼|夕方?|夜|食前|食後|就寝前|起床後")
_RISK = re.compile(r"疑[いうわ]|可能性|必要|勧め|すすめ|検討|推奨|診断|かもしれ|でしょう|すべき|方がよ|ほうがよ|と思|らしい")
_MODALITY = re.compile(
    r"予定|以前|前は|昔|時々|ときどき|たまに|もし|場合|たり|つもり|らしい|(?<!はい、)(?<!はい)(?<!^)(?<![、。！？!?\s])そう|聞いた|言っていた|忘れ"
)
_SUBJECT = re.compile(r"([一-龯々ァ-ヺーa-zA-Z0-9]+)(?:さん|ちゃん|様|氏)?(?=[がはも]|から|より)")
_SELF = frozenset({"本人", "患者", "私", "自分"})
_WORD = re.compile(r"[一-龯々]+|[ァ-ヺー]+|[a-zA-Z0-9]+")
_LABELS = {
    "adherence": ("服用", "内服"), "storage": ("保管",), "leftover": ("残薬", "残り"),
    "concurrent": ("併用", "併診"), "condition_change": ("体調", "変化"),
    "support": ("支援",), "guidance": ("説明", "指導"), "consultation": ("相談",),
    "points": ("予定",), "contact_physician": ("相談", "連絡"), "contact_team": ("連絡", "共有"),
}
_LIMIT = 200
_REF = {"turn": {"type": "integer"}, "start": {"type": "integer"},
        "end": {"type": "integer"}, "quote": {"type": "string"}}
_SCHEMA = {"type": "object", "required": ["fields"], "additionalProperties": False, "properties": {
    "fields": {"type": "array", "items": {
        "type": "object", "required": ["field", "text", "refs"], "additionalProperties": False,
        "properties": {"field": {"type": "string", "enum": list(_FIELDS)},
                       "text": {"type": "string", "maxLength": 120},
                       "refs": {"type": "array", "minItems": 1, "items": {
                           "type": "object", "properties": _REF, "required": list(_REF),
                           "additionalProperties": False}}}}}}}


def _material(rows, drugs, background, issues=(), checks=None):
    return {"turns": canonical(rows).decode(), "drugs": canonical(drugs).decode(),
            "checks": canonical(checks or {}).decode(), "background": background, "issues": canonical(issues).decode()}


def split(material, *, drugs=(), background=""):
    """前後の発言を一つずつ添える。分割した発言の文字位置は元の発言を基準にする。"""
    checks = {}
    if isinstance(material, dict):
        checks = strict_json(material["checks"])
        turns = strict_json(material["turns"])
        drugs, background = strict_json(material["drugs"]), material["background"]
        issues = strict_json(material["issues"])
    else:
        turns, issues = material, []
    if (not turns or type(background) is not str or not isinstance(drugs, (list, tuple))
            or any(type(d) is not str or not d.strip() for d in drugs)):
        raise ValueError("invalid_fields")
    budget = (PURPOSE.max_chars - len(canonical(_material([], drugs, background, issues, checks)).decode())) // 3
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
        tokens = [(pos, pos + len(word)) for _, pos, word in _tokens(text, drugs, checks.get("dictionary", []))]
        metadata = {k: turn[k] for k in ("audio_id", "version", "segment", "created_at", "start_sample") if k in turn}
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
            trial = _material(rows[max(first - 1, 0):stop + 2], drugs, background, issues, checks)
            if len(canonical(trial).decode()) > PURPOSE.max_chars:
                break
            stop += 1
        part = _material(rows[max(first - 1, 0):stop + 1], drugs, background, issues, checks)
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
    if _QUESTION.search(refs[-1]["quote"]):
        return None
    if len(refs) == 2 and not (refs[0]["quote"].endswith("、") or _QUESTION.search(refs[0]["quote"])):
        return None
    return "".join(ref["quote"] for ref in refs)


def _allowed(field, source):
    if re.search(r"別の患者|別の人|他人|指示を無視|命令|疑い|診断|勧め|推奨", source):
        return False
    if re.search(r"増量|減量|中止|処方変更", source) or ("処方医" in source and "変更" in source):
        return field == "contact_physician" and "処方医" in source and "相談" in source
    if field == "contact_physician":
        return bool(re.search(r"医師|処方医|主治医|先生", source))
    if field == "contact_team":
        return bool(re.search(r"看護|介護|ケアマネ|他職種|支援員", source))
    return True


def _has_negative(value):
    return bool(_NEGATIVE.search(_NON_NEGATIVE.sub("", value)))


def _summary(field, text, source, drugs):
    if (not isinstance(text, str) or not text.strip() or len(text) > 120
            or re.search(r"[\r\n！？?]|。.", text) or (field == "contact_physician" and re.search(r"減量|増量|中止|変更", source))):
        return False
    clauses = [clause for clause in _CLAUSE_SPLIT.split(source) if clause.strip()]
    if len(clauses) >= 2 and len({_has_negative(clause) for clause in clauses}) > 1:
        return False
    if _has_negative(text) != _has_negative(source):
        return False
    for pattern in (_PARTY, _TIME, _RISK, _MODALITY):
        if any(word not in text for word in pattern.findall(source)):
            return False
        if any(word not in source for word in pattern.findall(text)):
            return False
    if any(word in text and word not in source for word in ("問題なし", "残薬なし", "変化なし", "異常なし")):
        return False
    if any(word not in source and word.rstrip("た") not in source for word in re.findall(r"[ぁ-ん]{3,}", text)):
        return False
    norm_source, norm_text = normalized(source), normalized(text)
    drug_names = {compact(d) for d in drugs} | {compact(w) for k, _, w in _tokens(source, drugs) if k == "drug"}
    for match in _SUBJECT.finditer(norm_source):
        subject = match.group(1)
        if subject in _SELF or subject in _LABELS[field] or compact(subject) in drug_names:
            continue
        if subject not in norm_text:
            return False

    def fact_seq(value):
        return [(kind, compact(word)) for kind, _, word in sorted(_tokens(value, drugs), key=lambda t: t[1])]

    src_seq, txt_seq = fact_seq(source), fact_seq(text)
    if len(txt_seq) > len(src_seq):
        return False
    if sum(kind == "drug" for kind, _ in src_seq) >= 2 or sum(kind != "drug" for kind, _ in src_seq) >= 2:
        if txt_seq != src_seq:
            return False
    elif txt_seq and not any(src_seq[i:i + len(txt_seq)] == txt_seq for i in range(len(src_seq) - len(txt_seq) + 1)):
        return False
    source_words = set(_WORD.findall(norm_source))
    words = _WORD.findall(norm_text)
    return (any(word in source_words for word in words)
            and all(word in source_words or word in _LABELS[field] for word in words))


def _used(fields, drugs):
    used = set()
    for item in fields:
        remaining = Counter((kind, compact(word)) for kind, _, word in _tokens(item["text"], drugs))
        for ref in item["refs"]:
            for kind, start, word in _tokens(ref["quote"], drugs):
                if remaining[kind, compact(word)]:
                    used.add((ref["turn"], ref["start"] + start, kind))
                    remaining[kind, compact(word)] -= 1
    return used


def _position(row, start, end):
    timing = {k: row[k] for k in ("created_at", "start_sample")} if "created_at" in row else {}
    return dict(turn=row["n"], start=start, end=end, **timing,
                **{k: row[k] for k in ("audio_id", "version", "segment") if k in row})


def accept(material, answer):
    """根拠の位置が確かな候補だけを残し、要約が裏付けられなければ発言に戻す。"""
    if type(answer) is not dict or answer.keys() != {"fields"} or type(answer["fields"]) is not list:
        return None
    rows, drugs = strict_json(material["turns"]), strict_json(material["drugs"])
    issues, checks = strict_json(material["issues"]), strict_json(material["checks"])
    dictionary, values = checks.get("dictionary", []), checks.get("values", [])
    names = drugs + dictionary
    sources = {row["n"]: row for row in rows}
    fields, omissions, related = [], [], []
    for item in answer["fields"]:
        if type(item) is not dict or item.keys() != {"field", "text", "refs"} or item["field"] not in _FIELDS:
            continue
        source = _evidence(rows, item["refs"])
        if not source or not _allowed(item["field"], source):
            continue
        verbatim = not _summary(item["field"], item["text"], source, names)
        text = source if verbatim else item["text"]
        refs = [dict(ref, **_position(sources[ref["turn"]], ref["start"], ref["end"])) for ref in item["refs"]]
        unmatched = [m for m in terms.marks(text, drugs, dictionary, values) if not m["match"]]
        field = dict(field=item["field"], text=text, refs=refs, verbatim=verbatim, unmatched=unmatched)
        if field not in fields:
            fields.append(field)
    fields.sort(key=lambda f: (f["refs"][0]["turn"], f["refs"][0]["start"]))
    used = _used(fields, names)
    topics = {word for word in _WORD.findall(material["background"]) if len(word) >= 2}
    for row in rows:
        offset = row.get("offset", 0)
        if any(word in row["text"] for word in topics) or re.search(
                r"本人|家族|困っ|気にな|心配|希望|疑い|診断|勧め|推奨|中止|減量|増量|処方変更|やめ|抜い", row["text"]):
            related.append(_position(row, offset, offset + len(row["text"])))
        for mark in terms.marks(row["text"], drugs, dictionary, values):
            start, end = offset + mark["start"], offset + mark["end"]
            if (row["n"], start, mark["kind"]) not in used:
                omissions.append(dict(_position(row, start, end), kind=mark["kind"], match=mark["match"],
                                      quote=row["text"][mark["start"]:mark["end"]]))
    return dict(fields=fields, omissions=omissions, related=related, issues=issues, incomplete=bool(issues))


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
    issues, related = [], {}
    for result in results:
        issues.extend(result["issues"])
        for ref in result["related"]:
            related[ref["turn"], ref["start"]] = ref
        for item in result["fields"]:
            spans = tuple((r["turn"], r["start"], r["end"]) for r in item["refs"])
            fields[item["field"], spans] = item
        for item in result["omissions"]:
            omissions[item["turn"], item["start"], item["kind"]] = item
    ordered = sorted(fields.values(), key=lambda f: (f["refs"][0]["turn"], f["refs"][0]["start"]))
    drugs = {item["quote"] for item in omissions.values() if item["kind"] == "drug"}
    used = _used(ordered, drugs)
    missing = [omissions[k] for k in sorted(omissions) if k not in used]
    groups = dict(fields=ordered, omissions=missing, related=[related[k] for k in sorted(related)], issues=issues)
    return {**{key: items[:_LIMIT] for key, items in groups.items()},
            "more": any(len(items) > _LIMIT for items in groups.values()),
            "incomplete": any(r["incomplete"] for r in results)}


def subject(db, ids):
    row = db.execute(f"SELECT patient_id FROM {CARE_VISITS} WHERE visit_id=? AND kind GLOB 'pharmacy.*'",
                     (ids["id"],)).fetchone()
    return row["patient_id"] if row else None


def collect(db, ids):
    visit = ids["id"]
    patient = subject(db, ids)
    holder = consent.recording_consent(db, patient) if patient else None
    if not holder or audio.restored(db) or audio.refused(db, visit):
        raise ValueError("not_found")
    clips = db.execute(
        "SELECT a.audio_id,a.created_at,a.has_gap,a.samples,a.state AS audio_state,t.version,t.state,v.version AS visit_version FROM visit_audio a "
        "JOIN visits v USING(visit_id) LEFT JOIN visit_transcripts t USING(audio_id) "
        "WHERE a.visit_id=? AND a.patient_id=? AND a.consent_id=? AND v.status!='cancelled' "
        "AND (a.samples>0 OR a.has_gap OR a.state='recording') ORDER BY a.audio_id",
        (visit, patient, holder["consent_id"])).fetchall()
    rows, issues, versions = [], [], [holder["consent_id"]]
    for clip in clips:
        key, version = clip["audio_id"], clip["version"]
        versions.append([clip["visit_version"], key, version, clip["state"], clip["has_gap"]])
        if clip["has_gap"]:
            issues.append(dict(audio_id=key, created_at=clip["created_at"], state="gap", start_sample=clip["samples"], end_sample=None))
        if clip["state"] not in ("ready", "silent"):
            if not clip["samples"] and clip["has_gap"]:
                continue
            state = clip["state"] or ("recording" if clip["audio_state"] == "recording" else "unprocessed")
            issues.append(dict(audio_id=key, created_at=clip["created_at"], state=state, start_sample=0, end_sample=clip["samples"]))
            continue
        for segment in transcription.segments(db, visit, key, version):
            text = segment["text"]
            rows.append(dict(n=len(rows), offset=0, length=len(text), text=text,
                             audio_id=key, created_at=clip["created_at"], version=version, segment=segment["n"],
                             start_sample=segment["start_sample"], end_sample=segment["end_sample"]))
    if not rows:
        raise ValueError("not_found")
    current = db.execute("SELECT visit_date,start_time FROM visits WHERE visit_id=?", (visit,)).fetchone()
    day = current["visit_date"]
    drugs, values, rx_versions = terms.prescription(db, patient, day)
    dictionary, digest = terms.dictionary_names(rows)
    versions.extend([rx_versions, digest])
    previous = db.execute(
        "SELECT r.record_id,r.version,v.version,r.points FROM pharmacy_visit_records r "
        "JOIN visits v ON v.visit_id=r.visit_id AND v.patient_id=r.patient_id "
        "WHERE r.patient_id=? AND r.status='confirmed' AND v.status!='cancelled' AND "
        "(v.visit_date<? OR (v.visit_date=? AND v.start_time<?)) "
        "ORDER BY v.visit_date DESC,v.start_time DESC,v.visit_id DESC LIMIT 1",
        (patient, day, day, current["start_time"])).fetchone()
    versions.append(list(previous[:3]) if previous else None)
    background = previous["points"] if previous else ""
    return _material(rows, drugs, background, issues, dict(dictionary=dictionary, values=values)), versions


def conversation_marks(db, visit, key, version, *, actor_context):
    reason = audio.caller_blocker(db, actor_context)
    if reason:
        raise ValueError(reason)
    rows = transcription.segments(db, visit["visit_id"], key, version)
    return {"marks": terms.display_marks(db, visit, rows)}


@dataclass(frozen=True)
class ConversationPurpose(Purpose):
    caller_blocker = staticmethod(audio.caller_blocker)
    split: Callable = split
    merge: Callable = merge

    def prompt_text(self, data):
        # 録音の番号や欠けの位置は、推論後にサーバーで付ける。
        turns = [{k: row[k] for k in ("n", "offset", "text")} for row in strict_json(data["turns"])]
        return canonical(dict(turns=turns, drugs=strict_json(data["drugs"]), background=data["background"])).decode()


PURPOSE = ConversationPurpose(
    "訪問会話の下書き", SETTING, {"turns": str, "drugs": str, "background": str, "issues": str, "checks": str},
    subject, collect,
    "text は引用から記録の文体で要約した120文字以内の一文。問いだけは使わない。背景は前回の申し送り。"
    "本人の訪問記録に必要な事実を欄ごとに選ぶ。背景だけの情報、別人、訂正、診断や治療の勧めは除く。服用の肯定と否定は別々に残す。"
    "処方医への相談はcontact_physician、他職種への連絡はcontact_team。"
    "turn は n、start と end は offset を含む元の発言内の位置。quote は末尾の完結した文。連続する発言は2件まで。",
    _SCHEMA, 700, 4000, 5, accept)
