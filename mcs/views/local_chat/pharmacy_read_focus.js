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

// A response names positions in the submitted prescription. Keep row, rp and preparation
// identities inside this one form. A later row at the same position is never that target.
function rxReadPositions(form, values, equal) {
  const grid = form.grid;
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
    return {row, rp, drug: rxDrugValues(row), directions: rp.values(), conflicting: countConflict(row, rp)};
  });
  const prep = new Map([...grid.prepPositions()].map(([item, key]) => [key, {item, value: JSON.stringify(item)}]));
  // An instruction without a resolved target is omitted from the submitted list.
  // Only those sent may be matched to an error by its ordinal.
  const references = [], instructions = grid.collectInstructions(references);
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
  const sameLineField = ({row, rp, drug, directions, conflicting}, parts, rows) => {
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

// This is the scan, not a previous prescription or a candidate for linking. Display
// changes to the proposed lines without replacing, filtering or renumbering the inputs.
function rxReadComparison(form, source, focus, equal) {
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
    const visible = entries.filter(entry => all || entry.changed);
    const excluded = entries.filter(entry => !entry.now).length;
    count.textContent = (all ? "全件" : "変更だけ") + "　表示対象外 " + (entries.length - visible.length) + "薬・外した薬 " + excluded + "件";
    filter.textContent = all ? "変更だけ" : "全件";
    filter.hidden = !entries.length;
    details.replaceChildren(...headerChanges().map(({input, title, before}) => {
      const target = el("button", title + "へ", "text-button", {type: "button", onclick: () => focus({input}, target)});
      return el("div", null, "", target, label + "　" + (before || "読取値なし") + "　入力中　" + (input.value.trim() || "空欄"));
    }));
    // One link per current group, including after a split or join. A shared
    // instruction is not a separate change to every drug in that group.
    for (const rp of grid.rps()) {
      const notes = source.sharedInstructions(rp);
      if (!notes.length) continue;
      const target = el("button", rp.getAttribute("aria-label") + "の用法へ", "text-button",
        {type: "button", onclick: () => focus({input: rp.inputs.usage}, target)});
      details.append(el("div", null, "hc-caution", target, notes.join("　")));
    }
    list.replaceChildren(...visible.map(({row, index, now, evidenceText, moved}) => {
      const first = initial.get(row), original = draft.record.lines[index];
      const target = now ? el("button", row.drugLabel + "へ", "text-button", {type: "button",
        onclick: () => focus({input: row.inputs.drug_name}, target)}) : el("b", "外した薬");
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
  return {node, refresh, show, filter};
}

// Use the normal validator and error list for both the preview and the explicit attempt.
// Only an explicit action may move focus. F8 follows display order, never source order.
function rxReadFocus(form, source, problems, rail, {available, equal}) {
  const grid = form.grid, tools = grid.count.parentNode;
  const next = el("button", "", "text-button rx-read-next", {type: "button", "aria-keyshortcuts": "F8 Shift+F8"});
  next.append(el("span", "次の未入力へ", "rx-read-long"), el("span", "未入力へ", "rx-read-short"));
  const status = el("span", "", "rx-read-status", {role: "status", "aria-atomic": "true"});
  const bar = el("div", null, "rx-read-bar");
  tools.insertBefore(bar, grid.count);
  bar.append(grid.count, status, next);
  let issues = [], cursor = null, back = null, marked = false;
  const focus = ({input, open}, trigger) => {
    if (!available() || !form.contains(input) || input.disabled) return;
    back = trigger || next;
    cursor = input;
    revealEditorField(input);
    if (open) open();
    else input.focus({preventScroll: true});
    const target = open ? grid.prepInput || grid.instructionInput : input;
    target?.scrollIntoView?.({block: "nearest", inline: "nearest"});
    label();
  };
  const comparison = rxReadComparison(form, source, focus, equal);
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
    if (event.key !== "Escape" || !back || event.target !== cursor) return false;
    event.preventDefault();
    // A correction can remove the originating link or finish the last missing field.
    if (!form.contains(back) || back.hidden) back = problems.summary.hidden ? comparison.filter : problems.summary;
    revealEditorField(back);
    back.focus({preventScroll: true});
    back.scrollIntoView?.({block: "nearest"});
    back = null;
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
