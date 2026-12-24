"""会話の要約は、許可した言い換えを除いて発言の全文と一致するときだけ使う。"""

import re

from pharmacy_conversation_terms import compact, tokens

LIMIT = 120
# 「痛み止め」などの薬の呼び名は、やめることを言っていない。
CHANGE = re.compile(r"増量|減量|増薬|減薬|中止|変更|増や|減ら|変え|やめ|(?<!み)(?<!咳)(?<!気)(?<!痢)(?<!酔い)止め|抜[いかきくけこ]")
_FILLER = re.compile(r"^(?:えっと|ええと|えーと)、")
# 活用は文末だけでそろえる。語幹だけを置き換えると、可能・否定・途中の動作を取り違える。
_ENDINGS = {
    "飲む": ("飲みます", "服用します", "内服します", "服用する", "内服する"),
    "飲んだ": ("飲みました", "服用しました", "内服しました", "服用した", "内服した"),
    "飲んでいる": ("飲んでいます", "服用しています", "内服しています", "服用している", "内服している"),
    "飲んでいない": ("飲んでいません", "服用していません", "内服していません", "服用していない", "内服していない"),
    "ている": ("ています",), "でいる": ("でいます",), "た": ("ました",), "": ("です",),
}
_REPLACE = {form: plain for plain, forms in _ENDINGS.items() for form in forms}
_ENDING = re.compile("(?:" + "|".join(sorted(_REPLACE, key=len, reverse=True)) + ")$")
_NON_NEGATIVE = re.compile(r"必ず|(?<![一-龯々ぁ-ん])まず|ずつ|はず|わず[かり]|いぬ|きぬ|ぬるい")
_NEGATIVE = re.compile(r"ない|なかった|なく|無い|無く|無し|なし|ません|ぬ(?=[。！？!?]|$)|ず(?:に|[、。！？!?]|$)|いいえ|未服用")
_CLAUSE = re.compile(r"[。！？!?、]|(?:たが|だが|ないが|るが|いが|すが|けれど|けど|ものの|のに)")


def _negative(value):
    return bool(_NEGATIVE.search(_NON_NEGATIVE.sub("", value)))


def _normal(value):
    line = _FILLER.sub("", "".join(value.split()).removesuffix("。"))
    line = _ENDING.sub(lambda m: _REPLACE[m[0]], line)
    return re.sub(r"残りの薬(?=[をはがのもにと、]|$)", "残薬", line)


def _facts(value, names):
    # 空白を詰めたときに、離れた二つの数が一つに見える場合も退ける。
    return [(kind, compact(word)) for kind, _, word in tokens(value, names)]


def supported(field, text, source, names):
    """発言と要約の助詞、符号、語順、節ごとの否定や時制を保つ。"""
    if (not isinstance(text, str) or not text.strip() or len(text) > LIMIT or re.search(r"[\r\n！？?]|。.", text)
            or (field == "contact_physician" and CHANGE.search("".join(source.split())))):
        return False
    if (len({_negative(clause) for clause in _CLAUSE.split(source) if clause.strip()}) > 1
            or _negative(text) != _negative(source)):
        return False
    said = _normal(source)
    return bool(said) and said == _normal(text) and _facts(source, names) == _facts(text, names)
