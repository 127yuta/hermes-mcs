"""お薬手帳・薬の説明の紙・持参薬の一覧の文字から、併用薬の候補を規則で作る部分（#718）。

- 今も飲んでいるかは判断しない。調剤日と日数を並べ、計算できるときだけ
  「調剤日から日数が過ぎています」を事実として添える。飲んでいるかは薬剤師が本人に確かめる
- 台帳の今の処方にある薬は「台帳にあります」の印で既定で候補から外す（開けば見える）
- 重複・相互作用の判定はしない。判定の文を出さない
- マスターに一致しなくても読んだ文字のまま候補にする（照合なし）
- 出どころの名前を関係する事業所の台帳へ自動で足さない
- 手帳の薬を現在の使用や薬局の交付と同一視しない。二重処方や現薬の自動確定はしない"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

_DATE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_DAYS = re.compile(r"(\d{1,3})日分")


def group_by_dispense_day(text):
    """1ページに複数の日の記録があるとき、調剤日ごとのかたまりに分ける。
    日付の読めないかたまりは日付を空にする。返り値: [{day_text, lines}]。"""
    if not isinstance(text, str):
        return []
    norm = unicodedata.normalize("NFKC", text)
    groups = []
    current = {"day_text": None, "lines": []}
    for line in norm.splitlines():
        hit = _DATE.search(line)
        if hit and ("調剤" in line or "交付" in line or "年月日" in line):
            if current["lines"]:
                groups.append(current)
            current = {"day_text": hit.group(0), "lines": [line]}
        else:
            current["lines"].append(line)
    if current["lines"]:
        groups.append(current)
    return groups or []


def days_passed_fact(day_text, days, today):
    """計算できるときだけ事実を添える。計算できないものは None（推測しない）。"""
    hit = _DATE.fullmatch(day_text or "")
    if not hit or not days:
        return None
    try:
        start = date(int(hit.group(1)), int(hit.group(2)), int(hit.group(3)))
    except ValueError:
        return None
    end = start + timedelta(days=int(days) - 1)
    if end < today:
        return "調剤日から日数が過ぎています"
    return None


def candidates(items, ledger_drug_names, master_names=None, today=None):
    """items: [{name_text, day_text, days, source_text}]。
    ledger_drug_names: 台帳の今の処方の正規化した名前の集合。master_names: 薬剤マスター（None=使えない）。
    返り値: 候補（既定外しの印つき）と、判定はしない旨の注意。"""
    out = []
    for item in items:
        name = item.get("name_text")
        if not name:
            continue
        norm = unicodedata.normalize("NFKC", name).replace(" ", "")
        in_ledger = any(norm == unicodedata.normalize("NFKC", x).replace(" ", "") or
                        norm in unicodedata.normalize("NFKC", x).replace(" ", "")
                        for x in ledger_drug_names)
        verified = None
        if master_names is None:
            verified = "unverified"
        elif any(norm in unicodedata.normalize("NFKC", m).replace(" ", "") for m in master_names):
            verified = "matched"
        else:
            verified = "unmatched"  # 一般の薬・健康食品も読んだ文字のまま候補にする
        fact = days_passed_fact(item.get("day_text"), item.get("days"), today) if today else None
        out.append({"name_text": name, "day_text": item.get("day_text"), "days": item.get("days"),
                    "source_text": item.get("source_text"),
                    "in_ledger": in_ledger, "excluded_by_default": in_ledger,
                    "verification": verified, "elapsed_fact": fact,
                    "note": "飲んでいるかは確かめて選んでください" if fact is None else None})
    return {"items": out,
            "note": "併用薬の候補です。今も飲んでいるかはここでは判断しません。重複・相互作用の判定はしません。"
                    "台帳の交付や現在の使用と同一視しません。出どころの事業所は自動では登録しません。"}
