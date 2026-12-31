"use strict";
// 薬の年表（#1425）: one row per drug, its dosing periods as bars, read from hc/pharmacy/drug-timeline.
// The server decides every date, lane, gap and change; this screen only places them by ratio and names them.
// A gap is "処方の記録が無い期間" — never a stop: a missing entry or another pharmacy reads the same.
// [count, unit, label]: day-count spans sit beside the month spans; the month default is unchanged (#1814).
const DT_SPANS = [[7, "day", "7日"], [14, "day", "14日"], [28, "day", "28日"], [6, "month", "6か月"], [12, "month", "1年"], [24, "month", "2年"]];
const DT_POINT = {prn: "頓", topical: "外", injection: "注", other: "他"};
const DT_UNKNOWN = {
  unreadable: "用法を読めないため、終わりの日を計算できません",
  spacing: "間隔のある用法で終了日が未入力のため、終わりの日を計算できません",
  no_days: "日数が未入力のため、終わりの日を計算できません",
  schedule_uncertain: "服用スケジュールから期間を特定できません",
  schedule_unconfirmed: "服用スケジュールが未確定です",
  out_of_range: "日付が扱える範囲を超えるため、終わりの日を計算できません",
  end_before_start: "終了日が交付日より前のため、期間を描けません",
};
// The timeline, next prescription and route candidates use the same schedule evidence.
const RX_SCHEDULE_DERIVATION = {
  schedule_end: "服用スケジュールの終了日", schedule_specific_dates: "最後の指定日",
  schedule_titration_end: "漸増・漸減の最終段階の終了日", schedule_calendar_days: "服用開始日と暦日数から計算",
};
const DT_DERIVATION = {...RX_SCHEDULE_DERIVATION, entered_end: "入力された終了日", started_days: "服用開始日と日数から計算",
  issue_day_substituted: "開始日が未入力のため、交付日から数えた目安"};
const DT_COMPARE_COLUMNS = 6;
const DT_NEAR_VISIT_DAYS = 14;
Object.assign(HC_ERRORS, {
  drug_already_linked: "この2つの薬はすでに同じ行に結ばれています。年表を更新してください。",
  already_cancelled: "すでに取り消されています。最新の記録を確認してください。",
  cause_already_linked: "この記録はすでにこの処方のきっかけとして結ばれています。年表を更新してください。",
});
// What the context row lays over the bars: visits with their purpose, inquiries with their kind and whether the
// result is confirmed, dispensing changes with their reason. Each is named in words, never by colour alone.
const DT_RESOLVED = new Set(["reflected", "partial", "rejected"]);
const dtPurposeLabel = code => hc.meta?.purpose_labels?.[code] || hc.meta?.visit_purposes?.[code] || code;
// The main (first) purpose by its short name, the label before its explanation in brackets; a visit with only a
// note is named by its note.
const dtPurposeShort = (purposes, note) => purposes?.length ? dtPurposeLabel(purposes[0]).split("（")[0] : note || "目的は未記入";
const dtVisitKind = status => status === "cancelled" ? "取り消した訪問" : status === "done" ? "実施した訪問" : "予定の訪問";
const dtSentOn = inquiry => (inquiry.sent_at || "").slice(0, 10);
function dtInquiryWords(inquiry) {
  const state = inquiry.status === "withdrawn" ? "取り消した記録" :
    DT_RESOLVED.has(inquiry.status) ? `結果確定（${INQUIRY_STATE[inquiry.status]}）` :
    inquiry.answered_at ? "回答あり・結果は未確定" : "結果は未確定";
  return [INQUIRY_KIND[inquiry.kind] || "照会", state, inquiry.target_drug].filter(Boolean).join("・");
}
// More inquiries than one read returns: those after ``through`` are not read, and that day may be partly read.
const dtInquiriesCut = through => `照会・提案が多いため、${longDay(through)}の途中までを示しています。残りは「提案・照会」の一覧で確かめてください。`;
const dtInquiriesReach = (through, day) => !through || day < through;
const dtPrepWords = change => `調剤方法の変更・${change.text}・理由 ${change.reason}`;

// Inclusive calendar-day count, shared with the symptom plot through pharmacy_time_axis.
const dtDays = axisDayCount;
const dtMonthEnd = date => monthDates(date).end;
function dtWindow(end, months) {
  return {from: monthDates(end, 1 - months).start, to: end};
}
// The anchor of a day-count window: the chosen day when there is one, else today inside the
// shown range, else the shown end. The window and the chosen day are never the same thing:
// moving the period does not move the choice, and a choice outside the window stays a choice.
function dtAnchor(state) {
  if (state.day && isDayValue(state.day)) return state.day;
  const today = siteToday();
  if (state.win && state.win.from <= today && today <= state.win.to) return today;
  return state.win ? state.win.to : state.end;
}
// The window one span describes, month-anchored at end or day-anchored at the anchor.
function dtSpanWindow(state, unit, count, end) {
  return unit === "month" ? dtWindow(end, count) : axisDayWindow(dtAnchor(state), count);
}
// The collections with their own dates, cut to the window when a wider read is reused:
// items and gaps overlap it, visits and the rest fall inside it. Nothing is recomputed here;
// the server's rows, lanes and comparisons are carried as they are, only out-of-range entries drop.
function dtTrimData(data, win) {
  const cut = JSON.parse(JSON.stringify(data));
  for (const row of cut.rows) {
    // Mirror the server's extraction: a course issued inside the window belongs to it even when its
    // intake starts after it, and a one-day mark is inside only on its own day, never open-ended.
    row.items = row.items.filter(item => axisInside(win, item.start || item.issued_on,
        item.end || (item.mark === "point" ? item.start || item.issued_on : null)) ||
      win.from <= item.issued_on && item.issued_on <= win.to ||
      (item.start_unknown && item.issued_on <= win.to && (!item.recorded_end || item.recorded_end >= win.from)));
    row.gaps = (row.gaps || []).filter(gap => gap.from <= win.to && gap.to >= win.from);
  }
  // Visits, inquiries, dispensing changes and causes are read with their own margin around the
  // window because the change candidates need them; dropping them here would unlist those candidates.
  return cut;
}
const dtSpanText = (start, end) => end && end !== start ? `${dayLabel(start)}〜${dayLabel(end)}` : dayLabel(start);
// With no known start, item.start only positions the mark. A recorded end cannot turn it into a course.
const dtUnknownStart = (item, date = dayLabel) => ["服用開始日不明",
  item.recorded_end && `記録上の終了日 ${date(item.recorded_end)}`,
  item.reason === "schedule_unconfirmed" && DT_UNKNOWN[item.reason]].filter(Boolean).join("・");
const dtIssueMark = item => `交付日 ${dayLabel(item.issued_on)}・${dtUnknownStart(item)}`;
const dtUnknownReason = item => DT_UNKNOWN[item.reason] || "終わりの日を計算できません";
// The outer bounds are still used for overlaps and forecasts. Only recorded dates and dated steps
// are dosing marks. An alternating sequence or a number of days does not locate a step on the calendar.
const dtVaries = item => item.schedules?.some(s => s.status === "confirmed" && s.pattern && s.pattern !== "daily" &&
  (item.mark !== "point" || s.pattern === "prn_conditional"));
function dtDoseNote(s) {
  const fields = [s.quantity_unknown && "用量", s.per_day_unknown && "回数"].filter(Boolean);
  return fields.length ? "この薬の" + fields.join("・") + "は原本で確認" : "";
}
const dtScheduleDose = s => rxInstructionLine(rxTimings(s.timings), s.quantity && rxInstructionDose(s.quantity),
  s.per_day && "1日" + s.per_day + "回", dtDoseNote(s));
// Format before omitting inapplicable steps: the visible numbers must match the original prescription.
function dtScheduleSteps(s) {
  const labels = rxInstructionSchedule(s).slice(1);
  return s.steps.flatMap((step, i) => step.not_applicable ? [] :
    [{...step, label: rxInstructionLine(labels[i], dtDoseNote(step))}]);
}
const dtDailyText = daily => rxInstructionLine("毎日", dtScheduleDose(daily), dtSpanText(daily.start, daily.end));
function dtScheduleText(item) {
  if (!dtVaries(item)) return "";
  const lines = [];
  for (const s of item.schedules) {
    if (s.status !== "confirmed") continue;
    // Keep the prescribed number of days distinct from a record of doses actually taken.
    const {dose_days, ...value} = s;
    const projected = s.steps?.some(step => step.not_applicable || step.quantity_unknown || step.per_day_unknown);
    if (projected) delete value.steps;
    const shared = s.steps?.some(step => step.not_applicable) && (s.starts_on || s.ends_on || s.calendar_days);
    if (shared) delete value.calendar_days;
    const period = shared ? {} : {starts_on: s.starts_on, ends_on: s.ends_on};
    lines.push(rxInstructionSummary({kind: "schedule", status: s.status, ...period, timings: s.timings, value}, {}));
    if (shared) lines.push(rxInstructionLine(s.starts_on && "全段階の適用開始 " + s.starts_on,
      s.ends_on && "全段階の適用終了 " + s.ends_on, s.calendar_days && "全段階の暦日数 " + s.calendar_days + "日"));
    const note = dtDoseNote(s);
    if (note) lines.push(note);
    if (projected) {
      const visible = dtScheduleSteps(s);
      if (visible.length) lines.push(...visible.map(step => step.label));
      else lines.push("この薬に該当する段階は原本で確認");
    }
    if (dose_days) lines.push(`指示上の服用日数 ${dose_days}日`);
  }
  for (const daily of item.daily_periods || []) {
    // A start basis or timing alone does not tell the reader when the daily course ends.
    const printed = item.schedules.some(s => s.pattern === "daily" && s.starts_on === daily.start &&
      s.ends_on === daily.end && daily.timings.every(t => s.timings?.includes(t)));
    if (!printed) lines.push(rxInstructionLine("毎日分の期間", rxTimings(daily.timings), dtSpanText(daily.start, daily.end)));
  }
  return lines.join("\n");
}
// The outer course still controls gaps and comparison. For a later issue mark the
// server places its lane by the first applicable timing, which can start later.
const dtWindowCourse = (view, item) => item.display_start > view.to && view.from <= item.issued_on && item.issued_on <= view.to ?
  {...item, start: item.display_start} : item;
function dtDisplayItems(view, item) {
  item = dtWindowCourse(view, item);
  if (item.mark !== "period" || !dtVaries(item) || dtLater(view, item)) return [item];
  const ranges = [], references = [];
  const add = (start, end, text) => {
    if (start && end && item.start <= start && start <= end && end <= item.end) ranges.push({start, end, text});
  };
  const addInstruction = (s, step = {}) => {
    // All limits apply. In particular, a partial step cannot extend the instruction
    // to the end of a different timing on the same line.
    const start = [item.start, s.starts_on, s.bounds?.start, step.starts_on].filter(Boolean).sort().at(-1);
    const end = [item.end, s.ends_on, s.bounds?.end, step.ends_on].filter(Boolean).sort()[0];
    if (start > end || start > view.to || end < view.from) return;
    // Only a complete recorded step inside those limits establishes a dosing span.
    if (step.starts_on === start && step.ends_on === end) {
      add(start, end, rxInstructionLine(!step.timings?.length && rxTimings(s.timings), step.label));
      return;
    }
    const instructionOnly = step.timings?.length ? {...s, timings: step.timings} : s;
    references.push({...item, start, end, instructionOnly});
  };
  for (const s of item.schedules) {
    if (s.status !== "confirmed" || s.pattern === "daily") continue;
    const before = ranges.length;
    if (s.pattern === "specific_dates" && s.dates?.length) {
      for (const day of s.dates) add(day, day, rxInstructionLine("指定日 " + dayLabel(day), dtScheduleDose(s)));
      if (ranges.length > before) continue;
    } else if (s.steps?.length) {
      const visible = dtScheduleSteps(s);
      if (!visible.length) continue;
      if (s.pattern === "titration") {
        // A one-sided date limits that step's reference. It cannot complete a dosing
        // span, nor should a dated sibling extend that reference into a gap.
        let needsReference = false;
        for (const step of visible) {
          if (step.starts_on || step.ends_on) addInstruction(s, step);
          else needsReference = true;
        }
        if (!needsReference) continue;
      }
    }
    // A second timing can remain unresolved even on a day with a recorded dose.
    addInstruction(s);
  }
  for (const daily of item.daily_periods || []) add(daily.start, daily.end, dtDailyText(daily));
  // Overlapping timings share a press target on the line's lane. Keep their own labels and bounds
  // for the day list. Adjacent steps remain separately reachable, including after clipping.
  const bars = [];
  for (const part of ranges.sort((a, b) => a.start.localeCompare(b.start))) {
    if (!axisInside(view, part.start, part.end)) continue;
    const prior = bars.at(-1);
    if (prior && part.start <= prior.end) {
      if (part.end > prior.end) prior.end = part.end;
      prior.parts.push(part);
    } else bars.push({...item, start: part.start, end: part.end, parts: [part]});
  }
  // Keep each reference in the day list. Reuse an existing press target if the reference
  // starts on a visible mark of this same prescription line, including at a clipped edge.
  const firstDay = part => part.start < view.from ? view.from : part.start;
  for (const ref of references) {
    const day = firstDay(ref);
    ref.anchor = bars.find(b => b.instructionOnly ? firstDay(b) === day : b.start <= day && day <= b.end);
    bars.push(ref);
  }
  return bars;
}
const dtPartText = (item, day) => item.parts?.filter(p => !day || (p.start <= day && day <= p.end))
  .map(p => p.text).join("、");
const dtScheduled = item => dtVaries(item) || item.start_unknown || item.reason === "schedule_uncertain" || item.reason === "schedule_unconfirmed" ||
  (item.mark === "period" && item.schedules?.some(s => s.status !== "none" && s.status !== "not_applicable"));
function dtCourseText(item, printed = false) {
  const plan = dtScheduleText(item);
  const withPlan = text => plan ? text + "\n" + plan : text;
  if (item.start_unknown) return withPlan(printed ? dtIssueMark(item) : dtUnknownStart(item));
  if (item.mark === "unknown") return dtScheduled(item) ? withPlan(`開始 ${dayLabel(item.start)}・${dtUnknownReason(item)}`) :
    `${dayLabel(item.start)}〜終わり不明`;
  if (item.mark === "point") return withPlan(`処方日 ${dayLabel(item.start)}`);
  if (plan) return plan + (item.temporary || item.confirmed ? "" : "\n服用期間は未確定");
  const span = dtSpanText(item.start, item.end);
  return dtScheduled(item) ? `服用期間 ${span}${item.temporary || item.confirmed ? "" : "（未確定）"}` : span;
}
function dtPeriodDetail(item) {
  if (item.parts) return dtSpanText(item.start, item.end);
  if (item.instructionOnly) {
    const {timings, pattern} = item.instructionOnly;
    return rxInstructionLine(rxTimings(timings), RX_IX_SCHED_PATTERNS[pattern],
      `指示の適用期間 ${dtSpanText(item.start, item.end)}・服用日は原本で確認`);
  }
  if (item.mark === "period" && dtVaries(item)) return `指示の適用開始 ${longDay(item.start)}`;
  if (item.start_unknown) return dtUnknownStart(item, longDay);
  if (item.mark === "point") return `処方日 ${longDay(item.start)}（期間を数えない薬）`;
  if (item.mark === "unknown") return `開始 ${longDay(item.start)}・${dtUnknownReason(item)}`;
  const how = DT_DERIVATION[item.derivation];
  return dtSpanText(item.start, item.end) + (how ? `（${how}）` : "");
}
// Place a span on the axis as two ratios; the stylesheet turns them into a position (no inline style text: CSP).
function dtPlace(node, view, start, end) {
  const {first, last} = axisClipRange(view, start, end);
  const ratios = axisRatios(view, first, last);
  node.style.setProperty("--from", String(ratios.from));
  node.style.setProperty("--span", String(ratios.span));
  node.dataset.from = first;
  node.dataset.to = last;
}
function dtLine(view, item) {
  const rx = view.byId.get(item.prescription_id);
  return {rx, line: rx?.lines.find(line => line.position === item.position)};
}
// A line the server could not read says so, in the prescription detail's words, rather than its stored text.
const dtUsage = line => line.unreadable_direction ? "用法を読み取れません" : line.usage;
function dtSource(rx) {
  return [rx?.institution || "医療機関の登録なし", rx?.department].filter(Boolean).join(" ・ ");
}
// Every mark carries its whole meaning in words, so colour and shape are never the only cue.
function dtMarkWords(item) {
  const words = [];
  if (item.temporary) words.push("臨時");
  if (item.mark === "point") words.push("期間を数えない薬");
  if (item.mark === "unknown" && !item.start_unknown) words.push(dtUnknownReason(item));
  if (item.start_substituted) words.push("交付日から数えた目安");
  if (item.mark === "period" && !item.temporary && !item.confirmed) words.push("服用期間は未確定");
  if (item.changes?.length) words.push("変更");
  if (item.added) words.push("この処方元で新しく出た薬");
  if (item.switched_from) words.push("切替");
  return words;
}
function dtItemName(view, row, item) {
  const {rx, line} = dtLine(view, item);
  const when = item.parts ? dtPartText(item) : item.start_unknown ? dtIssueMark(item) :
    item.mark === "period" && dtVaries(item) ? dtPeriodDetail(item) :
    item.mark === "period" ? `服用期間 ${dtSpanText(item.start, item.end)}` :
    item.mark === "point" ? `処方日 ${dayLabel(item.start)}` : `開始 ${dayLabel(item.start)}`;
  const dose = line && !dtVaries(item) ? rxDose(line) : "";
  const later = dtLater(view, item) ? `交付日 ${dayLabel(item.issued_on)}・この期間の後に${dtVaries(item) ? "指示を適用" : "服用開始"}` : "";
  return [item.drug_name || row.name, when, later, dose, `処方元 ${dtSource(rx)}`, ...dtMarkWords(item)].filter(Boolean).join("、");
}
// A mark is two elements: the fill drawn with its true width (days), and, on screen, a press target of at least
// 2.75rem over its start, so a 7-day course stays 7 days wide however narrow the screen is.
// A course or gap of a few days is narrower than a fill's padding and border on a narrow screen (3px a day at 375px)
// and on paper: it drops both, so the fill is never drawn wider than its days.
const DT_SHORT_DAYS = 3;
function dtMark(view, fill, start, end, lane, name, show) {
  dtPlace(fill, view, start, end);
  if (/\bdt-(period|gap)\b/.test(fill.className) && dtDays(fill.dataset.from, fill.dataset.to) <= DT_SHORT_DAYS) {
    fill.className += " dt-short";
  }
  fill.style.setProperty("--lane", String(lane));
  if (view.printing) return [fill];
  fill.setAttribute("aria-hidden", "true");
  const hit = el("button", null, "dt-mark dt-hit");
  hit.type = "button";
  hit.tabIndex = -1;
  hit.setAttribute("aria-label", name);
  hit.dataset.start = start;
  hit.dataset.lane = String(lane);
  dtPlace(hit, view, start, end);
  hit.style.setProperty("--lane", String(lane));
  hit.fill = fill;
  hit.showDetail = () => show(hit);
  hit.onclick = () => hit.showDetail();
  return [fill, hit];
}
// The drug a line names, spelled as the server's drug_key: a coded drug by its code, an uncoded one by its name.
const dtKey = line => line.drug_code ? `code:${line.code_system || ""}:${line.drug_code}` : `name:${(line.drug_name || "").trim()}`;
// A course issued in the window that starts after it is marked on its issue day, saying when it starts.
const dtLater = (view, item) => !item.start_unknown && item.start > view.to;
function dtBar(view, row, item) {
  const {line} = dtLine(view, item);
  if (dtLater(view, item)) {
    const fill = el("span", `${item.drug_name && item.drug_name !== row.name ? item.drug_name + " " : ""}→${dayLabel(item.start)}開始`,
      "dt-fill dt-bar dt-point dt-later");
    return dtMark(view, fill, item.issued_on, null, item.lane || 0, dtItemName(view, row, item), hit => view.showDetail(row, item, hit));
  }
  const period = item.mark === "period" && !item.instructionOnly;
  const kind = period ? "dt-period" : item.mark === "point" ? "dt-point" : "dt-unknown";
  const text = [];
  // A joined row carries several drugs: each bar names its own when it is not the row's name (on paper too).
  if (item.drug_name && item.drug_name !== row.name) text.push(item.drug_name);
  if (item.changes?.length) text.push("◆変更");
  if (item.switched_from) text.push("⇄切替");
  if (item.temporary) text.push("臨時");
  if (item.mark === "period" && !item.temporary && !item.confirmed) text.push("未確定");
  if (item.instructionOnly) text.unshift("指");
  else if (item.parts) text.push(dtPartText(item));
  else if (item.start_unknown) text.unshift("交");
  else if (item.mark === "point") text.push(DT_POINT[item.line_kind] || "他");
  else if (item.mark === "unknown") text.push("終わり不明");
  else if (line) text.push(rxDose(line) || "用量の記載なし");
  const fill = el("span", text.join(" "), ["dt-fill", "dt-bar", kind, item.start_substituted && "dt-estimated",
    item.temporary && "dt-temporary", item.changes?.length && "dt-changed"].filter(Boolean).join(" "));
  return dtMark(view, fill, item.start, period ? item.end : null, item.lane || 0,
    dtItemName(view, row, item), hit => view.showDetail(row, item, hit));
}
// A clipped bar cannot identify its drug. Keep separate courses separate, even for the same drug.
function dtRuns(view, row) {
  const joined = row.members?.length > 1 || row.items.some(item => item.drug_name && item.drug_name !== row.name);
  const items = row.items.map(item => dtWindowCourse(view, item))
    .filter(item => joined || dtLater(view, item) || item.mark === "unknown" || dtScheduled(item));
  const drawn = item => dtLater(view, item) ? item.issued_on : item.start;
  return items.sort((a, b) => drawn(a) < drawn(b) ? -1 : drawn(a) > drawn(b) ? 1 : 0).map(item => {
    const name = joined ? `${item.drug_name || row.name} ` : "";
    const start = dtLater(view, item) ? `${dayLabel(item.issued_on)}交付・開始予定 ` : "";
    return `${name}${start}${dtCourseText(item, true)}`;
  });
}
const dtGapLabel = gap => `処方の記録が無い期間 ${dtSpanText(gap.from, gap.to)}（${gap.days}日間）${gap.estimated ? "・交付日から数えた目安を含む" : ""}`;
function dtGap(view, row, gap) {
  const label = dtGapLabel(gap);
  const fill = el("span", "記録なし", "dt-fill dt-gap");
  return dtMark(view, fill, gap.from, gap.to, 0, `${row.name}、${label}`, hit => view.showGap(row, gap, label, hit));
}
// A press target never reaches over the next mark of its lane: its least width (2.75rem) is capped at the room up
// to that mark's start. Where marks are so close that the room is under 44px, the day list opens the same detail.
function dtRoom(view, hits) {
  const total = dtDays(view.from, view.to);
  const at = hit => (dtDays(view.from, hit.dataset.from) - 1) / total * 100;
  const lanes = new Map();
  for (const hit of hits) {
    if (!lanes.has(hit.dataset.lane)) lanes.set(hit.dataset.lane, []);
    lanes.get(hit.dataset.lane).push(hit);
  }
  for (const lane of lanes.values()) {
    lane.sort((a, b) => a.dataset.from < b.dataset.from ? -1 : a.dataset.from > b.dataset.from ? 1 : 0);
    lane.forEach((hit, index) => {
      if (index + 1 < lane.length) hit.style.setProperty("--room", String(at(lane[index + 1]) - at(hit)));
    });
  }
}
// Absences shade every track (decoration only) and are named once in the context row.
function dtBands(view, track, {named = false} = {}) {
  for (const absence of view.data.absences) {
    const name = ABSENCE_KINDS[absence.kind] || absence.kind;
    const band = el("span", named ? `${name} ${dtSpanText(absence.started_on, absence.ended_on || view.to)}` : null, "dt-absence");
    if (!named) band.setAttribute("aria-hidden", "true");
    dtPlace(band, view, absence.started_on, absence.ended_on || view.to);
    track.append(band);
  }
  const today = view.data.today;
  if (today >= view.from && today <= view.to) {
    const line = el("span", null, "dt-today");
    line.setAttribute("aria-hidden", "true");
    dtPlace(line, view, today, today);
    track.append(line);
  }
}
// The context marks are short; each is read aloud whole, and the list under the timeline names them in full.
function dtContextMark(view, track, day, text, kind, name) {
  if (!day || day < view.from || day > view.to) return;
  const mark = el("span", text, ["dt-visit", kind].filter(Boolean).join(" "));
  mark.setAttribute("role", "img");
  mark.setAttribute("aria-label", name);
  dtPlace(mark, view, day, day);
  track.append(mark);
}
function dtVisits(view, track) {
  for (const visit of view.data.visits) {
    const done = visit.status === "done";
    dtContextMark(view, track, visit.visit_date, done ? "訪" : "予", done && "dt-visit-done",
      `${dtVisitKind(visit.status)} ${dayLabel(visit.visit_date)}・${dtPurposeShort(visit.purposes, visit.purpose_note)}`);
  }
  for (const inquiry of view.data.inquiries || []) {
    dtContextMark(view, track, dtSentOn(inquiry), inquiry.kind === "proposal" ? "提" : "照", "dt-inquiry",
      `${dayLabel(dtSentOn(inquiry))} ${dtInquiryWords(inquiry)}`);
  }
  for (const change of view.data.prep_changes || []) {
    dtContextMark(view, track, change.date, "調", "dt-prep", `${dayLabel(change.date)} ${dtPrepWords(change)}`);
  }
}
// Every visit, inquiry and dispensing change drawn above, in date order and in words, on screen and on paper.
function dtEventEntries(view) {
  const {data} = view;
  const inside = day => day && day >= view.from && day <= view.to;
  return [
    ...data.visits.filter(visit => inside(visit.visit_date))
      .map(visit => [visit.visit_date, 0, `${dtVisitKind(visit.status)}・目的 ${visitPurposeText(visit)}`]),
    ...(data.inquiries || []).filter(inquiry => inside(dtSentOn(inquiry)))
      .map(inquiry => [dtSentOn(inquiry), 1, dtInquiryWords(inquiry)]),
    ...(data.prep_changes || []).filter(change => inside(change.date)).map(change => [change.date, 2, dtPrepWords(change)]),
  ].sort((a, b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] - b[1]);
}
// The lines of the list and the notes under it, as words: drawn by dtEvents and counted by dtPrintHeight alike.
const dtEventLines = view => dtEventEntries(view).map(([day, , text]) => `${longDay(day)}　${text}`);
const dtCauseLines = view => (view.data.causes || []).map(cause => {
  const rx = view.byId.get(cause.prescription_id);
  return `${rx ? longDay(rx.issued_on) + "の処方" : "処方"} ← ${dtCauseName(view, cause)}（結んだ人 ${cause.created_by_name || "不明"}）`;
});
function dtEventNotes(view, listed) {
  const {data} = view;
  const notes = [];
  if (!listed && !data.prep_unreadable && dtInquiriesReach(data.inquiries_through, view.to)) {
    notes.push(el("p", "この期間に訪問・照会・調剤方法の変更の記録は見つかりません。", "hc-quiet"));
  }
  if (data.inquiries_through) notes.push(el("p", dtInquiriesCut(data.inquiries_through), "hc-quiet"));
  if (data.prep_state === "more") notes.push(el("p", "調剤方法の変更は表示期間内の新しいものから100件までを示しています。それより前は処方ごとに確かめてください。", "hc-quiet"));
  if (data.prep_unreadable) notes.push(rxPrepWarning(data.prep_unreadable));
  return notes;
}
function dtEvents(view) {
  const events = dtEventLines(view), causes = dtCauseLines(view);
  const box = el("section", null, "dt-events");
  box.append(el(view.printing ? "h2" : "h4", "訪問・照会・調剤方法の変更"));
  if (events.length) box.append(el("ul", null, "", events.map(text => el("li", text))));
  box.append(...dtEventNotes(view, events.length > 0));
  if (causes.length) {
    box.append(el(view.printing ? "h2" : "h4", "変化のきっかけ（薬剤師が結んだもの）"));
    box.append(el("ul", null, "", causes.map(text => el("li", text))));
  }
  return box;
}
function dtCauseName(view, cause) {
  if (cause.kind === "visit") {
    return `${dtVisitKind(cause.visit_status)} ${longDay(cause.visit_date)}・${dtPurposeShort(cause.visit_purposes, cause.visit_purpose_note)}`;
  }
  const inquiry = (view.data.inquiries || []).find(row => row.inquiry_id === cause.inquiry_id);
  return inquiry ? `${longDay(dtSentOn(inquiry))} ${dtInquiryWords(inquiry)}` : "照会・提案の記録";
}
function dtMonths(view) {
  const axis = el("div", null, "dt-track dt-months");
  for (let month = monthDates(view.from); month.start <= view.to; month = monthDates(month.start, 1)) {
    const day = dayOf(month.start);
    const tick = el("span", `${day.getUTCFullYear()}年${day.getUTCMonth() + 1}月`, "dt-month");
    dtPlace(tick, view, month.start, month.end);
    axis.append(tick);
  }
  return axis;
}
// Arrow keys move inside the grid; one mark at a time is in the tab order (roving tabindex).
function dtKeys(grid) {
  const markRows = () => [...grid.querySelectorAll(".dt-row")].map(row => [...row.querySelectorAll(".dt-mark")]
    .sort((a, b) => a.dataset.start < b.dataset.start ? -1 : a.dataset.start > b.dataset.start ? 1 : 0)).filter(row => row.length);
  const move = target => {
    if (!target) return;
    for (const mark of grid.querySelectorAll(".dt-mark")) mark.tabIndex = mark === target ? 0 : -1;
    target.focus();
    target.scrollIntoView({block: "nearest", inline: "nearest"});
  };
  grid.addEventListener("keydown", event => {
    const all = markRows();
    const at = all.findIndex(row => row.includes(event.target));
    if (at < 0) return;
    const row = all[at], index = row.indexOf(event.target);
    const near = other => other && other.reduce((best, mark) =>
      Math.abs(dtDays(mark.dataset.start, event.target.dataset.start)) < Math.abs(dtDays(best.dataset.start, event.target.dataset.start)) ? mark : best);
    const next = {ArrowLeft: row[index - 1], ArrowRight: row[index + 1], Home: row[0], End: row[row.length - 1],
      ArrowUp: near(all[at - 1]), ArrowDown: near(all[at + 1])}[event.key];
    if (event.key in {ArrowLeft: 1, ArrowRight: 1, Home: 1, End: 1, ArrowUp: 1, ArrowDown: 1}) {
      event.preventDefault();
      move(next);
    }
  });
  const first = markRows()[0]?.[0];
  if (first) first.tabIndex = 0;
  return move;
}
function dtGrid(view) {
  const {data} = view;
  const scroll = el("div", null, "dt-scroll");
  if (!view.printing) {
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "薬の年表（横に送れます）");
  }
  const table = el("table", null, "dt-grid");
  table.style.setProperty("--days", String(dtDays(view.from, view.to)));
  const head = el("thead"), headRow = el("tr");
  const corner = el("th", "薬"); corner.scope = "col";
  const axis = el("th"); axis.scope = "col"; axis.setAttribute("aria-label", "期間");
  axis.append(dtMonths(view));
  headRow.append(corner, axis); head.append(headRow);
  const body = el("tbody");
  const context = el("tr", null, "dt-context"), contextHead = el("th", "不在・訪問・照会・調剤"); contextHead.scope = "row";
  const contextTrack = el("div", null, "dt-track");
  dtBands(view, contextTrack, {named: true});
  dtVisits(view, contextTrack);
  const contextCell = el("td"); contextCell.append(contextTrack);
  context.append(contextHead, contextCell);
  body.append(context);
  view.bars = new Map();
  for (const row of data.rows) {
    const tr = el("tr", null, "dt-row"), name = el("th", row.name, "dt-name");
    name.scope = "row";
    name.memberKeys = row.members || [row.key];
    if (view.printing) name.append(...dtRuns(view, row).map(text => el("div", text, "dt-print-drug")));
    const track = el("div", null, "dt-track");
    track.style.setProperty("--lanes", String(row.lanes || 1));
    dtBands(view, track);
    const hits = [];
    const bars = row.items.flatMap(item => dtDisplayItems(view, item));
    view.bars.set(row, bars);
    // Each mark's press target is kept by what it shows, so the day list can open the same detail.
    for (const [part, made] of [...row.gaps.map(gap => [gap, dtGap(view, row, gap)]),
      ...bars.filter(item => !item.anchor).map(item => [item, dtBar(view, row, item)])]) {
      track.append(...made);
      if (made[1]) {hits.push(made[1]); view.hits?.set(part, made[1]);}
    }
    dtRoom(view, hits);
    const cell = el("td"); cell.append(track);
    tr.append(name, cell);
    body.append(tr);
  }
  table.append(head, body);
  scroll.append(table);
  if (!view.printing) view.move = dtKeys(table);
  if (data.today >= view.from && data.today <= view.to) {
    scroll.dataset.todayRatio = String((dtDays(view.from, data.today) - 1) / dtDays(view.from, view.to));
  }
  return scroll;
}
function dtChangeReasons(view, item, version, owner) {
  const panel = rxChangeReasons(view.patientId, item.prescription_id, version, item.position);
  return rxChartReference(panel, view.patientId, view.current, view.card || owner);
}
function dtDetail(view) {
  const box = el("section", null, "dt-detail");
  box.setAttribute("aria-label", "選んだ印の詳細");
  box.tabIndex = -1;
  box.append(el("p", "棒や印を選ぶと、ここに用量・用法・処方元・期間の根拠を表示します。", "hc-quiet"));
  let origin = null;
  box.addEventListener("keydown", event => {
    if (event.key === "Escape" && !event.isComposing && !hasEditors(box) && origin?.isConnected) {event.preventDefault(); view.move(origin);}
  });
  const show = (title, rows, actions = []) => {
    const list = el("dl", null, "kv");
    for (const [label, value] of rows) if (value) list.append(el("dt", label), el("dd", value));
    box.replaceChildren(el("h4", title), list, ...actions);
    box.focus();
  };
  view.showDetail = (row, item, bar) => {
    if (hasEditors(box)) return leaveEditors(box, () => view.showDetail(row, item, bar), {current: view.current});
    origin = bar;
    view.move(bar);
    const {rx, line} = dtLine(view, item);
    const compared = item.comparison === "unreadable" ? "用法を読めない行があるため、前回の処方と比べられません。" :
      item.changes == null ? rxComparisonLabel(null, item.comparison) :
      item.added ? ["前回の同じ処方元の処方にはない薬です。", ...item.changes].join("\n") :
      item.changes.length ? item.changes.join("\n") : "この明細の用量・用法・調剤方法に、同じ処方元の前回の処方との違いはありません。";
    const open = el("button", "この処方を開く", "text-button");
    open.type = "button";
    open.onclick = () => openRegisterSearchHit({source: "prescriptions", patient_id: view.patientId,
      prescription_id: item.prescription_id}, "prescriptions");
    show(item.drug_name || row.name, [
      ["切替", item.switched_from ? `${item.switched_from.name} から切り替え（同じ薬の続きとして結んだ薬）` : ""],
      [item.parts ? "選んだ日付" : "期間", dtPeriodDetail(item)],
      ["追加指示", dtScheduleText(item)],
      ["区分", item.temporary ? "臨時" : ""],
      ["服用期間の確定", item.mark !== "period" || item.temporary ? "" : item.confirmed ? "確定済み" : "未確定"],
      ["開始日", item.start_substituted ? "未入力のため、交付日を開始日の目安にしています" : ""],
      [dtVaries(item) ? "処方行の用量" : "用量", line ? rxDose(line) : ""],
      ["用法", line ? dtUsage(line) || "" : ""], ["日数・回数", line ? rxLineCount(line) : ""],
      ["処方", rx ? `交付日 ${longDay(rx.issued_on)} ・ ${dtSource(rx)}` : ""],
      ["前回との違い", compared],
      ["処方全体の変更", rx?.course_changes?.join("\n")],
      ["調剤方法の変更の理由", (view.data.prep_changes || []).filter(change => change.prescription_id === item.prescription_id)
        .map(change => `${change.text}（理由 ${change.reason}）`).join("\n")],
      ["変化のきっかけ", (view.data.causes || []).filter(cause => cause.prescription_id === item.prescription_id)
        .map(cause => dtCauseName(view, cause)).join("\n")],
    ], [open, ...dtLinkAction(view, row, item)]);
    if (rx?.version) box.append(dtChangeReasons(view, item, rx.version, box));
  };
  view.showGap = (row, gap, label, mark) => {
    if (hasEditors(box)) return leaveEditors(box, () => view.showGap(row, gap, label, mark), {current: view.current});
    origin = mark;
    view.move(mark);
    show(row.name, [["期間", label],
      ["読み方", "この間の処方は記録にありません。入力されていない処方や、ほかの薬局での受け取りも同じように見えます。"]]);
  };
  return box;
}
// The drugs whose bars cover one chosen day, from the data already read; nothing is judged or stored.
function dtOnDay(view) {
  const box = el("div", null, "dt-day");
  const input = el("input", null, "", {type: "date", min: view.from, max: view.to});
  if (view.chosenDay) input.value = view.chosenDay;
  const label = el("label", "日付を選ぶ", "field");
  label.append(input);
  const out = el("div", null, "dt-day-list");
  out.setAttribute("aria-live", "polite");
  const update = () => {
    const day = input.value;
    view.onChooseDay?.(day);
    if (!day) {out.replaceChildren(); return;}
    const covered = [], pointed = [], open = [], undated = [], uncertain = [], empty = [], issued = [];
    // The day's confirmed doses by slot (#1817): only the expansion's own points, never a substituted start.
    const timed = new Map();
    // Each entry opens the detail its mark opens, so a mark too close to press is reached here as well.
    const entry = (text, part, show) => {
      const hit = view.hits?.get(part.anchor || part);
      if (!hit) return text;
      const go = el("button", text, "text-button");
      go.type = "button";
      go.onclick = () => show(hit);
      return go;
    };
    for (const row of view.data.rows) {
      for (const item of view.bars.get(row)) {
        const {line} = dtLine(view, item);
        const name = item.drug_name || row.name;
        const text = name + (line ? "　" + (rxDose(line) || "") : "");
        const opens = hit => view.showDetail(row, item, hit);
        // Keep undated prescriptions separate from coverage, and stop listing them after a recorded end.
        if (item.start_unknown) {
          if (item.issued_on <= day && (!item.recorded_end || day <= item.recorded_end)) {
            undated.push(entry(`${text}（${dtIssueMark(item)}）`, item, opens));
          }
        } else if (dtLater(view, item)) {
          if (item.issued_on === day) issued.push(entry(`${dtVaries(item) ? name : text}（開始は${longDay(item.start)}）`, item, opens));
        } else if (item.mark === "period" && item.start <= day && item.end >= day) {
          // A dosing day of the expansion is a confirmed plan at its slots; any other day inside the
          // period is range inclusion only, so an alternate day's rest is never read as a dose.
          const doses = !item.start_substituted && item.day_points?.[day]?.filter(([, kind]) => kind === "dose").map(([timing]) => timing);
          if (doses?.length) {
            for (const timing of doses) {
              if (!timed.has(timing)) timed.set(timing, []);
              timed.get(timing).push(entry(`${text}（${dtSpanText(item.start, item.end)}）`, item, opens));
            }
          } else if (item.instructionOnly) uncertain.push(entry(`${name}（${dtPeriodDetail(item)}）`, item, opens));
          else if (item.parts) covered.push(entry(`${name}　${dtPartText(item, day)}`, item, opens));
          else covered.push(entry(`${text}（${dtSpanText(item.start, item.end)}）`, item, opens));
        } else if (item.mark === "point" && item.start === day) pointed.push(entry(text, item, opens));
        else if (item.mark === "unknown" && item.start <= day) open.push(entry(`${text}（開始 ${dayLabel(item.start)}）`, item, opens));
      }
      for (const gap of row.gaps) {
        if (gap.from <= day && gap.to >= day) empty.push(entry(`${row.name}　${dtGapLabel(gap)}`, gap, hit => view.showGap(row, gap, dtGapLabel(gap), hit)));
      }
    }
    const list = (title, items) => items.length ? [el("h4", title), el("ul", null, "", items.map(text => typeof text === "string" ? el("li", text) : el("li", null, "", text)))] : [];
    const events = [
      ...view.data.visits.filter(visit => visit.visit_date === day).map(visit => `${dtVisitKind(visit.status)}・目的 ${visitPurposeText(visit)}`),
      ...(view.data.inquiries || []).filter(inquiry => dtSentOn(inquiry) === day).map(dtInquiryWords),
      ...(view.data.prep_changes || []).filter(change => change.date === day).map(dtPrepWords),
      ...(dtInquiriesReach(view.data.inquiries_through, day) ? [] : [dtInquiriesCut(view.data.inquiries_through)])];
    const timedSections = [...timed.keys()].sort((a, b) => {
      const order = ["waking", "morning", "noon", "evening", "bedtime"];
      return (order.indexOf(a) + 1 || order.length + 1) - (order.indexOf(b) + 1 || order.length + 1);
    }).flatMap(timing => list(`${RX_TIMINGS[timing] || timing}の服用の予定`, timed.get(timing)));
    out.replaceChildren(el("p", `${longDay(day)}`, "dt-day-head"),
      ...timedSections,
      ...(covered.length ? list("服用期間がかかる薬", covered) : timedSections.length ? [] : [el("p", "この日に服用期間がかかる薬の記録は見つかりません。", "hc-quiet")]),
      ...list("期間を数えない薬（この日に処方）", pointed),
      ...list("終わりの日を計算できない薬", open),
      ...list("服用期間を特定できない薬", undated),
      ...list("服用日を特定できない薬", uncertain),
      ...list("この日に交付し、表示期間の後に服用を始める薬", issued),
      ...list("処方の記録が無い期間", empty),
      ...list("この日の訪問・照会・調剤方法の変更", events));
  };
  input.onchange = update;
  box.append(label, out);
  // A choice made before a period move or a span change is drawn again with the window.
  if (input.value) update();
  return box;
}
const DT_LEGEND = [["実線の棒", "服用期間。中は用量"], ["点線の棒", "開始日が未入力（交付日から数えた目安）"],
    ["未確定", "薬剤師が服用期間をまだ確定していない処方"],
    ["臨時", "臨時の処方"], ["頓・外・注・他", "期間を数えない薬（処方日に置く）"], ["終わり不明", "終わりの日を計算できない処方"],
    ["交", "服用開始日が不明な処方の交付日"], ["指", "指示の適用開始。服用日は原本で確認"],
    ["◆変更", "同じ処方元の前回から用量・用法・調剤方法が変わった"],
    ["⇄切替", "同じ薬の続きとして結んだ別の薬に切り替わった"], ["記録なし（破線）", "処方の記録が無い期間"],
    ["斜線の帯", "入院・外泊・短期入所・休止"], ["訪・予", "実施した訪問・予定の訪問（目的は一覧に。未入力は「目的は未記入」）"],
    ["照・提", "疑義照会・処方提案を伝えた日（結果が確定したかは一覧に）"], ["調", "調剤方法が変わった日（理由は一覧に）"]];
function dtLegendList() {
  const list = el("dl", null, "kv dt-legend");
  for (const [mark, meaning] of DT_LEGEND) list.append(el("dt", mark), el("dd", meaning));
  return list;
}
function dtLegend() {
  const box = el("details", null, "dt-legend-box");
  box.append(el("summary", "印の説明"), dtLegendList());
  return box;
}
// The sheet is drawn only from what the print write returned, after its output record was stored.
// A4 landscape with 10mm margins gives 718px. Reserve 20 for the title, 16 for the patient header,
// 24 for two notes, 15 for the month header, 45 for context, 32 for two headings and 8 for rounding.
// The 9em name cell also holds 5px of padding and border (see homecare.css).
const DT_PRINT_SPACE = 558, DT_PRINT_LANE = 14, DT_PRINT_LINE = 12, DT_PRINT_NAME_CHARS = 8, DT_PRINT_LIST_CHARS = 48,
  DT_PRINT_NOTE_CHARS = 100, DT_PRINT_TERM_CHARS = 5, DT_PRINT_MEANING_CHARS = 20, DT_PRINT_HEADING = 16;
// Allow two thirds of an em for date digits and separators. Count even Latin letters at full width.
const dtTextLines = (text, per) => (text || "").split("\n").reduce((total, line) =>
  total + Math.max(1, Math.ceil([...line].reduce((sum, ch) => sum + (/[0-9/()]/.test(ch) ? 2 : 3), 0) / (3 * per))), 0);
function dtPrintHeight(view) {
  const lines = (texts, per) => texts.reduce((sum, text) => sum + dtTextLines(text, per), 0);
  const rows = view.data.rows.reduce((sum, row) => sum + Math.max((row.lanes || 1) * DT_PRINT_LANE,
    lines([row.name, ...dtRuns(view, row)], DT_PRINT_NAME_CHARS) * DT_PRINT_LINE) + 3, 0);
  let legend = 0;
  for (let at = 0; at < DT_LEGEND.length; at += 4) {
    legend += Math.max(...DT_LEGEND.slice(at, at + 4).map(([mark, meaning]) =>
      Math.max(dtTextLines(mark, DT_PRINT_TERM_CHARS), dtTextLines(meaning, DT_PRINT_MEANING_CHARS))));
  }
  const events = dtEventLines(view), causes = dtCauseLines(view);
  const listed = Math.ceil(lines(events, DT_PRINT_LIST_CHARS) / 2) + Math.ceil(lines(causes, DT_PRINT_LIST_CHARS) / 2)
    + lines(dtEventNotes(view, events.length > 0).map(note => note.textContent), DT_PRINT_NOTE_CHARS);
  const extraHeader = (dtTextLines(view.patientName, 30) - 1) * DT_PRINT_LINE;
  return extraHeader + rows + (legend + listed) * DT_PRINT_LINE + (causes.length ? DT_PRINT_HEADING : 0);
}
function dtPrintSheet(answer, patientId) {
  const data = answer.timeline;
  const view = {patientId, patientName: answer.patient_name, printing: true, from: data.from, to: data.to, data,
    byId: new Map(data.prescriptions.map(rx => [rx.prescription_id, rx]))};
  const sheet = el("div", null, "dt-print");
  sheet.append(el("h1", "薬の年表"), el("dl", null, "kv dt-print-head", [
    el("dt", "患者"), el("dd", answer.patient_name), el("dt", "期間"), el("dd", `${longDay(data.from)}〜${longDay(data.to)}`),
    el("dt", "作成日"), el("dd", longDay(answer.printed_on))]));
  if (dtPrintHeight(view) > DT_PRINT_SPACE) sheet.append(el("p", "薬や記録が多いため2枚以上になる場合があります。薬の名前は省きません。", "hc-note"));
  sheet.append(...dtNotes(view));
  if (data.rows.length) sheet.append(dtGrid(view));
  else sheet.append(el("p", "この期間に処方の記録は見つかりません。"));
  sheet.append(el("h2", "印の説明"), dtLegendList(), dtEvents(view));
  return sheet;
}
// 変化のあった回: prescriptions with a change, a newly seen drug, a switch or a joined cause, newest first. Under each,
// the causes a pharmacist joined, then the visits and inquiries within 14 days as candidates. Nearness is not a
// cause: a candidate becomes one only when a pharmacist picks it and confirms.
// The change units both the change list and the day list navigate by: one per prescription that changed,
// was newly seen, switched or carries a joined cause, newest first. Identity is the prescription's edition:
// the same change is one unit however many records show it, and distinct changes on the same day stay distinct.
function dtChangeUnits(view) {
  const causes = view.data.causes || [];
  const byRx = new Map();
  for (const rx of view.data.prescriptions) if (rx.course_changes?.length) byRx.set(rx.prescription_id, []);
  for (const row of view.data.rows) for (const item of row.items) {
    if (!(item.changes?.length || item.added || item.switched_from)) continue;
    if (!byRx.has(item.prescription_id)) byRx.set(item.prescription_id, []);
    byRx.get(item.prescription_id).push([row, item]);
  }
  // A prescription with a joined cause stays listed, so the cause can be read and removed whatever changed since.
  for (const cause of causes) if (!byRx.has(cause.prescription_id)) byRx.set(cause.prescription_id, []);
  const order = [...byRx.keys()].map(id => view.byId.get(id)).filter(Boolean)
    .sort((a, b) => a.issued_on < b.issued_on ? 1 : a.issued_on > b.issued_on ? -1 : b.prescription_id - a.prescription_id);
  return order.map(rx => ({rx, items: byRx.get(rx.prescription_id) || []}));
}
// The press target a bar's mark was drawn with, so the change list opens the same detail the timeline opens.
function dtHitOf(view, item) {
  if (!view.hits) return null;
  return view.hits.get(item) || view.hits.get(item.anchor) || null;
}
function dtChanges(view) {
  const box = el("div", null, "dt-changes");
  const causes = view.data.causes || [];
  const units = dtChangeUnits(view);
  if (!units.length) {
    box.append(el("p", "この期間に、前回と用量・用法・調剤方法が変わった処方の記録は見つかりません。", "hc-quiet"));
    return box;
  }
  if (!dtCanLink()) box.append(el("p", "きっかけを結ぶ・外す操作は、薬剤師が常駐ログインして行います。", "hc-quiet"));
  // Move through the changes one at a time. The buttons stop at both ends instead of wrapping,
  // and are not drawn at all when there is nothing to move between.
  const entries = [];
  let at = 0, drawNav = null;
  const nav = el("div", null, "dt-change-nav");
  if (units.length > 1) {
    const place = el("span", "", "dt-change-place", {"aria-live": "polite"});
    const back = el("button", "前の変化へ", "text-button"), next = el("button", "次の変化へ", "text-button");
    back.type = next.type = "button";
    const draw = () => {
      place.textContent = `${at + 1} / ${entries.length} 件目の変化`;
      back.disabled = at <= 0;
      next.disabled = at >= entries.length - 1;
    };
    const move = step => {
      at = Math.min(entries.length - 1, Math.max(0, at + step));
      draw();
      const target = entries[at];
      if (target) {
        target.scrollIntoView({block: "nearest", inline: "nearest"});
        target.focus({preventScroll: true});
      }
    };
    back.onclick = () => move(-1);
    next.onclick = () => move(1);
    nav.append(back, place, next);
    box.append(nav);
    drawNav = draw;
  }
  for (const {rx, items: changed} of units) {
    const entry = el("article", null, "dt-change");
    entry.tabIndex = -1;
    entry.setAttribute("aria-label", `${longDay(rx.issued_on)}の変化`);
    entries.push(entry);
    entry.append(el("h4", `${longDay(rx.issued_on)} ・ ${dtSource(rx)}`));
    if (changed.length || rx.course_changes?.length) {
      const list = el("ul");
      for (const text of rx.course_changes || []) list.append(el("li", text));
      // A current group reaches every member. List it once under the first member.
      const said = new Set();
      for (const [row, item] of changed) {
        const fresh = (item.changes || []).filter(text => !said.has(text));
        fresh.forEach(text => said.add(text));
        const what = item.added ? ["この処方元で新しく出た薬", ...fresh] : fresh;
        if (item.switched_from && !item.changes?.length) what.push(`${item.switched_from.name} から ${item.drug_name} へ切り替え`);
        if (what.length) {
          const change = el("li", `${item.drug_name || row.name}：${what.join("、")}`);
          // The same destination the timeline mark and the day list open: the item's detail in place.
          const hit = dtHitOf(view, item);
          if (hit && !view.printing) {
            const jump = el("button", "年表のこの場所を表示", "text-button");
            jump.type = "button";
            jump.onclick = () => {view.revealTimeline?.(); hit.showDetail();};
            change.append(" ", jump);
          }
          if (rx.version) change.append(dtChangeReasons(view, item, rx.version, box));
          list.append(change);
        }
      }
      entry.append(list);
    } else entry.append(el("p", "この期間の年表では、前回からの違いは見つかりません。", "hc-quiet"));
    const joined = causes.filter(cause => cause.prescription_id === rx.prescription_id);
    entry.append(el("p", "きっかけ", "dt-near-head"));
    if (!joined.length) entry.append(el("p", "きっかけとして結んだ訪問・照会はありません。", "hc-quiet"));
    for (const cause of joined) entry.append(dtCauseEntry(view, cause));
    const near = day => day && Math.abs(dtDays(rx.issued_on, day) - 1) <= DT_NEAR_VISIT_DAYS;
    const visits = view.data.visits.filter(visit => near(visit.visit_date) && !joined.some(c => c.visit_id === visit.visit_id))
      .sort((a, b) => a.visit_date < b.visit_date ? -1 : a.visit_date > b.visit_date ? 1 : a.visit_id - b.visit_id);
    const asked = dtNearInquiries(view.data.inquiries, near, joined);
    // The timeline's own read stopped before this change's last near day: say so, and read that span on its own.
    const cut = !dtInquiriesReach(view.data.inquiries_through, shiftDay(rx.issued_on, DT_NEAR_VISIT_DAYS));
    entry.append(el("p", "近い日の訪問・照会（選んで結ぶまでは、きっかけになりません）", "dt-near-head"));
    if (!visits.length && !asked.length && !cut) {
      entry.append(el("p", `前後${DT_NEAR_VISIT_DAYS}日に訪問・照会の記録は見つかりません。`, "hc-quiet"));
    }
    for (const visit of visits) {
      const name = `${dtVisitKind(visit.status)} ${longDay(visit.visit_date)}・${dtPurposeShort(visit.purposes, visit.purpose_note)}`;
      const go = el("button", `${dayLabel(visit.visit_date)} ${VISIT_STATUS[visit.status]}の訪問を開く`, "text-button");
      go.type = "button";
      go.onclick = () => dtOpenVisit(view, visit.visit_id, visit.visit_date);
      entry.append(el("div", null, "dt-candidate", el("p", name), go,
        ...dtCauseJoin(view, rx, {visit_id: visit.visit_id, expected_target_version: visit.version}, name)));
    }
    const listed = el("div", null, "dt-near-inquiries");
    listed.append(...asked.map(inquiry => dtInquiryCandidate(view, rx, inquiry)));
    entry.append(listed);
    if (cut) entry.append(dtReadNearInquiries(view, rx, near, joined, listed));
    const open = el("button", "この処方を開く", "text-button");
    open.type = "button";
    open.onclick = () => openRegisterSearchHit({source: "prescriptions", patient_id: view.patientId,
      prescription_id: rx.prescription_id}, "prescriptions");
    entry.append(open);
    box.append(entry);
  }
  // Show the starting position once every entry is in place.
  drawNav?.();
  return box;
}
// The inquiries a change may be read with: within its near days, communicated, not joined to it already.
const dtNearInquiries = (inquiries, near, joined) => (inquiries || []).filter(inquiry => near(dtSentOn(inquiry))
  && inquiry.status !== "withdrawn" && !joined.some(c => c.inquiry_id === inquiry.inquiry_id));
function dtInquiryCandidate(view, rx, inquiry) {
  const name = `${longDay(dtSentOn(inquiry))} ${dtInquiryWords(inquiry)}`;
  const slot = el("div");
  return el("div", null, "dt-candidate", el("p", name), dtOpenInquiry(view, inquiry, slot),
    ...dtCauseJoin(view, rx, {inquiry_id: inquiry.inquiry_id, expected_target_version: inquiry.version}, name), slot);
}
// Reads this change's near inquiries on their own and lists them in place of the partial ones.
function dtReadNearInquiries(view, rx, near, joined, listed) {
  const day = rx.issued_on;
  const box = el("div", null, "dt-near-more");
  const note = el("p", `照会・提案が多いため、この回の前後${DT_NEAR_VISIT_DAYS}日の照会・提案は読み切れていません。`, "hc-quiet");
  const go = el("button", `この回の前後${DT_NEAR_VISIT_DAYS}日の照会・提案を読む`, "text-button");
  const status = el("div", null, "", {"aria-live": "polite"});
  // Only this prescription's candidate list will be replaced. Keep its original read button and cut notice.
  const defer = () => {
    const reason = view.held() ? "先に薬の年表の表示を更新してください。" :
      hasEditors(listed) ? "未保存の入力があるため、候補の更新を保留しました。入力を保存するか破棄してから、もう一度読み込んでください。" : "";
    if (reason) status.replaceChildren(el("p", reason));
    return !!reason;
  };
  go.type = "button";
  go.onclick = () => dtBusy(go, async () => {
    const valid = view.nearGuard();
    const current = () => valid() && go.isConnected && listed.isConnected && rx.issued_on === day;
    if (!current()) return;
    if (status.contains(document.activeElement)) go.focus({preventScroll: true});
    if (defer()) return;
    status.replaceChildren();
    try {
      const answer = await view.read("hc/pharmacy/drug-timeline.inquiries", {patient: view.patientId, day});
      if (!current()) return;
      if (answer?.day !== day) throw new Error("処方の交付日を照合できませんでした。");
      if (!Array.isArray(answer.inquiries) || answer.inquiries.some(inquiry => inquiry?.patient_id !== view.patientId)) {
        throw new Error("患者と照会を照合できませんでした。");
      }
      const found = dtNearInquiries(answer.inquiries, near, joined);
      if (defer()) return;
      const moveFocus = document.activeElement === go || listed.contains(document.activeElement);
      listed.replaceChildren(...found.map(inquiry => dtInquiryCandidate(view, rx, inquiry)));
      note.textContent = answer.inquiries_through ? dtInquiriesCut(answer.inquiries_through)
        : found.length ? `前後${DT_NEAR_VISIT_DAYS}日の照会・提案をすべて読みました。` : `前後${DT_NEAR_VISIT_DAYS}日にほかに結べる照会・提案はありません。`;
      go.remove();
      if (moveFocus) (answer.inquiries_through ? note : listed.querySelector("button") || note).focus();
    } catch (error) {
      if (!current() || view.held()) return;
      status.replaceChildren(readProblem("照会・提案を読み込めませんでした。", error, () => go.onclick()));
    }
  });
  note.tabIndex = -1;
  box.append(note, go, status);
  return box;
}
function dtOpenVisit(view, visitId, date) {
  setScreen("patients", {patient: view.patientId, tab: "visits", section: {visit: visitId, date}});
}
// An inquiry opens in place, as the inquiry list shows it, with its own actions.
function dtOpenInquiry(view, inquiry, slot) {
  const go = el("button", `${INQUIRY_KIND[inquiry.kind] || "照会"}を開く`, "text-button", {"aria-expanded": "false"});
  go.type = "button";
  go.onclick = () => {
    if (slot.firstChild) return leaveEditors(slot, () => {
      slot.replaceChildren();
      go.setAttribute("aria-expanded", "false");
    }, {closing: true, current: view.current});
    const shown = inquiryEntry(inquiry, () => view.reload());
    shown.open = true;
    slot.replaceChildren(shown);
    go.setAttribute("aria-expanded", "true");
    shown.querySelector("summary")?.focus();
  };
  return go;
}
// A joined cause: what it is, who joined it and when, how to open it and, for a pharmacist, how to remove it.
function dtCauseEntry(view, cause) {
  const name = dtCauseName(view, cause);
  const item = el("div", null, "dt-candidate dt-cause");
  item.append(el("p", `${name}（結んだ人 ${cause.created_by_name || "不明"}・${postTime(cause.created_at)}）`));
  if (cause.prescription_version == null) item.append(el("small", "当時の版未記録", "hc-quiet"));
  else item.append(el("small", "関連付け時　処方第" + cause.prescription_version + "版・根拠第" + cause.target_version + "版", "hc-quiet"));
  if (cause.kind === "visit") {
    const go = el("button", "訪問を開く", "text-button", {"aria-label": `${name} を開く`});
    go.type = "button";
    go.onclick = () => dtOpenVisit(view, cause.visit_id, cause.visit_date);
    item.append(go);
  } else {
    const inquiry = (view.data.inquiries || []).find(row => row.inquiry_id === cause.inquiry_id);
    const slot = el("div");
    if (inquiry) item.append(dtOpenInquiry(view, inquiry, slot), slot);
  }
  if (!dtCanLink()) return item;
  const problem = el("div");
  const remove = el("button", "外す", "text-button", {"aria-label": `${name} をきっかけから外す`});
  remove.type = "button";
  remove.onclick = () => dtBusy(remove, async () => {
    const accepted = await reviewAction({title: "きっかけから外しますか？", fields: [rxPatient(view.patientId), ["きっかけ", name]],
      description: "外すと、この処方のきっかけとして示さなくなります。結んだ人と日時、外した人と日時は記録に残ります。", accept: "外す"});
    if (!accepted || !view.current()) return;
    problem.replaceChildren();
    try {
      await hcPost("pharmacy/change-cause.remove", {id: cause.cause_id, expected_version: cause.version}, {quiet: true});
      if (view.current()) view.reload();
    } catch (error) {
      if (!view.current()) return;
      const text = error.code === "already_cancelled" ? "このきっかけはすでに外されています。年表を更新してください。" : error.message;
      problem.replaceChildren(el("p", text, "state-note", {role: "alert"}));
    }
  });
  item.append(remove, problem);
  return item;
}
// Join one candidate as the cause, with the versions on screen: a record changed since is refused, not joined unseen.
function dtCauseJoin(view, rx, target, name) {
  if (!dtCanLink()) return [];
  const button = el("button", "きっかけとして結ぶ", "text-button", {"aria-label": `${name} をこの処方のきっかけとして結ぶ`});
  const problem = el("div");
  button.type = "button";
  button.onclick = () => dtBusy(button, async () => {
    const accepted = await reviewAction({title: "きっかけとして結びますか？",
      fields: [rxPatient(view.patientId), ["処方", `${longDay(rx.issued_on)} ・ ${dtSource(rx)}`], ["きっかけ", name]],
      description: "結ぶと、この処方の変化のきっかけとして年表と印刷に示します。近い日にあるだけでは結ばれません。外すこともでき、結んだ人と日時は記録に残ります。",
      accept: "結ぶ"});
    if (!accepted || !view.current()) return;
    problem.replaceChildren();
    try {
      await hcPost("pharmacy/change-cause.create", {prescription_id: rx.prescription_id,
        expected_prescription_version: rx.version, ...target}, {quiet: true});
      if (view.current()) view.reload();
    } catch (error) {
      if (!view.current()) return;
      const text = error.code === "version_conflict" ? "確かめた後に、処方か結ぶ記録が変わりました。年表を更新してから、もう一度確かめてください。" : error.message;
      problem.replaceChildren(el("p", text, "state-note", {role: "alert"}));
    }
  });
  return [button, problem];
}
// 回ごとに比べる: prescriptions as columns (newest six), drugs as rows; a missing cell says so in words.
function dtCompare(view) {
  const box = el("div", null, "dt-compare");
  // A course drawn in the window is a column even when it was issued before it (a December prescription
  // starting in January); comparison partners that draw nothing here are not.
  const drawn = new Set(view.data.rows.flatMap(row => row.items.map(item => item.prescription_id)));
  const all = view.data.prescriptions.filter(rx => drawn.has(rx.prescription_id))
    .sort((a, b) => a.issued_on < b.issued_on ? -1 : a.issued_on > b.issued_on ? 1 : a.prescription_id - b.prescription_id);
  let end = all.length;
  const draw = () => {
    const columns = all.slice(Math.max(0, end - DT_COMPARE_COLUMNS), end);
    if (!columns.length) {box.replaceChildren(el("p", "この期間に処方の記録は見つかりません。", "hc-quiet")); return;}
    const scroll = el("div", null, "dt-scroll");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", "処方ごとの比較（横に送れます）");
    const table = el("table", null, "dt-compare-table"), head = el("tr");
    const corner = el("th", "薬"); corner.scope = "col";
    head.append(corner);
    for (const rx of columns) {
      const th = el("th", `交付日 ${dayLabel(rx.issued_on)}\n${dtSource(rx)}${rx.prescription_kind === "temporary" ? "（臨時）" : ""}`);
      th.scope = "col";
      head.append(th);
    }
    const thead = el("thead"); thead.append(head);
    const body = el("tbody");
    for (const row of view.data.rows) {
      const tr = el("tr"), name = el("th", row.name); name.scope = "row";
      tr.append(name);
      const schedules = new Map(row.items.filter(dtScheduled).map(item => [`${item.prescription_id}:${item.position}`, dtCourseText(item)]));
      for (const rx of columns) {
        // By the drug each line names, so a line whose own bar lies outside the window is still read here.
        const members = row.members || [row.key];
        const lines = rx.lines.filter(line => members.includes(dtKey(line)));
        tr.append(el("td", lines.length ? lines.map(line => [line.drug_name !== row.name && line.drug_name, rxDose(line), dtUsage(line),
          rxLineCount(line), schedules.get(`${rx.prescription_id}:${line.position}`)].filter(Boolean).join("　")).join("\n")
          : "この処方に記載なし", lines.length ? "" : "hc-quiet"));
      }
      body.append(tr);
    }
    table.append(thead, body);
    scroll.append(table);
    const nav = el("div", null, "dt-nav");
    const older = el("button", "前の回", "button"), newer = el("button", "次の回", "button");
    older.type = newer.type = "button";
    older.disabled = end - DT_COMPARE_COLUMNS <= 0;
    newer.disabled = end >= all.length;
    older.onclick = () => {end = Math.max(DT_COMPARE_COLUMNS, end - DT_COMPARE_COLUMNS); draw(); box.querySelector("button")?.focus();};
    newer.onclick = () => {end = Math.min(all.length, end + DT_COMPARE_COLUMNS); draw(); box.querySelectorAll("button")[1]?.focus();};
    nav.append(older, el("span", `${all.length}件中 ${Math.max(0, end - DT_COMPARE_COLUMNS) + 1}〜${end}件目`, "hc-quiet"), newer);
    box.replaceChildren(nav, scroll);
  };
  draw();
  return box;
}
// 「同じ薬の続き」: candidates need an actual prescription on screen, in display order.
// A gap alone names no course to select.
// One press at a time: a second press while the review or the save is open does nothing.
async function dtBusy(button, work) {
  if (button.getAttribute("aria-busy") === "true") return;
  button.setAttribute("aria-busy", "true");
  try {await work();} finally {button.removeAttribute("aria-busy");}
}
// The write needs a pharmacist signed in on this device (#452); without one the action is not offered at all.
function dtCanLink() {
  return hc.resident && rxProfession();
}
// Every drug a row gathers, by name: the joins name both of their sides, including a drug outside the window.
function dtMemberNames(view, row) {
  const names = new Map();
  for (const link of view.data.links || []) for (const side of [link.a, link.b]) names.set(side.key, side.name);
  for (const other of row.items) if (!names.has(other.drug_key)) names.set(other.drug_key, other.drug_name);
  return (row.members || [row.key]).map(key => names.get(key) || key.replace(/^(code:[^:]*:|name:)/, ""));
}
function dtLinkAction(view, row, item) {
  const others = view.data.rows.filter(other => other.key !== row.key && other.items.length);
  if (!others.length || item.temporary) return [];
  if (!dtCanLink()) return [el("p", "同じ薬の続きとして結ぶ操作は、薬剤師が常駐ログインして行います。", "hc-quiet")];
  const button = el("button", "同じ薬の続きとして結ぶ", "button");
  const problem = el("div");
  button.type = "button";
  button.onclick = () => dtBusy(button, async () => {
    const select = el("select");
    select.required = true;
    select.append(el("option", "選んでください", "", {value: ""}));
    const byKey = new Map();
    for (const other of others) {
      const newest = other.items.reduce((last, next) => next.issued_on > last.issued_on ? next : last);
      byKey.set(newest.drug_key, other);
      select.append(el("option", `${newest.drug_name || other.name}（最新の処方日 ${dayLabel(newest.issued_on)}）`, "",
        {value: newest.drug_key}));
    }
    const fields = [rxPatient(view.patientId), ["この薬", `${item.drug_name || row.name}（処方日 ${longDay(item.issued_on)}）`]];
    const mine = dtMemberNames(view, row);
    if (mine.length > 1) fields.push(["この行にすでに結んだ薬", mine.join("、")]);
    const chosenNames = el("p", null, "hc-quiet", {"aria-live": "polite"});
    select.onchange = () => {
      const other = byKey.get(select.value);
      const names = other ? dtMemberNames(view, other) : [];
      chosenNames.textContent = names.length > 1 ? `結ぶと、${names.join("、")} がすべて同じ行にまとまります。` : "";
    };
    const chosen = await reviewAction({title: "同じ薬の続きとして結びますか？", fields,
      description: "結ぶと年表で1つの行にまとまり、薬が変わった所に「⇄切替」の印が出ます。外すと元の行に戻ります。結んだ人と日時は記録に残ります。",
      controls: [reviewField("続きとして結ぶ薬", select), chosenNames], accept: "結ぶ", collect: () => select.value || null});
    if (!chosen || !view.current()) return;
    problem.replaceChildren();
    try {
      // The rows as confirmed: a join made meanwhile elsewhere is refused rather than gathering more drugs.
      await hcPost("pharmacy/drug-link.create", {patient: view.patientId, a: item.drug_key, b: chosen,
        a_members: row.members || [row.key], b_members: byKey.get(chosen).members || [byKey.get(chosen).key]}, {quiet: true});
      if (view.current()) view.reload(item.drug_key);
    } catch (error) {
      if (!view.current()) return;
      const text = error.code === "version_conflict" ? "確かめた後に、結んだ薬の記録が変わりました。年表を更新してから、もう一度確かめてください。" : error.message;
      problem.replaceChildren(el("p", text, "state-note", {role: "alert"}));
    }
  });
  return [button, problem];
}
function dtLinks(view) {
  const links = view.data.links || [];
  if (!links.length) return [];
  const box = el("section", null, "dt-links");
  const heading = el("h4", "結んだ薬");
  heading.tabIndex = -1;
  const list = el("ul");
  const problem = el("div");
  const pharmacist = dtCanLink();
  for (const link of links) {
    const missing = [link.a, link.b].filter(side => !side.found).map(side => `${side.name}は有効な処方に見つかりません`);
    const item = el("li");
    item.append(`${link.a.name} ⇄ ${link.b.name}${missing.length ? `（${missing.join("・")}）` : ""}`);
    if (pharmacist) {
      const remove = el("button", "外す", "text-button", {"aria-label": `${link.a.name} と ${link.b.name} の結びを外す`});
      remove.type = "button";
      remove.onclick = () => dtBusy(remove, async () => {
        const accepted = await reviewAction({title: "結びを外しますか？",
          fields: [rxPatient(view.patientId), ["結んだ薬", `${link.a.name} と ${link.b.name}`]],
          description: "外すと、年表で元の別々の行に戻ります。外した人と日時は記録に残ります。", accept: "外す"});
        if (!accepted || !view.current()) return;
        problem.replaceChildren();
        try {
          await hcPost("pharmacy/drug-link.remove", {id: link.link_id, expected_version: link.version}, {quiet: true});
          if (view.current()) view.reload(link.a.key);
        } catch (error) {
          if (!view.current()) return;
          const text = error.code === "already_cancelled" ? "この結びはすでに外されています。年表を更新してください。" : error.message;
          problem.replaceChildren(el("p", text, "state-note", {role: "alert"}));
        }
      });
      item.append(" ", remove);
    }
    list.append(item);
  }
  box.append(heading, list, problem);
  if (!pharmacist) box.append(el("p", "結びを外す操作は、薬剤師が常駐ログインして行います。", "hc-quiet"));
  return [box];
}
function dtNotes(view) {
  const {data} = view;
  const notes = [];
  if (data.voided_count) notes.push(el("p", `取消し済みの処方 ${data.voided_count}件は含めていません。`, "hc-quiet"));
  if (data.earlier_on) notes.push(el("p", "期間の前の処方とも比べ、処方の記録が無い期間も期間の外の処方から数えています。", "hc-quiet"));
  return notes;
}
function dtBody(view, reload) {
  const {data} = view;
  const nodes = dtNotes(view);
  if (!data.rows.some(row => row.items.length)) {
    nodes.push(el("p", data.has_history ? "この期間に処方の記録は見つかりません。" : "処方の記録はまだありません。", "hc-quiet"));
    if (data.earlier_on) {
      const back = el("button", `前の記録（${dayOf(data.earlier_on).getUTCFullYear()}年${dayOf(data.earlier_on).getUTCMonth() + 1}月）を見る`, "text-button");
      back.type = "button";
      back.onclick = () => reload(dtMonthEnd(data.earlier_on), back);
      nodes.push(back);
    }
    // Joins whose drugs left every prescription stay listed, so they can still be removed; the visits, inquiries
    // and dispensing changes of the window are listed as on paper, with what could not be read.
    if (!data.rows.length) return [...nodes, ...dtLinks(view), dtEvents(view)];
  }
  const detail = dtDetail(view);
  const grid = dtGrid(view);
  const timeline = [el("div", null, "rx-change-view", grid, detail), ...dtLinks(view), dtEvents(view), dtOnDay(view), dtLegend()];
  const undated = data.rows.flatMap(row => row.items.filter(item => item.start_unknown));
  if (undated.length) {
    const earlier = undated.some(item => item.issued_on < view.from) ? "表示期間より前の「交」は左端に示します。" : "";
    timeline.unshift(el("p", "「交」は服用開始日が不明な処方の交付日です。" + earlier, "hc-quiet"));
  }
  const panels = tabbedPanels([
    ["timeline", "年表", timeline],
    ["changes", "変化のあった回", [dtChanges(view)]],
    ["compare", "回ごとに比べる", [dtCompare(view)]],
  ], "timeline", {label: "年表の表示"});
  // A jump out of the change list opens the detail in the timeline panel: reveal it first,
  // or the press would update a panel the reader cannot see.
  view.revealTimeline = () => panels.select("timeline");
  return [...nodes, panels.node];
}
function drugTimeline(patientId, current, readPart = api) {
  const body = el("div", null, "dt-body");
  const status = el("p", null, "state-note");
  status.setAttribute("role", "status");
  // The chosen span as unit+count (month spans keep the month arithmetic they had), the month
  // windows' end day, the shown window, the anchor day chosen in the day picker, and the widest
  // complete read the spans so far can reuse. A write of any record drops the cache with the hold.
  const state = {unit: "month", count: 6, end: dtMonthEnd(siteToday()), win: null, day: "", cache: null};
  let generation = 0, shown = null, changedSource = "", reading = false;
  let actor = hc.actor, actorChanges = 0;
  const nearGuard = () => {
    const inRange = careRangeGuard(), reader = hc.actor, changes = actorChanges, turn = generation;
    return () => current() && turn === generation && changes === actorChanges && sameReader(reader) &&
      inRange() && hc.patient === patientId && scopeAllowsPatient(patientId);
  };
  // A failed read is reported above the timeline, outside it, so its retry stays usable while the old one is held.
  const failure = el("div", null, "dt-failure");
  // After a prescription changed, the drawn timeline is out of date: it cannot be pressed or printed until read again.
  const hold = source => {
    changedSource = source;
    if (source) state.cache = null;
    // An answer being entered in the timeline must remain editable even when printing is held.
    const on = Boolean(source) && !hasEditors(body);
    body.inert = on;
    if (on) {body.setAttribute("inert", ""); body.setAttribute("aria-busy", "true");}
    else {body.removeAttribute("inert"); body.removeAttribute("aria-busy");}
  };
  const controls = el("div", null, "dt-controls");
  const range = el("span", null, "dt-range");
  const prev = el("button", "前の期間", "button"), next = el("button", "次の期間", "button");
  const span = el("select", null, "", {"aria-label": "表示する長さ"});
  for (const [count, unit, label] of DT_SPANS) span.append(el("option", label, "", {value: `${unit}:${count}`}));
  prev.type = next.type = "button";
  const spanValue = () => `${state.unit}:${state.count}`;
  span.value = spanValue();
  const print = el("button", "印刷", "button");
  print.type = "button";
  const problem = el("div", null, "dt-print-problem");
  const updatePrint = () => {
    print.disabled = !shown || !!changedSource || reading || print.getAttribute("aria-busy") === "true";
  };
  const load = async (end, focusTo, focusKey = null, spanChoice = null, fixedWindow = null) => {
    const unit = spanChoice?.unit || state.unit, count = spanChoice?.count || state.count;
    const win = fixedWindow || dtSpanWindow({...state, end}, unit, count, end);
    // An invalid window stops here, before any coordinate calculation or read: the last valid
    // period and the inputs stay as they are.
    if (!axisValidWindow(win)) {
      span.value = spanValue();
      status.className = "state-note";
      status.textContent = "期間を確かめてください。";
      return;
    }
    const turn = ++generation;
    const view = {patientId, months: unit === "month" ? count : 0, spanDays: unit === "day" ? count : 0, ...win,
      current, read: readPart, nearGuard, card: box,
      held: () => !!changedSource, reload: key => {state.cache = null; return load(state.end, null, key);}};
    const restorePeriod = () => {
      if (shown) {state.unit = shown.spanUnit; state.count = shown.spanCount;}
      span.value = spanValue();
      status.textContent = "";
    };
    // An inquiry may have been edited either before the request or while it was in flight.
    const defer = () => {
      if (!preserveEditors(body, () => load(end, focusTo, focusKey, {unit, count}), "薬の年表")) return false;
      restorePeriod();
      failure.replaceChildren();
      return true;
    };
    reading = true;
    updatePrint();
    problem.replaceChildren();
    state.unit = unit;
    state.count = count;
    span.value = `${unit}:${count}`;
    status.className = "state-note";
    status.textContent = "年表を読み込んでいます…";
    try {
      if (defer()) return;
      // A complete read of a range covering this window is reused as it stands: re-selecting the
      // same period reads nothing again, and a narrower window cuts the wider answer to itself.
      // Only a write invalidates the copy, and a write already holds the timeline.
      const reuse = !changedSource && state.cache && axisCovers(state.cache, win);
      let data, trimmed = false;
      if (reuse) {
        trimmed = win.from !== state.cache.from || win.to !== state.cache.to;
        data = trimmed ? dtTrimData(state.cache.data, win) : state.cache.data;
      } else {
        const answer = await readPart("hc/pharmacy/drug-timeline", {patient: patientId, from: view.from, to: view.to});
        if (turn !== generation || !current() || defer()) return;
        data = answer.timeline;
      }
      if (turn !== generation || !current() || defer()) return;
      if (data.prescriptions.some(rx => rx.patient_id !== patientId)) throw new Error("患者と処方を照合できませんでした。");
      const nextView = {...view, spanUnit: unit, spanCount: count, data, trimmed, chosenDay: state.day,
        onChooseDay: day => {state.day = day;},
        byId: new Map(data.prescriptions.map(rx => [rx.prescription_id, rx])), hits: new Map()};
      body.replaceChildren(...dtBody(nextView, load));
      shown = nextView;
      state.end = end;
      state.win = win;
      if (!reuse) state.cache = {from: win.from, to: win.to, data};
      range.textContent = `${longDay(view.from)}〜${longDay(view.to)}`;
      status.textContent = "";
      failure.replaceChildren();
      hold("");
      const scroll = body.querySelector(".dt-scroll");
      if (scroll?.dataset.todayRatio) scroll.scrollLeft = Math.max(0, Number(scroll.dataset.todayRatio) * (scroll.scrollWidth || 0) - (scroll.clientWidth || 0) / 2);
    } catch (error) {
      if (turn !== generation || !current()) return;
      // Keep the last drawn timeline and its period; the failure sits above it with its own retry.
      restorePeriod();
      failure.replaceChildren(readProblem(changedSource ? changedSource + "が変わった後の年表を読み込めませんでした。表示中の年表は古いため、更新するまで操作できません。"
        : "年表を読み込めませんでした。", error, () => load(end, focusTo, focusKey, {unit, count})));
    } finally {
      if (turn === generation) {
        reading = false;
        updatePrint();
      }
    }
    if (focusTo?.isConnected) focusTo.focus();
    else if (focusTo) controls.querySelector("button")?.focus();
    else if (focusKey) {
      const name = [...body.querySelectorAll(".dt-name")].find(th => th.memberKeys?.includes(focusKey));
      if (name) {name.tabIndex = -1; name.focus();}
    }
  };
  const shift = (step, button) => {
    if (state.unit === "month") {
      const moved = monthDates(state.end, step * state.count).end;
      return load(moved, button);
    }
    // Day windows move by their own length: both edges together, never re-centered on the anchor.
    const base = state.win || dtSpanWindow(state, "day", state.count, state.end);
    return load(state.end, button, null, null, axisShiftWindow(base, step, state.count));
  };
  prev.onclick = () => shift(-1, prev);
  next.onclick = () => shift(1, next);
  span.onchange = () => {
    const [unit, count] = span.value.split(":");
    load(state.end, span, null, {unit, count: Number(count)});
  };
  print.onclick = async () => {
    if (print.disabled || !current()) return;
    const asked = shown, turn = generation, allowed = patientWriteGuard(patientId);
    if (!allowed()) return;
    print.setAttribute("aria-busy", "true");
    updatePrint();
    problem.replaceChildren();
    try {
      // 版の照合値は窓ごとに変わる。広い読込みから切り出した表示の照合値は狭い窓のものと
      // 一致しないため、印刷の前に表示どおりの範囲を読み直してその照合値を使う。
      let revision = asked.data.history_revision;
      if (asked.trimmed) {
        const exact = await readPart("hc/pharmacy/drug-timeline", {patient: patientId, from: asked.from, to: asked.to});
        if (!current() || turn !== generation || !allowed()) return;
        revision = exact.timeline.history_revision;
      }
      const answer = await hcPost("pharmacy/drug-timeline.print", {patient: patientId, from: asked.from, to: asked.to,
        expected_revision: revision}, {quiet: true});
      if (!current() || turn !== generation || !allowed()) return;
      showPrintPreview("薬の年表", print, dtPrintSheet(answer, patientId));
    } catch (error) {
      if (!current() || turn !== generation || !allowed()) return;
      const changed = error.code === "version_conflict";
      if (changed) hold("記録");
      problem.replaceChildren(readProblem(changed ? "表示した後に処方・訪問・不在・照会・調剤方法・結んだ薬・きっかけの記録が変わったため、印刷を止めました。年表を更新してから印刷してください。"
        : "印刷の準備ができませんでした。", changed ? null : error, () => load(state.end, print)));
    } finally {
      print.removeAttribute("aria-busy");
      updatePrint();
    }
  };
  controls.append(prev, span, next, print, range);
  const start = el("button", "年表を開く", "button");
  const opener = el("div", null, "dt-start",
    el("p", "薬ごとに、処方の服用期間・変更・処方の記録が無い期間を横の棒で並べます。", "hc-quiet"), start);
  let opened = false;
  bindReadButton(start, async () => {
    opened = true;
    opener.before(controls, problem, status, failure, body);
    opener.remove();
    await load(state.end, prev);
  }, current);
  const box = card("薬の年表", [opener], {wide: true});
  box.dataset.registerSection = "drug-timeline";
  // Keep reads on the first selection, but not when the previous operator is selected again after a switch.
  box.classList.add("actor-restricted");
  box.refreshActor = box.refreshActorRead = () => {
    if (!sameReader(actor)) actorChanges++;
    actor = hc.actor;
  };
  // Called by the prescription card as soon as a save, void or correction succeeds; a closed timeline reads nothing.
  box.refresh = () => {
    if (!opened) return;
    if (shown) hold("処方");
    load(state.end);
    if (shown && reading) status.textContent = "処方が変わったため、年表を更新しています…";
  };
  return box;
}
