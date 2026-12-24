"""会話の要約が、発言の言葉をすべて残しているときだけ使えると判定する。

文と発言を「薬・数・日付・語と、読み飛ばせない言い回し」の並びに直して比べる。言い換えてよい語と、読み飛ばしてよい
助詞・言い切りの形だけを下に並べ、ここに無い言い方（やめた・飲めん・飲むつもり・朝だけ など）は一つでも落ちていれば通さない。
通らない要約は、呼び手が発言をそのまま使う。
"""

import re
import unicodedata

from pharmacy_conversation_terms import compact, tokens

LIMIT = 120
# 同じことを言う語。どれも先頭の語とみなして比べる。
_SAME = {word: group[0] for group in (
    ("飲", "服用", "内服", "併用"), ("置", "入", "保管"), ("残薬", "残", "余"),
    ("説明", "指導", "伝", "教", "話"), ("連絡", "共有")) for word in group}
# 発言の頭にあるときだけ、要約で省いてよい語。
_UNSAID = frozenset({"薬", "本人", "私"})
_TIMES = (r"(?:(?P<past>[ただ]|ました)|(?P<now>[てで]い?(?:る|ます)|[てで]おり?ます|[とど](?:る|ります))"
          r"|(?P<never>[てで]い?(?:ない|ません)|[てで]おりません))")
_BE = r"(?:(?:は|が|も)?(?:ある|あり|あります|ない|なし|ないです|ありません)|です|だ)"
_TAIL = r"(?:んです|んだ|ん)?(?:よ|ね|わ)?(?:か(?:はい|ええ|うん))?"
_LINK = r"(?:[にでとへ][はがをもの]?|[はがをもの])"
_FILLER = r"(?:えっと|ええと|えーと|あの|うん|はい|ええ|まあ|あと|そのとおり|そう)?"
_AFTER_KANJI = re.compile(
    rf"(?:を(?=し))?[いえきぎけげしじせちねびべみめりれっん]{{0,2}}{_TIMES}{_TAIL}"
    rf"|[いえきぎけげしじせちねびべみめりれ]{{0,2}}(?:{_BE}{_TAIL}|{_LINK}[なねよ]?)"
    r"|[いきぎしじちびみり]{1,2}|[なねよ]")
_ELSEWHERE = re.compile(rf"{_FILLER}(?:{_BE}{_TAIL}|{_LINK}?[なねよ]?)")
_ENDING = re.compile(rf"{_TIMES}{_TAIL}|{_BE}{_TAIL}|{_LINK}?")
_PIECE = re.compile(rf"(?P<act>{'|'.join(sorted(_SAME, key=len, reverse=True))})"
                    r"|(?P<word>[一-龯々]|[ァ-ヺー]+|[a-z0-9]+)|(?P<kana>[ぁ-ゖ]+)|.", re.S)
_KANJI = re.compile(r"[一-龯々]")
_NON_NEGATIVE = re.compile(r"必ず|(?<![一-龯々ぁ-ん])まず|ずつ|はず|わず[かり]|いぬ|きぬ|ぬるい")
_NEGATIVE = re.compile(r"ない|なかった|なく|無い|無く|無し|なし|ません|ぬ(?=[。！？!?]|$)|ず(?:に|[、。！？!?]|$)|いいえ|未服用")
_CLAUSE = re.compile(r"[。！？!?、]|(?:たが|だが|ないが|るが|いが|すが|けれど|けど|ものの|のに)")


def _negative(value):
    return bool(_NEGATIVE.search(_NON_NEGATIVE.sub("", value)))


def _pieces(text, after_kanji, items, times):
    """薬名と数を除いた部分を語に分ける。読み飛ばせないかなは、助詞と語尾を外して語として残す。"""
    joined = False
    for piece in _PIECE.finditer(text):
        kind, word = piece.lastgroup, piece[0]
        kanji = bool(_KANJI.match(word))
        if kind == "kana":
            found = (_AFTER_KANJI if after_kanji else _ELSEWHERE).fullmatch(word)
            if not found:
                link = re.match(_LINK, word)
                head = link.end() if link and link.end() < len(word) else 0
                cut = next(i for i in range(head + 1, len(word) + 1) if (found := _ENDING.fullmatch(word[i:])))
                items.append((kind, word[head:cut]))
            times.update(time for time, said in found.groupdict().items() if said)
        elif kind == "act":
            items.append((kind, _SAME[word]))
        elif kind == "word" and joined and kanji:
            items[-1] = (kind, items[-1][1] + word)
        elif kind == "word":
            items.append((kind, word))
        joined = kind == "word" and kanji
        after_kanji = kanji
    return after_kanji


def _shape(value, names):
    """薬・数・日付・語の並びと、述語の時（した・している・していない）を返す。"""
    items, times, at, after_kanji = [], set(), 0, False

    def between(start, end, after):
        return _pieces(unicodedata.normalize("NFKC", value[start:end]).casefold(), after, items, times)

    for kind, start, word in sorted(tokens(value, names), key=lambda t: (t[1], -len(t[2]))):
        if start >= at:
            between(at, start, after_kanji)
            items.append((kind, compact(word)))
            at, after_kanji = start + len(word), False
    between(at, len(value), after_kanji)
    return items, times


def supported(field, text, source, names):
    """``text`` が ``source`` の言葉を落とさず、足さず、否定と時を変えていなければ真。"""
    if (not isinstance(text, str) or not text.strip() or len(text) > LIMIT or re.search(r"[\r\n！？?]|。.", text)
            or (field == "contact_physician" and re.search(r"減量|増量|中止|変更", source))):
        return False
    # 肯定と否定の両方がある発言は、どちらの話かを取り違えやすい。
    if (len({_negative(clause) for clause in _CLAUSE.split(source) if clause.strip()}) > 1
            or _negative(text) != _negative(source)):
        return False
    said, times = _shape(source, names)
    told, claimed = _shape(text, names)
    if not claimed <= times or ("併用" in text and not re.search(r"併用|も", source)):
        return False
    while said and said[0] not in told and said[0][1] in _UNSAID:
        said.pop(0)
    if field == "leftover" and ("act", "残薬") not in told:  # 残薬の欄に書くので、「残り」は省いてよい
        said = [item for item in said if item != ("act", "残薬")]
    if said == told:
        return bool(said)
    # 薬・時・動作のように種類の違う3語までなら、順を入れ替えても結び付きは変わらない。
    return len(said) <= 3 and len({kind for kind, _ in said}) == len(said) and sorted(said) == sorted(told)
