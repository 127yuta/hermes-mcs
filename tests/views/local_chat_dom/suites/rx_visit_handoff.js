"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {sandbox, document, content, settle} = require("../runtime");
const {whenPharmacy, collected} = require("../registry");

async function scenario(check) {
  const hc = vm.runInContext("hc", sandbox), before = {...hc}, api = sandbox.api;
  const visit = {patient_id: 1, patient_name: "合成 患者", staff_id: 3, visit_id: 9, visit_date: "2026-12-12",
    start_time: "15:30", kind: "pharmacy.home_visit", status: "planned", version: 2};
  const handoff = {patient_id: 1, name: "合成 患者", revision: "v1", caution_note: "合成注意", caution_at: null,
    allergies: {items: [], none: {}}, state_status: "empty", changes: [], wishes: [], goals: [], problems: {items: []},
    support: {rules: [], items: [{timing: "morning", drug_name: "合成錠", carried: 1, used: 0}], unmatched: 1}};
  Object.assign(hc, {actor: 3, user: {staff_id: 3}, patient: null, enabled: true, scope: "all", readOnly: false,
    staff: [{staff_id: 3, active: true, qualifications: ["pharmacy.pharmacist"]}], meta: {write_level: "clinical_confirm"}});
  const data = {visit, handoff, items: [], missing: []}, calls = [];
  sandbox.api = async (route, params) => {calls.push({route, params}); return data;};
  const box = sandbox.pharmacyVisitHandoff({}, visit, () => true);
  document.body.append(box);
  const open = async () => {box.open = true; box.ontoggle(); await settle();};
  try {await check({hc, visit, handoff, box, data, calls, open});}
  finally {
    box.remove();
    Object.assign(hc, before);
    // The revision only exists after the first assignment change.
    if (!Object.hasOwn(before, "assignmentRevision")) delete hc.assignmentRevision;
    sandbox.api = api;
  }
}

async function reading() {
  await scenario(async ({box, calls, open, handoff}) => {
    assert.equal(calls.length, 0);
    await open();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].params.handoff, "1");
    assert.match(content(box), /患者ID 1.*15:30.*訪問番号 9/s);
    assert.match(content(box), /合成注意.*記載時期不明.*比較できる普段の記録はありません/s);
    assert.match(content(box), /持参の記録あり.*使用未確認/);
    assert.doesNotMatch(content(box), /取得できない資料/);
    handoff.state_status = "partial";
    handoff.revision = "v2";
    await box.querySelector(".onsite-checks").resumeChecks();
    assert.match(content(box), /取得できない資料/);
    assert.doesNotMatch(content(box), /比較できる普段の記録はありません/);
    box.open = false;
    box.ontoggle();
    assert.doesNotMatch(content(box), /合成注意/);
    handoff.name = "別人";
    await open();
    assert.doesNotMatch(content(box), /合成錠|合成注意|別人/);
  });
}

async function priority() {
  await scenario(async ({box, open, handoff, data, calls}) => {
    handoff.changes = [{comparison: "same", label: "夕食後の介助", day: "2026-12-11"},
      {comparison: "changed", label: "朝の準備", reason: "担当が変更", day: "2026-12-12"},
      {comparison: "unconfirmed", label: "昼の介助", day: ""}];
    handoff.wishes = [{subject: "patient", speaker: "patient", observed_on: "2026-12-03", quote: "自分で準備"}];
    handoff.problems.items = [{title: "準備の支援", started_on: "2026-11"}];
    data.items.push({source: "carryover", id: "7", key: "check", revision: "1", title: "予備の確認",
      day: "2026-12-11", methods: ["present"], reason: "同席の家族に聞く"});
    await open();
    assert.match(content(box), /朝の準備.*変化あり.*対象日 2026-12-12.*担当が変更.*昼の介助.*未確認.*対象日 不明.*普段と同じ.*夕食後の介助/s);
    assert.match(content(box), /予備の確認.*同席の家族に聞く.*発言日 2026-12-03.*自分で準備.*開始 2026-11/s);
    assert.equal(calls.length, 1);
    assert.equal(box.querySelector("form"), null);
  });
}

async function revoked() {
  await scenario(async ({box, hc, visit, open, data}) => {
    let answer;
    sandbox.api = () => new Promise(resolve => {answer = resolve;});
    await open();
    hc.assignmentRevision = (hc.assignmentRevision || 0) + 1;
    answer(data);
    await settle();
    assert.doesNotMatch(content(box), /合成錠|合成注意|患者ID/);
    hc.actor = 7;
    box.refreshActor();
    assert.equal(sandbox.pharmacyVisitHandoff({}, visit, () => true), null);
  });
}

module.exports = [
  whenPharmacy(collected("handoff prioritizes changes and labels dates without extra reads", priority)),
  whenPharmacy(collected("handoff uses one selected visit with distinct carrying and use", reading)),
  whenPharmacy(collected("handoff ignores a response after reassignment", revoked)),
];
