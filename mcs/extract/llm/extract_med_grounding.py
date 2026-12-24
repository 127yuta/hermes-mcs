"""本文中の薬剤名の位置特定と、二剤を並べた報告の動作読取りを行う。"""
import functools
import re
import unicodedata

import clinical_scope
from mcs_util import fold_map


def flat_text(text: str) -> str:
    """NFKC-normalized text with all whitespace removed."""
    return "".join(unicodedata.normalize("NFKC", text).split())


# What a note writes straight after a medicine with no particle: how much and how it is taken, what is done with it,
# how it is kept. Each list is closed, because an unknown word after a name may deny, stop or only ask for it.
_NOTE_USAGE = (clinical_scope.MEDICATION_SCHEDULE
               # 1T, 2個, 3×毎食後, 1-0-1 and the first amount of 5→10mg
               + r"|[0-9]+(?:[./][0-9]+)?(?:T|A|P|C|個|滴|吸入)(?![A-Za-z])|[0-9]+/[0-9]+(?:錠|包|枚|本)|[0-9]+(?:×|[xX](?=[0-9朝昼夕晩夜毎眠就食]))|[0-9](?:-[0-9]){2,3}|[0-9]+(?:\.[0-9]+)?(?=→)")
_NOTE_SITE = r"(?:(?:背|腰|胸|腹|臀|殿|頸|患)部|創内)(?:に|へ)?"
# In use. A change (変更, 切替, 交換) may be a change away from the medicine, so it only ends a name.
_NOTE_USE = (r"内服|服用|服薬|使用|継続|開始|再開|追加|減量|増量|投与|処方|塗布|貼付|貼用|点眼|点鼻|吸入|注射|投薬|与薬|導入|併用"
             r"|皮下注?|舌下|点滴|静注|筋注|注入|施行|実施|貼り?替え?")
_NOTE_MOVED = r"変更|切替|切り替え|交換|貼(?=[りっ])|剥が(?=[れし])|飲(?=んで|み忘れ)"
_NOTE_KEPT = r"残薬?|持参|管理|調整|調節|確認|自己|補充|ストック|セット"
_NOTE_STOP = r"中止|停止|終了|中断|休薬"
_NOTE_SUFFIX = r"(?:中|済み?|前|後|時|分(?![1-4]))?"
# The run is read whole: a kanji after it (内服拒否, 開始検討, 内服薬) makes a word this reading does not know.
# A stop ends a name too, so that the stop a model reports can be checked against the words bound to the name.
_NOTE_RUN = re.compile(
    rf"(?:(?:(?:{_NOTE_USAGE}|{_NOTE_SITE}|{_NOTE_USE}|{_NOTE_MOVED}|{_NOTE_KEPT}){_NOTE_SUFFIX} ?)++(?:(?:{_NOTE_STOP}){_NOTE_SUFFIX})?"
    rf"|(?:{_NOTE_STOP}){_NOTE_SUFFIX})(?![一-龥々])")
_NOTE_BEFORE = (r"(?:朝|昼|夕|毎)?食(?:前|後|間)|眠前|就寝前|起床時|頓服|頓用|屯用|定期|臨時|洗浄後|[0-9]+(?:枚|回)|" + _NOTE_SITE)
_NUMBERED = r"[\u2460-\u249b\u24ea-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf]"  # ①, ⑴, ⒈: a list mark, no part of a name
# A class word written right before the name it classes (降圧薬アムロジピン).
_CLASS_BEFORE = (r"(?:降圧|抗菌|抗生|睡眠|鎮痛|解熱鎮痛|解熱|抗凝固|抗血小板|利尿|緩下|"
                 r"抗精神病|抗うつ|抗不安|抗てんかん|抗アレルギー|糖尿病|整腸|制吐)(?:薬|剤)")
# Hiragana that starts a new word after a name; anything else may still belong to a product (うがい液, かゆみ止め).
_NOTE_FUNCTION = (r"から|より|を|は|が|も|に|へ|と|で|や|なら|のみ|だけ|など|まで|って|とか|しか|ばかり|こそ|さえ|なし|あり|です|でし"
                  r"|の(?:こと|ほう|ため|あと|せい|よう|かわり|おかげ|ほか|とき|まま|うち)|の(?![ぁ-ゖ])")
_NOTE_PRODUCT = r"はちみつ|はっか|とろみ"  # a particle-like start of a product word
# The marks a note sets between its words, as flat_text leaves them, and what may end the words before a note.
_NOTE_MARK = r"[、,・/()\[\]【】「」:=+-]"
_NOTE_EDGE = re.compile(r"(?:[、,・:;()\[\]【】「」*●○■□◆◇▶▷※◎+-]|は|が|も|の|を|に|へ|と|で|や|から|より|に対して?)$")


@functools.lru_cache(maxsize=1)
def _note_grammar():
    """The closed grammar of a medication note: the words before a name, the rest of its line, and the
    words that only tell how a medicine is kept."""
    from clinical_medication_text import MED_FORMS
    from extract_schema import RX_DOSE_ONE

    amount = rf"(?i:{RX_DOSE_ONE})"
    other = rf"\ue000(?i:{MED_FORMS}|[坐座][薬剤])?(?:{amount}){{0,2}}"  # another medicine the model named
    kept = rf"{_NOTE_KEPT}|本日|今日|昨日|今朝|現在|{amount}"
    word = rf"(?:{_NOTE_MARK})*(?:を|は|も|が|の|に|で|から|より|のみ|だけ)?(?:%s)(?:中|済み?|分(?![1-4]))?"
    said = word % rf"{_NOTE_USAGE}|{_NOTE_SITE}|{_NOTE_USE}|飲み忘れ(?:なし|無し|あり)?|{kept}"
    # Consume each note word once. Backtracking over doses and schedules can otherwise
    # try exponentially many partitions of a long list ending in an unknown word.
    before = re.compile(rf"(?:{said}|{_NOTE_MARK}*(?:{other}|{_CLASS_BEFORE}))*+{_NOTE_MARK}*$")
    line = re.compile(rf"(?P<own>(?:{said})*+)(?:{_NOTE_MARK}*{other}(?:{said})*+)*+{_NOTE_MARK}*"
                      r"(?:(?:して|されて)(?:います|いる|おります)|してます|しました|した|(?:のみ|だけ)?です|のみ|だけ|あり|有り"
                      r"|し(?:て)?退室(?:しました|した)?)?")
    return before, line, re.compile(rf"(?:{word % kept})*+")


def use_unconfirmed(tail):
    """A stock record, request or barrier about this medicine alone does not establish use.

    Require the whole predicate. 拒否なく内服 and アレルギーなし are not barriers.
    """
    clause = re.split(r"[。！？!?;；\n、，,]", tail, maxsplit=1)[0]
    return clinical_scope.medication_stock_only(clause) or re.fullmatch(
        r"(?:を|は|も)?(?:(?:服用|内服|使用|投与)し|飲み|使い)たい(?:です)?|"
        r"(?:を|は|も)?(?:[春夏秋冬]|先月|先週|昨日|本日|今日|今朝)に(?:やめ|止め)(?:ました|た)|"
        r"(?:を|は|に|の|が|も)?(?:(?:服用|使用|投与|内服|処方|開始|追加|頓用|頓服)(?:を|は|の|として)?)?"
        r"(?:希望|依頼|提案|相談|検討|お願い|拒否|拒薬|禁忌|アレルギー|未使用|未開始|未服用|未内服|不可)"
        r"(?:(?:が|は)?(?:あり|ある|あります|続いています)|中|です|(?:して|されて)(?:いる|います|いません)|"
        r"した|します|しました|いたします|のため(?:使用|投与|内服|服用)不可)?",
        flat_text(clause)) is not None


def _after_form(rest):
    """The text after a medicine's own dosage form and dose, and whether any was written."""
    from clinical_medication_text import MED_FORMS
    from extract_schema import RX_DOSE_ONE

    form = re.match(MED_FORMS + "|[坐座][薬剤]", rest, re.I)  # the same medicine written with its dosage form
    after = rest[form.end():] if form else rest
    for _ in range(2):
        dose = re.match(RX_DOSE_ONE, after, re.I)
        if dose:
            after = after[dose.end():]
    return after, after is not rest


def _claimed_right(rest):
    """True when the text after a model-named medicine is a boundary a note writes: nothing of a longer name.

    ``rest`` keeps one space wherever the source had white space, which also ends a run of note words."""
    gap = rest[:1] == " "
    rest, written = _after_form(rest.lstrip())
    rest = rest.lstrip()
    if not rest or not re.match(r"[A-Za-z0-9ぁ-ゖァ-ヶー一-龥々]", rest):
        return True
    if re.match(r"[ぁ-ゖ]", rest):
        return re.match(_NOTE_FUNCTION, rest) is not None and not re.match(_NOTE_PRODUCT, rest)
    if _NOTE_RUN.match(rest):
        return True
    return gap and not written and re.match(r"[ァ-ヶー]", rest) is not None


def note_use(body, start, end, others=()):
    """True when the sentence naming a medicine at body[start:end] is a note that says it is in use.

    A name only the note reading places has no predicate a reader can check. The whole sentence
    has to be the note instead: before the name nothing but what a particle or a list mark ends,
    after it the closed words of amount, usage, use and keeping (of this and of the other
    medicines the model named) up to the sentence's end, and among this medicine's own words, or
    as the usage written right before it, one that says use. Any other word may deny, stop, only
    ask for the medicine or give it to someone else."""
    left = max(body.rfind(mark, 0, start) for mark in "。！？!?;；\n") + 1
    stop = re.search(r"[。！？!?;；\n]", body[end:])
    if (stop and stop[0] in "？?") or "\ue000" in body:
        return False
    names = sorted({flat_text(name) for name in others} - {""}, key=len, reverse=True)
    named = re.compile("|".join(map(re.escape, names)), re.I) if names else None
    lead, rest = (named.sub("\ue000", flat_text(part)) if named else flat_text(part)
                  for part in (body[max(left, start - 120):start], body[end:end + stop.start()] if stop else body[end:]))
    before, line, kept = _note_grammar()
    head = lead[:before.search(lead).start()]
    if head and not _NOTE_EDGE.search(head) and not re.fullmatch(r"(?i:rp)?\.?[0-9]{0,2}\.?", head):
        return False
    words = line.fullmatch(_after_form(rest)[0]) if len(rest) <= 120 else None
    return words is not None and (kept.fullmatch(words["own"]) is None
                                  or re.search(rf"(?:{_NOTE_BEFORE})(?:は|の|に|で|も)?$", lead) is not None)


def scheduled_use_end(body, assertion, item):
    """Return the end of a quoted affirmative use joined to a schedule or a past start by a comma."""
    if item.get("status") != "current" or item.get("negated") is not False or item.get("action") not in (None, "none"):
        return None
    _, start, end, comma = assertion
    # No second medicine, other person or continuation outside the quote may supply the use.
    end_mark = re.search(r"[。！？!?;；\n]", body[comma:])
    right = comma + end_mark.start() if end_mark else len(body)
    if body[start:right] not in item["evidence"]:
        return None
    if clinical_scope.medication_continues_after_start(body, end) or (
            re.fullmatch(rf"(?:を|は)?(?:{_NOTE_USAGE})", flat_text(body[end:comma]))
            and re.search(r"(?:内服|服用|使用|投与)(?:中(?:です)?|しています|している)$", flat_text(body[comma:right]))
            and note_use(body, start, end)):
        return right
    return None


def _med_name_spans(text, name, *, claimed=False):
    """Locate whole alphanumeric drug names while retaining original offsets.

    ``claimed`` places a name the model gave together with its quote where the strict
    reading finds none: there the name only has to be no fragment of a longer written
    name, so a note's usage or action word, a dosage form and a hiragana word end it too."""
    from extract_schema import RX_DOSE_ONE

    folded, starts, ends = fold_map(text)
    needle = flat_text(name)
    if not needle:
        return []
    spans = []
    if claimed:
        for match in re.finditer(r"(?=" + re.escape(needle) + r")", folded):
            left, right = match.start(), match.start() + len(needle)
            if ((left and starts[left - 1] == starts[left])
                    or (right < len(starts) and starts[right] == starts[right - 1])):
                continue
            prefix = folded[:left] if left and not text[ends[left - 1]:starts[left]] else ""
            if prefix and re.fullmatch(_NUMBERED, text[starts[left - 1]:ends[left - 1]]):
                prefix = ""
            if re.search(r"[ぁ-ゖ]$", prefix):
                if re.match(r"[ぁ-ゖ]", needle) or re.search(r"(?:[こ子]ども|おとな)$", prefix):
                    continue
            elif re.search(r"[\wァ-ヶー一-龥々]$", prefix) and not re.search(
                    rf"(?:{_NOTE_BEFORE}|本日|今日|昨日|明日|明後日|今朝|現在|{_CLASS_BEFORE})$", prefix):
                continue
            rest = "".join((" " if text[ends[at - 1]:starts[at]] else "") + folded[at]
                           for at in range(right, min(len(folded), right + 80)))
            if _claimed_right(rest):
                spans.append((starts[left], ends[right - 1]))
        return spans
    for match in re.finditer(r"(?=" + re.escape(needle) + r")", folded):
        left, right = match.start(), match.start() + len(needle)
        if ((left and starts[left - 1] == starts[left])
                or (right < len(starts) and starts[right] == starts[right - 1])):
            continue
        if left and not text[ends[left - 1]:starts[left]]:
            prefix = folded[:left]
            if (re.search(r"[\wァ-ヶー一-龥々]$", prefix)
                    and not re.search(
                        r"(?:は|が|も|の|を|に|と|へ|で|"
                        r"(?:本日|今日|昨日|明日|明後日|今朝|現在|既に|すでに)(?:から|より|に)?|"
                        r"(?:開始|中止|追加|再開|減量|増量)し|" + _CLASS_BEFORE + r")$", prefix)):
                continue
        after = right
        dose = re.match(RX_DOSE_ONE, folded[after:], re.I)
        if dose:
            after += dose.end()
        if after < len(folded) and re.match(r"[A-Za-z0-9ァ-ヶー一-龥々]", folded[after]) and not re.match(
                r"(?:(?:開始|中止|再開|変更|追加|減量|増量|停止|終了)(?:しました|した|済み|予定(?:です)?)?"
                r"|(?:継続|服用|内服|使用|投与)(?:中(?:です)?|しています|している))(?=$|[。．！？!?;；、,])",
                folded[after:]):
            continue
        if after < len(folded) and re.match(r"[ぁ-ゖ]", folded[after]):
            particle = re.match(r"(?:から|より|を|は|が|も|の|に|へ|と|で|や)", folded[after:])
            if not particle:
                continue
            rest = folded[after + particle.end():]
            # A following hiragana word must be an explicit assertion, not a
            # product-name continuation such as のど飴 or はちみつ味.
            if rest and re.match(r"[ぁ-ゖ]", rest):
                if particle.group() == "の" or not re.match(
                        r"(?:する|した|して|しない|しません|し|され|せず|ある|あり|ありません|"
                        r"ない|なく|なし|います|いない|いる|いただ|ください|もら|"
                        r"やめ(?:ました|ません|ます|た|る|ています|ている|て|ず|ない)|"
                        r"の(?:み(?:ました|ます|ません)|んで(?:います|いる|いました|いない|いません)|む|まない|まず))", rest):
                    continue
        spans.append((starts[left], ends[right - 1]))
    return spans


def _compound_medication_action(body, item, start, end):
    """Read the first action in a narrowly structured two-drug report."""
    from extract_schema import RX_DOSE

    if item.get("subject") != "patient" or item.get("negated") is not False:
        return None
    # A later correction, or another occurrence of the same drug elsewhere in
    # the message, requires the ordinary conservative path rather than a guess.
    if (len(body) > 20000 or len(_med_name_spans(body, item["name"])) != 1
            or re.search(r"訂正|修正|撤回|取消|取り消|誤り|間違|同薬|同剤|当該薬|その薬|この薬|該当薬|前の薬", body)):
        return None
    left = max(body.rfind(mark, 0, start) for mark in "。！？!?;；\n") + 1
    stop = re.search(r"[。！？!?;；\n]", body[end:])
    right = end + stop.start() if stop else len(body)
    if right - left > 512 or (right < len(body) and body[right] in "？?!！"):
        return None
    if clinical_scope.source_axes(body, start, end, default="unknown") != ("patient", "current"):
        return None
    sentence = flat_text(body[left:right])
    name = flat_text(item["name"])
    pattern = (r"本人(?:は|が|の)" + re.escape(name) + RX_DOSE
               + r"(?:を|は|も)(?P<action>開始|中止)"
               + r"し[、,](?P<other>[一-龥々ァ-ヶーA-Za-z0-9]{2,60}?)" + RX_DOSE
               + r"(?:を|は|も)(?:開始|中止)(?:しました|した)")
    match = re.fullmatch(pattern, sentence, re.I)
    if not match or match["other"].casefold() == name.casefold():
        return None
    if not re.search(r"薬|剤|錠|[ァ-ヶー]{2,}", match["other"]):
        return None
    return {"開始": "start", "中止": "stop"}[match["action"]]


def _compound_medication_done(body, item, start, end):
    action = _compound_medication_action(body, item, start, end)
    return (action is not None and action == item.get("action")
            and item.get("status") == {"start": "current", "stop": "past"}[action])


def nonspecific_med_name(name: str) -> bool:
    """Bare medication words and person-owned variants identify no particular drug."""
    generic = re.fullmatch(r"(?:(.+)の)?(?:薬|お薬|内服薬|処方薬|服用薬)", flat_text(name))
    return bool(generic and (not generic[1]
                            or clinical_scope.person_scope(generic[1], None) != "unknown"
                            or re.fullmatch(clinical_scope.NAMED_PERSON, generic[1])))
