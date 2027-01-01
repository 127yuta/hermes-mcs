"use strict";
const assert = require("node:assert/strict");
const {document, content, button, settle, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxOfficial, rxFillLine, rxChecked, RX_TEST_AM, RX_TEST_MEALS, RX_TEST_PRN} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function scan() {
  const groups = [1, 1, 1, 2, 2, 3, 3, 3, 4, 5, 5, 5];
  const lines = groups.map((rp_no, i) => rxElectronicLine("合成薬" + (i + 1), {
    rp_no, drug_code: String(690000001 + i), selection_digest: "d".repeat(64)}));
  return {read_id: "synthetic", source_kind: "rx", source_version: "07", date_basis: "issued", checks: [],
    record: {issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
      lines, rp_numbers: groups, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: []}};
}
async function open(h, item) {
  const area = document.createElement("div");
  h.run("rxReadQueue")(area, [item], () => {}, () => true, 1);
  if (!area.querySelector("form")) button(area, "新しい処方として入力する").click();
  await settle();
  const form = area.querySelector("form");
  // As in rx_stages, the DOM stub does not reflect className to classList.
  for (const panel of form.querySelectorAll(".tabbed-panel")) panel.classList.add("tabbed-panel");
  return form;
}
async function checkReadMovedDirections() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    item.checks.push({kind: "usage", rp: 4, read: "朝の合成指示", source: "mapping"},
      {kind: "quantity", rp: 4, read: "14日"}, {kind: "drug_name", line: 9, read: "合成薬9"});
    const form = await open(h, item), grid = form.grid, row = grid.rows()[8];
    grid.moveRow(row, null);
    const moved = grid.rpOf(row);
    assert.match(content(moved), /読取 朝の合成指示/);
    assert.match(content(moved), /読取 14日/);
    assert.equal(moved.querySelectorAll(".rx-read-text").length, 3);
    assert.doesNotMatch(content(grid.rps()[3]), /朝の合成指示/);
  } finally {h.restore();}
}

const submit = form => form.onsubmit({preventDefault() {}});
const status = form => form.querySelector(".rx-read-status").getAttribute("aria-label");
const headCounts = grid => Array.from(grid.rps(), rp => Number(content(rp.head).match(/要入力(\d+)件/)[1]));
const focused = node => assert.ok(document.activeElement === node, "focus belongs to " + (node.name || node.className));
const tab = (form, text) => button(form.querySelector(".rx-tabs").querySelector(".tabs"), text).click();
function missing() {
  const item = scan();
  Object.assign(item.record.lines[3], {drug_name: "", drug_code: "", code_system: "", selection_digest: null});
  item.record.lines[8].days = null;
  item.checks.push({kind: "drug_conflict", reason: "strength", line: 4, read: "合成薬4 5mg", master: "合成薬4 10mg"},
    {kind: "quantity", rp: 4, read: "14日"}, {kind: "unknown", count: 3});
  return item;
}

async function chooseReadStrength(h, form, row) {
  const name = row.inputs.drug_name;
  h.type(form, "合成薬4", name);
  focused(name);
  h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [{code: "690000004",
    code_system: "mhlw_medicine", name: "合成薬4 5mg", form_code: "1", unit: "錠", selection_digest: "a".repeat(64)}]};
  await row.reselectDrug();
  row.querySelector(".rx-choices").firstChild.onclick();
}

function singleRead() {
  const item = scan();
  item.record.lines = item.record.lines.slice(0, 1);
  item.record.rp_numbers = [1];
  return item;
}

async function checkVisibleInputDestination() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => assert.fail("a field shortcut never registers"));
    await settle();
    const next = form.querySelector(".rx-read-next");
    const {drug_name: name, potency} = form.grid.rows()[0].inputs, date = form.querySelector('[name="issued_on"]');
    assert.equal(potency.value, "");
    assert.equal(potency.getAttribute("aria-label"), "剤1 薬剤1 力価区分");
    assert.deepEqual(Array.from(potency.children, option => [option.value, option.textContent]),
      [["", "力価区分"], ["1", "非力価"], ["2", "力価"]]);
    const step = (caption, label) => {
      checkSingleDestination(form, caption);
      assert.match(next.getAttribute("aria-label"), label);
    };
    visit(date);
    assert.equal(status(form), "要入力2件");
    step("薬剤名へ", /薬剤名へ.*剤1 薬剤1 薬剤名/);
    next.click();
    focused(name);
    step("処方日へ", /処方日へ.*処方日/);
    assert.ok(form.querySelector(".form-problems").hidden);
    assert.equal(date.getAttribute("aria-invalid"), null);
    assert.match(content(form.querySelector(".rx-read-bar").querySelector(".sr-only")), /要入力2件.*薬剤名/);
    h.press(form, "F8", {shiftKey: true});
    focused(date);
    h.type(form, "2026-11-01", date);
    assert.equal(status(form), "要入力1件");
    step("薬剤名へ", /薬剤名へ.*薬剤名/);
    h.press(form, "F8");
    focused(name);
    assert.ok(form.querySelector(".form-problems").hidden);
    await submit(form);
    assert.match(content(form.querySelector(".form-problems")), /薬剤名を入力/);
    assert.equal(name.getAttribute("aria-invalid"), "true");
    // #1977: a single fixable field takes the focus directly on save confirmation.
    focused(name);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

// #1977 保存前の確認で不足が1欄なら入力欄へ直接移動し、2件以上なら要約の巡回を保つ。
async function checkSingleFieldSaveJump() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => assert.fail("a confirmation never registers"));
    await settle();
    const name = form.grid.rows()[0].inputs.drug_name, date = form.querySelector('[name="issued_on"]');
    visit(date);
    assert.equal(status(form), "要入力2件");
    await submit(form);
    assert.ok(!form.querySelector(".form-problems").hidden);
    assert.ok(form.querySelector(".form-problems").contains(document.activeElement), "two missing fields keep the summary");
    assert.notEqual(document.activeElement, name);
    h.type(form, "2026-11-01", date);
    assert.equal(status(form), "要入力1件");
    await submit(form);
    focused(name);
    assert.match(content(form.querySelector(".form-problems")), /薬剤名を入力/);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkClearedFrequency() {
  for (const correction of [false, true]) {
    const h = rxWorkspaceHarness();
    try {
      const entry = {...RX_TEST_AM, code: "137Z000000000000", name: "１日○回　口腔内塗布", per_day: null,
        specify_count: true, guide: true};
      const line = rxElectronicLine("合成薬", {entry, per_day: 11, supplements: [{kind: "5", text: "11回"}]});
      h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([entry]);
      const record = correction ? rxPreviousRecord({lines: [line], rp_numbers: [1], prep_groups: [], mixes: [],
        direction_masters: {[entry.code]: entry}}) : null;
      const form = h.run("rxForm")(1, record, () => assert.fail("F8 must not submit"));
      document.body.append(form);
      await settle();
      if (!record) {
        h.type(form, "2026-11-01", form.querySelector('[name="issued_on"]'));
        await rxFillLine(h, form, line);
      }
      const count = form.grid.rps()[0].inputs.per_day;
      h.type(form, "11", count);
      h.type(form, "11回", form.grid.rps()[0].directions.supplements.fields[0].input);
      h.type(form, "", count);
      assert.match(form.querySelector(".rx-read-next").title, /11〜99回/);
      h.press(form, "F8");
      focused(count);
      assert.match(content(form.querySelector(".form-problems")), /11〜99回/);
      assert.equal(count.getAttribute("aria-invalid"), "true");
      assert.ok(count.getAttribute("aria-describedby"));
      assert.equal(h.created().length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}

async function checkManualDrugFields() {
  for (const read of [true, false]) {
    const h = rxWorkspaceHarness();
    try {
      const item = singleRead();
      const form = read ? await open(h, item) : h.run("rxForm")(1, rxPreviousRecord(item.record), () => {});
      await settle();
      const grid = form.grid, row = grid.rows()[0], {drug_name, code_system, drug_code} = row.inputs;
      h.type(form, "別の合成薬", drug_name);
      assert.deepEqual(headCounts(grid), [2]);
      button(row, "候補にない薬").click();
      focused(code_system);
      assert.deepEqual(headCounts(grid), [3]);
      if (read) {
        assert.match(status(form), /^要入力3件（不足2件・再確認1件）/);
        h.press(form, "F8");
        focused(drug_code);
        h.press(form, "F8");
        focused(code_system);
        h.press(form, "F8", {shiftKey: true});
        focused(drug_code);
        h.press(form, "F8", {shiftKey: true});
        focused(code_system);
      }
      await submit(form);
      assert.match(Array.from(form.querySelectorAll(".form-problems"), content).join(" "), /3か所/, "read=" + read);
      for (const field of [code_system, drug_code, row.amountCheck]) assert.equal(field.getAttribute("aria-invalid"), "true");
      assert.deepEqual(headCounts(grid), [3]);
      assert.equal(h.posts.length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}

async function rejectedAmount(h) {
  const form = h.run("rxForm")(1, rxPreviousRecord(singleRead().record), () => {});
  await settle();
  const grid = form.grid, row = grid.rows()[0], amount = row.inputs.amount;
  h.type(form, "3.", amount);
  h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
    data: {error: "invalid_fields", fields: ["lines.1.dosage.amount"]}});
  await submit(form);
  assert.equal(amount.getAttribute("aria-invalid"), "true");
  assert.deepEqual(headCounts(grid), [1]);
  return {form, grid, row, amount, summary: form.querySelector(".form-problems")};
}

async function checkCorrectionServerCount() {
  const h = rxWorkspaceHarness();
  try {
    const {form, grid, amount} = await rejectedAmount(h);
    const institution = form.querySelector('[name="institution"]');
    institution.focus();
    // Do not recreate the marked field or start a comparison while the IME is active.
    const before = amount.getAttribute("aria-describedby"), attempts = h.posts.length;
    form.listeners.compositionstart({target: institution});
    institution.value = "べつ";
    form.listeners.input({target: institution, isComposing: true});
    h.flush();
    await settle();
    assert.equal(amount.getAttribute("aria-describedby"), before);
    assert.equal(h.posts.length, attempts);
    institution.value = "別の合成医院";
    form.listeners.compositionend({target: institution});
    h.type(form, "別の合成医院", institution);
    assert.equal(amount.getAttribute("aria-invalid"), "true");
    assert.deepEqual(headCounts(grid), [1]);
    focused(institution);
    const days = grid.rps()[0].inputs.days;
    h.type(form, "", days);
    await submit(form);
    assert.deepEqual(headCounts(grid), [2]);
    assert.equal(amount.getAttribute("aria-invalid"), "true");
    h.type(form, "7", days);
    assert.deepEqual(headCounts(grid), [1]);
    h.type(form, "3.1", amount);
    assert.equal(amount.getAttribute("aria-invalid"), null);
    assert.deepEqual(headCounts(grid), [0]);
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkCorrectionComment() {
  const h = rxWorkspaceHarness();
  try {
    const {form, grid, row, amount, summary} = await rejectedAmount(h);
    const comment = row.more.comment;
    const flagged = () => {
      assert.deepEqual(headCounts(grid), [1]);
      assert.equal(amount.getAttribute("aria-invalid"), "true");
      assert.match(content(summary), /1か所.*小数5桁/s);
      assert.equal(summary.hidden, false);
    };
    row.openMore();
    comment.focus();
    h.type(form, "合成コメント", comment);
    flagged();
    const calls = h.posts.length;
    h.flush();
    await settle();
    assert.equal(h.posts.length, calls + 1);
    flagged();
    focused(comment);
    summary.querySelector("button").click();
    focused(amount);
    h.type(form, "0.5", row.more.single);
    assert.equal(amount.getAttribute("aria-invalid"), "true", "a different dosage field is independent");
    h.type(form, "別の合成薬", row.inputs.drug_name);
    assert.equal(amount.getAttribute("aria-invalid"), null, "another product must not inherit that error");
    assert.doesNotMatch(content(summary), /小数5桁/);
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkCorrectionRemainingDays() {
  const h = rxWorkspaceHarness();
  try {
    const {form, grid, amount, summary} = await rejectedAmount(h);
    const days = grid.rps()[0].inputs.days;
    const calls = h.posts.length;
    h.type(form, "", days);
    await submit(form);
    assert.equal(h.posts.length, calls, "missing days prevent a new comparison");
    assert.equal(summary.querySelectorAll("button").length, 2);
    amount.focus();
    h.type(form, "3.1", amount);
    assert.deepEqual(headCounts(grid), [1]);
    assert.equal(amount.getAttribute("aria-invalid"), null);
    assert.equal(days.getAttribute("aria-invalid"), "true");
    assert.ok(days.getAttribute("aria-describedby"));
    assert.equal(summary.hidden, false);
    assert.match(content(summary), /1か所.*日数を入力/s);
    assert.doesNotMatch(content(summary), /小数5桁/);
    focused(amount);
    summary.querySelector("button").click();
    focused(days);
    h.type(form, "7", days);
    assert.equal(days.getAttribute("aria-invalid"), null);
    assert.equal(summary.hidden, true);
    assert.deepEqual(headCounts(grid), [0]);
    assert.equal(h.updated().length + h.reviews.length, 0);
    delete h.writes["pharmacy/prescription.preview"];
    h.review(() => false);
    await submit(form);
    assert.equal(h.reviews.length, 1);
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

// A missing day count blocks the next server check. Keep the other rejection
// until the staff change a value involved in the rejected comparison.
async function checkRelatedDose({read = false, supplement = false} = {}) {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const item = singleRead(), line = item.record.lines[0];
    if (supplement) line.direction.supplements = [{kind: "7", text: "1錠"}];
    else Object.assign(line.dosage, {standard_unit: "mg", conversion: "1"});
    const form = read ? await open(h, item) : h.run("rxForm")(1, rxPreviousRecord(item.record), () => {});
    await settle();
    const grid = form.grid, row = grid.rows()[0], rp = grid.rps()[0], days = rp.inputs.days;
    const field = supplement ? rp.directions.supplements.fields[0].input : row.more.conversion;
    const code = supplement ? "direction.single.1" : "dosage.conversion";
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.1." + code]}});
    h.type(form, supplement ? "2錠" : "", field);
    await submit(form);
    assert.equal(field.getAttribute("aria-invalid"), "true");
    const calls = h.posts.length;
    h.type(form, "合成コメント", row.more.comment);
    assert.deepEqual(headCounts(grid), [1]);
    h.type(form, "", days);
    assert.deepEqual(headCounts(grid), [2]);
    assert.equal(field.getAttribute("aria-invalid"), "true");
    h.type(form, supplement ? "2" : "", supplement ? row.inputs.amount : row.more.standard_unit);
    await submit(form);
    assert.equal(h.posts.length, calls, "the day count must be supplied before checking again");
    assert.deepEqual(headCounts(grid), [1]);
    assert.equal(field.getAttribute("aria-invalid"), null);
    assert.equal(days.getAttribute("aria-invalid"), "true");
    const summary = Array.from(form.querySelectorAll(".form-problems")).find(node => !node.hidden);
    assert.equal(summary.querySelectorAll("button").length, 1);
    assert.match(content(summary), /日数を入力/);
    if (read) {
      assert.match(status(form), /^要入力1件/);
      h.press(form, "F8");
      focused(days);
    }
    summary.querySelector("button").click();
    focused(days);
    h.type(form, "7", days);
    assert.deepEqual(headCounts(grid), [0]);
    assert.equal(summary.hidden, true);
    assert.equal(h.reviews.length + h.updated().length + h.created().length, 0);
  } finally {h.restore();}
}
const checkCorrectionConversion = () => checkRelatedDose();
const checkReadConversion = () => checkRelatedDose({read: true});
const checkCorrectionSupplementDose = () => checkRelatedDose({supplement: true});

async function checkSupplementUnitDependencies() {
  for (const read of [false, true]) {
    for (const [text, unit, converted] of [
      ["2錠", "錠", false], ["１回量： ２／１ 錠", "錠", false],
      ["１回量：２錠。", "錠", false], ["1 回につき 2錠", "錠", false], ["1回2mg。", "g", true],
      ["2mg", "g", true], ["2mg", "錠", true], ["2 10mL", "10mL", false],
    ]) {
      const h = rxWorkspaceHarness({readBasis: "rx_51"});
      try {
        const item = singleRead(), line = item.record.lines[0];
        Object.assign(line.dosage, {unit, standard_unit: "mg", conversion: "1"});
        line.direction.supplements = [{kind: "5", text: "合成の補足"}, {kind: "7", text: "1" + unit}];
        const form = read ? await open(h, item) : h.run("rxForm")(1, rxPreviousRecord(item.record), () => {});
        await settle();
        const grid = form.grid, row = grid.rows()[0], rp = grid.rps()[0];
        const field = rp.directions.supplements.fields[1].input;
        h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
          data: {error: "invalid_fields", fields: ["lines.1.direction.single.2"]}});
        h.type(form, text, field);
        await submit(form);
        assert.equal(field.getAttribute("aria-invalid"), "true");
        const calls = h.posts.length;
        h.type(form, "", rp.inputs.days);
        h.type(form, "2", row.more.conversion);
        await submit(form);
        assert.equal(h.posts.length, calls);
        assert.deepEqual(headCounts(grid), [converted ? 1 : 2], text);
        assert.equal(field.getAttribute("aria-invalid"), converted ? null : "true");
        const summary = Array.from(form.querySelectorAll(".form-problems")).find(node => !node.hidden);
        const links = Array.from(summary.querySelectorAll("button"));
        assert.equal(links.some(link => content(link).includes("1回使用量")), !converted);
        if (!converted) {
          links.find(link => content(link).includes("1回使用量")).click();
          focused(field);
          h.type(form, "2", row.inputs.amount);
          assert.deepEqual(headCounts(grid), [1]);
          assert.equal(field.getAttribute("aria-invalid"), null);
        }
        assert.equal(h.reviews.length + h.updated().length + h.created().length, 0);
      } finally {h.restore();}
    }
  }
}

async function checkIndependentDoseErrors() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(singleRead().record), () => {});
    await settle();
    const grid = form.grid, row = grid.rows()[0], {standard_unit, conversion} = row.more;
    const amount = row.inputs.amount;
    h.type(form, "3.", amount);
    h.type(form, "mg", standard_unit);
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.1.dosage.amount", "lines.1.dosage.conversion"]}});
    await submit(form);
    assert.deepEqual(headCounts(grid), [2]);
    h.type(form, "", standard_unit);
    assert.deepEqual(headCounts(grid), [1]);
    assert.equal(conversion.getAttribute("aria-invalid"), null);
    assert.equal(amount.getAttribute("aria-invalid"), "true");
    assert.match(content(form.querySelector(".form-problems")), /小数5桁/);
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkCorrectionRevalidation() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(scan().record), () => {}), grid = form.grid;
    await settle();
    const row = grid.rows()[8], amount = row.inputs.amount;
    const department = form.querySelector('[name="department"]');
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.9.dosage.amount"]}});
    h.type(form, "3", amount);
    h.flush();
    await settle();
    assert.equal(amount.getAttribute("aria-invalid"), null, "no unsolicited marks before submitting a correction");
    await submit(form);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 1, 0]);
    amount.focus();
    h.type(form, "4", amount);
    assert.equal(amount.getAttribute("aria-invalid"), null, "the old value is no longer the target");
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 0]);
    h.flush();
    await settle();
    assert.equal(amount.getAttribute("aria-invalid"), "true", "a fresh rejection after submission must be shown");
    focused(amount);
    grid.moveRow(row, null);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 1]);
    assert.equal(grid.rows()[8].inputs.amount.getAttribute("aria-invalid"), null);
    delete h.writes["pharmacy/prescription.preview"];
    department.focus();
    h.type(form, "合成内科", department);
    assert.equal(amount.getAttribute("aria-invalid"), "true");
    h.flush();
    await settle();
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 0]);
    assert.equal(amount.getAttribute("aria-invalid"), null);
    focused(department);
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkReadAdvisoryInstruction() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const form = await open(h, singleRead()), grid = form.grid;
    grid.openInstruction("schedule", grid.rows()[0], null);
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const state = editor.querySelector('[name="ix_status"]');
    state.value = "unknown";
    state.onchange?.();
    button(editor, "指示を反映").click();
    assert.ok(editor.hidden, content(editor).slice(-140));
    assert.equal(content(grid.rps()[0].head.querySelector(".chip-warn")), "服用スケジュール・不明（要確認）");
    assert.match(status(form), /^要入力0件/);
    assert.deepEqual(headCounts(grid), [0]);
    h.review(() => false);
    await submit(form);
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkCopiedInstructionCount() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord(scan().record);
    record.instructions = [{kind: "schedule", status: "confirmed", origin: {kind: "manual"},
      targets: [{scope: "line", number: 4}], value: {pattern: "specific_dates", dates: ["2026-12-21"]}}];
    const form = h.run("rxForm")(1, record, () => {}, {copiedFrom: {id: 7, version: 3}});
    await settle();
    assert.deepEqual(headCounts(form.grid), [0, 1, 0, 0, 0]);
    await submit(form);
    assert.match(content(form.querySelector(".form-problems")), /前回Doから引き継いだ指示/);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkEditedHeadCounts() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord(scan().record);
    record.lines[8].days = null;
    const form = h.run("rxForm")(1, record, () => {}), grid = form.grid;
    assert.deepEqual(headCounts(grid), [0, 0, 0, 1, 0]);
    h.type(form, "14", grid.rps()[3].inputs.days);
    const rp = grid.rps()[1], row = grid.rowsOf(rp)[1];
    h.type(form, "", row.inputs.amount);
    h.type(form, "", rp.inputs.days);
    assert.deepEqual(headCounts(grid), [0, 2, 0, 0, 0]);
    h.type(form, "1", row.inputs.amount);
    h.type(form, "7", rp.inputs.days);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 0]);
    assert.equal(h.posts.length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkReadFocusCounts() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const form = await open(h, missing()), grid = form.grid;
    const jump = form.querySelector(".rx-read-next"), row = grid.rows()[3], name = row.inputs.drug_name;
    const days = grid.rps()[3].inputs.days;
    const rest = () => JSON.stringify(grid.collect().lines.filter(line =>
      line.drug_name !== "合成薬4 5mg" && line.drug_name !== "合成薬9"));
    const unchanged = rest(), date = form.querySelector('[name="issued_on"]').value;
    assert.equal(status(form), "要入力2件・差を確認2薬");
    assert.deepEqual(headCounts(grid), [0, 1, 0, 1, 0]);
    assert.match(jump.getAttribute("aria-label"), /次は薬剤名へ.*剤2 薬剤1.*薬剤名/);
    jump.click();
    focused(name);
    assert.match(content(row), /規格が違います/);
    assert.match(jump.getAttribute("aria-label"), /剤4 日数.*日数を入力/);
    assert.equal(h.press(form, "F8", {isComposing: true}).defaultPrevented, false);
    focused(name);
    h.press(form, "F8");
    focused(days);
    h.press(form, "F8", {shiftKey: true});
    focused(name);
    await chooseReadStrength(h, form, row);
    assert.ok(row.amountCheck, "changing the product must still require the existing amount review");
    assert.equal(status(form), "要入力3件（不足1件・再確認2件）・差を確認2薬");
    assert.deepEqual(headCounts(grid), [0, 2, 0, 1, 0]);
    const banner = form.querySelector(".rx-read-status");
    assert.match(content(banner.querySelector(".rx-read-long")), /^要入力3件・差を確認2薬\s+不足1件・再確認2件$/);
    assert.match(content(banner.querySelector(".rx-read-short")), /^要3件・差2件\s+不足1 再確認2$/);
    h.press(form, "F8");
    focused(row.inputs.potency);
    h.type(form, "1", row.inputs.potency);
    assert.equal(status(form), "要入力2件（不足1件・再確認1件）・差を確認2薬");
    h.press(form, "F8");
    focused(row.amountCheck);
    assert.deepEqual(headCounts(grid), [0, 1, 0, 1, 0]);
    row.amountCheck.onclick();
    assert.deepEqual(headCounts(grid), [0, 0, 0, 1, 0]);
    assert.equal(status(form), "要入力1件・差を確認2薬");
    assert.ok(form.querySelector(".rx-read-prev").hidden);
    assert.equal(jump.querySelector(".rx-read-short").textContent, "日数へ");
    assert.match(jump.getAttribute("aria-label"), /^日数へ.*剤4 日数/);
    jump.click();
    focused(days);
    h.type(form, "14", days);
    focused(days);
    assert.equal(status(form), "要入力0件・差を確認2薬");
    assert.ok(jump.hidden);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 0]);
    h.type(form, "", days);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 1, 0]);
    assert.equal(status(form), "要入力1件・差を確認2薬");
    assert.ok(!jump.hidden);
    assert.equal(form.querySelector('[name="issued_on"]').value, date);
    assert.equal(rest(), unchanged);
    assert.equal(h.posts.length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkReadRechecks() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const form = await open(h, missing()), grid = form.grid, row = grid.rows()[3];
    const days = grid.rps()[3].inputs.days, banner = form.querySelector(".rx-read-status");
    const counts = () => [Number(banner.dataset.missingCount), Number(banner.dataset.recheckCount)];
    assert.deepEqual(counts(), [2, 0]);
    await chooseReadStrength(h, form, row);
    assert.deepEqual(counts(), [1, 2]);
    // Finish both original fields first. The two safety checks still block registration.
    h.press(form, "F8", {shiftKey: true});
    focused(days);
    h.type(form, "14", days);
    assert.deepEqual(counts(), [0, 2]);
    assert.equal(status(form), "要入力2件（不足0件・再確認2件）・差を確認2薬");
    for (const [direction, name] of [["prev", "用量確認へ"], ["next", "力価区分へ"]]) {
      const button = form.querySelector(".rx-read-" + direction);
      assert.ok(!button.hidden);
      assert.equal(button.querySelector(".rx-read-short").textContent, name);
      assert.ok(button.querySelector(".rx-read-long").textContent.includes(name));
      assert.ok(button.getAttribute("aria-label").includes(name));
    }
    h.type(form, "", days);
    assert.deepEqual(counts(), [1, 2]);
    assert.equal(status(form), "要入力3件（不足1件・再確認2件）・差を確認2薬");
    h.type(form, "14", days);
    await submit(form);
    focused(row.inputs.potency);
    assert.deepEqual(counts(), [0, 2]);
    assert.equal(h.posts.length + h.reviews.length, 0);
    h.type(form, "1", row.inputs.potency);
    h.type(form, "", row.inputs.potency);
    assert.deepEqual(counts(), [1, 1]);
  } finally {h.restore();}
}

async function checkDosePrerequisite() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const form = await open(h, missing()), grid = form.grid, row = grid.rows()[3];
    const {potency, unit} = row.inputs, days = grid.rps()[3].inputs.days;
    const next = form.querySelector(".rx-read-next");
    await chooseReadStrength(h, form, row);
    h.type(form, "14", days);
    h.type(form, "1", potency);
    h.type(form, "", unit);
    visit(unit);
    const assertBlocked = () => {
      assert.equal(row.amountCheck.disabled, true);
      assert.match(status(form), /要入力2件（不足1件・再確認1件）/);
      assert.equal(form.querySelector(".rx-read-prev").hidden, true);
      assert.equal(next.querySelector(".rx-read-short").textContent, "単位へ");
      assert.match(next.getAttribute("aria-label"), /単位へ/);
    };
    assertBlocked();
    for (const shiftKey of [false, true]) {
      visit(next);
      h.press(form, "F8", {shiftKey});
      focused(unit);
      assertBlocked();
    }
    visit(next);
    next.click();
    focused(unit);
    await submit(form);
    focused(unit);
    const links = form.querySelector(".form-problems").querySelectorAll("button");
    const review = [...links].find(link => content(link).includes("変更後の薬品と用量"));
    assert.ok(review);
    visit(review);
    review.click();
    focused(unit);
    h.type(form, "", days);
    visit(unit);
    h.press(form, "F8");
    focused(days);
    h.press(form, "F8");
    focused(unit);
    h.type(form, "14", days);
    h.type(form, "錠", unit);
    assert.equal(row.amountCheck.disabled, false);
    assert.match(next.getAttribute("aria-label"), /用量確認へ/);
    h.press(form, "F8");
    focused(row.amountCheck);
    assert.match(status(form), /不足0件・再確認1件/);
    assert.equal(h.posts.length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkReadMissingPotency() {
  const h = rxWorkspaceHarness();
  try {
    const item = missing();
    item.record.lines[3].dosage.potency = "";
    const form = await open(h, item);
    await chooseReadStrength(h, form, form.grid.rows()[3]);
    // A potency that the scan never supplied still needs input, even during dose review.
    assert.equal(status(form), "要入力3件（不足2件・再確認1件）・差を確認2薬");
  } finally {h.restore();}
}

async function checkReadEnteredPotency() {
  const h = rxWorkspaceHarness();
  try {
    const item = missing();
    item.record.lines[3].dosage.potency = "";
    const form = await open(h, item), row = form.grid.rows()[3];
    // The first code edit clears the newly supplied potency. Further keystrokes keep that reason.
    h.type(form, "1", row.inputs.potency);
    h.type(form, "合成薬4", row.inputs.drug_name);
    button(row, "候補にない薬").click();
    h.type(form, "yj", row.inputs.code_system);
    h.type(form, "9", row.inputs.drug_code);
    h.type(form, "9990000F9999", row.inputs.drug_code);
    assert.equal(row.inputs.potency.value, "");
    assert.equal(status(form), "要入力3件（不足1件・再確認2件）・差を確認2薬");
  } finally {h.restore();}
}

async function checkReadBlankCrushTarget() {
  for (const wholeRp of [false, true]) {
    const h = rxWorkspaceHarness();
    try {
      const item = missing(), positions = wholeRp ? [4, 5] : [4];
      item.record.prep_groups = [{kind: "crush", group_no: 1, positions, timings: []}];
      item.record.instruction_drafts = [{kind: "processing", status: "confirmed", origin: {kind: "manual"},
        targets: [wholeRp ? {scope: "rp", number: 2} : {scope: "line", number: 4}],
        value: {method: "crush", confirmation: {status: "unconfirmed"}}}];
      const form = await open(h, item), grid = form.grid, row = grid.rows()[3];
      const problems = () => {
        const messages = [];
        grid.instructionProblems((_, message) => messages.push(message));
        return messages;
      };
      assert.equal(problems().length, 1);
      if (!wholeRp) assert.equal(grid.collectInstructions().length, 0, "do not shift to the next named drug");
      const amount = row.inputs.amount.value;
      h.type(form, "3", row.inputs.amount);
      row.inputs.drug_name.focus();
      await chooseReadStrength(h, form, row);
      assert.ok(row.amountCheck);
      h.type(form, "1", row.inputs.potency);
      row.amountCheck.click();
      assert.equal(problems().length, 1, "picking the drug must not accept a changed dose");
      h.type(form, amount, row.inputs.amount);
      assert.deepEqual(problems(), []);
      grid.instructionTarget(1).click();
      const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
      button(editor, "指示を反映").click();
      assert.ok(editor.hidden);
      const [instruction] = grid.collectInstructions();
      assert.equal(instruction.value.method, "crush");
      assert.equal(instruction.value.confirmation.status, "unconfirmed");
      assert.deepEqual(Array.from(grid.collect().prep_groups[0].positions), positions);
      assert.equal(instruction.targets[0].scope, "group");
      assert.equal(instruction.targets[0].number, 1);
      grid.removeRow(row);
      assert.equal(problems().length, 1, "a remaining neighbour cannot replace the original row");
      assert.equal(h.created().length, 0);
    } finally {h.restore();}
  }
}

async function checkReadCarriedInstructions() {
  const h = rxWorkspaceHarness();
  try {
    const form = await open(h, scan()), grid = form.grid, rp = grid.rps()[3];
    const row = grid.rowsOf(rp)[0], timing = rp.timingBoxes[0];
    timing.checked = true;
    timing.dispatchEvent(new StubEvent("input", {bubbles: true}));
    h.type(form, "4", rp.inputs.form);
    const carry = rp.checkInstructions();
    assert.ok(row.amountCheck && carry);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 2, 0]);
    assert.equal(status(form), "要入力2件（不足0件・再確認2件）・差を確認1薬");
    h.press(form, "F8");
    focused(row.amountCheck);
    h.press(form, "F8");
    focused(carry);
    h.press(form, "F8", {shiftKey: true});
    focused(row.amountCheck);
    row.amountCheck.click();
    assert.deepEqual(headCounts(grid), [0, 0, 0, 1, 0]);
    assert.equal(status(form), "要入力1件（不足0件・再確認1件）・差を確認1薬");
    await submit(form);
    focused(carry);
    assert.equal(h.posts.length + h.reviews.length, 0);
    carry.click();
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 0]);
    assert.equal(status(form), "要入力0件・差を確認1薬");
    assert.ok(timing.checked && form.querySelector(".rx-read-next").hidden);
  } finally {h.restore();}
}

async function checkReadClearedPotency() {
  const h = rxWorkspaceHarness();
  try {
    const form = await open(h, scan()), rp = form.grid.rps()[3], row = form.grid.rowsOf(rp)[0];
    h.type(form, "", row.inputs.potency);
    h.type(form, "4", rp.inputs.form);
    assert.equal(status(form), "要入力2件（不足1件・再確認1件）・差を確認1薬");
    assert.deepEqual(headCounts(form.grid), [0, 0, 0, 2, 0]);
    await submit(form);
    focused(row.inputs.potency);
    assert.equal(h.posts.length + h.reviews.length, 0);
    h.type(form, "1", row.inputs.potency);
    assert.equal(status(form), "要入力1件（不足0件・再確認1件）・差を確認1薬");
    row.amountCheck.click();
    assert.equal(status(form), "要入力0件・差を確認1薬");
  } finally {h.restore();}
}

function checkNeighbourLabels(form, first, last) {
  const prev = form.querySelector(".rx-read-prev"), next = form.querySelector(".rx-read-next");
  for (const [control, name] of [[prev, first], [next, last]]) {
    assert.ok(!control.hidden);
    assert.equal(control.querySelector(".rx-read-short").textContent, name + "へ");
    assert.ok(control.querySelector(".rx-read-long").textContent.endsWith(name + "へ"));
    assert.ok(control.getAttribute("aria-label").includes(name + "へ"));
  }
}

async function checkPrnDoseDestinations() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [rxElectronicLine("合成薬", {single: "1"})];
    const record = rxPreviousRecord({lines, rp_numbers: [1], prep_groups: [], mixes: [],
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}});
    const form = h.run("rxForm")(1, record, () => assert.fail("navigation cannot save"));
    await settle();
    const [row] = form.grid.rows(), kind = form.grid.rps()[0].inputs.form;
    const {amount} = row.inputs, {single} = row.more;
    const names = (main, detail) => {
      assert.equal(amount.getAttribute("aria-label"), "剤1 薬剤1 " + main);
      assert.equal(single.getAttribute("aria-label"), "剤1 薬剤1 " + detail);
      assert.equal(amount.rxFieldName, main);
      assert.equal(single.closest("label").firstChild.textContent, detail);
    };
    names("1日量", "1回量");
    h.type(form, "2", kind);
    h.type(form, "", amount);
    visit(amount);
    h.press(form, "F8");
    focused(row.amountCheck);
    names("頓服の1回量", "内訳の1回量");
    checkNeighbourLabels(form, "頓服の1回量", "内訳の1回量");
    const errors = content(form.querySelector(".form-problems"));
    assert.match(errors, /頓服の1回量を入力/);
    assert.match(errors, /内訳の1回量を空に/);
    assert.match(content(row.querySelector(".rx-amount-summary")), /内訳の1回量 1錠/);
    form.querySelector(".rx-read-prev").click();
    focused(amount);
    h.press(form, "F8");
    focused(row.amountCheck);
    form.querySelector(".rx-read-next").click();
    focused(single);
    h.press(form, "F8", {shiftKey: true});
    focused(row.amountCheck);
    assert.equal(single.value, "1");
    assert.equal(amount.value, "");
    h.type(form, "1", amount);
    h.type(form, "1", kind);
    names("1日量", "1回量");
    assert.equal(single.value, "1");
    assert.equal(status(form), "要入力1件（不足0件・再確認1件）", content(form.querySelector(".form-problems")));
    h.type(form, "2", kind);
    h.type(form, "", single);
    assert.equal(amount.getAttribute("aria-label"), "剤1 薬剤1 1回量");
    assert.equal(amount.value, "1");
    assert.ok(row.amountCheck);
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkPrnAmounts() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [1, 2, 3].map(i => rxElectronicLine("合成薬" + i, {form: "2", amount: "", drug_code: "69000000" + i}));
    const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], prep_groups: [], mixes: [],
      direction_masters: {[RX_TEST_PRN.code]: RX_TEST_PRN}});
    const form = h.run("rxForm")(1, record, () => assert.fail("navigation cannot save"));
    await settle();
    const [a, b, c] = form.grid.rows().map(row => row.inputs.amount);
    visit(b);
    checkNeighbourLabels(form, "剤1 薬剤1 1回量", "剤1 薬剤3 1回量");
    h.press(form, "F8", {shiftKey: true});
    focused(a);
    h.press(form, "F8", {shiftKey: true});
    focused(c);
    for (const field of [a, c]) h.type(form, "1", field);
    assert.equal(status(form), "要入力1件");
    assert.ok(form.querySelector(".rx-read-prev").hidden);
    assert.equal(form.querySelector(".rx-read-next").querySelector(".rx-read-short").textContent, "1回量へ");
    h.press(form, "F8", {shiftKey: true});
    focused(b);
  } finally {h.restore();}
}

async function checkPortionDestinations() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [1, 2, 3].map(i => rxElectronicLine("合成薬" + i, {drug_code: "69000000" + i,
      entry: RX_TEST_MEALS, amount: "4", portions: ["1", "2", "1"]}));
    const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], prep_groups: [], mixes: [],
      direction_masters: {[RX_TEST_MEALS.code]: RX_TEST_MEALS}});
    const form = h.run("rxForm")(1, record, () => assert.fail("navigation cannot save"));
    await settle();
    const rows = form.grid.rows(), amounts = rows.map(row => row.portions[1]);
    for (const input of amounts) h.type(form, "", input);
    visit(amounts[0]);
    h.press(form, "F8");
    focused(amounts[1]);
    checkNeighbourLabels(form, "剤1 薬剤1 2回目の量", "剤1 薬剤3 2回目の量");
    const next = form.querySelector(".rx-read-next"), prev = form.querySelector(".rx-read-prev");
    next.click();
    focused(amounts[2]);
    h.press(form, "F8", {shiftKey: true});
    focused(amounts[1]);
    prev.click();
    focused(amounts[0]);
    for (const input of amounts) h.type(form, "3", input);
    visit(rows[1].portionTotal);
    checkNeighbourLabels(form, "剤1 薬剤1 用量内訳", "剤1 薬剤3 用量内訳");
    assert.match(next.getAttribute("aria-label"), /1日量 4錠.*内訳合計 5錠（不一致）/);
    next.click();
    focused(rows[2].portionTotal);
    for (const input of [amounts[0], amounts[2]]) h.type(form, "2", input);
    h.type(form, "", amounts[1]);
    assert.equal(status(form), "要入力1件");
    assert.ok(prev.hidden && !next.hidden);
    assert.equal(next.querySelector(".rx-read-short").textContent, "2回目の量へ");
    assert.equal(next.getAttribute("aria-keyshortcuts"), "F8 Shift+F8");
    h.press(form, "F8", {shiftKey: true});
    focused(amounts[1]);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkSupplementDestinations() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [1, 2, 3].map(i => rxElectronicLine("合成薬" + i, {rp_no: i, drug_code: "69000000" + i,
      supplements: [{kind: "5", text: "合成の指示"}]}));
    const record = rxPreviousRecord({lines, rp_numbers: [1, 2, 3], prep_groups: [], mixes: []});
    const form = h.run("rxForm")(1, record, () => assert.fail("navigation cannot save"));
    await settle();
    const supplements = form.grid.rps().map(rp => rp.directions.supplements);
    for (const {panel} of supplements) {
      panel.tagName = "DETAILS"; // Browser tagName used by revealEditorField.
      panel.lastChild.click();
    }
    const [first, middle, last] = supplements.map(({fields}) => fields[1].input);
    visit(first);
    h.press(form, "F8");
    focused(middle);
    checkNeighbourLabels(form, "剤1 補足2", "剤3 補足2");
    for (const {fields} of supplements) fields[0].remove.click();
    visit(middle);
    checkNeighbourLabels(form, "剤1 補足1", "剤3 補足1");
    assert.match(form.querySelector(".rx-read-next").getAttribute("aria-label"), /用法の続き/);
    form.querySelector(".rx-read-next").click();
    focused(last);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

function checkSingleDestination(form, caption) {
  const next = form.querySelector(".rx-read-next");
  assert.ok(form.querySelector(".rx-read-prev").hidden && !next.hidden);
  assert.ok(!form.querySelector(".rx-read-bar").classList.contains("rx-read-pair"));
  assert.equal(next.querySelector(".rx-read-short").textContent, caption);
  assert.equal(next.querySelector(".rx-read-long").textContent, caption);
  assert.ok(next.getAttribute("aria-label").startsWith(caption));
  assert.ok(next.title.startsWith(caption));
  assert.equal(next.getAttribute("aria-keyshortcuts"), "F8 Shift+F8");
}

async function checkTwoReadAmounts() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [1, 2].map(i => rxElectronicLine("合成薬" + i, {amount: "", drug_code: "69000000" + i}));
    const record = rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], mixes: [],
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}});
    const form = h.run("rxForm")(1, record, () => assert.fail("navigation cannot save"));
    await settle();
    const [first, second] = form.grid.rows().map(row => row.inputs.amount);
    const next = form.querySelector(".rx-read-next");
    checkNeighbourLabels(form, "剤1 薬剤2 1日量", "剤1 薬剤1 1日量");
    next.click();
    focused(first);
    checkSingleDestination(form, "剤1 薬剤2 1日量へ");
    visit(next);
    checkSingleDestination(form, "剤1 薬剤2 1日量へ");
    next.click();
    focused(second);
    checkSingleDestination(form, "剤1 薬剤1 1日量へ");
    h.press(form, "F8", {shiftKey: true});
    focused(first);
    h.press(form, "Escape");
    focused(next);
    h.press(form, "F8");
    focused(second);
    h.type(form, "1");
    assert.equal(status(form), "要入力1件");
    checkSingleDestination(form, "1日量へ");
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkTwoReadDays() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    for (const line of item.record.lines) if ([2, 4].includes(line.rp_no)) line.days = null;
    const form = await open(h, item), grid = form.grid;
    const button = form.querySelector(".rx-read-next");
    const preserved = () => JSON.stringify(grid.collect().lines.filter(line => ![2, 4].includes(line.rp_no)));
    const before = preserved();
    assert.match(status(form), /^要入力2件/);
    // Same field name, different destinations: retain both directions.
    checkNeighbourLabels(form, "剤4 日数", "剤2 日数");
    button.click();
    focused(grid.rps()[1].inputs.days);
    checkSingleDestination(form, "剤4 日数へ");
    assert.match(button.getAttribute("aria-label"), /剤4 日数へ.*日数を入力/);
    h.type(form, "7");
    assert.match(status(form), /^要入力1件/);
    checkSingleDestination(form, "日数へ");
    h.press(form, "F8");
    focused(grid.rps()[3].inputs.days);
    h.type(form, "14");
    assert.match(status(form), /^要入力0件/);
    assert.ok(button.hidden);
    assert.equal(preserved(), before);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkReadFocusFirstTap() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    item.record.lines = Array.from({length: 60}, (_, i) => rxElectronicLine("合成薬" + (i + 1),
      {rp_no: Math.floor(i / 2) + 1, selection_digest: "d".repeat(64)}));
    item.record.rp_numbers = item.record.lines.map(line => line.rp_no);
    item.record.lines[56].days = item.record.lines[57].days = null;
    item.record.lines[59].dosage.amount = "";
    const form = await open(h, item), grid = form.grid;
    const days = grid.rps()[28].inputs.days, amount = grid.rows()[59].inputs.amount;
    const jump = form.querySelector(".rx-read-next");
    focused(days);
    // A real browser dispatches focusin on entry and again when the button takes focus.
    days.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    assert.match(jump.getAttribute("aria-label"), /剤30 薬剤2.*1日量/);
    jump.focus();
    jump.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    jump.click();
    focused(amount);
    assert.match(jump.getAttribute("aria-label"), /剤29 日数/);
    jump.click();
    focused(days);
  } finally {h.restore();}
}

async function checkReadFocusReorder() {
  const h = rxWorkspaceHarness();
  try {
    const form = await open(h, missing()), grid = form.grid, row = grid.rows()[3];
    await submit(form);
    focused(row.inputs.drug_name);
    grid.moveRow(row, null);
    const summary = form.querySelector(".form-problems");
    assert.match(content(summary), /剤6 薬剤1/);
    assert.doesNotMatch(content(summary), /剤2 薬剤1/);
    assert.equal(status(form), "要入力2件・差を確認2薬");
    tab(form, "差分・確認");
    const jump = summary.querySelectorAll("button").at(-1);
    jump.click();
    focused(row.inputs.drug_name);
    assert.equal(form.dataset.stage, "lines");
    h.press(form, "Escape");
    focused(jump);
    assert.equal(form.dataset.stage, "review");
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadLastErrorReturn() {
  for (const escape of [true, false]) {
    const h = rxWorkspaceHarness({readBasis: "rx_51"});
    try {
      const item = singleRead();
      item.record.lines[0].days = null;
      const form = await open(h, item), days = form.grid.rps()[0].inputs.days;
      tab(form, "差分・確認");
      form.querySelector(".form-problems").querySelector("button").click();
      focused(days);
      h.type(form, "7", days);
      focused(days);
      assert.match(status(form), /^要入力0件/);
      if (escape) h.press(form, "Escape");
      else button(form, "入力エラーに戻る").click();
      assert.equal(form.dataset.stage, "review");
      focused(form.querySelector(".rx-read-comparison").querySelector("h3"));
      assert.ok(h.run("rxShown")(document.activeElement));
      assert.match(content(form.querySelector(".rx-next")), /入力エラーはありません/);
      assert.equal(h.created().length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}

async function checkReadCountReturn() {
  for (const stage of ["差分・確認", "受付・処方元"]) {
    for (const escape of [true, false]) {
      const h = rxWorkspaceHarness();
      try {
        const item = singleRead();
        Object.assign(item, {source_kind: "techo", source_version: "08", date_basis: "dispensed", dispensed_on: "2026-12-20"});
        item.record.issued_on = "";
        const form = await open(h, item), issued = form.querySelector('[name="issued_on"]');
        assert.equal(form.querySelector(".rx-read-next").querySelector(".rx-read-short").textContent, "交付日へ");
        assert.ok(form.querySelector(".rx-read-prev").hidden);
        tab(form, stage);
        h.press(form, "F8");
        focused(issued);
        h.type(form, "2026-12-17", issued);
        focused(issued);
        assert.equal(status(form), "要入力0件");
        if (escape) h.press(form, "Escape");
        else button(form, "要入力の件数に戻る").click();
        focused(form.querySelector(".rx-read-status"));
        assert.ok(h.run("rxShown")(document.activeElement), stage);
        assert.equal(h.created().length + h.reviews.length, 0);
      } finally {h.restore();}
    }
  }
}

async function checkReadFocusServer() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan(), lines = item.record.lines;
    lines[9].mix_no = lines[10].mix_no = 1;
    item.record.mixes = [{mix_no: 1, rp_no: 5, ratio_text: "1:1", note: ""}];
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.9.dosage.unit", "mixes.1.ratio_text"]}});
    const form = await open(h, item), grid = form.grid, row = grid.rows()[8], start = document.activeElement;
    h.flush();
    await settle();
    assert.equal(status(form), "要入力2件");
    // Only the unit belongs to a row. The separate mixing editor has its own target.
    assert.deepEqual(headCounts(grid), [0, 0, 0, 1, 0]);
    focused(start);
    await submit(form);
    const ratio = grid.prepPanel.querySelector('[name="prep_ratio"]');
    assert.ok(ratio && !grid.prepPanel.hidden && ratio.getAttribute("aria-describedby"));
    focused(ratio);
    h.press(form, "Escape");
    h.press(form, "F8");
    focused(row.inputs.unit);
    grid.moveRow(row, null);
    const errors = form.querySelector(".form-problems");
    assert.match(content(errors), /剤5 薬剤1.*単位/);
    assert.deepEqual(headCounts(grid), [0, 0, 0, 0, 1]);
    assert.doesNotMatch(content(errors), /剤4 薬剤1.*単位/);
    grid.removeRow(row);
    assert.doesNotMatch(content(errors), /単位/);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadFocusComparison() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const item = scan(), lines = item.record.lines;
    const evening = {...RX_TEST_AM, code: "1011000040000000", name: "合成の夕方指示"};
    item.record.direction_masters[evening.code] = evening;
    lines[8] = rxElectronicLine(lines[0].drug_name, {entry: evening, rp_no: 4, selection_digest: lines[0].selection_digest});
    item.checks.push({kind: "usage", rp: 4, source: "mapping", read: "原本の夕方"},
      {kind: "drug_name", line: 9, read: "合成薬1"});
    const form = await open(h, item), grid = form.grid;
    const first = grid.rows()[0], second = grid.rows()[8];
    assert.equal(first.inputs.drug_name.value, second.inputs.drug_name.value);
    grid.moveRow(second, null);
    const before = JSON.stringify(grid.collect());
    tab(form, "差分・確認");
    const comparison = form.querySelector(".rx-read-comparison");
    assert.match(content(comparison), /表示対象外 11薬.*元の9行目/s);
    assert.match(content(comparison), /原本の夕方/);
    assert.doesNotMatch(content(comparison), /false|元の1行目/);
    button(comparison, "全件").click();
    assert.equal(comparison.querySelectorAll("li").length, 12);
    assert.match(content(comparison), /元の1行目/);
    const matched = () => comparison.querySelectorAll("li").find(li => content(li).includes("元の9行目")).querySelector("button");
    matched().click();
    focused(second.inputs.drug_name);
    button(form, "処方せんQRとの差に戻る").click();
    focused(matched());
    assert.equal(comparison.querySelectorAll("li").length, 12);
    button(comparison, "変更だけ").click();
    assert.equal(comparison.querySelectorAll("li").length, 1);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.ok(grid.rows()[0] === first && grid.rows().at(-1) === second);
    matched().click();
    grid.removeRow(second);
    button(form, "処方せんQRとの差に戻る").click();
    focused(comparison.querySelector("h3"));
    assert.match(content(form.querySelector(".rx-next")), /外されています/);
    assert.match(content(comparison), /外した薬 1件.*元の9行目/s);
    assert.doesNotMatch(content(grid.rpOf(first)), /原本の夕方/);
    h.review(() => false);
    await submit(form);
    const last = () => h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)[1].read;
    assert.deepEqual(last().excluded, [9]);
    assert.deepEqual(last().row_ids, [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12]);
    grid.undo();
    assert.match(content(grid.rpOf(second)), /原本の夕方/);
    await submit(form);
    assert.deepEqual(last().excluded, []);
    assert.deepEqual(last().row_ids, [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 9]);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadFocusDelayedResponse() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    item.record.prep_groups = [1, 2].map(group_no => ({group_no, kind: "one_pack", positions: [group_no],
      timings: [], label: "合成包" + group_no, note: ""}));
    const form = await open(h, item), grid = form.grid, rows = grid.rows();
    let resolve;
    h.writes["pharmacy/prescription.preview"] = () => new Promise(done => {resolve = done;});
    const save = submit(form);
    await settle();
    assert.ok(resolve);
    grid.removeRow(rows[0]);
    grid.moveRow(rows[8], null);
    resolve({ok: false, status: 400, data: {error: "invalid_fields",
      fields: ["lines.1.dosage.amount", "lines.9.comment", "prep_groups.2.label"]}});
    await save;
    assert.equal(status(form).split("・")[0], "要入力2件");
    const label = grid.prepPanel.querySelector('[name="prep_label"]');
    focused(label);
    assert.equal(label.value, "合成包2");
    h.press(form, "Escape");
    h.press(form, "F8");
    focused(rows[8].more.comment);
    assert.equal(rows[8].amountRow.hidden, false);
    assert.equal(rows[1].inputs.amount.getAttribute("aria-invalid"), null);
    h.type(form, "訂正", rows[8].more.comment);
    assert.doesNotMatch(content(form.querySelector(".form-problems")), /薬剤1.*コメント/);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadMissingAndAdditional() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    item.record.instructions = [1, 2].map(number => ({kind: "processing", status: "confirmed",
      targets: [{scope: "line", number}], origin: {kind: "manual"},
      value: {method: "crush", confirmation: {status: "unconfirmed"}}}));
    const form = await open(h, item), grid = form.grid;
    const capture = () => h.run("rxReadPositions")(form, () => ({}), h.run("rxEqual"));
    const missing = "prep_groups.1.positions", first = "instructions.1.reconfirm";
    let map = capture();
    assert.deepEqual(Array.from(map([missing, first])), [missing, first]);
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: [missing, first]}});
    await submit(form);
    assert.match(status(form), /要入力2件/);
    focused(grid.rows()[0].op);
    assert.match(content(form.querySelector(".form-problems")), /行の操作で「調剤をまとめる」/);
    h.press(form, "F8");
    assert.ok(grid.instructionInput);
    focused(grid.instructionInput);
    h.press(form, "Escape");
    grid.instructions.reverse();
    assert.deepEqual(Array.from(map([first])), ["instructions.2.reconfirm"]);
    grid.instructions[1].value.method = "other";
    assert.deepEqual(Array.from(map([first])), []);
    map = capture();
    grid.instructions[0] = {...grid.instructions[0]};
    assert.deepEqual(Array.from(map([first])), []);
    grid.moveRow(grid.rows()[0], null);
    assert.deepEqual(Array.from(map([missing])), []);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkReadFocusDatesAndStop() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    item.record.issued_on = "";
    Object.assign(item, {source_kind: "techo", source_version: "08", date_basis: "dispensed", dispensed_on: "2026-12-20",
      duplicate: {issued_on: "2026-12-20", prescription_id: 23}});
    const form = await open(h, item), issued = form.querySelector('[name="issued_on"]');
    assert.equal(status(form), "要入力1件");
    assert.deepEqual(headCounts(form.grid), [0, 0, 0, 0, 0]);
    assert.match(content(form.querySelector(".rx-read-notices")), /処方ID 23/);
    form.querySelector(".rx-read-next").click();
    focused(issued);
    h.type(form, "2026-12-17", issued);
    assert.equal(status(form), "要入力0件");
    tab(form, "差分・確認");
    assert.doesNotMatch(content(form.querySelector(".rx-read-comparison")), /交付日へ|調剤日/);
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, data: {error: "scan_expired"}});
    await submit(form);
    assert.match(content(form), /期限が切れました.*撮り直し/);
    assert.ok(button(form, "登録前に確認").disabled && form.querySelector(".rx-read-next").disabled);
    assert.equal(h.press(form, "F8").defaultPrevented, false);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadUnresolvedInstructions() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const item = scan(), note = {kind: "instruction_unresolved"};
    item.checks.push(
      {...note, scope: "prescription", instruction_kind: "packing", reason: "ambiguous_rx_scope"},
      {kind: "prep", scope: "rx", prep_kind: "one_pack", reason: "ambiguous_scope"},
      {...note, scope: "rp", rp: 1, instruction_kind: "schedule", reason: "titration_steps_missing"},
      {...note, scope: "line", line: 9, instruction_kind: "continuous_infusion", reason: "free_text_requires_review"},
      {...note, scope: "line", line: 10, instruction_kind: "processing", reason: "processing_unconfirmed"});
    const form = await open(h, item), grid = form.grid, first = grid.rps()[0], row = grid.rows()[8];
    const compare = form.querySelector(".rx-read-comparison"), before = JSON.stringify(grid.collect());
    const top = content(form.querySelector(".rx-read-notices"));
    assert.equal(top.match(/備考の一包化指示/g).length, 1);
    assert.doesNotMatch(top, /漸減|持続注射|粉砕/);
    assert.match(content(first), /原本の剤1.*漸減.*量と日数/);
    assert.doesNotMatch(content(grid.rps()[1]), /漸減/);
    assert.match(content(row), /原本の9行目.*自由記載.*持続注射の指示の有無/);
    assert.match(content(grid.rows()[9]), /粉砕の可否が未確認.*薬剤師/);
    assert.ok(first.inputs.usage.getAttribute("aria-describedby").includes(first.querySelector(".rx-read-text").id));
    assert.ok(row.inputs.drug_name.getAttribute("aria-describedby").includes(row.querySelector(".rx-read-text").id));
    assert.match(status(form), /^要入力0件・差を確認2薬$/);
    tab(form, "差分・確認");
    assert.equal(content(compare).match(/漸減/g).length, 1);
    button(compare, "剤1の用法へ").click();
    focused(first.inputs.usage);
    tab(form, "差分・確認");
    button(compare, row.drugLabel + "へ").click();
    focused(row.inputs.drug_name);
    assert.equal(JSON.stringify(grid.collect()), before);
    grid.split(grid.rows()[2]);
    tab(form, "差分・確認");
    button(compare, "剤2の用法へ").click();
    focused(grid.rps()[1].inputs.usage);
    grid.removeRow(row);
    tab(form, "差分・確認");
    const removed = [...compare.querySelectorAll("li")].find(li => content(li).includes("原本の9行目"));
    assert.match(content(removed), /外した薬/);
    assert.equal(removed.querySelector("button"), null);
    grid.undo();
    h.review(() => false);
    await submit(form);
    assert.equal(h.reviews.length, 1);
    assert.equal(h.created().length, 0);
    const text = h.run("rxReadText");
    assert.match(text({...note, scope: "prescription", instruction_kind: "processing", reason: "no_oral_rp"}),
      /備考の粉砕指示.*内服剤がないため/);
    assert.match(text({...note, scope: "line", line: 2, reason: "unknown"}), /原本の2行目.*追加指示.*原本を確認/);
  } finally {h.restore();}
}

async function checkReadFocusSharedNotes() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    item.checks.push({kind: "usage", rp: 1, read: "合成の記載A", source: "mapping"},
      {kind: "usage", rp: 2, read: "合成の記載B", source: "mapping"});
    const form = await open(h, item), grid = form.grid, [first, second, third] = grid.rows();
    grid.split(third);
    assert.match(content(grid.rpOf(first)), /合成の記載A/);
    assert.match(content(grid.rpOf(third)), /合成の記載A/);
    grid.moveRow(third, grid.rps()[2]);
    const joined = grid.rpOf(third), names = content(joined);
    assert.match(names, /元の剤1.*合成の記載A/);
    assert.match(names, /元の剤2.*合成の記載B/);
    assert.doesNotMatch(content(grid.rpOf(second)), /記載B/);
    const descriptions = joined.inputs.usage.getAttribute("aria-describedby").split(" ");
    assert.equal(new Set(descriptions).size, 2);
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "2026-12-19", issued);
    tab(form, "差分・確認");
    assert.match(content(form.querySelector(".rx-read-header")), /交付日へ.*2026-12-20.*2026-12-19/s);
    button(form, "交付日へ").click();
    focused(issued);
  } finally {h.restore();}
}

function visit(input) {
  input.focus();
  input.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
}

async function checkRequiredNeighbours() {
  for (const mode of ["manual", "copy", "edit", "read"]) {
    const h = rxWorkspaceHarness();
    try {
      const item = scan();
      for (const i of [0, 3, 8, 11]) item.record.lines[i].dosage.amount = "";
      const form = mode === "read" ? await open(h, item) :
        h.run("rxForm")(1, mode === "manual" ? item.record : rxPreviousRecord(item.record),
          () => assert.fail("navigation cannot save"), mode === "copy" ? {copiedFrom: {id: 7, version: 3}} : {});
      await settle();
      const grid = form.grid, rows = grid.rows();
      const [a, b, c, d] = [0, 3, 8, 11].map(i => rows[i].inputs.amount);
      const next = form.querySelector(".rx-read-next"), prev = form.querySelector(".rx-read-prev");
      const key = (shiftKey = false) => h.press(form, "F8", {shiftKey});
      assert.match(status(form), /^要入力4件/);
      assert.equal(prev.getAttribute("aria-keyshortcuts"), "Shift+F8");
      assert.equal(next.getAttribute("aria-keyshortcuts"), "F8");
      visit(b);
      h.type(form, "1");
      focused(b);
      assert.equal(a.getAttribute("aria-invalid"), null);
      assert.ok(form.querySelector(".form-problems").hidden);
      assert.match(next.getAttribute("aria-label"), /剤4 薬剤1/);
      assert.match(prev.getAttribute("aria-label"), /剤1 薬剤1/);
      key();
      focused(c);
      assert.match(content(form.querySelector(".rx-read-bar").querySelector(".sr-only")), /要入力3件.*剤4/);
      key();
      focused(d);
      next.click();
      focused(a);
      key(true);
      focused(d);
      h.type(form, "", b);
      visit(b);
      h.type(form, "2");
      visit(prev);
      prev.click();
      focused(a);
      // A new issue between B and C precedes the old neighbour.
      h.type(form, "", b);
      visit(b);
      h.type(form, "3");
      const unit = rows[3].inputs.unit;
      h.type(form, "", unit);
      key();
      focused(unit);
      h.type(form, "錠");
      grid.split(rows[4]);
      key();
      focused(c);
      grid.removeRow(rows[8]);
      key();
      focused(d);
      h.type(form, "1");
      next.click();
      focused(a);
      key(true);
      focused(a);
      h.type(form, "1");
      assert.match(status(form), /^要入力0件/);
      assert.ok(next.hidden && prev.hidden);
      assert.equal(key().defaultPrevented, false);
      focused(a);
      assert.equal(h.reviews.length + h.created().length + h.updated().length, 0);
    } finally {h.restore();}
  }
}

async function checkCopiedInstructionNeighbours() {
  for (const shiftKey of [false, true]) {
    const h = rxWorkspaceHarness();
    try {
      const source = rxPreviousRecord({...scan().record, instructions: [1, 2, 3].map(number => ({
        kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "line", number}],
        value: {method: "crush", confirmation: {status: "unconfirmed"}},
      }))});
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      const form = h.run("rxForm")(1, null, () => assert.fail("no save"));
      await settle();
      await form.querySelector(".rx-do").onclick();
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      const grid = form.grid, [a, b, c] = grid.instructions;
      assert.equal(status(form), "要入力3件");
      visit(grid.instructionTarget(1));
      h.press(form, "F8");
      assert.ok(grid.instructionInput.instructionItem === b);
      h.type(form, "合成の変更", form.querySelector('[name="note"]'));
      button(grid.instructionPanel, "この指示を外す").click();
      assert.equal(status(form), "要入力2件");
      h.press(form, "F8", {shiftKey});
      assert.ok(grid.instructionInput.instructionItem === (shiftKey ? a : c));
      focused(grid.instructionInput);
      assert.equal(h.created().length + h.reviews.length, 0);
    } finally {h.restore();}
  }
}

async function checkPackExclusionDestination() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord(scan().record);
    Object.assign(source.lines[3], {pack_exclusion: "other", pack_exclusion_note: "合成の理由"});
    const form = h.run("rxForm")(1, source, () => assert.fail("no save"));
    await settle();
    const grid = form.grid, row = grid.rows()[3], note = "lines.4.pack_exclusion_note";
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: [note]}});
    await submit(form);
    assert.equal(status(form), "要入力1件");
    for (const route of ["X", "包外"]) {
      if (route === "X") {
        row.inputs.drug_name.focus();
        h.press(form, "ContextMenu");
        h.press(form, route);
      } else grid.prepTarget("exclusions", 4).click();
      const draft = grid.prepPanel.querySelector('[name="prep_note"]');
      h.type(form, "未反映の補足", draft);
      await submit(form);
      const links = form.querySelector(".form-problems").querySelectorAll("button");
      assert.equal(links.length, 1);
      assert.match(content(links[0]), /包外/);
      links[0].click();
      focused(draft);
      assert.equal(draft.value, "未反映の補足");
      assert.equal(h.press(form, "F8").defaultPrevented, false);
      button(grid.prepPanel, "やめる").click();
      assert.equal(row.line.pack_exclusion_note, "合成の理由");
    }
    h.press(form, "F8");
    focused(grid.prepInput);
    assert.equal(grid.prepInput.name, "prep_note");
    h.type(form, "合成科", form.querySelector('[name="department"]'));
    assert.equal(status(form), "要入力1件");
    assert.deepEqual(headCounts(grid), [0, 1, 0, 0, 0]);
    const [problem] = h.run("rxProblems")(form, [note]);
    assert.ok(problem.ref.item === row.line);
    h.type(form, "", row.inputs.amount);
    h.press(form, "F8");
    focused(row.inputs.amount);
    h.press(form, "F8", {shiftKey: true});
    focused(grid.prepInput);
    h.type(form, "修正した合成の理由", grid.prepInput);
    const editing = grid.prepInput;
    await submit(form);
    assert.equal(status(form), "要入力2件");
    const links = form.querySelector(".form-problems").querySelectorAll("button");
    assert.equal(links.length, 2, "the pending editor and the server error share one link");
    const link = links.find(node => content(node).includes("包外"));
    link.focus();
    link.click();
    focused(editing);
    assert.equal(editing.value, "修正した合成の理由");
    assert.equal(h.press(form, "F8").defaultPrevented, false, "returning does not discard the edit");
    button(grid.prepPanel, "入力に反映").click();
    assert.equal(status(form), "要入力1件");
    h.press(form, "F8");
    focused(row.inputs.amount);
    assert.equal(h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkOptionalJumpKeepsPosition() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    // Four optional differences and one missing field must still give a one-stop tour.
    item.checks = [1, 2, 3, 4].map(line => ({kind: "quantity", line, read: "合成の量"}));
    item.record.lines[3].dosage.amount = "";
    const form = await open(h, item), rows = form.grid.rows();
    const b = rows[3].inputs.amount, c = rows[8].inputs.amount;
    assert.match(status(form), /^要入力1件・差を確認4薬/);
    visit(b);
    h.press(form, "F8");
    focused(b);
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "", issued);
    h.type(form, "", c);
    const comparison = form.querySelector(".rx-read-comparison");
    // Reproduce the synchronous focusin a browser emits on a comparison link.
    const original = issued.focus;
    issued.focus = function() {original.call(this); this.dispatchEvent(new StubEvent("focusin", {bubbles: true}));};
    for (const shiftKey of [false, true]) {
      visit(b);
      tab(form, "差分・確認");
      button(comparison, "交付日へ").click();
      focused(issued);
      h.press(form, "Escape");
      focused(button(comparison, "交付日へ"));
      assert.equal(button(form, "要入力の件数に戻る").hidden, false);
      h.press(form, "F8", {shiftKey});
      focused(shiftKey ? issued : c);
    }
    visit(b);
    tab(form, "差分・確認");
    button(comparison, "交付日へ").click();
    h.press(form, "F8");
    focused(c);
    assert.match(status(form), /^要入力3件/);
    assert.equal(h.created().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkRequiredGuards() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(scan().record), () => {});
    await settle();
    const grid = form.grid, [a, b] = grid.rows().map(row => row.inputs.amount);
    h.type(form, "", a);
    h.type(form, "", b);
    visit(a);
    const still = () => {
      const before = document.activeElement;
      assert.equal(h.press(form, "F8").defaultPrevented, false);
      form.querySelector(".rx-read-next").click();
      form.querySelector(".rx-read-prev").click();
      focused(before);
    };
    form.listeners.compositionstart({target: a});
    still();
    form.listeners.compositionend({target: a});
    h.press(form, "F8", {repeat: true});
    focused(a);
    h.model.meta.write_level = "read_only";
    still();
    h.model.meta.write_level = "clinical_confirm";
    h.model.patient = 2;
    still();
    h.model.patient = 1;
    h.press(form, "F8");
    focused(b);
    h.model.patient = 2;
    button(form, "要入力の件数に戻る").click();
    focused(b);
    h.model.patient = 1;
    grid.openInstruction("schedule", grid.rows()[2], null);
    still();
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkReasonTour() {
  const h = rxWorkspaceHarness();
  try {
    const item = scan();
    for (const line of item.record.lines) line.drug_name = "同名の合成薬";
    const form = await open(h, item), grid = form.grid, rows = grid.rows();
    const compare = form.querySelector(".rx-read-comparison");
    tab(form, "差分・確認");
    assert.equal(compare.querySelector(".rx-change-reasons"), null);
    tab(form, "処方内容");
    for (const row of rows) h.type(form, "2", row.inputs.amount);
    const origin = rows[5].inputs.amount;
    visit(origin);
    grid.table.parentNode.scrollTop = 73;
    tab(form, "差分・確認");
    button(compare, "全件").click();
    const before = JSON.stringify(grid.collect()), count = status(form), posts = h.posts.length;
    const start = button(compare, "用量の変更 12件へ");
    start.click();
    focused(rows[0].inputs.amount);
    const tour = form.querySelector(".rx-change-tour");
    assert.match(content(tour), /用量の変更.*1\/12/);
    button(tour, "前へ").click();
    focused(rows[11].inputs.amount);
    button(tour, "次へ").click();
    focused(rows[0].inputs.amount);
    button(tour, "次へ").click();
    focused(rows[1].inputs.amount);
    grid.table.parentNode.scrollTop = 501;
    button(form, "元の位置へ").click();
    focused(origin);
    assert.equal(grid.table.parentNode.scrollTop, 73);
    assert.equal(JSON.stringify(grid.collect()), before);
    assert.equal(status(form), count);
    assert.equal(h.posts.length, posts);
    tab(form, "差分・確認");
    button(compare, "用量の変更 12件へ").click();
    focused(rows[1].inputs.amount);
    h.model.patient = 2;
    button(tour, "次へ").click();
    focused(rows[1].inputs.amount);
    h.model.patient = 1;
    grid.removeRow(rows[0]);
    button(tour, "次へ").click();
    focused(compare.querySelector("h3"));
    assert.equal(tour.hidden, true);
  } finally {h.restore();}
}

async function checkSharedDaysReason() {
  const h = rxWorkspaceHarness();
  try {
    const form = await open(h, scan()), [first, second] = form.grid.rps();
    const compare = form.querySelector(".rx-read-comparison"), origin = form.grid.rows()[2].inputs.amount;
    h.type(form, "19", first.inputs.days);
    visit(origin);
    tab(form, "差分・確認");
    button(compare, "日数の変更へ").click();
    focused(first.inputs.days);
    const tour = form.querySelector(".rx-change-tour");
    assert.equal(button(tour, "次へ").hidden, true);
    button(form, "元の位置へ").click();
    focused(origin);
    h.type(form, "19", second.inputs.days);
    tab(form, "差分・確認");
    button(compare, "日数の変更 2件へ").click();
    focused(first.inputs.days);
    button(tour, "次へ").click();
    focused(second.inputs.days);
    assert.match(content(tour), /2\/2/);
    button(tour, "前へ").click();
    focused(first.inputs.days);
  } finally {h.restore();}
}

async function checkReasonFields() {
  const h = rxWorkspaceHarness();
  try {
    const item = singleRead(), form = await open(h, item), rp = form.grid.rps()[0];
    const compare = form.querySelector(".rx-read-comparison");
    const boxes = ["morning", "evening"].map(key => rp.timingBoxes.find(box => box.name === "timing-" + key));
    for (const box of boxes) box.checked = true;
    h.type(form, "2026-12-21", rp.inputs.started_on);
    visit(rp.inputs.days);
    tab(form, "差分・確認");
    button(compare, "開始日の変更へ").click();
    focused(rp.inputs.started_on);
    const tour = form.querySelector(".rx-change-tour");
    assert.equal(button(tour, "次へ").hidden, true);
    button(form, "元の位置へ").click();
    focused(rp.inputs.days);
    tab(form, "差分・確認");
    button(compare, "服用時点の変更 2件へ").click();
    focused(boxes[0]);
    button(tour, "次へ").click();
    focused(boxes[1]);
    assert.match(content(tour), /夕.*2\/2/);
    item.source_version = "08";
    button(tour, "次へ").click();
    focused(compare.querySelector("h3"));
  } finally {h.restore();}
}

async function checkPreviousReason() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => {});
    await settle();
    const rows = form.grid.rows(), outlook = form.querySelector(".rx-outlook");
    const field = {key: "daily", label: "1日量", before: "2錠", after: "1錠"};
    const marks = {lines: [2, 1].map(position => ({position, previous_position: position,
      state: "changed", fields: [field]})), missing: [{position: 3, state: "missing", text: "前回だけの合成薬"}],
      groups: [], mixes: []};
    h.writes["pharmacy/prescription.preview"] = sent => rxChecked(sent, {marks, comparison_state: "ok",
      previous: {prescription_id: 5, version: 1, issued_on: "2026-11-01"}});
    h.type(form, "合成メモ", rows[0].more.comment);
    h.flush(); await settle();
    visit(rows[3].inputs.amount);
    tab(form, "差分・確認");
    button(outlook, "用量の変更 2件へ").click();
    focused(rows[0].inputs.amount);
    button(form.querySelector(".rx-change-tour"), "次へ").click();
    focused(rows[1].inputs.amount);
    h.press(form, "Escape");
    focused(rows[3].inputs.amount);
    button(form, "調剤別").click();
    const lines = form.querySelector(".rx-lines"), view = lines.querySelector(".rx-view-body");
    // Hidden tabs report zero and ignore writes, even though their scroll position survives.
    let top = 0;
    view.scrollHeight = 137;
    view.clientHeight = 100;
    Object.defineProperty(view, "scrollTop", {
      get: () => form.dataset.stage === "lines" ? top : 0,
      set: value => {if (form.dataset.stage === "lines") top = Math.min(value, view.scrollHeight - view.clientHeight);},
    });
    view.scrollTop = 37;
    view.dispatchEvent(new StubEvent("scroll"));
    tab(form, "差分・確認");
    button(outlook, "用量の変更 2件へ").click();
    focused(rows[1].inputs.amount);
    button(form, "元の位置へ").click();
    assert.equal(lines.dataset.rxView, "prep");
    assert.equal(top, 37);
    focused(button(outlook, "用量の変更 2件へ"));

    // The same comparison moves from the side column to the review tab at narrow widths.
    tab(form, "処方内容");
    button(form, "服用・投与").click();
    view.querySelector(".rx-dose-only").click();
    const date = view.querySelector(".rx-dose-day");
    visit(date);
    date.value = "2026-12-02";
    date.dispatchEvent(new StubEvent("input", {bubbles: true}));
    const posts = h.posts.length;
    button(outlook, "用量の変更 2件へ").click();
    focused(rows[1].inputs.amount);
    outlook.getClientRects = () => form.dataset.stage === "review" ? [{}] : [];
    button(form, "元の位置へ").click();
    assert.equal(form.dataset.stage, "review");
    assert.equal(lines.dataset.rxView, "dose");
    focused(button(outlook, "用量の変更 2件へ"));
    assert.match(content(view.querySelector(".rx-dose-status")), /1行目の全時点.*2026-12-02.*1 \/ 2薬/);
    assert.equal(view.querySelector(".rx-dose-day").value, date.value);
    tab(form, "処方内容");
    button(view.querySelector(".rx-dose-grid"), "朝").click();
    view.scrollTop = 37;
    view.dispatchEvent(new StubEvent("scroll"));
    tab(form, "差分・確認");
    assert.equal(view.scrollTop, 0);
    view.scrollHeight = 237;
    button(outlook, "用量の変更 2件へ").click();
    focused(rows[1].inputs.amount);
    button(form, "元の位置へ").click();
    focused(button(outlook, "用量の変更 2件へ"));
    assert.match(content(view.querySelector(".rx-dose-status")), /朝のみ.*2026-12-02.*2 \/ 2薬/);
    tab(form, "処方内容");
    assert.equal(view.scrollTop, 137);
    assert.equal(h.posts.length, posts);
    assert.equal(h.updated().length, 0);
  } finally {h.restore();}
}

async function checkReasonRequiredInterleave() {
  const h = rxWorkspaceHarness();
  try {
    const form = await open(h, scan()), grid = form.grid, [first, second, third] = grid.rows();
    for (const row of [first, second]) h.type(form, "", row.inputs.amount);
    const compare = form.querySelector(".rx-read-comparison"), before = form.dataset.unsaved;
    visit(second.inputs.amount);
    tab(form, "差分・確認");
    const start = button(compare, "用量の変更 2件へ");
    form.listeners.compositionstart({target: start});
    start.click();
    assert.equal(form.dataset.stage, "review");
    form.listeners.compositionend({target: start});
    start.click();
    focused(first.inputs.amount);
    const tour = form.querySelector(".rx-change-tour");
    h.press(form, "F8");
    focused(first.inputs.amount);
    button(tour, "次へ").click();
    focused(second.inputs.amount);
    h.press(form, "F8", {shiftKey: true});
    focused(second.inputs.amount);
    button(tour, "前へ").click();
    focused(first.inputs.amount);
    assert.equal(form.dataset.unsaved, before);
    button(form, "元の位置へ").click();
    focused(second.inputs.amount);
    visit(third.inputs.amount);
    tab(form, "差分・確認");
    button(compare, "用量の変更 2件へ").click();
    grid.removeRow(third);
    button(form, "元の位置へ").click();
    focused(compare.querySelector("h3"));
  } finally {h.restore();}
}

// #1793 L01派生。任意欄と原本の差だけでは、要入力を増やさない。
async function checkMixedOptionalFields() {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const item = scan(), groups = [1, 1, 2, 2, 3, 3, 4];
    item.record.lines = groups.map((rp_no, i) => rxElectronicLine("合成薬" + (i + 1), {
      rp_no, form: rp_no === 4 ? "2" : "1", drug_code: String(690000001 + i), selection_digest: "d".repeat(64)}));
    item.record.rp_numbers = groups;
    item.record.direction_masters[RX_TEST_PRN.code] = RX_TEST_PRN;
    const form = await open(h, item);
    assert.deepEqual(headCounts(form.grid), [0, 0, 0, 0]);
    assert.equal(status(form), "要入力0件");
    assert.equal(h.press(form, "F8").defaultPrevented, false);
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "", issued);
    const rp = form.grid.rps()[0], usage = rp.inputs.usage;
    assert.equal(status(form), "要入力1件・受付の変更1件");
    visit(usage);
    h.press(form, "ArrowDown");
    await settle();
    assert.ok(rp.directions.choosing());
    const initial = JSON.stringify(form.grid.collect());
    for (const [key, mods] of [["Enter", {ctrlKey: true}], ["Enter", {altKey: true}], ["F10", {shiftKey: true}], ["F8", {}]]) {
      h.press(form, key, mods);
      await settle();
      focused(usage);
      assert.ok(rp.directions.choosing());
      assert.equal(form.querySelector(".rx-menu"), null);
      assert.equal(JSON.stringify(form.grid.collect()), initial);
    }
    h.press(form, "Escape");
    h.press(form, "F8");
    focused(issued);
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

async function checkMixedAttention(size, positions) {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  try {
    const item = scan();
    item.record.lines = Array.from({length: size}, (_, i) => rxElectronicLine("合成薬" + (i + 1), {
      rp_no: Math.floor(i / 2) + 1, drug_code: String(690000001 + i), selection_digest: "d".repeat(64)}));
    item.record.rp_numbers = item.record.lines.map(line => line.rp_no);
    item.checks = positions.map(line => ({kind: "quantity", line, read: "合成の確認対象" + line}));
    const form = await open(h, item), rows = form.grid.rows();
    const comparison = form.querySelector(".rx-read-comparison");
    const links = () => comparison.querySelector(".rx-read-changes").querySelectorAll("button");
    assert.equal(status(form), "要入力0件・差を確認" + positions.length + "薬");
    tab(form, "差分・確認");
    assert.equal(links().length, positions.length);
    for (const [i, n] of positions.entries()) {
      links()[i].click();
      focused(rows[n - 1].inputs.drug_name);
      h.press(form, "Escape");
      focused(links()[i]);
    }
    tab(form, "処方内容");
    for (const n of positions) h.type(form, "2", rows[n - 1].inputs.amount);
    assert.equal(status(form), "要入力0件・差を確認" + positions.length + "薬");
    const target = n => rows[n - 1].inputs.amount;
    const origin = rows[size - 2].inputs.drug_name;
    visit(origin);
    tab(form, "差分・確認");
    button(comparison, "用量の変更 " + positions.length + "件へ").click();
    const tour = form.querySelector(".rx-change-tour");
    for (const n of positions) {
      focused(target(n));
      button(tour, "次へ").click();
    }
    focused(target(positions[0]));
    button(form, "元の位置へ").click();
    focused(origin);
    for (const n of positions) h.type(form, "", target(n));
    assert.equal(status(form), "要入力" + positions.length + "件・差を確認" + positions.length + "薬");
    visit(target(positions[0]));
    tab(form, "差分・確認");
    links().at(-1).click();
    focused(rows[positions.at(-1) - 1].inputs.drug_name);
    for (const n of [...positions.slice(1), positions[0]]) {
      h.press(form, "F8");
      focused(target(n));
    }
    for (const n of positions.slice().reverse()) {
      h.press(form, "F8", {shiftKey: true});
      focused(target(n));
    }
    assert.equal(h.created().length + h.updated().length + h.reviews.length, 0);
  } finally {h.restore();}
}

module.exports = [
  ...require("../rx_change_reasons").map(([title, check]) => whenPharmacy(collected("1805 " + title, check))),
  whenPharmacy(collected("1793 定期3剤と頓服・能動候補と受付不足", checkMixedOptionalFields)),
  whenPharmacy(collected("1793 6薬の原本差と要入力", () => checkMixedAttention(6, [1, 2, 3, 4, 5]))),
  whenPharmacy(collected("1793 60薬の原本差と要入力", () => checkMixedAttention(60, [1, 2, 3, 4, 5, 60]))),
  ...[checkReasonRequiredInterleave, checkReasonTour, checkSharedDaysReason, checkReasonFields, checkPreviousReason, checkRequiredNeighbours, checkOptionalJumpKeepsPosition, checkRequiredGuards,
  checkCopiedInstructionNeighbours, checkPackExclusionDestination,
  checkVisibleInputDestination, checkSingleFieldSaveJump, checkClearedFrequency, checkManualDrugFields, checkCorrectionServerCount, checkCorrectionRevalidation,
  checkCorrectionConversion, checkReadConversion, checkCorrectionSupplementDose, checkSupplementUnitDependencies,
  checkIndependentDoseErrors,
  checkCorrectionComment, checkCorrectionRemainingDays, checkReadAdvisoryInstruction, checkCopiedInstructionCount,
  checkReadMovedDirections, checkEditedHeadCounts, checkReadFocusCounts, checkReadRechecks, checkDosePrerequisite, checkReadMissingPotency,
  checkReadEnteredPotency, checkReadBlankCrushTarget, checkReadCarriedInstructions, checkReadClearedPotency, checkReadFocusFirstTap, checkReadFocusReorder,
  checkReadLastErrorReturn, checkReadCountReturn, checkReadFocusServer, checkReadFocusComparison, checkReadFocusDelayedResponse,
  checkReadFocusDatesAndStop, checkReadUnresolvedInstructions, checkReadFocusSharedNotes, checkReadMissingAndAdditional,
  checkPrnDoseDestinations, checkPrnAmounts, checkPortionDestinations, checkSupplementDestinations, checkTwoReadAmounts, checkTwoReadDays].map(check => whenPharmacy(collected("1650 " + check.name, check))),
];
