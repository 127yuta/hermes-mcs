"use strict";
// Synthetic visits, no fetches or writes outside this harness.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, content, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxWorkspaceHarness} = require("../rx_support");
const run = code => vm.runInContext(code, sandbox);

async function checkDischargeRead() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const data = {patient_id: 1, counts: {pending: 1, unassigned: 1}, items: [
      {root_id: 2, entry_id: 2, version: 1, patient_id: 1, state: "inquiring", transition_id: 1, stale: true,
        details: {drug: "合成の旧規格", observed: "合成薬あり", used: "未使用", remaining: "0", unit: "錠"}},
      {root_id: 1, entry_id: 1, version: 1, patient_id: 1, state: "schedule", details: {hospital: "合成病院"}},
    ]};
    const panel = run("pharmacyDischarge")(1, () => true, data.counts);
    assert.match(content(panel), /未解決 1件.*担当未定 1件/);
    assert.deepEqual(h.reads, []);
    h.answers["hc/pharmacy/discharge"] = data;
    panel.open = true;
    await panel.ontoggle();
    assert.match(content(panel), /合成の旧規格.*再確認が必要/s);
    assert.match(content(panel), /実際の使い方.*未使用/s);
    panel.open = false;
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /合成の旧規格/);
    let resolve;
    h.answers["hc/pharmacy/discharge"] = () => new Promise(done => {resolve = done;});
    panel.open = true;
    const late = panel.ontoggle();
    await settle();
    panel.refreshActorRead();
    resolve(data);
    await late;
    assert.doesNotMatch(content(panel), /合成の旧規格|担当未定 1件/);
    assert.deepEqual(h.posts, []);
  } finally {h.restore();}
}
module.exports = [
  whenPharmacy(collected("929 discharge releases old records", checkDischargeRead)),
];
