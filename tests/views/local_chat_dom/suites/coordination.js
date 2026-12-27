"use strict";
// Coordination, organizations, absences, facility candidates and participation.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, listeners, document, sandbox, content, button, tick, reply} = require("../runtime");
const {direct} = require("../registry");

async function checkPatientOrganizations() {
  const run = code => vm.runInContext(code, sandbox);
  const patient = {name: "合成 患者", patient_id: 7}, today = "2026-12-10";
  const row = {link_id: 14, relation: "physician", relation_label: "主治医", organization_id: 3, organization_name: "合成 医院",
    organization_phone: "000-0000-0000", contact: {contact_id: 21, role: "窓口", hours: "平日"}, started_on: "2026-12-05", version: 4};
  const ended = {...row, ended_on: today};
  assert.equal(run("relationState")(ended, "2026-12-04"), "開始予定");
  assert.equal(run("relationState")(ended, row.started_on), "現在");
  assert.equal(run("relationState")(ended, today), "現在");
  assert.equal(run("relationState")(ended, "2026-12-11"), "終了");
  assert.equal(run("overlappingRelation")([ended], {...row, started_on: today}), ended);
  assert.equal(run("overlappingRelation")([ended], {...row, started_on: "2026-12-11"}), undefined);
  assert.equal(run("overlappingRelation")([ended], {...row, relation: "nursing"}), undefined);
  const display = run("relatedOrganization")(patient, ended, today, () => {});
  assert.equal(display.querySelector(".tel").href, "tel:00000000000");
  assert.match(content(display), /窓口.*平日/);
  assert.equal(button(display, "終了日を記録"), null);
  const priorReview = sandbox.reviewAction, priorFetch = sandbox.fetch, priorApi = sandbox.api;
  const posted = [];
  let question, accept = false, reads = 0;
  try {
    run("hc.actor = 1");
    sandbox.reviewAction = async review => {
      question = review;
      if (!accept) return null;
      const date = review.controls[0].querySelector("input");
      assert.equal(date.min, row.started_on);
      date.value = today;
      return review.collect();
    };
    sandbox.fetch = async (url, options) => {
      posted.push([url, JSON.parse(options.body)]);
      return reply({done: true});
    };
    const entry = run("relatedOrganization")(patient, row, today, () => {reads++;});
    const end = button(entry, "終了日を記録");
    end.click(); await tick();
    assert.match(question.fields[0][1], /患者ID 7/);
    assert.match(question.fields[1][1], /事業所ID 3/);
    assert.match(question.fields[2][1], /担当者ID 21/);
    assert.equal(posted.length, 0);
    accept = true; end.click(); await tick();
    assert.deepEqual(posted, [["api/hc/patient-organization.end", {id: 14, expected_version: 4, ended_on: today, actor: 1}]]);
    assert.equal(reads, 1);

    // A mismatching success response must not select a different directory entry.
    const choices = [], requests = [];
    const fixture = {name: "合成 事業所", facility_id: null, kind: "other", kana: "", phone: "000", fax: "", address: ""};
    const found = {...fixture, organization_id: 6, version: 1};
    let items = [{...found, phone: "111"}], pick = "";
    sandbox.fetch = async url => {requests.push(url); return reply({record: items[0]});};
    sandbox.api = async (kind, params) => {requests.push([kind, params.picker]); return {items};};
    sandbox.reviewAction = async review => {
      if (!review.collect) return true;
      const select = review.controls[0].querySelector("select");
      assert.equal(select.required, true);
      assert.equal(select.options[0].value, "");
      select.value = pick;
      return review.collect();
    };
    const form = run("directoryForm")({items: [], facilities: [], kinds: {other: "その他"}}, null,
      (item, context) => choices.push([item.organization_id, context.existing]));
    const input = key => form.querySelector(`[name="${key}"]`);
    input("name").value = " 合成 事業所 ";
    input("phone").value = "000";
    input("kind").value = "other";
    const save = () => form.onsubmit({preventDefault() {}});
    await save();
    assert.equal(input("name").readOnly, true);
    assert.equal(input("kind").disabled, true);
    const compare = button(form, "最新の記録と比べる");
    await save(); await compare.onclick();
    assert.match(content(form), /同じ内容の機関は確認できません/);
    assert.equal(input("name").value, " 合成 事業所 ");
    items = [found, {...found, organization_id: 8}];
    await compare.onclick();
    assert.deepEqual(choices, [], "an identical name and phone cannot silently decide an ID");
    pick = "8"; await compare.onclick();
    assert.deepEqual(choices, [[8, true]]);
    assert.deepEqual(requests, ["api/hc/organization.create", ...Array(3).fill(["hc/organizations", 1])]);
    sandbox.api = async (kind, params) => {
      assert.deepEqual([kind, params.id, params.contacts_only], ["hc/organization", 8, 1]);
      return {contacts: [{organization_id: 6, contact_id: 21, role: "窓口"}]};
    };
    const check = run("chooseSharedEntry");
    const other = await check(items[1], {role: "窓口"}, [], () => true);
    assert.match(other.notice, /同じ内容の担当者は確認できません/);
    assert.equal(await check(items[1], {role: "窓口"}, [], () => false), null);
  } finally {
    sandbox.reviewAction = priorReview; sandbox.fetch = priorFetch; sandbox.api = priorApi;
  }
}

// Only the saved item may lose its draft. A retry must not replace an unrelated form.
async function checkOrganizationDrafts() {
  const run = code => vm.runInContext(code, sandbox);
  const root = new Element("section");
  const previous = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const directory = {kinds: {office: "事業所"}, facilities: [], items: [1, 2].map(id =>
    ({organization_id: id, name: "合成機関" + id, active: true, kind: "office", version: 1}))};
  const entries = () => root.querySelectorAll(".organization-dir-entry");
  const writes = [];
  let loadList = 0, loadContacts = 0, allow = true, mismatch = true;
  const type = (form, name, text) => {
    const field = form.querySelector('[name="' + name + '"]');
    field.value = text; field.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.equal(form.dataset.unsaved, "true");
    return field;
  };
  try {
    Element.prototype.setCustomValidity = function(value) {this.customValidity = value;};
    sandbox.api = async (path, {id, contacts_only}) => {
      if (path === "hc/organizations") {loadList++; return directory;}
      assert.equal(path, "hc/organization");
      assert.equal(contacts_only, 1);
      loadContacts++;
      return {contacts: [1, 2].map(n => ({organization_id: mismatch ? 3 : id, contact_id: n,
        name: mismatch ? "別機関の担当" : "合成担当" + n, version: 1}))};
    };
    sandbox.reviewAction = async () => allow;
    sandbox.hcPost = async (op, body) => {writes.push([op, body.id]); return {ok: true};};
    await run("renderOrganizationDirectory")(root, () => true);
    const [first, second] = entries();
    const search = root.querySelector(".staff-tools").querySelector("input");
    search.value = "機関2"; search.oninput();
    assert.equal(first.hidden, true); assert.equal(second.hidden, false);
    button(root, "検索条件をリセット").click();
    assert.equal(first.hidden, false); assert.equal(document.activeElement, search);
    first.open = true; first.ontoggle(); await tick();
    assert.doesNotMatch(content(first), /別機関の担当/);
    button(first, "機関情報を編集").onclick();
    const orgForm = first.querySelector(".organization-edit-form");
    const orgName = type(orgForm, "name", "編集中の機関");
    search.value = "機関2"; search.oninput();
    assert.equal(first.hidden, false);
    assert.match(content(root.querySelector(".directory-results")), /編集中の1件/);
    button(root, "検索条件をリセット").click();
    mismatch = false;
    await button(first, "もう一度読み込む").onclick();
    assert.equal(first.querySelector(".organization-edit-form"), orgForm);
    const contacts = first.querySelector(".organization-dir-contacts");
    for (const li of contacts.querySelectorAll("li")) button(li, "編集").onclick();
    const [saving, editing] = contacts.querySelectorAll(".organization-contact-edit");
    const draft = type(editing, "name", "別の担当者の入力");
    type(saving, "name", "保存する担当者");
    saving.reportValidity = () => true;
    saving.onsubmit({preventDefault() {}}); await tick();
    assert.deepEqual(writes, [["organization-contact.update", 1]]);
    assert.match(content(saving), /担当者情報を更新しました/);
    assert.doesNotMatch(content(saving), /保存しています/);
    assert.equal(loadContacts, 2);
    const read = button(contacts, "担当者一覧の表示を更新する");
    allow = false; await read.onclick();
    assert.equal(draft.value, "別の担当者の入力");
    assert.equal(run("hasEditors")(contacts), true);
    assert.equal(loadContacts, 2);
    allow = true; await read.onclick();
    assert.equal(loadContacts, 3);
    assert.equal(orgName.value, "編集中の機関");
    assert.equal(run("hasEditors")(root), true);
    second.open = true; second.ontoggle(); await tick();
    await button(second, "無効にする").onclick();
    assert.deepEqual(writes.at(-1), ["organization.update", 2]);
    assert.equal(entries()[0], first);
    assert.equal(loadList, 1);
    const register = button(root, "＋ 機関を登録");
    search.value = "機関2"; search.oninput();
    register.onclick();
    const area = root.querySelector(".hc-adder");
    const create = area.querySelector("form");
    type(create, "name", "合成機関3");
    create.querySelector('[name="kind"]').value = "office";
    sandbox.hcPost = async (op, body) => {
      writes.push([op, body.values.name]);
      return {record: {...body.values, organization_id: 3, version: 1}};
    };
    await create.onsubmit({preventDefault() {}});
    assert.deepEqual(writes.at(-1), ["organization.create", "合成機関3"]);
    assert.equal(loadList, 1);
    assert.equal(orgName.isConnected, true);
    assert.equal(orgName.value, "編集中の機関");
    assert.equal(area.hidden, true);
    assert.equal(area.querySelector("form"), null);
    register.onclick();
    assert.equal(area.querySelector('[name="name"]').value, "");
    directory.items.push({organization_id: 3, name: "合成機関3", kind: "office", active: true, version: 1});
    await button(root, "関係機関一覧の表示を更新する").onclick();
    assert.equal(loadList, 2);
    assert.notEqual(entries()[0], first);
    assert.equal(run("hasEditors")(root), false);
    const restored = root.querySelector(".staff-tools").querySelector("input");
    assert.equal(restored.value, "機関2");
    assert.deepEqual(entries().map(row => row.hidden), [true, false, false]);
    assert.match(content(root.querySelector(".directory-results")), /条件外の関係機関1件/);
    restored.oninput();
    assert.equal(entries()[2].hidden, true);
    const state = root.querySelector(".staff-tools").querySelectorAll("select")[1];
    state.value = "inactive"; state.onchange();
    button(root, "検索条件をリセット").click();
    assert.equal(state.value, "active"); assert.equal(restored.value, "");

    // Opening a search result replaces its button. A retry also replaces its own button.
    let failures = 2;
    sandbox.api = async () => {
      document.body.focus();
      if (failures-- > 0) throw new Error("合成の読込失敗");
      return directory;
    };
    const linked = () => run("renderOrganizationDirectory")(root, () => true, {}, 2, true);
    const wheels = () => listeners.wheel?.length || 0;
    const before = wheels();
    new Element("button").focus();
    await linked();
    for (let attempt = 0; attempt < 2; attempt++) {
      const again = button(root, "もう一度読み込む");
      assert.equal(document.activeElement, again, "the failed link hands focus to its retry");
      const next = again.onclick();
      assert.equal(root.firstChild.dataset.keepSnapshot, "1", "a reconnect must not discard the pending link");
      await next;
    }
    assert.equal(entries()[1].open, true);
    assert.equal(document.activeElement, entries()[1].querySelector("summary"));
    assert.equal(wheels(), before);
    const moved = linked();
    assert.equal(wheels(), before + 1);
    for (const handler of [...listeners.wheel]) handler({type: "wheel", target: document.body});
    assert.equal(wheels(), before, "a newer interaction ends the watch before the response arrives");
    await moved;
    assert.equal(document.activeElement, document.body);
  } finally {
    for (const form of run("editingControls")(root)) run("trackEditor")(form, false);
    Object.assign(sandbox, previous);
    delete Element.prototype.setCustomValidity;
  }
}

async function checkCoordination() {
  const run = code => vm.runInContext(code, sandbox);
  const previousFetch = sandbox.fetch, posted = [];
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.meta = {modules: [], qualifications: {}, roles: {}, visit_kinds: {}}; hc.staff = []');
  const patient = {name: "合成 例", patient_id: 7};
  const initial = {patient_id: 7, preferred_weekdays: "0,4", preferred_start: "10:00", preferred_end: "12:00", avoid_note: "", version: 5};
  const form = run("preferenceForm")(initial, () => {});
  const days = form.querySelectorAll('[name="weekday"]');
  assert.equal(days.length, 7);
  assert.deepEqual(days.map(item => item.checked), [true, false, false, false, true, false, false]);
  days[1].checked = true; days[4].checked = false;
  sandbox.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    posted.push({url, body});
    return reply({done: true, record: {...initial, ...body.values, version: 6}});
  };
  await form.onsubmit({preventDefault() {}});
  assert.deepEqual(posted, [{url: "api/hc/patient-preferences.update", body: {
    patient: 7, expected_version: 5, actor: 1, values: {preferred_weekdays: "0,1", preferred_start: "10:00", preferred_end: "12:00", avoid_note: ""},
  }}]);
  sandbox.fetch = previousFetch;
  const row = {external_id: 8, kind: "house_call", start_date: "2099-02-01", start_time: "10:10",
    facility_name: "合成施設", facility_id: 9, from_facility: true, version: 3};
  const shared = run("externalEnd")(patient, row, "往診", "合成医院", true);
  assert.match(shared.review.title, /施設共通/);
  assert.match(shared.review.fields[1][1], /合成施設.*施設ID 9/);
  assert.match(shared.review.description, /ほかの入居者/);
  assert.deepEqual(JSON.parse(JSON.stringify(shared.body(shared.review.collect()))), {
    id: 8, patient: 7, expected_version: 3, values: {active: 0},
  });
  const personal = {...row, patient_id: 7, facility_id: null, from_facility: false, facility_name: ""};
  const make = run("externalEntry");
  const entry = make(patient, personal, {kinds: {house_call: "往診"}}, [], () => {}, () => {});
  assert.equal(Boolean(button(entry, "同行の訪問を予定する")), false, "no accompanying visits without an enabled module");
  run('hc.meta.modules = [{name:"pharmacy"}]');
  const facility = make(patient, row, {kinds: {house_call: "往診"}}, [], () => {}, () => {});
  assert.equal(Boolean(button(facility, "同行の訪問を予定する")), false);
  assert.ok(button(facility, "施設共通の予定を取り下げる"));
  const restricted = make(patient, {...row, facility_read_only: true}, {kinds: {house_call: "往診"}}, [], () => {}, () => {});
  assert.match(content(restricted), /合成施設[\s\S]*患者の範囲では、施設共通の予定を変更できません/);
  assert.equal(restricted.querySelectorAll("button").length, 0);
  assert.equal(Boolean(button(make(patient, personal, {kinds: {house_call: "往診"}}, [], () => {}, () => {}), "同行の訪問を予定する")),
    run("Boolean(hc.modules.pharmacy)"));
}

// ---------- Absences: bulk cancel preview and result, undo of a batch, and the same-address candidate card ----------
async function checkAbsenceCancelAndUndo() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.meta = {qualifications: {}, roles: {}, visit_kinds: {}}; hc.staff = []');
  const patient = {name: "合成 例", patient_id: 7};
  const absence = {absence_id: 3, kind: "hospital", started_on: "2026-12-10", ended_on: null, version: 4, note: ""};
  const visits = [{visit_id: 1, visit_date: "2026-12-11", start_time: "10:15"}, {visit_id: 2, visit_date: "2026-12-20"}];
  let preview = {absence, visits, count: 2, first_date: visits[0].visit_date, last_date: visits[1].visit_date,
    open_ended: true, digest: "d".repeat(64)};
  let batches = {items: [{absence_id: 3, batch_id: 9, at: 1793491200, item_count: 2, status: "confirmed"}]};
  const plan = {absence, digest: "a".repeat(64), items: [
    {...visits[0], revertible: true}, {...visits[1], revertible: false, skip_reason: "round_not_planned"}]};
  const asked = [];
  sandbox.api = async (kind, params) => {
    asked.push([kind, params]);
    if (kind === "hc/patient") return {patient, absences: [absence]};
    if (kind === "hc/visit-batches") {if (!batches) throw new Error("x"); return batches;}
    if (kind === "hc/absence-visits") return preview;
    if (kind === "hc/visit-batch") return plan;
    throw new Error(`unexpected ${kind}`);
  };
  const body = run('el("div")');
  const reload = () => run("patientAbsences")(body, 7, reload, () => true);
  await reload();
  assert.equal(JSON.stringify(asked.find(([kind]) => kind === "hc/visit-batches")[1]), JSON.stringify({patient: 7, kind: "core.absence"}));
  const priorReview = sandbox.reviewAction, posted = [];
  let question = null, accept = false;
  sandbox.reviewAction = async options => {
    question = options;
    return accept && (options.collect ? options.collect() : true);
  };
  const send = async (route, options) => {
    posted.push([route, JSON.parse(options.body)]);
    return reply({record: route.endsWith("absence.cancel-visits") ? {count: 2} : {reverted: [{}], skipped: [{}]}});
  };
  sandbox.fetch = send;
  const cancel = () => button(body, "期間内の予定を取り消す").onclick();
  await cancel();
  assert.match(question.title, /訪問予定を2件取り消します/);
  assert.match(question.fields[0][1], /合成 例.*患者ID 7/);
  assert.match(question.fields.at(-1)[1], /12\/11.*〜.*12\/20/);
  assert.match(question.description, /以降の訪問予定がすべて対象/);
  assert.equal(question.controls[0].children.length, 2);
  assert.match(content(question.controls[0]), /10:15/);
  assert.deepEqual(posted, [], "returning from the review writes nothing");
  accept = true;
  await cancel();
  assert.deepEqual(posted[0], ["api/hc/absence.cancel-visits", {id: 3, expected_digest: "d".repeat(64), actor: 1}]);
  assert.match(run("hc.notice.text"), /2件取り消しました。/, "the result survives the section reload");
  for (const code of ["batch_stale", "invalid_fields"]) {
    sandbox.fetch = async () => reply({error: code, fields: code === "invalid_fields" ? ["expected_digest"] : []}, false, 409);
    await cancel();
    assert.match(content(body), /画面を更新して最新の記録を確認してください/, code);
    assert.ok(button(body, "画面を更新する"));
    await reload();
  }
  sandbox.fetch = async () => reply({error: "invalid_fields", fields: ["id"]}, false, 400);
  await cancel();
  assert.match(content(body), /入力を確認してください/, "another refused field is not reported as a stale preview");
  sandbox.fetch = send;
  question = null; posted.length = 0;
  preview = {...preview, absence: {...absence, version: 5}};
  await cancel();
  assert.equal(question, null); assert.deepEqual(posted, []);
  assert.match(content(body), /不在の記録が変わりました/);
  await reload();
  preview = {absence, count: 0, first_date: null, last_date: null, open_ended: true};
  await cancel();
  assert.equal(question, null); assert.deepEqual(posted, []);
  assert.match(content(body), /対象となる訪問予定はありません/);
  const undo = () => button(body, "元に戻す").onclick();
  accept = false;
  await undo();
  assert.match(question.title, /訪問予定を1件元に戻します/);
  assert.match(content(question.controls[0]), /10:15/);
  assert.match(content(question.controls[2]), /12\/20.*巡回が実施済みか取り消し済みです/);
  assert.deepEqual(posted, [], "the plan alone writes nothing");
  const beforeItems = plan.items;
  plan.items = [{...visits[0], revertible: true}, {...visits[0], visit_id: 2, revertible: false,
    status: "done", skip_reason: "already_done", actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1}];
  await undo();
  assert.match(content(question.controls[0]), /10:15.*訪問番号 1/);
  assert.match(content(question.controls[2]), /10:15.*訪問番号 2.*実施済みです.*実際 23:40〜翌 00:25/);
  assert.doesNotMatch(content(run('visitReviewList([{date: "2026-12-11"}], "追加する訪問日")')), /訪問番号/);
  question = null;
  plan.items = [plan.items[0]];
  await undo();
  assert.match(content(body), /最新の記録を確認できません/);
  plan.items = beforeItems;
  preview = {absence};
  await cancel();
  assert.doesNotMatch(content(body), /対象となる訪問予定はありません/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  const priorBatches = batches;
  batches = {};
  await reload();
  assert.match(content(body), /取り消し履歴を読み込めませんでした/);
  batches = priorBatches;
  await reload();
  accept = true;
  await undo();
  assert.deepEqual(posted[0], ["api/hc/visit-batch.revert", {id: 9, expected_digest: "a".repeat(64), actor: 1}]);
  assert.match(run("hc.notice.text"), /1件元に戻しました。1件は戻していません。/);
  plan.items = plan.items.map(row => ({...row, revertible: false, skip_reason: "changed_after_batch"}));
  question = null; posted.length = 0;
  await undo();
  assert.match(content(body), /元に戻せる訪問予定はありません/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  plan.items[0].skip_reason = "restore_staff_unavailable";
  plan.items[1].skip_reason = "restore_kind_unavailable";
  await undo();
  assert.match(content(body), /12\/11.*元の担当者が在籍していません/);
  assert.match(content(body), /12\/20.*元の訪問の種類は現在使えません/);
  assert.equal(question, null); assert.deepEqual(posted, []);
  // Ending and correcting carry the version that the operator saw.
  await button(body, "最終日を記録").onclick();
  assert.equal(posted[0][0], "api/hc/absence.end"); assert.equal(posted[0][1].expected_version, 4);
  assert.ok(posted[0][1].ended_on >= absence.started_on);
  button(body, "訂正").onclick();
  const edit = body.querySelector("form");
  assert.ok(edit.classList.contains("absence-form"));
  edit.querySelector('[name="ended_on"]').value = "2026-12-24";
  await edit.onsubmit({preventDefault() {}});
  assert.equal(posted[1][0], "api/hc/absence.update");
  assert.deepEqual(posted[1][1], {id: 3, expected_version: 4, values: {kind: "hospital", started_on: "2026-12-10", ended_on: "2026-12-24", note: ""}, actor: 1});
  batches = null;
  await reload();
  assert.match(content(body), /取り消し履歴を読み込めませんでした/);
  assert.ok(button(body, "訂正"), "failed history does not hide the period");
  sandbox.reviewAction = priorReview;
}
async function checkParticipationCard() {
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view");
  run('hc.enabled = true; hc.scope = "all"; hc.scopeResolved = null; hc.mode = "patients"; hc.patientView = "unified"; hc.patient = null');
  const prior = sandbox.api;
  sandbox.api = async kind => {
    if (kind === "hc/participation") return {
      window_days: 30,
      unlinked: [{patient_id: 7, name: "合成 未参加", kana: "ゴウセイ ミサンカ", next_visit: {visit_date: "2026-12-11", start_time: "09:00"}}],
      narrow: [{patient_id: 8, name: "合成 偏り", kana: "ゴウセイ カタヨリ", project_id: 11, profession: "医師", posts: 4},
               ...Array.from({length: 11}, (_, i) => ({patient_id: 20 + i, name: `合成 偏り${i + 2}`, kana: "", project_id: 20 + i, profession: "薬剤師", posts: 2}))],
      unmeasured: {out_of_scope: 0, incomplete: 1, no_posts: 0, profession_unknown: 0, shared_room: 0},
      projects: [11]};
    return {items: [], next_cursor: null};
  };
  try {
    await run("showPatientsScreen({})");
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.ok(panel.querySelector(".directory"), "the patient directory still renders with the card");
    const participation = panel.querySelector(".hc-participation");
    const details = participation.querySelector("details");
    assert.match(content(details), /MCS未連携 1人[\s\S]*投稿が1職種 12人/);
    assert.equal(details.querySelectorAll(".item-row").length, 0);
    assert.match(content(panel), /取得未完了1件/);
    details.open = true;
    details.ontoggle();
    assert.match(content(details), /合成 未参加（患者ID 7）/);
    assert.match(content(details), /直近30日　医師のみ 4件/);
    assert.equal(details.querySelectorAll(".item-row").length, 11);
    const next = details.querySelectorAll("button").find(b => b.textContent === "さらに表示（残り2人）");
    next.onclick();
    assert.equal(next.hidden, true);
    assert.match(content(document.activeElement), /合成 偏り11/);
    assert.match(content(panel), /合成 偏り12/);
    details.ontoggle();
    assert.equal(details.querySelectorAll(".item-row").length, 13, "reopening the summary keeps a single list");
    assert.doesNotMatch(content(panel), /未対応|見ていない/);
    button(details, "対象者を閉じる").click();
    assert.equal(details.open, false);
    assert.equal(document.activeElement, details.firstChild);

    const counts = {out_of_scope: 3, incomplete: 2, no_posts: 7, profession_unknown: 1, shared_room: 4};
    let response = {unlinked: [], narrow: []};
    sandbox.api = async () => response;
    const card = run("unlinkedPatientsCard()");
    panel.append(card);
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.match(content(card), /集計に必要な情報が不足/);
    assert.doesNotMatch(content(card), /0人|undefined|null/);
    response = {...response, unmeasured: {...counts, incomplete: -1}};
    await button(card, "もう一度読み込む").onclick();
    assert.match(content(card), /集計に必要な情報が不足/);
    response = {...response, unmeasured: counts};
    await button(card, "もう一度読み込む").onclick();
    const breakdown = card.querySelector("details");
    assert.equal(document.activeElement, breakdown.firstChild);
    assert.match(content(breakdown.firstChild), /集計外 17件.*取得未完了2件/);
    breakdown.open = true; breakdown.ontoggle(); breakdown.ontoggle();
    assert.equal(breakdown.querySelectorAll(".participation-reasons").length, 1);
    assert.match(content(breakdown), /直近の記録なし7件[\s\S]*職種不明1件[\s\S]*共用ルーム4件[\s\S]*閲覧範囲外3件/);
    assert.equal(breakdown.querySelectorAll(".item-row").length, 0);
    card.remove();
  } finally {sandbox.api = prior;}
}
function checkSelectEnterKeepsForm() {
  const prior = sandbox.HTMLSelectElement;
  class Select extends Element {}
  sandbox.HTMLSelectElement = Select;
  try {
    const press = target => {
      let blocked = false;
      listeners.keydown.forEach(handler => handler({key: "Enter", target, preventDefault() {blocked = true;}}));
      return blocked;
    };
    const form = new Element("form"), select = new Select("select"), input = new Element("input");
    form.append(select, input); select.form = input.form = form;
    assert.equal(press(select), true, "Enter in a select inside a form does not submit it");
    assert.equal(press(input), false, "Enter in a text field keeps its usual submit");
    assert.equal(press(new Select("select")), false, "a select outside a form is left alone");
  } finally {if (prior === undefined) delete sandbox.HTMLSelectElement; else sandbox.HTMLSelectElement = prior;}
}
async function checkFacilityCandidateCard() {
  const run = code => vm.runInContext(code, sandbox), errors = document.getElementById("error");
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"');
  const group = {address: "合成県見本市1-2-3", residence_prefix: "見本ホーム", patients: [
    {patient_id: 7, name: "合成 花子", residence: "見本ホーム 101", room_label: "101"},
    {patient_id: 8, name: "合成 太郎", residence: "見本ホーム 102", room_label: "102"},
    {patient_id: 9, name: "合成 次郎", residence: "合成マンション", room_label: ""}]};
  const form = run("facilityCandidateCard")(group);
  const priorReview = sandbox.reviewAction;
  let reviewed;
  sandbox.reviewAction = async options => {reviewed = options; return true;};
  const checks = form.querySelectorAll("input").filter(node => node.type === "checkbox");
  assert.deepEqual(checks.map(check => check.checked), [false, false, false]);
  let posted = null;
  sandbox.fetch = async (_route, options) => {posted = JSON.parse(options.body); return reply({error: "already_resident", fields: ["residents.8"]}, false, 409);};
  await form.onsubmit({preventDefault() {}});
  assert.equal(posted, null);
  checks[0].checked = checks[1].checked = true;
  await form.onsubmit({preventDefault() {}});
  assert.match(reviewed.controls.map(content).join(" "), /合成 花子[\s\S]*患者ID 7[\s\S]*合成 太郎/);
  assert.doesNotMatch(reviewed.controls.map(content).join(" "), /合成 次郎/);
  sandbox.reviewAction = priorReview;
  assert.deepEqual(posted.values.residents, [{patient_id: 7, room_label: "101"}, {patient_id: 8, room_label: "102"}]);
  assert.equal(posted.values.facility.name, "見本ホーム");
  assert.match(content(form), /合成 太郎（患者ID 8）　この患者はその日にほかの入居が続いています/);
  // A failed candidate read is said so on the facility screen, never shown as no candidates.
  sandbox.api = async kind => {if (kind === "hc/facility-candidates") throw new Error("x"); return {items: []};};
  await run("showFacilities()");
  const page = document.getElementById("panel-view");
  page.querySelectorAll("button").find(node => node.textContent === "同じ住所の患者から登録").onclick();
  await tick();
  assert.match(content(page), /同じ住所の候補を読み込めませんでした/);
  errors.textContent = "";
}
function checkResidencyDisplay() {
  const run = code => vm.runInContext(code, sandbox);
  const rows = run(`contactPairs({postal_code:"1234567",address:"合成市1-2-3",residence:"旧入力 101",current_residency:{label:"合成施設 / 北棟 / 101"}}).slice(0,2).map(row => row[0] + "=" + row[1]).join("|")`);
  assert.equal(rows, "今の入居先=合成施設 / 北棟 / 101|本人の住所=〒1234567 合成市1-2-3");
  const legacy = run(`contactPairs({postal_code:"1234567",address:"合成市1-2-3",residence:"旧入力 101",current_residency:null}).slice(0,1).map(row => row[0] + "=" + row[1]).join("|")`);
  assert.equal(legacy, "住所=〒1234567 合成市1-2-3\n旧入力 101");
  const card = run("visitCard")({patient_id: 1, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "planned",
    address: "合成市1-2-3", residence: "旧入力 101", current_residency: {label: "合成施設 / 北棟 / 101"}});
  assert.match(content(card), /合成施設 \/ 北棟 \/ 101/);
  assert.doesNotMatch(content(card), /旧入力 101/);
  const homeCard = run("visitCard")({patient_id: 1, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "planned",
    address: "合成市1-2-3", residence: "旧入力 101", current_residency: null});
  assert.match(content(homeCard), /合成市1-2-3　旧入力 101/);
}

module.exports = [
  direct(checkCoordination),
  direct(checkPatientOrganizations),
  direct(checkOrganizationDrafts),
  direct(checkAbsenceCancelAndUndo),
  direct(checkFacilityCandidateCard),
  direct(checkParticipationCard),
  direct(checkSelectEnterKeepsForm),
  direct(checkResidencyDisplay),
];
