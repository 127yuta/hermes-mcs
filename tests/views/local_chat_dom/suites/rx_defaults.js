"use strict";
const assert = require("node:assert/strict");
const {button, content, document, find, settle} = require("../runtime");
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
    for (const unreadable of [0, 1]) {
      const section = h.run("rxDefaultsSection")(1, () => true, async path => path === route ? answer :
        {items: [{kind: "prescription", date: "2020-01-03", text: "粉砕", reason: "合成理由"}], unreadable});
      await section.registerReady;
      const history = find(section, node => node.tagName === "details");
      history.open = true;
      await history.ontoggle();
      assert.match(content(history), /粉砕.*合成理由/);
      assert.equal(content(history).includes("読み取れない処方"), unreadable > 0);
    }
    h.answers["hc/pharmacy/prep-changes"] = {items: [
      {kind: "prescription", date: "2020-01-03", text: "粉砕", reason: "合成理由"}], unreadable: 1};
    const management = document.createElement("textarea");
    management.value = "記入済み";
    management.maxLength = 5;
    const evidence = h.run("planPrepChanges")(1, management);
    evidence.open = true;
    await evidence.ontoggle();
    assert.match(content(evidence), /読み取れない処方が1件/);
    assert.equal(management.value, "記入済み");
    const copy = button(evidence, "管理方法に追記");
    copy.click();
    assert.equal(management.value, "記入済み");
    management.maxLength = 200;
    copy.click();
    copy.click();
    assert.equal(management.value, "記入済み\n2020-01-03 処方 粉砕（理由 合成理由）");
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
    assert.match(content(form), /見当たらない薬.*合成材料/);
    assert.equal(draft.mixes.length, 1);
    button(form, "前回の調剤方法に戻す").click();
    assert.equal(form.grid.collect().prep_groups[0].label, "包A");
    assert.equal(form.grid.collect().lines[0].pack_exclusion, "");
    assert.match(content(await open({items: []})), /未登録/);
    assert.match(content(await open(() => {throw new Error();})), /読めません/);
    let finish;
    const pending = await open(() => new Promise(resolve => {finish = resolve;}));
    h.type(pending, "2026-12-10", pending.querySelector('[name="issued_on"]'));
    finish(answer);
    await settle();
    assert.match(content(pending), /入れていません/);
    assert.equal(pending.grid.collect().prep_groups[0].label, "包A");
    const manual = h.run("rxForm")(1, source, () => {}, {copiedFrom: {id: 7, version: 3, patient: h.patient}});
    h.answers[route] = answer;
    await button(manual, "いつもの調剤方法を入れる").onclick();
    assert.equal(manual.grid.collect().lines[0].pack_exclusion, "size");
    const unknown = h.run("rxDefaultPlan")({
      rows: () => manual.grid.rows(), collect: () => ({lines: manual.grid.collect().lines.map(line =>
        ({...line, timings: [], direction: {...line.direction, code: ""}}))}),
      rpOf: () => ({directions: {selected: () => null}}),
    }, values);
    assert.ok(unknown.warnings.some(text => text.includes("区切りを決められない薬")));
    assert.ok(unknown.warnings.some(text => text.includes("写せませんでした")));
    assert.equal(h.created().length, 0);
    assert.equal(h.run("rxForm")(1, source, () => {}).querySelector(".rx-default-bar"), null);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1426 checkRxDefaults", checkRxDefaults))];
