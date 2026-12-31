"""処方せんQRと薬の備考にある日程を照合する。日程の生成や日付の補完はしない。"""
from datetime import date, timedelta
import re
import unicodedata

from homecare_records import calendar_date
import pharmacy_dosage
from pharmacy_instruction_fields import WEEKDAYS, count_weekdays

ALTERNATE_DAY = re.compile(
    r"(?:隔日|(?<![0-9一二三四五六七八九十])(?:[1一]日(?:おき|置き)|[2二]日(?:ごと|毎|に[1一][回度])))"
    r"(?:に?(?:服用|内服)(?:する)?)?")
STOP = re.compile(r"中止|服薬休止|服用休止")
_DAY_KEYS = dict(zip("月火水木金土日", WEEKDAYS, strict=True))
_DAY = r"[月火水木金土日](?:曜(?:日(?!曜))?)?"
_WEEKDAYS = re.compile(rf"(?:毎週)?({_DAY}(?:[・、,/と]?{_DAY}){{0,6}})(?:のみ|だけ)?(?:に?(?:服用|内服)(?:する)?)?")
_DAY_LIST = re.compile(rf"毎週|[月火水木金土日]曜|{_DAY}(?:[・、,/と]?{_DAY}){{1,6}}")
_DAY_TIMING = r"朝|昼|夕|夜|起床時|就寝[前時]?|寝る前|眠前|空腹時|食(?:直?[前後]|事中|間|2時間後)"
_LIMITED_DAY = re.compile(rf"[月火水木金土日](?:のみ|だけ|に(?:限|服用|内服|飲)|{_DAY_TIMING})")
_DAY_LIMIT = re.compile(
    rf"(?:^|[^\w]|毎週|{_DAY_TIMING}|"
    r"分[0-9一二三四五六七八九十]{1,2}|回|錠|包|カプセル|滴|枚|本|個|(?i:mg|g|ml|μg)|(?:服用|内服)(?!日)|は)"
    + _LIMITED_DAY.pattern)
_DAY_GROUP = rf"(?:平日|祝日|休日|{_DAY}(?:から|[〜~−-]){_DAY})"
_DAY_GROUP_TEXT = re.compile(_DAY_GROUP)
_PRINT_GROUP = re.compile(rf"(?:(?:袋|薬袋|ラベル|分包紙)に)?{_DAY_GROUP}を?印[字刷](?:してください)?")
_METHOD_ONLY = re.compile(r"(?:(?:多めの|コップ[1一]杯の)?水(?:だけ|のみ)?で|噛まずに|かまずに)(?:服用|内服|飲む)(?:する|してください)?")
_VISIT = re.compile(r"(?:[1-9]|1[0-2])月[0-9]{1,2}回受診")
_NUMBER = r"[0-9一二三四五六七八九十]{1,3}"
_RANGE = rf"{_NUMBER}(?:[〜~−・-]|から){_NUMBER}"
_WEEK_COUNT = re.compile(r"週に?([1-7])回(.+)")
_INTERVAL = re.compile(r"([1-9][0-9]?)日(?:ごと|毎)(?:に?(?:服用|内服)(?:する)?)?")
_TAKE = r"(?:服用|服薬|内服|投与)"
_REST = r"(?:休薬|休止|お?休(?:み|む|んで|(?=$|[、,。;])))"
_CYCLE = re.compile(
    rf"(?<![0-9])([0-9]{{1,3}})(日|週)間?(?:連続)?{_TAKE}"
    r"(?:(?:した|の)?(?:後|あと)[には]?|して|し)?[・、,]?"
    rf"([0-9]{{1,3}})(日|週)間?は?{_REST}(?:を?繰り返す)?")
# 服用期間の直後に限らず、休む期間の明記だけでも連日とは扱わない。
_REST_SPAN = re.compile(rf"{_NUMBER}(?:日|週)間?は?{_REST}")
# 自由文から開始日や期間を補わない。期間だけの休業案内は服用の指示に含めない。
_TAKE_SPAN = re.compile(
    rf"[0-9]{{1,2}}[月/-][0-9]{{1,2}}日?から{_NUMBER}[日週]間(?:のみ|だけ)?$|"
    rf"{_NUMBER}[日週]間(?:は|連続|のみ|だけ)?{_TAKE}")
_DOSE_RANGE = re.compile(rf"{_RANGE}回")
_COUNT_LIST = re.compile(rf"(?:週|月)に?{_NUMBER}、{_NUMBER}[回度]")
_FREQUENCY = re.compile(
    r"隔[週月]|毎月|週末|奇数日|偶数日|指定日|透析日|"
    rf"週間?(?:に|で|当たり|あたり)?(?:{_NUMBER}|数[回度日])|"
    rf"月間?(?:に|で|当たり|あたり)?(?:{_RANGE}|{_NUMBER}|数)(?:回|度)|"
    rf"{_NUMBER}(?:週|[かカヶケ箇]?月)間?(?:毎|ごと|おき|置き)")
_DAY_INTERVAL = re.compile(
    rf"(?:{_RANGE}|{_NUMBER})日(?:おき|置き)|"
    rf"(?:{_RANGE}|[2-9二三四五六七八九十]|[1-9一二三四五六七八九十][0-9一二三四五六七八九十]{{1,2}})日"
    rf"(?:ごと|毎|に{_NUMBER}回|に[1-9一二三四五六七八九十]度)")
_DATE_LABEL = re.compile(r"(?:年|交付|処方|調剤|服用)月日(?!曜)")
_FINISH = rf"(?:まで(?:{_TAKE}(?:してください|する)?)?|(?:で|に|をもって)?(?:{_TAKE}を?)?終了)"
_CLOSURE = re.compile(
    rf"(?:(?:当|調剤)?薬局|デイサービス)(?:は|が|の)?(?:(?:毎週)?{_DAY}(?:・?{_DAY}){{0,6}}|{_NUMBER}[日週]間?|"
    r"(?:[0-9]{4}[-/年])?[0-9]{1,2}[-/月][0-9]{1,2}日?(?:まで|から)?)"
    r"(?:は|が|の)?(?:お?休み|休業|休局)(?:です)?")
_END = re.compile(r"(?:(\d{4})[年/])?(\d{1,2})[月/](\d{1,2})日?" + _FINISH)
_ISO_END = re.compile(r"(\d{4}-\d{2}-\d{2})" + _FINISH)
_VISIT_BY = re.compile(r"(?:次回)?(?:[0-9]{4}[-/年])?[0-9]{1,2}[-/月][0-9]{1,2}日?までに(?:受診|再診)(?:してください)?")
_SCHEDULE_CUE = re.compile(
    rf"初日|最終日|[0-9]+(?:月|/|-)[0-9]+日?(?:から|{_FINISH})|(?:服用|内服)休止|"
    r"漸減|漸増|休薬|再開|交互|必要時|適宜|疼痛時|頓[服用](?!と別包)")


def compact_note(text):
    """「一包化 月のみ 食前」の曜日直前の区切りを残し、「1 日だけ」の数量はつなげる。"""
    words = unicodedata.normalize("NFKC", text).split()
    compact = "".join(words)
    if len(words) < 2 or not _LIMITED_DAY.search(compact):
        return compact
    offset = 0
    for i, word in enumerate(words):
        if (offset and _LIMITED_DAY.match(compact, offset)
                and not (word[0] in "月日" and compact[offset - 1].isnumeric())):
            words[i] = " " + word
        offset += len(word)
    return "".join(words)


def weekday_key(text):
    """曜日の列が句全体を占める場合だけ、構造化指示と比較する集合を返す。"""
    match = _WEEKDAYS.fullmatch(text.replace(" ", ""))
    if match:
        # 「土曜 日曜」を詰めた「土曜日曜」の日を、土曜日の末尾として消さない。
        names = [token[0][0] for token in re.finditer(_DAY, match[1])]
        if len(names) == len(set(names)):
            return frozenset(_DAY_KEYS[name] for name in names)
    return None


DAILY_MARKER = re.compile("毎日|連日")
DAILY_COUNT_PREFIX = re.compile(r"(?:(?:1|一)日に?|毎日)([0-9]{1,2}|[一二三四五六七八九十]{1,3})回")
_DOSE_ACTIONS = ("服用", "内服", "飲用", "服薬", "投与")
_DOSE_ENDINGS = tuple(action + ending for action in _DOSE_ACTIONS
                      for ending in ("してください", "して下さい", "すること", "する", ""))
DOSE_VERBS = tuple(prefix + verb for verb in (
    *_DOSE_ENDINGS, "飲んでください", "飲んで下さい", "飲むこと", "飲む", "飲んで") for prefix in ("を", ""))
_TEXT_CONNECTORS = ("及び", "および", "並びに", "ならびに", "、", "・", "と", "に")
# 選択肢や回数の追記は、時点が並んだだけの用法に読み替えない。
_UNCERTAIN_TIMING = re.compile(rf"又は|または|若しくは|もしくは|或いは|あるいは|/|か|も|のいずれか|の{_NUMBER}回")
_NUMBERED_SLOT = re.compile(r"[0-9]{1,2}[.)]?")
_MEAL_SUFFIX = re.compile(r"直?[前後]|事中|2時間後")
_MEAL_SLOTS = {"朝": "morning", "昼": "noon", "夕": "evening"}
SLOT_WORDS = {**_MEAL_SLOTS, "起床時": "waking", "就寝前": "bedtime", "寝る前": "bedtime", "眠前": "bedtime", "就寝": "bedtime"}


def _meal_timing(text: str, pos: int):
    if text.startswith("毎食", pos):
        end = pos + 2
        slots = set(_MEAL_SLOTS.values())
    else:
        slots, end = set(), pos
        while end < len(text) and text[end] in _MEAL_SLOTS:
            slot = _MEAL_SLOTS[text[end]]
            if slot in slots:
                return None
            slots.add(slot)
            end += 1
            if end + 1 < len(text) and text[end] in "、・" and text[end + 1] in _MEAL_SLOTS:
                end += 1
        if not slots or not text.startswith("食", end):
            return None
        end += 1
    suffix = _MEAL_SUFFIX.match(text, end)
    return (suffix.end(), slots, suffix[0]) if suffix else (end, slots, None)


def slot_timing(text: str, pos: int):
    if meal := _meal_timing(text, pos):
        return meal
    for word, slot in SLOT_WORDS.items():
        if text.startswith(word, pos):
            return pos + len(word), {slot}, None
    return None


def compact_text(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split()).rstrip("。．.")


def _text_number(raw: str) -> int:
    if raw.isdigit():
        return int(raw)
    digits = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if "十" not in raw:
        return digits.get(raw, -1) if len(raw) == 1 else -1
    left, sep, right = raw.partition("十")
    if not sep or "十" in right:
        return -1
    tens = digits.get(left, 1 if not left else -1)
    ones = digits.get(right, 0 if not right else -1)
    return tens * 10 + ones if tens >= 0 and ones >= 0 else -1


def strip_dose_verb(text: str) -> str:
    for suffix in DOSE_VERBS:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[:-len(suffix)]
    return text


def _consume_connectors(text: str, pos: int) -> int:
    while pos < len(text):
        for connector in _TEXT_CONNECTORS:
            if text.startswith(connector, pos):
                pos += len(connector)
                break
        else:
            return pos
    return pos


def parse_daily_text(text: str):
    if result := _daily_terms(text):
        count, mentioned, ambiguous = result
        if not ambiguous:
            return count, mentioned
    return None


def _daily_terms(text: str):
    """句全体が用法なら回数・時点・曖昧さを返す。血圧測定など別の文は最後まで読んで区別する。"""
    rest = compact_text(text)
    if rest.startswith("【") and rest.endswith("】"):
        rest = rest[1:-1]
    rest = strip_dose_verb(rest)
    # 「分1」は服用日の回数を表す。「毎日」とは区別する。
    rest = re.sub(r"^分([0-9]{1,2})(?![0-9])", r"1日\1回", rest)
    pos, count, mentioned, daily, ambiguous = 0, None, {}, False, False
    while pos < len(rest):
        pos = _consume_connectors(rest, pos)
        if pos >= len(rest):
            break
        if match := DAILY_COUNT_PREFIX.match(rest, pos):
            number = _text_number(match[1])
            ambiguous |= count is not None or number < 1
            count = number
            pos, daily = match.end(), True
            continue
        if marker := next((word for word in ("毎日", "連日") if rest.startswith(word, pos)), None):
            pos, daily = pos + len(marker), True
            continue
        if mentioned and (uncertain := _UNCERTAIN_TIMING.match(rest, pos)):
            pos, ambiguous = uncertain.end(), True
            continue
        # 丸数字は正規化で数字になる。時点の前の番号を量や回数としては採用しない。
        if ordinal := _NUMBERED_SLOT.match(rest, pos):
            pos, ambiguous = ordinal.end(), True
        if not (parsed := slot_timing(rest, pos)):
            return None
        pos, slots, phase = parsed
        # 重複時点を1回にまとめず、後続の語句も調べる。
        ambiguous |= not mentioned.keys().isdisjoint(slots)
        mentioned.update(dict.fromkeys(slots, phase))
    return (count, mentioned, ambiguous) if count is not None or daily or mentioned else None


_CLOCK_TIME = r"(?:朝|昼|夕|夜|午前|午後)?[0-9]{1,2}(?:時(?:半|[0-9]{1,2}分)?|:[0-9]{2})"
_CLOCK_NOTE = re.compile(rf"(?:毎日|連日)?{_CLOCK_TIME}(?:[・と/]{_CLOCK_TIME})*(?:に|から|まで)?")


def _note_directions(part):
    """分量が時点の前後どちらにあっても、回数と時点は通常の用法と同じ文法で読む。"""
    text = pharmacy_dosage.without_note_amounts(strip_dose_verb(part))
    # 備考の「毎朝」などは既存の予定との照合だけに使う。用法単独で日数を提案する条件は広げない。
    expanded = re.sub(r"毎(?=[朝昼夕])", "毎日", text)
    return expanded if expanded != text and _daily_terms(expanded) else text


def note_group(text):
    # 「朝1錠、夕1錠服用」は一組。「夕1錠のみ」の限定はほかの句に広げない。
    return parse_daily_text(_note_directions(text))


def dosing_note(part, timing):
    """分量を分けても読めない場合、連絡文と未確認の服用指示を区別する。"""
    if not timing:
        return False
    if (part.endswith(DOSE_VERBS) and has_administration_time(timing)) or _daily_terms(timing):
        return True
    count = DAILY_COUNT_PREFIX.match(timing)
    if _CLOCK_NOTE.fullmatch(timing, count.end() if count else 0):
        return True
    # 「分2 1錠」は空白を詰めると「分21錠」となり、分量の先頭を確定できない。
    if timing == part or re.fullmatch(r"(?:朝|昼|夕|夜)?の?残薬(?:量|数)?|水分摂取(?:量)?(?:1日)?", timing):
        return False
    return timing == "分" or has_administration_time(timing) or bool(re.fullmatch(r"[0-9一]日", timing))


def note_timing(part):
    """「のみ」「だけ」の範囲を一つの句に限り、元の句と時点の記載を返す。"""
    note = re.sub(r"(?:のみ|だけ)$", "", part)
    return note, re.sub(r"(?:のみ|だけ)$", "", _note_directions(note))


def note_schedule(part):
    """連日の指定と、別に照合する回数・時点を返す。読めない服用時刻も照合に残す。"""
    note, timing = note_timing(part)
    parsed = parse_daily_text(timing)
    if not parsed and not dosing_note(note, timing):
        return False, None
    return bool(DAILY_MARKER.search(timing)), timing if not parsed or any(parsed) else None


def course_timing(part):
    """時点の直後に、句末まで続く期限か周期が明記されている場合だけ分ける。"""
    for pattern in (_ISO_END, _END, _CYCLE):
        match = pattern.search(part)
        if not match or not match.start() or match.end() != len(part):
            continue
        prefix = part[:match.start()]
        if pattern is _CYCLE and ("毎日" in prefix or "連日" in prefix):
            continue
        if _daily_terms(prefix):
            return prefix, match[0]
    return None


def paper_clauses(text):
    """「朝、夕食後」の途中を区切らず、用法に続く期限は原本の照合に残す。"""
    return _joined_clauses(text, lambda part: note_group(part) or course_timing(part))


def clauses(text, daily=None):
    """時点と日程の併記を、区切りのある場合と同じ順で照合する。"""
    for part in _joined_clauses(text, daily):
        if daily and (timed := course_timing(part)):
            yield from timed
        else:
            yield part


def _joined_clauses(text, daily):
    """「月、水、金」や「朝、夕食後」は一つの指示として残し、併記された別の句を分ける。"""
    parts = (part for part in re.split("[、,。;]", text)
             if part and not (_CLOSURE.fullmatch(part) or _VISIT_BY.fullmatch(part) or _METHOD_ONLY.fullmatch(part)))
    current = next(parts, None)
    for part in parts:
        combined = current + "、" + part
        # 「月1、2回 朝食後」の回数の中だけをつなぎ、次の句まで取り込まない。
        counts = _COUNT_LIST.search(combined)
        cycle = _CYCLE.search(combined)
        if ((cycle and cycle.start() < len(current) < cycle.end()) or weekday_key(combined)
                or (counts and counts.end() > len(current))
                or (daily and daily(combined))):
            current = combined
        else:
            yield current
            current = part
    if current:
        yield current


def spacing_key(part):
    """句全体が示す曜日・回数・間隔を照合用にだけ読む。"""
    if match := _CYCLE.fullmatch(part):
        on, first, off, last = match.groups()
        return ("cycle", int(on) * (7 if first == "週" else 1), int(off) * (7 if last == "週" else 1))
    if ALTERNATE_DAY.fullmatch(part):
        return "alternate_day"
    if (span := _INTERVAL.fullmatch(part)) and 2 < int(span[1]) <= 31:
        return ("interval", int(span[1]))
    if (weekly := _WEEK_COUNT.fullmatch(part)) and (days := weekday_key(weekly[2])):
        return ("week_count", int(weekly[1]), days)
    return weekday_key(part)


def rule_key(rule):
    """確定した曜日・隔日・周期の指示だけを転記の根拠にする。"""
    value = rule.get("value")
    if rule.get("status") != "confirmed" or not isinstance(value, dict):
        return None
    if value.get("pattern") == "every_other_day":
        return "alternate_day"
    if value.get("pattern") == "cycle" and value.get("phase") in ("on", "off"):
        on, off = value.get("on_days"), value.get("off_days")
        if all(type(n) is int and 1 <= n <= 365 for n in (on, off)):
            return ("cycle", on, off)
    days = value.get("weekdays")
    if value.get("pattern") == "weekdays" and isinstance(days, list) and days and all(day in WEEKDAYS for day in days):
        return frozenset(days)
    return None


def _window(line, rule):
    start = rule.get("starts_on") or line.get("started_on") or line.get("starts_on")
    end = rule.get("ends_on") or line.get("ended_on") or line.get("ends_on")
    if start is not None and not calendar_date(start) or end is not None and not calendar_date(end):
        raise ValueError("invalid schedule date")
    first = date.fromisoformat(start) if start else None
    last = date.fromisoformat(end) if end else None
    days = rule.get("value", {}).get("calendar_days")
    if first and not last and type(days) is int and days > 0:
        last = first + timedelta(days=days - 1)
    return first, last


def _covers(kind, line, windows):
    """薬の期間内に指示のない服用日が残らないかを照合する。原文から予定は作らない。"""
    start, end = _window(line, {})
    start = start or min((a for a, _ in windows if a), default=None)
    if not start:
        # 期間が未入力なら、日程自体の判定（開始日未定）に委ねる。
        return True
    days = line.get("days")
    if end is None and type(days) is int and days > 0:
        # 服用日数か暦日数かが未定でも、少なくともこの日までは確認が必要。
        end = start + timedelta(days=days - 1)
    if not end:
        end = max((b for _, b in windows if b), default=start)
    if start > end:
        return False

    def due(first, last):
        if first > last:
            return False
        if isinstance(kind, tuple) and kind[0] == "cycle":
            # 休薬日と根拠のない空白は区別する。
            return True
        if kind == "alternate_day":
            return first < last or (first - start).days % 2 == 0
        return count_weekdays(first.isoformat(), last.isoformat(), kind) > 0

    cursor = start
    for first, last in sorted((a or start, b or end) for a, b in windows):
        if first > last or kind == "alternate_day" and (first - start).days % 2:
            return False
        if first > cursor and due(cursor, min(end, first - timedelta(days=1))):
            return False
        if last >= cursor:
            if last == date.max:
                return True
            cursor = last + timedelta(days=1)
    return not due(cursor, end)


def matches_spacing(kind, line, rules, slots):
    """原文に時点の限定がない場合は、対象の全時点について期間と間隔を照合する。"""
    if isinstance(kind, tuple):
        if kind[0] == "interval":
            return not rules and line.get("interval_days") == kind[1]
        if kind == ("cycle", 1, 1) and (not rules or all(rule_key(r) == "alternate_day" for r in rules)):
            kind = "alternate_day"
        elif kind[0] == "week_count":
            if not slots or len(slots) != 1 or kind[1] != len(kind[2]):
                return False
            kind = kind[2]
    if not rules:
        return kind == "alternate_day" and line.get("interval_days") == 2
    if slots is None:
        return False
    windows = {slot: [] for slot in slots or [None]}
    anchors = set()
    try:
        for rule in rules:
            timings = rule.get("timings") or list(windows)
            if (rule_key(rule) != kind or rule["value"].get("start_basis") == "unknown"
                    or not isinstance(timings, (list, tuple, set)) or any(t not in windows for t in timings)):
                return False
            window = _window(line, rule)
            if isinstance(kind, tuple) and kind[0] == "cycle":
                # 同じ長さの周期でも、異なる時点や途中の指示で服用日と休薬日が逆なら照合できない。
                if not window[0]:
                    return False
                offset = kind[1] if rule["value"]["phase"] == "off" else 0
                anchors.add((window[0].toordinal() - offset) % (kind[1] + kind[2]))
                if len(anchors) > 1:
                    return False
            for slot in timings:
                windows[slot].append(window)
        return all(spans and _covers(kind, line, spans) for spans in windows.values())
    except (TypeError, ValueError, OverflowError):
        return False


def has_weekdays(text):
    """年月日の印字と服用する曜日の列を区別する。"""
    text = _DATE_LABEL.sub(" ", text)
    if _PRINT_GROUP.fullmatch(text) or _METHOD_ONLY.fullmatch(text):
        return False
    return _DAY_LIST.search(text) or _DAY_LIMIT.search(text) or _DAY_GROUP_TEXT.search(text)


def has_administration_time(text):
    """服用動詞を除いた句に時点・回数があるか。終了日だけの指定は別に照合する。"""
    return bool(re.search(rf"{_DAY_TIMING}|毎日|連日|分{_NUMBER}|{_NUMBER}(?:時(?!間)|回|:)", text))


def has_dose_hint(text):
    """読み切れない用法に時点、回数、量の指定が残っていないかを調べる。"""
    return bool(re.search(rf"{_DAY_TIMING}|[0-9]|[日回時錠]|{_NUMBER}(?:度|分|包|個|滴|枚|本|カプセル)|半量", text))


def has_frequency(text, *, dose_range=True):
    """原本と備考で同じ頻度を拾う。隔日は転記した間隔と別に照合する。"""
    if _VISIT.fullmatch(text):
        return False
    if _COUNT_LIST.search(text) or (dose_range and _DOSE_RANGE.search(text)):
        return True
    return bool(_FREQUENCY.search(text)) or any(
        not ALTERNATE_DAY.fullmatch(match[0]) for match in _DAY_INTERVAL.finditer(text))


def stated_end(text):
    """終了の明記を照合用の文字列にする。省略された年は補わない。"""
    if match := _ISO_END.fullmatch(text):
        return match[1]
    if match := _END.fullmatch(text):
        year, month, day = match.groups()
        return f"{year or ''}-{int(month):02}-{int(day):02}"
    return None


def matches_end(stated, end):
    return calendar_date(end) and end.endswith(stated)


def has_course_limit(text):
    """日程が別の用法に続く場合も、周期や終了日を読み飛ばさない。"""
    return _REST_SPAN.search(text) or _TAKE_SPAN.search(text) or _ISO_END.search(text) or _END.search(text)


class TimingAgreement:
    """1薬の記載を順不同で照合する。照合に使った時点で登録欄を補わない。"""

    def __init__(self, slots, per_day):
        self.slots = set(slots)
        self.count = per_day or len(slots) or None
        self.phases = {}

    def check(self, parsed, *, authoritative=False):
        count, mentioned = parsed
        for slot, phase in mentioned.items():
            if phase and self.phases.setdefault(slot, phase) != phase:
                return False
        if authoritative:
            # 正式用法の時点と回数は用法マスタで照合済み。
            return True
        if mentioned:
            if self.slots and mentioned.keys() != self.slots:
                return False
            self.slots.update(mentioned)
        for n in (count, len(mentioned) or None):
            if n is not None and self.count not in (None, n):
                return False
            self.count = self.count or n
        return True


def _timed_clauses(text):
    for part in paper_clauses(compact_note(text)):
        if timed := course_timing(part):
            yield timed
        else:
            _, timing = note_schedule(part)
            yield timing, part


def matches_course_timings(timings, slots, line, *, standalone=False):
    """用法に「1日1回」とだけあっても、ほかの欄にある食前・食後を相互に照合する。"""
    if not timings:
        return True
    if slots is None:
        return False
    usage, per_day = line.get("usage"), line.get("per_day")
    checks = TimingAgreement(slots, per_day)
    if isinstance(usage, str):
        for timing, _ in _timed_clauses(usage):
            if timing and (not (parsed := parse_daily_text(timing)) or not checks.check(parsed)):
                return False
    registered = bool(checks.slots)
    # 特別な日程がない旧行では、通常の用法だけで日数換算を止めない。
    plain = standalone and not usage and not per_day
    for timing in timings:
        stated = parse_daily_text(timing)
        if not stated or not checks.check(stated):
            return False
        if not slots and not plain and not (registered and stated[1]):
            return False
    return True


def daily_note_conflict(line, ends, *, slots):
    """日数で残薬を扱う場合も、日程の指定と単なる連絡を区別する。"""
    timings = []
    for timing, part in _timed_clauses(line["comment"]):
        if timing:
            timings.append(timing)
        if stated := stated_end(part):
            if not all(matches_end(stated, end) for end in ends):
                return True
        elif other_condition(part, None) or spacing_key(part):
            return True
    return not matches_course_timings(timings, slots, line)


def other_condition(text, end):
    """日付欄の印字や受診の連絡は日程とみなさない。"""
    if stated := stated_end(text):
        return not matches_end(stated, end)
    return (STOP.search(text) or _SCHEDULE_CUE.search(text) or ALTERNATE_DAY.search(text)
            or has_course_limit(text) or has_weekdays(text) or has_frequency(text))
