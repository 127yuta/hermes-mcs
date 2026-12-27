"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find, findAll} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);
async function living() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const route = "hc/pharmacy/life-support", day = "2026-12-21";
    const rule = {patient_id: 1, rule_id: 5, version: 1, current: true, starts_on: day, ends_on: "", weekdays: [0, 1],
      scene: "lunch", time_band: "irregular", place: "合成施設", role: "carry", supporter: "合成 一郎", source: "家族から"};
    const closure = {day, status: "confirmed", kind: "closed", current: true, reason: "合成の休業",
      exception_id: 3, version: 1, rule_id: 5, rule_version: 1, scene: "lunch", place: "合成施設", role: "carry"};
    const data = {exceptions: [closure], changes: [closure], patient_id: 1, day, rules: [rule], items: [rule], supporters: [], facts: [], external: [], revision: 5};
    h.answers[route] = params => ({...data, day: params.day || day, items: params.day ? [] : [{...rule, supporter: "", changed: true, exceptions: [closure]}], exceptions: params.day ? [] : [closure]});
    const panel = run("pharmacyLife")(1, () => true);
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /昼食.*不定.*合成施設.*持参.*合成 一郎/);
    assert.match(content(panel), /担当未確認.*通常の分担.*通所休業（確定）/s);
    assert.match(content(panel), /この変更を取り消す/);
    find(panel, n => n.textContent === "翌日" && n.tagName === "button").onclick();
    await settle();
    assert.equal(h.reads.at(-1)[1].day, "2026-12-22");
    assert.match(content(panel), /この日の分担は登録されていません/);
    find(panel, n => n.tagName === "button" && n.textContent === "分担を追加").onclick();
    await settle();
    assert.equal(findAll(panel, n => n.name === "weekday").length, 7);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成 一郎/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1590 keeps daily assignments independent of the patient profile", living))];
