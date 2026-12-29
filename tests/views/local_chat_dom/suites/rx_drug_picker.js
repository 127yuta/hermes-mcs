"use strict";
// U04: a search result is never a prescription until the staff picks a product.
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness, RX_TEST_AM} = require("../rx_support");
const search = "hc/pharmacy/drug-search";
const product = (number, strength = "5mg") => ({
  name: "合成錠 " + strength, generic_name: "合成成分", form_code: "1", unit: "錠", code: "69000000" + number,
  code_system: "mhlw_medicine", selection_digest: String(number).repeat(64), adopted: number === 1, recent: number === 2,
});
const result = (...items) => ({status: "active", items, more: 0});

async function checkDrugSearchWaitAndSelection() {
  const h = rxWorkspaceHarness();
  try {
    const pending = [];
    h.answers[search] = params => new Promise(resolve => pending.push({params, resolve}));
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const row = form.grid.rows()[0], name = row.inputs.drug_name;
    const options = row.querySelector(".rx-choices"), status = row.querySelector(".rx-code");
    const key = (key, mods) => h.press(form, key, mods);
    const noChoice = () => {
      assert.equal(document.activeElement, name);
      assert.equal(row.inputs.drug_code.value, "");
      assert.equal(row.inputs.code_system.value, "");
      assert.equal(row.selectionDigest, null);
      assert.equal(row.inputs.unit.value, "");
      assert.equal(row.manualEntry(), false);
    };
    name.focus();
    h.type(form, "合");
    name.listeners.compositionstart();
    h.type(form, "ごう");
    key("Enter");
    key("Enter", {keyCode: 229});
    h.flush();
    assert.equal(pending.length, 0);
    noChoice();
    name.value = "合成 ５ｍｇ";
    name.listeners.compositionend();
    h.type(form, name.value);
    key("Enter", {keyCode: 229});
    assert.equal(pending.length, 0);
    assert.ok(key("Enter").defaultPrevented);
    assert.equal(pending.length, 1, "Enter flushes only the waiting debounce");
    assert.equal(pending[0].params.q, "合成 ５ｍｇ");
    assert.equal(pending[0].params.prescription, "1");
    assert.match(status.textContent, /検索しています/);
    for (const repeat of [true, false, false]) key("Enter", {repeat});
    h.flush();
    noChoice();
    assert.equal(pending.length, 1);
    h.type(form, "合成錠");
    key("Enter");
    assert.equal(pending.length, 2);
    const items = [product(1), product(2, "50mg"), product(3, "０．１２５ｍｇ"),
      ...[4, 5, 6, 7, 8].map(i => product(i, i + "mL"))];
    pending[1].resolve(result(...items));
    await settle();
    pending[0].resolve(result(product(9, "100mg")));
    await settle();
    h.type(form, name.value);
    key("Enter"); key("Enter");
    noChoice();
    assert.equal(pending.length, 2);
    assert.equal(options.children.length, 8);
    assert.equal(name.getAttribute("aria-expanded"), "true");
    assert.equal(name.getAttribute("aria-activedescendant"), null);
    assert.match(status.textContent, /候補8件/);
    assert.equal(status.getAttribute("role"), "status");
    const [one, two, three] = options.children;
    assert.equal(one.querySelector("strong").textContent, "5mg");
    assert.equal(two.querySelector("strong").textContent, "50mg");
    assert.equal(three.querySelector("strong").textContent, "０．１２５ｍｇ");
    assert.match(two.getAttribute("aria-label"), /合成錠 50mg.*錠.*内用.*最近/);
    assert.doesNotMatch(two.getAttribute("aria-label"), /69000000/);
    key("ArrowUp");
    const last = options.lastChild;
    assert.equal(name.getAttribute("aria-activedescendant"), last.id);
    assert.equal(last.scrollOptions.block, "nearest");
    key("ArrowDown"); key("ArrowDown");
    assert.equal(two.getAttribute("aria-selected"), "true");
    key("Enter", {repeat: true});
    noChoice();
    key("Enter");
    assert.equal(row.inputs.drug_code.value, items[1].code);
    assert.equal(row.selectionDigest, items[1].selection_digest);
    assert.equal(row.inputs.unit.value, "錠");
    assert.match(content(row.parts.marks), /未採用/);
    assert.equal(document.activeElement, row.inputs.amount);
    assert.equal(form.grid.rps()[0].inputs.form.value, "");
    assert.equal(options.children.length, 0);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}

async function checkDrugSearchScopeAndRecovery() {
  const h = rxWorkspaceHarness();
  try {
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const row = form.grid.rows()[0], name = row.inputs.drug_name, status = row.querySelector(".rx-code");
    const choices = row.querySelector(".rx-choices");
    const run = async value => {
      name.focus();
      h.type(form, value);
      h.flush();
      await settle();
    };
    let finish;
    h.answers[search] = () => new Promise(resolve => {finish = resolve;});
    for (const change of ["patient", "actor", "edit", "form", "query", "blur", "removed"]) {
      await run("合成" + change);
      if (change === "patient") h.model.patient = 2;
      if (change === "actor") h.model.actor = 2;
      if (change === "edit") h.type(form, "変更", row.more.comment);
      if (change === "form") form.actorTurn++;
      if (change === "query") name.value = "別の合成薬";
      if (change === "blur") name.listeners.blur();
      if (change === "removed") row.isConnected = false;
      finish(result(product(1)));
      await settle();
      assert.equal(choices.children.length, 0, change);
      assert.equal(row.inputs.drug_code.value, "");
      assert.equal(status.textContent, "");
      h.model.patient = h.model.actor = 1;
      row.isConnected = true;
    }
    h.answers[search] = result(product(1));
    // The real route's kana and width matching is covered by test_pharmacy_drug_search.py.
    for (const [query, leave] of [["みほん ５", "Tab"], ["ﾐﾎﾝ 5", "Escape"], ["ミホン　５％", "blur"]]) {
      await run(query);
      assert.equal(h.reads.filter(([kind]) => kind === search).at(-1)[1].q, query);
      assert.equal(choices.children.length, 1);
      h.press(form, "Enter");
      assert.equal(choices.children.length, 1);
      h.press(form, "ArrowDown");
      const late = choices.firstChild;
      if (leave === "blur") name.listeners.blur();
      else h.press(form, leave);
      late.click();
      assert.equal(choices.children.length, 0);
      assert.equal(row.dataset.code, "");
      assert.equal(name.value, query);
    }
    await run("後で編集");
    h.type(form, "再編集", row.more.comment);
    choices.firstChild.click();
    assert.equal(row.dataset.code, "");
    assert.equal(choices.children.length, 0);
    h.answers[search] = result();
    await run("未収載");
    const retry = button(row, "再検索");
    assert.ok(retry.hidden);
    assert.match(status.textContent, /候補なし/);
    assert.equal(name.value, "未収載");
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === name));
    h.answers[search] = () => {throw new Error("synthetic");};
    await run("再試行");
    assert.match(status.textContent, /検索できません/);
    assert.ok(!retry.hidden);
    assert.equal(row.manualEntry(), false);
    h.answers[search] = result(product(1));
    retry.click();
    await settle();
    assert.equal(name.value, "再試行");
    assert.equal(document.activeElement, name);
    assert.equal(choices.children.length, 1);
    assert.ok(retry.hidden);
    choices.firstChild.click();
    assert.equal(row.dataset.code, product(1).code);
  } finally {h.restore();}
}

async function checkDrugChangeAndCancel() {
  const h = rxWorkspaceHarness();
  try {
    const record = rxPreviousRecord({period_confirmed_at: null});
    record.prep_groups[0].kind = "crush";
    const form = h.run("rxForm")(1, record, () => {});
    await settle();
    const [row, , mixed] = form.grid.rows();
    const name = row.inputs.drug_name, pick = async (row, item) => {
      h.answers[search] = result(item);
      await row.reselectDrug();
      row.querySelector(".rx-choices").firstChild.click();
    };
    await pick(row, product(1));
    row.amountCheck.click();
    h.type(form, "g", row.more.standard_unit);
    h.type(form, "2", row.more.conversion);
    const drug = () => h.run("rxDrugValues")(row), before = drug();
    name.focus();
    name.listeners.compositionstart();
    h.type(form, "変換中の薬");
    assert.equal(row.composingDrug, true);
    assert.ok(h.run("rxProblems")(form).some(issue => issue.input === name));
    name.value = before.drug_name;
    name.listeners.compositionend();
    assert.equal(row.composingDrug, false);
    assert.deepEqual(drug(), before);
    h.type(form, "別の合成薬");
    h.press(form, "Escape");
    assert.equal(name.value, "別の合成薬");
    assert.equal(row.dataset.code, "");
    assert.equal(row.dataset.adopted, "");
    assert.equal(row.selectedProduct, null);
    assert.equal(drug().selection_digest, undefined);
    assert.equal(row.dataset.masterUnit, "");
    assert.ok(row.amountCheck.disabled);
    h.type(form, before.drug_name);
    assert.equal(row.dataset.code, "", "typing the old spelling is not a selection");
    button(row, "元の薬に戻す").click();
    assert.deepEqual(drug(), before);
    assert.equal(row.amountCheck, null);
    assert.equal(row.dataset.adopted, "1");
    assert.equal(document.activeElement, name);
    h.type(form, "合成錠 50mg");
    await pick(row, {...product(2, "50mg"), unit: "g"});
    assert.equal(drug().selection_digest, product(2).selection_digest);
    assert.equal(row.dataset.adopted, "0");
    assert.equal(row.dataset.masterUnit, "g");
    assert.equal(row.inputs.amount.value, before.dosage.amount);
    assert.equal(row.inputs.unit.value, "錠", "the existing number cannot be silently relabelled");
    assert.equal(row.masterUnitFilled, false);
    assert.equal(row.more.standard_unit.value, "");
    assert.equal(row.more.conversion.value, "");
    assert.match(content(row.querySelector(".rx-review-note")), /力価区分.*単位.*粉砕/);
    row.amountCheck.click();
    assert.equal(document.activeElement, row.inputs.unit);
    assert.ok(row.amountCheck);
    h.type(form, "g", row.inputs.unit);
    row.amountCheck.click();
    assert.equal(row.amountCheck, null);
    await pick(mixed, {...product(4), unit: "g"});
    assert.match(content(mixed.querySelector(".rx-review-note")), /混合/);
    assert.ok(form.grid.mixPlan().changes.has(1));
  } finally {h.restore();}
}

async function checkReadManualDrugCodePaste() {
  const h = rxWorkspaceHarness();
  try {
    const code = "9990000F9999";
    for (const paste of [true, false]) {
      const area = document.createElement("div");
      const line = rxElectronicLine("", {code_system: "", drug_code: "", amount: "2", unit: "g", potency: "2"});
      Object.assign(line.dosage, {standard_unit: "mg", conversion: "3"});
      const draft = {read_id: "synthetic", source_kind: "techo", source_version: "08", date_basis: "dispensed",
        dispensed_on: "2026-12-20", record: {issued_on: "", lines: [line], direction_masters: {[RX_TEST_AM.code]: RX_TEST_AM}},
        checks: [{kind: "drug", line: 1, read: "合成薬"}]};
      h.run("rxReadQueue")(area, [draft], () => {}, () => true, 1);
      assert.equal(area.querySelector("form"), null);
      button(area, "新しい処方として入力する").click();
      await settle();
      const form = area.querySelector("form"), row = form.grid.rows()[0];
      h.type(form, "2026-12-19", form.querySelector('[name="issued_on"]'));
      const {drug_name, code_system, drug_code, amount, unit, potency} = row.inputs;
      assert.ok(form.readOriginal(row));
      h.type(form, "合成未収載薬", drug_name);
      button(row, "候補にない薬").click();
      assert.equal(document.activeElement, code_system);
      const missing = () => h.run("rxProblems")(form).map(issue => issue.input);
      assert.ok(missing().includes(code_system) && missing().includes(drug_code));
      h.type(form, "yj", code_system);
      assert.ok(missing().includes(drug_code));
      if (!paste) for (let i = 1; i < code.length; i++) h.type(form, code.slice(0, i), drug_code);
      h.type(form, code, drug_code);
      assert.equal(row.selectionDigest, null);
      assert.equal(row.inputs.drug_code.value, code);
      assert.equal(amount.value, "2");
      assert.equal(unit.value, "g");
      assert.equal(potency.value, "");
      assert.equal(row.more.standard_unit.value, "");
      assert.equal(row.more.conversion.value, "");
      assert.ok(row.amountCheck && missing().includes(row.amountCheck));
      await form.onsubmit({preventDefault() {}});
      assert.equal(h.created().length, 0);
      row.amountCheck.click();
      assert.equal(document.activeElement, potency);
      h.type(form, "1", potency);
      row.amountCheck.click();
      assert.equal(row.amountCheck, null);
    }
  } finally {h.restore();}
}

module.exports = [checkDrugSearchWaitAndSelection, checkDrugSearchScopeAndRecovery,
  checkDrugChangeAndCancel, checkReadManualDrugCodePaste].map(check => whenPharmacy(collected(check.name, check)));
