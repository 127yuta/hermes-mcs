"""推論の候補を原文と突き合わせる検査。共通の検査と、職種の検査を順に掛ける入口を持つ（documents B03, #1105）。

どの関数も値と原文だけを受け取り、台帳に触れない。採ってよいかは、原文の1文をまるごと一意に引用しているかで
決め、意味の保存までは確かめない。規則の正本は docs/specs/homecare-document-checks.md。
"""
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

import clinical_scope
from mcs_util import locate_quote_span, quote_ambiguous

# 1項目の原文の合計の上限（文字）。超えたら照合せず保留にする。
MAX_SOURCE_CHARS = 200_000
# 値の文の数と原文の文字数の積の上限。照合の手間はこの積に比例するので、超えたら照合せず保留にする。
MAX_COMPARISONS = 2_000_000
# clinical_scope.source_axes に渡す規則の版。
AXIS_VERSION = 12

# 文の区切り。clinical_scope.source_polarity と同じ記号に半角の句点を足したもので、改行は CR も含める。
_MARKS = "。｡！？!?;；"
_NEWLINES = "\r\n"
_BREAK = re.compile(rf"[{_MARKS}{_NEWLINES}]")
_SENTENCE = re.compile(rf"([^{_MARKS}{_NEWLINES}]+)([{_MARKS}]*)")
_SPACES = " \t　"
# 引用のすぐ後ろ。空白をはさんで続く文末の記号まで。
_AFTER = re.compile(rf"[{_SPACES}]*([{_MARKS}]*)")
# 行がこれで終わるときは、次の行も同じ文の続きとみなす。
_COMMAS = ("、", ",", "，")
_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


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


# ---- core.excerpt ----

def _axes(body, end):
    """body の end の直前の1文字に掛かる主体と時期。"""
    return clinical_scope.source_axes(body, end - 1, end, default="patient", axis_version=AXIS_VERSION)


def _starts_sentence(body, start):
    """引用の手前が、原文の端か文の区切りか。読点で終わる行の続きは、文の途中とみなす。"""
    before = body[:start].rstrip(_SPACES)
    if not before or before[-1] in _MARKS:
        return True
    return before[-1] in _NEWLINES and not before.rstrip(_SPACES + _NEWLINES).endswith(_COMMAS)


def _ends_sentence(body, end, asks):
    """引用の後ろが、原文の端か文の区切りか。(まるごとか, 文末の記号を含む終わりの位置) を返す。

    asks は値の側の文が疑問の記号で終わるかどうか。原文と違えば、まるごとの引用とみなさない。"""
    after = _AFTER.match(body, end)
    marks, stop = after[1], after.end()
    if marks:
        return _asks(marks) == asks, stop
    # 記号なしで行か原文が終わる。読点で終わる引用は、次の行へ続く文の途中とみなす。
    closed = stop == len(body) or body[stop] in _NEWLINES
    return closed and not asks and not body.endswith(_COMMAS, 0, end), stop


def _sentence_finding(sentence, asks, bodies):
    # 同じ原文に2回ある文は位置が None になるので、「無い」と読む前に複数あるかどうかを見る。
    if any(quote_ambiguous(body, sentence) for body in bodies):
        return Finding("ambiguous_source", held=True)
    places = [(body, span) for body in bodies if (span := locate_quote_span(body, sentence)) is not None]
    if not places:
        return Finding("not_in_source")
    if len(places) > 1:
        return Finding("ambiguous_source", held=True)
    body, (start, end) = places[0]
    # 照合は空白と改行を無視するので、原文で区切られた複数の文をつないだ値も見つかる。
    if _BREAK.search(body, start, end):
        return Finding("sentences_joined", held=True)
    left = _starts_sentence(body, start)
    right, stop = _ends_sentence(body, end, asks)
    if not right:
        limit = _BREAK.search(body, end)
        # 否定が続くと分かるときだけ捨てる。None（分からない）は安全とは読まず、保留のままにする。
        if clinical_scope.source_polarity(body, start, limit.start() if limit else len(body), target_end=end) is True:
            return Finding("negation_cut")
    if not (left and right):
        return Finding("partial_sentence", held=True)
    # 前の文や見出しから来る主体・時期が、その文だけを読むと変わるとき。
    if _axes(body, end) != _axes(body[start:stop], end - start):
        return Finding("context_changed", held=True)
    return None


def excerpt(value, texts):
    """core.excerpt: 値の各文が、原文の1文をまるごと、一意に引用していること。"""
    parts = _strings(value)
    if parts is None:
        return Finding("unsupported_value", held=True)
    bodies = list(dict.fromkeys(text for text in texts if text.strip()))
    if not bodies:
        return Finding("no_source")
    # 同じ文の繰り返しは1回だけ確かめる。
    sentences = dict.fromkeys((match[1].strip(_SPACES), _asks(match[2]))
                              for part in parts for match in _SENTENCE.finditer(part) if match[1].strip())
    if not sentences:  # 記号や空白だけの値は、何も引用していない
        return Finding("not_in_source")
    if len(sentences) * sum(map(len, bodies)) > MAX_COMPARISONS:
        return Finding("source_too_large", held=True)
    return _worst(_sentence_finding(sentence, asks, bodies) for sentence, asks in sentences)


# ---- core.figures ----

def _numbers(text):
    return {Decimal(found.replace(",", "")) for found in _NUMBER.findall(unicodedata.normalize("NFKC", text))}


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
    found = check(value, texts)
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
