"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle, find, findAll} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);

async function observations() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const visit = {patient_id: 1, visit_id: 3, version: 4, staff_id: 1, visit_date: "2026-12-24"};
    const t = {digest: "a".repeat(64), prescription_id: 4, prescription_version: 2, position: 1, drug_name: "合成錠",
      drug_code: "690000001", direction: {form: "1"}, dosage: {amount: "2", unit: "錠"}};
    const row = {patient_id: 1, visit_id: 2, current: true, observation_id: 7, version: 1, starts_on: "2026-12-21",
      ends_on: "2026-12-23", timing: "morning", place_kind: "bag", place: "合成別室", source: "family",
      observed_at: "2026-12-21", targets: [t], result: "set", actor_name: "合成職員", created_at: 1700000000};
    const data = {patient_id: 1, items: [row], visits: [visit], targets: [t], groups: [{ids: [7], ...row}]};
    const route = "hc/pharmacy/home-observations";
    h.answers[route] = data;
    const panel = run("pharmacyHomeObservations")(1, () => true, {visit, target: {prescription_id: 4, version: 2, position: 1}});
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /合成錠.*薬品コード 690000001.*1日量 2錠/);
    assert.match(content(panel), /合成別室.*ほかの訪問.*家族の申告.*今回の訪問.*確認記録なし/s);
    find(panel, n => n.tagName === "button" && n.textContent === "新しい観察を記録").onclick();
    await settle();
    assert.equal(findAll(panel, n => n.name === "target" && n.checked).length, 1);
    for (const key of ["place", "starts_on", "ends_on", "source"]) assert.equal(find(panel, n => n.name === key).value, "");
    const stale = run("pharmacyHomeObservations")(1, () => true, {visit, target: {prescription_id: 4, version: 1, position: 1}});
    stale.open = true; await stale.ontoggle();
    assert.match(content(stale), /対象の版が変わりました/);
    assert.doesNotMatch(content(stale), /新しい観察を記録|合成別室/);
    panel.refreshActorRead();
    assert.doesNotMatch(content(panel), /合成別室/);
    let resolve;
    h.answers[route] = () => new Promise(done => {resolve = done;});
    panel.open = true;
    const pending = panel.ontoggle();
    h.model.patient = 2;
    resolve(data);
    await pending;
    assert.doesNotMatch(content(panel), /合成別室/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}
module.exports = [whenPharmacy(collected("1585 separate observation editions, visits and operators", observations))];
