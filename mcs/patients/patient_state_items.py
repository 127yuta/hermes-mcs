"""患者の状態を項目ごとの行に並べる読取り専用の投影。状態は根拠の文と投影の区分だけから決める。

Input is the published, source-bound facts of ``patient_context_view.evidence`` with the
temporal axes of ``patient_context_projection``. Nothing is stored, sent to a model or
aggregated again, and elapsed time never decides that a state continues or ended.
"""
import re

import patient_context_projection
from clinical_scope import FAMILY_PERSON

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

_EARLIER = r"先々週|先週|先々月|先月|前々回|前回"
_NUM = r"[0-9０-９]"
# 「前回同様」「先週と変わらず」「前回処方分」 and 「1/2量」 name no time at all; both this view and the shared
# projection would read them as one, so they are masked before either looks for a time.
_NOT_A_TIME = re.compile(
    rf"(?:{_EARLIER})と?同じく?|(?:{_EARLIER})(?=(?:の[^、。\sはがもを]{{0,8}}?|(?:訪問|受診|来局|往診|測定|排便|排尿)[時日]?)?(?:と(?:比|同(?![行居席伴])|変わ|変化|合わせ|違|異な)|に(?:比|続|引)|同様|同じ|並み|通り|どおり"
    r"|より[^、。\s]{0,6}(?:増|減|多|少な|良|悪|改善|低下|高|軽)|から(?:の?(?:変|著変)|[^、。\s]{0,4}(?:空い|空き|ぶり))"
    r"|の(?:半分|[0-9０-９]割)(?=[、。]|程度|ほど|くらい|以下|$))|の?(?:処方|受診|訪問)[^、。\s]{0,2}(?:分|薬|後(?!に)|以降))"
    rf"|(?<![0-9０-９/／.．])(?:[1１][/／][2２]|[12１２][/／][3３]|[13１３][/／][4４]|[1-4１-４][/／][5５])(?!{_NUM}|[/／日])"
    r"(?:(?=の?(?:量|程度|ほど|くらい|ぐらい|以上|以下|摂取|錠|包))|(?<=[食事量菜]は...)(?=[。、）\s]|$))")
# A day dates a record only when it is written as that record's own day (「5日の記録では」「10/5付の報告に」),
# never as an amount or a duration near the word 記録 (「3日ないと報告」「5日分と記録」).
_MONTH_DAY = rf"(?:[0０]?[1-9１-９]|[1１][0-2０-２])[/／月](?:[12１２]{_NUM}|[3３][01０１]|[0０]?[1-9１-９])日?"
_DAY = rf"(?<![0-9０-９/／.．月年\-])(?:{_MONTH_DAY}|(?:[12１２]{_NUM}|[3３][01０１]|[0０]?[1-9１-９])日)(?!{_NUM})"
_RECORD = r"(?:記録|記載|報告書?|申し送り|日誌|ノート)"
_CITED = (r"(?:で(?!き)|に(?!比|同|続|準|記入|添付)|によ|(?:より|から)(?:引用|転記|抜粋)|上|[:：「『]"
          r"|を(?:本日|今日|\s)*(?:引用|転記|確認|共有|報告))")
_QUOTED_RECORD = re.compile(rf"(?:(?:{_EARLIER}|以前|過去)の|{_DAY}(?:付の?|の))[一-龯ァ-ヶー]{{0,8}}の?{_RECORD}{_CITED}")
# 「先週から」 is a continuation and 「前回より」 a comparison: neither dates the report.
_PAST = re.compile(rf"(?:{_EARLIER})(?!から|より|比)")
# A clause that only says nothing changed since then (「前回訪問時から変更なし」).
_UNCHANGED = re.compile(rf"(?:{_EARLIER})[^、。\s]{{0,8}}?(?:から|より|と)(?:の|は|も|特に)?(?:著変|変更|変化|変わり)(?:は|も)?(?:な[しく]|無し|ない|ありません)")
_CITED_TIME = re.compile(rf"{_EARLIER}|以前|過去|{_DAY}付?")
_NOW = re.compile(r"本日|今日|今朝|現在|昨日|明日")
_TELL = r"電話|TEL|メール|FAX|連絡|聴取|聞|伺|話|報告|情報|相談"
_PASS_ON = r"引用|転記|確認|共有"
_TELLER = rf"[ごお]?(?:{FAMILY_PERSON}|[一-龯ァ-ヶーの]{{1,12}})(?:さん|様)?(?:より|から|が|は|に)[、\s]*"
# The day someone passed the words on is not the day they describe: 「…だったと本日電話あり」,
# 「…とのこと、本日長女より連絡あり」 (nothing but the telling follows), 「…の記録を本日引用」.
_TOLD = re.compile(rf"(?:(?<![日週月回朝在])と|って|旨|とのこと)[、\s]*(?:{_TELLER})?(?P<now>{_NOW.pattern})(?!は|も)"
                   rf"[^。、と]{{0,20}}?(?:(?P<tell>{_TELL})|{_PASS_ON})")
_ONLY_TOLD = re.compile(rf"(?:に|は|の|、|\s)*(?:{_TELLER})?(?=[^。]*(?:{_TELL}|{_PASS_ON}))"
                        rf"(?:{_TELL}|{_PASS_ON}|訪問|来局|来所|受診|面談|時|際|提供|受け|頂|取|とのこと|こと|くださ|いただ"
                        r"|あり|ある|あっ|まし|ます|され|[いうえおきくけしすせたてでにをがのっだりる、\s（）()」』:：])*$")
_ASIDE = "＃"
_SENTENCE_END = "。！？!?\n"
_BREAK = re.compile(rf"[、。，,（）()！？!?\s」』]|(?<=[だたるいすん])が|けれども?|けど|ところ|すると|(?:(?<=[でして])|(?<=[^よ]り))(?={_EARLIER})")
# Words that report the patient's own state. Only these make a clause today's observation, so a clause
# this list does not know (a visit, the weather, a delivery) never turns last week into today.
_FINDING = r"排便|排尿|便秘|下痢|発熱|嘔吐|嘔気|吐き気|むせ|ふらつき|転倒|疼痛|腰痛|頭痛|痛み|浮腫|むくみ|かゆみ|しびれ|咳|飲み忘れ|残薬|食欲|不眠"
_OBSERVED = re.compile(rf"全量|半量|少量|多量|完食|摂取(?!量|状況)|[0-9０-９]+(?:割|％|%|錠|包|kg|ｋｇ|ml|mL|cc)|良好|不良|変わりな|異常な"
                       r"|(?:増加|減少|低下|改善|悪化)(?:し|傾向|あり|$)|(?:服用|内服|中止|開始|再開|継続|休薬|増量|減量)(?:中|し|でき|な[しくい]|と(?!の|は)|$)"
                       rf"|(?:{_FINDING})(?:が|は|も)?(?:[0-9０-９]|あり(?!方)|あっ|ある|な[しくい]|見られ|みられ|続|$)|眠れ(?:て|た|な|ず)")
# Handing something over, explaining or asking is about the visit, whatever words it carries.
_ERRAND = re.compile(rf"説明|指導|依頼|予定|渡し|配薬|配達|届け|受け取|処方|かどうか|(?<!と)(?:{_TELL}|確認)")
_PATIENT_SAID = re.compile(r"(?:ご本人|本人|患者(?:さん|様)?|利用者(?:さん|様)?)(?:より|から|は|が)?[^。\n]{0,40}?"
                           r"(?:[」』]\s*と|と(?:話|言|訴|おっしゃ|の発言|の訴え))")
_HEARSAY = re.compile(r"とのこと|だそう|そうです|によると|によれば|と(?:聞|伺|言|話|訴)|(?:より|から)[^。\n]{0,30}?(?:報告|連絡|聴取|聞|伺)"
                      rf"|(?:{FAMILY_PERSON})(?:さん|様)?より")
_INFERRED = re.compile(r"疑い|かもしれ|可能性|思われ|推測|推定|だろう|でしょう|様子(?:です)?[。]?$|ようです|ようだ")
_NOT_CONTINUING = re.compile(r"続い(?:て(?:い)?(?:ない|ません|なかった)|ておら)")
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


def _masked(text):
    """The text without the words that look like a time and are not one, at the same positions."""
    return _NOT_A_TIME.sub(lambda m: "＊" * len(m.group()), text)


def _present(fact):
    """The fact's quote without the times that are not its own.

    A clause about 「先週」「前回」 is an aside when the same quote already reports today in a
    clause of its own (「本日は全量、先週は半量」, 「本日、中止（前回受診で指示）」). It is not one when
    today's clause holds no observation (「本日訪問」), when both stand in one clause, when it
    cites a record, or when only that clause names the drug or symptom the fact is about."""
    quote = fact.get("evidence") or fact.get("quote") or ""
    text = _masked(quote)
    names = [d["value"] for d in fact.get("details") or ()
             if d.get("key") in ("drug_name", "symptom", "observation_name") and d.get("value") in quote]
    cited = {m.start() for m in _QUOTED_RECORD.finditer(text)}
    todays = [m for m in _NOW.finditer(text) if not _is_telling(text, m)]
    breaks = list(_BREAK.finditer(text))
    for past in sorted((*_PAST.finditer(text), *_UNCHANGED.finditer(quote)), key=re.Match.start):
        start = max((b.end() for b in breaks if b.end() <= past.start()), default=0)
        stop = min((b.start() for b in breaks if b.start() >= past.end()), default=len(text))
        now = next((m for m in reversed(todays) if m.end() <= start), None)
        if past.start() in cited or now is None or any(name not in quote[:start] for name in names):
            continue
        if any(_OBSERVED.search(clause) and not _ERRAND.search(clause)
               for clause in _BREAK.split(text[now.end():start])):
            text = text[:past.start()] + _ASIDE * (stop - past.start()) + text[stop:]
    return text


def _timed(fact):
    """The fact without what the shared reading took from words that name no time.

    Its quote is read with and without them, and only the axes that differ are replaced, so
    what the reading took from the rest of the source (person, polarity) stays."""
    quote, temporal = fact.get("evidence") or "", fact.get("temporal") or {}
    masked = _present(fact)
    if not temporal or temporal.get("corrections") or masked == quote:
        return fact
    alone = {**fact, "evidence_span": [0, len(quote)]}
    before, after = (patient_context_projection.annotate(alone, text) for text in (quote, masked))
    return {**fact, "temporal": {**temporal, **{k: v for k, v in after.items() if v != before[k]}}}


def _projected(facts):
    """The facts as the shared projection reads them: without the asides about an earlier time.

    A quote that another report corrects keeps its own words, which are what binds the two."""
    named = {ref["quote"] for fact in facts for ref in (fact.get("temporal") or {}).get("corrections", ())}
    read = []
    for fact in facts:
        quote, text = fact.get("evidence") or "", _present(fact)
        if (_ASIDE in text and _ASIDE not in quote and quote not in named
                and not (fact.get("temporal") or {}).get("corrections")):
            spans = re.finditer(rf"[、，,\s]?[（(]?{_ASIDE}+[）)]?", text)
            cut = {at for span in spans for at in range(*span.span())}
            fact = {**fact, "evidence": "".join(c for at, c in enumerate(quote) if at not in cut)}
        read.append(fact)
    return read


def _is_telling(text, now):
    """Whether this time word is only when the statement was passed on."""
    if any(told.start("now") == now.start() for told in _TOLD.finditer(text)):
        return True
    if re.match(r"引用|転記", text[now.end():]) or (
            re.search(rf"{_RECORD}を[、\s]*$", text[:now.start()]) and re.match(_PASS_ON, text[now.end():])):
        return True
    end = min((at for mark in _SENTENCE_END if (at := text.find(mark, now.end())) >= 0), default=len(text))
    return bool(_ONLY_TOLD.match(text[now.end():end]))


def past_reference(fact, body=None):
    """The words that place a report at an undated earlier time (「先週」「5日の記録」), or None.

    An aside about an earlier time never does (``_present``). Otherwise the time word
    nearest the statement decides: its own quote first, then the words before
    it in the same sentence, then those after it. The day it was merely passed on does not
    count, and a written calendar date stays a date."""
    temporal = fact.get("temporal") or {}
    quote, before, after = _sentence(fact, body)
    if temporal.get("corrections") or (temporal.get("event_day") not in (None, temporal.get("posted_day"))
                                       and not re.search(r"昨日|明日", quote)):
        return None
    text = _masked(before + quote + after)
    text = text[:len(before)] + _present(fact) + text[len(before) + len(quote):]
    cues = {m.start(): m.group() for m in _PAST.finditer(text)}
    cues.update((m.start(), _CITED_TIME.match(text, m.start()).group()) for m in _QUOTED_RECORD.finditer(text))
    cues.update((m.start(), None) for m in _NOW.finditer(text) if not _is_telling(text, m))
    start, end = len(before), len(before) + len(quote)
    for low, high in ((start, end), (0, start), (end, len(text))):
        within = [at for at in cues if low <= at < high]
        if within:
            return cues[max(within)]
    return None


def _source_kind(fact, body):
    quote, before, after = _sentence(fact, body)
    text = _masked(before + quote + after)
    if _QUOTED_RECORD.search(text):
        return "quoted"
    if _PATIENT_SAID.search(text):
        return "patient_said"
    told = any(m["tell"] for m in _TOLD.finditer(text))
    return "hearsay" if told or _HEARSAY.search(text) else "direct"


def _subject(fact):
    """The person the record is about; a disagreement between the readings stays unknown."""
    subject = (fact.get("temporal") or {}).get("subject", fact.get("subject"))
    known = ("patient", "family", "other")
    reported = fact.get("reported_subject")
    if subject not in known or reported in known and reported != subject:
        return "unknown"
    return subject


def _day(temporal):
    if temporal.get("ongoing"):
        return temporal.get("state_day") or temporal.get("event_day")
    return temporal.get("event_day") or temporal.get("as_of_day")


def _state(fact, bucket, past):
    """One state word from the source's own time, polarity and relation, never from elapsed days."""
    t = fact.get("temporal") or {}
    day = _day(t)
    if bucket == "conflict":
        return "conflicting"
    if past:
        return "time_unknown"
    if bucket == "plan" or not t.get("unknown") and t.get("period") in ("planned", "conditional"):
        return "plan"
    if bucket == "history" and t.get("subject") in ("family", "other") and not fact.get("historical"):
        # The projection keeps every other person's record out of the patient's current state.
        # Its own time still decides whether that person's report is a past one.
        earlier = day and t.get("posted_day") and day < t["posted_day"] and not t.get("ongoing")
        bucket = ("unknown" if t.get("unknown") or not day else
                  "history" if t.get("period") != "current" or earlier else "current")
    if day is None:
        return "time_unknown"
    if bucket != "current":
        return "history" if bucket == "history" else "unconfirmed"
    if t.get("resolution") is True or t.get("use_state") == "stopped":
        return "ended"
    continuing = t.get("ongoing") and t.get("negated") is not True and not _NOT_CONTINUING.search(fact.get("evidence") or "")
    return "ongoing" if continuing else "latest"


def _values(details):
    """Written attributes with their unit; dates have their own field."""
    unit = next((d["value"] for d in details if d.get("key") == "unit"), None)
    return [{"key": d["key"], "value": d["value"], "unit": unit if d["key"] == "value" else None}
            for d in details if d.get("key") not in _DATE_KEYS | {"unit"}]


def _item_keys(fact, subject):
    text = fact.get("evidence") or fact.get("quote") or fact.get("text") or ""
    keys = []
    for key, categories in ITEMS.items():
        if fact.get("category") in categories and subject in _WISH_OWNER.get(key, (subject,)):
            words = categories[fact["category"]]
            if words is None or words.search(text):
                keys.append(key)
    return keys


def _row(fact, *, body, profession, state, past):
    t = fact.get("temporal") or {}
    quote = fact.get("evidence") or fact.get("quote") or fact.get("text") or ""
    day = None if past else _day(t)
    return {"state": state, "text": quote, "values": _values(fact.get("details") or []),
            "subject": _subject(fact), "profession": profession, "source_kind": _source_kind(fact, body),
            "observed_day": day, "observed_from": (t.get("event_day") if t.get("ongoing") and day
                                                   and (t.get("event_day") or day) < day else None),
            "observed_text": past, "recorded_at": fact.get("posted_at_ts"),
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
        fact = report["fact"]
        report["day"] = None if report["past"] else _day(fact.get("temporal") or {})
        report["matter"] = patient_context_projection.dependency_entity(fact)
        subject = _subject(fact)
        matters.setdefault((fact["category"], report["matter"], subject), []).append(report)
        if fact["id"] not in bound and _CORRECTING.search(fact.get("evidence") or ""):
            categories.setdefault((fact["category"], subject), []).append(report)
    for (category, matter, subject), rows in matters.items():
        standing = [r for r in rows if r["state"] in ("latest", "ongoing", "ended")]
        # A newer dated record that settles nothing still keeps an older one from being the last report.
        newest, last = max(((r["day"], r["state"]) for r in rows
                            if r["day"] and r["state"] not in ("plan", "time_unknown")
                            and r["day"] <= (r["fact"]["temporal"].get("posted_day") or r["day"])),
                           key=lambda pair: pair[0], default=(None, None))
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
    order = {key: n for n, key in enumerate(ITEMS)}
    rows.sort(key=lambda r: (r["observed_day"] or "", r["recorded_at"] or 0, r["message_id"] or 0), reverse=True)
    rows.sort(key=lambda r: (order[r["item"]], STATES.index(r["state"]) if by_state else 0))
    return rows


def project_items(facts, *, bodies=None, professions=None, dependency_losses=()) -> dict:
    """Item rows of current, source-checked facts. ``bodies`` and ``professions`` are keyed by message id.

    A report that quotes an earlier record is history to the shared projection, so the day it was
    posted never stands in for the day it was observed."""
    bodies, professions = bodies or {}, professions or {}
    facts = [_timed(fact) for fact in facts]
    past = {fact["id"]: past_reference(fact, bodies.get(fact.get("message_id"))) for fact in facts}
    facts = [{**fact, "historical": True} if past[fact["id"]] else fact for fact in facts]
    projection = patient_context_projection.project(_projected(facts), dependency_losses=dependency_losses)
    buckets = {fid: group for group, ids in projection["groups"].items() for fid in ids}
    revisions = [r for r in projection["relations"] if r["type"] in ("corrects", "retracts")]
    replaced = {relation["target_fact_id"] for relation in revisions}
    reports = [{"fact": fact, "past": past[fact["id"]],
                "state": _state(fact, buckets[fact["id"]], past[fact["id"]])}
               for fact in facts if fact["id"] not in replaced]
    _settle(reports, {relation["source_fact_id"] for relation in revisions})
    rows = []
    for report in reports:
        fact, mid = report["fact"], report["fact"].get("message_id")
        row = _row(fact, body=bodies.get(mid), profession=professions.get(mid),
                   state=report["state"], past=report["past"])
        rows += [{"item": key, **row, "values": list(row["values"])} for key in _item_keys(fact, row["subject"])]
    return {"rows": _ordered(_merge(rows), by_state=True), "replaced": len(replaced)}


def source_rows(items, *, professions=None) -> list:
    """The same items as plain records, newest first, when no published reading can give a state."""
    professions = professions or {}
    rows = []
    for item in items:
        if not item.get("category"):
            continue
        row = {**_row(item, body=None, profession=item.get("profession") or professions.get(item.get("message_id")),
                      state=None, past=past_reference(item)), "state": None}
        rows += [{"item": key, **row, "values": list(row["values"])} for key in _item_keys(item, row["subject"])]
    return _ordered(_merge(rows), by_state=False)
