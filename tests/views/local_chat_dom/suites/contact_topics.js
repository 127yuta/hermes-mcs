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
  const asked = [], pending = [], failures = [];
  sandbox.AbortController = AbortController;
  sandbox.patientApi = (route, params) => {
    asked.push({route, params});
    return new Promise((resolve, reject) => {pending.push(resolve); failures.push(reject);});
  };
  Object.assign(hc, {patient: 1, actor: 1, resident: true, scope: "all", readOnly: false, meta: {write_level: "nonclinical_write"}});
  const box = sandbox.contactTopics(patient, {recipients, choices: {}}, {current: () => true, saved: () => {}});
  document.body.append(box);
  try {
    button(box, "電話で聞く用件を選ぶ").onclick();
    assert.equal(asked.length, 0);
    const picker = box.querySelector("select");
    picker.value = "organization:5";
    picker.onchange();
    assert.equal(asked[0].params.recipient_id, 5);
    const other = {...row, thread_id: 5, after: 8, subject: "別の用件"};
    pending.shift()({...answer, items: [row, other]});
    await settle();
    const check = box.querySelector("input");
    assert.equal(check.checked, false);
    check.checked = true;
    check.onchange();
    assert.match(content(box), /今回聞く用件　1件/);
    box.querySelectorAll(".topic-line")[1].querySelector("button").onclick();
    pending.shift();
    failures.at(-1)(Object.assign(Error(), {code: "version_conflict"}));
    await settle();
    assert.equal(asked.at(-1).params.selected, "4");
    pending.shift()({...answer, selected: [row]});
    await settle();
    assert.equal(box.querySelector("input").checked, true);
    assert.match(content(box), /今回聞く用件　1件/);
    assert.match(content(box), /新しい記録/);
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
    assert(asked.every(read => read.route === "hc/contact-topics" && read.params.actor === 1));
  } finally {
    box.remove();
    Object.assign(hc, before);
    Object.assign(sandbox, saved);
  }
}

module.exports = [collected("1587 電話の相手と用件の版を分け、交代時は選択と遅延応答を破棄する", checkContactTopics)];

async function checkGroupedContact(expired = false) {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const methods = ["hcPost", "newRequestKey", "showNotice", "reviewAction", "patientApi", "readContacts"];
  const saved = Object.fromEntries(methods.map(key => [key, sandbox[key]])), requests = [], notices = [];
  const patient = {patient_id: 1, name: "合成 甲", version: 1};
  const choices = {directions: {out: "こちらから"}, channels: {phone: "電話"}, open_results: ["waiting", "callback"]};
  const page = {recipient: {kind: "organization", id: 1, name: "合成医院"}, recipient_version: "v1", carryovers: []};
  const rows = [7, 8, 9].map(id => ({thread_id: id, after: id + 1, source_stamp: "tail" + id,
    purpose_label: "用件" + id, due_date: "2026-12-22", due_time: "14:00", contacted_at: "2026-01-01T09:00"}));
  let restored = 0;
  Object.assign(hc, {patient: 1, actor: 1, staff: [], readOnly: false, editorDrafts: false, scope: "all"});
  sandbox.newRequestKey = () => "synthetic-receipt-001";
  sandbox.reviewAction = async () => true;
  sandbox.showNotice = text => notices.push(text);
  let historyReads = 0;
  sandbox.patientApi = async () => page;
  sandbox.readContacts = async () => {historyReads++; return {items: []};};
  sandbox.hcPost = async (op, body, {verify}) => {
    requests.push({op, body});
    const items = body.topics.map((topic, i) => ({...topic, contact_id: 41 + i, next_staff_id: topic.next_staff_id ?? null,
      due_date: topic.due_date ?? "", due_time: topic.due_time ?? ""}));
    const record = {group_id: 41, patient_id: 1, items};
    if (requests.length === 1) {
      for (const key of ["contact_id", "next_staff_id", "due_date", "due_time"]) {
        const damaged = {...items[1]};
        delete damaged[key];
        assert.equal(verify({record: {...record, items: [items[0], damaged]}}), false);
      }
      assert.equal(verify({record: {...record, items: [items[0], {...items[1], contact_id: 41}]}}), false);
      assert.equal(verify({record: {...record, items: [items[0], {...items[1], due_time: "13:00"}]}}), false);
      throw Object.assign(Error(), {code: "outcome_unknown", fields: []});
    }
    if (expired) throw Object.assign(Error(), {code: "invalid_fields", fields: ["request_key"]});
    assert.ok(verify({record}));
    return {record};
  };
  const options = {valid: () => hc.patient === 1 && hc.actor === 1, resume: () => {}, saved: () => restored++};
  const form = sandbox.topicCallForm(patient, choices, page, rows, options);
  document.body.append(form);
  const field = (name, i) => form.querySelectorAll('[name="' + name + '"]')[i];
  try {
    field("contacted_at", 0).value = "2026-12-21T09:00";
    field("result", 0).value = "replied";
    field("memo", 0).value = "合成の返事";
    field("result", 1).value = "callback";
    field("result", 2).value = "skip";
    await form.onsubmit({preventDefault() {}});
    assert.equal(requests.length, 1);
    assert.equal(requests[0].op, "contact.topics");
    const data = requests[0].body.topics;
    assert.equal(data.length, 2);
    assert.equal(data[0].answer_kind, "direct");
    assert.equal(data[0].due_date, undefined);
    assert.equal(data[1].due_time, "14:00");
    assert.equal(data[1].memo, "");
    button(form, "画面を更新する").onclick();
    await settle();
    assert.equal(requests.length, 1);
    await button(form, "同じ内容で再送して確認").onclick();
    assert.deepEqual(requests[0], requests[1]);
    if (expired) {
      assert.equal(restored, 0);
      assert.equal(notices.length, 0);
      assert.equal(field("memo", 0).value, "合成の返事");
      await form.onsubmit({preventDefault() {}});
      assert.equal(requests.length, 2);
      assert.equal(historyReads, 0);
      button(form, "連絡履歴を確認").onclick();
      await settle();
      assert.equal(historyReads, 1);
      assert.equal(field("due_time", 1).value, "14:00");
      assert.equal(restored, 0);
      return;
    }
    assert.equal(restored, 1);
    assert.match(notices[0], /2件.*用件8.*14:00/);
  } finally {
    form.remove();
    Object.assign(sandbox, saved);
    Object.assign(hc, before);
  }
}
module.exports.push(collected("1587 明示した2件だけ保存し、応答不明時は同じ受付番号で確認する", () => checkGroupedContact()));
module.exports.push(collected("1587 受付番号の期限切れ後も入力を保ち、再保存の前に履歴を読む", () => checkGroupedContact(true)));
