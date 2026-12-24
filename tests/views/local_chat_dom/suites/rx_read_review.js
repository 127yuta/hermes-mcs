"use strict";
const assert = require("node:assert/strict");
const {sandbox, document, content, button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxElectronicLine, RX_TEST_AM} = require("../rx_support");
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
    second.checks.push({kind: "drug_conflict", line: 1, read: "合成薬A", master: "合成薬B"},
      {kind: "potency", line: 1}, {kind: "future", line: 1}, {kind: "quantity", rp: 1, read: "2回分"});
    Object.assign(second.checks[2], {source: null, candidate: RX_TEST_AM});
    h.run("rxReadQueue")(area, [first, second], () => assert.fail("one draft remains"), () => true, 1);
    await settle();
    const form = area.querySelector("form"), panel = form.querySelector(".rx-read-review");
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
    await form.querySelectorAll(".rx-menu-item").find(item => content(item).includes("確かめて登録")).onclick();
    await send();
    assert.equal(h.posts.length, 0);
    confirm(issued);
    assert.ok(!save.disabled);
    h.type(form, "2026-12-19", date);
    assert.ok(!issued.checked && save.disabled);
    confirm(issued);
    h.review(() => false);
    await send();
    assert.equal(h.created().length, 0);
    assert.equal(h.reviews.length, 1);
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
    assert.match(content(next), /候補/);
    assert.match(content(next), /合成薬A.*合成薬B/);
    assert.match(content(next), /2回分/);
    button(next, "読取1行目 確かめてください").onclick();
    assert.equal(document.activeElement, row.inputs.drug_name);
    assert.equal(h.created().length, 2);
  } finally {sandbox.crypto = crypto; h.restore();}
}

async function checkReadRows() {
  const h = rxWorkspaceHarness();
  try {
    const d = draft();
    d.checks[2].source = null;
    d.record.lines.push(rxElectronicLine("合成錠B", {drug_code: "690000002"}));
    const form = h.run("rxForm")(1, d.record, () => {});
    const grid = form.grid, review = h.run("rxReadReview")(form, d, () => review.remaining());
    const [a, b] = grid.rows();
    review.remaining();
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
    assert.match(content(review.panel), /2行目を外すことを確認/);
    grid.undo();
    review.remaining();
    assert.deepEqual(Array.from(review.request().row_ids), [null, 2, 1]);
    assert.equal(review.request().excluded.length, 0);
  } finally {h.restore();}
}

async function checkReadMappings() {
  const h = rxWorkspaceHarness();
  try {
    const item = {mapping_id: 1, version: 3, source_text: "合成の用法", usage_name: RX_TEST_AM.name, current: true};
    h.answers["hc/pharmacy/read-mappings"] = {items: [item]};
    // The settings page takes its pharmacy cards from the module; the mappings need the switch and the whole office.
    const cards = (enabled, officeWide) => {
      h.run("hc").officeWide = officeWide;
      return h.run("hc.modules.pharmacy").officeSettings({"pharmacy.read.enabled": {value: enabled}}, () => true)
        .map(node => content(node));
    };
    const wide = h.run("hc").officeWide;
    for (const [enabled, office, count] of [[true, true, 2], [false, true, 1], [true, false, 1]]) {
      const shown = cards(enabled, office);
      assert.equal(shown.length, count);
      assert.match(shown[0], /報告の点検表/);
      if (count === 2) assert.match(shown[1], /用法の対応/);
    }
    h.run("hc").officeWide = wide;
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

module.exports = [whenPharmacy(collected("1429 checkReadMappings", checkReadMappings)),
  whenPharmacy(collected("1429 checkReadReview", checkReadReview)),
  whenPharmacy(collected("1429 checkReadRows", checkReadRows))];
