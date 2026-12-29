"use strict";
const assert = require("node:assert/strict");
const {document, Element, content, button, settle, StubEvent} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxOfficial, RX_TEST_AM} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const record = lines => rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: []});
const values = grid => JSON.stringify(grid.collect());
const line = (i, extra = {}) => rxElectronicLine("合成錠" + i + " 5mg", {rp_no: Math.ceil(i / 2),
  drug_code: String(690000000 + i), selection_digest: "a".repeat(64), ...extra});
const twelve = () => record([line(1), line(2), line(3), line(4), line(5, {interval_days: 2}), line(6, {interval_days: 2}),
  line(7, {form: "2"}), line(8, {form: "2"}), line(9, {form: "3"}), line(10, {form: "3"}),
  line(11, {supplements: [{kind: "1", text: "合成指示"}]}), line(12, {supplements: [{kind: "1", text: "合成指示"}]})]);
async function copy(h) {
  const old = twelve();
  h.answers["hc/pharmacy/prescriptions"] = {items: [old], previous: [old], more: false};
  const form = h.run("rxForm")(1, null, () => {});
  await settle();
  await form.querySelector(".rx-do").onclick();
  return form;
}
function setDays(h, form, days = "14") {
  button(form, "日数だけ違う").click();
  h.type(form, days, form.grid.bulkDays);
  button(form, "日数を反映").click();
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
    button(form, "日数を反映").click();
    await settle();
    assert.equal(JSON.stringify(grid.collect().lines.map(item => item.days)), "[14,14,14,14,7,7,null,null,null,null,7,7]");
    assert.equal(second.inputs.started_on.value, "2026-12-24");
    button(form, "日数を戻す").click();
    await settle();
    assert.equal(values(grid), before);
    setDays(h, form);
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
    setDays(h, form);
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
    assert.match(content(first.head), /混合あり/);
    assert.equal(first.head.querySelector(".chip-warn"), null);
    assert.match(content(rows[4].parts.prep), /包外（吸湿）・全時点/);
    const same = () => {
      assert.equal(values(grid), before);
      assert.ok(grid.rps()[0] === first && grid.rps()[1] === target);
      assert.ok(grid.rows().every((row, index) => row === rows[index]));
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
  const h = rxWorkspaceHarness();
  const active = document.activeElement, show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    await test(h, () => dialog);
  } finally {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    document.activeElement = active;
    h.restore();
  }
}

async function readForm(h, lines, checks = []) {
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
    const form = await readForm(h, lines, [{kind: "amount", line: 60, read: "合成の量"}]);
    const grid = form.grid, rows = grid.rows();
    const submit = () => form.onsubmit({preventDefault() {}});
    const original = values(grid);
    const find = () => {form.querySelector(".rx-page-find").click(); dialog = active();};
    find();
    const missing = dialog.querySelector(".rx-batch-check").querySelector("input");
    missing.checked = true;
    missing.listeners.change();
    assert.match(content(dialog), /1薬 \/ 全60薬.*非表示59薬/);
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
    button(form, "日数を反映").click();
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
    button(dialog, "開始日を反映").click();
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
        assert.match(content(dialog), /明細0件・受付とメモ1件.*表示0件/);
        dialog.close();
        h.press(form, "F8");
      } else {
        assert.match(content(rp.head), /要入力1件/);
        assert.match(content(dialog), /明細1件・受付とメモ0件.*表示1件/);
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
    await settle();
    assert.match(content(grid.rpOf(row).head), /要入力1件/);
    assert.equal(unit.getAttribute("aria-invalid"), null, "a background answer must not mark every input");
    let dialog = required(form, active);
    assert.match(content(dialog), /1薬 \/ 全60薬.*非表示59薬.*要入力1件/);
    assert.equal(dialog.querySelector(".rx-batch-choices").options.length, 1);
    h.type(dialog, "合成錠59", dialog.querySelector("input"));
    assert.match(content(dialog), /0薬 \/ 全60薬.*表示0件/);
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
    assert.match(content(dialog), /2薬 \/ 全4薬.*要入力2件.*明細1件・受付とメモ1件.*表示1件/);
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
    assert.match(content(unbound), /0薬 \/ 全3薬.*対象未確定1件.*表示1件/);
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
    const form = await readForm(h, [line(1), line(2, {pack_exclusion: "other", pack_exclusion_note: "合成の理由"})]);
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

module.exports = [checkDates, checkStartValidityWithoutDateChanges, checkPartialDatesInFinder, checkStale, checkStructure,
  checkChosenInstructions, checkNavigationAndOrigin, checkPendingInstructionReturn, checkPendingExclusionReturn,
  checkServerOnlyLastUnit, checkSharedInstructionSearch, checkPreparationSearch].map(check =>
  whenPharmacy(collected("1654 " + check.name, check)));
