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

async function checkGroupedContact(expired = false, denied = "") {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const methods = ["hcPost", "newRequestKey", "showNotice", "reviewAction", "patientApi", "readContacts", "invalidatePatient"];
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
  sandbox.invalidatePatient = () => {hc.patient = null;};
  let historyReads = 0;
  sandbox.patientApi = async () => page;
  sandbox.readContacts = async () => {historyReads++; return {items: []};};
  sandbox.hcPost = async (op, body, {verify}) => {
    requests.push({op, body});
    if (denied) throw Object.assign(Error(), {code: denied, fields: []});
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
    if (denied) {
      assert.equal(hc.patient, null);
      assert.equal(form.querySelector("input"), null);
      assert.doesNotMatch(content(form), /合成の返事|合成医院|用件7/);
      return;
    }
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
    if (!expired) {
      sandbox.patientApi = async () => {throw Error("合成の通信失敗");};
      await button(form, "連絡履歴を確認").onclick();
      assert.ok(button(form, "同じ内容で再送して確認"));
      assert.equal(field("memo", 0).value, "合成の返事");
      assert.equal(historyReads, 0);
      sandbox.patientApi = async () => ({...page, recipient_version: "v2"});
      const record = {thread_id: 7, patient_id: 1, recipient_kind: "organization", recipient_id: 1,
        contacted_at: "2026-12-21T09:00", memo: "元の相手の履歴"};
      sandbox.readContacts = async () => ({items: [{thread_id: 7, rows: [record,
        {...record, patient_id: 2, memo: "別患者"}, {...record, recipient_id: 2, memo: "別の相手"}]}]});
      await button(form, "もう一度読み込む").onclick();
      await settle();
      assert.match(content(form), /連絡先が変わりました[^]*元の相手の履歴/);
      assert.doesNotMatch(content(form), /別患者|別の相手/);
      assert.equal(requests.length, 1);
    }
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
      assert.equal(button(form, "同じ内容で再送して確認"), null);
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

async function preserveCallWhileReversing() {
  const home = vm.runInContext("hc", sandbox), before = {...home};
  const methods = ["hcPost", "newRequestKey", "showNotice", "reviewAction", "patientApi", "readContacts", "AbortController"];
  const saved = Object.fromEntries(methods.map(key => [key, sandbox[key]])), requests = [];
  const patient = {patient_id: 1, name: "合成 甲", version: 1};
  const recipient = {kind: "organization", id: 1, name: "合成医院"};
  const choices = {directions: {out: "こちらから"}, channels: {phone: "電話"}, open_results: ["waiting", "callback"]};
  const row = {contact_id: 21, thread_id: 7, after: 21, source_stamp: "tail21", purpose_label: "合成の用件",
    next_staff_id: 1, result_label: "折返し待ち", due_date: "2026-12-22", due_time: "14:00", contacted_at: "2026-01-01T09:00"};
  const latest = {...row, after: 27, source_stamp: "tail27", next_staff_id: 2, due_time: "15:00", due_date: "2026-12-23"};
  const other = {thread_id: 9, last_id: 33, rows: [{...row, thread_id: 9, contact_id: 33, recipient_name: recipient.name}]};
  let reversed = false;
  Object.assign(home, {patient: 1, actor: 1, resident: true, enabled: true, readOnly: false, editorDrafts: false,
    meta: {write_level: "nonclinical_write", contact_purposes: {}}, scope: "all",
    staff: [1, 2].map(staff_id => ({staff_id, active: true, name: "合成担当" + staff_id}))});
  sandbox.AbortController = AbortController;
  sandbox.newRequestKey = () => "synthetic-receipt-002";
  sandbox.reviewAction = async review => review.reason ? "合成理由" : true;
  sandbox.showNotice = () => {};
  sandbox.patientApi = async () => ({recipient, recipient_version: "v1", carryovers: [], items: [row],
    state: "partial", selected: [latest]});
  sandbox.readContacts = async () => ({recipients: [recipient], choices, items: reversed ? [] : [other]});
  sandbox.hcPost = async (op, body, {verify}) => {
    if (op === "contact.reverse") {
      assert.equal(body.id, 33);
      assert.equal(body.reason, "合成理由");
      reversed = true;
      return {record: {patient_id: 1, reverses_id: 33}};
    }
    assert.equal(op, "contact.topics");
    requests.push(structuredClone(body));
    if (requests.length === 1) throw Object.assign(Error(), {code: "version_conflict", fields: []});
    if (requests.length === 2) throw Object.assign(Error(), {code: "outcome_unknown", fields: []});
    const reply = {record: {patient_id: 1, group_id: 45, items: [{...body.topics[0], contact_id: 45}]}};
    assert.ok(verify(reply));
    return reply;
  };
  const host = sandbox.patientContactsCard(patient, () => true);
  document.body.append(host);
  try {
    await settle();
    button(host, "電話で聞く用件を選ぶ").click();
    const picker = host.querySelector("select");
    picker.value = "organization:1";
    await picker.onchange();
    assert.match(content(host), /一部の根拠[\s\S]*折返し待ち[\s\S]*14:00/);
    const check = host.querySelector(".topic-line").querySelector("input");
    check.checked = true;
    check.onchange();
    button(host, "選んだ用件を記録").click();
    const form = host.querySelector("form");
    const input = key => form.querySelector('[name="' + key + '"]');
    input("contacted_at").value = "2026-12-21T09:00";
    input("result").value = "callback";
    input("memo").value = "合成の電話メモ";
    input("due_date").value = "2026-12-24";
    await form.onsubmit({preventDefault() {}});
    assert.match(content(form), /最新の担当[\s\S]*合成担当2[\s\S]*最新の期限[\s\S]*15:00/);
    await button(form, "最新の連絡に続けて記録").onclick();
    await form.onsubmit({preventDefault() {}});
    const [resumed] = requests[1].topics;
    assert.equal(resumed.after, 27);
    assert.equal(resumed.next_staff_id, 2);
    assert.equal(resumed.due_time, "15:00");
    assert.equal(resumed.due_date, "2026-12-24", "the user's own date is kept");
    button(form, "画面を更新する").click();
    await settle();
    await button(host, "最後の記録を取り消す").onclick();
    await settle();
    assert.equal(reversed, true);
    assert.equal(host.querySelector(".ledger-entry"), null);
    assert.equal(host.querySelector("form"), form);
    assert.equal(input("memo").value, "合成の電話メモ");
    assert.equal(requests.length, 2);
    await button(host, "同じ内容で再送して確認").onclick();
    assert.deepEqual(requests[2], requests[1]);
    assert.equal(host.querySelector("form"), null);
  } finally {
    host.remove();
    Object.assign(sandbox, saved);
    Object.assign(home, before);
  }
}
module.exports.push(collected("1587 担当と期限の競合を反映し、別件取消後も元の受付番号で確認できる", preserveCallWhileReversing));

for (const code of ["project_not_allowed", "not_qualified"]) {
  module.exports.push(collected("通話を保存する権限を失ったときは入力と根拠を消す " + code,
    () => checkGroupedContact(false, code)));
}

async function checkTopicHandoffsAndSeparateBox() {
  const hc = vm.runInContext("hc", sandbox), before = {...hc};
  const saved = {patientApi: sandbox.patientApi, AbortController: sandbox.AbortController,
    setScreen: sandbox.setScreen, leaveEditors: sandbox.leaveEditors};
  const patient = {patient_id: 1, name: "合成 甲", version: 2};
  const recipient = {kind: "organization", id: 5, name: "合成A院", phone: "03-0000-0001"};
  const choices = {directions: {out: "こちらから"}, channels: {phone: "電話"}, open_results: ["waiting", "callback"]};
  const row = {thread_id: 4, after: 7, source_stamp: "v1", purpose_label: "照会の確認",
    due_date: "2026-12-23", due_time: "14:00", state: "due", subject: "合成薬A", contacted_at: "2026-01-01T09:00"};
  const separate = [
    {thread_id: 11, after: 12, category: "family", recipient_kind: "keyperson", recipient_id: 9,
      recipient_name: "合成 家族", purpose: "core.other", purpose_label: "その他の連絡",
      result_label: "返事待ち", due_date: "2026-12-23", due_time: "", state: "due", visit_id: null, subject: "別袋の件"},
    {thread_id: 13, after: 14, category: "previsit", recipient_kind: "organization", recipient_id: 5,
      recipient_name: "合成A院", purpose: "core.previsit", purpose_label: "訪問前の連絡",
      result_label: "折返し待ち", due_date: "2026-12-23", due_time: "11:00", state: "due", visit_id: 42, subject: "日程確認"},
    {thread_id: 15, after: 16, category: "other_recipient", recipient_kind: "organization", recipient_id: 8,
      recipient_name: "合成B院", purpose: "core.other", purpose_label: "その他の連絡",
      result_label: "返事待ち", due_date: "", due_time: "", state: "undated", visit_id: null, subject: "別病院の件"},
  ];
  const screens = [], moduleCalls = [];
  const modules = [{name: "syntheticMod"}];
  if (hc.modules.pharmacy) modules.push({name: "pharmacy"});
  Object.assign(hc, {patient: 1, actor: 1, resident: true, scope: "all", readOnly: false, editorDrafts: false,
    meta: {write_level: "nonclinical_write", modules}, modules: {...hc.modules}});
  hc.registerModule("syntheticMod", {
    contactTopicHandoffs({patient: p, recipient: r, recipientVersion, inquiry, place}) {
      if (!inquiry && place !== "form") return [];
      return [{label: "専用画面へ移動", open: (...args) => {
        moduleCalls.push({place, patient: p.patient_id, recipient: r.id, recipientVersion,
          inquiry: inquiry?.inquiry_id, args});
      }}];
    },
  });
  sandbox.setScreen = (mode, options) => screens.push({mode, ...options});
  sandbox.AbortController = AbortController;
  sandbox.leaveEditors = async (_root, proceed) => {proceed(); return true;};
  sandbox.patientApi = async (_route, params) => {
    if (params.thread) {
      return {recipient_version: "r1", source_stamp: "v1",
        contact: {contact_id: 7, contacted_at: "2026-12-20T09:00", recipient_name: "合成A院",
          result_label: "返事待ち", memo: "合成メモ"},
        inquiry: {inquiry_id: 31, version: 2, module: "pharmacy",
          fields: [["照会先", "合成A院"], ["対象薬", "合成薬A"], ["照会内容", "増量確認"], ["根拠", "根拠"]]},
        notice: null};
    }
    return {recipient, recipient_version: "r1", items: [row], selected: params.selected === "4" ? [row] : [], carryovers: [],
      separate_topics: params.separate_offset ? [{...separate[0], subject: "続きの用件"}] : separate,
      separate_offset: params.separate_offset || 0, separate_more: !params.separate_offset, state: "ok"};
  };
  const box = sandbox.contactTopics(patient, {recipients: [recipient], choices}, {current: () => true, saved: () => {}});
  document.body.append(box);
  try {
    button(box, "電話で聞く用件を選ぶ").onclick();
    const picker = box.querySelector("select");
    picker.value = "organization:5";
    await picker.onchange();
    // 家族・訪問前・別相手は患者の別枠に表示され、通話候補チェックボックスは持たない
    const sep = box.querySelector(".topic-separate");
    assert.ok(sep);
    assert.equal(sep.querySelectorAll("input").length, 0);
    assert.match(content(sep), /家族・本人向けの連絡[\s\S]*合成 家族[\s\S]*別袋の件/);
    assert.match(content(sep), /訪問前の連絡[\s\S]*日程確認/);
    assert.match(content(sep), /別の相手・未指定相手向けの連絡[\s\S]*合成B院[\s\S]*別病院の件/);
    assert.equal(box.querySelectorAll(".topic-line").length, 1);
    button(sep, "訪問前の連絡画面を開く").onclick();
    assert.equal(screens.pop().section.visit, 42);
    button(box.querySelector(".topic-handoffs"), "訪問前の連絡画面を開く").onclick();
    assert.deepEqual(screens.pop(), {mode: "patients", patient: 1, tab: "visits"});
    button(box, "最終連絡と根拠").onclick();
    await settle();
    assert.match(content(box.querySelector(".topic-source")), /対象薬[\s\S]*合成薬A/);
    button(box.querySelector(".topic-source"), "専用画面へ移動").onclick();
    assert.deepEqual(moduleCalls, [
      {place: "evidence", patient: 1, recipient: 5, recipientVersion: "r1", inquiry: 31, args: []},
    ]);
    if (hc.modules.pharmacy) {
      button(box.querySelector(".topic-source"), "提案・照会の画面で記録").onclick();
      assert.equal(screens.pop().section, "inquiries");
    }
    const pharmacyEvidence = sandbox.patientApi;
    sandbox.patientApi = async (route, params) => params.thread ?
      {recipient_version: "r1", source_stamp: "v1",
        contact: {contact_id: 7, contacted_at: "2026-12-20T09:00", recipient_name: "合成A院",
          result_label: "返事待ち", memo: "合成メモ"},
        inquiry: {inquiry_id: 31, version: 2, module: "nursing", fields: [["照会内容", "看護の確認"]]},
        notice: null} : pharmacyEvidence(route, params);
    button(box.querySelector(".topic-source"), "用件に戻る").onclick();
    button(box, "最終連絡と根拠").onclick();
    await settle();
    assert.match(content(box.querySelector(".topic-source")), /看護の確認/);
    assert.doesNotMatch(content(box.querySelector(".topic-source")), /対象薬/);
    assert.equal(button(box.querySelector(".topic-source"), "提案・照会の画面で記録"), null);
    button(box.querySelector(".topic-source"), "用件に戻る").onclick();
    const check = box.querySelector(".topic-line").querySelector("input");
    check.checked = true;
    check.onchange();
    await button(sep, "別枠の次の25件").onclick();
    const next = box.querySelector(".topic-separate");
    assert.equal(next.open, true);
    assert.match(content(next), /続きの用件/);
    assert.equal(next.querySelectorAll("input").length, 0);
    await button(next, "別枠の前の25件").onclick();
    assert.match(content(box.querySelector(".topic-separate")), /別袋の件/);
    assert.equal(box.querySelector(".topic-line").querySelector("input").checked, true);
    button(box, "選んだ用件を記録").onclick();
    const form = box.querySelector("form");
    form.querySelector('[name="contacted_at"]').value = "2026-12-22T10:15";
    // 専用画面では日時や手段を入力し直す。未保存の通話内容は他職種にも渡さない。
    await button(form, "専用画面へ移動").onclick();
    assert.deepEqual(moduleCalls[1], {
      place: "form", patient: 1, recipient: 5, recipientVersion: "r1", inquiry: undefined, args: [],
    });
    button(form, "訪問前の連絡画面を開く").onclick();
    assert.deepEqual(screens.pop(), {mode: "patients", patient: 1, tab: "visits"});
    assert.ok(!hc.topicHandoff);
    if (hc.modules.pharmacy) {
      for (const [label, section] of [["提案・照会の画面で記録", "inquiries"], ["処方箋の受取画面を開く", "receipts"]]) {
        button(form, label).onclick();
        assert.deepEqual(screens.pop(), {mode: "patients", patient: 1, tab: "edit", section});
        assert.ok(!hc.topicHandoff);
      }
    }
    box.refreshActorRead();
    await button(form, "専用画面へ移動").onclick();
    assert.equal(moduleCalls.length, 2);
    button(form, "訪問前の連絡画面を開く").onclick();
    assert.equal(screens.length, 0);
  } finally {
    box.remove();
    sandbox.setScreen = saved.setScreen;
    sandbox.patientApi = saved.patientApi;
    sandbox.AbortController = saved.AbortController;
    sandbox.leaveEditors = saved.leaveEditors;
    Object.assign(hc, before);
  }
}
module.exports.push(collected("1587 対象外業務の専用画面遷移と別枠のページ移動", checkTopicHandoffsAndSeparateBox));
