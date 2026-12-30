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
  if (ref.component) return {item, kind: "instructions", component: source(ref.component), field: ref.field};
  if (number) return {item, kind: "instructions", rule: ref.rule, ...at};
  const kind = group ? "prep_groups" : "mixes";
  const index = group?.group_no ?? mix?.mix_no;
  return {kind, item: submitted ? submitted.prep.get(kind + "." + index)?.item : (group || mix)?.source,
    ...at, ...(cell && {cell, starts_on, ends_on})};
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
      grid.openInstruction(item.kind, null, item, null, {source: component, field, restore})} : null;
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

// The origin lives only in this editor. Editing may redraw the origin, so the
// owner resolves it again on an explicit return, without repeating a confirmation.
function rxInputNavigation(form, patientId, bookmark) {
  const grid = form.grid;
  const back = el("button", null, "text-button rx-input-back", {type: "button", hidden: true});
  const notice = el("p", "", "hc-caution", {role: "status", hidden: true});
  let point = null, blocked = false;
  const editors = () => [grid.prepInput, grid.instructionInput, grid.medication?.editing].filter(Boolean);
  const clear = () => {
    point = null;
    blocked = false;
    back.hidden = notice.hidden = true;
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
  const land = ({field, heading, reason, handled}) => {
    if (handled) return;
    if (field && form.contains(field) && rxShown(field)) focus(field);
    else explain(reason || "対象の薬か指示が変わりました。表示を確認してください。", heading);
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
  const move = (ref, origin) => {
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
    clear();
    if (origin) {
      const allowed = grid.changeScope(), level = hc.meta?.write_level, resident = hc.resident;
      point = {origin, sameEdition: grid.sameEdition(), restorePage: bookmark(),
        current: () => allowed() && level === hc.meta?.write_level && resident === hc.resident};
      back.textContent = origin.label + "に戻る";
      back.hidden = false;
    }
    revealEditorField(same || target.input);
    // A material opens on its own field and returns to the table when the editor closes.
    // The open editor itself finds the field of another material.
    const opened = target.open && (!same || ref.component) && target.open(restore);
    const field = ref.component && opened || same || (target.open ? editors()[0] : target.input);
    if (field) focus(field);
    return Boolean(field);
  };
  const restore = () => {
    if (!point || !ready() || !point.current()) return false;
    const {origin, sameEdition, restorePage} = point;
    clear();
    const same = sameEdition();
    if (same) restorePage();
    land(origin.restore(same));
    return true;
  };
  back.onclick = restore;
  return {back, notice, canFocus, ready, move, restore, land, explain, clear};
}

// This is the scan, not a previous prescription or a candidate for linking. Display
// changes to the proposed lines without replacing, filtering or renumbering the inputs.
function rxReadComparison(form, source, focus, equal, navigation) {
  const {draft, originals, ids, names} = source, grid = form.grid;
  const label = draft.source_kind === "techo" ? "お薬手帳" : "処方箋";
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
      focus({input}, button, {label: label + "との差", restore: same => {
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

// Use the normal validator and error list for both the preview and the explicit attempt.
// Only an explicit action may move focus. F8 follows display order, never source order.
function rxReadFocus(form, source, problems, rail, {available, equal, navigation}) {
  const grid = form.grid, tools = grid.count.parentNode;
  const next = el("button", "", "text-button rx-read-next", {type: "button", "aria-keyshortcuts": "F8 Shift+F8"});
  next.append(el("span", "次の未入力へ", "rx-read-long"), el("span", "未入力へ", "rx-read-short"));
  const status = el("span", "", "rx-read-status", {role: "status", "aria-atomic": "true"});
  const bar = el("div", null, "rx-read-bar");
  tools.insertBefore(bar, grid.count);
  bar.append(grid.count, status, next);
  let issues = [], cursor = null, marked = false;
  const focus = (issue, trigger, origin) => {
    if (!available() || trigger && !form.contains(trigger)) return;
    const {input} = issue;
    if (!origin && trigger && problems.linkFor(input) !== trigger) return;
    if (!navigation.move(issue, origin || {label: trigger ? "入力エラー" : "要入力の件数", restore: same => {
      // F8 is available on every tab. Its count belongs to the lines tab.
      (trigger ? comparison.node : grid.table).closest(".tabbed-panel").reveal();
      const field = same && (trigger ? problems.linkFor(input) : next);
      const heading = trigger ? (problems.summary.hidden ? comparison.heading : problems.summary) : status;
      return {field, heading, reason: !issues.length ? "現在、入力エラーはありません。" :
        "この欄は現在の要入力の一覧にありません。"};
    }})) return;
    cursor = input;
    label();
  };
  const comparison = rxReadComparison(form, source, focus, equal, navigation);
  rail.prepend(problems.summary, comparison.node);
  const destination = reverse => {
    const index = issues.findIndex(({input}) => input === cursor || input.prepItem && input.prepItem === cursor?.prepItem);
    if (index === -1) return reverse ? issues.at(-1) : issues[0];
    return issues[(index + (reverse ? -1 : 1) + issues.length) % issues.length];
  };
  const title = issue => (issue.input.getAttribute("aria-label") || issue.prefix) + "　" + issue.text;
  const label = () => {
    next.hidden = !issues.length;
    if (!issues.length) return;
    const action = "次の未入力へ";
    next.title = action + "（F8、前へは Shift+F8）　" + title(destination(false));
    next.setAttribute("aria-label", action + "　" + title(destination(false)));
  };
  // The editor can open at a missing field or return there from a parked draft.
  // Remember that field before focus moves to the next button itself.
  const track = ({target}) => {
    if (!issues.some(issue => issue.input === target)) return;
    cursor = target;
    label();
  };
  form.addEventListener("focusin", track);
  const mark = () => {
    marked = true;
    problems.show(issues, {focus: false, jump: focus});
  };
  const refresh = (current, jump = false) => {
    if (marked) problems.clear();
    source.relocate();
    issues = current;
    const {drugs, header} = comparison.refresh();
    const rechecks = issues.filter(issue => issue.recheck).length, missing = issues.length - rechecks;
    const total = "要入力" + issues.length + "件";
    const difference = (drugs ? "・差を確認" + drugs + "薬" : "") + (header ? "・受付の変更" + header + "件" : "");
    const breakdown = `不足${missing}件・再確認${rechecks}件`;
    const text = total + (rechecks ? "（" + breakdown + "）" : "") + difference;
    if (status.getAttribute("aria-label") !== text) {
      status.setAttribute("aria-label", text);
      status.dataset.missingCount = String(missing);
      status.dataset.recheckCount = String(rechecks);
      const short = "要" + issues.length + "件" + (drugs + header ? "・差" + (drugs + header) + "件" : "");
      status.replaceChildren(el("span", total + difference, "rx-read-long", rechecks ? [el("br"), breakdown] : null),
        el("span", short, "rx-read-short", rechecks ? [el("br"), `不足${missing} 再確認${rechecks}`] : null));
    }
    label();
    if (marked || (jump && issues.length)) mark();
    if (jump && issues.length) focus(issues[0]);
    return issues.length > 0;
  };
  const move = reverse => {
    if (!available() || !issues.length || form.rxComposing) return;
    if (!marked) mark();
    focus(destination(reverse));
  };
  next.onclick = () => move(false);
  const key = event => {
    if (event.altKey || event.ctrlKey || event.metaKey || !available()) return false;
    if (event.key === "F8" && issues.length) {
      event.preventDefault();
      if (!event.repeat && !grid.pendingChoice()) {
        track(event);
        move(event.shiftKey);
      }
      return true;
    }
    if (event.key !== "Escape" || event.target !== cursor || !navigation.restore()) return false;
    event.preventDefault();
    return true;
  };
  const review = () => {
    comparison.show();
    if (issues.length && !marked) mark();
  };
  const remove = () => {
    form.removeEventListener("focusin", track);
    problems.clear();
    form.insertBefore(problems.summary, tools.parentNode);
    tools.insertBefore(grid.count, bar);
    bar.remove();
    comparison.node.remove();
  };
  return {refresh, key, review, remove, next};
}
