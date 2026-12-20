#!/usr/bin/env python3
"""厚生労働省の電子処方箋用法マスタから現行版の検索・照合用TSVを作る（通信なし）。

python3 scripts/development/build_rx_usage.py /path/to/001056865.xlsx [--check]
"""
from __future__ import annotations

import argparse
import hashlib
import io
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import ZipFile

OUTPUT = Path(__file__).resolve().parents[2] / "resources/rx-usage/usage.tsv"
SOURCE = "https://www.mhlw.go.jp/content/11120000/001056865.xlsx"
SHA256 = "7eafb3b6425ae36a8335b429d41ffbbecc2773a879b61fe4020f895feac247af"
COLUMNS = "AHRJKLMNOPQ"
HEADER = "code name kana start end guide condition timing clock interval site"


def extract(source: bytes) -> bytes:
    """Read only the pinned workbook's current sheet, preserving official spelling and row order."""
    if hashlib.sha256(source).hexdigest() != SHA256:
        raise ValueError("用法マスタの原本SHA-256が一致しません")
    with ZipFile(io.BytesIO(source)) as book:
        # Shared strings can include phonetic annotations (rPh); only t and r/t are display text.
        strings = ["".join(t.text or "" for t in si.findall("{*}t") + si.findall("{*}r/{*}t"))
                   for si in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
    lines = [f"# 出典：厚生労働省「電子処方箋用法マスタ」 {SOURCE}",
             f"# 2026-12-20取得 原本SHA-256 {SHA256}",
             f"# 現行表（2025-11-01以降）の{COLUMNS}列を抽出し、見出しを変更してUTF-8のTSVに加工",
             "\t".join(HEADER.split())]
    codes = set()
    for row in sheet.findall("{*}sheetData/{*}row"):
        if int(row.attrib["r"]) < 5:
            continue
        values = {}
        for cell in row.findall("{*}c"):
            col = cell.attrib["r"].rstrip("0123456789")
            value = cell.findtext("{*}v")
            if col in COLUMNS and value is not None:
                values[col] = strings[int(value)] if cell.get("t") == "s" else value
        if not values:
            continue
        fields = [values[col] for col in COLUMNS]
        code, name, kana, start, end, *flags, site = fields
        if (not re.fullmatch("[A-Z0-9]{16}", code) or code in codes or not name or not kana
                or not start <= "20261220" <= end or set(flags) - {"0", "1"}
                or site not in {"0", "1", "2", "3"} or any(re.search(r"[\t\r\n]", v) for v in fields)):
            raise ValueError(f"用法マスタの形式が不正です（{row.attrib['r']}行目）")
        codes.add(code)
        lines.append("\t".join(fields))
    if len(codes) != 1803:
        raise ValueError("用法マスタの件数が一致しません")
    return ("\n".join(lines) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx", type=Path)
    parser.add_argument("--check", action="store_true", help="生成結果と同梱ファイルを比較し、書き込まない")
    args = parser.parse_args()
    data = extract(args.xlsx.read_bytes())
    if args.check:
        if OUTPUT.read_bytes() != data:
            parser.error("同梱の用法マスタが生成結果と一致しません")
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_bytes(data)
    print(f"{OUTPUT.name} SHA-256 {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
