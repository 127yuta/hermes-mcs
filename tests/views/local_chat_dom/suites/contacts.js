"use strict";
// 連絡の記録と文面（#655）、訪問前の連絡（#1205）。
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, settle} = require("../runtime");
const {collected} = require("../registry");

const CHOICES = {channels: {phone: "電話", fax: "FAX"}, directions: {out: "こちらから", in: "相手から", missed: "着信あり（出られず）"},
  results: {replied: "返事があった", reached: "連絡がついた", absent: "不在", voicemail: "留守電", callback: "折り返し待ち"},
  open_results: ["absent", "voicemail", "callback"],
  decisions: {confirmed: "日時確定"}, visit_purpose: "core.previsit"};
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

const VISIT = {visit_id: 31, patient_id: 3, patient_name: "合成 花子", version: 2, status: "planned", kind: "care", staff_id: 1,
  staff_name: "合成 甲", visit_date: "2026-12-22", start_time: "10:00", time_confirmed: 0, contact: {state: "none", recorded: false}};
const told = (visit, state = "confirmed") => ({...visit, version: visit.version + 1, contact: {state, recorded: true}});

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
      if (kind === "hc/visits") return {items: [VISIT]};
      if (kind === "hc/visit-contacts") return {items: [VISIT]};
      assert.equal(kind, "hc/patient-contacts");
      return {items: [thread], omitted: 0, recipients: RECIPIENTS, choices: CHOICES};
    };
    sandbox.reviewAction = async ({reason}) => reason ? "合成の理由" : true;
    sandbox.hcPost = async (op, body, options) => {
      posts.push([op, JSON.parse(JSON.stringify(body))]);
      const answer = op === "visit-contact.record" ? {record: {call_id: 41, visits: body.round ?
        [told({...VISIT, visit_id: 31}), told({...VISIT, visit_id: 32})] : [told(VISIT)]}} : op === "contact.text" ? {text: "合成の文面", purpose: body.values.purpose, recipient_kind: body.values.recipient_kind,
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
  input(form, "result").focus();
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

async function checkReplyDraft({host, posts}) {
  const api = sandbox.api, review = sandbox.reviewAction, post = sandbox.hcPost;
  const other = {...row, thread_id: 31, contact_id: 32, patient_id: 8, patient: "合成 次郎", purpose: "core.schedule_change", purpose_label: "予定の変更"};
  for (const when of ["before", "saving", "during", "failure"]) {
    const duringRead = when === "during" || when === "failure";
    const sent = posts.length;
    let reads = 0, type, area, closedBeforeRead;
    sandbox.api = async (kind, params) => {
      if (kind === "hc/patient-contacts" && Number(params.patient) === 8) {
        const next = {...thread, thread_id: other.thread_id, last_id: other.contact_id, rows: [other]};
        return {items: [next], omitted: 0, recipients: RECIPIENTS, choices: CHOICES};
      }
      if (kind !== "hc/contact-followups") return api(kind, params);
      if (++reads === 1) return {items: [other, row]};
      if (reads === 2 && duringRead) {
        type();
        if (when === "failure") throw new Error("合成の取得失敗");
      } else {
        closedBeforeRead = area.hidden && !area.firstChild;
      }
      return {items: [other]};
    };
    const box = sandbox.contactFollowups(null);
    host.append(box);
    await box.loaded;
    const [first, second] = box.querySelectorAll(".notice-row");
    for (const line of [first, second]) button(line, "続きを記録").onclick();
    await settle();
    const draft = first.querySelector("form"), memo = input(draft, "memo"), saved = second.querySelector("form");
    area = first.querySelector(".hc-adder");
    type = () => {
      memo.value = "合成の入力中メモ";
      draft.listeners.input({target: memo});
      memo.focus();
    };
    try {
      if (when === "before") type();
      if (when === "saving") sandbox.hcPost = async (...args) => {type(); return post(...args);};
      pick(saved, "result", "replied");
      input(saved, "result").focus();
      await saved.onsubmit({preventDefault() {}});
      assert.equal(posts.length, sent + 1);
      assert.equal(posts[sent][1].after, row.contact_id);
      assert.equal(reads, duringRead ? 2 : 1);
      assert.equal(box.querySelector("form"), draft);
      assert.ok(sandbox.hasEditors(box));
      assert.equal(second.querySelector("form"), null);
      if (when === "failure") assert.match(content(box), /最新の記録を読み込めませんでした/);
      if (when !== "before") assert.equal(document.activeElement, memo);
      const refresh = box.querySelector(".draft-refresh").querySelector("button");
      const text = draft.querySelector("details")?.querySelector(".work-fields");
      assert.ok(text);
      text.dataset.draftBound = "true";
      const clear = sandbox.clearEditorDraft, discarded = [];
      sandbox.clearEditorDraft = editor => {discarded.push(editor); return clear(editor);};
      sandbox.reviewAction = async () => false;
      await refresh.onclick();
      assert.equal(document.activeElement, memo);
      assert.equal(memo.value, "合成の入力中メモ");
      assert.equal(discarded.length, 0);
      sandbox.reviewAction = review;
      try {await refresh.onclick();} finally {sandbox.clearEditorDraft = clear;}
      assert.deepEqual(discarded, [draft, text]);
      assert.equal(reads, duringRead ? 3 : 2);
      assert.ok(closedBeforeRead, "discard closes the old editor before the read");
      assert.equal(box.querySelector(".draft-refresh"), null);
      assert.equal(box.querySelector("form"), null);
      assert.equal(posts.length, sent + 1);
    } finally {
      sandbox.trackEditor(draft, false);
      sandbox.hcPost = post;
      sandbox.reviewAction = review;
      box.remove();
    }
  }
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
  assert.deepEqual(input(form, "purpose").querySelectorAll("option").map(option => option.value).filter(Boolean),
    ["pharmacy.proposal", "core.schedule_change"], "a contact about a visit's date starts on the visit");
  assert.match(content(form), /その訪問の「連絡を記録」から記録します/);
  pick(form, "purpose", "core.schedule_change"); pick(form, "recipient", "keyperson:4"); pick(form, "direction", "missed");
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
  // Only an occupation's own notice fills the purpose in.
  for (const [rule, purpose] of [["core.no_next_visit", ""], ["pharmacy.rx_overdue", "pharmacy.proposal"]]) {
    const form = sandbox.contactForm({patient_id: 3, name: "合成 花子"}, {recipients: RECIPIENTS, choices: CHOICES},
      {notice: {...notice, rule}, reload() {}, current: () => true});
    assert.equal(input(form, "purpose").value, purpose);
  }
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

async function checkRecipientDiscard({host, hc}) {
  const prev = {clearEditorDraft: sandbox.clearEditorDraft, reviewAction: sandbox.reviewAction, fail: sandbox.fail};
  const patient = {patient_id: 3, name: "合成 花子", version: 1};
  try {
    for (const mode of ["cancel", "reject", "unknown", "typing", "owner", "permission", "done"]) {
      const form = sandbox.contactForm(patient, {recipients: RECIPIENTS, choices: CHOICES}, {current: () => true});
      host.replaceChildren(form);
      pick(form, "purpose", "core.schedule_change");
      pick(form, "recipient", "keyperson:4");
      const earlier = form.querySelector("details").querySelector(".work-fields");
      earlier.dataset.draftBound = "true";
      input(earlier, "new_date").value = "2026-12-26";
      pick(form, "recipient", "organization:9");
      assert.ok(![...form.querySelectorAll(".work-fields")].includes(earlier));
      assert.equal(input(form, "new_date").value, "");
      const active = form.querySelector("details").querySelector(".work-fields");
      active.dataset.draftBound = "true";
      const memo = input(form, "memo");
      memo.value = "合成の連絡メモ";
      form.listeners.input({target: memo});
      let release, moved = false, allowed = true, failure = "";
      const waiting = new Promise(resolve => {release = resolve;});
      const cleared = [];
      sandbox.clearEditorDraft = async editor => {
        cleared.push(editor);
        if (editor !== earlier) return true;
        await waiting;
        if (mode === "unknown") throw new Error("合成の通信断");
        return mode !== "reject";
      };
      sandbox.reviewAction = async () => mode !== "cancel";
      sandbox.fail = error => {failure = error.message;};
      const leaving = sandbox.leaveEditors(host, () => {moved = true; hc.actor = 2;},
        {current: () => allowed && hc.actor === 1});
      await settle();
      assert.ok(sandbox.hasEditors(host));
      assert.equal(hc.actor, 1, "do not switch before every draft was cleared");
      if (mode === "typing") {
        for (const text of ["合成の再入力", "合成の連絡メモ"]) {
          memo.value = text; form.listeners.input({target: memo});
        }
      }
      if (mode === "owner") hc.actor = 3;
      if (mode === "permission") allowed = false;
      release();
      await leaving;
      assert.deepEqual(cleared, mode === "cancel" ? [] : [form, active, earlier]);
      assert.equal(moved, mode === "done", mode);
      assert.equal(sandbox.hasEditors(host), !moved);
      assert.equal(hc.actor, moved ? 2 : mode === "owner" ? 3 : 1);
      if (["reject", "unknown"].includes(mode)) assert.match(failure, /破棄を確認できません/);
      assert.equal(memo.value, "合成の連絡メモ");
      hc.actor = 1;
      sandbox.trackEditor(form, false);
    }
  } finally {Object.assign(sandbox, prev);}
}

async function checkEnded({host}) {
  const read = sandbox.api;
  for (const [change, words] of [[{inquiry_id: 5}, /提案・照会を取り下げたため、終わりました/],
    [{inquiry_id: null, notice_key: "core:core.no_next_visit:patient:3"}, /元のお知らせが台帳の変更で消えたため、終わりました/]]) {
    sandbox.api = async (...args) => ({...await read(...args),
      items: [{...thread, open: false, settled: true, rows: [{...row, ...change}]}]});
    const card = sandbox.patientContactsCard({patient_id: 3, name: "合成 花子"}, () => true);
    host.append(card);
    await settle();
    assert.match(content(card), words);
  }
}

const COPY = value => JSON.parse(JSON.stringify(value));
// The button beside a visit, pressed: the form it opens.
async function openVisitForm(host, target, options = {}) {
  const add = sandbox.visitContactAdder(target, {current: () => true, ...options});
  host.append(add.button, add.area);
  add.button.focus();
  await add.button.onclick();
  await settle();
  return {add, form: add.area.querySelector("form")};
}

async function checkVisitTwoTaps({host, posts}) {
  let asked = 0, saves = 0;
  sandbox.reviewAction = async () => {asked += 1; return true;};
  const {add, form} = await openVisitForm(host, {visit: VISIT}, {saved: () => {saves += 1;}});
  assert.match(add.button.getAttribute("aria-label"), /連絡を記録[^]*合成 花子/);
  assert.equal(document.activeElement, form.querySelector("select"), "the keyboard goes on in the form");
  const reached = button(form, "連絡がついた"), confirm = button(form, "この日時で確定");
  assert.equal(confirm.parentNode.hidden, true);
  reached.onclick();
  assert.equal(reached.getAttribute("aria-expanded"), "true");
  assert.equal(document.activeElement, confirm, "the second press needs no search");
  await confirm.onclick();
  await settle();
  const [[op, body]] = COPY(posts);
  assert.deepEqual([op, body.visit, body.expected_version, body.values.result, body.values.decision, body.values.recipient_kind],
    ["visit-contact.record", 31, 2, "reached", "confirmed", "keyperson"]);
  assert.deepEqual(body.expected_contacts, {"31": 0});
  assert.equal("visit_date" in body.values, false);
  assert.deepEqual([posts.length, asked, saves], [1, 0, 1]);
  assert.equal(document.activeElement, add.button, "the focus is back where it began");
}

async function checkVisitMissed({host, posts}) {
  const {form} = await openVisitForm(host, {visit: VISIT});
  pick(form, "due_time", "15:00");
  await button(form, "不在").onclick();
  assert.match(content(form), /期限の日を入力してください/);
  assert.equal(posts.length, 0);
  assert.equal(input(form, "due_date").closest("details").open, true, "the field to fill in is shown");
  pick(form, "due_date", "2026-12-22");
  await button(form, "不在").onclick();
  await settle();
  const {values} = posts[0][1];
  assert.deepEqual([values.result, values.decision, values.due_date, values.due_time], ["absent", "", "2026-12-22", "15:00"]);
}

async function checkVisitMoved({host, posts}) {
  const plan = vm.runInContext("visitContactPlan", sandbox), before = {...plan}, reviews = [];
  const preview = {day_token: "合成の日", warning_token: "合成の注意", leaves_round: true};
  try {
    Object.assign(plan, {preview: async (_, patient, next) => ({...preview, asked: [patient, next.visit_date, next.start_time]}),
      checks: seen => [Object.assign(new Element("p"), {textContent: `確認 ${seen.asked.join(" ")}`})]});
    sandbox.reviewAction = async review => {reviews.push(review); return true;};
    const {form} = await openVisitForm(host, {visit: VISIT});
    button(form, "連絡がついた").onclick();
    button(form, "日時を変更").onclick();
    assert.equal(document.activeElement, input(form, "visit_date"));
    await button(form, "変更後の予定を確認").onclick();
    assert.match(content(form), /日付か時刻を変更してください/);
    pick(form, "start_time", "15:30");
    await button(form, "変更後の予定を確認").onclick();
    await settle();
    assert.equal(content(reviews[0].controls[0]), "確認 3 2026-12-22 15:30", "the schedule's own warnings are read first");
    const [, body] = COPY(posts)[0];
    assert.deepEqual([body.values.decision, body.values.visit_date, body.values.start_time], ["changed", "2026-12-22", "15:30"]);
    assert.deepEqual([body.expected_day_token, body.expected_warning_token, body.expected_leaves_round], ["合成の日", "合成の注意", true]);
  } finally {Object.assign(plan, before);}
}

async function checkVisitRound({host, posts}) {
  const visits = [VISIT, {...VISIT, visit_id: 32, patient_id: 4}, {...VISIT, visit_id: 33, patient_id: 5, status: "cancelled"}];
  const round = {round_id: 8, version: 5, visits_digest: "合成の要約", visits};
  const empty = await openVisitForm(host, {round});
  assert.equal(empty.form, null);
  assert.match(content(host), /施設の窓口の登録がありません/);
  const read = sandbox.api, desk = {kind: "facility", id: 6, name: "合成 窓口", phone: "000-3", hours: "", group: "general"};
  let items = [];
  sandbox.api = async (...args) => {const data = await read(...args); return data.recipients ? {...data, items, recipients: [...RECIPIENTS, desk]} : data;};
  assert.match(content((await openVisitForm(host, {round})).form), /施設への連絡の記録はありません/);
  // The card still shows no contact, as after a lost answer: the form reads the call that was saved.
  const call = (contact_id, result_label, call_size, more = {}) => ({...row, contact_id, visit_id: 31, recipient_kind: "facility", recipient_id: 6,
    recipient_name: "合成 窓口", result_label, about: {visit_date: "2026-12-22", start_time: "10:00", call_size}, ...more});
  items = [{thread_id: 40, rows: [call(45, "取消し済みの結果", 2, {reversed: {reason: "合成の理由"}}),
    call(44, "家族の結果", 1, {recipient_kind: "keyperson"}), call(43, "1人だけの結果", 1), call(42, "留守電", 2), call(41, "不在", 2)]}];
  const {form} = await openVisitForm(host, {round});
  assert.match(content(form), /予定中の2人全員/);
  assert.match(content(form), /前回の施設への連絡（2人分）　留守電　[^]*09:00　合成 窓口/);
  assert.doesNotMatch(content(form), /取消し済みの結果|家族の結果|1人だけの結果/);
  button(form, "連絡がついた").onclick();
  assert.deepEqual([button(form, "日時を変更"), button(form, "見送る")], [null, null], "a round is not moved from here");
  await button(form, "この日時で確定").onclick();
  await settle();
  const [, body] = COPY(posts)[0];
  assert.deepEqual(body.expected_contacts, {"31": 44, "32": 0});
  assert.deepEqual([body.round, body.expected_version, body.expected_digest, body.values.recipient_kind, "visit" in body],
    [8, 5, "合成の要約", "facility", false]);
}

// The states differ by their words, not by their colours, and none says that nobody called.
function checkVisitWords({hc}) {
  const word = visit => vm.runInContext("confirmedTimeLabel", sandbox)({...VISIT, ...visit});
  const words = ["none", "in_progress", "confirmed", "changed", "not_required"]
    .map(state => word({contact: {state, recorded: state !== "none"}}));
  assert.deepEqual(words, ["連絡の記録なし", "連絡中（未確定）", "連絡済み", "連絡後に変更あり", "連絡不要"]);
  assert.equal(new Set(words).size, 5);
  assert.equal(word({time_confirmed: 1, contact: {state: "confirmed", recorded: false}}), "連絡済み（記録なし）");
  assert.equal(word({time_confirmed: 1, contact: undefined}), "時刻連絡済み", "unread contacts are not called missing");
  // The mark reads the same on a kind that needs no contact.
  assert.equal(word({time_confirmed: 1, contact: {state: "not_required", recorded: false}}), "連絡済み（記録なし）");
  assert.equal(word({time_confirmed: 1, contact: {state: "not_required", recorded: true}}), "連絡済み");
  assert.equal(word({time_confirmed: 0, contact: undefined}), "");
  assert.equal(word({status: "done"}), "");
  hc.readOnly = true;
  assert.equal(sandbox.visitContactAdder({visit: VISIT}, {current: () => true}), null, "nothing to press without a right to write");
  const recorded = {...VISIT, contact: {state: "confirmed", recorded: true}};
  assert.equal(sandbox.visitContactAdder({visit: recorded}, {current: () => true}).button.textContent, "連絡の記録を見る");
  assert.equal(sandbox.visitContactAdder({round: {round_id: 8, visits: [recorded]}}, {current: () => true}), null,
    "a round's records are read on each resident's visit");
}

async function checkVisitPanel({host}) {
  const read = async () => ({items: [VISIT, {...VISIT, visit_id: 32, round_id: 8, facility_name: "合成施設"},
    {...VISIT, visit_id: 33, round_id: 8, facility_name: "合成施設"}]});
  const box = sandbox.visitContactPanel(null, read);
  host.append(box);
  assert.equal(box.hidden, true);
  await settle();
  assert.match(content(box), /連絡が未確定の訪問 3件/);
  assert.equal(box.querySelectorAll(".notice-row").length, 2, "one line for a round");
  assert.match(content(box), /合成施設　巡回 2人/);
  assert.match(content(box), /連絡の記録なし/);
}

// A long list says how much is left, in visits, and keeps what was opened when it is read again.
async function checkVisitPanelRest({host}) {
  const single = Array.from({length: 21}, (_, index) => ({...VISIT, visit_id: 100 + index, patient_id: 100 + index, patient_name: "合成 患者" + index}));
  const round = [1, 2, 3].map(index => ({...VISIT, visit_id: 200 + index, patient_id: 200 + index, round_id: 8, facility_name: "合成施設"}));
  sandbox.api = async () => ({items: [...single, ...round]});
  const box = sandbox.visitContactPanel(null, sandbox.api), lines = () => box.querySelectorAll(".notice-row");
  host.append(box);
  await settle();
  assert.match(content(box), /連絡が未確定の訪問 24件/, "the heading counts every visit");
  assert.equal(lines().length, 20);
  assert.deepEqual([box.listed.size, box.listed.has(203)], [24, true], "a visit behind the button is still in this list");
  const more = button(box, "続きを表示（残り4件）");
  more.onclick();
  assert.equal(lines().length, 22);
  assert.equal(more.hidden, true);
  assert.equal(document.activeElement.closest(".notice-row"), lines()[20], "the keyboard goes on from the first new line");
  await box.reread();
  await settle();
  assert.equal(lines().length, 22);
}

// Under way, a call without an answer is kept and said, and the question before completing stays.
async function checkVisitRunMissed({hc, host}) {
  let now = {...VISIT, contact: {state: "none", recorded: false, ask_before_done: true}};
  const read = sandbox.api;
  sandbox.api = async (kind, ...rest) => kind === "hc/visits" ? {items: [now]} : read(kind, ...rest);
  hc.meta.contact_skip_reasons = {urgent: "急な訪問"};
  const run = vm.runInContext("visitRunContact", sandbox)({...now}, () => true);
  host.append(run.box, run.reason);
  const save = async (state, press) => {
    sandbox.hcPost = async (op, body, options) => {
      now = {...now, version: now.version + 1, contact: {state, recorded: true, ask_before_done: state !== "confirmed"}};
      const answer = {record: {call_id: 41, visits: [now]}};
      assert.ok(options.verify(answer), op);
      return answer;
    };
    await button(run.box, "連絡を記録").onclick();
    await settle();
    await press(run.box.querySelector("form"));
    await settle();
  };
  await save("in_progress", form => button(form, "不在").onclick());
  assert.match(content(run.box), /連絡を記録しました。訪問前の連絡の確定は記録されていません。/);
  assert.equal(document.activeElement, button(run.box, "連絡を記録"));
  assert.ok(host.querySelector('[name="contact_skip"]'), "the reason is still asked");
  await save("confirmed", form => {button(form, "連絡がついた").onclick(); return button(form, "この日時で確定").onclick();});
  assert.equal(content(run.box).trim(), "訪問前の連絡を記録しました。");
  assert.equal(host.querySelector('[name="contact_skip"]'), null);
}

// A lost answer leaves nothing to press but reading again: the same call is not recorded twice from one form.
async function checkVisitLostAnswer({host, posts}) {
  let saves = 0;
  sandbox.hcPost = async (op, body) => {
    posts.push([op, body]);
    throw Object.assign(new Error("保存結果を確認できませんでした。"), {code: "outcome_unknown", fields: []});
  };
  const {add, form} = await openVisitForm(host, {visit: VISIT}, {saved: () => {saves += 1;}});
  await button(form, "不在").onclick();
  await button(form, "不在").onclick();
  await settle();
  assert.equal(posts.length, 1);
  await button(form, "画面を更新する").onclick();
  await settle();
  assert.deepEqual([add.area.querySelector("form"), saves], [null, 1], "the next form starts from the visit read again");
}

// One visit is in the notices, the open visits and the matters without a reply: saved in one, all are read again.
// The notices stand alone here, as while the open visits are unknown; beside them they leave the visit out (today_board).
async function checkVisitEverywhere({hc, host}) {
  let settled = false, visitReads = 0;
  const read = sandbox.api, post = sandbox.hcPost;
  const notice = {notice_id: "core:core.visit_contact:visit:31", rule: "core.visit_contact", label: "訪問前の連絡の確定が記録されていない",
    priority: "normal", patient_id: 3, patient: "合成 花子", visit_id: 31, due: "2026-12-22"};
  sandbox.api = async (kind, ...rest) => kind === "hc/notices" ? {items: settled ? [] : [notice], acked_items: []} :
    kind === "hc/visit-contacts" ? {items: settled ? [] : [VISIT]} :
      kind === "hc/contact-followups" ? {items: settled ? [] : [row], omitted: 0} : read(kind, ...rest);
  sandbox.hcPost = async (...args) => {const answer = await post(...args); settled = true; return answer;};
  const line = Object.assign(new Element("section"), {className: "today-visit-line", reread: () => {visitReads += 1;}});
  const open = async () => {
    settled = false;
    const cards = [sandbox.noticesCard({signal: null, read: sandbox.api}), sandbox.visitContactPanel(null, sandbox.api),
      sandbox.contactFollowups(null)];
    host.replaceChildren(line, ...cards);
    await settle();
    return cards;
  };
  const confirm = async (card, label) => {
    await button(card, label).onclick();
    await settle();
    const form = card.querySelector("form");
    button(form, "連絡がついた").onclick();
    await button(form, "この日時で確定").onclick();
    await settle();
  };
  hc.page = host;
  for (const from of [0, 1]) {
    const cards = await open(), [notices, panel, replies] = cards;
    assert.equal(notices.querySelectorAll(".notice-row").length, 1);
    await confirm(cards[from], "連絡を記録");
    assert.equal(notices.querySelectorAll(".notice-row").length, 0);
    assert.deepEqual([panel.hidden, replies.hidden, visitReads], [true, true, from + 1]);
  }
  const [notices, panel, replies] = await open();
  await button(replies, "続きを記録").onclick();
  await settle();
  const draft = replies.querySelector("form"), memo = input(draft, "memo");
  memo.value = "合成の下書き";
  vm.runInContext("trackEditor", sandbox)(draft, true, "連絡を記録");
  try {
    await confirm(notices, "連絡を記録");
    assert.equal(panel.hidden, true);
    assert.equal(replies.querySelector("form"), draft, "an unsaved form in another list is kept");
    assert.match(content(replies), /連絡の返事待ちの再表示を保留しています/);
  } finally {vm.runInContext("trackEditor", sandbox)(draft, false);}
}

// The mock page has no layout, so the narrow screen is held by two facts: every control of the form is in a box that
// wraps, and where the form opens it takes the whole row instead of the time's column or a place beside the buttons.
async function checkVisitNarrow({host}) {
  const css = fs.readFileSync(path.join(path.dirname(process.argv[2]), "homecare.css"), "utf8");
  const {form} = await openVisitForm(host, {visit: VISIT});
  for (const control of form.querySelectorAll("input, select, textarea")) {
    assert.ok(control.closest(".work-fields"), `${control.name} is in the wrapping grid`);
  }
  for (const label of ["連絡がついた", "不在", "留守電", "折り返し待ち", "この日時で確定", "未定のまま"]) {
    assert.ok(button(form, label).closest(".schedule-buttons"), `${label} is in the wrapping row`);
  }
  assert.match(css, /\.work-fields \{[^}]*repeat\(auto-fit, minmax\(min\(100%, 12rem\), 1fr\)\)/);
  assert.match(css, /\.schedule-buttons, \.visit-shortcuts \{[^}]*flex-wrap: wrap/);
  const round = {round_id: 8, version: 5, round_date: "2026-12-22", start_time: "14:00", status: "planned", staff_id: 1, facility_name: "合成施設",
    visits_digest: "合成の要約", visits: [VISIT]};
  const card = sandbox.roundCard(round), place = button(card, "施設への連絡を記録").closest(".round-contact");
  assert.ok(place && card.children.includes(place), "the round's contact is one item of the card's grid");
  assert.match(css, /\.round-visits, \.round-contact, \.record-operations \{ grid-column: 1 \/ -1; min-width: 0; \}/);
  const resident = button(card, "連絡を記録").closest("li");
  assert.ok(resident.children.some(node => node.matches(".hc-adder")));
  assert.match(css, /\.round-visits > li > \.hc-adder \{ flex: 1 1 100%; min-width: 0; \}/);
}

module.exports = [
  collected("contacts without a reply", withContacts(checkFollowups)),
  collected("one reply keeps another unregistered contact", withContacts(checkReplyDraft)),
  collected("a missed call and a reversal", withContacts(checkMissedCall)),
  collected("the text for a recipient", withContacts(checkText)),
  collected("contact from a notice", withContacts(checkNotice)),
  collected("discard the current and previous recipient's drafts before switching staff", withContacts(checkRecipientDiscard)),
  collected("why a matter ended", withContacts(checkEnded)),
  collected("a visit confirmed in two presses", withContacts(checkVisitTwoTaps)),
  collected("a call without an answer before a visit", withContacts(checkVisitMissed)),
  collected("a visit moved while on the phone", withContacts(checkVisitMoved)),
  collected("one call for a round", withContacts(checkVisitRound)),
  collected("the words of a visit's contact", withContacts(checkVisitWords)),
  collected("the visits whose contact is open", withContacts(checkVisitPanel)),
  collected("the rest of the visits whose contact is open", withContacts(checkVisitPanelRest)),
  collected("a call without an answer during a visit", withContacts(checkVisitRunMissed)),
  collected("a visit's contact whose answer was lost", withContacts(checkVisitLostAnswer)),
  collected("a visit's contact in every list of today", withContacts(checkVisitEverywhere)),
  collected("a visit's contact on a narrow screen", withContacts(checkVisitNarrow)),
];

async function staleFollowup({host, posts}) {
  const api = sandbox.api;
  for (const items of [[{...thread, last_id: 27, rows: [{...row, contact_id: 27}, row]}], []]) {
    const panel = sandbox.contactFollowups(null);
    host.replaceChildren(panel);
    await panel.loaded;
    sandbox.api = async (path, params) => path === "hc/patient-contacts" ?
      {...await api(path, params), items} : api(path, params);
    button(panel, "続きを記録").onclick();
    await settle();
    assert.equal(panel.querySelector("form"), null);
    assert.match(content(panel), /折返しの記録が変わりました/);
    assert.deepEqual(posts, []);
  }
}
module.exports.push(collected("今日で折返しの末尾が変わった場合は続きにも新規にも保存させない", withContacts(staleFollowup)));

async function visitTailChanged({host}) {
  const read = sandbox.api;
  const live = {...row, visit_id: VISIT.visit_id, about: {visit_date: VISIT.visit_date, call_size: 1}};
  sandbox.api = async (...args) => {
    const data = await read(...args);
    return data.recipients ? {...data, items: [{...thread, rows: [live]}]} : data;
  };
  const {form} = await openVisitForm(host, {visit: VISIT});
  live.contact_id = 27;
  let writes = 0;
  sandbox.hcPost = async (op, body) => {
    writes++;
    assert.deepEqual(COPY(body.expected_contacts), {"31": 21});
    throw Object.assign(Error(), {code: "version_conflict", fields: []});
  };
  await button(form, "折り返し待ち").onclick();
  assert.equal(writes, 1);
  assert.match(content(form), /変更は保存していません/);
  assert.ok(button(form, "画面を更新する"));
}
module.exports.push(collected("訪問前の折返しはフォームに表示した連絡の続きにだけ保存する", withContacts(visitTailChanged)));

async function visitBeyondHistory({host, posts}) {
  const read = sandbox.api, requests = [];
  const visits = [{...VISIT, contact: {recorded: true, last_id: 21}},
    {...VISIT, visit_id: 32, patient_id: 4, contact: {recorded: true, last_id: 22}}];
  const desk = {kind: "facility", id: 6, name: "合成 窓口", phone: "000-3", hours: "", group: "general"};
  const call = {...row, recipient_kind: desk.kind, recipient_id: desk.id, recipient_name: desk.name,
    result_label: "連絡がついた", visit_id: VISIT.visit_id, about: {call_size: 2, visit_date: VISIT.visit_date}};
  sandbox.api = async (path, params) => {
    if (path !== "hc/patient-contacts") return read(path, params);
    requests.push(COPY(params));
    return {items: params.visit === VISIT.visit_id ? [{...thread, open: false, rows: [call]}] : [],
      omitted: params.visit ? 0 : 1, recipients: [desk], choices: CHOICES};
  };
  for (const target of [{visit: visits[0]}, {round: {round_id: 8, version: 5, visits_digest: "合成", visits}}]) {
    const {form} = await openVisitForm(host, target);
    assert.match(content(form), /合成 窓口/);
    await button(form, "折り返し待ち").onclick();
    await settle();
  }
  assert.deepEqual(requests, [{patient: 3, visit: 31}, {patient: 3, visit: 31}]);
  assert.deepEqual(posts.map(([, body]) => body.expected_contacts), [{"31": 21}, {"31": 21, "32": 22}]);
}
module.exports.push(collected("履歴の先頭にない訪問前連絡も単独・巡回別に元の連絡へ追記する", withContacts(visitBeyondHistory)));

async function verifyOpenDraft({host, posts}) {
  const read = sandbox.api;
  let latest = {...row, due_time: "14:00"}, reads = 0;
  sandbox.api = async (path, params) => {
    if (path === "hc/contact-followups") {
      reads++;
      return {items: latest ? [latest] : [], omitted: 0};
    }
    return {...await read(path, params), items: [{...thread, rows: [latest]}]};
  };
  const panel = sandbox.contactFollowups(null);
  host.append(panel);
  await panel.loaded;
  await button(panel, "続きを記録").onclick();
  await settle();
  const form = panel.querySelector("form"), memo = input(form, "memo");
  try {
    pick(form, "result", "callback");
    input(form, "due_time").value = "16:30";
    memo.value = "合成の入力中の伝言";
    form.listeners.input({target: memo});
    memo.focus();
    await panel.reread({verify: true});
    assert.match(content(panel), /返事待ち 1件.*14:00/s);
    assert.ok(!button(form, "続きを記録").disabled);
    latest = {...latest, contact_id: 22, due_time: "15:00"};
    await panel.reread({verify: true});
    assert.match(content(panel), /返事待ち 1件.*15:00/s);
    assert.doesNotMatch(content(panel), /14:00/);
    assert.ok(panel.querySelectorAll(".notice-row").some(line => line.contactId === 22));
    assert.equal(button(form, "続きを記録").disabled, true);
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 0);
    latest = null;
    await panel.reread({verify: true});
    assert.equal(reads, 4);
    assert.match(content(panel), /返事待ち 0件/);
    assert.doesNotMatch(content(panel), /返事待ち 1件|14:00|15:00|返事の記録がありません/);
    assert.ok(!panel.hidden && sandbox.hasEditors(panel));
    assert.equal(input(form, "due_time").value, "16:30");
    assert.equal(memo.value, "合成の入力中の伝言");
    assert.equal(document.activeElement, memo);
    assert.equal(panel.querySelector("form"), form);
    assert.deepEqual(posts, []);
  } finally {sandbox.trackEditor(form, false);}
}
module.exports.push(collected("返事待ちの復帰時に最新の件数と期限を示し入力を別の連絡に移さない", withContacts(verifyOpenDraft)));

async function followupResumeGuard({host, posts, hc}) {
  const panel = sandbox.contactFollowups(null);
  host.append(panel);
  await panel.loaded;
  await button(panel, "続きを記録").onclick();
  await settle();
  const form = panel.querySelector("form"), memo = input(form, "memo");
  memo.value = "合成の下書き";
  form.listeners.input({target: memo});
  try {
    let finish;
    sandbox.api = () => new Promise(resolve => {finish = resolve;});
    const delayed = panel.reread({verify: true});
    hc.actor = 2;
    finish({items: [{...row, patient: "合成 切替前"}]});
    await delayed;
    assert.doesNotMatch(content(panel), /合成 切替前/);
    hc.actor = 1;
    sandbox.api = async () => {throw Error("通信断");};
    await panel.reread({verify: true});
    assert.match(content(panel), /最新の記録を読み込めませんでした/);
    assert.equal(panel.querySelector("form"), form);
    assert.equal(memo.value, "合成の下書き");
    sandbox.api = async () => {throw Object.assign(Error(), {code: "project_not_allowed"});};
    await panel.reread({verify: true});
    assert.equal(panel.querySelector("form"), null);
    assert.doesNotMatch(content(panel), /合成 花子|合成 家族/);
    assert.deepEqual(posts, []);
  } finally {sandbox.trackEditor(form, false);}
}
module.exports.push(collected("返事待ちの編集中に職員切替・通信断と範囲拒否を区別する", withContacts(followupResumeGuard)));
// 施設の窓口の勤務帯（#571）: 時間外の窓口にはその旨だけ示し、時間内の同じ役割があれば案内する。置き換えはしない。
async function checkShiftWindowHint({host}) {
  const patient = {patient_id: 3, name: "合成 花子", version: 1};
  const dayShift = {kind: "facility", id: 31, name: "見本ホーム 看護 日勤", phone: "000-3", hours: "", group: "general",
    role: "看護", starts_at: "09:00", ends_at: "17:00", in_shift: false};
  const nightShift = {kind: "facility", id: 32, name: "見本ホーム 看護 夜勤", phone: "000-4", hours: "", group: "general",
    role: "看護", starts_at: "17:00", ends_at: "09:30", in_shift: true};
  const office = {kind: "facility", id: 33, name: "見本ホーム 事務", phone: "000-5", hours: "", group: "general",
    role: "事務", starts_at: "17:00", ends_at: "09:30", in_shift: true};
  const recipients = [...RECIPIENTS, dayShift, nightShift, office];
  const form = sandbox.contactForm(patient, {recipients, choices: CHOICES}, {current: () => true});
  host.replaceChildren(form);
  pick(form, "recipient", "facility:31");
  const phone = () => content(form).replace(/\s+/g, " ");
  assert.match(phone(), /時間帯の外です/);
  assert.match(phone(), /夜勤は時間内です/, "same-role in-shift window is named");
  assert.doesNotMatch(phone(), /事務は時間内です/, "another role is never offered");
  assert.match(phone(), /宛先の変更は記録する人が選びます/);
  // 時間内の窓口には何も足さない。置き換えもしない。
  pick(form, "recipient", "facility:32");
  assert.doesNotMatch(phone(), /時間帯の外です|時間内です/);
  assert.equal(input(form, "recipient").value, "facility:32");
  // 構造化のない宛先（時間外の判定なし）にも足さない。
  pick(form, "recipient", "keyperson:4");
  assert.doesNotMatch(phone(), /時間帯の外です/);
}
module.exports.push(collected("時間外の窓口には時間内の同じ役割だけ案内する", withContacts(checkShiftWindowHint)));

