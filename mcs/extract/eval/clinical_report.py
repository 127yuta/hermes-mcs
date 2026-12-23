"""Recognize a received clinical report in source text used for independent comparison."""
import re


RECORD = r"(?:記載|投稿|報告|内容|記録|情報|件|話|こと)"
REFERENCE_PREFIX = r"(?:先ほどの|先程の|上記の|直前の|先の|その|この)"
_REPORT_BACK_REFERENCE = re.compile(rf"{REFERENCE_PREFIX}(?:報告|連絡)")
REPORT_REFERENCE = re.compile(rf"(?:との|という)(?:{RECORD}|連絡)")
CONJUNCTION = r"(?:が|けど|けれど(?:も)?|ので|ため|から)"
# Require punctuation after a conjunction, so のでしょうか cannot end a received report.
CLAUSE_BREAK = rf"(?:{CONJUNCTION}[ \t　]*)?[、,，]"
_REPORT_RECEIVED = re.compile(
    r"\s*(?:です|でした|だ|だった"
    r"|(?:が|は|も)?(?:あり(?:ました|ます)?|あった|届(?:いた|きました|いてい(?:る|ます))|入(?:った|りました|ってい(?:る|ます)))"
    r"|(?:を|は|も)?(?:受け(?:た|ました|てい(?:る|ます))|(?:受領|確認)(?:した|しました|済み(?:です)?)))"
    rf"\s*(?:$|{CLAUSE_BREAK}\s*)")
_REPORT_NOUN = re.compile(rf"(?P<same>{REFERENCE_PREFIX})?(?:報告|連絡)")
STOPS = "。!?！？;；\n"
STATEMENT = re.compile(rf"[^{STOPS}\s][^{STOPS}]*[?？]?")
_WITHDRAWN = re.compile(r"取り?消|とりけ|撤回|白紙|見送|取り?やめ|とりやめ|誤記|訂正|誤り|間違|実際に?は")
_UNCONFIRMED = re.compile(
    r"\s*(?:し|する?|され|い|って)?(?:は|が|を)?(?:では|じゃ|して|て)?"
    r"(?:ない|ません|ありません|いない|いません|不要|予定|検討|未定|かどうか|かもしれ|(?:です|でした|ます|ました)か)")


def withdrawal_targets(sentence):
    """Yield affirmed corrections with the object before the marker and the offset after it."""
    if sentence.endswith(("?", "？")):
        return
    for marker in _WITHDRAWN.finditer(sentence):
        if _UNCONFIRMED.match(sentence, marker.end()):
            continue
        target = re.sub(r"(?:について|を|は|も|が|の|に)$", "", sentence[:marker.start()].rstrip())
        yield target.rstrip(), marker.end()


def _report_withdrawn(text, start):
    """A request for contact cannot change the referent of その報告. Another receipt can."""
    for statement in STATEMENT.finditer(text, start):
        sentence = statement[0].rstrip()
        if _REPORT_BACK_REFERENCE.match(sentence) and any(
                _REPORT_BACK_REFERENCE.fullmatch(target) for target, _ in withdrawal_targets(sentence)):
            return True
        if any(not noun["same"] and _REPORT_RECEIVED.match(sentence, noun.end())
               for noun in _REPORT_NOUN.finditer(sentence)):
            break
    return False


def received_report(text, reference, end):
    """Match the outer predicate of an affirmed report that has not been withdrawn."""
    received = _REPORT_RECEIVED.match(text, reference.end(), end)
    if not received or text.startswith(("?", "？"), received.end()):
        return None
    return None if _report_withdrawn(text, received.end()) else received
