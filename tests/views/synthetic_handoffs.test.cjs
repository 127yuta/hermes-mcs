"use strict";
// Isolated process, synthetic only. The fixtures are also used by the browser check.
const assert = require("node:assert/strict");
const test = require("node:test");

const {paper, stock, unavailableStock, report, visit} = require("./synthetic_handoffs.cjs");
const {button, content, document, sandbox, settle, storageUses} = require("./local_chat_dom/runtime");
const {rxWorkspaceHarness, rxChecked} = require("./local_chat_dom/rx_support");
const route = "hc/pharmacy/residuals";
function deferred() {
  let resolve;
  const promise = new Promise(done => {resolve = done;});
  return {promise, resolve};
}
const trial = row => row.moreBox.querySelectorAll("label").find(l => content(l).includes("交付日数"))?.querySelector("input");
const read = row => button(row.moreBox, "残薬調整を確認") || button(row.moreBox, "残薬調整を再読み込み");
const submit = form => form.onsubmit({preventDefault() {}});
const flush = async h => {h.flush(); await settle();};

function workspace(t, pharmacist = true) {
  const h = rxWorkspaceHarness({pharmacist});
  const before = document.activeElement;
  sandbox.Date = class extends Date {static now() {return Date.parse("2027-01-09T12:00:00+09:00");}};
  t.after(() => {
    delete sandbox.Date;
    h.restore();
    document.activeElement = before;
    assert.deepEqual(storageUses, []);
    assert.deepEqual(h.posts.filter(([op]) => !op.endsWith("prescription.preview")), []);
  });
  h.owners = new Map();
  h.answers["hc/patient"] = ({patient}) => ({patient: {...h.patient, patient_id: patient}});
  h.writes["pharmacy/prescription.preview"] = body => {
    const reply = rxChecked(body);
    reply.data.header.patient_id = h.owners.get(body.id);
    for (const change of body.schedule_preview?.changes || []) {
      reply.data.schedule_preview.validation.unverified_supply_positions = [];
      reply.data.schedule_preview.lines[change.position - 1].input.after.days_inputs = change;
    }
    return reply;
  };
  return h;
}

async function open(h, rx, index) {
  h.owners.set(rx.prescription_id, rx.patient_id);
  Object.assign(h.model, {patient: rx.patient_id, patientIdentity: {patient_id: rx.patient_id, name: h.patient.name}});
  h.answers["hc/pharmacy/prescriptions"] = {items: [rx]};
  const form = h.run("rxForm")(rx.patient_id, rx, () => assert.fail("unexpected save"));
  document.body.append(form);
  await settle();
  button(form, "処方内容").click();
  const row = form.grid.rows()[index];
  row.openMore();
  return {form, row};
}

for (const [name, other] of [["同姓同名", {patient_id: 2, prescription_id: 10}], ["同日別紙", {prescription_id: 10}],
  ["訂正後", {version: 4}]]) {
  test("S09 #1965 #1966 #1793 " + name + "の同じ位置に遅着した14錠を持ち込まない", async t => {
    const h = workspace(t), source = paper(20), next = {...paper(20), ...other};
    const a = await open(h, source, 0);
    const note = a.form.grid.rows()[1].inputs.amount;
    h.type(a.form, "2", note);
    const pending = deferred();
    h.answers[route] = () => pending.promise;
    const wait = read(a.row).onclick();
    a.form.entryVisibility(true);
    a.form.hidden = true;
    const b = await open(h, next, 0);
    h.answers[route] = stock(next, 0, {used: 4, id: 32});
    await read(b.row).onclick();
    pending.resolve(stock(source, 0));
    await wait;
    await flush(h);
    assert.match(content(b.row.moreBox), /使用記録あり.*4錠.*使用記録32/s);
    assert.doesNotMatch(content(b.row.moreBox), /14錠|使用記録31/);
    assert.equal(b.form.grid.rows()[1].inputs.amount.value, "1");
    assert.deepEqual(h.reads.filter(([r]) => r === route), [source, next].map(rx =>
      [route, {patient: rx.patient_id, prescription: rx.prescription_id, part: "evidence"}]));
    b.form.remove();
    a.form.hidden = false;
    Object.assign(h.model, {patient: 1, patientIdentity: {patient_id: 1, name: h.patient.name}});
    h.answers["hc/pharmacy/prescriptions"] = {items: [other.version ? next : source]};
    h.answers[route] = stock(source, 0);
    await a.form.entryVisibility(false);
    await settle();
    if (other.version) {
      assert.match(content(a.form.querySelector(".rx-entry-return")), /処方が更新/);
      assert.equal(a.form.entryResume.ready(), false);
      assert.doesNotMatch(content(a.row.moreBox), /使用記録あり/);
      assert.equal(note.value, "2");
      return;
    }
    await read(a.row).onclick();
    await flush(h);
    assert.match(content(a.row.moreBox), /使用記録あり.*14錠.*使用記録31/s);
    assert.doesNotMatch(content(a.row.moreBox), /使用記録32/);
    assert.equal(note.value, "2");
    assert.equal(h.reviews.length, 0);
  });
}

test("S09 #1966 事務は手持ちの使用を判断せず、薬剤師は同じ版の使用履歴を確認できる", async t => {
  const h = workspace(t, false), rx = paper(20);
  const {row} = await open(h, rx, 0);
  const restricted = read(row).closest(".actor-restricted");
  h.answers[route] = stock(rx, 0);
  assert.equal(restricted.hidden, true);
  await read(row).onclick();
  assert.equal(h.reads.filter(([path]) => path === route).length, 0);
  h.model.staff.push({staff_id: 2, name: "合成 薬剤師", active: true, qualifications: ["pharmacy.pharmacist"]});
  h.model.actor = 2;
  restricted.refreshActorRead();
  restricted.refreshActor();
  assert.equal(restricted.hidden, false);
  await read(row).onclick();
  await flush(h);
  assert.match(content(row.moreBox), /手持ち（使用後）.*0錠.*使用記録あり.*14錠.*使用記録31/s);
  assert.equal(h.reads.filter(([path]) => path === route).length, 1);
  assert.equal(h.reviews.length, 0);
});

test("S09 #1989 交付試算だけでも離脱を止め、元の薬の入力欄へ戻る", async t => {
  const h = workspace(t), rx = paper(20);
  const {form, row} = await open(h, rx, 0);
  h.answers[route] = stock(rx, 0);
  await read(row).onclick();
  await flush(h);
  const field = trial(row), editing = () => h.run("hasEditors")(form);
  const before = JSON.stringify(form.grid.collect());
  assert.equal(editing(), false);
  assert.equal(form.leaveReview(), null);
  const enter = async value => {
    field.value = value;
    field.dispatchEvent({type: "input", bubbles: true});
    await flush(h);
  };
  h.review(() => false);
  for (const value of ["21", "0", "21.5"]) {
    await enter(value);
    assert(editing());
    assert.match(content(form.draftSavedNote), /一時保存の対象外.*交付試算1項目/);
    assert.equal(JSON.stringify(form.grid.collect()), before);
    button(form, "受付・処方元").click();
    await h.run("leaveEditors")(form, () => assert.fail("試算を破棄"));
    assert.match(content(h.reviews.at(-1).controls[1]), /交付試算.*合成薬A/s);
    assert.equal(document.activeElement === field, true);
    assert.equal(field.value, value);
    await enter("");
    assert.equal(form.leaveReview(), null);
    assert.equal(editing(), false);
  }
  await enter("21");
  row.parts.detail.click();
  assert.equal(form.leaveReview(), null);
  assert.equal(editing(), false);
  assert.equal(h.reviews.length, 3);
});

test("S09 #1968 #1735 職員交代で試算を消し、失効前の応答を採用しない", async t => {
  const h = workspace(t), rx = paper(20);
  const {form, row} = await open(h, rx, 0);
  h.answers[route] = stock(rx, 0);
  await read(row).onclick();
  await flush(h);
  const field = trial(row);
  field.value = "21";
  field.dispatchEvent({type: "input", bubbles: true});
  await flush(h);
  assert.match(content(row.moreBox), /手持ち7日分・交付案21日分で試算/);
  const pending = deferred();
  h.answers[route] = () => pending.promise;
  const old = read(row).onclick();
  const restricted = read(row).closest(".actor-restricted");
  h.model.staff.push({staff_id: 2, name: "合成 事務", active: true, qualifications: ["core.clerk"]});
  h.model.actor = 2;
  restricted.refreshActorRead();
  restricted.refreshActor();
  pending.resolve(stock(rx, 0));
  await old;
  await flush(h);
  assert.equal(field.value, "");
  assert.equal(restricted.hidden, true);
  assert.doesNotMatch(content(row.moreBox), /14錠|使用記録31|交付案21日分/);
  const before = h.reads.length;
  await read(row).onclick();
  assert.equal(h.reads.length, before);
  h.model.actor = 1;
  restricted.refreshActor();
  h.answers[route] = stock(rx, 0, {cancelled: true});
  await read(row).onclick();
  await flush(h);
  assert.match(content(row.moreBox), /見つかりません/);
  assert.equal(trial(row), undefined);
  assert.doesNotMatch(content(row.moreBox), /使用記録あり|交付案21日分/);
  assert.equal(form.grid.collect().lines.length, 20);
});

test("S09 #1734 60薬30剤の末尾、非交付と交付の矛盾を10往復しても他薬を変えない", async t => {
  const h = workspace(t), rx = paper(60);
  const {form, row} = await open(h, rx, 59);
  assert.equal(form.grid.rps().length, 30);
  assert.equal(form.grid.collectInstructions().length, 240);
  const source = JSON.stringify(form.grid.collect());
  const evidence = stock(rx, 59, {conflict: true});
  h.answers[route] = evidence;
  const requests = () => h.reads.filter(([path]) => path === route).length;
  assert.equal(requests(), 0);
  for (let turn = 1; turn <= 10; turn++) {
    assert.match(read(row).getAttribute("aria-label"), /合成薬60/);
    await read(row).onclick();
    assert.match(content(row.moreBox), /60行目 合成薬60.*交付と非交付の記録が一致しません/s);
    assert.equal(requests(), turn);
    assert.equal(trial(row), undefined);
    assert.equal(form.grid.rows().filter(line => /交付と非交付/.test(content(line.moreBox))).length, 1);
    row.parts.detail.click();
    row.openMore();
    assert.equal(requests(), turn);
    assert.equal(JSON.stringify(form.grid.collect()), source);
  }
  for (const [state, text] of [["reserved", /他の処方で予定 14錠.*今回使える量 0錠/s], ["taken", /持ち帰り済み 14錠/]]) {
    h.answers[route] = unavailableStock(rx, 59, state);
    await read(row).onclick();
    assert.match(content(row.moreBox), text);
    assert.match(content(row.moreBox), /残薬の記録元.*2027-01-09.*明細 41.*第2版/s);
    assert.doesNotMatch(content(row.moreBox), /交付と非交付|使用記録あり/);
    assert.equal(trial(row), undefined);
    assert.equal(JSON.stringify(form.grid.collect()), source);
  }
  assert.equal(h.reviews.length, 0);
});

for (const when of ["提供前", "提供後"]) {
  test("S09 #1967 #1793 同日2訪問・2宛先、医師分の応答消失と" + when + "の交付矛盾", t =>
    checkDeliveryHandoff(t, when));
}

async function checkDeliveryHandoff(t, when) {
  const h = workspace(t), rx = paper(20);
  const {form: editor, row} = await open(h, rx, 0);
  const otherAmount = editor.grid.rows()[1].inputs.amount;
  h.type(editor, "2", otherAmount);
  h.answers[route] = stock(rx, 0);
  await read(row).onclick();
  await flush(h);
  assert.match(content(row.moreBox), /使用記録あり.*14錠.*使用記録31/s);
  const original = JSON.stringify(editor.grid.collect());
  const reread = async () => {
    h.answers[route] = stock(rx, 0, {conflict: true});
    await read(row).onclick();
    await flush(h);
    assert.match(content(row.moreBox), /合成薬A.*交付と非交付の記録が一致しません/s);
    assert.equal(trial(row), undefined);
  };
  if (when === "提供前") await reread();
  const saved = {hcPost: sandbox.hcPost, showNotice: sandbox.showNotice};
  const docs = [report(12, visit, "合成主治医"), report(13, visit, "合成居宅"), report(14, visit + 1, "合成主治医")];
  const posts = [], history = new Map(docs.map(doc => [doc.document_id, []]));
  const entry = (doc, no, on, extra = {}) => ({document_id: doc.document_id, provision_id: no, method: "fax",
    provided_on: on, confirmed_version: 2, recipient: doc.header.recipient, note: "合成控え", reversed: false,
    reverses: null, superseded: false, ...extra});
  history.get(12).push(entry(docs[0], 1, "2027-01-06", {provided_date_state: "before_visit",
    provision_target_date: "2027-01-09", confirmed_version: 1, reversed: true, recipient: {organization: "合成旧主治医"}}),
    entry(docs[0], 2, "2027-01-09", {reverses: 1, confirmed_version: 1}));
  history.get(14).push(entry(docs[2], 3, "2027-01-09"));
  h.answers["hc/document-version"] = ({id}) => ({record: docs.find(d => d.document_id === id)});
  h.answers["hc/document-provisions"] = ({id}) => ({methods: {fax: "FAX"}, note_limit: 200,
    provisions: structuredClone(history.get(id))});
  sandbox.showNotice = () => {};
  sandbox.hcPost = async (op, body) => {
    posts.push([op, structuredClone(body)]);
    history.get(body.id).push(entry(docs[0], 4, body.values.provided_on));
    throw Object.assign(new Error("合成の応答消失"), {code: "outcome_unknown", fields: []});
  };
  const boxes = docs.map(doc => h.run("documentProvisions")(doc));
  document.body.append(...boxes);
  t.after(() => {for (const box of boxes) box.remove(); Object.assign(sandbox, saved);});
  await settle();
  const [doctor, care, other] = boxes;
  const rows = box => box.querySelectorAll(".document-provision");
  // 提供の記録は新しい順に並ぶ。
  assert.match(content(rows(doctor)[1]), /日付の確認が必要.*打ち消し済み/s);
  assert.equal(rows(care).length, 0);
  assert.equal(rows(other).length, 1);
  const unfinished = care.querySelector("form");
  const draft = name => unfinished.querySelector('[name="' + name + '"]');
  draft("method").value = "fax";
  draft("provided_on").value = "2027-01-08";
  draft("note").value = "合成居宅用の下書き";
  draft("note").dispatchEvent(new sandbox.Event("input", {bubbles: true}));
  const form = doctor.querySelector("form");
  form.querySelector('[name="method"]').value = "fax";
  form.querySelector('[name="note"]').value = "合成控え";
  await submit(form);
  await settle();
  assert.deepEqual(posts, [["document.provided", {id: 12, confirmed_version: 2, expected_version: 5,
    values: {method: "fax", provided_on: "2027-01-09", note: "合成控え"}}]]);
  assert.equal(h.reviews.length, 1);
  assert.match(Object.fromEntries(h.reviews[0].fields)["宛先"], /合成主治医/);
  await submit(form);
  await care.refresh();
  await other.refresh();
  assert.equal(rows(doctor).length, 2);
  await button(form, "画面を更新する").onclick();
  await settle();
  assert.equal(rows(doctor).length, 3);
  assert.match(content(rows(doctor)[0]), /確定 第2版.*合成主治医/s);
  assert.equal(rows(care).length, 0);
  assert.doesNotMatch(content(care), /合成主治医|合成控え/);
  assert.equal(rows(other).length, 1);
  assert.equal(posts.length, 1);
  assert.equal(h.reviews.length, 1);
  // 別の職員が主治医分だけを打ち消し、訂正版を確定した後に再読する。
  history.get(12)[2].reversed = true;
  history.get(12).push(entry(docs[0], 5, "2027-01-09", {reverses: 4}));
  docs[0] = {...docs[0], version: 7, confirmed_version: 3, digest: "synthetic-correction"};
  await doctor.refresh();
  await care.refresh();
  assert.match(content(rows(doctor)[1]), /打ち消し済み/);
  assert.match(content(doctor), /確定 第3版.*合成主治医/s);
  assert.match(content(doctor), /文書の確定版が変わりました/);
  assert.equal(care.querySelector("form"), unfinished);
  assert.deepEqual(["method", "provided_on", "note"].map(name => draft(name).value),
    ["fax", "2027-01-08", "合成居宅用の下書き"]);
  assert.equal(rows(care).length, 0);
  assert.equal(rows(other).length, 1);
  if (when === "提供後") await reread();
  assert.equal(h.reads.filter(([path]) => path === route).length, 2);
  assert.equal(otherAmount.value, "2");
  assert.equal(JSON.stringify(editor.grid.collect()), original);
  assert.equal(editor.grid.rows().filter(line => /交付と非交付/.test(content(line.moreBox))).length, 1);
  assert.equal(posts.length, 1);
}

test("S09 #1965 同名2室の投稿51、先に開いた部屋の遅着と投稿の更新で依頼先を変えない", async t => {
  const {a1Post} = require("./local_chat_dom/chat_support");
  const {requestForm} = require("./local_chat_dom/resident_support");
  const h = workspace(t, false), state = h.run("state");
  const panel = document.getElementById("panel-view"), user = h.model.user, page = h.model.page;
  const previous = {project: state.project, openPatient: state.openPatient, panel: state.panel};
  const linked = sandbox.openLinkedPatient, pending = deferred();
  t.after(() => {
    panel.replaceChildren();
    Object.assign(state, previous);
    Object.assign(h.model, {user, page});
    sandbox.openLinkedPatient = linked;
  });
  Object.assign(h.model, {mode: "chats", user: {staff_id: 1, name: "合成 事務"}});
  Object.assign(state, {project: null, openPatient: null, panel: ""});
  const rooms = [], requests = [], reviews = [];
  sandbox.openLinkedPatient = async project => {
    const turn = ++state.patientRequest;
    rooms.push(project);
    if (project === 101) await pending.promise;
    if (turn !== state.patientRequest) return;
    h.model.mode = "patients";
    state.project = project;
    state.openPatient = {project_id: project, patient_name: "合成 花子"};
  };
  const source = "b".repeat(64);
  const open = project => sandbox.requestCreateButton(a1Post(51, {project_id: project,
    source_hash: project === 102 ? source : "a".repeat(64)})).onclick();
  const late = open(101);
  await open(102);
  const {form, title, reason, outcome} = requestForm();
  title.value = "合成の電話確認";
  reason.value = "合成の照合待ち";
  h.type(form, title.value, title);
  pending.resolve();
  await late;
  assert.deepEqual(rooms, [101, 102]);
  assert.match(content(panel), /合成 花子.*MCS ID 102.*起点の投稿 51/s);
  const preview = {action: "create", project_id: 102, source_message_id: 51, title: title.value, reason: reason.value};
  sandbox.reviewAction = async spec => {reviews.push(spec); return false;};
  for (const [override, message] of [[{project_id: 101}, /確認対象が一致しません/],
    [{source_hash: "c".repeat(64)}, /起点の投稿が変わっています/], [{}, /送信していません/]]) {
    sandbox.csrfPost = async (path, body) => {
      requests.push([path, structuredClone(body)]);
      return {ok: true, data: {payload: {...preview, cmd: "request.create", source_hash: source, ...override},
        payload_hash: "d".repeat(64)}};
    };
    await submit(form);
    assert.match(outcome.textContent, message);
    assert.equal(requestForm().form, form);
    assert.equal(title.value, preview.title);
    assert.equal(reason.value, preview.reason);
    assert.equal(title.disabled, false);
    assert.deepEqual(requests, [["api/ops/request.preview", preview]]);
    requests.length = 0;
    assert.equal(reviews.length, Object.keys(override).length ? 0 : 1);
  }
  assert.match(Object.fromEntries(reviews[0].fields)["患者"], /MCS ID 102/);
});
