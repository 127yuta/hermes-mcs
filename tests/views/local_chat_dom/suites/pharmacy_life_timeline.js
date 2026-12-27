"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);
async function daily() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const route = "hc/pharmacy/life-timeline", day = "2026-12-21";
    const row = {day, scene: "lunch", timing: "noon", drug_name: "合成錠", prescription_id: 3, prescription_version: 4,
      position: 2, start: day, end: "2026-12-24", dose: "合成1錠", usage: "昼食後"};
    h.answers[route] = params => ({patient_id: 1, day: params.day || day, rules: [], exceptions: [],
      items: params.day ? [] : [row, {...row, drug_name: "合成別薬", scene: "unknown", reason: "開始日不明"}]});
    const panel = run("pharmacyLifeTimeline")(1, () => true);
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /昼食.*時刻・担当未確認.*合成錠.*昼食後.*第4版.*2行目.*定時予定に置けない薬.*合成別薬/s);
    assert.doesNotMatch(content(panel), /12:00/);
    const pick = find(panel, n => n.tagName === "select");
    pick.value = "lunch"; pick.onchange();
    assert.doesNotMatch(content(panel), /合成別薬/);
    assert.equal(h.reads.length, 1);
    find(panel, n => n.textContent === "翌日" && n.tagName === "button").onclick();
    await settle();
    assert.equal(h.reads.at(-1)[1].day, "2026-12-22");
    assert.equal(find(panel, n => n.tagName === "select").value, "lunch");
    assert.match(content(panel), /対応する処方を確認できません/);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成錠|昼食/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1593 keeps scene across dates without assigning a clock", daily))];
