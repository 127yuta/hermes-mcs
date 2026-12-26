"use strict";
// 連絡の記録と文面（#655）。
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, settle} = require("../runtime");
const {collected} = require("../registry");

const CHOICES = {channels: {phone: "電話", fax: "FAX"}, directions: {out: "こちらから", in: "相手から", missed: "着信あり（出られず）"},
  results: {replied: "返事があった", absent: "不在", callback: "折り返し待ち"}, open_results: ["absent", "callback"],
  decisions: {confirmed: "日時確定"}};
const RECIPIENTS = [{kind: "keyperson", id: 4, name: "合成 家族", phone: "000-1", hours: "", group: "general", note: "長女"},
  {kind: "organization", id: 9, name: "合成医院 合成 医師", phone: "000-2", hours: "午後", group: "medical"}];
const day = {name: "new_date", label: "変更後の日", kind: "date", required: true, limit: 0};
const PURPOSES = {"pharmacy.proposal": {label: "残薬・処方の提案", groups: ["medical"],
  fields: [{name: "drug", label: "薬の名前", kind: "text", required: true, limit: 100}]},
"core.previsit": {label: "訪問前の連絡", groups: [], fields: []},
"core.schedule_change": {label: "予定の変更", groups: ["medical", "general"], fields: [day]}};
const row = {contact_id: 21, thread_id: 20, patient_id: 3, patient: "合成 花子", purpose: "core.previsit", purpose_label: "訪問前の連絡",
  recipient_kind: "keyperson", recipient_id: 4, recipient_name: "合成 家族", channel: "phone", channel_label: "電話", direction: "out",
  direction_label: "こちらから", result: "absent", result_label: "不在", decision: "", decision_label: "", contacted_at: "2026-12-10T09:00",
  next_staff_id: 1, next_staff_name: "合成 甲", due_date: "2026-12-11", due_time: "", memo: "合成のメモ", notice_key: "", actor_name: "合成 甲",
  reversed: null, overdue: true};
const thread = {thread_id: 20, open: true, settled: false, last_id: 21, rows: [row]};

// Runs one check as an operator who may write, and puts the page back afterwards.
const withContacts = check => async () => {
  const hc = vm.runInContext("hc", sandbox), keys = ["enabled", "patient", "actor", "meta", "staff", "readOnly", "scope", "page"];
  const before = Object.fromEntries(keys.map(key => [key, hc[key]]));
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const host = document.createElement("div"), posts = [], reads = [];
  document.body.append(host);
  try {
    Object.assign(hc, {enabled: true, patient: 3, actor: 1, scope: "all", readOnly: false,
      staff: [{staff_id: 1, active: true, name: "合成 甲", qualifications: []}],
      meta: {...hc.meta, write_level: "nonclinical_write", contact_purposes: PURPOSES}});
    sandbox.api = async (kind, params) => {
      reads.push([kind, params]);
      if (kind === "hc/contact-followups") return {items: [row], omitted: 0};
      assert.equal(kind, "hc/patient-contacts");
      return {items: [thread], omitted: 0, recipients: RECIPIENTS, choices: CHOICES};
    };
    sandbox.reviewAction = async ({reason}) => reason ? "合成の理由" : true;
    sandbox.hcPost = async (op, body, options) => {
      posts.push([op, JSON.parse(JSON.stringify(body))]);
      const answer = op === "contact.text" ? {text: "合成の文面", purpose: body.values.purpose, recipient_kind: body.values.recipient_kind,
        recipient_id: body.values.recipient_id} : {record: {...body.values, patient_id: 3, thread_id: 20, reverses_id: body.id}};
      assert.ok(options.verify(answer), op);
      return answer;
    };
    await check({hc, host, posts, reads});
  } finally {
    host.remove();
    Object.assign(sandbox, saved);
    Object.assign(hc, before);
  }
};
const input = (node, name) => node.querySelector(`[name="${name}"]`);
const pick = (node, name, value) => {const control = input(node, name); control.value = value; control.listeners?.change?.({target: control});};

async function checkFollowups({hc, host, posts}) {
  // The card keeps the reader it was made with, so pass one that follows the answers replaced below.
  const box = sandbox.contactFollowups(null, (...args) => sandbox.api(...args));
  host.append(box);
  assert.equal(box.hidden, true, "nothing is shown before the answer");
  await settle();
  assert.equal(box.hidden, false);
  assert.match(content(box), /期限超過[^]*返事の記録がありません（不在/);
  button(box, "続きを記録").onclick();
  await settle();
  const form = box.querySelector("form");
  assert.equal(input(form, "purpose"), null, "the matter itself is not chosen again");
  assert.equal(input(form, "next_staff_id").value, "1", "the assignee stays");
  pick(form, "result", "replied");
  assert.equal(input(form, "next_staff_id").closest(".hc-field").hidden, true);
  await form.onsubmit({preventDefault() {}});
  await settle();
  const [op, body] = posts[0];
  assert.equal(op, "contact.record");
  assert.deepEqual([body.patient, body.after, body.values.result, body.values.next_staff_id, body.values.due_date], [3, 21, "replied", null, ""]);
  assert.equal("purpose" in body.values, false);
  assert.equal(document.activeElement, button(box, "続きを記録"), "focus stays on the matter drawn again");
  assert.match(content(box), /担当　合成 甲　期限/);
  hc.staff = [...hc.staff, {staff_id: 2, active: true, name: "合成 甲", qualifications: []}];
  sandbox.api = async () => ({items: [row, {...row, thread_id: 30, next_staff_id: null, next_staff_name: "", due_date: ""}], omitted: 0});
  await box.reread();
  assert.match(content(box), /担当　合成 甲（職員ID 1）[^]*担当未定/, "staff of one name are told apart, and nobody is said");
  sandbox.api = async () => ({items: [row, {...row, thread_id: 31, patient_id: 8, patient: "合成 次郎"}], omitted: 0});
  const {scopeResolved} = hc;
  try {
    Object.assign(hc, {scope: "mine", scopeResolved: {patients: [3], projects: []}});
    await box.reread();
    assert.match(content(box), /返事待ち 1件/);
    assert.doesNotMatch(content(box), /合成 次郎/, "the patient scope narrows the list, as the closing says");
    hc.scope = "all";
    await box.reread();
    assert.match(content(box), /返事待ち 2件[^]*合成 次郎/);
  } finally {Object.assign(hc, {scope: "all", scopeResolved});}
  sandbox.api = async () => ({items: [], omitted: 0});
  await box.reread();
  assert.equal(box.hidden, true, "no card while nothing waits");
  assert.equal(document.activeElement, document.getElementById("patient-name"), "the focus does not fall back to the page");
  box.querySelector("h3").focus();
  sandbox.api = async () => {throw Error("合成の失敗");};
  await box.reread();
  assert.equal(box.hidden, false, "a failed read is not shown as nothing waiting");
  assert.match(content(box), /読み込めませんでした/);
  assert.equal(document.activeElement, box.querySelector("button"), "the retry takes the focus");
}

async function checkMissedCall({host, posts}) {
  host.append(sandbox.patientContactsCard({patient_id: 3, name: "合成 花子"}, () => true));
  await settle();
  assert.match(content(host), /返事の記録なし[^]*合成のメモ/);
  button(host, "連絡を記録").onclick();
  await settle();
  const form = host.querySelector("form");
  await form.onsubmit({preventDefault() {}});
  assert.match(content(form), /用件を入力してください/);
  assert.equal(posts.length, 0);
  pick(form, "purpose", "core.previsit"); pick(form, "recipient", "keyperson:4"); pick(form, "direction", "missed");
  assert.match(content(form), /000-1/);
  assert.equal(input(form, "result").value, "callback");
  await form.onsubmit({preventDefault() {}});
  await settle();
  const {values} = posts[0][1];
  assert.deepEqual([values.direction, values.channel, values.result, values.recipient_kind, values.recipient_id],
    ["missed", "phone", "callback", "keyperson", 4]);
  assert.equal(JSON.stringify(values).includes("000-1"), false, "the browser sends no number");
  const reverse = async () => {
    const press = button(host, "最後の記録を取り消す");
    press.focus(); press.onclick();
    await settle();
  };
  await reverse();
  assert.deepEqual(posts[1], ["contact.reverse", {id: 21, reason: "合成の理由"}]);
  assert.equal(document.activeElement, button(host, "続きを記録"), "the matter drawn again keeps the focus");
  const field = document.createElement("input"), review = sandbox.reviewAction;
  document.body.append(field);
  sandbox.reviewAction = async request => {field.focus(); return review(request);};
  await reverse();
  assert.equal(document.activeElement, field, "a reader who has moved on is left alone");
  field.remove();
}

async function checkText({host, posts}) {
  const [family, doctor] = RECIPIENTS;
  assert.equal(sandbox.contactText(3, family, "pharmacy.proposal"), null, "no text with a drug for the family");
  assert.equal(sandbox.contactText(3, doctor, "core.previsit"), null, "a purpose without a text");
  const box = sandbox.contactText(3, family, "core.schedule_change");
  host.append(box);
  await button(box, "文面を作る").onclick();
  assert.match(content(box), /変更後の日を入力してください/);
  input(box, "new_date").value = "2026-12-24";
  await button(box, "文面を作る").onclick();
  assert.deepEqual(posts, [["contact.text", {patient: 3, values: {purpose: "core.schedule_change", recipient_kind: "keyperson",
    recipient_id: 4, fields: {new_date: "2026-12-24"}}}]]);
  assert.equal(box.querySelector(".copy-selectable").value, "合成の文面");
  assert.ok(button(box, "文面をコピー"));
  assert.equal(button(box, "送信"), null);
}

async function checkNotice({hc}) {
  const notice = {notice_id: "core:core.no_next_visit:patient:3", rule: "core.no_next_visit", patient_id: 3, patient: "合成 花子"};
  const line = undo => sandbox.noticeRow(new Element("section"), undo ? {...notice, ack: {ack_id: 1}} : notice, undo);
  assert.ok(button(line(false), "連絡する"));
  assert.equal(button(line(true), "連絡する"), null, "an acknowledged notice asks for nothing");
  assert.doesNotMatch(content(line(false)), /前の連絡/);
  notice.ended_contact = {result_label: "折り返し待ち", contacted_at: "2026-12-10T09:00", recipient_name: "合成 家族"};
  assert.match(content(line(false)), /前の連絡は、返事の記録がないまま終わっています（折り返し待ち[^]*09:00　合成 家族）/);
  hc.readOnly = true;
  assert.equal(button(line(false), "連絡する"), null);
  hc.readOnly = false;
  hc.meta = {...hc.meta, contact_purposes: undefined};
  assert.equal(button(line(false), "連絡する"), null);
}

module.exports = [
  collected("contacts without a reply", withContacts(checkFollowups)),
  collected("a missed call and a reversal", withContacts(checkMissedCall)),
  collected("the text for a recipient", withContacts(checkText)),
  collected("contact from a notice", withContacts(checkNotice)),
];
