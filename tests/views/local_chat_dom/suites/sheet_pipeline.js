"use strict";
// Patient sheet, status and activity counts.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, nodes, document, sandbox, content, find, button, tick, settle, reply, lostAnswers, pharmacyLoaded} = require("../runtime");
const {collected} = require("../registry");

async function checkMonthlyErrandCount() {
  const run = code => vm.runInContext(code, sandbox), savedApi = sandbox.api;
  const review = tasks => ({month: "2026-11", revision: "r", hash: "h", reviewed: false, changed_since_review: false,
    anomalies: [], ledger_split: {home: 1, facility: 0}, tallies: {by_kind: {"定期の訪問": 1}, by_week: {}, tasks},
    patients: [{patient_id: 1, name: "合成 花子", planned: 0, done: 1, cancelled: 0, visits: []}]});
  const show = async tasks => {
    sandbox.api = async kind => {assert.equal(kind, "hc/monthly-review"); return {review: review(tasks)};};
    const box = run('monthReview("2026-11", () => {})');
    document.getElementById("panel-view").replaceChildren(box);
    await new Promise(resolve => setImmediate(resolve));
    return content(box);
  };
  try {
    const mixed = await show({planned: 2, done: 3, cancelled: 1});
    assert.match(mixed, /実施 1件・予定 0件・中止 0件/);
    assert.match(mixed, /集金・契約などの用件　実施 3件・予定 2件・中止 1件（訪問の件数には含みません）/);
    assert.doesNotMatch(await show({planned: 0, done: 0, cancelled: 0}), /用件/, "no line without errands");
  } finally {
    sandbox.api = savedApi;
  }
}

// A visit that needs no contact is not shown as one whose record is missing, on the screen or in the CSV.
function checkMonthlyContactWords() {
  const run = code => vm.runInContext(code, sandbox);
  const visit = (visit_id, contact) => ({visit_id, date: "2026-11-0" + visit_id, status: "done", kind: "合成の訪問", staff: "合成 甲",
    staff_id: 1, start_time: "10:00", ...contact});
  const patient = {patient_id: 1, name: "合成 花子", planned: 0, done: 4, cancelled: 0, visits: [
    visit(1, {contact_recorded: true, contact_required: true}), visit(2, {contact_recorded: false, contact_required: true}),
    visit(3, {contact_recorded: false, contact_required: false}), visit(4, {contact_recorded: true, contact_required: false})]};
  const words = ["連絡の記録あり", "連絡の記録なし", "連絡不要", "連絡の記録あり"];
  const review = {month: "2026-11", anomalies: [], patients: [patient]}, rows = run("monthlyReviewCsvRows");
  assert.deepEqual([...rows(review, true)].map(row => row.at(-1)), ["訪問前の連絡", ...words]);
  assert.doesNotMatch(JSON.stringify(rows(review)), /連絡/, "the column is added only when it is chosen");
  const details = run("monthlyPatient")(patient, new Map());
  details.open = true;
  details.ontoggle();
  assert.deepEqual([...details.querySelectorAll(".month-visit")].map(line => content(line).match(/連絡の記録あり|連絡の記録なし|連絡不要/)[0]), words);
}

// The sheet names only what a person has to look at, and never asks when no module declares a keeping period.
async function checkRecordRetention() {
  const hc = vm.runInContext("hc", sandbox), before = {patient: hc.patient, patientApi: sandbox.patientApi};
  const focused = document.activeElement, host = document.createElement("div");
  const row = {kind: "nursing.record", label: "合成の記録", years: 2, completed_on: "2024-12-20", until: "2026-12-20", past: true};
  const asked = [];
  const show = async answer => {
    sandbox.patientApi = async (kind, params) => {asked.push([kind, params.patient]); return answer();};
    const box = sandbox.recordRetentionCard(3, () => true);
    await settle();
    return box;
  };
  try {
    hc.patient = 3;
    const box = await show(() => ({items: [row, {...row, record_id: 2}, {...row, completed_on: null, until: null, past: false},
      {...row, kind: "nursing.unset", label: "期間が未設定の記録", years: null, completed_on: null, until: null, past: false},
      {...row, kind: "nursing.kept", label: "期間内の記録", past: false}]}));
    assert.equal(box.hidden, false);
    assert.match(content(box), /保存期間を過ぎた（2026-12-20 まで）　2件/);
    assert.match(content(box), /完結の日が登録されていません/);
    assert.match(content(box), /自動では削除しません/);
    assert.doesNotMatch(content(box), /未設定の記録|期間内の記録/);
    assert.deepEqual(asked[0], ["hc/record-retention", 3]);
    assert.equal((await show(() => ({items: []}))).hidden, true, "nothing to look at adds no card");
    const failed = await show(() => {throw Error("合成の失敗");});
    assert.equal(failed.hidden, false, "a failed read is not shown as nothing past its period");
    assert.match(content(failed), /記録の保存期間を読み込めませんでした/);
    // The pressed button goes with the old answer, and a browser then puts the focus on the page.
    document.body.append(host);
    const retry = async (answer, moved = document.body) => {
      const box = await show(() => {throw Error("合成の失敗");});
      host.replaceChildren(sandbox.card("合成の隣"), box);
      sandbox.patientApi = async () => {document.activeElement = moved; return answer();};
      await box.querySelector(".read-problem").querySelector("button").onclick();
      return box;
    };
    const listed = await retry(() => ({items: [row]}));
    assert.equal(listed.querySelector(".read-problem"), null);
    assert.ok(document.activeElement !== listed && listed.contains(document.activeElement), "the focus stays on this card");
    const again = await retry(() => {throw Error("合成の失敗");});
    assert.equal(document.activeElement, again.querySelector(".read-problem").querySelector("button"), "a second failure can be retried at once");
    assert.equal((await retry(() => ({items: []}))).hidden, true);
    assert.equal(document.activeElement.textContent, "合成の隣", "a hidden card hands the focus to its neighbour");
    const field = document.createElement("input");
    await retry(() => ({items: [row]}), field);
    assert.equal(document.activeElement, field, "a reader who moved on is left alone");
    sandbox.patientApi = async () => ({items: [row]});
    const late = sandbox.recordRetentionCard(3, () => true);
    hc.patient = 4;
    await settle();
    assert.equal(late.hidden, true, "an answer for the previous patient is dropped");
  } finally {
    host.remove();
    document.activeElement = focused;
    hc.patient = before.patient;
    sandbox.patientApi = before.patientApi;
  }
}

// A refused save (a busy server) keeps what was typed for the same decision, and the focus stays beside it.
async function checkRefusedSaveKeepsText(box) {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), {actor, notice} = hc, post = sandbox.hcPost;
  const field = document.createElement("input"), dialog = () => document.body.querySelector(".action-review");
  let focus = document.body;
  const answer = async (press, text) => {
    press(); await settle();
    const note = dialog().querySelector("textarea"), shown = note.value;
    if (text == null) button(dialog(), "戻る").onclick();
    else {note.value = text; dialog().querySelector("form").onsubmit({preventDefault() {}});}
    await settle();
    return shown;
  };
  try {
    // The browser drops the focus of a control that is disabled while its write is sent.
    sandbox.hcPost = async () => {document.activeElement = focus; throw Object.assign(Error("合成の混雑"), {code: "busy", status: 503});};
    const advance = button(box, "「原案」にする"), press = () => advance.onclick();
    await answer(press, "合成のメモ");
    const message = advance.closest(".record-operations").querySelector(".record-result");
    assert.match(content(message), /合成の混雑/);
    assert.equal(document.activeElement, message, "the focus is not left on the page");
    assert.equal(await answer(press), "合成のメモ", "the same decision opens with the text of the refused save");
    assert.equal(await answer(() => button(box, "始める").onclick()), "", "another record starts empty");
    focus = field;
    await answer(press, "合成のメモ");
    assert.equal(document.activeElement, field, "a reader who moved on is left alone");
    // The same buttons can decide about another subject, and another person can take over the screen.
    focus = document.body;
    const actions = run("recordActions")("合成の操作", async () => {});
    const decide = subject => () => actions.submit({op: "synthetic", body: {}, saved: "合成の保存",
      review: {title: "合成の確認", fields: [["対象", subject]], reason: {label: "理由", limit: 200}, accept: "確定"}});
    await answer(decide("甲"), "合成の理由");
    assert.equal(await answer(decide("甲")), "合成の理由");
    assert.equal(await answer(decide("乙")), "", "a reason never moves to another subject");
    hc.actor = 2;
    assert.equal(await answer(decide("甲")), "", "nor to another operator");
    hc.actor = actor;
    sandbox.hcPost = async () => ({});
    await answer(decide("甲"), "合成の理由");
    actions.controls.disabled = false;
    assert.equal(await answer(decide("甲")), "", "a saved reason is not offered again");
  } finally {Object.assign(hc, {actor, notice}); sandbox.hcPost = post;}
}

// A retry that draws its part anew and fails again: the new button is known by the same words.
async function checkRetryInRedrawnPart() {
  const problem = vm.runInContext("readProblem", sandbox), focused = document.activeElement;
  const host = document.createElement("section");
  document.body.append(host);
  const retry = async labels => {
    const part = document.createElement("div");
    host.replaceChildren(part);
    part.append(problem("合成の一覧を読み込めませんでした。", null, async () => {
      part.remove();
      const drawn = document.createElement("div");
      drawn.append(...labels.map(label => problem(label, null, () => {})));
      host.append(drawn);
      document.activeElement = document.body;
    }));
    await part.querySelector("button").onclick();
    return host.querySelectorAll("button");
  };
  try {
    const [, same] = await retry(["合成の別の欄を読み込めませんでした。", "合成の一覧を読み込めませんでした。"]);
    assert.equal(document.activeElement, same, "the button of the same failure");
    await retry(["合成の別の欄を読み込めませんでした。"]);
    assert.equal(document.activeElement, host, "another failure is not the one that was retried");
  } finally {host.remove(); document.activeElement = focused;}
}

// The declared workflows of one patient: what the server allows is offered, against the version that was shown.
async function checkPatientWorkflows() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), focused = document.activeElement;
  const before = {patient: hc.patient, actor: hc.actor, meta: hc.meta, staff: hc.staff, readOnly: hc.readOnly,
    scope: hc.scope, patientApi: sandbox.patientApi, hcPost: sandbox.hcPost, ResizeObserver: sandbox.ResizeObserver};
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close;
  const event = {from_label: null, to_label: "課題の把握", reason: "合成の理由", staff_name: "合成 甲", at: 1797000000};
  const row = {workflow_id: 7, period: "", round: 1, version: 3, due_on: "2026-12-20", due_unconfirmed: true,
    state_label: "課題の把握", standing: "overdue", events: [event],
    next: [{state: "draft", label: "原案", requires: []}, {state: "consent", label: "同意", requires: ["nursing.nurse"]}]};
  const start = {period: "2026-12", round: 0, state_label: "予定", requires: [], due_on: null, due_unconfirmed: false, standing: ""};
  const plan = {kind: "nursing.plan", label: "合成の計画", enabled: true, starts: [], rows: [row], omitted: 0};
  const month = {kind: "nursing.month", label: "合成の月次", enabled: true, starts: [start, {...start, period: "2026-11", due_on: "2026-12-10", standing: "overdue"}], rows: [], omitted: 0};
  const asked = [], patient = {patient_id: 3, name: "合成 花子"};
  const show = async answer => {
    sandbox.patientApi = async (kind, params) => {asked.push([kind, params.patient]); return answer();};
    const box = sandbox.patientWorkflowsCard(patient, () => true);
    await settle();
    return box;
  };
  try {
    Object.assign(hc, {patient: 3, actor: 1, scope: "all", readOnly: false, staff: [{staff_id: 1, active: 1, qualifications: []}],
      meta: {...hc.meta, write_level: "clinical_confirm", qualification_labels: {"nursing.nurse": "合成看護職"}}});
    const box = await show(() => ({items: [plan, month]}));
    assert.deepEqual(asked[0], ["hc/patient-workflows", 3]);
    assert.equal(box.hidden, false);
    assert.match(content(box), /期限超過/);
    assert.match(content(box), /休業日・祝日の登録が未確認/);
    assert.match(content(box), /合成 甲[^]*合成の理由/);
    assert.match(content(box), /記録が見つかりません/);
    assert.equal(box.querySelectorAll("button").filter(node => content(node) === "始める").length, 2,
      "an earlier month still waited for can be started too");
    assert.ok(button(box, "「原案」にする"));
    assert.ok(button(box, "始める"));
    assert.equal(button(box, "「同意」にする"), null, "a step that asks for a qualification is not offered without it");
    assert.match(content(box), /「同意」にできるのは、職員認証でログインした合成看護職だけです/);
    // The reason is optional: the real dialog, accepted with an empty one, still saves.
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    const posts = [];
    sandbox.hcPost = async (op, data) => {posts.push([op, data]); throw Error("合成の保存失敗");};
    for (const label of ["始める", "「原案」にする"]) {
      button(box, label).onclick();
      await settle();
      document.body.querySelector(".action-review").querySelector("form").onsubmit({preventDefault() {}});
      await settle();
    }
    assert.equal(JSON.stringify(posts), JSON.stringify([
      ["workflow.start", {patient: 3, expected_round: 0, values: {kind: "nursing.month", period: "2026-12", reason: ""}}],
      ["workflow.advance", {id: 7, expected_version: 3, values: {state: "draft", reason: ""}}]]));
    button(box, "「原案」にする").onclick();
    await settle();
    button(document.body.querySelector(".action-review"), "戻る").onclick();
    await settle();
    assert.equal(posts.length, 2, "a cancelled confirmation saves nothing");
    await checkRefusedSaveKeepsText(box);
    // A step of a workflow is no appointment: its confirmation speaks of the step.
    const finding = {visits: [], target_key: "workflow:7", fingerprint: "f", review_version: 1,
      detail: {patient_id: 3, patient_name: "合成 花子", text: "合成の期限"}};
    const asks = async (attrs, press) => {
      const item = run("checkFinding")({...finding, ...attrs}, {start: "2026-12-01", end: "2026-12-31", visits: {}}, () => {}, () => {}, {});
      button(item, press).onclick();
      await settle();
      const dialog = document.body.querySelector(".action-review"), text = content(dialog);
      button(dialog, "戻る").onclick();
      await settle();
      return text;
    };
    const step = await asks({rule: "workflow_soon"}, "内容を確認");
    assert.match(step, /この工程を確認済みにしますか[^]*工程の状態か期限が変わると、再び確認待ちに表示されます/);
    assert.doesNotMatch(step, /予定/);
    const undone = await asks({rule: "workflow_soon", decision: {actor: 1, created_at: 1797000000, note: ""}}, "確認を取り消す");
    assert.match(undone, /工程の記録は変わりません/);
    assert.doesNotMatch(undone, /訪問予定/);
    assert.match(await asks({rule: "no_visits_in_period"}, "内容を確認"), /予定をこのままにしますか[^]*対象の予定が変わると/);
    hc.staff = [{staff_id: 1, active: 1, qualifications: ["nursing.nurse"]}];
    assert.ok(button(await show(() => ({items: [plan]})), "「同意」にする"));
    const off = await show(() => ({items: [{...plan, enabled: false, rows: [{...row, next: []}]}]}));
    assert.equal(button(off, "「原案」にする"), null);
    assert.match(content(off), /いま使われていません/);
    assert.equal((await show(() => ({items: []}))).hidden, true, "nothing declared or recorded adds no card");
    const failed = await show(() => {throw Error("合成の失敗");});
    assert.equal(failed.hidden, false, "a failed read is not shown as no workflow");
    assert.match(content(failed), /進みを読み込めませんでした/);
    sandbox.patientApi = async () => ({items: [plan]});
    const late = sandbox.patientWorkflowsCard(patient, () => true);
    hc.patient = 4;
    await settle();
    assert.doesNotMatch(content(late), /合成の計画/, "an answer for the previous patient is dropped");
  } finally {
    document.activeElement = focused;
    Object.assign(hc, {patient: before.patient, actor: before.actor, scope: before.scope, meta: before.meta, staff: before.staff, readOnly: before.readOnly});
    Object.assign(sandbox, {patientApi: before.patientApi, hcPost: before.hcPost, ResizeObserver: before.ResizeObserver});
    Object.assign(Element.prototype, {showModal: oldShow, close: oldClose});
  }
}

// The copies received for one patient: the version in force leads, older ones stay, and a new version follows the shown one.
async function checkReceivedDocuments() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), view = document.getElementById("panel-view");
  const before = {patient: hc.patient, actor: hc.actor}, saved = {api: sandbox.api, hcPost: sandbox.hcPost, ResizeObserver: sandbox.ResizeObserver};
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close;
  const base = {patient_id: 3, kind: "care.plan_copy", label: "合成の計画の写し", received_on: "2026-06-01", organization_id: 5,
    issued_on: null, valid_from: null, valid_until: null, supersedes: null, note: "", staff_name: "合成 甲", created_at: 1797000000,
    reversed_at: null, reversed_by: null, enabled: true, standing: "", file: null};
  const first = {...base, receipt_id: 1, organization_name: "旧名の合成事業所", document_version: "第1版", state: "superseded"};
  const second = {...base, receipt_id: 2, organization_name: "合成事業所", document_version: "第2版", state: "current", supersedes: 1,
    valid_until: "2026-06-24", standing: "soon"};
  const page = {items: [second, first], kinds: {"care.plan_copy": "合成の計画の写し"}, orders: {}, files: [],
    organizations: [{organization_id: 5, name: "合成事業所"}]};
  const show = async answer => {
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/received-documents"); assert.equal(params.patient, 3); return answer();
    };
    const box = sandbox.receivedDocumentsSection({patient_id: 3, name: "合成 花子"}, () => true);
    assert.equal(button(box, "＋ 受け取りを記録").hidden, true, "nothing is offered before the kinds are read");
    view.replaceChildren(box);
    await settle();
    return box;
  };
  try {
    Object.assign(hc, {patient: 3, actor: 1});
    const box = await show(() => page);
    assert.equal(button(box, "＋ 受け取りを記録").hidden, false);
    const past = find(box, node => node.className === "clinical-history");
    assert.match(content(past), /前の版・打ち消した記録（1件）[^]*第1版[^]*前の版[^]*旧名の合成事業所/);
    assert.doesNotMatch(content(past), /第2版/);
    assert.match(content(box), /第2版[^]*期限が近い/);
    assert.equal(button(past, "この記録を打ち消す"), null, "a version that was followed offers no change");

    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    const posts = [];
    sandbox.hcPost = async (op, data) => {posts.push([op, data]); throw Error("合成の保存失敗");};
    button(box, "この記録を打ち消す").onclick();
    await settle();
    const review = document.body.querySelector(".action-review");
    assert.match(content(review), /元の記録は残ります。前の版が今の版に戻ります。/);
    assert.equal(posts.length, 0, "nothing is saved before the confirmation");
    review.querySelector("form").onsubmit({preventDefault() {}});
    await settle();
    assert.equal(JSON.stringify(posts), JSON.stringify([["received-document.reverse", {id: 2}]]));

    button(box, "新しい版を受け取った").onclick();
    await settle();
    const form = find(box, node => node.tagName === "form");
    assert.equal(form.querySelector('[name="kind"]'), null, "a new version keeps the kind of the one it follows");
    assert.equal(String(form.querySelector('[name="organization_id"]').value), "5");
    assert.match(content(form), /第2版[^]*の次の版です/);

    const off = await show(() => ({...page, items: [{...second, enabled: false, standing: ""}], kinds: {}}));
    assert.equal(button(off, "この記録を打ち消す"), null);
    assert.equal(button(off, "新しい版を受け取った"), null);
    assert.equal(button(off, "＋ 受け取りを記録").hidden, true, "a disabled module offers no new record");
    assert.match(content(await show(() => ({...page, items: []}))), /記録はありません。/);
    const failure = await show(() => {throw Error("合成の失敗");}), failed = content(failure);
    assert.equal(button(failure, "＋ 受け取りを記録").hidden, true, "a failed first read cannot tell what may be recorded");
    assert.match(failed, /受け取った文書を読み込めませんでした。/);
    assert.doesNotMatch(failed, /記録はありません/, "a failed read is not shown as no record");
  } finally {
    view.replaceChildren();
    Object.assign(hc, before);
    Object.assign(sandbox, saved);
    Object.assign(Element.prototype, {showModal: oldShow, close: oldClose});
  }
}

// What was handed over and who confirmed which version: a missing or unreadable answer is never a statement about the reader.
async function checkCommunications() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), view = document.getElementById("panel-view");
  const before = {patient: hc.patient, actor: hc.actor, scope: hc.scope, meta: hc.meta};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, ResizeObserver: sandbox.ResizeObserver, crypto: sandbox.crypto};
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close, focused = document.activeElement;
  const now = {version: 2, digest: "b".repeat(64)};
  const told = {target: "communication", id: 7, patient_id: 3, recipient_type: "facility", recipient_id: 5, done_on: "2026-06-01",
    version: 1, created_at: 1797000000, reversed: false, note: "合成の変更点", current: now, partial: false, patient: "合成 花子",
    recipient: "合成ホーム", label: "合成の計画", method_label: "電話", staff_name: "合成 甲", changed: true, state: "previous",
    state_label: "前の版への確認", writable: true, confirmations: [{confirmation_id: 9, confirmed_by: "合成 看護", confirmed_role: "看護師",
      confirmed_on: "2026-06-02", confirmed_version: 1, confirmed_digest: "a".repeat(64), staff_name: "合成 乙", created_at: 1797000000,
      source_label: "職員の聞き取り", reversed: false}]};
  const none = {...told, id: 8, state: "none", state_label: "確認の記録が見つかりません", confirmations: []};
  const provision = {...none, target: "provision", id: 10, done_on: "2026-02-30", label: "訪問報告書　確定 第1版",
    method_label: "FAX", note: "", provided_date_state: "unknown", provision_target_date: null};
  const subject = {kind: "care.plan", kind_label: "合成の計画", subject_id: 4, patient_id: 3, label: "12月分", ...now, patient: "合成 花子"};
  const page = {items: [told, none, provision], omitted: 0, limits: {summary: 200, person: 60}, contacts: {"facility/5": [{id: 6, name: "合成 窓口", role: "相談員"}]},
    choices: {offered: true, subjects: [subject], unavailable: [], recipients: [{type: "facility", id: 5, name: "合成ホーム"}], methods: {phone: "電話"}}};
  const patient = {patient_id: 3, name: "合成 花子"};
  const show = async answer => {
    sandbox.api = async (kind, params) => {assert.equal(kind, "hc/communications"); assert.equal(params.patient, 3); return answer();};
    const box = sandbox.patientCommunications(patient, () => true);
    assert.equal(button(box, "＋ 伝達を記録").hidden, true, "nothing is offered before the subjects are read");
    view.replaceChildren(box);
    await settle();
    return box;
  };
  try {
    Object.assign(hc, {patient: 3, actor: 1, scope: "all", meta: {...hc.meta, request_key_ops: ["communication.record", "communication.confirm"]}});
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    let keys = 0;
    sandbox.crypto = {randomUUID: () => `synthetic-request-key-000${++keys}`};
    const posts = [];
    sandbox.hcPost = async (op, data) => {posts.push([op, JSON.parse(JSON.stringify(data))]); throw Error("合成の保存失敗");};
    const box = await show(() => page), text = content(box);
    assert.match(text, /前の版への確認[^]*合成 看護（看護師）[^]*確認の記録が見つかりません[^]*渡した後に変更/);
    assert.match(text, /2026-02-30（不正な日付）/);
    assert.doesNotMatch(text, /2026年3月2日/);
    const provided = find(box, node => node.dataset?.handed === "provision-10");
    assert.match(content(provided), /日付の確認が必要/);
    assert.match(content(provided), /対象の訪問日[\s\S]*確認できません/);
    assert.doesNotMatch(text, /届いた|読んだ|確認されなかった|未確認/);

    button(box, "この確認を打ち消す").onclick();
    await settle();
    const review = document.body.querySelector(".action-review");
    assert.match(content(review), /合成 看護（看護師）[^]*元の記録は残ります/);
    assert.equal(posts.length, 0, "nothing is saved before the confirmation");
    review.querySelector("form").onsubmit({preventDefault() {}});
    await settle();
    assert.deepEqual(posts.shift(), ["communication.confirm-reverse", {id: 9}]);

    button(box, "相手の確認を記録").onclick();
    let form = find(box, node => node.tagName === "form"), input = name => form.querySelector(`[name="${name}"]`);
    assert.match(content(form), /前の版への確認として残ります/, "the form says which version is confirmed");
    input("recipient_contact_id").value = "6";
    input("recipient_contact_id").dispatchEvent({type: "change", target: input("recipient_contact_id")});
    assert.deepEqual([input("confirmed_by").value, input("confirmed_role").value], ["合成 窓口", "相談員"]);
    input("confirmed_on").value = "2026-06-03";
    await form.onsubmit({preventDefault() {}});
    const [op, {request_key: key, ...body}] = posts.shift();
    assert.equal(op, "communication.confirm"); assert.ok(key);
    assert.deepEqual(body, {target: "communication", id: 7, expected: now, values: {recipient_contact_id: 6, confirmed_by: "合成 窓口",
      confirmed_role: "相談員", confirmed_on: "2026-06-03"}});

    const fresh = await show(() => page);
    button(fresh, "＋ 伝達を記録").onclick();
    await settle();
    form = find(fresh, node => node.tagName === "form");
    assert.match(content(form), /「連絡の記録」に残してください/, "a call's result belongs to the contact record");
    for (const [name, value] of [["subject", "0"], ["recipient", "0"], ["method", "phone"], ["told_on", "2026-06-04"], ["summary", "合成の要約"]]) input(name).value = value;
    await form.onsubmit({preventDefault() {}});
    const [recorded, {request_key: again, ...sent}] = posts.shift();
    assert.equal(recorded, "communication.record"); assert.ok(again);
    assert.deepEqual(sent, {expected: now, values: {method: "phone", told_on: "2026-06-04", summary: "合成の要約", patient_id: 3,
      subject_kind: "care.plan", subject_id: 4, recipient_type: "facility", recipient_id: 5}});

    // Both forms keep the version they were opened with. After a conflict they say that saving cannot help, and
    // reading again sends the new version.
    const latest = {version: 3, digest: "c".repeat(64)};
    let answer = page;
    const clash = await show(() => answer), refused = [];
    let discard;
    sandbox.reviewAction = async request => {discard = request.accept; return true;};
    sandbox.hcPost = async (_op, data) => {
      refused.push(JSON.parse(JSON.stringify(data.expected)));
      document.activeElement = document.body;
      throw Object.assign(Error("合成の競合"), {code: "version_conflict", fields: []});
    };
    const fill = values => {
      for (const [name, value] of values) input(name).value = value;
      form.dispatchEvent({type: "input", target: input(values[0][0])});
    };
    const spoken = [["summary", "合成の要約"], ["subject", "0"], ["recipient", "0"], ["method", "phone"], ["told_on", "2026-06-04"]];
    button(clash, "＋ 伝達を記録").onclick();
    await settle();
    form = find(clash, node => node.tagName === "form");
    fill(spoken);
    answer = {...page, items: [{...told, current: latest}], choices: {...page.choices, subjects: [{...subject, ...latest}]}};
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.match(content(clash), /このままでは保存できません。表示を更新してください/);
    assert.equal(document.activeElement, button(clash, "伝える内容の表示を更新する"), "the way on has the focus, not the refusal below the form");
    document.activeElement = document.body;
    assert.doesNotMatch(content(clash), /入力を保存するか/, "saving again would be refused again");
    button(clash, "伝える内容の表示を更新する").onclick(); await settle();
    assert.equal(discard, "入力を破棄して更新");
    assert.notEqual(find(clash, node => node.tagName === "form"), form);
    form = find(clash, node => node.tagName === "form");
    assert.equal(document.activeElement, form.parentNode, "the focus continues at the part that was read again");
    assert.doesNotMatch(content(clash), /このままでは保存できません/);
    fill(spoken);
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(refused.splice(0), [now, latest]);

    answer = page;
    const asked = await show(() => answer), expected = [now, latest];
    for (const [index, version] of expected.entries()) {
      button(asked, "相手の確認を記録").onclick();
      form = find(asked, node => node.tagName === "form");
      fill([["confirmed_by", "合成 看護"], ["confirmed_on", "2026-06-03"]]);
      answer = {...page, items: [{...told, current: latest}]};
      await form.onsubmit({preventDefault() {}}); await settle();
      assert.deepEqual(refused[index], version);
      assert.match(content(asked), /このままでは保存できません。表示を更新してください/);
      assert.equal(document.activeElement, button(asked, "確認する内容の表示を更新する"));
      assert.equal(asked.querySelector(".draft-refresh").scrollOptions.block, "nearest");
      assert.doesNotMatch(content(asked), /入力を保存するか/);
      document.activeElement = document.body;
      button(asked, "確認する内容の表示を更新する").onclick(); await settle();
      assert.doesNotMatch(content(asked), /このままでは保存できません/);
      assert.equal(document.activeElement.tagName, "h4");
      assert.equal(document.activeElement.parentNode.dataset.handed, "communication-7", "the focus continues at the same record");
    }

    // A saved confirmation and a reversal redraw the list: the focus does not fall back to the page.
    const elsewhere = document.createElement("input");
    let lands = document.body;
    sandbox.hcPost = async () => {document.activeElement = lands; return {record: {confirmation_id: 11, version: 1}};};
    answer = page;
    const kept = await show(() => answer);
    button(kept, "相手の確認を記録").onclick();
    form = find(kept, node => node.tagName === "form");
    fill([["confirmed_by", "合成 看護"], ["confirmed_on", "2026-06-03"]]);
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(document.activeElement.parentNode?.dataset.handed, "communication-7");
    document.activeElement = null;
    button(kept, "この確認を打ち消す").onclick(); await settle();
    assert.equal(document.activeElement.parentNode?.dataset.handed, "communication-7");
    // Inside an open part that is not the history of reversed records, the focus still goes to the record itself.
    const around = document.createElement("details");
    around.open = true; view.replaceChildren(around); around.append(kept);
    document.activeElement = null;
    button(kept, "この確認を打ち消す").onclick(); await settle();
    assert.equal(document.activeElement.tagName, "h4");
    assert.equal(document.activeElement.parentNode.dataset.handed, "communication-7");
    assert.equal(document.activeElement.scrollOptions.block, "nearest");
    answer = {...page, items: [{...told, reversed: true, writable: false}, none]};
    button(kept, "この伝達を打ち消す").onclick(); await settle();
    assert.equal(document.activeElement.tagName, "summary", "a reversed record is in the closed history");
    // While another record's form holds the list, the reversal does not claim the focus of a later re-read. The form is
    // open before the reversal, or opens while the list is read again.
    for (const during of [false, true]) {
      let list = () => page;
      const busy = await show(() => list());
      const typing = () => {
        button(busy.querySelector('[data-handed="communication-8"]'), "相手の確認を記録").onclick();
        form = find(busy, node => node.tagName === "form");
        fill([["confirmed_by", "合成 看護"]]);
      };
      if (during) list = () => {typing(); return page;};
      else typing();
      button(busy, "この確認を打ち消す").onclick(); await settle();
      assert.match(content(busy), /伝達と確認の再表示を保留しています/);
      list = () => page;
      const again = button(busy, "伝達と確認の表示を更新する");
      document.activeElement = again;
      again.onclick(); await settle();
      assert.equal(find(busy, node => node.tagName === "form"), null, "the list was drawn again");
      assert.notEqual(document.activeElement?.parentNode?.dataset?.handed, "communication-7");
    }
    answer = page;
    const left = await show(() => answer);
    lands = elsewhere;
    button(left, "この確認を打ち消す").onclick(); await settle();
    assert.equal(document.activeElement, elsewhere, "a reader who has moved on is left alone");

    // The list cannot be read after the change: the retry that takes its place has the focus and comes into view.
    lands = document.body;
    let reading = () => page;
    const lost = await show(() => reading());
    reading = () => {throw Error("合成の失敗");};
    button(lost, "この確認を打ち消す").onclick(); await settle();
    assert.equal(document.activeElement, button(lost, "もう一度読み込む"));
    assert.equal(lost.querySelector(".read-problem").scrollOptions.block, "nearest");

    const quiet = await show(() => ({...page, items: [{...none, writable: false}], choices: {...page.choices, offered: false}}));
    assert.equal(button(quiet, "＋ 伝達を記録").hidden, true, "without a declared subject nothing can be recorded");
    assert.equal(button(quiet, "相手の確認を記録"), null);
    const failed = content(await show(() => {throw Error("合成の失敗");}));
    assert.match(failed, /伝達と確認を読み込めませんでした。/);
    assert.doesNotMatch(failed, /見つかりません/, "a failed read is not shown as no record");

    // Below a schedule that was handed over, only that month's records are read and nothing new is told from there.
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/recipient-communications");
      assert.deepEqual({...params}, {recipient_type: "facility", recipient_id: 5, month: "2026-06"});
      return {...page, choices: undefined, contacts: {}, items: [{target: "handover", id: 8, done_on: "2026-06-01", reversed: false,
        partial: true, label: "2026年6月の予定表", state: "none", state_label: "確認の記録が見つかりません", writable: false},
      {...none, id: 9, target: "handover", label: "2026年6月の予定表", patient_id: null, patient: null, note: "", note_withheld: true}]};
    };
    const month = sandbox.recipientCommunications({recipient_type: "facility", recipient_id: 5}, {month: "2026-06", heading: "相手の確認"});
    view.replaceChildren(month);
    await settle();
    const [outside, inside] = month.querySelectorAll(".contact-entry");
    assert.match(content(outside), /2026年6月の予定表[^]*確認の記録が見つかりません[^]*渡した日[^]*閲覧範囲外の患者を含みます/);
    assert.doesNotMatch(content(outside), /undefined|方法|記録\n|メモ/, "only the day and the state are known");
    assert.equal(button(outside, "相手の確認を記録"), null);
    assert.match(content(inside), /メモがあるかどうかは、事業所全体の起動で確かめられます/);
    assert.doesNotMatch(content(box), /メモがあるかどうか/);
    assert.equal(button(month, "伝達を記録"), null);

    // A schedule that covers a patient outside the launch scope comes without the method and the time of its handover.
    const handed = {id: 8, date: "2026-06-01", reversed: false, same_schedule: true};
    const schedule = async more => {
      sandbox.buildRecipientOutput(view, {recipient_type: "facility", recipient_id: 5, month: "2026-06", name: "合成ホーム"},
        {schedule: [], fields: [], recipient: {name: "合成ホーム", active: 1}, revision: "r", issued_at: null, ...more}, () => {});
      await settle();
      return content(view);
    };
    const limited = await schedule({partial: true, handovers: [handed]});
    assert.match(limited, /前回の記録[^]*渡した履歴（1件）/);
    assert.doesNotMatch(limited, /undefined|FAX|記録日時|時刻未取得/);
    assert.match(await schedule({handovers: [{...handed, method: "fax", at: 1797000000}]}), /前回の記録[^]* ・ FAX[^]*記録日時/);
  } finally {
    document.activeElement = focused;
    view.replaceChildren();
    Object.assign(hc, before);
    Object.assign(sandbox, saved);
    Object.assign(Element.prototype, {showModal: oldShow, close: oldClose});
  }
}

// An order names its physician and its period; what the form asks for follows the chosen kind.
async function checkReceivedOrders() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), view = document.getElementById("panel-view");
  const before = {patient: hc.patient, actor: hc.actor}, saved = {api: sandbox.api, hcPost: sandbox.hcPost};
  const order = {receipt_id: 1, patient_id: 3, kind: "care.order", label: "合成の指示書", state: "current", received_on: "2026-06-01",
    organization_id: 5, organization_name: "合成事業所", document_version: "第1版", physician_name: "合成 医師", issued_on: "2026-06-01",
    valid_from: "2026-06-01", valid_until: "2026-06-14", supersedes: null, note: "", staff_name: "合成 甲", created_at: 1797000000,
    reversed_at: null, reversed_by: null, enabled: true, standing: "", file: null};
  const page = {items: [order], kinds: {"care.order": "合成の指示書", "care.letter": "合成の情報提供書"}, files: [],
    orders: {"care.order": {max_days: 14, max_months: null}}, organizations: [{organization_id: 5, name: "合成事業所"}]};
  try {
    Object.assign(hc, {patient: 3, actor: 1});
    sandbox.api = async () => page;
    const box = sandbox.receivedDocumentsSection({patient_id: 3, name: "合成 花子"}, () => true);
    view.replaceChildren(box);
    await settle();
    assert.match(content(box), /指示した医師[^]*合成 医師/);

    button(box, "＋ 受け取りを記録").onclick();
    await settle();
    const form = find(box, node => node.tagName === "form"), input = name => form.querySelector(`[name="${name}"]`);
    const asks = () => ["physician_name", "issued_on", "valid_from", "valid_until"].map(name => input(name).getAttribute("aria-required"));
    const pick = kind => {input("kind").value = kind; input("kind").dispatchEvent({type: "change", target: input("kind")});};
    const doctor = input("physician_name").closest(".hc-field"), period = input("valid_until").closest(".hc-field");
    assert.equal(doctor.hidden, true, "no physician is asked for before a kind is chosen");
    pick("care.order");
    assert.equal(doctor.hidden, false);
    assert.deepEqual(asks(), ["true", "true", "true", "true"]);
    assert.match(content(period), /開始の日を含めて14日まで/);

    const posts = [];
    let fields = ["valid_until"];
    sandbox.hcPost = async (op, data) => {
      posts.push([op, data.values]);
      throw Object.assign(Error("入力を確認してください。"), {code: "invalid_fields", fields});
    };
    const refused = async (start, end) => {
      Object.assign(input("valid_from"), {value: start}); Object.assign(input("valid_until"), {value: end});
      await form.onsubmit({preventDefault() {}});
      return content(period);
    };
    input("physician_name").value = "合成 医師";
    assert.match(await refused("2026-06-10", "2026-06-09"), /開始と同じ日か、それより後の日付/);
    assert.match(await refused("2026-06-10", "2026-06-24"), /開始の日を含めて14日までの日付/);
    assert.match(await refused("2026-06-10", ""), /有効期間の終わりを入力してください/);
    // Every blank date is asked for; one typed halfway is a date to check.
    fields = ["issued_on", "valid_from"];
    await refused("", "2026-06-24");
    const said = name => content(input(name).closest(".hc-field"));
    assert.match(said("issued_on"), /文書の日付を入力してください/);
    assert.match(said("valid_from"), /有効期間の開始を入力してください/);
    input("issued_on").validity = {badInput: true};
    await refused("", "2026-06-24");
    assert.match(said("issued_on"), /文書の日付の年・月・日を確かめてください/);
    input("issued_on").validity = {};
    fields = ["valid_until"];
    assert.equal(posts[0][0], "received-document.record");
    assert.equal(posts[0][1].physician_name, "合成 医師");

    const change = kind => {pick(kind); form.dispatchEvent({type: "input", target: input("kind")});};
    await refused("2026-06-10", "2026-06-24");
    change("care.letter");
    assert.doesNotMatch(content(period), /までの日付/, "how long the period may be follows the kind");
    change("care.order");
    await refused("2026-06-10", "2026-06-09");
    change("care.letter");
    assert.match(content(period), /開始と同じ日か、それより後の日付/, "an end before its start is wrong for every kind");
    change("care.order");
    fields = ["issued_on", "valid_from"];
    await refused("", "2026-06-24");
    fields = ["valid_until"];
    change("care.letter");
    assert.doesNotMatch(said("issued_on"), /確かめてください/, "what was refused for an order is not asked of another kind");
    assert.equal(doctor.hidden, true);
    assert.deepEqual(asks(), ["false", "false", "false", "false"]);
    assert.doesNotMatch(content(period), /14日/);
    await refused("2026-06-10", "2026-06-09");
    assert.equal(posts.at(-1)[1].physician_name, "", "a name typed for an order is not sent with another kind");
    // A saved form goes, and the focus it held continues at what replaced it.
    const store = id => {sandbox.hcPost = async (_op, data) => {
      document.activeElement = document.body;
      return {record: {...data.values, receipt_id: id, version: 1}};
    };};
    store(5);
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(document.activeElement, button(box, "＋ 受け取りを記録"));

    button(box, "新しい版を受け取った").onclick();
    await settle();
    const next = find(box, node => node.tagName === "form" && !node.querySelector('[name="kind"]'));
    assert.equal(next.querySelector('[name="physician_name"]').value, "合成 医師");
    assert.equal(next.querySelector('[name="valid_until"]').getAttribute("aria-required"), "true");
    assert.equal(next.querySelector('[name="valid_until"]').value, "", "the period of the new version is entered anew");
    const newer = {...order, receipt_id: 2, document_version: "第2版", supersedes: 1};
    sandbox.api = async () => ({...page, items: [newer, {...order, state: "superseded"}]});
    store(2);
    await next.onsubmit({preventDefault() {}}); await settle();
    assert.equal(document.activeElement.tagName, "h4");
    assert.match(content(document.activeElement), /第2版/, "the focus continues at the new version");
    assert.equal(document.activeElement.scrollOptions.block, "nearest");

    // A reader who moves on while the list is read again is left alone.
    const elsewhere = document.createElement("input"), third = {...order, receipt_id: 3, document_version: "第3版", supersedes: 2};
    button(box, "新しい版を受け取った").onclick();
    await settle();
    const last = find(box, node => node.tagName === "form" && !node.querySelector('[name="kind"]'));
    sandbox.api = async () => {document.activeElement = elsewhere; return {...page, items: [third, {...newer, state: "superseded"}]};};
    store(3);
    await last.onsubmit({preventDefault() {}}); await settle();
    assert.match(content(box), /第3版/);
    assert.equal(document.activeElement, elsewhere);
  } finally {
    view.replaceChildren();
    Object.assign(hc, before);
    Object.assign(sandbox, saved);
  }
}

async function checkPipelineCarried() {
  const run = code => vm.runInContext(code, sandbox), state = run("state");
  const before = {generation: state.generation, snapshotAt: state.snapshotAt, pipeline: state.pipeline, snapshotWarnings: state.snapshotWarnings};
  const adopt = pipeline => {
    sandbox.__pending = {generation_id: "g-carried", generated_at: 1797000000, pipeline};
    run("pendingSnapshotGeneration = __pending; usePendingSnapshot()");
  };
  try {
    run("pipelineDismissed = null");
    Object.assign(state, {generation: "g-before", pipeline: {collection_state: "ok", run_at: 100}});
    adopt({collection_state: "failed", run_at: 200, collected_at: 1797000000});
    assert.equal(state.generation, "g-carried");
    assert.equal(document.getElementById("pipeline-band").hidden, false, "a failure stays announced while the generation changes");
    // The probe's facts are used, but an older collection record never replaces a newer one.
    state.pipeline = {collection_state: "failed", run_state: "failed", run_at: 300, missing_rooms: 0, review_rooms: 1};
    adopt({collection_state: "ok", run_at: 200, incomplete_rooms: 4});
    assert.deepEqual([state.pipeline.collection_state, state.pipeline.run_at, state.pipeline.review_rooms, state.pipeline.incomplete_rooms],
      ["failed", 300, 1, 4]);
  } finally {
    Object.assign(state, before);
    run("delete globalThis.__pending; pendingSnapshot(null); pipelineDismissed = null; snapshotNote()");
  }
}

async function checkPipelineBandActions() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id), state = run("state");
  const before = state.pipeline, saved = {setScreen: sandbox.setScreen, openMenuScreen: sandbox.openMenuScreen}, home = run("hc"), enabled = home.enabled;
  const moves = [], rooms = byId("pipeline-band-rooms"), system = byId("pipeline-band-system"), focused = document.activeElement;
  const show = pipeline => {state.pipeline = pipeline; run("snapshotNote()");};
  try {
    home.enabled = true;
    run("pipelineDismissed = null");
    sandbox.setScreen = async (key, options) => moves.push([key, options.focusUncounted]);
    sandbox.openMenuScreen = (key, options) => moves.push([key, options.section]);
    show({collection_state: "failed", collected_at: 1797000000, incomplete_rooms: 0});
    assert.equal(rooms.hidden, true, "no link to an empty list");
    assert.equal(system.hidden, false);
    assert.match(byId("pipeline-band-text").textContent, /失敗しています（最終取得 .*それより後の投稿は.*MCSで確認してください/);
    show({collection_state: "failed"});
    assert.match(byId("pipeline-band-text").textContent, /失敗しています。新しい投稿は/, "without a time none is implied");
    for (const key of ["incomplete_rooms", "missing_rooms", "review_rooms"]) {
      show({collection_state: "partial", [key]: 1});
      assert.equal(rooms.hidden, false, key);
    }
    rooms.onclick(); system.onclick(); await tick();
    assert.deepEqual(moves, [["today", true], ["office", "system"]]);
    rooms.focus();
    show({collection_state: "failed"});
    assert.equal(document.activeElement, byId("patient-name"), "a removed control does not drop the focus");
    // Only the kinds decide whether a closed band returns.
    show({collection_state: "rechecking", missing_rooms: 1});
    run("dismissPipelineBand()");
    show({collection_state: "rechecking", missing_rooms: 3});
    assert.equal(byId("pipeline-band").hidden, true);
    show({collection_state: "partial", incomplete_rooms: 1});
    assert.equal(byId("pipeline-band").hidden, false);
  } finally {
    Object.assign(sandbox, saved); home.enabled = enabled; state.pipeline = before;
    run("pipelineDismissed = null; snapshotNote()");
    document.activeElement = focused;
  }
}

async function checkSheetRereadKeepsContent() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, checkSnapshotGeneration: sandbox.checkSnapshotGeneration, drawPatientData: sandbox.drawPatientData, invalidatePatient: sandbox.invalidatePatient};
  const page = new Element("div"), drawn = [], editor = new Element("form"), focused = document.activeElement;
  let answer, invalidated = 0, stamp;
  const query = document.querySelector;
  const open = () => {
    const sheet = new Element("div");
    sheet.className = "hc-sheet";
    stamp = run("sheetStamp")(7, () => true);
    const text = new Element("p"); text.textContent = "合成の患者情報";
    sheet.append(stamp, text); page.replaceChildren(sheet);
  };
  try {
    document.querySelector = () => null;
    document.body.append(page);
    run("pendingSnapshot(null)");
    Object.assign(home, {page, patient: 7, scope: "all", scopeResolved: null, user: null, actor: 1});
    sandbox.checkSnapshotGeneration = async () => {};
    sandbox.invalidatePatient = () => {invalidated++; page.replaceChildren();};
    sandbox.drawPatientData = async data => {
      drawn.push(data);
      const sheet = new Element("div"); sheet.className = "hc-sheet"; sheet.append(run("sheetStamp")(7, () => true));
      page.replaceChildren(sheet);
    };
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/sheet");
      assert.equal(params.actor, home.actor);
      return answer();
    };
    answer = async () => ({patient: {patient_id: 7}});
    await run("drawPatient")(7, "sheet", () => false);
    for (const read of [() => stamp.reread(), () => button(stamp, "更新する").onclick()]) {
      open();
      answer = async () => {throw new Error("合成の通信失敗");};
      await read(); await settle();
      assert.match(content(page), /合成の患者情報/, "a failed read keeps the shown sheet");
      assert.match(content(stamp), /時点の内容[\s\S]*最新の内容を読み込めませんでした。/);
      assert.equal(button(stamp, "更新する").getAttribute("aria-disabled"), null);
    }
    assert.deepEqual([drawn.length, invalidated], [0, 0]);
    let finish;
    answer = () => new Promise(resolve => {finish = resolve;});
    const waiting = stamp.reread(); await tick();
    assert.match(content(page), /合成の患者情報/, "the shown sheet stays until the new one arrives");
    page.append(editor); run("trackEditor")(editor, true, "合成の入力");
    finish({patient: {patient_id: 7}}); await waiting;
    assert.equal(drawn.length, 0, "an entry started during the read is not replaced");
    assert.match(content(stamp), /入力中または確認中のため/);
    run("trackEditor")(editor, false); editor.remove();
    // Another patient, or another operator, opened meanwhile: the late answer draws nothing.
    for (const change of [{patient: 8}, {actor: 2}]) {
      const late = stamp.reread(); await tick();
      Object.assign(home, change);
      finish({patient: {patient_id: 7}}); await late;
      assert.equal(drawn.length, 0);
      Object.assign(home, {patient: 7, actor: 1});
    }
    answer = async () => ({patient: {patient_id: 7, name: "合成 更新"}});
    await stamp.reread();
    assert.equal(drawn.length, 1);
    assert.doesNotMatch(content(page), /合成の患者情報/);
    open(); home.patient = 7;
    answer = async () => {throw Object.assign(new Error(), {code: "project_not_allowed"});};
    await stamp.reread();
    assert.equal(invalidated, 1, "a lost permission removes the sheet at once");
  } finally {
    run("trackEditor")(editor, false);
    Object.assign(sandbox, saved); page.remove(); document.querySelector = query;
    // The turn only moves forward, so a late read of this check never passes for a current one.
    Object.assign(home, before, {view: home.view});
    document.activeElement = focused;
  }
}

async function checkSheetLatestPosts() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, openLinkedMessage: sandbox.openLinkedMessage, invalidatePatient: sandbox.invalidatePatient};
  const link = {project_id: 101, project_ids: [101, 102], kind: "patient_room", since: null};
  const post = (id, at, attrs = {}) => ({project_id: 102, message_id: id, posted_at_ts: at, sender_name: "合成 職員" + id, body_state: "full", body_text: "合成の本文" + id, ...attrs});
  const items = [post(1, 1793491100), post(4, 1793491400, {body_text: null, body_state: "partial"}), post(2, 1793491200),
    post(3, 1793491300, {organization: "合成訪問室", profession: "看護師", facility_affiliation_match: true})];
  const opened = [];
  let reads = 0, answer, invalidated = 0;
  const open = async box => {box.open = true; await box.listeners.toggle(); await settle();};
  try {
    Object.assign(home, {scope: "all", scopeResolved: null, user: null, patient: 7, actor: 1});
    sandbox.api = async (kind, params) => {
      assert.deepEqual([kind, params.patient, params.project, params.shortcut], ["hc/sheet-timeline", 7, 101, "latest"]);
      reads++; return answer();
    };
    sandbox.openLinkedMessage = async (project, message, from) => opened.push([project, message, from.patient, from.expandOriginal]);
    sandbox.invalidatePatient = () => {invalidated++;};
    const room = {...link};
    answer = async () => ({patient: {patient_id: 7}, mcs: room, timeline: {...room, items}});
    const box = run("latestPosts")(link, () => true, 7);
    assert.equal(reads, 0, "a sheet alone reads no posts");
    await open(box); await open(box);
    assert.equal(reads, 1);
    const rows = box.querySelectorAll(".sheet-post");
    assert.deepEqual(rows.map(row => /職員(\d)/.exec(content(row))[1]), ["4", "3", "2"], "the three newest, newest first");
    assert.match(content(rows[0]), /本文未取得/);
    assert.match(content(rows[1]), /合成訪問室.*看護師.*投稿時の所属が施設の登録と一致/s);
    assert.match(content(run("post")(items.at(-1))), /看護師.*投稿時の所属が施設の登録と一致/s);
    for (const absent of [{organization: ""}, {facility_affiliation_match: false}, {body_state: "partial"}]) {
      const unmarked = {...items.at(-1), ...absent};
      assert.doesNotMatch(content(run("latestPost")(unmarked, () => {})), /施設の登録と一致/);
      assert.doesNotMatch(content(run("post")(unmarked)), /施設の登録と一致/);
    }
    assert.match(content(rows[1]), /原文を開く/);
    assert.doesNotMatch(content(rows[0]), /合成訪問室|看護師/);
    rows[1].onclick(); await tick();
    assert.deepEqual(opened, [[102, 3, 7, true]]);
    assert.doesNotMatch(content(rows[0]), /原文を開く/);
    rows[0].onclick(); await tick();
    assert.deepEqual(opened[1], [102, 4, 7, false]);
    const deleted = run("latestPost")({...items.at(-1), body_state: "deleted"}, () => {});
    assert.doesNotMatch(content(deleted), /合成訪問室|看護師|原文を開く|施設の登録と一致/);
    assert.match(content(deleted), /削除された投稿/);
    // Posts of another pair of rooms, or of another patient, are never shown.
    for (const wrong of [{mcs: {...room, project_ids: [101, 103]}}, {patient: {patient_id: 8}}, {timeline: {...room, items: [post(9, 1, {project_id: 999})]}}]) {
      answer = async () => ({patient: {patient_id: 7}, mcs: room, timeline: {...room, items}, ...wrong});
      const other = run("latestPosts")(link, () => true, 7);
      await open(other);
      assert.equal(other.querySelectorAll(".sheet-post").length, 0);
      assert.match(content(other), /直近の投稿を読み込めませんでした/);
    }
    answer = async () => ({patient: {patient_id: 7}, mcs: room, timeline: {...room, items: []}});
    const none = run("latestPosts")(link, () => true, 7);
    await open(none);
    assert.match(content(none), /保存済みの投稿はありません/);
    answer = async () => {throw Object.assign(new Error(), {code: "project_not_allowed"});};
    await open(run("latestPosts")(link, () => true, 7));
    assert.equal(invalidated, 1);
  } finally {Object.assign(sandbox, saved); Object.assign(home, before);}
}

function checkMemberReviewLink() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {openPatient: sandbox.openPatient, setTimeout: sandbox.setTimeout};
  const clock = run("Date"), original = clock.now, opened = [], host = new Element("div");
  const review = {patient_id: 7, count: 2, valid_until: 1010, valid_for_seconds: 90};
  let expiry, active = true;
  const build = changes => sandbox.memberReviewLink(7, {...review, ...changes}, () => active);
  try {
    Object.assign(home, {enabled: true, readOnly: false, actor: 1, scope: "all"});
    document.body.append(host);
    clock.now = () => 1000000;
    sandbox.openPatient = (id, options) => opened.push([id, options.tab, options.section]);
    sandbox.setTimeout = (fn, ms) => {expiry = {fn, ms};};
    for (const bad of [{count: 0}, {count: -1}, {patient_id: 8}, {patient_id: "7"}, {valid_until: 1000},
      {valid_for_seconds: 0}, {valid_until: null}, {valid_until: "1010"}]) assert.equal(build(bad), null);
    home.readOnly = true; assert.equal(build(), null); home.readOnly = false;
    home.scope = "mine"; home.scopeResolved = {patients: [8]}; assert.equal(build(), null);
    home.scope = "all";
    const link = build();
    host.append(link);
    assert.equal(expiry.ms, 10000, "opening a saved visit never renews the observation");
    link.onclick();
    assert.deepEqual(opened, [[7, "edit", "organizations"]]);
    active = false; link.onclick(); active = true;
    home.actor = 2; link.onclick(); link.refreshActor();
    assert.ok(!host.contains(link));
    const next = build({valid_for_seconds: 1});
    host.append(next);
    assert.equal(expiry.ms, 1000);
    clock.now = () => 1001000;
    next.onclick();
    assert.equal(opened.length, 1, "a delayed expiry timer must not leave a stale action");
    const last = build();
    host.append(last); expiry.fn();
    assert.ok(!host.contains(last));
  } finally {
    host.remove(); clock.now = original; Object.assign(sandbox, saved); Object.assign(home, before);
  }
}

async function checkSheetBriefCaveats() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const link = {project_id: 11, kind: "patient_room", since: null}, box = new Element("div");
  const same = "合成の期間は取得完了が未確認です。", empty = "合成の解析は未完了です。";
  const section = (key, attrs) => ({key, title: key, head: [same, "合成の見出し"], items: [], notes: [], empty, page: 0, pages: 1, ...attrs});
  try {
    Object.assign(home, {scope: "all", scopeResolved: null, user: null});
    const sections = [section("changes"), section("background"), section("signals", {head: [], notes: [same, "合成の片方だけ未取得"], empty: "合成の記録は見つかりません。"})];
    await run("sheetBrief")(box, link, () => true, 3, {project: 11, result: Promise.resolve({patient_id: 3, mcs: link,
      data: {project_id: 11, since: null, sections, snapshot: {generation_id: "g"}}})});
    const text = content(box), count = part => text.split(part).length - 1;
    assert.equal(count(same), 1, "a caveat shared by the panels is said once");
    assert.equal(count(empty), 1);
    assert.equal(count("合成の見出し"), 2, "an ordinary heading stays on each panel");
    assert.equal(count("合成の片方だけ未取得"), 1);
    assert.match(text, /合成の記録は見つかりません。/);
    assert.equal(box.querySelectorAll(".empty").filter(node => node.textContent === "未確認").length, 2, "an unread panel is not shown as an empty one");
  } finally {Object.assign(home, before);}
}

async function checkRadioGroupMarks() {
  const run = code => vm.runInContext(code, sandbox), form = new Element("form");
  const radio = (name, value) => {
    const field = new Element("label"), input = new Element("input");
    field.className = "hc-field"; Object.assign(input, {type: "radio", name, value}); field.append(input); form.append(field);
    return input;
  };
  const focused = document.activeElement, [first, second, other] = [radio("choice", "a"), radio("choice", "b"), radio("other", "a")];
  const problems = run("formProblems")(form);
  form.append(problems.summary);
  problems.show([{input: first, text: "合成の選択が必要です。"}, {input: other, text: "合成の別の選択が必要です。"}]);
  form.listeners.input({target: second});
  assert.equal(first.getAttribute("aria-invalid"), null, "another answer of the group clears its mark");
  assert.doesNotMatch(content(form), /合成の選択が必要です/);
  assert.equal(other.getAttribute("aria-invalid"), "true", "a different group keeps its own mark");
  document.activeElement = focused;
}

async function checkReviewClosesWithOwner() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {MutationObserver: sandbox.MutationObserver, ResizeObserver: sandbox.ResizeObserver, showNotice: sandbox.showNotice, hcPost: sandbox.hcPost};
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close, focused = document.activeElement;
  const notices = [], observers = new Set(), page = new Element("div");
  let writes = 0;
  try {
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    sandbox.ResizeObserver = class {observe() {} disconnect() {}};
    sandbox.MutationObserver = class {
      constructor(callback) {this.callback = callback;}
      observe() {observers.add(this);}
      disconnect() {observers.delete(this);}
    };
    sandbox.showNotice = text => notices.push(text);
    sandbox.hcPost = async () => {writes++; return {};};
    document.body.append(page);
    Object.assign(home, {page, actor: 1});
    const start = () => {
      const actions = run("recordActions")("合成の操作", async () => {});
      page.replaceChildren(actions.box);
      return actions;
    };
    const decision = {op: "synthetic", body: {}, review: {title: "合成の確認", fields: [], accept: "確定"}, saved: "合成の保存"};
    const removed = start(), pending = removed.submit(decision); await tick();
    const dialog = document.body.querySelector(".action-review");
    assert.ok(dialog.open);
    for (const observer of observers) observer.callback();
    assert.ok(dialog.open, "an unrelated change keeps the review");
    // replaceChildren of the stub leaves removed nodes connected; remove() follows the browser.
    removed.box.remove();
    for (const observer of [...observers]) observer.callback();
    await pending;
    assert.equal(document.body.querySelector(".action-review"), null);
    assert.deepEqual(notices, ["画面を閉じたため、保存を中止しました。"]);
    assert.equal(observers.size, 0);
    assert.equal(writes, 0);
    const kept = start(), accepted = kept.submit(decision); await tick();
    document.body.querySelector(".action-review").querySelector("form").onsubmit({preventDefault() {}});
    await accepted;
    assert.equal(writes, 1, "an ordinary decision is still sent");
    assert.equal(notices.filter(text => /中止/.test(text)).length, 1);
    assert.equal(observers.size, 0);
  } finally {
    document.body.querySelector(".action-review")?.remove();
    page.remove(); Object.assign(home, before);
    for (const [key, value] of Object.entries(saved)) if (value === undefined) delete sandbox[key]; else sandbox[key] = value;
    Element.prototype.showModal = oldShow; Element.prototype.close = oldClose;
    document.activeElement = focused;
  }
}

// Reading before a review takes the focus off the pressed button; leaving the review gives it back.
async function checkClosedReviewReturnsFocus() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), {actor} = hc;
  const saved = sandbox.reviewAction, focused = document.activeElement, field = document.createElement("input");
  const actions = run("recordActions")("合成の操作", async () => {}), press = document.createElement("button");
  actions.controls.append(press);
  document.body.append(actions.box, field);
  let request = {op: "synthetic", body: {}, review: {title: "合成の確認", fields: []}}, after = document.body;
  const decide = async () => {
    press.focus();
    await actions.submit(async () => {document.activeElement = document.body; return request;});
  };
  try {
    hc.actor = 1;
    sandbox.reviewAction = async () => {document.activeElement = after; return null;};
    await decide();
    assert.equal(document.activeElement, press);
    after = field;
    await decide();
    assert.equal(document.activeElement, field, "a reader who has moved on is left alone");
    request = {notice: "合成の案内"};
    await decide();
    assert.equal(document.activeElement, press);
  } finally {
    actions.box.remove(); field.remove();
    sandbox.reviewAction = saved; hc.actor = actor; document.activeElement = focused;
  }
}

async function checkLookupsKeepCounts() {
  const run = code => vm.runInContext(code, sandbox);
  const saved = {fetch: sandbox.fetch, navBadgesStale: sandbox.navBadgesStale}, home = run("hc"), before = {...home};
  const signals = new Map(), {signal} = new AbortController();
  let stale = 0;
  try {
    Object.assign(home, {actor: 1, csrf: "synthetic"});
    sandbox.fetch = async (path, options) => {
      assert.equal(options.method, "POST");
      assert.equal(options.headers["X-MCS-CSRF"], home.csrf);
      signals.set(path, options.signal);
      return reply({ok: true});
    };
    sandbox.navBadgesStale = () => {stale++;};
    for (const op of ["route.map", "route.location", "route.background", "route.plan", "route.candidates", "route.suggest"]) {
      await run("hcPost")(op, {}, {quiet: true, signal});
      assert.equal(signals.get("api/hc/" + op), signal, op);
    }
    const previews = pharmacyLoaded
      ? ["visit-proposal.preview", "pharmacy/adopted-drug.preview", "pharmacy/usage-preset.preview", "pharmacy/residual.preview"]
      : ["visit-proposal.preview"];
    for (const op of previews) await run("hcPost")(op, {});
    assert.equal(stale, 0, "a lookup leaves the pending counts alone");
    for (const op of ["visit.update", "route.apply", "route.location.save"]) {
      await run("hcPost")(op, {}, {signal});
      assert.equal(signals.has("api/hc/" + op), true);
      assert.equal(signals.get("api/hc/" + op), undefined, op + " must receive a receipt even after a map closes");
    }
    assert.equal(stale, 3, "a write reads them again");
    // #1575: a refusal without a text of its own, then an answer that cannot be read.
    const failures = [[reply({error: "synthetic_refusal"}, false), "synthetic_refusal", /保存できませんでした/],
      [reply({}), "outcome_unknown", /保存結果を確認できませんでした/]];
    for (const [failed, code, saving] of failures) {
      sandbox.fetch = async () => failed;
      for (const op of ["route.map", ...previews]) {
        await assert.rejects(run("hcPost")(op, {}), error => error.code === code && !/保存/.test(error.message) &&
          /読み込めませんでした/.test(error.message), op);
      }
      await assert.rejects(run("hcPost")("visit.update", {}), error => error.code === code && saving.test(error.message));
      if (code === "synthetic_refusal") await assert.rejects(run("hcPost")("output", {}), /出力できませんでした/);
    }
    for (const lost of lostAnswers()) {
      sandbox.fetch = lost;
      await assert.rejects(run("hcPost")("output", {}), error => error.code === "outcome_unknown" &&
        /出力を確認できませんでした/.test(error.message) && !/保存/.test(error.message));
    }
  } finally {Object.assign(sandbox, saved); Object.assign(home, before);}
}

function checkBlankChoiceLeads() {
  const run = code => vm.runInContext(code, sandbox), choices = {"": "指定しない", 12: "合成 甲", 3: "合成 乙"};
  const values = option => run("field")(["synthetic", "合成の項目", "organization", option], null, "synthetic").querySelector("select")
    .options.map(node => node.value);
  assert.deepEqual(Object.keys(choices), ["3", "12", ""], "an object puts number-like keys before the blank one");
  assert.deepEqual(values(choices), ["", "3", "12"], "a record is never the default choice");
  assert.deepEqual(values({later: "後", earlier: "先"}), ["later", "earlier"], "other choices keep their order");
}

module.exports = [
  collected("errands beside the month counts", checkMonthlyErrandCount),
  collected("records past their keeping period", checkRecordRetention),
  collected("a retry in a redrawn part", checkRetryInRedrawnPart),
  collected("a closed review returns the focus", checkClosedReviewReturnsFocus),
  collected("workflows of one patient", checkPatientWorkflows),
  collected("documents received for one patient", checkReceivedDocuments),
  collected("the contact words of a month", checkMonthlyContactWords),
  collected("what was handed over and its confirmation", checkCommunications),
  collected("orders received for one patient", checkReceivedOrders),
  collected("pipeline carried on adoption", checkPipelineCarried),
  collected("pipeline band actions", checkPipelineBandActions),
  collected("sheet re-read keeps content", checkSheetRereadKeepsContent),
  collected("latest posts on the sheet", checkSheetLatestPosts),
  collected("registered contact review on the sheet", checkMemberReviewLink),
  collected("sheet brief caveats once", checkSheetBriefCaveats),
  collected("radio group marks", checkRadioGroupMarks),
  collected("review closes with its content", checkReviewClosesWithOwner),
  collected("lookups keep the counts", checkLookupsKeepCounts),
  collected("blank choice leads", checkBlankChoiceLeads),
];
