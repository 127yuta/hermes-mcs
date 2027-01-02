"""患者の状態を項目ごとの行に並べる読取り専用の投影。状態は根拠の文と投影の区分だけから決める。

Input is the published, source-bound facts of ``patient_context_view.evidence`` with the
temporal axes of ``patient_context_projection``. Nothing is stored, sent to a model or
aggregated again, and elapsed time never decides that a state continues or ended.
"""
import re

import patient_context_projection
from clinical_scope import _SELF_PERSON, FAMILY_PERSON

_PAIN = re.compile(r"(?<!鎮)痛(?!風)|ペインスケール|NRS")
_SLEEP = re.compile(r"睡眠|不眠|眠れ|入眠|中途覚醒|昼夜逆転|寝付")
_MOBILITY = re.compile(r"移動|歩行|歩[きいけ]|移乗|車椅子|歩行器|杖|階段|立位|立ち上が|起き上が|寝返り|転倒|転落|ふらつ")
_ASSIST = re.compile(r"介助|見守り|支援|自立|自力")
_WORRY = re.compile(r"不安|心配|負担|希望|望")
# item -> {fact category: the words that pick this item's records out of it, None = every record}
ITEMS = {
    "medication": {"medication_management": None, "medications": None},
    "nutrition": {"nutrition": None},
    "excretion": {"excretion": None},
    "pain": {"symptoms": _PAIN, "course": _PAIN, "observations": _PAIN},
    "sleep": {"living": _SLEEP, "symptoms": _SLEEP, "course": _SLEEP},
    "mobility": {"adl": _MOBILITY, "incidents": _MOBILITY},
    "assistance": {"adl": _ASSIST, "services_provided": _ASSIST},
    "patient_wish": {"preferences": None},
    "family_wish": {"preferences": None, "cognition": _WORRY, "living": _WORRY},
    "unknown_wish": {"preferences": None},
}
_WISH_OWNER = {"patient_wish": ("patient",), "family_wish": ("family",), "unknown_wish": ("other", "unknown")}
# An item that is always worth naming when nothing was found; whose wish it is may simply be written.
EXPECTED = tuple(key for key in ITEMS if key != "unknown_wish")
STATES = ("conflicting", "ongoing", "latest", "ended", "unconfirmed", "time_unknown", "plan", "history")
_DATE_KEYS = frozenset({"measured_on", "observed_on", "onset", "last_confirmed_on", "valid_period", "due_text"})

# One character to one, so a position in the folded text is the same position in the source.
FOLD = {**{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}, ord("〜"): "~"}
_NUM = r"[0-9０-９]"
# 「N前」 by its parts: an amount, a unit, any rounding words, 前 (「半月前」「10日程前」「1年半以上前」「何日か前」).
# Without an amount, only these words of distance are one (「だいぶ前」).
_BEFORE = r"(?:前|まえ)"
_AGO = (r"(?:半月|[0-9０-９一二三四五六七八九十百数半何幾]+[ 　]?(?:時間|日|週間?|[かヶカヵケ箇]月|年))"
        r"(?:半|以上|余り|あまり|近く|ほど|程度?|くらい|ぐらい|位|ばかり|か|も)*"
        rf"{_BEFORE}|(?:だいぶ|しばらく|かなり|ずいぶん|少し){_BEFORE}")
_EARLIER = (r"先々週|先週|先々月|先月|前々回|前回|前週|前月|前日|前夜|以前|過去|先日|一昨年|昨年|去年|一昨日|おととい|昨夜|昨晩|当時"
            rf"|{_AGO}")
_CONTINUES = r"続いて(?:いる|いま(?!せん)|おり|る)|続く(?!よう|なら|場合|と)|持続(?:中|して(?:いる|いま(?!せん)|おり))|継続中|今も"
# 「前回同様」「先週と変わらず」「前回より増加」 compare and 「1/2量」 is an amount. Neither is a time, but
# the shared reading would take them as one. Any form not listed here stays a time.
_NOT_A_TIME = re.compile(
    rf"(?:{_EARLIER}|昨日)(?:(?:訪問|受診|測定)[時日]?)?"
    r"(?:と(?:比べ|比較|同じ|同様|同程度|変わ|変化)|に比べ|同様|同じ|並み|通り|どおり|より[^、。\s]{0,6}(?:増|減|多|少な|良|悪|改善|低下))"
    rf"|(?<![0-9０-９/／.．])(?:[1１][/／][2-5２-５]|[2２][/／][3３5５]|[3３][/／][4４5５]|[4４][/／][5５])"
    r"(?=の?(?:量|程度|ほど|くらい|以上|以下|摂取|錠|包))")
# 「NRS 3/10」 is a score out of ten. It is one only right after the name of a scale or the condition it was
# measured under, and where the words go on as after a score: 「NRS 3/10（水）5点」 and 「3/10に受診」 stay days, and
# so does 「安静時3/10で受診」, which without a scale's name may be either. It is matched against the folded text.
_TENTHS = r"(?:[0-9]{1,2}[~\-])?(?:10|[0-9](?:\.[0-9])?)[ 　]?/[ 　]?10(?![0-9/日])"
_SCORE = re.compile(
    rf"(?P<label>(?:(?P<scale>NRS|VAS|FPS|ペインスケール)|(?:安静|体動|労作|動作|歩行)時)[はがも:で 　]*)"
    rf"{_TENTHS}(?:[ 　]*(?:→|⇒|から)[ 　]*{_TENTHS})*"
    r"(?=[ 　]*(?:$|[、,](?![ 　]*[0-9]+点)|[。.)」』;\n]|点|です|でした|だ|と(?![ 　]*[0-9])|程度|くらい|ぐらい|ほど|あり"
    r"|で(?(scale)|(?![^、,。\n]*(?:受診|訪問|往診|来局|入院|退院|診察|検査|測定|処置|連絡|電話|報告|相談)))"
    r"|に(?:低下|減少|軽減|改善|増|悪化|上昇|上が|下が|なっ|変化|訂正)|の[^、。\n]{0,3}痛|(?:安静|体動|労作|動作|歩行)時))", re.I)
# 「昨日から続いている」 is no earlier time either, but it does say since when; the shared reading takes that day.
_SINCE = re.compile(rf"(?:{_EARLIER}|昨日)(?:から|より)(?=[^、。\n]{{0,15}}(?:{_CONTINUES}))")
# The shared reading finds 「昨日」 inside 「一昨日」 and would be a day late, so it never sees the word. 「一昨日から」
# is read like 「先週から」, as long with its filler: it goes on from a day that is not shown.
_TWO_DAYS_AGO = re.compile(r"一昨日(から|より)?")
# A written day without its year. A bare 「5日」 is one only where it cannot be an amount (「3日ない」「5日分」「2日に1回」).
_RECORD = r"(?:記録|記載|報告書?|申し送り|日誌|ノート)"
_MONTH_DAY = rf"(?:[0０]?[1-9１-９]|[1１][0-2０-２])[/／月](?:[12１２]{_NUM}|[3３][01０１]|[0０]?[1-9１-９])日?"
_DAY = (rf"(?<![0-9０-９/／.．月年\-])(?:{_MONTH_DAY}(?!{_NUM}|[/／])"
        rf"|(?:[12１２]{_NUM}|[3３][01０１]|[0０]?[1-9１-９])日(?=付|は|に(?!\s*{_NUM})|の[一-龯ァ-ヶー]{{0,8}}の?{_RECORD}))")
_PAST = re.compile(_EARLIER)
_WRITTEN_DAY = re.compile(rf"{_DAY}(?:付)?|(?<!{_NUM}){_NUM}{{1,2}}月(?=に|は|頃|上旬|中旬|下旬|末)|(?<![（(])[月火水木金土日]曜")
_NOW = re.compile(r"本日|今日|今朝|現在|今は")
_QUOTED_RECORD = re.compile(rf"(?:(?:{_EARLIER})の|{_DAY}(?:付の?|の))[一-龯ァ-ヶー]{{0,8}}の?{_RECORD}")
_SENTENCE_END = "。！？!?\n"
_PATIENT_SAID = re.compile(rf"{_SELF_PERSON}(?:より|から|は|が)?[^。\n]{{0,40}}?"
                           r"(?:[」』]\s*と|と(?:話|言|訴|おっしゃ|の発言|の訴え))")
_TELL = r"電話|TEL|メール|FAX|連絡|報告|相談|聴取|聞|伺|話"
_HEARSAY = re.compile(rf"とのこと|だそう|そうです|によると|によれば|と(?:言|訴|[^。、\n]{{0,20}}?(?:{_TELL}))"
                      rf"|(?:より|から)[^。\n]{{0,30}}?(?:{_TELL})|(?:{FAMILY_PERSON})(?:さん|様)?より")
_INFERRED = re.compile(r"疑い|かもしれ|可能性|思われ|推測|推定|だろう|でしょう|様子(?:です)?[。]?$|ようです|ようだ")
_NAME_KEYS = ("drug_name", "symptom", "observation_name")
_CORRECTING = re.compile(r"訂正|撤回|誤り|誤記")


def _sentence(fact, body):
    """(evidence, the rest of its sentence before and after it) from the current source."""
    quote, span = fact.get("evidence") or fact.get("quote") or "", fact.get("evidence_span")
    if not body or not span or body[span[0]:span[1]] != quote:
        return quote, "", ""
    left = max(body.rfind(mark, 0, span[0]) for mark in _SENTENCE_END) + 1
    ends = [at for mark in _SENTENCE_END if (at := body.find(mark, span[1])) >= 0]
    if quote[-1:] in _SENTENCE_END:
        ends = [span[1]]
    return quote, body[left:span[0]], body[span[1]:min(ends, default=len(body))]


def _masked(text, *patterns):
    """The text with what the patterns match, but for its ``label``, blanked out at the same positions.

    Full-width letters, digits and signs match as their half-width ones."""
    for pattern in patterns:
        for hit in pattern.finditer(text.translate(FOLD)):
            start = hit.end("label") if "label" in pattern.groupindex else hit.start()
            text = text[:start] + "＊" * (hit.end() - start) + text[hit.end():]
    return text


def _timed(fact):
    """The fact with the time axes read without the words that name no time or that it misreads.

    Only the axes that differ are replaced, so what the shared reading took from the rest
    of the source (person, polarity) stays."""
    quote, temporal = fact.get("evidence") or "", fact.get("temporal") or {}
    corrections = temporal.get("corrections")   # their spans and the axes read around them stay as they are
    masked = _TWO_DAYS_AGO.sub(lambda m: "＊先週" + m[1] if m[1] else "＊＊＊",
                               quote if corrections else _masked(quote, _NOT_A_TIME, _SCORE))
    if not temporal or masked == quote:
        return fact
    alone = {**fact, "evidence_span": [0, len(quote)]}
    before, after = (patient_context_projection.annotate(alone, text) for text in (quote, masked))
    changed = {k: v for k, v in after.items() if v != before[k]}
    if corrections:   # a day misread is taken back; none is newly given
        changed = {k: changed[k] for k in ("event_day", "state_day") if k in changed and before[k]}
    return {**fact, "temporal": {**temporal, **changed}}


def past_reference(fact, body=None):
    """None, or the words of the undated earlier time this report's sentence names (「先週」「5日」).

    The words are empty when the sentence also names today: which of the two the report is about
    is not guessed from word order or from who passed it on."""
    temporal = fact.get("temporal") or {}
    quote, before, after = _sentence(fact, body)
    offset = (fact.get("evidence_span") or [0])[0]
    for ref in temporal.get("corrections", ()):   # the words of the record being corrected
        left, right = (at - offset for at in ref["span"])
        quote = quote[:left] + "＊" * (right - left) + quote[right:]
    text = _masked(before + quote + after, _NOT_A_TIME, _SCORE, _SINCE)
    cues = [m.group() for m in _PAST.finditer(text)]
    if temporal.get("period") not in ("planned", "conditional"):
        cues += [m.group() for m in _WRITTEN_DAY.finditer(text)]
    today = _NOW.search(text)
    if not cues and today and "昨日" in text:
        cues = ["昨日"]
    return None if not cues else "" if today else cues[0]


def _source_kind(fact, body):
    quote, before, after = _sentence(fact, body)
    text = _masked(before + quote + after, _NOT_A_TIME, _SCORE, _SINCE)
    if _QUOTED_RECORD.search(text):
        return "quoted"
    if _PATIENT_SAID.search(text):
        return "patient_said"
    return "hearsay" if _HEARSAY.search(text) else "direct"


def _subject(fact, body):
    """The person the record is about; a disagreement between the readings stays unknown.

    The shared reading takes a record that names nobody as the patient's. Whose wish it is needs
    more: the extraction's own reading, or the patient named in the sentence."""
    subject = (fact.get("temporal") or {}).get("subject", fact.get("subject"))
    known = ("patient", "family", "other")
    reported = fact.get("reported_subject")
    if subject not in known or reported in known and reported != subject:
        return "unknown"
    if (fact.get("category") == "preferences" and subject == "patient" and reported in (None, "unspecified")
            and not re.search(_SELF_PERSON, "".join(_sentence(fact, body)))):
        return "unknown"
    return subject


def _day(temporal):
    if temporal.get("ongoing"):
        return temporal.get("state_day") or temporal.get("event_day")
    return temporal.get("event_day") or temporal.get("as_of_day")


def names(fact):
    return {d["value"] for d in fact.get("details") or () if d.get("key") in _NAME_KEYS and d.get("value")}


def _continuing(fact):
    """Whether the words say that this record's own drug or symptom, not another one, goes on."""
    t, text = fact.get("temporal") or {}, fact.get("evidence") or ""
    if not t.get("ongoing") or t.get("negated") is True:
        return False
    return any(re.search(rf"{name}(?:[はがも]、)?[^、。\n]*?(?:{_CONTINUES})|(?:{_CONTINUES})[^、。\n]*?{name}", text)
               for name in map(re.escape, names(fact) or {""}))


def _state(fact, bucket, past):
    """One state word from the source's own time, polarity and relation, never from elapsed days."""
    t = fact.get("temporal") or {}
    day, posted = _day(t), t.get("posted_day")
    if bucket == "conflict":
        return "conflicting"
    if past is not None:
        return "time_unknown"
    if bucket == "plan" or not t.get("unknown") and t.get("period") in ("planned", "conditional"):
        return "plan"
    if day is None:
        return "time_unknown"
    if posted is None or max(day, t.get("event_day") or day) > posted:
        return "unconfirmed"   # nothing can have been observed after it was posted
    if bucket == "history" and t.get("subject") in ("family", "other"):
        # The projection keeps every other person's record out of the patient's current state.
        # Its own time still decides whether that person's report is a past one.
        bucket = ("unknown" if t.get("unknown") else
                  "history" if t.get("period") != "current" or day < posted and not t.get("ongoing") else "current")
    if bucket != "current":
        return "history" if bucket == "history" else "unconfirmed"
    if t.get("resolution") is True or t.get("use_state") == "stopped":
        return "ended"
    return "ongoing" if _continuing(fact) else "latest"


def _values(details):
    """Written attributes with their unit; dates have their own field."""
    unit = next((d["value"] for d in details if d.get("key") == "unit"), None)
    return [{"key": d["key"], "value": d["value"], "unit": unit if d["key"] == "value" else None}
            for d in details if d.get("key") not in _DATE_KEYS | {"unit"}]


def _item_keys(fact, subject, *, symptoms):
    text = (fact.get("evidence") or fact.get("quote") or fact.get("text") or "").translate(FOLD)
    keys = []
    for key, categories in ITEMS.items():
        if fact.get("category") in categories and subject in _WISH_OWNER.get(key, (subject,)):
            words = categories[fact["category"]]
            if words is None or words.search(text):
                keys.append(key)
    # The optional comparison keeps other observations without adding state-panel categories.
    if symptoms and not keys and fact.get("category") in ("symptoms", "observations", "course"):
        keys.append("observation")
    return keys


def _row(fact, *, subject, body, profession, state, past):
    t = fact.get("temporal") or {}
    quote = fact.get("evidence") or fact.get("quote") or fact.get("text") or ""
    day = _day(t) if past is None else None
    return {"state": state, "text": quote, "values": _values(fact.get("details") or []),
            "subject": subject, "profession": profession, "source_kind": _source_kind(fact, body),
            "observed_day": day, "observed_from": (t.get("event_day") if t.get("ongoing") and day
                                                   and (t.get("event_day") or day) < day else None),
            "observed_text": past or None, "recorded_at": fact.get("posted_at_ts"),
            "certainty": "inferred" if _INFERRED.search(quote) else "stated",
            "fact_id": fact.get("id"), "message_id": fact.get("message_id") or None,
            "content_hash": fact.get("content_hash"), "source": fact.get("source", "chat"),
            "source_key": fact.get("source_key")}


def _settle(reports, bound):
    """Among one matter's reports, only the newest observation stays the last report.

    A later post about the same day, or a later correction that names no single target (not in
    ``bound``), leaves the older one unconfirmed: neither text is chosen as the right one."""
    def posted(report):
        return report["fact"].get("posted_at_ts") or 0

    matters, categories = {}, {}
    for report in reports:
        fact, subject = report["fact"], report["subject"]
        matters.setdefault((fact["category"], report["matter"], subject), []).append(report)
        if fact["id"] not in bound and _CORRECTING.search(fact.get("evidence") or ""):
            categories.setdefault((fact["category"], subject), []).append(report)
    for (category, matter, subject), rows in matters.items():
        standing = [r for r in rows if r["state"] in ("latest", "ongoing", "ended")]
        # A newer dated record that settles nothing still keeps an older one from being the last report.
        newest, last = max(((r["day"], r["state"]) for r in rows
                            if r["day"] and r["state"] not in ("plan", "time_unknown")
                            and r["day"] <= (r["fact"]["temporal"].get("posted_day") or "")),
                           key=lambda pair: pair[0], default=("", None))
        corrections = [c for who in {subject, "unknown"} for c in categories.get((category, who), ())
                       if c["matter"] in (None, matter)]
        same_day = [r for r in rows if r["state"] in ("history", "unconfirmed")]
        for report in standing:
            later = [r for r in same_day if r["day"] == report["day"] and posted(r) > posted(report)]
            if later or any(posted(c) > posted(report) for c in corrections):
                for row in (report, *later):
                    row["state"] = "unconfirmed"
            elif report["state"] == "latest" and report["day"] < newest:
                report["state"] = "unconfirmed" if last == "unconfirmed" else "history"


def same_matter(report, later):
    """Whether a later record may be about the same person's same item, and the same drug or symptom if both name one."""
    if later["subject"] != report["subject"] and "unknown" not in (later["subject"], report["subject"]):
        return False
    if not set(later["keys"]) & set(report["keys"]):
        return False
    mine, theirs = names(report["fact"]), names(later["fact"])
    return (not mine or not theirs or bool(mine & theirs)
            or any(name in (later["fact"].get("evidence") or "") for name in mine))


def _doubt(reports, invalidated, *, symptoms):
    """Leave a state unconfirmed when a record posted on a later day may be about the same matter and
    settles nothing (its time, relation or content is undecided).

    A record known to be about another person is another matter; an unknown one may be the same person's.
    Within one item, two records are about different matters only when both name a drug or symptom
    and the names differ. A quote posted on the day of a direct observation does not lower it."""
    lost = []
    for fact in invalidated:
        subject = _subject(fact, None)
        lost.append({"fact": fact, "subject": subject, "keys": _item_keys(fact, subject, symptoms=symptoms), "lost": True})
    open_reports = [*(r for r in reports if r["state"] in ("time_unknown", "unconfirmed", "conflicting")), *lost]
    doubted = []
    for report in reports:
        if report["state"] not in ("latest", "ongoing", "ended"):
            continue
        for later in open_reports:
            if not same_matter(report, later):
                continue
            fact = later["fact"]
            posted = (fact.get("temporal") or {}).get("posted_day")
            later_loss = later.get("lost") and (fact.get("posted_at_ts") or 0) >= (report["fact"].get("posted_at_ts") or 0)
            if posted is None or posted > report["day"] or later_loss:
                doubted.append(report)
                break
    for report in doubted:
        report.update(state="unconfirmed", doubted=True)
    return lost


def _merge(rows):
    """One row for one sentence of one source within one item; its written attributes are joined."""
    kept = {}
    for row in rows:
        key = (row["item"], row["message_id"], row["source_key"], row["text"], row["subject"], row["state"])
        first = kept.setdefault(key, row)
        if first is not row:
            first["values"] += [value for value in row["values"] if value not in first["values"]]
    return list(kept.values())


def _ordered(rows, *, by_state):
    order = {key: n for n, key in enumerate((*ITEMS, "observation"))}
    rows.sort(key=lambda r: (r["observed_day"] or "", r["recorded_at"] or 0, r["message_id"] or 0), reverse=True)
    rows.sort(key=lambda r: (order[r["item"]], STATES.index(r["state"]) if by_state else 0))
    return rows


def assess(facts, *, bodies=None, dependency_losses=(), invalidated=(), symptoms=False) -> dict:
    """Reports with their settled state, before rows are made and same-worded ones are joined.

    Each keeps its fact, so the quoted position and the time axes stay available to a reader
    that needs more than a day. ``doubted`` marks a state only a later open record took back.
    A report that quotes an earlier record is history to the shared projection, so the day it was
    posted never stands in for the day it was observed. ``taken_back`` has the replaced reports and
    ``read`` what ``reassess`` starts from."""
    bodies = bodies or {}
    facts = [_timed(fact) for fact in facts]
    past = {fact["id"]: past_reference(fact, bodies.get(fact.get("message_id"))) for fact in facts}
    return _assess({"facts": facts, "past": past, "bodies": bodies, "dependency_losses": dependency_losses,
                    "invalidated": invalidated, "symptoms": symptoms})


def reassess(assessed, *, changed, omitted, apart) -> dict:
    """``assess`` once more, for a reader that told observations of one day apart.

    ``changed`` has the facts read differently, ``omitted`` the ids that are no report of their own any
    more, and ``apart`` the states of reports that are about another moment or state nothing: they take no
    part in settling the others. The rest passes every check of ``assess``, and ``assessed`` stays as it is."""
    read = assessed["read"]
    return _assess({**read, "facts": [changed.get(fact["id"], fact) for fact in read["facts"]]},
                   omitted=omitted, apart=apart)


def _assess(read, *, omitted=frozenset(), apart=None):
    past, bodies, apart = read["past"], read["bodies"], apart or {}
    facts = [{**fact, "historical": True} if past[fact["id"]] is not None or fact["id"] in apart or fact["id"] in omitted
             else fact for fact in read["facts"]]
    projection = patient_context_projection.project(facts, dependency_losses=read["dependency_losses"])
    buckets = {fid: group for group, ids in projection["groups"].items() for fid in ids}
    revisions = [r for r in projection["relations"] if r["type"] in ("corrects", "retracts")]
    replaced = {relation["target_fact_id"] for relation in revisions}
    reports, taken_back = [], []
    for fact in facts:
        fid, temporal = fact["id"], fact.get("temporal") or {}
        if fid in omitted:
            continue
        subject = _subject(fact, bodies.get(fact.get("message_id")))
        (taken_back if fid in replaced else reports).append({
            "fact": fact, "past": past[fid], "subject": subject, "keys": _item_keys(fact, subject, symptoms=read["symptoms"]),
            "state": apart.get(fid) or _state(fact, buckets[fid], past[fid]), "apart": fid in apart,
            "day": _day(temporal) if past[fid] is None else None,
            "matter": patient_context_projection.dependency_entity(fact)})
    together = [report for report in reports if not report["apart"]]
    _settle(together, {relation["source_fact_id"] for relation in revisions})
    # A missing or partially analysed observation cannot promote an older one to the current state.
    # Keep only its scope for comparison. Neither its excerpt nor its attributes leave this function.
    for report in reports:
        if report["fact"].get("extraction_partial"):
            report["state"] = "unconfirmed"
    lost = _doubt(together, read["invalidated"], symptoms=read["symptoms"])
    return {"reports": reports, "lost": lost, "relations": projection["relations"], "replaced": len(replaced),
            "taken_back": taken_back, "read": read}


def item_rows(assessed, *, bodies=None, professions=None) -> dict:
    """The rows of ``assess``, one for one sentence of one source within one item."""
    bodies, professions = bodies or {}, professions or {}
    rows = []
    for report in assessed["reports"]:
        fact, mid = report["fact"], report["fact"].get("message_id")
        row = _row(fact, subject=report["subject"], body=bodies.get(mid), profession=professions.get(mid),
                   state=report["state"], past=report["past"])
        rows += [{"item": key, **row, "values": list(row["values"])} for key in report["keys"]]
    return {"rows": _ordered(_merge(rows), by_state=True), "replaced": assessed["replaced"]}


def project_items(facts, *, bodies=None, professions=None, **options) -> dict:
    """Item rows of current, source-checked facts. ``bodies`` and ``professions`` are keyed by message id."""
    return item_rows(assess(facts, bodies=bodies, **options), bodies=bodies, professions=professions)


def source_rows(items, *, professions=None, symptoms=False) -> list:
    """The same items as plain records, newest first, when no published reading can give a state."""
    professions = professions or {}
    rows = []
    for item in items:
        if not item.get("category"):
            continue
        row = {**_row(item, subject=_subject(item, None), body=None,
                      profession=item.get("profession") or professions.get(item.get("message_id")),
                      state=None, past=past_reference(item)), "state": None}
        rows += [{"item": key, **row, "values": list(row["values"])} for key in _item_keys(item, row["subject"], symptoms=symptoms)]
    return _ordered(_merge(rows), by_state=False)
