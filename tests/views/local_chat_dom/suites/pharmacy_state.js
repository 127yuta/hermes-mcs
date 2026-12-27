"use strict";
// One patient, one scoped read; no confirmation is made by opening a source or its history.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const observation = {item: "nutrition", label: "食事・水分", observed_day: null, observed_text: "先月",
  subject_label: "本人", text: "合成の食事記録", profession: "看護師", source_label: "過去の記録の引用",
  key: "a".repeat(64), version: 1, recorded_at: 1768006800, acquired_at: 1768454400,
  source: {kind: "post", message_id: 8, project_id: 11, revision: 1}};
const data = {patient_id: 7, items: [observation], rooms: {11: {analysis_label: "原文の解析待ち"}},
  available: true, status: "partial", conflicts: [], reviews: [], changes: []};

async function withReview(check) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), host = document.createElement("div");
  const before = Object.fromEntries(["enabled", "user", "actor", "staff", "resident", "readOnly", "patient", "scope",
    "scopeResolved", "editorDrafts"].map(key => [key, hc[key]]));
  const stubs = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const calls = [], writes = [];
  let answer = () => structuredClone(data);
  document.body.append(host);
  try {
    Object.assign(hc, {enabled: true, user: null, actor: 1, resident: true, readOnly: false, patient: 7, scope: "all",
      scopeResolved: null, editorDrafts: false, staff: [{staff_id: 1, active: true, qualifications: ["pharmacy.pharmacist"]}]});
    run("stopPatientReads()");
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/pharmacy/state-review");
      calls.push(params);
      return answer(params);
    };
    sandbox.hcPost = async (op, body) => {
      writes.push([op, body]);
      return {patient_id: 7, key: body.key, version: body.expected_version, review_id: 8};
    };
    const show = async () => {
      const box = run("pharmacyStateReview")(7, () => true);
      host.replaceChildren(box);
      await settle();
      return box;
    };
    await check({hc, calls, writes, show, respond: fn => {answer = fn;}});
  } finally {
    host.remove();
    Object.assign(sandbox, stubs);
    Object.assign(hc, before);
  }
}

const checkConfirmation = () => withReview(async ({hc, calls, writes, show, respond}) => {
  const box = await show();
  assert.equal(calls.length, 1);
  assert.match(content(box), /先月（日付不明）[\s\S]*確認の記録なし/);
  assert.match(content(box), /原文の解析待ち/);
  const open = button(box, "原文を開く");
  respond(({detail}) => ({patient_id: 7, key: detail, original: {body_text: "合成原文の全文"}}));
  open.focus(); await open.onclick(); await settle();
  assert.match(content(box), /合成原文の全文/);
  button(box, "原文を閉じる").onclick();
  assert.equal(document.activeElement, open);
  assert.equal(writes.length, 0);
  button(box, "確認を記録").onclick();
  assert.ok(box.querySelector("form"));
  const target = box.querySelector('[name="target"]');
  target.value = "合成の対象範囲";
  hc.actor = 2;
  box.refreshActorRead();
  assert.equal(box.querySelector("form"), null);
  assert.doesNotMatch(content(box), /合成の食事記録|合成原文|合成の対象範囲/);
  assert.equal(writes.length, 0);
});

const checkLate = () => withReview(async ({hc, show, respond}) => {
  let finish;
  respond(() => new Promise(resolve => {finish = resolve;}));
  const box = await show();
  hc.scope = "mine";
  box.refreshActor();
  finish(data);
  await settle();
  assert.doesNotMatch(content(box), /先月|合成の食事記録/);
  hc.scope = "all";
  respond(() => ({...data, patient_id: 8}));
  assert.doesNotMatch(content(await show()), /先月|合成の食事記録/);
  respond(() => ({...data, status: "unavailable", items: []}));
  assert.match(content(await show()), /原資料を取得できません/);
  respond(() => ({...data, status: "empty", items: []}));
  assert.match(content(await show()), /表示できる過去の記録はありません/);
});

module.exports = [whenPharmacy(collected("state active confirmation", checkConfirmation)),
  whenPharmacy(collected("state patient and range", checkLate))];
