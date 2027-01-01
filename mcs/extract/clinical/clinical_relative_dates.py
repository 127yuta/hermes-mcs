"""投稿の時刻を基準に、日付の文字をコードで解く（#713）。

推論には解かせない。解けない・2通りに読める・曜日と日付が食い違うものは None で、
「日付は投稿で確認」と出す側が決める。年をまたぐ読み（月日だけで来年になるもの）は解かない。
解いた日付には元の文字を並べて返す。"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

_WAREKI = {"令和": 2018, "平成": 1988, "昭和": 1925}  # 元年 = 基準+1
_WEEKDAYS = {"月": 0, "火": 1, "水": 2, "木": 3, "金": 4, "土": 5, "日": 6}
_FULL = re.compile(r"(?:(\d{4})年?|(令和|平成|昭和)(元|\d{1,2})年)?(\d{1,2})月(\d{1,2})日(?:\((.)\)|（(.)）)?")
_NEXT_WEEK = re.compile(r"来週の?([月火水木金土日])曜日?")
_REL_SIMPLE = {"今日": 0, "本日": 0, "明日": 1, "明後日": 2}


def _wareki_year(era, n):
    return _WAREKI[era] + (1 if n == "元" else int(n))


def resolve(text, post_day):
    """post_day は投稿日（date、JST）。返り値は {"date": date, "written": 元の文字} か、
    解けないときは {"date": None, "written": 元の文字, "reason": ...}。日付が2つ以上ある文は解かない。"""
    if not isinstance(text, str) or not isinstance(post_day, date):
        return {"date": None, "written": text, "reason": "unresolvable"}
    norm = unicodedata.normalize("NFKC", text)

    m = _NEXT_WEEK.search(norm)
    if m:
        target = _WEEKDAYS[m.group(1)]
        days_this_week = post_day.weekday()
        start_next = post_day + timedelta(days=(7 - days_this_week))
        return {"date": start_next + timedelta(days=target), "written": m.group(0)}

    simple_hits = [k for k in _REL_SIMPLE if k in norm]
    full_hits = list(_FULL.finditer(norm))
    bare_weekday = re.search(r"(?<![来今])([月火水木金土日])曜日", norm) if "来週" not in norm else None

    if len(full_hits) > 1 or (len(full_hits) + len(simple_hits)) > 1:
        return {"date": None, "written": text, "reason": "multiple_dates"}
    if len(simple_hits) == 1 and not full_hits:
        key = simple_hits[0]
        return {"date": post_day + timedelta(days=_REL_SIMPLE[key]), "written": key}
    if len(full_hits) == 1:
        hit = full_hits[0]
        year_s, era, era_n, month_s, day_s, wd1, wd2 = hit.groups()
        month, day = int(month_s), int(day_s)
        if year_s:
            year = int(year_s)
        elif era:
            year = _wareki_year(era, era_n)
        else:
            year = post_day.year  # 月日だけ: 今年の未来なら今年。年をまたぐ読みは解かない
        try:
            found = date(year, month, day)
        except ValueError:
            return {"date": None, "written": hit.group(0), "reason": "impossible_date"}
        if not year_s and not era and found < post_day:
            return {"date": None, "written": hit.group(0), "reason": "year_rollover"}
        wd = wd1 or wd2
        if wd and wd in _WEEKDAYS and _WEEKDAYS[wd] != found.weekday():
            return {"date": None, "written": hit.group(0), "reason": "weekday_mismatch"}
        return {"date": found, "written": hit.group(0)}
    if bare_weekday:
        return {"date": None, "written": bare_weekday.group(0), "reason": "ambiguous_weekday"}
    return {"date": None, "written": text, "reason": "unresolvable"}
