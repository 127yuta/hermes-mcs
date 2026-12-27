"""推論の候補を原文と突き合わせる検査。共通の検査と、職種の検査を順に掛ける入口を持つ（documents B03, #1105）。

どの関数も値と原文だけを受け取り、台帳に触れない。採ってよいかは、原文の1文をまるごと一意に引用しているかで
決め、意味の保存までは確かめない。規則の正本は docs/specs/homecare-document-checks.md。
"""
import copy
import re
from dataclasses import dataclass
from decimal import Decimal

import clinical_scope
from mcs_util import fold_map

# 1項目の原文の合計の上限（文字）。値の合計にも同じ上限を当てる。超えたら照合せず保留にする。
# 主体と時期の読みは、文の数と、区切りの無い行の長さの両方で遅くなる。推論の用途が渡せる材料の上限に合わせた。
MAX_SOURCE_CHARS = 4_000
# 値の文の数と、原文と値の文字数の和との積の上限。照合の手間はこの積に比例するので、超えたら照合せず保留にする。
MAX_COMPARISONS = 2_000_000
# clinical_scope.source_axes に渡す規則の版。
AXIS_VERSION = 12

# 文末の記号。; と ； は項目と値の区切りにも使われるので、文末とは読まない。その前後で切った引用は文の一部になる。
_MARKS = "。！？!?"
# 括弧と引用符の組（開き → 閉じ）。種類ごとに数え、全角と半角は別の種類として扱う。
_PAIRS = dict(zip("「『（(【［[〔〈《｢“‘〝｛{〖〘〚«‹", "」』）)】］]〕〉》｣”’〟｝}〗〙〛»›"))
_CLOSES = {close: opened for opened, close in _PAIRS.items()} | {"〞": "〝"}
_NESTING = re.compile(f"[{re.escape(''.join((*_PAIRS, *_CLOSES, _MARKS)))}\n]")
# 文末のすぐ後ろに続くと、前の文への注記と読める括弧。
_NOTES = "（(［[〔"
# 以下の正規表現は、書き方をそろえて括弧の中の記号を隠した写し（_canonical と _outline）に掛ける。
_SENTENCE = re.compile(rf"([^{_MARKS}\n ](?:[^{_MARKS}\n]*[^{_MARKS}\n ])?)([ {_MARKS}]*)")
_BREAK = re.compile(rf"[{_MARKS}\n]")
# 引用のすぐ後ろに続く、文末の記号と空白。
_AFTER = re.compile(rf"[ {_MARKS}]*")
_NOTHING_BELOW = re.compile(r"[ \n]*\Z")
# 文末の記号で終わらない行の終わり。
_OPEN_LINE = re.compile(rf"[^{_MARKS}\n ] *$", re.M)
# 「見出し：」の区切り。数字にはさまれたコロン（時刻、比）は見出しと読まない。
_LABEL = re.compile(r"(?<![0-9０-９])[:：]|[:：](?![0-9０-９])")
_BLANK = re.compile(r"[^\S\n]")
_HALFWIDTH = str.maketrans("｡､", "。、")
_HIDDEN = "\0"
# 原文がこれで終わるときは、文が終わっていないとみなす。
_COMMAS = ("、", ",", "，")
# 全角の数字・小数点・桁区切りと、アラビア式の小数点（U+066B）・桁区切り（U+066C）を、半角と同じに読む。
_NARROW = str.maketrans("０１２３４５６７８９．，\u066b\u066c", "0123456789.,.,")
# \d はどの文字の十進数字にも合う（アラビア・インド数字など）。丸数字や上付きの数字には合わない。
# カンマを桁区切りと読むのは、3桁ずつ並んだ後ろに数字が続かないときだけ（500,1000 は 500 と 1000）。
_NUMBER = re.compile(r"(?<!\d)\.\d+|\d{1,3}(?:,\d{3})+(?!\d)(?:\.\d+)?|\d+(?:\.\d+)?")
# 主体も時期も持たない1文字。手前の文面だけが決める読みを確かめるために、文の代わりに置く。
_PROBE = "x"
_CLOSED, _LINE, _FIELD, _CUT = "closed", "line", "field", "cut"


@dataclass(frozen=True)
class Finding:
    """検査の結果。held は「人が原文と見比べれば採用できる」。held でなければ候補を捨てる。"""
    code: str
    held: bool = False


def _worst(findings):
    """捨てる結果の最初のもの。無ければ最初の保留、どちらも無ければ None。"""
    found = [finding for finding in findings if finding is not None]
    return next((finding for finding in found if not finding.held), found[0] if found else None)


def _strings(value):
    """値を文字列の並びにする。文字列でもその並びでもなければ None。"""
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)) and all(isinstance(part, str) for part in value):
        return tuple(value)
    return None


def _asks(marks):
    return "？" in marks or "?" in marks


def _figures(text):
    """text に書かれた数の並び。全角の数字は半角と同じに読み、丸数字や上付きの数字は数として読まない。

    ほかの文字の十進数字も数字として読む。読めない数字を、数字の無い値として通さないためである。"""
    return _NUMBER.findall(text.translate(_NARROW))


# ---- core.excerpt ----

def _canonical(text):
    """改行を \\n に、ほかの空白を半角の空白に、半角の句読点を全角にそろえた写し。

    照合（fold_map）は空白をすべて無視するので、区切りを読む側も同じ文字を空白と改行として読む。"""
    return _BLANK.sub(" ", "\n".join(text.splitlines())).translate(_HALFWIDTH)


def _outline(text):
    """括弧の中の文末の記号を隠した、同じ長さの写し。文の区切りはこの写しで読む。

    括弧の中の記号は文末と読まない。括弧は行をまたがないものとして、行ごとに数え直す。
    閉じ括弧は、最後に開いた括弧と同じ種類のときだけ数える。箇条書きの「1)」が外側の「を閉じないようにする。"""
    out, opened, last = [], [], 0
    for found in _NESTING.finditer(text):
        mark = found.group()
        if mark == "\n":
            opened.clear()
        elif mark in _PAIRS:
            opened.append(mark)
        elif mark in _CLOSES:
            if opened and opened[-1] == _CLOSES[mark]:
                opened.pop()
        elif opened:
            out += text[last:found.start()], _HIDDEN
            last = found.end()
    return "".join(out) + text[last:]


def sentence_spans(text):
    """Yield original codepoint ranges, preserving punctuation and CRLF offsets."""
    offset = 0
    for line in text.splitlines(keepends=True):
        outline = _outline(_canonical(line))
        start = 0
        for match in _SENTENCE.finditer(outline):
            end = match.end()
            yield offset + start, offset + end
            start = end
        if line[start:].strip():
            yield offset + start, offset + len(outline)
        offset += len(line)


def _open_at(outline):
    """記号で終わらない最初の行の終わり。無ければ末尾。"""
    found = _OPEN_LINE.search(outline)
    return found.end() if found else len(outline)


def _read(body):
    """原文1つを、区切りを読む写し・記号で終わらない最初の行の終わり・照合の形と一緒に持つ。"""
    outline = _outline(body)
    return (body, outline, _open_at(outline), *fold_map(body))


def _occurrences(sources, needle):
    """照合の形で needle がある場所を2つまで返す。(原文の番号, 照合の形での位置)。"""
    found = []
    for index, source in enumerate(sources):
        flat = source[3]
        at = flat.find(needle)
        while at >= 0:
            found.append((index, at))
            if len(found) > 1:
                return found
            at = flat.find(needle, at + 1)
    return found


def _before(outline, start, open_at):
    """文の手前の切れ目。文の途中なら _CUT、上に記号で終わらない行があれば _LINE、
    同じ行の手前に「見出し：」があれば _FIELD、ほかは _CLOSED。"""
    lead = outline[:start].rstrip(" ")
    if lead and lead[-1] not in _MARKS and lead[-1] != "\n":
        return _CUT
    # 記号で終わらない行は見出しかもしれず、見出しは下の行すべてに掛かる。
    if open_at < start:
        return _LINE
    # 「見出し：」は、同じ行の後ろの文にも掛かることがある。
    return _FIELD if _LABEL.search(outline, outline.rfind("\n", 0, start) + 1, start) else _CLOSED


def _after(outline, end, asks):
    """文の後ろの切れ目と、文末の記号の後ろの位置。asks は値の側の文が疑問の記号で終わるかどうか。"""
    stop = _AFTER.match(outline, end).end()
    marks, follows = outline[end:stop].strip(" "), outline[stop:stop + 1]
    if marks:
        # 疑問の記号の有無が原文と違う引用と、文末のすぐ後ろに括弧の注記が続く引用は、まるごととみなさない。
        return (_CUT if _asks(marks) != asks or follows and follows in _NOTES else _CLOSED), stop
    if asks or follows not in ("", "\n"):
        return _CUT, stop
    if not _NOTHING_BELOW.match(outline, stop):
        return _LINE, stop  # 記号なしで行が終わり、下に行が続く。文が次の行へ続くかもしれない。
    return (_CUT if outline.endswith(_COMMAS, 0, end) else _CLOSED), stop


def _placed(left, right):
    """切れ目だけで決まる結果。文がまるごとで、見出しの下にも無ければ None。"""
    if _CUT in (left, right):
        return Finding("partial_sentence", held=True)
    if _LINE in (left, right):
        return Finding("unmarked_line", held=True)
    return Finding("label_before", held=True) if left is _FIELD else None


def _axes(text, at):
    """text の at の1文字に掛かる主体と時期。"""
    return clinical_scope.source_axes(text, at, at + 1, default="patient", axis_version=AXIS_VERSION)


def _context_enters(text, start, end, stop):
    """text[start:end] の文の主体か時期を、手前の文面が決めているか。stop は文末の記号の後ろ。

    時期は、手前の文面の後ろに置いた1文字（_PROBE）の読みで確かめる。主体は文頭の1文字の読みで決まる。
    文の中に主体の語があれば、それより後ろは手前の文面に左右されないためである。文頭と文末の読みは、
    その文だけを本文にしたときとも比べる。"""
    if not text[:start].strip():
        return False
    alone = text[start:stop]
    return (_axes(text[:start] + _PROBE, start)[1] != "current"
            or any(_axes(text, at) != _axes(alone, at - start) for at in (start, end - 1)))


def _source_finding(sentence, asks, sources):
    """値の1文を原文と突き合わせた結果。sentence は文末の記号と前後の空白を外した文。"""
    needle = fold_map(sentence)[0]
    places = _occurrences(sources, needle) if needle else []
    if not places:
        return Finding("not_in_source")
    if len(places) > 1:
        return Finding("ambiguous_source", held=True)
    (index, at), = places
    body, outline, open_at, _, starts, ends = sources[index]
    last = at + len(needle) - 1
    # 照合で展開される1文字（㎎ → mg など）の途中で始まる・終わる一致は、原文の文字の並びとしては無い。
    if at and starts[at - 1] == starts[at] or last + 1 < len(starts) and starts[last + 1] == starts[last]:
        return Finding("not_in_source")
    start, end = starts[at], ends[last]
    # 照合は空白と改行を無視するので、原文で区切られた複数の文をつないだ値も見つかる。
    if _BREAK.search(outline, start, end):
        return Finding("sentences_joined", held=True)
    left = _before(outline, start, open_at)
    right, stop = _after(outline, end, asks)
    if right is _CUT:
        limit = _BREAK.search(outline, end)
        # 否定が続くと分かるときだけ捨てる。None（分からない）は安全とは読まず、保留のままにする。
        if clinical_scope.source_polarity(body, start, limit.start() if limit else len(body), target_end=end) is True:
            return Finding("negation_cut")
    placed = _placed(left, right)
    if placed is not None:
        return placed
    # 照合は空白を無視し、丸数字なども数字に直すので、数の並びは原文の書き方のまま比べ直す。
    if _figures(body[start:end]) != _figures(sentence):
        return Finding("digits_differ", held=True)
    if _context_enters(body, start, end, stop):
        return Finding("context_changed", held=True)
    return None


def excerpt(value, texts):
    """core.excerpt: 値の各文が、原文の1文をまるごと、一意に引用していること。"""
    parts = _strings(value)
    if parts is None:
        return Finding("unsupported_value", held=True)
    # 1つと数えるのは、同じ文字列の原文だけ。書き方だけが違う原文は別の原文として数え、同じ文がどちらにもあれば2か所になる。
    bodies = [_canonical(text) for text in dict.fromkeys(texts) if text.strip()]
    if not bodies:
        return Finding("no_source")
    if sum(map(len, parts)) > MAX_SOURCE_CHARS:
        return Finding("source_too_large", held=True)
    parts = [_canonical(part) for part in parts]
    quoted = [(part, outline, _open_at(outline), found)
              for part, outline in zip(parts, map(_outline, parts)) for found in _SENTENCE.finditer(outline)]
    if not quoted:  # 記号や空白だけの値は、何も引用していない
        return Finding("not_in_source")
    if len(quoted) * sum(map(len, bodies + parts)) > MAX_COMPARISONS:
        return Finding("source_too_large", held=True)
    sources = [_read(body) for body in bodies]
    seen, findings = {}, []
    for part, outline, open_at, found in quoted:
        start, end = found.span(1)
        key = part[start:end], _asks(found[2])
        if key not in seen:  # 同じ文の繰り返しは、原文とは1回だけ突き合わせる
            seen[key] = _source_finding(*key, sources)
        findings.append(seen[key])
        # 値の中でも、文を見出しの下に置かず、手前の文が後ろの文の主体か時期を決めていないこと。
        findings.append(_placed(_before(outline, start, open_at), _after(outline, end, key[1])[0]))
        if _context_enters(part, start, end, found.end()):
            findings.append(Finding("context_changed", held=True))
    return _worst(findings)


# ---- core.figures ----

def figure_spans(text):
    """原文の開始・終了位置と、core.figures と同じ十進数を返す。"""
    for match in _NUMBER.finditer(text.translate(_NARROW)):
        yield match.start(), match.end(), Decimal(match[0].replace(",", ""))


def _numbers(text):
    return {number for _, _, number in figure_spans(text)}


def figures(value, texts):
    """core.figures: 値の数字が原文にあること。言い換えを許す項目のための弱い検査で、意味は見ない。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        wanted = {abs(Decimal(str(value)))}
    else:
        parts = _strings(value)
        if parts is None:
            return Finding("unsupported_value", held=True)
        wanted = set().union(*map(_numbers, parts))
    if not wanted:
        return None
    if not any(text.strip() for text in texts):
        return Finding("no_source")
    return None if wanted <= set().union(*map(_numbers, texts)) else Finding("figure_not_in_source")


CORE_CHECKS = {"core.excerpt": excerpt, "core.figures": figures}


# ---- 検査の入口 ----

def _run(check, value, texts):
    # 検査には値の写しを渡す。検査が値を書きかえても、応答に入る候補は変わらない。
    found = check(copy.deepcopy(value), texts)
    if found is None or type(found) is Finding and type(found.code) is str and type(found.held) is bool:
        return found
    return Finding("check_error")


def screen(checks, names, value, texts):
    """names の検査を順に掛ける。捨てる結果が1つでもあればそれ、無ければ最初の保留、どれも無ければ None。

    職種の検査も呼ぶので、検査の例外は外へ出さず、候補を捨てる結果（check_error）にする。"""
    if not names:
        return None
    try:
        # 未登録は保留にせず拒否する。長さは職種の検査や正規表現を呼ぶ前に見る。
        selected = [checks[name] for name in names]
        if not all(callable(check) for check in selected):
            return Finding("check_error")
        parts = _strings(value)
        if sum(map(len, texts)) > MAX_SOURCE_CHARS or (parts and sum(map(len, parts)) > MAX_SOURCE_CHARS):
            return Finding("source_too_large", held=True)
        return _worst([_run(check, value, texts) for check in selected])
    except Exception:
        return Finding("check_error")
