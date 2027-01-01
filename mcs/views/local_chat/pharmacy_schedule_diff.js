"use strict";

// Only explicit boundaries of this projection. A dose day (including a day in
// an alternating course) is not by itself a new dispensing instruction.
function rxScheduleChangeDates(rows, schedules) {
  const starts = new Set(), ends = new Set();
  let staged = false;
  const add = (start, end) => {
    starts.add(rxDoseValidDay(start) ? start : "");
    ends.add(rxDoseValidDay(end) ? end : "");
  };
  for (const row of rows) {
    const {started_on, ended_on} = row.line;
    add(started_on, ended_on);
    for (const period of schedules.get(row)) {
      const {item} = period.entry || {};
      if (!item || item._needsReconfirm) continue;
      add(period.starts_on, period.fromLineDays ? null : period.ends_on);
      if (item.status !== "confirmed" || period.pattern !== "titration") continue;
      for (const step of item.value.steps || []) {
        if (step.timings?.length && period.timings.length && !rxScheduleTimes(step.timings, period.timings).length) continue;
        add(step.starts_on, step.ends_on);
        staged = true;
      }
    }
    for (const {item} of row.instructions) {
      if (!["packing", "processing"].includes(item.kind) || item._needsReconfirm ||
          row.recordedSlots && item.timings?.length && !rxScheduleTimes(item.timings, row.recordedSlots).length ||
          !item.starts_on && !item.ends_on) continue;
      add(item.starts_on || started_on, item.ends_on || ended_on);
    }
  }
  if (!staged && starts.size < 2 && ends.size < 2) return [];
  starts.delete("");
  for (const date of ends) if (date && date !== "9999-12-31") starts.add(shiftDay(date, 1));
  return [...starts].sort();
}

function rxChangeSameDose(a, b) {
  if (!a || !b || a.meaning !== b.meaning || a.basis !== b.basis || a.unit !== b.unit) return false;
  const [x, y] = rxDoseRatio(String(a.amount)), [u, v] = rxDoseRatio(String(b.amount));
  return x != null && u != null && x * v === u * y;
}

// A day outside the course is not a discontinuation. A missing stage or an
// overlap is not evidence of either a dose or a rest.
function rxChangeDose(row, timing, date, {periods, active, plan}) {
  const state = {date, kind: "unknown", warnings: [], sources: new Set(), fields: {}};
  const warn = text => {state.warnings.push(text); return state;};
  if (!rxDoseValidDay(date)) return warn("比較範囲外");
  if (!active.length) {
    if (periods.some(p => p.ends_on && p.ends_on < date) && periods.some(p => p.starts_on > date)) {
      return warn("服用期間に空白");
    }
    state.kind = "outside";
    return state;
  }
  const {entry, pattern, starts_on, ends_on, timings, check} = active[0];
  const course = active.length === 1 ? plan?.courses.find(c => c.entry === entry) : null;
  // Calendar checks can already explain a missing time. A period check is
  // also in course.reasons, so report it only once, with its original number.
  if (!check && course?.reasons.length) {
    for (const reason of course.reasons) warn(rxScheduleReason(entry, reason));
  } else if (!timing) warn("服用時点不明");
  for (const p of active) {
    if (p.entry) state.sources.add(p.entry);
    if (!course?.allocationCheck && p.entry?.item.value?.start_basis === "unknown") state.warnings.push("起点不明");
    if (p.check) {
      const scope = !timing && p.pending && rxTimings(p.timings);
      warn(rxInstructionLine(scope && scope + "の指示", rxScheduleReason(p.entry, p.check)));
    }
  }
  if (active.length > 1) {
    state.fields["適用期間"] = active.filter(p => p.entry).map(p =>
      rxInstructionLine("追加指示" + p.entry.number, rxScopeText({...p, timings: []})));
    if (!timing && active.every(p => p.pending && p.timings.length)) {
      const times = active.flatMap(p => p.timings);
      if (new Set(times).size === times.length) return state;
    }
    return warn("服用指示が重複");
  }
  // A supplement withholds the allocation, not checks on a known date and timing.
  // The first listed date bounds the comparison but cannot establish an unknown start.
  const blocked = state.warnings.length > 0 || entry?.item.value?.start_basis === "unknown";
  if (course?.allocationCheck) {
    state.allocationCheck = true;
    warn(rxScheduleReason(entry, course.allocationCheck));
  }
  let dose;
  if (course?.days.length && (!blocked || state.allocationCheck)) {
    const items = (plan.byDate.get(date) || []).filter(d => d.entry === entry &&
      (!d.timings?.length || d.timings.includes(timing)));
    if (state.allocationCheck) {
      const recorded = items.filter(d => d.recorded != null).map(d => rxInstructionLine(
        pattern === "specific_dates" && "指定日", d.step && "第" + d.step + "段階", d.recorded)).filter(Boolean);
      if (recorded.length) state.fields["指示の記載"] = recorded;
    }
    if (items.length > 1) return warn("段階が重複");
    dose = items[0];
    if (!dose && pattern === "titration") return warn("この時点の段階の指定なし");
    if (dose?.kind === "gap") return warn("段階に空白");
    if (dose?.kind === "check") return warn(dose.reason);
  }
  if (blocked) return state;
  const value = entry?.item.value;
  let kind, start = starts_on, end = ends_on;
  // A withheld line has no calendar to expand. Its recorded bounds still
  // have to pass the same checks as a course before checking preparation.
  if (!plan && pattern === "daily") {
    // A time specified in another period cannot establish this period's dose.
    if (!timings.length) return warn("服用時点不明");
    dose = rxDoseAllocation(entry, value || {}, timings);
    kind = "dose";
  } else if (!entry && plan?.lineCheck && timings.length) {
    state.allocationCheck = true;
    warn(plan.lineCheck);
  } else {
    if (!course?.days.length) return warn(plan?.reasons.join("、") || "日程を確認");
    if (dose?.step) {
      if (!state.allocationCheck) state.step = dose.step;
      if (dose.timingIssue) return warn(dose.timingIssue);
      const step = value.steps[dose.step - 1];
      start = step.starts_on || start;
      end = step.ends_on || end;
    }
    kind = dose?.kind || "excluded";
  }
  const missing = rxDosePeriodCheck(start, end);
  if (missing) return warn(missing);
  state.canCheckPreparation = true;
  if (!state.allocationCheck) {
    state.kind = kind;
    state.fields["適用期間"] = ["服用 " + rxScopeText({starts_on: start, ends_on: end})];
  }
  if (kind !== "dose") return state;
  const q = dose.recordedQuantity || dose.quantity;
  if (dose.doseNote) warn(dose.doseNote);
  // A withheld daily count alone does not invalidate the line's single dose.
  if (dose.quantityWithheld) return state;
  const line = row.line.dosage;
  const single = line?.single && !line.portions?.length && {amount: line.single, unit: line.unit,
    meaning: "single", basis: line.potency === "2" ? "potency" : "product"};
  if (single && q?.meaning === "single" && !rxChangeSameDose(single, q)) warn("処方行の1回量と照合してください");
  if (state.allocationCheck) return state;
  state.quantity = q || single;
  if (state.quantity) state.fields["用量"] = [rxInstructionDose(state.quantity)];
  if (dose.perDay) state.fields["回数"] = ["1日" + dose.perDay + "回"];
  return state;
}

// Member identity comes from the resolved rows, never a group label or a
// product name. Keep the targets of a course separate from its dose days.
function rxChangePreparation(model, row, timing, state, byRow) {
  if (!state.canCheckPreparation) return;
  const {warnings, sources, date} = state;
  // Run the same overlap and gap checks, retaining only warnings and sources
  // when the preparation cannot be assigned to this drug for the day.
  const fields = state.allocationCheck ? {} : state.fields;
  const add = (axis, text) => {if (text) (fields[axis] ??= []).push(text);};
  const seen = new Set(), groups = new Set();
  const reasons = {...RX_PACK_EXCLUSIONS, crushed_separate: "粉砕後に別包", powder: "散剤", timing: "服用時点", dosage_form: "剤形"};
  function members(label, targets) {
    const names = [];
    for (const target of targets) {
      const slots = byRow.get(target);
      if (slots && !slots.has(null) && !slots.has(timing)) continue;
      const other = slots?.get(timing) ?? slots?.get(null);
      if (other?.kind === "outside") continue;
      if (!other || other.kind === "unknown") {
        warnings.push(target.position + "行目の範囲未確定");
        continue;
      }
      names.push(target.position + "行目 " + target.line.drug_name);
    }
    if (names.length) add("対象の薬", label + "（期間内） " + names.join("・"));
  }
  for (const {kind, group, entry, text, note} of rxDoseEntries(row, timing, date)) {
    if (!kind) {
      if (text === "包装の範囲を確認") warnings.push(text);
      continue;
    }
    const axis = kind === "packing" ? "包装" : "加工";
    // A combined table mark describes two facts. A missing or uncertain
    // extra instruction never removes the underlying group or its members.
    if (group && !groups.has(group)) {
      groups.add(group);
      const name = rxGroupName(group);
      add(group.kind === "crush" ? "加工" : "包装", name);
      add("補足", group.note);
      members(name, model.index.byGroup.get(group).rows);
    }
    if (!entry) {
      if (group) continue;
      add(axis, text);
      add("理由", reasons[row.line.pack_exclusion]);
      add("補足", note);
      if (row.standalonePack) warnings.push("一包化の範囲未確定");
      continue;
    }
    if (sources.has(entry)) continue;
    sources.add(entry);
    const {item} = entry, v = item.value || {};
    const confirmed = !item._needsReconfirm && item.status === "confirmed";
    const processing = confirmed && kind === "processing" && RX_IX_PROC_METHODS[v.method];
    if (item.starts_on || item.ends_on) add("適用期間", (processing || axis) + " " + rxScopeText({...item, timings: []}));
    if (!confirmed) {
      const known = !item._needsReconfirm && ["none", "not_applicable"].includes(item.status);
      if (!known) warnings.push(axis + "の範囲未確定");
      if (group || known) add(group ? axis + "の追加指示" : axis, item._needsReconfirm ? "再確認" : RX_IX_STATES[item.status]);
      continue;
    }
    // As in the prescription conflict check, different processing methods
    // may coexist. Two confirmed packing instructions still overlap.
    const key = kind === "processing" ? v.method : kind;
    if (seen.has(key)) warnings.push(axis + "指示が重複");
    seen.add(key);
    const method = processing || RX_PREP_KINDS[v.method] || (v.method === "excluded" && "包外");
    if (!method) warnings.push(axis + "の方法を確認");
    const field = group && v.method === group.kind ? axis + "の追加指示" : axis;
    add(field, rxInstructionLine(method, RX_IX_PROC_ROUTES[v.route],
      kind === "processing" && rxProcessingCheckLabel(item)));
    // A processing quantity belongs to one drug. Keep the method within
    // this row and timing, independently of spelling and display order.
    if (v.quantity) {
      if (!state.allocationCheck) (state.processingQuantities ??= new Map()).set(v.method, v.quantity);
      add("加工量", rxInstructionLine(method, rxInstructionDose(v.quantity)));
    }
    add("理由", reasons[v.reason || v.exclusion_reason]);
    if (v.group_label && v.group_label !== group?.label) add("補足", "組名 " + v.group_label);
    for (const detail of [v.note, v.exclusion_note]) if (detail) add("補足", rxInstructionLine(processing, detail));
    if (kind === "processing" && rxInstructionConfirmation(item).status !== "confirmed") warnings.push(rxProcessingCheckLabel(item));
    if (!group && entry.keys.size > 1) members(method || axis, model.rows.filter(r => entry.keys.has(r.key)));
  }
  // A permanent group does not cover gaps in its extra instructions. A
  // different processing method may continue throughout the missing period.
  const rules = row.instructions.length < 2 ? [] : rxDoseEntries(row, timing)
    .filter(m => m.entry && !m.entry.item._needsReconfirm).map(m => m.entry.item);
  const gap = items => items.some(r => r.ends_on && r.ends_on < date) && items.some(r => r.starts_on > date) &&
    !items.some(r => rxDoseOnDay(r, date));
  for (const [axis, kind, code] of [["包装", "packing", "2"], ["加工", "processing", "4"]]) {
    if (!fields[axis] && row.line.direction?.supplements?.some(s => s.kind === code)) warnings.push(axis + "の対象は原指示で確認");
    const items = rules.filter(item => item.kind === kind);
    if (items.length < 2 || items.some(item => item.status !== "confirmed" && rxDoseOnDay(item, date))) continue;
    const methods = kind === "processing" ? Object.entries(RX_IX_PROC_METHODS)
      .filter(([method]) => gap(items.filter(item => item.value?.method === method))) : [];
    if (methods.length) for (const [, name] of methods) warnings.push(name + "の指定に空白");
    else if (gap(items)) warnings.push(axis + "の指定に空白");
  }
  for (const values of Object.values(fields)) values.sort();
}

function rxChangedAxes(before, after) {
  if (before.warnings.length || after.warnings.length) return ["前後不明"];
  if (before.kind === "outside") return [after.kind === "outside" ? "前後不明" : "期間開始"];
  if (after.kind === "outside") return ["期間終了"];
  const axes = [];
  const oldAmounts = before.processingQuantities, newAmounts = after.processingQuantities;
  if (before.kind !== after.kind) axes.push("服用日の違い");
  if (before.step !== after.step) axes.push("段階");
  for (const axis of ["用量", "回数", "包装", "包装の追加指示", "対象の薬", "加工", "加工の追加指示",
    "加工量", "理由", "補足", "適用期間"]) {
    if (["用量", "回数"].includes(axis) && (before.kind !== "dose" || after.kind !== "dose")) continue;
    if (axis === "用量" && rxChangeSameDose(before.quantity, after.quantity)) continue;
    if (axis === "加工量" && oldAmounts && oldAmounts.size === newAmounts?.size &&
        [...oldAmounts].every(([method, q]) => rxChangeSameDose(q, newAmounts.get(method)))) continue;
    if (!rxEqual(before.fields[axis], after.fields[axis])) axes.push(axis === "補足" ? "補足を確認" : axis);
  }
  return axes;
}

function rxScheduleDiff(model, schedules) {
  const rows = model.rows.filter(({line}) => line.drug_name?.trim() &&
    (line.direction ? line.direction.form === "1" : line.line_kind === "regular"));
  const dates = rxScheduleChangeDates(rows, schedules);
  if (!dates.length) return null;
  const plans = new Map();
  function resolve(row) {
    const periods = schedules.get(row), plan = rxScheduleForRow(model, row, periods);
    // A free-text direction can have explicit times in its schedules or steps.
    // Never infer them from the text, a packing mark or a pending instruction.
    let specified = row.recordedSlots;
    if (!specified && !row.line.timings?.length && !row.line.unreadable_direction) {
      specified = periods.filter(p => !p.pending).flatMap(p => p.timings);
      for (const course of plan?.courses || []) {
        for (const step of course.steps) if (step.timings) specified.push(...step.timings);
      }
    }
    const times = RX_DOSE_TIMING_ORDER.filter(t => specified?.includes(t));
    const columns = new Map();
    for (const timing of times.length ? times : [null]) {
      // A line's dispensed days are not evidence for a change date.
      columns.set(timing, rxDosePeriods(schedules, row, timing).map(p => p.fromLineDays ? {...p, ends_on: null} : p));
    }
    // A pending time with no dose column still needs a reason and a link.
    // Keep it out of the confirmed times, including on the opposite day.
    const checks = periods.filter(p => p.pending && !p.entry.item._needsReconfirm &&
      p.timings.some(t => !times.includes(t)));
    if (times.length && checks.length) columns.set(null, checks);
    return {plan, columns};
  }
  // A calendar check can replace a dose. Look up the original stage by
  // number so its unresolved scope survives a check limited to one time.
  function memberSlots(active, slots, plan, date) {
    if (!active.size) return slots;
    const members = new Map(), day = plan?.byDate.get(date) || [];
    for (const period of active) {
      const course = plan?.courses.find(c => c.entry === period.entry);
      const steps = course?.steps.filter(s => day.some(d => d.entry === period.entry && d.step === s.step));
      for (const part of steps?.length ? steps : [period]) {
        if (part.kind === "excluded") continue;
        if (!part.timings.length) members.set(null, undefined); // Unknown at every time, independent of the check column.
        for (const time of part.timings) members.set(time, slots.get(time));
      }
    }
    return members;
  }
  function on(date) {
    const byRow = new Map(), members = new Map();
    for (const row of rows) {
      if (!plans.has(row)) plans.set(row, resolve(row));
      const {plan, columns} = plans.get(row);
      const slots = new Map(), onDay = new Set();
      for (const [timing, periods] of columns) {
        const active = periods.filter(p => rxDoseOnDay(p, date));
        for (const period of active) onDay.add(period);
        const state = rxChangeDose(row, timing, date, {periods, active, plan});
        if (!model.instructionsKnown) {
          if (model.index.state === "unavailable") state.warnings.push("追加指示の有無を確認できません");
          // The recheck reason already asks for the target on this side.
          else if (!state.warnings.some(w => w.includes(RX_SCHEDULE_RECHECK))) state.warnings.push("指示の対象を確認");
        }
        slots.set(timing, state);
      }
      byRow.set(row, slots);
      members.set(row, memberSlots(onDay, slots, plan, date));
    }
    for (const [row, slots] of byRow) for (const [timing, state] of slots) {
      rxChangePreparation(model, row, timing, state, members);
    }
    return byRow;
  }
  function compare(date) {
    if (!model.index.current() || !dates.includes(date)) return [];
    const previous = on(shiftDay(date, -1)), current = on(date), changes = [];
    for (const [row, slots] of current) for (const [timing, after] of slots) {
      const before = previous.get(row).get(timing);
      if (timing === null && slots.size > 1 && !before.sources.size && !after.sources.size) continue;
      changes.push({key: row.key, row, timing, before, after, axes: rxChangedAxes(before, after)});
    }
    return changes;
  }
  return {edition: model.index.edition, dates, compare};
}

function rxChangeSide(label, state, change, jump) {
  const {date, fields, warnings, sources, step, kind} = state;
  const side = el("div", null, "rx-change-side", el("strong", rxDoseValidDay(date) ? label + " " + date : label));
  const status = {outside: "期間外・前後不明", rest: "休薬の指定", excluded: "服用指定の対象外",
    dose: change.axes.includes("服用日の違い") && "服用の指定"}[kind];
  if (status || step) side.append(el("div", rxInstructionLine(status, step && "第" + step + "段階")));
  if (warnings.length) side.append(el("div", [...new Set(warnings)].join("、"), "hc-caution"));
  for (const [axis, values] of Object.entries(fields)) {
    if (axis === "適用期間") continue;
    side.append(el("div", axis + "　" + values.join(" ／ ")));
  }
  if (kind === "dose") {
    const absent = ["包装", "加工"].filter(axis => change.axes.includes(axis) && !fields[axis]);
    if (absent.length) side.append(el("div", absent.join("・") + "の記録なし", "hc-quiet"));
  }
  for (const range of fields["適用期間"] || []) side.append(el("div", range, "hc-quiet"));
  for (const {number, item, keys} of sources) {
    const shared = keys.size > 1 || item.timings?.length !== 1;
    const target = shared && jump ? "（全" + keys.size + "薬・" + (rxTimings(item.timings) || "時点指定なし") + "）" : "";
    side.append(rxViewAction("追加指示" + number + target, jump, {number, key: change.key, timing: change.timing,
      starts_on: item.starts_on, ends_on: item.ends_on}));
  }
  return side;
}

// A local disclosure, independent of the table's filters and the form's values.
// Keep the controls mounted while moving so keyboard focus stays on the control.
function rxViewScheduleDiff(body, model, jump, schedules, context) {
  const diff = rxScheduleDiff(model, schedules);
  if (!diff) return;
  const {dates} = diff;
  const source = context || (model.rx.rows ? "編集中" : rxPrescriptionEditionLabel(model.rx));
  const panel = el("details", null, "rx-source-tasks rx-change",
    el("summary", null, "", el("span", null, "rx-read-meta",
      el("span", "変更日へ　今回の予定を前日と比較"), source ? el("span", source) : null)));
  bindDisclosureEscape(panel);
  body.append(panel);
  const current = () => panel.open && body.contains(panel) && model.index.current();
  panel.ontoggle = () => {
    if (!current() || panel.children.length > 1) return;
    const select = el("select", null, "", {"aria-label": "比較する変更日"});
    for (const day of dates) select.append(new Option(day, day));
    const previous = el("button", "前の変更日", "button", {type: "button", onclick: () => show(index - 1)});
    const next = el("button", "次の変更日", "button", {type: "button", onclick: () => show(index + 1)});
    const only = el("button", "変更のみ", "text-button", {type: "button", onclick: () => filter(false)});
    const all = el("button", "全件", "text-button", {type: "button", onclick: () => filter(true)});
    const status = el("strong", null, "", {role: "status"}), list = el("div");
    const view = el("div", null, "rx-view-switch", {role: "group", "aria-label": "比較する時点"}, only, all);
    panel.append(el("div", null, "rx-dose-tools", previous, select, next, view, status), list);
    let index, rows, full = false;
    function show(position) {
      if (!current() || !dates[position]) return;
      index = position;
      select.value = dates[index];
      previous.setAttribute("aria-disabled", String(!index));
      next.setAttribute("aria-disabled", String(index === dates.length - 1));
      rows = diff.compare(select.value);
      filter(full);
    }
    function filter(everything) {
      if (!current()) return;
      full = everything;
      only.setAttribute("aria-pressed", String(!full));
      all.setAttribute("aria-pressed", String(full));
      const visible = rows.filter(change => full || change.axes.length);
      status.textContent = visible.length ? visible.length + " / " + rows.length + "件" : "内服の定期薬に変更なし";
      list.replaceChildren();
      for (const change of visible) {
        const {row, timing, before, after, axes} = change;
        const held = before.allocationCheck || after.allocationCheck;
        const time = RX_TIMINGS[timing];
        const label = rxInstructionLine(time && held ? "照合する時点　" + time : time || "時点不明",
          axes.length ? axes.join("・") : "変更なし");
        const title = el("div", null, "", el("strong", label, axes.includes("前後不明") ? "hc-caution" : ""),
          el("div", null, "", rxViewDrug(row, jump)), rxDrugCaption(row, model.rx));
        list.append(el("div", null, "rx-change-row", title,
          rxChangeSide("前日", before, change, jump), rxChangeSide("選択日", after, change, jump)));
      }
    }
    select.addEventListener("input", event => event.stopPropagation());
    select.addEventListener("change", event => {event.stopPropagation(); show(dates.indexOf(select.value));});
    select.addEventListener("keydown", event => {if (event.key === "Enter") event.stopPropagation();});
    // The first date usually has no preceding course to compare.
    show(dates.length > 2 ? 1 : 0);
  };
}
