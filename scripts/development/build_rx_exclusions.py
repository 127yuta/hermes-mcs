#!/usr/bin/env python3
"""同梱医薬品マスターから、処方編201で使えない患者希望用コードだけを抽出する。

python3 scripts/development/build_rx_exclusions.py [--check]
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mcs"))
import _mcs_path  # noqa: E402,F401
import import_drug_master as master  # noqa: E402

OUTPUT = ROOT / "resources/rx-products/exclusions.json"


def patient_choice_codes(rows):
    """第42欄が2で、第41欄の対応先が区分1の行に限る。品名や番号の先頭では判定しない。"""
    kinds = {row[2]: row[41] for row in rows}
    if set(kinds.values()) - {"0", "1", "2"}:
        raise ValueError("選定療養区分を確認してください")
    codes = []
    for row in rows:
        if row[41] == "2":
            if kinds.get(row[40]) != "1" or not re.fullmatch(r"[0-9]{9}", row[2]):
                raise ValueError("患者希望用コードの対応先を確認してください")
            codes.append(row[2])
    if not codes:
        raise ValueError("患者希望用コードがありません")
    return sorted(codes)


def build():
    manifest, archive = master.load_bundled_master()
    rows, digest = master._checked_rows(archive, manifest["member"], manifest["archive_sha256"])
    if digest != manifest["csv_sha256"] or len(rows) != manifest["rows"]:
        raise master.MasterError("bundle_csv_integrity")
    data = {
        "edition": manifest["edition"],
        "source": manifest["source"]["name"],
        "url": manifest["source"]["url"],
        "definition": "https://shinryohoshu.mhlw.go.jp/shinryohoshu/file/info/ymente240906.pdf",
        "archive_sha256": manifest["archive_sha256"],
        "csv_sha256": digest,
        "processing": "hermes-mcsが長期収載品の患者希望用（第42欄が2）の医薬品コードだけを抽出し、昇順に整列。",
        "codes": patient_choice_codes(rows),
    }
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="同梱の除外一覧と比較し、書き込まない")
    args = parser.parse_args()
    data = build()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != data:
            parser.error("患者希望用コードの除外一覧が生成結果と一致しません")
    else:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_bytes(data)
    print(f"{OUTPUT.name} SHA-256 {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
