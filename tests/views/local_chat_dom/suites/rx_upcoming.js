"use strict";
const assert = require("node:assert/strict");
const {settle, content, button, document, sandbox} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxUpcoming() {
  const h = rxWorkspaceHarness(), original = sandbox.setScreen, applyScope = sandbox.applyScope, page = h.model.page;
  const assignment = h.model.assignmentRevision;
  try {
    const record = rxPreviousRecord({effective_source_id: 8});
    const paper = {kind: "refill", refill_count: 3};
    const source = {patient_id: 1, prescription_id: 7, version: 3, issued_on: record.issued_on, effective_source_id: 8,
      institution: record.institution, department: record.department, fill_basis: {revision: "r1", same_day_count: 1, paper}};
    const choice = {...source, fill_basis: {revision: "r1", same_day: [{prescription_id: 6}], review: true, paper}};
    const row = {patient_id: 1, name: "合成 花子", source, expected: "2026-12-19"};
    h.answers["hc/pharmacy/prescriptions"] = {items: [record], previous: [choice], more: false};
    const offer = async (change = {}, past = false, fields = {}) => {
      const item = {...row, source: {...source, ...change}, ...fields};
      h.answers["hc/pharmacy/expected-overdue"] = {overdue: {patients: [], uncomputable: [],
        upcoming: past ? [] : [item], past_by_source: past ? [{...item, days_past: 1}] : []}};
      const cards = h.run("overdueCard")(() => true);
      await settle();
      return cards[past ? 1 : 0];
    };
    const label = "前回の内容で受け付ける";
    let history, beforeShown;
    h.model.page = {querySelector: () => history};
    sandbox.setScreen = (mode, options) => {
      assert.equal(options.section, "prescriptions");
      h.model.mode = mode;
      history = h.run("rxHistory")(1, () => true);
      beforeShown?.();
      options.onShown("edit");
    };
    const open = async (card, action = label) => {
      history = null;
      await button(card.querySelector(".rx-reception-source"), action).onclick();
      await settle();
      return history?.querySelector(".rx-workspace");
    };
    for (const past of [false, true]) {
      const card = await offer({}, past);
      assert.match(content(card), /合成クリニック.*リフィル 総使用3回.*処方ID 7・同日交付のほかの処方1件/);
      const form = await open(card);
      assert.equal(form.grid.collect().lines.length, 4);
      assert.equal(form.querySelector('[name="issued_on"]').value, "");
    }
    for (const change of [{version: 4}, {effective_source_id: 9}, {prescription_id: 10},
                          {fill_basis: undefined}, {fill_basis: {...source.fill_basis, revision: "r2"}}]) {
      const stale = await open(await offer(change));
      assert.equal(stale.grid.collect().lines.length, 0);
      assert.match(content(stale), /前回の処方が変わりました/);
    }
    for (const patient_id of [2, undefined]) {
      const card = await offer({patient_id});
      assert.doesNotMatch(content(card), /前回の内容で受け付ける|合成クリニック/);
    }
    const select = "前回Doの写し元を選ぶ", switchAll = "全体に切り替えて開く";
    const basis = {prescription_id: 6, issued_on: source.issued_on, days: 28, end: "2026-12-16"};
    const calculation = {prescription_id: 6, fill_basis: {revision: "earlier", same_day_count: 1}};
    const chosenReads = () => h.reads.filter(([path, params]) => path === "hc/pharmacy/prescriptions" && params.id);
    for (const past of [false, true]) {
      const card = await offer(calculation, past, {basis, previous: source});
      assert.match(content(card), /計算のもと　処方ID 6（28日分）[\s\S]*前回Doの写し元.*処方ID 7/);
      const before = chosenReads().length;
      const form = await open(card, select);
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(chosenReads().length, before);
      assert.match(content(document.activeElement), /合成クリニック.*リフィル 総使用3回.*処方ID 7/);
      h.press(form, "Enter");
      await settle();
      assert.equal(chosenReads().at(-1)[1].id, 7);
      assert.equal(form.grid.collect().lines.length, 4);
      assert.equal(document.activeElement.name, "issued_on");
    }
    const foreign = await offer(calculation, false, {basis, previous: {...source, patient_id: 2}});
    assert.doesNotMatch(content(foreign), /写し元|合成クリニック/);
    const mismatch = await open(await offer({...calculation, effective_source_id: 9}, false, {basis, previous: source}), select);
    assert.match(content(mismatch), /前回の処方が変わりました/);
    assert.equal(mismatch.grid.collect().lines.length, 0);
    sandbox.applyScope = async scope => {
      assert.equal(scope, "all");
      Object.assign(h.model, {scope, scopeResolved: null});
      return true;
    };
    const outside = async past => {
      Object.assign(h.model, {scope: "mine", scopeResolved: {patients: [], projects: []}});
      const card = await offer({}, past);
      assert.doesNotMatch(content(card), /合成クリニック|リフィル|同日交付|処方ID 7/);
      const before = chosenReads().length;
      const form = await open(card, switchAll);
      assert.equal(form.grid.collect().lines.length, 0);
      assert.equal(chosenReads().length, before);
      assert.match(content(document.activeElement), /合成クリニック.*リフィル 総使用3回.*同日交付/);
      return form;
    };
    const switched = await outside(false);
    h.press(switched, "Enter");
    await settle();
    assert.equal(switched.grid.collect().lines.length, 4);
    const cancelled = await outside(true);
    h.press(cancelled, "Escape");
    assert.equal(document.activeElement, cancelled.querySelector(".rx-do"));
    assert.equal(cancelled.grid.collect().lines.length, 0);
    const changed = await outside(false);
    h.answers["hc/pharmacy/prescriptions"].previous = [{...choice, fill_basis: {...choice.fill_basis, revision: "r2"}}];
    h.press(changed, "1");
    await settle();
    assert.match(content(changed), /前回の処方が変わったため写していません/);
    assert.equal(changed.grid.collect().lines.length, 0);
    h.answers["hc/pharmacy/prescriptions"].previous = [choice];
    for (const change of [{actor: 2}, {patient: 2}, {patientIdentity: {patient_id: 2}}, {readOnly: true},
                          {assignmentRevision: 2}, {scope: "mine"}, {meta: {...h.model.meta, write_level: "read_only"}}]) {
      const form = await outside(true);
      const before = chosenReads().length;
      const state = Object.fromEntries(Object.keys(change).map(key => [key, h.model[key]]));
      Object.assign(h.model, change);
      h.press(form, "Enter");
      await settle();
      assert.equal(chosenReads().length, before);
      assert.equal(form.grid.collect().lines.length, 0);
      Object.assign(h.model, state);
    }
    const near = await offer();
    for (const change of [{actor: 2}, {patient: 2}, {patientIdentity: {patient_id: 2}}, {readOnly: true}, {scope: "mine"}]) {
      const originalState = Object.fromEntries(Object.keys(change).map(key => [key, h.model[key]]));
      beforeShown = () => Object.assign(h.model, change);
      assert.ok(!await open(near));
      Object.assign(h.model, originalState);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {
    sandbox.setScreen = original;
    sandbox.applyScope = applyScope;
    h.model.assignmentRevision = assignment;
    h.model.page = page;
    h.restore();
  }
}
module.exports = [whenPharmacy(collected("1423 checkRxUpcoming", checkRxUpcoming))];
