"""電子処方箋の現行用法マスタを検索し、選択したコードの正式名称と補足条件を返す。"""
from __future__ import annotations

import csv
from functools import cache
import hashlib
from pathlib import Path
import re
import unicodedata

EDITION = "20251101"
DUMMY_CODE = "0X0XXXXXXXXX0000"
_PATH = Path(__file__).resolve().parents[3] / "resources/rx-usage/usage.tsv"
_SHA256 = "f01c64b5b4cc4dd108205e868391dbd25e2fbc4cb69dfe96ba67ca89c29f8f40"
_KATAKANA = str.maketrans({i: i + 0x60 for i in range(0x3041, 0x3097)})


_INTERVAL_GOTO = re.compile(r"時間\s*毎")


def _normalize(text):
    # 時間毎 is read じかんごと and often written that way; fold it into one spelling on both
    # the master and the query side, the way NFKC folds width. Whitespace inside the interval
    # is noise because the exact and contiguous keys strip all of it afterwards.
    # 毎食・毎日 keep their own reading.
    folded = unicodedata.normalize("NFKC", text).translate(_KATAKANA).upper()
    return _INTERVAL_GOTO.sub("時間ゴト", folded)


# The 2025-11 sheet's layout (2, 4, 6) defines the first three characters of a *known* code.
# The mapping to our form and route fields is a local contradiction check, not a prescribing rule.
_ROUTES = {"30": ("intravenous", "central_venous", "peripheral_iv_drip", "continuous_iv"),
           "31": ("central_venous", "intravenous", "continuous_iv"),
           "32": ("subcutaneous", "continuous_sc"), "33": ("intramuscular",), "3A": ("epidural",)}
# A one-shot injection is neither a drip nor a continuous infusion.
_NOT_ONE_SHOT = frozenset({"continuous_sc", "peripheral_iv_drip", "continuous_iv"})
_SLOTS = (("起床時", "waking"), ("朝", "morning"), ("昼", "noon"), ("夕", "evening"), ("就寝", "bedtime"))


def _constraints(row):
    code = row["code"]
    as_needed = code[2] == "5"
    # 101 medication forms differ from the usage master's basic categories. Do not infer a drug
    # from an infusion, a material or an unknown form. Guide 2(エ) includes oral application in external use.
    if code[0] == "1":
        forms = ("2" if as_needed else "1", "4")
        if code.startswith("13"):
            forms += ("3",)
    else:
        forms = {"2": ("3",), "3": ("5",), "4": ("3", "5")}[code[0]]
    # Compare only time slots fully represented by the original label. Do not turn hours into meals.
    slots = ()
    if code[2] in ("1", "6"):
        label = row["name"].split("　", 1)[0]
        explicit = tuple(key for word, key in _SLOTS if word in label)
        if len(explicit) == row["per_day"]:
            slots = explicit
    # The optional route selector covers only a subset of the official injection and
    # instillation sites. Keep the precise route on 111, with no extra route or "other"
    # for an explicit site outside that subset. A local lesion alone doesn't specify one.
    routes = _ROUTES.get(code[:2], ("other",) if code[0] in "34" and code[1] != "Z" else ())
    one_shot = code[0] == "3" and "ワンショット" in row["name"]
    if one_shot:
        routes = tuple(route for route in routes if route not in _NOT_ONE_SHOT)
    # A one-shot injection is never a drip or a continuous infusion, even where the site alone
    # leaves the route unrestricted (an empty allowed list cannot exclude anything by itself).
    forbidden = tuple(sorted(_NOT_ONE_SHOT)) if one_shot else ()
    return {"as_needed": as_needed, "forms": forms + ("6", "9"), "routes": routes,
            "forbidden_routes": forbidden, "timings": slots}


@cache
def _index():
    data = _PATH.read_bytes()
    if hashlib.sha256(data).hexdigest() != _SHA256:
        raise ValueError("用法マスタのSHA-256が一致しません")
    lines = (line for line in data.decode("utf-8").splitlines() if not line.startswith("#"))
    index = {}
    for row in csv.DictReader(lines, delimiter="\t"):
        for key in ("guide", "condition", "timing", "clock", "interval"):
            row[key] = row[key] == "1"
        row["site"] = int(row["site"])
        # Only counts literally fixed by the current sheet. The fourth code character can denote a range.
        count = re.match(r"１日([０-９]+)回(?!程度)", row["name"])
        row["per_day"] = int(count[1]) if count else None
        row["specify_count"] = row["name"].startswith("１日○回")
        row["variable"] = "～" in row["name"] or "回程度" in row["name"]
        row.update(_constraints(row))
        labels = tuple("".join(_normalize(row[key]).split()) for key in ("name", "kana"))
        index[row["code"]] = row, labels
    return index


def get(code: str) -> dict | None:
    """Exact official code only. Dummy free text and historical editions are separate."""
    item = _index().get(code) if isinstance(code, str) else None
    return item[0].copy() if item else None


@cache
def _by_name():
    return {labels[0]: code for code, (_, labels) in _index().items()}


@cache
def _by_official_name():
    names = {}
    for code, (row, _) in _index().items():
        names.setdefault(row["name"], []).append(code)
    return names


def direction_masters(lines) -> dict:
    """The current entries a record's lines name, keyed by code: the hint every reader of a record attaches.

    Only a line on this edition whose usage still reads as the entry's name gets one; the saved line stays as it was."""
    masters = {}
    for line in lines:
        direction = line.get("direction") or {}
        if direction.get("edition") == EDITION:
            entry = get(direction.get("code"))
            if entry and entry["name"] == line.get("usage"):
                masters[entry["code"]] = entry
    return masters


def official_name(name: str) -> dict | None:
    """The one entry whose official name is exactly this text, without folding width or spaces (#1429).

    None when no entry or more than one has it. A read prescription uses this; ``match_name`` folds."""
    codes = _by_official_name().get(name) if isinstance(name, str) else None
    return get(codes[0]) if codes and len(codes) == 1 else None


def match_name(name: str) -> dict | None:
    """For a prompt to choose a known spelling. Never change the submitted code or label implicitly."""
    return get(_by_name().get("".join(_normalize(name).split()))) if isinstance(name, str) else None


def _expand(text):
    return text.replace("毎食", "朝昼夕食").replace("寝ル前", "就寝前")


@cache
def _labels():
    return frozenset(label for _, labels in _index().values() for label in labels if label)


def is_listed(query: str) -> bool:
    """Check a code, name or reading without choosing the entry on the user's behalf."""
    if not isinstance(query, str):
        return False
    text = "".join(_normalize(query).split())
    return text == DUMMY_CODE or text in _index() or _expand(text) in _labels()


def search(query: str, limit: int = 12, *, form: str = "") -> list[dict]:
    """Find selectable candidates, without deriving a prescription or assigning a code."""
    if not isinstance(query, str) or type(limit) is not int or limit <= 0:
        return []
    words = _expand(_normalize(query)).split()
    if not words:
        return []
    text = _expand("".join(words))
    hits = []
    for code, (row, labels) in _index().items():
        exact = text == code or text in labels
        if form and form not in row["forms"] and not exact:
            continue
        prefix = code.startswith(text) or any(label.startswith(text) for label in labels)
        contiguous = prefix or any(text in label for label in labels)
        if not contiguous and (len(words) == 1 or not all(
                code.startswith(word) or any(word in label for label in labels) for word in words)):
            continue
        rank = (not exact, not contiguous, row["guide"], not prefix, len(labels[0]))
        hits.append((rank, row))
    # Stable ties follow the official sheet, with no clinical preference inferred.
    hits.sort(key=lambda hit: hit[0])
    return [row.copy() for _, row in hits[:min(limit, 50)]]
