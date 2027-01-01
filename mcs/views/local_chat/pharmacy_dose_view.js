"use strict";

function rxAdministration(line) {
  const route = line.route && "経路 " + (RX_ROUTES[line.route] || line.route);
  return [route, line.administration && "投与方法 " + line.administration].filter(Boolean);
}
function rxUsageDetails(line) {
  const usage = rxAdministration(line);
  const timings = rxTimings(line.timings);
  for (const item of line.direction?.supplements || []) {
    if (item?.text) usage.push(rxSupplementText(item));
  }
  const text = line.usage || "";
  const words = (line.direction ? text.normalize("NFKC") : text).split(/[、\s]+/);
  const at = words.filter(word => /朝|昼|夕|眠前|起床時/.test(word));
  const counts = words.filter(word => word.includes("回"));
  const count = line.per_day ? `1日${line.per_day}回` : "";
  // Standard names often have no space between the daily count and the first meal.
  const afterCount = count && line.direction && counts.length === 1 && counts[0].startsWith(count)
    ? counts[0].slice(count.length) : "";
  const includesCount = counts.length === 1 && (counts[0] === count || /^[朝昼夕就寝起床][^回]*$/.test(afterCount));
  if (includesCount && afterCount && at[0] === counts[0]) at[0] = afterCount;
  // Only suppress a literal repeat. A different structured value remains visible beside the text.
  const meal = at.length === 1 ? at[0].replace(/食(直前|前|後|間)$/, "") : "";
  const sameTiming = meal === timings || (line.direction && meal === timings.replaceAll("・", ""));
  const details = [!sameTiming && timings, count && !includesCount && count].filter(Boolean);
  if (details.length) usage.push((line.usage ? "内訳　" : "") + details.join(" ・ "));
  if (!line.direction && !line.dosage && line.daily_quantity) usage.push("1日量 " + rxQuantity(line.daily_quantity, line.quantity_unit));
  if (line.interval_days) usage.push(`間隔 ${line.interval_days}日`);
  return usage;
}
function rxAsNeeded(line) {
  return line.direction ? line.direction.form === "2" : line.line_kind === "prn" || Boolean(line.times);
}
function rxLineCount(line) {
  const prn = rxAsNeeded(line);
  // Only pre-0027 records may have a PRN count stored as days.
  const count = prn ? line.times ?? (line.direction ? null : line.days) : line.days;
  const unit = prn ? "回分" : line.direction && line.direction.form !== "1" ? "日間" : "日分";
  return count ? `${count}${unit}` : "";
}
function rxShownForm(line) {
  const dir = line.direction;
  if (!dir) return line.line_kind ? RX_LINE_KINDS[line.line_kind] || "" : "未設定";
  const form = RX_EP_FORMS[dir.form] || "未設定";
  return dir.form_name ? `${form}（${dir.form_name}）` : form;
}
// The registered layer is in prescription order, not paper order. The same product
// and dose may occur in more than one Rp, even within a single edition.
function rxRegisteredPortionRow(line, source, position) {
  const registered = source?.three_layer?.layers?.registered;
  const row = registered?.lines?.[position - 1], dose = line.dosage;
  if (!row || registered.present === false || !dose?.portions?.length || row.drug_name !== line.drug_name ||
      row.usage !== line.usage || row.unit !== dose.unit || !rxEqual(row.portions, dose.portions)) return null;
  const header = registered.header;
  if (["patient_id", "prescription_id", "version"].some(key =>
    header?.[key] != null && source[key] != null && header[key] !== source[key])) return null;
  const identity = {position, rp_no: line.rp_no ?? source.rp_numbers?.[position - 1],
    drug_code: line.drug_code, code_system: line.code_system, usage_code: line.direction?.code,
    form: line.direction?.form, days: line.days, times: line.times, per_day: line.per_day,
    amount: dose.amount, potency: dose.potency ?? "1"};
  return Object.keys(identity).every(key => row[key] == null || row[key] === identity[key]) ? row : null;
}
// Editors retain the original registration position, even after reordering.
// Match the dosage and usage fields checked by bind_copied_codes before
// displaying any saved codes. Do not feed these display values into collect().
function rxViewPortionCodes(line, source, position) {
  const prior = source?.viewSource;
  if (!prior) return line.portion_codes ?? rxRegisteredPortionRow(line, source, position)?.portion_codes;
  const original = source.rows?.[position - 1]?.loadedPosition;
  if (!Number.isInteger(original) || original < 1 || source.rows.filter(row => row.loadedPosition === original).length !== 1) return;
  const saved = prior.lines?.[original - 1];
  const dose = rxReviewedDosage(line.dosage), registered = rxReviewedDosage(saved?.dosage);
  if (!dose || !registered || line.direction?.form !== "1" || line.unreadable_direction ||
      !["drug_name", "drug_code", "code_system", "usage", "direction", "per_day", "interval_days"]
        .every(key => rxEqual(line[key], saved[key])) ||
      !["amount", "unit", "potency", "portions"].every(key => rxEqual(dose[key], registered[key])) ||
      !rxEqual([...(line.timings || [])].sort(), [...(saved.timings || [])].sort())) return;
  return saved.portion_codes ?? rxRegisteredPortionRow(saved, prior, original)?.portion_codes;
}
function rxPortionLabel(line, source, position) {
  const dose = line.dosage;
  if (!Array.isArray(dose?.portions) || !dose.portions.length) return "";
  const codes = rxViewPortionCodes(line, source, position);
  const amounts = dose.portions.map(part => rxRecordedQuantity(part, dose.unit));
  const coded = Array.isArray(codes) && codes.every(code => typeof code === "string") && codes.some(Boolean);
  return "不均等 " + rxPortionText(amounts, coded ? codes : null);
}
function rxPortionNote(line, source, position) {
  const label = rxPortionLabel(line, source, position);
  return label && el("small", label, "rx-portion-note", {"data-position": position});
}
function rxDoseParts(line, source, position, copyFormat = "", portion = rxPortionLabel) {
  const dose = line.dosage;
  const total = line.total_quantity == null ? "" : rxQuantity(line.total_quantity, line.total_unit);
  if (!dose) return line.direction ? [] : [line.dose, total && "総量 " + total].filter(Boolean);
  const {amount, unit, single} = dose;
  const form = line.direction?.form;
  const quantity = rxRecordedQuantity(amount, unit);
  const same = form === "1" && single && single === amount;
  const label = same ? "1日量・1回量" : RX_EP_FORMS[form] ? RX_EP_BASIS(form) : "用量";
  const parts = [`${label} ${quantity}${dose.potency === "2" ? "（力価）" : ""}`];
  if (single && !same) parts.push("1回量 " + rxRecordedQuantity(single, unit));
  const portions = portion(line, source, position);
  if (portions) parts.push(portions);
  parts.push(...rxConversionDetails(dose, copyFormat ? null : source, position));
  if (form === "2" && total && !(Number(line.times) === 1 && total === quantity)) parts.push("総量 " + total);
  return parts;
}
function rxDose(line) {
  return rxDoseParts(line).join(" ／ ");
}

const RX_DOSE_TIMING_ORDER = ["waking", "morning", "noon", "evening", "bedtime"];

function rxKnownTimings(times) {
  return Array.isArray(times) && new Set(times).size === times.length && times.every(t => Object.hasOwn(RX_TIMINGS, t));
}

// Like pharmacy_expected.line_timings, use recorded times or the matching official entry.
// The daily table and packing have narrower eligibility than a comparison on a day of use.
function rxDoseSlots(line, master, {dailyOnly = true} = {}) {
  const dir = line.direction;
  const missing = line.dosage?.portions?.length ? "表のどの時点か特定できません" : "時点の記録なし";
  if (line.unreadable_direction) return {reason: "用法を読み取れません"};
  if (dailyOnly && (dir ? dir.form !== "1" : line.line_kind !== "regular")) return {reason: rxShownForm(line)};
  const entry = rxDirectionMasterMatches(line, master) ? master : null;
  const times = entry?.timings;
  // Only the daily table checks records against the master. Comparisons keep consistent recorded times.
  const count = line.per_day ?? (dailyOnly ? entry?.per_day : null);
  const recorded = line.timings?.length && (dir || line.usage_read === "manual");
  if (recorded && (!rxKnownTimings(line.timings) || count != null && count !== line.timings.length)) {
    return {reason: "1日の回数と服用時点が合いません。", timingConflict: true};
  }
  // An hourly direction can fix the count without specifying any meal times.
  if (dailyOnly && rxDirectionCountConflict(entry, line.per_day)) {
    return {reason: rxInstructionLine(!recorded && missing, "1日の回数が用法と合いません。"), countConflict: true};
  }
  let result = {reason: missing};
  if (recorded) {
    // As on save, compare the set of explicit times, independently of checkbox order.
    if (dailyOnly && times?.length && (!rxKnownTimings(times) || times.length !== line.timings.length ||
        times.some(t => !line.timings.includes(t)))) {
      return {reason: RX_EP_ERRORS.timings, timingConflict: true};
    }
    result = {slots: line.timings};
  } else if (rxKnownTimings(times) && times.length && dir?.form && !rxDirectionFormConflict(master, dir.form) &&
      master.per_day === times.length && (line.per_day == null || line.per_day === times.length)) {
    result = {slots: times, fromCode: true};
  }
  // Spacing prevents a daily cell, but does not erase a recorded time from a group's breakdown.
  if (dailyOnly && (line.interval_days > 1 || dir?.supplements?.some(item => item.kind === "3"))) {
    return {reason: "隔日・間隔指定", spaced: true, recordedSlots: result.slots, fromCode: result.fromCode};
  }
  return result;
}

const RX_MISSING_TARGET_NOTICE = "指示の対象の薬を特定できません。原本を確認してください。";

// Resolve positions in the referenced revision. A scan keeps its original
// positions even when a product still needs to be selected in the editor.
function rxViewTargets(item, rx, groups, mixes, lineAt, hasLine) {
  const targets = item.targets || [], scope = targets[0]?.scope;
  const injection = item.status === "confirmed" && (item.kind === "injection" || item.kind === "injection_mix");
  if (injection && !["line", "rp"].includes(scope) && !(scope === "mix" && item.kind === "injection_mix")) return null;
  const positions = new Set();
  for (const target of targets) {
    if (target?.scope !== scope || (scope !== "prescription" && !(Number.isInteger(target?.number) && target.number > 0))) return null;
    if (scope === "group" && !groups.some(group => group.group_no === target.number)) return null;
    if (scope === "mix" && !mixes.some(mix => mix.mix_no === target.number)) return null;
    // The editor has already checked the original binding. Spare rows keep
    // their display positions but do not join a prescription or RP instruction.
    let matched = false;
    for (const n of rxTargetLines([target], rx).positions) {
      const line = lineAt(n);
      if (!line || !hasLine(n)) {
        if (rx.rows && (scope === "prescription" || scope === "rp") && line?.spare) continue;
        return null;
      }
      if (injection && !rxInjectionLine(line)) return null;
      positions.add(n);
      matched = true;
    }
    if (!matched) return null;
  }
  const parts = item.value?.components || [], diluent = item.value?.diluent?.line_no;
  if (!Array.isArray(parts) || parts.some(part => !positions.has(part?.line_no)) ||
      (diluent != null && !positions.has(diluent))) return null;
  return positions.size ? positions : null;
}

function rxViewScopeMatches(item, groups) {
  if (!rxKnownTimings(item.timings ?? []) || (item.starts_on && item.ends_on && item.starts_on > item.ends_on)) return false;
  if (!item.timings?.length || item.targets[0].scope !== "group") return true;
  return item.targets.every(target => {
    const group = groups.find(g => g.group_no === target.number);
    return !group.timings?.length || item.timings.some(t => group.timings.includes(t));
  });
}

function rxDoseDayCheck(row, timings, {includeCalendar = true} = {}) {
  const special = row.schedules.filter(({item}) => item.status === "confirmed" &&
    item.value?.pattern && (item.value.pattern !== "daily" || row.reviewDaily) &&
    (!timings?.length || !item.timings?.length || item.timings.some(t => timings.includes(t))));
  // Conditional PRN instructions have no calendar. Preserve their original scope.
  const prn = special.filter(({item}) => item.value.pattern === "prn_conditional");
  const sources = prn.map(entry => "追加指示" + entry.number).join("・");
  return rxInstructionLine(sources && sources + "（条件付き頓用）の対象の薬を確認",
    includeCalendar && (row.spaced || special.length > prn.length) && "日ごとの指示を確認");
}

function rxInstructionState(rx) {
  if (rx.unreadable_targets) return "unreadable";
  if (rx.instructions?.length) return "present";
  return rx.instruction_state || (Array.isArray(rx.instructions) ? "empty" : "unavailable");
}

// A lazily opened table and a dialog returning to the editor must keep the
// edition and permissions of the original action, even if the source is replaced.
function rxEditionScope(read) {
  const {patient_id, prescription_id, version, voided_at} = read() || {};
  const {resident} = hc, level = hc.meta?.write_level;
  return () => {
    const source = read();
    return hc.resident === resident && hc.meta?.write_level === level && source?.patient_id === patient_id &&
      source?.prescription_id === prescription_id && source?.version === version && source?.voided_at === voided_at;
  };
}

function rxDoseValidDay(date) {
  return typeof date === "string" && isDayValue(date) && !date.startsWith("0000") &&
    Number.isFinite(dayOf(date).getTime()) && shiftDay(date, 0) === date;
}

// Keys are for this display only. In an editor a stable node key follows a
// drug through moves and undo. Saved positions have meaning only in one edition.
function rxDisplayIndex(rx, rows, groups, mixes, instructions) {
  const source = rx.rows ? rx.viewSource : rx;
  const {patient_id, prescription_id, version} = source || {};
  const edition = [patient_id, prescription_id, version].every(n => Number.isSafeInteger(n) && n > 0)
    ? {patient_id, prescription_id, version} : null;
  const {patient, mode, view} = hc, scope = careScopeGuard(), sameEdition = rxEditionScope(() => source);
  const current = () => scope() && hc.patient === patient && hc.mode === mode && hc.view === view &&
    sameEdition() && (!patient || !patient_id || patient === patient_id) && (!rx.displayCurrent || rx.displayCurrent());
  const byKey = new Map(), byGroup = new Map(), byMix = new Map(), byDate = new Map();
  const on = (date, change) => {
    if (!rxDoseValidDay(date)) return;
    if (!byDate.has(date)) byDate.set(date, []);
    byDate.get(date).push(change);
  };
  for (const row of rows) {
    const n = rx.rows ? row.source?.loadedPosition : row.position;
    const line = source?.lines?.[n - 1];
    if (edition && line && (!rx.rows || rows.filter(r => r.source?.loadedPosition === n).length === 1)) {
      row.original = {...edition, position: n, storedPosition: line.position, rp: line.rp_no ?? source.rp_numbers?.[n - 1]};
    }
    row.key = rx.rows ? row.source?.dataset.key : row.original &&
      JSON.stringify([patient_id, prescription_id, version, row.original.position]);
    // A preview with no edition gets a projection-local key, never a guessed link to history.
    row.key ??= Symbol();
    byKey.set(row.key, row);
    on(row.line.started_on, {row, field: "started_on"});
    on(row.line.ended_on, {row, field: "ended_on"});
  }
  const members = selected => ({rows: selected, rps: new Set(selected.map(row => row.rp).filter(Boolean)),
    originalRps: new Set(selected.map(row => row.original?.rp).filter(Boolean))});
  for (const group of groups) byGroup.set(group, members(rows.filter(row => row.groups.includes(group))));
  for (const mix of mixes) byMix.set(mix, members(rows.filter(row => row.mix === mix)));
  for (const entry of instructions) {
    const {item} = entry;
    entry.keys = new Set([...entry.positions].map(n => rows[n - 1].key));
    if (entry.stale) continue;
    on(item.starts_on, {entry, field: "starts_on"});
    on(item.ends_on, {entry, field: "ends_on"});
    if (item.kind !== "schedule" || item.status !== "confirmed") continue;
    for (const date of item.value?.dates || []) on(date, {entry, field: "dates"});
    for (const step of item.value?.steps || []) {
      on(step.starts_on, {entry, step, field: "starts_on"});
      on(step.ends_on, {entry, step, field: "ends_on"});
    }
  }
  return {edition, current, state: rxInstructionState(rx), byKey, byGroup, byMix, byDate};
}

// Each reference belongs to exactly one revision or one live editor. A missing
// target never becomes an instruction for whichever row now has that number.
function rxDoseProjection(rx, {dailyOnly = true, paper = null, forDisplay = false} = {}) {
  rx = rxCheckedTargets(rx);
  const rows = rx.lines.map((line, index) => {
    const master = line.direction_master || rx.direction_masters?.[line.direction?.code];
    const source = rx.rows?.[index];
    // Only the editor supplies new text while the saved direction is still unreadable.
    const retypedUsage = source && line.unreadable_direction && line.direction?.form === "2" && line.usage
      ? [line.usage, ...rxUsageDetails(line)] : null;
    return {line, position: index + 1, rp: line.rp_no ?? rx.rp_numbers?.[index], source, retypedUsage,
      formConflict: rxDirectionFormConflict(master, line.direction?.form),
      groups: [], instructions: [], ...rxDoseSlots(line, master, {dailyOnly})};
  });
  const groups = rx.unreadable_targets ? [] : rx.prep_groups || [];
  const named = n => rows[n - 1]?.line.drug_name?.trim();
  const usable = groups.filter(group => {
    const numbers = group.positions || [];
    const known = Array.isArray(numbers) && numbers.length && new Set(numbers).size === numbers.length &&
      Number.isInteger(group.group_no) && group.group_no > 0 && Object.hasOwn(RX_PREP_KINDS, group.kind) &&
      numbers.every(n => Number.isInteger(n) && named(n)) &&
      groups.filter(g => g.group_no === group.group_no).length === 1 &&
      (!group.keys || group.keys.length === numbers.length) && rxKnownTimings(group.timings ?? []);
    if (known) for (const n of numbers) rows[n - 1].groups.push(group);
    return known;
  });
  const mixes = rx.unreadable_targets ? [] : rx.mixes || [];
  const mixed = mixes.filter(mix => {
    const members = rows.filter(row => row.line.mix_no === mix.mix_no);
    if (mix.change || !Number.isInteger(mix.mix_no) || mix.mix_no < 1 || members.length < 2 ||
        mixes.filter(m => m.mix_no === mix.mix_no).length !== 1 ||
        members.some(row => !row.line.drug_name?.trim() || row.rp !== members[0].rp ||
          (!rx.rows && mix.rp_no != null && mix.rp_no !== row.rp))) return false;
    for (const row of members) {
      row.mix = mix;
      row.mixLabel = rxMixLabel(mix.mix_no, rx.mixNumbers);
    }
    return true;
  });
  const instructions = (rx.unreadable_targets ? [] : rx.instructions || []).map((item, i) => {
    const positions = (!item.stale || item.stale === "course" || item.stale === "amount") &&
      rxViewTargets(item, rx, usable, mixed, n => rows[n - 1]?.line, named);
    const stale = item.stale || (!positions ? "target" : !rxViewScopeMatches(item, usable) ? "course" : "");
    // A changed course retains the drug identities for warnings only. Never
    // attach the stale instruction or guess a scope after a target was lost.
    if (stale && item.kind === "schedule") {
      // The day detail names only known targets of an instruction with a calendar.
      const listed = positions && !["none", "not_applicable"].includes(item.status) &&
        item.value?.pattern !== "prn_conditional";
      for (const row of rows) if (!positions || positions.has(row.position)) {
        row.staleSchedule = true;
        if (listed) row.recheckSchedule = true;
      }
    }
    const entry = {item, number: i + 1, stale, positions: stale ? new Set() : positions};
    // Retain a link to the original material, without counting its old quantity in the current preparation.
    if (stale === "amount" && positions && item.kind === "topical_mix") entry.materials = positions;
    for (const n of entry.positions) rows[n - 1].instructions.push(entry);
    return entry;
  });
  for (const row of rows) {
    // Legacy marks without groups still count. Never turn a broken grouping into an all-day instruction.
    row.standalonePack = row.line.one_pack && !rx.unreadable_targets &&
      !groups.some(g => g.kind === "one_pack" && g.positions?.includes(row.position));
    row.standaloneMix = row.line.mixing && !row.line.mix_no && !rx.unreadable_targets;
    // A schedule for another time must not hide a recorded dose. Keep the
    // stricter all-schedule guard on slots for bulk preparation changes.
    row.recordedSlots ??= row.slots;
    row.schedules = row.instructions.filter(({item}) => item.kind === "schedule" && !["none", "not_applicable"].includes(item.status));
    row.checkSupplement = row.line.direction?.supplements?.some(s => s.kind === "1" || s.kind === "5");
    // Do not change the eligibility of bulk edits when withholding a displayed dose.
    row.reviewDaily = forDisplay && row.checkSupplement;
    if (dailyOnly && rxDoseDayCheck(row)) {
      row.slots = null;
      const check = rxDoseDayCheck(row, row.recordedSlots, {includeCalendar: !row.reason});
      if (!row.reason) row.reason = check;
      else if (!rxAsNeeded(row.line)) row.targetCheck = check;
    }
  }
  const missing = rx.unreadable_targets || usable.length !== groups.length ||
    mixes.some(mix => !mix.change && !mixed.includes(mix)) ||
    rows.some(r => r.line.mix_no && !mixes.some(mix => mix.mix_no === r.line.mix_no));
  const index = rxDisplayIndex(rx, rows, usable, mixed, instructions);
  const instructionsKnown = !missing && !instructions.some(entry => entry.stale) &&
    ["present", "empty", "cleared"].includes(index.state);
  // Paper drafts are evidence only. Resolve the paper's ordinals on the original
  // edition, then follow its row nodes through moves, splits and renumbering.
  const paperSchedules = [];
  if (paper) {
    const {record, checks} = paper.draft;
    for (const [i, item] of (record.instruction_drafts || []).entries()) {
      if (item.kind !== "schedule") continue;
      const targets = item.targets || [];
      const original = rxTargetLines(targets, record).positions;
      // An original row keeps its schedule before product selection. New spare rows have no paper ID.
      const positions = new Set(rows.filter(row => paper.ids.has(row.source) && original.has(paper.ids.get(row.source)))
        .map(row => row.position));
      const taper = item.status === "unknown" && checks.some(check => check.kind === "instruction_unresolved" &&
        check.reason === "titration_steps_missing" && targets.some(t => t.scope === "rp" && t.number === check.rp));
      const stale = !positions.size || positions.size !== original.size ? "target" : "";
      paperSchedules.push({item, number: i + 1, positions, taper, stale});
    }
  }
  return {rx, rows, groups, mixes, instructions, missing, index, instructionsKnown, paperSchedules};
}

function rxScopeText(rule) {
  return [rxTimings(rule.timings), (rule.starts_on || rule.ends_on) &&
    ((rule.starts_on || "開始日未記載") + "〜" + (rule.ends_on || "終了日未記載"))].filter(Boolean).join("　");
}

function rxGroupName(group) {
  return [(RX_PREP_KINDS[group.kind] || "調剤グループ") + group.group_no, group.label].filter(Boolean).join("　");
}

function rxExclusionText(reason) {
  const word = reason === "crushed_separate" ? "粉砕後に別包" : RX_PACK_EXCLUSIONS[reason] || "理由を確認";
  return reason ? "包外（" + word + "）" : "包外";
}

function rxProcessingCheckLabel(item) {
  if (item._needsReconfirm) return "再確認";
  const {status} = rxInstructionConfirmation(item);
  return status === "unconfirmed" ? "薬剤師未確認" : RX_IX_CONFIRM_STATES[status] || "確認状態不明";
}

function rxMethodLabel(item) {
  const name = (RX_IX_KINDS[item.kind] || "追加指示").split("（")[0];
  if (item.status !== "confirmed") return name + "・" + (RX_IX_STATES[item.status] || "状態を確認");
  const v = item.value || {};
  if (item.kind === "packing") {
    if (v.method === "excluded") return rxExclusionText(v.exclusion_reason);
    return [({one_pack: "一包化", separate: "別包"})[v.method] || "包装を確認", v.group_label].filter(Boolean).join(" ");
  }
  if (item.kind === "injection_mix") return rxInjectionModeLabel(v.prep_mode);
  if (item.kind === "processing") return (RX_IX_PROC_METHODS[v.method] || "加工") + "・" + rxProcessingCheckLabel(item);
  return name;
}

function rxMethodText(item, scope = true) {
  const target = item.targets?.[0]?.scope;
  const origin = target === "prescription" ? "処方全体" : target === "rp" ? "剤全体" : "";
  return [origin, scope && rxScopeText(item), rxMethodLabel(item),
    item._needsReconfirm && item.kind !== "processing" && "再確認"].filter(Boolean).join(" ");
}

function rxDoseOnDay(period, day) {
  return !day || rxPeriodsOverlap(period, {starts_on: day, ends_on: day});
}

function rxDoseGroupMethod(group, mark, item, timing, label) {
  if (item.status !== "confirmed" || item.value?.method !== group.kind) return mark + " " + label;
  const check = item.kind === "processing" ? rxProcessingCheckLabel(item) : item._needsReconfirm && "再確認";
  const extra = item.value.group_label !== group.label && item.value.group_label;
  const sameTimings = rxEqual([...(group.timings || [])].sort(), [...(item.timings || [])].sort());
  const scope = rxScopeText({...item, timings: timing || sameTimings ? [] : item.timings});
  return [mark + (check ? "・" + check : ""), extra, scope].filter(Boolean).join(" ");
}

// Packaging and processing are independent. A label, a prescription mark or
// a shared meal time is never a reason to merge groups or derive a dose.
function rxDoseEntries(row, timing, day) {
  const {line, groups} = row;
  const applies = rule => (!timing || !rule.timings?.length || rule.timings.includes(timing)) && rxDoseOnDay(rule, day);
  const groupMark = group => [rxGroupName(group), !timing && rxScopeText(group)].filter(Boolean).join(" ");
  const parts = [], packing = [], grouped = new Map();
  const exclusion = line.pack_exclusion && {
    text: rxExclusionText(line.pack_exclusion) + "・全時点", kind: "packing", note: line.pack_exclusion_note,
  };
  if (exclusion) {
    parts.push(exclusion);
    packing.push({method: "excluded", rule: {}});
  }
  if (row.standalonePack) {
    parts.push({text: "一包化（包みの記録なし）", kind: "packing"});
    packing.push({method: "one_pack", rule: {}});
  }
  if (row.standaloneMix) parts.push({text: "混合（組み合わせの記録なし）"});
  if (row.mix) parts.push({text: row.mixLabel});
  for (const group of groups.filter(applies)) {
    if (group.kind !== "crush") packing.push({method: group.kind, rule: group});
    const mark = {text: groupMark(group), kind: group.kind === "crush" ? "processing" : "packing", group};
    grouped.set(group, mark);
    parts.push(mark);
  }
  for (const entry of row.instructions) {
    const {item} = entry;
    if (!["packing", "processing"].includes(item.kind) || !applies(item)) continue;
    const scopeKind = item.targets?.[0]?.scope;
    const groupTargets = item.targets.filter(t => t.scope === "group");
    let scoped = groups.filter(g => groupTargets.some(t => t.number === g.group_no) && grouped.has(g));
    if (groupTargets.length && !scoped.length) continue;
    if (timing && item._needsReconfirm) {
      const kind = item.kind === "packing" ? "包装" : "加工";
      parts.push({text: [kind, "前回Do再確認要", rxScopeText(item)].filter(Boolean).join("　"), kind: item.kind, entry});
      continue;
    }
    // Deduplicate a line-scoped crush instruction that states the same fact as an existing crush group.
    if (!groupTargets.length && scopeKind === "line" && item.kind === "processing" &&
        item.status === "confirmed" && item.value?.method === "crush" && !item.starts_on && !item.ends_on) {
      const same = groups.filter(g => g.kind === "crush" && grouped.has(g) &&
        rxEqual([...(g.timings || [])].sort(), [...(item.timings || [])].sort()) && !g.starts_on && !g.ends_on);
      if (same.length === 1) scoped = same;
    }
    // Share only the label. The source still needs its period check and original instruction.
    if (exclusion && !exclusion.entry && scopeKind === "line" && item.kind === "packing" && item.status === "confirmed" &&
        item.value?.method === "excluded" && !item.timings?.length && !item.starts_on && !item.ends_on &&
        !item._needsReconfirm && item.value.exclusion_reason === line.pack_exclusion) {
      exclusion.entry = entry;
      continue;
    }
    if (item.kind === "packing" && item.status === "confirmed" && !item._needsReconfirm) {
      packing.push({method: item.value?.method, rule: item});
    }
    const label = timing && item.kind === "packing" && item.status !== "confirmed" ?
      ["包装", RX_IX_STATES[item.status] || "状態を確認", rxScopeText(item)].filter(Boolean).join("　") :
      rxMethodText(item, !timing || Boolean(item.starts_on || item.ends_on));
    if (!scoped.length) parts.push({text: label, kind: item.kind, entry});
    for (const group of scoped) {
      const mark = grouped.get(group);
      if (timing && mark.kind !== item.kind) {
        parts.push({text: label, kind: item.kind, group, entry});
        continue;
      }
      mark.covered = true;
      parts.push({text: rxDoseGroupMethod(group, mark.text, item, timing, label), kind: item.kind, group, entry});
    }
  }
  if (timing && packing.some(({method, rule}, i) => packing.some((other, j) =>
    j < i && (method !== other.method || rule.group_no && other.rule.group_no) && rxPeriodsOverlap(rule, other.rule)))) {
    parts.push({text: "包装の範囲を確認"});
  }
  return parts.filter(part => !part.covered);
}

// The compact marks in prescription order may share a label. In the timing
// table each original instruction remains independently accessible.
function rxDoseMarks(row, timing, onMethod) {
  const labels = new Set();
  for (const {text, entry} of rxDoseEntries(row, timing)) {
    labels.add(text);
    if (entry) onMethod?.(text, entry.number);
  }
  return [...labels];
}

function rxViewDrug(row, jump, section) {
  const label = [row.rp && "剤" + row.rp, row.position + "行目", row.line.drug_name || "薬品名未入力"].filter(Boolean).join("　");
  const button = rxViewAction(label, jump, {row, section}, "text-button rx-view-drug");
  if (jump) {
    button.rxSource = row.source;
    button.setAttribute("aria-label", [label, rxTimings(row.slots), "薬品名を修正"].filter(Boolean).join("　"));
  }
  return button;
}

function rxDrugCaption(row, rx) {
  const {line, position} = row;
  const parts = rxDoseParts(line, rx, position, "", rxPortionNote);
  const usage = line.unreadable_direction ? ["用法を読み取れません"] : [line.usage, ...rxUsageDetails(line)];
  return el("div", null, "rx-view-caption", ...parts.map(part => typeof part === "string" ? el("span", part) : part),
    el("span", [...usage, rxLineCount(line), rxPeriodText(line.started_on, line.ended_on)].filter(Boolean).join("　")),
    rx.unverified_products?.includes(position) ? el("small", "薬品未照合", "hc-caution rx-product-warning") : null);
}

function rxViewInstructions(model, jump, shown) {
  const list = el("div", null, "rx-view-rules");
  for (const entry of model.instructions) {
    if (shown?.has(entry)) continue;
    const {item, number, stale} = entry;
    const problem = stale === "course" ? "用法・期間を再確認" : stale === "pca" ? "関連する注射指示を再確認" :
      stale === "amount" ? "保存前に配合量を確認" : stale ? "対象の薬を再確認" : "";
    const status = rxInstructionConfirmation(item);
    const warn = problem || item._needsReconfirm || status && status.status !== "confirmed" ||
      ["unknown", "conflict"].includes(item.status) || !Object.hasOwn(RX_IX_KINDS, item.kind);
    const label = "追加指示" + number;
    const heading = rxViewAction(label, jump, {number, rule: true});
    const kind = item.kind === "packing" ? "包装" : (RX_IX_KINDS[item.kind] || "追加指示").split("（")[0];
    const description = problem ? kind + "　" + problem : rxInstructionSummary(item, model.rx);
    list.append(el("div", null, "rx-view-rule", heading, el("span", description, warn ? "hc-caution hc-note" : "hc-note")));
    if (entry.materials && jump) for (const part of item.value?.components || []) {
      const row = model.rows[part.line_no - 1];
      if (!entry.materials.has(part.line_no) || !row?.source || !rxMixtureField(part, row.line.dosage)) continue;
      list.append(el("div", null, "rx-view-rule", el("span", row.position + "行目　" + row.line.drug_name),
        rxMixtureComponent(row, part, entry, jump, false)));
    }
  }
  return list;
}

function rxViewGroups(body, model, jump) {
  const {rx, rows, groups} = model;
  const {active, conflicts} = rxMixtureEntries(model);
  if (conflicts.length) {
    const labels = conflicts.join("、");
    body.append(el("p", labels + "で同じ処方行が別の混合に含まれています。薬の組み合わせを原本で確認してください。", "hc-caution"));
  }
  const listed = new Set();
  function section(title, members, note, ref, methods) {
    const heading = ref && jump ? rxViewAction(title, jump, ref) : el("span", title);
    const block = el("section", null, "rx-pack-set", el("h4", null, "", heading,
      members.length ? el("small", members.length + "薬") : null));
    if (note && members.length) block.append(el("p", note, "hc-quiet"));
    if (!members.length) block.append(el("p", "対象の薬を確認してください。", "hc-caution"));
    for (const row of members) {
      const {line} = row;
      listed.add(row);
      const notes = [ref?.group?.kind === "one_pack" && rxDoseDayCheck(row, ref.group.timings),
        methods?.(row), line.comment].filter(Boolean);
      block.append(el("div", null, "rx-pack-member", rxViewDrug(row, jump, ref), rxDrugCaption(row, rx),
        el("span", notes.join("　"), "rx-pack-method")));
    }
    body.append(block);
    return block;
  }
  for (const group of groups) {
    section(rxGroupName(group), model.index.byGroup.get(group)?.rows || [],
      [rxScopeText(group), group.note].filter(Boolean).join("　"), {group}, row => row.instructions
        .filter(({item}) => item.targets.some(t => t.scope === "group" && t.number === group.group_no))
        .map(({item, number}) => "追加指示" + number + " " + rxMethodText(item)).join("　"));
  }
  for (const group of rxMixtureGroups(model, active)) {
    const {mix, rows: members, entries: [entry]} = group;
    const block = mix ? section(rxMixLabel(mix.mix_no, rx.mixNumbers), members,
      [mix.ratio_text && "原本の比率 " + mix.ratio_text, mix.note].filter(Boolean).join("　"), {mix}) :
      section("追加指示" + entry.number + "　" + rxMethodLabel(entry.item), members, null, {number: entry.number});
    rxViewMixture(block, group, jump);
  }
  // Keep a timed or dated exception with its own targets. A morning exclusion must
  // never appear as an all-day line mark or as a member of an evening group.
  for (const {item, number, positions, stale} of model.instructions) {
    if (stale || item.status !== "confirmed" || !["packing", "processing"].includes(item.kind) ||
        item.targets[0].scope === "group") continue;
    section("追加指示" + number + "　" + rxMethodText(item), rows.filter(row => positions.has(row.position)),
      item.value?.exclusion_note || item.value?.note, {number});
  }
  const outside = rows.filter(row => row.line.pack_exclusion);
  if (outside.length) section("包外（全時点）", outside, null, null, ({line}) =>
    [rxExclusionText(line.pack_exclusion), line.pack_exclusion_note].filter(Boolean).join("　"));
  const marked = rows.filter(row => row.standalonePack || row.standaloneMix);
  if (marked.length) section("行ごとの指示", marked, null, null, row =>
    [row.standalonePack && "一包化（包みの記録なし）", row.standaloneMix && "混合（組み合わせの記録なし）"].filter(Boolean).join("　"));
  const remaining = rows.filter(row => !listed.has(row));
  if (remaining.length) section(model.missing || conflicts.length ? "調剤グループを確認" : "調剤グループの指定なし", remaining);
}

// Each column uses its own periods. Keep the other columns in the source
// scope when checking whether a dose or daily count can be shown here.
// A comparison without a known time still needs all sources for its checks.
function rxDosePeriods(schedules, row, timing) {
  return schedules.get(row).filter(p => timing === null || !p.timings.length || p.timings.includes(timing)).map(p =>
    p.dates ? {...p, starts_on: p.starts_on || p.dates[0], ends_on: p.ends_on || p.dates.at(-1)} : p);
}

function rxDoseRemaining(times, checks) {
  return times.filter(t => !checks.some(c => !c.timings.length || c.timings.includes(t)));
}

function rxDoseAllocation(entry, rule, timings, checks = []) {
  const shared = entry?.keys.size > 1;
  const specified = rule.timings?.length ? rule.timings : entry?.item.timings;
  // Compare the original count before narrowing a course to this drug or
  // removing a time that needs confirmation. A shared count is not per drug.
  if (!shared && rule.per_day != null && rule.per_day !== (specified?.length || timings.length)) {
    return {times: [], doseNote: "1日の回数と服用時点を確認してください"};
  }
  const times = checks.length ? rxDoseRemaining(timings, checks) : timings;
  const limited = times.length !== timings.length || specified?.length && times.length !== specified.length;
  const perDay = shared || limited ? undefined : rule.per_day;
  const q = rule.quantity;
  const quantity = shared || limited && q?.meaning !== "single" ? undefined : q;
  const quantityWithheld = Boolean(q && !quantity);
  const unassigned = [quantityWithheld && "用量", rule.per_day != null && perDay == null && "回数"].filter(Boolean);
  const doseNote = unassigned.length ? "この薬の" + unassigned.join("・") + "は原本で確認" : "";
  return {times, quantity, perDay, doseNote, quantityWithheld};
}

function rxDosePeriodCheck(start, end) {
  if (!start) return "開始日を確認";
  if (!end) return "終了日を確認";
  return start > end ? "服用期間を確認" : "";
}

// A possible overlap is enough to withhold a dose. Packaging and processing
// need a course with both dates resolved before we can dismiss the warning.
function rxDoseOverlapsCourse(periods, range, {requireBounds = false} = {}) {
  return periods.some(p => !p.check && rxPeriodsOverlap(p, range) &&
    (!requireBounds || !rxDosePeriodCheck(p.starts_on, p.ends_on)));
}

function rxDosePeriodState(periods, day) {
  const active = periods.filter(period => rxDoseOnDay(period, day));
  if (!periods.length) return {active};
  if (!active.length) {
    const sources = periods.filter(p => p.entry).map(p => "追加指示" + p.entry.number);
    return {active, outside: "表示日は期間外" + (sources.length ? "（" + sources.join("・") + "）" : "")};
  }
  const checks = active.map(p => {
    const reason = p.check || rxDosePeriodCheck(p.starts_on, p.ends_on);
    return reason && reason + (p.entry ? "　追加指示" + p.entry.number : "");
  }).filter(Boolean);
  // With no date selected a pending course can invalidate a displayed
  // dose only where the two periods overlap, including their endpoints.
  const uncertain = day ? !!checks.length : active.some(p => p.check && (!p.pending || rxDoseOverlapsCourse(active, p)));
  return {active, check: checks.join("　"), uncertain};
}

function rxDoseMarkView(mark, row, {key: timing, periods}, {day, model, jump, schedules}) {
  const {text, entry, group, note} = mark;
  const {item, number} = entry || {};
  const mismatch = item && !rxDoseOverlapsCourse(periods, item, {requireBounds: true});
  const warn = mismatch || /未確認|再確認|要確認|範囲を確認|実施不可|不明/.test(text);
  const cls = warn ? "hc-caution" : "";
  if (!entry && !group) return el("span", [text, note].filter(Boolean).join("　"), cls);
  const label = [text, number && "追加指示" + number, mismatch && "服用期間を確認",
    note && "処方行の補足 " + note].filter(Boolean).join("　");
  // Expand on demand. A prescription-wide instruction can cover 60 medicines.
  const details = el("details", null, "rx-dose-source", el("summary", label, cls));
  // Its buttons are built on demand; returning from an edit opens this cell again.
  details.rxCell = {source: row.source, timing};
  details.ontoggle = () => {
    if (!details.open || details.children.length > 1 || !model.index.current()) return;
    const selection = jump && model.rx.readSelection?.();
    const current = () => !selection || selection.current({selection: false});
    if (jump) details.append(el("strong", `この薬の${RX_TIMINGS[timing]}　${row.position}行目　${row.line.drug_name || "薬品名未入力"}`));
    if (group) {
      const members = model.index.byGroup.get(group).rows;
      const scope = [rxScopeText(group), group.note].filter(Boolean).join("　");
      if (scope) details.append(el("p", scope));
      for (const member of members) {
        const {line, position, recordedSlots} = member;
        if (recordedSlots && !recordedSlots.includes(timing)) continue;
        const uncertain = !recordedSlots && "服用時点を確認";
        const special = rxDoseDayCheck(member, [timing]);
        const periods = rxDosePeriods(schedules, member, timing);
        const {active, outside, check} = rxDosePeriodState(periods, day);
        const dates = (active.length ? active : periods).map(p => {
          if (!p.dates) return rxPeriodText(p.starts_on, p.ends_on) + (p.calculated ? "（日数から計算）" : "");
          const specified = day && active.length ? (p.dates.includes(day) ? "指定日 " + day : "表示日は指定日に含まれません") :
            "指定日 " + p.dates.join("・");
          return specified + "（追加指示" + p.entry.number + "）";
        });
        details.append(el("p", [position + "行目", line.drug_name, uncertain, ...dates, outside, check, special].filter(Boolean).join("　"),
          uncertain || special || check ? "hc-caution" : ""));
      }
    }
    if (item?._needsReconfirm) details.append(el("p", "前回の指示です。今回の内容を再確認してください。", "hc-caution"));
    if (item) {
      const original = group && entry.keys.size > 1 ? "元の追加指示（絞り込み前）\n" : "";
      details.append(el("div", original + rxInstructionSummary(item, model.rx), "hc-note"));
    }
    if (!jump) return;
    const expired = () => {
      details.append(el("p", "処方順に戻り、薬と編集権限を確認してください。", "hc-caution", {role: "status"}));
    };
    if (!current()) return expired();
    const edit = (ref, button) => {
      if (current()) return jump(ref, button);
      for (const action of details.querySelectorAll("button")) action.remove();
      expired();
      details.querySelector("summary").focus();
    };
    const count = entry ? entry.keys.size : group.positions.length;
    const target = entry ? "追加指示" + number : rxGroupName(group);
    const scope = item || group;
    const range = scope.starts_on || scope.ends_on ? rxScopeText({...scope, timings: []}) : "全期間";
    if (!entry && group.kind !== "crush") {
      details.append(rxViewAction(`この薬の${RX_TIMINGS[timing]}だけを編集（${range}）`, edit,
        {group, member: row, timing, cell: true, key: row.key, position: row.position,
          starts_on: scope.starts_on, ends_on: scope.ends_on}));
    }
    const shared = count > 1 || scope.timings?.length !== 1;
    if (shared) {
      const when = rxTimings(scope.timings) || "時点の指定なし";
      details.append(el("p", `元の指示は${count}薬（${when}）が対象です。表の絞り込みは引き継ぎません。`, "hc-caution"));
    }
    const ref = entry ? {number, member: row, key: row.key, timing, starts_on: item.starts_on, ends_on: item.ends_on} :
      {group, member: row, timing};
    const title = entry ? target + (shared ? "全体を開く" : "を開く") : target + "の組全体を編集";
    const open = rxViewAction(`${title}（対象${count}薬・${range}）`, edit, ref);
    if (jump && item?.kind === "packing") {
      // Name the medicine and time, so the same instruction stays distinct between cells.
      open.setAttribute("aria-label", [row.position + "行目", row.line.drug_name, RX_TIMINGS[timing],
        open.textContent, text, "包装を修正"].filter(Boolean).join("　"));
    }
    details.append(open);
  };
  return details;
}

function rxDoseCellQuantity(cell, row, periods, checks) {
  const {dosage} = row.line;
  const single = !dosage?.portions?.length && dosage?.single ? rxRecordedQuantity(dosage.single, dosage.unit) : "";
  const specified = periods.filter(p => !p.check && p.entry?.item.value?.quantity);
  if (!specified.length) {
    cell.replaceChildren(el("strong", single || "○"));
    return;
  }
  cell.replaceChildren();
  if (single) cell.append(el("span", "処方行の1回量 " + single + (dosage.potency === "2" ? "（力価）" : "")));
  for (const period of specified) {
    const {entry, timings, starts_on, ends_on} = period;
    const {number, positions, item} = entry;
    const label = "追加指示" + number;
    if (positions.size > 1) {
      cell.append(el("span", label + "（" + positions.size + "薬共通）　薬ごとの量を確認", "hc-caution"));
      continue;
    }
    const range = periods.length > 1 && rxPeriodText(starts_on, ends_on);
    const overlapping = checks.filter(check => rxPeriodsOverlap(period, check));
    const {quantity: q, doseNote} = rxDoseAllocation(entry, item.value, timings, overlapping);
    const parts = [label, range, q && rxInstructionDose(q), doseNote];
    cell.append(el("span", parts.filter(Boolean).join("　"), doseNote ? "hc-caution" : ""));
    if (!single || q?.meaning !== "single") continue;
    if (q.unit !== dosage.unit || q.basis !== (dosage.potency === "2" ? "potency" : "product")) {
      cell.append(el("span", "単位・用量の基準を確認", "hc-caution"));
      continue;
    }
    const [line, divisor] = rxDoseRatio(String(dosage.single)), [dose, denominator] = rxDoseRatio(String(q.amount));
    if (line == null || dose == null) cell.append(el("span", "1回量を確認", "hc-caution"));
    else if (line * denominator !== dose * divisor) cell.append(el("span", "1回量が異なります。要確認", "hc-caution"));
  }
}

function rxDoseCell(slot, row, context) {
  const {cell, key: timing, periods} = slot;
  const {active, outside, check: periodCheck, uncertain} = rxDosePeriodState(periods, context.day);
  if (outside) {
    cell.replaceChildren(el("span", outside, "hc-quiet"));
    return {inPeriod: false, marked: false};
  }
  if (uncertain) {
    cell.replaceChildren(el("span", "期間要確認", "hc-caution"), el("span", periodCheck));
    return {inPeriod: true, marked: false, uncertain: true};
  }
  const {direction} = row.line;
  const marks = rxDoseEntries(row, timing, context.day);
  rxDoseCellQuantity(cell, row, active, context.checks);
  for (const kind of ["packing", "processing", undefined]) {
    for (const mark of marks) {
      if (mark.kind === kind) cell.append(rxDoseMarkView(mark, row, slot, context));
    }
  }
  // A supplement belongs to the Rp. It does not identify a drug or a timing.
  const absent = [], check = [];
  for (const [kind, label, code] of [["packing", "包装", "2"], ["processing", "加工", "4"]]) {
    if (marks.some(mark => mark.kind === kind)) continue;
    if (direction?.supplements?.some(item => item.kind === code)) check.push(label);
    else if (context.known) absent.push(label);
  }
  if (check.length) cell.append(el("span", "用法補足あり。" + check.join("・") + "の対象は原指示で確認", "hc-caution"));
  if (absent.length) cell.append(el("span", absent.join("・") + "の記録なし", "hc-quiet"));
  // A combined label still represents the group even if its extra instruction is blank.
  const marked = marks.some(({kind, group, entry}) => {
    if (group || !entry) return Boolean(kind);
    return !["none", "omitted", "not_applicable"].includes(entry.item.status);
  });
  return {inPeriod: true, marked};
}

function rxViewTiming(body, model, jump, schedules) {
  const {rx, rows, index, instructionsKnown: known} = model;
  const injections = [];
  const columns = RX_DOSE_TIMING_ORDER.filter(key =>
    rows.some(row => !rxInjectionLine(row.line) && !row.reason && row.recordedSlots?.includes(key)));
  const {table, body: list} = rowTable(["薬品名・用法", ...columns.map(key => RX_TIMINGS[key])], {label: "服用時点と一包化", className: "rx-dose-grid"});
  const outside = el("ul", null, "rx-dose-outside");
  const status = el("span", "", "rx-dose-status", {role: "status"});
  const reset = el("button", "全件に戻す", "text-button", {type: "button"});
  const date = el("input", null, "rx-dose-day", {type: "date"});
  const timed = [];
  let timing = null, selected = null, day = "", uncertain = 0;
  const filter = (time, row) => {
    if (!index.current()) return;
    timing = time;
    selected = row;
    render();
  };
  const head = table.querySelector("thead").firstChild;
  const headers = columns.map((key, i) => {
    const th = head.children[i + 1];
    const button = el("button", RX_TIMINGS[key], "text-button", {type: "button", "data-dose-time": key,
      "aria-label": RX_TIMINGS[key] + "の薬だけ表示", onclick: () => filter(timing === key ? null : key, null)});
    th.replaceChildren(button);
    return {key, th, button};
  });
  for (const row of rows) {
    const {line, recordedSlots: slots, reason, fromCode} = row;
    if (rxInjectionLine(line)) {
      injections.push(row);
      continue;
    }
    const label = rxViewDrug(row, jump);
    if (reason || !slots?.length) {
      if (!reason || row.countConflict || /時点|読み取れません|未設定|不明/.test(reason)) uncertain++;
      const entry = el("li", null, "", label, el("span", reason || "時点を確認してください", "hc-quiet"));
      if (row.targetCheck) entry.append(el("span", row.targetCheck, "hc-caution"));
      entry.append(rxDrugCaption(row, rx));
      const marks = rxDoseMarks(row);
      if (marks.length) entry.append(el("span", marks.join("　")));
      rxViewPrn(entry, row, model, jump);
      outside.append(entry);
      continue;
    }
    if (jump) label.append(el("span", "元の行へ", "rx-view-jump"));
    const only = el("button", "この薬だけ", "text-button rx-dose-only", {type: "button",
      "aria-label": row.position + "行目のこの薬だけ全時点を表示",
      onclick: () => filter(null, selected === row ? null : row)});
    const heading = el("div", null, "", label, only, rxDrugCaption(row, rx));
    if (fromCode) heading.append(el("small", "用法コードの時点"));
    const check = rxDosePeriodCheck(line.started_on, line.ended_on);
    if (check) heading.append(el("span", check, "hc-caution"));
    const tr = el("tr", null, "", {role: "row"}, el("th", null, "", {scope: "row", role: "rowheader"}, heading));
    const cells = columns.map(key => {
      const attrs = {"data-label": RX_TIMINGS[key], role: "cell"};
      const present = slots.includes(key);
      const cell = present ? el("td", null, "", attrs) :
        el("td", "—", "hc-quiet rx-no-dose", {...attrs, "aria-label": "この時点の記録なし"});
      tr.append(cell);
      return {key, cell, periods: present && rxDosePeriods(schedules, row, key)};
    });
    timed.push({row, tr, only, cells});
    list.append(tr);
  }
  // This view owns its filters. Keep the original row buttons (including the
  // editor's selected row and return point) and the unfiltered source list.
  function render() {
    const previous = day;
    day = date.value;
    const crossed = period => rxDoseOnDay(period, previous) !== rxDoseOnDay(period, day);
    for (const {key, th, button} of headers) {
      th.hidden = !!timing && key !== timing;
      button.setAttribute("aria-pressed", String(key === timing));
    }
    let visible = 0, unknown = 0;
    const other = new Map();
    for (const {row, tr, only, cells} of timed) {
      const courses = schedules.get(row);
      // Keep an open source when the same instructions still apply. A group can
      // quote other medicines' dates. Incomplete periods have different all-days checks.
      const redraw = previous !== day && (row.groups.length ||
        courses.some(p => p.check || p.dates || rxDosePeriodCheck(p.starts_on, p.ends_on) || crossed(p)) ||
        row.instructions.some(({item}) => crossed(item)));
      const checks = courses.filter(p => p.check && rxDoseOnDay(p, day));
      const context = {day, model, jump, known, schedules, checks};
      for (const slot of cells) {
        const {cell, key, periods} = slot;
        cell.hidden = !!timing && key !== timing;
        if (!periods) continue;
        if (redraw || !slot.state) slot.state = rxDoseCell(slot, row, context);
        if (cell.hidden && slot.state.marked) other.set(key, (other.get(key) || 0) + 1);
      }
      tr.hidden = !!selected && row !== selected || !cells.some(slot => !slot.cell.hidden && slot.state?.inPeriod);
      only.setAttribute("aria-pressed", String(row === selected));
      if (!tr.hidden) {
        visible++;
        if (cells.some(slot => !slot.cell.hidden && slot.state?.uncertain)) unknown++;
      }
    }
    const range = selected ? selected.position + "行目の全時点" : timing ? RX_TIMINGS[timing] + "のみ" : "全時点";
    const exceptions = columns.filter(key => other.has(key)).map(key => RX_TIMINGS[key] + other.get(key) + "薬");
    const excluded = "表外" + outside.children.length + "薬" + (uncertain ? "（時点不明" + uncertain + "薬）" : "");
    status.textContent = [range, day || "全期間", visible + " / " + timed.length + "薬",
      unknown && "期間要確認" + unknown + "薬を含む", excluded,
      !visible && "該当する薬はありません", exceptions.length && "他の時点の包装・加工　" + exceptions.join("、")].filter(Boolean).join("　");
    reset.hidden = !timing && !selected && !day;
    body.syncPeriodView?.();
  }
  if (timed.length) {
    // A trip to the editor rebuilds the table. Only live row identities can
    // carry a single-drug filter across that rebuild, never its row number.
    table.captureFilter = () => ({day, timing, source: selected?.source, key: selected?.key});
    table.restoreFilter = saved => {
      const target = saved.source && timed.find(({row}) => row.source === saved.source && row.key === saved.key);
      if (!index.current() || saved.source && !target || saved.timing && !columns.includes(saved.timing) ||
          saved.day && !index.byDate.size) return false;
      date.value = saved.day;
      filter(saved.timing, target?.row || null);
      return true;
    };
    reset.onclick = () => {
      if (!index.current()) return;
      const back = headers.find(h => h.key === timing)?.button || timed.find(t => t.row === selected)?.only || date;
      date.value = "";
      filter(null, null);
      back.focus();
    };
    const updateDate = event => {
      event.stopPropagation();
      if (day !== date.value && index.current()) render();
    };
    date.addEventListener("input", updateDate);
    date.addEventListener("change", updateDate);
    date.addEventListener("keydown", event => {if (event.key === "Enter") event.preventDefault();});
    render();
    if (index.state === "unavailable") body.append(el("p", "追加指示の有無を確認できません。原本で確認してください。", "hc-caution"));
    body.append(el("div", null, "rx-dose-tools", index.byDate.size ? el("label", "表示日", "", date) : null, status, reset),
      el("p", "記載のある1回量を表示。○は服用時点のみ、—はその時点の記録なし。", "hc-quiet"),
      el("div", null, "rx-dose-scroll", {tabIndex: 0, role: "region", "aria-label": "服用時点の表"}, table));
  }
    // 期間で見る (#1821): the same rows' periods from the already computed schedule periods.
    // Opening or closing it never touches the timing filters, the inputs or the visit's write paths.
    const periodView = el("details", null, "rx-period-view");
    periodView.append(el("summary", "期間で見る"));
    // #2039 期間の表は時点の表と同じ行の対象集合を使う。薬名や並び順ではなく行そのものの同一性で絞り、
    // 「この薬だけ」の選択と同期する。再度の薬選択は要らず、開閉だけでは再取得・再計算しない。
    const periodRows = () => rows.filter(row => !rxInjectionLine(row.line) && (!selected || row === selected));
    const drawPeriods = () => {
      periodView.querySelector(".rx-dose-scroll")?.remove();
      periodView.querySelector(".rx-period-empty")?.remove();
      const target = periodRows();
      if (!target.length) {
        // 対象0なら空の見出しを出さず、注射だけの時は注射欄を示す短い理由だけを出す。
        const why = rows.some(row => rxInjectionLine(row.line)) && (!selected || rxInjectionLine(selected.line)) ?
          "注射は注射の欄に表示しています。" : "期間で見る対象の薬はありません。";
        periodView.append(el("p", why, "hc-quiet rx-period-empty"));
        return;
      }
      const {table: ptable, body: plist} = rowTable(["薬品名・用法", "開始", "終了", "時点", "確認"],
        {label: "期間で見る服用・投与", className: "rx-period-grid"});
      for (const row of target) {
        const periods = schedules.get(row) || [];
        const name = row.line.drug_name || "薬品名未入力";
        if (!periods.length) {
          plist.append(el("tr", null, "", el("th", name, "", {scope: "row"}),
            el("td", "—", "hc-quiet"), el("td", "—", "hc-quiet"), el("td", "—", "hc-quiet"),
            el("td", row.reason || "期間を確認してください", "hc-quiet")));
          continue;
        }
        for (const period of periods) {
          const start = period.starts_on ? longDay(period.starts_on) : "未定";
          const end = period.ends_on ? longDay(period.ends_on) : "未定";
          const slots = (period.timings || []).map(key => RX_TIMINGS[key] || key).join("・") || "—";
          const notes = [];
          if (period.check) notes.push(period.check);
          if (period.pending) notes.push("未確定");
          if (period.entry) notes.push("追加指示の期間");
          plist.append(el("tr", null, "", el("th", null, "", {scope: "row"}, rxViewDrug(row, jump)),
            el("td", start), el("td", end), el("td", slots || "—"),
            el("td", notes.join("　") || "", notes.length ? "hc-caution" : "")));
        }
      }
      periodView.append(el("div", null, "rx-dose-scroll", {tabIndex: 0, role: "region", "aria-label": "期間の表"}, ptable));
    };
    let drawn = false;
    periodView.addEventListener("toggle", () => {
      if (periodView.open && !drawn) {drawn = true; drawPeriods();}
    });
    // 時点の表の絞り込み（この薬だけ）が変わったら、開いている期間の表も同じ対象に描き直す。
    body.syncPeriodView = () => {
      if (periodView.open && drawn) drawPeriods();
      else drawn = false;
    };
    body.append(periodView);

    if (outside.children.length) body.append(el("h4", "時点の表に入らない薬（" + outside.children.length + "薬）"), outside);
  if (injections.length) {
    const {section, shown} = rxInjectionView(model, injections, {
      drug: row => rxViewDrug(row, jump),
      caption: row => {
        const caption = rxDrugCaption(row, rx), marks = rxDoseMarks(row);
        if (marks.length) caption.append(el("span", marks.join("　")));
        return caption;
      },
      instruction: number => rxViewAction("追加指示" + number, jump, {number}),
      overlaps: rxPeriodsOverlap,
    });
    body.append(section);
    return shown;
  }
}
