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

# 1項目の原文の合計の上限（文字）。超えたら照合せず保留にする。
MAX_SOURCE_CHARS = 200_000
# 値の文の数と、原文と値の文字数の和との積の上限。照合の手間はこの積に比例するので、超えたら照合せず保留にする。
MAX_COMPARISONS = 2_000_000
# clinical_scope.source_axes に渡す規則の版。
AXIS_VERSION = 12

# 文末の記号。clinical_scope が文の区切りと読む記号と同じ。
_MARKS = "。！？!?;；"
_OPENERS, _CLOSERS = "「『（(【［[〔〈《｢“‘", "」』）)】］]〕〉》｣”’"
_NESTING = re.compile(f"[{re.escape(_OPENERS + _CLOSERS + _MARKS)}\n]")
# 以下の正規表現は、書き方をそろえて括弧の中の記号を隠した写し（_canonical と _outline）に掛ける。
_SENTENCE = re.compile(rf"([^{_MARKS}\n ](?:[^{_MARKS}\n]*[^{_MARKS}\n ])?) *([{_MARKS}]*)")
_BREAK = re.compile(rf"[{_MARKS}\n]")
# 引用のすぐ後ろ。空白をはさんで続く文末の記号まで。
_AFTER = re.compile(rf" *([{_MARKS}]*)")
_NOTHING_BELOW = re.compile(r"[ \n]*\Z")
# 文末の記号で終わらない行の終わり。
_OPEN_LINE = re.compile(rf"[^{_MARKS}\n ] *$", re.M)
_BLANK = re.compile(r"[^\S\n]")
_HALFWIDTH = str.maketrans("｡､", "。、")
_HIDDEN = "\0"
# 原文がこれで終わるときは、文が終わっていないとみなす。
_COMMAS = ("、", ",", "，")
_NARROW = str.maketrans("０１２３４５６７８９．，", "0123456789.,")
_NUMBER = re.compile(r"(?<![0-9])\.[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?|[0-9]+(?:\.[0-9]+)?")
# 主体も時期も持たない1文字。手前の文面だけが決める読みを確かめるために、文の代わりに置く。
_PROBE = "x"
_CLOSED, _LINE, _CUT = "closed", "line", "cut"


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
    """text に書かれた数の並び。全角の数字は半角と同じに読み、丸数字や上付きの数字は数として読まない。"""
    return _NUMBER.findall(text.translate(_NARROW))


# ---- core.excerpt ----

def _canonical(text):
    """改行を \\n に、ほかの空白を半角の空白に、半角の句読点を全角にそろえた写し。

    照合（fold_map）は空白をすべて無視するので、区切りを読む側も同じ文字を空白と改行として読む。"""
    return _BLANK.sub(" ", "\n".join(text.splitlines())).translate(_HALFWIDTH)


def _outline(text):
    """括弧の中の文末の記号を隠した、同じ長さの写し。文の区切りはこの写しで読む。

    括弧の中の記号は文末と読まない。括弧は行をまたがないものとして、行ごとに数え直す。"""
    out, depth, last = [], 0, 0
    for found in _NESTING.finditer(text):
        mark = found.group()
        if mark == "\n":
            depth = 0
        elif mark in _OPENERS:
            depth += 1
        elif mark in _CLOSERS:
            depth = max(depth - 1, 0)
        elif depth:
            out += text[last:found.start()], _HIDDEN
            last = found.end()
    return "".join(out) + text[last:]


def _read(body):
    """原文1つを、区切りを読む写し・記号で終わらない最初の行の終わり・照合の形と一緒に持つ。"""
    outline = _outline(body)
    open_line = _OPEN_LINE.search(outline)
    return (body, outline, open_line.end() if open_line else len(body), *fold_map(body))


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
    """引用の手前の切れ目。文の途中なら _CUT、上に記号で終わらない行があれば _LINE、ほかは _CLOSED。"""
    lead = outline[:start].rstrip(" ")
    if lead and lead[-1] not in _MARKS and lead[-1] != "\n":
        return _CUT
    # 記号で終わらない行は見出しかもしれず、見出しは下の行すべてに掛かる。
    return _LINE if open_at < start else _CLOSED


def _after(outline, end, asks):
    """引用の後ろの切れ目と、文末の記号の後ろの位置。asks は値の側の文が疑問の記号で終わるかどうか。"""
    tail = _AFTER.match(outline, end)
    marks, stop = tail[1], tail.end()
    if marks:
        # 疑問の記号の有無が原文と違えば、まるごとの引用とみなさない。
        return (_CLOSED if _asks(marks) == asks else _CUT), stop
    if asks or stop < len(outline) and outline[stop] != "\n":
        return _CUT, stop
    if not _NOTHING_BELOW.match(outline, stop):
        return _LINE, stop  # 記号なしで行が終わり、下に行が続く。文が次の行へ続くかもしれない。
    return (_CUT if outline.endswith(_COMMAS, 0, end) else _CLOSED), stop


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
    if _CUT in (left, right):
        return Finding("partial_sentence", held=True)
    if _LINE in (left, right):
        return Finding("unmarked_line", held=True)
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
    bodies = list(dict.fromkeys(body for body in map(_canonical, texts) if body.strip()))
    if not bodies:
        return Finding("no_source")
    parts = [_canonical(part) for part in parts]
    quoted = [(part, found) for part in parts for found in _SENTENCE.finditer(_outline(part))]
    if not quoted:  # 記号や空白だけの値は、何も引用していない
        return Finding("not_in_source")
    if len(quoted) * sum(map(len, bodies + parts)) > MAX_COMPARISONS:
        return Finding("source_too_large", held=True)
    sources = [_read(body) for body in bodies]
    seen, findings = {}, []
    for part, found in quoted:
        start, end = found.span(1)
        key = part[start:end], _asks(found[2])
        if key not in seen:  # 同じ文の繰り返しは、原文とは1回だけ突き合わせる
            seen[key] = _source_finding(*key, sources)
        findings.append(seen[key])
        # 値の中でも、手前の文が後ろの文の主体か時期を決めていないこと。
        if _context_enters(part, start, end, found.end()):
            findings.append(Finding("context_changed", held=True))
    return _worst(findings)


# ---- core.figures ----

def _numbers(text):
    return {Decimal(found.replace(",", "")) for found in _figures(text)}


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
        # 長さは正規表現を呼ぶ前に見る。
        if sum(map(len, texts)) > MAX_SOURCE_CHARS:
            return Finding("source_too_large", held=True)
        return _worst([_run(checks[name], value, texts) for name in names])
    except Exception:
        return Finding("check_error")
