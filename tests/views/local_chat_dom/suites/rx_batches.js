"use strict";
const assert = require("node:assert/strict");
const {document, Element, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, rxOfficial, RX_TEST_AM, rxBindSecondPeriod} = require("../rx_support");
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
  let dialog;
  const active = document.activeElement, restore = batchDialogs(node => {dialog = node;});
  try {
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
    find();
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
    restore();
    document.activeElement = active;
    h.restore();
  }
}

async function checkInstructionRules() {
  let dialog;
  const h = rxWorkspaceHarness(), restore = batchDialogs(node => {dialog = node;});
  try {
    const mk = (extra = {}) => ({kind: "schedule", status: "confirmed", origin: {kind: "manual"}, timings: ["morning"], ...extra});
    const pk = (targets, extra = {}) => ({kind: "packing", status: "confirmed", origin: {kind: "manual"}, targets, value: {method: "one_pack"}, ...extra});
    const reasons = grid => Array.from(h.run("rxBatchPlan")(grid, "days"), p => p.reason);
    const old = record([line(1, {rp_no: 1}), line(2, {rp_no: 1}), line(3, {rp_no: 1}), line(4, {rp_no: 2}),
      line(5, {rp_no: 3}), line(6, {rp_no: 4}), line(7, {rp_no: 5, one_pack: true, supplements: [{kind: "5", text: "手帳補足メモ"}]}), line(8, {rp_no: 6})]);
    old.prep_groups = [{group_no: 1, kind: "one_pack", timings: ["morning"], label: "通常包", positions: [7]},
      {group_no: 2, kind: "separate", timings: ["evening"], label: "夕別包", positions: [7]}];
    old.instructions = [pk([{scope: "rp", number: 4}], {timings: ["morning"], starts_on: "2026-12-01", ends_on: "2026-12-10"}), pk([{scope: "rp", number: 5}])];
    h.answers["hc/pharmacy/prescriptions"] = {items: [old], previous: [old], more: false};
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    await form.querySelector(".rx-do").onclick();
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
    setDays(h, form3, "7");
    h.type(form3, "2", row2.inputs.amount);
    button(form3, "日数を戻す").click();
    assert.equal(u1.inputs.days.value, "14");
    assert.equal(u2.inputs.days.value, "7");
    assert.equal(row2.inputs.amount.value, "2");
    // Editing the instruction itself after bulk days blocks undo on RP1 too; editing dose before apply still triggers stale check.
    h.type(form3, "7", u1.inputs.days); h.type(form3, "7", u2.inputs.days);
    h.type(form3, "1", row2.inputs.amount);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    setDays(h, form3, "14");
    g3.loadInstructions([pk([{scope: "prescription"}], {timings: ["morning"], value: {method: "one_pack"}})]);
    button(form3, "日数を戻す").click();
    assert.ok(u1.inputs.days.value === "14" && u2.inputs.days.value === "14");
    h.type(form3, "7", u1.inputs.days); h.type(form3, "7", u2.inputs.days);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    button(form3, "日数だけ違う").click();
    h.type(form3, "2", row2.inputs.amount);
    h.type(form3, "14", g3.bulkDays);
    button(form3, "日数を反映").click();
    assert.ok(u1.inputs.days.value === "7" && /対象の薬や指示が変わりました/.test(content(form3)));
    button(form3, "一括入力をやめる").click();
    // Re-confirming (re-saving) the same instruction after bulk days also updates _binding and blocks undo on RP1.
    h.type(form3, "1", row2.inputs.amount);
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    setDays(h, form3, "14");
    g3.loadInstructions([pk([{scope: "prescription"}], {value: {method: "one_pack"}})]);
    button(form3, "日数を戻す").click();
    assert.ok(u1.inputs.days.value === "14" && u2.inputs.days.value === "14");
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
      button(form, "日数を反映").click();
      assert.equal(days.value, "14");
      button(form, "日数を戻す").click();
      assert.equal(days.value, "7");
      form.querySelector(".rx-page-find").click();
      button(dialog, "開始日を変更").click();
      h.type(dialog, "2026-12-25", dialog.querySelector("input"));
      button(dialog, "開始日を反映").click();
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
  return h.run("rxForm")(1, read.record, () => {}, {origin: {kind: "read", label: "処方箋のコード"}, read});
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
    button(form, "日数を反映").click();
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
      button(dialog, "開始日を反映").click();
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
        button(dialog, label + "を反映").click();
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
    const previews = () => h.posts.filter(([path]) => path.endsWith("prescription.preview"));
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
    for (const [day, dismiss] of [[23, () => dialog.close()], [24, () => button(dialog, "一括入力をやめる").click()]]) {
      const before = previews().length;
      h.type(form, "2026-12-" + day, rp.inputs.started_on);
      open();
      await settle(); h.flush(); await settle();
      assert.equal(rp.inputs.ended_on.value, "2026-12-" + (day + 6));
      assert.equal(previews().length, before);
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
    assert.match(content(dialog), /このページで選択 2薬.*全選択 5薬/);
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
      h.type(dialog, "14", grid.bulkDays);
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
    button(dialog, "日数を反映").click();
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
    button(dialog, "日数を反映").click();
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

module.exports = [
  ...[checkSelectedBatches, checkCalculatedEndDuringBatch, checkCalculatedEndDuringStart, checkRecalculatedInstructions,
    checkCancelledDays, checkDoDaysPermission, checkVoidedHistoryDraft]
    .map(check => whenPharmacy(collected("1786 " + check.name, check))),
  ...[checkDates, checkStale, checkStructure, checkChosenInstructions, checkNavigationAndOrigin,
    checkInstructionRules].map(check => whenPharmacy(collected("1654 " + check.name, check)))];
