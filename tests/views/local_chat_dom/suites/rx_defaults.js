"use strict";
const assert = require("node:assert/strict");
const {button, settle} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {whenPharmacy, collected} = require("../registry");

async function checkRxDefaults() {
  const h = rxWorkspaceHarness();
  try {
    const source = rxPreviousRecord();
    const values = {packs: [{label: "指定", timings: ["morning"]}], holder: "BOX", print: ["氏名"], drugs: [
      {kind: "exclude", code_system: "mhlw_medicine", drug_code: "690000001", reason: "size", drug_name: "合成薬"},
      {kind: "exclude", code_system: "mhlw_material", drug_code: "690000002", reason: "size", drug_name: "合成材料"}]};
    const answer = {items: [{revision: 1, effective_on: "2020-01-01", values}]};
    const route = "hc/pharmacy/prep-defaults";
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const open = async result => {
      h.answers[route] = result;
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      await form.querySelector(".rx-do").onclick();
      await settle();
      return form;
    };
    const form = await open(answer);
    const draft = form.grid.collect();
    assert.equal(draft.lines[0].pack_exclusion, "size");
    assert.equal(JSON.stringify(draft.prep_groups[0].positions), "[2]");
    assert.match(draft.prep_groups[0].note, /BOX.*氏名/);
    assert.match(form.textContent, /見当たらない薬.*合成材料/);
    assert.equal(draft.mixes.length, 1);
    button(form, "前回の調剤方法に戻す").click();
    assert.equal(form.grid.collect().prep_groups[0].label, "包A");
    assert.equal(form.grid.collect().lines[0].pack_exclusion, "");
    assert.match((await open({items: []})).textContent, /未登録/);
    assert.match((await open(() => {throw new Error();})).textContent, /読めません/);
    let finish;
    const pending = await open(() => new Promise(resolve => {finish = resolve;}));
    h.type(pending, "2026-12-10", pending.querySelector('[name="issued_on"]'));
    finish(answer);
    await settle();
    assert.match(pending.textContent, /入れていません/);
    assert.equal(pending.grid.collect().prep_groups[0].label, "包A");
    assert.equal(h.created().length, 0);
    assert.equal(h.run("rxForm")(1, source, () => {}).querySelector(".rx-default-bar"), null);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1426 checkRxDefaults", checkRxDefaults))];
