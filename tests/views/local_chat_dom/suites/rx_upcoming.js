"use strict";
const assert = require("node:assert/strict");
const {settle, content, button, sandbox} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxUpcoming() {
  const h = rxWorkspaceHarness(), original = sandbox.setScreen, page = h.model.page;
  try {
    const source = rxPreviousRecord({effective_source_id: 8});
    const row = {patient_id: 1, name: "合成 花子", source, expected: "2026-12-19"};
    h.answers["hc/pharmacy/expected-overdue"] = {overdue: {patients: [], uncomputable: [], upcoming: [row]}};
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const [near] = h.run("overdueCard")(() => true);
    await settle();
    assert.match(content(near), /合成クリニック/);
    const history = h.run("rxHistory")(1, () => true);
    h.model.page = {querySelector: () => history};
    sandbox.setScreen = (mode, options) => {
      assert.equal(options.section, "prescriptions");
      h.model.mode = mode;
      options.onShown("edit");
    };
    button(near, "前回の内容で受け付ける").click();
    await settle();
    const form = history.querySelector(".rx-workspace");
    assert.equal(form.grid.collect().lines.length, 4);
    assert.equal(form.querySelector('[name="issued_on"]').value, "");
    for (const change of [{version: 4}, {effective_source_id: 9}, {prescription_id: 10}]) {
      const stale = h.run("rxForm")(1, null, () => {}, {doFrom: {...source, ...change}});
      await settle();
      assert.equal(stale.grid.collect().lines.length, 0);
      assert.match(content(stale), /前回の処方が変わりました/);
    }
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {sandbox.setScreen = original; h.model.page = page; h.restore();}
}
module.exports = [whenPharmacy(collected("1423 checkRxUpcoming", checkRxUpcoming))];
