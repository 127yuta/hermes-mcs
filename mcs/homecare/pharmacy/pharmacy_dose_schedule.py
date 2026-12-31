"""処方案を保存せず、1薬ごとの服用予定（予定日・服用時点・初回・最終回・予定回数）を根拠付きで展開する（#1800・#1801）。

既存の薬切れ予測・期間確定・調剤量・処方保存は変更せず、純粋な計算と検証だけを行う。
対象外・根拠不足は確定値や0回で穴埋めせず、分かる部分と未解決理由だけを返す。"""
from __future__ import annotations

import datetime
from fractions import Fraction
import json
import re
import unicodedata

from homecare_records import calendar_date
import pharmacy_directions
import pharmacy_dosage
from pharmacy_drug_links import drug_key as line_drug_key
import pharmacy_expected as expected
from pharmacy_instruction_fields import calendar_span
import pharmacy_instructions as instructions_model
from pharmacy_instructions import SCHEDULE_PATTERNS, START_BASES, positions as target_positions
from pharmacy_medication_changes import SLOTS, dose_changes
import pharmacy_schedule_text as schedule_text
import pharmacy_usage
import pharmacy_usage_master as usage_master

MAX_PLAN_DAYS, _MAX_PLAN_DAYS_HARD = 366, 3660
DAYS_KINDS = ("calendar_days", "consecutive_days", "dose_days")
_EXCLUDED_KINDS = frozenset({"prn", "topical", "injection", "other"})
_EXCLUDED_FORMS = frozenset({"2", "3", "4", "5", "6", "9"})
_EXCLUDED_INST_KINDS = frozenset({"injection", "injection_mix", "continuous_infusion", "narcotic_pca", "topical_mix"})
_NON_DAILY = frozenset(p for p in SCHEDULE_PATTERNS if p not in ("daily", "prn_conditional"))
_DAILY_MARKER = re.compile("毎日|連日")
_HOURLY = re.compile(r"([0-9]+)時間(?:毎|ごと|おき|置き)")
_PRINT_TARGET = r"(?:曜日|日付|服用日|患者名|氏名|服用量|薬品名)"
_PACKAGING_ONLY = re.compile(
    r"(?:^|(?<=[、,。;]))(?:一包化|粉砕|分包|粉砕して一包化|半錠に分割|"
    rf"(?:(?:薬袋|袋|分包紙)に)?{_PRINT_TARGET}(?:(?:と|及び|並びに|・|、|,){_PRINT_TARGET})*を?印(?:字|刷))"
    r"(?:する|してください)?(?=$|[、,。;])")
_SITE_ONLY = re.compile(r"[左右両](?:側)?|(?:[左右両](?:側)?)?(?:上腕|前腕|腕|肩|眼|耳|鼻|手|足|下肢|腹部|背部|胸部|患部)")
_MEAL_SUFFIX = re.compile(r"直?[前後]|事中|2時間後")
_KNOWN_NON_DAILY_RE = re.compile(
    r"隔日|隔週|奇数日|偶数日|(?:[2-9]|[1-9][0-9]+)日(?:ごと|毎|に[0-9]+回)|[0-9一二三四五六七八九十]+日(?:おき|置き)|"
    r"週|曜|(?:[月火水木金土日][・、/]?){2,7}|[(【\[][月火水木金土日][)】\]]|"
    r"[月火水木金土日](?:のみ|だけ|に(?:限|服用|内服|飲))|(?:^|[、・/])[月火水木金土日](?:は|[、・/]|$)|"
    r"漸減|漸増|休薬|中止|再開|交互|指定日|頓服|頓用|必要時|適宜|透析日|疼痛時|"
    r"[0-9]+[～〜~-][0-9]+回")
_DAILY_COUNT_PREFIX = re.compile(r"(?:(?:1|一)日に?|毎日)([0-9]{1,2}|[一二三四五六七八九十]{1,3})回")
_DOSE_VERBS = tuple(prefix + verb for verb in (
    "服用してください", "内服してください", "飲んでください", "服用する", "内服する", "飲用する",
    "服薬する", "服用", "内服", "飲用", "服薬", "飲む", "飲んで") for prefix in ("を", ""))
_TEXT_CONNECTORS = ("及び", "並びに", "、", "・", "と", "に")
_MEAL_SLOTS = {"朝": "morning", "昼": "noon", "夕": "evening"}
_SLOT_WORDS = {**_MEAL_SLOTS, "起床時": "waking", "就寝前": "bedtime", "寝る前": "bedtime", "眠前": "bedtime", "就寝": "bedtime"}
_FIRST_BLOCKERS = ("non_daily_", "supplement_", "free_text_", "usage_", "timings_", "per_day_", "first_timing", "same_day_", "schedule_",
                   "unreadable_", "spacing_", "start_", "invalid_start", "issue_day_", "invalid_timings", "invalid_per_day", "invalid_interval_days",
                   "invalid_usage", "invalid_free_text", "direction_form_", "unknown_direction_", "mixed_timing_", "end_before_start")
_END_BLOCKERS = frozenset({"days_conflict", "invalid_days", "invalid_days_kind", "end_conflict", "invalid_ends_on"})
_END_INFERENCE_BLOCKERS = ("spacing_", "invalid_interval_", "invalid_usage", "invalid_free_text", "invalid_per_day", "invalid_timings",
                           "usage_", "free_text_", "supplement_", "non_daily_schedule:", "schedule_", "mixed_timing_",
                           "unreadable_direction", "unknown_direction_", "direction_form_", "per_day_", "timings_direction_conflict")


def _add(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def _result(key: str, item: dict, status: str, basis: dict, **extra) -> dict:
    return {"drug_key": key, "instruction_version": item.get("instruction_version"), "status": status,
            "exclusion_reason": None, "timings": [], "starts_on": None, "ends_on": None,
            "first_dose": None, "last_dose": None, "dosing_days": None, "planned_doses": None,
            "schedule": [], "truncated": False, "basis": basis, "unresolved_reasons": [], **extra}


def _decode_direction(raw, reasons: list[str]) -> dict | None:
    if isinstance(raw, str):
        try:
            return pharmacy_directions.read_stored(raw)
        except pharmacy_directions.UnreadableDirection:
            return _add(reasons, "unreadable_direction")
    if raw is None:
        return None
    form, sups = (raw.get("form"), raw.get("supplements")) if isinstance(raw, dict) else (None, None)
    bad = (not isinstance(raw, dict) or (form is not None and (not isinstance(form, str) or form not in pharmacy_directions.FORMS))
           or (sups is not None and (not isinstance(sups, list) or any(
               not isinstance(s, dict) or not isinstance(s.get("kind"), str) or s["kind"] not in pharmacy_directions.SUPPLEMENTS or not isinstance(s.get("text"), str) for s in sups))))
    return _add(reasons, "unreadable_direction") if bad else raw


def _decode_timings(raw, reasons: list[str]):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return _add(reasons, "unreadable_direction")
    if raw is None:
        return None
    if not isinstance(raw, list) or any(not isinstance(s, str) or s not in pharmacy_usage.TIMING_WORDS for s in raw) or len(set(raw)) != len(raw):
        return _add(reasons, "invalid_timings")
    return [slot for slot in SLOTS if slot in raw]


def _valid_target(target) -> bool:
    if not isinstance(target, dict) or not isinstance(scope := target.get("scope"), str):
        return False
    if scope == "prescription":
        return target.get("number") is None
    return scope in ("rp", "line", "mix", "group") and type(target.get("number")) is int and target["number"] >= 1


def _matching_instructions(item: dict, instructions, reasons: list[str], *, lines=None, groups=None, position=None) -> list[dict]:
    def group_hit(target: dict) -> bool:
        try:
            return None not in (pos, groups) and isinstance(groups, list) and pos in target_positions([target], lines or (), groups)
        except (KeyError, TypeError, IndexError):
            return False

    out, seen = [], set()
    pos, rp_no, mix_no = (position if position is not None else item.get("position")), item.get("rp_no"), item.get("mix_no")
    for attached, source in ((True, item.get("schedule_instructions")), (True, item.get("instructions")), (False, instructions)):
        if source is None:
            continue
        if not isinstance(source, (list, tuple)):
            _add(reasons, "schedule_uncertain")
            continue
        for inst in source:
            if not isinstance(inst, dict):
                _add(reasons, "schedule_uncertain")
                continue
            if id(inst) in seen or inst.get("status") in ("none", "not_applicable"):
                continue
            targets = inst.get("targets")
            if (not attached and targets is None) or (targets is not None and (not isinstance(targets, list) or not targets or any(not _valid_target(t) for t in targets))):
                _add(reasons, "schedule_uncertain")
                continue
            if targets and inst.get("kind") == "schedule":
                scopes = {t["scope"] for t in targets}
                if (len(scopes) != 1 or scopes - {"line", "rp", "prescription"} or
                        "line" in scopes and pos is None or "rp" in scopes and rp_no is None):
                    _add(reasons, "schedule_uncertain")
                    continue
            if attached if targets is None else any(t.get("scope") == "prescription" or (t.get("scope") == "rp" and rp_no is not None and t.get("number") == rp_no)
                                                    or (t.get("scope") == "line" and pos is not None and t.get("number") == pos) or (t.get("scope") == "mix" and mix_no is not None and t.get("number") == mix_no)
                                                    or (t.get("scope") == "group" and group_hit(t)) for t in targets):
                seen.add(id(inst))
                out.append(inst)
    return out


def _check_exclusion(item: dict, direction: dict | None, entry: dict | None, matched: list[dict]) -> str | None:
    if (kind := item.get("line_kind")) not in (None, "regular", ""):
        return f"line_kind:{kind}" if isinstance(kind, str) and kind in _EXCLUDED_KINDS else "line_kind:unknown"
    if direction and direction.get("form") in _EXCLUDED_FORMS:
        return f"direction_form:{direction['form']}"
    if entry and (entry.get("as_needed") or not str(entry.get("code", "")).startswith("1")):
        return "usage_master_non_regular_oral"
    if any(item.get(k) for k in ("route", "administration", "infusion", "continuous")):
        return "injection_or_infusion"
    if item.get("schedule_pattern") == "prn_conditional":
        return "prn_conditional"
    for inst in matched:
        if isinstance(ik := inst.get("kind"), str) and ik in _EXCLUDED_INST_KINDS:
            return f"instruction_kind:{ik}"
    return None


def _compact_text(text: str) -> str:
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


def _strip_dose_verb(text: str) -> str:
    for suffix in _DOSE_VERBS:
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


def _slot_timing(text: str, pos: int):
    if meal := _meal_timing(text, pos):
        return meal
    for word, slot in _SLOT_WORDS.items():
        if text.startswith(word, pos):
            return pos + len(word), {slot}, None
    return None


def _parse_daily_text(text: str):
    rest = _compact_text(text)
    if rest.startswith("【") and rest.endswith("】"):
        rest = rest[1:-1]
    rest = _strip_dose_verb(rest)
    # 「分1」は服用日の回数を表す。「毎日」とは区別する。
    rest = re.sub(r"^分([0-9]{1,2})(?![0-9])", r"1日\1回", rest)
    pos, count, mentioned, daily = 0, None, {}, False
    while pos < len(rest):
        pos = _consume_connectors(rest, pos)
        if pos >= len(rest):
            break
        if count is None and (match := _DAILY_COUNT_PREFIX.match(rest, pos)):
            count = _text_number(match[1])
            if count < 1:
                return None
            pos, daily = match.end(), True
            continue
        if marker := next((word for word in ("毎日", "連日") if rest.startswith(word, pos)), None):
            pos, daily = pos + len(marker), True
            continue
        if not (parsed := _slot_timing(rest, pos)):
            return None
        pos, slots, phase = parsed
        # 同じ時点の複数指示（朝食直前と直後など）は1回にまとめられない。
        if mentioned.keys() & slots:
            return None
        mentioned.update(dict.fromkeys(slots, phase))
    return (count, mentioned) if count is not None or daily or mentioned else None


class _TextTimings:
    """同じ薬の記載を相互に照合する。本文から時点や回数を補って登録・計算しない。"""

    def __init__(self, slots, per_day, reasons):
        self.slots = set(slots)
        self.count = per_day or len(slots) or None
        self.phases = {}
        self.reasons = reasons
        self.daily = None
        self.ends = set()

    def matches_end(self, end):
        # 原文から期限を決めず、薬ごとの日程が出た段階で照合する。
        if all(schedule_text.matches_end(stated, end) for stated in self.ends):
            return True
        _add(self.reasons, "free_text_non_daily")
        return False

    def check(self, text, non_daily_code, conflict_code, unconfirmed_code, *, authoritative=False):
        if not text:
            return
        # 正式用法だけはマスタの時点判定と同じく、全角空白より後の投与方法を切り離す。
        compact = _compact_text(text.split("　", 1)[0] if authoritative else text)
        # 用量や時刻の併記で文全体が読めなくても、明示された頻度は失わない。
        if _DAILY_MARKER.search(compact):
            self.daily = non_daily_code
        parsed = _parse_daily_text(compact)
        if not parsed:
            if not authoritative:
                conditional = (_KNOWN_NON_DAILY_RE.search(compact) or _HOURLY.search(compact)
                               or schedule_text.other_condition(schedule_text.compact_note(text), None))
                _add(self.reasons, non_daily_code if conditional else unconfirmed_code)
            return
        count, mentioned = parsed
        for slot, phase in mentioned.items():
            if not authoritative and phase in ("事中", "2時間後") and self.phases.get(slot) != phase:
                _add(self.reasons, unconfirmed_code)
            if phase and self.phases.setdefault(slot, phase) != phase:
                _add(self.reasons, conflict_code)
        if authoritative:
            return
        if mentioned:
            if self.slots and mentioned.keys() != self.slots:
                _add(self.reasons, conflict_code)
            self.slots.update(mentioned)
        for n in (count, len(mentioned) or None):
            if n is not None and self.count not in (None, n):
                _add(self.reasons, conflict_code)
            self.count = self.count or n


def _supplement_instruction(sup: dict) -> str:
    """包装の説明と併記された服用条件も、用法の続きと同じ経路で照合する。"""
    if sup["kind"] == "5":
        return sup["text"]
    text = _compact_text(sup["text"])
    non_dosing = {"6": _SITE_ONLY.fullmatch, "7": pharmacy_dosage.single_amount_only}.get(sup["kind"])
    if non_dosing is None:
        text = _PACKAGING_ONLY.sub("", text)
    return "、".join(part for part in re.split(r"[、,。;]", text) if part and not (non_dosing and non_dosing(part)))


_CLOCK_TIME = r"(?:朝|昼|夕|夜|午前|午後)?[0-9]{1,2}(?:時(?:半|[0-9]{1,2}分)?|:[0-9]{2})"
_CLOCK_NOTE = re.compile(rf"(?:毎日|連日)?{_CLOCK_TIME}(?:[・と/]{_CLOCK_TIME})*(?:に|から|まで)?")


def _note_directions(part):
    """分量が時点の前後どちらにあっても、回数と時点は通常の用法と同じ文法で読む。"""
    return pharmacy_dosage.without_note_amounts(_strip_dose_verb(part))


def _note_group(text):
    # 「朝1錠、夕1錠服用」は一組。「夕1錠のみ」の限定はほかの句に広げない。
    return _parse_daily_text(_note_directions(text))


def _dosing_note(part, timing):
    """分量を分けても読めない場合、連絡文と未確認の服用指示を区別する。"""
    if not timing:
        return False
    if part.endswith(_DOSE_VERBS) and schedule_text.has_administration_time(timing):
        return True
    count = _DAILY_COUNT_PREFIX.match(timing)
    if _CLOCK_NOTE.fullmatch(timing, count.end() if count else 0):
        return True
    # 「分2 1錠」は空白を詰めると「分21錠」となり、分量の先頭を確定できない。
    if timing == part or re.fullmatch(r"(?:朝|昼|夕|夜)?の?残薬(?:量|数)?|水分摂取(?:量)?(?:1日)?", timing):
        return False
    return timing == "分" or schedule_text.has_administration_time(timing) or bool(re.fullmatch(r"[0-9一]日", timing))


def _check_comment(item, slots, checks, reasons, rules, changes):
    """備考の連絡事項は除き、服用条件は入力済みの日程と照合する。"""
    comment = item.get("comment")
    if not isinstance(comment, str) or not comment:
        return
    text = _PACKAGING_ONLY.sub("", schedule_text.compact_note(comment).rstrip("。．.")).strip("、,。;")
    if not text:
        return
    for part in schedule_text.clauses(text, _note_group):
        note = re.sub(r"(?:のみ|だけ)$", "", part)
        timing = re.sub(r"(?:のみ|だけ)$", "", _note_directions(note))
        if match := re.fullmatch(r"(初日|最終日)は?(朝|昼|夕|起床時|就寝前|眠前)(から|まで)", part):
            key, marker = ("first_timing", "から") if match[1] == "初日" else ("last_timing", "まで")
            named = changes[0].get(key) if len(changes) == 1 else None
            if match[3] != marker or (named or item.get(key)) != _SLOT_WORDS[match[2]]:
                _add(reasons, "free_text_daily_unconfirmed")
            continue
        if stated := schedule_text.stated_end(part):
            checks.ends.add(stated)
            continue
        if kind := schedule_text.spacing_key(part):
            if not schedule_text.matches_spacing(kind, item, rules, slots):
                _add(reasons, "free_text_non_daily")
            continue
        if not _parse_daily_text(timing):
            if _HOURLY.search(part) or schedule_text.other_condition(part, item.get("ended_on") or item.get("ends_on")):
                _add(reasons, "free_text_non_daily")
                continue
            if not _dosing_note(note, timing):
                continue
        checks.check(timing, "free_text_non_daily", "usage_free_text_conflict", "free_text_daily_unconfirmed")


def _variable_direction(entry):
    return any(entry.get(k) for k in ("variable", "interval", "condition", "specify_count"))


def _matches_taper(item, rules, slots):
    """「漸減」の補足だけでは日程を決めない。単位や時点を換算せずに確認できる段階に限る。"""
    if not slots or len(rules) != 1:
        return False
    rule, reasons = rules[0], []
    if rule.get("status") != "confirmed" or rule.get("_needsReconfirm"):
        return False
    try:
        value = _validated_value(rule, reasons)
        if reasons or value["pattern"] != "titration" or value.get("direction") not in (None, "decrease", "custom"):
            return False
        steps = value["steps"]
        start, end = _resolve_dates(item, [], _MAX_PLAN_DAYS_HARD)[:2]
        if not start or not end or steps[0]["starts_on"] != start or steps[-1]["ends_on"] != end:
            return False
        if set(rule.get("timings", slots)) != set(slots):
            return False
        last = None
        for step in steps:
            dose = step["quantity"]
            if dose["meaning"] not in ("single", "day") or set(step.get("timings", slots)) != set(slots):
                return False
            if last:
                prior = last["quantity"]
                if (calendar_span(last["ends_on"], step["starts_on"]) != 2
                        or any(prior[k] != dose[k] for k in ("unit", "basis", "meaning"))
                        or Fraction(prior["amount"]) <= Fraction(dose["amount"])):
                    return False
            last = step
        return True
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def _check_supplements(item, direction, checks, reasons, rules, slots):
    for sup in direction.get("supplements") or ():
        if sup["kind"] == "1":
            if _compact_text(sup["text"]) != "漸減" or not _matches_taper(item, rules, slots):
                _add(reasons, "supplement_titration_unresolved")
        elif sup["kind"] != "3":  # 隔日は構造化日程と照合する
            text = _supplement_instruction(sup)
            if sup["kind"] == "5":
                # 期限は期間を解決した後に照合し、併記された時点・回数も確認する。
                rest = []
                for part in schedule_text.clauses(schedule_text.compact_note(text), _parse_daily_text):
                    if stated := schedule_text.stated_end(part):
                        checks.ends.add(stated)
                    elif not (rules and (key := schedule_text.spacing_key(part))
                              and schedule_text.matches_spacing(key, item, rules, slots)):
                        rest.append(part)
                text = "、".join(rest)
            checks.check(text, "supplement_non_daily_unresolved", "supplement_conflict", "supplement_daily_unconfirmed")


def _other_time(rule, slots):
    """処方・剤に共通の指示のうち、この薬にない時点だけを指定したものを判別する。"""
    targets, times = rule.get("targets"), rule.get("timings")
    if not slots or not targets or not isinstance(times, list) or not times:
        return False
    return (rule.get("status") == "confirmed" and not rule.get("_needsReconfirm")
            and all(t.get("scope") in ("prescription", "rp") for t in targets)
            and all(t in SLOTS for t in times) and len(set(times)) == len(times)
            and set(slots).isdisjoint(times))


def _resolve_timings(item: dict, direction: dict | None, entry: dict | None, reasons: list[str], rules, changes):
    explicit = _decode_timings(item.get("timings"), reasons)
    raw_usage, raw_free = item.get("usage"), item.get("free_text")
    usage_text = raw_usage if isinstance(raw_usage, str) else ("" if raw_usage is None else (_add(reasons, "invalid_usage") or ""))
    free_text = raw_free if isinstance(raw_free, str) else ("" if raw_free is None else (_add(reasons, "invalid_free_text") or ""))
    per_day = _add(reasons, "invalid_per_day") if (pd := item.get("per_day")) is not None and (type(pd) is not int or pd < 1) else pd
    master_slots = ([s for s in SLOTS if s in entry["timings"]]
                    if entry and entry["timings"] and entry["per_day"] == len(entry["timings"]) else [])
    if entry:
        for bad, code in (
            (direction and entry["forms"] and direction.get("form") and direction["form"] not in entry["forms"], "direction_form_conflict"),
            (usage_text and usage_text != entry["name"], "usage_direction_conflict"),
            (entry["per_day"] is not None and per_day not in (None, entry["per_day"]), "per_day_direction_conflict"),
            (explicit and master_slots and set(explicit) != set(master_slots), "timings_direction_conflict"),
            (_variable_direction(entry) or _HOURLY.search(_compact_text(entry["name"])), "usage_direction_unresolved"),
        ):
            if bad:
                _add(reasons, code)
    slots, source = [], "none"
    if explicit:
        slots, source = (explicit, "explicit_timings") if direction or item.get("usage_read", "manual") == "manual" else ([], "none")
        if not slots:
            _add(reasons, "timings_unconfirmed_source")
    elif master_slots:
        slots, source = master_slots, "usage_master"
    elif not ({"invalid_timings", "unreadable_direction"} & set(reasons)):
        probe_dir = {**direction, "form": direction.get("form")} if isinstance(direction, dict) else None
        derived = expected.line_timings({"direction": probe_dir, "timings": [], "usage": usage_text,
                                         "usage_read": item.get("usage_read", "manual"), "per_day": per_day})
        slots, source = ([s for s in SLOTS if s in derived], "expected_line_timings") if derived else ([], "none")
        if not slots:
            _add(reasons, "timings_unresolved")
    for bad, code in ((slots and entry and entry["per_day"] not in (None, len(slots)), "per_day_direction_conflict"),
                      (slots and per_day not in (None, len(slots)), "per_day_timings_conflict")):
        if bad:
            _add(reasons, code)
    checks = _TextTimings(slots, per_day or (entry and entry["per_day"]), reasons)
    usage = usage_text or (entry["name"] if entry else "")
    checks.check(usage, "free_text_non_daily", "usage_free_text_conflict", "usage_daily_unconfirmed",
                 authoritative=bool(entry and usage == entry["name"]))
    checks.check(free_text, "free_text_non_daily", "usage_free_text_conflict", "free_text_daily_unconfirmed")
    rules = [rule for rule in rules if not _other_time(rule, slots)]
    _check_comment(item, slots, checks, reasons, rules, changes)
    if (interval := item.get("interval_days")) is not None and (type(interval) is not int or not 1 <= interval <= 31):
        _add(reasons, "invalid_interval_days")
    if isinstance(direction, dict) and isinstance(direction.get("supplements"), list):
        _check_supplements(item, direction, checks, reasons, rules, slots)
    return slots, source, checks, rules


def _resolve_dates(item: dict, reasons: list[str], max_days: int):
    def pick(vals, conflict, invalid):
        raw = [v for v in vals if v is not None and v != ""]
        if any(not isinstance(v, str) for v in raw):
            return _add(reasons, invalid)
        cand = _add(reasons, conflict) if len(set(raw)) > 1 else (raw[0] if raw else None)
        return _add(reasons, invalid) if cand and not calendar_date(cand) else cand

    def pos(raw):
        return _add(reasons, "invalid_days") if raw is not None and (type(raw) is not int or raw < 1) else raw

    start_basis = item.get("start_basis")
    if start_basis in ("issued_on", "issue_day_substituted", "issue_date"):
        _add(reasons, "issue_day_not_start")
    elif start_basis == "unknown":
        _add(reasons, "start_unknown")
    elif start_basis is not None and start_basis not in START_BASES:
        _add(reasons, "invalid_start_basis")
        start_basis = None
    raw_start = pick((item.get("starts_on"), item.get("started_on")), "start_conflict", "invalid_starts_on")
    starts_on = None if ({"start_unknown", "issue_day_not_start", "invalid_start_basis", "start_conflict"} & set(reasons)) else raw_start
    if not raw_start and not ({"start_conflict", "invalid_starts_on", "start_unknown", "issue_day_not_start", "invalid_start_basis"} & set(reasons)):
        _add(reasons, "issue_day_not_start" if item.get("issued_on") else "start_missing")
    explicit_end = pick((item.get("ends_on"), item.get("ended_on")), "end_conflict", "invalid_ends_on")
    days_kind = item.get("days_kind")
    if days_kind is not None and (not isinstance(days_kind, str) or days_kind not in DAYS_KINDS):
        days_kind = _add(reasons, "invalid_days_kind")
    counts = {kind: pos(item.get(kind)) for kind in DAYS_KINDS}
    if (gdays := pos(item.get("days"))) is not None and "invalid_days_kind" not in reasons and (days_kind is not None or not explicit_end):
        bucket = days_kind or "consecutive_days"
        if counts[bucket] not in (None, gdays):
            _add(reasons, "days_conflict")
        counts[bucket] = gdays
    cal, con, dose = counts["calendar_days"], counts["consecutive_days"], counts["dose_days"]
    if None not in (cal, con) and cal != con:
        _add(reasons, "days_conflict")
    ends_on, derivation, span, start_dt = explicit_end, ("explicit_end" if explicit_end else "none"), None, (
        datetime.date.fromisoformat(starts_on) if starts_on else None)
    if explicit_end and start_dt is not None:
        if (end_dt := datetime.date.fromisoformat(explicit_end)) < start_dt:
            _add(reasons, "end_before_start")
        else:
            span = (end_dt - start_dt).days + 1
            if any(v not in (None, span) for v in (cal, con, dose)):
                _add(reasons, "days_end_conflict")
    elif not explicit_end and (span := cal if cal is not None else con) is not None:
        if dose not in (None, span):
            _add(reasons, "days_conflict")
        if (_END_BLOCKERS & set(reasons)) or any(r.startswith(_END_INFERENCE_BLOCKERS) for r in reasons):
            span = None
        elif start_dt is not None:
            try:
                ends_on = (start_dt + datetime.timedelta(days=span - 1)).isoformat()
            except OverflowError:
                _add(reasons, "period_limit_exceeded")
            else:
                derivation = "calendar_days" if cal is not None else "consecutive_days"
    elif not explicit_end:
        if dose is not None:
            _add(reasons, "dose_days_without_end")
        elif not ({"invalid_ends_on", "invalid_days", "invalid_days_kind", "end_conflict"} & set(reasons)):
            _add(reasons, "end_missing")

    truncated = bool((span is not None and span > max_days) or "period_limit_exceeded" in reasons)
    if truncated:
        _add(reasons, "period_limit_exceeded")
    return starts_on, ends_on, span, start_basis, days_kind, derivation, truncated


def _boundary(raw, slots: list[str], reasons: list[str], prefix: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or raw == "unknown" or raw not in SLOTS:
        return _add(reasons, f"{prefix}_timing_unresolved")
    return _add(reasons, f"{prefix}_timing_out_of_slots") if slots and raw not in slots else raw


def _bounds(item, changes, slots, start, end, reasons):
    """変更の対象薬と期間を照合してから、初回と最終の時点を使う。"""
    first, last = item.get("first_timing"), item.get("last_timing")
    if changes:
        event = changes[0]
        if (len(changes) != 1 or event.get("confirmation") != "confirmed"
                or not start or event.get("starts_on") != start
                or event.get("ends_on") is not None and event["ends_on"] != end
                or event.get("timings") and set(event["timings"]) != set(slots)
                or first and event.get("first_timing") not in (None, first)
                or last and event.get("last_timing") not in (None, last)):
            _add(reasons, "schedule_boundary_unconfirmed")
            return None, None
        first = event.get("first_timing") or first
        last = event.get("last_timing") or last
    return _boundary(first, slots, reasons, "first"), _boundary(last, slots, reasons, "last")


def _direction_and_entry(item, reasons):
    direction, entry = _decode_direction(item.get("direction"), reasons), None
    if isinstance(direction, dict) and (code := direction.get("code")) not in (None, "", usage_master.DUMMY_CODE):
        if not isinstance(code, str) or direction.get("edition") not in (None, usage_master.EDITION) or (entry := usage_master.get(code)) is None:
            _add(reasons, "unknown_direction_code")
    return direction, entry


def expand_drug_schedule(item: dict, *, instructions=None, lines=None, groups=None, changes=(),
                         position=None, max_days: int = MAX_PLAN_DAYS) -> dict:
    """1薬の服用予定を副作用なしで展開する。根拠不足・対象外・上限超過は確定値や0回で補わない。"""
    if not isinstance(item, dict) or type(max_days) is not int or not 1 <= max_days <= _MAX_PLAN_DAYS_HARD:
        raise ValueError("invalid schedule input")
    safe = {k: item[k] for k in ("drug_name", "code_system", "drug_code") if isinstance(item.get(k), str)}
    key = item["drug_key"] if isinstance(item.get("drug_key"), str) and item["drug_key"] else line_drug_key(safe)
    reasons: list[str] = ["unreadable_direction"] if item.get("unreadable_direction") else []
    direction, entry = _direction_and_entry(item, reasons)
    matched = _matching_instructions(item, instructions, reasons, lines=lines, groups=groups, position=position)
    basis = {"prescription_id": item.get("prescription_id"), "prescription_version": item.get("prescription_version"),
             "position": position if position is not None else item.get("position"), "rp_no": item.get("rp_no"),
             "start_basis": item.get("start_basis"), "days_kind": item.get("days_kind"), "end_derivation": "none", "timing_source": "none"}

    def excluded(reason):
        raw_s, raw_e = item.get("starts_on") or item.get("started_on"), item.get("ends_on") or item.get("ended_on")
        return _result(key, item, "excluded", basis, exclusion_reason=reason,
                       starts_on=raw_s if isinstance(raw_s, str) and calendar_date(raw_s) else None,
                       ends_on=raw_e if isinstance(raw_e, str) and calendar_date(raw_e) else None)

    if (exclusion := _check_exclusion(item, direction, entry, matched)) is not None:
        return excluded(exclusion)
    matched_rules = [r for r in matched if r.get("kind") == "schedule"]
    slots, timing_source, checks, rules = _resolve_timings(item, direction, entry, reasons, matched_rules, changes)
    if any(isinstance(value := rule.get("value"), dict) and value.get("pattern") == "prn_conditional" for rule in rules):
        return excluded("prn_conditional")
    if (pat := item.get("schedule_pattern")) not in (None, "daily"):
        _add(reasons, f"non_daily_schedule:{pat}" if isinstance(pat, str) and pat in _NON_DAILY else "non_daily_schedule:unknown")
    if item.get("steps"):
        _add(reasons, "non_daily_schedule:steps")
    if item.get("unreadable_instructions"):
        _add(reasons, "schedule_uncertain")
    if item.get("paper_schedule_untranscribed"):
        _add(reasons, "schedule_paper_untranscribed")
    interval = _checked_interval(item, direction, rules, slots, reasons)
    if rules or interval and interval > 1 or item.get("interruptions") or item.get("holds"):
        basis["timing_source"] = timing_source
        # 時点の範囲で除いた指示があっても、根拠を示す指示番号は付け直さない。
        return _expand_courses(key, item, basis, slots, matched_rules, reasons, max_days, interval, changes, checks)
    starts_on, ends_on, span, start_basis, days_kind, end_derivation, truncated = _resolve_dates(item, reasons, max_days)
    checks.matches_end(ends_on if end_derivation == "explicit_end" else None)
    basis.update(start_basis=start_basis, days_kind=days_kind, end_derivation=end_derivation, timing_source=timing_source)
    first_t, last_t = _bounds(item, changes, slots, starts_on, ends_on, reasons)
    if first_t and last_t and starts_on and starts_on == ends_on and SLOTS.index(first_t) > SLOTS.index(last_t):
        _add(reasons, "same_day_timing_reversed")
    only_limit = reasons == ["period_limit_exceeded"] and bool(starts_on and slots and span)
    if not reasons or only_limit:
        start_dt = datetime.date.fromisoformat(starts_on)
        count = min(max_days if only_limit else span, (datetime.date.max - start_dt).days + 1)
        fi, li = (SLOTS.index(first_t) if first_t else -1), (SLOTS.index(last_t) if last_t else len(SLOTS))
        schedule = [{"date": (start_dt + datetime.timedelta(days=i)).isoformat(),
                     "timings": [s for s in slots if (i > 0 or SLOTS.index(s) >= fi) and (only_limit or i < count - 1 or SLOTS.index(s) <= li)]}
                    for i in range(count)]
        return _result(key, item, "unresolved" if only_limit else "resolved", basis, timings=slots, starts_on=starts_on, ends_on=ends_on,
                       first_dose={"date": schedule[0]["date"], "timing": schedule[0]["timings"][0]},
                       last_dose=None if only_limit else {"date": schedule[-1]["date"], "timing": schedule[-1]["timings"][-1]},
                       dosing_days=None if only_limit else len(schedule), planned_doses=None if only_limit else sum(len(d["timings"]) for d in schedule), schedule=schedule, truncated=only_limit, unresolved_reasons=reasons if only_limit else [])
    fi = SLOTS.index(first_t) if first_t else -1
    day0 = [s for s in slots if SLOTS.index(s) >= fi] if starts_on and slots and not any(r.startswith(_FIRST_BLOCKERS) for r in reasons) else []
    return _result(key, item, "unresolved", basis, timings=slots, starts_on=starts_on, ends_on=ends_on,
                   first_dose={"date": starts_on, "timing": day0[0]} if day0 else None, truncated=truncated, unresolved_reasons=reasons)


def withhold_schedule(plan):
    """旧行への中止や未解決の変更を連日扱いせず、照合できた期間だけを残す。"""
    if plan["status"] == "excluded":
        return plan
    reasons = list(plan["unresolved_reasons"])
    _add(reasons, "schedule_change_unconfirmed")
    return dict(plan, status="unresolved", first_dose=None, last_dose=None, dosing_days=None,
                planned_doses=None, schedule=[], unresolved_reasons=reasons)


def _affects_previous(event, plan):
    """終了後の変更と確定した併用は、元の薬の予定を妨げない。休薬終了だけで再開は推定しない。"""
    if event.get("relation") == "add" and event.get("confirmation") == "confirmed":
        return False
    first = event.get("first_timing")
    start = (event.get("starts_on") or "", SLOTS.index(first) if first in SLOTS else -1)
    return any((day["date"], SLOTS.index(slot)) >= start and (not event.get("timings") or slot in event["timings"])
               for day in plan["schedule"] for slot in day["timings"])


def expand_prescription_schedules(lines, *, instructions=None, groups=None, medication_changes=None, max_days: int = MAX_PLAN_DAYS) -> list[dict]:
    """処方内の複数薬（同包を含む）を1薬ごとに独立展開して返す。入力や保存状態は変更しない。"""
    events, previous = {}, {}
    for change in dose_changes(medication_changes):
        if not isinstance(change, dict):
            continue
        if (pos := change.get("position")) is not None:
            events.setdefault(pos, []).append(change)
        source = change.get("previous")
        if isinstance(source, dict) and "prescription_id" not in source and (pos := source.get("position")) is not None:
            previous.setdefault(pos, []).append(change)
    plans = []
    for index, line in enumerate(lines, 1):
        position = line.get("position") if isinstance(line, dict) else None
        if position is None:
            position = index
        plan = expand_drug_schedule(line, instructions=instructions, lines=lines, groups=groups, max_days=max_days,
                                    position=position, changes=events.get(position, ()))
        if any(_affects_previous(event, plan) for event in previous.get(position, ())):
            plan = withhold_schedule(plan)
        plans.append(plan)
    return plans


def _validated_value(rule, reasons):
    """保存時の検査を共用する。段階の日付だけは重なりの根拠を失わないよう個別に照合する。"""
    value = rule.get("value")
    if not isinstance(value, dict):
        raise ValueError
    period = {k: rule[k] for k in ("starts_on", "ends_on") if rule.get(k) is not None}
    if value.get("start_basis") == "unknown":
        _add(reasons, "start_unknown")
        raise ValueError
    if value.get("pattern") != "titration":
        return instructions_model._schedule(value, "line", period)
    steps = value.get("steps")
    if not isinstance(steps, list) or not 2 <= len(steps) <= instructions_model.MAX_STEPS:
        raise ValueError
    undated = []
    for step in steps:
        if not isinstance(step, dict):
            raise ValueError
        undated.append({k: v for k, v in step.items() if k not in ("starts_on", "ends_on")})
    clean = instructions_model._schedule(dict(value, steps=undated), "line", period)
    for source, step in zip(steps, clean["steps"]):
        start, end = source.get("starts_on"), source.get("ends_on")
        if not calendar_date(start) or not calendar_date(end) or start > end or (
                "days" in step and step["days"] != calendar_span(start, end)):
            _add(reasons, "step_period_unknown")
            continue
        step.update(starts_on=start, ends_on=end)
    return clean


def _course(line, rule, timings, number, interval, reasons, pending):
    """1指示の期間と適用時点を確定する。処方日・交付日数で欠損を補わない。"""
    start = rule.get("starts_on") or line["started_on"]
    end = rule.get("ends_on") or line["ended_on"]

    def defer(reason=None):
        if reason:
            _add(reasons, reason)
        if number:
            # 行や段階から補った日付で期間が逆転したら、指示に明記された境界だけを使う。
            bounds = (rule.get("starts_on"), rule.get("ends_on")) if start and end and start > end else (start, end)
            pending.append((*bounds, timings))
        return None

    if start and end and start > end:
        return defer("end_before_start")

    try:
        value = _validated_value(rule, reasons)
        pattern = value["pattern"]
        start, detail = expected._schedule_dates(line, dict(rule, value=value))
    except OverflowError:
        return defer("period_limit_exceeded")
    except (TypeError, ValueError, KeyError):
        raw = rule.get("value")
        pattern = raw.get("pattern") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and "per_day" in raw and type(raw["per_day"]) is not int:
            _add(reasons, "invalid_per_day")
        return defer(f"non_daily_schedule:{pattern}" if isinstance(pattern, str) and pattern in _NON_DAILY else "schedule_uncertain")
    end = detail["end"].isoformat() if detail else None
    derivation = detail["derivation"] if detail else "schedule_titration_end"
    if not end and start and start == line["started_on"] and line["derived_end"] and (
            line["derivation"] == "calendar_days" or pattern == "daily" and (interval or 1) == 1):
        if line["derivation"] == "consecutive_days" and any(
                a <= line["derived_end"] and start <= b and set(timings).intersection(times)
                for a, b, times in line["rests"]):
            return defer("end_missing")
        end, derivation = line["derived_end"], line["derivation"]
    steps = value.get("steps", ())
    if pattern == "titration":
        dated = [s for s in steps if s.get("starts_on")]
        if not dated:
            return defer()
        start = start or min(s["starts_on"] for s in dated)
        end = end or max(s["ends_on"] for s in dated)
        if any(s["starts_on"] < start or s["ends_on"] > end for s in dated):
            return defer("step_outside_period")
    if not start or not end or start > end:
        return defer("start_missing" if not start else "end_missing" if not end else "end_before_start")
    span = calendar_span(start, end)
    if value.get("calendar_days", span) != span and not (
            pattern == "specific_dates" and span < value["calendar_days"] and
            (not (rule.get("starts_on") or line["started_on"]) or not (rule.get("ends_on") or line["ended_on"]))):
        if (pattern != "titration" or span > value["calendar_days"]
                or rule.get("ends_on") or line["ended_on"]):
            return defer("days_end_conflict")
        # 最後の段階の後を自動で延長しない。日付のある段階だけを残し、総数と最終回は未確定にする。
        _add(reasons, "days_end_conflict")
    if pattern == "cycle":
        if value.get("phase") not in ("on", "off"):
            _add(reasons, "non_daily_schedule:cycle")
            return defer("cycle_phase_unknown")
        if "cycles" in value and span > value["cycles"] * (value["on_days"] + value["off_days"]):
            return defer("cycle_limit_exceeded")
    if pattern == "specific_dates" and (value["dates"][0] < start or value["dates"][-1] > end):
        return defer("dates_outside_period")
    if number and interval and interval > 1:
        if pattern != "every_other_day" or interval != 2 or (
                line["started_on"] and not expected.schedule_due(start, line["started_on"], interval=2)):
            return defer("spacing_conflict")
    for part in steps or [value]:
        if "per_day" in part and part["per_day"] != len(part.get("timings") or rule.get("timings") or timings):
            return defer("per_day_timings_conflict")
    if any(not set(s.get("timings", ())).issubset(timings) for s in steps):
        return defer("step_timings_unresolved")
    return {"start": start, "end": end, "value": value, "timings": timings, "source": number,
            "interval": 2 if pattern == "every_other_day" else interval if not number else None,
            "derivation": derivation}


def _parts(course, day, offset):
    value = course["value"]
    pattern = value["pattern"]
    if pattern == "titration":
        return [("dose", i) for i, step in enumerate(value["steps"], 1)
                if step.get("starts_on") and step["starts_on"] <= day <= step["ends_on"]] or [("gap", None)]
    if pattern == "alternating":
        return [("dose", offset % len(value["steps"]) + 1)]
    if pattern == "cycle":
        on = value["on_days"]
        phase = on if value["phase"] == "off" else 0
        return [("dose" if (offset + phase) % (on + value["off_days"]) < on else "rest", None)]
    due = expected.schedule_due(day, course["start"], value.get("weekdays"), course["interval"], value.get("dates"))
    return [("dose" if due else "excluded", None)]


def _calendar_parts(course, until):
    start = course["start"]
    anchor = datetime.date.fromisoformat(start)
    for offset in range(calendar_span(start, min(course["end"], until))):
        day = (anchor + datetime.timedelta(days=offset)).isoformat()
        yield day, _parts(course, day, offset)


def _checked_interval(line, direction, rules, slots, reasons):
    interval = line.get("interval_days") if "invalid_interval_days" not in reasons else None
    _, supplemental = pharmacy_directions.spacing({"direction": direction if direction and direction.get("supplements") else None})
    if not supplemental:
        return interval
    if (interval not in (None, 2) or not schedule_text.matches_spacing("alternate_day", line, rules, slots)
            or not all(schedule_text.ALTERNATE_DAY.fullmatch(_compact_text(t)) for t in supplemental)):
        _add(reasons, "supplement_spacing_unresolved")
    return 2


def fits_calendar_days(line, rules, slots, days):
    """剤を分ける前に、確定指示を変えずに短縮後の暦日数に収まるかを調べる。"""
    supplements = (line.get("direction") or {}).get("supplements")
    if not rules and not line.get("comment") and not supplements:
        return True
    if not 1 <= days <= _MAX_PLAN_DAYS_HARD:
        return False
    shortened = dict(line, days=days, ended_on=None, derived_end=None)
    reasons = []
    # 備考の終了日だけを短縮後の期間と照合する。確定済みの日程や登録する終了日は変えない。
    end = _resolve_dates(shortened, [], _MAX_PLAN_DAYS_HARD)[1]
    if not rules:
        # 追加指示がなくても、備考の期限や周期を短縮だけで取り除かない。
        checks = _TextTimings(slots or (), line.get("per_day"), reasons)
        _check_comment(shortened, slots, checks, reasons, (), ())
        if supplements:
            _check_supplements(shortened, line["direction"], checks, reasons, (), slots)
        return checks.matches_end(end) and not reasons
    direction, entry = _direction_and_entry(shortened, reasons)
    _, _, checks, rules = _resolve_timings(dict(shortened, ended_on=end), direction, entry, reasons, rules, ())
    if not checks.matches_end(end):
        return False
    daily = checks.daily
    interval = _checked_interval(shortened, direction, rules, slots, reasons)
    # 暦日だけの照合では、時点未入力や正式用法がないこと自体は不一致ではない。
    # 補足や備考に残る別の日程、時点や回数の矛盾は通常の服用予定と同じく保留する。
    tolerated = {"timings_unresolved"}
    if isinstance(usage := line.get("usage"), str) and not schedule_text.has_dose_hint(_compact_text(usage)):
        tolerated.add("usage_daily_unconfirmed")
    if entry and not _variable_direction(entry):
        # 「1日2回 12時間毎」などの正式用法なら、何時からかは決めず日付だけを比べる。
        hours = _HOURLY.search(_compact_text(entry["name"]))
        if hours and entry.get("per_day") and int(hours[1]) * entry["per_day"] == 24:
            tolerated.add("usage_direction_unresolved")
            daily = "usage_direction_unresolved"
    if slots is None or set(reasons) - tolerated:
        return False
    return all(_fits_calendar_rule(shortened, rule, slots, interval, daily) for rule in rules)


def _fits_calendar_rule(line, rule, slots, interval, daily):
    value, days = rule["value"], line["days"]
    if (value.get("start_basis") and not rule.get("starts_on")
            or value.get("calendar_days", days) != days or value["pattern"] == "prn_conditional"):
        return False
    times = [t for t in slots if not rule.get("timings") or t in rule["timings"]]
    if rule.get("timings") and not times:
        return False
    reasons = []
    scoped = expected._scoped_schedule(rule, line=line)
    course = _course(line, scoped, times, 1, interval, reasons, [])
    if (not course or reasons or line.get("started_on") and course["start"] != line["started_on"]
            or calendar_span(course["start"], course["end"]) != days):
        return False
    # 時点が未入力でも、時点に依存しない指示なら服用日だけを照合できる。服用回数は補わない。
    count = 0
    for _, parts in _calendar_parts(course, course["end"]):
        if len(parts) != 1 or parts[0][0] == "gap":
            return False
        count += parts[0][0] == "dose"
    return (not daily or count == days) and (count > 0 or value["pattern"] == "cycle") and value.get("dose_days", count) == count


def _course_days(course, until, reasons):
    end, value = course["end"], course["value"]
    rows, count = [], 0
    for day, parts in _calendar_parts(course, until):
        if len(parts) > 1:
            _add(reasons, "step_overlap")
        has_dose = False
        for kind, step in parts:
            timings = course["timings"]
            if step and (specified := value["steps"][step - 1].get("timings")):
                timings = [t for t in timings if t in specified]
            if timings:
                has_dose |= kind == "dose"
                rows.append((day, {"source": course["source"], "step": step, "kind": kind, "timings": timings}))
        count += has_dose
    if end <= until and (value.get("dose_days", count) != count or not count and value["pattern"] == "weekdays"):
        _add(reasons, "dose_days_conflict")
        return []
    if end > until and value.get("dose_days"):
        return []
    return rows


def _courses(line, rules, slots, interval, reasons):
    """日程が指定されていない時点だけ、薬品行の期間と間隔を使う。"""
    selected = {}
    pending = []
    for timing, checks, confirmed in expected.split_timing_schedules(rules, slots):
        times = [timing] if timing else slots
        for start, end in checks:
            pending.append((start, end, times))
        for rule in confirmed or (None,):
            selected.setdefault(id(rule), []).extend(times)
    if pending:
        _add(reasons, "schedule_unconfirmed")
    courses = []
    for number, rule in enumerate([None, *rules]):
        if times := selected.get(id(rule)):
            source = rule or {"value": {"pattern": "daily"}}
            if course := _course(line, source, times, number, interval, reasons, pending):
                courses.append(course)
    return courses, pending


def _exceptions(item, slots, pending, reasons):
    rests = []
    for field in ("holds", "interruptions"):
        entries = item.get(field) or []
        if not isinstance(entries, list):
            return _add(reasons, "schedule_uncertain")
        for entry in entries:
            if not isinstance(entry, dict) or entry.keys() - {"starts_on", "ends_on", "timings"}:
                return _add(reasons, "schedule_uncertain")
            start, end = entry.get("starts_on"), entry.get("ends_on")
            times = _decode_timings(entry.get("timings"), reasons) if "timings" in entry else slots
            if (not calendar_date(start) or end is not None and (not calendar_date(end) or end < start)
                    or not times or not set(times) <= set(slots)):
                return _add(reasons, "schedule_uncertain")
            if field == "holds" and end:
                rests.append((start, end, times))
            else:
                pending.append((start, end, times))
                _add(reasons, "interruption")
    return rests


def _course_gaps(courses, slots, days, until):
    """同じ時点の別指示の間には、行の通常用法を補わない。"""
    for slot in slots:
        spans = sorted((c["start"], c["end"]) for c in courses if slot in c["timings"])
        covered = None
        for start, end in spans:
            if covered and covered < until:
                anchor = datetime.date.fromisoformat(covered)
                for offset in range(1, min(calendar_span(covered, start) - 1, calendar_span(covered, until))):
                    date = (anchor + datetime.timedelta(days=offset)).isoformat()
                    days.setdefault(date, []).append({"kind": "gap", "timings": [slot]})
            covered = max(covered or end, end)


def _daily_evidence(days, slots, pending, rests, first, last, first_t, last_t, reasons):
    schedule = []
    for day, evidence in sorted(days.items()):
        timings = []
        for slot in slots:
            if day == first and first_t and SLOTS.index(slot) < SLOTS.index(first_t):
                continue
            if day == last and last_t and SLOTS.index(slot) > SLOTS.index(last_t):
                continue
            if any((not a or a <= day) and (not b or day <= b) and slot in times for a, b, times in pending):
                evidence.append({"kind": "check", "timings": [slot]})
                continue
            for index, (a, b, times) in enumerate(rests, 1):
                if a <= day <= b and slot in times:
                    evidence.append({"kind": "rest", "timings": [slot], "source": "hold", "hold": index})
            kinds = [e["kind"] for e in evidence if slot in e["timings"]]
            if "gap" in kinds and "rest" not in kinds:
                _add(reasons, "schedule_gap")
            if kinds.count("dose") + kinds.count("rest") > 1:
                _add(reasons, "schedule_overlap")
            elif "dose" in kinds:
                timings.append(slot)
        if timings:
            schedule.append({"date": day, "timings": timings})
    return schedule


def _confirmed_rest(evidence):
    """空白を埋める休薬も数える。別の時点で服用する日や、未確認の時点がある日を除く。"""
    kinds = {part["kind"] for part in evidence}
    return bool(kinds & {"rest", "excluded"}) and not kinds & {"dose", "check"}


def _expand_courses(key, item, basis, slots, rules, reasons, limit, interval, changes, checks):
    # 行の服用日数は全時点を合わせた日付集合と照合する。交付日数は期間に変換しない。
    counts = [item.get("dose_days")]
    if item.get("days_kind") == "dose_days":
        counts.append(item.get("days"))
    if any(n is not None and (type(n) is not int or n < 1) for n in counts):
        _add(reasons, "invalid_days")
    row = dict(item, dose_days=None, days=item.get("days") if item.get("days_kind") in ("calendar_days", "consecutive_days") else None)
    local = []
    start, end, _, _, _, derivation, _ = _resolve_dates(row, local, limit)
    for code in local:
        if code not in ("start_missing", "issue_day_not_start", "end_missing", "period_limit_exceeded") or (
                code == "issue_day_not_start" and item.get("start_basis") in ("issued_on", "issue_date", "issue_day_substituted")):
            _add(reasons, code)
    for rule in rules:
        if _other_time(rule, slots):  # 実際の展開時は split_timing_schedules が対象を絞る。
            continue
        times = rule.get("timings")
        if times is not None and (not isinstance(times, list) or not times or
                                  any(t not in slots for t in times) or len(set(times)) != len(times)):
            _add(reasons, "schedule_uncertain")
        if rule.get("_needsReconfirm") or not rule.get("status") or any(
                rule.get(k) is not None and not calendar_date(rule[k]) for k in ("starts_on", "ends_on")):
            _add(reasons, "schedule_uncertain")
        if calendar_date(rule.get("starts_on")) and calendar_date(rule.get("ends_on")) and rule["starts_on"] > rule["ends_on"]:
            _add(reasons, "end_before_start")
        value = rule.get("value")
        if isinstance(value, dict) and value.get("start_basis") not in (None, "unknown", item.get("start_basis")) and item.get("start_basis") and not rule.get("starts_on"):
            _add(reasons, "start_conflict")
            start = end = None
        if isinstance(value, dict) and value.get("calendar_days") and item.get("calendar_days") not in (None, value["calendar_days"]):
            _add(reasons, "days_conflict")
    derived_end = end if derivation != "explicit_end" else None
    if derivation != "explicit_end":
        end = None
    result = _result(key, item, "unresolved", basis, timings=slots, starts_on=start, ends_on=end, unresolved_reasons=reasons)
    if reasons or not slots:
        return result
    interruptions = []
    rests = _exceptions(item, slots, interruptions, reasons)
    if rests is None:
        return result
    line = {"started_on": start, "ended_on": end, "days": None, "interval_days": interval,
            "derived_end": derived_end, "derivation": derivation, "rests": rests}
    courses, pending = _courses(line, rules, slots, interval, reasons)
    pending.extend(interruptions)
    if not courses:
        if "start_missing" in reasons and "issue_day_not_start" in local:
            _add(reasons, "issue_day_not_start")
        if "end_missing" in reasons and any(n is not None for n in counts):
            _add(reasons, "dose_days_without_end")
        result["truncated"] = "period_limit_exceeded" in reasons
        return result
    first = min(c["start"] for c in courses)
    last = max(c["end"] for c in courses)
    if checks.ends:
        recorded = any(c["end"] == last and c["derivation"] in expected._RECORDED_ENDS for c in courses)
        if not checks.matches_end(last if recorded else None):
            return result
    first_t, last_t = _bounds(item, changes, slots, first, last, reasons)
    if "schedule_boundary_unconfirmed" in reasons:
        return result
    if first == last and first_t and last_t and SLOTS.index(first_t) > SLOTS.index(last_t):
        _add(reasons, "same_day_timing_reversed")
        return result
    truncated = calendar_span(first, last) > limit or "period_limit_exceeded" in reasons
    until = last
    if calendar_span(first, last) > limit:
        _add(reasons, "period_limit_exceeded")
        until = (datetime.date.fromisoformat(first) + datetime.timedelta(days=limit - 1)).isoformat()
    days = {}
    for course in courses:
        parts = _course_days(course, until, reasons)
        if not parts and course["start"] <= until:
            pending.append((course["start"], course["end"], course["timings"]))
        for day, part in parts:
            days.setdefault(day, []).append(part)
    _course_gaps(courses, slots, days, until)
    schedule = _daily_evidence(days, slots, pending, rests, first, last, first_t, last_t, reasons)
    if checks.daily and any(_confirmed_rest(evidence) for evidence in days.values()):
        _add(reasons, checks.daily)
        schedule = []
    if truncated and any(n is not None for n in counts):
        schedule = []
    if not reasons and any(n not in (None, len(schedule)) for n in counts):
        _add(reasons, "dose_days_conflict")
        schedule = []
    if first_t and (not schedule or schedule[0]["date"] != first or schedule[0]["timings"][0] != first_t):
        _add(reasons, "boundary_not_scheduled")
    if last_t and not truncated and (not schedule or schedule[-1]["date"] != last or schedule[-1]["timings"][-1] != last_t):
        _add(reasons, "boundary_not_scheduled")
    basis["days"] = days
    basis["courses"] = [{"source": c["source"], "pattern": c["value"]["pattern"], "starts_on": c["start"],
                         "ends_on": c["end"], "timings": c["timings"], "interval_days": c["interval"],
                         "start_basis": c["value"].get("start_basis", item.get("start_basis")), "end_derivation": c["derivation"]} for c in courses]
    if not reasons or reasons == ["period_limit_exceeded"]:
        if len(courses) == 1:
            basis["start_basis"] = courses[0]["value"].get("start_basis", basis["start_basis"])
            basis["end_derivation"] = courses[0]["derivation"] if courses[0]["source"] else derivation
        result.update(starts_on=first, ends_on=last)
        if schedule:
            result["first_dose"] = {"date": schedule[0]["date"], "timing": schedule[0]["timings"][0]}
            if not truncated:
                result["last_dose"] = {"date": schedule[-1]["date"], "timing": schedule[-1]["timings"][-1]}
    if not reasons:
        result.update(status="resolved", dosing_days=len(schedule), planned_doses=sum(len(d["timings"]) for d in schedule))
    return dict(result, schedule=schedule, truncated=truncated)
