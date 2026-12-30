"use strict";

// Date-only values use the same UTC calendar as the prescription index.
const rxScheduleSpan = (start, end) => (dayOf(end) - dayOf(start)) / 864e5 + 1;
const rxScheduleCount = (n, max = 3650) => Number.isInteger(n) && n > 0 && n <= max;

function rxScheduleTimes(times, scope) {
  if (!times?.length) return scope;
  return scope.length ? times.filter(t => scope.includes(t)) : times;
}

const RX_SCHEDULE_RECHECK = "追加指示の対象を再確認してください";
const rxScheduleReason = (entry, reason) => rxInstructionLine(entry && "追加指示" + entry.number, reason);

// Resolve each source once for the timing table, group members and day detail.
// An unconfirmed instruction can flag its own dates, never supply a dosing day.
function rxSchedulePeriod(row, entry, timings) {
  const {line} = row, item = entry?.item || {}, value = item.value || {};
  const pattern = entry ? value.pattern : line.interval_days > 1 ? "interval" : "daily";
  const start = value.start_basis === "unknown" ? null : item.starts_on || line.started_on;
  const end = item.ends_on || line.ended_on;
  const period = {entry, pattern, timings, starts_on: rxDoseValidDay(start) ? start : null,
    ends_on: rxDoseValidDay(end) ? end : null};
  const reversed = period.starts_on && period.ends_on && start > end;
  // Explicit pairs were checked before projection. A line can supply a
  // conflicting bound for just one drug. Keep only the instruction's side
  // so every overlap check can still exclude dates beyond that bound.
  if (reversed) {
    if (!item.starts_on) period.starts_on = null;
    if (!item.ends_on) period.ends_on = null;
  }
  const invalid = check => ({...period, check});
  if (entry && (item._needsReconfirm || item.status !== "confirmed")) {
    const check = item._needsReconfirm ? "前回の指示を再確認してください" :
      item.status === "omitted" ? "記載なし。服用日程を確認" : RX_IX_STATES[item.status] || "日程が未確認です";
    return {...period, pending: true, check};
  }
  if (row.formConflict) return invalid(rxDirectionFormWarning(row.source));
  if (row.timingConflict || row.countConflict) {
    const field = row.countConflict ? "1日の回数" : "服用時点";
    return invalid(row.reason + (row.source ? "用法か" + field + "を直してください。" : "原本を確認してください。"));
  }
  // Typing clears the conflicting selection before the replacement has been chosen.
  if (row.source && line.direction?.form === "1" && !line.direction.code && !line.unreadable_direction) {
    return invalid("用法を候補から選んでください。");
  }
  if (entry && !Object.hasOwn(RX_IX_SCHED_PATTERNS, pattern)) return invalid("服用パターンを確認してください");
  if (reversed) return invalid("開始日と終了日を確認してください");
  if (start && !period.starts_on || value.start_basis === "specified_date" && !item.starts_on ||
      value.start_basis === "unknown" && item.starts_on) return invalid("開始日を確認してください");
  if (end && !period.ends_on) return invalid("終了日を確認してください");
  const {calendar_days: calendar, dose_days: count} = value;
  if (count != null && !rxScheduleCount(count)) return invalid("実服用日数を確認してください");
  if (calendar != null && (!rxScheduleCount(calendar) || start && end && rxScheduleSpan(start, end) !== calendar)) {
    return invalid(pattern === "specific_dates" ? "指定日と暦日数を確認" : "適用期間と暦日数を照合してください");
  }
  const issue = rxScheduleIntervalIssue(period, line);
  if (issue) return invalid(issue);
  if (pattern === "specific_dates") {
    const dates = value.dates;
    if (!Array.isArray(dates) || !rxScheduleCount(dates.length, 60) || new Set(dates).size !== dates.length ||
        dates.some(d => !rxDoseValidDay(d) || !rxDoseOnDay(period, d))) {
      return invalid("指定日の重複・件数・範囲を確認してください");
    }
    const ordered = [...dates].sort(), first = start || ordered[0], last = end || ordered.at(-1);
    if (calendar && rxScheduleSpan(first, last) > calendar) return invalid("指定日と暦日数を確認");
    if (count && count !== ordered.length) return invalid("候補日数と実服用日数が一致しません");
    return {...period, dates: ordered};
  }
  if (pattern === "daily" && value.start_basis === "unknown") return invalid("開始日を確認");
  // Only the timing table can use a daily line's days as a display bound.
  // The calendar never expands a course from dispensed days.
  if (!end && start) {
    const days = calendar ?? (pattern === "daily" && !row.reason && timings.length && line.days);
    if (rxScheduleCount(days)) {
      const until = shiftDay(start, days - 1);
      if (!rxDoseValidDay(until)) return invalid("日数が日付の範囲を超えています");
      period.ends_on = until;
      period.calculated = true;
      period.fromLineDays = !calendar;
    }
  }
  if (pattern === "daily" && count && start && period.ends_on && rxScheduleSpan(start, period.ends_on) !== count) {
    return invalid("候補日数と実服用日数が一致しません");
  }
  if (pattern === "daily" && timings.length && value.per_day != null) {
    const {times, doseNote} = rxDoseAllocation(entry, value, timings);
    if (!times.length) return invalid(doseNote);
  }
  return period;
}

function rxSchedulePeriods(row) {
  const slots = row.recordedSlots || [], periods = [];
  for (const entry of row.schedules) {
    const timings = rxScheduleTimes(entry.item.timings, slots);
    if (slots.length && !timings.length) continue;
    periods.push(rxSchedulePeriod(row, entry, timings));
  }
  // Gaps between confirmed courses are not ordinary doses. Only uncovered
  // times can use the line's own period, independently of the displayed column.
  const remaining = slots.filter(t => !periods.some(p => !p.pending && p.timings.includes(t)));
  if (remaining.length || !periods.length) periods.push(rxSchedulePeriod(row, null, remaining));
  return periods;
}

function rxScheduleIntervalIssue(period, line) {
  const {entry, pattern, starts_on: start} = period;
  const alternate = line.direction?.supplements?.some(s => s.kind === "3");
  if (alternate && line.interval_days != null && line.interval_days !== 2) return "隔日の補足と服用間隔を照合してください";
  const interval = alternate ? 2 : line.interval_days;
  if (entry && interval > 1 && (pattern !== "every_other_day" || interval !== 2 ||
      start && line.started_on && rxScheduleSpan(line.started_on, start) % 2 === 0)) {
    return alternate ? "隔日の補足と追加指示を照合してください" : "処方行の間隔と追加指示を照合してください";
  }
  return "";
}

function rxScheduleCourse(line, period, checks, checkSupplement) {
  const {entry, pattern, starts_on: start, timings} = period;
  const item = entry?.item || {}, value = item.value || {};
  const end = period.fromLineDays ? null : period.ends_on;
  const course = {entry, pattern, start, end, startSource: item.starts_on ? "適用開始" : "服用開始",
    endSource: item.ends_on ? "適用終了" : period.calculated ? "暦日数からの終了日" : "服用終了",
    timings, steps: [], days: [], reasons: []};
  const warn = reason => {if (!course.reasons.includes(reason)) course.reasons.push(reason);};
  const stop = reason => {warn(reason); return course;};
  if (period.check) return stop(period.check);
  if (line.unreadable_direction) return stop("用法を読み取れません");
  if (rxAsNeeded(line) || (line.direction ? line.direction.form !== "1" : line.line_kind !== "regular") ||
      pattern === "prn_conditional") return stop("定期内服の対象外です");
  if (!entry && !line.direction && line.usage_read !== "manual") return stop("用法の原文と間隔を確認してください");
  const {calendar_days: calendar, dose_days: count} = value;
  // The calendar has the original instructions, not the per-drug evaluation
  // of a supplement. Keep its dates and distinguish evidence from allocation.
  if (entry && (value.start_basis === "unknown" || checkSupplement)) {
    const reason = value.start_basis === "unknown" ? "起点不明" : "用法の補足あり";
    course.allocationCheck = reason + "。日別の回数と時点は原本で確認";
  }
  function allocate(rule, scope, pending) {
    const result = rxDoseAllocation(entry, rule, scope, pending);
    if (!course.allocationCheck) return result;
    // Keep the original scope for overlaps and pending instructions only.
    // A line's timing is never part of the recorded schedule text.
    const {times, quantity, doseNote, quantityWithheld} = result;
    const specified = rule.timings?.length || item.timings?.length;
    const recorded = rxInstructionLine(specified && rxTimings(times), quantity && rxInstructionDose(quantity));
    return {times, recorded, recordedQuantity: quantity, doseNote, quantityWithheld};
  }
  // A timing selects a dose or stage, never the recipient of a shared amount.
  // For one drug, an explicit single dose still applies to a subset of its times.
  function part(rule, step) {
    const applicable = rxScheduleTimes(rule.timings, timings);
    if (rule.timings?.length && !applicable.length) return {entry, step, kind: "excluded"};
    const {times, ...allocation} = allocate(rule, applicable);
    if (!times.length) {
      const reason = "服用時点を特定できません";
      // Only an unspecified step time is local. A conflicting count still blocks the course.
      if (step && !applicable.length) allocation.timingIssue = reason;
      else warn(reason);
    }
    const q = rule.quantity;
    if ((step || q) && (!q?.amount || !q.unit || !Object.hasOwn(RX_IX_BASES, q.basis) ||
        !["single", "day", "total"].includes(q.meaning))) warn("指示量と量の基準を確認してください");
    return {entry, step, kind: "dose", timings: times, ...allocation,
      usesLineTimes: !course.allocationCheck && !rule.timings?.length && !item.timings?.length && !!times.length};
  }
  const days = [];
  const add = (date, detail) => days.push({date, ...detail});
  const missing = !start ? "開始日が未定です" : "終了日または暦日数が必要です";
  if (period.dates) {
    const detail = part(value);
    for (const date of period.dates) add(date, detail);
  } else {
    const titration = pattern === "titration", alternating = pattern === "alternating";
    if (titration || alternating) {
      if (!Array.isArray(value.steps) || value.steps.length < 2 || value.steps.length > 20) {
        return stop("段階は2〜20件で確認してください");
      }
      for (const [i, step] of value.steps.entries()) {
        if (!rxKnownTimings(step.timings ?? [])) return stop("第" + (i + 1) + "段階の服用時点を確認してください");
        const detail = part(step, i + 1);
        const {starts_on: from, ends_on: to} = step;
        const dated = titration && rxDoseValidDay(from) && rxDoseValidDay(to) && from <= to &&
          (!start || from >= start) && (!course.end || to <= course.end) &&
          (step.days == null || step.days === rxScheduleSpan(from, to));
        if (titration && !dated) {
          const outside = calendar && course.end && (from > course.end || to > course.end);
          warn("第" + (i + 1) + "段階" + (outside ? "が暦日数に収まりません" : "の期間を特定できません"));
        }
        course.steps.push({...detail, from: dated ? from : null, to: dated ? to : null});
      }
      if (course.steps.every(s => s.kind === "excluded")) return stop("この薬に該当する段階は原本で確認してください");
    }
    if (titration) {
      course.steps.sort((a, b) => (a.from || "9999-12-31").localeCompare(b.from || "9999-12-31"));
      if (value.start_basis === "unknown") return stop("開始日が未定です");
    }
    const dated = course.steps.filter(s => s.from);
    const first = start || dated[0]?.from;
    const last = course.end || dated.map(s => s.to).sort().at(-1);
    if (titration && !dated.length) return course;
    if (!first || !last) return stop(missing);
    const span = rxScheduleSpan(first, last);
    if (!rxScheduleCount(span)) return stop("日別に表示できる期間は3650日までです");
    if (titration && calendar && span > calendar) return stop("段階の期間が暦日数に収まりません");
    const {on_days: on, off_days: off, phase, cycles, weekdays} = value;
    if (pattern === "cycle") {
      if (!["on", "off"].includes(phase)) return stop("服用・休薬のどちらから始めるか不明です");
      if (!rxScheduleCount(on, 365) || !rxScheduleCount(off, 365) ||
          cycles != null && (!rxScheduleCount(cycles, 365) || span > cycles * (on + off))) {
        return stop("服用・休薬の周期と期間を照合してください");
      }
    }
    if (pattern === "weekdays" && (!Array.isArray(weekdays) || !weekdays.length ||
        new Set(weekdays).size !== weekdays.length || weekdays.some(d => !Object.hasOwn(RX_IX_WEEKDAYS, d)))) {
      return stop("曜日を確認してください");
    }
    const interval = pattern === "every_other_day" ? 2 : pattern === "interval" ? line.interval_days : 1;
    if (!rxScheduleCount(interval, 31)) return stop("服用間隔を確認してください");
    const weekday = (dayOf(first).getUTCDay() + 6) % 7, codes = Object.keys(RX_IX_WEEKDAYS);
    const detail = course.steps.length ? null : part(value);
    // Keep the timing scope for overlaps even when it cannot label an off day.
    const offDay = kind => ({kind, entry, timings: detail.timings,
      hideLineTimes: !!course.allocationCheck && !item.timings?.length});
    for (let offset = 0; offset < span; offset++) {
      const date = shiftDay(first, offset);
      if (titration) {
        const steps = dated.filter(s => s.from <= date && date <= s.to);
        for (const step of steps) add(date, step);
        if (!steps.length) add(date, {kind: "gap", entry, timings: item.timings?.length ? timings : []});
      } else if (alternating) {
        add(date, course.steps[offset % course.steps.length]);
      } else if (pattern === "cycle" && (offset + (phase === "off" ? on : 0)) % (on + off) >= on) {
        add(date, offDay("rest"));
      } else if (offset % interval || pattern === "weekdays" && !weekdays.includes(codes[(weekday + offset) % 7])) {
        add(date, offDay("excluded"));
      } else add(date, detail);
    }
  }
  // dose_days describes the original instruction, including stages for other timings.
  const candidates = new Set(days.filter(d => d.kind === "dose" || d.step).map(d => d.date));
  if (pattern !== "daily" && !period.dates && count && candidates.size !== count) return stop("候補日数と実服用日数が一致しません");
  if (!candidates.size && pattern === "weekdays") return stop("適用期間に指定の曜日がありません");
  // Validate counts against the source first. A pending instruction can withhold
  // a timing on an existing date, but never supplies a date or a dose of its own.
  if (!checks.length) {
    course.days = days;
    return course;
  }
  for (const day of days) {
    const {date, step, kind} = day;
    const times = day.timings || [];
    const pending = checks.filter(c => rxDoseOnDay(c, date) &&
      (!times.length || !c.timings.length || times.some(t => c.timings.includes(t))));
    if (!pending.length || kind === "excluded" || kind === "gap") {
      course.days.push(day);
      continue;
    }
    for (const check of pending) {
      course.days.push({date, step, kind: "check", entry, check: check.entry, reason: check.check,
        timings: rxScheduleTimes(check.timings, times)});
    }
    const {times: remaining, ...allocation} = kind === "dose" ?
      allocate(step ? value.steps[step - 1] : value, times, pending) : {times: rxDoseRemaining(times, pending)};
    if (remaining.length) course.days.push({...day, ...allocation, timings: remaining});
  }
  return course;
}

// A row belongs to exactly one projection. Keep all explanations for the same
// day, including an explicit rest, a day outside a pattern and an undated gap.
function rxScheduleForRow(model, row, periods) {
  const {line, key} = row;
  if (model.index.byKey.get(key) !== row || !line.drug_name?.trim()) return null;
  periods ??= rxSchedulePeriods(row);
  const notes = line.direction?.supplements?.filter(s => ["1", "3", "5"].includes(s.kind)) || [];
  const interval = line.interval_days > 1;
  const checks = periods.filter(p => p.check && p.entry), applicable = periods.some(p => p.entry);
  const special = checks.some(p => p.pattern !== "prn_conditional") ||
    notes.some(s => s.kind === "5") && periods.some(p => p.entry && p.pattern === "daily") ||
    row.schedules.some(({item}) => !["daily", "prn_conditional"].includes(item.value?.pattern));
  if (!interval && !notes.some(s => s.kind !== "5") && !special && !row.recheckSchedule) return null;
  const reasons = new Set(), warn = reason => reasons.add(reason);
  // Another instruction may still expand this row. Keep the reason beside it.
  if (row.recheckSchedule) warn(RX_SCHEDULE_RECHECK);
  const courses = [];
  let uncovered;
  const preview = !model.rx.prescription_id && !model.rx.instruction_state && (model.rx.header || model.rx.rows);
  if (model.index.state === "unreadable" || model.index.state === "unavailable" && !preview) {
    warn("追加指示を確認できません");
  } else if (notes.length && !interval && !special) {
    warn(notes.some(s => s.kind === "3") ? "隔日の補足と服用間隔を照合してください" : "補足だけでは日程を特定できません");
  } else if (!applicable && row.schedules.length && !interval) {
    warn("この薬の服用時点は指示の対象外です");
  } else if (!applicable && row.staleSchedule) {
    warn(RX_SCHEDULE_RECHECK);
  } else {
    for (const period of periods) {
      if (!period.entry && notes.length && !interval) {
        uncovered = rxTimings(period.timings) + "の日程を補足だけでは特定できません";
        warn(uncovered);
      } else courses.push(rxScheduleCourse(line, period, checks, row.checkSupplement));
    }
  }
  // Check preparation for a recorded time outside a dated course. A pending
  // schedule or an unresolved interval cannot supply that scope.
  const lineCheck = uncovered && row.checkSupplement && !row.spaced && !row.recheckSchedule &&
    courses.some(c => c.allocationCheck && c.days.length) ? uncovered : null;
  const firstDate = course => course.start || course.days[0]?.date || course.end || "9999-12-31";
  courses.sort((a, b) => firstDate(a).localeCompare(firstDate(b)));
  const byDate = new Map();
  for (const {entry, reasons, steps, allocationCheck} of courses) {
    if (allocationCheck) warn(rxScheduleReason(entry, allocationCheck));
    for (const reason of reasons) warn(rxScheduleReason(entry, reason));
    for (const step of steps) if (step.timingIssue) warn(rxScheduleReason(entry, step.timingIssue));
  }
  const applies = day => day.kind === "dose" || day.kind === "rest";
  for (const course of courses) for (const day of course.days) {
    if (course.allocationCheck && day.kind === "rest") day.recorded = rxScheduleDayText(day);
    if (!byDate.has(day.date)) byDate.set(day.date, []);
    const other = byDate.get(day.date);
    if (applies(day) && other.some(d => applies(d) && (d.entry === day.entry || !d.timings?.length ||
        !day.timings?.length || d.timings.some(t => day.timings.includes(t))))) {
      warn("同じ日に指示が重なっています。合算せず原本を確認してください");
    }
    other.push(day);
  }
  // A check can follow a finished course, or fall in a gap. Keep it on
  // dates the row already displays, without creating a date or a new dose.
  for (const [date, items] of byDate) for (const check of checks) {
    if (!rxDoseOnDay(check, date)) continue;
    const shown = items.filter(day => day.check === check.entry);
    const timings = rxDoseRemaining(check.timings, shown);
    if (!shown.length || timings.length) {
      items.push({date, kind: "check", entry: check.entry, check: check.entry, timings, reason: check.check});
    }
  }
  const dates = [...byDate.keys()].sort();
  const active = dates.filter(date => byDate.get(date).some(d => d.kind === "dose"));
  const signature = date => byDate.get(date).map(d => [d.entry?.number, d.kind, d.step, d.check?.number].join("/")).join(",");
  const initial = dates.length && signature(dates[0]);
  const change = dates.find(date => byDate.get(date).some(d => d.kind !== "excluded" || d.step) && signature(date) !== initial);
  return {key, edition: model.index.edition, courses, lineCheck, byDate, dates, first: active[0], last: active.at(-1),
    next: active[1], change, reasons: [...reasons], fromCode: row.fromCode && courses.some(c => c.days.some(d => d.usesLineTimes)), notes};
}

function rxScheduleLabel(course, line) {
  const {entry, pattern, start, end, startSource, endSource} = course;
  const value = entry?.item.value || {};
  if (entry && (entry.item._needsReconfirm || entry.item.status !== "confirmed")) return "服用日程";
  const name = pattern === "interval" ? line.interval_days + "日ごと" : RX_IX_SCHED_PATTERNS[pattern] || "服用日程";
  const basis = {after_current_finish: "手元の薬が終了後", first_dose: "初回服用", unknown: "起点不明",
    specified_date: "指定日"}[value.start_basis];
  const timings = (entry ? entry.item.timings?.length : course.days.length) ? course.timings : null;
  const countLabel = course.steps.some(s => s.kind === "excluded") ? "指示上の服用日数 " : "実服用日数 ";
  return rxInstructionLine(name, rxTimings(timings),
    value.weekdays?.map(d => RX_IX_WEEKDAYS[d]).join("・"),
    value.on_days && value.off_days && value.on_days + "日服用／" + value.off_days + "日休薬",
    ({on: "服用から", off: "休薬から"})[value.phase], value.cycles && value.cycles + "周期",
    ({increase: "漸増", decrease: "漸減", custom: "個別に指定"})[value.direction], basis,
    start && startSource + " " + start, end && endSource + " " + end,
    value.calendar_days && "暦日数 " + value.calendar_days + "日", value.dose_days && countLabel + value.dose_days + "日");
}

function rxScheduleDayText(day, summary = false) {
  const times = day.hideLineTimes ? "" : rxTimings(day.timings), stage = day.step && "第" + day.step + "段階";
  if (day.kind === "check") return rxInstructionLine(stage, times || "時点未定", "期間要確認", day.reason);
  if (day.kind === "gap") return rxInstructionLine(times, "段階の指定なし");
  if (day.kind === "rest") return rxInstructionLine(times, "休薬");
  if (day.kind === "excluded") return rxInstructionLine(stage, times, "指定の対象外");
  if (day.recorded != null) return rxInstructionLine(stage, day.recorded && "指示の記載　" + day.recorded,
    day.doseNote || !summary && "回数・時点は要確認");
  return rxInstructionLine(stage, times || "時点未定",
    day.perDay && "1日" + day.perDay + "回", day.quantity && rxInstructionDose(day.quantity), day.doseNote);
}

// Only the open month has day controls. All controls are buttons so even inside
// the entry form a selection cannot become a form value, an edit or a submission.
function rxScheduleDetails(model, row, plan, jump) {
  const {byDate, dates, courses} = plan;
  const months = [...new Set(dates.map(date => date.slice(0, 7)))];
  const summary = el("summary", dates.length ? "日付と指示を見る" : "段階と指示を見る");
  const details = el("details", null, "rx-source-tasks rx-schedule-days", summary);
  bindDisclosureEscape(details);
  let page = 0, selected = null, hiddenSummary;
  const caption = el("strong", null, "", {"aria-live": "polite"});
  const days = el("div", null, "rx-schedule-list");
  const selection = el("div", null, "rx-schedule-selection", {role: "status"});
  const stages = el("div", null, "rx-view-switch", {role: "group", "aria-label": "指示の段階"});
  const previous = el("button", "前の月", "button", {type: "button", onclick: () => move(-1)});
  const next = el("button", "次の月", "button", {type: "button", onclick: () => move(1)});
  const nav = el("div", null, "rx-view-switch", el("div", null, "rx-page-tools", previous), caption,
    el("div", null, "rx-page-tools", next));
  const current = () => model.index.current() && details.open;
  const instruction = number => rxViewAction("追加指示" + number, jump, {number});
  function move(step) {
    if (!current() || !months[page + step]) return;
    page += step;
    renderMonth();
  }
  function choose(date, items, beside) {
    if (!current()) return;
    selected = date;
    if (hiddenSummary) hiddenSummary.hidden = false;
    hiddenSummary = beside?.firstElementChild;
    if (hiddenSummary) hiddenSummary.hidden = true;
    if (beside) beside.append(selection);
    else days.before(selection);
    selection.replaceChildren(el("strong", date ? "選択日 " + longDay(date) : "日付を特定できない段階"));
    for (const day of items) {
      const source = day.entry ? instruction(day.entry.number) : rxViewAction("処方行", jump, {row});
      const original = day.entry?.item.value;
      const context = day.kind !== "excluded" && day.step && original?.steps[day.step - 1];
      const amount = day.kind === "dose" && day.recorded == null && !day.step && !day.quantity && !day.doseNote &&
        rxDoseParts(row.line, model.rx, row.position).join(" ／ ");
      selection.append(el("div", null, day.check ? "hc-caution" : "", source, "　", el("span", rxInstructionLine(
        original && RX_IX_SCHED_PATTERNS[original.pattern], rxScheduleDayText(day),
        context?.starts_on, context?.ends_on && "〜" + context.ends_on, context?.days && context.days + "日間",
        amount && "処方行の記載　" + amount)), day.check && day.check !== day.entry ? ["　", instruction(day.check.number)] : null));
    }
    for (const button of days.querySelectorAll("button[aria-pressed]")) {
      button.setAttribute("aria-pressed", String(button.dataset.date === date));
    }
  }
  function renderMonth() {
    const month = months[page];
    caption.textContent = "表示月 " + month.replace("-", "年") + "月";
    previous.hidden = next.hidden = months.length === 1;
    previous.setAttribute("aria-disabled", String(!page));
    next.setAttribute("aria-disabled", String(page === months.length - 1));
    if (days.contains(selection)) days.before(selection);
    days.replaceChildren();
    for (const date of dates) {
      if (!date.startsWith(month)) continue;
      const items = byDate.get(date), label = dayOf(date);
      const brief = el("div", null, "", ...items.map(item =>
        el("div", rxScheduleDayText(item), item.check ? "hc-caution" : "")));
      const description = el("div", null, "", brief);
      const button = el("button", label.getUTCDate() + "日（" + WEEKDAYS[label.getUTCDay()] + "）", "text-button",
        {type: "button", "data-date": date, "aria-label": longDay(date), "aria-pressed": String(selected === date),
          onclick: () => choose(date, items, description)});
      days.append(el("div", null, "rx-pack-member", el("div", null, "rx-view-switch", button), description));
    }
  }
  details.ontoggle = () => {
    if (!current() || details.children.length > 1) return;
    for (const course of courses) for (const step of course.steps) {
      if (step.kind === "excluded") continue;
      const label = (courses.length > 1 ? "追加指示" + course.entry.number + " " : "") + "第" + step.step + "段階";
      stages.append(el("button", label, "text-button", {type: "button", onclick: () => {
        if (!current()) return;
        const date = course.days.find(day => day.step === step.step)?.date;
        if (date) {
          page = months.indexOf(date.slice(0, 7));
          renderMonth();
        }
        choose(date, date ? byDate.get(date) : [step]);
      }}));
    }
    if (stages.children.length) details.append(stages);
    if (months.length) {details.append(nav); renderMonth();}
    details.append(selection, days);
  };
  return details;
}

function rxViewSchedule(body, model, jump, schedules) {
  const confirmed = !model.rx.rows && model.rx.period_confirmed_at;
  const section = el("section", null, "rx-schedule-view",
    el("h4", "日ごとの指示", "", el("span", confirmed ? "服用期間 確定済み" : "参照用")));
  for (const row of model.rows) {
    const plan = rxScheduleForRow(model, row, schedules?.get(row));
    if (!plan) continue;
    const source = el("div", null, "", rxViewDrug(row, jump)), content = el("div");
    for (const course of plan.courses) {
      const number = course.entry?.number;
      source.append(el("div", null, "", number ? [rxViewAction("追加指示" + number, jump, {number}), "　"] : null,
        el("span", rxScheduleLabel(course, row.line), "rx-schedule-condition")));
    }
    if (plan.notes.length) source.append(el("div", plan.notes.map(rxSupplementText).join("　")));
    const show = (label, date) => {
      if (date) content.append(el("div", rxInstructionLine(label, date,
        plan.byDate.get(date).map(day => rxScheduleDayText(day, true)).filter(Boolean).join(" ／ "))));
    };
    show("最初の指定", plan.first);
    if (plan.next !== plan.change) show("次の指定", plan.next);
    if (plan.change !== plan.first) show("最初の切替", plan.change);
    if (plan.fromCode) content.append(el("span", "用法コードの時点", "hc-quiet"));
    for (const reason of plan.reasons) content.append(el("div", reason, "hc-caution"));
    if (plan.dates.length || plan.courses.some(c => c.steps.some(s => s.kind !== "excluded"))) {
      content.append(rxScheduleDetails(model, row, plan, jump));
    }
    section.append(el("div", null, "rx-pack-member", source, content));
  }
  if (section.children.length > 1) body.append(section);
}
