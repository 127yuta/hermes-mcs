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
_EXCLUDED_INST_KINDS = frozenset({"injection", "injection_mix", "continuous_infusion", "narcotic_pca"})
_NON_DAILY = frozenset(p for p in SCHEDULE_PATTERNS if p not in ("daily", "prn_conditional"))
_DAILY_COUNT_RE = re.compile(r"(?:1日|毎日)([0-9]{1,2})回")
_NON_DAILY_RE = re.compile(r"隔日|1日おき|2日ごと|週[0-9]+回|[月火水木金土日]曜|漸減|漸増|休薬|交互|指定日")
_SLOT_WORDS = (("起床時", ("waking",)), ("毎食", ("morning", "noon", "evening")), ("朝", ("morning",)),
               ("昼", ("noon",)), ("夕", ("evening",)), ("眠前", ("bedtime",)), ("就寝", ("bedtime",)))
_FIRST_BLOCKERS = ("non_daily_", "supplement_", "free_text_", "usage_", "timings_", "per_day_", "first_timing",
                   "same_day_", "schedule_", "unreadable_", "spacing_", "start_", "invalid_start",
                   "issue_day_", "invalid_timings", "direction_form_", "unknown_direction_")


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
    if raw is not None and (not isinstance(raw, dict)
                            or (raw.get("form") is not None and raw["form"] not in pharmacy_directions.FORMS)
                            or ("supplements" in raw and not isinstance(raw["supplements"], list))):
        return _add(reasons, "unreadable_direction")
    return raw


def _decode_timings(raw, reasons: list[str]):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return _add(reasons, "unreadable_direction")
    if raw is None:
        return None
    if (not isinstance(raw, list) or len(set(raw)) != len(raw)
            or any(not isinstance(s, str) or s not in pharmacy_usage.TIMING_WORDS for s in raw)):
        return _add(reasons, "invalid_timings")
    return [slot for slot in SLOTS if slot in raw]


def _matching_instructions(item: dict, instructions, *, lines=None, groups=None, position=None) -> list[dict]:
    out, seen = [], set()
    pos, rp_no = (position if position is not None else item.get("position")), item.get("rp_no")
    for source in (item.get("schedule_instructions"), item.get("instructions"), instructions):
        for inst in source or ():
            if not isinstance(inst, dict) or id(inst) in seen or inst.get("status") in ("none", "not_applicable"):
                continue
            targets = inst.get("targets")
            hit = source is not instructions if targets is None else any(
                t.get("scope") == "prescription"
                or (t.get("scope") == "rp" and rp_no is not None and t.get("number") == rp_no)
                or (t.get("scope") == "line" and pos is not None and t.get("number") == pos)
                or (t.get("scope") == "group" and None not in (pos, lines, groups)
                    and pos in target_positions([t], lines, groups))
                for t in targets)
            if hit:
                seen.add(id(inst))
                out.append(inst)
    return out


def _check_exclusion(item: dict, direction: dict | None, entry: dict | None, matched: list[dict]) -> str | None:
    if (kind := item.get("line_kind")) not in (None, "regular", ""):
        return f"line_kind:{kind}" if kind in _EXCLUDED_KINDS else "line_kind:unknown"
    if direction and direction.get("form") in _EXCLUDED_FORMS:
        return f"direction_form:{direction['form']}"
    if entry and (entry.get("as_needed") or not str(entry.get("code", "")).startswith("1")):
        return "usage_master_non_regular_oral"
    if any(item.get(k) for k in ("route", "administration", "infusion", "continuous")):
        return "injection_or_infusion"
    if item.get("schedule_pattern") == "prn_conditional":
        return "prn_conditional"
    for inst in matched:
        if inst.get("kind") in _EXCLUDED_INST_KINDS:
            return f"instruction_kind:{inst['kind']}"
        if inst.get("kind") == "schedule" and isinstance(inst.get("value"), dict) and inst["value"].get("pattern") == "prn_conditional":
            return "prn_conditional"
    return None


def _check_text(text: str, slots: list[str], reasons: list[str], non_daily_code: str, conflict_code: str) -> None:
    if not text:
        return
    compact = "".join(unicodedata.normalize("NFKC", text).split())
    if _NON_DAILY_RE.search(compact):
        _add(reasons, non_daily_code)
    mentioned = {slot for token, mapped in _SLOT_WORDS if token in compact for slot in mapped} if slots else set()
    if slots and (any(int(m) != len(slots) for m in _DAILY_COUNT_RE.findall(compact)) or (mentioned and mentioned != set(slots))):
        _add(reasons, conflict_code)


def _resolve_timings(item: dict, direction: dict | None, entry: dict | None, reasons: list[str]):
    explicit = _decode_timings(item.get("timings"), reasons)
    usage_text = item.get("usage") if isinstance(item.get("usage"), str) else ""
    free_text = item.get("free_text") if isinstance(item.get("free_text"), str) else ""
    per_day = item.get("per_day")
    if per_day is not None and (type(per_day) is not int or per_day < 1):
        per_day = _add(reasons, "invalid_per_day")

    master_slots = ([s for s in SLOTS if s in entry["timings"]]
                    if entry and entry["timings"] and entry["per_day"] == len(entry["timings"]) else [])
    if entry:
        for bad, code in (
            (direction and entry["forms"] and direction.get("form") and direction["form"] not in entry["forms"], "direction_form_conflict"),
            (usage_text and usage_text != entry["name"], "usage_direction_conflict"),
            (entry["per_day"] is not None and per_day is not None and per_day != entry["per_day"], "per_day_direction_conflict"),
            (explicit and master_slots and set(explicit) != set(master_slots), "timings_direction_conflict"),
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
        derived = expected.line_timings({"direction": direction, "timings": [], "usage": usage_text,
                                         "usage_read": item.get("usage_read", "manual"), "per_day": per_day})
        slots, source = ([s for s in SLOTS if s in derived], "expected_line_timings") if derived else ([], "none")
        if not slots:
            _add(reasons, "timings_unresolved")

    if slots and per_day is not None and per_day != len(slots):
        _add(reasons, "per_day_timings_conflict")
    for text in (usage_text, free_text):
        _check_text(text, slots, reasons, "free_text_non_daily", "usage_free_text_conflict")

    if (interval := item.get("interval_days")) is not None:
        _add(reasons, "invalid_interval_days" if type(interval) is not int or interval < 1 else "spacing_unresolved") if (
            type(interval) is not int or interval != 1) else None
    if isinstance(direction, dict) and isinstance(direction.get("supplements"), list):
        if any(pharmacy_directions.spacing({"interval_days": None, "direction": direction})):
            _add(reasons, "supplement_spacing_unresolved")
        for sup in (s for s in direction["supplements"] if isinstance(s, dict)):
            if sup.get("kind") == "1":
                _add(reasons, "supplement_titration_unresolved")
            elif sup.get("kind") == "5" and isinstance(sup.get("text"), str):
                _check_text(sup["text"], slots, reasons, "supplement_non_daily_unresolved", "supplement_conflict")
    return slots, source


def _inspect_schedules(item: dict, matched: list[dict], slots: list[str], reasons: list[str]) -> dict:
    overrides, daily = {}, []
    if (pat := item.get("schedule_pattern")) not in (None, "daily"):
        _add(reasons, f"non_daily_schedule:{pat}" if pat in _NON_DAILY else "non_daily_schedule:unknown")
    for field, code in (("interruptions", "interruption"), ("holds", "hold"), ("steps", "steps")):
        if item.get(field):
            _add(reasons, f"non_daily_schedule:{code}")
    for inst in (i for i in matched if i.get("kind") == "schedule"):
        if inst.get("status") != "confirmed":
            _add(reasons, "schedule_unconfirmed")
        elif (pat := (inst.get("value") or {}).get("pattern") if isinstance(inst.get("value"), dict) else None) in _NON_DAILY:
            _add(reasons, f"non_daily_schedule:{pat}")
        elif pat != "daily":
            _add(reasons, "schedule_uncertain")
        else:
            if inst.get("timings") and slots and set(inst["timings"]) != set(slots):
                _add(reasons, "mixed_timing_schedule")
            daily.append(inst)
    if len(daily) > 1:
        _add(reasons, "schedule_uncertain")
    elif len(daily) == 1:
        inst, val = daily[0], daily[0]["value"]
        overrides.update({k: inst[k] for k in ("starts_on", "ends_on") if inst.get(k)})
        overrides.update({k: val[k] for k in ("start_basis", "calendar_days", "dose_days", "per_day") if k in val})
    return overrides


def _resolve_dates(item: dict, overrides: dict, reasons: list[str], max_days: int):
    def pick(vals, conflict, invalid):
        uniq = {v for v in vals if v}
        cand = _add(reasons, conflict) if len(uniq) > 1 else next(iter(uniq), None)
        return _add(reasons, invalid) if cand and not calendar_date(cand) else cand

    def pos(raw):
        return _add(reasons, "invalid_days") if raw is not None and (type(raw) is not int or raw < 1) else raw

    start_basis = item.get("start_basis", overrides.get("start_basis"))
    basis_err = ("issue_day_not_start" if start_basis in ("issued_on", "issue_day_substituted", "issue_date")
                 else "start_unknown" if start_basis == "unknown"
                 else "invalid_start_basis" if start_basis is not None and start_basis not in START_BASES else None)
    if basis_err:
        _add(reasons, basis_err)

    raw_start = pick((item.get("starts_on"), item.get("started_on"), overrides.get("starts_on")), "start_conflict", "invalid_starts_on")
    starts_on = None if start_basis == "unknown" else raw_start
    if not raw_start and not ({"start_conflict", "invalid_starts_on", "start_unknown"} & set(reasons)):
        _add(reasons, "issue_day_not_start" if item.get("issued_on") else "start_missing")

    explicit_end = pick((item.get("ends_on"), item.get("ended_on"), overrides.get("ends_on")), "end_conflict", "invalid_ends_on")
    days_kind = item.get("days_kind")
    if days_kind is not None and days_kind not in DAYS_KINDS:
        days_kind = _add(reasons, "invalid_days_kind")

    counts = {"calendar_days": pos(item.get("calendar_days", overrides.get("calendar_days"))),
              "consecutive_days": pos(item.get("consecutive_days")),
              "dose_days": pos(item.get("dose_days", overrides.get("dose_days")))}
    if (gdays := pos(item.get("days"))) is not None:
        bucket = days_kind or "consecutive_days"
        if counts[bucket] not in (None, gdays):
            _add(reasons, "days_conflict")
        counts[bucket] = gdays
    cal, con, dose = counts["calendar_days"], counts["consecutive_days"], counts["dose_days"]
    if cal is not None and con is not None and cal != con:
        _add(reasons, "days_conflict")

    ends_on, derivation, span = explicit_end, ("explicit_end" if explicit_end else "none"), None
    start_dt = datetime.date.fromisoformat(starts_on) if starts_on else None
    if explicit_end and start_dt is not None:
        end_dt = datetime.date.fromisoformat(explicit_end)
        if end_dt < start_dt:
            _add(reasons, "end_before_start")
        else:
            span = (end_dt - start_dt).days + 1
            if any(v not in (None, span) for v in (cal, con, dose)):
                _add(reasons, "days_end_conflict")
    elif not explicit_end and (span := cal if cal is not None else con) is not None:
        if dose not in (None, span):
            _add(reasons, "days_conflict")
        derivation = "calendar_days" if cal is not None else "consecutive_days"
        if start_dt is not None:
            try:
                ends_on = (start_dt + datetime.timedelta(days=span - 1)).isoformat()
            except OverflowError:
                _add(reasons, "period_limit_exceeded")
    elif not explicit_end:
        if dose is not None:
            _add(reasons, "dose_days_without_end")
        elif not ({"invalid_ends_on", "invalid_days", "end_conflict"} & set(reasons)):
            _add(reasons, "end_missing")

    truncated = bool(span is not None and span > max_days)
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

    key = item["drug_key"] if isinstance(item.get("drug_key"), str) and item["drug_key"] else line_drug_key(item)
    reasons: list[str] = ["unreadable_direction"] if item.get("unreadable_direction") else []
    direction = _decode_direction(item.get("direction"), reasons)
    entry = None
    if isinstance(direction, dict) and isinstance(code := direction.get("code"), str):
        if code != usage_master.DUMMY_CODE and direction.get("edition") in (None, usage_master.EDITION):
            if (entry := usage_master.get(code)) is None:
                _add(reasons, "unknown_direction_code")
    matched = _matching_instructions(item, instructions, lines=lines, groups=groups, position=position)
    basis = {"prescription_id": item.get("prescription_id"), "prescription_version": item.get("prescription_version"),
             "position": position if position is not None else item.get("position"), "rp_no": item.get("rp_no"),
             "start_basis": item.get("start_basis"), "days_kind": item.get("days_kind"),
             "end_derivation": "none", "timing_source": "none"}

    if (exclusion := _check_exclusion(item, direction, entry, matched)) is not None:
        raw_s, raw_e = item.get("starts_on") or item.get("started_on"), item.get("ends_on") or item.get("ended_on")
        return _result(key, item, "excluded", basis, exclusion_reason=exclusion,
                       starts_on=raw_s if calendar_date(raw_s) else None, ends_on=raw_e if calendar_date(raw_e) else None)

    slots, timing_source = _resolve_timings(item, direction, entry, reasons)
    overrides = _inspect_schedules(item, matched, slots, reasons)
    if overrides.get("per_day") not in (None, len(slots)) and slots:
        _add(reasons, "per_day_timings_conflict")
    starts_on, ends_on, span, start_basis, days_kind, end_derivation, truncated = _resolve_dates(item, overrides, reasons, max_days)
    basis.update({"start_basis": start_basis, "days_kind": days_kind, "end_derivation": end_derivation, "timing_source": timing_source})

    first_t, last_t = _boundary(item.get("first_timing"), slots, reasons, "first"), _boundary(item.get("last_timing"), slots, reasons, "last")
    if first_t and last_t and starts_on == ends_on and starts_on and SLOTS.index(first_t) > SLOTS.index(last_t):
        _add(reasons, "same_day_timing_reversed")

    only_limit = reasons == ["period_limit_exceeded"] and bool(starts_on and slots and span)
    if not reasons or only_limit:
        start_dt = datetime.date.fromisoformat(starts_on)
        count = min(max_days if only_limit else span, (datetime.date.max - start_dt).days + 1)
        fi, li = (SLOTS.index(first_t) if first_t else -1), (SLOTS.index(last_t) if last_t else len(SLOTS))
        schedule = [{"date": (start_dt + datetime.timedelta(days=i)).isoformat(),
                     "timings": [s for s in slots if (i > 0 or SLOTS.index(s) >= fi)
                                 and (only_limit or i < count - 1 or SLOTS.index(s) <= li)]}
                    for i in range(count)]
        return _result(key, item, "unresolved" if only_limit else "resolved", basis,
                       timings=slots, starts_on=starts_on, ends_on=ends_on,
                       first_dose={"date": schedule[0]["date"], "timing": schedule[0]["timings"][0]},
                       last_dose=None if only_limit else {"date": schedule[-1]["date"], "timing": schedule[-1]["timings"][-1]},
                       dosing_days=None if only_limit else len(schedule),
                       planned_doses=None if only_limit else sum(len(d["timings"]) for d in schedule),
                       schedule=schedule, truncated=only_limit, unresolved_reasons=reasons if only_limit else [])

    fi = SLOTS.index(first_t) if first_t else -1
    day0 = [s for s in slots if SLOTS.index(s) >= fi] if starts_on and slots and not any(r.startswith(_FIRST_BLOCKERS) for r in reasons) else []
    return _result(key, item, "unresolved", basis, timings=slots, starts_on=starts_on, ends_on=ends_on,
                   first_dose={"date": starts_on, "timing": day0[0]} if day0 else None,
                   truncated=truncated, unresolved_reasons=reasons)


def expand_prescription_schedules(lines, *, instructions=None, groups=None,
                                  max_days: int = MAX_PLAN_DAYS) -> list[dict]:
    """処方内の複数薬（同包を含む）を1薬ごとに独立展開して返す。入力や保存状態は変更しない。"""
    return [expand_drug_schedule(line, instructions=instructions, lines=lines, groups=groups,
                                 position=line.get("position", idx), max_days=max_days)
            for idx, line in enumerate(lines, 1)]
