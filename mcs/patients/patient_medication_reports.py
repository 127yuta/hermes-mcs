"""Read medication reports for the clinical rollup, independently of stored overview facts."""
import re

from clinical_scope import source_polarity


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
    rf"(?:[をはもが][ \t　]*(?:{_SERVICE_TIME}[にへ])?(?:もう一度|再度|念のため)?|の?)"
    r"[ \t　]*")
# A complete instruction may be the antecedent of その量. A prefix alone
# suffices to withhold a wish, but never to bind another sentence to its dose.
_USE_VERB = r"(?:服用|内服|使用|投与)(?:は|を|も)?"
_NECESSITY = r"(?:こと[をはがも]?[ \t　]*)?(?:必要|不要)"
_USE_DIRECTIVE = re.compile(
    rf"{_USE_VERB}(?:(?:する|[がの])?{_NECESSITY}(?:です|[がは](?:あります|ありません|ある|ない))?"
    r"|(?:しないと|しなくては|しなくちゃ|しなければ|しなきゃ|せねば|しては)(?:いけません|いけない|なりません|ならない)"
    r"|(?:する?|しない)べき(?:です)?|したい(?:です)?|したくない(?:です)?|しないでください|してください)")


def service_actions_only(sentence, action):
    """Discount a separate sentence only when every action has a non-drug target."""
    actions = {hit.end() for hit in action.finditer(sentence)}
    if not actions:
        return True
    services = re.finditer(rf"{_SERVICE_TARGET}(?:{action.pattern})", sentence)
    return actions == {match.end() for match in services}


def following_dose_report(fact, action):
    """Only an adjacent, explicit report about the same dose can supply polarity."""
    from clinical_scope import MEDICATION_REFERENCE
    from extract_schema import RX_DOSE_ONE, RX_PARTICLE

    if (fact.get("open_medication_quote") or fact.get("reported_subject") in ("family", "other")
            or fact["temporal"].get("subject") != "patient" or fact["temporal"].get("unknown")):
        return None
    doses = [d["value"] for d in fact["details"] if d["key"] == "actual_dose"]
    if len(doses) != 1 or not isinstance(doses[0], str) or not re.fullmatch(RX_DOSE_ONE, doses[0]):
        return None
    name = next(d["value"] for d in fact["details"] if d["key"] == "drug_name")
    tail = fact["evidence"].partition(name)[2]
    # Bind the complete first predicate. An intervening name, dose or clause
    # can change what その量 refers to, even if the second sentence is clear.
    lead = re.match(rf"{RX_PARTICLE}{re.escape(doses[0])}{RX_PARTICLE}(?:で)?", tail)
    if not lead:
        return None
    sentences = re.split(r"[。．！!;；\n]\s*", tail[lead.end():].strip())
    if len(sentences) < 2 or not _USE_DIRECTIVE.fullmatch(sentences[0].strip()):
        return None
    for extra in sentences[2:]:
        if extra.strip() and not re.fullmatch(
                rf"(?:(?:{MEDICATION_REFERENCE.pattern})の|{_SERVICE_TIME}に)?"
                rf"{_SERVICE_TARGET}(?:{action.pattern})(?:しました|します|です)?", extra.strip()):
            return None
    statement = sentences[1].strip()
    report = re.fullmatch(
        rf"(?:本人(?:は|が))?(?:(?:{MEDICATION_REFERENCE.pattern})(?:を|は|も)?)?"
        r"(?:その(?:用)?量|同量)で(?P<use>(?:服用|内服|使用|投与)"
        r"(?:しました|した|しています|している|中(?:です)?|していません|していない))", statement)
    if not report:
        return None
    return source_polarity(statement, 0, report.end(), target_end=report.start("use"), medication=True)


def unconfirmed_predicate(predicate):
    """Separate instructions, requests and conditions from actual use or nonuse."""
    from clinical_scope import CONDITION_LINK, CONDITION_TIME, _AXIS13_USE_DENIED
    from extract_med_grounding import use_unconfirmed
    from extract_request_cues import _REQUEST_END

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
    denial = _AXIS13_USE_DENIED.match(predicate)
    if verb and predicate.startswith("した", verb.end()):
        if denial or re.match(rf"し(?:た(?:い|く|かった|予定|つもり)|{CONDITION_LINK})",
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
    return re.match(rf"[ \t　]*(?:(?:ことを?|ように?)[ \t　]*希望|{CONDITION_TIME}|{CONDITION_LINK})",
                    predicate[end:]) is not None
