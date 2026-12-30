"use strict";
// #1716. Additional synthetic display checks, independent of the timed U12 observations.
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {readFileSync} = require("node:fs");
const {StubEvent, button, content, document, sandbox, settle} = require("./runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("./rx_support");
const sheet = require("../../fixtures/rx_display_cases.json");
const complex = require("../../fixtures/rx_complex_cases.json");
const entry = require("../../../evaluation/rx_entry_cases.json");

function checkDisplaySources() {
  assert.ok(sheet.synthetic && entry.synthetic && complex.synthetic);
  for (const [key, file, source] of [
    ["complex", "../../fixtures/rx_complex_cases.json", complex],
    ["entry", "../../../evaluation/rx_entry_cases.json", entry],
  ]) {
    const expected = sheet.legacy[key];
    assert.equal(createHash("sha256").update(readFileSync(require.resolve(file))).digest("hex"), expected.sha256, file);
    assert.deepEqual(Object.keys(source.cases), expected.ids);
  }
  const legacy = sheet.legacy.entry;
  const records = legacy.ids.flatMap(id => entry.cases[id].baseline);
  assert.equal(records.length, legacy.conditions);
  assert.equal(records.length * 2 * 2, legacy.observations, "two versions in each of AB and BA");
  assert.ok(records.every(row => row.elapsed_ms == null), "no recorded before times to pair");
  assert.equal(legacy.paired_trials, 0);
  assert.equal(legacy.before_elapsed_ms, null);
  assert.equal(sheet.conditions.clock, entry.conditions.clock);
  assert.deepEqual(sheet.conditions.viewport, entry.conditions.devices.desktop);
  for (const [goal, {before, after}] of Object.entries(sheet.counts)) {
    const expected = goal === "blocked" ? entry.conditions.before_commit : entry.conditions[goal] || complex.variants[goal];
    assert.deepEqual(after.map((count, i) => count - before[i]), [expected.prescriptions, expected.orders], goal);
  }
  for (const [id, test] of Object.entries(sheet.cases)) {
    assert.ok(["pharmacist", "clerk"].includes(test.role), id);
    assert.ok(sheet.counts[test.goal] && test.steps.length && test.rows[test.fix.split(".")[0]], id);
    if (test.entry) assert.equal(entry.cases[test.entry].medium, test.source, id);
    for (const row of Object.values(test.rows)) {
      assert.ok(row.slots.every(slot => Object.hasOwn(timings, slot)), id);
      assert.ok(Object.keys(row.marks || {}).every(slot => row.slots.includes(slot)), id);
    }
  }
}

// Read only the manually resolved X01 rows. A missing timing must not acquire
// the harness's usual morning direction, even when a drug happens to be oral.
function complexRecord(id, profile = complex.cases[id].profile) {
  const {manual = {}, review_supplements = []} = complex.cases[id] || {};
  const lines = complex.profiles[profile].manual.map(([rp_no, form, drug_code, amount, count], i) => {
    const [name, unit] = complex.master[drug_code];
    const supplements = review_supplements.filter(([rp]) => rp === rp_no).map(([, kind, text]) => ({kind, text}));
    const mix = manual.mixes?.find(([, positions]) => positions.includes(i + 1));
    return rxElectronicLine(name, {rp_no, form, drug_code, amount, unit, supplements,
      entry: {name: "合成用法", code: "0X0XXXXXXXXX0000"}, portions: [...(manual.portions || [])],
      days: form === "1" ? count : null, times: form === "2" ? count : null, interval_days: manual.interval_days || null,
      route: manual.routes?.[rp_no - 1] || "", mix_no: mix?.[0] || null,
      pack_exclusion: manual.exclude?.[0] === i + 1 ? manual.exclude[1] : ""});
  });
  const prep_groups = (manual.groups || []).map(([kind, positions], i) =>
    ({kind, group_no: i + 1, positions: [...positions], timings: [], label: "", note: ""}));
  const mixes = (manual.mixes || []).map(([mix_no, positions, ratio_text]) =>
    ({mix_no, rp_no: lines[positions[0] - 1].rp_no, ratio_text, note: ""}));
  return {lines, prep_groups, mixes};
}

function entryRecord(id) {
  const {expected} = entry.cases[id];
  if (expected.prescribed) {
    const [drug_code, amount, unit, days] = expected.prescribed;
    return {lines: [rxElectronicLine("合成原処方錠", {drug_code, amount, unit, days, entry: {name: "合成用法", code: "0X0XXXXXXXXX0000"}})]};
  }
  const source = entry.source[expected.source];
  const counts = source.rp_count ? Array(source.rp_count).fill(source.rows_per_rp) : source.rows_per_rp;
  const lines = [];
  for (const [i, count] of counts.entries()) {
    for (let j = 0; j < count; ++j) {
      const index = lines.length + 1;
      lines.push(rxElectronicLine(`見本錠${String(index).padStart(2, "0")} 5mg`, {
        rp_no: i + 1, drug_code: String(690000000 + index), days: source.days_per_rp?.[i] ?? source.days, timings: ["morning"],
      }));
    }
  }
  return {lines};
}

// These extensions come from a separate synthetic instruction or correction.
// They must never be added to the X01 originals or the U12 scoring data.
function displayRecord(id) {
  const test = sheet.cases[id];
  const data = test.manual_lines ? {lines: test.manual_lines.map(({name, ...fields}, i) =>
    rxElectronicLine(name, {entry: {name: "合成用法", code: "0X0XXXXXXXXX0000", per_day: 1},
      rp_no: i + 1, drug_code: String(690000201 + i), ...structuredClone(fields)}))}
    : test.entry ? entryRecord(test.entry) : complexRecord(test.complex, test.profile);
  const {lines} = data;
  const instructions = [];
  const add = (kind, number, value, scope = "line", extra = {}) => instructions.push({
    kind, targets: [{scope, number}], status: "confirmed", value, ...extra,
  });
  if (id === "strength") {
    lines[0].drug_name = "合成同名錠 5mg";
    lines[1].drug_name = "合成同名錠 10mg";
  } else if (id === "long") {
    const {one_pack, excluded, mix} = complex.u01.F;
    data.prep_groups = [{group_no: 1, kind: "one_pack", timings: ["morning"], positions: [...one_pack]}];
    for (const n of excluded) lines[n - 1].pack_exclusion = entry.cases.F.expected.pack_exclusion;
    data.mixes = [{mix_no: 1, rp_no: entry.cases.F.expected.mix_rp, ratio_text: entry.cases.F.expected.ratio_text}];
    for (const n of mix) lines[n - 1].mix_no = 1;
    lines.at(-1).drug_name = "合成長名称".repeat(20) + "錠 0.125mg";
  } else if (id === "crossRp") {
    data.prep_groups = [{group_no: 1, kind: "one_pack", label: "合成包甲", timings: ["morning"], positions: [1, 3]}];
  } else if (id === "scoped") {
    const timings = ["morning", "evening"];
    const entry = {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2};
    lines[0] = rxElectronicLine(lines[0].drug_name, {entry, timings, drug_code: lines[0].drug_code, ...lines[0].dosage, days: 3});
    add("processing", 1, {method: "crush", route: "oral", confirmation: {status: "unconfirmed"}}, "line",
      {timings: ["morning"], starts_on: "2026-12-20", ends_on: "2026-12-22"});
    add("packing", 1, {method: "separate"}, "line", {timings: ["evening"]});
  } else if (id === "powder") {
    const {unit, excipient, finished} = complex.cases.powder.preparation;
    const quantity = amount => ({amount, unit, basis: "product", meaning: "preparation"});
    add("powder_liquid_mix", 1, {dosage_form: "powder", finish_quantity: quantity(finished),
      excipient: {name: "合成賦形剤", mode: "added", quantity: quantity(excipient)}}, "mix");
  } else if (id === "pca") {
    const rate = {amount: "0.4", numerator_unit: "mL", time_unit: "hour"};
    add("continuous_infusion", 1, {route: "continuous_iv", rate});
    add("narcotic_pca", 1, {route: "continuous_iv", narcotic_status: "narcotic", pca_status: "enabled",
      basal_rate: {...rate}, bolus: {amount: "0.2", unit: "mL", basis: "product"}, lockout_minutes: 15,
      confirmation: {status: "unconfirmed"}});
  } else if (id === "missing") {
    data.prep_groups = [];
    data.unreadable_targets = true;
  }
  const read = ["rx", "handbook"].includes(test.source);
  return rxPreviousRecord({version: sheet.conditions.version, issued_on: sheet.conditions.clock.slice(0, 10),
    received_at: sheet.conditions.clock.slice(0, 16), period_confirmed_at: null, period_confirmed_by: null,
    entry_method: read ? "read" : test.source, read_source_kind: read ? (test.source === "rx" ? "rx" : "techo") : null,
    prep_groups: [], mixes: [], instructions, rp_numbers: lines.map(line => line.rp_no), ...data});
}

function checkComplexRows(h) {
  for (const id of sheet.legacy.complex.ids) {
    const rx = complexRecord(id);
    const expected = complex.profiles[complex.cases[id].profile].expected;
    const table = h.run("rxTable")(rx.lines, rx).querySelector("tbody");
    assert.equal(table.children.length, expected.length, id);
    for (const [i, [rp, code, meaning, amount, unit, count]] of expected.entries()) {
      const cells = table.children[i].children;
      assert.equal(cells[0].textContent, expected[i - 1]?.[0] === rp ? "—" : "剤" + rp, id);
      assert.equal(cells[1].textContent, complex.master[code][0], id);
      const basis = {daily: "1日量", single: "1回量", topical: "全量", injection: "全量"}[meaning];
      assert.equal(cells[2].textContent, basis + " " + amount + unit, id);
      if (count != null) assert.ok(content(cells[4]).includes(count + complex.meanings[meaning].count), id);
    }
  }
}

function matches(node, expected) {
  const text = content(node);
  return expected.show.every(word => text.includes(word)) && !expected.hide.some(word => text.includes(word));
}

const timings = {waking: "起床時", morning: "朝", noon: "昼", evening: "夕", bedtime: "眠前"};
const lineLabel = (rx, n) => `剤${rx.rp_numbers[n - 1]}　${n}行目　${rx.lines[n - 1].drug_name}`;

function checkDoseRows(panel, test, rx, errors) {
  const grid = panel.querySelector(".rx-dose-grid");
  const timed = grid?.querySelector("tbody").children || [];
  const outside = panel.querySelector(".rx-dose-outside")?.children || [];
  const sources = panel.querySelectorAll(".rx-injection-source");
  const slots = Object.keys(timings).filter(slot => Object.values(test.rows).some(row => row.slots.includes(slot)));
  const headers = grid?.querySelector("thead").querySelectorAll("th").slice(1) || [];
  if (Boolean(grid) !== Boolean(slots.length) ||
      headers.map(th => th.querySelector("button")?.textContent).join() !== slots.map(s => timings[s]).join()) {
    errors.add("columns");
  }
  assert.equal(timed.length + outside.length + sources.length, rx.lines.length);
  const byName = new Map(timed.map(item => [content(item.children[0]).split("\n").find(Boolean), item]));
  const otherRows = new Map(outside.map(item => [item.firstChild.textContent, item]));
  const injections = new Map(sources.map(node => [node.firstChild.textContent, node.closest(".rx-pack-member")]));
  assert.deepEqual(new Set([...byName.keys(), ...otherRows.keys(), ...injections.keys()]),
    new Set(rx.lines.map((_, i) => lineLabel(rx, i + 1))));
  for (const [key, expected] of Object.entries(test.rows)) {
    const label = lineLabel(rx, Number(key.slice(1)));
    const row = byName.get(label), injection = injections.get(label), other = injection || otherRows.get(label);
    if (Boolean(injection) !== Boolean(expected.injection) || injection && !matches(injection, expected.injection)) {
      errors.add("injection " + key);
    }
    if (!expected.slots.length) {
      if (row || !other) errors.add("timing " + key);
      if (expected.caption && (!other || !matches(other, {show: expected.caption, hide: expected.hide}))) errors.add("caption " + key);
      if (expected.outside_reason && (!other || !content(other).includes(expected.outside_reason))) errors.add("reason " + key);
      continue;
    }
    if (!row || other || row.children.length !== slots.length + 1) {
      errors.add("timing " + key);
      continue;
    }
    for (const [index, slot] of slots.entries()) {
      const cell = row.children[index + 1];
      assert.equal(cell.dataset.label, timings[slot], key);
      if (!expected.slots.includes(slot)) {
        if (!cell.matches(".rx-no-dose") || content(cell) !== "—" ||
            cell.getAttribute("aria-label") !== "この時点の記録なし") errors.add("timing " + key);
        continue;
      }
      if (cell.matches(".rx-no-dose") || cell.querySelector("strong")?.textContent !== (expected.single || "○")) {
        errors.add("timing " + key);
      }
      if (expected.marks?.[slot] && !matches(cell, expected.marks[slot])) errors.add("mark " + key + " " + slot);
    }
  }
}

function checkPrepRows(panel, test, rx, errors) {
  const sections = panel.querySelectorAll(".rx-pack-set");
  for (const [title, positions] of Object.entries(test.groups || {})) {
    const groups = sections.filter(section => section.querySelector("h4").firstChild.textContent === title);
    const labels = groups.flatMap(group => group.querySelectorAll(".rx-pack-member").map(row => row.firstChild.textContent));
    if (groups.length !== 1 || labels.join("\n") !== positions.map(n => lineLabel(rx, n)).join("\n")) errors.add("group " + title);
  }
  const members = panel.querySelectorAll(".rx-pack-member");
  for (const [index] of rx.lines.entries()) {
    const key = "L" + (index + 1), expected = test.rows[key];
    const rows = members.filter(item => item.firstChild.textContent === lineLabel(rx, index + 1));
    if (!rows.length || expected?.caption && !rows.every(item => matches(item, {show: expected.caption, hide: expected.hide}))) {
      errors.add("prep " + key);
    }
  }
}

function checkRules(nodes, test, errors) {
  assert.equal(nodes.length, test.instructions?.length || 0);
  for (const [i, node] of nodes.entries()) {
    if (!matches(node, test.instructions[i])) errors.add("instruction " + (i + 1));
  }
}

function selectView(root, key) {
  const labels = {dose: "服用・投与", prep: "調剤別", order: "処方順"};
  const control = root.querySelector(`[data-rx-view="${key}"]`);
  assert.equal(control?.textContent, labels[key]);
  control.click();
  for (const node of control.closest(".rx-view-switch").querySelectorAll("button")) {
    assert.equal(node.getAttribute("aria-pressed"), String(node === control), labels[key]);
  }
}

function checkReadViewSurface(h, id, test, rx, errors) {
  const view = h.run("rxReadView")(rx);
  const rows = view.querySelector(".rx-table").querySelector("tbody").children;
  assert.equal(rows.length, rx.lines.length, id);
  let rp;
  for (const [i, row] of rows.entries()) {
    if (row.children[0].textContent !== "—") rp = row.children[0].textContent;
    const key = "L" + (i + 1), expected = test.rows[key];
    assert.equal(row.children[1].textContent, rx.lines[i].drug_name, id + " " + key);
    if (!expected) continue;
    assert.equal(rp, "剤" + expected.rp, id + " " + key);
    if (!matches(row, expected)) errors.add("row " + key);
  }
  const panel = view.querySelector(".rx-dose-table");
  panel.open = true;
  panel.ontoggle();
  checkDoseRows(panel, test, rx, errors);
  checkRules(panel.querySelectorAll(".rx-view-rule"), test, errors);
  selectView(panel, "prep");
  checkPrepRows(panel, test, rx, errors);
  checkRules(panel.querySelectorAll(".rx-view-rule"), test, errors);
  selectView(panel, "dose");
  checkDoseRows(panel, test, rx, errors);
  panel.open = false;
  panel.ontoggle();
  assert.equal(panel.querySelector(".rx-dose-body").children.length, 0, id);
  assert.equal(panel.querySelector(".rx-view-switch"), null, id);
  panel.open = true;
  panel.ontoggle();
  assert.equal(panel.querySelectorAll(".rx-view-switch").length, 1, id);
  panel.open = false;
  panel.ontoggle();
  checkRules(view.querySelector(".rx-ix-summary-list")?.children || [], test, errors);
  return view;
}

function displayErrors(h, id, rx) {
  const test = sheet.cases[id], errors = new Set();
  const view = checkReadViewSurface(h, id, test, rx, errors);
  if (test.notice) {
    assert.ok(content(view).includes(test.notice), id);
    assert.equal(h.run("rxCanReusePrescription")(rx), false, id);
  }
  const version = test.detail_version ?? rx.version;
  const detail = {...rx, version, three_layer: {layers: {registered: {header: {version}}}}};
  if (h.run("rxHistoryMatches")(rx, {items: [detail]}, false) !== (id !== "stale")) errors.add("version");
  return [...errors];
}

function checkDisplayCases() {
  const prior = {innerWidth: sandbox.innerWidth, innerHeight: sandbox.innerHeight};
  [sandbox.innerWidth, sandbox.innerHeight] = sheet.conditions.viewport;
  try {
    for (const role of ["clerk", "pharmacist"]) {
      const h = rxWorkspaceHarness({pharmacist: role === "pharmacist"});
      const clock = h.run("Date"), now = clock.now;
      clock.now = () => Date.parse(sheet.conditions.clock);
      try {
        if (role === "pharmacist") checkComplexRows(h);
        for (const [id, test] of Object.entries(sheet.cases)) {
          if (test.role !== role) continue;
          const rx = displayRecord(id), before = structuredClone(rx);
          for (const key of Object.keys(test.rows)) assert.ok(rx.lines[Number(key.slice(1)) - 1], id + " " + key);
          assert.deepEqual(displayErrors(h, id, rx), [], id);
          assert.deepEqual(rx, before, id + " display must not modify the record");
        }
        const negative = (id, mutate, expected) => {
          const rx = displayRecord(id);
          mutate(rx);
          assert.deepEqual(displayErrors(h, id, rx), expected, id);
        };
        if (role === "pharmacist") {
          negative("scoped", rx => rx.lines[0].timings.pop(), ["columns", "timing L1"]);
          negative("scoped", rx => {rx.instructions[1].timings = ["morning"];},
            ["mark L1 morning", "mark L1 evening", "instruction 2"]);
          negative("sparse", rx => {rx.lines[1].dosage.single = "";}, ["row L2", "timing L2"]);
          negative("crossRp", rx => {rx.prep_groups[0].positions = [1, 4];},
            ["row L3", "group 一包化1　合成包甲", "group 調剤グループの指定なし"]);
          negative("pca", rx => {rx.instructions[0].targets[0].number = 3;}, ["injection L1", "instruction 1"]);
          negative("pca", rx => {rx.instructions[1].targets[0].number = 2;}, ["injection L1", "injection L2", "instruction 2"]);
        } else {
          negative("strength", ({lines}) => {[lines[0], lines[1]] = [lines[1], lines[0]];}, ["row L1", "row L2"]);
          negative("single", rx => {rx.lines[0].dosage.unit = "g";}, ["row L1"]);
          negative("stale", rx => {rx.version = 2;}, ["version"]);
        }
        assert.equal(h.posts.length, sheet.writes_before_submit);
      } finally {clock.now = now; h.restore();}
    }
  } finally {Object.assign(sandbox, prior);}
}

// As in test_full_instruction_summary_uses_all_pairs_even_outside_the_line_page,
// use one Rp per drug and disjoint packing times. Reserve one of the 240 slots
// for a different kind of instruction applying to the whole prescription.
async function checkFullInstructionDisplay(h) {
  const slots = ["morning", "noon", "evening", "bedtime"];
  const lines = Array.from({length: 60}, (_, i) => rxElectronicLine(`合成薬${i + 1}錠`, {
    rp_no: i + 1, drug_code: String(690000301 + i), amount: "4", single: "1", timings: [...slots],
    entry: {name: "合成用法", code: "0X0XXXXXXXXX0000", per_day: 4},
  }));
  const instructions = lines.flatMap(({rp_no}) => slots.map((slot, i) => ({
    kind: "packing", origin: {kind: "manual"}, status: "confirmed", targets: [{scope: "rp", number: rp_no}],
    timings: [slot], value: {method: "one_pack", group_label: `合成包${(rp_no - 1) * 4 + i + 1}番`},
  })));
  instructions[0] = {kind: "processing", origin: {kind: "manual"}, status: "confirmed", targets: [{scope: "prescription"}],
    value: {method: "crush", route: "oral", confirmation: {status: "unconfirmed"}}};
  const rx = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [], instructions});
  const original = structuredClone(instructions);
  const checkList = (items, lastLabel, numbered = true) => {
    assert.equal(items.length, 240);
    const labels = items.map(content);
    assert.equal(labels.filter(text => text.includes("処方全体")).length, 1);
    assert.equal(labels.filter(text => text.includes("薬剤師未確認")).length, 1);
    for (const [i, text] of labels.entries()) {
      if (numbered) assert.equal(text.trim().split(/[\s　]/)[0], "追加指示" + (i + 1));
      if (i === 0) {
        for (const word of ["処方全体", "粉砕", "薬剤師未確認"]) assert.ok(text.includes(word), word);
        continue;
      }
      const label = i === 239 ? lastLabel : original[i].value.group_label;
      for (const word of ["剤" + original[i].targets[0].number, timings[original[i].timings[0]], "一包化", label]) {
        assert.ok(text.includes(word), `追加指示${i + 1} ${word}`);
      }
    }
  };
  const saved = h.run("rxReadView")(rx);
  const first = original.at(-1).value.group_label, edited = "合成訂正包";
  checkList(saved.querySelector(".rx-ix-summary-list").children, first, false);
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    await settle();
    const controls = form.querySelector(".rx-view-switch"), panel = form.querySelector(".rx-view-body");
    const chips = () => form.querySelectorAll(".rx-ix-chip");
    checkList(chips(), first);
    for (const label of [first, edited]) {
      if (label === edited) {
        chips().at(-1).click();
        const editor = form.querySelector(".rx-instruction-editor");
        editor.querySelector('[name="ix_pack_group_label"]').value = edited;
        button(editor, "指示を反映").click();
        await settle();
      }
      for (const key of ["dose", "prep"]) {
        selectView(controls, key);
        await settle();
        assert.equal(panel.hidden, false);
        checkList(panel.querySelectorAll(".rx-view-rule"), label);
        assert.doesNotMatch(content(panel), label === first ? /合成訂正包/ : /合成包240番/);
        if (key === "dose") {
          const rows = panel.querySelector(".rx-dose-grid").querySelector("tbody").children;
          assert.equal(rows.length, 60);
          assert.ok(content(rows.at(-1).querySelector('[data-label="眠前"]')).includes(label));
        } else {
          const groups = panel.querySelectorAll(".rx-pack-set");
          assert.equal(groups.length, 240);
          assert.equal(groups[0].querySelectorAll(".rx-pack-member").length, 60);
          assert.ok(content(groups.at(-1).querySelector("h4")).includes(label));
        }
      }
      selectView(controls, "order");
      assert.ok(panel.hidden && !panel.children.length);
      checkList(chips(), label);
    }
    assert.deepEqual(rx.instructions, original);
    assert.equal(h.posts.length, sheet.writes_before_submit);
  } finally {form.remove();}
}

async function checkDisplayEditor() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const active = document.activeElement;
  const prior = {innerWidth: sandbox.innerWidth, innerHeight: sandbox.innerHeight};
  const clock = h.run("Date"), now = clock.now;
  [sandbox.innerWidth, sandbox.innerHeight] = sheet.conditions.viewport;
  clock.now = () => Date.parse(sheet.conditions.clock);
  try {
    for (const id of ["sparse", "crossRp", "scoped", "sites"]) {
      const test = sheet.cases[id], rx = displayRecord(id), errors = new Set();
      const form = h.run("rxForm")(1, rx, () => {});
      document.body.append(form);
      try {
        await settle();
        button(form, "処方内容").click();
        await settle();
        const controls = form.querySelector('[data-rx-view="order"]')?.closest(".rx-view-switch");
        assert.ok(controls, id + " 処方内容");
        const position = Number(test.fix.split(".")[0].slice(1));
        const field = form.grid.rows()[position - 1].inputs.amount;
        field.focus();
        field.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
        // collect() only returns the drug lines, groups and mixtures.
        const snapshot = () => JSON.stringify([form.grid.collect(), form.grid.displayRx().instructions]);
        const before = snapshot();
        for (const key of ["dose", "prep", "order"]) {
          controls.querySelector(`[data-rx-view="${key}"]`).focus();
          selectView(controls, key);
          await settle();
          const panel = form.querySelector(".rx-view-body");
          if (key === "order") {
            assert.ok(panel.hidden && !panel.children.length, id);
            assert.ok(document.activeElement === field, id + " return to the same input");
            assert.deepEqual(Array.from(form.grid.rows(), row => row.inputs.drug_name.value),
              rx.lines.map(line => line.drug_name), id);
          } else {
            assert.ok(panel && !panel.hidden, id);
            const selected = panel.querySelectorAll(".rx-view-drug").filter(node => node.getAttribute("aria-current") === "true");
            assert.deepEqual(new Set(selected.map(node => node.textContent)), new Set([lineLabel(rx, position)]), id);
            if (key === "dose") checkDoseRows(panel, test, rx, errors);
            else checkPrepRows(panel, test, rx, errors);
            checkRules(panel.querySelectorAll(".rx-view-rule"), test, errors);
          }
          assert.deepEqual([...errors], [], id + " " + key);
          assert.equal(snapshot(), before, id + " " + key);
          assert.equal(h.posts.length, sheet.writes_before_submit, id + " " + key);
        }
      } finally {form.remove();}
    }
    await checkFullInstructionDisplay(h);
  } finally {document.activeElement = active; clock.now = now; Object.assign(sandbox, prior); h.restore();}
}

function reworkRecord(id) {
  const test = sheet.rework_scenarios[id];
  const morningEntry = {code: "1011000400000000", name: "１日１回朝食後　服用", per_day: 1};
  const amPmEntry = {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2};
  let lines = [];
  let prep_groups = [];
  const instructions = [];
  if (id === "mixed_days_do") {
    lines = [
      rxElectronicLine("合成混在錠A", {rp_no: 1, drug_code: "690000401", amount: "1", unit: "錠", days: 7, entry: morningEntry, timings: ["morning"]}),
      rxElectronicLine("合成混在錠B", {rp_no: 2, drug_code: "690000402", amount: "1", unit: "錠", days: 21, entry: morningEntry, timings: ["morning"]}),
      rxElectronicLine("合成混在錠C", {rp_no: 3, drug_code: "690000403", amount: "1", unit: "錠", days: 28, entry: morningEntry, timings: ["morning"]}),
    ];
    instructions.push({
      kind: "schedule", targets: [{scope: "rp", number: 1}], status: "confirmed",
      value: {pattern: "weekdays", weekdays: ["mon", "thu"]},
    });
  } else if (id === "fix_second_of_four") {
    lines = [1, 2, 3, 4].map(n => rxElectronicLine(`合成四件錠0${n}`, {
      rp_no: n, drug_code: String(690000410 + n), amount: n === 2 ? "2" : "1", unit: "錠", days: 7,
      entry: morningEntry, timings: ["morning"],
    }));
  } else if (id === "sixty_morning_only") {
    lines = Array.from({length: 60}, (_, i) => {
      const n = i + 1, odd = n % 2 === 1;
      return rxElectronicLine(`${odd ? "見本朝錠" : "見本朝夕錠"}${String(n).padStart(2, "0")}`, {
        rp_no: Math.floor(i / 2) + 1, drug_code: String(690000500 + n), amount: odd ? "1" : "2", unit: "錠", days: 7,
        entry: odd ? morningEntry : amPmEntry, timings: odd ? ["morning"] : ["morning", "evening"],
      });
    });
    prep_groups = [{group_no: 1, kind: "one_pack", label: "合成朝包", timings: ["morning"], positions: [1, 3]}];
  } else if (id === "midway_separate_pack") {
    lines = [rxElectronicLine("合成途中錠A", {
      rp_no: 1, drug_code: "690000421", amount: "2", unit: "錠", days: 14, entry: amPmEntry, timings: ["morning", "evening"],
    })];
    instructions.push(
      {kind: "packing", targets: [{scope: "line", number: 1}], status: "confirmed",
        timings: ["morning", "evening"], starts_on: "2026-12-20", ends_on: "2026-12-26", value: {method: "one_pack"}},
      {kind: "packing", targets: [{scope: "line", number: 1}], status: "confirmed",
        timings: ["morning"], starts_on: "2026-12-27", ends_on: "2027-01-02", value: {method: "separate"}},
    );
  } else if (id === "repeat_usage_six_rps") {
    lines = [1, 2, 3, 4, 5, 6].map(n => rxElectronicLine(`合成反復錠0${n}`, {
      rp_no: n, drug_code: String(690000430 + n), amount: "1", unit: "錠", days: 7, entry: morningEntry, timings: ["morning"],
    }));
  } else if (id === "unequal_missing_mid_code") {
    lines = [rxElectronicLine("合成不均等錠A", {
      rp_no: 1, drug_code: "690000441", amount: "3", unit: "錠", days: 7,
      entry: {code: "0X0XXXXXXXXX0000", name: "１日３回不均等　服用", per_day: 3},
      timings: [], portions: ["1", "0.5", "1.5"], portion_codes: ["C1", "", "C3"],
    })];
  } else {
    throw new Error(`unknown rework scenario: ${id}`);
  }
  const read = ["rx", "handbook"].includes(test.source);
  return rxPreviousRecord({
    version: sheet.conditions.version, issued_on: sheet.conditions.clock.slice(0, 10),
    received_at: sheet.conditions.clock.slice(0, 16), period_confirmed_at: null, period_confirmed_by: null,
    entry_method: read ? "read" : test.source, read_source_kind: read ? (test.source === "rx" ? "rx" : "techo") : null,
    lines, rp_numbers: lines.map(line => line.rp_no), prep_groups, mixes: [], instructions,
  });
}

const REQUIRED_REWORK_METRICS = [
  "drug_researches",
  "repeated_days_or_usage_entries",
  "unintended_return_to_same_missing",
  "reselected_hidden_targets",
  "panel_toggles",
];
const LINE_KEY_RE = /^L[1-9]\d*$/;

function validateReworkContract(spec, scenarios) {
  const errors = [];
  if (spec.production_logging !== false) errors.push("production_logging");
  if (!/^[0-9a-f]{40}$/.test(spec.baseline_sha || "") || !spec.safety_reference_key || !spec.measurement_state) {
    errors.push("spec_fields");
  }
  const metricKeys = Array.isArray(spec.metric_keys) ? spec.metric_keys : [];
  if (metricKeys.length !== REQUIRED_REWORK_METRICS.length ||
      new Set(metricKeys).size !== REQUIRED_REWORK_METRICS.length ||
      !REQUIRED_REWORK_METRICS.every(key => metricKeys.includes(key))) {
    errors.push("metric_keys");
  }
  if (metricKeys.includes(spec.safety_reference_key)) errors.push("safety_mixed_with_rework");
  const coveredIssues = new Set();
  const orders = [];
  for (const [id, test] of Object.entries(scenarios)) {
    orders.push(test.order);
    if (!["clerk", "pharmacist"].includes(test.role)) errors.push(`${id}:role`);
    if (!sheet.counts[test.goal]) errors.push(`${id}:goal`);
    if (!Number.isInteger(test.remaining) || test.remaining < 0) errors.push(`${id}:remaining`);
    const targetKeys = test.expected_target_keys || [];
    const validTargets = targetKeys.length > 0 && new Set(targetKeys).size === targetKeys.length &&
      targetKeys.every(key => LINE_KEY_RE.test(key));
    const nextKeys = test.next_expected_keys;
    const validNext = nextKeys == null || (Array.isArray(nextKeys) && nextKeys.length > 0 &&
      new Set(nextKeys).size === nextKeys.length && nextKeys.every(key => LINE_KEY_RE.test(key)));
    const fixKey = typeof test.fix === "string" ? test.fix.split(".")[0] : "";
    if (!validTargets || !validNext || !test.start || !test.steps?.length || !test.rows?.[fixKey] || !test.baseline_gap) {
      errors.push(`${id}:contract`);
    }
    for (const [rowKey, row] of Object.entries(test.rows || {})) {
      if (!LINE_KEY_RE.test(rowKey) || !Array.isArray(row.slots) ||
          !row.slots.every(slot => Object.hasOwn(timings, slot)) ||
          !Object.keys(row.marks || {}).every(slot => row.slots.includes(slot))) {
        errors.push(`${id}:row:${rowKey}`);
      }
    }
    for (const ref of test.issue_refs || []) coveredIssues.add(ref);
    const metrics = test.rework_metrics || {};
    for (const key of [...REQUIRED_REWORK_METRICS, spec.safety_reference_key]) {
      const value = metrics[key];
      if (!Object.hasOwn(metrics, key) || (value !== null && (!Number.isInteger(value) || value < 0))) {
        errors.push(`${id}:metric:${key}`);
      }
    }
  }
  if (orders.join(",") !== "1,2,3,4,5,6") errors.push("scenario_order");
  for (let n = 1736; n <= 1742; ++n) {
    if (!coveredIssues.has(`#${n}`)) errors.push(`missing_issue:#${n}`);
  }
  return errors;
}

function reworkErrors(h, id, rx) {
  const test = sheet.rework_scenarios[id], errors = new Set();
  checkReadViewSurface(h, id, test, rx, errors);
  return [...errors];
}

function checkReworkScenarios() {
  assert.deepEqual(validateReworkContract(sheet.rework_spec, sheet.rework_scenarios), [], "rework contract");
  // Negative contract checks: each violation must fail only the targeted check.
  assert.deepEqual(
    validateReworkContract({...sheet.rework_spec, production_logging: true}, sheet.rework_scenarios),
    ["production_logging"],
  );
  assert.deepEqual(
    validateReworkContract({...sheet.rework_spec, metric_keys: [...REQUIRED_REWORK_METRICS, sheet.rework_spec.safety_reference_key]}, sheet.rework_scenarios),
    ["metric_keys", "safety_mixed_with_rework"],
  );
  const droppedMetric = structuredClone(sheet.rework_scenarios);
  delete droppedMetric.mixed_days_do.rework_metrics.drug_researches;
  assert.deepEqual(
    validateReworkContract(sheet.rework_spec, droppedMetric),
    ["mixed_days_do:metric:drug_researches"],
  );
  const droppedIssue = structuredClone(sheet.rework_scenarios);
  droppedIssue.unequal_missing_mid_code.issue_refs = [];
  assert.deepEqual(
    validateReworkContract(sheet.rework_spec, droppedIssue),
    ["missing_issue:#1742"],
  );
  const badRole = structuredClone(sheet.rework_scenarios);
  badRole.fix_second_of_four.role = "unknown";
  assert.deepEqual(
    validateReworkContract(sheet.rework_spec, badRole),
    ["fix_second_of_four:role"],
  );
  const badOrder = structuredClone(sheet.rework_scenarios);
  badOrder.mixed_days_do.order = 9;
  assert.deepEqual(
    validateReworkContract(sheet.rework_spec, badOrder),
    ["scenario_order"],
  );

  const prior = {innerWidth: sandbox.innerWidth, innerHeight: sandbox.innerHeight};
  [sandbox.innerWidth, sandbox.innerHeight] = sheet.conditions.viewport;
  try {
    let checkedCount = 0;
    for (const role of ["clerk", "pharmacist"]) {
      const h = rxWorkspaceHarness({pharmacist: role === "pharmacist"});
      const clock = h.run("Date"), now = clock.now;
      clock.now = () => Date.parse(sheet.conditions.clock);
      try {
        for (const [id, test] of Object.entries(sheet.rework_scenarios)) {
          if (test.role !== role) continue;
          const rx = reworkRecord(id), before = structuredClone(rx);
          for (const key of [...test.expected_target_keys, ...(test.next_expected_keys || []), ...Object.keys(test.rows)]) {
            assert.ok(rx.lines[Number(key.slice(1)) - 1], `${id} ${key}`);
          }
          assert.deepEqual(reworkErrors(h, id, rx), [], id);
          assert.deepEqual(rx, before, `${id} display must not modify the record`);
          checkedCount += 1;
        }
        const negative = (id, mutate, expected) => {
          const rx = reworkRecord(id);
          mutate(rx);
          assert.deepEqual(reworkErrors(h, id, rx), expected, id);
        };
        if (role === "pharmacist") {
          negative("mixed_days_do", rx => {rx.lines[1].days = 7;}, ["row L2"]);
          negative("sixty_morning_only", rx => {rx.prep_groups[0].positions = [1, 2];},
            ["row L2", "row L3", "group 一包化1　合成朝包"]);
          negative("midway_separate_pack", rx => {rx.lines[0].timings.pop();}, ["columns", "timing L1"]);
          negative("midway_separate_pack", rx => {rx.instructions[1].timings = ["morning", "evening"];},
            ["mark L1 evening", "instruction 2"]);
          negative("unequal_missing_mid_code", rx => {rx.lines[0].portion_codes[1] = "C2";},
            ["row L1", "caption L1", "prep L1"]);
          negative("unequal_missing_mid_code", rx => {rx.lines[0].dosage.unit = "g";},
            ["row L1", "caption L1", "prep L1"]);
        } else {
          negative("fix_second_of_four", rx => {rx.lines[1].dosage.amount = "99";}, ["row L2"]);
          negative("repeat_usage_six_rps", rx => {rx.lines[5].usage = "１日１回夕食後　服用";}, ["row L6"]);
        }
        assert.equal(h.posts.length, sheet.writes_before_submit);
      } finally {clock.now = now; h.restore();}
    }
    assert.equal(checkedCount, Object.keys(sheet.rework_scenarios).length, "every rework scenario checked");
  } finally {Object.assign(sandbox, prior);}
}

module.exports = {displayRecord, reworkRecord, checkDisplaySources, checkDisplayCases, checkDisplayEditor, checkReworkScenarios};
