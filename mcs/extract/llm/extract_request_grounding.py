"""依頼項目が本文の依頼表現・宛先・取消しと対応しているかを判定する。"""
import re
import unicodedata

import clinical_dates
import clinical_scope
import clinical_values
from mcs_util import locate_quote_span


def _listed_request_covers(action, text):
    """Match explicitly requested confirmation/contact lists by full target names."""
    if not isinstance(action, str) or not isinstance(text, str) or not re.search(
            r"(?:お願い(?:します|いたします)?|(?:して)?ください|(?:して)?下さい)\s*$", text):
        return False
    source = clinical_values.request_action_key(text.replace("、", "と").replace(",", "と"))
    source = re.sub(rf"^(?:{clinical_scope.FAMILY_PERSON}|{clinical_scope.OTHER_PERSON})"
                    r"(?:が|は|から|より|の(?:依頼|報告)(?:で|を受け))"
                    r"(?=(?:ご本人|本人|患者|利用者)の)", "", source)
    source = re.sub(r"^(?:ご本人|本人|患者|利用者)の", "", source)
    parts = re.split(r"(?<=確認)と|(?<=連絡)と", source)
    if len(parts) < 2 or any(not re.fullmatch(
            r"[一-龥々ぁ-んァ-ヶーA-Za-z0-9]{1,40}(?:確認|連絡)", part)
            or re.search(r"終え|済み|完了|不要|しない|しません|中止|取消|撤回", part) for part in parts):
        return False
    aliases = {"血圧の記録": "血圧記録", "血糖の記録": "血糖記録"}
    normalized = [aliases.get(part[:-2], part[:-2]) + part[-2:] for part in parts]
    wanted = clinical_values.request_action_key(action)
    if wanted.endswith(("確認", "連絡")):
        wanted = aliases.get(wanted[:-2], wanted[:-2]) + wanted[-2:]
    if wanted in normalized:
        return True
    if len({part[-2:] for part in normalized}) != 1:
        return False
    combined = "と".join([*(part[:-2] for part in normalized[:-1]), normalized[-1]])
    return wanted == combined


def _request_start(body, start, floor=0):
    return max(floor, max(body.rfind(mark, floor, start) for mark in "。！？!?;；\n") + 1)


_STAFF_ADDRESS = re.compile(rf"\s*(?P<role>{clinical_scope.STAFF_PERSON})(?:へ|宛)[：:、,]\s*")
_CONTACT = re.compile(r"連絡|報告|伝え|知らせ")
_HEADER_PERSON = rf"(?:{clinical_scope.STAFF_PERSON}|{clinical_scope.FAMILY_PERSON}|[^\s:：、,，。]{{1,12}}(?:さん|様|先生))"
_SENDER_LINE = rf"{_HEADER_PERSON}(?:より|から)[:：、,，。]?"
_ADDRESS_LINE = rf"{_HEADER_PERSON}(?:へ|宛)(?:質問です)?[:：、,，。]?"
_REQUEST_HEADER = re.compile(rf"(?:{_SENDER_LINE}(?:\s*{_ADDRESS_LINE})?|{_ADDRESS_LINE})")


def request_lead(body, assertion):
    """Read the action segment's own prefix and at most an immediately adjacent header.

    Work in original offsets so including or omitting the header in the model's
    quote makes no difference. A blank line or a line of prose breaks the link.
    """
    start = assertion[3] - len(assertion[0])
    line = body.rfind("\n", 0, start) + 1
    lead = body[line:start]
    if not line or lead.strip():
        return lead
    previous = body.rfind("\n", 0, line - 1) + 1
    header = body[previous:line - 1].strip()
    if not _REQUEST_HEADER.fullmatch(header):
        return lead
    if previous and re.fullmatch(_ADDRESS_LINE, header):
        sender = body[body.rfind("\n", 0, previous - 1) + 1:previous - 1].strip()
        if re.fullmatch(_SENDER_LINE, sender):
            return sender + "\n" + header
    return header


def _foreign_request_target(body, quote, *, addressee=None, published_v12=False):
    """Hold an explicit other-person target, including its earlier list owner."""
    span = locate_quote_span(body, quote) if isinstance(body, str) and isinstance(quote, str) else None
    if span is None:
        return False
    left = _request_start(body, span[0])
    right = min((pos for mark in "。！？!?;；\n" if (pos := body.find(mark, span[1])) >= 0), default=len(body))
    sentence = body[left:right]
    address = _STAFF_ADDRESS.match(sentence)
    owner = rf"(?:{clinical_scope.FAMILY_PERSON}|{clinical_scope.OTHER_PERSON})(?:さん|様)?の"
    for match in re.finditer(owner, sentence):
        rest = sentence[match.end():]
        actor = re.match(r"(?:依頼|報告)(?:で|を受け)(?=(?:ご本人|本人|患者|利用者)の)", rest)
        if not actor:
            return True
    recipient = rf"(?:{clinical_scope.FAMILY_PERSON}|{clinical_scope.OTHER_PERSON})(?:さん|様)?に"
    for match in re.finditer(recipient, sentence):
        rest = sentence[match.end():]
        # A proposal to a colleague is a communication, provided the post separately
        # addresses the professional being asked to make the proposal.
        if (not published_v12 and address and addressee
                and re.fullmatch(re.escape(addressee) + r"(?:さん|様)?", address["role"])
                and re.fullmatch(clinical_scope.STAFF_PERSON + "に", match[0])
                and re.match(r"提案して(?:ください|下さい)", rest)):
            continue
        # An earlier consultation names a professional to contact, not the
        # patient for the next action. Keep the other-person check on both sides.
        if (not published_v12 and re.fullmatch(clinical_scope.STAFF_PERSON + "に", match[0])
                and rest.startswith("相談") and _PRIOR_ACTION.match(rest)):
            continue
        if published_v12:
            if not re.match(r"(?:ご本人|本人|患者|利用者)の|(?:連絡|報告|伝え)", rest):
                return True
        elif not re.match(r"(?:ご本人|本人|患者|利用者)の", rest) and not _CONTACT.match(rest):
            return True
    return False


_VISIT = r"(?:次回|本日|明日)(?:の)?(?:訪問|往診|診察)(?:で|時に)"


def addressed_visit(prefix, recipient=None):
    """Recognize a request addressed to a professional for a specific visit."""
    worker = re.escape(recipient) if recipient else clinical_scope.STAFF_PERSON
    return bool((not recipient or re.fullmatch(clinical_scope.STAFF_PERSON, recipient))
                and re.fullmatch(rf"{worker}(?:さん|様)?は{_VISIT}", prefix))


def request_recipient_supported(recipient, lead, quote, kind):
    """Bind a recipient to the request itself, falling back to its immediately preceding address."""
    name = re.escape(recipient) + r"(?:さん|様)?"
    sentence = lead[_request_start(lead, len(lead)):] + quote
    # Look at the whole prefix, including text outside a short evidence quote.
    # The person contacted during a visit is not the addressee of the instruction.
    if kind == "request" and (visit := re.match(rf"\s*({clinical_scope.STAFF_PERSON}は{_VISIT})", sentence)):
        return addressed_visit(visit[1], recipient)
    address = _STAFF_ADDRESS.match(sentence)
    if address:
        if not re.fullmatch(name, address["role"]):
            return False
        # Two adjacent addressees are ambiguous unless the second is explicitly
        # the person to be contacted. The result must not depend on quote length.
        second = re.match(rf"{clinical_scope.STAFF_PERSON}(?:へ|宛)", sentence[address.end():])
        if second:
            return bool(_CONTACT.match(sentence, address.end() + second.end()))
    if re.search(name + r"(?:へ|に|宛|まで|[、,])", quote):
        return True
    if re.search(r"(?:さん|様|先生|師|医|員|長|者|方)(?:へ|宛)", quote):
        return False
    prefix = r"\s*(?:[^\s:：、,。]{1,12}(?:さん|様)?(?:より|から)[:：、,。]?\s*)?"
    ending = r"(?:へ|宛)[:：、,。]?\s*"
    if kind == "question":
        ending = r"(?:へ|宛)(?:質問です。)?[:：、,。]?\s*"
    return re.search(r"(?:^|[。！？!?;；\n])" + prefix + name + ending + r"\Z", lead) is not None


# 38度以上で / 38度以上は / 38度を超えると have no separate なら or 場合.
_THRESHOLD_LINK = rf"(?:{clinical_scope.CONDITION_THRESHOLD})(?<=[ではと])"
_THRESHOLD_END = re.compile(_THRESHOLD_LINK + r"[ \t　]*+[、,，]?[ \t　]*$")
_REQUEST_CONDITION = re.compile(
    rf"(?:{clinical_scope.CONDITION_TIME}|の際)"
    r"(?:以外|を除き|に限らず|に限り|に限って|でなければ|ではなく|でも)?(?=は|には|に|[、,，\s]|$)"
    rf"|{clinical_scope.CONDITION_LINK}|{_THRESHOLD_LINK}")
_ACTION_LINK = r"(?P<verb>連絡|報告|相談|確認|測定|計測|検温|記録|訪問|対応|実施)し(?:て)?"
_PRIOR_ACTION = re.compile(_ACTION_LINK + r"[ \t　]*(?:[、,，]|\r?\n)\s*")
_CONTINUED_ACTION = re.compile(rf"(?P<link>{_ACTION_LINK}[、,，]?)[ \t　]*\r?\n[ \t　]*")
_FINDING = rf"(?:もし)?(?:(?:ご?本人|患者|利用者)(?:に|が|の))?({'|'.join(map(re.escape, clinical_scope.SYMPTOMS))})"
_NEW_FINDING = re.compile(
    _FINDING + r"(?:の|い|け|し|した|(?:が|も)?(?:あ|ある|出|出た|起き|出現し|続い|続く|みられ|みられる))?")
_BRANCH = re.compile(
    _FINDING + r"(?:が)?(?:(?P<negative>なければ|ない場合|なしなら|なしの場合)|したら|なら|の場合|あれば|ある場合|出たら)")
_COURTESY_INTRO = re.compile(r"念の(?:ため|為)[、,，]\s*$")
_DAY = (r"(?:本日|今日|明日|明朝|明後日|翌日|次回|(?:今週|来週)(?:の?[月火水木金土日]曜日?)?"
        r"|(?P<date>(?:\d{4}[-/年])?\d{1,2}[/月-]\d{1,2}日?))")
_HOUR = r"(?:午前中?|午後|朝|昼|夕方|夜|正午|(?:午前|午後)?(?:[01]?\d|2[0-3])(?:時(?:[0-5]?\d分)?|:[0-5]\d))"
_SCHEDULE = re.compile(rf"(?:{_DAY}(?:の?{_HOUR})?|{_HOUR})(?:中|まで(?:に)?|に)?")


def follows_threshold(text, action):
    """Check the original units and boundary, before request_action_key folds ℃ to °c."""
    span = locate_quote_span(text, action, dashes=True)
    return span is not None and _THRESHOLD_END.search(text, 0, span[0]) is not None


def join_condition_lines(value):
    """Keep the field single-line and leave the verbatim multiline evidence untouched."""
    if isinstance(value, str) and "\n" in value:
        return _CONTINUED_ACTION.sub(r"\g<link>", value)
    return value


def _independent_trigger(body, left, previous, action, following):
    """Only detach a new trigger. A threshold or an unnamed result may depend on the preceding action."""
    communication = action["verb"] in ("連絡", "報告", "相談")
    if communication and re.fullmatch(r"(?:平常|通常|平熱)の?", body[action.end():following.start()]):
        return True
    # Only opposite branches of the same explicit finding can split here.
    # A measurement or a follow-up such as 発熱が続いたら still needs the first condition.
    if communication and (after := _BRANCH.fullmatch(body, action.end(), following.end())):
        header = _REQUEST_HEADER.match(body, left, previous.start())
        before = _BRANCH.fullmatch(body, header.end() if header else left, previous.end())
        if before and before[1] == after[1] and bool(before["negative"]) != bool(after["negative"]):
            return True
    finding = _NEW_FINDING.fullmatch(body, action.end(), following.start())
    if not finding or body.find(finding[1], left, action.start()) >= 0:
        return False
    # A finding can itself be the result of taking a reading (検温して、高熱なら).
    return communication or finding[1] not in ("発熱", "お熱", "高熱", "低血糖", "頻脈", "徐脈", "不整脈", "体重減少")


def _condition_bounds(body, start, action_end):
    """Locate the first and last required qualifiers, even outside a short evidence quote."""
    left = _request_start(body, start)
    # A wrapped action (測定して、\n) continues the instruction. A blank
    # line, a completed sentence or an unrelated line breaks the chain.
    while left and body[left - 1] == "\n":
        previous = _request_start(body, left - 1, body.rfind("\n", 0, left - 1) + 1)
        if not _CONTINUED_ACTION.search(body, previous, left):
            break
        left = previous
    markers = _REQUEST_CONDITION.finditer(body, left, action_end)
    first = next(markers, None)
    if first is None:
        return None
    last = first
    for following in markers:
        if following.end() <= start:
            for action in _PRIOR_ACTION.finditer(body, last.end(), following.start()):
                if _independent_trigger(body, left, last, action, following):
                    left, first = action.end(), following
        last = following
    return left, first.start(), last.end()


def _valid_schedule(text):
    when = _SCHEDULE.fullmatch(clinical_values.fold_width(text).strip())
    return bool(when and (not when["date"] or clinical_dates.written_day(when["date"])))


def _before_schedule(prefix, due_text):
    """Only a separate time phrase can be omitted from a quoted condition."""
    if not due_text:
        return prefix
    span = locate_quote_span(prefix, due_text, dashes=True)
    if not span or not re.fullmatch(r"[ \t　]*[、,，]\s*", prefix[span[1]:]):
        return prefix
    if not _valid_schedule(prefix[slice(*span)]):
        return prefix
    return prefix[:span[0]].rstrip()


def deadline_evidence(quote, condition, *, covered):
    """Keep each part outside the trigger verbatim. An incomplete trigger may also own its prefix."""
    span = locate_quote_span(quote, condition, dashes=True) if condition else None
    if not span:
        return (quote,)
    start, end = span
    if not covered:
        return (quote[end:],)
    # A model may repeat the separate date in both fields (明日、発熱したら).
    separator = re.search(r"[、,，]", quote[start:end])
    if separator and _valid_schedule(quote[start:start + separator.start()]):
        start += separator.start()
    return quote[:start], quote[end:]


def deadline_dates(quote):
    """Absolute dates explicitly used as deadlines in the request."""
    normalized = unicodedata.normalize("NFKC", quote)
    return {clinical_dates.absolute_date(m[0]) for m in re.finditer(
        r"[0-9]{4}[-/年][0-9]{1,2}[-/月][0-9]{1,2}(?![0-9])", normalized)
        if re.match(r"日?(?:まで|を期限|が期限|を締切|に(?:は)?[^、,。]{0,60}(?:確認|連絡|送付|提出|教え))",
                    normalized[m.end():])
        or re.search(r"(?:期限|締切|期日)(?:は|が|[:：])?\s*$", normalized[:m.start()])}


def grounded_request_condition(body, assertion, evidence, condition, *, due_text=None, published_v12=False):
    """Return the quoted condition and whether it covers the prerequisites of this action."""
    quote, start, action_end, right = assertion
    bounds = None if published_v12 else _condition_bounds(body, start, action_end)
    if not condition:
        return None, bounds is None
    offset = right - len(quote)
    # The action finder splits 確認し、…連絡 into two segments. A single condition
    # can span both, but only within the same sentence and the actual evidence.
    if bounds and bounds[1] < offset < bounds[2] and len(evidence) > len(quote):
        span = locate_quote_span(body, evidence, dashes=True)
        if span is not None:
            offset = max(bounds[0], span[0])
            quote = body[offset:right]
    inner = locate_quote_span(quote, condition, dashes=True)
    if inner is None:
        return None, False
    begin, end = offset + inner[0], offset + inner[1]
    value = join_condition_lines(body[begin:end])
    if bounds is None:
        return value, True
    left, first, last = bounds
    if not left <= begin < first or end < last:
        return value, False
    # A comma can join a threshold to the following condition (38度以上、かつ…).
    # A measurement name can precede a complete numeric threshold. Check
    # the original prefix even when it is outside the evidence quote.
    prefix = clinical_scope.condition_prefix(body[left:begin], value)
    prefix = prefix.strip().removesuffix("もし").rstrip()
    prefix = _COURTESY_INTRO.sub("", prefix).rstrip()
    prefix = _before_schedule(prefix, due_text)
    return value, not prefix or bool(_REQUEST_HEADER.fullmatch(prefix))


def _request_expression_covers(body, assertion, action, kind, *, published_v12=False):
    """Require an action-bound positive request, question or self-plan in its source sentence."""
    if not isinstance(body, str) or not isinstance(action, str):
        return False
    start, end = assertion[1:3]
    left = _request_start(body, start)
    right = min((pos for mark in "。！？!?;；\n" if (pos := body.find(mark, end)) >= 0), default=len(body))
    sentence = body[left:right]
    markers = {
        "request": r"(?:してください|して下さい|ください|下さい|お願い(?:します|いたします|致します|したいです|したい|できますか|できませんか)|"
                   r"してほしい|して欲しい|(?:して)?(?:いただけ|頂け|もらえ)(?:ますか|ませんか|ると(?:助かります|幸いです|ありがたいです)))",
        "question": r"(?:してください|して下さい|ください|下さい|お願い(?:します|いたします|致します|できますか|できませんか)|"
                    r"(?:して)?(?:いただけ|頂け|もらえ)(?:ますか|ませんか)|できますか|しますか|ですか|でしょうか)",
        # お願いします asks the reader; its します is no plan of the writer's.
        "self_plan": r"(?:する予定です|する予定|(?<!お願い)(?:します|いたします))",
    }
    wanted = clinical_values.request_action_key(action)
    if not wanted:
        return False
    if published_v12:
        markers["self_plan"] = r"(?:する予定です|する予定|します|いたします)"
    # The optional kind describes the request; only an explicit kind permits self-plan wording.
    pattern = markers[kind] if kind in markers else "(?:" + markers["request"] + "|" + markers["question"] + ")"
    for marker in re.finditer(pattern + r"(?![一-龥々ぁ-んァ-ヶーA-Za-z0-9])", sentence):
        if marker.start() < start - left:
            continue
        # A request form that is itself denied or quoted as absent is no request.
        if re.match(r"[、,]?\s*(?:という|との)?(?:依頼|お願い|要望)(?:は|も|では|じゃ)?(?:ありません|ない|ございません|なし)",
                    sentence[marker.end():]):
            continue
        phrase = sentence[:marker.end()]
        if _listed_request_covers(action, phrase):
            return True
        # Courtesy adverbs between the action and the request form name no other action.
        between = re.sub(r"(?:(?:どうぞ)?(?:よろしく|宜しく)|至急|早めに|念のため|再度)$", "",
                         sentence[start - left:marker.start()])
        preceding = clinical_values.request_action_key(between).rstrip("をの")
        if preceding.endswith(wanted) and preceding.count(wanted) == 1:
            return True
        if published_v12:
            continue
        if kind == "request" and marker[0] in ("ください", "下さい") and preceding == wanted + "て":
            return True  # 知らせてください may quote the action with or without the linking て.
        if kind == "question" and marker[0] == "できますか" and preceding == wanted + "は":
            return True
        if (kind == "question" and marker[0] in ("ですか", "でしょうか")
                and re.fullmatch(re.escape(wanted) + r"(?:は|を)(?:(?:再開|開始|継続|中止)して(?:も)?[よ良]い|可能)", preceding)):
            return True
    return False


def _adjacent_request_cancellation(body, assertion):
    """Hold a request when its next sentence explicitly cancels that request."""
    if not isinstance(body, str):
        return False
    start = assertion[1]
    boundary = re.search(r"[。！？!?;；\n]", body[start:])
    if boundary is None:
        return False
    following = body[start + boundary.end():].lstrip()
    return bool(re.match(
        r"(?:その依頼|上記の依頼|先ほどの依頼|そのお願い)(?:を|は)"
        r"(?:取り消しました|取り消した|取消しました|取消した|撤回しました|撤回した|"
        r"キャンセルしました|キャンセルした)(?=。|$)", following))


def _direct_request_covers(action, text):
    """Match a written positive request after a patient owner or unrelated reason."""
    if not isinstance(action, str) or not isinstance(text, str):
        return False
    wanted = clinical_values.request_action_key(action)
    if not wanted.endswith(("確認", "連絡")) or len(wanted) <= 2:
        return False
    target, verb = wanted[:-2], wanted[-2:]
    aliases = {"血圧記録": "血圧の記録", "血糖記録": "血糖の記録",
               "血圧の記録": "血圧記録", "血糖の記録": "血糖記録"}
    variants = [target] + ([aliases[target]] if target in aliases else [])
    pattern = (r"(?:" + "|".join(map(re.escape, variants)) + r")(?:の|を)?"
               + verb + r"(?:を)?(?:して)?(?:お願いします|お願い|ください|下さい)"
               r"(?![一-龥々ぁ-んァ-ヶーA-Za-z0-9])")
    for match in re.finditer(pattern, text):
        before = text[:match.start()].strip()
        if re.fullmatch(rf"(?:(?:{clinical_scope.FAMILY_PERSON}|{clinical_scope.OTHER_PERSON})"
                        r"(?:さん|様)?(?:に|へ))?(?:ご本人|本人|患者|利用者)の", before):
            return True
        if re.fullmatch(r"[^。！？!?;；\n]{1,40}(?:たら|場合は|ときは)(?:ご本人|本人|患者|利用者)の", before):
            return True
        if (re.fullmatch(r"(?:ご本人|本人|患者|利用者)は[^、,。！？!?;；\n]{1,60}(?:ので|ため)", before)
                and not re.search(r"確認|連絡|教え|依頼|もし|場合|とき|たら|れば|なら|可能性|疑い|不明|未確認|予定|"
                                  + clinical_scope.FAMILY_PERSON
                                  + "|" + clinical_scope.OTHER_PERSON, before)):
            return True
    return False
