"use strict";
const assert = require("node:assert/strict");
const {document, Element, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxOfficial, RX_TEST_AM} = require("../rx_support");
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

async function checkNavigationAndOrigin() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  const active = document.activeElement, show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    const lines = Array.from({length: 60}, (_, i) => line(i + 1));
    lines[59].dosage.amount = "";
    const source = {read_id: "synthetic", source_kind: "rx", source_version: "07", date_basis: "issued",
      checks: [{kind: "amount", line: 60, read: "合成の量"}],
      record: {issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
        lines, rp_numbers: lines.map(item => item.rp_no), direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: []}};
    h.run("rxReadQueue")(area, [source], () => {}, () => true, 1);
    if (!area.querySelector("form")) button(area, "新しい処方として入力する").click();
    await settle();
    const form = area.querySelector("form"), grid = form.grid, rows = grid.rows();
    const submit = () => form.onsubmit({preventDefault() {}});
    const original = values(grid);
    const find = () => form.querySelector(".rx-page-find").click();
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
  } finally {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    document.activeElement = active;
    h.restore();
  }
}

async function checkInstructionRules() {
  const h = rxWorkspaceHarness(), show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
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
    grid.loadInstructions([pack]); setDays(h, form, "14"); button(form, "日数を戻す").click();
    assert.ok(!grid.instructionTarget(1).className.includes("chip-warn"));
    // Out-of-period schedule entered by extending days excludes RP1 and keeps independent RPs eligible.
    h.type(form, "2026-12-01", rps[0].inputs.started_on);
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 1}], starts_on: "2026-12-10", ends_on: "2026-12-20", value: {pattern: "daily"}})]);
    assert.ok(reasons(grid)[0] === "期間指定の日程" && reasons(grid)[1] === "");
    setDays(h, form, "14"); assert.ok(rps[0].inputs.days.value === "7" && rps[1].inputs.days.value === "14"); button(form, "日数を戻す").click();
    // Dialog reason & jump, same-count replacement stale check, pending editor guidance, renumbering stale check.
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 1}], value: {pattern: "weekdays", weekdays: ["mon"]}})]);
    button(form, "日数だけ違う").click(); button(form, "5剤5薬の内訳").click();
    assert.match(content(dialog), /対象外: 曜日指定（追加指示1）/);
    button(dialog, "追加指示を確認").click(); assert.ok(document.activeElement === grid.instructionTarget(1));
    grid.loadInstructions([mk({targets: [{scope: "rp", number: 1}], value: {pattern: "weekdays", weekdays: ["tue"]}})]);
    h.type(form, "14", grid.bulkDays); button(form, "日数を反映").click();
    assert.ok(rps[1].inputs.days.value === "7" && /対象の薬や指示が変わりました/.test(content(form)));
    button(form, "一括入力をやめる").click();
    button(form, "＋ 複雑な調製・投与指示を追加").click(); button(form, "日数だけ違う").click();
    assert.ok(grid.bulkDays === null && /未反映の追加指示/.test(content(form)) && document.activeElement === grid.instructionInput);
    grid.clearInstructionEditor(); grid.loadInstructions([]); button(form, "日数だけ違う").click();
    grid.split(grid.rows()[1]); h.type(form, "14", grid.bulkDays); button(form, "日数を反映").click();
    assert.equal(rps[1].inputs.days.value, "7");
    button(form, "一括入力をやめる").click(); button(form, "行の操作を戻す").click();
    // View switch + return, double-click apply, individual edit on 1 RP + undo preserves edited RP.
    button(form, "調剤別").click(); button(form, "処方順").click(); button(form, "日数だけ違う").click();
    h.type(form, "14", grid.bulkDays); const applyBtn = button(form, "日数を反映"); applyBtn.click(); applyBtn.click();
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
    setDays(h, form3, "14");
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
    editedDays("14", "7").click();
    h.type(form3, "2", row2.inputs.amount);
    button(form3, "日数を戻す").click();
    assert.equal(u1.inputs.days.value, "14");
    assert.equal(u2.inputs.days.value, "7");
    assert.equal(row2.inputs.amount.value, "2");
    // Editing the instruction itself after bulk days blocks undo on RP1 too; editing dose before apply still triggers stale check.
    h.type(form3, "7", u1.inputs.days); h.type(form3, "7", u2.inputs.days);
    h.type(form3, "1", row2.inputs.amount);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    editedDays("7", "14").click();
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
    editedDays("7", "14").click();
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
  } finally {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    h.restore();
  }
}

async function checkRenumberedUndo() {
  const h = rxWorkspaceHarness();
  try {
    const form = await copy(h, three()), grid = form.grid;
    const [first, second, third] = grid.rps();
    grid.loadInstructions([pk([{scope: "line", number: 1}]), pk([{scope: "rp", number: 2}])]);
    setDays(h, form);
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
    setDays(h, form);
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
    setDays(h, form);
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
    setDays(h, form);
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
    setDays(h, form);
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
    setDays(h, form);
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
    setDays(h, form);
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
  const h = rxWorkspaceHarness(), show = Element.prototype.showModal, close = Element.prototype.close;
  let dialog;
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    const form = h.run("rxForm")(1, paper.record, () => {}, {origin: {kind: "read", label: "処方箋のコード"}, read: paper});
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
    button(form, "日数を反映").click();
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
    button(form, "日数を反映").click();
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
    button(form, "日数を反映").click();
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
        button(form, "日数を反映").click();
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
    const stale = h.run("rxBatchStale")(grid, "days", rows, plan(rows));
    h.type(form, "1", spare.inputs.amount);
    assert.deepEqual(Array.from(plan(rows), p => p.reason), ["同じ剤に非表示の薬あり", "", ""]);
    assert.ok(stale());
    h.type(form, "", spare.inputs.amount);
    assert.equal(h.run("rxBatchSummary")(plan(rows)).count, "3剤3薬");
    setDays(h, form);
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
    setDays(h, form);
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
      setDays(h, form);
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
    setDays(h, form);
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
    setDays(h, form);
    assert.equal(grid.rps()[1].inputs.days.value, "14");
  } finally {h.restore();}
}

module.exports = [checkDates, checkStale, checkStructure, checkChosenInstructions, checkNavigationAndOrigin,
  checkInstructionRules, checkRenumberedUndo, checkRemainingPackMember, checkLostPackTarget, checkPackDestination,
  checkProcessingConflicts, checkRowUndoAfterDelete, checkRpOrderOnUndo, checkStartUndoAfterCancel, checkPackingScopes, checkBlankPackMember,
  checkProcessingTargets, checkChangedPrepDetails, checkPaperSchedules, checkSpareRowScopes, checkCopiedPackingConflict,
  checkHiddenPendingDrug, checkMovedPaperDrug, checkLostPaperTargetUndo, checkUntimedPackingConflict,
  checkPackingAtDoseTime, checkPackingWithoutDoseTime, checkPackingTimeScopes, checkCrushGroupConflict]
  .map(check => whenPharmacy(collected("1654 " + check.name, check)));
