"""Read medication reports for the clinical rollup, independently of stored overview facts."""
import re
from typing import NamedTuple

from extract_request_cues import _REQUEST_DIRECT, _REQUEST_END


# Accept only a direct service action, a stated time or a short adverb.
# Capturing arbitrary text up to 変更 would also consume a second predicate
# (配達を待ち…変更) and silently discard a dose in an unfamiliar unit.
_SERVICE_TIME = (
    r"(?:(?:今日|本日|明日|翌日|明後日|今週|来週|再来週|[月火水木金土日]曜(?:日)?)(?:の)?"
    r"(?:午前|午後|朝|昼|夕方|夜)?|午前|午後|朝|昼|夕方|夜"
    r"|(?:午前|午後)?\d{1,2}時(?:半|\d{1,2}分)?"
    r"|(?:服用|内服|服薬|投与|食事)(?:の|する|した|直)?(?:\d+(?:分|時間))?[前後])")
_SERVICE_TARGET = (
    r"(?:配達|配送|訪問|往診|受診|デイサービス|送迎|面会)(?:日時|日程?|時刻|時間帯?|予定|先)?"
    rf"(?:[をはもが][ \t　]*(?:{_SERVICE_TIME}[にへも])?(?:もう一度|再度|念のため)?|の?)"
    r"[ \t　]*")
# A complete instruction may be the antecedent of その量. A prefix alone
# suffices to withhold a wish, but never to bind another sentence to its dose.
_USE_VERB = r"(?:服用|内服|使用|投与)(?:は|を|も)?"
_USE_REPORT = re.compile(
    rf"{_USE_VERB}(?:して(?:いる|います|おります)|し(?:ました|た)|する|中(?:です)?|済み?)"
    r"|(?:飲んで|使って|[貼塗]って)(?:いる|います)|飲んだ|使った|[貼塗]った")
# Match only the ending of this predicate. In particular, neither から nor
# 確認しました asks a question, and a later request may concern another fact.
_UNCONFIRMED_END = re.compile(
    r"[ \t　]*(?:[?？]|(?:の|ん)?(?:でしょう|です)?か(?!ら|な[いく])"
    r"|(?:という|との|の|である)?可能性|(?:だ|のだ)?と思(?:われ|いま|う|って)"
    r"|よう(?:です|だ|に?と?(?:指示|命令|依頼|伝え|言わ|説明|勧め))"
    # The shared request cue accepts the stem いただけ. A completed
    # confirmation can report a fact; an inquiry about it cannot.
    r"|(?:こと|事|の|旨)[をはの]?(?:ご)?確認"
    r"(?!(?:を)?(?:して)?(?:いただけ|頂け)(?:ました|た)(?!か|[?？]))"
    rf"{_REQUEST_DIRECT})")
_NECESSITY = r"(?:こと[をはがも]?[ \t　]*)?(?:必要|不要)"
_USE_DIRECTIVE = re.compile(
    rf"{_USE_VERB}(?:(?:する|[がの])?{_NECESSITY}(?:です|[がは](?:あります|ありません|ある|ない))?"
    r"|(?:しないと|しなくては|しなくちゃ|しなければ|しなきゃ|せねば|しては)(?:いけません|いけない|なりません|ならない)"
    r"|(?:する?|しない)べき(?:です)?|したい(?:です)?|したくない(?:です)?|しないでください|してください)")


_INTAKE_TIME = (
    r"(?:朝|昼|夕)食(?:前|後)|就寝前|起床時|今?[朝昼夕晩夜]"
    r"|(?<!\d)(?:午[前後])?(?:[01]?\d|2[0-3])(?:時(?:[0-5]?\d分|半)?|[:：][0-5]\d)")
_BEFORE_DRUG = re.compile(
    rf"(?:^|本日|今日|[。．！!?？;；\n、，, \t　はがの])(?P<when>{_INTAKE_TIME})(?:に|は|の|分の)?[、，,]?[ \t　]*\Z")
_AFTER_DRUG = re.compile(rf"(?P<when>{_INTAKE_TIME})(?:に|は|の)?[ \t　]*(?=服用|内服|投与|使用|飲|使)")


def preceding_time(body, name_start):
    """Return only a time immediately before this occurrence of the drug."""
    match = _BEFORE_DRUG.search(body, 0, name_start)
    return match["when"] if match else None


def _occasion(value):
    """Keep patient-written occasions distinct without assigning times to meals."""
    if value is None:
        return None
    clock = re.fullmatch(r"(午[前後])?(\d+)(?:時|[:：])(\d+|半)?分?", value)
    if clock:
        hour = int(clock[2])
        if clock[1] and hour <= 12:
            hour = hour % 12 + (12 if clock[1] == "午後" else 0)
        return (hour, 30 if clock[3] == "半" else int(clock[3] or 0))
    return value.removeprefix("今")


class Mention(NamedTuple):
    predicate: str
    occasion: str | tuple[int, int] | None
    service_action: bool
    instruction_changed: bool


def use_predicate(tail, schema):
    """Return the predicate bound to this medication, including an optional dose and time."""
    lead = re.match(rf"{schema.RX_PARTICLE}{schema.RX_DOSE}{schema.RX_PARTICLE}(?:で)?", tail)
    after = _AFTER_DRUG.match(tail, lead.end())
    return tail[(after or lead).end():], after


def qualified_report(predicate, scope):
    """A question, instruction or possibility is not a report of administration."""
    report = scope._AXIS13_USE_DENIED.match(predicate) or _USE_REPORT.match(predicate)
    return bool(report and _UNCONFIRMED_END.match(predicate, report.end()))


def mention(fact, action, *, schema):
    """Read only the time adjacent to this drug or its own use predicate."""
    quote = fact.get("evidence") or ""
    name = next((d["value"] for d in fact.get("details", ()) if d["key"] == "drug_name"), None)
    if not fact.get("temporal") or fact["temporal"].get("corrections") or not name or quote.count(name) != 1:
        return None
    prefix, _, tail = quote.partition(name)
    predicate, after = use_predicate(tail, schema)
    before = fact.get("preceding_intake") or preceding_time(prefix, len(prefix))
    when = _occasion(after["when"] if after else before)
    service = changed = False
    if action.search(quote):
        sentences = re.split(r"[。．！!?？;；\n、，,]", quote)
        service = all(not action.search(s) if name in s else service_actions_only(s, action) for s in sentences)
        # A request followed directly by a revised instruction does not
        # report the requested amount, even if the new dose was then taken.
        directive = _USE_DIRECTIVE.match(predicate)
        changed = bool(directive and re.match(
            rf"(?:が[、，,]?|[。．;；\n])\s*(?:医師[はがの])?指示(?:量|内容)?[をはがもで]?"
            rf"{schema.RX_DOSE_ONE}(?:に|へ)変更", predicate[directive.end():]))
    return Mention(predicate, when, service, changed)


def service_actions_only(sentence, action):
    """Discount a separate sentence only when every action has a non-drug target."""
    actions = {hit.end() for hit in action.finditer(sentence)}
    if not actions:
        return True
    services = re.finditer(rf"{_SERVICE_TARGET}(?:{action.pattern})", sentence)
    return actions == {match.end() for match in services}


def following_dose_report(fact, action, *, scope, schema):
    """Only an adjacent, explicit report about the same dose can supply polarity."""
    if (fact.get("open_medication_quote") or fact.get("reported_subject") in ("family", "other")
            or fact["temporal"].get("subject") != "patient" or fact["temporal"].get("unknown")):
        return None
    doses = [d["value"] for d in fact["details"] if d["key"] == "actual_dose"]
    if len(doses) != 1 or not isinstance(doses[0], str) or not re.fullmatch(schema.RX_DOSE_ONE, doses[0]):
        return None
    name = next(d["value"] for d in fact["details"] if d["key"] == "drug_name")
    tail = fact["evidence"].partition(name)[2]
    # Bind the complete first predicate. An intervening name, dose or clause
    # can change what その量 refers to, even if the second sentence is clear.
    lead = re.match(rf"{schema.RX_PARTICLE}{re.escape(doses[0])}{schema.RX_PARTICLE}(?:で)?", tail)
    if not lead:
        return None
    sentences = re.split(r"[。．！!;；\n]\s*", tail[lead.end():].strip())
    if len(sentences) < 2 or not _USE_DIRECTIVE.fullmatch(sentences[0].strip()):
        return None
    for extra in sentences[2:]:
        if extra.strip() and not re.fullmatch(
                rf"(?:(?:{scope.MEDICATION_REFERENCE.pattern})の|{_SERVICE_TIME}に)?"
                rf"{_SERVICE_TARGET}(?:{action.pattern})(?:しました|します|です)?", extra.strip()):
            return None
    statement = sentences[1].strip()
    report = re.fullmatch(
        rf"(?:本人(?:は|が))?(?:(?:{scope.MEDICATION_REFERENCE.pattern})(?:を|は|も)?)?"
        r"(?:その(?:用)?量|同量)で(?P<use>(?:服用|内服|使用|投与)"
        r"(?:しました|した|しています|している|中(?:です)?|していません|していない))", statement)
    if not report:
        return None
    return scope.source_polarity(statement, 0, report.end(), target_end=report.start("use"), medication=True)


def unconfirmed_predicate(predicate, *, scope, use_unconfirmed, has_action=False):
    """Separate instructions, requests and conditions from actual use or nonuse."""
    if qualified_report(predicate, scope):
        return True
    if has_action:
        return False
    verb = re.match(_USE_VERB, predicate)
    if verb and (_USE_DIRECTIVE.fullmatch(re.split(r"[。．！!;；\n]", predicate, maxsplit=1)[0].strip())
                 or use_unconfirmed(predicate)):
        return True

    obligation = r"(?:いけ(?:な|ませ|ず)|な(?:ら(?:な|ず)|りませ)|だめ|ダメ|駄目)"
    # A predicate grants permission. An adjective before a noun (良い状態)
    # describes the outcome of nonuse and leaves the report in scope.
    non_obligation = (r"(?:(?:いい|よい|良い)(?=$|[\s、，,。．！？!?;；]|です|でしょう|と|か|そう|らしい|ので|のです)"
                      r"|(?:かまわ|構わ)(?:な|ず)|(?:かまい|構い)ませ)")
    advice = r"(?:ほう|方)が(?:いい|よい|良い)"

    # Use the source reader's full denial, including particles (服用はしない).
    # Polarity alone also accepts した in したい and したことはありません.
    denial = scope._AXIS13_USE_DENIED.match(predicate)
    if verb and predicate.startswith("した", verb.end()):
        if denial or re.match(rf"し(?:た(?:い|く|かった|予定|つもり)|{scope.CONDITION_LINK})",
                              predicate[verb.end():]):
            return True
    if denial:
        end = denial.end()
        denied, after = predicate[:end], predicate[end:]
        # Double-negation obligation (しないといけません / しなくてはならない) and
        # non-obligation/advice (しないでよいです) are not reports of nonuse;
        # しないと話した / しないで過ごした / しないで良かった still are.
        if (denied.endswith("ない")
                and re.match(
                    rf"[ \t　]*(?:と[ \t　]*{obligation}|でも?[ \t　]*{non_obligation}|{advice}|べき|{_NECESSITY})",
                    after)):
            return True
        if (denied.endswith("なく")
                and re.match(
                    rf"[ \t　]*(?:(?:ては|ちゃ)[ \t　]*{obligation}|(?:ても?|とも)[ \t　]*{non_obligation})",
                    after)):
            return True
        # Bind the request directly to nonuse, never to a later action (連絡してほしい).
        request = re.match(rf"[ \t　]*(?:で|ように?)[ \t　]*({_REQUEST_END})", after)
        if request:
            # しないでいただけです reports nonuse. しないでいただけますか asks for it.
            return (request[1] not in ("いただけ", "頂け")
                    or predicate.startswith(("ますか", "ませんか", "ると"), end + request.end()))
    else:
        if verb:
            rest = predicate[verb.end():]
            if re.match(
                rf"(?:[がの]?(?:必要|不要)|すべき|(?:(?:してい?|し)な(?:ければ|きゃ)|せねば)"
                rf"|し(?:ては|ちゃ)[ \t　]*{obligation})", rest,
            ):
                return True
            form = re.match(r"する|した|している", rest)
            if not form:
                return False
            end, base = verb.end() + form.end(), form[0] == "する"
        else:
            if re.match(
                rf"(?:(?:(?:飲ま|使わ|[貼塗]ら)|(?:飲んで|使って|[貼塗]って)い?)(?:なければ|なきゃ)"
                rf"|(?:飲ま|使わ|[貼塗]ら)ねば"
                rf"|(?:飲ん(?:では|じゃ)|(?:使っ|[貼塗]っ)(?:ては|ちゃ))[ \t　]*{obligation})", predicate,
            ):
                return True
            form = re.match(r"(?P<base>飲む|使う|[貼塗]る)|(?:飲んだ|使った|[貼塗]った)|(?:飲んで|使って|[貼塗]って)いる",
                            predicate)
            if not form:
                return False
            end, base = form.end(), bool(form["base"])
        if base and re.match(rf"[ \t　]*(?:{_NECESSITY}|べき)", predicate[end:]):
            return True
        if re.match(rf"[ \t　]*{advice}", predicate[end:]):
            return True
    # A later wish or condition must not suppress an actual report.
    return re.match(rf"[ \t　]*(?:(?:ことを?|ように?)[ \t　]*希望|{scope.CONDITION_TIME}|{scope.CONDITION_LINK})",
                    predicate[end:]) is not None
