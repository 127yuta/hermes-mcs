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


def _normalize(text):
    return unicodedata.normalize("NFKC", text).translate(_KATAKANA).upper()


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


def match_name(name: str) -> dict | None:
    """For a prompt to choose a known spelling. Never change the submitted code or label implicitly."""
    return get(_by_name().get("".join(_normalize(name).split()))) if isinstance(name, str) else None


def search(query: str, limit: int = 12) -> list[dict]:
    """Find selectable candidates, without deriving a prescription or assigning a code."""
    if not isinstance(query, str) or type(limit) is not int or limit <= 0:
        return []
    words = _normalize(query).split()
    if not words:
        return []
    text = "".join(words)
    hits = []
    for code, (row, labels) in _index().items():
        exact = text == code or text in labels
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
