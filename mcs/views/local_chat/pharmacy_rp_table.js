"use strict";
// #1084 group 2: the rp table of the prescription workspace. One tbody is one rp (剤): its drug rows, the usage row
// the drugs share, and a detail row opened on request. Enter walks the fields in reading order; Alt+Enter, the menu
// key or Shift+F10 opens a row's menu. What group 3 adds (調剤 cells, its legend, more menu items) comes in through
// rxRowAction and rxPrepHooks; the groups and mixes read with a record follow the rows until they are saved.
const RX_MAX_LINES = 60;
const RX_ROW_ACTIONS = [];
const RX_PREP = {};
// Row menu items read their targets together and recheck them before opening an editor.
function rxRowAction(action) {RX_ROW_ACTIONS.push(action);}
// Preparation hooks: init(grid, unmark), cell(row, grid), legend(node, grid, changes, numbers).
function rxPrepHooks(hooks) {Object.assign(RX_PREP, hooks);}

function rxShown(node, root) {
  for (let at = node; at && at !== root; at = at.parentNode) if (at.hidden) return false;
  return !node.disabled;
}
const rxTag = node => String(node?.tagName || "").toLowerCase();
// Some IMEs omit isComposing on the Enter that commits a conversion.
const rxEditingKey = event => event.defaultPrevented || event.isComposing || event.keyCode === 229 ||
  Boolean(event.target?.closest?.("form")?.rxComposing);
function rxLabeled(text, control, cls = "rx-field") {return el("label", null, cls, el("span", text), control);}
function rxSelect(name, choices, value) {
  const select = el("select", null, "", {name});
  // Numeric option keys precede "" in JS objects. Keep the empty selection
  // first so Down starts at the first real choice on every keyboard.
  if (Object.hasOwn(choices, "")) select.append(el("option", choices[""], "", {value: ""}));
  for (const [key, text] of Object.entries(choices)) if (key) select.append(el("option", text, "", {value: key}));
  select.value = value || "";
  if (["form", "potency", "prescription_kind"].includes(name)) {
    const keys = name === "prescription_kind" ? {"1": "regular", "2": "temporary"} :
      Object.fromEntries(Object.keys(choices).filter(key => key).map(key => [key, key]));
    select.title = Object.entries(keys).map(([digit, key]) => digit + " " + choices[key]).join("　");
    select.addEventListener("keydown", event => {
      if (rxEditingKey(event) || event.ctrlKey ||
          event.metaKey || event.shiftKey || event.altKey || !Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      if (select.value === keys[event.key]) return;
      select.value = keys[event.key];
      rxNotify(select, {byStaff: true});
      select.dispatchEvent(new Event("change", {bubbles: true}));
    });
  }
  return select;
}
// The menu of a row, the rp's source of 前回Do, or the screen: one at a time, keyboard first.
function rxMenu(form) {
  let open = null;
  const close = (focus = true) => {
    if (!open) return;
    const {node, back, anchor} = open;
    open = null;
    node.remove();
    anchor?.setAttribute("aria-expanded", "false");
    if (focus && back?.isConnected) back.focus();
  };
  const show = (place, cls, label, items, back, anchor = null) => {
    close(false);
    const node = el("div", null, `rx-popup ${cls}`, {role: "menu", "aria-label": label});
    if (cls === "rx-menu") {
      node.append(el("strong", label, "rx-menu-target", {role: "presentation"}));
      const box = anchor.getBoundingClientRect?.();
      if (box) {
        node.style.setProperty("--rx-menu-end", box.right + "px");
        node.style.setProperty("--rx-menu-start", box.bottom + "px");
      }
    }
    const entries = items.filter(Boolean).map(item => {
      const button = el("button", null, "rx-menu-item", {type: "button", role: "menuitem", tabIndex: -1});
      button.append(el("span", item.disabled && item.reason ? item.label + "（" + item.reason + "）" : item.label));
      if (item.hint) button.append(el("kbd", item.hint));
      // Keep the selection shortcut in focus on an empty row. Otherwise Space would insert a row.
      if (item.disabled && item.keepFocus) button.setAttribute("aria-disabled", "true");
      else button.disabled = Boolean(item.disabled);
      button.onmousedown = event => event.preventDefault();
      button.onclick = () => {if (open?.node === node && !item.disabled && !button.disabled) {close(false); return item.run();}};
      node.append(button);
      return {...item, button};
    });
    place.append(node);
    anchor?.setAttribute("aria-expanded", "true");
    open = {node, back, anchor, entries};
    (entries.find(entry => !entry.button.disabled) || entries[0])?.button.focus();
    return node;
  };
  // Keys while a menu is open; true when the key belonged to the menu.
  const key = event => {
    if (!open) return false;
    if (rxEditingKey(event)) return true;
    const {entries} = open;
    const at = entries.findIndex(entry => entry.button === document.activeElement);
    if (at < 0 || event.target !== entries[at].button) {
      close(false);
      return false;
    }
    if (event.key === "Escape" || event.key === "Tab") {
      if (event.key === "Escape") event.preventDefault();
      // Native Tab continues from the opener, not a removed menu item.
      close();
      return true;
    }
    if (event.ctrlKey || event.metaKey) return false;
    if (event.altKey || event.key === "Enter" && event.shiftKey) {
      if (event.key === "Enter") event.preventDefault();
      return true;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const live = entries.filter(entry => !entry.disabled);
      if (!live.length) return true;
      const index = live.findIndex(entry => entry.button === document.activeElement);
      const next = index < 0 ? 0 : (index + (event.key === "ArrowDown" ? 1 : -1) + live.length) % live.length;
      live[next].button.focus();
      return true;
    }
    // Enter or Space on a focused item runs that item; a letter runs its shortcut.
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      if (!event.repeat) entries[at].button.click();
      return true;
    }
    const hit = entries.find(entry => entry.keys?.includes(event.key) && !entry.disabled);
    if (hit) {event.preventDefault(); if (!event.repeat) hit.button.click(); return true;}
    return false;
  };
  form.addEventListener("focusout", event => {
    if (open && !open.node.contains(event.relatedTarget)) close(false);
  });
  return {show, close, key, isOpen: () => Boolean(open)};
}

// A change of use can leave valid-looking instructions from the previous selection.
// Compare the actual remaining fields, not an edit flag: a correction or undo can resolve the question.
function rxInstructionReview(rp, hasDrug) {
  const {usage, form} = rp.inputs;
  const button = el("button", "前の指示を引き継ぐ", "text-button hc-caution", {type: "button"});
  button.hidden = true;
  const panel = rp.directions.supplements.panel;
  panel.after(button);
  const key = () => {
    const selected = rp.directions.selected();
    return selected && usage.value === selected.name ? {form: form.value, code: selected.code, name: selected.name} : null;
  };
  const fields = replacement => {
    const v = rp.values();
    const entries = [...v.timings.map(time => ["timing", time]), ["interval", v.interval_days],
      ["route", v.route], ["administration", v.administration],
      ...v.direction.supplements.map(({kind, text}) => [kind, text])];
    if (!rp.directions.selected()?.per_day) entries.push(["count", v.per_day]);
    if (replacement) entries.push(["usage", v.usage], ["days", v.days], ["times", v.times]);
    return entries.filter(([, value]) => value).map(entry => JSON.stringify(entry));
  };
  let original = key(), instructions = new Map(), removed = null;
  const matches = (current, prior) => current && current.code === prior.code && current.name === prior.name &&
    (!prior.form || current.form === prior.form);
  const check = () => {
    const current = key();
    const values = fields(false);
    // Preserve each carried value's source through partial edits and repeated changes.
    if (original && !matches(current, original)) {
      for (const value of values) if (!instructions.has(value)) instructions.set(value, original);
    }
    if (current) {
      for (const [value, source] of instructions) if (matches(current, source)) instructions.delete(value);
      original = current.form || !original?.form ? current : {...current, form: original.form};
    }
    const changed = values.some(value => instructions.has(value));
    const pending = current && (changed || (removed?.length && fields(true).some(value => removed.includes(value)))) && hasDrug();
    if (pending && button.hidden) {
      if (rp.directions.supplements.fields.length) panel.open = true;
      rp.expand(true);
    }
    button.hidden = !pending;
    return pending ? button : null;
  };
  button.onclick = () => {
    if (!check()) return;
    original = key();
    instructions.clear();
    removed = null;
    button.hidden = true;
    rxNotify(button, {byStaff: true});
    usage.focus();
  };
  // Observe committed choices directly, and updates to the dynamically added supplement fields.
  for (const control of [usage, form, panel, rp.detail]) control.addEventListener("input", check);
  rp.checkInstructions = check;
  rp.pendingInstructions = () => !button.hidden;
  rp.rememberInstructions = () => {removed = fields(true);};
  rp.reviewState = () => ({original, instructions: new Map(instructions), removed});
  rp.restoreReview = state => {
    original = state ? state.original : key();
    instructions = new Map(state?.instructions);
    removed = state?.removed ?? null;
    check();
  };
}

function rxUnreadableTiming({timings = []}) {
  // A missing field on an older draft is allowed. Null from a stored row means the read failed.
  return !Array.isArray(timings) || timings.some(key => typeof key !== "string") || !rxKnownTimings(timings);
}

function rxStoredLines(record) {
  return (record?.lines || []).map((line, index) => ({
    ...line, masterUnit: record.product_units?.[index + 1] || line.masterUnit,
    direction_master: record.direction_masters?.[line.direction?.code],
  }));
}

// The rp table. ``options.patientId`` asks for usage candidates; ``options.changed`` is told of every change.
function rxGrid(record, options = {}) {
  const table = el("table", null, "rx-grid", {"aria-label": "処方の剤と薬剤"});
  const legend = el("div", null, "rx-prep-legend", {"aria-live": "polite"});
  const count = el("p", "", "rx-count hc-quiet", {role: "status"});
  const undoBar = el("div", null, "rx-undo-bar", {role: "status"});
  undoBar.hidden = true;
  // The last removed drug, until it is restored or the rows it belonged to are replaced.
  let lastRemoved = null;
  // Removal and move have independent undo buttons. Keep each place in the
  // table across renumbering, without adding a row or a focusable control.
  const removedAt = document.createTextNode(""), movedFrom = document.createTextNode("");
  const restoreRp = (rp, place) => {
    if (!rp.isConnected) place.before(rp);
    place.remove();
  };
  const dropUndo = () => {
    lastRemoved = null;
    removedAt.remove();
    movedFrom.remove();
    undoBar.hidden = true;
    undoBar.replaceChildren();
  };
  const cols = [["no", ""], ["name", "薬品名・規格"], ["qty", "用量・単位"], ["potency", "力価区分"], ["prep", "調剤"], ["op", ""]];
  const head = el("thead", null, "", el("tr", null, "",
    ...cols.map(([key, text]) => el("th", text, "rx-c-" + key, {scope: "col"}))));
  head.firstChild.lastChild.setAttribute("aria-label", "操作");
  table.append(head);
  const grid = {table, legend, count, undoBar, record};
  // A partially entered date can have the same empty value as an untouched field.
  grid.hasIncompleteInput = () => [...table.querySelectorAll("input")].some(input => input.validity?.badInput);
  let serial = 0, fresh = null;
  // Groups and mixes keep the keys of their rows, and become positions again when they are saved.
  const prep = {groups: [], mixes: []};

  const rps = () => [...table.querySelectorAll(".rx-rp")];
  const rowsOf = rp => [...rp.querySelectorAll(".rx-drug")];
  const allRows = () => rps().flatMap(rowsOf);
  const named = rp => rowsOf(rp).filter(row => row.inputs.drug_name.value.trim());
  // Only a spare row can disappear without the explicit row action. A saved drug may have had just a name.
  const spare = row => !row.recordedDrug && [...Object.values(row.inputs), ...Object.values(row.more)]
    .every(input => !input.value.trim() && !input.validity?.badInput);
  grid.needsName = row => {
    if (row.inputs.drug_name.value.trim()) return false;
    // Clearing every field must not silently submit the rest of a patient-default group.
    if (!spare(row) || grid.defaultPrep?.hasApplied(row)) return true;
    // A wholly unnamed rp would lose even its shared instructions. Flag just its first spare row.
    const rp = grid.rpOf(row);
    return Boolean(rp && rowsOf(rp)[0] === row && rowsOf(rp).every(spare) && rp.hasInstructions());
  };
  grid.rps = rps;
  grid.rows = allRows;
  grid.rowsOf = rowsOf;
  grid.rpOf = row => row.closest(".rx-rp");
  // Group the same deduplicated fields used for registration. Header and
  // preparation controls outside the drug table do not belong to a single Rp.
  const shortPeriod = (start, end) => {
    if (!start && !end) return "";
    const sameYear = start && end && start.slice(0, 4) === end.slice(0, 4);
    const fmt = iso => {
      if (!iso) return "";
      const m = /^(\d{4})-0?(\d+)-0?(\d+)$/.exec(iso);
      if (!m) return iso;
      return sameYear || !start || !end ? `${m[2]}/${m[3]}` : `${m[1]}/${m[2]}/${m[3]}`;
    };
    return `${fmt(start)}〜${fmt(end)}`;
  };
  const requiredByRp = new Map(), requiredInputs = new Set();
  let comparison = null, originRecord = null;
  const comparisonByRp = new Map(), comparisonByKey = new Map(), confirmedPriorChanges = new Map();
  const UNCOMPARABLE_STATES = new Set(["unreadable_direction", "unreadable_targets", "ambiguous", "unavailable", "pending_read", "reading"]);
  const METHOD_IX_KINDS = new Set(["packing", "processing", "mixing", "topical_mix", "powder_liquid_mix", "injection_mix"]);
  const REGIMEN_FIELDS = new Set(["dose", "daily", "portions", "usage", "timings", "per_day", "interval_days", "route", "administration"]);
  const SCHEDULE_AXES = new Set(["timings", "pattern", "start_basis", "per_day", "quantity", "weekdays", "dates", "cycle", "steps", "direction"]);
  const prevPeriodConfirmed = data => Boolean(data?.previous_period_confirmed ??
    data?.previous?.period_confirmed ?? (data?.previous?.period_confirmed_by != null || data?.previous?.period_confirmed_at != null));
  const syncRowNotes = (row, notes = []) => {
    const cell = row.parts.prep;
    const existing = [...cell.querySelectorAll(".rx-rp-note")];
    const cls = kind => `rx-rp-note ${kind} chip chip-info`;
    const same = existing.length === notes.length &&
      existing.every((node, i) => node.textContent === notes[i].text && node.className === cls(notes[i].kind));
    if (same) return;
    for (const node of existing) node.remove();
    for (const {text, kind} of notes) cell.append(el("span", text, cls(kind)));
  };
  const clearComparison = () => {
    comparison = null; comparisonByRp.clear(); comparisonByKey.clear(); confirmedPriorChanges.clear();
    for (const node of grid.diffNodes || []) node.remove();
    grid.diffNodes = [];
  };
  const rpSummaryInit = () => ({changedDrugs: 0, uncomparableDrugs: 0, sameDrugs: 0, instructionDiffs: 0, uncomparableInstructions: 0});
  // A previous line can appear both in the marks and in the list for review.
  // An uncertain match takes precedence over a claim that the line is absent.
  const omittedCounts = () => {
    const comparisonData = comparison?.data;
    const absent = new Set(), uncertain = new Set();
    const add = (item, state) => {
      const id = item.prescription_id ?? comparisonData.previous?.prescription_id;
      if (!Number.isSafeInteger(id) || id < 1 || !Number.isSafeInteger(item.position) || item.position < 1) return;
      const key = [id, item.version ?? comparisonData.previous?.version, item.position].join("/");
      (state === "missing" ? absent : uncertain).add(key);
    };
    for (const item of comparisonData?.omitted_candidates || []) add(item, item.state ?? "missing");
    for (const item of comparisonData?.marks?.missing || []) add(item, item.state);
    for (const key of uncertain) absent.delete(key);
    return {omittedCandidateCount: absent.size, uncertainCandidateCount: uncertain.size};
  };
  const rebuildComparison = () => {
    comparisonByRp.clear(); comparisonByKey.clear(); confirmedPriorChanges.clear();
    if (!comparison) return;
    const {data, schedules} = comparison;
    const named = allRows().filter(row => row.inputs.drug_name.value.trim());
    const marks = data.previous && data.marks ? data.marks : null;
    const stateBad = UNCOMPARABLE_STATES.has(data.comparison_state) ||
      Boolean(data.previous && data.comparison_state && data.comparison_state !== "ok");
    const globalUncomparable = stateBad || Boolean(data.previous && !marks);
    const hasPrev = Boolean(data.previous) && !globalUncomparable;
    const byPos = new Map(), prevToCurrs = new Map(), currToPrevs = new Map();
    const addPair = (prev, curr) => {
      if (prev == null || curr == null || prev === "" || curr === "") return;
      const p = Number(prev), c = Number(curr);
      if (!Number.isInteger(p) || p < 1 || !Number.isInteger(c) || c < 1) return;
      (prevToCurrs.get(p) || prevToCurrs.set(p, new Set()).get(p)).add(c);
      (currToPrevs.get(c) || currToPrevs.set(c, new Set()).get(c)).add(p);
    };
    if (Array.isArray(data.line_pairs)) {
      for (const pair of data.line_pairs) {
        if (Array.isArray(pair)) addPair(pair[0], pair[1]);
        else if (pair && typeof pair === "object") addPair(pair.previous_position ?? pair.prev, pair.position ?? pair.curr);
      }
    } else if (data.line_pairs && typeof data.line_pairs === "object") {
      for (const [prev, curr] of Object.entries(data.line_pairs)) addPair(prev, curr);
    }
    const touch = pos => byPos.get(pos) || byPos.set(pos, {state: "", fields: [], methodChanged: false,
      uncomparable: false, anyChanged: false, ixDiff: false, changedSchedules: new Set()}).get(pos);
    for (const mark of marks?.lines || []) {
      const info = touch(mark.position);
      info.state = mark.state;
      info.fields = (mark.fields || []).map(f => f.key);
      if (mark.state === "uncertain") info.uncomparable = true;
      else if (mark.state === "changed" || mark.state === "added") info.anyChanged = true;
      if (mark.state === "changed" && info.fields.some(k => REGIMEN_FIELDS.has(k))) {
        const schedule = schedules?.forDrug(named[mark.position - 1]?.dataset.key);
        if (schedule) info.changedSchedules.add(schedule);
      }
      if (info.fields.includes("pack_exclusion")) info.methodChanged = true;
      if (Number.isInteger(mark.previous_position)) addPair(mark.previous_position, mark.position);
    }
    const uniquePrevToCurr = new Map(), currPaired = new Set();
    for (const [prev, currs] of prevToCurrs) {
      if (currs.size !== 1) continue;
      const [curr] = currs;
      if (curr <= named.length && currToPrevs.get(curr)?.size === 1) {
        uniquePrevToCurr.set(prev, curr);
        currPaired.add(curr);
      }
    }
    const missingPrev = new Set((marks?.missing || []).filter(m => m.state === "missing" && Number.isInteger(m.position)).map(m => m.position));
    const resolvePrev = list => {
      if (!list?.length) return {targets: [], unresolved: true};
      const targets = [];
      let unresolved = false;
      for (const p of list) {
        if (uniquePrevToCurr.has(p)) targets.push(uniquePrevToCurr.get(p));
        else if (!missingPrev.has(p)) unresolved = true;
      }
      return {targets, unresolved};
    };
    let unresolvedPriorMethod = false;
    for (const mark of [...(marks?.groups || []), ...(marks?.mixes || [])]) {
      if (mark.state === "same") continue;
      const {targets, unresolved} = mark.positions?.length ? {targets: mark.positions, unresolved: false} : resolvePrev(mark.previous_positions);
      if (unresolved) unresolvedPriorMethod = true;
      for (const pos of targets) {
        const info = touch(pos);
        if (mark.state === "uncertain") info.uncomparable = true;
        else {info.methodChanged = true; info.anyChanged = true;}
      }
    }
    const summaryFor = rp => comparisonByRp.get(rp) || comparisonByRp.set(rp, rpSummaryInit()).get(rp);
    for (const entry of data.instruction_comparison?.items || []) {
      if (entry.status === "same") continue;
      const changed = entry.status === "different";
      const uncomp = !changed || Boolean(entry.uncomparable_axes?.length);
      const isMethod = METHOD_IX_KINDS.has(entry.kind);
      const {targets, unresolved} = entry.current_positions?.length ? {targets: entry.current_positions, unresolved: false} : resolvePrev(entry.previous_positions);
      if (isMethod && unresolved) unresolvedPriorMethod = true;
      if (!targets.length) continue;
      const schedule = entry.kind === "schedule" && entry.current_positions?.length &&
        entry.previous_positions?.length === targets.length &&
        targets.every(pos => entry.previous_positions.some(prev => uniquePrevToCurr.get(prev) === pos)) &&
        entry.changed_axes?.some(axis => SCHEDULE_AXES.has(axis)) &&
        schedules?.forTargets(new Set(targets.map(pos => named[pos - 1]?.dataset.key)));
      const touchedRps = new Set();
      for (const pos of targets) {
        const row = named[pos - 1];
        if (!row) continue;
        const info = touch(pos);
        info.ixDiff = true;
        if (isMethod && uncomp) info.uncomparable = true;
        if (entry.kind === "schedule") {
          if (uncomp) info.scheduleUncertain = true;
          if (schedule) info.changedSchedules.add(schedule);
        }
        if (changed) {
          info.anyChanged = true;
          if (isMethod) info.methodChanged = true;
        }
        const rp = grid.rpOf(row);
        if (rp) touchedRps.add(rp);
      }
      for (const rp of touchedRps) {
        // One instruction can have both a confirmed change and an axis that still needs review.
        const sum = summaryFor(rp);
        if (changed) sum.instructionDiffs++;
        if (uncomp) sum.uncomparableInstructions++;
      }
    }
    const prevConfirmed = prevPeriodConfirmed(data);
    named.forEach((row, idx) => {
      const pos = idx + 1, rp = grid.rpOf(row), info = byPos.get(pos);
      const uncomparable = globalUncomparable || Boolean(info?.uncomparable) ||
        Boolean(unresolvedPriorMethod && !currPaired.has(pos) && info?.state !== "added");
      const added = !uncomparable && info?.state === "added";
      const methodChanged = !uncomparable && Boolean(info?.methodChanged);
      const anyChanged = !globalUncomparable && Boolean(info?.anyChanged);
      // An unrelated packing question does not invalidate a known dose change.
      if (hasPrev && currPaired.has(pos) && info?.changedSchedules.size && !info.scheduleUncertain &&
          info.state !== "uncertain" && info.state !== "added") confirmedPriorChanges.set(row.dataset.key, info.changedSchedules);
      const daysOnlyDiff = Boolean(hasPrev && !uncomparable && !methodChanged && !info?.ixDiff &&
        info?.state === "changed" && info.fields.length && info.fields.every(k => k === "days" || k === "times"));
      const methodComparison = uncomparable ? "uncomparable" : !hasPrev ? "none" : added ? "added" : methodChanged ? "changed" : "same";
      const started = rp?.inputs.started_on.value || "";
      const periodOrigin = started && rp?.startFromCarried && prevConfirmed ? "carried" :
        started ? "manual" : data.previous && !prevConfirmed ? "unconfirmed_previous" : "none";
      comparisonByKey.set(row.dataset.key, {key: row.dataset.key, rp: rp?.number || 0, methodComparison, daysOnlyDiff,
        anyChanged, periodOrigin, canCarryStartDate: Boolean(hasPrev && prevConfirmed)});
      if (rp) {
        const sum = summaryFor(rp);
        if (uncomparable) sum.uncomparableDrugs++;
        if (anyChanged) sum.changedDrugs++;
        if (!uncomparable && !anyChanged && hasPrev) sum.sameDrugs++;
      }
    });
  };
  const dayProduct = row => ({...grid.mixMember(row), usage: grid.rpOf(row).displayUsage()});
  const compatibleCode = (line, product) => (!line.drug_code || line.drug_code === product.code) &&
    (!line.code_system || line.code_system === product.system);
  const sameProduct = (line, product) => Boolean(line?.drug_name?.trim() && compatibleCode(line, product) &&
    rxDrugText(line.drug_name) === rxDrugText(product.name));
  const sameCourse = (line, product) => sameProduct(line, product) && (!line.usage || line.usage === product.usage);
  const uniqueCourse = (line, products) => products.filter(drug => sameCourse(line, drug)).length === 1;
  const sameAdoptedProduct = (line, product, source) => {
    if (line?.drug_name) return sameProduct(line, product);
    // Match _registration_defaults. A raw prescription line inherits the
    // adopted paper row's code_type when the registered layer is absent.
    return line?.code_type === "receipt" && line.code_system === "mhlw_medicine" &&
      line.drug_code && line.drug_code === product.code && line.code_system === product.system &&
      (!source || source.drug_code === line.drug_code && source.code_system === line.code_system &&
        (source.code_type === undefined || source.code_type === line.code_type));
  };
  const uniqueDispensingPair = (rows, position) => {
    if (!Array.isArray(rows)) return null;
    const matches = rows.filter(row => row.prescription_position === position);
    if (matches.length !== 1 || matches[0].unmatched_reason) return null;
    const [pair] = matches, source = pair.source_position;
    if (!Number.isSafeInteger(source) || source < 1 || rows.filter(row => row.source_position === source).length !== 1) return null;
    return pair;
  };
  const reviewedDispensingDays = (record, products) => {
    const view = record.three_layer;
    const {registered, dispensed} = view?.layers || {};
    if (!registered?.present || !registered.lines || !dispensed?.present || view.recheck_dispensing) return [];
    // Saved reviews and a simultaneous registration carry the same per-field comparison.
    // Multiple documents have independent line numbers and cannot be combined.
    if (view.dispensing_sources && view.dispensing_sources.length !== 1) return [];
    const review = view.dispensing_sources?.[0] ?? record.dispensing_link;
    // checked_edges covers every prescription line, including explicit non-matches.
    // History orders lines by stored key but the registered layer can renumber them from one.
    const pairs = view.comparisons?.registered_vs_dispensed?.rows || [];
    const identity = ["drug", "ingredient", "strength", "form"];
    const positions = [...new Set(pairs.map(pair => pair.prescription_position).filter(pos => pos != null))];
    if (positions.length !== products.length || positions.some(pos => !Number.isSafeInteger(pos) || pos < 1)) return [];
    return positions.sort((a, b) => a - b).map((position, i) => {
      const pair = uniqueDispensingPair(pairs, position);
      if (pair?.status !== "different") return null;
      const source = pair.source_position;
      const sources = dispensed.lines?.filter((line, index) => (line.position ?? index + 1) === source);
      if (sources?.length !== 1) return null;
      const [line] = sources;
      if (!Number.isSafeInteger(line.days) || line.days < 1 || line.unknown_reasons?.includes("quantity")) return null;
      if ("quantity" in line && (line.quantity_unit !== "日分" || line.quantity !== line.days)) return null;
      if (review) {
        const detail = uniqueDispensingPair(review.comparisons, position);
        if (detail?.source_position !== source ||
            (review.pairs && uniqueDispensingPair(review.pairs, position)?.source_position !== source)) return null;
        const {fields} = detail, brand = fields?.brand?.status, days = fields?.days;
        // A different brand alone also makes the row "different", even when the days are unknown.
        if (days?.status !== "different" || days.source !== line.days || !Number.isSafeInteger(days.prescription) ||
            days.prescription < 1 || days.prescription !== registered.lines[i]?.days || !["same", "different"].includes(brand) ||
            identity.some(key => fields[key]?.status === "different")) return null;
        // The server also recognizes spelling variants such as an omitted manufacturer's suffix.
        return brand === "different" || compatibleCode(line, products[i]) ? days.source : null;
      }
      // Older summaries identify differences but cannot distinguish a match from an unknown.
      if (!Array.isArray(pair.changed_fields) || !pair.changed_fields.includes("days") ||
          identity.some(key => pair.changed_fields.includes(key))) return null;
      return pair.changed_fields.includes("brand") || sameProduct(line, products[i]) ? line.days : null;
    });
  };
  // The input order belongs to this one read. Keep only the resulting facts on stable row keys.
  const daySources = (rec, saved = false) => {
    if (!rec || (!saved && !rec.three_layer && !rec.paper_origin)) return null;
    const view = rec.three_layer, layers = view?.layers;
    const paper = layers?.paper_origin?.present ? layers.paper_origin : rec.paper_origin;
    const registered = layers?.registered, trace = registered?.trace ?? rec.paper_origin?.trace ?? paper?.trace;
    const snapshot = {byKey: new Map(), hasPaper: Boolean(paper), dispensing: new Map()};
    const edition = saved ? rec : originRecord;
    if (["patient_id", "prescription_id", "version"].some(key => registered?.header?.[key] != null &&
        edition?.[key] != null && registered.header[key] !== edition[key])) return {...snapshot, obsolete: true};
    const rows = allRows().filter(row => row.inputs.drug_name.value.trim());
    const products = rows.map(dayProduct);
    const paperId = (product, index) => {
      if (!paper?.lines?.length) return null;
      if (trace) {
        const originalIds = trace.row_ids;
        if (!Array.isArray(originalIds) || originalIds.length !== products.length) return null;
        const id = originalIds[index];
        if (!Number.isSafeInteger(id) || id < 1 || originalIds.indexOf(id) !== originalIds.lastIndexOf(id) ||
            trace?.excluded?.includes(id)) return null;
        const line = paper.lines[id - 1];
        if (line?.origin_position != null && line.origin_position !== id) return null;
        const source = registered?.lines?.[index] ?? rec.lines?.[index];
        if (source?.origin_position != null && source.origin_position !== id) return null;
        return sameAdoptedProduct(line, product, source) ? id : null;
      }
      // Without an adoption trace, origin_position can be inferred from a
      // reused Rp number. Require a unique course in both directions instead.
      const matches = (line, drug) => line.drug_code && line.code_system && sameCourse(line, drug);
      const candidates = paper.lines.filter(line => matches(line, product));
      if (candidates.length !== 1 || !uniqueCourse(candidates[0], products)) return null;
      // Deleting a duplicate or typing the same course into another row does
      // not establish a new link to the paper in an existing prescription.
      const id = paper.lines.indexOf(candidates[0]) + 1;
      const original = originRecord?.days;
      return original?.hasPaper && currentDays(original, product)?.paperId !== id ? null : id;
    };
    const dispensed = reviewedDispensingDays(rec, products);
    products.forEach((product, i) => {
      if (registered?.lines && (registered.lines.length !== products.length || !sameCourse(registered.lines[i], product))) return;
      const source = rec.lines?.[i];
      if (rec.lines && (rec.lines.length !== products.length || !sameCourse(source, product))) return;
      const id = paperId(product, i), original = id && paper.lines[id - 1];
      snapshot.byKey.set(product.key, {product, saved: saved ? source?.days : null, paperId: id,
        paper: original?.days, legacyPaper: !trace && original});
      const days = dispensed[i];
      if (days != null && product.usage !== null) snapshot.dispensing.set(product.key, {days, line: grid.mixComponent(rows[i])});
    });
    return snapshot;
  };
  const keepOrigin = (rec, {copied = false} = {}) => rec && ({
    patient_id: rec.patient_id, prescription_id: copied ? null : rec.prescription_id, version: copied ? null : rec.version,
    prescription_kind: rec.prescription_kind, days: copied ? null : daySources(rec, Boolean(rec.prescription_id)),
  });
  const currentDays = (snapshot, product) => {
    const facts = snapshot?.byKey.get(product.key);
    return facts && rxEqual(facts.product, product) ? facts : null;
  };
  const currentPaper = facts => {
    // An incomplete dose still counts as a competing drug, even when no preview can run.
    if (facts?.legacyPaper && !uniqueCourse(facts.legacyPaper, allRows().map(dayProduct))) return null;
    return facts?.paper;
  };
  const currentDispensing = (row, product = dayProduct(row)) => {
    const snapshot = comparison ? comparison.days : originRecord?.days;
    const fact = snapshot?.dispensing.get(row.dataset.key);
    return fact && currentDays(snapshot, product) && rxEqual(fact.line, grid.mixComponent(row)) ? fact.days : null;
  };
  const retireSavedDispensing = () => {
    const saved = originRecord?.days?.dispensing;
    if (!saved?.size) return;
    // A newer comparison supersedes the saved result, including a change in dispensed days.
    if (comparison) {
      if (!comparison.days?.obsolete) saved.clear();
      return;
    }
    // A changed or removed line needs a fresh check, even if restored before the debounce expires.
    const live = new Map(allRows().map(row => [row.dataset.key, row]));
    for (const key of saved.keys()) {
      const row = live.get(key);
      if (!row || currentDispensing(row) == null) saved.delete(key);
    }
  };
  const rxKind = () => {
    const live = grid.prescriptionKind?.() ?? table.closest("form")?.querySelector('[name="prescription_kind"]')?.value;
    if (live !== undefined) return live;
    const comparisonData = comparison?.data;
    if (comparisonData?.header?.prescription_kind) return comparisonData.header.prescription_kind;
    if (comparisonData?.comparison_state === "temporary") return "temporary";
    return originRecord?.prescription_kind || "";
  };
  const rpDaysText = (drugs, daysVal, daysUnit, addNote) => {
    if (!daysVal) return "";
    const paperDiffs = [], dispDiffs = [];
    const differs = days => days != null && String(days) !== "" && String(days) !== String(daysVal);
    let editing = false;
    for (const row of drugs) {
      const product = dayProduct(row);
      if (!product.name) continue;
      const stored = currentDays(originRecord?.days, product);
      const paper = currentPaper(comparison?.days?.hasPaper ? currentDays(comparison.days, product) : stored);
      const dispensed = currentDispensing(row, product);
      const paperDiff = differs(paper), dispDiff = differs(dispensed);
      if (paperDiff) paperDiffs.push({row, days: String(paper)});
      if (dispDiff) dispDiffs.push({row, days: String(dispensed)});
      // A preview also has a "registered" layer. Only a saved line establishes the effective days.
      if (stored?.saved == null ? paperDiff || dispDiff : differs(stored.saved)) editing = true;
    }
    if (!paperDiffs.length && !dispDiffs.length) return (editing ? "入力中" : "") + daysVal + daysUnit;
    const paperVals = [...new Set(paperDiffs.map(d => d.days))];
    const dispVals = [...new Set(dispDiffs.map(d => d.days))];
    const paperUniform = paperDiffs.length > 0 && paperDiffs.length === drugs.length && paperVals.length === 1;
    const dispUniform = dispDiffs.length > 0 && dispDiffs.length === drugs.length && dispVals.length === 1;
    let text = (editing ? "入力中" : "処方") + daysVal + daysUnit;
    if (paperUniform) text = editing ? `原処方${paperVals[0]}${daysUnit}／${text}` : `${text}（原本${paperVals[0]}${daysUnit}）`;
    else if (paperDiffs.length) {
      text += `・原本差${paperDiffs.length}薬`;
      for (const {row, days: d} of paperDiffs) addNote(row, `原本${d}${daysUnit}`, "rx-days-diff");
    }
    if (dispUniform) text += `／今回交付${dispVals[0]}${daysUnit}`;
    else if (dispDiffs.length) {
      text += `・交付差${dispDiffs.length}薬`;
      for (const {row, days: d} of dispDiffs) addNote(row, `今回交付${d}${daysUnit}`, "rx-days-diff");
    }
    return text;
  };
  grid.hasPriorRegimenChange = (key, binding) => Boolean(confirmedPriorChanges.get(key)?.has(binding));
  grid.setComparison = data => {
    comparison = data ? {data, days: daySources(data), schedules: grid.comparedSchedules?.()} : null;
    retireSavedDispensing();
    rebuildComparison();
    for (const rp of rps()) rp.refreshHead();
  };
  grid.clearDispensingDays = () => {
    const shown = [originRecord?.days, comparison?.days].filter(days => days?.dispensing.size);
    if (!shown.length) return;
    for (const days of shown) days.dispensing.clear();
    for (const rp of rps()) rp.refreshHead();
  };
  grid.dispensingSummary = () => {
    rebuildComparison();
    const comparisonData = comparison?.data;
    const prevConfirmed = prevPeriodConfirmed(comparisonData);
    const hasPrev = Boolean(comparisonData?.previous && comparisonData?.marks) &&
      !UNCOMPARABLE_STATES.has(comparisonData?.comparison_state) && (!comparisonData?.comparison_state || comparisonData.comparison_state === "ok");
    const drugs = allRows().filter(row => row.inputs.drug_name.value.trim()).map(row => {
      const existing = comparisonByKey.get(row.dataset.key);
      if (existing) return {...existing};
      const rp = grid.rpOf(row), started = rp?.inputs.started_on.value || "";
      const periodOrigin = started ? "manual" : comparisonData?.previous && !prevConfirmed ? "unconfirmed_previous" : "none";
      return {key: row.dataset.key, rp: rp?.number || 0, methodComparison: "none", daysOnlyDiff: false,
        anyChanged: false, periodOrigin, canCarryStartDate: Boolean(hasPrev && prevConfirmed)};
    });
    const rpSummaries = rps().map(rp => {
      const cmp = comparisonByRp.get(rp) || rpSummaryInit();
      const missing = (requiredByRp.get(rp) || 0) + (grid.instructionUnconfirmedForRp?.(rp, requiredInputs) || 0);
      return {rp: rp.number, drugCount: rowsOf(rp).length, missingCount: missing,
        changedDrugCount: cmp.changedDrugs, uncomparableDrugCount: cmp.uncomparableDrugs,
        sameDrugCount: cmp.sameDrugs, instructionDiffCount: cmp.instructionDiffs,
        uncomparableInstructionCount: cmp.uncomparableInstructions,
        sharedPack: rp.sharedPack || "", periodText: shortPeriod(rp.inputs.started_on.value, rp.inputs.ended_on.value)};
    });
    return {rps: rpSummaries, drugs, ...omittedCounts()};
  };
  grid.refreshHeads = issues => {
    // Redraw the live legend only on a change of review state, including a restored dose or period.
    if (prep.mixes.length) {
      const plan = grid.mixPlan();
      if (prep.mixes.some(({mix_no}) => plan.changes.has(mix_no) !== shownChanges.has(mix_no))) drawPreparation(plan);
    }
    requiredByRp.clear();
    requiredInputs.clear();
    for (const {input} of issues) {
      const rp = grid.rpOf(input);
      if (rp) requiredByRp.set(rp, (requiredByRp.get(rp) || 0) + 1);
      else requiredInputs.add(input);
    }
    if (comparison) rebuildComparison();
    for (const rp of rps()) rp.refreshHead();
  };
  grid.prep = prep;
  // A calculated end changes the display without changing the inputs to the calculation.
  let generation = 0, lastEdit = 0;
  grid.invalidateDisplay = () => {lastEdit = ++generation;};
  for (const type of ["input", "change"]) table.addEventListener(type, grid.invalidateDisplay, true);
  grid.sameEdition = () => {
    const {prescription_id, patient_id, version} = grid.viewSource?.() || {};
    return () => {
      const source = grid.viewSource?.();
      return source?.prescription_id === prescription_id && source?.patient_id === patient_id && source?.version === version;
    };
  };
  grid.displayRevision = () => {
    const snapshot = generation, same = grid.sameEdition();
    return ({allowCalculatedEnd = false} = {}) =>
      snapshot >= (allowCalculatedEnd ? lastEdit : generation) && same();
  };
  grid.editionScope = () => rxEditionScope(() => grid.viewSource?.());
  grid.displayScope = () => {
    // The view also expires with the reader and the permissions, not only the edition.
    const current = grid.displayRevision(), available = grid.changeScope?.();
    const sameReader = grid.editionScope();
    return options => current(options) && sameReader() && (!available || available());
  };
  // Selection is local to the table. It never invalidates a prescription view, a Do source or undo.
  let selectionGeneration = 0;
  const marked = row => row.dataset.selected === "1";
  const selectable = row => row.inputs.drug_name.value.trim() && row.dataset.key;
  const onPage = row => row.dataset.pageAway === undefined && rxShown(row, table);
  const drawCount = () => {
    const lines = grid.lineCount, selected = allRows().filter(row => marked(row) && selectable(row)).length;
    const total = lines > RX_MAX_LINES ? `薬剤 ${lines} / ${RX_MAX_LINES}　${rxOverLimit(lines)}` :
      lines >= RX_MAX_LINES ? `薬剤 ${lines} / ${RX_MAX_LINES}　上限の${RX_MAX_LINES}行です。追加や復元には空きが必要です。` :
        `薬剤 ${lines} / ${RX_MAX_LINES}`;
    count.textContent = total + (selected ? `　選択 ${selected}薬` : "");
  };
  grid.operationScope = grid.displayScope;
  grid.toggleSelection = row => {
    if (!table.contains(row) || !grid.rpOf(row) || !marked(row) && !selectable(row) || !grid.operationScope()()) return;
    const on = !marked(row);
    row.dataset.selected = on ? "1" : "";
    row.setAttribute("aria-selected", String(on));
    selectionGeneration++;
    drawCount();
  };
  // The finder filters its own list, not the table. A continuation row is never a second medicine.
  grid.readSelection = (matches = null) => {
    const rx = grid.displayRx(), all = rx.rows, keys = all.map(row => row.dataset.key);
    const rows = all.filter(selectable), selected = rows.filter(marked);
    const found = row => !matches || matches.has(row);
    const search = rows.filter(found), visible = search.filter(onPage);
    // A medicine still awaiting its name cannot be selected, yet it shares its rp's date and days.
    const unnamed = all.filter(row => found(row) && grid.needsName(row));
    const page = visible.filter(marked), hidden = selected.filter(row => !page.includes(row));
    const valid = grid.operationScope(), revision = selectionGeneration, edition = generation;
    const pending = grid.instructionInput ? "未反映の追加指示があります。" : grid.prepInput ? "未反映の調剤方法があります。" : "";
    const reason = !valid() ? "処方の編集権限と受付を確認してください。" :
      keys.some(key => !key) || new Set(keys).size !== keys.length ? "薬の行を特定できません。" : "";
    // References catch replacement under a reused number. Values catch a change without an input event.
    const sources = () => [...rps(), ...allRows(), ...prep.groups, ...prep.mixes, ...grid.instructions];
    // A calculated end can change a mixture warning and hide or reveal an
    // instruction's value. Compare the inputs, including the original bindings.
    // The display resolves DOM and preparation references to their live targets.
    const values = data => JSON.stringify([data.lines, prep.groups, prep.mixes,
      data.rows.filter(row => row.line.mix_no).map(grid.mixMember),
      grid.instructions.map(({_rps, _preps, ...item}, i) => [item, data.instructions[i].targets]),
      data.instruction_state, data.unreadable_targets, grid.paperSource?.()?.draft?.record?.instruction_drafts,
      grid.paperSource?.()?.draft?.checks]);
    const refs = sources(), before = values(rx);
    const same = (a, b) => a.length === b.length && a.every((value, i) => value === b[i]);
    // Ordinary views need the exact snapshot. An operation names the rows whose
    // periods it relies on. Elsewhere only a newly calculated end may differ.
    const samePrescription = (periodRows = null) => {
      const scope = {allowCalculatedEnd: periodRows !== null};
      if (reason || !valid(scope) || !same(refs, sources()) || !same(keys, all.map(row => row.dataset.key))) return false;
      const data = grid.displayRx();
      if (periodRows && edition !== generation) data.lines.forEach((line, i) => {
        if (!rx.lines[i].ended_on && line.ended_on && !periodRows.includes(all[i])) {
          line.ended_on = grid.rpOf(all[i]).enteredEnd();
        }
      });
      return before === values(data);
    };
    const sameMarked = () => revision === selectionGeneration && same(selected, rows.filter(marked));
    const samePage = () => same(page, rows.filter(row => marked(row) && onPage(row) && found(row)));
    const current = ({selection = true, checkPage = false, periodRows = null} = {}) =>
      rx.pending === (grid.prepInput || grid.instructionInput) &&
      (!selection || sameMarked()) && (!checkPage || samePage()) && samePrescription(periodRows);
    const targets = (scope, origin = null, item = null) => {
      if (scope === "origin") return rows.filter(row => row === origin);
      if (scope === "withOrigin") return rows.filter(row => row === origin || selected.includes(row));
      if (scope === "group" && prep.groups.includes(item)) return rows.filter(row => item.keys.includes(row.dataset.key));
      if (scope === "mix" && prep.mixes.includes(item)) return rows.filter(row => row.line.mix_no === item.mix_no);
      if (scope === "selected") return selected;
      if (scope === "page") return page;
      if (scope === "search") return search;
      return [];
    };
    return {rx, rows, selected, search, unnamed, visible, page, hidden, revision, edition, pending, reason, current, sameSelection: sameMarked, samePrescription, targets};
  };
  const notify = () => {grid.invalidateDisplay(); draw(); options.changed?.();};
  grid.changed = notify;
  // A row operation by the staff is an edit, as typing is (a read laid over the form waits for it).
  const edited = () => {options.edited?.(); notify();};
  grid.edited = edited;
  grid.history = {order() {}, remember() {}, clear() {}, clearHint() {}};

  // A period end depends only on the start and the number of days. Share in-flight reads
  // within this prescription, but let each rp change its mind independently.
  const periods = new Map();
  function readPeriod(asked) {
    const key = JSON.stringify(asked);
    let request = periods.get(key);
    if (!request) {
      const controller = new AbortController();
      request = {controller, users: 0};
      periods.set(key, request);
      request.result = api("hc/pharmacy/period-end", asked, {signal: controller.signal}).finally(() => {
        if (periods.get(key) === request) periods.delete(key);
      });
    }
    request.users++;
    return {asked, result: request.result, cancel() {
      if (--request.users === 0 && periods.get(key) === request) {
        periods.delete(key);
        request.controller.abort();
      }
    }};
  }
  // Each end has its own validation mark. Recompute the form and its outlook once for the batch.
  let periodUpdate = null;
  function periodFilled(ended) {
    generation++;
    options.unmark?.(ended);
    periodUpdate ??= Promise.resolve().then(() => {
      periodUpdate = null;
      if (!table.isConnected) return;
      grid.refreshInstructionReview?.();
      options.changed?.();
    });
    return periodUpdate;
  }
  const removeRp = rp => {
    rp.cancelPeriod();
    rp.directions.close();
    for (const row of rowsOf(rp)) row.closeDrugPicker?.();
    rp.remove();
  };

  // Group edits and the undo of preparation defaults depend only on the product.
  grid.mixMember = row => ({key: row.dataset.key, name: row.inputs.drug_name.value.trim(),
    code: row.dataset.code, system: row.dataset.system});
  // Keep the ratio as text. Bind it to the same dosage and shared instructions as registration.
  grid.mixComponent = row => ({...grid.mixMember(row), dosage: rxDrugValues(row).dosage, course: grid.rpOf(row).values()});
  grid.prepStarted = () => {grid.invalidateDisplay(); options.edited?.();};
  grid.prepEdited = () => {
    // Removed keys belong to the undo record. After an explicit preparation
    // edit they must no longer invalidate a new instruction for the live rows.
    dropUndo();
    const live = new Set(allRows().map(row => row.dataset.key));
    for (const group of prep.groups) group.keys = group.keys.filter(key => live.has(key));
    grid.history.clear({prepEdited: true});
    edited();
  };
  function mixChange(mix, members, checkRatios) {
    if (!members.length) return "対象の薬剤をすべて外しました。";
    if (members.length < 2 || members.length !== mix.members.length) return "対象の薬剤が変わりました。";
    const rp = grid.rpOf(members[0]);
    if (members.some(row => grid.rpOf(row) !== rp)) return "対象の薬剤が別の剤に分かれました。";
    let amountChanged = false;
    for (const [index, row] of members.entries()) {
      const now = grid.mixComponent(row), was = mix.members[index];
      if (now.key !== was.key) return "薬剤の並び順が変わりました。";
      if (now.name !== was.name || now.code !== was.code || now.system !== was.system) return "薬剤名かコードが変わりました。";
      if (!rxEqual(now.dosage, was.dosage)) {
        if (!grid.reviewableMixAmount?.(mix, was, now)) return "薬の分量か単位が変わりました。";
        amountChanged = true;
      }
      if (!rxEqual(now.course, was.course)) return "用法・服用時点・期間のいずれかが変わりました。";
    }
    // The ratio belongs to the whole mixture. Check it in its own editor
    // before reviewing any individual amounts on the prescription.
    if (amountChanged && mix.ratio_text) {
      checkRatios.add(mix);
      return "薬の分量か単位が変わりました。原本の比率を確認してください。";
    }
    return "";
  }
  grid.mixPlan = () => {
    const changes = new Map(), numbers = new Map(), checkRatios = new Set();
    const rows = prep.mixes.length ? rps().flatMap(named) : [];
    for (const mix of prep.mixes) {
      const reason = mixChange(mix, rows.filter(row => row.line.mix_no === mix.mix_no), checkRatios);
      if (reason) changes.set(mix.mix_no, {mix, reason});
      else numbers.set(mix.mix_no, numbers.size + 1);
    }
    return {changes, numbers, checkRatios};
  };
  function drawPrep(projected, {changes, numbers}, shared) {
    const {source: row, groups, line} = projected;
    const cell = row.parts.prep;
    if (RX_PREP.cell) {RX_PREP.cell(row, grid); return;}
    // Mixtures have live edit numbers, and the common pack already appears in the heading.
    const needs = new Set();
    const details = {...projected, mix: null, groups: groups.filter(group => group !== shared)};
    const labels = rxDoseMarks(details, null, (label, number) => {
      if (grid.instructionNeedsCheck(number)) needs.add(label);
    });
    const marks = labels.map(label => chip(label, needs.has(label) ? "warn" : "info"));
    if (Number.isInteger(line.mix_no)) {
      const changed = changes.has(line.mix_no) || !projected.mix;
      marks.push(chip(rxMixLabel(line.mix_no, numbers) + (changed ? " 要確認" : ""), changed ? "warn" : "muted"));
    }
    cell.replaceChildren(...marks, ...cell.querySelectorAll(".rx-rp-note"));
  }
  function drawLegend({changes, numbers}) {
    RX_PREP.legend?.(legend, grid, changes, numbers);
  }
  function draw() {
    const list = rps();
    let lines = 0;
    list.forEach((rp, r) => {
      rp.setAttribute("aria-label", `剤${r + 1}`);
      rp.number = r + 1;
      rp.relabel();
      lines += rowsOf(rp).length;
    });
    const pending = fresh.querySelector(".rx-drug");
    pending?.relabel("新しい剤", 1);
    grid.lineCount = lines;
    for (const rp of list) {
      rp.addDrug.disabled = lines >= RX_MAX_LINES;
      if (rp.addDrug.disabled) for (const row of rowsOf(rp)) row.showKeyHint(false);
    }
    drawCount();
    if (pending) for (const input of Object.values(pending.inputs)) input.disabled = lines >= RX_MAX_LINES && !input.value;
    drawPreparation();
    for (const rp of list) rp.refreshHead();
  }
  let shownChanges = new Map();
  function drawPreparation(plan = grid.mixPlan()) {
    shownChanges = plan.changes;
    drawLegend(plan);
  }
  // Only a single shared wrapping group may move to the RP heading. A label alone is not a group.
  grid.drawMethodCells = (model, plan = grid.mixPlan()) => {
    for (const rp of rps()) {
      const rows = model.rows.filter(row => row.rp === rp.number);
      const group = rows[0]?.groups.find(g => g.kind === "one_pack");
      const shared = rows.length > 1 && group && !model.missing &&
        !model.instructions.some(({item, stale}) => stale && item.kind === "packing") &&
        rows.every(row => !row.line.pack_exclusion && row.groups.includes(group) &&
          row.groups.every(g => g === group || g.kind === "crush") &&
          !row.instructions.some(({item}) => item.kind === "packing" ||
            item.targets.some(t => t.scope === "group" && t.number === group.group_no))) ? group : null;
      rp.sharedPack = shared && rxInstructionLine(rxGroupName(shared), rxScopeText(shared));
      for (const row of rows) drawPrep(row, plan, shared);
    }
  };
  grid.full = () => allRows().length >= RX_MAX_LINES;
  RX_PREP.init?.(grid, options.unmark);

  // Legacy text belongs to the original row, even across a split, move or undo.
  const legacyUsage = new WeakMap();
  // Keep the editable combobox. Only repeat text that cannot fit on a single line.
  const overflowText = input => input.clientWidth && input.scrollWidth > input.clientWidth ? input.value : "";
  const fullName = el("span", null, "rx-name-full", {"aria-hidden": "true"});
  grid.fitDrugName = row => {
    // Keep the space during composition, without showing a stale spelling.
    fullName.style.visibility = row?.composingDrug ? "hidden" : "";
    if (row?.composingDrug) return;
    const input = row?.inputs.drug_name;
    const text = row?.amountRow.hidden && input.getAttribute("aria-expanded") !== "true" ? overflowText(input) : "";
    if (!text) {fullName.remove(); return;}
    if (fullName.textContent !== text) fullName.textContent = text;
    if (!row.contains(fullName)) row.querySelector(".rx-name").after(fullName);
  };
  function drugRow(line = {}) {
    const row = rxLineRow(line);
    if (!line.direction && !line.unreadable_direction && line.usage?.trim()) legacyUsage.set(row, line.usage.trim());
    const showName = () => {
      row.moreLabel.textContent = row.drugLabel + " " + (row.inputs.drug_name.value.trim() || "未入力");
    };
    row.relabel = (rpLabel, index) => {
      row.number = index;
      const name = rpLabel + " 薬剤" + index;
      row.drugLabel = name;
      const labels = {drug_name: "薬剤名", drug_code: "薬品コード", code_system: "コード種別", potency: "力価区分",
        unit: "単位", standard_unit: "標準単位", conversion: "単位変換係数", comment: "コメント"};
      row.portions.forEach((input, n) => {labels[input.name] = (n + 1) + "回目の量";});
      for (const [key, label] of Object.entries(labels)) {
        const input = row.inputs[key] || row.more[key];
        input.rxFieldName = label;
        input.setAttribute("aria-label", name + " " + label);
      }
      row.op.setAttribute("aria-label", name + "の操作");
      row.firstChild.textContent = index === 1 ? rpLabel.replace("新しい剤", "新") : "";
      const rp = grid.rpOf(row);
      row.showBasis(rp?.inputs.form.value, rp?.dailyCount());
      showName();
    };
    row.op.onclick = () => openRowMenu(row, row.inputs.drug_name);
    const {amount, potency, drug_name: name} = row.inputs;
    const hint = el("small", "Shift+Enter で同じ剤に追加", "rx-key-next hc-quiet", {hidden: true});
    row.querySelector(".rx-c-name").append(hint);
    row.showKeyHint = show => {
      if (show === !hint.hidden) return;
      hint.hidden = !show;
      // Leave aria-describedby to the read evidence and validation messages.
      if (show) potency.setAttribute("aria-description", hint.textContent);
      else potency.removeAttribute("aria-description");
    };
    row.amountTarget = () => {
      // Only move the hint after a choice. Removing it on blur shifts touch targets between down and up.
      const full = grid.full();
      for (const drug of allRows()) drug.showKeyHint(!full && drug === row);
      // A changed product or a read line needs its original quantity in view even when it is filled.
      if (row.amountCheck || row.closest("form")?.readOriginal?.(row)) return amount;
      return doseTarget(row) || instructionTarget(grid.rpOf(row));
    };
    let named = Boolean(name.value.trim());
    row.wasNamed = named;
    row.drugChanged = () => {
      const wasNamed = named;
      named = Boolean(name.value.trim());
      if (marked(row) && !named) grid.toggleSelection(row);
      if (named) row.wasNamed = true;
      if (row.line.mix_no || named !== wasNamed && prep.groups.some(g => g.keys.includes(row.dataset.key))) drawPreparation();
      grid.rpOf(row)?.checkInstructions();
    };
    name.addEventListener("input", () => {
      if (!row.dataset.code) row.showKeyHint(false);
      showName();
      row.drugChanged();
    });
    return row;
  }

  // One prescription form and one set of instructions per Rp. Copy only unambiguous kinds
  // from old records. Drug-master form codes and text-derived quantities are never used.
  function rpBody(lines, pending = false) {
    const rp = el("tbody", null, pending ? "rx-new-rp" : "rx-rp");
    // One unreadable line invalidates the shared instruction for this Rp.
    const first = lines.some(line => line.unreadable_direction || rxUnreadableTiming(line))
      ? {...lines[0], direction: null, line_kind: "", usage_read: "", usage: ""} : lines[0] || {};
    rp.originalSupplements = first.direction?.supplements || [];
    const legacy = {regular: "1", prn: "2", topical: "3", injection: "5"};
    // A saved guess from either the old text parser or the product dictionary must not
    // turn into a manual selection on correction, copying or a previous-prescription draft.
    const inferred = !first.direction && (first.kind_source === "usage" || first.kind_source === "master" ||
      first.usage_read === "rule" && first.kind_source !== "manual");
    const initial = first.direction ? first.direction.form : !inferred && legacy[first.line_kind] || "";
    const schedule = first.direction || !inferred && first.usage_read === "manual" ? first : {};
    const form = rxEnter(rxSelect("form", {"": "剤形", ...RX_EP_FORMS}, initial));
    const formName = rxControl("form_name", first.direction?.form_name, "剤形名");
    const formNameBox = rxLabeled("剤形名", formName);
    const input = (name, value, attrs = {}) => rxControl(name, value, name, attrs);
    const integer = (name, value) => input(name, value, {type: "number", inputMode: "numeric"});
    // Only historical as-needed records once stored the count in days. In-progress
    // electronic edits must retain both fields across a split or undo, even if invalid.
    const oldCount = !first.direction && first.line_kind === "prn" && first.times == null;
    const days = rxEnter(integer("days", oldCount ? null : first.days));
    const times = rxEnter(integer("times", oldCount ? first.days : first.times));
    const daysLabel = el("span", "日分", "rx-unit");
    const daysBox = el("label", null, "rx-cell rx-days", days, daysLabel);
    const timesBox = el("label", null, "rx-cell rx-times", times, el("span", "回分", "rx-unit"));
    const perDay = integer("per_day", first.direction ? first.per_day : null);
    const interval = integer("interval_days", schedule.interval_days);
    const started = input("started_on", first.started_on, {type: "date"});
    const ended = input("ended_on", first.ended_on, {type: "date"});
    const route = rxSelect("route", {"": "選ぶ", ...RX_ROUTES}, first.route);
    const administration = input("administration", first.administration);
    const periodText = el("span", "", "rx-period-text");
    const scheduleText = el("span", "", "rx-schedule-text");
    const countWarning = el("p", "", "rx-direction-warning hc-caution", {role: "status"});
    const splitHint = el("p", "用法が異なる薬は、その薬の操作から「ここから下を新しい剤に分ける」を選んでください。", "hc-quiet");
    const periodNote = el("p", "", "rx-period-note hc-quiet", {role: "status"});
    const startDifference = el("p", "", "rx-period-note hc-caution", {role: "status"});
    rp.showStartDifference = text => {
      if (startDifference.textContent === text) return;
      startDifference.textContent = text;
      rp.refreshHead();
    };
    rp.periodWarning = el("p", "", "rx-period-note hc-caution", {role: "status"});
    const op = rxMenuButton("剤の操作");
    const addDrug = el("button", "＋ 薬品を追加", "text-button rx-add-drug", {type: "button",
      title: "同じ剤に薬品を追加（Shift+Enter）", "aria-keyshortcuts": "Shift+Enter"});
    addDrug.onclick = () => grid.appendDrug(rp);
    rp.addDrug = addDrug;
    const toggle = el("button", "詳細", "text-button rx-rp-detail", {type: "button", "aria-expanded": "false"});
    // A newly chosen usage still needs its day or dose count checked, even on a correction.
    const directions = rxDirectionFields(first, {form, perDay, id: "rx-usage-" + ++serial,
      hasOneDrug: () => named(rp).length === 1,
      next: () => (form.value === "2" ? times : days).focus(), periodChanged: () => rp.refreshPeriod(true)});
    const {usage, supplements} = directions;
    const rpHead = el("div", null, "rx-rp-head", {role: "group"});
    const rpHeadTitle = el("span", "", "rx-rp-head-title");
    const rpHeadMeta = el("span", "", "rx-rp-head-meta");
    rpHead.append(rpHeadTitle, rpHeadMeta);
    const usageRow = el("tr", null, "rx-usage",
      el("th", "用法", "rx-c-no", {scope: "row"}),
      el("td", null, "rx-c-usagefield", {colSpan: 4},
        rpHead,
        el("div", null, "rx-usage-layout",
          el("div", null, "rx-instructions", form, directions.box, daysBox, timesBox, toggle),
          el("div", null, "rx-instruction-meta", addDrug, supplements.panel, scheduleText, periodText)), countWarning, rp.periodWarning),
      el("td", null, "rx-c-op", op));
    const timings = Object.entries(RX_TIMINGS).map(([key, label]) =>
      el("label", null, "rx-timing", el("input", null, "", {type: "checkbox", name: "timing-" + key, checked: (schedule.timings || []).includes(key)}),
        el("span", label)));
    const timingBoxes = timings.map(label => label.querySelector("input"));
    const routeBox = el("fieldset", null, "rx-detail-group rx-route", el("legend", "注射"),
      rxLabeled("投与経路", route), rxLabeled("投与方法", administration));
    const detail = el("tr", null, "rx-detail", el("td", null, "", {colSpan: 6},
      el("div", null, "rx-detail-body", formNameBox,
        el("fieldset", null, "rx-detail-group rx-timings", el("legend", "服用時点"), ...timings,
          el("div", null, "rx-frequency", rxLabeled("1日の回数", perDay), rxLabeled("間隔（日）", interval)), directions.code),
        el("fieldset", null, "rx-detail-group rx-period", el("legend", "服用期間"), rxLabeled("開始日", started), rxLabeled("終了日", ended), periodNote, startDifference),
        routeBox), splitHint));
    detail.hidden = true;
    detail.id = "rx-rp-details-" + serial;
    toggle.setAttribute("aria-controls", detail.id);
    const expand = show => {
      detail.hidden = !show;
      toggle.setAttribute("aria-expanded", String(show));
      toggle.textContent = show ? "閉じる" : "詳細";
    };
    detail.revealField = () => expand(true);
    toggle.onclick = () => expand(detail.hidden);
    usageRow.hidden = pending;
    rp.append(usageRow, detail);
    rp.usageRow = usageRow;
    const continued = el("span", null, "rx-usage-full", {"aria-hidden": "true"});
    usageRow.querySelector(".rx-usage-layout").after(continued);
    rp.fitUsage = () => {
      const text = overflowText(usage);
      if (continued.textContent !== text) continued.textContent = text;
    };
    const retireLegacy = drugs => {
      for (const drug of drugs) legacyUsage.delete(drug);
    };
    // A readable legacy instruction is evidence for the heading, never an input for saving.
    rp.displayUsage = drugs => {
      const live = usage.value.trim();
      if (live) return live;
      drugs ??= rowsOf(rp);
      if (drugs.some(row => row.line.unreadable_direction)) return null;
      // A drug still belongs to the Rp while its name is being corrected.
      const targets = drugs.filter(row => !spare(row));
      const common = legacyUsage.get(targets[0]);
      return common && targets.every(row => legacyUsage.get(row) === common) ? common : "";
    };
    usage.addEventListener("input", () => {retireLegacy(rowsOf(rp)); rp.fitUsage(); rp.refreshHead();});
    rp.detail = detail;
    rp.head = rpHead;
    rp.expand = expand;
    rp.directions = directions;
    rp.inputs = {form, form_name: formName, usage, days, times, per_day: perDay, interval_days: interval, started_on: started,
      ended_on: ended, route, administration};
    rp.timingBoxes = timingBoxes;
    let lastHeadKey = "";
    rp.refreshHead = () => {
      if (!rp.number) {rpHead.hidden = true; return;}
      rpHead.hidden = false;
      const drugs = rowsOf(rp);
      const title = "剤" + rp.number + "・" + drugs.length + "薬";
      const methods = [], checks = [];
      const addUnique = (list, text) => {if (text && !list.includes(text)) list.push(text);};
      // Label RP-level supplements with their origin so they are not mistaken for confirmed drug instructions.
      for (const item of directions.direction().supplements || []) {
        if (item?.text) addUnique(methods, "剤補足:" + rxSupplementText(item));
      }
      if (rp.hasSpacing()) addUnique(methods, "間隔指定");
      if (rp.periodWarning.textContent) addUnique(checks, "期間を確認");
      if (rp.sharedPack) addUnique(methods, rp.sharedPack);
      if (drugs.some(row => row.line.pack_exclusion)) addUnique(methods, "包外あり");
      if (drugs.some(row => shownChanges.has(row.line.mix_no))) addUnique(checks, "混合の解除を確認");
      else if (drugs.some(row => row.line.mix_no)) addUnique(methods, "混合あり");
      const notesByRow = new Map();
      const addNote = (row, text, kind) => {
        const notes = notesByRow.get(row) || [];
        if (!notes.some(note => note.text === text && note.kind === kind)) notes.push({text, kind});
        notesByRow.set(row, notes);
      };
      for (const {label, needs, rows, rowLabel} of grid.instructionSummaryForRp?.(rp, drugs) || []) {
        addUnique(needs ? checks : methods, label);
        if (rowLabel) for (const row of rows) addNote(row, rowLabel, "rx-schedule");
      }
      const missing = (requiredByRp.get(rp) || 0) + (grid.instructionUnconfirmedForRp?.(rp, requiredInputs) || 0);
      const cmp = comparisonByRp.get(rp) || null;
      const period = [shortPeriod(started.value, ended.value), rp.previousEnd && "前回" + rp.previousEnd + "まで", startDifference.textContent].filter(Boolean).join("　");
      const daysUnit = form.value && form.value !== "1" && form.value !== "2" ? "日間" : "日分";
      if (usage.value.trim()) retireLegacy(drugs);
      const daysText = rpDaysText(drugs, days.value, daysUnit, addNote);
      // The heading can be unchanged even when two drugs have exchanged instructions.
      for (const row of drugs) syncRowNotes(row, notesByRow.get(row));
      if (rxKind() === "temporary") addUnique(methods, "今回のみの臨時");
      const usageText = (rp.displayUsage(drugs) ?? "用法読取不能") || RX_EP_FORMS[form.value] || "用法未入力";
      const summary = [usageText, daysText, times.value && times.value + "回分", period].filter(Boolean).join("　");
      const timingKey = timingBoxes.filter(box => box.checked).map(box => box.name.slice(7)).join(",");
      const cmpKey = cmp ? [cmp.uncomparableDrugs, cmp.changedDrugs, cmp.instructionDiffs, cmp.uncomparableInstructions] : null;
      const key = JSON.stringify([title, summary, timingKey, methods, checks, missing, cmpKey]);
      if (key === lastHeadKey) return;
      lastHeadKey = key;
      rpHead.setAttribute("aria-label", title + "の要約");
      rpHeadTitle.textContent = title;
      const nodes = [];
      if (summary) nodes.push(el("span", summary, "rx-rp-head-usage"));
      // Priority order: missing inputs & required checks -> prior comparison diffs -> quiet normal methods.
      nodes.push(chip("要入力" + missing + "件", missing ? "warn" : "muted"));
      if (checks.length) nodes.push(chip(checks.join("・"), "warn"));
      if (cmp?.uncomparableDrugs) nodes.push(chip("前回比較不能" + cmp.uncomparableDrugs + "薬", "warn"));
      if (cmp?.changedDrugs) nodes.push(chip("前回差" + cmp.changedDrugs + "薬", "info"));
      if (cmp?.uncomparableInstructions) nodes.push(chip("指示比較不能" + cmp.uncomparableInstructions + "件", "warn"));
      if (cmp?.instructionDiffs) nodes.push(chip("指示差" + cmp.instructionDiffs + "件", "info"));
      if (methods.length) nodes.push(el("span", methods.join("　"), "rx-rp-head-methods"));
      rpHeadMeta.replaceChildren(...nodes);
    };
    // A conflicting manual count remains editable. It cannot change a fixed
    // official frequency or make the other drugs' correct amounts look wrong.
    rp.dailyCount = () => directions.selected()?.per_day || perDay.value;
    rp.relabel = () => {
      const name = "剤" + rp.number;
      const labels = {usage: "用法", days: "日数", times: "回数", form: "剤形", form_name: "剤形名", per_day: "1日の回数",
        interval_days: "間隔（日）", started_on: "開始日", ended_on: "終了日", route: "投与経路", administration: "投与方法"};
      for (const [key, text] of Object.entries(labels)) {
        rp.inputs[key].rxFieldName = text;
        rp.inputs[key].setAttribute("aria-label", name + " " + text);
      }
      toggle.setAttribute("aria-label", name + "の詳細");
      op.setAttribute("aria-label", name + "の操作");
      addDrug.setAttribute("aria-label", name + "に薬品を追加");
      supplements.relabel(name);
      // A drug's optional fields travel with it through a split, move, join or undo.
      for (const panel of rp.querySelectorAll(".rx-amount-row")) if (panel.drug.parentNode !== rp) panel.remove();
      const drugs = rowsOf(rp);
      splitHint.hidden = drugs.length < 2;
      drugs.forEach((row, index) => {
        row.relabel(name, index + 1);
        if (row.nextElementSibling !== row.amountRow) row.after(row.amountRow);
      });
    };
    op.onclick = () => openRpMenu(rp, usage);
    const showSchedule = () => {
      const times = timingBoxes.filter(box => box.checked).map(box => box.name.slice(7));
      const manual = !perDay.readOnly && perDay.value;
      scheduleText.textContent = [rxTimings(times), manual && "1日" + manual + "回",
        interval.value && "間隔 " + interval.value + "日"].filter(Boolean).join(" ／ ");
    };
    const showCounts = () => {
      const prn = form.value === "2";
      countWarning.textContent = prn && days.value ? "頓服です。「日分」を空にして「回分」を入力してください。" :
        !prn && times.value ? "頓服の「回分」が残っています。回数を空にするか、剤形を確認してください。" : "";
    };
    for (const input of [...timingBoxes, interval]) input.addEventListener("input", () => {showSchedule(); rp.refreshHead();});
    for (const input of [days, times]) input.addEventListener("input", showCounts);
    const applyKind = () => {
      const value = form.value;
      rp.kind = RX_EP_KINDS[value] || "";
      // Keep non-empty instructions visible and editable. The server rejects
      // incompatible fields until the user clears them or restores the form.
      daysBox.hidden = value === "2" && !days.value && !days.validity?.badInput;
      timesBox.hidden = value !== "2" && !times.value && !times.validity?.badInput;
      daysLabel.textContent = value && value !== "1" && value !== "2" ? "日間" : "日分";
      days.placeholder = value && value !== "1" && value !== "2" ? "任意" : "";
      routeBox.hidden = value !== "5" && !route.value && !administration.value.trim();
      formNameBox.hidden = value !== "9" && !formName.value.trim();
      showSchedule();
      showCounts();
      for (const row of rowsOf(rp)) row.showBasis(value, rp.dailyCount());
    };
    for (const input of [usage, perDay]) input.addEventListener("input", applyKind);
    form.addEventListener("input", () => {
      applyKind();
      if ((form.value !== "5" && !routeBox.hidden) || (form.value !== "9" && !formNameBox.hidden)) expand(true);
      rp.refreshPeriod();
    });
    rp.hasSpacing = () => Number(interval.value) > 1 || supplements.fields.some(field => field.kind.value === "3");
    // ---- The period: the end follows the start and the days unless it was typed (the server keeps the same rule).
    let calculatedEnd = "", endCleared = false, calculationFailed = false, periodRequest, periodPaused = false;
    // A value can be replaced without an input event. Only the actual result follows the start and days.
    const isCalculated = () => !!calculatedEnd && ended.value === calculatedEnd;
    // Cancelling a read (including removal of this rp) must not erase a completed failure.
    const setPeriodWarning = (text = "", failed = false) => {
      rp.periodWarning.textContent = text;
      calculationFailed = failed;
    };
    rp.cancelPeriod = () => {
      periodRequest?.cancel();
      periodRequest = null;
      rp.periodRead = null;
      periodPaused = false;
    };
    rp.pausePeriod = () => {
      if (!rp.periodRead) return;
      const pending = Boolean(periodRequest && !ended.value);
      rp.cancelPeriod();
      periodPaused = pending;
    };
    // Returning to the form resumes a paused read. Restoring rows can also
    // reattach an rp, but must not retry a completed failure or a live read.
    rp.resumePeriod = state => {
      if ((periodPaused || state?.calculating) && !periodRequest && !ended.value && !calculationFailed) rp.refreshPeriod(true);
    };
    rp.refreshPeriod = (onlyDerived = false) => {
      const count = rxNumber(days.value);
      const eligible = form.value === "1" && !rp.hasSpacing() && started.value && Number.isInteger(count) &&
        count >= 1 && count <= 999 && days.validity?.valid !== false;
      if (eligible && !ended.value && !ended.validity?.badInput && periodRequest &&
          periodRequest.asked.started_on === started.value && periodRequest.asked.days === String(count)) return;
      rp.cancelPeriod();
      const show = () => {periodText.textContent = rxPeriodText(started.value, ended.value); rp.refreshHead();};
      if (ended.validity?.badInput || (onlyDerived && ended.value && !isCalculated())) {show(); return;}
      if (isCalculated()) ended.value = "";
      calculatedEnd = "";
      periodNote.textContent = "";
      if (ended.value) setPeriodWarning("終了日は入力済みです。期間を確認してください。");
      else if (rp.hasSpacing() && form.value === "1") setPeriodWarning("間隔指定あり。見込みには詳細の終了日が必要です。");
      else setPeriodWarning();
      show();
      if (ended.value || !eligible || endCleared) return;
      const asked = {started_on: started.value, days: String(count)};
      const read = readPeriod(asked);
      periodRequest = read;
      rp.periodRead = (async () => {
        try {
          const data = await read.result;
          if (!rp.isConnected || periodRequest !== read || ended.value ||
              started.value !== asked.started_on || rxNumber(days.value) !== count) return;
          if (!data.ended_on) throw new Error();
          ended.value = data.ended_on;
          calculatedEnd = ended.value;
          periodNote.textContent = "開始日から計算";
          show();
          await periodFilled(ended);
        } catch {
          if (periodRequest === read && rp.isConnected) {
            setPeriodWarning("終了日を計算できません。日数と開始日を確認してください。", true);
            rp.refreshHead();
          }
        } finally {
          if (periodRequest === read) periodRequest = null;
        }
      })();
    };
    // The checked window already includes the end. Keep it derived for edits and undo.
    rp.applyRegularStart = (target, previousEnd) => {
      rp.cancelPeriod();
      rp.periodOrigin = "auto";
      rp.previousEnd = previousEnd;
      started.value = target.on;
      calculatedEnd = ended.value = target.through;
      periodText.textContent = rxPeriodText(started.value, ended.value);
      periodNote.textContent = "前回の続き・期間未確定";
      setPeriodWarning();
      rp.refreshHead();
    };
    rp.retireRegularStart = () => {
      rp.previousEnd = null;
      if (rp.periodOrigin !== "auto") {rp.refreshHead(); return;}
      rp.periodOrigin = "unknown_draft";
      started.value = "";
      rp.refreshPeriod();
    };
    // Only a typed end stops following.
    ended.addEventListener("input", event => {
      if (event?.rxFilled) return;
      rp.cancelPeriod();
      endCleared = !ended.value && !ended.validity?.badInput;
      calculatedEnd = ""; periodNote.textContent = ""; setPeriodWarning();
      periodText.textContent = rxPeriodText(started.value, ended.value);
      rp.refreshHead();
    });
    for (const control of [started, days, interval]) control.addEventListener("input", () => rp.refreshPeriod());
    rp.periodOrigin = "unknown_draft";
    started.addEventListener("input", event => {
      if (event.rxFilled || event.draftRestored) return;
      const previous = rp.startFromCarried || ["auto", "batch_reference", "manual_retype_auto"].includes(rp.periodOrigin);
      rp.periodOrigin = !started.value ? "cleared" : event.rxPreviousStart ? "batch_reference" : previous ? "manual_retype_auto" : "manual";
      rp.startFromBand = false;
      rp.startFromCarried = false;
      rp.startOrigin = "";
      delete started.dataset.startOrigin;
    });
    rp.draftDates = () => [Boolean(rp.startFromBand), isCalculated(), endCleared];
    rp.enteredEnd = () => isCalculated() ? null : ended.value || null;
    rp.restoreDates = ([band, calculated, cleared, startCleared = true]) => {
      // An empty date in a legacy draft may have been deliberately cleared.
      rp.periodOrigin = !started.value && startCleared ? "cleared" : "unknown_draft";
      rp.startFromBand = band;
      rp.startFromCarried = false;
      calculatedEnd = "";
      endCleared = cleared;
      rp.refreshPeriod();
      if (calculated && ended.value) {
        calculatedEnd = ended.value;
        periodNote.textContent = "開始日から計算";
        setPeriodWarning();
      }
    };
    rp.carry = () => ({periodOrigin: rp.periodOrigin, startFromBand: rp.startFromBand, startFromCarried: Boolean(rp.startFromCarried),
      endDerived: isCalculated(), endCleared,
      calculating: Boolean(periodRequest && !ended.value), calculationFailed, warning: rp.periodWarning.textContent,
      direction: directions.save(), review: rp.reviewState()});
    rp.adopt = (state, {keepDirection = false} = {}) => {
      rp.periodOrigin = state.periodOrigin;
      rp.startFromBand = state.startFromBand;
      rp.startFromCarried = Boolean(state.startFromCarried);
      endCleared = state.endCleared;
      calculatedEnd = state.endDerived ? ended.value : "";
      periodNote.textContent = calculatedEnd ? "開始日から計算" : "";
      setPeriodWarning(state.warning, state.calculationFailed);
      if (!keepDirection && state.direction.selected?.name === usage.value) directions.restore(state.direction);
      rp.restoreReview(state.review);
    };
    // Date undo owns only one field. Retain a prior failure only for an unchanged course.
    rp.restorePeriodFailure = warning => {
      rp.cancelPeriod();
      setPeriodWarning(warning, true);
      rp.refreshHead();
    };
    // Equal dates can have different origins. An explicit choice on either
    // course must survive a later change of the common start or day count.
    rp.keepEnteredDates = other => {
      const fixedStart = started.value && Boolean(rp.startFromBand) !== Boolean(other.startFromBand);
      const fixedEnd = ended.value && isCalculated() !== other.endDerived;
      if (fixedStart) rp.startFromBand = false;
      if (rp.periodOrigin === "auto" && other.periodOrigin !== "auto") rp.periodOrigin = other.periodOrigin;
      else if (other.periodOrigin === "cleared" || other.periodOrigin === "batch_reference" ||
          rp.periodOrigin === "manual" && !["manual", "auto"].includes(other.periodOrigin)) rp.periodOrigin = other.periodOrigin;
      if (fixedEnd) {
        calculatedEnd = "";
        periodNote.textContent = "個別に入力した終了日";
      }
      if (!ended.value && other.endCleared) endCleared = true;
      if (fixedStart || fixedEnd) {
        const fields = [fixedStart && "開始日", fixedEnd && "終了日"].filter(Boolean).join("と");
        options.message?.(`まとめた剤の${fields}は個別の入力を優先し、自動では変更しません。`);
      }
    };
    rp.hasInstructions = () => [form, formName, usage, days, times, perDay, interval, route, administration]
      .some(input => input.value.trim() || input.validity?.badInput) || timingBoxes.some(box => box.checked) ||
      supplements.fields.length || started.validity?.badInput || ended.validity?.badInput ||
      (started.value && !rp.startFromBand) || (ended.value && !isCalculated());
    rp.settleReads = async () => {
      directions.close();
      for (const row of rowsOf(rp)) row.closeDrugPicker?.();
      await rp.periodRead;
    };
    // A note-only correction must not relabel an unchanged electronic form as manually selected.
    const storedForm = record?.prescription_id && !options.copied && first.kind_source === "" && first.direction?.form;
    rp.values = () => ({
      usage: usage.value.trim(), line_kind: rp.kind,
      kind_source: !form.value || form.value === storedForm ? "" : "manual",
      direction: {...directions.direction(), form_name: formName.value.trim()},
      timings: timingBoxes.filter(box => box.checked).map(box => box.name.slice(7)),
      per_day: rxNumber(perDay.value), interval_days: rxNumber(interval.value),
      days: rxNumber(days.value), times: rxNumber(times.value),
      started_on: started.value || null, ended_on: ended.value || null,
      route: route.value, administration: administration.value.trim(),
    });
    rxInstructionReview(rp, () => named(rp).length > 0);
    const prepPending = hide => {
      usageRow.hidden = hide;
      for (const row of rowsOf(rp)) {
        row.parts.codes.hidden = hide;
        row.op.hidden = hide;
        const nameCell = row.querySelector(".rx-c-name");
        for (const cell of row.querySelectorAll("td")) {
          if (cell !== nameCell) cell.hidden = hide;
        }
        nameCell.colSpan = hide ? 5 : 1;
        if (!hide) row.inputs.drug_name.placeholder = "薬品名・規格";
        else row.inputs.drug_name.placeholder = "新しい剤を追加";
      }
    };
    rp.promote = () => {
      rp.className = "rx-rp";
      prepPending(false);
      applyKind();
    };
    rp.applyKind = applyKind;
    for (const line of lines.length ? lines : [{}]) rp.insertBefore(drugRow(line), usageRow);
    prepPending(pending);
    applyKind();
    periodText.textContent = rxPeriodText(started.value, ended.value);
    if (rp.hasSpacing() && !ended.value && form.value === "1") {
      setPeriodWarning("間隔指定あり。見込みには詳細の終了日が必要です。");
    }
    return rp;
  }
  grid.rpBody = rpBody;
  // Reuse the source nodes: read evidence, review controls and identity belong to the row, never its position.
  grid.restoreRows = (parts, prepare) => {
    dropUndo();
    grid.history?.clear();
    for (const rp of rps()) removeRp(rp);
    for (const part of parts) {
      const rp = part.source || rpBody([]);
      for (const row of rowsOf(rp)) row.remove();
      for (const drug of part.drugs) {
        const row = drug.source || drugRow();
        rp.insertBefore(row, rp.usageRow);
        drug.apply(row);
      }
      part.apply(rp);
      fresh.before(rp);
      rp.applyKind();
    }
    prepare(allRows());
    edited();
  };
  // ---- Building, adding and removing.
  grid.load = (lines, groups = [], mixes = [], rpNumbers = null, sourcePositions = null) => {
    delete grid.rpSplit;
    originRecord = null;
    clearComparison();
    requiredByRp.clear();
    requiredInputs.clear();
    dropUndo();
    grid.history?.clear();
    grid.clearPrepEditor?.();
    grid.clearInstructions?.();
    for (const rp of rps()) removeRp(rp);
    const numbers = rpNumbers?.length === lines.length ? rpNumbers : rxRpNumbers(lines);
    // Positions in groups and instructions refer to the supplied row order.
    // Never move a later line ahead of an intervening drug by grouping a repeated number.
    const runs = [];
    numbers.forEach((number, index) => {
      if (!index || numbers[index - 1] !== number) runs.push([]);
      runs[runs.length - 1].push(index);
    });
    const bodies = runs.map(indices => {
      const body = rpBody(indices.map(i => lines[i]));
      // Moves, undo and draft recovery reuse the row node. An inserted row has no source.
      rowsOf(body).forEach((row, i) => {row.loadedPosition = sourcePositions?.[indices[i]] ?? indices[i] + 1;});
      return body;
    });
    for (const body of bodies) fresh.before(body);
    if (!bodies.length) fresh.before(rpBody([]));
    const rows = allRows(), keys = rows.map(row => row.dataset.key);
    if (lines.length) for (const row of rows) row.recordedDrug = true;
    prep.groups = (groups || []).map(group => ({...group, keys: (group.positions || []).map(position => keys[position - 1]).filter(Boolean)}));
    prep.mixes = (mixes || []).map(mix => ({...mix, members: rows.filter(row => row.line.mix_no === mix.mix_no).map(grid.mixComponent)}));
    notify();
  };
  grid.reset = () => {
    delete grid.rpSplit;
    originRecord = null;
    clearComparison();
    requiredByRp.clear();
    requiredInputs.clear();
    dropUndo();
    grid.history?.clear();
    grid.clearPrepEditor?.();
    grid.clearInstructions?.();
    for (const rp of rps()) removeRp(rp);
    fresh.before(rpBody([]));
    prep.groups = []; prep.mixes = [];
    notify();
  };
  // The empty row at the end is an rp waiting for its first drug name.
  function newPending() {
    fresh = rpBody([], true);
    table.append(fresh);
  }
  // Typing a name into it starts a new rp there.
  grid.promote = () => {
    if (grid.full()) {
      options.message?.("薬剤は" + RX_MAX_LINES + "行までです。");
      return null;
    }
    const rp = fresh;
    rp.promote();
    newPending();
    notify();
    return rp;
  };
  grid.pendingRow = () => fresh.querySelector(".rx-drug");
  // Settle neither a highlighted choice nor an in-flight re-selection by submitting the old value.
  grid.pendingChoice = ({resuming = false} = {}) => {
    // An unfocused debounce is not a visible picker when resuming a parked
    // form. It still blocks submission until the product choice is settled.
    const blocks = input => !resuming || input === document.activeElement || input.getAttribute("aria-expanded") === "true";
    for (const rp of rps()) {
      const drug = rowsOf(rp).find(row => row.choosingDrug() && blocks(row.inputs.drug_name));
      if (drug) return drug.inputs.drug_name;
      if (rp.directions.choosing() && blocks(rp.inputs.usage)) return rp.inputs.usage;
    }
    return null;
  };
  grid.appendDrug = rp => {
    if (rp.parentNode !== table || rp === fresh) return;
    const row = grid.insertRow(rp);
    row?.inputs.drug_name.focus();
  };
  grid.insertRow = (rp, after = null, before = null, line = {}) => {
    if (grid.full()) {options.message?.(`薬剤は${RX_MAX_LINES}行までです。`); return null;}
    const row = drugRow(line);
    if (before) rp.insertBefore(row, before);
    else if (after) after.after(row);
    else rp.insertBefore(row, rp.usageRow);
    rp.applyKind();
    edited();
    const focus = (after || before || rowsOf(rp)[0])?.inputs.drug_name || rp.inputs.usage;
    grid.history?.order(`${rp.getAttribute("aria-label")}に薬剤を追加しました。`, [rp], focus, () => {
      row.closeDrugPicker?.();
      options.unmark?.(row.inputs.drug_name);
      row.remove();
      rp.applyKind();
    });
    return row;
  };
  // A QR instruction can span Rps. Check the picks made before the rows left,
  // including picks on an Rp that will be removed and may later be restored.
  function forgetDepartedTargets(sources, departed) {
    for (const source of sources) {
      for (const row of departed) source.directions.forgetRemovedTarget(row);
    }
  }
  function reviewRemainingInstructions(rp, departed) {
    if (departed.some(row => row.wasNamed) && !named(rp).length) rp.rememberInstructions();
  }
  grid.removeRow = (row, {undo = true} = {}) => {
    const rp = grid.rpOf(row);
    if (!rp) return;
    const limit = grid.defaultPrep?.limit({type: "removeRow", row});
    if (limit) {
      options.message?.(limit, {untilChange: true});
      return rp;
    }
    row.closeDrugPicker?.();
    options.unmark?.(row.inputs.drug_name);
    const index = rowsOf(rp).indexOf(row);
    const list = rps();
    if (undo) rp.before(removedAt);
    const shared = rp.values(), state = rp.carry();
    row.remove();
    forgetDepartedTargets(list, [row]);
    reviewRemainingInstructions(rp, [row]);
    let rpRemoved = false, placeholder = null;
    if (!rowsOf(rp).length) {
      if (list.length > 1) {removeRp(rp); rpRemoved = true;} else rp.insertBefore(placeholder = drugRow({}), rp.usageRow);
    }
    if (undo) {
      lastRemoved = {row, rp, index, placeholder, shared, state};
      const name = row.inputs.drug_name.value.trim() || "空欄の薬剤";
      const notes = [];
      const remainingKeys = new Set(allRows().map(item => item.dataset.key));
      for (const group of prep.groups) {
        if (group.keys.includes(row.dataset.key) && !group.keys.some(key => remainingKeys.has(key))) {
          notes.push(`${group.label || (RX_PREP_KINDS[group.kind] || "グループ") + group.group_no}の対象なし`);
        }
      }
      if (Number.isInteger(row.line.mix_no)) {
        const changed = grid.mixPlan().changes.get(row.line.mix_no);
        if (changed) notes.push(`元の混合${row.line.mix_no} ${changed.reason}`);
      }
      if (row.line.pack_exclusion) {
        notes.push(`包外（${RX_PACK_EXCLUSIONS[row.line.pack_exclusion] || "その他"}）`);
      }
      const text = [`${name}を外しました。`, ...notes, notes.length ? "調剤欄で確認してください。" : ""].filter(Boolean).join("　");
      const restore = el("button", "元に戻す", "text-button rx-undo", {type: "button"});
      restore.onclick = () => grid.undo();
      undoBar.replaceChildren(el("span", text), restore);
      undoBar.hidden = false;
    }
    if (!rpRemoved) rp.applyKind();
    edited();
    return rpRemoved ? null : rp;
  };
  grid.undo = () => {
    const removed = lastRemoved;
    if (!removed) return;
    if (grid.full()) {undoBar.firstChild.textContent = `上限の${RX_MAX_LINES}行です。戻すには空きが必要です。`; return;}
    lastRemoved = null;
    undoBar.hidden = true;
    undoBar.replaceChildren();
    let rp = removed.rp;
    const current = rp.values();
    // A calculation finishing during the undo window is not an instruction edit.
    if (removed.state.calculating && rp.carry().endDerived) current.ended_on = removed.shared.ended_on;
    const different = JSON.stringify(current) !== JSON.stringify(removed.shared);
    const free = removed.placeholder?.isConnected && spare(removed.placeholder);
    if (different) {
      // A different form can turn a day into a single dose. Restore a separate Rp
      // with the original fields when a sibling changed during the undo window.
      rp = rpBody([removed.shared]);
      rowsOf(rp)[0].remove();
      rp.adopt(removed.state);
      if (removed.rp.isConnected) removed.rp.after(rp);
      if (free && !removed.rp.hasInstructions()) removeRp(removed.rp);
    } else {
      if (free) removed.placeholder.remove();
      if (!named(rp).length) rp.restoreReview(removed.state.review);
    }
    restoreRp(rp, removedAt);
    rp.insertBefore(removed.row, rowsOf(rp)[removed.index] || rp.usageRow);
    rp.applyKind();
    rp.resumePeriod(removed.state);
    edited();
    removed.row.inputs.drug_name.focus();
    rxNotify(removed.row.inputs.drug_name);
  };
  // A move may never change the meaning of a dosage or discard a shared instruction.
  function prepareMove(from, target, rows) {
    const incomplete = [...Object.values(from.inputs), ...Object.values(target?.inputs || {})]
      .find(input => input.validity?.badInput);
    if (incomplete) {
      revealEditorField(incomplete);
      options.message?.(incomplete.getAttribute("aria-label") + "を最後まで入力してください。");
      return false;
    }
    if (!target) return true;
    const carry = from.checkInstructions();
    if (carry) {carry.focus(); return false;}
    // A failed calculation and an untouched end both serialize as a blank date.
    const state = from.carry(), destination = target.carry();
    if (state.calculationFailed !== destination.calculationFailed) {
      const failed = state.calculationFailed ? from : target;
      options.message?.(`薬を移しませんでした。剤${failed.number}の${failed.periodWarning.textContent}`, {untilChange: true});
      return false;
    }
    const given = from.values(), to = target.values();
    if (!from.hasInstructions() && rows.every(row => !row.hasAmount())) return true;
    if (given.direction.form !== to.direction.form) {
      options.message?.("剤形が異なります。用量を確認してから移してください。");
      return false;
    }
    if (given.route !== to.route || given.administration !== to.administration) {
      options.message?.("投与経路や投与方法が異なります。注射の指示を確認してください。");
      return false;
    }
    if (state.calculating !== destination.calculating) {
      options.message?.("終了日の計算が終わってから移してください。");
      return false;
    }
    if (JSON.stringify(given) !== JSON.stringify(to)) {
      options.message?.("用法・補足・日数・期間が一致する剤にだけ移せます。");
      return false;
    }
    target.keepEnteredDates(state);
    return true;
  }
  // Into an existing rp, or a new one with the same usage that ``place`` puts in the table.
  const moveRows = (rows, target, place, label) => {
    const rp = grid.rpOf(rows[0]);
    if (!prepareMove(rp, target, rows)) return false;
    const list = rps(), fromRows = rowsOf(rp), fromState = rp.carry();
    const targetRows = target ? rowsOf(target) : null, targetReview = target?.reviewState();
    const to = target || rpBody([{...rp.values()}]);
    if (!target) rowsOf(to).forEach(blank => blank.remove());
    for (const row of rows) to.insertBefore(row, to.usageRow);
    forgetDepartedTargets(list, rows);
    if (!target) {
      to.adopt(fromState);
      place(to);
      to.resumePeriod(fromState);
    }
    if (!rowsOf(rp).length) {
      rp.before(movedFrom);
      removeRp(rp);
    } else {
      reviewRemainingInstructions(rp, rows);
      rp.applyKind();
    }
    to.applyKind();
    edited();
    const groups = rp.isConnected ? [to, rp] : [to];
    grid.history?.order(label, groups, rows[0].inputs.drug_name, () => {
      // A different Rp may have picked a shared instruction since the move.
      forgetDepartedTargets(rps(), rows);
      restoreRp(rp, movedFrom);
      for (const row of fromRows) rp.insertBefore(row, rp.usageRow);
      // The history has already checked the shared inputs. Restore the row
      // review without replacing a newer period result with the old snapshot.
      rp.restoreReview(fromState.review);
      rp.resumePeriod(fromState);
      rp.applyKind();
      if (!target) removeRp(to);
      else {
        for (const row of targetRows) target.insertBefore(row, target.usageRow);
        target.restoreReview(targetReview);
        target.applyKind();
      }
    });
    return true;
  };
  grid.joinPrevious = rp => {
    const list = rps(), at = list.indexOf(rp);
    return at >= 1 && moveRows(rowsOf(rp), list[at - 1], null, "前の剤とまとめました。");
  };
  // Rows from this one down become a new rp with the same usage.
  grid.split = row => {
    const rp = grid.rpOf(row), rows = rowsOf(rp), at = rows.indexOf(row);
    if (at >= 1) moveRows(rows.slice(at), null, next => rp.after(next), `剤${rp.number}から新しい剤に分けました。`);
  };
  grid.moveRow = (row, target) => {
    moveRows([row], target, next => fresh.before(next), target ? `剤${target.number}へ移しました。` : "新しい剤へ移しました。");
  };

  // The plan owns order and numbering. Keep the live drug nodes (and their source keys),
  // including the rows of a mixture, together throughout the operation.
  grid.applyRpSplit = (plan, request, source, focus, title) => {
    const original = rowsOf(source), rows = allRows(), children = new Map();
    const bindings = new Map(), mixtures = new Map(), shared = source.values(), state = source.carry();
    const trace = [...plan.trace].sort((a, b) => a.line_no - b.line_no);
    for (const ref of trace) {
      const row = rows[ref.old_line - 1];
      if (!original.includes(row)) continue;
      const line = plan.lines[ref.line_no - 1];
      if (!children.has(ref.rp_no)) {
        const child = rpBody([{...shared, days: line.days, started_on: line.started_on, ended_on: line.ended_on}]);
        rowsOf(child).forEach(blank => blank.remove());
        child.adopt({...state, review: null, ...(line.days !== shared.days &&
          {endDerived: false, endCleared: !line.ended_on, warning: "", calculationFailed: false}),
          ...(line.started_on !== shared.started_on &&
            {periodOrigin: "manual", startFromBand: false, startFromCarried: false})});
        children.set(ref.rp_no, child);
      }
    }
    const parts = [...children.values()];
    dropUndo();
    for (const child of parts) source.before(child);
    for (const ref of trace) {
      const child = children.get(ref.rp_no);
      if (child) child.insertBefore(rows[ref.old_line - 1], child.usageRow);
    }
    removeRp(source);
    for (const child of parts) child.applyKind();
    for (const item of grid.instructions) {
      if (!item._rps.includes(source)) continue;
      bindings.set(item, item._rps);
      item._rps = item._rps.flatMap(rp => rp === source ? parts : [rp]);
    }
    for (const mix of prep.mixes) {
      const members = original.filter(row => row.line.mix_no === mix.mix_no);
      if (!members.length) continue;
      mixtures.set(mix, {members: mix.members, ratio_text: mix.ratio_text});
      mix.members = members.map(grid.mixComponent);
      mix.ratio_text = plan.mixes[mix.mix_no - 1].ratio_text;
    }
    grid.rpSplit = request;
    edited();
    const form = table.closest("form"), received = form.querySelector('[name="received_at"]');
    const receivedAt = received.value, canEdit = grid.changeScope(), sameEdition = grid.editionScope();
    const reason = el("span", "受付日時が変わったため、剤の分離を戻せません。「受付・処方元」で確認し、分離時の日時が正しければ元に戻してから再度お試しください。");
    const dismiss = () => reason.remove();
    const blockedHint = () => {
      if (grid.rpSplit !== request || received.value === receivedAt || !canEdit() || !sameEdition() || !form.reviewPatient()) return;
      received.addEventListener("input", dismiss, {once: true});
      return reason;
    };
    const divided = parts.length > 1;
    grid.history.remember(title + (divided ? "の回答に合わせて剤を分けました。" : "の回答に合わせて期間を変更しました。") +
      "未保存です。", divided ? "剤の分離" : "期間の変更", parts, unchanged => {
      if (grid.rpSplit !== request || !parts.every(unchanged)) {
        return {note: "分けた剤の内容が変わりました。入力を残しています。訂正元と照合してください。"};
      }
      parts[0].before(source);
      for (const row of original) source.insertBefore(row, source.usageRow);
      for (const child of parts) removeRp(child);
      for (const [item, prior] of bindings) item._rps = prior;
      for (const [mix, prior] of mixtures) Object.assign(mix, prior);
      source.applyKind();
      delete grid.rpSplit;
      return {focus};
    }, blockedHint);
    grid.history.bar.querySelector("button").focus();
  };

  // ---- Saving: lines with their rp numbers, and the groups and mixes resolved to positions.
  grid.collect = ({changes, numbers} = grid.mixPlan(), sourceRows) => {
    const lines = [], keys = [];
    let number = 0;
    for (const rp of rps()) {
      const rows = named(rp);
      if (!rows.length) continue;
      number++;
      const shared = rp.values();
      for (const row of rows) {
        const own = rxDrugValues(row);
        lines.push({...own, ...shared, rp_no: number});
        keys.push(row.dataset.key);
        sourceRows?.push(row.loadedPosition ?? null);
      }
    }
    const prep_groups = [];
    for (const group of prep.groups) {
      const positions = group.keys.map(key => keys.indexOf(key) + 1).filter(position => position > 0).sort((a, b) => a - b);
      if (!positions.length) continue;
      prep_groups.push({group_no: prep_groups.length + 1, kind: group.kind, label: group.label ?? "", timings: group.timings || [],
        note: group.note ?? "", positions});
    }
    // The preview and the save show the same proposed removal. Only the save asks the reader to approve it.
    const mixes = [];
    for (const mix of prep.mixes) {
      if (changes.has(mix.mix_no)) continue;
      const member = lines.find(line => line.mix_no === mix.mix_no);
      const mix_no = numbers.get(mix.mix_no);
      mixes.push({mix_no, rp_no: member.rp_no, ratio_text: mix.ratio_text ?? "", note: mix.note ?? ""});
    }
    for (const line of lines) applyMix(line, changes, numbers);
    return {lines, prep_groups, mixes};
  };
  function applyMix(line, changes, numbers) {
    if (changes.has(line.mix_no)) line.mixing = null;
    line.mix_no = numbers.get(line.mix_no) ?? null;
  }
  // A successful save can leave the workspace open. Reopen the approved rows here too, so every
  // usage check, quantity and preparation instruction starts from that save. Picker marks stay local.
  grid.saved = savedRecord => {
    const {lines, prep_groups, mixes} = savedRecord;
    // Match collect's order, skipping empty rps. Never infer automatic dates or totals from saved values.
    const bodies = rps().filter(rp => named(rp).length);
    const states = bodies.map(rp => rp.carry());
    const rows = bodies.flatMap(named);
    const saved = lines.map((line, index) => {
      const {form, adopted, masterUnit} = rows[index].dataset;
      return {...line, form_code: form, adopted: adopted ? adopted === "1" : null, masterUnit};
    });
    grid.load(saved, prep_groups, mixes);
    originRecord = keepOrigin(savedRecord);
    rps().forEach((rp, index) => {
      const state = states[index];
      // 前回からの自動入力は登録まで。再照合で外せる下書きに戻さず、履歴から開いたときと同じ期間を使う。
      // 職員が一括入力した開始日とその計算結果は、引き続き同じ画面で変更できる。
      const period = state.periodOrigin === "auto" ? rp.carry() : state;
      rp.adopt({...period, direction: state.direction, review: null});
      rp.refreshHead();
    });
  }

  // ---- Menus.
  grid.menu = null;
  // Capture after blur commits the previous field. The destination menu keeps
  // the original snapshot, including the prescription and patient editions.
  function menuScope(rp, back, row = null) {
    const selection = grid.readSelection(), rows = rowsOf(rp);
    const current = () => selection.current({periodRows: row ? [row] : rows});
    const valid = (check = current) => table.contains(rp) && (!row || grid.rpOf(row) === rp) && check();
    const expired = () => {
      options.message?.(selection.reason || "患者、処方、選択範囲、編集権限を確認し、操作を開き直してください。");
      if (back.isConnected) back.focus();
    };
    const show = (anchor, label, items) => {
      if (!valid()) return expired();
      const guarded = items.filter(Boolean).map(item => ({...item, run: () => {
        if (valid(item.current)) return item.run();
        expired();
      }}));
      grid.menu.show(anchor.closest(".rx-c-op"), "rx-menu", label, guarded, back, anchor);
    };
    return {selection, show};
  }
  function openRowMenu(row, back) {
    const rp = grid.rpOf(row);
    if (!rp || !grid.menu) return;
    // Leaving a dose field fires change. Commit it before reading the menu's targets.
    row.op.focus({preventScroll: true});
    if (!table.contains(row) || grid.rpOf(row) !== rp) return;
    const list = rps(), at = list.indexOf(rp), rows = rowsOf(rp), index = rows.indexOf(row);
    const scope = menuScope(rp, back, row), {selection} = scope;
    const name = row.inputs.drug_name.value.trim() || "薬品名を入力してください";
    const count = selection.selected.length;
    const label = `${rp.getAttribute("aria-label")}・この薬　${name}` +
      (count ? `　選択中 ${count}薬（この薬${marked(row) ? "を含む" : "は未選択"}）` : "");
    const items = [
      {label: marked(row) ? "この行の選択を解除" : "この行を選ぶ", hint: "Space", keys: [" "], keepFocus: true,
        disabled: !selection.rows.includes(row), run: () => {
          grid.toggleSelection(row);
          back.focus();
        }},
      row.dataset.code && {label: "薬品を選び直す", run: row.reselectDrug},
      {label: "上に薬剤を挿入", hint: "Shift+O", keys: ["O"], disabled: grid.full(), reason: "上限です。行数を確認", run: () => grid.insertRow(rp, null, row)?.inputs.drug_name.focus()},
      {label: "下に薬剤を挿入", hint: "O", keys: ["o"], disabled: grid.full(), reason: "上限です。行数を確認", run: () => grid.insertRow(rp, row)?.inputs.drug_name.focus()},
      {label: "この薬剤を外す", hint: "Del", keys: ["Delete", "Del"], run: () => {
        const left = grid.removeRow(row);
        const next = left ? rowsOf(left)[Math.min(index, rowsOf(left).length - 1)] : rps()[Math.min(at, rps().length - 1)]?.querySelector(".rx-drug");
        (next?.inputs.drug_name || undoBar.querySelector("button"))?.focus();
      }},
      {label: "前の剤とまとめる", hint: "J", keys: ["j", "J"], disabled: at < 1, reason: "2剤目以降で操作", run: () => joinInto(rp, back)},
      {label: "ここから下を新しい剤に分ける", hint: "S", keys: ["s", "S"], disabled: index < 1, reason: "剤の2行目以降で操作", run: () => {grid.split(row); back.focus();}},
      {label: "別の剤へ移す", hint: "M", keys: ["m", "M"], run: () => openMoveMenu(row, back, scope, label)},
      {label: "詳細を開く", hint: "D", keys: ["d", "D"], run: () => {row.openMore();}},
      grid.viewDrug && {label: "この薬を調剤別で見る", run: () => grid.viewDrug("prep", row, back)},
      grid.viewDrug && {label: "この薬の服用・投与を見る", run: () => grid.viewDrug("dose", row, back)},
      ...RX_ROW_ACTIONS.map(action => {
        const plan = grid.prepOperation(action.type, row, null, selection);
        const reason = action.type === "batch" && !plan.canOpen ?
          selection.pending || (count < 2 || !marked(row) ? "この薬を含めて2薬以上を選択" : "入力中の操作を終えてください") : "";
        return {label: action.label + plan.caption, reason, hint: action.hint, keys: action.keys,
          disabled: !plan.canOpen, current: plan.current, run: () => action.run(row, grid)};
      }),
    ];
    scope.show(row.op, label, items);
  }
  function openMoveMenu(row, back, scope, label) {
    const here = grid.rpOf(row);
    const items = rps().filter(rp => rp !== here).map((rp, index) => {
      const hint = index < 9 ? String(index + 1) : "";
      return {label: `${rp.getAttribute("aria-label")}へ`, hint, keys: hint ? [hint] : [],
        run: () => {grid.moveRow(row, rp); back.focus();}};
    });
    items.push({label: "新しい剤へ", hint: "N", keys: ["n", "N"], run: () => {grid.moveRow(row, null); back.focus();}});
    scope.show(row.op, label + "　この薬の移動先", items);
  }
  function openRpMenu(rp, back) {
    if (!grid.menu || !table.contains(rp)) return;
    const anchor = rp.usageRow.querySelector(".rx-op");
    anchor.focus({preventScroll: true});
    if (!table.contains(rp)) return;
    const scope = menuScope(rp, back), at = rps().indexOf(rp);
    const items = [
      {label: rp.detail.hidden ? "詳細を開く" : "詳細を閉じる", hint: "D", keys: ["d", "D"], run: () => {
        rp.expand(rp.detail.hidden);
        (rp.detail.hidden ? back : rp.inputs.per_day).focus();
      }},
      {label: "剤形を選ぶ", hint: "K", keys: ["k", "K"], run: () => {rp.inputs.form.focus();}},
      {label: "薬剤を足す", hint: "O", keys: ["o"], disabled: grid.full(), reason: "上限です。行数を確認", run: () => grid.appendDrug(rp)},
      {label: "前の剤とまとめる", hint: "J", keys: ["j", "J"], disabled: at < 1, reason: "2剤目以降で操作", run: () => joinInto(rp, back)},
    ];
    const names = rowsOf(rp).map(row => row.inputs.drug_name.value.trim()).filter(Boolean);
    scope.show(anchor, rp.getAttribute("aria-label") + "全体・" + names.length + "薬" +
      (names.length ? "　" + names[0] + (names.length > 1 ? " ほか" + (names.length - 1) + "薬" : "") : ""), items);
  }
  // Joined, an rp's own fields are gone: the focus goes to the usage of the rp it joined when it came from them.
  function joinInto(rp, back) {
    const target = rps()[rps().indexOf(rp) - 1];
    if (!grid.joinPrevious(rp)) {back?.focus(); return;}
    // The field it came from went with the rp (its usage row) unless it was a drug, which moved into the target.
    (back && !rp.contains(back) ? back : target?.inputs.usage)?.focus();
  }
  grid.openRowMenu = openRowMenu;
  grid.openRpMenu = openRpMenu;

  // ---- Enter follows incomplete fields. Tab still visits all controls in display order.
  function doseTarget(row) {
    const {amount, unit, potency} = row.inputs;
    if (!rxDoseUnits(amount.value.trim())) return amount;
    if (!unit.value.trim()) return unit;
    if (!potency.value) return potency;
    if (row.amountCheck) return row.amountCheck;
    // A single amount may be waiting for its first explicit dosage form.
    const issue = row.epForm && row.doseProblems()[0]?.[0];
    if (issue) revealEditorField(issue);
    return issue;
  }
  function countTarget(rp) {
    const {form, days, times} = rp.inputs;
    const [count, other] = form.value === "2" ? [times, days] : [days, times];
    if (other.value || other.validity?.badInput) return other;
    if (!count.value || count.validity?.valid === false) return count;
    const list = rps(), next = list[list.indexOf(rp) + 1];
    if (next) return rowsOf(next)[0].inputs.drug_name;
    return grid.full() ? options.reviewTarget?.() || count : grid.pendingRow().inputs.drug_name;
  }
  function instructionTarget(rp) {
    const {form, usage} = rp.inputs;
    if (!form.value) return form;
    const selected = rp.directions.selected();
    if (!selected || selected.name !== usage.value || selected.forms?.length && !selected.forms.includes(form.value)) return usage;
    return rp.checkInstructions() || countTarget(rp);
  }
  grid.enter = target => {
    const row = target.closest?.(".rx-drug");
    const rp = target.closest?.(".rx-rp");
    if (row && !rp) {
      // The empty row at the end: nothing typed leaves the table.
      if (target.name === "drug_name" && !target.value.trim()) {options.leave?.(); return true;}
      return false;
    }
    if (!rp) return false;
    if (row && target.name === "drug_name" && spare(row) && named(rp).length) {
      // Only a row explicitly requested by the operator can now be cancelled here.
      grid.removeRow(row, {undo: false});
      instructionTarget(rp).focus();
      return true;
    }
    if (row && (target.name === "code_system" || target.name === "drug_name" && row.manualEntry())) return false;
    if (row && target.name === "drug_code") {
      if (target.value.trim()) row.amountTarget().focus();
      return true;
    }
    if (row || target.name === "form" && target.value) {
      const drugs = rowsOf(rp);
      for (const drug of drugs.slice(row ? drugs.indexOf(row) : 0)) {
        const next = drug.inputs.drug_name.value.trim() ? doseTarget(drug) : drug.inputs.drug_name;
        if (next) {next.focus(); return true;}
      }
      instructionTarget(rp).focus();
      return true;
    }
    if (["usage", "days", "times"].includes(target.name)) {
      instructionTarget(rp).focus();
      return true;
    }
    return false;
  };
  grid.leave = () => options.leave?.();
  newPending();
  grid.load(rxStoredLines(record), record?.prep_groups, record?.mixes, record?.rp_numbers);
  originRecord = keepOrigin(record, {copied: Boolean(options.copied)});
  if (originRecord) for (const rp of rps()) rp.refreshHead();
  return grid;
}
function rxOverLimit(count) {
  return `薬剤は${RX_MAX_LINES}行までです。${count - RX_MAX_LINES}行分の空きが足りません。内容を確認して行数を減らしてください。`;
}

// Keep each Rp together. If an Rp is taller than the viewport, leave the last
// drug with its instructions whenever those rows fit. A split Rp gets its own
// pages so a continuation can never look like another Rp's instructions.
function rxTableBreaks(groups, room) {
  const pages = [];
  const fits = (first, last) => Math.ceil(last.bottom) - Math.floor(first.top) <= room;
  let page = [];
  for (const group of groups) {
    if (fits(group[0], group.at(-1))) {
      if (!page.length || !fits(page[0], group.at(-1))) pages.push(page = []);
      page.push(...group);
      continue;
    }
    page = [];
    const tail = group.findLastIndex(item => item.row.matches(".rx-drug"));
    for (const [i, item] of group.entries()) {
      const end = i === tail && fits(item, group.at(-1)) ? group.at(-1) : item;
      if (!page.length || !fits(page[0], end)) pages.push(page = []);
      page.push(item);
    }
    page = [];
  }
  return pages;
}

// Leave the original rows, fields and tab order intact. Clipping changes only
// presentation: Enter, validation and draft restore can still focus any row.
function rxTablePages(form, grid, controls, placeBack, waitForRelease) {
  const table = grid.table, port = table.parentElement;
  const button = (key, label) => el("button", label, "text-button rx-page-" + key,
    {type: "button", "aria-label": "処方の" + label + "のページ"});
  const previous = button("prev", "前"), next = button("next", "次");
  const range = el("span", "", "rx-page-range", {role: "status", "aria-atomic": "true"});
  controls.append(previous, range, next);
  let anchor = null, index = 0, lower = 0, upper = 0, closed = false;
  // Browsers can also scroll on focus or scrollIntoView. Only an oversized
  // row allows independent scrolling, and only within that row.
  const align = () => {
    const top = Math.min(upper, Math.max(lower, port.scrollTop));
    if (Math.abs(port.scrollTop - top) >= 1) port.scrollTop = top;
  };
  // A tall breakdown can scroll both inside the current page and under the
  // patient heading. Keep the caption with the input before adding context.
  let pageRoom = 0;
  // A jump can land on the same dose slot in several different medicines.
  // Use the detail heading when possible, otherwise repeat its current text
  // beside this slot only. The input already has its own accessible name.
  const drugNumber = el("span"), fullName = el("span");
  const medicine = el("span", null, "rx-more-name rx-portion-drug", {"aria-hidden": "true"}, drugNumber, fullName);
  medicine.style.display = "inline-block";
  medicine.style.maxWidth = "100%";
  medicine.style.paddingInlineStart = "var(--space-6)";
  function showNumberOnly(short) {
    drugNumber.style.display = short ? "" : "none";
    fullName.style.display = short ? "none" : "";
  }
  function identifyPortion(target, field, room, measure) {
    const row = target.closest(".rx-amount-row")?.drug;
    if (!row || document.activeElement !== target) return;
    const heading = row.moreLabel, top = heading.getBoundingClientRect().top;
    if (field.getBoundingClientRect().bottom - top <= room) {
      medicine.remove();
      return {top, bottom: field.getBoundingClientRect().bottom};
    }
    if (fullName.textContent !== heading.textContent) fullName.textContent = heading.textContent;
    if (drugNumber.textContent !== row.drugLabel) drugNumber.textContent = row.drugLabel;
    if (medicine.parentNode !== field.firstElementChild) field.firstElementChild.append(medicine);
    // Keep the name unless its wrapping costs the caption, amount or reason.
    // Both versions include the Rp and drug numbers, even for identical names.
    showNumberOnly(false);
    const full = measure();
    if (full.through === field) return full;
    showNumberOnly(true);
    const short = measure();
    if (!full.through || short.through !== full.through) return short;
    showNumberOnly(false);
    return full;
  }
  // Days and as-needed counts belong to the whole Rp. Keep its number
  // with the unit if the full heading would displace the correction.
  const countRp = el("span", "", "rx-rp-head-title rx-count-rp", {"aria-hidden": "true"});
  countRp.style.paddingInlineStart = "var(--space-6)";
  const focusField = target => target.closest(".rx-field, .rx-days, .rx-times");
  function focusBox(target, outer) {
    const field = focusField(target);
    const note = field?.querySelector(".rx-portion-note");
    const problem = field?.querySelector(".field-problem");
    if (!note && !problem) return target.getBoundingClientRect();
    const room = outer ? Math.min(pageRoom, outer.bottom - outer.top) : pageRoom;
    const unit = problem && field.querySelector(".rx-unit");
    if (unit && document.activeElement === target) {
      const rp = target.closest("tbody"), top = rp.head.getBoundingClientRect().top;
      const bottom = problem.getBoundingClientRect().bottom;
      if (bottom - top <= room) {
        countRp.remove();
        return {top, bottom};
      }
      const number = rp.getAttribute("aria-label");
      if (countRp.textContent !== number) countRp.textContent = number;
      if (countRp.parentNode !== unit) unit.append(countRp);
    }
    // Compare the last visible element with each label at the same height.
    const measure = () => {
      const box = field.getBoundingClientRect(), top = box.top;
      const bottom = unit ? problem.getBoundingClientRect().bottom : box.bottom;
      if (bottom - top <= room) return {top, bottom, through: field};
      const input = target.getBoundingClientRect();
      if (input.bottom - top > room) return input;
      const detail = unit || note;
      const end = detail && !detail.hidden && detail.getBoundingClientRect().bottom;
      if (end > input.bottom && end - top <= room) return {top, bottom: end, through: detail};
      return {top, bottom: input.bottom, through: target};
    };
    return (note && identifyPortion(target, field, room, measure)) || measure();
  }
  function reveal(area, box, top, bottom) {
    if (box.top < top) area.scrollTop += Math.floor(box.top - top);
    else if (box.bottom > bottom) area.scrollTop += Math.ceil(box.bottom - bottom);
  }
  const viewport = globalThis.visualViewport, resizeSource = viewport || globalThis.window;
  function workspace() {
    if (!form.fitWorkspace) return null;
    const room = parseFloat(form.style.getPropertyValue("--rx-room"));
    if (!room) return null;
    const panel = scroller(), edge = readingEdge(panel);
    const top = Math.max(edge, viewport?.offsetTop || 0);
    const bottom = Math.min(edge + room, viewport ? viewport.offsetTop + viewport.height : Infinity);
    return {panel, edge, room, top, bottom};
  }
  // Track the outer page from the start of the edit, including the wait for
  // the comparison. A late result or reflow must not undo a scroll away.
  let impactPosition = null;
  // The shell also restores focus on window resize. Only this live comparison
  // already handles that field through the viewport listener.
  form.managesReadingFocus = target => !closed && form.fitWorkspace && port.clientHeight &&
    impactPosition?.preview.input === target && impactPosition.preview === grid.scheduleImpact?.direct && table.contains(target);
  function rememberImpact() {
    const {panel} = impactPosition;
    impactPosition.top = panel.scrollTop;
    impactPosition.height = panel.scrollHeight;
  }
  function scrolledFromImpact() {
    const position = impactPosition;
    if (!position || position.moved) return position?.moved;
    const {panel, top, height} = position, current = panel.scrollTop;
    if (current === top) return false;
    // The browser can clamp to the new maximum before or after the table
    // reflows. A scroll observed earlier stays intentional, even at zero.
    const limit = total => Math.max(0, total - panel.clientHeight);
    if (current < top && (current === limit(height) || current === limit(panel.scrollHeight))) {
      position.top = current;
      return false;
    }
    position.moved = true;
    return true;
  }
  // Check for a user scroll before the editor changes the layout, even if
  // its scroll event is still queued. Only the same live preview can follow.
  function beforeAdjustment(panel, field) {
    const position = impactPosition;
    if (!position || position.panel !== panel || position.preview.input !== field || scrolledFromImpact()) return;
    return () => {
      if (position === impactPosition && position.preview === grid.scheduleImpact?.direct) rememberImpact();
    };
  }
  function clearImpact() {
    impactPosition?.source.removeEventListener("scroll", scrolledFromImpact);
    impactPosition = null;
  }
  function revealImpact(preview, summary, target) {
    if (!preview || preview.input !== target || document.activeElement !== target) {
      clearImpact();
      return;
    }
    const panel = scroller();
    if (impactPosition?.preview !== preview || impactPosition.panel !== panel) {
      // A resize can switch between the timeline and the page. Only the
      // user's decision to scroll away belongs to both, not their offsets.
      const moved = impactPosition?.preview === preview && impactPosition.moved;
      clearImpact();
      const source = panel === document.scrollingElement ? document : panel;
      impactPosition = {preview, panel, source, moved};
      source.addEventListener("scroll", scrolledFromImpact);
      if (moved) return;
    } else if (scrolledFromImpact()) return;
    if (summary) {
      summary.scrollIntoView({block: "nearest", inline: "nearest"});
      target.scrollIntoView({block: "nearest", inline: "nearest"});
    }
    rememberImpact();
  }
  // One expanded name per table. A focus change during a press must not
  // move its target. Recheck the live row after release, including undo.
  let editedDrug = null;
  async function fitDrugName() {
    if (waitForRelease) await waitForRelease();
    if (closed) return;
    const field = document.activeElement;
    // Clicking Previous/Next in WebKit can focus the surrounding panel.
    // Preserve the page breaks until focus reaches another control.
    const paging = field === previous || field === next || field?.contains(form);
    if (table.contains(field)) editedDrug = field.closest(".rx-drug");
    else if (!paging || !table.contains(editedDrug)) editedDrug = null;
    grid.fitDrugName(editedDrug);
  }
  let lastReveal = null;
  function refresh(target = document.activeElement, step = 0, measured = null) {
    if (closed || !port.clientHeight) return;
    fitDrugName();
    // Clearing the error can make the page fit without another focusBox call.
    if (countRp.parentNode && !countRp.closest("label")?.querySelector(".field-problem")) countRp.remove();
    const wanted = table.contains(target) ? target.closest("tr") : null;
    const rows = [], groups = [];
    let first, number = 0;
    for (const rp of table.children) {
      if (rxTag(rp) !== "tbody") continue;
      rp.fitUsage();
      const group = [];
      for (const row of rp.children) {
        const bounds = row.getBoundingClientRect();
        if (!bounds.height) continue;
        rows.push(row);
        // The spare row is disabled when all 60 places have been taken.
        if (!rp.number && grid.lineCount >= RX_MAX_LINES && row.inputs?.drug_name?.disabled) continue;
        first ??= bounds.top;
        const drug = rp.number && row.matches(".rx-drug") ? ++number : 0;
        group.push({row, rp, drug, top: bounds.top - first, bottom: bounds.bottom - first});
      }
      if (group.length) groups.push(group);
    }
    if (!groups.length) return;
    // Reserve space for the edited field through the first comparison, not the expanded dose list.
    const preview = grid.scheduleImpact?.direct;
    const result = preview?.box.querySelector(".rx-schedule-impact-item") || preview?.box.firstElementChild;
    const summary = result?.querySelector("summary") || result;
    if (summary) {
      const height = summary.getBoundingClientRect().bottom - preview.input.getBoundingClientRect().top;
      port.style.setProperty("--rx-impact-height", Math.ceil(height + first - table.getBoundingClientRect().top) + "px");
    } else port.style.removeProperty("--rx-impact-height");
    const head = first - table.getBoundingClientRect().top;
    // In a narrow editor the header can leave room for only one field.
    // Keep a medicine with its usage, including the spare row for a single prescription.
    const firstGroup = groups[0], lastDrug = firstGroup.findLast(item => item.drug);
    const endRow = number === 1 ? groups.at(-1).at(-1) : firstGroup.at(-1);
    const unit = Math.ceil(head + endRow.bottom - (lastDrug || firstGroup[0]).top);
    port.style.setProperty("--rx-unit-height", unit + "px");
    const room = Math.floor(port.clientHeight - head);
    if (room <= 0) return;
    const pages = rxTableBreaks(groups, room);
    const found = pages.findIndex(page => page.some(item => item.row === (wanted || anchor)));
    index = Math.max(0, Math.min(pages.length - 1, (found < 0 ? index : found) + step));
    const page = pages[index], start = page[0], end = page.at(-1);
    const showing = new Set(page.map(item => item.row));
    anchor = showing.has(wanted) ? wanted : showing.has(anchor) ? anchor : start.row;
    lower = Math.floor(start.top);
    upper = Math.max(lower, Math.ceil(end.bottom) - room);
    for (const row of rows) {
      if (showing.has(row) && row.dataset.pageAway) delete row.dataset.pageAway;
      else if (!showing.has(row) && !row.dataset.pageAway) row.dataset.pageAway = "1";
    }
    placeBack?.();
    port.dataset.rxPages = upper > lower ? "scroll" : "fit";
    // Let even a short final page align just below the sticky heading.
    const tail = index + 1 === pages.length ? Math.max(0, lower + room - end.bottom + 1) : 0;
    port.style.setProperty("--rx-page-tail", tail + "px");
    if (step) port.scrollTop = lower;
    align();
    pageRoom = room;
    lastReveal = null;
    if (wanted && !target.closest(".rx-menu") && upper > lower) {
      // A static column header scrolls away on short screens. This extra
      // space is usable within a long row, without changing page breaks.
      const heading = table.tHead?.querySelector("th");
      if (heading && getComputedStyle(heading).position === "static") pageRoom = port.clientHeight;
      const bottom = port.getBoundingClientRect().top + port.clientTop + port.clientHeight;
      const box = focusBox(target, workspace());
      // After reflow the notice above the quantity may be partly outside the page.
      // Keep both in view only when the focused field will still fit.
      const notice = (wanted.querySelector(".rx-c-name")?.querySelector(".rx-diff") ||
        wanted.querySelector(".rx-rp-head"))?.getBoundingClientRect();
      const start = notice && notice.top < box.top && box.bottom - notice.top <= pageRoom ? notice.top : box.top;
      // A second observer can run after the reader has scrolled within the row.
      // Compare the scroll limits that show the field, independent of scrollTop.
      const offset = port.scrollTop - bottom;
      const min = box.bottom + offset, max = start + offset + pageRoom;
      lastReveal = {target, min, max};
      if (measured?.target !== target || measured.min !== min || measured.max !== max) {
        reveal(port, {top: start, bottom: box.bottom}, bottom - pageRoom, bottom);
        align();
      }
    }
    revealImpact(preview, summary, target);
    const span = (a, b) => a === b ? a : a + "〜" + b;
    const drugs = page.filter(item => item.drug);
    const label = drugs.length ? "薬" + span(drugs[0].drug, drugs.at(-1).drug) + " / " + number :
      start.row.drug ? "薬剤の詳細" : start.rp.number ? "用法・詳細" : "新しい剤";
    const continued = pages[index - 1]?.at(-1).rp === start.rp;
    const continues = pages[index + 1]?.[0].rp === end.rp;
    const part = continued || continues ? "　剤" + start.rp.number + (continued ? "の続き" : "は次へ続く") : "";
    const text = label + part + "　" + (index + 1) + "/" + pages.length + "頁";
    if (range.textContent !== text) range.textContent = text;
    controls.dataset.singlePage = String(pages.length === 1);
    previous.setAttribute("aria-disabled", String(!index));
    next.setAttribute("aria-disabled", String(index + 1 === pages.length));
  }
  function revealWorkspace(target, resized = false) {
    if (closed || !form.isConnected || document.activeElement !== target || !table.contains(target) || !port.clientHeight) return;
    if (resized) {
      form.fitWorkspace();
      refresh(target);
    }
    const outer = workspace();
    if (!outer || outer.bottom <= outer.top || scrolledFromImpact()) return;
    const {panel, edge, room, top, bottom} = outer;
    if (form.scrollHeight > room + 1 || top > edge || bottom < edge + room) {
      reveal(panel, focusBox(target, outer), top, bottom);
    } else {
      // When the entire workspace fits, keep the patient in view.
      const moved = form.getBoundingClientRect().top - edge;
      if (Math.abs(moved) >= 1) panel.scrollTop += moved;
    }
    // A keyboard resize can move the input while its comparison is pending.
    if (impactPosition?.panel === panel) rememberImpact();
  }
  // The keyboard may change only the visual viewport. Follow the focused
  // field on resize, never on a scroll or an unrelated validation refresh.
  const resized = () => {
    const target = document.activeElement;
    requestAnimationFrame(() => revealWorkspace(target, true));
  };
  // WebKit can focus a date input without bubbling focusin. The transition
  // can also start at a page button, with no focusout from the table.
  const focusOutside = ({target}) => {
    if (editedDrug && !table.contains(target)) fitDrugName();
  };
  const focus = ({target}) => {
    clearImpact();
    refresh(target);
    if (!form.fitWorkspace) return;
    resizeSource?.addEventListener("resize", resized);
    // Navigation can scroll and reflow the rows after focus in this turn.
    requestAnimationFrame(() => revealWorkspace(target));
  };
  const blur = async ({target}) => {
    resizeSource?.removeEventListener("resize", resized);
    clearImpact();
    lastReveal = null;
    const field = focusField(target);
    const label = field?.contains(medicine) ? medicine : countRp;
    if (!field?.contains(label)) return;
    // Removing a wrapped name between pointerdown and click moves the button
    // being pressed. A later focus may already have reused this label.
    await waitForRelease?.();
    if (document.activeElement !== target && field.contains(label)) label.remove();
  };
  // From the page controls, Tab should enter the page just selected. Once in
  // the grid, ordinary Tab and Shift+Tab still follow every row in DOM order.
  const enter = event => {
    if (!index || event.key !== "Tab" || event.shiftKey || event.ctrlKey || event.altKey || event.metaKey || rxEditingKey(event)) return;
    const field = [...table.querySelectorAll("input, select, button, textarea, summary")].find(node =>
      !node.closest("tr")?.dataset.pageAway && node.tabIndex >= 0 && rxShown(node, table) && node.getClientRects().length);
    if (field) {event.preventDefault(); field.focus({preventScroll: true});}
  };
  const remeasure = () => refresh(document.activeElement, 0, lastReveal);
  const resize = () => {
    if (!form.isConnected) {disconnect(); return;}
    remeasure();
  };
  // Reflow can change the height of the table and the number of page buttons.
  // Measure after the observer has finished delivering the current layout.
  const layout = globalThis.ResizeObserver && new ResizeObserver(() => {
    if (!form.isConnected || !globalThis.requestAnimationFrame) resize();
    else requestAnimationFrame(resize);
  });
  // A replacement or a different expanded row can keep exactly the same
  // total height. Only observe changes that pagination itself never writes.
  const changes = globalThis.MutationObserver && new MutationObserver(remeasure);
  function disconnect() {
    if (closed) return;
    closed = true;
    clearImpact();
    layout?.disconnect();
    changes?.disconnect();
    resizeSource?.removeEventListener("resize", resized);
    medicine.remove();
    countRp.remove();
    form.removeEventListener("focus", focusOutside, true);
    table.removeEventListener("focusin", focus);
    table.removeEventListener("focusout", blur);
    table.removeEventListener("compositionend", fitDrugName);
    next.removeEventListener("keydown", enter);
    port.removeEventListener("scroll", align);
    previous.onclick = next.onclick = null;
  }
  layout?.observe(port);
  layout?.observe(table);
  changes?.observe(table, {childList: true, subtree: true, attributeFilter: ["hidden", "open"]});
  form.addEventListener("focus", focusOutside, true);
  table.addEventListener("focusin", focus);
  table.addEventListener("focusout", blur);
  table.addEventListener("compositionend", fitDrugName);
  next.addEventListener("keydown", enter);
  port.addEventListener("scroll", align);
  previous.onclick = () => {if (previous.getAttribute("aria-disabled") !== "true") refresh(null, -1);};
  next.onclick = () => {if (next.getAttribute("aria-disabled") !== "true") refresh(null, 1);};
  refresh();
  // The origin may be in a different tab. Retain the row until layout is
  // available again, even when the number of pages changes in the meantime.
  const bookmark = () => {
    const row = anchor;
    return () => {
      if (!row || !table.contains(row)) return;
      anchor = row;
      refresh(row);
    };
  };
  return {refresh, disconnect, bookmark, beforeAdjustment};
}

// The draft retains incomplete rows. grid.collect() intentionally leaves unnamed drugs out of a prescription.
// Positions only refer to this opening of this exact prescription. Review decisions and search receipts stay out.
function rxDraftRows(form, grid) {
  const field = el("input", null, "", {type: "hidden", name: "rx_rows"});
  field.dataset.draftRows = "true";
  grid.table.dataset.noDraft = "true";
  if (grid.prepPanel) grid.prepPanel.dataset.noDraft = "true";
  form.append(field);
  let original, drugs, products, directions, initial, initialValue, applying = false;
  const controls = row => [...Object.values(row.inputs), ...Object.values(row.more || {})];
  const values = row => controls(row).map(input => input.value);
  const product = row => JSON.stringify([row.dataset.system, row.dataset.code]);
  const direction = rp => rp.directions.selected()?.code || "";
  function snapshot() {
    const keys = new Map();
    const defaults = grid.defaultPrep?.withdrawal();
    const parts = grid.rps().map(rp => {
      const rows = grid.rowsOf(rp).map(row => {
        keys.set(row.dataset.key, keys.size + 1);
        const raw = values(row);
        // Only editable codes are recoverable. A catalog selection must be made again for a changed drug.
        if (!row.manualEntry()) raw[1] = raw[2] = "";
        const line = {...(grid.readCarry?.draft(row) || row.line), ...defaults?.marks.get(row)};
        return [drugs.indexOf(row) + 1, raw, line.pack_exclusion || "", line.pack_exclusion_note || "",
          line.mix_no || 0, Boolean(line.one_pack), Boolean(line.mixing), Boolean(row.amountCheck),
          products.has(row) && products.get(row) !== product(row)];
      });
      const supplements = rp.directions.supplements.fields.map(({kind, input}) => [kind.value, input.value]);
      return [original.indexOf(rp) + 1, values(rp), rp.values().timings, supplements, rows,
        [...rp.draftDates(), rp.periodOrigin === "cleared"], directions.has(rp) && directions.get(rp) !== direction(rp), rp.pendingInstructions()];
    });
    const automatic = grid.readCarry?.retained();
    const groups = (defaults?.groups || grid.prep.groups).filter(group => !automatic?.has(group)).map(group => [group.kind, group.label || "", group.note || "", group.timings || [],
      group.keys.map(key => keys.get(key)).filter(Boolean)]).filter(group => group[4].length);
    const changes = grid.mixPlan().changes;
    const mixes = grid.prep.mixes.map(mix => [mix.ratio_text || "", mix.note || "", changes.has(mix.mix_no)]);
    return [3, parts, groups, mixes, Boolean(grid.usedStartReference), grid.bandOrigin ?? "unknown_draft"];
  }
  function reset() {
    original = grid.rps();
    drugs = grid.rows();
    products = new Map(drugs.map(row => [row, product(row)]));
    directions = new Map(original.map(rp => [rp, direction(rp)]));
    // The editor includes the pristine field value in the draft key. Keep that key stable.
    const data = snapshot();
    initial = JSON.stringify(data);
    const [, parts, groups, mixes] = data;
    for (const part of parts) part[5].pop();
    initialValue = field.value = JSON.stringify([1, parts, groups, mixes]);
  }
  function sync(notify) {
    if (applying) return;
    // A recovered row draft cannot carry the versioned answer. Never detach the split from it.
    const saved = grid.rpSplit ? initial : JSON.stringify(snapshot());
    const value = saved === initial ? initialValue : saved;
    if (field.value === value) return;
    field.value = value;
    if (notify) rxNotify(field);
  }
  const array = (a, n) => Array.isArray(a) && a.length === n;
  const text = (value, max) => typeof value === "string" && value.length <= max && !/[\r\n]/.test(value);
  const choice = (item, options) => typeof item === "string" && Object.hasOwn(options, item);
  const timings = list => Array.isArray(list) && list.every(key => choice(key, RX_TIMINGS)) && new Set(list).size === list.length;
  const validFields = (data, template) => {
    const inputs = controls(template);
    return array(data, inputs.length) && inputs.every((input, index) => {
      const value = data[index];
      if (!text(value, input.maxLength > 0 ? input.maxLength : 1024)) return false;
      if (rxTag(input) === "select") return [...input.options].some(option => option.value === value);
      if (!value || !["date", "number"].includes(input.type)) return true;
      const check = el("input", null, "", {type: input.type});
      check.value = value;
      return check.value === value;
    });
  };
  function valid(data) {
    const legacy = array(data, 4) && data[0] === 1;
    const current = array(data, 6) && data[0] === 3 && ["manual", "unknown_draft", "batch_reference"].includes(data[5]);
    if (!legacy && (!(current || array(data, 5) && data[0] === 2) || typeof data[4] !== "boolean")) return false;
    if (!data.slice(1, 4).every(Array.isArray)) return false;
    const [, parts, groups, mixes] = data;
    if (!parts.length || parts.length > RX_MAX_LINES || groups.length > 20 || mixes.length > 20) return false;
    const rps = new Set(), rows = new Set();
    const take = (id, base, used) => id === 0 || Number.isInteger(id) && id > 0 && id <= base.length && !used.has(id) && used.add(id);
    let count = 0;
    for (const part of parts) {
      if (!array(part, 8) || !array(part[5], legacy ? 3 : 4) || ![...part[5], part[6], part[7]].every(flag => typeof flag === "boolean")) return false;
      const [source, input, times, extra, lines] = part;
      if (!take(source, original, rps) || !validFields(input, original[0]) || !timings(times) ||
          !Array.isArray(extra) || extra.length > 99 || !extra.every(s => array(s, 2) &&
            choice(s[0], RX_EP_SUPPLEMENTS) && text(s[1], 150)) || !Array.isArray(lines) || !lines.length) return false;
      count += lines.length;
      if (count > RX_MAX_LINES) return false;
      for (const line of lines) {
        if (!array(line, 9) || !take(line[0], drugs, rows) || !validFields(line[1], drugs[0]) ||
            !(line[2] === "" || choice(line[2], RX_PACK_EXCLUSIONS)) || !text(line[3], 100) ||
            !Number.isInteger(line[4]) || line[4] < 0 || line[4] > mixes.length ||
            !line.slice(5).every(value => typeof value === "boolean")) return false;
      }
    }
    return groups.every(g => array(g, 5) && choice(g[0], RX_PREP_KINDS) && text(g[1], 20) && text(g[2], 100) &&
      timings(g[3]) && Array.isArray(g[4]) && g[4].length && new Set(g[4]).size === g[4].length &&
      g[4].every(i => Number.isInteger(i) && i > 0 && i <= count)) &&
      mixes.every(m => array(m, 3) && text(m[0], 40) && text(m[1], 100) && typeof m[2] === "boolean");
  }
  function applyDrug(row, line) {
    const [, raw, pack_exclusion, pack_exclusion_note, mix, one_pack, mixing, pending, productChanged] = line;
    const {drug_name, code_system, drug_code, unit} = row.inputs;
    const changedName = drug_name.value !== raw[0];
    const writeCodes = productChanged || changedName || row.manualEntry() || raw[1] || raw[2];
    if (changedName) {
      drug_name.value = raw[0];
      rxNotify(drug_name);
    }
    if (writeCodes && (code_system.value !== raw[1] || drug_code.value !== raw[2])) {
      code_system.value = raw[1];
      drug_code.value = raw[2];
      rxNotify(drug_code);
    }
    row.showProductEntry();
    controls(row).forEach((input, index) => {
      if (index < 3 || input.value === raw[index]) return;
      if (input === unit) row.unitBox.revealField();
      input.value = raw[index];
      rxNotify(input);
    });
    Object.assign(row.line, {pack_exclusion, pack_exclusion_note, mix_no: mix || null, one_pack, mixing});
    if (pending || ((productChanged || changedName) && line[0])) row.checkAmount("復元した薬品と用量を確認");
  }
  function applyPart(rp, part) {
    const [, raw, times, extra, , dates, usageChanged, pending] = part;
    const before = rp.inputs.usage.value;
    controls(rp).forEach((input, i) => {input.value = raw[i];});
    if (usageChanged) rp.directions.restore({selected: null, fixed: false});
    else rp.directions.checkForm();
    if (before !== rp.inputs.usage.value) {
      rxNotify(rp.inputs.usage);
      rp.inputs.per_day.value = raw[5];
    }
    for (const box of rp.timingBoxes) box.checked = times.includes(box.name.slice(7));
    rp.directions.supplements.replace(extra.map(([kind, text]) => ({kind, text})));
    if (pending) rp.rememberInstructions();
    rp.checkInstructions();
    rp.restoreDates(dates);
  }
  function restore([, parts, groups, mixes, usedReference = true, origin = "unknown_draft"]) {
    grid.bandOrigin = origin;
    if (usedReference || origin === "batch_reference") grid.usedStartReference = true;
    grid.defaultPrep?.invalidate();
    grid.restoreRows(parts.map(part => ({
      source: original[part[0] - 1], apply: rp => applyPart(rp, part),
      drugs: part[4].map(line => ({source: drugs[line[0] - 1], apply: row => applyDrug(row, line)})),
    })), rows => {
      const restoredGroups = groups.map(([kind, label, note, timings, positions], index) => ({
        kind, label, note, timings, group_no: index + 1, keys: positions.map(pos => rows[pos - 1].dataset.key),
      }));
      const restoredMixes = mixes.map(([ratio_text, note, changed], index) => ({
        mix_no: index + 1, ratio_text, note,
        // A mixture that needed review when saved must still need review on return.
        members: changed ? [] : rows.filter(row => row.line.mix_no === index + 1).map(grid.mixComponent),
      }));
      grid.relinkPrep?.("group", restoredGroups);
      grid.relinkPrep?.("mix", restoredMixes);
      grid.prep.groups = restoredGroups;
      grid.prep.mixes = restoredMixes;
      grid.onetime?.restoreDraft();
    });
  }
  field.draftAccept = value => {
    if (grid.rpSplit || form.draftRestoreBlock?.() || grid.bulkDays || field.draftInvalid() || drugs.some(row => row.review?.done)) return false;
    try {return valid(JSON.parse(value));} catch {return false;}
  };
  field.draftInvalid = grid.hasIncompleteInput;
  field.addEventListener("input", event => {
    if (!event.draftRestored || !field.draftAccept(field.value)) return;
    applying = true;
    try {restore(JSON.parse(field.value));} finally {applying = false;}
  });
  for (const type of ["input", "change", "compositionend"]) grid.table.addEventListener(type, () => sync(false));
  reset();
  return {reset, sync: () => sync(true)};
}
