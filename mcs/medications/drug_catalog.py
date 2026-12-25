"""在宅記録などから使う医薬品の共通入口（承認済み辞書の公式コードで検索・照会する）。"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping
import re
import unicodedata
from typing import NamedTuple

import drug_map
from mcs_util import fold_blocks, search_fold

CODE_SYSTEM = "mhlw_medicine"


def _dictionary(cfg):
    """The configured, approved dictionary (drug_map.load keeps the last one loaded); else (None, state)."""
    dictionary, state = drug_map.approved_configured(cfg)
    return (dictionary, "active") if dictionary is not None else (None, state)


def status(cfg) -> str:
    """active / unconfigured / unapproved / invalid — why a search may return nothing."""
    return _dictionary(cfg)[1]


def _generic_names(dictionary) -> dict:
    names = {}
    for entry in dictionary.entries.values():
        if entry.kind == "general_name":
            for code in (*entry.source_codes, *(p.medicine for p in entry.products)):
                names.setdefault(code, entry.display)
    return names


def _item(dictionary, product, generic) -> dict:
    return {"code": product.medicine, "code_system": CODE_SYSTEM, "name": product.name,
            "generic_name": generic, "unit": product.unit, "form_code": product.form_code,
            "source_edition": {"dict_id": dictionary.dict_id, "sha256": dictionary.sha256,
                               "as_of": dictionary.source.as_of}}


def _entry_products(entry):
    """Product metadata, else the bare official code of a product identity without it."""
    if entry.kind not in ("product", "general_name"):
        return ()
    if entry.products:
        return entry.products
    return tuple(drug_map.Product(code, entry.display, "", "") for code in entry.source_codes
                 if entry.kind == "product")


def _products(dictionary):
    for entry in dictionary.entries.values():
        yield from _entry_products(entry)


# Number boundaries also matter within words: 5mg must not find 15mg or 2.5mg.
_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?|\.[0-9]+")
_CODE_WORD = re.compile(r"[a-z0-9]+")
_SEP = "\x1f"
# A digits-only word shorter than this is a strength ("1" of 1mg), never the head of a code.
_CODE_HEAD_DIGITS = 4
# (dictionary sha256, search-file path, its signature) -> products in the default order, keyed by code
_INDEX: list = [None, {}]
# index object -> {exact_name_key(row.product.name): (row, ...)} in _index order
_EXACT_NAMES: list = [None, {}]
# dictionary sha256 -> {medicine_code: (Product, generic_name)} in _products order
_PRODUCTS: list = [None, {}]


_NUMBER_BREAK = re.compile(r"(?<=[0-9])[()・\s]+(?=[0-9])")
_GROUPED = re.compile(r"(?<![0-9.,])[0-9]{1,3}(?:,[0-9]{3})+(?![0-9,])")
_AMOUNT = re.compile(rf"{_GROUPED.pattern}(?:\.[0-9]+)?|{_NUMBER.pattern}")
_STRENGTH = re.compile(rf"(?<![0-9.])({_AMOUNT.pattern})"
                       r"[ \t]*(mcg|mg|μg|g|ml|%|錠|カプセル|包|滴|単位)")


def _search_fold(text: str) -> str:
    """Keep adjacent numbers distinct before spelling normalization removes separators."""
    text = unicodedata.normalize("NFKC", text)
    text = _NUMBER_BREAK.sub("\x00", text)
    text = _GROUPED.sub(lambda match: match[0].replace(",", ""), text)
    return drug_map.fold(text)


def _decimal(number: str) -> str:
    """Ignore trailing fractional zeros without rounding or rewriting codes."""
    if number.startswith("."):
        number = "0" + number
    return number.rstrip("0").rstrip(".") if "." in number else number


def _strength_spelling(value):
    return unicodedata.normalize("NFKC", value).casefold()


def contains_strength(value: str) -> bool:
    """Only opt into numeric matching if the user has typed a dose and its unit."""
    return _STRENGTH.search(_strength_spelling(value)) is not None


def _mark_strength(match):
    number, unit = match.groups()
    # NUL is not accepted from a search client. Never equate two different units.
    return "\x00" + _decimal(number.replace(",", "")) + unit


def prescription_text(value: str) -> str:
    """Protect strengths in mixed prescription text without requiring complete dates or IDs."""
    return _STRENGTH.sub(_mark_strength, _strength_spelling(value))


def _original_span(text, key, start, end):
    """Project the selected normalized strength back to the spelling in the prescription."""
    base = prefix = offset = matched = 0
    for pos, block in fold_blocks(text, 256):
        last = pos + len(block)
        part = _strength_spelling(text[matched:last])
        # Adjacent bases (e.g. Hangul Jamo) can also compose. Keep them together.
        if not key.startswith(part, offset):
            continue
        matched = last
        offset += len(part)
        if offset <= start:
            base, prefix = last, offset
        if offset >= end:
            break

    # Only measure prefixes in the block(s) containing this strength. NFKC
    # can expand a unit or compose letters preceding it, changing both offsets.
    def boundary(target):
        positions = range(base, matched + 1)
        return base + bisect_right(positions, target - prefix, key=lambda i: len(_strength_spelling(text[base:i]))) - 1

    a, b = boundary(start), boundary(end)
    return (a, b) if _strength_spelling(text[a:b]) == key[start:end] else None


def prescription_span(text, terms):
    """Find the original strength in a matching term, including a compound such as 5mg/10mL."""
    # Keep spaces until after marking so dates or amounts on separate lines cannot merge.
    original = _strength_spelling(text)
    spans = []

    def mark(match):
        spans.append(match.span())
        return _mark_strength(match)

    key = search_fold(_STRENGTH.sub(mark, original))
    positions = [at + term.index("\x00") for term in terms if "\x00" in term and (at := key.find(term)) >= 0]
    if not positions:
        return None
    # Each leading marker corresponds to exactly one original match, even for
    # ５．００㎎ or 1,005mg whose lengths change after normalization.
    index = key.count("\x00", 0, min(positions))
    return _original_span(text, original, *spans[index]) if index < len(spans) else None


def _amount_key(text: str) -> str:
    return _AMOUNT.sub(lambda match: "\x00" + _decimal(match[0].replace(",", "")) + "\x00", text)


class AmountHighlight:
    """Every place in a displayed text that a search with whole numbers hits: 5mg never marks part of 15mg."""

    def __init__(self, query):
        # The words as they were compared: a number typed apart from its unit is one word.
        self._words = tuple(dict.fromkeys(_STRENGTH.sub(r"\1\2", _strength_spelling(query)).split()))

    def spans(self, text, fold):
        """Merged [start, end) code-point ranges. ``fold`` is the spelling the caller's field is compared in."""
        # One character stays one character, so the offsets are still those of the displayed text.
        flat = "".join(key if len(key := unicodedata.normalize("NFKC", char)) == 1 else char for char in text)
        pieces, at = [], 0
        for number in _AMOUNT.finditer(flat):
            pieces += [(at + start, block) for start, block in fold_blocks(flat[at:number.start()], 1)]
            pieces.append((number.start(), number[0]))
            at = number.end()
        pieces += [(at + start, block) for start, block in fold_blocks(flat[at:], 1)]
        key, sources = "", []
        for start, piece in pieces:
            part = _amount_key(fold(piece))
            key += part
            sources += [(start, start + len(piece))] * len(part)
        found = []
        for word in filter(None, (_amount_key(fold(word)) for word in self._words)):
            hit = key.find(word)
            while hit >= 0:
                found.append((sources[hit][0], sources[hit + len(word) - 1][1]))
                hit = key.find(word, hit + len(word))
        merged = []
        for start, end in sorted(found):
            if merged and merged[-1][1] >= start:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        return merged


def amount_highlight(query):
    """The highlight of a search that compares whole numbers, or None if the query has no number."""
    return AmountHighlight(query) if _NUMBER.search(_strength_spelling(query)) else None


def _text_key(text: str) -> str:
    """Mark each complete number in folded search text, including both parts of e.g. 5mg/10mL."""
    return _NUMBER.sub(lambda match: "\x1e" + _decimal(match[0]) + "\x1e", text)


class _Row(NamedTuple):
    product: drug_map.Product
    generic_name: str | None
    name: str            # folded product name: the default order and the head match
    kana: str            # folded whole kana from the search file, else ""
    text: str            # text keys of names, aliases, generic name, kana and unit, joined by _SEP
    numbers: frozenset   # the numbers in the product name and unit
    codes: tuple         # official, drug-price and general-name codes, folded
    generic: bool | None


def _search_row(product, generic_name=None, *, aliases=(), kana="", codes=(), generic=None):
    """Use the same number boundaries for a catalog product and a retained name."""
    name, unit = _search_fold(product.name), _search_fold(product.unit)
    words = {name, unit, kana, _search_fold(generic_name or ""), *aliases}
    return _Row(product, generic_name, name, kana,
                _SEP.join(sorted(_text_key(w) for w in words if w)),
                frozenset(_decimal(n) for n in _NUMBER.findall(name + _SEP + unit)),
                codes, generic)


def _index(dictionary) -> dict[str, _Row]:
    """Each product once with what a word may match, built once per dictionary and search file."""
    import drug_search_file
    where = drug_search_file.path()
    key = (dictionary.sha256, str(where), drug_search_file.signature(where))
    cached_key, cached_rows = _INDEX
    if cached_key == key:
        return cached_rows
    hints = drug_search_file.load(where)
    # A code match alone can carry the generic mark, never another edition's search terms or ranking.
    same_edition = hints is not None and hints.dict_id == dictionary.dict_id
    generic_names = _generic_names(dictionary)
    products, texts, codes = {}, {}, {}
    for entry in dictionary.entries.values():
        # Multi-product entries pool brand names and kana without their owner.
        # Only the general display is shared. Product name and kana come from the code below.
        aliases = () if len(entry.products) > 1 else {_search_fold(alias) for alias in entry.aliases}
        own = entry.id.rsplit(":", 1)[-1].casefold() if entry.kind == "general_name" else None
        for product in _entry_products(entry):
            code = product.medicine
            products.setdefault(code, product)
            texts.setdefault(code, set()).update(aliases)
            codes.setdefault(code, {code}).update({own} if own else ())
    rows = []
    for code, product in products.items():
        hint = hints.rows.get(code) if hints is not None else None
        price = hint[0].casefold() if same_edition and hint else ""
        kana = _search_fold(hint[1]) if same_edition and hint else ""
        rows.append(_search_row(product, generic_names.get(code), aliases=texts[code], kana=kana,
                                codes=tuple(sorted(codes[code] | ({price} if price else set()))),
                                generic=hint[2] if hint else None))
    rows.sort(key=lambda row: (row.name, row.product.medicine))
    # keyed by the stat of the file actually read: a file replaced meanwhile rebuilds next time
    result = {row.product.medicine: row for row in rows}
    _INDEX[:] = [key if hints is None else key[:2] + (hints.signature,), result]
    _EXACT_NAMES[:] = [None, {}]
    return result


def _exact_name_index(dictionary) -> dict[str, tuple[_Row, ...]]:
    """Group indexed rows by exact_name_key once per built _index, keeping _index order."""
    index = _index(dictionary)
    cached_index, cached_names = _EXACT_NAMES
    if cached_index is index:
        return cached_names
    grouped: dict[str, list[_Row]] = {}
    for row in index.values():
        grouped.setdefault(exact_name_key(row.product.name), []).append(row)
    result = {key: tuple(rows) for key, rows in grouped.items()}
    _EXACT_NAMES[:] = [index, result]
    return result


def _product_lookup(dictionary) -> dict[str, tuple[drug_map.Product, str | None]]:
    """Lightweight code -> (product, generic_name) cache for lookup without building _index."""
    cached_sha, cached_products = _PRODUCTS
    if cached_sha == dictionary.sha256:
        return cached_products
    generic_names = _generic_names(dictionary)
    products: dict[str, tuple[drug_map.Product, str | None]] = {}
    for product in _products(dictionary):
        products.setdefault(product.medicine, (product, generic_names.get(product.medicine)))
    _PRODUCTS[:] = [dictionary.sha256, products]
    return products


def _words(query) -> tuple:
    """Keep the folded word for code/head matches and its numeric key for text matches."""
    if not drug_map.valid_text(query) or not _search_fold(query):
        raise ValueError("drug_catalog_query")
    # Treat a number and its unit as one condition, even with a space. Otherwise
    # the "5" of 5mL and the "mg" of 15mg together satisfy a query for "5 mg".
    joined = _STRENGTH.sub(r"\1\2", _strength_spelling(query))
    words = []
    for part in joined.split():
        word = _search_fold(part)
        if word and all(word != w for _, w, _ in words):
            kind = ("number" if _NUMBER.fullmatch(word)
                    else "code" if _CODE_WORD.fullmatch(word) else "text")
            words.append((kind, word, _decimal(word) if kind == "number" else _text_key(word)))
    if not words:
        raise ValueError("drug_catalog_query")
    return tuple(words)


def _with_unit(row, unit):
    folded = _search_fold(unit)
    return row._replace(text=row.text + _SEP + _text_key(folded),
                        numbers=row.numbers.union(_decimal(n) for n in _NUMBER.findall(folded)))


def _matches(row: _Row, words, display_unit=None, *, listed_code="") -> bool:
    """Every word hits: a number by strength or, from four digits, code head; a code word also by code head."""
    if display_unit:
        product = row.product
        unit = display_unit(product.medicine, product.unit)
        if unit and unit != product.unit:
            row = _with_unit(row, unit)
    for kind, word, key in words:
        coded = ((kind == "code" or kind == "number" and len(word) >= _CODE_HEAD_DIGITS)
                 and (word in listed_code or any(code.startswith(word) for code in row.codes)))
        if kind == "number":
            if key not in row.numbers and not coded:
                return False
        elif key not in row.text and not coded:
            return False
    return True


def listed_product_matcher(cfg, query):
    """Match the current name of an already listed product without paging through unrelated drugs.

    Only an approved product with the same code system can supply new names, units and aliases.
    Otherwise search just the listed name and code. Partial codes follow the adopted-drug list.
    """
    words = _words(query)
    dictionary, state = _dictionary(cfg)
    index = _index(dictionary) if dictionary is not None else {}

    def match(system, code, name):
        row = index.get(code) if system == CODE_SYSTEM else None
        known = row is not None
        if not known:
            row = _search_row(drug_map.Product(code, name, "", ""))
        if not _matches(row, words, listed_code=code.casefold()):
            return None
        return {"name": row.product.name, "unit": row.product.unit, "generic_name": row.generic_name,
                "in_master": known if dictionary is not None else None}

    return match, state


def _preferred(value) -> tuple[frozenset, dict] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) - {"adopted", "recent"}:
        raise ValueError("drug_catalog_preferred")
    adopted, recent = value.get("adopted", ()), value.get("recent", {})
    if isinstance(adopted, (str, bytes)) or not isinstance(recent, Mapping):
        raise ValueError("drug_catalog_preferred")
    try:
        adopted = frozenset(adopted)
    except TypeError:
        raise ValueError("drug_catalog_preferred") from None
    if (not all(isinstance(code, str) for code in adopted)
            or not all(isinstance(code, str) and type(count) is int and count >= 0
                       for code, count in recent.items())):
        raise ValueError("drug_catalog_preferred")
    return adopted, dict(recent)


def reference_matches(dictionary, query, *, check):
    """Match every word on a single reference identity, including its own names and ID.

    The chat dictionary can have ingredients or classes without a catalog product.
    Number boundaries apply to strengths, while long codes can be searched in parts.
    """
    words = [(word, _text_key(word), kind != "number" or len(word) >= _CODE_HEAD_DIGITS)
             for kind, word, _ in _words(query)]
    # Use the dictionary's existing folded index to eliminate unrelated identities.
    # Numeric words need the full spelling (5.0mg, 5mg and 15mg are distinct keys there).
    anchor = max((word for word, _, _ in words if not _NUMBER.search(word)), key=len, default="")
    entries = dictionary.matching(anchor, check=check)[0] if anchor else dictionary.entries
    for code in sorted(entries):
        check()
        entry = entries[code]
        display = _text_key(_search_fold(entry.display))
        missing = [term for term in words if term[1] not in display]
        if missing:
            identifier = entry.search_id
            missing = [term for term in missing if not (term[2] and term[0] in identifier)]
        matched = []
        for alias in entry.aliases:
            if not missing:
                break
            if alias == entry.display:
                continue
            name = _text_key(_search_fold(alias))
            rest = [term for term in missing if term[1] not in name]
            if len(rest) < len(missing):
                matched.append(alias)
                missing = rest
        if not missing:
            yield entry, matched


def product_matches(cfg, query, *, check):
    """Stream approved product matches before any display limit, or None if unavailable."""
    dictionary, _ = _dictionary(cfg)
    if dictionary is None:
        return None
    return _matching_rows(dictionary, _words(query), check=check)


def _matching_rows(dictionary, words, exclude=frozenset(), display_unit=None, check=None):
    """Share code, strength and unit handling between ranked search and product selection."""
    for row in _index(dictionary).values():
        if check:
            check()
        product = row.product
        if product.medicine in exclude:
            continue
        if len(words) == 1 and words[0][0] == "text":
            # A display unit only adds text. Most products retain their dictionary unit.
            key = words[0][2]
            if key in row.text:
                yield row
            elif display_unit:
                unit = display_unit(product.medicine, product.unit)
                if unit and unit != product.unit and key in _with_unit(row, unit).text:
                    yield row
        elif _matches(row, words, display_unit):
            yield row


def _search(cfg, query, limit, preferred, exclude=frozenset(), display_unit=None):
    """Return all eligible rows in rank order before pagination."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("drug_catalog_limit")
    words = _words(query)
    ranks = _preferred(preferred)
    dictionary, state = _dictionary(cfg)
    if dictionary is None:
        return None, [], ranks, state
    hits = list(_matching_rows(dictionary, words, exclude, display_unit))
    if ranks is not None:
        adopted, recent = ranks
        exact = _search_fold(query)
        heads = tuple(word for kind, word, _ in words if kind != "number")

        def rank(row):
            code = row.product.medicine
            tier = 0 if code in adopted else 1 if code in recent else 2
            head = row.name.startswith(heads) or row.kana.startswith(heads)
            # stable: the default (name, code) order stays within each rank
            return row.name != exact, tier, -recent.get(code, 0) if tier == 1 else 0, not head
        hits.sort(key=rank)
    return dictionary, hits, ranks, state


def search(cfg, query, *, limit=20) -> list[dict]:
    """Products where every space-separated word hits; nothing without an approved dictionary.

    A text word matches a name, alias, generic name, kana or unit; a letter/digit word also
    the head of an official, drug-price or general-name code; a digits-only word only
    a number of the name or unit or, from four digits, a code head. Ordered by product name."""
    dictionary, rows, _, _ = _search(cfg, query, limit, None)
    return [_item(dictionary, row.product, row.generic_name) for row in rows[:limit]]


def search_page(cfg, query, *, limit=20, preferred=None, exclude=frozenset(),
                display_key=None, display_unit=None, include_status=False) -> dict:
    """``search`` with marks and the count beyond ``limit``, optionally ranked.

    ``preferred`` is None (the default order of ``search``) or a mapping with
    ``adopted`` (official codes) and ``recent`` (official code -> use count). Given
    one, exact product names come first, then adopted, recent by count and the rest; within
    each, a word at the head of the name or kana first. Apply excluded medicine
    codes and ranking before counting or cutting the page. A display_unit(code, unit)
    callback adds a searchable unit while preserving the dictionary unit.
    With include_status, report the state from the same dictionary read."""
    dictionary, rows, ranks, state = _search(cfg, query, limit, preferred, exclude, display_unit)
    adopted, recent = ranks or (frozenset(), {})
    counts = Counter(map(display_key, rows)) if display_key else None
    items = []
    for row in rows[:limit]:
        item = _item(dictionary, row.product, row.generic_name)
        item.update(generic=row.generic, adopted=row.product.medicine in adopted,
                    recent=row.product.medicine in recent)
        if counts is not None:
            item["ambiguous"] = counts[display_key(row)] > 1
        items.append(item)
    page = {"items": items, "more": len(rows) - len(items)}
    if include_status:
        page["status"] = state
    return page


def preserve_number_gaps(name: str) -> str:
    """Protect separate numbers before folding whitespace in a catalog name or label."""
    name = unicodedata.normalize("NFKC", name)
    return _NUMBER_BREAK.sub(lambda m: "\x00" if m[0].isspace() else m[0], name)


def exact_name_key(name: str) -> str:
    """Keep numeric whitespace boundaries without relaxing punctuation for CSV adoption."""
    return search_fold(preserve_number_gaps(name))


def lookup_names(cfg, names) -> dict:
    """Group all exact product matches by normalized name, independent of search pagination."""
    wanted = {exact_name_key(name) for name in names}
    matches = {}
    if wanted:
        dictionary, _ = _dictionary(cfg)
        if dictionary is not None:
            by_name = _exact_name_index(dictionary)
            for key in wanted:
                rows = by_name.get(key)
                if rows:
                    matches[key] = [_item(dictionary, row.product, row.generic_name) for row in rows]
    return matches


def lookup_many(cfg, codes) -> dict:
    """Products by official code, with the generic mark, for the codes the approved dictionary has.

    Direct lookups in the cached index instead of a full scan; {} without an approved dictionary."""
    if isinstance(codes, (str, bytes)):
        raise ValueError("drug_catalog_code")
    wanted = set(codes)
    if not all(isinstance(code, str) and code and len(code) <= 64 for code in wanted):
        raise ValueError("drug_catalog_code")
    dictionary, _ = _dictionary(cfg)
    if dictionary is None or not wanted:
        return {}
    index = _index(dictionary)
    return {code: {**_item(dictionary, row.product, row.generic_name), "generic": row.generic}
            for code in wanted if (row := index.get(code)) is not None}


def edition(cfg) -> dict:
    """What a screen shows about the dictionary: its state, edition and digest, and the search file's state."""
    import drug_search_file
    dictionary, state = _dictionary(cfg)
    if dictionary is None:
        return {"status": state, "as_of": None, "sha256": None, "search_file": None}
    return {"status": state, "as_of": dictionary.source.as_of, "sha256": dictionary.sha256,
            "search_file": drug_search_file.state(dictionary.dict_id)["state"]}


def lookup(cfg, code) -> dict | None:
    """One product by its official medicine code; None when unknown or no approved dictionary."""
    if not isinstance(code, str) or not code or len(code) > 64:
        raise ValueError("drug_catalog_code")
    dictionary, _ = _dictionary(cfg)
    if dictionary is None:
        return None
    hit = _product_lookup(dictionary).get(code)
    if hit is None:
        return None
    product, generic = hit
    return _item(dictionary, product, generic)
