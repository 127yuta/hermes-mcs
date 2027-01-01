"use strict";
const assert = require("node:assert/strict");
const {document, Element, content, button, settle, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxOfficial, RX_TEST_AM, rxBindSecondPeriod} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const record = lines => rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
const values = grid => JSON.stringify(grid.collect());
const line = (i, extra = {}) => rxElectronicLine("合成錠" + i + " 5mg", {rp_no: Math.ceil(i / 2),
  drug_code: String(690000000 + i), selection_digest: "a".repeat(64), ...extra});
const twelve = () => record([line(1), line(2), line(3), line(4), line(5, {interval_days: 2}), line(6, {interval_days: 2}),
  line(7, {form: "2"}), line(8, {form: "2"}), line(9, {form: "3"}), line(10, {form: "3"}),
  line(11, {supplements: [{kind: "1", text: "合成指示"}]}), line(12, {supplements: [{kind: "1", text: "合成指示"}]})]);
const three = () => record([1, 2, 3].map(i => line(i, {rp_no: i})));
const pk = (targets, extra = {}) => ({kind: "packing", status: "confirmed", origin: {kind: "manual"}, targets,
  value: {method: "one_pack"}, ...extra});
const morningPack = (group_no, ...positions) => ({group_no, kind: "one_pack", timings: ["morning"], positions});
const excluded = number => pk([{scope: "line", number}], {timings: ["morning"], value: {method: "excluded", exclusion_reason: "light"}});
const processing = (scope, number, method = "crush", timings = ["morning"]) => ({
  kind: "processing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope, number}], timings,
  value: {method, confirmation: {status: "unconfirmed"}},
});
async function copy(h, old = twelve()) {
  h.answers["hc/pharmacy/prescriptions"] = {items: [old], previous: [old], more: false};
  const form = h.run("rxForm")(1, null, () => {});
  await settle();
  await form.querySelector(".rx-do").onclick();
  return form;
}
async function setDays(h, form, days = "14") {
  await settle();
  button(form, "日数だけ違う").click();
  h.type(form, days, form.grid.bulkDays);
  await h.applyBatch(button(form, "日数を反映"));
}
async function checkBulkDaysComparisonHint() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid;
    const hint = () => content(form.querySelector(".rx-outlook"));
    const amount = grid.rows()[1].inputs.amount;
    h.type(form, "2026-12-31", form.querySelector('[name="issued_on"]'));
    const compared = async () => {h.flush(); await settle();};
    button(form, "日数だけ違う").click();
    assert.ok(grid.bulkDays);
    h.type(form, "", amount);
    await compared();
    assert.match(hint(), /日数を反映.*一括入力をやめる/);
    assert.doesNotMatch(hint(), /F8/);
    const here = document.activeElement;
    h.press(form, "F8");
    assert.ok(document.activeElement === here);
    button(form, "一括入力をやめる").click();
    await compared();
    assert.match(hint(), /剤2.*1日量.*F8/);
    h.press(form, "F8");
    assert.ok(document.activeElement === amount);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}
async function checkDates() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h), grid = form.grid, [first, second] = grid.rps();
    h.type(form, "2026-12-24", second.inputs.started_on);
    await settle();
    const before = values(grid);
    button(form, "日数だけ違う").click();
    const bulk = form.querySelector(".rx-bulk-days");
    assert.match(content(bulk), /2剤4薬/);
    for (const reason of ["隔日", "頓服", "外用", "漸減"]) assert.ok(content(bulk).includes(reason));
    h.type(form, "14", grid.bulkDays);
    await h.applyBatch(button(form, "日数を反映"));
    await settle();
    assert.equal(JSON.stringify(grid.collect().lines.map(item => item.days)), "[14,14,14,14,7,7,null,null,null,null,7,7]");
    assert.equal(second.inputs.started_on.value, "2026-12-24");
    button(form, "日数を戻す").click();
    await settle();
    assert.equal(values(grid), before);
    await setDays(h, form);
    h.type(form, "21", second.inputs.days);
    await settle();
    button(form, "日数を戻す").click();
    assert.equal(second.inputs.days.value, "21");
    assert.equal(first.inputs.days.value, "7");
    assert.match(content(grid.history.bar), /剤2.*個別/);

    const start = form.querySelector('[name="start_all"]'), original = values(grid);
    h.type(form, "2026-12-23", start);
    await settle();
    assert.equal(second.inputs.started_on.value, "2026-12-24");
    assert.equal(first.inputs.started_on.value, "2026-12-23");
    button(form, "開始日を戻す").click();
    assert.equal(start.value, "");
    assert.equal(values(grid), original);
    button(form, "日数だけ違う").click();
    assert.equal(grid.bulkDays, null);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkStartValidityWithoutDateChanges() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("no save"));
    await settle();
    const start = form.querySelector('[name="start_all"]'), before = values(form.grid);
    const status = () => form.querySelector(".rx-read-status").getAttribute("aria-label");
    for (const value of ["", "2026-12-20"]) {
      // An incomplete native date and an empty date can both have value="" and emit no input.
      start.validity = {badInput: true, valid: false};
      start.dispatchEvent(new StubEvent("keyup", {bubbles: true}));
      assert.equal(status(), "要入力1件");
      await form.onsubmit({preventDefault() {}});
      assert.equal(status(), "要入力1件");
      assert.equal(start.getAttribute("aria-invalid"), "true");
      start.validity = {badInput: false, valid: true};
      if (value) h.type(form, value, start);
      else start.dispatchEvent(new StubEvent("keyup", {bubbles: true}));
      assert.equal(status(), "要入力0件");
      assert.ok(form.querySelector(".form-problems").hidden);
      assert.equal(start.getAttribute("aria-invalid"), null);
      assert.equal(h.press(form, "F8").defaultPrevented, false);
      assert.equal(values(form.grid), before);
      assert.ok(form.grid.history.bar.hidden);
    }
    assert.equal(h.reviews.length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkStale() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h), grid = form.grid, [rp, second] = grid.rps();
    button(form, "日数だけ違う").click();
    h.type(form, "14", grid.bulkDays);
    h.type(form, "2", second.inputs.interval_days);
    button(form, "日数を反映").click();
    assert.equal(rp.inputs.days.value, "7");
    assert.match(content(form), /対象の薬や指示が変わりました/);
    button(form, "一括入力をやめる").click();
    await setDays(h, form);
    const obsolete = button(form, "日数を戻す");
    grid.load(twelve().lines);
    h.type(form, "5", grid.rps()[0].inputs.days);
    obsolete.click();
    assert.equal(grid.rps()[0].inputs.days.value, "5");
    assert.ok(grid.history.bar.hidden);
  } finally {h.restore();}
}

async function checkStructure() {
  const h = rxWorkspaceHarness();
  try {
    const mixed = (n, name) => line(n, {rp_no: 1, drug_name: name, mix_no: 1, mixing: true});
    const source = record([mixed(1, "見本A 5mg"), mixed(2, "見本A 10mg"), mixed(3, "合成B"),
      line(1, {rp_no: 2, drug_name: "見本A 5mg", one_pack: true}), line(5, {rp_no: 2, pack_exclusion: "moisture"})]);
    source.mixes = [{mix_no: 1, rp_no: 1, ratio_text: "1:2:3", note: "合成混合"}];
    source.prep_groups = [{group_no: 1, kind: "one_pack", timings: ["morning"], label: "合成包", positions: [4]}];
    const form = h.run("rxForm")(1, source, () => {});
    await settle();
    const grid = form.grid, [first, target] = grid.rps(), rows = grid.rows(), before = values(grid);
    const mix = grid.prep.mixes[0];
    assert.deepEqual(Array.from(grid.readSelection().targets("mix", null, mix), row => rows.indexOf(row)), [0, 1, 2]);
    assert.equal(grid.readSelection().targets("mix", null, {...mix}).length, 0);
    assert.match(content(first.head), /混合あり/);
    assert.equal(first.head.querySelector(".chip-warn"), null);
    assert.match(content(rows[4].parts.prep), /包外（吸湿）・全時点/);
    const same = () => {
      assert.equal(values(grid), before);
      assert.ok(grid.rps()[0] === first && grid.rps()[1] === target);
      assert.ok(grid.rows().every((row, index) => row === rows[index]));
      assert.deepEqual(Array.from(grid.displayRx().lines, line => line.rp_no), [1, 1, 1, 2, 2]);
      assert.ok(rows.every(row => row.nextElementSibling === row.amountRow));
    };
    grid.split(rows[1]);
    assert.match(content(grid.history.bar), /元の混合1.*別の剤/);
    assert.equal(grid.prep.mixes[0].ratio_text, "1:2:3");
    button(form, "行の操作を戻す").click();
    same();
    grid.moveRow(rows[1], target);
    assert.equal(grid.mixPlan().changes.size, 1);
    button(form, "行の操作を戻す").click();
    same();
    assert.equal(grid.joinPrevious(target), true);
    button(form, "行の操作を戻す").click();
    same();
    grid.removeRow(rows[3]);
    assert.match(content(grid.undoBar), /合成包の対象なし/);
    grid.undo();
    same();
    grid.removeRow(rows[4]);
    assert.match(content(grid.undoBar), /包外/);
    grid.undo();
    same();
    grid.split(rows[1]);
    h.type(form, "21", grid.rps()[1].inputs.days);
    button(form, "行の操作を戻す").click();
    assert.equal(grid.rps()[1].inputs.days.value, "21");
    assert.match(content(grid.history.bar), /戻せません/);
    assert.equal(h.updated().length, 0);

    // A split mixture requires review. An ordinary exclusion does not.
    const rpsAfter = grid.rps();
    const head1 = content(rpsAfter[0].querySelector(".rx-rp-head"));
    const headLast = content(rpsAfter.at(-1).querySelector(".rx-rp-head"));
    assert.match(head1, /剤1・1薬/);
    assert.match(head1, /混合の解除を確認/);
    assert.match(content(rpsAfter[0].head.querySelector(".chip-warn")), /混合の解除を確認/);
    assert.match(head1, /要入力0件/);
    assert.match(headLast, /剤3・2薬/);
    assert.match(headLast, /包外あり/);
    assert.doesNotMatch(head1 + headLast, /例外/);
    assert.equal(rpsAfter.at(-1).head.querySelector(".chip-warn"), null);
    h.type(form, "", rows[3].inputs.amount);
    grid.changed();
    assert.match(content(rpsAfter.at(-1).querySelector(".rx-rp-head")), /要入力1件/);
  } finally {h.restore();}
}

async function checkChosenInstructions() {
  const h = rxWorkspaceHarness();
  try {
    const item = {read_id: "synthetic", source_kind: "rx", source_version: "07", date_basis: "issued", checks: [],
      record: {...record([line(1), line(2), line(3)]), direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}}};
    const form = h.run("rxForm")(1, item.record, () => {});
    const grid = form.grid, read = h.run("rxReadNotes")(form, item), first = grid.rps()[0];
    h.answers["hc/pharmacy/usage-candidates"] = rxOfficial([RX_TEST_AM]);
    h.type(form, "朝食後", first.inputs.usage);
    h.flush();
    await settle();
    await first.querySelector(".rx-usage-choice").onclick();
    const picked = () => Array.from(read.request().selected_usage_rows || []);
    assert.deepEqual(picked(), [1, 2]);
    const before = JSON.stringify(read.request());
    grid.split(grid.rows()[1]);
    assert.deepEqual(picked(), [1]);
    button(form, "行の操作を戻す").click();
    assert.equal(JSON.stringify(read.request()), before);
    h.type(form, "2026-12-22", form.querySelector('[name="start_all"]'));
    await settle();
    button(form, "開始日を戻す").click();
    assert.equal(JSON.stringify(read.request()), before);
    grid.moveRow(grid.rows()[1], null);
    const undo = button(form, "行の操作を戻す");
    form.actorTurn++;
    undo.click();
    assert.deepEqual(picked(), [1]);
  } finally {h.restore();}
}

async function withFinder(test) {
  const h = rxWorkspaceHarness({readBasis: "rx_51"});
  const active = document.activeElement;
  let dialog;
  const restore = batchDialogs(node => {dialog = node;});
  try {
    await test(h, () => dialog);
  } finally {
    restore();
    document.activeElement = active;
    h.restore();
  }
}

async function readScannedForm(h, lines, checks = []) {
  const area = document.createElement("div");
  const source = {read_id: "synthetic", source_kind: "rx", source_version: "07", date_basis: "issued", checks,
    record: {issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
      lines, rp_numbers: lines.map(item => item.rp_no), direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: []}};
  h.run("rxReadQueue")(area, [source], () => {}, () => true, 1);
  if (!area.querySelector("form")) button(area, "新しい処方として入力する").click();
  await settle();
  return area.querySelector("form");
}

async function checkNavigationAndOrigin() {
  return withFinder(async (h, active) => {
    let dialog;
    const lines = Array.from({length: 60}, (_, i) => line(i + 1));
    lines[59].dosage.amount = "";
    const form = await readScannedForm(h, lines, [{kind: "amount", line: 60, read: "合成の量"}]);
    const grid = form.grid, rows = grid.rows();
    const submit = () => form.onsubmit({preventDefault() {}});
    const original = values(grid);
    const find = () => {form.querySelector(".rx-page-find").click(); dialog = active();};
    find();
    const missing = dialog.querySelector(".rx-batch-check").querySelector("input");
    missing.checked = true;
    missing.listeners.change();
    assert.match(finderStatus(dialog), /1薬 \/ 全60薬.*非表示59薬/);
    button(dialog, "移動").click();
    assert.ok(document.activeElement === rows[59].inputs.amount);
    assert.equal(values(grid), original);
    h.type(form, "1", rows[59].inputs.amount);
    const changed = values(grid);
    button(form, "検索結果に戻る").click();
    dialog = active();
    assert.ok(dialog.open && dialog.querySelector(".rx-batch-check").querySelector("input").checked);
    assert.match(content(dialog), /検索結果にありません/);
    assert.equal(dialog.querySelector(".rx-batch-choices").value, "");
    assert.ok(button(dialog, "移動").disabled);
    dialog.close();
    find();
    const options = dialog.querySelector(".rx-batch-choices");
    options.value = "";
    options.listeners.change();
    assert.ok(button(dialog, "移動").disabled);
    button(dialog, "移動").onclick();
    assert.ok(dialog.open, "an empty selection is not the first match");
    const search = dialog.querySelector("input");
    h.type(dialog, "合成錠60", search);
    assert.match(content(dialog), /この剤で非表示1薬/);
    button(dialog, "該当する剤の日数を変更").click();
    assert.match(content(form), /同じ剤に非表示の薬あり/);
    assert.equal(values(grid), changed);
    find();
    h.type(dialog, "剤30", dialog.querySelector("input"));
    button(dialog, "該当する剤の日数を変更").click();
    h.type(form, "14", grid.bulkDays);
    await h.applyBatch(button(form, "日数を反映"));
    assert.ok(grid.collect().lines.every((item, i) => item.days === (i < 58 ? 7 : 14)));
    button(form, "日数を戻す").click();
    assert.equal(values(grid), changed);
    const selectDate = () => {
      find();
      h.type(dialog, "剤30", dialog.querySelector("input"));
      button(dialog, "開始日を変更").click();
      dialog = active();
      h.type(dialog, "2026-12-28", dialog.querySelector("input"));
    };
    selectDate();
    await h.applyBatch(button(dialog, "開始日を反映"));
    await settle();
    assert.ok(grid.collect().lines.every((item, index) => item.started_on === (index < 58 ? null : "2026-12-28")));
    assert.equal(form.querySelector('[name="start_all"]').value, "");
    button(form, "開始日を戻す").click();
    assert.equal(values(grid), changed);
    selectDate();
    h.type(form, "3", rows[59].inputs.amount);
    button(dialog, "開始日を反映").click();
    assert.match(content(dialog), /対象の薬や指示が変わりました/);
    assert.ok(grid.collect().lines.every(item => !item.started_on));
    dialog.close();
    h.type(form, "1", rows[59].inputs.amount);
    assert.equal(grid.insertRow(grid.rps()[0]), null);
    rows[59].dataset.selected = "1";
    grid.removeRow(rows[59]);
    assert.equal(grid.rows().length, 59);
    h.review(() => false);
    await submit();
    const sent = () => h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)[1].read;
    assert.deepEqual(sent().excluded, [60]);
    const extra = grid.insertRow(grid.rps()[0]);
    assert.equal(grid.rows().length, 60);
    grid.undo();
    assert.match(content(grid.undoBar), /上限の60行/);
    assert.ok(!grid.rows().includes(rows[59]));
    button(form, "行の操作を戻す").click();
    assert.ok(!grid.rows().includes(extra));
    grid.undo();
    assert.ok(grid.rows()[59] === rows[59]);
    assert.ok(document.activeElement === rows[59].inputs.drug_name);
    assert.equal(rows[59].dataset.selected, "1");
    assert.equal(values(grid), changed);
    grid.moveRow(rows[58], null);
    button(form, "行の操作を戻す").click();
    assert.equal(values(grid), changed);
    await submit();
    assert.deepEqual(sent().excluded, []);
    assert.deepEqual(sent().row_ids, Array.from({length: 60}, (_, i) => i + 1));
    assert.equal(h.created().length, 0);
  });
}

// The stub's content() inserts newlines between inline nodes.
function finderStatus(dialog) {
  return dialog.querySelector(".rx-find-status").children.map(node => node.textContent).join("");
}

function required(form, active) {
  form.querySelector(".rx-page-find").click();
  const dialog = active();
  assert.ok(dialog.open);
  const check = dialog.querySelector(".rx-batch-check").querySelector("input");
  check.checked = true;
  check.listeners.change();
  return dialog;
}

async function checkPartialDatesInFinder() {
  return withFinder(async (h, active) => {
    const form = h.run("rxForm")(1, record([line(1), line(2), line(3)]), () => assert.fail("no save"));
    await settle();
    const rp = form.grid.rps()[1], received = form.querySelector('[name="received_at"]');
    h.type(form, "", received);
    const status = () => form.querySelector(".rx-read-status").getAttribute("aria-label");
    for (const input of [rp.inputs.started_on, rp.inputs.ended_on, received]) {
      const header = input === received;
      assert.equal(input.value, "");
      input.validity = {badInput: true, valid: false};
      input.dispatchEvent(new StubEvent("keyup", {bubbles: true}));
      assert.equal(status(), "要入力1件", input.name);
      const dialog = required(form, active);
      h.type(dialog, "合成錠3", dialog.querySelector("input"));
      if (header) {
        assert.match(finderStatus(dialog), /明細0件・受付とメモ1件.*表示0件/);
        dialog.close();
        h.press(form, "F8");
      } else {
        assert.match(content(rp.head), /要入力1件/);
        assert.match(finderStatus(dialog), /明細1件・受付とメモ0件.*表示1件/);
        button(dialog, "移動").click();
      }
      assert.ok(document.activeElement === input, input.name);
      await form.onsubmit({preventDefault() {}});
      assert.equal(input.getAttribute("aria-invalid"), "true");
      input.validity = {badInput: false, valid: true};
      input.dispatchEvent(new StubEvent(header ? "change" : "focusout", {bubbles: true}));
      assert.equal(status(), "要入力0件");
      assert.match(content(rp.head), /要入力0件/);
      assert.ok(form.querySelector(".form-problems").hidden);
      assert.equal(h.press(form, "F8").defaultPrevented, false);
    }
    assert.equal(h.reviews.length + h.updated().length, 0);
  });
}

async function checkServerOnlyLastUnit() {
  return withFinder(async (h, active) => {
    const lines = Array.from({length: 60}, (_, i) => line(i + 1));
    const form = h.run("rxForm")(1, record(lines), () => assert.fail("no save"));
    await settle();
    const grid = form.grid, row = grid.rows()[59], unit = row.inputs.unit;
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.60.dosage.unit"]}});
    h.type(form, "合成の変更", row.more.comment);
    h.flush();
    let dialog = required(form, active);
    const query = dialog.querySelector("input"), choices = dialog.querySelector(".rx-batch-choices");
    assert.equal(choices.options.length, 0);
    h.type(dialog, "合成錠", query);
    query.focus();
    query.dispatchEvent(new StubEvent("compositionstart"));
    query.value = "合成錠ご";
    await settle();
    assert.ok(document.activeElement === query);
    assert.equal(query.value, "合成錠ご");
    assert.equal(choices.options.length, 1, "refresh against the committed query during composition");
    assert.match(content(grid.rpOf(row).head), /要入力1件/);
    assert.equal(unit.getAttribute("aria-invalid"), null, "a background answer must not mark every input");
    assert.match(finderStatus(dialog), /1薬 \/ 全60薬.*非表示59薬.*要入力1件/);
    query.value = "合成錠";
    query.dispatchEvent(new StubEvent("compositionend"));
    assert.equal(choices.options.length, 1);
    choices.focus();
    h.type(form, "", grid.rows()[0].inputs.amount);
    assert.equal(choices.value, "1", "keep the same field after a new earlier issue");
    assert.ok(document.activeElement === choices);
    choices.value = "0";
    choices.listeners.change();
    h.type(form, "1", grid.rows()[0].inputs.amount);
    assert.equal(choices.options.length, 1);
    assert.equal(choices.value, "", "never substitute another field when the target disappears");
    grid.refreshProblems();
    assert.equal(choices.value, "");
    assert.ok(button(dialog, "移動").disabled);
    h.type(dialog, "合成錠59", dialog.querySelector("input"));
    assert.match(finderStatus(dialog), /0薬 \/ 全60薬.*表示0件/);
    h.type(dialog, "合成錠60", dialog.querySelector("input"));
    button(dialog, "移動").click();
    assert.ok(document.activeElement === unit);
    h.type(form, "", row.inputs.amount);
    button(form, "検索結果に戻る").click();
    dialog = active();
    assert.equal(dialog.querySelector("input").value, "合成錠60");
    assert.equal(dialog.querySelector(".rx-batch-choices").options.length, 2);
    assert.equal(dialog.querySelector(".rx-batch-choices").value, "1", "same drug, different field");
    button(dialog, "移動").click();
    assert.ok(document.activeElement === unit);
    h.type(form, "包", unit);
    form.querySelector(".rx-read-prev").click();
    assert.ok(document.activeElement === row.inputs.amount);
    assert.equal(h.reviews.length + h.updated().length, 0);
  });
}

async function checkDoseSearchSelection() {
  return withFinder(async (h, active) => {
    const lines = [1, 2, 3].map(i => line(i, {rp_no: 1, amount: "2", portions: ["1", "1"]}));
    const form = await readScannedForm(h, lines), grid = form.grid;
    const [first, second] = grid.rows();
    const dialog = required(form, active);
    h.type(dialog, "合成錠", dialog.querySelector("input"));
    const choices = dialog.querySelector(".rx-batch-choices");
    assert.equal(choices.options.length, 3);
    choices.value = "1";
    choices.listeners.change();
    choices.focus();
    grid.refreshProblems();
    assert.equal(choices.value, "1", "each drug has a distinct reason at the same usage input");
    assert.ok(document.activeElement === choices);
    button(dialog, "移動").click();
    assert.ok(document.activeElement === grid.rps()[0].inputs.usage);
    button(form, "検索結果に戻る").click();
    const restored = active().querySelector(".rx-batch-choices");
    assert.equal(active().querySelector("input").value, "合成錠");
    assert.equal(restored.value, "1");
    assert.ok(document.activeElement === restored);
    grid.removeRow(first);
    grid.refreshProblems();
    assert.equal(restored.value, "0");
    assert.match(content(restored.options[0]), /合成錠2/);
    grid.removeRow(second);
    grid.refreshProblems();
    assert.equal(restored.options.length, 1);
    assert.equal(restored.value, "", "do not substitute the drug now at the same position");
    assert.ok(button(active(), "移動").disabled);
  });
}

async function checkSharedInstructionSearch() {
  return withFinder(async (h, active) => {
    const source = record([line(1), line(2), line(3), line(4)]);
    source.instructions = [{kind: "injection_mix", status: "confirmed", origin: {kind: "manual"},
      targets: [1, 4].map(number => ({scope: "line", number})),
      value: {prep_mode: "single_fill", bags: 1, components: [{line_no: 1, role: "active",
        withdraw_volume: {amount: "1", unit: "mL", basis: "product", meaning: "preparation"}}]}}];
    const form = h.run("rxForm")(1, source, () => assert.fail("no save"));
    await settle();
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["instructions.1.diluent"]}});
    await form.onsubmit({preventDefault() {}});
    const issued = form.querySelector('[name="issued_on"]');
    h.type(form, "", issued);
    const dialog = required(form, active);
    assert.match(finderStatus(dialog), /2薬 \/ 全4薬.*要入力2件.*明細1件・受付とメモ1件.*表示1件/);
    assert.equal(dialog.querySelector(".rx-batch-choices").options.length, 1);
    const query = dialog.querySelector("input");
    h.type(dialog, "合成錠2", query);
    assert.ok(button(dialog, "移動").disabled);
    h.type(dialog, "合成錠4", query);
    assert.match(content(dialog), /1薬 \/ 全4薬.*追加指示1.*希釈液/s);
    const before = grid.instructionTarget(1);
    grid.drawInstructions();
    assert.ok(before !== grid.instructionTarget(1));
    button(dialog, "移動").click();
    assert.ok(document.activeElement === grid.instructionInput);
    assert.equal(grid.instructionInput.name, "ix_extra_mode");
    h.type(form, "合成科", form.querySelector('[name="department"]'));
    assert.equal(form.querySelector(".rx-read-status").getAttribute("aria-label"), "要入力2件");
    for (const rp of grid.rps()) assert.match(content(rp.head), /要入力1件/);
    h.type(form, "added", grid.instructionInput);
    h.press(form, "F8");
    assert.ok(document.activeElement === grid.instructionInput, "do not abandon an unfinished instruction");
    button(editor, "やめる").click();
    h.press(form, "F8");
    assert.ok(document.activeElement === issued);
    h.press(form, "F8", {shiftKey: true});
    assert.equal(document.activeElement.name, "ix_extra_mode");
    button(editor, "やめる").click();
    grid.removeRow(grid.rows()[0]);
    const unbound = required(form, active);
    assert.match(finderStatus(unbound), /0薬 \/ 全3薬.*対象未確定1件.*表示1件/);
    button(unbound, "移動").click();
    assert.ok(document.activeElement === grid.instructionInput, "no substitute at the old position");
    assert.equal(h.reviews.length + h.updated().length, 0);
  });
}

async function checkPendingInstructionReturn() {
  return withFinder(async (h, active) => {
    const source = record([line(1), line(2)]);
    source.instructions = [1, 2].map(number => ({kind: "processing", status: "confirmed",
      origin: {kind: "manual"}, targets: [{scope: "line", number}],
      value: {method: "crush", confirmation: {status: "unconfirmed"}}}));
    const form = h.run("rxForm")(1, source, () => assert.fail("no save"), {copiedFrom: {id: 7, version: 3}});
    await settle();
    h.type(form, "", form.querySelector('[name="issued_on"]'));
    const editor = form.grid.instructionPanel.querySelector(".rx-instruction-editor");
    let dialog = required(form, active);
    h.type(dialog, "合成錠", dialog.querySelector("input"));
    dialog.querySelector(".rx-batch-choices").value = "1";
    for (const action of ["target", "scope", "all", "clear", "partial", "cancel", "apply"]) {
      const apply = action === "apply";
      button(dialog, "移動").click();
      const start = editor.querySelector('[name="ix_starts_on"]');
      if (action === "target") {
        const target = editor.querySelectorAll('[name="ix_target"]')[1];
        target.checked = false;
        target.dispatchEvent(new StubEvent("change", {bubbles: true}));
      } else if (action === "scope") {
        const scope = editor.querySelector('[name="ix_scope"]');
        scope.value = "prescription";
        scope.onchange();
      } else if (action === "all") button(editor, "表示中の2薬を選ぶ").click();
      else if (action === "clear") button(editor, "表示分を外す").click();
      else if (action === "partial") {
        start.validity = {badInput: true, valid: false};
        start.dispatchEvent(new StubEvent("keyup", {bubbles: true}));
      } else h.type(form, "2026-12-20", start);
      const back = button(form, "検索結果に戻る");
      assert.equal(h.press(form, "F8").defaultPrevented, false, action);
      assert.equal(h.press(form, "F8", {shiftKey: true}).defaultPrevented, false, action);
      back.click();
      assert.ok(!active().open && !back.hidden);
      if (action === "partial") assert.ok(start.validity.badInput);
      else if (apply || action === "cancel") assert.equal(start.value, "2026-12-20");
      assert.ok(!back.nextElementSibling.hidden);
      assert.match(content(back.nextElementSibling), /反映.*やめる/);
      if (apply) {
        const status = editor.querySelector('[name="ix_status"]');
        h.type(form, "unknown", status);
        status.onchange();
      }
      button(editor, apply ? "指示を反映" : "やめる").click();
      document.activeElement.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
      assert.ok(back.nextElementSibling.hidden);
      back.click();
      dialog = active();
      assert.ok(dialog.open && dialog.querySelector(".rx-batch-check").querySelector("input").checked);
      assert.equal(dialog.querySelector("input").value, "合成錠");
      const choices = dialog.querySelector(".rx-batch-choices");
      assert.equal(choices.value, apply ? "" : "1");
      assert.equal(button(dialog, "移動").disabled, apply);
      if (apply) assert.match(content(dialog), /検索結果にありません/);
      else assert.ok(document.activeElement === choices);
    }
    assert.equal(h.created().length + h.reviews.length, 0);
  });
}

async function checkPendingExclusionReturn() {
  return withFinder(async (h, active) => {
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["lines.2.pack_exclusion_note"]}});
    const form = await readScannedForm(h, [line(1), line(2, {pack_exclusion: "other", pack_exclusion_note: "合成の理由"})]);
    h.flush();
    await settle();
    let dialog = required(form, active);
    h.type(dialog, "合成錠2", dialog.querySelector("input"));
    for (const apply of [false, true]) {
      button(dialog, "移動").click();
      const note = form.grid.prepInput, back = button(form, "検索結果に戻る");
      assert.equal(note.name, "prep_note");
      if (apply) {
        // A new search of the untouched editor replaces the original query.
        dialog = required(form, active);
        h.type(dialog, "合成錠", dialog.querySelector("input"));
        button(dialog, "移動").click();
        assert.ok(document.activeElement === note);
      }
      h.type(form, "訂正中の補足", note);
      await form.onsubmit({preventDefault() {}});
      assert.ok(document.activeElement === note);
      assert.equal(content(back), "検索結果に戻る");
      if (!apply) {
        button(form.querySelector(".rx-tabs"), "差分・確認").click();
        form.querySelector(".form-problems").querySelector("button").click();
        assert.ok(document.activeElement === note);
        assert.equal(content(back), "検索結果に戻る");
      }
      back.click();
      assert.ok(!active().open && !back.hidden);
      assert.equal(note.value, "訂正中の補足");
      assert.equal(h.press(form, "F8").defaultPrevented, false);
      button(form.grid.prepPanel, apply ? "入力に反映" : "やめる").click();
      back.click();
      dialog = active();
      assert.ok(dialog.open && dialog.querySelector(".rx-batch-check").querySelector("input").checked);
      assert.equal(dialog.querySelector("input").value, apply ? "合成錠" : "合成錠2");
      assert.equal(dialog.querySelector(".rx-batch-choices").value, apply ? "" : "0");
      assert.equal(button(dialog, "移動").disabled, apply);
      assert.equal(form.grid.rows()[1].line.pack_exclusion_note, apply ? "訂正中の補足" : "合成の理由");
    }
    assert.equal(h.created().length + h.reviews.length, 0);
  });
}

async function checkPreparationSearch() {
  return withFinder(async (h, active) => {
    const form = h.run("rxForm")(1, rxPreviousRecord(), () => assert.fail("no save"));
    await settle();
    h.writes["pharmacy/prescription.preview"] = () => ({ok: false, status: 400,
      data: {error: "invalid_fields", fields: ["mixes.1.ratio_text"]}});
    await form.onsubmit({preventDefault() {}});
    const dialog = required(form, active);
    h.type(dialog, "見本クリームM", dialog.querySelector("input"));
    assert.match(content(dialog), /1薬 \/ 全4薬.*混合1.*比率/s);
    button(dialog, "移動").click();
    assert.equal(document.activeElement.name, "prep_ratio");
    assert.equal(h.reviews.length + h.updated().length, 0);
  });
}


async function checkInstructionRules() {
  let dialog;
  const h = rxWorkspaceHarness(), restore = batchDialogs(node => {dialog = node;});
  try {
    const mk = (extra = {}) => ({kind: "schedule", status: "confirmed", origin: {kind: "manual"}, timings: ["morning"], ...extra});
    const reasons = grid => Array.from(h.run("rxBatchPlan")(grid, "days"), p => p.reason);
    const old = record([line(1, {rp_no: 1}), line(2, {rp_no: 1}), line(3, {rp_no: 1}), line(4, {rp_no: 2}),
      line(5, {rp_no: 3}), line(6, {rp_no: 4}), line(7, {rp_no: 5, one_pack: true, supplements: [{kind: "5", text: "手帳補足メモ"}]}), line(8, {rp_no: 6})]);
    old.prep_groups = [{group_no: 1, kind: "one_pack", timings: ["morning"], label: "通常包", positions: [7]},
      {group_no: 2, kind: "separate", timings: ["evening"], label: "夕別包", positions: [7]}];
    old.instructions = [pk([{scope: "rp", number: 4}], {timings: ["morning"], starts_on: "2026-12-01", ends_on: "2026-12-10"}), pk([{scope: "rp", number: 5}])];
    // The untimed RP instruction could overlap the evening group until the
    // morning dose is established. Neither the usage text nor the note proves it.
    const unknown = await copy(h, old);
    assert.deepEqual(reasons(unknown.grid).slice(3, 5), ["包装要確認", "範囲衝突"]);
    const lines = old.lines.map(l => l.rp_no === 5 ? {...l, timings: ["morning"]} : l);
    const form = await copy(h, {...old, lines});
    const grid = form.grid, rps = grid.rps();
    // Previous-Do copy strips dates to status=unknown (packing excluded); ordinary one_pack stays eligible.
    assert.ok(reasons(grid)[3] === "包装要確認" && reasons(grid)[4] === "");
    h.type(form, "2026-12-01", rps[3].inputs.started_on); assert.equal(reasons(grid)[3], "用法・期間を再確認"); h.type(form, "", rps[3].inputs.started_on);
    // 1 drug titration in 3-drug RP, prn_conditional, every_other_day, dated packing; ordinary one_pack + ungrounded supplement stays eligible.
    grid.loadInstructions([
      mk({targets: [{scope: "line", number: 2}], value: {pattern: "titration", direction: "decrease", steps: [
        {quantity: {amount: "2", unit: "錠", basis: "product", meaning: "day"}, days: 3},
        {quantity: {amount: "1", unit: "錠", basis: "product", meaning: "day"}, days: 4}]}}),
      mk({targets: [{scope: "rp", number: 2}], value: {pattern: "prn_conditional", condition: "発熱時"}}),
      mk({targets: [{scope: "rp", number: 3}], value: {pattern: "every_other_day"}}),
      pk([{scope: "rp", number: 4}], {timings: ["morning"], starts_on: "2026-12-25", ends_on: "2026-12-31"}),
    ]);
    let plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, p => p.reason), ["漸増・漸減", "条件付き頓用", "隔日", "期間限定包装", "", ""]);
    assert.ok(plan[0].source === "追加指示1" && plan[0].fix() === grid.instructionTarget(1));
    // Prescription-wide schedule excludes all RPs; removing re-evaluates to eligible.
    grid.loadInstructions([mk({targets: [{scope: "prescription"}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    assert.ok(reasons(grid).every(r => r === "曜日指定"));
    grid.loadInstructions([]); assert.ok(reasons(grid).every(r => r === ""));
    // Specific dates, cycle, alternating, unknown start_basis, range conflict.
    grid.loadInstructions([
      mk({targets: [{scope: "rp", number: 1}], value: {pattern: "specific_dates", dates: ["2026-12-25"]}}),
      mk({targets: [{scope: "rp", number: 2}], value: {pattern: "cycle", on_days: 3, off_days: 4}}),
      mk({targets: [{scope: "rp", number: 3}], value: {pattern: "alternating", steps: [
        {quantity: {amount: "1", unit: "錠", basis: "product", meaning: "day"}},
        {quantity: {amount: "2", unit: "錠", basis: "product", meaning: "day"}}]}}),
      mk({targets: [{scope: "rp", number: 4}], value: {pattern: "daily", start_basis: "unknown"}}),
      mk({targets: [{scope: "rp", number: 5}], status: "conflict"}),
    ]);
    assert.deepEqual(reasons(grid), ["指定日", "服用・休薬周期", "交互投与", "起点不明", "範囲衝突", ""]);
    // Partial unresolved target scopes hold to RP1 only; completely unresolvable target blocks bulk days.
    grid.loadInstructions([mk({targets: [{scope: "line", number: 1}, {scope: "line", number: 2}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    grid.removeRow(grid.rows()[1]);
    plan = h.run("rxBatchPlan")(grid, "days");
    assert.ok(plan.blocked === null && plan[0].reason === "日程の対象を再確認" && plan[1].reason === "");
    grid.undo();
    grid.loadInstructions([mk({targets: [{scope: "line", number: 4}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    grid.removeRow(grid.rows()[3]); button(form, "日数だけ違う").click();
    assert.ok(grid.bulkDays === null && /対象を特定できない追加指示/.test(content(form)) && document.activeElement === grid.instructionTarget(1));
    grid.undo();
    // Partial _missingTarget, conflict/unsupported/scope mismatch across started_on, copy packing, pack_exclusion, group edit.
    grid.loadInstructions([mk({targets: [{scope: "line", number: 1}, {scope: "line", number: 99}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    assert.ok(h.run("rxBatchPlan")(grid, "days").blocked);
    const pack = pk([{scope: "rp", number: 5}]);
    grid.loadInstructions([
      mk({targets: [{scope: "rp", number: 1}], starts_on: "2026-12-01", ends_on: "2026-12-10", value: {pattern: "weekdays", weekdays: ["mon"]}}),
      mk({targets: [{scope: "rp", number: 1}], starts_on: "2026-12-05", ends_on: "2026-12-15", value: {pattern: "every_other_day"}}),
      pk([{scope: "rp", number: 2}], {status: "bad_status"}),
      mk({targets: [{scope: "rp", number: 3}], value: {pattern: "daily", start_basis: "specified_date"}}),
      pk([{scope: "rp", number: 4}], {status: "conflict"}),
      pk([{scope: "group", number: 1}], {timings: ["evening"]}),
      pk([{scope: "rp", number: 6}], {starts_on: "2026-12-01", ends_on: "2026-12-10"}),
    ]);
    grid.rows()[7].line.pack_exclusion = "moisture";
    assert.deepEqual(reasons(grid), ["範囲衝突", "追加指示を再確認", "起点不明", "範囲衝突", "用法・期間を再確認", "範囲衝突"]);
    for (const i of [1, 3, 4]) h.type(form, "2026-12-01", rps[i].inputs.started_on);
    assert.deepEqual(reasons(grid).slice(1, 5), ["追加指示を再確認", "起点不明", "範囲衝突", "用法・期間を再確認"]);
    grid.rows()[7].line.pack_exclusion = "";
    const g1 = grid.prep.groups[0], prevKeys = [...g1.keys];
    g1.keys.push(grid.rows()[7].dataset.key);
    grid.loadInstructions([mk({targets: [{scope: "group", number: 1}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    g1.keys.pop();
    assert.ok(reasons(grid)[4] === "日程の対象を再確認" && reasons(grid)[5] === "日程の対象を再確認" && reasons(grid)[1] === "");
    g1.keys = prevKeys;
    grid.loadInstructions([pack], {mode: "copy"}); assert.equal(reasons(grid)[4], "");
    const gState = () => h.run("rxBatchState")(grid, rps[4]);
    grid.loadInstructions([pk([{scope: "group", number: 1}])]); const beforeGrp = gState();
    grid.loadInstructions([pk([{scope: "group", number: 2}])]); assert.notEqual(gState(), beforeGrp);
    grid.loadInstructions([pack]); await setDays(h, form, "14"); button(form, "日数を戻す").click();
    assert.ok(!grid.instructionTarget(1).className.includes("chip-warn"));
    // Out-of-period schedule entered by extending days excludes RP1 and keeps independent RPs eligible.
    h.type(form, "2026-12-01", rps[0].inputs.started_on);
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 1}], starts_on: "2026-12-10", ends_on: "2026-12-20", value: {pattern: "daily"}})]);
    assert.ok(reasons(grid)[0] === "期間指定の日程" && reasons(grid)[1] === "");
    await setDays(h, form, "14"); assert.ok(rps[0].inputs.days.value === "7" && rps[1].inputs.days.value === "14"); button(form, "日数を戻す").click();
    // Dialog reason & jump, same-count replacement stale check, pending editor guidance, renumbering stale check.
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 1}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    button(form, "日数だけ違う").click(); button(form, "5剤5薬の内訳").click();
    assert.match(content(dialog), /対象外: 曜日指定（追加指示1）/);
    button(dialog, "追加指示を確認").click(); assert.ok(document.activeElement === grid.instructionTarget(1));
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 1}], value: {pattern: "weekdays", weekdays: ["tue"]}})]);
    h.type(form, "14", grid.bulkDays); button(form, "日数を反映").click();
    assert.ok(rps[1].inputs.days.value === "7" && /対象の薬や指示が変わりました/.test(content(form)));
    button(form, "一括入力をやめる").click();
    button(form, "＋ 調製・投与指示").click(); button(form, "日数だけ違う").click();
    assert.ok(grid.bulkDays === null && /未反映の追加指示/.test(content(form)) && document.activeElement === grid.instructionInput);
    grid.clearInstructionEditor(); grid.loadInstructions([]); button(form, "日数だけ違う").click();
    grid.split(grid.rows()[1]); h.type(form, "14", grid.bulkDays); button(form, "日数を反映").click();
    assert.equal(rps[1].inputs.days.value, "7");
    button(form, "一括入力をやめる").click(); button(form, "行の操作を戻す").click();
    // View switch + return, double-click apply, individual edit on 1 RP + undo preserves edited RP.
    button(form, "調剤別").click(); button(form, "処方順").click(); button(form, "日数だけ違う").click();
    h.type(form, "14", grid.bulkDays); const applyBtn = button(form, "日数を反映"); await h.applyBatch(applyBtn, true);
    assert.ok(rps[0].inputs.days.value === "14" && rps[1].inputs.days.value === "14");
    h.type(form, "21", rps[1].inputs.days); button(form, "日数を戻す").click();
    assert.ok(rps[0].inputs.days.value === "7" && rps[1].inputs.days.value === "21" && /剤2は個別の変更を残しました/.test(content(grid.history.bar)));
    // v1.5.4 #1749 connection: days vs continuation start eligibility + auto-start invalidation only.
    const matched = new Set(grid.rowsOf(rps[1]));
    rps[0].inputs.started_on.value = rps[1].inputs.started_on.value = "2026-12-25"; rps[1].startOrigin = "continue";
    let assess = h.run("rxBatchCourseAssessment")(grid, {previousMatch: matched});
    assert.ok(assess.items[0].days.eligible && !assess.items[0].continueStart.eligible && assess.items[1].days.eligible && assess.items[1].continueStart.eligible);
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 2}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    assess = h.run("rxBatchCourseAssessment")(grid, {previousMatch: matched});
    assert.ok(!assess.items[1].days.eligible && !assess.items[1].continueStart.eligible);
    const cleared = h.run("rxInvalidateAutoStart")(grid, {previousMatch: matched});
    assert.ok(cleared.length === 1 && cleared[0] === rps[1] && rps[1].inputs.started_on.value === "" && rps[0].inputs.started_on.value === "2026-12-25");
    // Review regressions: undated packing instruction conflicts (incl. stale course/target & group/excluded) and undo isolation.
    const rec2 = record([line(1, {rp_no: 1}), line(2, {rp_no: 2}), line(3, {rp_no: 3, one_pack: true}),
      line(4, {rp_no: 4, pack_exclusion: "moisture"}), line(5, {rp_no: 5, one_pack: true})]);
    rec2.prep_groups = [{group_no: 1, kind: "one_pack", timings: ["morning"], label: "朝包", positions: [5]}];
    const form2 = h.run("rxForm")(1, rec2, () => {});
    await settle();
    const g2 = form2.grid, rps2 = g2.rps();
    // Undated conflicting packing instructions (one_pack+separate, one_pack+one_pack) are excluded; disjoint timings and single undated one_pack stay eligible.
    g2.loadInstructions([
      pk([{scope: "rp", number: 1}], {timings: ["morning"], value: {method: "one_pack"}}),
      pk([{scope: "rp", number: 1}], {timings: ["morning"], value: {method: "separate"}}),
      pk([{scope: "rp", number: 2}], {timings: ["morning"], value: {method: "one_pack"}}),
      pk([{scope: "rp", number: 2}], {timings: ["evening"], value: {method: "separate"}}),
      pk([{scope: "rp", number: 3}], {timings: ["morning"], value: {method: "excluded"}}),
      pk([{scope: "rp", number: 4}], {value: {method: "one_pack"}}),
      pk([{scope: "rp", number: 5}], {timings: ["morning"], value: {method: "excluded"}}),
    ]);
    assert.deepEqual(reasons(g2), ["範囲衝突", "", "範囲衝突", "範囲衝突", "範囲衝突"]);
    // Entering started_on (stale="course") or changing dose (stale="target") must not erase undated packing conflicts.
    h.type(form2, "2026-12-25", rps2[0].inputs.started_on);
    h.type(form2, "2", g2.rowsOf(rps2[3])[0].inputs.amount);
    assert.deepEqual(reasons(g2), ["範囲衝突", "", "範囲衝突", "範囲衝突", "範囲衝突"]);
    // Group (one_pack morning) with evening excluded is non-conflicting; group kind mismatch is rejected by scopeBad.
    g2.loadInstructions([
      pk([{scope: "rp", number: 1}], {value: {method: "one_pack"}}),
      pk([{scope: "rp", number: 1}], {value: {method: "one_pack"}}),
      pk([{scope: "rp", number: 2}], {value: {method: "one_pack"}}),
      pk([{scope: "rp", number: 5}], {timings: ["evening"], value: {method: "excluded"}}),
    ]);
    assert.deepEqual([reasons(g2)[0], reasons(g2)[1], reasons(g2)[4]], ["範囲衝突", "", ""]);
    g2.loadInstructions([pk([{scope: "group", number: 1}], {value: {method: "separate"}})]);
    assert.equal(reasons(g2)[4], "用法・期間を再確認");
    // Prescription-wide undated one_pack: editing RP2 dose after bulk days still lets RP1 undo to 7 while preserving RP2.
    const prev3 = record([line(1, {rp_no: 1}), line(2, {rp_no: 2})]);
    prev3.instructions = [pk([{scope: "prescription"}], {value: {method: "one_pack"}})];
    h.answers["hc/pharmacy/prescriptions"] = {items: [prev3], previous: [prev3], more: false};
    const form3 = h.run("rxForm")(1, null, () => {});
    await settle();
    await form3.querySelector(".rx-do").onclick();
    const g3 = form3.grid, [u1, u2] = g3.rps(), [row1, row2] = g3.rows();
    assert.deepEqual(reasons(g3), ["", ""]);
    await setDays(h, form3, "14");
    assert.ok(u1.inputs.days.value === "14" && u2.inputs.days.value === "14");
    h.type(form3, "2", row2.inputs.amount);
    button(form3, "日数を戻す").click();
    assert.equal(u1.inputs.days.value, "7");
    assert.equal(u2.inputs.days.value, "14");
    assert.equal(row2.inputs.amount.value, "2");
    assert.match(content(g3.history.bar), /剤2は個別の変更を残しました/);
    // Also when snapshot has entry.stale === "" (bulk change 14 -> 7 matching _binding), editing RP2 dose still lets RP1 undo to 14.
    h.type(form3, "1", row2.inputs.amount);
    h.type(form3, "7", u1.inputs.days); h.type(form3, "7", u2.inputs.days);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    h.type(form3, "14", u1.inputs.days); h.type(form3, "14", u2.inputs.days);
    // Explicitly reselect both manually edited RPs. Neither may start checked, even at the same number.
    const editedDays = (from, to) => {
      button(form3, "日数だけ違う").click();
      assert.ok(dialog.open);
      const radios = dialog.querySelectorAll('[name="day_group"]');
      assert.deepEqual(radios.map(r => r.value), [from]);
      radios[0].checked = true;
      radios[0].listeners.change();
      const boxes = dialog.querySelector(".rx-day-rows").querySelectorAll("input");
      assert.deepEqual(boxes.map(b => b.checked), [false, false]);
      for (const box of boxes) {box.checked = true; box.listeners.change();}
      h.type(dialog, to, g3.bulkDays);
      const apply = button(dialog, "日数を反映");
      assert.ok(!apply.disabled);
      return apply;
    };
    await h.applyBatch(editedDays("14", "7"));
    h.type(form3, "2", row2.inputs.amount);
    button(form3, "日数を戻す").click();
    assert.equal(u1.inputs.days.value, "14");
    assert.equal(u2.inputs.days.value, "7");
    assert.equal(row2.inputs.amount.value, "2");
    // Editing the instruction itself after bulk days blocks undo on RP1 too; editing dose before apply still triggers stale check.
    h.type(form3, "7", u1.inputs.days); h.type(form3, "7", u2.inputs.days);
    h.type(form3, "1", row2.inputs.amount);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    await h.applyBatch(editedDays("7", "14"));
    g3.loadInstructions([pk([{scope: "prescription"}], {timings: ["morning"], value: {method: "one_pack"}})]);
    button(form3, "日数を戻す").click();
    assert.ok(u1.inputs.days.value === "14" && u2.inputs.days.value === "14");
    h.type(form3, "7", u1.inputs.days); h.type(form3, "7", u2.inputs.days);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    const applyEdited = editedDays("7", "14");
    h.type(form3, "2", row2.inputs.amount);
    applyEdited.click();
    assert.deepEqual([u1.inputs.days.value, u2.inputs.days.value], ["7", "7"]);
    assert.ok(!dialog.open && !g3.bulkDays && /対象不明の追加指示/.test(content(form3)));
    // Re-confirming (re-saving) the same instruction after bulk days also updates _binding and blocks undo on RP1.
    h.type(form3, "1", row2.inputs.amount);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    await h.applyBatch(editedDays("7", "14"));
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    button(form3, "日数を戻す").click();
    assert.ok(u1.inputs.days.value === "14" && u2.inputs.days.value === "14");
    // The unchanged source still uses the direct input. A dose change invalidates its proposal too.
    const direct = h.run("rxForm")(1, null, () => {});
    await settle();
    await direct.querySelector(".rx-do").onclick();
    button(direct, "日数だけ違う").click();
    h.type(direct, "2", direct.grid.rows()[1].inputs.amount);
    h.type(direct, "14", direct.grid.bulkDays);
    button(direct, "日数を反映").click();
    assert.equal(direct.grid.rps()[0].inputs.days.value, "7");
    assert.match(content(direct), /対象の薬や指示が変わりました/);
    button(direct, "一括入力をやめる").click();
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkDoDaysPermission() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h), grid = form.grid, before = values(grid);
    button(form, "日数だけ違う").click();
    h.type(form, "14", grid.bulkDays);
    h.model.meta.write_level = "read_only";
    button(form, "日数を反映").click();
    assert.equal(values(grid), before);
    assert.match(content(form), /処方の編集権限と受付/);
    assert.ok(grid.history.bar.hidden);
    button(form, "一括入力をやめる").click();
    button(form, "日数だけ違う").click();
    assert.ok(!grid.bulkDays);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

function batchDialogs(opened) {
  const show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  Element.prototype.showModal = function() {dialog = this; this.open = true; opened(this);};
  Element.prototype.close = function() {this.open = false; this.onclose?.();};
  return () => {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
  };
}

async function checkVoidedHistoryDraft() {
  let dialog;
  const h = rxWorkspaceHarness(), restore = batchDialogs(node => {dialog = node;});
  try {
    const source = {...record([line(1), line(2)]), voided_at: 1797900000, void_kind: "entry_error"};
    const saved = JSON.stringify(source);
    for (const void_kind of ["entry_error", "reissued", "duplicate", "other"]) {
      const draft = h.run("rxDraftFrom")({...source, void_kind}, () => assert.fail("no save"));
      await button(draft, "下書きを作る").onclick();
      await settle();
      const form = draft.querySelector("form"), {grid} = form, [row, peer] = grid.rows();
      const select = key => {
        row.inputs.drug_name.focus();
        h.press(form, "F10", {shiftKey: true});
        h.press(form, key);
      };
      select(" ");
      assert.equal(row.getAttribute("aria-selected"), "true", void_kind);
      select(" ");
      for (const key of ["g", "c", "i", "x"]) {
        if (key === "c") grid.toggleSelection(peer);
        select(key);
        const input = key === "i" ? grid.instructionInput : grid.prepInput;
        assert.ok(input, void_kind + key);
        assert.deepEqual(Array.from(input.rxTargets(), drug => drug.dataset.key),
          key === "c" ? [row.dataset.key, peer.dataset.key] : [row.dataset.key]);
        button(key === "i" ? grid.instructionPanel : grid.prepPanel, "やめる").click();
        if (key === "c") grid.toggleSelection(peer);
      }
      const {days, started_on} = grid.rps()[0].inputs;
      form.querySelector(".rx-page-find").click();
      button(dialog, "該当する剤の日数を変更").click();
      h.type(form, "14", grid.bulkDays);
      await h.applyBatch(button(form, "日数を反映"));
      assert.equal(days.value, "14");
      button(form, "日数を戻す").click();
      assert.equal(days.value, "7");
      form.querySelector(".rx-page-find").click();
      button(dialog, "開始日を変更").click();
      h.type(dialog, "2026-12-25", dialog.querySelector("input"));
      await h.applyBatch(button(dialog, "開始日を反映"));
      assert.equal(started_on.value, "2026-12-25");
      await grid.rps()[0].periodRead;
      button(form, "開始日を戻す").click();
      assert.equal(started_on.value, "");
      const selection = grid.readSelection();
      h.model.readOnly = true;
      assert.ok(!selection.current());
      grid.toggleSelection(row);
      assert.equal(grid.readSelection().selected.length, 0);
      h.model.readOnly = false;
    }
    assert.equal(JSON.stringify(source), saved);
    const copiedFrom = {id: 7, version: 3, patient: h.patient};
    for (const [record, options] of [[source, {}], [{...source, void_kind: "wrong_patient"}, {copiedFrom}],
      [{...source, void_kind: null}, {copiedFrom}], [{...source, void_kind: "unknown"}, {copiedFrom}],
      [source, {copiedFrom: {...copiedFrom, patient: {patient_id: 2}}}],
      [{...source, patient_id: 2}, {copiedFrom}], [{...source, version: 4}, {copiedFrom}],
      [{...source, prescription_id: 8}, {copiedFrom}], [source, {copiedFrom, receipt: {patient_id: 2}}]]) {
      const {grid} = h.run("rxForm")(1, record, () => assert.fail("no save"), options);
      assert.ok(!grid.readSelection().current());
      grid.toggleSelection(grid.rows()[0]);
      assert.equal(grid.readSelection().selected.length, 0);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

function readForm(h, lines) {
  const read = {read_id: "synthetic", source_kind: "rx", source_version: "07", date_basis: "issued", checks: [],
    record: {issued_on: "2026-12-20", institution: "合成医院", lines, rp_numbers: lines.map(item => item.rp_no),
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: []}};
  return h.run("rxForm")(1, read.record, () => {}, {origin: {kind: "read", label: "処方せんQR"}, read});
}

async function checkCalculatedEndDuringBatch() {
  let dialog;
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), restore = batchDialogs(node => {dialog = node;});
  try {
    const form = readForm(h, [line(1), line(2, {rp_no: 2})]), {grid} = form;
    const [first, second] = grid.rps();
    const days = () => [first.inputs.days.value, second.inputs.days.value];
    const open = async day => {
      h.type(form, "2026-12-" + day, second.inputs.started_on);
      form.querySelector(".rx-page-find").click();
      h.type(dialog, "合成錠1", dialog.querySelector("input"));
      button(dialog, "該当する剤の日数を変更").click();
      h.type(form, "14", grid.bulkDays);
      assert.match(content(form.querySelector(".rx-bulk-days")), /対象外1剤（絞り込み外）/);
      const view = grid.readSelection();
      assert.equal(second.inputs.ended_on.value, "");
      await second.periodRead;
      assert.equal(second.inputs.ended_on.value, "2026-12-" + (day + 6));
      assert.ok(!view.current(), "a calculated end still invalidates an ordinary selection snapshot");
    };
    const reject = reason => {
      button(form, "日数を反映").click();
      assert.deepEqual(days(), ["7", "7"]);
      assert.match(content(form), reason);
      button(form, "一括入力をやめる").click();
    };
    await settle();
    await open(23);
    await h.applyBatch(button(form, "日数を反映"));
    assert.deepEqual(days(), ["14", "7"]);
    assert.equal(second.inputs.ended_on.value, "2026-12-29");
    button(form, "日数を戻す").click();
    assert.deepEqual(days(), ["7", "7"]);
    await open(24);
    h.model.meta.write_level = "read_only";
    reject(/処方の編集権限と受付/);
    h.model.meta.write_level = "clinical_confirm";
    await open(25);
    grid.toggleSelection(grid.rows()[1]);
    reject(/対象の薬や指示が変わりました/);
    grid.toggleSelection(grid.rows()[1]);
    await open(22);
    h.type(form, "2026-12-28", second.inputs.ended_on);
    reject(/対象の薬や指示が変わりました/);
    assert.equal(second.inputs.ended_on.value, "2026-12-28", "the same end date entered by hand must be preserved");
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkCalculatedEndDuringStart() {
  let dialog;
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), restore = batchDialogs(node => {dialog = node;});
  try {
    const form = readForm(h, [line(1), line(2, {rp_no: 2})]), {grid} = form;
    const [first, second] = grid.rps();
    await settle();
    grid.toggleSelection(grid.rows()[0]);
    // The second Rp matches the search, but its individual start excludes it
    // from the start change. Day counts still follow their calculated ends.
    h.type(form, "2026-12-23", second.inputs.started_on);
    h.type(form, "2026-12-22", form.querySelector('[name="start_all"]'));
    const plans = field => h.run("rxBatchOperation")(grid, field, grid.readSelection(), "search");
    const days = plans("days"), starts = plans("started_on");
    assert.equal(days.targets.length, 2);
    assert.equal(starts.targets.length, 1);
    await Promise.all([first.periodRead, second.periodRead]);
    assert.ok(days.current() && !starts.current(), "the target start period changed");
    button(form, "開始日を戻す").click();
    assert.equal(first.inputs.started_on.value, "");
    const open = async (scope, inFinder) => {
      h.type(form, "2026-12-23", second.inputs.started_on);
      form.querySelector(".rx-page-find").click();
      h.type(dialog, scope === "search" ? "合成錠" : "合成錠1", dialog.querySelector("input"));
      const range = dialog.querySelector(".rx-batch-range");
      range.value = scope; range.listeners.change();
      assert.equal(second.inputs.ended_on.value, "");
      if (inFinder) await second.periodRead;
      button(dialog, "開始日を変更").click();
      assert.ok(button(dialog, "開始日を反映"), scope);
      h.type(dialog, "2026-12-25", dialog.querySelector("input"));
      if (!inFinder) await second.periodRead;
      assert.equal(second.inputs.ended_on.value, "2026-12-29");
    };
    for (const scope of ["page", "selected", "search"]) for (const inFinder of [true, false]) {
      await open(scope, inFinder);
      await h.applyBatch(button(dialog, "開始日を反映"));
      assert.equal(first.inputs.started_on.value, "2026-12-25");
      await first.periodRead;
      assert.equal(first.inputs.ended_on.value, "2026-12-31");
      button(form, "開始日を戻す").click();
      assert.equal(first.inputs.started_on.value, "");
      assert.equal(second.inputs.started_on.value, "2026-12-23");
      assert.equal(second.inputs.ended_on.value, "2026-12-29");
    }
    await open("selected", false);
    h.type(form, "2026-12-29", second.inputs.ended_on);
    button(dialog, "開始日を反映").click();
    assert.equal(first.inputs.started_on.value, "");
    assert.match(content(dialog), /対象の薬や指示が変わりました/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkRecalculatedInstructions() {
  let dialog;
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), restore = batchDialogs(node => {dialog = node;});
  try {
    for (const kind of ["mix", "instruction"]) {
      const form = readForm(h, [line(1), line(2), line(3), line(4)]), {grid} = form;
      const [first, second] = grid.rps();
      await settle();
      const recalculate = await rxBindSecondPeriod(h, form, kind);
      for (const row of grid.rowsOf(first)) grid.toggleSelection(row);
      for (const field of ["days", "started_on"]) for (const inFinder of [true, false]) {
        recalculate();
        form.querySelector(".rx-page-find").click();
        const range = dialog.querySelector(".rx-batch-range");
        range.value = "selected"; range.listeners.change();
        if (inFinder) await second.periodRead;
        const days = field === "days", label = days ? "日数" : "開始日", value = days ? "14" : "2026-12-25";
        button(dialog, days ? "該当する剤の日数を変更" : "開始日を変更").click();
        assert.ok(button(dialog, label + "を反映"), kind + label + "を開く");
        h.type(dialog, value, days ? grid.bulkDays : dialog.querySelector("input"));
        if (!inFinder) await second.periodRead;
        await h.applyBatch(button(dialog, label + "を反映"));
        assert.equal(first.inputs[field].value, value, kind + label);
        assert.equal(second.inputs.ended_on.value, "2026-12-29");
        await first.periodRead;
        button(form, label + "を戻す").click();
        assert.equal(first.inputs[field].value, days ? "7" : "");
      }
      if (kind === "instruction") {
        // Both Rps match the search. The second remains excluded, first for
        // review and then for its weekday schedule. Only the first may change.
        const days = () => h.run("rxBatchOperation")(grid, "days", grid.readSelection(), "search");
        recalculate();
        const weekdays = days();
        assert.equal(weekdays.plan[1].reason, "用法・期間を再確認");
        await second.periodRead;
        assert.equal(days().plan[1].reason, "曜日指定");
        assert.ok(weekdays.current());
        grid.instructions[0].value = {pattern: "daily"};
        recalculate();
        const daily = days();
        assert.equal(daily.targets.length, 1);
        await second.periodRead;
        assert.equal(days().targets.length, 2);
        assert.ok(!daily.current(), "do not add a newly eligible Rp to an open proposal");
      }
      recalculate();
      const selection = grid.readSelection(), periodRows = grid.rowsOf(first);
      assert.ok(selection.current({periodRows}));
      if (kind === "mix") {
        const row = grid.rows()[2], code = row.dataset.code;
        row.dataset.code = "690000009";
        assert.ok(!selection.current({periodRows}), "the product bound to the mixture changed");
        row.dataset.code = code;
        grid.prep.mixes[0].ratio_text = "2:1";
      } else grid.instructions[0].value.pattern = "cycle";
      assert.ok(!selection.current({periodRows}), "check the original value even while its warning hides it");
      await second.periodRead;
      assert.ok(!selection.current({periodRows}), "a calculated end cannot mask a changed ratio or instruction");
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkCancelledDays() {
  let dialog;
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), restore = batchDialogs(node => {dialog = node;});
  try {
    const form = readForm(h, [line(1)]);
    const {grid} = form, [rp] = grid.rps();
    const previews = () => h.posts.filter(([path, body]) => path.endsWith("prescription.preview") && !body.schedule_preview);
    const trials = () => h.posts.filter(([, body]) => body.schedule_preview);
    const open = () => {
      form.querySelector(".rx-page-find").click();
      const range = dialog.querySelector(".rx-batch-range");
      range.value = "selected"; range.listeners.change();
      button(dialog, "該当する剤の日数を変更").click();
      h.type(dialog, "14", grid.bulkDays);
    };
    await settle(); h.flush(); await settle();
    grid.toggleSelection(grid.rows()[0]);
    const initial = previews().length;
    open();
    dialog.close();
    h.flush(); await settle();
    assert.equal(previews().length, initial, "closing without a prescription edit needs no comparison");
    assert.equal(trials().length, 0);
    for (const [day, dismiss] of [[23, () => dialog.close()], [24, () => button(dialog, "一括入力をやめる").click()]]) {
      const before = previews().length, reads = trials().length;
      h.type(form, "2026-12-" + day, rp.inputs.started_on);
      open();
      await settle(); h.flush(); await settle();
      assert.equal(rp.inputs.ended_on.value, "2026-12-" + (day + 6));
      assert.equal(previews().length, before);
      assert.equal(trials().length, reads + 1);
      assert.equal(trials().at(-1)[1].values.lines[0].days, 7);
      assert.deepEqual(trials().at(-1)[1].schedule_preview.changes, [{position: 1, days: 14}]);
      dismiss();
      assert.equal(h.run("rxProblems")(form).length, 0);
      assert.match(form.querySelector(".rx-read-status").getAttribute("aria-label"), /^要入力0件/);
      assert.ok(form.querySelector(".rx-read-next").hidden);
      h.flush(); await settle();
      assert.equal(previews().length, before + 1);
      assert.match(content(form.querySelector(".rx-outlook")), /比べる前回の処方はありません/);
      const [sent] = previews().at(-1)[1].values.lines;
      assert.equal(sent.ended_on, rp.inputs.ended_on.value);
      assert.equal(sent.days, 7);
    }
    h.type(form, "", rp.inputs.days);
    h.press(form, "F8");
    assert.ok(document.activeElement === rp.inputs.days);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkBatchStartExclusions() {
  return withFinder(async (h, active) => {
    const injection = {rp_no: 2, form: "5", mix_no: 1, mixing: true, unit: "mL"};
    const source = record([line(1, {days: null}), line(2, injection), line(3, injection),
      line(4, {rp_no: 3}), line(5, {rp_no: 3}), line(6, {rp_no: 4, form: "2"}), line(7, {rp_no: 5, form: "5"})]);
    source.mixes = [{mix_no: 1, rp_no: 2, ratio_text: "", note: "合成注射混合"}];
    const volume = {amount: "1", unit: "mL", basis: "product", meaning: "preparation"};
    source.instructions = [
      {kind: "injection_mix", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "mix", number: 1}],
        value: {prep_mode: "dilute_add", container: "bag", bags: 1, components: [{line_no: 2, role: "active", withdraw_volume: volume}],
          diluent: {line_no: 3, name: source.lines[2].drug_name, mode: "added", volume}, total_volume: {...volume, amount: "2"}}},
      {kind: "narcotic_pca", status: "unknown", targets: [{scope: "line", number: 7}]},
    ];
    const stop = {position: 5, role: "continue", relation: "stop", evidence: "change_reason",
      confirmation: "confirmed", starts_on: "2026-12-20"};
    source.medication_changes = [stop];
    const form = h.run("rxForm")(1, source, () => assert.fail("no save")), {grid} = form;
    await settle();
    const rows = grid.rows(), date = "2026-12-25";
    const starts = () => Array.from(grid.rps(), rp => rp.inputs.started_on.value);
    const check = () => {
      assert.deepEqual(starts(), [date, "", "", "", ""]);
      assert.equal(grid.mixPlan().changes.size, 0);
      button(form, "開始日を戻す").click();
      assert.deepEqual(starts(), ["", "", "", "", ""]);
    };
    h.type(form, date, form.querySelector('[name="start_all"]'));
    form.querySelector(".rx-page-find").click();
    button(active(), "開始日を変更").click();
    h.type(active(), date, active().querySelector("input"));
    assert.ok(button(active(), "開始日を反映").disabled);
    assert.match(content(active()), /開始日は同じです/);
    active().close();
    check();
    for (const row of rows) grid.toggleSelection(row);
    rows[0].dataset.pageAway = "1";
    const open = () => {
      form.querySelector(".rx-page-find").click();
      const range = active().querySelector(".rx-batch-range");
      range.value = "page"; range.listeners.change();
      assert.ok(button(active(), "開始日を変更").disabled);
      range.value = "selected"; range.listeners.change();
      button(active(), "開始日を変更").click();
      assert.match(content(active()), /対象 1剤1薬.*対象外4剤.*注射.*変更理由のある訂正.*頓服/);
      h.type(active(), date, active().querySelector("input"));
    };
    open();
    source.medication_changes.push({...stop, position: 1});
    button(active(), "開始日を反映").click();
    assert.match(content(active()), /対象の薬や指示が変わりました/);
    assert.deepEqual(starts(), ["", "", "", "", ""]);
    active().close();
    source.medication_changes.pop();
    open();
    await h.applyBatch(button(active(), "開始日を反映"));
    check();
    h.type(form, date, grid.rps()[2].inputs.started_on);
    assert.deepEqual(starts(), ["", "", date, "", ""]);
  });
}

async function checkSelectedDayExclusions() {
  let dialog;
  const h = rxWorkspaceHarness(), restore = batchDialogs(node => {dialog = node;});
  try {
    const source = three();
    source.lines[2].days = 28;
    source.medication_changes = [{position: 3, role: "continue", relation: "stop", evidence: "change_reason",
      confirmation: "confirmed", starts_on: "2026-12-20"}];
    const form = h.run("rxForm")(1, source, () => assert.fail("no save")), {grid} = form;
    await settle();
    const [first, second, third] = grid.rps();
    for (const row of grid.rows()) grid.toggleSelection(row);
    const find = () => {
      form.querySelector(".rx-page-find").click();
      const range = dialog.querySelector(".rx-batch-range");
      range.value = "selected"; range.listeners.change();
      return button(dialog, "該当する剤の日数を変更");
    };
    const days = find();
    assert.ok(!days.disabled);
    assert.match(content(dialog), /2剤2薬.*対象外1剤.*変更理由のある訂正/);
    days.click();
    const radios = dialog.querySelectorAll('[name="day_group"]');
    assert.deepEqual(Array.from(radios, radio => radio.value), ["7"]);
    radios[0].checked = true; radios[0].listeners.change();
    for (const box of dialog.querySelector(".rx-day-rows").querySelectorAll("input")) {
      box.checked = true; box.listeners.change();
    }
    h.type(dialog, "14", grid.bulkDays);
    await h.applyBatch(button(dialog, "日数を反映"));
    const amounts = () => [first, second, third].map(rp => rp.inputs.days.value);
    assert.deepEqual(amounts(), ["14", "14", "28"]);
    h.type(form, "17", second.inputs.days);
    button(form, "日数を戻す").click();
    assert.deepEqual(amounts(), ["7", "17", "28"]);
    assert.match(content(grid.history.bar), /1剤の日数を戻しました。剤2は個別の変更を残しました/);
    assert.ok(find().disabled);
    assert.match(content(dialog), /変更できる剤の日数がそろっていません/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkSelectedBatches() {
  let dialog;
  const h = rxWorkspaceHarness(), restore = batchDialogs(node => {dialog = node;});
  try {
    const source = record([1, 2, 3, 4, 5, 6].map(i => line(i, {drug_name: (i === 3 ? "別名" : "対象") + i}))
      .concat(line(7, {rp_no: 4}), line(8, {rp_no: 5, form: "3"}), line(9, {rp_no: 6, form: "5"})));
    source.prep_groups = [{group_no: 1, kind: "crush", positions: [1, 2]}];
    source.instructions = [
      {kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 4}], value: {pattern: "weekdays", weekdays: ["mon"]}},
      {kind: "narcotic_pca", status: "unknown", targets: [{scope: "line", number: 9}]},
    ];
    const receipt = {patient_id: 1, receipt_id: 10, version: 2};
    const form = h.run("rxForm")(1, source, () => {}, {receipt}), {grid} = form;
    await settle();
    const rows = grid.rows(), [a, b, c, peer, d, e] = rows;
    for (const row of [a, b, c, d, e]) grid.toggleSelection(row);
    d.dataset.pageAway = e.dataset.pageAway = "1";
    d.amountRow.hidden = false;
    peer.inputs.drug_name.focus();
    const read = () => grid.readSelection(h.run("rxBatchMatches")(grid, [], "対象", false).shown);
    const numbers = list => Array.from(list, row => rows.indexOf(row) + 1);
    const assess = range => h.run("rxBatchOperation")(grid, "days", read(), range);
    const page = assess("page"), all = assess("selected");
    assert.deepEqual(numbers(page.candidates), [1, 2]);
    assert.deepEqual(numbers(all.candidates), [1, 2, 3, 5, 6]);
    assert.deepEqual(numbers(read().hidden), [3, 5, 6]);
    assert.ok(page.allowed && all.allowed && all.requiresReview);
    assert.deepEqual(Array.from(all.targets, item => item.rp.number), [1, 3]);
    assert.match(all.plan[1].reason, /同じ剤に対象外/);
    assert.deepEqual(numbers(read().targets("group", null, grid.prep.groups[0])), [1, 2]);
    assert.deepEqual(numbers(read().targets("group", null, {...grid.prep.groups[0]})), []);
    const stale = assess("page");
    receipt.version++;
    assert.ok(!stale.current());
    const beforeInstruction = assess("page");
    grid.instructions[0] = {...grid.instructions[0]};
    assert.ok(!beforeInstruction.current());
    const group = grid.prep.groups[0];
    const replaced = assess("page");
    grid.prep.groups[0] = {...group};
    assert.ok(!replaced.current());
    const changed = assess("page");
    grid.prep.groups[0].keys = [a.dataset.key, peer.dataset.key];
    assert.ok(!changed.current());
    grid.prep.groups[0] = group;
    const search = () => {
      form.querySelector(".rx-page-find").click();
      h.type(dialog, "対象", dialog.querySelector("input"));
      return dialog.querySelector(".rx-batch-range");
    };
    const choose = range => {
      const field = dialog.querySelector(".rx-batch-range");
      field.value = range; field.listeners.change();
    };
    const days = () => button(dialog, "該当する剤の日数を変更");
    const initial = values(grid);
    const range = search();
    assert.match(content(dialog), /このページで選択 2薬.*全選択 5薬（表示外3薬）/);
    assert.ok(days().disabled);
    choose("page");
    assert.ok(!days().disabled);
    h.type(dialog, "", dialog.querySelector("input"));
    assert.ok(days().disabled && !range.value, "clearing the query must not silently extend the chosen scope");
    h.type(dialog, "対象", dialog.querySelector("input"));
    choose("page");
    b.dataset.pageAway = "1"; delete d.dataset.pageAway;
    days().click();
    assert.ok(dialog.open && !grid.bulkDays);
    assert.match(content(dialog), /選び直してください/);
    delete b.dataset.pageAway; d.dataset.pageAway = "1";
    dialog.close();
    const openDays = scope => {
      search(); choose(scope); days().click();
      assert.ok(dialog.open && dialog.contains(grid.bulkDays));
      assert.ok(button(dialog, "日数を反映").disabled);
      h.type(dialog, "14", grid.bulkDays);
      assert.ok(!button(dialog, "日数を反映").disabled);
      assert.match(content(dialog), /7日 → 14日/);
    };
    openDays("page");
    dialog.close();
    assert.ok(!grid.bulkDays && values(grid) === initial);
    for (const change of [
      () => {b.dataset.pageAway = "1"; delete d.dataset.pageAway;},
      () => {grid.toggleSelection(c); grid.toggleSelection(peer);},
      () => {h.model.readOnly = true;},
    ]) {
      openDays("page");
      change();
      button(dialog, "日数を反映").click();
      assert.equal(values(grid), initial);
      h.model.readOnly = false;
      button(dialog, "一括入力をやめる").click();
      delete b.dataset.pageAway; d.dataset.pageAway = "1";
      if (peer.dataset.selected === "1") {grid.toggleSelection(peer); grid.toggleSelection(c);}
    }
    openDays("page");
    await h.applyBatch(button(dialog, "日数を反映"));
    assert.deepEqual(Array.from(grid.collect().lines.slice(0, 6), drug => drug.days), [14, 14, 7, 7, 7, 7]);
    h.model.meta.write_level = "read_only";
    button(form, "日数を戻す").click();
    assert.deepEqual(Array.from(grid.collect().lines.slice(0, 6), drug => drug.days), [14, 14, 7, 7, 7, 7]);
    h.model.meta.write_level = "clinical_confirm";
    button(form, "日数を戻す").click();
    assert.equal(values(grid), initial);
    search(); choose("page");
    button(dialog, "開始日を変更").click();
    h.type(dialog, "2026-12-25", dialog.querySelector("input"));
    grid.toggleSelection(a); grid.toggleSelection(peer);
    button(dialog, "開始日を反映").click();
    assert.ok(dialog.open && values(grid) === initial);
    dialog.close();
    grid.toggleSelection(peer); grid.toggleSelection(a);
    openDays("selected");
    await h.applyBatch(button(dialog, "日数を反映"));
    assert.deepEqual(Array.from(grid.collect().lines.slice(0, 6), drug => drug.days), [14, 14, 7, 7, 14, 14]);
    button(form, "日数を戻す").click();
    for (const row of rows.slice(6)) grid.toggleSelection(row);
    const rules = assess("selected");
    assert.deepEqual(Array.from(rules.plan.slice(3), item => item.reason), ["曜日指定", "外用", "注射"]);
    assert.equal(grid.instructions[1].kind, "narcotic_pca");
    grid.openInstruction("schedule", rows[6]);
    for (const field of ["days", "started_on"]) {
      const pending = h.run("rxBatchOperation")(grid, field, read(), "selected");
      assert.ok(!pending.allowed && !pending.targets.length);
      assert.match(pending.reason, /未反映の追加指示/);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {restore(); h.restore();}
}

async function checkRenumberedUndo() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid;
    const [first, second, third] = grid.rps();
    grid.loadInstructions([pk([{scope: "line", number: 1}]), pk([{scope: "rp", number: 2}])]);
    await setDays(h, form);
    grid.removeRow(grid.rows()[0]);
    button(form, "日数を戻す").click();
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7]);
    assert.ok(grid.history.bar.hidden, "a deleted RP must not be reported under a reused number");
    grid.undo();
    assert.equal(first.inputs.days.value, "14");
    grid.loadInstructions([]);
    h.type(form, "2026-12-23", form.querySelector('[name="start_all"]'));
    await settle();
    grid.removeRow(grid.rows()[0]);
    h.type(form, "2026-12-24", third.inputs.started_on);
    button(form, "開始日を戻す").click();
    assert.equal(second.inputs.started_on.value, "");
    assert.equal(third.inputs.started_on.value, "2026-12-24");
    assert.match(content(grid.history.bar), /剤2は個別の変更を残しました/);
  } finally {h.restore();}
}

async function checkRemainingPackMember() {
  const h = rxWorkspaceHarness();
  try {
    const old = three();
    old.prep_groups = [morningPack(1, 1, 2)];
    const form = await copy(h, old), grid = form.grid;
    grid.loadInstructions([excluded(2)]);
    grid.removeRow(grid.rows()[0]);
    assert.deepEqual([...grid.collect().prep_groups[0].positions], [1]);
    assert.equal(h.run("rxBatchPlan")(grid, "days")[0].reason, "範囲衝突");
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14]);
    grid.undo();
    assert.deepEqual([...grid.collect().prep_groups[0].positions], [1, 2]);
  } finally {h.restore();}
}

async function checkLostPackTarget() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid;
    grid.loadInstructions([pk([{scope: "line", number: 1}])]);
    grid.removeRow(grid.rows()[0]);
    button(form, "日数だけ違う").click();
    assert.ok(!grid.bulkDays && document.activeElement === grid.instructionTarget(1));
    assert.match(content(form), /対象を特定できない追加指示/);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7]);
    grid.undo();
    grid.loadInstructions([pk([{scope: "line", number: 1}, {scope: "line", number: 2}])]);
    grid.removeRow(grid.rows()[0]);
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.equal(plan.blocked, null);
    assert.deepEqual(Array.from(plan, p => p.reason), ["対象不明の追加指示", ""]);
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14]);
  } finally {h.restore();}
}

async function checkPackDestination() {
  const h = rxWorkspaceHarness();
  try {
    const old = three();
    old.prep_groups = [1, 2, 3].map(n => morningPack(n, n));
    const form = await copy(h, old), grid = form.grid;
    grid.loadInstructions([excluded(2)]);
    grid.removeRow(grid.rows()[0]);
    const [blocked] = h.run("rxBatchPlan")(grid, "days");
    assert.equal(blocked.source, "一包化2");
    assert.ok(blocked.fix() === grid.prepTarget("prep_groups", 1));
    assert.ok(blocked.fix().prepItem === grid.prep.groups[1]);
    grid.undo();
    assert.ok(blocked.fix() === grid.prepTarget("prep_groups", 2));
  } finally {h.restore();}
}

async function checkProcessingConflicts() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid;
    const rules = [processing("line", 1), processing("rp", 1), processing("line", 2), processing("rp", 2, "divide"),
      processing("line", 3), processing("rp", 3, "crush", ["evening"])];
    grid.loadInstructions(rules);
    const reasons = () => Array.from(h.run("rxBatchPlan")(grid, "days"), p => p.reason);
    assert.deepEqual(reasons(), ["範囲衝突", "", ""]);
    h.type(form, "2026-12-23", grid.rps()[0].inputs.started_on);
    assert.deepEqual(reasons(), ["範囲衝突", "", ""]);
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14, 14]);
    grid.loadInstructions([{...rules[0], ends_on: "2026-12-24"}, {...rules[1], starts_on: "2026-12-25"}]);
    assert.equal(reasons()[0], "期間指定の追加指示");
    grid.loadInstructions([{...rules[0], ends_on: "2026-12-25"}, {...rules[1], starts_on: "2026-12-25"}]);
    assert.equal(reasons()[0], "範囲衝突");
  } finally {h.restore();}
}

async function checkRowUndoAfterDelete() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, record([line(1), line(2, {rp_no: 2}), line(3)])), grid = form.grid;
    const [first, a, b] = grid.rows(), original = grid.rpOf(a);
    grid.loadInstructions([pk([{scope: "line", number: 3}])]);
    grid.split(b);
    grid.removeRow(first);
    assert.equal(grid.rps().length, 2);
    button(form, "行の操作を戻す").click();
    assert.equal(grid.rps().length, 1);
    assert.ok(grid.rpOf(a) === original && grid.rpOf(b) === original && !grid.table.contains(first));
    assert.equal(grid.collectInstructions()[0].targets[0].number, 2);
    grid.split(b);
    grid.loadInstructions([pk([{scope: "line", number: 1}])]);
    button(form, "行の操作を戻す").click();
    assert.equal(grid.rps().length, 2);
    assert.match(content(grid.history.bar), /戻せません/);
  } finally {h.restore();}
}

async function checkRpOrderOnUndo() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, record([1, 2, 3, 4].map(i => line(i, {rp_no: i})))), grid = form.grid;
    const rows = grid.rows(), rps = grid.rps(), before = values(grid);
    const check = expected => {
      assert.deepEqual(Array.from(grid.rps(), rp => rps.indexOf(rp) + 1), expected);
      assert.deepEqual(Array.from(grid.rows(), row => rows.indexOf(row) + 1), expected);
      assert.deepEqual(Array.from(grid.collect().lines, l => l.rp_no), expected.map((_, i) => i + 1));
    };
    const undo = () => button(form, "行の操作を戻す").click();
    const restore = () => button(form, "元に戻す").click();
    const removeThenUndo = (source, removed) => {
      grid.removeRow(rows[removed - 1]);
      undo();
      check([1, 2, 3, 4].filter(i => i !== removed));
      assert.ok(document.activeElement === rows[source - 1].inputs.drug_name);
      restore();
      check([1, 2, 3, 4]);
      assert.equal(values(grid), before);
    };
    for (const [source, removed] of [[3, 1], [4, 1], [3, 4]]) {
      assert.ok(grid.joinPrevious(rps[source - 1]));
      removeThenUndo(source, removed);
    }
    for (const [source, removed, target] of [[3, 2, rps[0]], [1, 2, rps[2]], [2, 1, null]]) {
      grid.moveRow(rows[source - 1], target);
      removeThenUndo(source, removed);
    }
    // A removal can also be undone before the later join.
    for (const removed of [1, 4]) {
      grid.removeRow(rows[removed - 1]);
      assert.ok(grid.joinPrevious(rps[2]));
      restore();
      undo();
      check([1, 2, 3, 4]);
      assert.equal(values(grid), before);
    }
  } finally {h.restore();}
}

async function checkStartUndoAfterCancel() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid, start = form.querySelector('[name="start_all"]');
    const starts = () => Array.from(grid.rps(), rp => rp.inputs.started_on.value);
    for (const kind of ["instruction", "prep"]) {
      if (kind === "instruction") grid.openInstruction("schedule", grid.rows()[0]);
      else grid.openPrep("group", grid.rows()[0]);
      button(form, "受付・処方元").click();
      h.type(form, "2026-12-23", start);
      await settle();
      button(form, "開始日を戻す").click();
      assert.match(content(grid.history.bar), /閉じてから/);
      assert.deepEqual(starts(), Array(3).fill("2026-12-23"));
      button(form, "処方内容").click();
      button(kind === "instruction" ? grid.instructionPanel : grid.prepPanel, "やめる").click();
      button(form, "受付・処方元").click();
      button(form, "開始日を戻す").click();
      assert.deepEqual(starts(), ["", "", ""]);
      assert.equal(start.value, "");
      button(form, "処方内容").click();
    }
  } finally {h.restore();}
}

async function checkPackingScopes() {
  const h = rxWorkspaceHarness();
  try {
    const old = record([1, 2, 3, 4, 5].map(i => line(i, {rp_no: i, one_pack: true})));
    old.prep_groups = [morningPack(1, 1, 2, 3, 4, 5), {...morningPack(2, 2), kind: "separate"},
      morningPack(3, 3), {...morningPack(4, 4), kind: "separate", timings: ["evening"]}];
    const form = await copy(h, old), grid = form.grid;
    const separate = (number, time) => pk([{scope: "line", number}], {timings: [time], value: {method: "separate"}});
    grid.loadInstructions([separate(1, "morning"), separate(5, "evening")]);
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, p => p.reason), ["範囲衝突", "範囲衝突", "範囲衝突", "", ""]);
    assert.ok(plan[0].fix().prepItem === grid.prep.groups[0]);
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7, 7, 14, 14]);
    grid.loadInstructions([pk([{scope: "group", number: 1}])]);
    assert.equal(h.run("rxBatchPlan")(grid, "days")[3].reason, "", "a group instruction follows its group's timings");
  } finally {h.restore();}
}

async function checkBlankPackMember() {
  const h = rxWorkspaceHarness();
  try {
    const old = three();
    old.prep_groups = [morningPack(1, 1, 2)];
    const form = await copy(h, old), grid = form.grid;
    const name = grid.rows()[0].inputs.drug_name, original = name.value;
    grid.loadInstructions([excluded(2)]);
    h.type(form, "", name);
    assert.deepEqual([...grid.collect().prep_groups[0].positions], [1]);
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, p => p.reason), ["薬剤名なし", "範囲衝突", ""]);
    assert.ok(plan[1].fix().prepItem === grid.prep.groups[0]);
    // The instruction picker still requires the whole group to be identifiable.
    grid.openInstruction("packing", grid.rows()[1]);
    assert.match(content(grid.instructionPanel), /組の構成を確認/);
    button(grid.instructionPanel, "やめる").click();
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14]);
    h.type(form, original, name);
    assert.deepEqual([...grid.collect().prep_groups[0].positions], [1, 2]);
    assert.equal(h.run("rxBatchPlan")(grid, "days")[1].reason, "範囲衝突");
    for (const scope of ["line", "rp"]) {
      grid.loadInstructions([pk([{scope, number: 1}])]);
      h.type(form, "", name);
      assert.ok(h.run("rxBatchPlan")(grid, "days").blocked, "a blank row cannot identify the only target");
      h.type(form, original, name);
      assert.equal(h.run("rxBatchPlan")(grid, "days").blocked, null);
    }
  } finally {h.restore();}
}

async function checkProcessingTargets() {
  const h = rxWorkspaceHarness();
  try {
    const old = record([line(1), line(2, {rp_no: 2}), ...[3, 4].map(i => line(i, {rp_no: 3, mixing: true, mix_no: 1}))]);
    old.prep_groups = [morningPack(1, 1), {...morningPack(2, 2), kind: "crush"}];
    old.mixes = [{mix_no: 1, rp_no: 3, ratio_text: "1:1"}];
    const form = await copy(h, old), grid = form.grid;
    grid.loadInstructions([processing("group", 1), processing("group", 2), processing("mix", 1)]);
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, p => p.reason), ["用法・期間を再確認", "", "用法・期間を再確認"]);
    assert.ok(plan[0].fix() === grid.instructionTarget(1) && plan[2].fix() === grid.instructionTarget(3));
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14, 7, 7]);
  } finally {h.restore();}
}

function alternatePaper(lines = three().lines) {
  return {read_id: "synthetic", source_kind: "rx", source_version: "11", date_basis: "issued",
    checks: [{kind: "instruction", rp: 1, read: "隔日"}],
    record: {issued_on: "2026-12-20", institution: "合成医院", lines, direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM},
      instruction_drafts: [
        {kind: "schedule", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "rp", number: 1}], value: {pattern: "every_other_day"}},
      ]}};
}

async function withPaperBatch(paper, check) {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    const form = h.run("rxForm")(1, paper.record, () => {}, {origin: {kind: "read", label: "処方せんQR"}, read: paper});
    await settle();
    const begin = () => {
      form.querySelector(".rx-page-find").click();
      button(dialog, "該当する剤の日数を変更").click();
      h.type(form, "14", form.grid.bulkDays);
    };
    await check(h, form, begin, () => dialog);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    h.restore();
  }
}

async function checkPaperSchedules() {
  const paper = alternatePaper();
  paper.checks.push({kind: "instruction_unresolved", instruction_kind: "schedule", scope: "rp", rp: 2, reason: "titration_steps_missing"});
  paper.record.instruction_drafts.push({kind: "schedule", status: "unknown", origin: {kind: "manual"}, targets: [{scope: "rp", number: 2}]});
  const original = JSON.stringify(paper);
  await withPaperBatch(paper, async (h, form, begin, dialog) => {
    const grid = form.grid, plan = () => h.run("rxBatchPlan")(grid, "days");
    const before = values(grid);
    begin();
    await h.applyBatch(button(form, "日数を反映"));
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7, 14]);
    assert.equal(grid.collectInstructions().length, 0);
    assert.equal(JSON.stringify(paper), original);
    button(form, "日数を戻す").click();
    assert.equal(values(grid), before);
    const [first, second] = plan();
    assert.equal(first.reason, "隔日");
    assert.match(second.reason, /漸減/);
    assert.ok(first.fix() === first.rp.inputs.usage && second.fix() === second.rp.inputs.usage);
    assert.ok(h.run("rxBatchPlan")(grid, "started_on").every(item => !item.reason));
    const assessment = h.run("rxBatchCourseAssessment")(grid, {previousMatch: () => true});
    assert.deepEqual(Array.from(assessment.items, item => item.continueStart.eligible), [false, false, true]);
    begin();
    button(form, "1剤1薬の内訳").click();
    assert.match(content(dialog()), /隔日.*原本/);
    button(dialog(), "用法を確認").click();
    assert.ok(document.activeElement === first.rp.inputs.usage);
    // A different timing with unchanged target and reason must invalidate the open plan.
    paper.record.instruction_drafts[0].timings = ["morning"];
    button(form, "日数を反映").click();
    assert.match(content(form), /対象の薬や指示が変わりました/);
    assert.equal(values(grid), before);
    button(form, "一括入力をやめる").click();
    const [a, b] = grid.rows();
    grid.moveRow(a, null);
    assert.deepEqual(Array.from(plan(), p => p.reason), [second.reason, "", "隔日"]);
    grid.removeRow(b);
    assert.ok(plan().blocked, "a lost paper target must not move to the renumbered RP");
    form.querySelector(".rx-page-find").click();
    button(dialog(), "該当する剤の日数を変更").click();
    assert.ok(!grid.bulkDays && /原本の日程.*一括変更を見送り/.test(content(form)));
    grid.undo();
    assert.equal(plan().blocked, null);
    const book = {...paper, source_kind: "techo", date_basis: "dispensed"};
    const other = h.run("rxForm")(1, book.record, () => {}, {read: book});
    assert.ok(h.run("rxBatchPlan")(other.grid, "days").every(p => !p.reason));
  });
}

function addPendingDrug(paper) {
  paper.record.lines.splice(1, 0, rxElectronicLine("", {rp_no: 1, drug_code: "", code_system: ""}));
  paper.checks.push({kind: "drug", line: 2, read: "合成未確定錠"});
}

async function choosePendingDrug(h, grid, pending) {
  h.answers["hc/pharmacy/drug-search"] = {status: "active", items: [{code: "690000009", code_system: "mhlw_medicine",
    name: "合成未確定錠", form_code: "1", unit: "錠", selection_digest: "e".repeat(64)}]};
  h.type(grid.table, "合成未確定", pending.inputs.drug_name);
  await pending.reselectDrug();
  pending.querySelector(".rx-choices").firstChild.onclick();
  assert.equal(pending.inputs.drug_name.value, "合成未確定錠");
  h.type(grid.table, "1", pending.inputs.potency);
}

async function checkHiddenPendingDrug() {
  const paper = alternatePaper([line(1)]);
  paper.checks = [];
  paper.record.instruction_drafts = [];
  addPendingDrug(paper);
  const original = JSON.stringify(paper);
  await withPaperBatch(paper, async (h, form, begin, dialog) => {
    const grid = form.grid, [first, pending] = grid.rows();
    form.querySelector(".rx-page-find").click();
    h.type(dialog(), first.inputs.drug_name.value, dialog().querySelector("input"));
    assert.match(content(dialog()), /この剤で非表示1薬/);
    button(dialog(), "該当する剤の日数を変更").click();
    assert.ok(!grid.bulkDays);
    assert.match(content(form), /同じ剤に非表示の薬あり/);
    await choosePendingDrug(h, grid, pending);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7]);
    assert.equal(JSON.stringify(paper), original);
    begin();
    await h.applyBatch(button(form, "日数を反映"));
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [14, 14]);
  });
}

async function checkMovedPaperDrug() {
  const paper = alternatePaper();
  addPendingDrug(paper);
  const original = JSON.stringify(paper);
  await withPaperBatch(paper, async (h, form, begin) => {
    const grid = form.grid, pending = grid.rows()[1], [, target, independent] = grid.rps();
    grid.moveRow(pending, target);
    grid.appendDrug(independent);
    assert.match(content(target), /読取 隔日/);
    begin();
    await h.applyBatch(button(form, "日数を反映"));
    const days = () => Array.from(grid.rps(), rp => rp.inputs.days.value);
    assert.deepEqual(days(), ["7", "7", "14"]);
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, item => item.reason), ["隔日", "隔日", ""]);
    assert.equal(h.run("rxBatchSummary")(plan).count, "1剤1薬");
    assert.ok(plan[1].fix() === target.inputs.usage);
    assert.deepEqual(Array.from(h.run("rxBatchCourseAssessment")(grid, {previousMatch: () => true}).items,
      item => item.continueStart.eligible), [false, false, true]);
    await choosePendingDrug(h, grid, pending);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7, 7, 14]);
    assert.equal(grid.collectInstructions().length, 0);
    assert.equal(JSON.stringify(paper), original);
    button(form, "日数を戻す").click();
    assert.deepEqual(days(), ["7", "7", "7"]);
  });
}

async function checkLostPaperTargetUndo() {
  for (const field of ["days", "started_on"]) {
    await withPaperBatch(alternatePaper(), async (h, form, begin) => {
      const grid = form.grid, values = () => Array.from(grid.rps(), rp => rp.inputs[field].value);
      const isDays = field === "days", start = form.querySelector('[name="start_all"]');
      if (isDays) {
        begin();
        await h.applyBatch(button(form, "日数を反映"));
      } else {
        h.type(form, "2026-12-23", start);
        await settle();
      }
      grid.removeRow(grid.rows()[0]);
      assert.ok(h.run("rxBatchPlan")(grid, "days").blocked?.paper);
      assert.deepEqual(values(), Array(2).fill(isDays ? "14" : "2026-12-23"));
      button(form, isDays ? "日数を戻す" : "開始日を戻す").click();
      assert.deepEqual(values(), Array(2).fill(isDays ? "7" : ""));
      assert.ok(grid.history.bar.hidden);
      assert.equal(start.value, "");
      assert.ok(h.run("rxBatchPlan")(grid, "days").blocked?.paper);
    });
  }
}

async function checkSpareRowScopes() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid, [rp] = grid.rps();
    const target = {scope: "rp", number: 1};
    const plan = scope => h.run("rxBatchPlan")(grid, "days", scope);
    grid.loadInstructions([pk([{scope: "prescription"}])]);
    const rows = new Set(grid.rows()), submitted = () => JSON.stringify([grid.collect(), grid.collectInstructions()]);
    const before = submitted();
    grid.appendDrug(rp);
    assert.equal(submitted(), before);
    assert.doesNotMatch(content(grid.instructionTarget(1)), /対象を再確認/);
    assert.deepEqual([...plan().facts.model.instructions[0].positions], [1, 3, 4]);
    assert.deepEqual(Array.from(plan(), p => p.reason), ["", "", ""]);
    assert.equal(h.run("rxBatchSummary")(plan(rows)).count, "3剤3薬");
    grid.loadInstructions([pk([target])]);
    assert.deepEqual(Array.from(plan(), p => p.reason), ["", "", ""]);
    const spare = grid.rowsOf(rp)[1], rowsBefore = grid.rows();
    assert.ok(grid.displayRx().rows.includes(spare));
    assert.deepEqual([...plan().facts.model.instructions[0].positions], [1]);
    assert.doesNotMatch(content(grid.instructionTarget(1)), /対象を再確認/);
    const stale = h.run("rxBatchStale")(grid, "days", plan(rows), rows);
    h.type(form, "1", spare.inputs.amount);
    assert.deepEqual(Array.from(plan(rows), p => p.reason), ["同じ剤に非表示の薬あり", "", ""]);
    assert.ok(stale());
    h.type(form, "", spare.inputs.amount);
    assert.equal(h.run("rxBatchSummary")(plan(rows)).count, "3剤3薬");
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [14, 14, 14]);
    button(form, "日数を戻す").click();
    assert.ok(grid.rows().every((row, i) => row === rowsBefore[i]));
    grid.loadInstructions([{kind: "schedule", status: "confirmed", targets: [target], value: {pattern: "weekdays", weekdays: ["mon"]}}]);
    assert.deepEqual(Array.from(plan(), p => p.reason), ["曜日指定", "", ""]);
    h.type(grid.table, "", grid.rows()[0].inputs.drug_name);
    assert.ok(plan().blocked, "a spare row cannot stand in for the last named target");
    assert.match(content(grid.instructionTarget(1)), /対象を再確認/);
  } finally {h.restore();}
}

function addPrepGroup(grid, kind, members, time = "morning") {
  const panel = grid.prepPanel;
  grid.openPrep("group", grid.rows()[members[0] - 1]);
  panel.querySelector('[name="prep_kind"]').value = kind;
  panel.querySelectorAll('[name="prep_member"]').forEach((box, i) => {box.checked = members.includes(i + 1);});
  if (time) panel.querySelectorAll('[name="prep_timing"]').find(box => box.value === time).checked = true;
  button(panel, "入力に反映").click();
  assert.ok(panel.hidden);
}

async function checkCopiedPackingConflict() {
  const h = rxWorkspaceHarness();
  try {
    const old = three();
    old.instructions = [1, 2].map(number => pk([{scope: "line", number}],
      {timings: [number === 1 ? "morning" : "evening"], value: {method: "separate"}}));
    const form = await copy(h, old), grid = form.grid;
    assert.ok(grid.instructions.every(item => item._needsReconfirm));
    addPrepGroup(grid, "one_pack", [1, 2, 3]);
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, p => p.reason), ["範囲衝突", "", ""]);
    assert.ok(plan[0].fix().prepItem === grid.prep.groups[0]);
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14, 14]);
    assert.ok(grid.instructions.every(item => item._needsReconfirm));
  } finally {h.restore();}
}

async function checkUntimedPackingConflict(time = null, entry = null) {
  for (const method of ["separate", "one_pack"]) {
    const h = rxWorkspaceHarness();
    try {
      const old = three();
      if (entry) old.lines[0] = line(1, {entry});
      else if (time) old.lines[0].timings = [time];
      old.instructions = [pk([{scope: "line", number: 1}], {value: {method}})];
      const form = await copy(h, old), grid = form.grid;
      addPrepGroup(grid, method === "separate" ? "one_pack" : "separate", [1, 2], time);
      const registered = () => JSON.stringify([grid.collectInstructions(), grid.collect().prep_groups]);
      const reasons = () => Array.from(h.run("rxBatchPlan")(grid, "days"), p => p.reason);
      const before = registered();
      assert.ok(grid.instructions[0]._needsReconfirm);
      if (entry) assert.equal(h.run("rxDoseProjection")(grid.displayRx()).rows[0].reason, "時点の記録なし");
      assert.deepEqual(reasons(), ["範囲衝突", "", ""]);
      const course = h.run("rxBatchCourseAssessment")(grid, {previousMatch: () => true});
      assert.deepEqual(Array.from(course.items, item => item.continueStart.eligible), [false, true, true]);
      await setDays(h, form);
      assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14, 14]);
      button(form, "日数を戻す").click();
      assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 7, 7]);
      grid.instructionTarget(1).click();
      const status = grid.instructionPanel.querySelector('[name="ix_status"]');
      status.value = "confirmed";
      status.onchange();
      button(grid.instructionPanel, "指示を反映").click();
      assert.equal(grid.instructions[0]._needsReconfirm, false);
      assert.equal(registered(), before);
      assert.deepEqual(reasons(), ["範囲衝突", "", ""]);
      if (time) {
        const row = h.run("rxDoseProjection")(grid.displayRx()).rows[0];
        assert.ok(h.run("rxDoseMarks")(row, time).includes("包装の範囲を確認"));
      }
    } finally {h.restore();}
  }
}

async function checkPackingAtDoseTime() {
  await checkUntimedPackingConflict("morning");
}

async function checkPackingWithoutDoseTime() {
  await checkUntimedPackingConflict("morning", {code: "0X0XXXXXXXXX0000", name: "合成の原文 夕食後"});
}

async function checkPackingTimeScopes() {
  const h = rxWorkspaceHarness();
  try {
    const old = three();
    old.direction_masters = {[RX_TEST_AM.code]: {...RX_TEST_AM, timings: ["morning"]}};
    old.prep_groups = [morningPack(1, 1), {...morningPack(2, 2), timings: ["evening"]}];
    const form = await copy(h, old), grid = form.grid;
    const reasons = () => Array.from(h.run("rxBatchPlan")(grid, "days"), p => p.reason);
    for (const mode of ["create", "copy"]) {
      for (const scope of ["line", "rp", "prescription"]) {
        const targets = scope === "prescription" ? [{scope}] : [1, 2].map(number => ({scope, number}));
        grid.loadInstructions([pk(targets, {value: {method: "separate"}})], {mode});
        assert.deepEqual(reasons(), ["範囲衝突", "", ""], mode + " " + scope);
      }
    }
    grid.loadInstructions([pk([{scope: "group", number: 1}, {scope: "group", number: 2}])], {mode: "copy"});
    addPrepGroup(grid, "separate", [2, 3], "morning");
    assert.deepEqual(reasons(), ["", "", ""], "the morning group on drug 1 must not extend the instruction on drug 2");
  } finally {h.restore();}
}

async function checkCrushGroupConflict() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid;
    addPrepGroup(grid, "crush", [1, 2]);
    addPrepGroup(grid, "crush", [1, 3]);
    addPrepGroup(grid, "crush", [2, 3], "evening");
    const plan = h.run("rxBatchPlan")(grid, "days");
    assert.deepEqual(Array.from(plan, p => p.reason), ["範囲衝突", "", ""]);
    assert.ok(plan[0].fix().prepItem === grid.prep.groups[0]);
    await setDays(h, form);
    assert.deepEqual(Array.from(grid.collect().lines, l => l.days), [7, 14, 14]);
  } finally {h.restore();}
}

async function checkChangedPrepDetails() {
  const h = rxWorkspaceHarness();
  try {
    const old = record([line(1, {one_pack: true}), ...[2, 3].map(i => line(i, {rp_no: 2, mixing: true, mix_no: 1}))]);
    old.prep_groups = [{...morningPack(1, 1), label: "合成包"}];
    old.mixes = [{mix_no: 1, rp_no: 2, ratio_text: "1:1"}];
    const form = await copy(h, old), grid = form.grid;
    grid.loadInstructions([excluded(1)]);
    for (const [section, field] of [["prep_groups", "label"], ["prep_groups", "note"], ["mixes", "note"]]) {
      button(form, "日数だけ違う").click();
      h.type(form, "14", grid.bulkDays);
      grid.prepTarget(section, 1).click();
      h.type(form, "訂正した指示", grid.prepPanel.querySelector('[name="prep_' + field + '"]'));
      button(grid.prepPanel, "入力に反映").click();
      button(form, "1剤2薬の内訳").click();
      assert.match(content(form), /対象の薬や指示が変わりました/);
      assert.ok(document.activeElement === grid.bulkDays);
      button(form, "日数を反映").click();
      assert.match(content(form), /対象の薬や指示が変わりました/);
      assert.equal(grid.rps()[1].inputs.days.value, "7");
      button(form, "一括入力をやめる").click();
    }
    await setDays(h, form);
    assert.equal(grid.rps()[1].inputs.days.value, "14");
  } finally {h.restore();}
}

// A medicine awaiting its name is part of its rp in the finder too; an added blank row never is.
async function checkFinderPendingDrug() {
  const paper = alternatePaper([line(1)]);
  paper.checks = [];
  paper.record.instruction_drafts = [];
  addPendingDrug(paper);
  await withPaperBatch(paper, async (h, form, begin, dialog) => {
    const grid = form.grid, [rp] = grid.rps(), [first, pending] = grid.rows();
    assert.ok(grid.needsName(pending));
    begin();
    await h.applyBatch(button(form, "日数を反映"));
    assert.equal(rp.inputs.days.value, "14");
    button(form, "日数を戻す").click();
    form.querySelector(".rx-page-find").click();
    assert.ok(!button(dialog(), "開始日を変更").disabled);
    button(dialog(), "開始日を変更").click();
    h.type(dialog(), "2026-12-25", dialog().querySelector("input"));
    await h.applyBatch(button(dialog(), "開始日を反映"));
    assert.equal(rp.inputs.started_on.value, "2026-12-25");
    button(form, "開始日を戻す").click();
    // A table selection cannot name the pending medicine, so its rp stays whole and untouched.
    grid.toggleSelection(first);
    form.querySelector(".rx-page-find").click();
    const range = dialog().querySelector(".rx-batch-range");
    for (const scope of ["page", "selected"]) {
      range.value = scope; range.listeners.change();
      assert.match(content(dialog()), /同じ剤に対象外の薬あり/);
      assert.ok(button(dialog(), "開始日を変更").disabled);
    }
    range.value = "search"; range.listeners.change();
    assert.ok(!button(dialog(), "開始日を変更").disabled);
    assert.ok(!button(dialog(), "該当する剤の日数を変更").disabled);
  });
}

async function checkFinderMovedPaperDrug() {
  const paper = alternatePaper();
  addPendingDrug(paper);
  await withPaperBatch(paper, async (h, form, begin, dialog) => {
    const grid = form.grid, pending = grid.rows()[1], [, target] = grid.rps();
    grid.moveRow(pending, target);
    begin();
    button(form, "1剤1薬の内訳").click();
    assert.match(content(dialog()), /剤2　隔日/);
    assert.doesNotMatch(content(dialog()), /非表示の薬あり/);
    const choices = dialog().querySelector("select");
    choices.value = "1"; choices.listeners.change();
    assert.match(content(dialog()), /対象外: 隔日（紙の原本）/);
    assert.equal(h.run("rxBatchPlan")(grid, "days")[1].source, "紙の原本");
  });
}

async function checkFinderSpareRowStarts() {
  let dialog;
  const h = rxWorkspaceHarness(), restore = batchDialogs(node => {dialog = node;});
  try {
    const form = await copy(h, three()), grid = form.grid, [rp] = grid.rps();
    const named = grid.rows();
    grid.appendDrug(rp);
    const open = scope => {
      form.querySelector(".rx-page-find").click();
      if (scope) {
        const range = dialog.querySelector(".rx-batch-range");
        range.value = scope; range.listeners.change();
      }
      button(dialog, "開始日を変更").click();
      assert.match(content(dialog), /対象 3剤3薬/);
      h.type(dialog, "2026-12-25", dialog.querySelector("input"));
    };
    for (const scope of ["", "search", "selected", "page"]) {
      if (scope === "search") for (const row of named) grid.toggleSelection(row);
      open(scope);
      await h.applyBatch(button(dialog, "開始日を反映"));
      assert.equal(rp.inputs.started_on.value, "2026-12-25", scope);
      await settle();
      button(form, "開始日を戻す").click();
      assert.equal(rp.inputs.started_on.value, "", scope);
    }
    open("selected");
    h.model.readOnly = true;
    button(dialog, "開始日を反映").click();
    assert.match(content(dialog), /処方の編集権限と受付を確認してください/);
    assert.equal(rp.inputs.started_on.value, "");
    h.model.readOnly = false;
  } finally {restore(); h.restore();}
}

async function checkScopedPaperChange() {
  for (const change of [draft => {draft.record.instruction_drafts[0].timings = ["morning"];},
    draft => {draft.checks.push({kind: "instruction", rp: 2, read: "合成の追記"});}]) {
    for (const scope of ["page", "selected"]) {
      await withPaperBatch(alternatePaper(), async (h, form, begin, dialog) => {
        const grid = form.grid, before = values(grid);
        for (const row of grid.rows().slice(1)) grid.toggleSelection(row);
        form.querySelector(".rx-page-find").click();
        const range = dialog().querySelector(".rx-batch-range");
        range.value = scope; range.listeners.change();
        button(dialog(), "該当する剤の日数を変更").click();
        h.type(dialog(), "14", grid.bulkDays);
        change(grid.paperSource().draft);
        button(dialog(), "日数を反映").click();
        assert.match(content(dialog()), /対象の薬や指示が変わりました/, scope);
        assert.equal(values(grid), before);
        button(dialog(), "一括入力をやめる").click();
      });
    }
  }
}

module.exports = [
  whenPharmacy(collected("1788 checkBatchStartExclusions", checkBatchStartExclusions)),
  whenPharmacy(collected("1788 日数の異なる中止剤を除き、取消で個別修正を残す", checkSelectedDayExclusions)),
  ...[checkSelectedBatches, checkCalculatedEndDuringBatch, checkCalculatedEndDuringStart, checkRecalculatedInstructions,
    checkCancelledDays, checkDoDaysPermission, checkVoidedHistoryDraft, checkFinderPendingDrug, checkFinderMovedPaperDrug,
    checkFinderSpareRowStarts, checkScopedPaperChange]
    .map(check => whenPharmacy(collected("1786 " + check.name, check))),
  ...[checkDates, checkBulkDaysComparisonHint, checkStartValidityWithoutDateChanges, checkPartialDatesInFinder, checkStale, checkStructure,
    checkChosenInstructions, checkNavigationAndOrigin, checkPendingInstructionReturn, checkPendingExclusionReturn,
    checkServerOnlyLastUnit, checkDoseSearchSelection, checkSharedInstructionSearch, checkPreparationSearch, checkInstructionRules,
    checkRenumberedUndo, checkRemainingPackMember, checkLostPackTarget, checkPackDestination,
    checkProcessingConflicts, checkRowUndoAfterDelete, checkRpOrderOnUndo, checkStartUndoAfterCancel, checkPackingScopes, checkBlankPackMember,
    checkProcessingTargets, checkChangedPrepDetails, checkPaperSchedules, checkSpareRowScopes, checkCopiedPackingConflict,
    checkHiddenPendingDrug, checkMovedPaperDrug, checkLostPaperTargetUndo, checkUntimedPackingConflict,
    checkPackingAtDoseTime, checkPackingWithoutDoseTime, checkPackingTimeScopes, checkCrushGroupConflict]
    .map(check => whenPharmacy(collected("1654 " + check.name, check)))];
