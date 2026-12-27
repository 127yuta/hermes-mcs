"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle} = require("../runtime");
const {collected} = require("../registry");

async function checkContactTopics() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = {patientApi: sandbox.patientApi, AbortController: sandbox.AbortController};
  const patient = {patient_id: 1, name: "合成 甲"};
  const recipients = [5, 6].map(id => ({kind: "organization", id, name: "合成病院", phone: "000"}));
  const row = {thread_id: 4, after: 7, source_stamp: "v1", purpose_label: "合成の確認",
    due_date: "2026-12-23", due_time: "14:00", state: "due", subject: "合成の内容"};
  const answer = {recipient: recipients[0], recipient_version: "r1", items: [row], selected: [], carryovers: [], state: "ok"};
  const asked = [], pending = [];
  sandbox.AbortController = AbortController;
  sandbox.patientApi = (route, params) => {
    asked.push({route, params});
    return new Promise(resolve => pending.push(resolve));
  };
  Object.assign(hc, {patient: 1, actor: 1, scope: "all", readOnly: false, meta: {write_level: "nonclinical_write"}});
  const box = sandbox.contactTopics(patient, {recipients, choices: {}}, {current: () => true, saved: () => {}});
  document.body.append(box);
  try {
    button(box, "電話で聞く用件を選ぶ").onclick();
    assert.equal(asked.length, 0);
    const picker = box.querySelector("select");
    picker.value = "organization:5";
    picker.onchange();
    assert.equal(asked[0].params.recipient_id, 5);
    pending.shift()(answer);
    await settle();
    const check = box.querySelector("input");
    assert.equal(check.checked, false);
    check.checked = true;
    check.onchange();
    assert.match(content(box), /今回聞く用件　1件/);
    button(box, "最新の用件を確認").onclick();
    assert.equal(asked.at(-1).params.selected, "4");
    pending.shift()({...answer, items: []});
    await settle();
    assert.match(content(box), /選択を解除/);
    picker.onchange();
    picker.value = "organization:6";
    picker.onchange();
    pending.pop()({...answer, recipient: recipients[1], items: []});
    pending.pop()(answer);
    await settle();
    assert.doesNotMatch(content(box), /合成の内容/);
    picker.value = "organization:5";
    picker.onchange();
    hc.actor = 2;
    box.refreshActorRead();
    hc.actor = 1;
    pending.shift()(answer);
    await settle();
    assert.doesNotMatch(content(box), /合成の内容|合成病院/);
    assert(asked.every(read => read.route === "hc/contact-topics"));
  } finally {
    box.remove();
    Object.assign(hc, before);
    Object.assign(sandbox, saved);
  }
}

module.exports = [collected("1587 電話の相手と用件の版を分け、交代時は選択と遅延応答を破棄する", checkContactTopics)];
