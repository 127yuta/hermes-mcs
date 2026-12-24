"""本文中の薬剤名の位置特定と、二剤を並べた報告の動作読取りを行う。"""
import re
import unicodedata

import clinical_scope
from mcs_util import fold_map


def flat_text(text: str) -> str:
    """NFKC-normalized text with all whitespace removed."""
    return "".join(unicodedata.normalize("NFKC", text).split())


# What a note writes straight after a medicine with no particle: how much and how it is taken, what is done with it,
# how it is kept. Each list is closed, because an unknown word after a name may deny, stop or only ask for it.
_NOTE_USAGE = (r"分[1-4]|[0-9]+日[0-9]+(?:回|錠|枚|包|個|本)|[0-9]+回|毎(?:食|朝|晩|夕|日)|(?:朝|昼|夕|毎)?食(?:前|後|間)|[朝昼夕晩夜]|眠前|就寝前?|寝る前|起床時?"
               r"|隔日|連日|週[0-9]回?|[0-9]+日分|頓用|頓服|屯用|定期|臨時"
               # 1T, 2個, 3×毎食後, 1-0-1 and the first amount of 5→10mg
               r"|[0-9]+(?:[./][0-9]+)?(?:T|A|P|C|個|滴|吸入)(?![A-Za-z])|[0-9]+/[0-9]+(?:錠|包|枚|本)|[0-9]+(?:×|[xX](?=[0-9朝昼夕晩夜毎眠就食]))|[0-9](?:-[0-9]){2,3}|[0-9]+(?:\.[0-9]+)?(?=→)")
_NOTE_SITE = r"(?:(?:背|腰|胸|腹|臀|殿|頸|患)部|創内)(?:に|へ)?"
_NOTE_USE = (r"内服|服用|服薬|使用|継続|開始|再開|変更|追加|減量|増量|投与|処方|塗布|貼付|貼用|点眼|点鼻|吸入|注射|投薬|与薬|導入|切替|切り替え"
             r"|皮下注?|舌下|点滴|静注|筋注|注入|施行|実施|貼り?替え?|貼(?=[りっ])|剥が(?=[れし])|交換|飲(?=んで|み忘れ)")
_NOTE_KEPT = r"残薬?|併用|持参|管理|調整|調節|確認|自己|補充|ストック|セット"
_NOTE_STOP = r"中止|停止|終了|中断|休薬"
_NOTE_SUFFIX = r"(?:中|済み?|前|後|時|分)?"
# The run is read whole: a kanji after it (内服拒否, 開始検討, 内服薬) makes a word this reading does not know,
# and a stop comes last so that use_open sees every stop a run holds.
_NOTE_RUN = re.compile(rf"(?:(?:(?:{_NOTE_USAGE}|{_NOTE_SITE}|{_NOTE_USE}|{_NOTE_KEPT}){_NOTE_SUFFIX} ?)+(?:(?:{_NOTE_STOP}){_NOTE_SUFFIX})?"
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
# Words bound to a medicine that leave "in use" open: it was stopped, is only wanted or weighed, or cannot be used.
_USE_PARTICLE = r"(?:を|は|も|が|の|に)?"
_USE_OPEN = re.compile(
    r"[(\[【「:→=・.,、-]*"  # 合成薬K（中止）, 合成薬K：中止
    rf"(?:(?:{_USE_PARTICLE}(?:{_NOTE_USAGE}|{_NOTE_SITE}|{_NOTE_USE}|{_NOTE_KEPT}){_NOTE_SUFFIX})*{_USE_PARTICLE}"
    rf"(?P<stopped>(?:{_NOTE_STOP}|ストップ)(?!(?:は|に)?(?:せず|しな[いく]|しませ|なし|無し|することなく)))"
    rf"|(?:{_USE_PARTICLE}(?:{_NOTE_USE}){_NOTE_SUFFIX})*{_USE_PARTICLE}"
    r"(?:(?P<wanted>希望|依頼|提案|検討|相談|打診|要望|保留|延期|見送)"
    r"|(?P<barred>禁忌|過敏|アレルギー|副作用歴|拒否|拒薬|拒絶|不可|困難|未(?:使用|服用|内服|開始|処方|投与))))")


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


def note_use(tail):
    """True when the words right after a located medicine are a note's own usage, use or keeping words.

    A name only the note reading places has no predicate a reader can check, so these words are
    what says the medicine is in use: a particle or a word of another kind after it says nothing."""
    rest = _after_form(flat_text(tail.split("\n", 1)[0]))[0]
    return re.match(rf"(?:{_NOTE_USAGE}|{_NOTE_SITE}|{_NOTE_USE}|{_NOTE_KEPT})", rest) is not None


def use_open(tail):
    """What the words right after a located medicine say besides plain use, or None.

    "stopped", "wanted" (asked for or weighed, not given) or "barred" (refused, unusable,
    not yet used): the word has to be bound to the medicine through its own note words and
    one particle, so another clause's wish or stop never counts."""
    match = _USE_OPEN.match(_after_form(flat_text(tail.split("\n", 1)[0]))[0])
    return match.lastgroup if match else None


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
