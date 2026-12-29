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
    const previous = {...row, observation_id: 6, stale: true, place: "合成旧版の別袋", recorded_visit_date: "2026-12-20",
      visit_date: "2026-12-22", visit_version: 3, targets: [{...t, stale: true, prescription_version: 1, position: 2}]};
    const other = {...previous, observation_id: 5, place: "他院の合成同名薬", targets: [{...previous.targets[0], prescription_id: 8}]};
    const data = {patient_id: 1, items: [row, previous, other], visits: [visit], targets: [t], groups: [{ids: [7], ...row}]};
    const route = "hc/pharmacy/home-observations";
    h.answers[route] = data;
    const panel = run("pharmacyHomeObservations")(1, () => true, {visit, target: {prescription_id: 4, version: 2, position: 1}});
    assert.equal(h.reads.length, 0);
    panel.open = true; await panel.ontoggle();
    assert.match(content(panel), /合成錠.*薬品コード 690000001.*1日量 2錠/);
    assert.match(content(panel), /合成別室.*ほかの訪問.*家族の申告.*今回の訪問.*確認記録なし/s);
    const history = find(panel, n => n.tagName === "details" && n.firstChild.textContent.includes("この処方の以前の版"));
    assert.match(content(history), /現在の行との対応は未確認.*合成旧版の別袋/s);
    assert.match(content(panel), /対象 2026-12-21.*2026-12-23.*確認 2026-12-21/s);
    assert.match(content(history), /訪問日変更.*対象の薬の記録が変更済み/s);
    const corrected = {...row, supersedes: row.observation_id, version: 2};
    assert.match(content(sandbox.homeObservationSummary(corrected, row, 1)), /訂正後・第2版.*家族の申告/s);
    assert.doesNotMatch(content(sandbox.homeObservationSummary(corrected, row, 2)), /訂正後・第2版/);
    const past = history.lastElementChild;
    past.open = true; past.ontoggle();
    assert.match(content(past), /第1版 ・ 2行目.*記録時の訪問日.*2026-12-20.*第3版.*現在の訪問日.*2026-12-22/s);
    assert.doesNotMatch(content(panel), /他院の合成同名薬/);
    assert.doesNotMatch(content(history), /新しい観察を記録|この観察を訂正/);
    assert.match(content(sandbox.homeObservationBasis({...previous, recorded_visit_date: null})), /記録時の訪問日.*不明/s);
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
    let resolve, signal;
    sandbox.api = (kind, params, options) => {
      assert.equal(kind, route);
      assert.equal(params.patient, 1);
      signal = options.signal;
      return new Promise(done => {resolve = done;});
    };
    for (const change of ["close", "actor", "patient"]) {
      sandbox.startPatientReads({defer: false});
      panel.open = true;
      const pending = panel.ontoggle();
      assert.equal(signal.aborted, false);
      if (change === "close") {
        panel.open = false;
        await panel.ontoggle();
      } else if (change === "actor") {
        h.model.actor = 2;
        panel.refreshActorRead();
      } else {
        h.model.patient = 2;
        sandbox.stopPatientReads();
      }
      assert.equal(signal.aborted, true, change);
      resolve(data);
      await pending;
      assert.doesNotMatch(content(panel), /合成別室|合成錠|保存しました/);
      h.model.actor = 1;
    }
    assert.deepEqual(h.posts, []);
  } finally {sandbox.stopPatientReads(); h.restore();}
}
async function savedObservation() {
  const h = rxWorkspaceHarness({pharmacist: true}), key = sandbox.newRequestKey;
  try {
    sandbox.newRequestKey = () => "synthetic-observation";
    const route = "hc/pharmacy/home-observations";
    const visit = {patient_id: 1, visit_id: 2, version: 4, staff_id: 1, visit_date: "2026-12-21"};
    const empty = {patient_id: 1, items: [], groups: [], visits: [visit], targets: []};
    h.answers[route] = empty;
    const panel = sandbox.pharmacyHomeObservations(1, () => true, {visit});
    panel.open = true;
    await panel.ontoggle();
    find(panel, n => n.tagName === "button" && n.textContent === "新しい観察を記録").onclick();
    await settle();
    const form = panel.querySelector("form");
    form.querySelector('[name="unidentified"]').checked = true;
    for (const [name, value] of Object.entries({visit: "2", place_kind: "bag", place: "合成の袋", source: "family"})) {
      find(form, n => n.name === name).value = value;
    }
    let answer;
    h.writes["pharmacy/home-observation.save"] = () => {
      h.answers[route] = () => new Promise(done => {answer = done;});
      return {ok: true, data: {record: {patient_id: 1, observation_id: 6, version: 1}}};
    };
    const pending = form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].values.visit_version, 4);
    assert.equal(typeof answer, "function");
    h.model.actor = 2;
    panel.refreshActorRead();
    answer(empty);
    await pending;
    h.answers[route] = empty;
    panel.open = true;
    await panel.ontoggle();
    assert.doesNotMatch(content(panel), /保存しました|保存後の記録|合成の袋/);
    assert.equal(h.reads.length, 3);
  } finally {sandbox.newRequestKey = key; h.restore();}
}
module.exports = [whenPharmacy(collected("1585 separate observation editions, visits and operators", observations)),
  whenPharmacy(collected("1585 a save acknowledgement belongs to its original operator and read-back", savedObservation))];
