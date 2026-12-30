"""処方案を保存せず、1薬ごとの連日服用予定（予定日・服用時点・初回・最終回・予定回数）を根拠付きで展開する（#1800）。

既存の薬切れ予測・期間確定・調剤量・処方保存は変更せず、純粋な計算と検証だけを行う。
対象外・非連日・根拠不足は確定値や0回で穴埋めせず、分かる部分と未解決理由だけを返す。"""
from __future__ import annotations

import datetime
import json
import re
import unicodedata

from homecare_records import calendar_date
import pharmacy_directions
import pharmacy_dosage
from pharmacy_drug_links import drug_key as line_drug_key
import pharmacy_expected as expected
from pharmacy_instructions import SCHEDULE_PATTERNS, START_BASES, positions as target_positions
from pharmacy_medication_changes import SLOTS
import pharmacy_usage
import pharmacy_usage_master as usage_master

MAX_PLAN_DAYS, _MAX_PLAN_DAYS_HARD = 366, 3660
DAYS_KINDS = ("calendar_days", "consecutive_days", "dose_days")
_EXCLUDED_KINDS = frozenset({"prn", "topical", "injection", "other"})
_EXCLUDED_FORMS = frozenset({"2", "3", "4", "5", "6", "9"})
_EXCLUDED_INST_KINDS = frozenset({"injection", "injection_mix", "continuous_infusion", "narcotic_pca", "topical_mix"})
_NON_DAILY = frozenset(p for p in SCHEDULE_PATTERNS if p not in ("daily", "prn_conditional"))
_HOURLY = re.compile(r"[0-9]+時間(?:毎|ごと|おき|置き)")
_PRINT_TARGET = r"(?:曜日|日付|服用日|患者名|氏名|服用量|薬品名)"
_PACKAGING_ONLY = re.compile(
    r"(?:^|(?<=[、,。;]))(?:一包化|粉砕|分包|粉砕して一包化|半錠に分割|"
    rf"(?:(?:薬袋|袋|分包紙)に)?{_PRINT_TARGET}(?:(?:と|及び|並びに|・|、|,){_PRINT_TARGET})*を印(?:字|刷))"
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
_DOSE_VERBS = ("を服用する", "服用する", "を内服する", "内服する", "を飲用する", "飲用する", "を服用", "を内服", "を飲用", "服用", "内服", "飲用")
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
        if ik == "schedule" and isinstance(inst.get("value"), dict) and inst["value"].get("pattern") == "prn_conditional":
            return "prn_conditional"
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
    rest = _strip_dose_verb(_compact_text(text))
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


def _check_text(text: str, slots: list[str], reasons: list[str], non_daily_code: str, conflict_code: str, unconfirmed_code: str,
                *, phases, per_day=None, authoritative=False) -> None:
    if not text:
        return
    # 正式用法だけはマスタの時点判定と同じく、全角空白より後の投与方法を切り離す。
    compact = _compact_text(text.split("　", 1)[0] if authoritative else text)
    if parsed := _parse_daily_text(compact):
        count, mentioned = parsed
        for slot, phase in mentioned.items():
            if not authoritative and phase in ("事中", "2時間後") and phases.get(slot) != phase:
                _add(reasons, unconfirmed_code)
            if phase and phases.setdefault(slot, phase) != phase:
                _add(reasons, conflict_code)
        if authoritative:
            return
        counts = ({len(slots)} if slots else set()) | ({per_day} if type(per_day) is int else set()) | ({len(mentioned)} if mentioned else set())
        if (count is not None and any(count != n for n in counts)) or (slots and mentioned and mentioned.keys() != set(slots)):
            _add(reasons, conflict_code)
        return
    if not authoritative:
        _add(reasons, non_daily_code if _KNOWN_NON_DAILY_RE.search(compact) or _HOURLY.search(compact) else unconfirmed_code)


def _supplement_instruction(sup: dict) -> str:
    """包装の説明と併記された服用条件も、用法の続きと同じ経路で照合する。"""
    if sup["kind"] == "5":
        return sup["text"]
    text = _compact_text(sup["text"])
    non_dosing = {"6": _SITE_ONLY.fullmatch, "7": pharmacy_dosage.single_amount_only}.get(sup["kind"])
    if non_dosing is None:
        text = _PACKAGING_ONLY.sub("", text)
    return "、".join(part for part in re.split(r"[、,。;]", text) if part and not (non_dosing and non_dosing(part)))


def _resolve_timings(item: dict, direction: dict | None, entry: dict | None, reasons: list[str]):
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
            (any(entry.get(k) for k in ("variable", "interval", "condition", "specify_count"))
             or _HOURLY.search(_compact_text(entry["name"])), "usage_direction_unresolved"),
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
    phases = {}
    usage = usage_text or (entry["name"] if entry else "")
    _check_text(usage, slots, reasons, "free_text_non_daily", "usage_free_text_conflict", "usage_daily_unconfirmed",
                phases=phases, per_day=per_day, authoritative=bool(entry and usage == entry["name"]))
    _check_text(free_text, slots, reasons, "free_text_non_daily", "usage_free_text_conflict", "free_text_daily_unconfirmed",
                phases=phases, per_day=per_day)
    if (interval := item.get("interval_days")) is not None and (type(interval) is not int or interval != 1):
        _add(reasons, "invalid_interval_days" if type(interval) is not int or interval < 1 else "spacing_unresolved")
    if isinstance(direction, dict) and isinstance(direction.get("supplements"), list):
        if any(pharmacy_directions.spacing({"interval_days": None, "direction": direction})):
            _add(reasons, "supplement_spacing_unresolved")
        for sup in direction["supplements"]:
            if sup["kind"] == "1":
                _add(reasons, "supplement_titration_unresolved")
            elif sup["kind"] != "3":  # 隔日は上のspacingで保留済み
                _check_text(_supplement_instruction(sup), slots, reasons, "supplement_non_daily_unresolved",
                            "supplement_conflict", "supplement_daily_unconfirmed", phases=phases, per_day=per_day)
    return slots, source


def _inspect_schedules(item: dict, matched: list[dict], slots: list[str], reasons: list[str]) -> dict:
    overrides, daily = {}, []
    if (pat := item.get("schedule_pattern")) not in (None, "daily"):
        _add(reasons, f"non_daily_schedule:{pat}" if isinstance(pat, str) and pat in _NON_DAILY else "non_daily_schedule:unknown")
    for field, code in (("interruptions", "interruption"), ("holds", "hold"), ("steps", "steps")):
        if item.get(field):
            _add(reasons, f"non_daily_schedule:{code}")
    scheds = [i for i in matched if i.get("kind") == "schedule"]
    for inst in scheds:
        val = inst.get("value") if isinstance(inst.get("value"), dict) else {}
        pat = val.get("pattern")
        if inst.get("status") != "confirmed":
            _add(reasons, "schedule_unconfirmed")
        elif isinstance(pat, str) and pat in _NON_DAILY:
            _add(reasons, f"non_daily_schedule:{pat}")
        elif pat != "daily":
            _add(reasons, "schedule_uncertain")
        else:
            if (it := inst.get("timings")) is not None:
                if not isinstance(it, list) or not it or any(not isinstance(s, str) or s not in pharmacy_usage.TIMING_WORDS for s in it) or len(set(it)) != len(it):
                    _add(reasons, "schedule_uncertain")
                    continue
                if not slots or set(it) != set(slots):
                    _add(reasons, "mixed_timing_schedule")
                    continue
            daily.append(inst)
    if len(daily) > 1:
        _add(reasons, "schedule_uncertain")
    elif len(scheds) == 1 and len(daily) == 1:
        inst, val = daily[0], daily[0]["value"]
        overrides.update({k: inst[k] for k in ("starts_on", "ends_on") if inst.get(k) is not None}, **{k: val[k] for k in ("start_basis", "calendar_days", "dose_days", "per_day") if k in val})
    return overrides


def _resolve_dates(item: dict, overrides: dict, reasons: list[str], max_days: int):
    def pick(vals, conflict, invalid):
        raw = [v for v in vals if v is not None and v != ""]
        if any(not isinstance(v, str) for v in raw):
            return _add(reasons, invalid)
        cand = _add(reasons, conflict) if len(set(raw)) > 1 else (raw[0] if raw else None)
        return _add(reasons, invalid) if cand and not calendar_date(cand) else cand

    def pos(raw):
        return _add(reasons, "invalid_days") if raw is not None and (type(raw) is not int or raw < 1) else raw

    def merge_pos(a, b):
        va, vb = pos(a), pos(b)
        return (_add(reasons, "days_conflict"), va)[1] if None not in (va, vb) and va != vb else (va if va is not None else vb)

    bases = [b for b in (item.get("start_basis"), overrides.get("start_basis")) if b is not None]
    for b in bases:
        if err := ("invalid_start_basis" if not isinstance(b, str) else "issue_day_not_start" if b in ("issued_on", "issue_day_substituted", "issue_date")
                   else "start_unknown" if b == "unknown" else "invalid_start_basis" if b not in START_BASES else None):
            _add(reasons, err)
    if len({b for b in bases if isinstance(b, str)}) > 1:
        _add(reasons, "start_conflict")
    start_basis = "unknown" if "unknown" in bases else (bases[0] if bases and isinstance(bases[0], str) else None)
    raw_start = pick((item.get("starts_on"), item.get("started_on"), overrides.get("starts_on")), "start_conflict", "invalid_starts_on")
    starts_on = None if ({"start_unknown", "issue_day_not_start", "invalid_start_basis", "start_conflict"} & set(reasons)) else raw_start
    if not raw_start and not ({"start_conflict", "invalid_starts_on", "start_unknown", "issue_day_not_start", "invalid_start_basis"} & set(reasons)):
        _add(reasons, "issue_day_not_start" if item.get("issued_on") else "start_missing")
    explicit_end = pick((item.get("ends_on"), item.get("ended_on"), overrides.get("ends_on")), "end_conflict", "invalid_ends_on")
    days_kind = item.get("days_kind")
    if days_kind is not None and (not isinstance(days_kind, str) or days_kind not in DAYS_KINDS):
        days_kind = _add(reasons, "invalid_days_kind")
    counts = {"calendar_days": merge_pos(item.get("calendar_days"), overrides.get("calendar_days")),
              "consecutive_days": pos(item.get("consecutive_days")), "dose_days": merge_pos(item.get("dose_days"), overrides.get("dose_days"))}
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


def expand_drug_schedule(item: dict, *, instructions=None, lines=None, groups=None,
                         position=None, max_days: int = MAX_PLAN_DAYS) -> dict:
    """1薬の連日服用予定を副作用なしで展開する。根拠不足・対象外・上限超過は確定値や0回で補わない。"""
    if not isinstance(item, dict) or type(max_days) is not int or not 1 <= max_days <= _MAX_PLAN_DAYS_HARD:
        raise ValueError("invalid schedule input")
    safe = {k: item[k] for k in ("drug_name", "code_system", "drug_code") if isinstance(item.get(k), str)}
    key = item["drug_key"] if isinstance(item.get("drug_key"), str) and item["drug_key"] else line_drug_key(safe)
    reasons: list[str] = ["unreadable_direction"] if item.get("unreadable_direction") else []
    direction, entry = _decode_direction(item.get("direction"), reasons), None
    if isinstance(direction, dict) and (code := direction.get("code")) not in (None, "", usage_master.DUMMY_CODE):
        if not isinstance(code, str) or direction.get("edition") not in (None, usage_master.EDITION) or (entry := usage_master.get(code)) is None:
            _add(reasons, "unknown_direction_code")
    matched = _matching_instructions(item, instructions, reasons, lines=lines, groups=groups, position=position)
    basis = {"prescription_id": item.get("prescription_id"), "prescription_version": item.get("prescription_version"),
             "position": position if position is not None else item.get("position"), "rp_no": item.get("rp_no"),
             "start_basis": item.get("start_basis"), "days_kind": item.get("days_kind"), "end_derivation": "none", "timing_source": "none"}
    if (exclusion := _check_exclusion(item, direction, entry, matched)) is not None:
        raw_s, raw_e = item.get("starts_on") or item.get("started_on"), item.get("ends_on") or item.get("ended_on")
        return _result(key, item, "excluded", basis, exclusion_reason=exclusion, starts_on=raw_s if isinstance(raw_s, str) and calendar_date(raw_s) else None, ends_on=raw_e if isinstance(raw_e, str) and calendar_date(raw_e) else None)

    slots, timing_source = _resolve_timings(item, direction, entry, reasons)
    overrides = _inspect_schedules(item, matched, slots, reasons)
    if (opd := overrides.get("per_day")) is not None:
        _add(reasons, "invalid_per_day") if type(opd) is not int or opd < 1 else (_add(reasons, "per_day_timings_conflict") if slots and opd != len(slots) else None)
    starts_on, ends_on, span, start_basis, days_kind, end_derivation, truncated = _resolve_dates(item, overrides, reasons, max_days)
    basis.update(start_basis=start_basis, days_kind=days_kind, end_derivation=end_derivation, timing_source=timing_source)
    first_t, last_t = _boundary(item.get("first_timing"), slots, reasons, "first"), _boundary(item.get("last_timing"), slots, reasons, "last")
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


def expand_prescription_schedules(lines, *, instructions=None, groups=None, max_days: int = MAX_PLAN_DAYS) -> list[dict]:
    """処方内の複数薬（同包を含む）を1薬ごとに独立展開して返す。入力や保存状態は変更しない。"""
    return [expand_drug_schedule(line, instructions=instructions, lines=lines, groups=groups, max_days=max_days, position=(line.get("position") if isinstance(line, dict) and line.get("position") is not None else idx)) for idx, line in enumerate(lines, 1)]
