"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxChecked, RX_TEST_AM} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

function draft(id = "one") {
  return {read_id: id, dispensed_on: "2026-12-20", record: {
    issued_on: "2026-12-20", institution: "合成医院", department: "", prescriber: "", prescription_kind: "",
    lines: [rxElectronicLine("合成錠", {selection_digest: "d".repeat(64)})], product_units: {"1": "錠"}},
    checks: [{kind: "issued_on"}, {kind: "patient"}, {kind: "usage", rp: 1, read: "合成の用法", source: "mapping"}]};
}

async function checkReadReview() {
  const crypto = sandbox.crypto;
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    sandbox.crypto = {randomUUID: () => "00000000-0000-4000-8000-000000000001"};
    const first = draft(), second = draft("two");
    first.record.direction_masters = {[RX_TEST_AM.code]: RX_TEST_AM};
    second.voided_before = true;
    second.checks.push({kind: "unknown", count: 3}, {kind: "drug_conflict", line: 1, read: "合成薬A", master: "合成薬B"},
      {kind: "potency", line: 1}, {kind: "future", line: 1}, {kind: "quantity", rp: 1, read: "2回分"});
    Object.assign(second.checks[2], {source: null, candidate: RX_TEST_AM});
    h.run("rxReadQueue")(area, [first, second], () => assert.fail("one draft remains"), () => true, 1);
    await settle();
    const form = area.querySelector("form"), panel = form.querySelector(".rx-read-review");
    assert.equal(form.grid.rps()[0].directions.selected().per_day, 1);
    assert.doesNotMatch(content(panel), /以前に登録して/);
    assert.match(content(area), /未保存の処方が1件/);
    assert.match(content(panel), /患者を確かめてください/);
    const save = button(form, "内容を確認");
    const send = () => form.onsubmit({preventDefault() {}});
    const [issued, patient, usage, remember] = panel.querySelectorAll("input");
    assert.ok(save.disabled && remember.disabled);
    const confirm = box => {assert.ok(!box.disabled); box.checked = true; box.onchange();};
    confirm(patient); confirm(usage);
    button(panel, "交付日（調剤日を仮に入れています）").onclick();
    const date = form.querySelector('[name="issued_on"]');
    assert.equal(document.activeElement, date);
    h.press(form, "Enter", {ctrlKey: true});
    h.press(form, "Enter", {altKey: true});
    await [...form.querySelectorAll(".rx-menu-item")].find(item => content(item).includes("確かめて登録")).onclick();
    await send();
    assert.equal(h.posts.length, 0);
    confirm(issued);
    assert.ok(!save.disabled);
    h.type(form, "2026-12-19", date);
    assert.ok(!issued.checked && save.disabled);
    confirm(issued);
    h.writes["pharmacy/prescription.preview"] = body => rxChecked(body, {duplicate: {issued_on: "2026-12-19", prescription_id: 23}});
    h.review(() => false);
    await send();
    assert.equal(h.created().length, 0);
    assert.equal(h.reviews.length, 1);
    assert.match(content(panel), /処方ID 23/);
    assert.ok(h.reviews[0].fields.some(([key, text]) => key === "重複の確認" && text.includes("処方ID 23")));
    h.review(options => options.collect ? options.collect() : true);
    h.writes["pharmacy/prescription.create"] = ({values}) => h.created().length === 1 ? {unknown: true} : ({ok: true, data: {record: {...values,
      prescription_id: 100, version: 1, entry_method: "read", dispensed_on: first.dispensed_on, rp_numbers: [1]}}});
    await send();
    await settle();
    const retry = form.querySelector(".rx-resend");
    assert.ok(!retry.hidden);
    await retry.onclick();
    await settle();
    const body = h.created()[0][1];
    assert.deepEqual(h.created()[1][1], body);
    assert.equal(body.values.issued_on, "2026-12-19");
    assert.equal(body.values.lines[0].selection_digest, "d".repeat(64));
    assert.deepEqual(body.read, {id: "one", checks: [{kind: "issued_on"}, {kind: "patient"}, {kind: "usage", rp: 1}],
      row_ids: [1], excluded: [], remember: []});
    assert.deepEqual(body.read, h.posts.find(([path]) => path.endsWith("prescription.preview"))[1].read);
    button(area, "次の処方を開く（未保存 1件）").onclick();
    const next = area.querySelector("form"), row = next.grid.rows()[0];
    assert.equal(row.inputs.drug_name.value, "");
    assert.equal(row.inputs.potency.value, "");
    assert.equal(next.grid.rps()[0].directions.direction().code, "");
    assert.match(content(next), /以前に登録して取り消した処方があります/);
    assert.match(content(next), /読み取れない項目.*3件/s);
    assert.match(content(next), /候補/);
    assert.match(content(next), /合成薬A.*合成薬B/);
    assert.match(content(next), /2回分/);
    button(next, "読取1行目 確かめてください").onclick();
    assert.equal(document.activeElement, row.inputs.drug_name);
    assert.equal(h.created().length, 2);
  } finally {if (crypto === undefined) delete sandbox.crypto; else sandbox.crypto = crypto; h.restore();}
}

async function checkReadRows() {
  const h = rxWorkspaceHarness();
  try {
    const d = draft();
    d.checks[2].source = null;
    d.checks.push({kind: "potency", line: 2});
    d.record.lines.push(rxElectronicLine("合成錠B", {drug_code: "690000002"}));
    const form = h.run("rxForm")(1, d.record, () => {});
    const grid = form.grid, review = h.run("rxReadReview")(form, d, () => review.remaining());
    const [a, b] = grid.rows();
    review.remaining();
    assert.equal(review.request().checks.length, 0);
    const potency = review.panel.querySelectorAll("input")[4];
    potency.checked = true;
    potency.onchange();
    assert.deepEqual(Array.from(review.request().checks, c => [c.kind, c.line]), [["potency", 2]]);
    const remember = review.panel.querySelectorAll("input")[3];
    assert.deepEqual(Array.from(review.request().remember), [1]);
    remember.checked = false; remember.onchange();
    assert.equal(review.request().remember.length, 0);
    grid.insertRow(grid.rpOf(a), a, null, rxElectronicLine("合成錠C", {drug_code: "690000003"}));
    grid.moveRow(a, null);
    assert.deepEqual(Array.from(review.request().row_ids), [null, 2, 1]);
    grid.removeRow(b);
    review.remaining();
    assert.deepEqual(Array.from(review.request().excluded), [2]);
    assert.equal(review.request().checks.length, 0);
    assert.match(content(review.panel), /2行目を外すことを確認/);
    grid.undo();
    review.remaining();
    assert.deepEqual(Array.from(review.request().row_ids), [null, 2, 1]);
    assert.equal(review.request().excluded.length, 0);
    assert.equal(review.request().checks.length, 0);
  } finally {h.restore();}
}

async function checkReadQuantity() {
  const h = rxWorkspaceHarness();
  try {
    const d = draft();
    d.record.lines = [rxElectronicLine("合成外用薬", {form: "3", days: null})];
    d.checks = [{kind: "issued_on"}, {kind: "quantity", rp: 1, read: "2調剤"}, {kind: "unknown", count: 2}];
    const form = h.run("rxForm")(1, d.record, () => {});
    const review = h.run("rxReadReview")(form, d, () => {});
    assert.equal(review.remaining(), 3);
    for (const box of review.panel.querySelectorAll("input")) {
      assert.ok(!box.disabled);
      box.checked = true;
    }
    assert.equal(review.remaining(), 0);
    assert.equal(form.grid.rps()[0].inputs.days.value, "");
    assert.equal(review.request().checks[2].kind, "unknown");
    form.grid.rps()[0].inputs.form.value = "1";
    assert.equal(review.remaining(), 1);
    assert.deepEqual(Array.from(review.request().checks, c => c.kind), ["issued_on", "unknown"]);
    d.checks = [{kind: "issued_on"}, {kind: "amount", line: 1, read: "用量不明 × 3 ＝ 総量を入力してください"}];
    const amount = form.grid.rows()[0].inputs.amount;
    amount.value = "";
    const total = h.run("rxReadReview")(form, d, () => {});
    total.remaining();
    const box = total.panel.querySelectorAll("input")[1];
    assert.ok(box.disabled);
    amount.value = "30";
    total.remaining();
    assert.ok(!box.disabled);
    box.checked = true;
    assert.equal(total.request().checks[0].kind, "amount");
  } finally {h.restore();}
}

async function checkReadFailure() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    h.run("rxReadQueue")(area, [draft()], () => assert.fail("not registered"), () => true, 1);
    await settle();
    const form = area.querySelector("form"), panel = form.querySelector(".rx-read-review");
    for (const box of panel.querySelectorAll("input")) {
      if (!box.disabled) {box.checked = true; box.onchange();}
    }
    for (const [error, pattern] of [["read_rows", /外した行/], ["read_unconfirmed", /確認が不足/],
      ["version_conflict", /用法の対応.*撮り直し/]]) {
      h.writes["pharmacy/prescription.preview"] = () => ({ok: false, data: {error}});
      await form.onsubmit({preventDefault() {}});
      assert.match(content(form), pattern);
    }
    assert.ok(button(form, "内容を確認").disabled);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkReadMappings() {
  const h = rxWorkspaceHarness();
  try {
    const item = {mapping_id: 1, version: 3, source_text: "合成の用法", usage_name: RX_TEST_AM.name, current: true};
    h.answers["hc/pharmacy/read-mappings"] = {items: [item]};
    const card = h.run("rxReadMappings")(() => true);
    await button(card, "一覧を開く").onclick();
    assert.match(content(card), /合成の用法/);
    h.review(() => false);
    await button(card, "外す").onclick();
    assert.equal(h.posts.length, 0);
    h.review(() => true);
    h.writes["pharmacy/read-mapping.remove"] = body => {
      assert.equal(body.id, 1);
      assert.equal(body.expected_version, 3);
      item.removed_at = 1000;
      return {ok: true, data: {record: item}};
    };
    await button(card, "外す").onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    assert.doesNotMatch(content(card), /合成の用法/);
  } finally {h.restore();}
}

// 処方箋のコード（#1424）: 交付日はコードの値で調剤日は無い。患者を絞った起動では用法を覚えない。
// 調剤グループの初期値は入力欄に入り、薬名の違いと指示は読んだ文字と一緒に確かめる所に出る。
async function checkPrescriptionCodeReview() {
  const h = rxWorkspaceHarness(), area = document.createElement("div");
  try {
    const item = draft("rx");
    Object.assign(item, {dispensed_on: null, can_remember: false});
    item.record.prep_groups = [{group_no: 1, kind: "one_pack", label: "", timings: [], note: "", positions: [1]}];
    item.checks = [{kind: "issued_on", issued_on: "2026-12-20"}, {kind: "usage", rp: 1, read: "合成の用法", source: "mapping", per_day: 1},
      {kind: "drug_name", line: 1, read: "合成錠B", master: "合成錠"}, {kind: "same_paper", count: 2},
      {kind: "instruction", read: "一包化"}];
    item.record.direction_masters = {[RX_TEST_AM.code]: RX_TEST_AM};
    let closed = false;
    h.run("rxReadQueue")(area, [item], () => {closed = true;}, () => true, 1);
    await settle();
    const panel = area.querySelector(".rx-read-review");
    assert.match(content(panel), /交付日（コードの値）/);
    assert.doesNotMatch(content(panel), /この用法を覚える|調剤日を仮に/);
    assert.match(content(panel), /読んだ薬名とマスターの薬名を見比べる.*読取 合成錠B.*マスター 合成錠/s);
    assert.match(content(panel), /処方の指示（一包化・粉砕・分割など）を確かめる.*読取 一包化/s);
    assert.match(content(panel), /読取 1日1回/);
    assert.match(content(panel), /2枚の写真のコードが同じ紙のものか/);
    assert.equal(panel.querySelectorAll("input").length, item.checks.length);
    const form = area.querySelector("form");
    assert.deepEqual(Array.from(form.grid.collect().prep_groups, group => [group.kind, Array.from(group.positions)]),
      [["one_pack", [1]]]);
    const boxes = [...panel.querySelectorAll("input")];
    for (const box of boxes.slice(0, -1)) {
      assert.ok(!box.disabled);
      box.checked = true;
      box.onchange();
    }
    assert.ok(button(form, "内容を確認").disabled);
    const instruction = boxes.at(-1);
    assert.ok(!instruction.disabled);
    instruction.checked = true;
    instruction.onchange();
    assert.match(content(panel), /確認が済みました/);
    h.writes["pharmacy/prescription.create"] = ({values}) => ({ok: true, data: {record: {...values,
      prescription_id: 101, version: 1, entry_method: "read", dispensed_on: null, rp_numbers: [1]}}});
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, 1);
    assert.deepEqual(h.created()[0][1].read.checks.slice(-2), [{kind: "same_paper"}, {kind: "instruction"}]);
    assert.ok(closed);
  } finally {h.restore();}
}

module.exports = [whenPharmacy(collected("1429 checkReadMappings", checkReadMappings)),
  whenPharmacy(collected("1424 checkPrescriptionCodeReview", checkPrescriptionCodeReview)),
  whenPharmacy(collected("1429 checkReadReview", checkReadReview)),
  whenPharmacy(collected("1429 checkReadQuantity", checkReadQuantity)),
  whenPharmacy(collected("1429 checkReadFailure", checkReadFailure)),
  whenPharmacy(collected("1429 checkReadRows", checkReadRows))];
