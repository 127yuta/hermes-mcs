"use strict";
const assert = require("node:assert/strict");
const {button, document, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord, rxElectronicLine} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxStarts() {
  const h = rxWorkspaceHarness();
  try {
    const open = async days => {
      const lines = [rxElectronicLine("合成甲"), rxElectronicLine("合成乙", {rp_no: 2, days}),
        rxElectronicLine("合成隔日", {rp_no: 3, interval_days: 2}),
        rxElectronicLine("合成頓服", {rp_no: 4, form: "2"}), rxElectronicLine("合成外用", {rp_no: 5, form: "3"})];
      const source = rxPreviousRecord({lines, rp_numbers: [1, 2, 3, 4, 5], prep_groups: [], mixes: []});
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      return form;
    };
    const form = await open(7);
    button(form, "同じ内容").click();
    const issued = form.querySelector('[name="issued_on"]');
    assert.equal(document.activeElement, issued);
    button(form, "変わった所を直す").click();
    assert.equal(document.activeElement, form.grid.rows()[0].inputs.drug_name);
    button(form, "日数だけ違う").click();
    h.type(form, "14", form.querySelector('[name="bulk_days"]'));
    button(form, "日数を反映").click();
    assert.equal(JSON.stringify(form.grid.collect().lines.map(line => line.days)), "[14,14,7,null,null]");
    const mixed = await open(8);
    button(mixed, "日数だけ違う").click();
    assert.equal(mixed.querySelector('[name="bulk_days"]'), null);
    assert.equal(document.activeElement, mixed.grid.rps()[0].inputs.days);
    assert.equal(mixed.grid.rps()[1].inputs.days.value, "8");
    h.review(() => null);
    h.type(form, "2026-12-10", issued);
    await button(form, "同じ内容").onclick();
    assert.ok(h.reviews.length);
    assert.equal(h.created().length, 0);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1423 checkRxStarts", checkRxStarts))];
