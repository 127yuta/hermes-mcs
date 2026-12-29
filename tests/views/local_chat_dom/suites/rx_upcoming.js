"use strict";
const assert = require("node:assert/strict");
const {settle, content, button, sandbox} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxUpcoming() {
  const h = rxWorkspaceHarness(), original = sandbox.setScreen, page = h.model.page;
  try {
    const record = rxPreviousRecord({effective_source_id: 8});
    const paper = {kind: "refill", refill_count: 3};
    const source = {patient_id: 1, prescription_id: 7, version: 3, issued_on: record.issued_on, effective_source_id: 8,
      institution: record.institution, department: record.department, fill_basis: {revision: "r1", same_day_count: 1, paper}};
    const choice = {...source, fill_basis: {revision: "r1", same_day: [{prescription_id: 6}], review: true, paper}};
    const row = {patient_id: 1, name: "合成 花子", source, expected: "2026-12-19"};
    h.answers["hc/pharmacy/prescriptions"] = {items: [record], previous: [choice], more: false};
    const offer = async (change = {}, past = false) => {
      const item = {...row, source: {...source, ...change}};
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
    const open = async card => {
      history = null;
      button(card, label).click();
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
    const near = await offer();
    for (const change of [{actor: 2}, {patient: 2}, {patientIdentity: {patient_id: 2}}, {readOnly: true}, {scope: "mine"}]) {
      const originalState = Object.fromEntries(Object.keys(change).map(key => [key, h.model[key]]));
      beforeShown = () => Object.assign(h.model, change);
      assert.ok(!await open(near));
      Object.assign(h.model, originalState);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {sandbox.setScreen = original; h.model.page = page; h.restore();}
}
module.exports = [whenPharmacy(collected("1423 checkRxUpcoming", checkRxUpcoming))];
