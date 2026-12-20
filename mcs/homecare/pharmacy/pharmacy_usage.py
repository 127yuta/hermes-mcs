"""用法の文字を決まった書き方だけ規則で読む。読めないものは空で返し、推測で埋めない。"""
from __future__ import annotations

from decimal import Decimal
import re

TIMING_WORDS = {"morning": "朝", "noon": "昼", "evening": "夕", "bedtime": "眠前", "waking": "起床時"}
LINE_KINDS = {"regular": "内服", "prn": "頓用", "topical": "外用", "injection": "注射", "other": "その他"}

_PRN = re.compile(r"頓服|頓用|必要時|疼痛時|症状時|発作時|その都度|臨時")
# An exception can refer to a time, a number or the whole instruction. Never apply its positive fragment.
_EXCEPTION = re.compile(r"以外|を除[きくい]|抜き|休薬|中止|不要|禁止|(?:服用|使用|内服|投与|注射|吸入|塗布|貼付)\s*(?:は)?(?:しない|せず)|"
                        r"飲ま(?:ない|ず)|使わ(?:ない|ず)|(?:朝|昼|夕|眠前|起床時)(?:食(?:前|後)?)?(?:は)?(?:なし|無し|抜く|除く)")
# Preserve one character per input position: unread fragments must retain the original spelling.
_WIDTH = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
# Conditions alone are not enough to assign a drug kind, but they do rule out a fixed daily schedule.
_CONDITIONAL = re.compile(r"不眠時|発熱時|便秘時|頭痛時|嘔気時|痛む時|必要に応じ|症状に応じ|の場合|のとき|時のみ")
# A numeric suffix is not another instruction (11日, 11回, 0.1回). Do not take the second end of a range either.
_NUMBER_PREFIX = re.compile(r"[\d.．]\s*$")
_NON_DAILY = re.compile(r"隔日|毎週|曜日|週\s*\d+\s*回|[/／]\s*(?:週|月)|(?:[2-9]|\d{2,})\s*日\s*\d+\s*回|"
                        r"\d+\s*(?:日|週|か月)(?:間)?\s*(?:に|ごとに|おきに)\s*\d+\s*回")
_ALTERNATIVE = re.compile(r"または|又は|もしくは|あるいは|ないし|\d(?:回|錠|包|枚)?から\s*\d|回\s*[、,・/]\s*\d+\s*回(?!\s*\d)")
_LIMIT_BEFORE = re.compile(r"(?:最大(?:で)?|(?<![をが])(?:上限|限度)|多くても|少なくとも|[〜～~‐–−－-])\s*(?:は|[:：])?\s*$")
_LIMIT_AFTER = re.compile(r"\s*[(（]?\s*(?:まで|迄|以内|以下|以上|未満|程度|[/／]\s*[A-Za-z]|[〜～~‐–−－-]|(?:を|が)?(?:上限|限度)|を超え)")
_TOPICAL = re.compile(r"貼付|貼る|塗布|塗る|点眼|点鼻|吸入|坐剤|浣腸|うがい|湿布|外用")
_INJECTION = re.compile(r"注射|皮下注|静注|筋注")
_PER_DAY = re.compile(r"(?:1\s*日|日|毎日)\s*([0-9]{1,2})\s*回|([0-9])\s*回\s*(?:に分け|ずつ)|分\s*([0-9])\b")
_INTERVAL_SPARSE = re.compile(r"隔日")
_INTERVAL_WEEKLY = re.compile(r"週\s*1\s*回|毎週")
_DAILY_QTY = re.compile(r"1\s*日\s*([0-9]+(?:\.[0-9]+)?)\s*(錠|包|枚|カプセル|mg|g|mL|ml|単位|本|瓶|袋)")
_PER_DOSE_QTY = re.compile(r"1\s*回\s*([0-9]+(?:\.[0-9]+)?)\s*(錠|包|枚|カプセル|mg|g|mL|ml|単位|本|瓶|袋)")
_EVERY_MEAL = re.compile(r"毎食(?:直前|前|後|間)?")  # 毎食後・毎食前: morning, noon and evening
_TIMING_PATTERNS = [("waking", re.compile(r"起床時|起床後")), ("morning", re.compile(r"朝食?|毎朝")),
                    ("noon", re.compile(r"昼食?|正午")), ("evening", re.compile(r"夕食?|毎夕")),
                    ("bedtime", re.compile(r"眠前|就寝前|寝る前"))]
_SPAN_PATTERNS = [_PRN, _TOPICAL, _INJECTION, _INTERVAL_SPARSE, _INTERVAL_WEEKLY,
                  _EVERY_MEAL, re.compile(r"食前|食後|食間|食直前"), re.compile(r"服用"), *(pattern for _name, pattern in _TIMING_PATTERNS)]


def read(dose, usage):
    """Parse one line's dose and usage text. Returns the line fields plus ``unread`` parts; never guesses."""
    original = f"{dose or ''} {usage or ''}".strip()
    out = {"line_kind": "", "timings": [], "per_day": None, "daily_quantity": None, "quantity_unit": "",
           "interval_days": None, "unread": []}
    if not original:
        return out
    text = original.translate(_WIDTH)
    if _EXCEPTION.search(text):
        out["unread"] = [original]
        return out
    if _PRN.search(text):
        out["line_kind"] = "prn"
    elif _INJECTION.search(text):
        out["line_kind"] = "injection"
    elif _TOPICAL.search(text):
        out["line_kind"] = "topical"
    every_meal = ("morning", "noon", "evening") if _EVERY_MEAL.search(text) else ()
    times = [name for name, pattern in _TIMING_PATTERNS if name in every_meal or pattern.search(text)]
    out["timings"] = times
    # A maximum may qualify the frequency, the daily amount or the amount per dose.
    # Leave the whole limited expression in unread, including a short suffix such as 「まで」.
    conditional = out["line_kind"] == "prn" or bool(_CONDITIONAL.search(text))
    variable = _NON_DAILY.search(text) or _ALTERNATIVE.search(text)
    rest = list(original)

    def fixed(pattern, key):
        if variable or (conditional and pattern is not _PER_DOSE_QTY):
            return []
        matches = []
        for match in pattern.finditer(text):
            prefix = text[:match.start()]
            if _NUMBER_PREFIX.search(prefix) or _LIMIT_BEFORE.search(prefix) or _LIMIT_AFTER.match(text, match.end()):
                continue
            matches.append(match)
        # Repeated identical instructions are safe. Conflicting ones stay visible in full for manual review.
        return matches if len({key(match) for match in matches}) == 1 else []

    def frequency(match):
        return int(next(group for group in match.groups() if group))

    def amount(match):
        return Decimal(match[1]), match[2]

    per_day = fixed(_PER_DAY, frequency)
    daily = fixed(_DAILY_QTY, amount)
    per_dose = fixed(_PER_DOSE_QTY, amount)
    if per_day and not 1 <= frequency(per_day[0]) <= 24:
        per_day.clear()
    for matches in (daily, per_dose):
        if matches and amount(matches[0])[0] <= 0:
            matches.clear()
    if _INTERVAL_SPARSE.search(text):
        out["interval_days"] = 2
    elif _INTERVAL_WEEKLY.search(text):
        out["interval_days"] = 7
    if per_day:
        out["per_day"] = frequency(per_day[0])
    if daily and per_dose and per_day and daily[0][2] == per_dose[0][2]:
        if amount(daily[0])[0] != amount(per_dose[0])[0] * out["per_day"]:
            daily.clear()
            per_dose.clear()
    if daily:
        out["daily_quantity"], out["quantity_unit"] = float(daily[0][1]), daily[0][2]
    elif per_dose and per_day and not _DAILY_QTY.search(text):
        out["daily_quantity"], out["quantity_unit"] = float(amount(per_dose[0])[0] * out["per_day"]), per_dose[0][2]
    for match in per_day + daily + per_dose:
        rest[match.start():match.end()] = " " * len(match[0])
    if not conditional and out["line_kind"] == "" and (times or out["per_day"] or out["daily_quantity"]):
        out["line_kind"] = "regular"
    # What is left once every recognized pattern is blanked out is what the rules could not read.
    for pattern in _SPAN_PATTERNS:
        for match in pattern.finditer(text):
            rest[match.start():match.end()] = " " * len(match[0])
    rest = "".join(rest)
    # Do not turn an unread range or fraction such as 2-3 or 1/2 into 23 or 12.
    separators = r"[\s、。・/\-]+"
    rest = re.sub(rf"(?<=\d)({separators})(?=\d)|{separators}", r"\1", rest)
    if re.fullmatch(r"[ぁ-ん]{1,2}", rest or ""):
        rest = ""  # a dangling particle or filler hiragana is not an unread part
    if rest:
        out["unread"] = [rest]
    return out
