"use strict";
const assert = require("node:assert/strict");
const {document, Element, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxChecked, rxPreviousRecord, rxElectronicLine, rxFillLine, RX_TEST_AM} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const route = "hc/pharmacy/prescriptions";
const sample = () => [7, 14, 14, 14, 14, 28].flatMap((days, i) => Array.from({length: [1, 3, 3, 2, 2, 1][i]},
  (_, j) => rxElectronicLine("合成錠" + String.fromCharCode(65 + i) + (j + 1) + " 5mg",
    {rp_no: i + 1, drug_code: String(690000010 + i * 10 + j), days})));
const record = lines => rxPreviousRecord({lines, rp_numbers: lines.map(l => l.rp_no), mixes: [], prep_groups: []});
const days = form => Array.from(form.grid.rps(), rp => rp.inputs.days.value);
const original = ["7", "14", "14", "14", "14", "28"];
const continuation = position => ({position, role: "continue", relation: "none", confirmation: "confirmed",
  evidence: "prescription", starts_on: "2026-11-20", timings: []});
const open = form => button(form, "日数だけ違う").click();
const dialog = () => document.body.querySelector("dialog[open]");
const radios = () => dialog().querySelectorAll('[name="day_group"]');
const boxes = () => dialog().querySelector(".rx-day-rows").querySelectorAll("input");
const accept = () => button(dialog(), "日数を反映");
const cancel = () => button(dialog(), "一括入力をやめる").click();
const select = (day = "14") => {
  for (const option of radios()) option.checked = option.value === day;
  radios().find(option => option.checked).listeners.change();
};
const mark = (i, checked = true) => {const box = boxes()[i]; box.checked = checked; box.listeners.change();};
const omit = i => mark(i, false);
const checks = () => boxes().map(box => box.checked);
const enter = (h, value = "28") => h.type(dialog(), value, dialog().querySelector('[name="bulk_days"]'));
const find = (form, name = "") => {
  form.querySelector(".rx-page-find").click();
  const query = dialog().querySelector("input");
  query.value = name;
  query.listeners.input();
  button(dialog(), "該当する剤の日数を変更").click();
};
async function copy(h, old = record(sample())) {
  h.answers[route] = {items: [old], previous: [old], more: false};
  const form = h.run("rxForm")(1, null, () => {});
  await settle();
  await form.querySelector(".rx-do").onclick();
  const whole = form.querySelector(".rx-regular-option")?.querySelector("button");
  if (whole) {
    await whole.onclick();
    await settle();
    h.type(form, old.prescription_kind || "regular", form.querySelector('[name="prescription_kind"]'));
  }
  h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
  return form;
}
async function restoreRows(h, saved, old) {
  const restored = await copy(h, old);
  h.run("rxDraftRows")(restored, restored.grid);
  const field = restored.querySelector('[name="rx_rows"]');
  assert.ok(field.draftAccept(saved));
  field.value = saved;
  field.dispatchEvent({type: "input", bubbles: true, rxFilled: true, draftRestored: true});
  // A split can leave the usage text without a selected code on restore.
  // Select the same official usage before requesting a prescription preview.
  for (const rp of restored.grid.rps()) {
    if (rp.values().direction.code) continue;
    h.type(restored, rp.inputs.usage.value, rp.inputs.usage);
    h.flush();
    await settle();
    rp.querySelectorAll(".rx-usage-choice").find(item => content(item).includes(RX_TEST_AM.code)).click();
  }
  return restored;
}
async function withDialogs(check) {
  const h = rxWorkspaceHarness({readBasis: "rx_51"}), active = document.activeElement;
  const {showModal, close} = Element.prototype;
  try {
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    await check(h);
  } finally {
    dialog()?.close();
    if (showModal) Element.prototype.showModal = showModal; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    document.activeElement = active;
    h.restore();
  }
}

async function checkMixedDays(h) {
  const form = await copy(h), {grid} = form, rps = grid.rps();
  h.type(form, "2027-01-01", rps[1].inputs.started_on);
  h.type(form, "2027-01-08", rps[2].inputs.started_on);
  await settle();
  const rows = grid.rows(), before = grid.collect().lines;
  open(form);
  assert.deepEqual(radios().map(r => r.value), ["7", "14", "28"]);
  assert.ok(radios().every(r => !r.checked) && !boxes().length && accept().disabled);
  assert.equal(content(radios()[1].parentNode).replaceAll("\n", ""), "14日分　4剤・10薬");
  const contents = dialog().querySelector(".rx-batch-body");
  const daysInput = contents.querySelector(".rx-day-value");
  assert.ok(daysInput.contains(grid.bulkDays));
  assert.equal(contents.querySelector(".rx-day-choices").nextElementSibling, daysInput);
  assert.equal(daysInput.nextElementSibling.nextElementSibling, contents.querySelector(".rx-day-rows"));
  select();
  for (const row of before.slice(1, 11)) assert.ok(content(dialog()).includes(row.drug_name));
  assert.match(content(dialog()), /剤2.*2027-01-01開始.*剤3.*2027-01-08開始/s);
  omit(3);
  enter(h);
  assert.match(content(dialog()), /3剤8薬　14日 → 28日/);
  const apply = accept();
  await h.applyBatch(apply, true);
  assert.deepEqual(days(form), ["7", "28", "28", "28", "14", "28"]);
  assert.equal(rps[1].inputs.ended_on.value, "2027-01-28");
  assert.equal(rps[2].inputs.ended_on.value, "2027-02-04");
  assert.ok(grid.rows().every((row, i) => row === rows[i] && row.loadedPosition === i + 1));
  for (const [i, line] of grid.collect().lines.entries()) {
    if (i === 0 || i >= 9) assert.deepEqual(line, before[i]);
    assert.equal(line.drug_name, before[i].drug_name);
    assert.equal(line.direction.code, before[i].direction.code);
  }
  h.type(form, "2027-01-03", rps[1].inputs.started_on);
  h.type(form, "21", rps[3].inputs.days);
  button(form, "日数を戻す").click();
  await settle();
  assert.deepEqual(days(form), ["7", "14", "14", "21", "14", "28"]);
  assert.equal(rps[1].inputs.started_on.value, "2027-01-03");
  assert.equal(rps[1].inputs.ended_on.value, "2027-01-16");
  assert.equal(rps[2].inputs.ended_on.value, "2027-01-21");
  assert.match(content(grid.history.bar), /剤2.*剤4.*個別/);
  h.flush();
  await settle();
  const expected = JSON.parse(JSON.stringify(grid.collect().lines));
  assert.deepEqual(h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)[1].values.lines, expected);
  await form.onsubmit({preventDefault() {}});
  await settle();
  assert.equal(h.created().length, 1);
  const [, body] = h.created()[0];
  assert.deepEqual(body.values.lines, expected);
  assert.ok(!body.confirm_periods && body.values.copied_from === 7);
  assert.equal(h.reviews.length, 1);
  h.answers[route] = {items: [{...record(expected), ...body.values, prescription_id: 50}], previous: [], more: false};
  const history = h.run("rxHistory")(1, () => true);
  await settle();
  const entry = history.querySelector(".rx-record");
  entry.open = true;
  entry.ontoggle();
  await settle();
  assert.match(content(entry), /合成錠D1.*21日/s);
}

async function checkLongSelection(h) {
  const lines = Array.from({length: 60}, (_, i) => rxElectronicLine("合成徐放錠" + (i + 1) + " 100mg",
    {rp_no: Math.floor(i / 3) + 1, days: i < 3 ? 7 : i < 54 ? 14 : 28, drug_code: String(690000100 + i)}));
  const form = await copy(h, record(lines)), {grid} = form;
  open(form);
  select();
  assert.equal(boxes().length, 17);
  enter(h, "21");
  assert.equal(grid.rps()[1].inputs.days.value, "14");
  button(dialog(), "個別に直す").click();
  h.type(form, "18", grid.rps()[1].inputs.days);
  button(form, "日数の変更に戻る").click();
  const outside = dialog().querySelector(".rx-day-excluded");
  assert.match(content(outside.querySelector("summary")), /対象外 4剤.*剤2 日数を変更済み（14日 → 18日）/);
  assert.equal(outside.querySelectorAll("p").length, 4);
  assert.equal(grid.bulkDays.value, "21");
  assert.equal(document.activeElement, grid.bulkDays);
  assert.match(content(dialog()), /16剤48薬　14日 → 21日/);
  assert.deepEqual(checks(), Array(16).fill(true));
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "18", ...Array(16).fill("21"), "28", "28"]);
  button(form, "日数を戻す").click();
  assert.deepEqual(days(form), ["7", "18", ...Array(16).fill("14"), "28", "28"]);
  assert.equal(h.created().length + h.updated().length, 0);
}

async function checkChoiceAndBounds(h) {
  const form = await copy(h);
  open(form);
  select();
  for (const value of ["", "0", "1.", "1e2", "1000", "14"]) {
    enter(h, value);
    assert.ok(accept().disabled);
    accept().click();
    assert.deepEqual(days(form), original);
  }
  form.grid.bulkDays.listeners.compositionstart();
  enter(h, "999");
  accept().click();
  assert.deepEqual(days(form), original);
  form.grid.bulkDays.listeners.compositionend();
  assert.equal(accept().disabled, false);
  omit(0);
  select("7");
  assert.match(content(dialog()), /1剤1薬　7日 → 999日/);
  select();
  assert.equal(boxes()[0].checked, false);
  // Same count, different rows without a fresh preview.
  boxes()[0].checked = true;
  boxes()[1].checked = false;
  accept().click();
  assert.deepEqual(days(form), original);
  boxes()[1].listeners.change();
  for (const i of [0, 2, 3]) omit(i);
  assert.ok(accept().disabled);
  accept().click();
  assert.deepEqual(days(form), original);
  select("7");
  await h.applyBatch(accept());
  assert.equal(days(form)[0], "999");
  button(form, "日数を戻す").click();
  open(form);
  select("28");
  enter(h, "1");
  await h.applyBatch(accept());
  assert.equal(days(form)[5], "1");
  assert.equal(h.created().length + h.updated().length, 0);
}

async function checkResumeDays(h) {
  const form = await copy(h), {grid} = form, [, second, third] = grid.rps();
  open(form);
  select();
  enter(h);
  omit(3);
  const obsolete = accept();
  button(dialog(), "個別に直す").click();
  assert.equal(document.activeElement, second.inputs.days);
  h.type(form, "21", second.inputs.days);
  button(form, "日数の変更に戻る").click();
  assert.equal(grid.bulkDays.value, "28");
  assert.deepEqual(boxes().map(box => box.checked), [true, true, false]);
  assert.match(content(dialog().querySelector(".rx-day-excluded").querySelector("summary")),
    /剤2 日数を変更済み（14日 → 21日）/);
  assert.match(content(dialog()), /2剤5薬　14日 → 28日/);
  obsolete.click();
  assert.deepEqual(days(form), ["7", "21", "14", "14", "14", "28"]);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "21", "28", "28", "14", "28"]);
  button(form, "日数を戻す").click();
  open(form);
  select();
  enter(h);
  const old = accept();
  h.type(form, "28", third.inputs.days);
  h.type(form, "14", grid.rps()[5].inputs.days);
  old.click();
  assert.deepEqual(days(form), ["7", "21", "28", "14", "14", "14"]);
  assert.match(content(dialog()), /2剤4薬　14日 → 28日/);
  assert.equal(boxes().length, 2);
  cancel();
  open(form);
  select();
  enter(h);
  button(dialog(), "個別に直す").click();
  h.type(form, "2026-12-21", form.querySelector('[name="issued_on"]'));
  button(form, "日数の変更に戻る").click();
  assert.ok(!dialog() && !grid.bulkDays);
  assert.match(content(form), /受付か処方が変わり/);
  open(form);
  select();
  enter(h);
  const closed = accept();
  dialog().close();
  closed.click();
  assert.ok(!grid.bulkDays && !form.querySelector(".rx-bulk-days"));
  assert.deepEqual(days(form), ["7", "21", "28", "14", "14", "14"]);
}

async function checkBlockedResume(h) {
  const form = await copy(h), {grid} = form;
  open(form);
  select();
  enter(h);
  grid.bulkDays.setSelectionRange(1, 1);
  omit(3);
  button(dialog(), "個別に直す").click();
  h.type(form, "21", grid.rps()[1].inputs.days);
  const resume = button(form, "日数の変更に戻る");
  form.querySelector(".rx-ix-add").click();
  assert.ok(grid.instructionInput);
  resume.click();
  assert.ok(!dialog() && grid.bulkDays === resume && grid.instructionInput);
  assert.match(content(form), /未反映の追加指示|入力中の候補や指示/);
  button(grid.instructionInput.closest("fieldset"), "やめる").click();
  assert.ok(!grid.instructionInput);
  resume.click();
  assert.equal(grid.bulkDays.value, "28");
  assert.equal(grid.bulkDays.selectionStart, 1);
  assert.deepEqual(checks(), [true, true, false]);
  assert.match(content(dialog()), /2剤5薬　14日 → 28日/);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "21", "28", "28", "14", "28"]);
  open(form);
  select("28");
  assert.deepEqual(checks(), [true, true, true]);
  enter(h, "14");
  button(dialog(), "個別に直す").click();
  form.actorTurn++;
  button(form, "日数の変更に戻る").click();
  assert.ok(!dialog() && !grid.bulkDays);
  assert.match(content(form), /受付か処方が変わり/);
}

async function checkReplacedDuringResume(h) {
  const form = await copy(h), {grid} = form;
  open(form);
  select();
  enter(h);
  omit(3);
  button(dialog(), "個別に直す").click();
  const [, second, third] = grid.rps();
  h.type(form, "21", second.inputs.days);
  const row = grid.rowsOf(third)[0];
  grid.insertRow(third, null, row, sample()[4]);
  grid.removeRow(row);
  button(form, "日数の変更に戻る").click();
  assert.deepEqual(checks(), [true, false]);
  assert.match(content(dialog()), /1剤2薬　14日 → 28日/);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "21", "14", "28", "14", "28"]);
}

async function checkSplitAndRestoredDays(h) {
  const form = await copy(h), {grid} = form;
  const snapshot = h.run("rxDraftRows")(form, grid);
  const [, edited, untouched] = grid.rps();
  h.type(form, "21", edited.inputs.days);
  grid.split(grid.rowsOf(edited)[1]);
  grid.split(grid.rowsOf(untouched)[1]);
  snapshot.sync();
  const saved = form.querySelector('[name="rx_rows"]').value;
  const check = async current => {
    open(current);
    select("21");
    assert.deepEqual(checks(), [false, false]);
    assert.match(content(dialog()), /剤3（元の剤2）.*前回14日/s);
    enter(h);
    assert.ok(accept().disabled);
    accept().click();
    assert.deepEqual(days(current), ["7", "21", "21", "14", "14", "14", "14", "28"]);
    select();
    assert.deepEqual(checks(), [true, true, true, true]);
    select("21");
    mark(0);
    await h.applyBatch(accept());
    assert.deepEqual(days(current), ["7", "28", "21", "14", "14", "14", "14", "28"]);
  };
  await check(form);
  await check(await restoreRows(h, saved));
}

async function checkSubmittedDays(h, form, expected) {
  h.flush();
  await settle();
  const sent = ([, body]) => body.values.lines.map(line => line.days);
  assert.deepEqual(sent(h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)), expected);
  await form.onsubmit({preventDefault() {}});
  await settle();
  assert.equal(h.created().length, 1);
  assert.deepEqual(sent(h.created()[0]), expected);
}

async function checkAddedDrugSplit(h) {
  const old = record([rxElectronicLine("合成元錠", {days: 14}), rxElectronicLine("合成別錠", {rp_no: 2, drug_code: "690000002"})]);
  const form = await copy(h, old), {grid} = form, [first] = grid.rps();
  const snapshot = h.run("rxDraftRows")(form, grid);
  const added = grid.insertRow(first, null, null, rxElectronicLine("合成追加錠", {drug_code: "690000003"}));
  assert.equal(added.loadedPosition, undefined);
  h.type(form, "21", first.inputs.days);
  grid.split(added);
  snapshot.sync();
  const saved = form.querySelector('[name="rx_rows"]').value;
  open(form);
  select("21");
  assert.deepEqual(checks(), [false, false]);
  assert.match(content(dialog()), /合成追加錠.*日数を個別に入力済み/s);
  enter(h);
  assert.ok(accept().disabled);
  accept().click();
  assert.deepEqual(days(form), ["21", "21", "7"]);
  mark(0);
  select("7");
  select("21");
  assert.deepEqual(checks(), [true, false]);
  assert.match(content(dialog()), /1剤1薬　21日 → 28日/);
  await h.applyBatch(accept());
  await checkSubmittedDays(h, form, [28, 21, 7]);

  const restored = await restoreRows(h, saved, old);
  open(restored);
  select("21");
  assert.deepEqual(checks(), [false, false]);
  mark(1);
  enter(h);
  await h.applyBatch(accept());
  assert.deepEqual(days(restored), ["21", "28", "7"]);
}

async function checkNewDrugSelection(h) {
  const lines = [14, 14, 7].map((days, i) => rxElectronicLine("合成錠" + i, {days, rp_no: i + 1, drug_code: String(690000010 + i)}));
  const form = await copy(h, {...record(lines), medication_changes: [continuation(1), {...continuation(2), role: "new"}]});
  open(form);
  select();
  assert.deepEqual(checks(), [true, false]);
  enter(h);
  assert.match(content(dialog()), /1剤1薬　14日 → 28日/);
  mark(1);
  select("7");
  select();
  assert.deepEqual(checks(), [true, true]);
  omit(1);
  await h.applyBatch(accept());
  await checkSubmittedDays(h, form, [28, 14, 7]);
}

async function checkTransferDoesNotChangeCourse(h) {
  const lines = [1, 2, 3].map(rp_no => rxElectronicLine("合成薬" + rp_no,
    {days: rp_no === 3 ? 7 : 14, rp_no, drug_code: String(690000010 + rp_no)}));
  const transfer = {position: 1, relation: "care_transfer", starts_on: "2027-01-20",
    confirmation: "confirmed", evidence: "pharmacist", timings: []};
  const previous = {...record(lines), medication_changes: [transfer]};
  const form = await copy(h, previous);
  const {grid} = form;
  const plan = field => h.run("rxBatchPlan")(grid, field);
  const candidates = () => h.run("rxDayCandidates")(form, plan("days")).items;
  assert.deepEqual(Array.from(plan("started_on"), item => item.reason), ["", "", ""]);
  assert.deepEqual(Array.from(candidates(), item => item.preselect), [true, true, true]);
  open(form);
  select();
  assert.deepEqual(checks(), [true, true]);
  assert.doesNotMatch(content(dialog()), /薬ごとの変更あり|定期継続を確認できず/);
  cancel();
  // A real drug-level decision on the same line still applies.
  previous.medication_changes.push({...continuation(1), role: "temporary"}, continuation(2));
  assert.equal(candidates()[0].reason, "臨時");
  assert.equal(candidates()[1].preselect, true);
  assert.equal(candidates()[2].preselect, false);
}

async function checkContinuationBasis(h) {
  const lines = [1, 2, 2, 3, 4, 5].map((rp_no, i) =>
    rxElectronicLine("合成薬" + i, {days: 14, rp_no, drug_code: String(690000010 + i)}));
  const changes = [continuation(1), continuation(2), {...continuation(3), role: "new"}, continuation(5),
    {previous: {position: 6}, relation: "stop", confirmation: "confirmed", evidence: "prescription", starts_on: "2026-11-20"}];
  const form = await copy(h, {...record(lines), medication_changes: changes});
  open(form);
  select();
  assert.deepEqual(checks(), [true, false, false, true]);
  const outside = dialog().querySelector(".rx-day-excluded");
  assert.equal(outside.nextElementSibling, dialog().querySelector(".rx-day-rows"));
  assert.match(content(outside.querySelector("summary")), /対象外 1剤.*剤5.*薬ごとの変更あり/s);
  assert.match(content(outside.querySelector("p")), /剤5.*合成薬5.*薬ごとの変更あり/s);
  assert.match(content(dialog().querySelector(".rx-day-rows")), /剤2.*新規薬あり.*剤3.*定期継続を確認できず/s);
  mark(1);
  enter(h);
  button(dialog(), "個別に直す").click();
  changes[3] = {...continuation(5), role: "new"};
  button(form, "日数の変更に戻る").click();
  assert.deepEqual(checks(), [true, true, false]);
  assert.match(content(dialog()), /2剤3薬　14日 → 28日/);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["28", "28", "14", "14", "14"]);
}

async function checkUniformDrugSelection(h) {
  const lines = [1, 2].map(rp_no => rxElectronicLine("合成薬" + rp_no, {rp_no, days: 14, drug_code: String(690000010 + rp_no)}));
  const changes = [continuation(1), continuation(2)];
  const form = await copy(h, {...record(lines), medication_changes: changes});
  open(form);
  assert.ok(!dialog() && form.grid.bulkDays.value === "14");
  button(form, "一括入力をやめる").click();
  changes[1] = {...continuation(2), role: "new"};
  open(form);
  select();
  assert.deepEqual(checks(), [true, false]);
  enter(h);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["28", "14"]);

  const replacement = await copy(h, record(lines));
  h.type(replacement, "690000090", replacement.grid.rows()[1].inputs.drug_code);
  open(replacement);
  select();
  assert.deepEqual(checks(), [true, false]);
  cancel();
  h.type(replacement, "", replacement.querySelector('[name="prescription_kind"]'));
  open(replacement);
  select();
  assert.deepEqual(checks(), [false, false]);
  cancel();
}

async function checkRepeatedBulkDays(h) {
  const form = await copy(h, record(sample().slice(1, 7))), {grid} = form;
  const apply = async value => {
    open(form);
    assert.ok(!dialog());
    h.type(form, value, grid.bulkDays);
    await h.applyBatch(button(form, "日数を反映"));
  };
  await apply("21");
  grid.split(grid.rows()[1]);
  await apply("28");
  button(form, "日数を戻す").click();
  assert.deepEqual(days(form), ["21", "21", "21"]);
  await apply("14");
  const last = grid.rps().at(-1);
  h.type(form, "14", last.inputs.days);
  grid.split(grid.rowsOf(last)[1]);
  open(form);
  select();
  assert.deepEqual(checks(), [true, true, false, false]);
  cancel();
}

async function checkDayExclusions(h) {
  const lines = [14, 14, 14, 21, 28, 14, 14, 14].map((days, i) =>
    rxElectronicLine("合成薬" + i, {rp_no: i + 1, days, drug_code: String(690000100 + i)}));
  const changes = [
    {position: 1}, {position: 2, previous: {prescription_id: 6, version: 1, position: 1}},
    {position: 3, role: "temporary"}, {position: 4}, {position: 5},
    {position: 6, evidence: "change_reason", reason_id: 1, reason_version: 1},
    {position: 7, timings: ["morning"]},
  ].map(item => ({...continuation(item.position), ...item}));
  const form = await copy(h, {...record(lines), medication_changes: changes}), {grid} = form;
  const adjusted = new Map([[4, {kind: "prescription", days: 21}], [5, {kind: "dispensing", days: 14, onHand: 7}]]);
  grid.dayAdjustment = row => adjusted.get(row.loadedPosition);
  h.type(form, "14", grid.rps()[7].inputs.days);
  open(form);
  assert.deepEqual(radios().map(r => r.value), ["14"]);
  select();
  for (const text of ["臨時", "処方日数の調整あり", "交付量のみ調整", "変更理由のある訂正", "薬ごとの変更あり",
    "日数を個別に入力済み"]) assert.ok(content(dialog()).includes(text), text);
  assert.deepEqual(boxes().map(box => box.checked), [true, true, false]);
  enter(h);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["28", "28", "14", "21", "28", "14", "14", "14"]);
  assert.deepEqual(adjusted.get(5), {kind: "dispensing", days: 14, onHand: 7});
  assert.ok(grid.rps().every(rp => !rp.inputs.started_on.value));
}

async function checkMedicationLimits(h) {
  const lines = sample();
  lines[11].drug_code = lines[10].drug_code;
  lines[11].drug_name = lines[10].drug_name;
  const form = await copy(h, {...record(lines), medication_changes: [
    {...continuation(1), first_timing: "morning"}, {...continuation(3), ends_on: "2026-11-27"},
    {...continuation(5), role: "bridge"}, {...continuation(8), confirmation: "pending", pending_reason: "timing"},
    {...continuation(12), previous: {position: 11}},
  ]});
  open(form);
  assert.deepEqual(radios().map(r => r.value), ["28"]);
  select("28");
  assert.deepEqual(checks(), [true]);
  assert.match(content(dialog()), /つなぎ/);
  enter(h, "14");
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "14", "14", "14", "14", "14"]);
}

async function checkUndoDayAdjustments(h) {
  const changes = [continuation(10)];
  const form = await copy(h, {...record(sample()), medication_changes: changes}), {grid} = form;
  const adjusted = new Map();
  grid.dayAdjustment = row => adjusted.get(row.loadedPosition);
  open(form);
  select();
  // Only one drug of the last course has a decision. Opt in to all four before testing undo.
  assert.deepEqual(checks(), [false, false, false, false]);
  for (const i of [0, 1, 2, 3]) mark(i);
  enter(h);
  await h.applyBatch(accept());
  adjusted.set(3, {kind: "prescription", days: 28});
  adjusted.set(8, {kind: "dispensing", days: 21});
  changes[0] = continuation(11);
  h.type(form, "2027-01-08", grid.rps()[2].inputs.started_on);
  button(form, "日数を戻す").click();
  await settle();
  assert.deepEqual(days(form), ["7", "28", "14", "28", "28", "28"]);
  assert.match(content(grid.history.bar), /剤2.*剤4.*剤5.*調整/);
  assert.equal(grid.rps()[2].inputs.ended_on.value, "2027-01-21");
  h.type(form, "2027-01-01", form.querySelector('[name="start_all"]'));
  assert.equal(grid.rps()[4].inputs.started_on.value, "2027-01-01");
  adjusted.set(10, {kind: "prescription", days: 28});
  button(form, "開始日を戻す").click();
  assert.equal(grid.rps()[4].inputs.started_on.value, "");
  assert.equal(grid.rps()[4].inputs.days.value, "28");
}

async function checkManualAndReadDays(h) {
  const manual = h.run("rxForm")(1, null, () => {});
  await settle();
  await rxFillLine(h, manual);
  const line = rxElectronicLine("合成手入力錠", {days: 14, drug_code: "690000011"}), row = manual.grid.pendingRow();
  h.type(manual, line.drug_name, row.inputs.drug_name);
  await rxFillLine(h, manual, line, row);
  find(manual);
  select();
  assert.deepEqual(checks(), [false]);
  mark(0);
  enter(h);
  await h.applyBatch(accept());
  assert.deepEqual(days(manual), ["7", "28"]);
  h.type(manual, "28", manual.grid.rps()[0].inputs.days);
  find(manual);
  assert.ok(!dialog() && manual.grid.bulkDays.value === "28");
  button(manual, "一括入力をやめる").click();

  const lines = sample(), area = new Element("div");
  lines.forEach((item, i) => {
    item.selection_digest = "a".repeat(64);
    if (i < 3 || item.rp_no === 3) item.drug_name = "合成対象" + i;
  });
  const source = {read_id: "synthetic", source_kind: "rx", source_version: "07", date_basis: "issued", checks: [],
    record: {issued_on: "2026-12-20", institution: "合成医院", lines, rp_numbers: lines.map(l => l.rp_no),
      direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}, prep_groups: [], mixes: []}};
  h.run("rxReadQueue")(area, [source], () => {}, () => true, 1);
  if (!area.querySelector("form")) button(area, "新しい処方として入力する").click();
  await settle();
  const form = area.querySelector("form");
  assert.ok(!dialog() && !form.grid.bulkDays);
  find(form, "合成対象");
  assert.match(content(dialog()), /同じ剤に非表示の薬あり/);
  assert.match(content(dialog()), /絞り込み外/);
  select();
  assert.equal(boxes().length, 1);
  assert.deepEqual(checks(), [false]);
  mark(0);
  enter(h);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "14", "28", "14", "14", "28"]);
  h.review(() => false);
  await form.onsubmit({preventDefault() {}});
  assert.equal(h.run("rxProblems")(form).length, 0);
  const sent = h.posts.filter(([path]) => path.endsWith("prescription.preview")).at(-1)[1];
  assert.deepEqual(sent.read.row_ids, lines.map((_, i) => i + 1));
  assert.deepEqual(sent.read.excluded, []);
  assert.equal(h.created().length, 0);
}

async function checkProtectedPeriods(h) {
  const form = await copy(h), {grid} = form;
  const [, late, fixed, cleared, retyped] = grid.rps();
  h.type(form, "2027-01-01", form.querySelector('[name="start_all"]'));
  await settle();
  h.type(form, "2027-02-17", fixed.inputs.ended_on);
  h.type(form, "", cleared.inputs.ended_on);
  const route = "hc/pharmacy/period-end";
  let respond;
  h.answers[route] = () => new Promise(resolve => {respond = resolve;});
  open(form);
  select();
  assert.match(content(dialog()), /2027-02-17終了（個別入力）/);
  assert.match(content(dialog()), /終了日を消去済み/);
  enter(h);
  await h.applyBatch(accept());
  delete h.answers[route];
  h.type(form, "2027-01-08", late.inputs.started_on);
  h.type(form, "28", retyped.inputs.days);
  button(form, "日数を戻す").click();
  respond({ended_on: "2027-01-28"});
  await settle();
  assert.deepEqual(days(form), ["7", "14", "14", "14", "28", "28"]);
  assert.equal(late.inputs.ended_on.value, "2027-01-21");
  assert.equal(fixed.inputs.ended_on.value, "2027-02-17");
  assert.equal(cleared.inputs.ended_on.value, "");
  assert.match(content(grid.history.bar), /再入力/);
  h.type(form, "2027-01-03", form.querySelector('[name="start_all"]'));
  await h.applyBatch(button(form, "開始日を反映"));
  assert.equal(fixed.inputs.started_on.value, "2027-01-03");
  h.type(form, "21", fixed.inputs.days);
  button(form, "開始日を戻す").click();
  await settle();
  assert.equal(fixed.inputs.days.value, "21");
  assert.equal(fixed.inputs.started_on.value, "2027-01-01");
  assert.equal(fixed.inputs.ended_on.value, "2027-02-17");
  assert.equal(late.inputs.started_on.value, "2027-01-08");
}

async function checkChangedRows(h) {
  const form = await copy(h), {grid} = form, [, rp, second, third, fourth] = grid.rps();
  open(form);
  select();
  enter(h);
  const first = grid.rowsOf(rp)[0];
  grid.insertRow(rp, null, first, sample()[1]);
  grid.removeRow(first);
  accept().click();
  assert.deepEqual(days(form), original);
  assert.equal(boxes().length, 3);
  assert.match(content(dialog()), /前の案から変更/);
  await h.applyBatch(accept());
  h.type(form, "", second.inputs.days);
  h.type(form, "2", third.inputs.interval_days);
  button(form, "日数を戻す").click();
  assert.deepEqual(days(form), ["7", "14", "", "28", "14", "28"]);
  assert.match(content(grid.history.bar), /剤3.*剤4.*日程/);
  fourth.inputs.days.validity = {badInput: true};
  open(form);
  assert.match(content(dialog()), /日数未入力/);
  assert.match(content(dialog()), /隔日・間隔指定/);
  assert.match(content(dialog()), /入力途中/);
  select();
  assert.equal(boxes().length, 1);
  enter(h);
  grid.loadInstructions([{kind: "schedule", status: "confirmed", targets: [{scope: "rp", number: 2}],
    origin: {kind: "manual"}, value: {pattern: "cycle", on_days: 3, off_days: 4}}]);
  accept().click();
  assert.deepEqual(days(form), ["7", "14", "", "28", "14", "28"]);
  if (dialog()) {
    assert.ok(accept().disabled && !boxes().length);
    cancel();
  } else assert.match(content(form), /指示、調剤方法を確認/);
  assert.ok(!grid.bulkDays);
}

async function checkCurrentDaysAndScope(h) {
  const form = await copy(h), {grid} = form;
  h.type(form, "21", grid.rps()[1].inputs.days);
  open(form);
  assert.deepEqual(radios().map(r => r.value), ["7", "14", "21", "28"]);
  select("21");
  assert.match(content(dialog()), /剤2.*21日分.*前回14日.*個別/s);
  assert.equal(boxes()[0].checked, false);
  select();
  enter(h);
  const apply = accept();
  h.model.patient = 2;
  apply.click();
  assert.deepEqual(days(form), ["7", "21", "14", "14", "14", "28"]);
  h.model.patient = 1;
  grid.dayAdjustment = row => row.loadedPosition === 5 ? {kind: "dispensing", days: 7} : null;
  apply.click();
  assert.deepEqual(days(form), ["7", "21", "14", "14", "14", "28"]);
  assert.match(content(dialog()), /交付量のみ調整（交付7日分）/);
  assert.match(content(dialog()), /2剤4薬　14日 → 28日/);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "21", "14", "28", "28", "28"]);
}

// A table selection (#1786) keeps its range when the day groups need a choice.
async function checkSelectedRangeGroups(h) {
  const form = await copy(h), {grid} = form;
  h.type(form, "14", grid.rps()[1].inputs.days);
  await settle();
  for (const rp of grid.rps().slice(1, 3)) for (const row of grid.rowsOf(rp)) grid.toggleSelection(row);
  const openSelected = () => {
    form.querySelector(".rx-page-find").click();
    const range = dialog().querySelector(".rx-batch-range");
    range.value = "selected"; range.listeners.change();
    button(dialog(), "該当する剤の日数を変更").click();
  };
  openSelected();
  assert.deepEqual(radios().map(r => r.value), ["14"]);
  select();
  assert.deepEqual(checks(), [false, true]);
  assert.match(content(dialog()), /選択範囲外/);
  cancel();
  assert.ok(!dialog() && !grid.bulkDays);
  assert.deepEqual(days(form), original);
  openSelected();
  select();
  mark(0);
  enter(h);
  await h.applyBatch(accept());
  assert.deepEqual(days(form), ["7", "28", "28", "14", "14", "28"]);
}

// A resumed proposal must not keep a table selection the staff has since changed.
async function checkSelectionAfterEditing(h) {
  for (const scope of ["selected", "page"]) {
    const form = await copy(h), {grid} = form, [, second, third] = grid.rps();
    h.type(form, "14", second.inputs.days);
    await settle();
    for (const rp of [second, third]) for (const row of grid.rowsOf(rp)) grid.toggleSelection(row);
    const toggleThird = () => {for (const row of grid.rowsOf(third)) grid.toggleSelection(row);};
    const editThenResume = (change = () => {}, value = "14") => {
      form.querySelector(".rx-page-find").click();
      const range = dialog().querySelector(".rx-batch-range");
      range.value = scope; range.listeners.change();
      button(dialog(), "該当する剤の日数を変更").click();
      select();
      mark(0);
      enter(h);
      button(dialog(), "個別に直す").click();
      h.type(form, value, second.inputs.days);
      change();
      button(form, "日数の変更に戻る").click();
    };
    const discarded = () => {
      assert.ok(!dialog() && !grid.bulkDays && !form.querySelector(".rx-bulk-days"), scope);
      assert.match(content(form), /薬や選択範囲が変わりました。対象を確認して選び直してください。/);
      assert.deepEqual(days(form), original);
    };
    editThenResume(() => {
      toggleThird();
      assert.ok(grid.rowsOf(third).every(row => row.dataset.selected !== "1"));
    });
    discarded();
    // The same holds when the selection changes under a reopened proposal.
    toggleThird();
    editThenResume();
    const apply = accept();
    toggleThird();
    apply.click();
    discarded();
    toggleThird();
    // Editing alone keeps the proposal, although the prescription itself has changed
    // and the selected rows may have moved to another page.
    editThenResume(() => {for (const row of grid.rowsOf(third)) row.dataset.pageAway = "1";}, "21");
    assert.match(content(dialog()), /1剤3薬　14日 → 28日/, scope);
    await h.applyBatch(accept());
    for (const row of grid.rowsOf(third)) delete row.dataset.pageAway;
    assert.deepEqual(days(form), ["7", "21", "28", "14", "14", "28"], scope);
  }
}

module.exports = [checkSelectionAfterEditing, checkMixedDays, checkLongSelection, checkChoiceAndBounds, checkResumeDays, checkBlockedResume, checkReplacedDuringResume,
  checkSplitAndRestoredDays, checkAddedDrugSplit, checkNewDrugSelection, checkContinuationBasis, checkUniformDrugSelection,
  checkRepeatedBulkDays,
  checkDayExclusions, checkMedicationLimits, checkUndoDayAdjustments,
  checkManualAndReadDays, checkProtectedPeriods, checkChangedRows, checkCurrentDaysAndScope,
  checkSelectedRangeGroups].map(check =>
  whenPharmacy(collected("1737 " + check.name, () => withDialogs(check))));

async function checkScheduleImpact(h) {
  const form = await copy(h), {grid} = form, [one, two, three] = grid.rps();
  h.type(form, "2027-01-10", two.inputs.started_on);
  h.type(form, "2027-01-10", three.inputs.started_on);
  await settle();
  const source = JSON.stringify(grid.collect());
  const revision = "a".repeat(64);
  const projection = body => {
    const schedule = body.schedule_preview;
    if (!schedule) return rxChecked(body);
    const morning = date => ({date, timing: "morning"});
    const plan = (until, count) => ({status: "resolved", starts_on: "2027-01-10", ends_on: until,
      first_dose: morning("2027-01-10"), last_dose: morning(until), dosing_days: count, planned_doses: count});
    const lines = body.values.lines.map((_, i) => i + 1).map(position => !schedule.operation.targets.positions.includes(position) ?
      {position, decision: "outside_scope"} : ({
      position, decision: "eligible", reasons: [], before: plan("2027-01-23", 14), after: plan("2027-01-21", 12),
      diff: {comparison_status: "changed", added_doses: [], removed_doses: [morning("2027-01-22"), morning("2027-01-23")],
        previous_end_diff_days: 0, unchanged_dose_count: 12},
    }));
    return rxChecked(body, {schedule_preview: {revision, lines,
      validation: {applicable: true, stale: false, stale_reasons: [], partial_allowed: false}}});
  };
  const preview = "pharmacy/prescription.preview", requests = () => h.posts.filter(([, body]) => body.schedule_preview).map(([, body]) => body);
  h.writes[preview] = projection;
  open(form); select(); omit(2); omit(3);
  enter(h, "12");
  h.flush(); await settle();
  const impact = () => dialog().querySelector(".rx-schedule-impact");
  assert.match(content(impact()), /減る 2回.*1\/10朝〜1\/23朝.*14回.*1\/10朝〜1\/21朝.*12回/s);
  assert.match(content(impact()), /初回が前回の終了日と同日/);
  assert.equal(JSON.stringify(grid.collect()), source);
  const initial = requests()[0];
  assert.equal(requests().length, 1);
  assert.equal(initial.values.lines[1].ended_on, null);
  assert.deepEqual(initial.schedule_preview.operation.targets.positions, [2, 3, 4, 5, 6, 7]);
  assert.deepEqual(initial.schedule_preview.changes, [2, 3, 4, 5, 6, 7].map(position => ({position, days: 12})));
  let release;
  h.writes[preview] = body => body.schedule_preview ? new Promise(resolve => {release = () => resolve(projection(body));}) : projection(body);
  accept().click();
  assert.equal(requests().at(-1).schedule_preview.expected_revision, revision);
  assert.ok(!Object.hasOwn(requests().at(-1).schedule_preview, "expected_recheck"), "revision-only server");
  assert.deepEqual(days(form), original);
  omit(1);
  assert.doesNotMatch(content(impact()), /減る/);
  release(); await settle();
  assert.deepEqual(days(form), original);
  h.writes[preview] = body => {
    const result = projection(body);
    if (body.schedule_preview?.expected_revision) {
      result.data.schedule_preview.validation.stale = true;
      result.data.schedule_preview.validation.applicable = false;
    }
    return result;
  };
  h.flush(); await settle();
  accept().click(); await settle();
  assert.match(content(impact()), /根拠が変わりました/);
  assert.doesNotMatch(content(impact()), /減る/);
  assert.equal(grid.bulkDays.value, "12");
  assert.deepEqual(days(form), original);
  h.writes[preview] = projection;
  button(dialog(), "現在の内容で再試算").click();
  accept().click();
  assert.deepEqual(days(form), original, "a pending retry cannot bypass revalidation");
  h.flush(); await settle();
  assert.deepEqual(requests().at(-1).schedule_preview.operation.targets.positions, [2, 3, 4]);
  accept().click(); await settle();
  assert.deepEqual(days(form), ["7", "12", "14", "14", "14", "28"]);
  button(form, "日数を戻す").click(); await settle();
  assert.deepEqual(days(form), original);
  assert.equal(one.inputs.started_on.value, "");

  // An individual edit compares against the original field value, even after several keystrokes.
  const field = two.inputs.days;
  field.focus();
  field.dispatchEvent({type: "focusin", bubbles: true});
  h.type(form, "1", field);
  h.type(form, "12", field);
  h.flush(); await settle();
  const direct = requests().at(-1);
  assert.equal(direct.values.lines[1].days, 14);
  assert.deepEqual(direct.schedule_preview.operation.targets.positions, [2, 3, 4]);
  assert.equal(document.activeElement, field);
  const panel = field.closest(".rx-instructions").querySelector(".rx-schedule-impact");
  assert.match(content(panel), /未保存.*剤2・3薬.*減る 2回/s);
  assert.equal(field.value, "12");
  h.type(form, "14", field);
  assert.equal(form.querySelector(".rx-schedule-impact"), null);

  const result = h.run("rxScheduleResult"), sample = projection(direct).data.schedule_preview.lines[1];
  const sent = h.run("rxSubmittedPositions")(grid).sent;
  const compare = (gap, extra = {}) => content(result([{...sample, diff: {...sample.diff, previous_end_diff_days: gap}, ...extra}], sent));
  assert.match(compare(-2), /初回が前回の終了日より2日前/);
  assert.match(compare(3), /前回との空白 2日/);
  for (const gap of [null, 1]) assert.doesNotMatch(compare(gap), /前回/);
  const morning = sample.before.first_dose, evening = {...morning, timing: "evening"};
  const shift = compare(null, {after: {...sample.before, first_dose: evening},
    diff: {comparison_status: "changed", removed_doses: [morning], added_doses: [evening], previous_end_diff_days: null}});
  assert.match(shift, /減る 1回.*増える 1回.*1\/10朝.*14回.*1\/10夕.*14回/s);
  assert.doesNotMatch(shift, /服用予定は同じ/);

  // 朝だけの中止、臨時の追加、期間短縮と交付のみ減少を同じ試算欄で比較する。
  const doses = Array.from({length: 56}, (_, i) => ({
    date: new Date(Date.UTC(2027, 0, 10 + Math.floor(i / 2))).toISOString().slice(0, 10),
    timing: i % 2 ? "evening" : "morning"}));
  const plan = list => ({status: "resolved", first_dose: list[0], last_dose: list.at(-1),
    planned_doses: list.length, dosing_days: new Set(list.map(p => p.date)).size});
  const mixedDoses = [doses, doses.slice(0, 42), doses.filter(p => p.timing !== "morning"),
    [doses[0], {...doses[0], timing: "noon"}, ...doses.slice(1)]].map((after, i) => ({
    position: i + 1, decision: "eligible", reasons: [], before: plan(doses), after: plan(after),
    diff: {comparison_status: i === 0 ? "same" : "changed", removed_doses: doses.filter(p => !after.includes(p)),
      added_doses: after.filter(p => !doses.includes(p))}}));
  const summary = content(result(mixedDoses, sent));
  assert.match(summary, /減る 14回.*56回（服用28日）.*42回（服用21日）/s);
  assert.match(summary, /減る 28回.*1\/10夕.*28回（服用28日）/s);
  assert.match(summary, /増える 1回.*57回（服用28日）/s);
  assert.match(summary, /服用予定は同じ.*56回（服用28日）/s);
  assert.doesNotMatch(summary, /現物確認|再計数|0日分/);
  const unknown = compare(null, {before: {status: "unresolved"}, decision: "hold", reasons: ["comparison_unresolved"],
    diff: {comparison_status: "unresolved", added_doses: [], removed_doses: [], previous_end_diff_days: null}});
  assert.match(unknown, /比較できません.*変更前　未確定.*変更前の開始日が未入力/s);
  assert.doesNotMatch(unknown, /予定は同じ|前回/);

  // A missing start alone still permits a manual entry. A second reason on one
  // medicine must prevent applying the proposal even to the rest of the Rp.
  let conflict = true;
  h.writes[preview] = body => {
    const answer = projection(body);
    if (!body.schedule_preview) return answer;
    const result = answer.data.schedule_preview;
    result.validation.applicable = false;
    for (const row of result.lines.filter(line => line.decision === "eligible")) {
      row.decision = "hold";
      row.before = row.after = {status: "unresolved", starts_on: null};
      row.reasons = ["comparison_unresolved"];
      row.input = {before: {unresolved_reasons: ["start_missing"]}, after: {unresolved_reasons: ["start_missing"]}};
      row.diff = {comparison_status: "unresolved", added_doses: [], removed_doses: [], previous_end_diff_days: null};
      if (conflict && row.position === 8) row.reasons.push("fixed_end_exceeded");
    }
    return answer;
  };
  open(form); select(); omit(0); omit(1); omit(3);
  enter(h, "21");
  h.flush(); await settle();
  assert.match(content(impact()), /まとめて反映できません.*終了日を超えます/s);
  accept().click();
  assert.deepEqual(days(form), original);
  // Re-selecting a blocked course starts a new debounce. An immediate
  // click may request the comparison but cannot write before it returns.
  omit(2);
  mark(2);
  const count = requests().length;
  accept().click();
  accept().click();
  assert.deepEqual(days(form), original);
  h.flush(); await settle();
  assert.equal(requests().length, count + 1);
  assert.match(content(impact()), /まとめて反映できません.*終了日を超えます/s);
  assert.deepEqual(days(form), original);
  conflict = false;
  enter(h, "20");
  h.flush(); await settle();
  assert.match(content(impact()), /服用予定は未確定。日数だけを入力します/);
  accept().click(); await settle();
  assert.deepEqual(days(form), ["7", "14", "14", "20", "14", "28"]);
  assert.equal(grid.rps()[3].inputs.started_on.value, "");
  assert.equal(requests().at(-1).schedule_preview.expected_revision, revision);
  button(form, "日数を戻す").click();
  h.type(form, "", three.inputs.started_on);
  await settle();

  // One dated and three undated Rps still form a single revision-bound edit.
  const missingStart = h.writes[preview];
  let stale = true;
  h.writes[preview] = body => {
    const answer = missingStart(body);
    if (!body.schedule_preview) return answer;
    const result = answer.data.schedule_preview;
    const dated = projection(body).data.schedule_preview.lines;
    result.lines = result.lines.map((line, i) => body.values.lines[i].started_on ? dated[i] : line);
    if (body.schedule_preview.expected_revision && stale) result.validation.stale = true;
    return answer;
  };
  open(form); select(); mark(0); enter(h, "12");
  h.flush(); await settle();
  assert.match(content(impact()), /開始日が未入力の薬.*未確定.*減る 2回/s);
  const mixed = requests().at(-1).schedule_preview;
  assert.equal(mixed.changes.length, 10);
  accept().click(); await settle();
  assert.deepEqual(requests().at(-1).schedule_preview, {...mixed, expected_revision: revision});
  assert.deepEqual(days(form), original);
  assert.equal(grid.bulkDays.value, "12");
  assert.match(content(impact()), /根拠が変わりました/);
  stale = false;
  button(dialog(), "現在の内容で再試算").click(); await settle();
  accept().click(); await settle();
  assert.deepEqual(days(form), ["7", "12", "12", "12", "12", "28"]);
  assert.deepEqual(Array.from(grid.rps(), rp => rp.inputs.started_on.value), ["", "2027-01-10", "", "", "", ""]);
  assert.equal(h.created().length + h.updated().length, 0);
}
module.exports.push(whenPharmacy(collected("1871 転院だけで同じ薬や別の薬の日数・開始日の一括変更を妨げない",
  () => withDialogs(checkTransferDoesNotChangeCourse))));
module.exports.push(whenPharmacy(collected("1783 日数群の試算、選択の変更と版の再照合", () => withDialogs(checkScheduleImpact))));

async function checkScheduleRecheck(h) {
  const form = await copy(h), {grid} = form, preview = "pharmacy/prescription.preview";
  h.type(form, "2027-01-10", grid.rps()[1].inputs.started_on);
  await settle();
  const requests = () => h.posts.flatMap(([, body]) => body.schedule_preview || []);
  const impact = () => content(dialog().querySelector(".rx-schedule-impact"));
  const first = {opaque: ["synthetic-only", {v: 1}]}, second = {opaque: ["synthetic-only", {v: 2}]};
  let stale = true;
  h.writes[preview] = body => {
    const reply = rxChecked(body), result = reply.data.schedule_preview;
    if (!result) return reply;
    result.recheck = stale ? first : second;
    if (stale && body.schedule_preview.expected_revision) {
      Object.assign(result.validation, {stale: true, stale_reasons: ["usage_mismatch", "period_mismatch", "unknown_code"]});
      Object.assign(result, {continued_targets: [{rp_no: 2, positions: [2, 3, 4]}],
        dropped_targets: [{rp_no: 3, positions: [5, 6, 7], reasons: ["history_unchecked"]}], newly_eligible_lines: [{position: 8, rp_no: 4}]});
    }
    return reply;
  };
  open(form); select(); omit(2); omit(3); enter(h, "21");
  h.flush(); await settle();
  const initial = requests().at(-1);
  assert.ok(!Object.hasOwn(initial, "expected_recheck"));
  accept().click(); await settle();
  assert.deepEqual(requests().at(-1), {...initial, expected_revision: "a".repeat(64), expected_recheck: first});
  assert.match(impact(), /反映していません.*薬・用法.*服用期間.*引き続き対象.*剤2.*対象外.*剤3.*新しい候補（未選択）.*剤4.*合成錠D1/s);
  assert.match(impact(), /履歴を照合できません。処方履歴を確認してください/);
  assert.doesNotMatch(impact(), /synthetic-only|unknown_code|history_unchecked/);
  assert.deepEqual(days(form), original);
  assert.equal(grid.bulkDays.value, "21");
  assert.deepEqual(checks(), [true, true, false, false]);
  stale = false;
  button(dialog(), "現在の内容で再試算").click(); await settle();
  assert.deepEqual(requests().at(-1), initial);
  accept().click(); await settle();
  assert.deepEqual(requests().at(-1).expected_recheck, second);
  assert.deepEqual(days(form), ["7", "21", "21", "14", "14", "28"]);
  assert.equal(grid.rps()[2].inputs.started_on.value, "");
  button(form, "日数を戻す").click(); await settle();
  for (const [obj, key, replacement] of [[h.model, "patient", 2], [h.model.meta, "write_level", "read_only"]]) {
    open(form); select(); enter(h, "21");
    h.flush(); await settle();
    assert.ok(impact());
    const previous = obj[key], count = requests().length;
    obj[key] = replacement;
    form.refreshActorRead();
    obj[key] = previous;
    assert.equal(impact(), "");
    accept().click(); await settle();
    assert.equal(requests().length, count);
    assert.deepEqual(days(form), original);
    cancel();
  }
  form.querySelector(".rx-page-find").click();
  h.type(dialog(), "剤3", dialog().querySelector("input"));
  button(dialog(), "開始日を変更").click();
  h.type(dialog(), "2027-01-12", dialog().querySelector("input"));
  h.flush(); await settle();
  const start = requests().at(-1);
  assert.equal(start.operation.kind, "started_on");
  assert.ok(!Object.hasOwn(start, "expected_recheck"));
  button(dialog(), "開始日を反映").click(); await settle();
  assert.deepEqual(requests().at(-1), {...start, expected_revision: "a".repeat(64), expected_recheck: second});
  assert.equal(grid.rps()[2].inputs.started_on.value, "2027-01-12");
  assert.ok(h.posts.every(([, body]) => body.schedule_preview || !JSON.stringify(body).includes("synthetic-only")));
  assert.equal(h.created().length + h.updated().length, 0);
}
module.exports.push(whenPharmacy(collected("1783 反映前だけ試算の根拠を返し、変更後の候補を自動選択しない", () => withDialogs(checkScheduleRecheck))));

async function checkReceptionStart(h) {
  const form = await copy(h), {grid} = form;
  button(form, "受付・処方元").click();
  const band = form.querySelector('[name="start_all"]'), area = band.closest(".rx-recv");
  const type = date => h.type(form, date, band);
  const starts = () => Array.from(grid.rps(), rp => rp.inputs.started_on.value);
  const requests = () => h.posts.flatMap(([, body]) => body.schedule_preview || []);
  const apply = () => button(area, "開始日を反映");
  const impact = () => content(area.querySelector(".rx-schedule-impact"));
  const initial = "2026-12-23", next = "2026-12-25";
  const rows = grid.rps();
  h.type(form, "2026-12-26", rows[3].inputs.started_on);
  h.type(form, "", rows[4].inputs.started_on);
  h.type(form, "", rows[5].inputs.started_on);
  type(initial);
  await settle();
  const original = [initial, initial, initial, "2026-12-26", "", ""];
  assert.deepEqual(starts(), original);
  assert.ok(!grid.bulkStart && !dialog());
  const proof = {opaque: "synthetic-band"};
  let mode = "hold", finish;
  h.writes["pharmacy/prescription.preview"] = body => {
    const reply = rxChecked(body), result = reply.data.schedule_preview;
    if (!result) return reply;
    result.recheck = proof;
    if (mode === "hold") {
      result.validation.applicable = false;
      result.continued_targets = [{positions: [1]}, {positions: [2, 3, 4]}];
      result.dropped_targets = [{positions: [5, 6, 7]}];
      result.newly_eligible_lines = [{position: 8}];
      for (const line of result.lines.slice(4, 7)) Object.assign(line, {decision: "hold", reasons: ["history_unchecked"]});
    } else if (body.schedule_preview.expected_revision) {
      if (mode === "delay") return new Promise(resolve => {finish = () => resolve(reply);});
      if (mode === "stale") {
        Object.assign(result.validation, {stale: true, stale_reasons: ["basis_changed", "drug_changed"]});
        result.removed_target_positions = [99, 8];
        Object.assign(result.lines[0], {decision: "hold", reasons: ["history_unchecked"]});
      }
      if (mode === "revision") result.validation.current_revision = "c".repeat(64);
      if (mode === "proof") result.recheck = {opaque: "other-proof"};
    }
    return reply;
  };
  type("2026-12-20");
  band.listeners.change();
  assert.ok(apply().disabled && band.draftInvalid() && !dialog());
  assert.ok(h.run("rxProblems")(form).some(issue => issue.input === band && issue.text.includes("反映")));
  await h.applyBatch(apply());
  assert.deepEqual(starts(), original);
  assert.equal(requests().length, 1);
  assert.match(impact(), /引き続き対象　剤1、剤2.*自動反映の対象外　剤3.*新しい候補（未選択）.*合成錠D1.*履歴を照合できません/s);
  assert.ok(apply().disabled);
  button(area, "変更を取り消す").click();
  assert.ok(document.activeElement === band && !band.draftInvalid());
  assert.equal(band.value, initial);
  for (mode of ["stale", "revision", "proof", "delay"]) {
    type(next);
    await h.applyBatch(apply(), true);
    const [shown, checked] = requests().slice(-2);
    assert.deepEqual(shown.operation, {kind: "started_on", targets: {positions: [1, 2, 3, 4, 5, 6, 7]}});
    assert.deepEqual(shown.changes, shown.operation.targets.positions.map(position => ({position, started_on: next})));
    assert.deepEqual(checked, {...shown, expected_revision: "a".repeat(64), expected_recheck: proof});
    assert.deepEqual(starts(), original);
    assert.equal(band.value, next);
    if (mode === "delay") {
      h.type(form, "2026-12-24", rows[0].inputs.started_on);
      finish(); await settle();
      assert.deepEqual(starts(), ["2026-12-24", ...original.slice(1)]);
    } else {
      assert.match(impact(), /反映していません/);
      if (mode === "stale") {
        assert.match(impact(), /試算の根拠.*薬の入れ替え.*選択から外れた行（変更前）　99行目、8行目/s);
        assert.match(impact(), /履歴を照合できません。処方履歴を確認してください/);
        assert.ok(h.run("rxProblems")(form).some(issue => issue.input === band));
        assert.doesNotMatch(impact(), /合成錠D1|history_unchecked/);
      }
    }
    button(area, "変更を取り消す").click();
  }
  mode = "ready";
  type(next);
  apply().focus();
  await h.applyBatch(apply(), true);
  assert.deepEqual(starts(), ["2026-12-24", next, next, "2026-12-26", "", ""]);
  assert.ok(document.activeElement === band && !grid.bulkStart && !band.draftInvalid());
  button(area, "開始日を戻す").click();
  assert.deepEqual(starts(), ["2026-12-24", ...original.slice(1)]);
  assert.equal(band.value, initial);
  assert.ok(h.posts.every(([, body]) => body.schedule_preview || !JSON.stringify(body).includes("synthetic-band")));
  assert.equal(h.created().length + h.updated().length, 0);
}
module.exports.push(whenPharmacy(collected("1783 受付の開始日変更は試算の全対象を照合し、個別入力と消去を保つ", () => withDialogs(checkReceptionStart))));

async function checkPendingStartAndDays(h) {
  for (const grouped of [false, true]) {
    const lines = [1, 2].map(n => rxElectronicLine("合成錠" + n, {rp_no: n, drug_code: "69000000" + n,
      days: grouped && n === 2 ? 7 : 14}));
    const form = await copy(h, record(lines)), {grid} = form;
    const band = form.querySelector('[name="start_all"]'), shortcuts = form.querySelector(".rx-shortcuts");
    const problems = () => h.run("rxProblems")(form);
    button(form, "受付・処方元").click();
    h.type(form, "2026-12-23", band);
    h.type(form, "2026-12-25", band);
    h.flush(); await settle();
    assert.ok(grid.bulkStart);
    button(form, "処方内容").click();
    open(form);
    if (grouped) {
      select(); enter(h, "21");
      button(dialog(), "個別に直す").click();
    }
    const pending = grid.bulkDays;
    assert.ok(shortcuts.contains(pending));
    assert.ok(problems().some(issue => issue.input === band));
    button(form, "受付・処方元").click();
    button(form, "変更を取り消す").click();
    assert.equal(band.value, "2026-12-23");
    assert.ok(document.activeElement === band && form.contains(pending));
    assert.ok(problems().some(issue => issue.input === pending));
    button(form, "処方内容").click();
    if (grouped) {
      button(form, "日数の変更に戻る").click();
      assert.equal(grid.bulkDays.value, "21");
      cancel();
    } else {
      open(form);
      assert.ok(document.activeElement === pending && grid.bulkDays === pending);
      button(form, "一括入力をやめる").click();
      assert.ok(!grid.bulkDays && document.activeElement === button(form, "日数だけ違う"));
      open(form);
      h.type(form, "21", grid.bulkDays);
      await h.applyBatch(button(form, "日数を反映"));
      assert.deepEqual(days(form), ["21", "21"]);
    }
    assert.ok(!grid.bulkDays && !grid.bulkStart);
    assert.equal(problems().length, 0);
    assert.ok(grid.rps().every(rp => rp.inputs.started_on.value === "2026-12-23"));
    assert.equal(h.created().length + h.updated().length, 0);
  }
}
module.exports.push(whenPharmacy(collected("1783 受付の開始日変更を取り消しても処方内容で日数を編集できる", () => withDialogs(checkPendingStartAndDays))));
