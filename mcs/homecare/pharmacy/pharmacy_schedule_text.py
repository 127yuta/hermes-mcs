"""処方せんQRと薬の備考にある日程を照合する。日程の生成や日付の補完はしない。"""
import re

from pharmacy_instruction_fields import WEEKDAYS

ALTERNATE_DAY = re.compile(r"隔日|(?<![0-9一二三四五六七八九十])(?:[1一]日(?:おき|置き)|[2二]日(?:ごと|毎|に[1一]回))")
STOP = re.compile(r"中止|服薬休止|服用休止")
_DAY_KEYS = dict(zip("月火水木金土日", WEEKDAYS, strict=True))
_DAY = r"[月火水木金土日](?:曜日?)?"
_WEEKDAYS = re.compile(rf"(?:毎週)?({_DAY}(?:[・、,/と]?{_DAY}){{0,6}})(?:のみ|だけ)?(?:に)?(?:服用|内服)?")
_DAY_LIST = re.compile(rf"{_DAY}(?:[・、,/と]?{_DAY}){{1,6}}")
_END = re.compile(r"(?:(\d{4})[年/])?(\d{1,2})[月/](\d{1,2})日?まで(?:服用|内服)?")
_SCHEDULE_CUE = re.compile(
    r"隔週|毎週|週[0-9一二三四五六七八九十]|[0-9]+週(?:毎|ごと|おき)|[月火水木金土日]曜|"
    r"初日|最終日|[0-9]+(?:月|/)[0-9]+日?(?:から|まで)|(?:服用|内服)休止|"
    r"奇数日|偶数日|(?:[2-9]|[1-9][0-9]+)日(?:ごと|毎|に[0-9]+回)|[0-9一二三四五六七八九十]+日(?:おき|置き)|"
    r"漸減|漸増|休薬|再開|交互|指定日|必要時|適宜|透析日|疼痛時|頓[服用](?!と別包)|[0-9]+[～〜~-][0-9]+回")


def weekday_key(text):
    """曜日の列が句全体を占める場合だけ、構造化指示と比較する集合を返す。"""
    match = _WEEKDAYS.fullmatch(text)
    if match:
        names = re.findall(r"[月火水木金土日]", match[1].replace("曜日", ""))
        if len(names) == len(set(names)):
            return frozenset(_DAY_KEYS[name] for name in names)
    return None


def rule_key(rule):
    """確定した曜日や隔日の指示だけを転記の根拠にする。"""
    value = rule.get("value")
    if rule.get("status") != "confirmed" or not isinstance(value, dict):
        return None
    if value.get("pattern") == "every_other_day":
        return "alternate_day"
    days = value.get("weekdays")
    if value.get("pattern") == "weekdays" and isinstance(days, list) and days and all(day in WEEKDAYS for day in days):
        return frozenset(days)
    return None


def matches_spacing(kind, line, rules, slots):
    """原文に時点の限定がない場合は、対象の全時点について照合する。"""
    remaining = set(slots)
    for rule in rules:
        timings = rule.get("timings") or slots
        if rule_key(rule) != kind or not isinstance(timings, (list, tuple, set)) or any(t not in slots for t in timings):
            return False
        remaining.difference_update(timings)
    return (bool(rules) and not remaining) or (kind == "alternate_day" and line.get("interval_days") == 2)


def has_weekdays(text):
    """生年月日の印字と服用する曜日の列を区別する。"""
    return _DAY_LIST.search(text.replace("生年月日", ""))


def other_condition(text, end):
    """日付は明記された終了日とだけ突き合わせ、連絡事項の「週」「月日」は拾わない。"""
    if match := _END.fullmatch(text):
        year, month, day = match.groups()
        return not (isinstance(end, str) and (not year or end.startswith(year + "-"))
                    and end.endswith(f"-{int(month):02}-{int(day):02}"))
    return (STOP.search(text) or _SCHEDULE_CUE.search(text) or ALTERNATE_DAY.search(text)
            or has_weekdays(text))
