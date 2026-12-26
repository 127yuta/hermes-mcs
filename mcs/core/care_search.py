"""Rank already-authorized care-board records and bound the excerpts kept for one search."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import heapq
import math
import re

from mcs_util import fold_blocks, fold_map, search_fold
from patient_name_search import patient_name_key

QUERY_LIMIT = 500
SEARCH_ALL_LIMIT = 100
# One broad read keeps a small sample per area. The reader can expand a single area independently.
GROUP_LIMIT = 6
_BLOCK_SIZE = 512
# Long OCR pages must not accumulate in a heap of up to 100 entries.
_DEFER_EXCERPT_LIMIT = 8192
JST = timezone(timedelta(hours=9))


def _first_match(key, terms):
    """Inclusive positions in the search key, preferring the shorter term on a tie."""
    return min(((i, i + len(term) - 1) for term in terms if term and (i := key.find(term)) >= 0), default=None)


def _excerpt_span(text, terms, *, exact=False):
    """Map just the blocks at the edges of the first match back to source code points."""
    if len(text) <= _BLOCK_SIZE:
        folded, starts, ends = fold_map(text, casefold=True)
        first = _first_match(folded, terms)
        return (starts[first[0]], ends[first[1]]) if first else None

    # Search the joined key: a word may straddle blocks or skip several blocks of whitespace.
    chunks, offsets, keys = [], [], []
    size = 0
    for start, block in fold_blocks(text, _BLOCK_SIZE):
        key = fold_map(block, casefold=True)[0] if exact else body_key(block)
        if key:
            chunks.append(slice(start, start + len(block)))
            offsets.append(size)
            keys.append(key)
            size += len(key)
    first = _first_match("".join(keys), terms)
    if not first:
        return None
    left, right = first
    a, b = bisect_right(offsets, left) - 1, bisect_right(offsets, right) - 1
    left_map = fold_map(text[chunks[a]], casefold=True)
    right_map = left_map if a == b else fold_map(text[chunks[b]], casefold=True)
    if left_map[0] != keys[a] or right_map[0] != keys[b]:
        # A whole string can compose across two base characters (e.g. Hangul Jamo).
        # Reindex such a page in the same bounded blocks using fold_map's exact spelling.
        return _excerpt_span(text, terms, exact=True)
    start = chunks[a].start + left_map[1][left - offsets[a]]
    end = chunks[b].start + right_map[2][right - offsets[b]]
    return start, end


def _context(text, start, width):
    """Collapse whitespace around the match, keeping one extra character for each ellipsis."""
    if len(text) <= 2 * width:
        clean = " ".join(text.split())
        return clean, len(clean) - len(" ".join(text[start:].split()))

    def side(indices, before=False):
        chars = []
        space = False
        for i in indices:
            char = text[i]
            if char.isspace():
                space = True
                continue
            if space and (before or chars):
                chars.append(" ")
            chars.append(char)
            if len(chars) > width:
                break
            space = False
        return "".join(reversed(chars) if before else chars)

    left = side(range(start - 1, -1, -1), before=True)
    return left + side(range(start, len(text))), len(left)


def excerpt(text, terms, *, width=160, locate=None):
    """Bound the display text and locate its first match in the original post or OCR page."""
    span = locate(text, terms) if locate else _excerpt_span(text, terms)
    clean, offset = _context(text, span[0] if span else 0, width)
    if span is None:
        return {"excerpt": clean[:width] + ("…" if len(clean) > width else "")}
    start, end = span
    # searchMark checks both the source offset and the displayed spelling after opening a fresh snapshot.
    quote = " ".join(text[start:end].split())
    if len(quote) > QUERY_LIMIT:
        end = start + QUERY_LIMIT
        quote = " ".join(text[start:end].rstrip().split())
        end = start + len(text[start:end].rstrip())
    left = 0 if len(clean) <= width else max(0, offset - min(width // 3, max(0, width - len(quote))))
    right = left + width
    return {"excerpt": ("…" if left else "") + clean[left:right] + ("…" if right < len(clean) else ""),
            "source_span": [start, end], "match_text": quote.replace("<", "＜").replace(">", "＞")}


# NFKC's full-string composition path is costly even for a single full-width
# space in an otherwise normalized Japanese post. Apply just these one-to-one
# compatibility mappings first. The usual fold still handles kana, combining
# marks, expansions and whitespace; the displayed text and offsets stay original.
_WIDE_ASCII = re.compile("[\u3000\uff01-\uff5e]")
_ASCII_MAP = {0x3000: 0x20, **{cp: cp - 0xFEE0 for cp in range(0xFF01, 0xFF5F)}}


def body_key(text):
    """The comparison key of a post or OCR page. The optional snapshot index is built from the same key."""
    if not isinstance(text, str):
        return ""
    if _WIDE_ASCII.search(text):
        text = text.translate(_ASCII_MAP)
    return search_fold(text)


def contains_terms(text, terms):
    """The original MCS text and OCR match, without name-specific kana folding."""
    folded = body_key(text)
    return all(term in folded for term in terms)


def _timestamp(value):
    """The common sort key for ledger dates, ISO times, and MCS timestamps. Never invent a date."""
    if type(value) in (int, float) and math.isfinite(value):
        return value
    if isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value)
            return (dt if dt.tzinfo else dt.replace(tzinfo=JST)).timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return 0


class Query:
    """Whitespace separates AND terms. Only names and readings equate hiragana with katakana."""

    def __init__(self, query, *, prepare=None, locate=None):
        if not isinstance(query, str) or len(query) > QUERY_LIMIT or "\x00" in query:
            raise ValueError("bad_query")
        self.text = query.strip()
        self.prepare = prepare
        self.locate = locate
        value = prepare(self.text) if prepare else self.text
        self.terms = tuple(dict.fromkeys(filter(None, map(search_fold, value.split()))))
        if not self.terms:
            raise ValueError("search_query_empty")
        self.phrase = "".join(self.terms)
        self.kana = tuple(map(patient_name_key, self.terms))
        self.name = "".join(self.kana)
        # The same patients and senders occur on many posts. Never retain names beyond this read.
        self._short_name = lru_cache(maxsize=1024)(patient_name_key)

    def _name_key(self, name):
        if type(name) is str and len(name) <= QUERY_LIMIT:
            return self._short_name(name)
        return patient_name_key(name)

    def snippet(self, text):
        """Use the same matching rules to select and quote the visible evidence."""
        return excerpt(text, self.terms, locate=self.locate)

    def match_detail(self, title, text, *names):
        """A full patient name is not a request for every chart detail, even when a name part
        also happens to match a unit, condition or field label."""
        if any(self.name == self._name_key(name) for name in names):
            return None
        match = self.match(title, text, names=names)
        return match if match and match[1] != "name" else None

    def match(self, title, text, *, names=(), ids=(), identity=False):
        """Return a score and its explanation, or None. Identity numbers are exact matches only."""
        numbers = {str(n) for n in ids if n is not None} if ids else ()
        if len(self.terms) == 1 and self.phrase in numbers:
            return 110, "id"
        if self.prepare:
            # Keep source-specific comparison keys out of both excerpts and the public fields.
            title, text = self.prepare(title), self.prepare(text)
        heading = ""
        head_terms = self.kana if identity else self.terms
        if isinstance(title, str) and title:
            heading = self._name_key(title) if identity else search_fold(title)
            phrase = self.name if identity else self.phrase
            if phrase == heading:
                return 105 if identity else 100, "exact"
            if heading.startswith(phrase):
                return 96 if identity else 92, "prefix"
            if phrase in heading:
                return 93 if identity else 88, "title"
            if all(term in heading for term in head_terms):
                return 84, "title"
        body = body_key(text)
        if self.phrase == body:
            return 80, "exact"
        if body.startswith(self.phrase):
            return 74, "text"
        if self.phrase in body:
            return 68, "text"
        if body and len(self.terms) > 1 and all(term in body for term in self.terms):
            return 62, "words"
        keys = (self._name_key(n) for n in names if isinstance(n, str) and n)
        # For a single term the ID, heading and body have already been checked in full.
        if len(self.terms) == 1 and not identity:
            return (40, "name") if any(self.name in name for name in keys) else None
        name_keys = tuple(keys)
        if not all(term in body or term in numbers or h in heading or any(k in name for name in name_keys)
                   for term, h, k in zip(self.terms, head_terms, self.kana)):
            return None
        if identity and self.name in name_keys:
            return 103, "name"
        if identity and any(name.startswith(self.name) for name in name_keys):
            return 90, "name"
        if any(term in body for term in self.terms) or any(h in heading for h in head_terms):
            return 58, "words"
        return (82 if identity else 40), "name"


class Results:
    """One ephemeral read. Producers check scope before offering any title, name or searchable text."""

    def __init__(self, query, *, group="all", limit=GROUP_LIMIT, newest=False):
        if type(limit) is not int or not 1 <= limit <= SEARCH_ALL_LIMIT:
            raise ValueError("bad_arguments")
        self.query = Query(query)
        self.group = group
        self.limit = min(limit, GROUP_LIMIT) if group == "all" else limit
        self.newest = newest
        self._heaps = {}
        self._counts = Counter()
        self._problems = {}
        self._sequence = 0

    def wants(self, source):
        """Skip disabled or unrequested work at the producer, before reading records."""
        return self.group in ("all", source)

    def include(self, *sources):
        """Register searched groups, including verified empty groups."""
        for source in sources:
            if self.wants(source):
                self._heaps.setdefault(source, [])

    def problem(self, source, state):
        """A partial result must never look like a complete zero."""
        if self.wants(source):
            self.include(source)
            self._problems[source] = state

    def add(self, source, *, title="", text="", names=(), ids=(), identity=False, at=None, matcher=None, **fields):
        """Score before truncating. Never retain all matching bodies or pass raw rows into the response."""
        if not self.wants(source):
            return
        match = (matcher or self.query).match(title, text, names=names, ids=ids, identity=identity)
        if match:
            self.keep(source, match, title=title, text=text, at=at, matcher=matcher, **fields)

    def keep(self, source, match, *, title="", text="", at=None, matcher=None, highlight=None,
             load_fields=None, **fields):
        """Keep the best matching records for this source; ties preserve the source's stable order.

        ``load_fields`` copies metadata only for a row entering the heap, never retaining its cursor.
        ``highlight`` is for a source with its own comparison: its ``spans(text, fold)`` are the parts it hit."""
        heap = self._heaps.setdefault(source, [])
        self._counts[source] += 1
        self._sequence += 1
        score, reason = match
        date = _timestamp(at)
        key = (date, score) if self.newest else (score, date)
        if len(heap) >= self.limit and key <= heap[0][0]:
            return
        if load_fields is not None:
            fields.update(load_fields())
        item = dict(fields, source=source, title=title or "", reason=reason)
        if at is not None:
            item["at"] = at
        if not isinstance(text, str):
            text = ""
        query = matcher or self.query
        if len(text) > _DEFER_EXCERPT_LIMIT:
            item.update(query.snippet(text))
            text = ""
        row = (key, -self._sequence, item, text, query, highlight)
        if len(heap) < self.limit:
            heapq.heappush(heap, row)
        else:
            heapq.heapreplace(heap, row)

    def response(self):
        """Flat items in global order also give the best entry and order within each genre."""
        items = []
        for _, _, item, text, query, highlight in sorted((row for heap in self._heaps.values() for row in heap),
                                                         reverse=True):
            if text:
                item = {**item, **query.snippet(text)}
            if highlight:
                # Located in the final displayed text. The browser only draws these code-point ranges.
                item = {**item, "highlight": {"title": highlight.spans(item["title"], patient_name_key),
                                              "excerpt": highlight.spans(item.get("excerpt", ""), search_fold)}}
            items.append(item)
        groups = [{"source": name, "count": self._counts[name], "more": self._counts[name] > len(heap),
                   **({"problem": self._problems[name]} if name in self._problems else {})}
                  for name, heap in self._heaps.items()]
        return {"groups": groups, "items": items, "limit": self.limit,
                "truncated": any(g["more"] or g.get("problem") for g in groups)}
