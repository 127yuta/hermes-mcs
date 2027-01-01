"use strict";

// single_conflicts checks the recorded unit first. A suffix alone is ambiguous
// (g vs mg), and a package size starting with a digit needs a separating space.
function rxDirectSupplement(text, unit) {
  const value = text.normalize("NFKC").trim(), suffix = unit.normalize("NFKC").trim();
  const dose = value.endsWith(suffix) ? value : value.replace(/ *[。.]$/, "");
  if (!suffix || !dose.endsWith(suffix)) return false;
  const prefix = dose.slice(0, -suffix.length);
  if (/^[\d.]/.test(suffix) && !prefix.endsWith(" ")) return false;
  return /^(?:1\s*回(?:\s*量|\s*につき)? *:? *)?\d+(?:[./]\d+)? *$/.test(prefix);
}

// Both a checked prescription and a server error refer to the submitted order.
// A display index, in contrast, includes unfinished rows and unsubmitted instructions.
function rxSubmittedPositions(grid) {
  const named = () => grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const medication = grid.medication?.collect();
  // direction.extra also covers missing times and conditions. Only retire a
  // count error when neither the usage nor the current dose still conflicts.
  const countConflict = (row, rp) => {
    const check = rxPortionCheck(row);
    if (!check.readCount && !check.singleCount && rp.directions.conflictingSupplements().length) return true;
    return rxDoseProblems(row, check).some(([, , field]) => field === "direction.extra");
  };
  const sent = named().map(row => {
    const rp = grid.rpOf(row);
    return {row, key: row.dataset.key, rp, drug: rxDrugValues(row), directions: rp.values(), conflicting: countConflict(row, rp)};
  });
  const prep = new Map([...grid.prepPositions()].map(([item, key]) => [key, {item, value: JSON.stringify(item)}]));
  // An instruction without a resolved target is omitted from the submitted list.
  // Only those sent may be matched to an error by its ordinal.
  const references = [], instructions = grid.collectInstructions(references);
  const sameEdition = grid.sameEdition();
  const sameRows = () => {
    const rows = named();
    return sameEdition() && rows.length === sent.length && sent.every(({row, key, rp}, i) =>
      row === rows[i] && row.dataset.key === key && grid.rpOf(row) === rp);
  };
  return {named, sent, prep, references, instructions, medication, countConflict, sameEdition, sameRows};
}

// Keep row, rp and preparation identities inside this one form. A later row at
// the same position is never that target. Unrelated edits may leave an error valid.
function rxReadPositions(form, values, equal, submitted = rxSubmittedPositions(form.grid)) {
  const grid = form.grid;
  const {named, sent, prep, references, instructions, medication, countConflict, sameEdition} = submitted;
  // Compare the value named by the response. A comment and a dose can be edited
  // independently on the same row, but replacing the medicine invalidates both.
  const sameField = (before, now, [key, part]) => {
    if ((key === "dosage" || key === "direction") && Object.hasOwn(before[key], part)) {
      return equal(before[key][part], now[key][part]);
    }
    return Object.hasOwn(before, key) ? equal(before[key], now[key]) : equal(before, now);
  };
  // Mirror pharmacy_dosage.clean and single_conflicts: the field carrying the
  // message can be unchanged even when the values it was checked against changed.
  const sameLineField = ({row, key, rp, drug, directions, conflicting}, parts, rows) => {
    if (row.dataset.key !== key) return false;
    const current = rxDrugValues(row);
    if (["drug_name", "drug_code", "code_system", "selection_digest"].some(key => drug[key] !== current[key])) return false;
    const [group, part] = parts;
    const sameDose = (...keys) => keys.every(key => equal(drug.dosage[key], current.dosage[key]));
    const sameUnits = () => sameDose("unit", "standard_unit", "conversion");
    if (group === "dosage" && part === "conversion") return sameUnits();
    const supplement = group === "direction" && part === "single";
    const divided = group === "dosage" && (part === "single" || part === "portions");
    if (supplement || divided) {
      const currentRp = grid.rpOf(row), now = currentRp.values();
      if (directions.per_day !== now.per_day || directions.direction.form !== now.direction.form ||
          directions.direction.code !== now.direction.code || !sameDose("amount", "portions")) return false;
      if (part === "single" && !sameDose("single")) return false;
      if (divided) return true;
      const supplements = directions.direction.supplements;
      if (currentRp !== rp || rows.some(other => other !== row && grid.rpOf(other) === rp) ||
          !sameDose("unit") || !equal(supplements, now.direction.supplements)) return false;
      const item = supplements[Number(parts[2]) - 1];
      return sameDose("standard_unit", "conversion") ||
        (item?.kind === "7" && rxDirectSupplement(item.text, drug.dosage.unit));
    }
    if (!Object.hasOwn(directions, group)) return sameField(drug, current, parts);
    if (grid.rpOf(row) !== rp) return false;
    const now = rp.values();
    if (!sameField(directions, now, parts)) return false;
    if (group === "direction" && part === "extra" && conflicting) return countConflict(row, rp);
    return true;
  };
  const header = values();
  return fields => {
    if (!sameEdition()) return [];
    const rows = named(), positions = grid.prepPositions(), current = values(), result = [];
    let sameRows, latest;
    const unchangedRows = () => sameRows ??= sent.length === rows.length &&
      sent.every(({row, rp, drug, directions}, i) => row === rows[i] && grid.rpOf(row) === rp &&
        equal(drug, rxDrugValues(row)) && equal(directions, rp.values()));
    for (const field of fields) {
      if (typeof field !== "string") continue;
      const [kind, index, ...parts] = field.split(".");
      if (kind === "lines") {
        const item = sent[Number(index) - 1], at = rows.indexOf(item?.row);
        if (!item || at < 0 || !sameLineField(item, parts, rows)) continue;
        result.push(["lines", at + 1, ...parts].join("."));
      } else if (kind === "mixes" || kind === "prep_groups") {
        const item = prep.get(kind + "." + (index || 1)), key = positions.get(item?.item);
        if (key && JSON.stringify(item.item) === item.value) result.push(index ? [key, ...parts].join(".") : kind);
        // A required group can be absent. Leave the link to the row operations
        // available until a group is created, without pointing at a replacement.
        else if (!item && index === "1" && !grid.prepTarget(kind, 1) && unchangedRows()) result.push(field);
      } else if (kind === "medication_changes" || kind === "medication_withdrawals") {
        if (unchangedRows() && equal(medication, grid.medication?.collect())) result.push(field);
      } else if (kind === "instructions") {
        const i = Number(index) - 1, item = references[i];
        if (!unchangedRows()) continue;
        if (!item) {
          if ((!index || index === "1") && !instructions.length && !grid.instructions.length) result.push(field);
          continue;
        }
        const at = grid.instructions.indexOf(item);
        if (at < 0) continue;
        if (!latest) {
          const refs = [], collected = grid.collectInstructions(refs);
          latest = new Map(refs.map((entry, j) => [entry, collected[j]]));
        }
        if (equal(instructions[i], latest.get(item))) result.push([kind, at + 1, ...parts].join("."));
      } else if (Object.hasOwn(header, kind) && header[kind] === current[kind]) result.push(field);
    }
    return result;
  };
}

// Convert a view reference while its projection is current, before leaving the
// view. Retain the actual object for the way back, never a position or a label.
function rxViewReference(grid, ref, submitted) {
  const {row, group, mix, number, section, timing, member, cell, starts_on, ends_on} = ref;
  const source = line => submitted ? submitted.sent[line.position - 1]?.row : line.source;
  if (row) {
    const target = source(row);
    const owner = section && rxViewReference(grid, section, submitted);
    return {row: target, key: target?.dataset.key, period: ref.period && submitted.sent[row.position - 1]?.rp, section: owner?.item};
  }
  if (ref.exclusion) return {kind: "exclusions", item: submitted.prep.get("exclusions." + ref.exclusion)?.item};
  // A time narrows the target only together with its medicine.
  const at = member && {timing, member: source(member)};
  const item = number && (submitted ? submitted.references : grid.instructions)[number - 1];
  // A material of a mixture is one field of its instruction.
  if (ref.component) return {item, kind: "instructions", component: source(ref.component), field: ref.field,
    recheck: Boolean(submitted)};
  if (number) return {item, kind: "instructions", rule: ref.rule, ...at};
  const kind = group ? "prep_groups" : "mixes";
  const index = group?.group_no ?? mix?.mix_no;
  return {kind, item: submitted ? submitted.prep.get(kind + "." + index)?.item : (group || mix)?.source,
    ...at, ...(cell && {cell, starts_on, ends_on})};
}

function rxSameReference(a, b) {
  return rxSameInput(a, b) && a.section === b.section;
}

// A drug has one input even if several sections of the preparation view show it.
function rxSameInput(a, b) {
  return a && b && ["row", "key", "period", "item", "rule", "timing", "member", "cell", "input", "component"].every(key => a[key] === b[key]);
}

// Keep the reviewed texts intact. The same renderer supplies corrections in
// the paged table, the date and instruction fields and the alternate views.
function rxReviewCorrections(grid, submitted, previous) {
  const shown = new Set(), counts = new Map(), overflow = [];
  let chosen = null;
  const choose = (button, target, view) => {
    if (!rxShown(button) || chosen) return;
    chosen = {target, view};
    button.closest("dialog")?.close();
  };
  const edit = (text, ref, label, position) => {
    const target = ref.input || ref.item ? ref : rxViewReference(grid, ref, submitted);
    if (!rxInputTarget(grid, target)) return text;
    // A multi-drug instruction has one correction, at its first occurrence.
    if (target.item && shown.has(target.item)) return text;
    if (target.item) shown.add(target.item);
    const entry = submitted.sent[position];
    const subject = entry && [entry.row.drugLabel, entry.drug.drug_name,
      rxTimings(entry.directions.timings) || entry.directions.usage].filter(Boolean).join("　");
    const name = [subject, label, !entry || target.item ? text : null, "修正"].filter(Boolean).join("　");
    const button = el("button", text + "　修正", "text-button rx-review-jump", {
      type: "button", "aria-label": name, onclick: () => choose(button, target),
    });
    if (rxSameInput(previous, target)) button.dataset.reviewReturn = "true";
    // A single drug can belong to twenty groups. Keep its name and period in
    // the row and let the existing field pager handle any extra instructions.
    if (entry && target.item) {
      const count = counts.get(entry) ?? (submitted.sent[position - 1]?.rp === entry.rp ? 1 : 2);
      if (count >= RX_REVIEW_PAGE_ACTIONS) {
        overflow.push([subject, text, () => button]);
        return text;
      }
      counts.set(entry, count + 1);
    }
    return button;
  };
  const field = ([label, value], target) => [label, value, () => edit(value, target, label)];
  const inspect = (ref, button, view) => choose(button, rxViewReference(grid, ref, submitted), view);
  const jump = (text, target) => {
    const button = el("button", text, "text-button rx-review-jump", {type: "button", onclick: () => choose(button, target)});
    return button;
  };
  return {field, edit, inspect, jump, overflow, choice: () => chosen};
}

function rxInputTarget(grid, ref) {
  if (ref.input) return ref;
  const {row, item, kind} = ref;
  if (row && grid.table.contains(row) && (ref.key == null || ref.key === row.dataset.key)) {
    if (ref.period && grid.rpOf(row) !== ref.period) return null;
    return {input: ref.period ? ref.period.inputs.started_on : row.inputs.drug_name};
  }
  if (!item) return null;
  if (kind === "instructions") {
    const index = grid.instructions.indexOf(item);
    const input = index >= 0 && grid.instructionTarget(index + 1);
    if (ref.timing && (!grid.table.contains(ref.member) ||
        item.timings?.length && !item.timings.includes(ref.timing))) return null;
    const {component, field} = ref;
    if (component) return input && grid.table.contains(component) ? {input, open: restore =>
      grid.openInstruction(item.kind, null, item, null, {source: component, field, restore,
        recheck: ref.recheck, warning: ref.warning})} : null;
    return input && {input, open: () => grid.openInstruction(item.kind, null, item,
      item.kind === "packing" && item.status === "confirmed" ? "packing" : null)};
  }
  const key = grid.prepPositions().get(item);
  if (!key || !key.startsWith(kind + ".")) return null;
  const input = grid.prepTarget(...key.split("."));
  if (ref.cell) {
    const {member, timing, starts_on, ends_on} = ref;
    if (!input || !grid.table.contains(member) || !item.keys.includes(member.dataset.key)) return null;
    return {input, open: () => input.openCell(member, {key: member.dataset.key, timing, starts_on, ends_on})};
  }
  const part = {prep_groups: "label", mixes: "ratio_text", exclusions: "pack_exclusion"}[kind];
  return input && {input, open: () => input.openProblem(part)};
}

// A comparison position addresses the submitted array. A saved position (which
// can skip numbers) only identifies the corresponding reference in this preview.
// Summary references use stored positions. The comparison and the editor use
// 1-based array ordinals, including blank rows. Never guess through gaps or ties.
function rxEntryPositions(lines) {
  const ordinals = new Map();
  lines.forEach((line, i) => {
    const pos = line.position ?? i + 1;
    if (Number.isSafeInteger(pos) && pos > 0) ordinals.set(pos, ordinals.has(pos) ? null : i + 1);
  });
  return ordinals;
}

function rxEntryTarget(data, {position, source}) {
  // Previous-only targets use the same one-to-one row correspondence as the
  // summary. A reused row or group number is not evidence of a match.
  const prior = source?.position;
  const pairs = data.line_pairs || [];
  const summary = data.entry_summary, previous = data.previous;
  const isPrior = row => row && row.position === prior &&
    (row.prescription_id ?? previous.prescription_id) === previous.prescription_id &&
    (row.version ?? previous.version) === previous.version;
  // A previous-only or unresolved medicine can never establish a link, even
  // when a stale pair still says otherwise. Check identities within one edition.
  const excluded = source && previous && (data.marks?.missing?.some(isPrior) ||
    data.omitted_candidates?.some(isPrior) ||
    [summary?.previous_only?.items, summary?.references?.previous_only_omitted,
      summary?.references?.previous_only_uncertain].some(list => list?.some(item => isPrior(item.source))) ||
    data.marks?.lines?.some(mark => mark.position === position && ["added", "uncertain"].includes(mark.state)));
  const sameSource = !excluded && source && previous && source.prescription_id === previous.prescription_id &&
    source.version === previous.version;
  // Display marks can contradict a pair but cannot establish one on their own.
  const conflict = (p, c) => p === prior ? c !== position : c === position;
  const paired = sameSource && Number.isSafeInteger(prior) && prior > 0 &&
    pairs.some(([p, c]) => p === prior && c === position) && !pairs.some(([p, c]) => conflict(p, c)) &&
    !data.marks?.lines?.some(m => m.previous_position && conflict(m.previous_position, m.position));
  const applies = (current, before) => current?.length ? !excluded && current.includes(position) : paired && before?.includes(prior);
  return {sameSource, paired, applies};
}

// A comparison ordinal identifies an instruction in the same preview. Match
// its complete set of medicines, not just the row currently on screen.
function rxEntrySameSet(values, expected) {
  return Array.isArray(values) && Array.isArray(expected) && values.length === expected.length &&
    new Set(values).size === values.length && values.every(value => expected.includes(value));
}

function rxEntryInstruction(data, entry) {
  const {current_number: number, current_positions: current, timings} = entry;
  const item = Number.isSafeInteger(number) && number > 0 && data.instructions?.[number - 1];
  if (!item || item.kind !== entry.kind || !current?.length || !Array.isArray(item.targets)) return;
  if ((timings || data.entry_summary?.grouped_changes) && !rxEntrySameSet(timings ?? [], item.timings ?? [])) return;
  const {positions} = rxTargetLines(item.targets, data);
  if (rxEntrySameSet(current, [...positions])) return item;
}

function rxEntryMarkMatches(data, ref, item) {
  const {position, source, basis_kinds: kinds} = ref;
  const {kind, before, after, current_positions: current, previous_positions: prior} = item;
  const line = data.lines[position - 1];
  return (kind === "one_pack" || kind === "mixing") && item.status === "different" &&
    Array.isArray(kinds) && kinds.includes(kind) && rxEntryTarget(data, ref).paired &&
    rxEntrySameSet(current, [position]) && rxEntrySameSet(prior, [source.position]) &&
    typeof before === "boolean" && typeof after === "boolean" && before !== after &&
    Object.hasOwn(line, kind) && after === Boolean(line[kind]);
}

function rxEntryChanges(data, rows, ordinals) {
  const {change_summary: counts, grouped_changes: grouped, change_references: references,
    change_navigation: navigation, reverse_index: index, dispensing} = data.entry_summary;
  if (!counts && !grouped) return;
  const unavailable = {notice: "変更理由を照合できません"};
  if (!counts || !grouped) return unavailable;
  const groups = grouped.groups;
  if (counts.counts_consistent !== true || !Array.isArray(groups) ||
      counts.total_drugs !== dispensing.total_drugs || counts.total_change_units !== groups.length ||
      !["instruction_count", "diff_count", "affected_drug_count", "affected_timing_count"].every(key =>
        Number.isSafeInteger(counts[key]) && counts[key] >= 0) ||
      counts.instruction_count + counts.diff_count !== groups.length ||
      counts.instruction_count !== groups.filter(group => group?.proved).length) return unavailable;
  if (!groups.length) return;
  const byKey = (items, key) => {
    const map = new Map();
    if (Array.isArray(items)) for (const item of items) {
      const id = item?.[key];
      if (id) map.set(id, map.has(id) ? null : item);
    }
    return map;
  };
  const reasons = byKey(navigation?.reasons, "group_key"), refs = byKey(references, "reference_id");
  const lines = byKey(index?.current_lines, "comparison_position");
  const methods = new Map();
  for (const bucket of ["dispensing_changed", "dispensing_same", "dispensing_uncomparable", "new_only"]) {
    const items = data.entry_summary.references?.[bucket];
    if (Array.isArray(items)) for (const item of items) {
      if (item?.bucket === bucket) methods.set(item.position, methods.has(item.position) ? null : item);
    }
  }
  // A reason, its member and the reverse reference describe the same slots.
  // Only the medicine as a whole may have additional administration times.
  const sameSlots = rxEntrySameSet;
  const sameRef = (a, b) => ["prescription_id", "version", "position", "stored_position", "origin_position", "line_id", "rp_no"]
    .every(key => (a?.[key] ?? null) === (b?.[key] ?? null));
  const matchesRow = (item, ref, n, pos, line) => {
    const {after_ref: current, before_ref: previous} = item, source = ref.previous_source;
    if (!sameRef(current, ref.after_ref) || !sameRef(previous, ref.before_ref)) return false;
    if (current?.position != null && current.position !== n ||
        current?.stored_position != null && current.stored_position !== pos ||
        current?.rp_no != null && current.rp_no !== line.rp_no) return false;
    if (current?.line_id != null) {
      const matches = data.lines.filter(row => (row.line_id || row.row_key) === current.line_id);
      if (matches.length !== 1 || matches[0] !== line) return false;
    }
    if (previous?.position != null && (previous.position !== source?.position ||
        previous.prescription_id !== source.prescription_id || previous.version !== source.version ||
        previous.stored_position != null && previous.stored_position !== source.stored_position)) return false;
    return current?.position != null || current?.stored_position != null || current?.line_id != null || source != null;
  };
  // A displayed change can cover more times than any one member. Compare the
  // mark with its group first, then intersect the group's slots with each row.
  const matchesMark = (group, detail, items) => {
    const collection = group.comparison_item?.collection;
    const coversRows = slots => items.every(item => {
      const times = data.lines[item.info.position - 1].timings || [];
      return sameSlots(group.timings, slots.filter(slot => times.includes(slot)));
    });
    if (collection === "standalone_preparation_comparison") {
      return !group.timings.length && items.every(item => rxEntryMarkMatches(data, item.info, detail));
    }
    if (collection === "instruction_comparison") {
      if (detail.uncomparable_axes?.length) return false;
      const before = detail.before_timings ?? [], current = detail.current_positions?.length;
      if (current ? !rxEntryInstruction(data, detail) : detail.current_number != null) return false;
      const slots = current ? detail.timings ?? [] : before;
      return Array.isArray(slots) && group.items.every(item =>
        sameSlots(item.before_timings || [], item.before_ref ? before : [])) && coversRows(slots);
    }
    if (collection !== "groups" && collection !== "mixes") return true;
    const missing = detail.state === "missing";
    if (!Array.isArray(detail.positions) || !Array.isArray(detail.fields)) return false;
    if (missing ? detail.number != null || detail.positions.length :
        !Number.isSafeInteger(detail.number) || detail.number < 1) return false;
    const matchesText = entry => detail.fields.every(({key, after}) => {
      if (collection === "groups" && key === "timings") return true;
      return (key === "note" || key === (collection === "mixes" ? "ratio_text" : "label")) &&
        after === (entry?.[key] || "（空）");
    });
    if (collection === "mixes") {
      if (missing) return matchesText(null);
      const entries = data.mixes?.filter(mix => mix.mix_no === detail.number);
      if (entries?.length !== 1 || !matchesText(entries[0])) return false;
      // A ratio follows the order of medicines within the current RP.
      const positions = data.lines.flatMap((line, i) => line.mix_no === detail.number ? [i + 1] : []);
      return positions.length >= 2 && positions.length === detail.positions.length &&
        positions.every((pos, i) => pos === detail.positions[i] && data.lines[pos - 1].rp_no === entries[0].rp_no);
    }
    const field = detail.fields?.find(f => f.key === "timings");
    // A removed group has no current instruction. Only its checked prior
    // time slots can explain why it appears in this row's comparison.
    let slots;
    if (missing) {
      if (!field || field.after !== "（空）" || !matchesText(null)) return false;
      slots = group.items[0].before_timings || [];
    } else {
      const entries = data.prep_groups?.filter(item => item.group_no === detail.number);
      if (entries?.length !== 1) return false;
      const [prep] = entries;
      if (prep.kind !== group.change_kind || !matchesText(prep) || !sameSlots(prep.positions, detail.positions) ||
          field && field.after !== (rxTimings(prep.timings) || "（空）")) return false;
      slots = prep.timings;
    }
    if (!Array.isArray(slots) || slots.some(slot => !Object.hasOwn(RX_TIMINGS, slot))) return false;
    if (field && group.items.some(item => (missing || item.before_timings) &&
        (rxTimings(item.before_timings) || "（空）") !== field.before)) return false;
    return coversRows(slots);
  };
  const resolve = (group, target, members, reached) => {
    const {current_comparison_position: n, current_position: pos, timing, reference_ids: ids} = target;
    const row = rows[n - 1], line = data.lines[n - 1], lookup = lines.get(n), info = methods.get(pos);
    if (!Number.isSafeInteger(n) || !Number.isSafeInteger(pos) || pos < 1 || !row || !line || !info ||
        ordinals.get(pos) !== n || lookup?.position !== pos || !Array.isArray(lookup.reference_ids) ||
        line.drug_name !== info.drug_name || line.rp_no !== info.rp_no ||
        timing !== null && (!Object.hasOwn(RX_TIMINGS, timing) || !line.timings?.includes(timing)) ||
        !Array.isArray(ids) || !ids.length) return;
    for (const id of ids) {
      const ref = refs.get(id), item = members.get(ref?.stable_key);
      if (!ref || !item || !lookup.reference_ids.includes(id) || ref.match_status !== "current_line" ||
          ref.group_key !== group.group_key || ref.unit_kind !== group.unit_kind || ref.dispensing_bucket !== info.bucket ||
          ref.current_comparison_position !== n || ref.current_position !== pos || ref.rp_no !== info.rp_no ||
          !matchesRow(item, ref, n, pos, line) || !sameSlots(item.before_timings || [], ref.before_timings || []) ||
          item.drug_key !== ref.drug_key || item.drug?.drug_name !== info.drug_name ||
          item.drug.drug_code && item.drug.drug_code !== line.drug_code ||
          item.drug.code_system && item.drug.code_system !== line.code_system ||
          !sameSlots(group.timings, ref.timings) ||
          (timing === null ? ref.timings.length : !ref.timings.includes(timing))) return;
      const source = ref.previous_source;
      if (source && (!data.previous || source.prescription_id !== data.previous.prescription_id ||
          source.version !== data.previous.version || source.position !== info.source?.position ||
          source.prescription_id !== info.source?.prescription_id || source.version !== info.source?.version)) return;
      reached.add(item.stable_key);
    }
    // Keep the exact references resolved for this stop. A product can belong
    // to several independent instructions within the same comparison.
    const sources = ids.map(id => refs.get(id)).filter(ref => ref.previous_source);
    return {row, timing, info: {...info, position: n}, sources, period: group.effective_period};
  };
  const units = [], seen = new Set(), drugs = new Set();
  const order = ["groups", "mixes", "instruction_comparison", "standalone_preparation_comparison"];
  for (const group of groups) {
    if (!group?.group_key || seen.has(group.group_key) ||
        !["instruction", "diff"].includes(group.unit_kind) || (group.unit_kind === "instruction") !== group.proved ||
        !Number.isSafeInteger(group.drug_count) || group.drug_count < 1 || !Array.isArray(group.items) ||
        !Array.isArray(group.timings) || new Set(group.timings).size !== group.timings.length ||
        group.timings.some(time => !Object.hasOwn(RX_TIMINGS, time))) return unavailable;
    const keys = new Set(group.items.map(item => item?.drug_key));
    if (keys.size !== group.drug_count || keys.has(undefined) || keys.has(null)) return unavailable;
    for (const key of keys) drugs.add(key);
    seen.add(group.group_key);
    const targets = reasons.get(group.group_key)?.targets, members = byKey(group.items, "stable_key");
    const {base_edition: base, comparison_item: pointer} = group;
    const rank = order.indexOf(pointer?.collection);
    let detail;
    if (pointer) {
      const {collection, number} = pointer;
      if (rank < 0 || !Number.isSafeInteger(number) || number < 1) return unavailable;
      detail = (rank < 2 ? data.marks?.[collection] : data[collection]?.items)?.[number - 1];
      if (!detail || (detail.kind || collection) !== group.change_kind ||
          (rank < 2 ? !["changed", "added", "missing"].includes(detail.state) : detail.status !== "different")) return unavailable;
    }
    const editionMatches = !base || data.previous && base.prescription_id === data.previous.prescription_id &&
      base.version === data.previous.version;
    const reached = new Set();
    const items = editionMatches && Array.isArray(targets) ?
      targets.map(target => target && resolve(group, target, members, reached)) : [];
    const distinct = new Set(items.map(item => item && item.info.position + "/" + item.timing));
    const number = pointer?.number ?? items[0]?.info.position;
    const current = detail?.positions || detail?.current_positions;
    const prior = detail?.previous_positions;
    const belongs = item => item && (!detail || rxEntryTarget(data, item.info).applies(current, prior));
    // A conflict may have removed an entire member from the server's tour.
    // Keep the affected count separate from the number we can actually visit.
    const missed = new Set(group.items.filter(item => !reached.has(item.stable_key)).map(item => item.drug_key));
    const valid = group.items.every(item => sameSlots(group.timings, item.timings)) &&
      items.every(belongs) && distinct.size === items.length && matchesMark(group, detail, items);
    units.push({group, detail, rank, number, valid, missed: missed.size, items: valid ? items : []});
  }
  if (drugs.size !== counts.affected_drug_count) return unavailable;
  // The API groups by identity. Present its comparison items in document order.
  units.sort((a, b) => a.rank - b.rank || a.number - b.number);
  return {counts, units};
}

function rxEntryReasonTitle({change_kind: kind, timings, comparison_item: pointer}, detail) {
  const labels = {dose: "用量", date: "日付", timing: "服用時点", added: "追加", changed: "処方の変更",
    mix: "混合", mixes: "混合", mixing: "混合", pack_exclusion: "包外"};
  const label = RX_PREP_KINDS[kind] || labels[kind] || RX_IX_KINDS[kind]?.split("（")[0] || "変更";
  const title = [rxTimings(timings), label].filter(Boolean).join("の");
  if (!detail) return title;
  if (detail.state === "missing" || !detail.current_positions?.length && detail.previous_positions?.length && !detail.positions?.length) {
    return title + "（今回は記載なし）";
  }
  // Use the comparison's actual values, including a time the new group no longer covers.
  const field = detail.fields?.find(f => f.key === "timings");
  if (detail.state === "changed" && field?.before && field.after) return label + " " + field.before + " → " + field.after;
  if (detail.state === "added") return title + "を追加";
  if (detail.state === "changed" && ["groups", "mixes"].includes(pointer.collection) && detail.number) {
    const changes = detail.fields?.filter(f => f.before !== f.after).map(f => f.label);
    return title + detail.number + (changes?.length ? "（" + changes.join("・") + "）" : "");
  }
  if (pointer.collection === "instruction_comparison" && detail.current_number) return title + "（追加指示" + detail.current_number + "）";
  if (pointer.collection === "standalone_preparation_comparison") return title + "の印";
  return title;
}


// The preview owns the comparison. Bind only its unambiguous changes to this
// editor's live rows, in prescription order, without comparing names or notes.
function rxChangeNavigation(form, context, navigation) {
  const grid = form.grid, cursors = new Map();
  const status = el("span", "", "hc-quiet", {role: "status", "aria-atomic": "true"});
  const controls = el("div", null, "rx-read-heading rx-change-tour", {hidden: true}, status);
  const step = (title, delta) => el("button", title, "text-button rx-review-jump", {type: "button",
    onclick: () => active?.go(delta)});
  const prev = step("前へ", -1), next = step("次へ", 1);
  controls.append(prev, next);
  let active = null, summaryTurn = 0;
  const clear = () => {
    if (controls.contains(navigation.back)) navigation.notice.before(navigation.back);
    active?.dispose?.();
    active = null;
    controls.hidden = true;
    status.textContent = "";
  };
  const labels = {amount: "用量", days: "日数", times: "回数", started_on: "開始日", ended_on: "終了日",
    usage: "用法", per_day: "1日の回数", interval_days: "服用間隔", drug_name: "薬品名", timings: "服用時点"};
  const groups = entries => {
    const reasons = new Map();
    for (const {row, fields, timings, target} of entries) {
      const rp = grid.rpOf(row);
      for (const field of fields) {
        if (!Object.hasOwn(labels, field)) continue;
        const refs = reasons.get(field) || new Map();
        const slots = field === "timings" ? ["waking", "morning", "noon", "evening", "bedtime"]
          .filter(key => timings?.includes(key)) : [];
        for (const timing of slots.length ? slots : [null]) {
          const input = timing ? rp.timingBoxes.find(box => box.name === "timing-" + timing) :
            field === "timings" ? rp.inputs.usage : row.inputs[field] || rp.inputs[field];
          // A marked packing time belongs to the drug, not the shared usage input.
          const id = target || input;
          if (input && !input.disabled && !refs.has(id)) {
            refs.set(id, {row, key: row.dataset.key, rp, input, timing, target});
          }
        }
        if (refs.size) reasons.set(field, refs);
      }
    }
    return reasons;
  };
  const match = (a, b) => a && b && a.row === b.row && a.key === b.key && a.rp === b.rp && a.input === b.input;
  const live = ref => grid.table.contains(ref.row) && grid.rpOf(ref.row) === ref.rp &&
    ref.row.dataset.key === ref.key && form.contains(ref.input) && !ref.input.disabled;
  const buttons = (panel, entries, {edition, current, heading, restoreFilter, summary}) => {
    const reasons = summary?.unlisted ? new Map([["unlisted", summary.unlisted]]) : groups(entries);
    const allowed = navigation.scope(), same = grid.sameEdition();
    if (!reasons.size) return [];
    const links = el("div", null, "rx-read-heading rx-change-reasons");
    links.dataset.panel = panel;
    for (const [field, targets] of reasons) {
      const refs = [...targets.values()];
      const title = summary?.title || labels[field] + "の変更";
      const button = el("button", summary ? title : title + (refs.length > 1 ? " " + refs.length + "件" : "") + "へ",
        "text-button rx-review-jump", {type: "button"});
      button.dataset.reason = field;
      links.append(button);
      button.onclick = () => {
        if (!form.contains(button) || !rxShown(button) || !navigation.ready() || !allowed() || grid.bulkDays) return;
        if (summary && !current()) return;
        const last = summary ? null : cursors.get(panel);
        const stale = last && (last.edition !== edition || !last.same());
        const start = last?.field === field ? refs.findIndex(ref => match(ref, last.ref)) : 0;
        const {lines, views, restoreComparison, position, comparisonList} = context(), view = lines.dataset.rxView;
        const stage = form.dataset.stage, input = !view || view === "order" ? position.field : null;
        const restoreView = view && view !== "order" ? views.bookmark() : null;
        const caret = input?.selectionStart != null && [input.selectionStart, input.selectionEnd, input.selectionDirection];
        const restorePage = navigation.bookmark(), filter = restoreFilter?.();
        const ports = new Set([grid.table.parentNode, summary?.comparison]);
        for (let node = button.parentNode; node; node = node.parentNode) ports.add(node);
        const scroll = [...ports].filter(Boolean).map(node => [node, node.scrollTop, node.scrollLeft]);
        const valid = () => !stale && same() && current() && (summary?.unlisted || refs.every(live));
        const fallback = (reason = "比較する薬か入力欄が変わりました。差分・確認で最新の内容を確認してください。", target) => {
          cursors.delete(panel);
          restoreComparison("review");
          return {heading: target || heading(), reason};
        };
        const origin = {label: "元の位置へ", change: true, actions: summary && controls, restorePage, restore: unchanged => {
          // Redrawing the same comparison keeps its list. A new source can have identical counts.
          if (summary && comparisonList !== context().comparisonList) {
            return fallback("比較する処方か資料の版が変わりました。最新の内容を確認してください。", navigation.notice);
          }
          // An edit retires the summary and its links. The original input can still be live.
          if (!unchanged || !(summary ? same() : valid()) ||
              input && (!position.edition() || !form.contains(input) || input.disabled)) return fallback();
          if (summary?.reason && !current() && !input && !restoreView) return fallback();
          filter?.();
          if (summary?.reason?.menu && !input) summary.reason.menu.open = true;
          if (input) revealEditorField(input);
          else if (summary && restoreView) {
            lines.closest(".tabbed-panel").reveal();
            views.show(view);
            if (!restoreView()) return fallback();
          } else if (summary) {
            lines.closest(".tabbed-panel").reveal();
            views.show("order");
          } else if (!restoreComparison(stage, view, restoreView)) return fallback();
          // While rechecking, the restored view is still a valid focus target even without a count button.
          let destination = input || form.querySelector('.rx-change-reasons[data-panel="' + panel + '"]')
            ?.querySelector('[data-reason="' + field + '"]') || (summary && restoreView && lines.querySelector(".rx-view-body"));
          // Before the first field is visited, the order switch is the stable page anchor.
          if (summary && !input && !restoreView && (!destination || !rxShown(destination))) {
            destination = views.bar.querySelector('[data-rx-view="order"]');
          }
          if (!destination || !form.contains(destination) || !rxShown(destination)) return fallback();
          return {field: destination, afterFocus: () => {
            if (caret) input.setSelectionRange?.(...caret);
            for (const [node, top, left] of scroll) {
              node.scrollTop = top;
              node.scrollLeft = left;
            }
            destination.scrollIntoView?.({block: "nearest", inline: "nearest"});
          }};
        }};
        let index = start;
        const go = delta => {
          if (!navigation.ready() || !allowed() || grid.bulkDays) return;
          if (index < 0 || !valid()) {
            navigation.clear();
            navigation.land(fallback());
            return;
          }
          const at = (index + delta + refs.length) % refs.length, ref = refs[at];
          // Missing medicines have no input. Mount their own heading before moving the
          // shared cursor, never a draft field at the same ordinal.
          const target = summary?.unlisted ? summary.mount(ref) : ref;
          if (!navigation.move(target, origin)) {
            target.dispose?.();
            return;
          }
          if (summary?.reason?.menu) summary.reason.menu.open = false;
          index = at;
          if (!summary) cursors.set(panel, {field, ref, same, edition});
          active?.dispose?.();
          controls.remove();
          active = {go, dispose: target.dispose || summary?.visit(ref)};
          if (target.panel) target.input.after(controls);
          if (summary) controls.append(navigation.back);
          else lines.prepend(controls);
          prev.hidden = next.hidden = refs.length === 1;
          controls.hidden = false;
          const reason = summary?.reason?.title, timing = ref.timing || ref.target?.timing;
          const slot = timing && (!reason || summary.reason.timings.length > 1) && rxTimings([timing]);
          const text = [reason || title, slot,
            (!reason || refs.length > 1) && (at + 1) + "/" + refs.length,
            summary?.reason?.notice].filter(Boolean).join("　");
          status.textContent = text;
          for (const [action, name] of [[prev, "前へ"], [next, "次へ"]]) action.setAttribute("aria-label", text + "　" + name);
          target.input.scrollIntoView?.({block: "center", inline: "nearest"});
        };
        go(0);
      };
    }
    return [links];
  };
  // Counts and current ordinals belong to this preview only. Never infer changes
  // from the visible page, a saved line number, or the number of instructions.
  const entry = (host, data, {rows, matches}, comparison, basis, unlisted, resumed) => {
    const result = data.entry_summary, turn = summaryTurn;
    if (!result || result.disabled) return;
    const {dispensing: prep, administration: admin, references} = result;
    const line = (name, items) => {
      if (items.length) host.append(el("strong", name), el("div", null, "", items));
    };
    const state = {not_fetched: acquisitionLabel("not_fetched"), loading: "照合中", failed: acquisitionLabel("fetch_failed")};
    const missing = [];
    if (resumed) missing.push(el("span", resumed, "hc-caution", {role: "status"}));
    if (unlisted?.items.length) {
      const title = "前回は残薬で交付なし　今回の記載を確認";
      const links = buttons("unlisted", [], {
        current: () => turn === summaryTurn && matches(), heading: () => host,
        summary: {comparison, unlisted: unlisted.items, title: title + " " + unlisted.items.length + "薬",
          reason: {title, timings: []}, mount: item => {
            const [input, ...notes] = rxUnlistedEvidence(item);
            const panel = el("section", null, "rx-evidence", {"aria-label": title}, input, ...notes);
            const place = () => {
              const rail = typeof getComputedStyle === "function" && getComputedStyle(comparison).display !== "none";
              const destination = rail ? comparison : host;
              if (panel.parentNode === destination) return;
              const focus = panel.contains(document.activeElement) && document.activeElement;
              if (rail) comparison.prepend(panel);
              else host.append(panel);
              if (focus) focus.focus({preventScroll: true});
            };
            place();
            const observer = typeof ResizeObserver === "function" && new ResizeObserver(place);
            if (observer) observer.observe(host);
            return {input, dispose: () => {observer?.disconnect?.(); panel.remove();}, panel};
          }},
      });
      missing.push(...links);
    }
    if (unlisted?.held.length) missing.push(el("details", null, "rx-entry-reasons",
      el("summary", "照合保留 " + unlisted.held.length + "件", "text-button rx-review-jump"), rxUnlistedHeld(unlisted.held)));
    if (unlisted && unlisted.status !== "ok") missing.push(el("span", rxUnlistedStatus(unlisted), "hc-quiet"));
    if (Object.hasOwn(state, result.status)) {
      line("調剤・服用", [el("span", state[result.status], "hc-quiet"), ...missing]);
      return;
    }
    if (!prep?.show_comparison || result.status !== "ready") return line("調剤", missing);
    const methods = [], dates = [], ordinals = rxEntryPositions(data.lines);
    // The wide comparison, narrow disclosure and spoken description share the same dates.
    const date = ({day, text}) => el("time", text, "", {datetime: day});
    const basisLine = note => {
      if (typeof note === "string") return {text: note, render: () => el("div", note)};
      const {timing, first, last, id, version} = note;
      const heading = "旧包のセット　" + timing, source = "現物記録" + id + "・第" + version + "版";
      const span = first === last ? first : first + "〜" + last;
      return {text: [heading, span, source].join("　"),
        render: () => el("div", null, "rx-entry-packet", el("strong", heading), "　",
          date({day: first, text: first}), first !== last ? ["〜", date({day: last, text: last})] : null,
          "　", el("span", source, "hc-quiet"))};
    };
    const jump = (panel, text, items, name, reason) => {
      const entries = items.map(item => ({row: item.row, fields: ["drug_name"], target: item}));
      return buttons(panel, entries, {
        current: () => turn === summaryTurn && matches(), heading: () => comparison,
        summary: {comparison, title: text, reason, visit: ({row, target}) => {
          const {info, timing} = target, notes = basis(target).map(basisLine);
          const time = reason ? timing && reason.timings.length > 1 && rxTimings([timing]) : rxTimings(info.timings);
          const heading = [info.drug_name, time, name].filter(Boolean).join("　");
          if (reason?.bounds.length) {
            const label = "変更の期間", bounds = reason.bounds;
            notes.unshift({text: [label, ...bounds.map(b => b.text)].join("　"),
              render: () => el("div", null, "rx-entry-effective", el("strong", label), bounds.map(b => ["　", date(b)]))});
          }
          const details = () => el("div", null, "rx-entry-basis", el("strong", heading), notes.map(n => n.render()));
          const side = details(), input = row.inputs.drug_name;
          const inline = reason ? el("details", null, "rx-entry-basis",
            el("summary", "変更の内訳", "text-button rx-review-jump"), notes.map(n => n.render())) : details();
          const previous = input.getAttribute("aria-description");
          const description = [previous, heading, ...notes.map(n => n.text)].filter(Boolean).join("　");
          input.setAttribute("aria-description", description);
          if (!reason) inline.tabIndex = 0;
          row.querySelector(".rx-c-name").append(controls, inline);
          comparison.prepend(side);
          comparison.scrollTop = 0;
          return () => {
            controls.remove();
            inline.remove();
            side.remove();
            if (input.getAttribute("aria-description") !== description) return;
            if (previous != null) input.setAttribute("aria-description", previous);
            else input.removeAttribute("aria-description");
          };
        }},
      });
    };
    const count = (name, n, bucket) => {
      if (!Number.isSafeInteger(n) || n < 1) return;
      const text = name + " " + n + "薬", items = references?.[bucket];
      const targets = new Map();
      if (Array.isArray(items) && items.length === n) for (const item of items) {
        const position = ordinals.get(item?.position), row = rows[position - 1], line = data.lines[position - 1];
        if (!position || !row || line.drug_name !== item.drug_name ||
            line.rp_no !== item.rp_no || item.bucket !== bucket) break;
        targets.set(row, {...item, position});
      }
      if (targets.size === n) {
        const links = jump(bucket, text, [...targets].map(([row, info]) => ({row, info})), name);
        if (links.length) return methods.push(...links);
      }
      methods.push(el("span", text));
    };
    count("方法は前回どおり", prep.same_count);
    count("変更", prep.changed_count, "dispensing_changed");
    count("今回のみ", prep.new_only_count, "new_only");
    count("比較不能", prep.uncomparable_count, "dispensing_uncomparable");
    count("うち残薬調整", prep.residual_adjustment_count, "residual_adjustment");
    const detail = rxEntryChanges(data, rows, ordinals);
    if (detail?.notice) methods.push(el("span", detail.notice, "hc-quiet"));
    if (detail?.units) {
      const {counts, units} = detail;
      const total = [counts.instruction_count && counts.instruction_count + "指示",
        counts.diff_count && "差分 " + counts.diff_count + "件"].filter(Boolean).join("・");
      const impact = ["対象 " + counts.affected_drug_count + "薬", counts.affected_timing_count &&
        counts.affected_timing_count + "時点"].filter(Boolean).join("・");
      const multiple = units.length > 1;
      const menu = multiple && el("details", null, "rx-entry-reasons",
        el("summary", total + "　" + impact, "text-button rx-review-jump"));
      const list = multiple && el("ol", null, "rx-differences");
      if (menu) {
        menu.append(list);
        methods.push(menu);
      }
      const names = new Set(), repeated = new Set();
      for (const {drug_name} of data.lines) {
        if (names.has(drug_name)) repeated.add(drug_name);
        names.add(drug_name);
      }
      units.forEach(({group, items, detail, missed, valid}, i) => {
        const title = valid ? rxEntryReasonTitle(group, detail) : "";
        const {starts_on: start, ends_on: end, first_timing: first, last_timing: last} = group.effective_period || {};
        const boundary = (day, slot, suffix) => day && {day, text: day + (RX_TIMINGS[slot] || "") + suffix};
        const bounds = valid ? [boundary(start, first, "から"), boundary(end, last, "まで")].filter(Boolean) : [];
        const drug = items[0]?.info.drug_name;
        const firstDrug = drug && (repeated.has(drug) ? items[0].row.drugLabel + " " : "") + drug;
        const affected = firstDrug ? firstDrug + (group.drug_count > 1 ? " ほか" + (group.drug_count - 1) + "薬" : "") :
          group.drug_count + "薬";
        const notice = items.length && missed && missed + "薬の移動先は未確認";
        const label = [multiple && counts.diff_count && counts.instruction_count && (group.proved ? "指示" : "差分"),
          title, multiple ? affected : total + "・" + group.drug_count + "薬",
          ...bounds.map(b => b.text), notice]
          .filter(Boolean).join("　");
        const links = items.length && jump("change-" + i, label, items, title, {title, menu, notice, bounds, timings: group.timings});
        const link = links?.length ? links[0] : el("span", label + "　移動先を照合できません", "hc-quiet");
        if (list) list.append(el("li", null, "", link));
        else methods.push(link);
      });
    }

    // A prior-only position must never open a current drug with the same ordinal.
    const prior = result.previous_only;
    if (prior?.total_count > 0 && prior.items?.length === prior.total_count) {
      const items = prior.items.filter(({source}) => !unlisted?.keys.has(
        rxUnlistedKey({source_prescription_id: source?.prescription_id, source_prescription_version: source?.version,
          source_position: source?.position}))).map(({source, drug_name, label, state}) => {
        const where = source && ["前回" + source.position + "行目", source.version && "第" + source.version + "版"].filter(Boolean);
        // A missing mark already contains the complete server wording. Keep
        // the explicit unresolved label if the sources disagree.
        const complete = state === "not_in_current" && data.marks?.missing?.some(mark =>
          mark.state === "missing" && mark.position === source?.position && mark.text === drug_name);
        return el("li", [where?.join(" "), drug_name, !complete && label].filter(Boolean).join("　"));
      });
      if (items.length) methods.push(el("details", null, "", el("summary", "前回分の確認 " + items.length + "件", "text-button rx-review-jump"),
        el("ul", null, "rx-differences", items)));
    }
    line("調剤", [...methods, ...missing]);
    if (!admin) return;
    if (Object.hasOwn(state, admin.status)) dates.push(el("span", state[admin.status], "hc-quiet"));
    else if (admin.status === "ready") {
      for (const group of admin.start_date_groups || []) {
        const {started_on: day, show_year: year, rp_count: n, positions} = group;
        if (!/^\d{4}-\d\d-\d\d$/.test(day) || !n || !positions?.length) continue;
        const applied = positions.every(pos => data.lines[ordinals.get(pos) - 1]?.started_on === day);
        const date = day.slice(year ? 0 : 5).split("-").map(Number).join("/");
        dates.push(el("span", (applied ? "前回の続き " : "継続候補 ") + date + "から " + n + "剤"));
      }
      const individual = references?.admin_individual;
      const specified = Array.isArray(individual) && individual.length === admin.individual_count &&
        individual.every(ref => data.lines[ordinals.get(ref.position) - 1]?.started_on);
      for (const [name, n] of [[specified ? "個別指定" : "個別確認", admin.individual_count],
        ["未決", admin.undecided_count], ["臨時", admin.temporary_count], ["継続対象外", admin.excluded_count]]) {
        if (n > 0) dates.push(el("span", name + " " + n + "剤"));
      }
    }
    line("服用", dates);
  };
  return {buttons, entry, clear, clearSummary: () => {summaryTurn++; if (active?.dispose) clear();},
    reset: () => {clear(); cursors.clear();}};
}

// The origin lives only in this editor. Editing may redraw the origin, so the
// owner resolves it again on an explicit return, without repeating a confirmation.
function rxInputNavigation(form, patientId, bookmark, context) {
  const grid = form.grid;
  const back = el("button", null, "text-button rx-input-back", {type: "button", hidden: true});
  const notice = el("p", "", "hc-caution", {role: "status", hidden: true});
  let point = null, moving = false, arrival = null, blocked = false;
  const editors = () => [grid.prepInput, grid.instructionInput, grid.medication?.editing].filter(Boolean);
  form.addEventListener("focusin", ({target}) => {
    if (!moving && target !== arrival) arrival = null;
    if (!notice.hidden && point?.origin.canRestore?.()) notice.hidden = true;
  });
  const clear = (keepChanges = false) => {
    if (!keepChanges) changes.reset();
    point?.dispose?.();
    point = arrival = null;
    blocked = false;
    back.hidden = notice.hidden = true;
  };
  const refreshOrigin = () => {
    if (point?.origin.valid && !point.origin.valid()) clear(true);
  };
  // The request to close an editor has no purpose once every editor is closed.
  grid.editorClosed = () => {
    if (!blocked || editors().length) return;
    blocked = false;
    notice.hidden = true;
  };
  // A loss of write access can still be announced in the active editor.
  const canFocus = options => !document.hidden && !document.documentElement?.hidden && !form.rxComposing &&
    !grid.pendingChoice(options) && ![...document.body.querySelectorAll("dialog[open]")].some(dialog => !dialog.contains(form)) &&
    grid.changeScope()();
  const ready = options => canFocus(options) && rxCanEnter(patientId);
  const focus = input => {
    input.focus({preventScroll: true});
    input.scrollIntoView?.({block: "nearest", inline: "nearest"});
  };
  const explain = (text, heading) => {
    blocked = false;
    notice.textContent = text;
    notice.hidden = false;
    if (heading) {
      heading.tabIndex = -1;
      focus(heading);
    }
  };
  const land = ({field, heading, reason, handled, afterFocus}) => {
    if (handled) return;
    if (field && form.contains(field) && rxShown(field)) {focus(field); afterFocus?.();}
    else explain(reason || "対象の薬か指示が変わりました。表示を確認してください。", heading);
  };
  const scope = () => {
    const allowed = grid.changeScope(), level = hc.meta?.write_level, resident = hc.resident;
    return () => allowed() && level === hc.meta?.write_level && resident === hc.resident;
  };
  // One return button follows its owner. A different tab, view or table page
  // can hide the visited row without ending the comparison.
  const placeBack = () => {
    if (!point) return;
    const actions = point.origin.actions;
    const besideRow = actions && form.contains(actions) && rxShown(actions) &&
      (context().lines.dataset.rxView || "order") === "order" && !actions.closest("tr")?.dataset.pageAway;
    if (besideRow) {
      if (back.parentNode !== actions) actions.append(back);
    } else if (back.parentNode !== notice.parentNode) notice.before(back);
  };
  const remember = position => {
    point = position;
    point.dispose = point.origin.visit?.();
    placeBack();
    back.textContent = point.origin.change ? point.origin.label : point.origin.label + "に戻る";
    back.hidden = false;
  };
  // A redraw can detach the original detail field while the instruction stays open.
  const editorField = input => input && !form.contains(input) ?
    grid.instructionPanel.querySelector('[name="ix_kind"]') : input;
  const explainEditing = origin => {
    const name = editors()[0].rxName?.();
    explain((name ? name + "を編集中です。" : "") + "編集中の指示を反映するか、「やめる」を選んでから、別の指示を開いてください。");
    notice.append(el("button", "編集欄へ移る", "text-button", {type: "button", onclick: () => {
      const input = editorField(editors()[0]);
      if (input) move({input}, origin);
    }}));
    blocked = true;
  };
  const move = (ref, origin, required = false) => {
    if (!ready()) return false;
    const target = rxInputTarget(grid, ref);
    if (!target || !form.contains(target.input) || target.input.disabled) {
      explain("対象の薬か指示が変わりました。元の表示で対象を確認してください。", origin?.heading);
      return false;
    }
    // The instruction already being edited is only focused again, keeping what was entered.
    const item = ref.item || target.input.prepItem || target.input.rxItem;
    const same = item && editorField(editors().find(editor => editor.rxItem === item));
    if (target.open && !same && editors().length) {
      explainEditing(origin);
      return false;
    }
    // Validating the same open editor must not replace its search or page bookmark.
    const revisiting = target.revisit && point?.required && point.input === target.input && point.current() && point.sameEdition();
    if (!revisiting) {
      // Keep just the other tour's bookmark, even when F8 and comparison
      // alternate many times. Ordinary links keep only a required bookmark.
      const other = [point, point?.previous].find(saved => required ? saved?.origin.change : saved?.required);
      const previous = other && {...other, previous: null};
      clear(true);
      if (!required && !origin?.change) changes.clear();
      if (origin) remember({origin, required, previous, sameEdition: grid.sameEdition(),
        restorePage: origin.restorePage || bookmark(), current: scope()});
    }
    // Revealing a tab or opening an instruction may itself synchronously focus
    // a control. Visiting an optional comparison must not start an error tour.
    moving = true;
    try {
      revealEditorField(same || target.input);
      // A material opens on its own field and returns to the table when the editor closes.
      // The open editor itself finds the field of another material.
      const opened = target.open && (!same || ref.component) && target.open(restore);
      const field = ref.component && opened || same || (target.open ? editors()[0] : target.input);
      arrival = field;
      if (required && point) point.input = arrival;
      if (field) focus(field);
      return Boolean(field);
    } finally {moving = false;}
  };
  const restore = () => {
    refreshOrigin();
    if (!point || !ready() || !point.current()) return false;
    const {origin, sameEdition, restorePage, previous} = point;
    const same = sameEdition();
    // Keep both the page and the return point until the destination can open.
    if (same && origin.canRestore && !origin.canRestore()) {
      explain(grid.bulkDays ? "日数を反映するか、一括入力をやめてください。" :
        "編集中の指示を反映するか、「やめる」を選んでください。");
      return false;
    }
    clear(true);
    if (!same || !previous?.origin.change) changes.clear();
    if (same) restorePage();
    moving = true;
    try {land(origin.restore(same));} finally {moving = false;}
    if (!point && same && previous?.current() && previous.sameEdition()) remember(previous);
    return true;
  };
  back.onclick = restore;
  const changes = rxChangeNavigation(form, context, {scope, ready, move, land, clear, bookmark, notice, back});
  return {back, notice, changes, canFocus, ready, scope, move, restore, land, explain, clear, placeBack, refreshOrigin,
    visitingChange: () => moving && point?.origin.change, arriving: field => moving || arrival === field};
}

// This is the scan, not a previous prescription or a candidate for linking. Display
// changes to the proposed lines without replacing, filtering or renumbering the inputs.
function rxReadComparison(form, source, equal, navigation) {
  const {draft, originals, ids, names} = source, grid = form.grid;
  const label = draft.source_kind === "techo" ? "電子お薬手帳QR" : "処方せんQR";
  const heading = el("h3", label + "と入力中の違い");
  const count = el("span", "", "hc-quiet");
  const filter = el("button", "全件", "text-button", {type: "button"});
  const details = el("div", null, "rx-read-header");
  const list = el("ol", null, "rx-read-changes");
  const node = el("section", null, "rx-read-comparison", {"aria-label": heading.textContent},
    el("div", null, "rx-read-heading", heading, count, filter), details, list);
  // A dispensing date is not an issue date. It never stands in for one in this comparison.
  const fields = Object.entries({...RX_READ_HEADER, ...(draft.source_kind === "rx" ? {issued_on: "交付日"} : {})})
    .map(([key, title]) => ({title, input: rxInput(form, key), before: draft.record[key] || ""}));
  const headerChanges = () => fields.filter(({input, before}) => before !== input.value.trim());
  let all = false, entries = [], dirty = true;
  const links = new Map();
  const link = (text, input) => {
    const button = el("button", text, "text-button", {type: "button", onclick: () => {
      if (!navigation.ready() || links.get(input) !== button || !rxShown(button)) return;
      const filterAtJump = all;
      navigation.move({input}, {label: label + "との差", restore: same => {
        all = filterAtJump;
        dirty = true;
        node.closest(".tabbed-panel").reveal();
        show();
        const field = same && links.get(input);
        return {field, heading, reason: !same ? "処方の版が変わりました。資料と入力を確認してください。" :
          !form.contains(input) ? "元の入力欄は外されています。資料と入力を確認してください。" :
            "この欄の差は解消し、現在の一覧にはありません。"};
      }});
    }});
    links.set(input, button);
    return button;
  };
  const evidence = draft.record.lines.map((line, index) => draft.checks.filter(check =>
    check.line === index + 1 || check.rp && check.rp === line.rp_no));
  const originalRps = originals.map(row => grid.rpOf(row));
  const snapshot = () => {
    const prep = grid.collect(), valuesByRow = new Map();
    let position = 0;
    for (const rp of grid.rps()) {
      const directions = rp.values();
      for (const row of grid.rowsOf(rp)) {
        const named = row.inputs.drug_name.value.trim();
        if (!named && !ids.has(row) && !grid.needsName(row)) continue;
        const entry = named ? prep.lines[position++] : {...rxDrugValues(row), ...directions};
        // Neither a fresh selection token nor the renumbering of a surviving rp changes the original text.
        const {selection_digest, rp_no, ...line} = entry;
        valuesByRow.set(row, {...line, prep: rxPrepDetails(line, named ? position : 0, prep)});
      }
    }
    return valuesByRow;
  };
  const initial = snapshot();
  const summary = (line, name = line.drug_name) => [
    name || "薬名未確定", rxDose(line) || "用量未確定", !line.dosage?.potency && "力価区分未確定",
    rxShownForm(line), line.usage || "用法未確定", ...rxUsageDetails(line), rxLineCount(line),
    line.direction?.form === "1" && !line.days && "日数未確定",
    line.direction?.form === "2" && !line.times && "回数未確定",
    rxPeriodText(line.started_on, line.ended_on), ...line.prep, line.comment,
  ].filter(Boolean).join(" ・ ");
  let reasonLinks;
  const changedFields = ({row, now}) => {
    const first = initial.get(row), fields = [];
    if (first && now) {
      if (first.dosage.amount !== now.dosage.amount) fields.push("amount");
      for (const key of ["drug_name", "usage", "per_day", "days", "times", "interval_days", "started_on", "ended_on"]) {
        if (first[key] !== now[key]) fields.push(key);
      }
      const timings = [...new Set([...(first.timings || []), ...(now.timings || [])])]
        .filter(key => Boolean(first.timings?.includes(key)) !== Boolean(now.timings?.includes(key)));
      if (timings.length) fields.push("timings");
      return {row, fields, timings};
    }
    return {row, fields};
  };
  const show = () => {
    if (!dirty) return;
    dirty = false;
    links.clear();
    const visible = entries.filter(entry => all || entry.changed);
    const excluded = entries.filter(entry => !entry.now).length;
    count.textContent = (all ? "全件" : "変更だけ") + "　表示対象外 " + (entries.length - visible.length) + "薬・外した薬 " + excluded + "件";
    filter.textContent = all ? "変更だけ" : "全件";
    filter.hidden = !entries.length;
    details.replaceChildren(...headerChanges().map(({input, title, before}) => {
      const target = link(title + "へ", input);
      return el("div", null, "", target, label + "　" + (before || "読取値なし") + "　入力中　" + (input.value.trim() || "空欄"));
    }));
    // One link per current group, including after a split or join. A shared
    // instruction is not a separate change to every drug in that group.
    for (const rp of grid.rps()) {
      const notes = source.sharedInstructions(rp);
      if (!notes.length) continue;
      const target = link(rp.getAttribute("aria-label") + "の用法へ", rp.inputs.usage);
      details.append(el("div", null, "hc-caution", target, notes.join("　")));
    }
    const revision = grid.displayRevision(), version = draft.source_version;
    const reasons = navigation.changes.buttons("origin_diff", visible.map(changedFields), {
      edition: version, heading: () => heading,
      current: () => form.contains(node) && draft.source_version === version && revision({allowCalculatedEnd: true}),
      restoreFilter: () => {
        const saved = all;
        return () => {if (all !== saved) filter.onclick();};
      },
    });
    reasonLinks?.remove();
    [reasonLinks] = reasons;
    if (reasonLinks) node.insertBefore(reasonLinks, list);
    list.replaceChildren(...visible.map(({row, index, now, evidenceText, moved}) => {
      const first = initial.get(row), original = draft.record.lines[index];
      const target = now ? link(row.drugLabel + "へ", row.inputs.drug_name) : el("b", "外した薬");
      const before = original ? label + " 剤" + original.rp_no + "・元の" + (index + 1) + "行目　" +
        summary(first, names[index]) : "追加した薬";
      const after = now ? "入力中　" + summary(now) : "";
      const code = first && now && (first.drug_code !== now.drug_code || first.code_system !== now.code_system);
      return el("li", null, "", target, moved ? el("span", "並び・剤を変更") : null,
        el("p", before), evidenceText ? el("p", evidenceText, "hc-caution") : null, now ? el("p", after) : null,
        code ? el("p", "薬品コード　" + (first.drug_code || "未確定") + " → " + (now.drug_code || "未確定")) : null);
    }));
    if (!visible.length) list.append(el("li", "変更した薬はありません。", "hc-quiet"));
  };
  filter.onclick = () => {all = !all; dirty = true; show();};
  const refresh = () => {
    const current = snapshot(), sameGroup = row => grid.rpOf(row) === originalRps[ids.get(row) - 1];
    const kept = originals.filter(row => current.has(row) && sameGroup(row));
    let at = 0;
    entries = [...current].map(([row, now]) => {
      const index = ids.get(row) - 1, first = initial.get(row);
      const moved = first && (!sameGroup(row) || kept[at++] !== row);
      const checks = (evidence[index] || []).filter(c => !(c.rp && c.kind === "instruction_unresolved"));
      const evidenceText = checks.map(rxReadText).filter(Boolean).join("　");
      const uncertain = !now.drug_name || !now.direction.code || !now.direction.form || !now.dosage.amount || !now.dosage.unit ||
        !now.dosage.potency || now.direction.form === "1" && !now.days || now.direction.form === "2" && !now.times ||
        checks.some(c => ["drug_conflict", "drug", "material", "amount", "quantity", "form", "instruction_unresolved"].includes(c.kind) ||
          c.kind === "drug_name" && !c.read || c.kind === "usage" && c.source !== "name");
      return {row, index, now, moved, evidenceText,
        changed: !first || moved || uncertain || !equal(first, now) || names[index] !== now.drug_name};
    });
    for (const row of originals) if (!current.has(row)) {
      const index = ids.get(row) - 1;
      entries.push({row, index, changed: true, evidenceText: evidence[index].map(rxReadText).filter(Boolean).join("　")});
    }
    dirty = true;
    if (form.dataset.stage === "review") show();
    return {drugs: entries.filter(entry => entry.changed).length, header: headerChanges().length};
  };
  return {node, refresh, show, heading};
}

// Only references from this prescription survive a redraw. A corrected
// control still has a place in the validator's order. If it was removed,
// continue from its nearest surviving neighbour in the requested direction.
function rxReadFocus(form, source, problems, rail, {equal, navigation, refreshProblems, next}) {
  const grid = form.grid, tools = grid.count.parentNode;
  const status = el("span", "", "rx-read-status", {role: "status", "aria-atomic": "true"});
  const announcement = el("span", "", "sr-only", {role: "status", "aria-atomic": "true"});
  const controls = ["Shift+F8", "F8"].map((key, index) => {
    const long = el("span", "", "rx-read-long"), short = el("span", "", "rx-read-short");
    const button = el("button", "", "text-button rx-read-" + (index ? "next" : "prev"),
      {type: "button", "aria-keyshortcuts": key, onclick: () => move(!index)}, long, short);
    return {button, key, long, short};
  });
  const bar = el("div", null, "rx-read-bar");
  tools.insertBefore(bar, grid.count);
  bar.append(grid.count, status, ...controls.map(entry => entry.button), announcement);
  let comparison = source && rxReadComparison(form, source, equal, navigation);
  if (comparison) rail.prepend(problems.summary, comparison.node);
  // Only the two untouched prompts of a blank prescription can be visited
  // without opening the error list. Clearing an answer is an edit.
  const prompts = new Set();
  if (!source && !grid.record) {
    prompts.add(form.querySelector('[name="issued_on"]'));
    prompts.add(grid.rows()[0]?.inputs.drug_name);
  }
  let issues = [], cursor = null, marked = false, untouched = null;
  // The same destinations block submission and stay reachable by F8. Only
  // fields the operator can resolve belong in the input count.
  const issueCounts = items => {
    const corrections = items.filter(issue => issue.pharmacistTarget).length;
    const inputs = items.length - corrections;
    const total = [corrections && "薬剤師の訂正が必要" + (corrections > 1 ? `（${corrections}件）` : ""),
      (inputs || !corrections) && `要入力${inputs}件`].filter(Boolean).join("・");
    return {corrections, inputs, total};
  };
  let finder = null;
  const watchIssues = listener => {
    finder = listener;
    return () => {if (finder === listener) finder = null;};
  };
  // The finder and the tour use the same validated list, even after a
  // preparation button has been replaced without changing the prescription.
  const currentIssues = ({recheck = false} = {}) => {
    if (recheck || issues.some(issue => !form.contains(issue.input))) refreshProblems();
    return issues;
  };
  const place = () => {
    const parent = tools.hidden ? next : tools;
    if (bar.parentNode !== parent) parent.prepend(bar);
    bar.hidden = tools.hidden && !issues.length;
    grid.count.hidden = tools.hidden;
  };
  const remember = index => {
    const refs = issues.map(issue => issue.ref);
    cursor = {ref: refs[index], before: refs.slice(0, index).reverse(), after: refs.slice(index + 1),
      edition: grid.sameEdition()};
  };
  const relocate = order => {
    if (!cursor) return;
    if (!cursor.edition()) {cursor = null; return;}
    const {ref} = cursor;
    const index = issues.findIndex(issue => rxSameReference(issue.ref, ref));
    if (index >= 0) {remember(index); return;}
    const at = order.get(ref.item || ref.input);
    if (at === undefined || ref.row && ref.row.dataset.key !== ref.key) return;
    const split = issues.filter(({ref}) => order.get(ref.item || ref.input) < at).length;
    const refs = issues.map(issue => issue.ref);
    cursor.before = refs.slice(0, split).reverse();
    cursor.after = refs.slice(split);
  };
  // Keep all validation results, but visit the required field before a
  // confirmation that cannot yet be performed.
  const available = issue => !issue.input.rxPrerequisite?.();
  const issueFor = (ref, items = issues) => items.find(issue => rxSameReference(issue.ref, ref));
  const destination = (reverse, items = issues) => {
    if (cursor?.edition()) {
      for (const ref of reverse ? cursor.before : cursor.after) {
        const hit = issueFor(ref, items);
        if (hit && available(hit)) return hit;
      }
    }
    return reverse ? items.findLast(available) : items.find(available);
  };
  const fieldName = issue => issue && (issue.pharmacistTarget || issue.input.dateName ||
    issue.input.rxFieldName || issue.recheck && "再確認");
  const placeName = issue => [issue.prefix?.trim(), fieldName(issue) || issue.input.getAttribute("aria-label") ||
    issue.input.closest("label")?.querySelector("span")?.textContent || "要入力の欄"].filter(Boolean).join("　");
  // This paragraph is attached only while validation is holding the whole comparison.
  // Following F8 changes its destination even when there has been no new edit.
  const held = el("p", null, "hc-quiet");
  const comparisonHint = (items, target = destination(false, items)) => {
    const {corrections} = issueCounts(items);
    const editing = blockingInput();
    const reason = corrections ? "比較を保留しています。確定権限のある薬剤師に訂正を依頼してください。" :
      "必要な欄を入力すると、前回との違いが表示されます。";
    if (editing) {
      const action = editing === grid.bulkDays ? "「日数を反映」か「一括入力をやめる」を選んでください。" :
        "編集中の指示を反映するか、「やめる」を選んでください。";
      held.textContent = (corrections ? reason : "比較を保留しています。") + action;
      return held;
    }
    const input = target?.pharmacistTarget && items.find(item => !item.pharmacistTarget && available(item));
    const next = target ? "次の確認先は" + placeName(target) + "（F8）です。" : "";
    held.textContent = reason + next + (input ? placeName(input) + "も確認してください。" : "");
    return held;
  };
  const title = ({input, prefix, text}, labelled = false) => {
    // A numbered caption already identifies the field. Keep its dose comparison or supplement type.
    const name = labelled ? input.rxFieldDetail :
      input.getAttribute("aria-label") || prefix || input.closest("label")?.querySelector("span")?.textContent;
    return [name, text].filter(Boolean).join("　");
  };
  const label = () => {
    const targets = [destination(true), destination(false)];
    if (held.parentNode && issues.length) comparisonHint(issues, targets[1]);
    const shared = targets[0] === targets[1];
    const correctionPair = !shared && targets.some(issue => issue.pharmacistTarget);
    const fieldBase = issue => issue?.input.rxFieldBase || fieldName(issue);
    const names = targets.map(issue => fieldName(issue) || correctionPair && "要入力");
    // With one destination, distinguish it from the current field only while both are actionable.
    const other = shared ? cursor?.edition() && issueFor(cursor.ref) : targets[0];
    const base = fieldBase(targets[1]);
    const sameFieldName = base && other && available(other) && fieldBase(other) === base;
    const numbered = sameFieldName && other.prefix !== targets[1].prefix;
    const pair = !shared && (numbered || correctionPair ||
      names[0] !== names[1] && (sameFieldName || targets.every(issue => issue.recheck)));
    bar.classList.toggle("rx-read-pair", Boolean(pair));
    const transfer = shared && targets[1] && document.activeElement === controls[0].button;
    for (const [index, {button, key, short, long}] of controls.entries()) {
      const issue = targets[index];
      button.hidden = !issue || shared && !index;
      if (button.hidden) continue;
      const name = names[index], where = numbered && issue.prefix?.trim();
      const compact = where ? where + " " + name + "へ" :
        !index && !pair ? "前へ" : name ? name + "へ" : shared ? "未入力へ" : "次へ";
      const caption = correctionPair ? (index ? "次は" : "前は") + compact :
        pair ? (index ? "次の欄　" : "前の欄　") + compact :
        index && name && !shared ? "次は" + compact : compact;
      const shortcuts = shared ? "F8 Shift+F8" : key;
      if (short.textContent !== compact) short.textContent = compact;
      if (long.textContent !== caption) long.textContent = caption;
      const target = title(issue, Boolean(where));
      button.title = caption + "（" + shortcuts.replace(" ", " / ") + "）　" + target;
      button.setAttribute("aria-keyshortcuts", shortcuts);
      button.setAttribute("aria-label", caption + "　" + target);
    }
    if (transfer) controls[1].button.focus({preventScroll: true});
  };
  // A pending edit is never replaced by navigation. An untouched instruction
  // opened by this very tour may stay open while visiting a line field.
  const pending = () => grid.prepInput || grid.instructionInput || grid.bulkDays;
  const blockingInput = target => [grid.prepInput, grid.instructionInput, grid.bulkDays]
    .find(input => input && input !== untouched && input !== target);
  const ready = target => navigation.ready() && !blockingInput(target);
  const focus = (issue, trigger, origin, reverse = false) => {
    if (!issue || trigger && problems.linkFor(issue.input) !== trigger) return;
    let index = currentIssues().findIndex(entry => rxSameReference(entry.ref, issue.ref));
    const required = issues[index]?.input.rxPrerequisite?.();
    if (required) index = issues.findIndex(entry => entry.input === required);
    const live = issues[index];
    if (!live) return;
    // A row-level server error can still point at an item being edited.
    // Return to that editor without treating its unsaved changes as untouched.
    const editing = live.ref.item && [grid.prepInput, grid.instructionInput]
      .find(input => input && (input.prepItem || input.instructionItem) === live.ref.item);
    if (!ready(editing || live.input)) return;
    const {corrections, total} = issueCounts(issues);
    const labelBack = corrections ? (trigger ? "確認事項の一覧" : "注意事項") : (trigger ? "入力エラー" : "要入力の件数");
    const back = origin || {label: labelBack, restore: same => {
      // F8 also works outside the lines tab. When no issue remains the count moves back there.
      if (trigger && comparison) comparison.node.closest(".tabbed-panel").reveal();
      else if (bar.hidden) grid.table.closest(".tabbed-panel").reveal();
      const current = same && issues.find(entry => rxSameReference(entry.ref, issue.ref));
      const field = trigger ? current && problems.linkFor(current.input) : same && controls[reverse && !controls[0].button.hidden ? 0 : 1].button;
      const heading = trigger && comparison ? (problems.summary.hidden ? comparison.heading : problems.summary) : status;
      return {field, heading, reason: corrections ? "この項目は現在の確認事項にありません。" :
        !issues.length ? "現在、入力エラーはありません。" :
        "この欄は現在の要入力の一覧にありません。"};
    }};
    const target = editing ? {input: editing.prepField?.(live.part) || editing, revisit: !origin} : live;
    if (live.pharmacistTarget && !marked) mark();
    if (!navigation.move(target, back, true)) return;
    if (live.pharmacistTarget) {
      // Reveal the reason as well when it fits, keeping the focused button visible at high zoom.
      problems.messageFor(live.input)?.scrollIntoView?.({block: "nearest", inline: "nearest"});
      live.input.scrollIntoView?.({block: "nearest", inline: "nearest"});
    }
    if (live.open && !editing) untouched = pending();
    remember(index);
    label();
    announcement.textContent = total + "　" + title(live);
  };
  const track = ({target}) => {
    if (navigation.arriving(target)) return;
    const index = issues.findIndex(issue => issue.input === target);
    if (index >= 0) {remember(index); label();}
    else if (held.parentNode && issues.length && target === grid.bulkDays) comparisonHint(issues);
  };
  form.addEventListener("focusin", track);
  grid.instructionTargetsChanged = () => {untouched = null;};
  for (const type of ["input", "change", "keyup", "focusout"]) form.addEventListener(type, event => {
    if (type === "input" || type === "change") prompts.delete(event.target);
    // A native date may still be empty while a segment is being edited.
    if (!untouched || (type === "keyup" || type === "focusout") && !event.target.validity?.badInput) return;
    if (event.target.closest?.(".rx-prep-editor, .rx-instruction-editor")) untouched = null;
  });
  const mark = (jump = false) => {
    marked = true;
    const allowed = navigation.scope();
    const label = issues.some(issue => issue.pharmacistTarget) ? "保存前の確認事項" : undefined;
    problems.show(issues, {label, focus: jump && !comparison, jump: (issue, link) => {
      if (allowed() && problems.summary.contains(link)) focus(issue, link);
    }});
  };
  const refresh = (current, order, jump = false) => {
    source?.relocate();
    issues = current;
    next.classList.toggle("rx-needs-input", Boolean(issues.length));
    if (untouched !== pending()) untouched = null;
    announcement.textContent = "";
    relocate(order);
    place();
    const {drugs = 0, header = 0} = comparison?.refresh() || {};
    const {inputs, corrections, total} = issueCounts(issues);
    const rechecks = issues.filter(issue => issue.recheck).length, missing = inputs - rechecks;
    const difference = (drugs ? "・差を確認" + drugs + "薬" : "") + (header ? "・受付の変更" + header + "件" : "");
    const breakdown = `不足${missing}件・再確認${rechecks}件`;
    const text = total + (rechecks ? "（" + breakdown + "）" : "") + difference;
    if (status.getAttribute("aria-label") !== text) {
      status.setAttribute("aria-label", text);
      status.dataset.missingCount = String(missing);
      status.dataset.recheckCount = String(rechecks);
      const short = drugs + header ? (corrections ? total : "要" + inputs + "件") + "・差" + (drugs + header) + "件" : total;
      status.replaceChildren(el("span", total + difference, "rx-read-long", rechecks ? [el("br"), breakdown] : null),
        el("span", short, "rx-read-short", rechecks ? [el("br"), `不足${missing} 再確認${rechecks}`] : null));
    }
    label();
    finder?.(issues);
    if (marked || (jump && issues.length)) mark(jump);
    if (jump && comparison && issues.length) focus(issues[0]);
    else if (jump && issues.length === 1) {
      // Opening a preparation or instruction editor creates a pending edit, not just a focus change.
      const [issue] = issues;
      if (!issue.pharmacistTarget && !issue.open && issue.input?.matches("input, select, textarea")
          && !issue.input.disabled && !issue.input.readOnly) focus(issue);
    }
    return issues.length > 0;
  };
  function move(reverse) {
    if (!ready() || !currentIssues().length) return;
    if (!marked && issues.some(({input, ref}) => !prompts.has(input) || input.value || input.validity?.badInput ||
        ref.row && (ref.row.composingDrug || grid.needsName(ref.row)))) mark();
    focus(destination(reverse), null, null, reverse);
  }
  const key = event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return false;
    if (event.key === "F8" && issues.length && ready()) {
      event.preventDefault();
      if (!event.repeat) {
        track(event);
        move(event.shiftKey);
      }
      return true;
    }
    if (event.key !== "Escape" || !navigation.arriving(event.target) || !navigation.restore()) return false;
    event.preventDefault();
    return true;
  };
  const review = () => {
    comparison?.show();
    if (comparison && issues.length && !marked) mark();
  };
  const reset = () => {
    cursor = untouched = null;
    marked = false;
    announcement.textContent = "";
    problems.clear();
  };
  const removeComparison = () => {
    form.insertBefore(problems.summary, tools.parentNode);
    comparison.node.remove();
    comparison = source = null;
  };
  const disable = value => {for (const {button} of controls) button.disabled = value;};
  return {refresh, key, review, place, reset, disable, removeComparison, focus, ready, currentIssues, issueCounts, comparisonHint, watchIssues};
}
