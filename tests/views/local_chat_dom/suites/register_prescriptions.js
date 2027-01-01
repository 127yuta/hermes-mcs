"use strict";
// Register reads and writes, patient edits, and the prescription screens every profile has.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle, reply, lostAnswers} = require("../runtime");
const {RX_TEST_AM, RX_TEST_MEALS, rxOfficial, rxElectronicLine, rxChecked, rxWorkspaceHarness,
  rxRps, rxPreviousRecord} = require("../rx_support");
const {direct, collected, whenPharmacy} = require("../registry");

async function checkShortcutExpansion() {
  const h = rxWorkspaceHarness(), originals = {registerCore: sandbox.registerCore, patientApi: sandbox.patientApi};
  const host = document.createElement("div");
  document.body.append(host);
  try {
    const patient = {patient_id: 1, version: 1, name: "合成 花子"};
    const rx = {"pharmacy/prescriptions": {params: {patient: "1", previous: "1", offset: "0"},
      data: {items: [], previous: []}}, "pharmacy/sources": {params: {}, data: {items: [], candidates: []}}};
    h.answers["hc/pharmacy/visit-records"] = () => ({items: []});
    h.answers["hc/settings"] = () => ({settings: {}});
    sandbox.registerCore = () => [7, 4, 4].map(count => Array.from({length: count}, () => sandbox.card("最新情報")));
    const count = key => h.reads.filter(([kind]) => kind === key).length;
    for (const section of ["records", "reports", "prescriptions"]) {
      let active = true;
      const current = () => active;
      current.workTarget = {patient: 1, section, current};
      const direct = section === "prescriptions";
      const before = count("hc/pharmacy/prep-defaults"), scans = count("hc/settings");
      let request;
      sandbox.patientApi = async (kind, params) => {
        request = params;
        return {patient, register: direct ? {} : rx};
      };
      const view = sandbox.registerView(1, {patient, register: direct ? rx : {},
        register_focus: "work", register_entry: section}, current);
      host.replaceChildren(view);
      await settle();
      assert.equal(Boolean(view.querySelector(".rx-register")), direct, section);
      assert.equal(count("hc/pharmacy/prep-defaults") - before, Number(direct));
      assert.equal(count("hc/settings") - scans, Number(direct));
      const opened = view.querySelector('[data-register-section="' + section + '"]');
      opened.querySelector("h3").getBoundingClientRect = () => ({top: 0});
      const draft = document.createElement("input");
      draft.value = "入力を保持"; opened.append(draft);
      button(view, "すべての登録内容を表示").click();
      await settle();
      assert.equal(request.register_entry, section);
      assert.equal(request.register_focus, "rest");
      assert.equal(view.querySelectorAll(".rx-register").length, 1);
      assert.equal(count("hc/pharmacy/prep-defaults") - before, 1);
      assert.equal(count("hc/pharmacy/prescriptions"), 0);
      assert.equal(count("hc/pharmacy/sources"), 0);
      assert.equal(draft.isConnected, true);
      assert.equal(draft.value, "入力を保持");
      active = false;
    }
    assert.ok(count("hc/pharmacy/visit-records") > 0);
  } finally {
    host.remove();
    Object.assign(sandbox, originals);
    h.restore();
  }
}

async function checkRegisterSettings() {
  const h = rxWorkspaceHarness(), view = h.model.view;
  try {
    const form = h.run("coopEnrollmentForm"), pending = [], key = "pharmacy.cooperation.default_backup_pharmacy_name";
    h.answers["hc/settings"] = () => new Promise(resolve => pending.push((value, enabled = false) =>
      resolve({settings: {[key]: {value, version: 1}, "pharmacy.read.enabled": {value: enabled}}})));
    const start = id => form(id, null, () => {}).querySelector('[name="backup_pharmacy_name"]');
    const first = start(1), second = start(1), other = start(2);
    assert.equal(pending.length, 2);
    pending[0]("合成甲"); pending[1]("合成乙");
    await settle();
    assert.deepEqual([first.value, second.value, other.value], ["合成甲", "合成甲", "合成乙"]);
    const old = start(1);
    h.model.actor = 2;
    const switched = start(1);
    h.model.readOnly = true;
    const restricted = start(1);
    assert.equal(pending.length, 5);
    pending[4]("合成新"); pending[3]("別の権限"); pending[2]("別の担当");
    await settle();
    assert.deepEqual([old.value, switched.value, restricted.value], ["", "", "合成新"]);

    Object.assign(h.model, {actor: 1, readOnly: false});
    const open = id => {
      const turn = ++h.model.view, before = pending.length;
      h.model.patient = id;
      const rx = h.run("rxHistory")(id, () => turn === h.model.view, null);
      const input = start(id);
      assert.equal(pending.length - before, 1, "QR and enrollment share one read in this view only");
      return {input, scan: button(rx, "QRを読む"), reply: pending[before]};
    };
    const firstView = open(1), reopened = open(1);
    firstView.reply("合成の旧設定", true);
    await settle();
    assert.equal(reopened.input.value, "");
    assert.ok(reopened.scan.hidden);
    reopened.reply("合成の新設定", true);
    await settle();
    assert.equal(reopened.input.value, "合成の新設定");
    assert.equal(reopened.scan.hidden, false);

    const previous = open(1), middle = open(2), latest = open(1);
    latest.reply("合成の再読取", true);
    await settle();
    middle.reply("合成の別患者"); previous.reply("合成の前回");
    await settle();
    assert.deepEqual([previous.input.value, middle.input.value, latest.input.value], ["", "", "合成の再読取"]);
    assert.equal(latest.scan.hidden, false);
  } finally {h.model.view = view; h.restore();}
}

async function checkRegisterReads() {
  const read = vm.runInContext("registerReader", sandbox);
  const original = sandbox.api;
  const direct = [];
  sandbox.api = async (route, params) => {direct.push([route, params]); return {source: "fresh"};};
  try {
    const prepared = {"visits": {params: {patient: "7"}, data: {source: "first"}},
      "pharmacy/requirements": {params: {patient: "7", month: "2026-12"}, data: {source: "month"}}};
    const first = read(prepared);
    assert.equal((await first("hc/visits", {patient: 7, on: ""})).source, "first");
    assert.equal((await first("hc/visits", {patient: 7})).source, "fresh", "edits always re-read");
    assert.equal((await first("hc/pharmacy/requirements", {month: "2027-01", patient: 7})).source, "fresh");
    assert.equal((await read(prepared)("hc/visits", {patient: 8})).source, "fresh", "no cross-patient reuse");
    assert.equal((await read(prepared)("hc/visits", {patient: 7, offset: 50})).source, "fresh");
    assert.equal((await read({})("hc/visits", {patient: 7})).source, "fresh");
    assert.equal(direct.length, 5);
  } finally {sandbox.api = original;}
}
async function checkBulkLinkConfirmOnce() {
  const run = code => vm.runInContext(code, sandbox), view = document.getElementById("panel-view");
  const previous = sandbox.reviewAction;
  let reviewed;
  sandbox.reviewAction = async review => {reviewed = review; return true;};
  run('hc.enabled = true; hc.scope = "all"; hc.actor = 1; hc.csrf = "synthetic"; hc.patients = []');
  const rooms = [{project_id: 12, patient_name: "合成 太郎"}];
  let patients = [{patient_id: 7, name: "合成 花子", expected_history: 0, expected_patient_version: 3, candidates: [
    {project_id: 11, project_ids: [11, 22], patient_name: "合成 花子", revision: "pair"}]},
    {patient_id: 8, name: "合成 太郎", candidates: rooms}];
  const reads = [];
  sandbox.api = async kind => {
    reads.push(kind);
    return kind === "hc/link-candidates" ? {patients, rooms: []} : {items: [], next_cursor: null};
  };
  const open = async ({chooseFirst = true} = {}) => {
    await run("showLinkReview()");
    const table = view.querySelector("table"), confirm = find(view, node => node.textContent === "選んだ内容を確認");
    const links = table.querySelectorAll("button").filter(node => node.textContent === "結ぶ");
    if (chooseFirst) links[0].onclick();
    return {table, confirm, links, message: () => content(view)};
  };
  // In flight: choosing another row does not re-enable 確定.
  let page = await open(), answer, submitted;
  assert.match(content(page.table), /MCS ID 11 \/ 22/);
  sandbox.fetch = (path, init) => new Promise(resolve => {submitted = JSON.parse(init.body); answer = resolve;});
  const sending = page.confirm.onclick();
  for (let i = 0; i < 10 && !answer; i++) await Promise.resolve();
  assert.equal(typeof answer, "function", "the reviewed batch reaches the write");
  assert.match(reviewed.fields[1][1], /MCS ID 11 \/ 22/);
  assert.match(content(reviewed.estimate), /合計.*[\s\S]+照合・保存.*[\s\S]+一覧の更新/);
  assert.match(page.message(), /1\/2　1件を照合して保存しています/);
  assert.deepEqual(submitted.rows, [{patient: 7, project: 11, expected_room: "pair",
    expected_history: 0, expected_patient_version: 3}]);
  assert.equal(page.links[1].disabled, true, "the table is locked before posting");
  page.links[1].click();
  assert.equal(page.confirm.disabled, true, "no second send while the first is in flight");
  answer(reply({results: [{patient: 7, project: 11, ok: true}], linked: 1}));
  await sending;
  // Done: a click anywhere in the table leaves 確定 off, so the shown result is never overwritten.
  page.links[0].click(); await page.confirm.onclick();
  assert.equal(page.confirm.disabled, true, "no resend after success");
  // A lost answer: the links may exist, so the screen says so and 確定 stays off until the candidates are read again.
  for (const lost of [...lostAnswers(), async () => reply({error: "storage_unavailable"}, false, 503)]) {
    page = await open();
    sandbox.fetch = lost;
    await page.confirm.onclick();
    page.links[0].click(); await page.confirm.onclick();
    assert.equal(page.confirm.disabled, true);
    assert.match(page.message(), /確認できませんでした/);
    assert.doesNotMatch(page.message(), /Failed to fetch/);
  }
  // An invalid actor leaves the form editable.
  page = await open();
  sandbox.fetch = async () => reply({error: "actor_required"}, false);
  await page.confirm.onclick();
  assert.match(page.message(), /操作者を選んでください/);
  assert.equal(page.confirm.disabled, false);
  // A storage failure can follow a commit. Even a coded 503 must not offer the same choices again.
  rooms.push({project_id: 13, patient_name: "合成 太郎"});
  const posts = [];
  let error = "storage_unavailable";
  sandbox.fetch = async (path = "", {body = ""} = {}) => {
    assert.equal(path, "api/hc/link.bulk");
    posts.push(JSON.parse(body).rows.map(row => row.project));
    return error ? reply({error}, false, 503) : reply({results: [{patient: 8, project: 12, ok: true}], linked: 1});
  };
  reads.length = 0;
  page = await open();
  const room = page.table.querySelector("select"), form = view.querySelector(".hc-link-confirm");
  const reason = form.querySelector("input"), alert = form.nextElementSibling;
  reason.value = "合成確認";
  room.value = "13"; room.onchange(); page.links[1].click();
  await page.confirm.onclick();
  assert.equal(alert.getAttribute("role"), "alert");
  assert.match(alert.textContent, /対応付けできたか確認できませんでした。「更新」を押して候補を確かめて/);
  assert.doesNotMatch(page.message(), /保存しています|件を対応付けました|保存できませんでした/);
  assert.equal(view.querySelector(".batch-estimate").hidden, true);
  assert.equal(reason.value, "合成確認"); assert.equal(room.value, "13");
  for (const field of [page.confirm, reason, room, ...page.table.querySelectorAll("button")]) assert.equal(field.disabled, true);
  await page.confirm.onclick();
  assert.deepEqual(posts, [[11, 13]]);
  assert.deepEqual(reads, ["hc/link-candidates"], "no automatic reload or resend");
  // Only a new choice after re-reading the remaining candidate may be submitted.
  patients = patients.slice(1);
  page = await open({chooseFirst: false});
  assert.equal(view.querySelector(".hc-link-confirm").querySelector("input").value, "");
  assert.equal(page.confirm.disabled, true);
  const fresh = page.table.querySelector("select");
  fresh.value = "12"; fresh.onchange(); page.links[0].click();
  error = "access_log_unavailable";
  await page.confirm.onclick();
  assert.deepEqual(posts, [[11, 13], [12]]);
  // The access log refused the write before it began, so the reviewed form can be corrected.
  assert.equal(page.confirm.disabled, false); assert.equal(fresh.disabled, false);
  assert.doesNotMatch(page.message(), /候補を確かめて/);
  error = null;
  await page.confirm.onclick();
  assert.match(page.message(), /1 件を対応付けました/);
  assert.deepEqual(posts, [[11, 13], [12], [12]]);
  // A conflicting room cannot silently produce a partial batch.
  sandbox.api = async () => ({patients: [7, 8].map(patient_id => ({patient_id, name: "合成 同名",
    candidates: [{project_id: 11, patient_name: "合成 同名"}]})), rooms: []});
  page = await open(); page.links[1].onclick();
  assert.equal(page.confirm.disabled, true);
  assert.match(page.message(), /同じMCS ID/);
  let sends = 0;
  sandbox.fetch = async () => {sends++; return reply({results: []});};
  await page.confirm.onclick();
  assert.equal(sends, 0);
  find(page.table.querySelectorAll("tr")[2], button => button.textContent === "後で").onclick();
  assert.equal(page.confirm.disabled, false);
  await page.confirm.onclick();
  assert.equal(sends, 1); assert.equal(page.confirm.disabled, true);
  assert.match(page.message(), /結果を確認できませんでした/);
  sandbox.reviewAction = previous;
}
async function checkPrescriptionReads() {
  // #1084: the reads belong to an rp. A late end date or usage read never overwrites a newer value or a hand-typed one.
  if (vm.runInContext("typeof rxGrid", sandbox) !== "function") return;
  const h = rxWorkspaceHarness();
  try {
    const pending = [];
    h.answers["hc/pharmacy/period-end"] = params => new Promise(resolve => pending.push([params.days, resolve]));
    const form = h.run("rxForm")(1, null, () => {});
    await settle();
    const rp = rxRps(form)[0], input = name => rp.querySelector(`[name="${name}"]`);
    const edit = (name, value) => h.type(form, value, input(name));
    edit("form", "1");
    input("started_on").value = "2026-10-10";
    edit("days", "2");
    const first = rp.periodRead;
    edit("days", "20");
    assert.deepEqual(pending.map(([days]) => days), ["2", "20"]);
    pending[1][1]({ended_on: "2026-10-29"}); await rp.periodRead;
    pending[0][1]({ended_on: "2026-10-11"}); await first;
    assert.equal(input("ended_on").value, "2026-10-29");
    edit("days", "3");
    assert.equal(input("ended_on").value, "", "a derived end follows a new day count");
    edit("ended_on", "2026-10-16");
    pending[2][1]({ended_on: "2026-10-12"}); await rp.periodRead;
    assert.equal(input("ended_on").value, "2026-10-16", "a typed end is never replaced");
    const reads = [];
    h.answers["hc/pharmacy/usage-candidates"] = params => new Promise(resolve => reads.push([params.q, resolve]));
    edit("usage", "朝食後"); h.flush();
    edit("usage", "毎食後"); h.flush();
    reads[1][1](rxOfficial([RX_TEST_MEALS])); await settle();
    reads[0][1](rxOfficial([RX_TEST_AM])); await settle();
    const choices = rp.querySelector(".rx-usage-choices");
    assert.match(content(choices), /朝昼夕食後/);
    assert.doesNotMatch(content(choices), /朝食後/);
    assert.equal(input("per_day").value, "", "a result does not commit an official instruction");
    choices.children[0].onclick();
    assert.equal(rp.values().direction.code, RX_TEST_MEALS.code);
    assert.equal(rp.values().per_day, 3);
    edit("usage", "朝食後"); h.flush();
    const done = rp.settleReads();
    edit("per_day", "2");
    reads[2][1](rxOfficial()); await done; await settle();
    assert.equal(choices.children.length, 0);
    assert.equal(rp.values().per_day, 2, "a hand-typed count stays");
    assert.equal(rp.values().direction.code, "");
    assert.equal(rp.values().direction.form, "1");
    assert.equal(h.posts.some(([path]) => path.endsWith("usage.preview")), false);
    assert.deepEqual(reads.map(([text]) => text), ["朝食後", "毎食後", "朝食後"]);
  } finally {h.restore();}
}


async function checkPrescriptionEntry() {
  // #629: typeahead master search with keyboard selection, line deletion undo, explicit over-limit,
  // 60-row editing that never rebuilds rows, and the three-operation copy flow.
  const run = code => vm.runInContext(code, sandbox);
  if (run("typeof rxForm") !== "function") return;
  const h = rxWorkspaceHarness(), previousFocus = document.activeElement;
  let form;
  const lines = count => Array.from({length: count}, (_, i) => rxElectronicLine(`合成薬${i + 1}`));
  try {
    // ---- 1. Typeahead: candidates appear without the search button, after the 120ms debounce.
    const scheduled = [];
    const pendingTimers = new Map();
    let timerSerial = 0;
    sandbox.setTimeout = (callback, ms) => {
      const id = ++timerSerial;
      pendingTimers.set(id, [callback, ms]);
      scheduled.push(ms);
      return id;
    };
    sandbox.clearTimeout = id => {pendingTimers.delete(id);};
    const fireLastTimer = () => {
      const last = [...pendingTimers.entries()].at(-1);
      assert.ok(last, "a debounce timer is waiting");
      pendingTimers.delete(last[0]);
      last[1][0]();
    };
    const searches = [];
    sandbox.api = async (kind, params) => {
      if (kind === "drugs" || kind === "hc/pharmacy/drug-search") return new Promise(resolve => searches.push([params.q, resolve]));
      if (kind === "hc/pharmacy/sources") return {items: [], patient_items: [], institutions: []};
      throw new Error(kind);
    };
    const row = run("rxLineRow")();
    row.dispatchEvent = () => {};
    const name = row.querySelector('[name="drug_name"]');
    name.dispatchEvent = () => {};
    const type = (input, value) => {input.value = value; input.listeners.input({isComposing: false});};
    const key = (input, keyName) => input.listeners.keydown({key: keyName, preventDefault() {}, stopPropagation() {}, isComposing: false});
    type(name, "合");
    type(name, "合成");
    assert.equal(searches.length, 0, "no search before the debounce");
    assert.equal(pendingTimers.size, 1, "typing again inside the delay resets the debounce instead of piling up timers");
    assert.equal(scheduled.at(-1), 120);
    fireLastTimer();
    assert.deepEqual(searches.map(([q]) => q), ["合成"], "only the latest input is searched, without any button");
    type(name, "合成薬");
    searches[0][1]({items: [{name: "合成薬A錠", code: "690000001", code_system: "mhlw_medicine", unit: "錠"}], status: "active"});
    await settle();
    const stale = row.querySelector(".rx-choices");
    assert.equal(stale.children.length, 0, "a response for older input never appears");
    assert.equal(scheduled.at(-1), 120);
    fireLastTimer();
    searches[1][1]({items: [
      {name: "合成薬A錠5mg", generic_name: "合成一般名", code: "690000001", code_system: "mhlw_medicine", unit: "錠"},
      {name: "合成薬B散", code: "690000002", code_system: "mhlw_medicine", unit: "g"}], status: "active"});
    await settle();
    const choices = row.querySelector(".rx-choices");
    assert.equal(choices.children.length, 2);
    assert.equal(choices.children[0].getAttribute("role"), "option");
    assert.equal(name.getAttribute("aria-expanded"), "true");
    assert.match(row.querySelector(".rx-code").textContent, /候補2件/);

    // ---- 2. Keyboard selection: arrows move the active option, Enter adopts it with its master code.
    key(name, "ArrowDown");
    assert.equal(choices.children[0].getAttribute("aria-selected"), "true");
    assert.equal(name.getAttribute("aria-activedescendant"), choices.children[0].id);
    key(name, "ArrowDown");
    assert.equal(choices.children[1].getAttribute("aria-selected"), "true");
    key(name, "ArrowUp");
    key(name, "Enter");
    assert.equal(name.value, "合成薬A錠5mg");
    assert.equal(row.dataset.code, "690000001");
    assert.equal(row.dataset.system, "mhlw_medicine");
    assert.equal(choices.children.length, 0, "selection closes the candidates");
    assert.equal(row.inputs.drug_code.value, "690000001");
    assert.equal(row.inputs.unit.value, "錠");

    // ---- 3. Editing the name after a master choice clears the code for reconfirmation; free input stays.
    type(name, "合成薬A錠5mgの変更");
    assert.equal(row.dataset.code, "", "a hand-edited name is not silently kept under the old code");
    assert.equal(name.value, "合成薬A錠5mgの変更", "free input is never replaced");
    fireLastTimer();
    searches[2][1]({items: [{name: "別の合成薬", code: "690000009", code_system: "mhlw_medicine"}], status: "active"});
    await settle();
    assert.equal(row.querySelector(".rx-choices").children.length, 1);
    key(name, "Escape");
    assert.equal(row.querySelector(".rx-choices").children.length, 0, "Escape closes without choosing");
    assert.equal(name.value, "合成薬A錠5mgの変更");

    // ---- 4. #1084: a drug taken out through the row menu goes at once and comes back with its values.
    sandbox.reviewAction = async () => true;
    form = run("rxForm")(1, null, () => {});
    document.body.append(form);
    const press = (key, mods) => h.press(form, key, mods);
    const drugInputs = () => form.querySelectorAll(".rx-rp").flatMap(rp => rp.querySelectorAll('[name="drug_name"]'));
    const firstName = drugInputs()[0];
    type(firstName, "合成薬い");
    firstName.focus();
    press("Enter", {altKey: true});
    press("o");
    assert.equal(drugInputs().length, 2, "O in the row menu inserts a drug below");
    const second = drugInputs()[1], secondRow = second.closest(".rx-drug");
    assert.equal(document.activeElement, second);
    type(second, "合成薬ろ");
    secondRow.more.comment.value = "合成のコメント";
    press("Enter", {altKey: true});
    press("Delete");
    assert.equal(drugInputs().length, 1, "Del takes the drug out at once");
    assert.match(content(form), /合成薬ろを外しました/);
    assert.match(content(form.querySelector(".rx-count")), /薬剤 1 \/ 60/);
    const undo = find(form, node => node.tagName === "button" && node.textContent === "元に戻す");
    assert.ok(undo && !undo.disabled);
    undo.onclick();
    assert.equal(drugInputs().length, 2);
    assert.equal(drugInputs()[1].value, "合成薬ろ", "the restored row keeps its input");
    assert.equal(drugInputs()[1].closest(".rx-drug").more.comment.value, "合成のコメント", "the restored row keeps its comment");
    assert.equal(find(form, node => node.textContent === "元に戻す"), null, "the undo note leaves once restored");
    assert.match(content(form.querySelector(".rx-count")), /薬剤 2 \/ 60/);

    // ---- 5. Over the limit nothing is dropped silently: all rows stay and the shortage is spelled out.
    const rowsIn = node => node.querySelectorAll(".rx-rp").flatMap(rp => rp.querySelectorAll(".rx-drug"));
    const big = run("rxForm")(1, {lines: lines(61)}, () => {});
    assert.equal(rowsIn(big).length, 61, "every row of an oversized record is shown");
    const problems = run("rxProblems")(big).map(item => item.text).join(" ");
    assert.match(problems, /薬剤は60行までです。1行分の空きが足りません/);
    assert.match(content(big.querySelector(".rx-count")), /61 \/ 60/);

    // ---- 6. Sixty rows: typing never rebuilds sibling rows, and building the form stays quick.
    const start = Date.now();
    const sixty = run("rxForm")(1, {lines: lines(60)}, () => {});
    const built = Date.now() - start;
    const beforeRows = rowsIn(sixty);
    assert.equal(beforeRows.length, 60);
    const first = beforeRows[0].querySelector('[name="drug_name"]');
    type(first, "合成薬1の変更");
    const typed = Date.now() - start - built;
    assert.ok(rowsIn(sixty).every((line, index) => line === beforeRows[index]),
      "input in one row never rebuilds the other 59 rows");
    assert.match(content(sixty.querySelector(".rx-count")), /60 \/ 60[\s\S]*上限の60行です/);
    assert.equal(sixty.querySelector(".rx-new-rp").querySelector('[name="drug_name"]').disabled, true, "no room for another drug");
    assert.ok(built + typed < 3000, `60-row form build ${built}ms + input ${typed}ms must stay light`);

    // ---- 7. The copy case (#629): one line changed in sixty — the draft builds light and the original stays apart.
    const copiedLines = lines(60).map((line, index) => ({...line, started_on: null, ended_on: null}));
    copiedLines[29].dosage.amount = "2";
    const copyStart = Date.now();
    const copyForm = run("rxForm")(1, {lines: copiedLines}, () => {},
      {copiedFrom: {id: 7, version: 1, issued_on: "2026-11-20", patient: {patient_id: 1, name: "合成 患者", version: 1}}});
    const copyBuilt = Date.now() - copyStart;
    assert.equal(rowsIn(copyForm).length, 60, "every copied row is shown");
    console.log(`rx-copy-measurement copy_form_build_ms=${copyBuilt} rows=60 changed=1`);
    assert.ok(copyBuilt < 3000, `60-row copy draft build ${copyBuilt}ms must stay light`);
    assert.match(content(copyForm.querySelector(".rx-origin-note")), /^履歴指定　(\d{4}\/)?11\/20\(.\)の処方から作成（第1版）$/);
    const doseInputs = rowsIn(copyForm).map(line => line.querySelector('[name="amount"]').value);
    assert.equal(doseInputs[29], "2", "the one changed line keeps its new dose");
    assert.equal(doseInputs[0], "1", "the other rows keep the copied dose");
    run("trackEditor")(copyForm, false);
  } finally {
    form?.remove();
    document.activeElement = previousFocus;
    h.restore();
  }
}

async function checkReceiptTransferAfterPreviousCopy() {
  const h = rxWorkspaceHarness({pharmacist: true});
  try {
    const source = rxPreviousRecord();
    h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source], more: false};
    const receipt = {patient_id: 1, receipt_id: 10, version: 2, received_at: "2026-12-20T09:00", channelLabel: "紙",
      issued_on: "2026-12-19", institution: "受取医院", prescriber: "受取 医"};
    const form = h.run("rxForm")(1, null, () => {}, {receipt});
    await settle();
    const panel = form.querySelector(".rx-receipt-reference");
    const transfer = panel && button(panel, "医療機関・処方医を空欄に入れる");
    assert.ok(panel && transfer && !transfer.hidden, content(form));
    assert.equal(form.querySelector('[name="institution"]').value, "");

    form.querySelector(".rx-do").click();
    await settle();
    await settle();

    assert.equal(form.querySelector('[name="institution"]').value, "合成クリニック");
    assert.ok(transfer.hidden, "the receipt transfer is not offered after 前回Do replaced the heading");
    transfer.click();
    assert.equal(form.querySelector('[name="institution"]').value, "合成クリニック");
    assert.match(content(panel), /受取番号 10/);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {h.restore();}
}

async function checkPrescriptionCopyShortcut() {
  // #629, reworked for #1084: a draft from this patient's own prescription keeps every rp, group, instruction and
  // comment; the issue date and the periods are entered again, and the reception is this one's.
  if (vm.runInContext("typeof rxDraftFrom", sandbox) !== "function") return;
  const h = rxWorkspaceHarness();
  const copyLine = h.run("rxLineLabel");
  for (const source of [{days: 10}, {times: 10}]) {
    const line = {drug_name: "合成薬", line_kind: "prn", ...source};
    assert.ok(copyLine(line, 0).endsWith("10回分"));
    const table = h.run("rxTable")([line]);
    assert.ok(content(table).includes("10回分"));
    const cells = table.querySelectorAll("td");
    assert.equal(cells[3].dataset.label, "用法");
    assert.equal(cells[4].dataset.label, "回数");
    assert.equal(cells[4].textContent, "10回分");
  }
  assert.ok(copyLine({drug_name: "合成薬", line_kind: "regular", days: 3}, 0).endsWith("3日分"));
  const realNow = h.run("Date.now");
  try {
    h.run("Date.now = () => Date.UTC(2026, 11, 19, 1, 42, 30)");
    const original = rxPreviousRecord();
    const box = h.run("rxDraftFrom")(original, async () => {});
    await button(box, "下書きを作る").onclick();
    await settle();
    const form = box.querySelector("form");
    assert.ok(form, "the draft opens in the workspace");
    assert.equal(form.querySelector('[name="issued_on"]').value, "");
    assert.equal(rxRps(form).length, 2);
    assert.match(content(form), /コメントを写した/);
    form.querySelector('[name="issued_on"]').value = "2026-12-19";
    await form.onsubmit({preventDefault() {}});
    await settle();
    const [review] = h.reviews;
    assert.equal(review.title, "処方の登録を確認");
    assert.ok(review.fields.some(([label, value]) => label === "登録方法" && value === "複製"));
    assert.ok(review.fields.some(([label, value]) => label === "履歴で選んだ写し元の処方" && value.includes("処方ID 7・第3版")));
    const [[, body]] = h.created();
    assert.ok(!body.expected_previous_key && !body.values.regular_copy);
    assert.equal(body.values.copied_from, 7);
    assert.equal(body.expected_source_version, 3);
    assert.equal(body.expected_patient_version, 2);
    assert.equal(body.values.received_at, "2026-12-19T10:42", "the reception is this one's (now), never inherited");
    assert.equal(body.values.lines[0].started_on, null);
    assert.equal(body.values.lines[0].ended_on, null, "periods are re-entered, never carried over");
    assert.equal(body.values.lines[0].one_pack, true, "instructions do carry over");
    assert.equal(body.values.lines[0].comment, "血圧が低いときは連絡");
    assert.equal(JSON.stringify(body.values.prep_groups), JSON.stringify(original.prep_groups));
    assert.equal(JSON.stringify(body.values.mixes), JSON.stringify(original.mixes));

    // The saved prescription remains saved, but a later patient's chart must not receive its confirmation.
    const previousNotice = h.model.notice, post = sandbox.csrfPost;
    let reloads = 0, respond;
    const next = h.run("rxDraftFrom")(original, async () => {reloads++;});
    await button(next, "下書きを作る").onclick();
    await settle();
    const draft = next.querySelector("form");
    draft.querySelector('[name="issued_on"]').value = "2026-12-19";
    sandbox.csrfPost = async (...args) => {
      const result = await post(...args);
      if (args[0].endsWith("prescription.create")) await new Promise(resolve => {respond = resolve;});
      return result;
    };
    try {
      const saving = draft.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(typeof respond, "function");
      h.model.patient = 2;
      h.model.view++;
      h.model.notice = {text: "合成 次の患者", tone: "done"};
      respond(); await saving; await settle();
      assert.equal(reloads, 0);
      assert.equal(h.model.notice.text, "合成 次の患者");
      assert.equal(h.created().length, 2);
    } finally {
      h.model.notice = previousNotice;
    }
  } finally {sandbox.__realNow = realNow; h.run("Date.now = __realNow; delete globalThis.__realNow"); h.restore();}
}

async function checkPlanRegistrationSummary() {
  if (vm.runInContext("typeof planMaterials", sandbox) !== "function") return;
  const read = vm.runInContext("planMaterials", sandbox);
  const host = document.createElement("div");
  document.body.append(host);
  const calls = [];
  const flags = {conditions: true, prescriptions: true, coverage: true, pharmacists: true};
  let answer = {available: {...flags, prescriptions: false, pharmacists: false}};
  const draw = async () => {
    host.replaceChildren(read(1, async (route, params) => {
      calls.push([route, params.patient, params.summary]);
      return answer;
    }));
    await settle();
  };
  try {
    await draw();
    assert.deepEqual(calls, [["hc/pharmacy/care-plan-materials", 1, "1"]]);
    assert.match(content(host), /未登録の項目　処方、担当の薬剤師/);
    answer = {available: {conditions: false}};
    await draw();
    assert.doesNotMatch(content(host), /未登録の項目/);
    assert.match(content(host), /登録状況を確認できませんでした/);
    answer = {available: flags};
    button(host, "もう一度読み込む").click();
    await settle();
    assert.equal(content(host).trim(), "");
    assert.equal(calls.length, 3);
    answer = {materials: {conditions: [], prescriptions: [{}], pharmacists: [{}], coverage: null}};
    await draw();
    assert.match(content(host), /未登録の項目　病名、保険/);
  } finally {host.remove();}
}

async function checkPrescriptionAndPlanAccess() {
  if (vm.runInContext("typeof rxHistory", sandbox) !== "function") return;
  const h = rxWorkspaceHarness({pharmacist: true});
  const rx = rxPreviousRecord({period_confirmed_at: null, period_confirmed_by: null});
  const confirm = "服用期間を確定する（薬剤師）";
  const plan = {plan_id: 3, version: 2, patient_id: 1, status: "confirmed",
    management: "合成の管理方法", updated_at: 1796000000, confirmed_by: 1, confirmed_at: 1796000000};
  const draft = {...plan, plan_id: 4, version: 1, status: "draft", confirmed_by: null, confirmed_at: null};
  h.answers["hc/pharmacy/prescriptions"] = {items: [rx], more: false};
  h.answers["hc/pharmacy/care-plans"] = {plans: [draft, plan], current: plan, review: {}, limits: {}};
  h.answers["hc/pharmacy/care-plan-materials"] = {materials: {conditions: [], prescriptions: [], pharmacists: []}};
  const open = entry => {entry.open = true; entry.ontoggle();};
  const draw = async (level, readOnly = false) => {
    h.model.meta.write_level = level;
    h.model.resident = level === "clinical_confirm";
    h.model.readOnly = readOnly;
    const history = h.run("rxHistory")(1, () => true);
    const plans = h.run("pharmacyPlans")(1, () => true);
    await settle();
    const item = history.querySelector(".rx-record");
    assert.match(content(item.querySelector("summary")), /定期.*処方ID 7/s);
    const [pending, approved] = plans.querySelectorAll(".plan-entry");
    open(item); open(pending); open(approved);
    await settle();
    assert.match(content(item), /見本錠A/);
    assert.ok(item.querySelector(".rx-allergies"), "patient cautions remain readable without confirmation access");
    assert.ok(button(item, "訪問候補"));
    assert.match(content(approved), /合成の管理方法/);
    assert.ok(button(approved, "確定履歴"));
    return {history, item, plans, pending, approved};
  };
  try {
    const normal = await draw("nonclinical_write");
    const view = normal.item.querySelector(".rx-read");
    const action = view.querySelector(".rx-dispense");
    assert.ok(button(action, "この処方で調剤"));
    assert.match(content(action), /処方ID/);
    assert.ok([...view.children].indexOf(action) < [...view.children].indexOf(view.querySelector("table")));
    assert.ok(button(normal.history, "手入力") && button(normal.item, "直す"));
    assert.equal(button(normal.item, confirm), null);
    assert.match(content(normal.item), /服用期間の確定.*ログイン/);
    assert.equal(button(normal.plans, "＋ 計画を作る"), null);
    assert.equal(button(normal.pending, "下書きを編集"), null);
    assert.equal(button(normal.pending, "計画を確定する"), null);
    assert.equal(button(normal.approved, "見直す"), null);
    assert.match(content(normal.plans), /下書きを作成・編集.*ログイン/);
    const drafts = await draw("clinical_draft");
    assert.ok(button(drafts.plans, "＋ 計画を作る") && button(drafts.pending, "下書きを編集"));
    assert.equal(button(drafts.item, confirm), null);
    assert.equal(button(drafts.pending, "計画を確定する"), null);
    assert.equal(button(drafts.approved, "見直す"), null);
    for (const read of [await draw("read_only"), await draw("clinical_confirm", true)]) {
      assert.match(content(read.history), /閲覧のみ/);
      assert.equal(button(read.history, "手入力"), null);
      for (const label of [confirm, "直す", "この処方から作る", "写す", "取り消す"]) {
        assert.equal(button(read.item, label), null);
      }
      assert.ok(button(read.item, "調剤ボードを見る"));
      assert.equal(button(read.plans, "＋ 計画を作る"), null);
      assert.equal(button(read.approved, "見直す"), null);
      assert.equal(button(read.pending, "計画を確定する"), null);
    }
    const signed = await draw("clinical_confirm");
    assert.equal(button(signed.item, confirm).hidden, false);
    assert.equal(button(signed.pending, "計画を確定する").hidden, false);
    assert.ok(button(signed.approved, "見直す"));
    h.model.staff[0].qualifications = ["core.clerk"];
    const clerk = await draw("clinical_confirm");
    assert.equal(button(clerk.item, confirm).hidden, true);
    assert.equal(button(clerk.pending, "計画を確定する").hidden, true);
    assert.ok(button(clerk.approved, "見直す"), "starting a revision does not confirm a plan");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkRxMobileGate() {
  // Design v4 decision 19 (3.3), carried over from #1122: on a phone (699px and below) the new registration entries —
  // 処方を受け付ける with the workspace it opens (前回Do inside it) and この処方から作る — carry the .rx-create-entry CSS
  // gate and the .rx-mobile-note explanation shows instead. CSS follows rotation both ways and an open form keeps its
  // input. Reading, correction, copying out and voiding are never gated.
  if (vm.runInContext("typeof rxHistory", sandbox) !== "function" || vm.runInContext("typeof rxEntry", sandbox) !== "function") return;
  const h = rxWorkspaceHarness();
  const classes = node => String(node?.className || "").split(" ");
  try {
    const rx = rxPreviousRecord();
    h.answers["hc/pharmacy/prescriptions"] = {items: [rx], previous: [rx], more: false};
    h.answers["hc/pharmacy/sources"] = {items: [], patient_items: [], institutions: [], candidates: []};
    // A late first error or old read cannot replace the history refreshed by a later save.
    const previousRegister = sandbox.registerSection;
    const pending = [];
    let reloadHistory, history;
    sandbox.registerSection = (title, fill, add) => previousRegister(title, (box, reload, initial) => {
      reloadHistory = reload;
      return fill(box, reload, initial);
    }, add);
    try {
      history = h.run("rxHistory")(1, () => true, () => {}, async kind =>
        kind === "hc/pharmacy/prescriptions" ? new Promise((resolve, reject) => pending.push({resolve, reject})) : {items: []});
    } finally {sandbox.registerSection = previousRegister;}
    const older = reloadHistory(), newer = reloadHistory();
    pending[2].resolve({items: [{...rx, institution: "合成の新処方元"}], more: false});
    await newer;
    pending[1].resolve({items: [{...rx, institution: "合成の旧処方元"}], more: false});
    await older;
    assert.match(content(history), /合成の新処方元/);
    assert.doesNotMatch(content(history), /合成の旧処方元/);
    pending[0].reject(new Error("合成の初回読込失敗"));
    await settle();
    assert.match(content(history), /合成の新処方元/);

    // A date edit can move a prescription across a page boundary even when the count is unchanged.
    let edited = false;
    const calls = [];
    const changedHistory = h.run("rxHistory")(1, () => true, null, async (kind, query) => {
      if (kind !== "hc/pharmacy/prescriptions") return {items: []};
      calls.push(query.offset);
      const institution = query.offset ? "合成の重複行" : edited ? "変更後の先頭" : "変更前の先頭";
      return {items: [{...rx, institution}], more: !query.offset, history_revision: edited ? "2" : "1"};
    });
    document.body.append(changedHistory);
    await settle();
    edited = true;
    await button(changedHistory, "以前の処方を表示").onclick();
    assert.match(content(changedHistory), /表示中に履歴が変わりました/);
    assert.match(content(changedHistory), /変更前の先頭/);
    assert.doesNotMatch(content(changedHistory), /合成の重複行/);
    await button(changedHistory, "もう一度読み込む").onclick();
    assert.match(content(changedHistory), /変更後の先頭/);
    assert.deepEqual(calls, [0, 1, 0]);
    changedHistory.remove();

    const section = h.run("rxHistory")(1, () => true, () => {});
    await settle();
    const adder = find(section, node => node.tagName === "button" && node.textContent === "手入力");
    assert.ok(adder && classes(adder).includes("rx-create-entry"), "the reception button carries the phone gate");
    const area = find(section, node => classes(node).includes("hc-adder"));
    assert.ok(area && classes(area).includes("rx-create-entry"), "the workspace the button opens is gated with it");
    const note = find(section, node => classes(node).includes("rx-mobile-note"));
    assert.ok(note, "the explanation is in the tree, shown by CSS only on phones");
    assert.match(note.textContent, /新しい処方の登録は、画面の広い端末で行えます/);
    assert.match(note.textContent, /参照と編集はこの画面で行えます/);
    adder.onclick();
    await settle();
    assert.ok(area.querySelector(".rx-do"), "前回Do sits inside the gated workspace");
    const workspace = area.querySelector("form");
    const person = workspace.querySelector(".rx-person");
    assert.match(content(person), /合成 花子.*患者ID 1.*未登録/s);
    assert.ok(document.activeElement === workspace.querySelector('[name="issued_on"]'), "a deliberate start selects the first missing field");
    const toReview = workspace.querySelector(".rx-recv").querySelector(".rx-jump");
    assert.equal(toReview.type, "button");
    toReview.click();
    assert.ok(document.activeElement === workspace.querySelector(".rx-next"));
    const back = workspace.querySelector(".rx-next").querySelector(".rx-jump");
    assert.equal(back.type, "button");
    back.click();
    const date = workspace.querySelector('[name="issued_on"]');
    assert.ok(document.activeElement === date);
    date.value = "2026-10-20";
    adder.onclick();
    const resume = button(section, "手入力に戻る");
    assert.ok(area.hidden && adder.hidden && resume && document.activeElement === resume);
    adder.onclick();
    assert.ok(area.hidden, "the hidden toolbar action cannot reopen a folded entry");
    resume.click();
    assert.ok(!area.hidden && !adder.hidden);
    assert.ok(document.activeElement === workspace.grid.rows()[0].inputs.drug_name);
    assert.equal(workspace.querySelector('[name="issued_on"]').value, "2026-10-20");
    h.run("trackEditor")(area.querySelector("form"), false);

    // この処方から作る: the draft is gated too and its explanation rides with it.
    const entry = h.run("rxEntry")(rx, async () => {});
    entry.open = true;
    entry.ontoggle();
    const draftTab = find(entry, node => node.tagName === "button" && node.textContent === "この処方から作る");
    assert.ok(draftTab, "the draft task is offered on every width; only its form is gated");
    await draftTab.onclick();
    await settle();
    const panel = entry.querySelector(".rx-panel");
    const draft = find(panel, node => classes(node).includes("rx-draft"));
    assert.ok(draft && classes(draft).includes("rx-create-entry"), "the draft form carries the phone gate");
    assert.match(content(find(panel, node => classes(node).includes("rx-mobile-note"))), /この処方から作る登録は、画面の広い端末で行えます/);
    // Reading and correction stay: the gate never touches them.
    const tasks = findAll(entry, node => node.tagName === "button").map(node => node.textContent);
    for (const label of ["内容", "直す", "写す", "取り消す"]) assert.ok(tasks.includes(label), `${label} stays offered`);
    for (const node of findAll(entry, node => classes(node).includes("rx-create-entry"))) {
      assert.ok(node === draft, "only the draft form is gated inside a prescription");
    }

    // The gate itself: hidden on phones only, at the existing phone boundary (not the 760px layout boundary).
    const path = require("node:path");
    const assets = path.dirname(process.argv[2]);
    const coreCss = fs.readFileSync(path.join(assets, "homecare.css"), "utf8");
    const css = fs.readFileSync(path.join(assets, "pharmacy_prescription.css"), "utf8");
    assert.doesNotMatch(coreCss, /\.rx-mobile-note/, "the phone gate is not in core CSS");
    assert.match(css, /\.rx-mobile-note \{ display: none; \}/, "the explanation is hidden by default");
    const block = css.match(/@media \(max-width: 699px\) \{\s*\.rx-create-entry[\s\S]*?\}\s*\}/)?.[0] || "";
    assert.match(block, /\.rx-create-entry \{ display: none; \}/, "phones hide the create entries");
    assert.match(block, /\.rx-mobile-note \{ display: block; \}/, "phones show the explanation");
  } finally {h.restore();}
}

async function checkRxPatientCaution() {
  // #1122, on the v4 workspace (3.1, the safety band): the patient's own caution note is on the same screen as every
  // line, its one-pack, mixing and comment — in the read view of a prescription and above the table being entered.
  if (vm.runInContext("typeof rxEntry", sandbox) !== "function") return;
  const h = rxWorkspaceHarness();
  const classes = node => String(node?.className || "").split(" ");
  try {
    h.model.patientIdentity = {patient_id: 1, name: "合成 花子", caution_note: "合成の注意　鍵は玄関の横"};
    const rx = rxPreviousRecord();
    const entry = h.run("rxEntry")(rx, async () => {});
    entry.open = true;
    entry.ontoggle();
    await find(entry, node => node.tagName === "button" && node.textContent === "内容").onclick();
    await settle();
    const panel = entry.querySelector(".rx-panel");
    const caution = find(panel, node => classes(node).includes("rx-patient-caution"));
    assert.ok(caution, "the patient caution sits in the read panel");
    assert.match(caution.textContent, /患者の注意事項　合成の注意　鍵は玄関の横/);
    assert.match(content(panel), /一包化/);
    assert.match(content(panel), /混合/);
    assert.match(content(panel), /血圧が低いときは連絡/);

    // The workspace: the caution sits in the safety band with the allergies, before the table with its comments.
    const form = h.run("rxForm")(1, rx, () => {});
    await settle();
    const band = find(form, node => classes(node).includes("rx-patient-caution"));
    assert.ok(band, "the workspace shows the patient caution");
    assert.match(band.textContent, /合成の注意　鍵は玄関の横/);
    const context = form.querySelector(".rx-context");
    const order = [...context.children].map(node => classes(node));
    const at = name => order.findIndex(list => list.includes(name));
    assert.ok(at("rx-allergies") >= 0 && at("rx-allergies") < at("rx-patient-caution")
      && at("rx-patient-caution") < at("rx-next"), "allergy and caution precede the action");
    const main = form.querySelector(".rx-main-area");
    assert.ok(main.contains(form.grid.table) && [...form.children].indexOf(context) < [...form.children].indexOf(main),
      "patient safety information precedes the table and stays outside all editing tabs");
    assert.equal(rxRps(form)[0].querySelector(".rx-drug").more.comment.value, "血圧が低いときは連絡",
      "the comment is on the same screen");

    // Without a caution note nothing is invented.
    h.model.patientIdentity = {patient_id: 1, name: "合成 花子"};
    const plain = h.run("rxEntry")(rx, async () => {});
    plain.open = true;
    plain.ontoggle();
    await find(plain, node => node.tagName === "button" && node.textContent === "内容").onclick();
    await settle();
    assert.equal(find(plain.querySelector(".rx-panel"), node => classes(node).includes("rx-patient-caution")), null,
      "no caution block without a note");
    const bare = h.run("rxForm")(1, null, () => {});
    await settle();
    assert.equal(find(bare, node => classes(node).includes("rx-patient-caution")), null, "no caution band without a note");
  } finally {h.restore();}
}

async function checkPatientEditComparison() {
  const run = code => vm.runInContext(code, sandbox);

  const original = {fetch: sandbox.fetch, api: sandbox.api, reviewAction: sandbox.reviewAction, bindEditorDraft: sandbox.bindEditorDraft};
  const bindings = [];
  const before = {...Object.fromEntries(run("PATIENT_FORM").map(([key]) => [key, ""])), name: "合成 患者", patient_id: 1,
    version: 3, preferred_contact: "patient", phone: "000-001", status: "active", birth_date: null, caution_note: "変更前"};
  const saved = {...before, version: 4, phone: "000-002", address: "試験町", preferred_contact: "other", contact_phone: "000-005",
    caution_note: "保存済みの注意事項"};
  const writes = [], urls = [], refreshed = [], reads = [], reviews = [];
  const home = run("hc"), clock = run("Date"), now = clock.now;
  const {scope, scopeResolved, enabled, actor, csrf, navLoaded, navCounts} = home;
  assert.equal(run("pendingBadges"), null);
  let read = saved, proceed = false, invalidSelection;
  try {
    clock.now = () => Date.UTC(2026, 11, 17, 16);
    Object.assign(home, {scope: "all", scopeResolved: null, enabled: true, actor: 1, csrf: "synthetic",
      navLoaded: true, navCounts: {today: 0, visits: 0}});
    sandbox.bindEditorDraft = (form, identity, allowed) => {
      bindings.push([Object.fromEntries(identity[3]).version, form.querySelector('[name="phone"]').value]);
      return original.bindEditorDraft(form, identity, allowed);
    };
    sandbox.fetch = async (url, init) => {
      urls.push(url);
      const body = JSON.parse(init.body);
      writes.push(body);
      if (body.expected_version !== 4) return reply({error: "version_conflict"}, false, 409);
      return reply({record: {...saved, ...body.values, phone: body.values.phone.trim(), version: 5}});
    };
    sandbox.api = async (path, params) => {
      reads.push([path, structuredClone(params)]);
      if (path === "hc/patient") return {patient: read};
      if (path === "followups") return {counts: {task: 2}};
      if (path === "hc/days") return {days: [{planned: 3, done: 1}]};
      throw new Error(`unexpected ${path}`);
    };
    sandbox.reviewAction = async options => {
      const review = {};
      reviews.push(review);
      review.patient = options.fields[0][1];
      const radios = options.controls[0].querySelectorAll("input");
      review.count = radios.length;
      review.unselected = radios.every(item => item.required && !item.checked);
      if (!proceed) return null;
      for (const radio of radios) radio.validity = {valid: false};
      invalidSelection = options.collect();
      for (const radio of radios) {
        radio.validity.valid = true;
        radio.checked = radio.value === (radio.name === "compare-phone" ? "saved" : "draft");
      }
      return options.collect();
    };
    const form = run("recordForm")("patient", run("PATIENT_FORM"), before, record => refreshed.push(record),
      {groups: run("PATIENT_GROUPS"), compare: run("compareBasicInfo")});
    const input = key => form.querySelector(`[name="${key}"]`);
    const type = (key, value) => {input(key).value = value; form.listeners.input({target: input(key)});};
    const save = () => form.onsubmit({preventDefault() {}});
    const compare = () => button(form, "最新の記録と比べる").onclick();
    type("phone", "000-003"); type("contact_note", "この端末の入力"); type("caution_note", "");
    await save(); await save();
    assert.equal(writes.length, 1);
    assert.deepEqual(urls, ["api/hc/patient.update"]);
    assert.deepEqual(reads, [], "a conflict alone does not load the record or refresh counts");
    assert.equal(writes[0].expected_version, 3);
    for (read of [null, {...saved, patient_id: 2}, {...saved, version: 2}, {...saved, phone: null}]) {
      await compare();
      assert.match(content(form), /最新の記録を確認できません/);
      assert.equal(input("phone").value, "000-003");
      assert.ok(form.dataset.unsaved);
    }
    assert.equal(reviews.length, 0);
    read = saved;
    await compare();
    assert.equal(reviews.length, 1); assert.equal(refreshed.length, 0);
    assert.equal(input("address").value, "");
    proceed = true;
    await compare();
    assert.equal(reviews.length, 2);
    for (const review of reviews) {
      assert.match(review.patient, /患者ID 1/);
      assert.equal(review.count, 4);
      assert.ok(review.unselected);
    }
    assert.equal(invalidSelection, null);
    assert.equal(refreshed[0].version, 4);
    assert.equal(input("phone").value, "000-002"); assert.equal(input("caution_note").value, "");
    assert.equal(input("address").value, "試験町"); assert.equal(input("contact_note").value, "この端末の入力");
    assert.equal(input("contact_phone")["aria-required"], "true");
    assert.ok(form.dataset.unsaved);
    assert.equal(writes.length, 1, "review never writes");
    const comparisons = Array(6).fill(["hc/patient", {patient: 1}]);
    assert.deepEqual(reads, comparisons);
    type("phone", " 000-004 ");
    await save();
    await run("pendingBadges?.done");
    assert.deepEqual(reads, [...comparisons, ["followups", {badge: "counts"}], ["hc/days", {from: "2026-12-18", view: "badge"}]]);
    assert.deepEqual([home.navCounts.today, home.navCounts.visits], [2, 4]);
    assert.deepEqual(urls, ["api/hc/patient.update", "api/hc/patient.update"]);
    assert.deepEqual(writes.map(row => [row.id, row.expected_version]), [[1, 3], [1, 4]]);
    assert.equal(writes[1].values.caution_note, "");
    assert.equal(refreshed[1].version, 5);
    assert.deepEqual(bindings[0], [3, "000-001"]);
    assert.deepEqual(bindings.at(-1), [5, "000-004"], "rebind the retained form to the saved version and normalized input");
    assert.equal(input("phone").value, "000-004");
    assert.ok(!form.dataset.unsaved);
  } finally {
    clock.now = now;
    Object.assign(home, {scope, scopeResolved, enabled, actor, csrf, navLoaded, navCounts});
    Object.assign(sandbox, original);
    run('renderNavBadges("today"); renderNavBadges("visits")');
  }
}

async function checkHomecareCreateOutcomeUnknown() {
  // A create whose answer is lost may have been stored: saving again could register it twice, so the form waits for a re-read.
  const run = code => vm.runInContext(code, sandbox);
  const previousResident = run("hc.resident"), previousFetch = sandbox.fetch;
  const previousReview = sandbox.reviewAction;
  const model = run("hc"), previousPatient = {patient: model.patient, patientIdentity: model.patientIdentity, scope: model.scope,
    scopeResolved: model.scopeResolved};
  const previousOffice = {enabled: model.enabled, actor: model.actor, csrf: model.csrf, meta: model.meta, staff: model.staff};
  try {
  run('hc.enabled = true; hc.resident = false; hc.actor = 1; hc.csrf = "synthetic"; hc.meta = {write_level: "clinical_confirm", qualifications: {}, roles: {}, visit_kinds: {}, modules: [{name: "pharmacy"}]}; hc.staff = []');
  const forms = [["patient", () => run('recordForm("patient", PATIENT_FORM, null, () => {})'), () => run('recordForm("patient", PATIENT_FORM, {patient_id: 1, version: 1, name: "合成"}, () => {})')]];
  const prescriptionEditor = existing => {
    const patient = {patient_id: 1, name: "合成", version: 2, allergies: {items: [], none: {}}, allergies_digest: "a".repeat(64)};
    Object.assign(model, {patient: 1, patientIdentity: patient, scope: "all", scopeResolved: null});
    const priorApi = sandbox.api;
    sandbox.api = async kind => kind === "hc/patient" ? {patient} : {items: [], previous: []};
    const form = run("rxForm")(1, {...existing, patient_id: 1, issued_on: "2026-12-01", lines: [rxElectronicLine("合成薬剤A")]}, () => {});
    sandbox.api = priorApi;
    return form;
  };
  if (run("typeof rxForm") === "function") forms.push(["prescription", () => prescriptionEditor(null),
    () => prescriptionEditor({prescription_id: 1, version: 1, lines: []})]);
  // Exercise the write transport after a successful validation of this exact prescription.
  const afterPreview = handler => async (url, init) => {
    if (url.endsWith("pharmacy/prescription.preview")) return reply(rxChecked(JSON.parse(init.body)).data);
    return handler(url, init);
  };
  const reviewed = [];
  sandbox.reviewAction = async options => {reviewed.push(options.title); return true;};
  for (const [kind, create, edit] of forms) {
    for (const [mode, make] of [["create", create], ["update", edit]]) {
      const key = kind === "patient" ? "patient_id" : "prescription_id";
      const bad = [false, [], {}, {ok: false}, {record: {}}, {record: {[key]: 1}}, {record: {[key]: 0, version: 2}},
        {record: {patient_id: 1, [key]: 1, version: 2}, warnings: [null]}];
      if (mode === "update") bad.push({record: {patient_id: 1, [key]: 2, version: 2}}, {record: {patient_id: 1, [key]: 1, version: 1}});
      if (kind === "prescription") bad.push({record: {patient_id: 2, prescription_id: 1, version: 2}});
      if (kind === "patient") bad.push({record: {patient_id: 1, version: 2, name: "基本情報不足"}});
      for (const [index, lost] of [...lostAnswers(), ...bad.map(data => async () => reply(data))].entries()) {
        const form = make(), save = form.querySelectorAll("button").find(node => (node.className || "").includes("button-primary"));
        if (kind === "prescription") await settle();
        sandbox.fetch = afterPreview(lost);
        await form.onsubmit({preventDefault() {}});
        const message = content(form), label = `${kind} ${mode} answer ${index}`;
        assert.match(message, /確認できませんでした/, label);
        assert.doesNotMatch(message, /Failed to fetch/, label);
        assert.equal(save.disabled, mode === "create", `${label}: only an update is safe to send again`);
        // A malformed update must keep the original ID and version. A second submit can never be a create.
        const requests = [];
        sandbox.fetch = afterPreview(async (url, init) => {requests.push([url, JSON.parse(init.body)]); return reply({error: "version_conflict"}, false, 409);});
        await form.onsubmit({preventDefault() {}});
        assert.equal(requests.length, mode === "create" ? 0 : 1, label);
        if (requests.length) {
          const [[url, body]] = requests;
          assert.ok(url.endsWith(`${kind}.update`), label);
          assert.deepEqual([body.id, body.expected_version], [1, 1], label);
        }
      }
      // A 5xx the server answered with a code is definite: nothing was stored, so 登録 comes back.
      const form = make(), save = form.querySelectorAll("button").find(node => (node.className || "").includes("button-primary"));
      if (kind === "prescription") await settle();
      sandbox.fetch = afterPreview(async () => reply({error: "not_found"}, false, 503));
      await form.onsubmit({preventDefault() {}});
      assert.match(content(form), /記録が見つかりません/, `${kind} ${mode}`);
      assert.equal(save.disabled, false, `${kind} ${mode}`);
      if (kind === "patient" && mode === "create") {
        // An access-log refusal of a create is handled as cautiously as a lost answer.
        const logged = make(), button = logged.querySelectorAll("button").find(node => node.textContent === "登録");
        sandbox.fetch = async () => reply({error: "access_log_unavailable"}, false, 503);
        await logged.onsubmit({preventDefault() {}});
        assert.match(content(logged), /登録できたか確認できませんでした/);
        assert.equal(button.disabled, true, "a create that may be stored is not offered again");
      }
    }
  }
  Object.assign(model, previousPatient);
  // With a request key the server stores a create once per key, so the same request can be resent as is.
  {
    const keys = ["synthetic-request-key-0001", "synthetic-request-key-0002"], sent = [], previousCrypto = sandbox.crypto;
    sandbox.crypto = {randomUUID: () => keys.shift()};
    run('hc.meta.request_key_ops = ["patient.create"]');
    const form = run('recordForm("patient", PATIENT_FORM, null, () => {})');
    form.querySelector('[name="name"]').value = "合成 花子";
    const save = form.querySelectorAll("button").find(node => node.textContent === "登録");
    const nameInput = form.querySelector('[name="name"]'), field = form.children.find(node => node.contains(nameInput));
    const capture = answer => async (url, init) => {sent.push([url, JSON.parse(init.body)]); return answer();};
    sandbox.fetch = capture(async () => {throw new TypeError("Failed to fetch");});
    await form.onsubmit({preventDefault() {}});
    assert.match(content(form), /登録できたか確認できませんでした。入力は残しています。通信が戻ったら「もう一度送信」を押してください。/);
    assert.equal(save.disabled, false);
    assert.equal(save.textContent, "もう一度送信");
    assert.equal(field.inert, true, "the sent values stay as they were sent");
    // Another lost answer and a stale screen keep the same key and body.
    sandbox.fetch = capture(async () => {throw new TypeError("Failed to fetch");});
    await form.onsubmit({preventDefault() {}});
    sandbox.fetch = capture(async () => ({...reply({error: "screen_changed"}, false, 403), headers: {get: () => null}}));
    await form.onsubmit({preventDefault() {}});
    assert.equal(save.textContent, "もう一度送信");
    assert.equal(sent.length, 3);
    assert.ok(sent.every(([url]) => url.endsWith("patient.create")));
    assert.equal(sent[0][1].request_key, "synthetic-request-key-0001");
    assert.deepEqual(sent[1][1], sent[0][1]);
    assert.deepEqual(sent[2][1], sent[0][1]);
    // An operator change does not resend under someone else's name.
    run("hc.actor = 2");
    await form.onsubmit({preventDefault() {}});
    assert.equal(sent.length, 3);
    assert.match(content(form), /操作者が変わったため、送り直していません/);
    run("hc.actor = 1");
    // A refusal that does not come from the create itself says nothing about the earlier attempt: storage, the
    // session, a gate's 400, or a key already taken by a stored create. The same key and body stay for the next try.
    const forbidden = {...reply({error: "login_not_allowed"}, false, 403), headers: {get: () => null}};
    for (const answer of [reply({error: "storage_unavailable"}, false, 503), forbidden, reply({error: "bad_request"}, false, 400),
                          reply({error: "invalid_fields", fields: ["request_key"]}, false, 400)]) {
      sandbox.fetch = capture(async () => answer);
      await form.onsubmit({preventDefault() {}});
      assert.equal(save.textContent, "もう一度送信", `${answer.status}`);
      assert.equal(field.inert, true, `${answer.status}`);
      assert.match(content(form), /前に送った登録はまだ確かめられていません/, `${answer.status}`);
    }
    assert.equal(sent.length, 7);
    assert.ok(sent.every(([, body]) => JSON.stringify(body) === JSON.stringify(sent[0][1])));
    // A refusal from the create itself stored nothing: the form opens again and the next try gets a new key.
    sandbox.fetch = capture(async () => reply({error: "invalid_fields", fields: ["name"], request_key_unused: true}, false, 400));
    await form.onsubmit({preventDefault() {}});
    assert.equal(save.textContent, "登録");
    assert.equal(field.inert, false);
    const record = {patient_id: 5, version: 1, ...run("formValues")(form, run("PATIENT_FORM")), status: "active", preferred_contact: "patient"};
    sandbox.fetch = capture(async () => reply({record}));
    await form.onsubmit({preventDefault() {}});
    assert.equal(sent.at(-1)[1].request_key, "synthetic-request-key-0002");
    assert.equal(save.textContent, "保存");
    // A first try refused for its access record keeps its key like a lost answer.
    keys.push("synthetic-request-key-0003");
    const again = run('recordForm("patient", PATIENT_FORM, null, () => {})');
    again.querySelector('[name="name"]').value = "合成 次郎";
    const retry = again.querySelectorAll("button").find(node => node.textContent === "登録");
    sandbox.fetch = capture(async () => reply({error: "access_log_unavailable"}, false, 503));
    await again.onsubmit({preventDefault() {}});
    assert.equal(retry.textContent, "もう一度送信");
    assert.equal(retry.disabled, false);
    sandbox.fetch = capture(async () => reply({record: {...record, patient_id: 6, name: "合成 次郎"}}));
    await again.onsubmit({preventDefault() {}});
    assert.equal(sent.at(-1)[1].request_key, "synthetic-request-key-0003");
    assert.deepEqual(sent.at(-1)[1], sent.at(-2)[1]);
    // The server keeps a create's answer for a day; well before that the form stops resending and asks for a re-read.
    keys.push("synthetic-request-key-0004");
    const late = run('recordForm("patient", PATIENT_FORM, null, () => {})');
    late.querySelector('[name="name"]').value = "合成 三郎";
    const lateSave = late.querySelectorAll("button").find(node => node.textContent === "登録");
    const realNow = run("Date.now");
    try {
      run("Date.now = () => 1_000_000_000_000");
      sandbox.fetch = capture(async () => {throw new TypeError("Failed to fetch");});
      await late.onsubmit({preventDefault() {}});
      assert.equal(lateSave.textContent, "もう一度送信");
      const before = sent.length;
      run("Date.now = () => 1_000_000_000_000 + 21 * 60 * 60 * 1000");
      await late.onsubmit({preventDefault() {}});
      assert.equal(sent.length, before, "no resend once the server may have forgotten the key");
      assert.equal(lateSave.disabled, true);
      assert.match(content(late), /最初の送信から時間がたったため、送り直していません/);
    } finally {sandbox.__realNow = realNow; run("Date.now = __realNow; delete globalThis.__realNow");}
    run("delete hc.meta.request_key_ops");
    sandbox.crypto = previousCrypto;
  }
  sandbox.reviewAction = previousReview;
  if (run("typeof rxForm") === "function") {
    assert.ok(reviewed.includes("処方の登録を確認") && reviewed.includes("処方の変更を確認"));
    const form = prescriptionEditor(null);
    form.querySelector('[name="drug_name"]').value = "";
    form.querySelector('[name="started_on"]').value = "2026-11-03";
    form.querySelector('[name="ended_on"]').value = "2026-11-01";
    assert.match(run("rxProblems")(form).map(item => item.text).join(" "), /薬剤名.*終了日/);
  }
  } finally {
    Object.assign(model, previousPatient, previousOffice);
    sandbox.reviewAction = previousReview;
    sandbox.fetch = previousFetch;
    run(`hc.resident = ${Boolean(previousResident)}`);
  }
}

// The pharmacy's controls follow the server's state tables; without tables (an older server) they stay as they were.
async function checkPharmacyStateControls() {
  const h = rxWorkspaceHarness({pharmacist: true}), meta = h.model.meta;
  const rx = rxPreviousRecord(), voided = {...rx, voided_at: 123, void_kind: "entry_error", voided_by: 1, void_note: ""};
  const plan = {plan_id: 3, version: 2, patient_id: 1, status: "draft", management: "合成の管理方法", updated_at: 1796000000,
    confirmed_by: null, confirmed_at: null};
  const record = {record_id: 2, patient_id: 1, visit_id: 7, visit_version: 4, version: 1, status: "draft", patient_specific: "合成の記録"};
  const report = {report_id: 3, record_id: 4, patient_id: 1, version: 2, status: "draft", provided_on: "", recipient_kind: "physician",
    recipient: "合成宛先", created_at: 1793664600};
  const doc = {...report, fields: [["患者", "合成 花子"]], watermark: "下書き", source_version: 3, digest: "a"};
  const opened = entry => {document.body.append(entry); entry.open = true; entry.ontoggle(); return entry;};
  const offered = async () => {
    const plans = Object.fromEntries(["draft", "confirmed", "ended"].map(status =>
      [status, opened(h.run("planEntry")({...plan, status}, false, {}, () => {}))]));
    const entries = [opened(h.run("rxEntry")(rx, () => {})), opened(h.run("rxEntry")(voided, () => {})), ...Object.values(plans)];
    await settle();
    const found = {
      void: button(entries[0], "取り消す"), voidAgain: button(entries[1], "取り消す"), restore: button(entries[1], "取消しを戻す"),
      planConfirm: button(plans.draft, "計画を確定する"), revise: button(plans.confirmed, "見直す"), reviseEnded: button(plans.ended, "見直す"),
      recordConfirm: button(h.run("pharmacyConfirmation")(record, () => {}), "記録を確定する"),
      reportConfirm: button(h.run("reportDetails")(report, {kinds: {physician: "医師"}, methods: {}}, doc, () => {}), "報告を確定する"),
    };
    for (const entry of entries) entry.remove();
    return Object.keys(found).filter(name => found[name]);
  };
  const usual = ["void", "restore", "planConfirm", "revise", "recordConfirm", "reportConfirm"];
  try {
    assert.deepEqual((await offered()).filter(name => name !== "reviseEnded"), usual);
    const once = {draft: ["confirmed"], confirmed: []};
    meta.transitions = {"pharmacy.prescription": {effective: ["voided"], voided: ["effective"]}, "pharmacy.visit_record": once,
      "pharmacy.report": once, "pharmacy.care_plan": {draft: ["confirmed"], confirmed: ["draft"], ended: []}};
    assert.deepEqual(await offered(), usual, "an ended plan is not offered for revision");
    const none = {draft: [], confirmed: [], ended: []};
    meta.transitions = {"pharmacy.prescription": {effective: [], voided: ["effective"]}, "pharmacy.visit_record": none,
      "pharmacy.report": none, "pharmacy.care_plan": none};
    assert.deepEqual(await offered(), ["restore"]);
    meta.transitions["pharmacy.prescription"] = {effective: ["voided"], voided: []};
    assert.deepEqual(await offered(), ["void"]);
    meta.code_labels = {"pharmacy.prescription.void_kind": {entry_error: "合成の理由"}};
    assert.match(content(h.run("rxVoidForm")(rx, () => {})), /合成の理由/);
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

async function checkContactDeliveryReviewedVersion() {
  const h = rxWorkspaceHarness(), realNow = h.run("Date.now");
  try {
    h.run("Date.now = () => Date.UTC(2026, 6, 9, 15, 5)"); // 日本時間の7月10日 0:05
    const doc = {doc_kind: "pharmacy.emergency_contact_doc", status: "redelivery_candidate", level: "confirm",
      label: "合成の渡し直し候補", current_version: 2, delivered_version: 1};
    const read = async kind => kind.endsWith("/enrollment")
      ? {record: {patient_id: 1, status: "active"}, contact_document: doc} : {record: null, items: [], more: false};
    h.writes["delivered-document.record"] = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 1}}});
    const screens = [
      ["新しい版の渡し直しを記録", () => h.run("contactDocumentSection")(1, doc, () => {})],
      ["連絡先文書の渡し直しを記録", () => h.run("planContactDeliveryStatus")(1, doc, () => {})],
      ["連絡先文書の渡し直しを記録", () => h.run("coopPatientSection")(1, () => true, read)],
    ];
    for (const [label, open] of screens) {
      ++h.run("hc").view;  // 別の画面として開き直す。
      const version = doc.current_version, section = open();
      document.body.append(section);
      await section.registerReady;
      h.review(({fields, collect}) => {
        assert.equal(fields.find(([key]) => key === "記録される版")[1], `第${version}版`);
        doc.current_version++;  // 確認中に連絡先が変わっても、表示した版で交付を記録する。
        return collect ? collect() : true;
      });
      await button(section, label).onclick();
      await settle();
      section.remove();
      assert.equal(h.posts.length, 1);
      const [path, {values}] = h.posts.pop();
      assert.equal(path, "api/hc/delivered-document.record");
      assert.equal(values.patient_id, 1);
      assert.equal(values.doc_kind, doc.doc_kind);
      assert.equal(values.template_version, version);
      assert.equal(values.delivered_on, "2026-07-10");
    }
    Object.assign(doc, {current_version: 0, status: "version_unknown", delivered_version: 4, delivered_on: "2026-07-09",
      recipient: "合成の受取人", label: "連絡先の版を確認できません。事業所設定で版番号を確認してください。"});
    const reviewed = h.reviews.length;
    for (const [, open] of screens) {
      ++h.run("hc").view;
      const section = open();
      document.body.append(section);
      await section.registerReady;
      const record = button(section, "連絡先文書の交付を記録");
      assert.equal(record.disabled, true);
      assert.match(content(section), /版を確認できません/);
      assert.doesNotMatch(content(section), /第1版|合成の受取人/);
      if (section.classList.contains("contact-doc-section")) {
        assert.match(content(section), /交付時の版[\s\S]*第4版/);
        assert.equal(section.querySelector("details"), null);
      }
      await record.onclick();
      section.remove();
    }
    assert.equal(h.reviews.length, reviewed);
    assert.equal(h.posts.length, 0);
  } finally {sandbox.__realNow = realNow; h.run("Date.now = __realNow; delete globalThis.__realNow"); h.restore();}
}

async function checkContactDraftVersion() {
  const h = rxWorkspaceHarness(), show = h.run("contactDocumentSection");
  const doc = {doc_kind: "pharmacy.emergency_contact_doc", current_version: 3, label: "合成の文書"};
  const label = "連絡先文書の交付を記録";
  try {
    h.writes["delivered-document.record"] = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 1}}});
    const missing = show(1, {...doc, current_version: undefined}, () => {});
    assert.equal(button(missing, label).disabled, true);
    assert.match(content(missing), /連絡先の版を確認できません/);
    for (const version of [4, undefined, "3", null, 3]) {
      let resolve, refreshed = 0;
      h.answers["hc/pharmacy/contact-document-draft"] = () => new Promise(done => {resolve = done;});
      const section = show(1, doc, () => {refreshed++;});
      document.body.append(section);
      const details = section.querySelector("details"), record = button(section, label);
      details.open = true;
      const loading = details.ontoggle();
      assert.equal(record.disabled, true);
      await record.onclick();
      assert.equal(h.reviews.length, 0);
      resolve(version === null ? Promise.reject(new Error("合成の取得失敗")) :
        {draft: {doc_kind: doc.doc_kind, template_version: version, office_name: "合成事業所"}});
      await loading;
      if (version === 3) {
        assert.match(content(details), /下書きの版[\s\S]*第3版[\s\S]*合成事業所/);
        assert.equal(record.disabled, false);
        await record.onclick();
        assert.equal(h.posts[0][1].values.template_version, 3);
      } else {
        if (version === 4) assert.match(content(details), /下書きの版[\s\S]*第4版/);
        assert.doesNotMatch(content(details), /合成事業所/);
        details.open = false;
        await details.ontoggle();
        assert.equal(record.disabled, true);
        await record.onclick();
        assert.equal(h.posts.length, 0);
        button(section, "画面を更新する").onclick();
        assert.equal(refreshed, 1);
      }
      section.remove();
    }
  } finally {h.restore();}
}

async function checkPharmacyRulesDom() {
  const run = code => vm.runInContext(code, sandbox);
  const savedApi = sandbox.api, savedFetch = sandbox.fetch, savedReview = sandbox.reviewAction;
  const savedActor = run("hc.actor"), savedCsrf = run("hc.csrf"), savedKinds = run("hc.meta.visit_kinds");
  const posts = [];
  sandbox.reviewAction = async review => {
    const day = review.controls.map(c => c.querySelector?.('[name="delivered_on"]')).find(Boolean);
    if (day) day.value = "2026-07-10";
    const consent = review.controls.map(c => c.querySelector?.('[name="consent_on"]')).find(Boolean);
    if (consent) consent.value = "2026-07-08";
    const zaisokan = review.controls.map(c => c.querySelector?.('[name="zaisokan_confirmed_on"]')).find(Boolean);
    if (zaisokan) zaisokan.value = "2026-07-09";
    return review.collect ? review.collect() : true;
  };
  sandbox.fetch = async (path, init) => {
    posts.push([path, JSON.parse(init.body)]);
    return reply({record: {delivery_id: 1, confirmation_id: 1, version: 1}});
  };
  sandbox.api = async (kind, params) => {
    if (kind === "hc/pharmacy/requirements") {
      return {requirements: {
        patient_id: 1, month: "2026-07", monthly_count: 1,
        monthly_kinds: ["pharmacy.home_visit", "pharmacy.physician_joint"],
        per_kind: {"pharmacy.physician_joint": 1},
        has_count_exception: false,
        filing: {filed: true, filed_on: "2026-01-01", destination: "合成厚生局", needs_review: false},
        building_candidates: [], office_coordinates_configured: true, distance_km: 2.1, distance_status: "within",
        contact_document: {
          doc_kind: "pharmacy.emergency_contact_doc", status: "redelivery_candidate", level: "confirm",
          label: "連絡先などの設定が変わっています。新しい版（第2版）の渡し直し候補です（前回の記録: 2026-06-01・第1版）",
          current_version: 2, delivered_on: "2026-06-01", delivered_version: 1,
          method: "hand", method_label: "手渡し", recipient: "本人",
          methods: {hand: "手渡し", bag: "薬袋に記載", mail: "郵送", other: "その他"},
        },
        joint_multi_checks: [{
          check_kind: "physician_joint", visit_id: 42, visit_date: "2026-07-10",
          visit_kind: "pharmacy.physician_joint", visit_status: "done", staff_name: "合成 薬剤師",
          previous_joint_date: "2026-03-01", within_6_months: true, same_day_incompatible_kinds: [],
          building: {confirmed_same_building_count: 1, unconfirmed_candidate_count: 0},
          external_visits_on_day: [{external_id: 5, kind: "house_call"}],
          confirmation: null,
          findings: [
            {code: "joint_within_6_months", level: "confirm", label: "6か月以内に同時訪問の記録があります（前回: 2026-03-01）。6月に1回の条件を確認してください"},
            {code: "joint_consent_missing", level: "confirm", label: "患者・家族の同意の確認の記録が見つかりません"},
          ],
        }],
        physician_visit_sources: {external_visit: "他事業所の訪問（往診予定）", mcs_post: "MCS の投稿", manual: "手入力"},
        items: [],
      }};
    }
    if (kind === "hc/pharmacy/facility-standards") {
      assert.equal(params.layout, "separate");
      assert.equal(params.end, "2027-03-31");
      const group = {group: "homecare_system_2", label: "在宅薬学総合体制加算2", reference_status: "verified",
        since: "2026-06-01", source: "令和8年 保医発0305第8号 第95"};
      const rule = {unit: "回", threshold_operator: ">=", reference_period: "届出時は直近1年間。", note: "オンラインを除きます。"};
      return {standards: {
        period: {start: "2026-04-01", end: "2027-03-31"},
        note: "レセコンの算定回数や制度上の対象を確認できないため、基準との差は出していません。",
        ledger_rows: [{label: "実施した訪問・オンライン指導", counted: 12, unit: "件"},
          {label: "出欠未定の会議", counted: 0, unit: "件"}, {label: "提供済みの訪問報告書", counted: null, unit: "通"}],
        groups: [
          {group: "homecare_system_1", label: "在宅薬学総合体制加算1", reference_status: "verified",
            since: group.since, source: group.source, items: [{...rule, label: "訪問指導等の算定回数", threshold: 48, difference: -36}]},
          {...group, items: [
            // 旧応答の割合は境界の前後でも丸めて比較に使わない。
            {...rule, label: "訪問指導等（ア）", threshold: 240, min_ratio_percent: 20, ratio_operator: ">", ratio_percent: 19.99},
            {...rule, label: "訪問指導等（イ）", threshold: 480, min_ratio_percent: 10, ratio_operator: ">", ratio_percent: 10.01},
            {...rule, label: "麻薬管理指導等の加算", threshold: 10, status: "not_recorded"},
          ]},
          {label: "地域連携薬局", reference_status: "not_effective", planned_effective_on: "2027-05-20",
            source: "医薬発0630第1号", items: [{...rule, label: "報告・連絡", threshold: 60}]},
        ],
      }};
    }
    return {};
  };
  try {
    run('hc.actor = 1; hc.csrf = "synthetic"; hc.meta.visit_kinds = {"pharmacy.home_visit": "定期の訪問", "pharmacy.physician_joint": "訪問診療同行（医師と同時の訪問）"}');
    const reqPart = run("pharmacyRequirements(1, () => true)");
    document.body.append(reqPart.node);
    await settle();
    const reqText = content(reqPart.node);
    assert.match(reqText, /連絡先と緊急時の注意事項の文書[\s\S]*新しい版（第2版）の渡し直し候補です/);
    assert.match(reqText, /医師との同時訪問・複数名での訪問の確認[\s\S]*6か月以内に同時訪問の記録があります/);
    await button(reqPart.node, "新しい版の渡し直しを記録").onclick();
    await settle();
    await button(reqPart.node, "確認を記録").onclick();
    await settle();
    assert.equal(posts[0][0], "api/hc/delivered-document.record");
    assert.equal(posts[0][1].values.doc_kind, "pharmacy.emergency_contact_doc");
    assert.equal(posts[1][0], "api/hc/pharmacy/joint-multi.confirm");
    assert.equal(posts[1][1].visit_id, 42);
    assert.equal(posts[1][1].values.consent_on, "2026-07-08");
    reqPart.node.remove();

    const statsCard = run('facilityStandardsCard("2027-03-31")');
    document.body.append(statsCard);
    await settle();
    const statsText = content(statsCard);
    assert.match(statsText, /体制基準に関わる年間実績（目安）/);
    assert.match(statsText, /レセコンの算定回数[\s\S]*基準との差は出していません/);
    assert.match(statsText, /台帳から数えた件数[\s\S]*12件[\s\S]*0件[\s\S]*台帳に記録がありません/);
    assert.match(statsText, /2026-06-01適用[\s\S]*第95[\s\S]*48回以上[\s\S]*届出時は直近1年間/);
    assert.match(statsText, /240回以上 かつ 20%超[\s\S]*480回以上 かつ 10%超/);
    assert.match(statsText, /麻薬管理指導等の加算は台帳に記録がありません/);
    assert.match(statsText, /2027-05-20施行[\s\S]*施行前/);
    assert.doesNotMatch(statsText, /%以上|19\.99%|10\.01%|-36回|60回以上|null|undefined/);
    const unknown = run('facilityReference({label: "過去年", reference_status: "unverified", items: []})');
    assert.match(unknown.map(node => content(node)).join(""), /この期間の基準は未確認/);
    // 使用中の基準日より前の応答は、後から届いても表示に戻さない。
    let release;
    sandbox.api = () => new Promise(resolve => {release = resolve;});
    const reload = button(statsCard, "12か月を集計");
    const pending = reload.onclick();
    sandbox.api = async () => ({standards: {period: {start: "2024-06-01", end: "2025-05-31"},
      note: "新たに選んだ期間", ledger_rows: [], groups: []}});
    await reload.onclick();
    release({});
    await pending;
    assert.match(content(statsCard), /新たに選んだ期間/);
    statsCard.remove();
  } finally {
    sandbox.api = savedApi; sandbox.fetch = savedFetch; sandbox.reviewAction = savedReview;
    run(`hc.actor = ${JSON.stringify(savedActor)}; hc.csrf = ${JSON.stringify(savedCsrf)}; hc.meta.visit_kinds = ${JSON.stringify(savedKinds)}`);
  }
}

async function checkContactDocumentSync() {
  const h = rxWorkspaceHarness(), host = document.createElement("div");
  const openDoc = {patient_id: 1, doc_kind: "pharmacy.emergency_contact_doc", status: "before_first_visit",
    label: "初回の訪問で渡します", level: "note", current_version: 1};
  const postal = {...openDoc, source: "delivered_documents", status: "delivered", delivered_on: "2026-07-10",
    delivered_version: 1, delivery_id: 5, method_label: "郵送", label: "交付記録あり（2026-07-10・第1版）"};
  let doc = openDoc, response, releaseDraft, monthWait;
  const reads = [], current = () => true, title = "連絡先文書の交付を記録";
  const read = async (key, params) => {
    reads.push(key);
    if (key === "hc/pharmacy/cooperation/enrollment") {
      assert.equal(params.patient, 1);
      if (response) return response();
      return {record: null, contact_document: doc};
    }
    if (key === "hc/pharmacy/contact-document-draft") {
      const draft = {template_version: doc.current_version, office_name: "合成の旧連絡先"};
      return new Promise(done => {releaseDraft = () => done({draft});});
    }
    if (key === "hc/delivered-documents") return {patient_id: 1, items: [], kinds: {[doc.doc_kind]: {}},
      summary: {[doc.doc_kind]: {current_version: doc.current_version, latest: null}}};
    if (key === "hc/pharmacy/care-plans") return {plans: [], contact_document: doc};
    if (key === "hc/pharmacy/requirements") {
      const contact_document = doc;
      if (monthWait) await monthWait;
      return {requirements: {patient_id: 1, month: params.month,
        monthly_count: 0, per_kind: {}, filing: {}, items: [], building_candidates: [], contact_document}};
    }
    return {patient_id: 1, items: [], record: null};
  };
  async function mount(initial = openDoc) {
    response = null;
    doc = initial;
    const coop = h.run("coopPatientSection")(1, current, read);
    const plan = h.run("pharmacyPlans")(1, current, read);
    const req = h.run("pharmacyRequirements")(1, current, read).node;
    const sheet = h.run("previsitDetails")(1, current, {contact_document: doc});
    host.replaceChildren(coop, plan, req, sheet);
    await Promise.all([coop.registerReady, plan.registerReady]);
    await settle();
    const draft = document.createElement("textarea");
    draft.value = "合成 計画編集中";
    plan.append(draft);
    draft.setSelectionRange(2, 4);
    reads.length = h.posts.length = 0;
    return {entries: [coop, plan, req], sheet, draft};
  }
  try {
    sandbox.api = read;
    document.body.append(host);
    h.review(({collect}) => collect ? collect() : true);
    h.writes["delivered-document.record"] = () => {
      doc = postal;
      return {ok: true, data: {record: postal}};
    };
    for (const source of [0, 1, 2]) {
      const {entries, sheet, draft} = await mount();
      const old = entries.map(e => button(e, title));
      assert.match(content(sheet), /初回の訪問/);
      await Promise.all([old[source].onclick(), old[source].onclick()]);
      await settle();
      assert.doesNotMatch(content(sheet), /初回の訪問/);
      for (const entry of entries) {
        assert.match(content(entry), /交付記録あり/);
        assert.doesNotMatch(content(entry), /初回の訪問/);
      }
      assert.deepEqual(reads, ["hc/pharmacy/cooperation/enrollment"]);
      assert.deepEqual([draft.isConnected, draft.value, draft.selectionStart, draft.selectionEnd], [true, "合成 計画編集中", 2, 4]);
      await old[(source + 1) % 3].onclick();
      assert.equal(h.posts.length, 1);
    }
    const missing = version => ({...openDoc, current_version: version, status: "missing", label: `第${version}版は未交付`});
    for (const source of [0, 1, 2]) {
      const {entries, sheet, draft} = await mount(missing(2));
      const old = entries.map(entry => button(entry, title)), before = h.reviews.length;
      const preview = entries[2].querySelector(".contact-doc-section").querySelector("details");
      // The fake DOM otherwise keeps a removed disclosure connected after its slot is replaced.
      Object.defineProperty(preview, "isConnected", {get: () => host.querySelectorAll("details").includes(preview)});
      preview.open = true;
      const pending = preview.ontoggle();
      doc = missing(3);
      const history = entries[source].querySelector(".contact-doc-history");
      history.open = true;
      await history.ontoggle();
      assert.match(content(history), /第2版から第3版/);
      assert.match(content(sheet), /要再確認/);
      assert.ok(old.every(node => node.disabled), "履歴を読んだ時点で3入口とも旧版を止める");
      releaseDraft();
      await pending;
      for (const node of old) await node.onclick();
      assert.ok(entries.every(entry => !button(entry, title) || button(entry, title).disabled));
      assert.doesNotMatch(content(host), /合成の旧連絡先/);
      assert.deepEqual([h.reviews.length - before, h.posts.length], [0, 0], "遅い下書きで旧版の確認を再開しない");
      reads.length = 0;
      await button(sheet, "交付状況を再確認").onclick();
      await settle();
      for (const entry of [...entries, sheet]) assert.match(content(entry), /第3版は未交付/);
      assert.ok(entries.every(entry => button(entry, title) && !button(entry, title).disabled));
      assert.equal(reads.filter(key => key === "hc/pharmacy/cooperation/enrollment").length, 1);
      assert.equal(draft.value, "合成 計画編集中");
    }
    // The month request has already removed its old slot when a sibling finds the new edition.
    h.run("hcTurn")();
    const {entries: [, plan, requirements]} = await mount(missing(2));
    let releaseMonth;
    monthWait = new Promise(done => {releaseMonth = done;});
    requirements.querySelector("input").value = "2026-02";
    const month = requirements.querySelector("form").onsubmit({preventDefault() {}});
    assert.equal(requirements.querySelector(".contact-doc-slot"), null);
    doc = missing(3);
    const history = plan.querySelector(".contact-doc-history");
    history.open = true;
    await history.ontoggle();
    assert.match(content(history), /第2版から第3版/);
    releaseMonth();
    await month;
    monthWait = null;
    await settle();
    assert.match(content(requirements), /2026-02/);
    const late = button(requirements, title);
    if (late) await late.onclick();
    assert.deepEqual(h.posts, []);
    assert.match(content(requirements), /要再確認/);
    assert.match(content(plan), /第2版から第3版/);
    await button(requirements, "交付状況を再確認").onclick();
    await settle();
    assert.match(content(requirements), /第3版は未交付/);
    assert.equal(button(requirements, title).disabled, false);

    const {entries} = await mount();
    response = () => ({record: null, contact_document: {...postal, patient_id: 2}});
    await button(entries[0], title).onclick();
    for (const entry of entries) {
      assert.match(content(entry), /要再確認/);
      assert.doesNotMatch(content(entry), /交付記録あり|初回の訪問/);
    }
    response = () => ({record: null, contact_document: {...postal, current_version: 2, status: "redelivery_candidate",
      label: "第2版の渡し直し候補"}});
    await button(entries[2], "交付状況を再確認").onclick();
    for (const entry of entries) assert.match(content(entry), /第2版の渡し直し候補/);
    assert.equal(h.posts.length, 1);
    const concurrent = await mount();
    let finish;
    const save = h.writes["delivered-document.record"];
    h.writes["delivered-document.record"] = () => new Promise(r => {finish = () => r(save());});
    const first = button(concurrent.entries[0], title).onclick();
    await settle();
    await button(concurrent.entries[2], title).onclick();
    assert.match(content(concurrent.entries[2]), /交付の記録を確認中/);
    assert.equal(h.posts.length, 1);
    finish();
    await first;
    assert.match(content(concurrent.entries[2]), /郵送/);
    const lost = await mount();
    response = () => {throw new TypeError("Failed to fetch");};
    h.writes["delivered-document.record"] = () => {throw Object.assign(new Error("不明"), {code: "outcome_unknown"});};
    await button(lost.entries[2], title).onclick();
    await settle();
    assert.equal(h.posts.length, 1);
    for (const entry of lost.entries) {
      assert.match(content(entry), /要再確認/);
      assert.equal(button(entry, title), null);
    }
    h.writes["delivered-document.record"] = save;
    // The write may still land. The patient opened again offers no second one before the state has been checked again.
    for (const entry of (await mount()).entries) {
      assert.match(content(entry), /直前の保存が反映されたか、まだ確認できません/);
      assert.equal(button(entry, title), null);
    }
    h.run("contactDocDoubts").clear();
    const next = await mount();
    let resolve;
    response = () => new Promise(r => {resolve = r;});
    const pending = button(next.entries[1], title).onclick();
    await settle();
    h.run("hc").actor++;
    resolve({record: null, contact_document: postal});
    await pending;
    assert.doesNotMatch(content(host), /交付記録あり/);
    assert.equal(h.posts.length, 1);
  } finally {host.remove(); h.restore();}
}

// As in a browser, an entry that was replaced is no longer connected, nor is the control inside it that is saving.
function contactDocConnections(host) {
  for (const name of [".contact-doc-slot", ".record-operations"]) for (const node of host.querySelectorAll(name)) {
    if (!Object.getOwnPropertyDescriptor(node, "isConnected").get) Object.defineProperty(node, "isConnected",
      {get: () => host.isConnected && host.querySelectorAll(name).includes(node), set() {}, configurable: true});
  }
}

// The delivery that was sent last, as the history answers once it is stored.
const contactDocStored = (posts, delivery_id, over = {}) => ({...posts.findLast(([path]) => path.endsWith("delivered-document.record"))[1].values,
  delivery_id, method_label: "手渡し", created_at: 1796000000, state: "active", enabled: true, label: "合成の文書", ...over});

// The four entries share one patient's contact document. After the operator changes, none offers what the earlier
// one read, and a delivery that finishes saving later is shown to the present operator as a fact read again.
async function checkContactDocOperators() {
  const h = rxWorkspaceHarness(), home = h.run("hc"), host = document.createElement("div");
  const kind = "pharmacy.emergency_contact_doc", title = "連絡先文書の交付を記録", ENROLLMENT = "hc/pharmacy/cooperation/enrollment";
  const missing = (version, patient_id = 1) => ({patient_id, doc_kind: kind, status: "missing", level: "confirm", current_version: version,
    label: `合成の第${version}版は未交付`});
  const delivered = {...missing(1), status: "delivered", level: "ok", source: "delivered_documents", delivered_on: "2026-07-10", delivered_version: 1,
    delivery_id: 5, method_label: "手渡し", label: "合成の交付記録あり"};
  const denied = Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"});
  const rows = [{delivery_id: 5, patient_id: 1, doc_kind: kind, template_version: 1, delivered_on: "2026-07-10", method: "hand", method_label: "手渡し",
    created_at: 1796000000, state: "active", enabled: true, label: "合成の文書"}];
  let docs, gate, slow, reads, stored = null;
  const read = async (key, params = {}) => {
    const patient = params.patient ?? params.patient_id, row = docs[patient];
    if (key === ENROLLMENT) {
      reads.push(patient);
      if (gate) await gate;
      if (row instanceof Error) throw row;
      return {record: null, contact_document: row};
    }
    if (key === slow?.key) await slow.until;
    if (key === "hc/pharmacy/care-plans") return {plans: [], contact_document: row};
    if (key === "hc/pharmacy/requirements") return {requirements: {patient_id: 1, month: "2026-07", monthly_count: 0, per_kind: {}, filing: {},
      items: [], building_candidates: [], contact_document: row}};
    if (key === "hc/delivered-documents") return {patient_id: patient, items: stored ? [stored] : rows, kinds: {[kind]: {}}, summary: {[kind]: {current_version: 1, latest: rows[0]}}};
    return {items: [], record: null};
  };
  const slots = () => host.querySelectorAll(".contact-doc-slot"), text = () => slots().map(content);
  const connect = () => contactDocConnections(host);
  const choose = async actor => {
    home.actor = actor;
    for (const control of [...host.querySelectorAll(".actor-restricted")]) control.refreshActor();
    await settle(); connect();
  };
  const hold = () => {let open; gate = new Promise(done => {open = done;}); return async () => {gate = null; open(); await settle(); connect();};};
  const buttons = () => slots().map(slot => button(slot, title)).filter(Boolean);
  let draft;
  const mount = async (row = missing(1)) => {
    home.actor = 1; gate = null; docs = {1: row, 2: missing(7, 2)}; reads = []; h.posts.length = 0;
    const coop = h.run("coopPatientSection")(1, () => true, read), plan = h.run("pharmacyPlans")(1, () => true, read);
    const req = h.run("pharmacyRequirements")(1, () => true, read).node;
    host.replaceChildren(coop, plan, req, h.run("previsitDetails")(1, () => true, {contact_document: row}));
    await Promise.all([coop.registerReady, plan.registerReady]); await settle();
    draft = document.createElement("textarea"); draft.value = "合成 計画編集中"; plan.append(draft);
    connect(); reads.length = 0;
    return {coop, plan, req, old: buttons()};
  };
  const shows = rx => {assert.equal(slots().length, 4); for (const value of text()) assert.match(value, rx);};
  const nothingToRecord = async old => {
    assert.equal(buttons().length, 0);
    for (const value of text()) assert.doesNotMatch(value, /合成の第1版は未交付/);
    const sent = h.posts.length;
    for (const control of old) await control.onclick();
    await settle();
    assert.equal(h.posts.length, sent, "a button drawn for the earlier operator records nothing");
  };
  try {
    sandbox.api = read;
    document.body.append(host);
    h.review(({collect}) => collect ? collect() : true);
    const save = ({values, id}) => ({ok: true, data: {record: {...values, delivery_id: id || 5}}});
    h.writes["delivered-document.record"] = save;

    // 1. Right after the change nothing can be recorded; one read then fills every entry that stayed.
    let view = await mount(), release = hold();
    assert.equal(view.old.length, 3);
    docs[1] = missing(3);
    await choose(2);
    await nothingToRecord(view.old);
    shows(/交付状況を確認しています/);
    await release();
    shows(/合成の第3版は未交付/);
    assert.deepEqual(reads, [1, 1], "the cooperation section's own read and one for the other entries");
    await button(view.plan, title).onclick(); await settle();
    assert.deepEqual(h.posts.map(([, body]) => body.values.template_version), [3]);
    assert.deepEqual([draft.isConnected, draft.value], [true, "合成 計画編集中"]);

    // 2. Changed again before the answer: the first answer is dropped, and the last operator's is shown without a press.
    view = await mount(); release = hold(); docs[1] = missing(2);
    await choose(2);
    docs[1] = missing(4);
    await choose(1);
    await choose(2);
    await nothingToRecord(view.old);
    await release();
    shows(/合成の第4版は未交付/);
    assert.equal(h.posts.length, 0);

    // 3. A failure, a refusal or another patient's answer leaves nothing to record from in any entry.
    for (const wrong of [new Error("合成の一時失敗"), denied, missing(3, 2)]) {
      view = await mount(); docs[1] = wrong;
      await choose(2);
      const own = view.coop.querySelectorAll(".contact-doc-slot"), kept = slots().filter(slot => !own.includes(slot));
      assert.equal(kept.length, 3);
      assert.ok(buttons().every(control => control.disabled));
      for (const slot of kept) {
        assert.match(content(slot), /要再確認/);
        assert.equal(button(slot, title), null);
      }
      docs[1] = missing(3);
      await button(kept[0], "交付状況を再確認").onclick(); await settle();
      for (const slot of kept) assert.match(content(slot), /合成の第3版は未交付/);
    }

    // 4. The operator changes while a delivery is being saved: it is sent once, never announced as the next one's own,
    //    and all entries require a recheck after a lost answer even if another record matches.
    for (const lost of [false, true]) for (const actors of [[2], [2, 1]]) {
      view = await mount();
      let finish;
      h.writes["delivered-document.record"] = values => new Promise((done, fail) => {
        finish = () => lost ? fail(Object.assign(new Error("不明"), {code: "outcome_unknown"})) : done(save(values));});
      const saving = view.old[1].onclick(); await settle();
      assert.equal(h.posts.length, 1);
      for (const actor of actors) await choose(actor);
      assert.deepEqual(reads, actors.map(() => 1), "only the cooperation section reads before the save ends");
      shows(/交付の記録を確認中です/);
      assert.equal(slots().flatMap(slot => slot.querySelectorAll("button")).length, 0);
      for (const control of view.old) await control.onclick();
      await settle();
      assert.equal(h.posts.length, 1);
      docs[1] = delivered; stored = contactDocStored(h.posts, 5); reads.length = 0;
      finish(); await saving; await settle();
      assert.equal(h.posts.length, 1);
      assert.deepEqual(reads, [1]);
      for (const value of text()) assert.doesNotMatch(value, /未交付/);
      if (lost) {
        shows(/要再確認/);
        await button(slots()[0], "交付状況を再確認").onclick(); await settle();
        shows(/もう一度記録すると二重/);
        assert.deepEqual(reads, [1, 1]);
        assert.equal(h.posts.length, 1);
        h.run("contactDocDoubts").clear();
      }
      stored = null;
      for (const slot of slots().slice(0, 3)) assert.match(content(slot), /交付記録あり/);
      if (home.actor === 2) assert.doesNotMatch(content(host), /交付を記録しました/);
      assert.equal(draft.value, "合成 計画編集中");
    }
    h.writes["delivered-document.record"] = save;

    // A list can have read the state before the save and still be on its way when the save ends: the cooperation
    // section waits for its other lists, and the month of the requirements can be read again by the same operator.
    for (const [key, again] of [["hc/pharmacy/cooperation/cases", () => choose(2)],
      ["hc/pharmacy/requirements", async () => {view.req.querySelector("form").onsubmit({preventDefault() {}}); await settle();}]]) {
      view = await mount();
      let finish, arrive;
      h.writes["delivered-document.record"] = values => new Promise(done => {finish = () => done(save(values));});
      const late = view.old[0].onclick(); await settle();
      slow = {key, until: new Promise(done => {arrive = done;})};
      await again();
      docs[1] = delivered;
      finish(); await late; await settle();
      slow = null; arrive(); await settle(); connect(); await settle();
      for (const slot of slots().slice(0, 3)) assert.match(content(slot), /交付記録あり/, key);
      assert.ok(slots().slice(0, 3).every(slot => !/未交付/.test(content(slot))), key);
      assert.equal(h.posts.length, 1);
    }
    h.writes["delivered-document.record"] = save;

    // The operator changes while the review is open: what was entered there is not sent, nor offered to the next one.
    view = await mount();
    let accept;
    const recipients = [];
    h.review(({controls, collect}) => new Promise(done => {
      const recipient = controls.map(node => node.querySelector('[name="recipient"]')).find(Boolean);
      recipients.push(recipient.value);
      recipient.value = "合成 前の職員の入力";
      accept = () => done(collect());
    }));
    for (const next of [2, 1]) {
      const asking = button(view.plan, title).onclick(); await settle();
      await choose(next);
      accept(); await asking; await settle();
    }
    assert.deepEqual(recipients, ["", ""]);
    assert.equal(h.posts.length, 0);
    h.review(({collect}) => collect ? collect() : true);

    // 5. Taking a record back is shared the same way.
    view = await mount(delivered);
    const history = view.plan.querySelector(".contact-doc-history");
    history.open = true; await history.ontoggle(); await settle();
    let undone;
    h.writes["delivered-document.reverse"] = values => new Promise(done => {undone = () => done(save(values));});
    const undoing = button(history, "この記録を打ち消す").onclick(); await settle();
    assert.equal(h.posts.length, 1);
    await choose(2);
    docs[1] = missing(1);
    undone(); await undoing; await settle();
    shows(/合成の第1版は未交付/);
    assert.equal(h.posts.length, 1);

    // 6. Another patient's entry keeps to its own patient.
    view = await mount();
    const other = h.run("previsitDetails")(2, () => true, {contact_document: missing(7, 2)});
    host.append(other); connect(); reads.length = 0;
    await view.old[1].onclick(); await settle();
    assert.deepEqual(reads, [1]);
    assert.match(content(other), /合成の第7版は未交付/);
    // An unchanged operator reads nothing.
    reads.length = 0;
    await choose(1);
    assert.deepEqual(reads, []);
  } finally {host.remove(); h.restore();}
}

// The four first pages arrive in one register answer, and each entry can read again by itself. Whichever was asked for
// before a delivery finished saving must not bring back the state from before it.
async function checkContactDocLateReads() {
  const h = rxWorkspaceHarness(), host = document.createElement("div"), kind = "pharmacy.emergency_contact_doc";
  const title = "連絡先文書の交付を記録", ENROLLMENT = "hc/pharmacy/cooperation/enrollment";
  const PLANS = "hc/pharmacy/care-plans", SHEET = "hc/pharmacy/previsit-sheet", REQUIREMENTS = "hc/pharmacy/requirements";
  const missing = patient_id => ({patient_id, doc_kind: kind, status: "missing", level: "confirm", current_version: 1, label: "合成の第1版は未交付"});
  const delivered = patient_id => ({...missing(patient_id), status: "delivered", level: "ok", source: "delivered_documents",
    delivered_on: "2026-07-10", delivered_version: 1, delivery_id: 5, method_label: "手渡し", label: "合成の交付記録あり"});
  const visit = {visit_id: 9, version: 1, patient_id: 1, visit_date: "2026-07-10", start_time: null, actual_start_time: null};
  let state, reads, slow, failing;
  const answer = (key, params) => {
    const patient = Number(params.patient ?? params.patient_id), contact_document = state[patient](patient);
    if (key === ENROLLMENT) return {record: null, contact_document};
    if (key === PLANS) return {plans: [], contact_document};
    if (key === REQUIREMENTS) return {requirements: {patient_id: patient, month: "2026-07", monthly_count: 0, per_kind: {}, filing: {},
      items: [], building_candidates: [], contact_document}};
    if (key === "hc/delivered-documents") return {patient_id: patient, items: state[patient] === delivered ? [contactDocStored(h.posts, 5)] : []};
    if (key === SHEET) return {sheet: {patient_id: patient, prescription_diff: {state: "ok", items: ["合成の処方差分"], evidence: []},
      carryover: {items: [], evidence: []}, contact_document, ...(params.visit ? {comparison_visit: {...visit}} : {})}};
    return {items: [], record: null};
  };
  const read = async (key, params = {}) => {
    const data = answer(key, params);
    if ([ENROLLMENT, PLANS, REQUIREMENTS, SHEET].includes(key)) reads.push(key);
    if (failing === key) throw new Error("合成の一時失敗");
    if (slow?.key === key) await slow.until;
    return data;
  };
  // The register answer as the server prepares it: the exact first page of each section, read at one time.
  const bundle = patient => {
    const params = {[ENROLLMENT]: {patient}, [PLANS]: {patient_id: patient}, [SHEET]: {patient, part: "primary"},
      [REQUIREMENTS]: {patient, month: h.run("siteToday")().slice(0, 7)}};
    return Object.fromEntries(Object.entries(params).map(([key, values]) => [key.slice(3), {
      params: Object.fromEntries(Object.entries(values).map(([name, value]) => [name, String(value)])), data: answer(key, values)}]));
  };
  const mount = async (patient, readPart, current = () => true) => {
    h.run("hc").patient = patient;
    const view = {coop: h.run("coopPatientSection")(patient, current, readPart), plan: h.run("pharmacyPlans")(patient, current, readPart),
      req: h.run("pharmacyRequirements")(patient, current, readPart).node, previsit: h.run("previsitReview")(patient, current, readPart)};
    host.replaceChildren(view.coop, view.plan, view.req, view.previsit.node);
    await settle(); await settle();
    return view;
  };
  const slots = () => host.querySelectorAll(".contact-doc-slot");
  const allDelivered = message => {
    assert.equal(slots().length, 4, message);
    for (const slot of slots()) assert.doesNotMatch(content(slot), /未交付|要再確認|確認しています/, message);
    assert.equal(slots().filter(slot => /交付記録あり/.test(content(slot))).length, 3, message);
    assert.equal(slots().filter(slot => slot.hidden).length, 1, message);
  };
  const saving = async control => {
    let finish;
    h.writes["delivered-document.record"] = ({values}) => new Promise(done => {
      finish = () => {state[1] = delivered; done({ok: true, data: {record: {...values, delivery_id: 5}}});};});
    const sent = control.onclick(); await settle();
    return async () => {finish(); await sent; await settle(); await settle();};
  };
  const hold = key => {let open; slow = {key, until: new Promise(done => {open = done;})}; return async () => {slow = null; open(); await settle(); await settle();};};
  const reset = () => {state = {1: missing, 2: missing}; reads = []; slow = failing = null; h.posts.length = 0;};
  try {
    sandbox.api = read;
    document.body.append(host);
    h.review(({collect}) => collect ? collect() : true);

    // All four sections wait for expansion. The request belongs to the operator who opens it.
    reset();
    const originalApi = sandbox.patientApi;
    try {
      h.run("hcTurn")();
      h.model.actor = 1;
      const plan = h.run("registerReads")(1, {patient: h.patient, register_focus: "work", register_entry: "records"}, () => true);
      const view = await mount(1, plan.read);
      h.model.actor = 2;
      for (const control of host.querySelectorAll(".actor-restricted")) control.refreshActor();
      await settle();
      assert.deepEqual(reads, []);
      state[1] = patient => ({...missing(patient), current_version: 3, label: "合成の第3版は未交付"});
      sandbox.patientApi = async (route, params) => {
        assert.deepEqual([route, params.actor, params.register_focus], ["hc/patient", 2, "rest"]);
        return {patient: h.patient, register: bundle(1)};
      };
      await plan.prepare();
      await view.coop.registerReady;
      await settle();
      assert.equal(slots().length, 4);
      for (const slot of slots()) assert.match(content(slot), /第3版は未交付/);
      assert.deepEqual(reads, [], "no extra contact document read");
      assert.deepEqual(h.posts, []);

      // An omitted bundle page starts an individual read as A. No delivery slot exists there at actor change.
      for (const restoreActor of [false, true]) {
        reset();
        h.run("hcTurn")();
        h.model.actor = 1;
        state[1] = patient => ({...missing(patient), current_version: 2, label: "合成の第2版は未交付"});
        const late = h.run("registerReads")(1, {patient: h.patient, register_focus: "work", register_entry: "records"}, () => true);
        const split = await mount(1, late.read);
        const pages = bundle(1), releasePlan = hold(PLANS);
        delete pages[PLANS.slice(3)];
        sandbox.patientApi = async () => ({patient: h.patient, register: pages});
        await late.prepare();
        await settle();
        assert.deepEqual(reads, [PLANS]);
        h.model.actor = 2;
        state[1] = patient => ({...missing(patient), current_version: 3, label: "合成の第3版は未交付"});
        for (const control of host.querySelectorAll(".actor-restricted")) control.refreshActor();
        await settle();
        if (restoreActor) {
          h.model.actor = 1;
          for (const control of host.querySelectorAll(".actor-restricted")) control.refreshActor();
          await settle();
        }
        await releasePlan();
        assert.doesNotMatch(content(split.plan), /第2版は未交付/);
        assert.match(content(split.plan), /第3版は未交付/);
        assert.equal(slots().length, 4);
        for (const slot of slots()) {
          assert.doesNotMatch(content(slot), /第2版は未交付/);
          if (!slot.hidden) assert.match(content(slot), /第3版は未交付/);
        }
        assert.deepEqual(h.posts, []);
      }
    } finally {sandbox.patientApi = originalApi; h.model.actor = 1;}

    // 1. The plans are read again while the delivery is being saved, and that answer arrives last.
    reset(); failing = PLANS;
    let view = await mount(1, read), finish = await saving(button(view.coop, title));
    failing = null;
    let arrive = hold(PLANS);
    button(view.plan, "もう一度読み込む").onclick(); await settle();
    await finish(); reads.length = 0;
    await arrive();
    allDelivered("care plans");
    assert.deepEqual(reads, [ENROLLMENT], "one read for the answer that came too late");

    // 2. The same for the sheet before the visit and for the month of the requirements.
    for (const [key, again] of [[SHEET, () => view.previsit.refresh()],
      [REQUIREMENTS, () => view.req.querySelector("form").onsubmit({preventDefault() {}})]]) {
      reset();
      view = await mount(1, read); finish = await saving(button(view.plan, title));
      arrive = hold(key);
      again(); await settle();
      await finish(); reads.length = 0;
      await arrive();
      allDelivered(key);
      assert.deepEqual(reads, [ENROLLMENT]);
    }

    // 3. The whole register was asked for before the save ended and is drawn after it.
    for (const left of [false, true]) {
      reset();
      view = await mount(1, read); finish = await saving(button(view.plan, title));
      h.run("hcTurn")();
      const early = bundle(1);
      if (left) host.replaceChildren();
      await finish(); reads.length = 0;
      await mount(1, h.run("registerReader")(early));
      allDelivered("register");
      assert.deepEqual(reads, [ENROLLMENT], "the four entries share one read");
      // The next register was asked for after the save. Another patient's never needs a check.
      reads.length = 0;
      h.run("hcTurn")();
      await mount(1, h.run("registerReader")(bundle(1)));
      allDelivered("next register");
      await mount(2, h.run("registerReader")(bundle(2)));
      assert.equal(slots().filter(slot => /未交付/.test(content(slot))).length, 4);
      assert.deepEqual(reads, []);
      assert.equal(h.posts.length, 1);
    }

    // The register opened again can also be drawn before the save ends. Its entries are not the ones that saved.
    reset();
    view = await mount(1, read, h.run("hcTurn")()); finish = await saving(button(view.plan, title));
    const reopened = h.run("hcTurn")();
    await mount(1, h.run("registerReader")(bundle(1)), reopened);
    for (const slot of slots()) assert.match(content(slot), /交付の記録を確認中です/);
    assert.equal(slots().flatMap(slot => slot.querySelectorAll("button")).length, 0);
    reads.length = 0;
    await finish();
    allDelivered("register drawn during the save");
    assert.deepEqual(reads, [ENROLLMENT]);
    assert.equal(h.posts.length, 1);

    // 4. No delivery is saved: an answer asked for under the earlier operator is not shown to the next one either.
    const missed = [];
    for (const [key, again] of [[PLANS, () => button(view.plan, "もう一度読み込む").onclick()], [SHEET, () => view.previsit.refresh()],
      [REQUIREMENTS, () => view.req.querySelector("form").onsubmit({preventDefault() {}})]]) {
      reset(); h.run("hc").actor = 1; failing = key === PLANS ? PLANS : null;
      view = await mount(1, read); failing = null;
      arrive = hold(key);
      again(); await settle();
      state[1] = patient => ({...missing(patient), current_version: 3, label: "合成の第3版は未交付"});
      h.run("hc").actor = 2;
      for (const control of [...host.querySelectorAll(".actor-restricted")]) control.refreshActor();
      await settle(); await settle(); reads.length = 0;
      await arrive();
      if (slots().length !== 4 || slots().some(slot => !/第3版は未交付/.test(content(slot)))) missed.push(key);
      else assert.deepEqual(reads, [ENROLLMENT], key);
    }
    assert.deepEqual(missed, []);
    h.run("hc").actor = 1;

    // 5. The result of the save is unknown, and the section it was sent from is being read again.
    reset();
    view = await mount(1, read);
    let lose;
    h.writes["delivered-document.record"] = () => new Promise((_, fail) => {lose = () => {state[1] = delivered; fail(Object.assign(new Error("不明"), {code: "outcome_unknown"}));};});
    const lost = button(view.req, title).onclick(); await settle();
    arrive = hold(REQUIREMENTS);
    view.req.querySelector("form").onsubmit({preventDefault() {}}); await settle();
    lose(); await lost; await settle(); await settle();
    await arrive();
    assert.equal(slots().length, 4);
    for (const slot of slots()) {
      assert.match(content(slot), /要再確認/);
      assert.equal(button(slot, title), null, "another delivery cannot settle this request");
    }
    h.run("contactDocDoubts").clear();
    assert.equal(h.posts.length, 1);

    // 6. A visit opened again joins a request that is still pending from before the save.
    reset();
    view = await mount(1, read); finish = await saving(button(view.plan, title));
    arrive = hold(SHEET);
    h.run("previsitReview")(1, () => true, read, visit); await settle();
    await finish(); reads.length = 0;
    const joined = h.run("previsitReview")(1, () => true, read, visit);
    host.append(joined.node); await settle();
    await arrive();
    assert.doesNotMatch(content(joined.node), /未交付|要再確認|確認しています/);
    assert.deepEqual(reads, [ENROLLMENT]);
  } finally {host.remove(); h.restore();}
}

// The control that is saving can leave the screen before the answer: the month is changed, the register is opened again
// or the operator changes. However the save ends, an entry drawn meanwhile offers nothing until it has, and is read
// again once. Only a delivery known to be unrecorded can be recorded again.
async function checkContactDocDetachedSave() {
  const h = rxWorkspaceHarness(), home = h.run("hc"), host = document.createElement("div");
  const kind = "pharmacy.emergency_contact_doc", title = "連絡先文書の交付を記録", ENROLLMENT = "hc/pharmacy/cooperation/enrollment";
  const missing = {patient_id: 1, doc_kind: kind, status: "missing", level: "confirm", current_version: 1, label: "合成の第1版は未交付"};
  const delivered = {...missing, status: "delivered", level: "ok", source: "delivered_documents", delivered_on: "2026-07-10",
    delivered_version: 1, delivery_id: 5, method_label: "手渡し", label: "合成の交付記録あり"};
  const WARNING = /交付記録の保存結果は要再確認です/, WAITING = /確認中です。終わると交付状況を表示します/,
    UNSETTLED = /要再確認です。直前の保存が反映されたか、まだ確認できません/, TWICE = /もう一度記録すると二重になることがあります/,
    {actor: oldActor, patient: oldPatient, notice, mode, user, readOnly} = home,
    old = {actor: oldActor, patient: oldPatient, notice, mode, user, readOnly};
  let row, reads, broken, record, late = null;
  const read = async key => {
    const contact_document = row;
    if (key === late?.key) await late.until;
    if (key === ENROLLMENT) {
      reads++;
      if (broken) throw new Error("合成の通信断");
      return {record: null, contact_document};
    }
    if (key === "hc/pharmacy/care-plans") return {plans: [], contact_document};
    if (key === "hc/pharmacy/requirements") {
      if (broken === "month") throw new Error("合成の通信断");
      return {requirements: {patient_id: 1, month: "2026-07", monthly_count: 0, per_kind: {}, filing: {}, items: [],
        building_candidates: [], contact_document}};
    }
    if (key === "hc/delivered-documents" && broken) throw new Error("合成の通信断");
    if (key === "hc/delivered-documents") return {patient_id: 1, items: record.rows, kinds: {[kind]: {}},
      summary: {[kind]: {current_version: record.version, latest: record.rows[0]}}};
    return {items: [], record: null};
  };
  const slots = () => host.querySelectorAll(".contact-doc-slot"), offers = () => slots().map(slot => button(slot, title)).filter(Boolean);
  const quiet = async () => {await settle(); contactDocConnections(host); await settle(); contactDocConnections(host);};
  let view;
  // As in a browser, a new node is not connected before it is on the page.
  const create = document.createElement;
  document.createElement = function(...args) {
    const node = create.apply(this, args);
    if (args[0] === "div") Object.defineProperty(node, "isConnected",
      {get: () => host.isConnected && host.querySelectorAll("div").includes(node), set() {}, configurable: true});
    return node;
  };
  const draw = async () => {
    const current = h.run("hcTurn")();
    const coop = h.run("coopPatientSection")(1, current, read), plan = h.run("pharmacyPlans")(1, current, read);
    const req = h.run("pharmacyRequirements")(1, current, read).node;
    host.replaceChildren(coop, plan, req, h.run("previsitDetails")(1, current, {contact_document: row}));
    await Promise.all([coop.registerReady, plan.registerReady]); await quiet();
    view = {coop, plan, req};
  };
  const actor = async id => {
    home.actor = id;
    for (const control of [...host.querySelectorAll(".actor-restricted")]) control.refreshActor();
    await quiet();
  };
  const month = async () => {view.req.querySelector("form").onsubmit({preventDefault() {}}); await quiet();};
  const refusal = Object.assign(new Error("合成の拒否"), {code: "invalid_fields", fields: []});
  const unknown = Object.assign(new Error("不明"), {code: "outcome_unknown", fields: []});
  // What leaves the screen: the pressed entry, how, and who is there when the save ends.
  const ways = {
    "月切替": ["req", month], "押した欄を残した月切替": ["plan", month], "月切替の失敗": ["req", async () => {broken = "month"; await month(); broken = false;}],
    "開き直し": ["plan", draw], "交代": ["plan", () => actor(2)], "交代して戻る": ["plan", async () => {await actor(2); await actor(1);}],
    "協力薬局から交代して戻る": ["coop", async () => {await actor(2); await actor(1);}],
  };
  try {
    sandbox.api = read;
    document.body.append(host);
    h.review(({collect}) => collect ? collect() : true);
    const missed = [];
    for (const [way, [source, leave]] of Object.entries(ways)) for (const [end, result] of Object.entries({
      "結果不明・記録済み": {error: unknown, after: delivered}, "結果不明・未記録": {error: unknown, after: missing},
      "結果不明・後から確定": {error: unknown, after: missing},
      "結果不明・通信断": {error: unknown, after: delivered, broken: true},
      "拒否": {error: refusal, after: missing}, "成功": {after: delivered}})) {
      let finish = null, saving = null;
      try {
        Object.assign(home, {actor: 1, patient: 1, notice: null}); row = missing; reads = 0; broken = false; h.posts.length = 0;
        record = {version: 1, rows: []};
        h.run("contactDocDoubts").clear();
        await draw();
        h.writes["delivered-document.record"] = ({values}) => new Promise((done, fail) => {finish = () => result.error ?
          fail(result.error) : done({ok: true, data: {record: {...values, delivery_id: 5}}});});
        const pressed = button(view[source], title), before = slots();
        saving = pressed.onclick(); await quiet();
        await leave();
        // An entry drawn or emptied since then waits for the save, and has nothing to press.
        for (const slot of slots()) if (!before.includes(slot) || !button(slot, title) && /確認/.test(content(slot))) {
          assert.match(content(slot), WAITING);
          assert.equal(slot.querySelectorAll("button").length, 0);
        }
        for (const control of [pressed, ...offers()]) await control.onclick();
        await quiet();
        assert.equal(h.posts.length, 1, "sent once while it is being saved");
        const waited = slots().some(slot => WAITING.test(content(slot)));
        const kept = slots().some(slot => button(slot, title) === pressed);
        row = result.after; broken = Boolean(result.broken); reads = 0;
        if (row === delivered) record.rows = [contactDocStored(h.posts, 5)];
        finish(); await saving; await quiet();
        assert.ok(slots().every(slot => !WAITING.test(content(slot))), "nothing keeps waiting");
        assert.equal(reads, result.error === refusal && kept && !waited || result.broken ? 0 : 1, "read again once");
        const unsure = result.error === unknown;
        assert.equal(WARNING.test(home.notice?.text || ""), unsure, `notice ${JSON.stringify(home.notice)}`);
        if (result.broken) {
          assert.equal(offers().length, 0);
          for (const slot of slots()) assert.match(content(slot), /要再確認/);
          // The connection comes back later.
          broken = false;
          await button(slots()[0], "交付状況を再確認").onclick(); await quiet();
        }
        if (result.after === delivered) {
          if (unsure) {
            if (!result.broken) {
              for (const slot of slots()) assert.match(content(slot), UNSETTLED);
              assert.equal(offers().length, 0);
              await button(slots()[0], "交付状況を再確認").onclick(); await quiet();
            }
            for (const slot of slots()) {
              assert.match(content(slot), TWICE);
              assert.doesNotMatch(content(slot), /未交付/);
            }
            assert.match(content(view.plan), /交付記録あり/);
          } else assert.ok(slots().every(slot => !/未交付|要再確認|二重/.test(content(slot))), "confirmed by the original write");
          await pressed.onclick(); await quiet();
          assert.equal(h.posts.length, 1);
        } else if (unsure) {
          // Not there yet is not the same as not recorded: whichever way the entries are drawn, each says so itself.
          const unsettled = () => {
            assert.equal(offers().length, 0);
            for (const slot of slots()) {
              assert.match(content(slot), UNSETTLED);
              assert.equal(slot.querySelector(".hc-caution").getAttribute("role"), "alert");
              assert.ok(button(slot, "交付状況を再確認"), "each has the way to check");
            }
          };
          unsettled();
          await month(); unsettled();
          await actor(home.actor === 1 ? 2 : 1); unsettled();
          await draw(); unsettled();
          // A check that gets no answer has checked nothing.
          broken = true;
          await button(slots()[3], "交付状況を再確認").onclick(); await quiet();
          broken = false;
          await draw(); unsettled();
          if (end === "結果不明・後から確定") {row = delivered; record.rows = [contactDocStored(h.posts, 5)];}
          await button(slots()[3], "交付状況を再確認").onclick(); await quiet();
          if (row === delivered) {
            for (const slot of slots()) {
              assert.match(content(slot), TWICE);
              assert.doesNotMatch(content(slot), /未交付/);
            }
            assert.match(content(view.plan), /交付記録あり/);
          }
          else {
            assert.ok(offers().length >= 2, "an unrecorded delivery can be recorded after checking");
            for (const slot of slots()) assert.match(content(slot), TWICE);
            await draw();
            assert.ok(slots().every(slot => button(slot, "交付状況を再確認")), "it can be checked again later");
            for (const slot of slots()) assert.match(content(slot), TWICE);
            h.writes["delivered-document.record"] = ({values}) => {row = delivered; return {ok: true, data: {record: {...values, delivery_id: 5}}};};
            await button(view.plan, title).onclick(); await quiet();
            assert.equal(h.posts.length, 2);
            for (const slot of slots()) {
              assert.doesNotMatch(content(slot), /未交付/);
              assert.match(content(slot), TWICE, "without a receipt the first delivery is still in doubt");
            }
          }
          assert.equal(h.posts.length, row === delivered && end === "結果不明・後から確定" ? 1 : 2);
        } else assert.ok(offers().length >= 2, "an unrecorded delivery can still be recorded");
      } catch (error) {
        missed.push(`${way} × ${end}: ${error.message.split("\n")[0]}`);
        finish?.(); await saving; await quiet();  // The next case starts with no delivery being saved.
      }
    }
    assert.deepEqual(missed, []);
    // A refusal is explained where it was pressed, and takes nothing off the other entries.
    Object.assign(home, {actor: 1, patient: 1, notice: null}); row = missing; broken = false; h.posts.length = 0; await draw(); reads = 0;
    h.writes["delivered-document.record"] = () => {throw refusal;};
    await button(view.plan, title).onclick(); await quiet();
    assert.match(content(view.plan), /合成の拒否/);
    assert.equal(offers().length, 3);
    assert.equal(reads, 0);
    // Another entry asks for the newest state meanwhile: it is read when the save ends, and the pressed control stays.
    const opened = async section => {
      const history = section.querySelector(".contact-doc-history");
      history.open = true; await history.ontoggle(); await quiet();
      return history;
    };
    record = {version: 2, rows: []}; await draw();
    let refuse;
    h.writes["delivered-document.record"] = () => new Promise((_, fail) => {refuse = () => fail(refusal);});
    const pressing = button(view.plan, title).onclick(); await quiet(); reads = 0;
    assert.match(content(view.plan), /保存しています/);
    // Only a write already sent can overlap the discovery of another edition.
    const newer = button(await opened(view.coop), "画面を更新する");
    assert.equal(offers().some(offer => !offer.disabled), false);
    await newer.onclick(); await quiet();
    assert.equal(reads, 0);
    assert.match(content(view.plan), /交付の記録を確認中です/);
    refuse(); await pressing; await quiet();
    assert.equal(reads, 1);
    // A record taken back elsewhere is news to every entry.
    row = delivered;
    record = {version: 1, rows: [{delivery_id: 5, patient_id: 1, doc_kind: kind, template_version: 1, delivered_on: "2026-07-10", method: "hand",
      method_label: "手渡し", created_at: 1796000000, state: "active", enabled: true, label: "合成の文書"}]};
    await draw();
    const undo = button(await opened(view.plan), "この記録を打ち消す");
    h.writes["delivered-document.reverse"] = () => {row = missing; throw Object.assign(new Error("済み"), {code: "already_reversed", fields: []});};
    reads = 0;
    await undo.onclick(); await quiet();
    assert.equal(reads, 1);
    for (const slot of slots()) assert.match(content(slot), /未交付/);
    // The same news for all four when the control that asked has gone by then, whatever the refusal is called.
    let lose;
    for (const code of ["already_reversed", "not_reversible", "not_found", "module_disabled", "version_conflict"]) {
      row = delivered; await draw();
      const gone = button(await opened(view.req), "この記録を打ち消す");
      h.writes["delivered-document.reverse"] = () => new Promise((_, fail) => {lose = () => fail(Object.assign(new Error("合成の拒否"), {code, fields: []}));});
      const undoing = gone.onclick(); await quiet(); await month();
      row = missing; reads = 0;
      lose(); await undoing; await quiet();
      assert.equal(reads, 1, code);
      for (const slot of slots()) assert.match(content(slot), /未交付/, code);
    }
    // Whether a record was taken back is unknown too. The server refuses to do that twice: checking once is enough.
    row = delivered; await draw();
    h.writes["delivered-document.reverse"] = () => {throw unknown;};
    await button(await opened(view.plan), "この記録を打ち消す").onclick(); await quiet();
    for (const slot of slots()) assert.match(content(slot), UNSETTLED);
    await button(slots()[0], "交付状況を再確認").onclick(); await quiet();
    for (const slot of slots()) assert.doesNotMatch(content(slot), /要再確認|二重/);
    // Without an idempotency key a second write is independent, even if the entered fields are identical.
    h.writes["delivered-document.record"] = () => {throw unknown;};
    await button(view.plan, title).onclick(); await quiet();
    await button(slots()[0], "交付状況を再確認").onclick(); await quiet();
    for (const slot of slots().slice(0, 3)) assert.match(content(slot), TWICE);
    h.writes["delivered-document.record"] = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 4}}});
    await button(view.plan, title).onclick(); await quiet();
    for (const slot of slots()) assert.match(content(slot), TWICE);
    // The history identifies a reversal, but contains no receipt for a delivery.
    const again = {...delivered, status: "redelivery_candidate", level: "confirm", current_version: 2, label: "合成の第2版の渡し直し候補"};
    const none = {...missing, current_version: 2}, item = (delivery_id, over = {}) => ({delivery_id, patient_id: 1, doc_kind: kind,
      template_version: 1, delivered_on: "2026-07-10", method: "hand", method_label: "手渡し", recipient: "", note: "",
      created_at: 1796000000, state: "active", enabled: true, label: "合成の文書", ...over});
    const recording = section => section.querySelectorAll("button").find(node => /交付を記録|渡し直しを記録/.test(content(node)));
    const all = pattern => {for (const slot of slots()) if (!slot.hidden) assert.match(content(slot), pattern);};
    const check = async () => {await button(slots()[0], "交付状況を再確認").onclick(); await quiet();};
    const begin = async (shown, rows) => {
      h.run("contactDocDoubts").clear(); h.posts.length = 0; row = shown; record = {version: shown.current_version, rows};
      await draw();
    };
    h.writes["delivered-document.record"] = () => {throw unknown;};
    // Somebody took back the shown delivery meanwhile: "missing" says nothing about the one that was sent.
    await begin(again, [item(5)]);
    row = none; record.rows = [item(5, {state: "reversed"})];
    await recording(view.plan).onclick(); await quiet();
    all(UNSETTLED);
    await draw(); all(UNSETTLED);
    // Nor does a delivery that somebody else has recorded.
    row = {...again, status: "delivered", delivery_id: 7, delivered_version: 2, label: "合成の別の交付記録あり"};
    record.rows = [item(7, {template_version: 2, method: "mail"}), ...record.rows];
    await draw(); all(UNSETTLED);
    await check(); all(TWICE);
    // A later ID can even belong to a pre-existing record for an earlier date.
    record.rows = [...record.rows, contactDocStored(h.posts, 8)];
    await draw(); all(TWICE);
    for (const slot of slots()) assert.doesNotMatch(content(slot), /未交付/);
    // The same content was recorded and taken back earlier. That is not the one that was sent.
    await begin(missing, [contactDocStored(h.posts, 5, {template_version: 1, state: "reversed"})]);
    await button(view.plan, title).onclick(); await quiet();
    all(UNSETTLED);
    // Nor is the one that was shown when the same was recorded once more.
    await begin(delivered, [contactDocStored(h.posts, 5)]);
    await button(view.plan, title).onclick(); await quiet();
    all(UNSETTLED);
    // An entry still waiting for what was read before the write landed does not bring "missing" back.
    let arrive;
    late = {key: "hc/pharmacy/care-plans", until: new Promise(done => {arrive = done;})};
    const slowPlans = async key => {const data = await read(key); if (key === late?.key) return {...data, contact_document: missing}; return data;};
    const turn = h.run("hcTurn")(), plans = h.run("pharmacyPlans")(1, turn, slowPlans);
    host.replaceChildren(h.run("coopPatientSection")(1, turn, read), plans); await quiet();
    row = delivered; record.rows = [contactDocStored(h.posts, 6), ...record.rows];
    await check();
    assert.match(content(slots()[0]), /交付記録あり/);
    arrive(); await quiet(); late = null; await quiet();
    assert.equal(slots().length, 2);
    for (const slot of slots()) {
      assert.match(content(slot), /交付記録あり/);
      assert.doesNotMatch(content(slot), /未交付/);
      assert.match(content(slot), TWICE);
    }
    // A record found in the freshly read history is taken back, whatever the entry was drawn with.
    h.writes["delivered-document.reverse"] = () => {throw unknown;};
    await begin(missing, []);
    row = {...delivered, delivery_id: 6}; record.rows = [item(6), item(3, {state: "reversed"})];
    await button(await opened(view.plan), "この記録を打ち消す").onclick(); await quiet();
    all(UNSETTLED);
    await draw(); all(UNSETTLED);
    row = {...delivered, delivery_id: 9}; record.rows = [item(9), item(6)];
    await draw(); all(UNSETTLED);
    record.rows = [item(9), item(6, {state: "reversed"})];
    await draw();
    for (const slot of slots()) assert.doesNotMatch(content(slot), /要再確認|二重/);
    // Taking back an earlier record, or not knowing whether it was, leaves a delivery in doubt.
    for (const outcome of ["done", "unknown"]) {
      await begin(again, [item(5)]);
      await recording(view.plan).onclick(); await quiet(); await check();
      h.writes["delivered-document.reverse"] = () => {
        if (outcome === "unknown") throw unknown;
        row = none; record.rows = [item(5, {state: "reversed"})];
        return {ok: true, data: {record: {delivery_id: 6}}};
      };
      await button(await opened(view.plan), "この記録を打ち消す").onclick(); await quiet();
      if (outcome === "unknown") {all(UNSETTLED); await check();}
      all(TWICE);
    }
    // The same delivery sent again carries the key of the first one, for its sender and while the server knows the key.
    const operations = home.meta.request_key_ops, sent = () => h.posts.at(-1)[1], now = h.run("Date").now;
    const newKey = sandbox.newRequestKey;
    let edit = null, seen, keys = 0;
    h.review(({collect, controls = [], description}) => {
      const field = name => controls.flatMap(node => [node, ...node.querySelectorAll("input, textarea, select")]).find(node => node.name === name);
      seen = {description, recipient: field("recipient")?.value, method: field("method")?.value};
      edit?.(field);
      return collect ? collect() : true;
    });
    const submit = async (change = null) => {edit = change; await button(view.plan, title).onclick(); await quiet();};
    try {
      home.meta.request_key_ops = ["delivered-document.record"];
      sandbox.newRequestKey = () => "synthetic-request-key-" + ++keys;
      const first = async () => {
        await begin(missing, []);
        await submit(field => {field("recipient").value = "合成 家族"; field("method").value = "mail";});
        await check();
        return JSON.parse(JSON.stringify(sent()));
      };
      let lost = await first();
      assert.ok(lost.request_key.length >= 16);
      assert.doesNotMatch(seen.description, /二重/);
      await submit();
      assert.deepEqual([seen.recipient, seen.method], ["合成 家族", "mail"]);
      assert.match(seen.description, /同じ内容なら同じ受付番号で送り直すため、二重になりません/);
      assert.deepEqual(sent(), lost, "the same request, key included");
      all(UNSETTLED); await check();
      // Something else is another delivery, and is not held back.
      await submit(field => {field("recipient").value = "合成 本人";});
      assert.equal(sent().values.recipient, "合成 本人");
      assert.notEqual(sent().request_key, lost.request_key);
      assert.equal(h.posts.length, 3);
      const lostB = sent(), storeRecord = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 8}}});
      all(UNSETTLED); await check();
      // The second lost reply doesn't supersede the first. Neither retry settles the other delivery.
      h.writes["delivered-document.record"] = storeRecord;
      await submit(field => {field("recipient").value = "合成 家族";});
      assert.deepEqual(sent(), lost, "A is still outstanding after losing B");
      all(TWICE);
      await submit();
      assert.deepEqual(sent(), lostB, "B is still outstanding after settling A");
      for (const slot of slots()) assert.doesNotMatch(content(slot), /要再確認|二重/);
      assert.equal(h.posts.length, 5);
      // An independent success doesn't settle a delivery in doubt, either.
      h.writes["delivered-document.record"] = () => {throw unknown;};
      lost = await first();
      h.writes["delivered-document.record"] = storeRecord;
      await submit(field => {field("method").value = "hand";});
      assert.notEqual(sent().request_key, lost.request_key);
      all(TWICE);
      await submit();
      assert.deepEqual(sent(), lost);
      for (const slot of slots()) assert.doesNotMatch(content(slot), /要再確認|二重/);
      // The row and all optional fields can be identical. Only a receipt proves who sent this one.
      h.writes["delivered-document.record"] = () => {throw unknown;};
      await begin(missing, []);
      await submit();
      lost = sent();
      row = delivered; record.rows = [contactDocStored(h.posts, 5, {staff_name: "合成 職員乙"})];
      await check();
      all(TWICE);
      row = missing; record.rows[0].state = "reversed"; await draw();
      all(TWICE);
      await submit();
      assert.deepEqual(sent(), lost, "taking back somebody else's record keeps the original key");
      assert.equal(h.posts.length, 2, "reading the history never sends a delivery");
      // Even when a retry got a reply, never drop the key if the reply points to another patient.
      await check();
      h.writes["delivered-document.record"] = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 6, patient_id: 2}}});
      await submit();
      assert.deepEqual(sent(), lost);
      all(UNSETTLED); await check();
      h.writes["delivered-document.record"] = storeRecord;
      await submit();
      assert.deepEqual(sent(), lost);
      for (const slot of slots()) assert.doesNotMatch(content(slot), /要再確認|二重/);
      h.writes["delivered-document.record"] = () => {throw unknown;};
      // The server answers the first request once more: it is stored once.
      lost = await first();
      h.writes["delivered-document.record"] = body => {
        assert.deepEqual(body, lost);
        row = delivered; record.rows = [contactDocStored(h.posts, 5)];
        return {ok: true, data: {record: {...body.values, delivery_id: 5}}};
      };
      await submit();
      for (const slot of slots()) assert.doesNotMatch(content(slot), /要再確認|二重|未交付/);
      await submit();
      assert.notEqual(sent().request_key, lost.request_key, "a settled delivery is over");
      h.writes["delivered-document.record"] = () => {throw unknown;};
      // Nobody else gets what was entered or its key, and an old key is not used.
      for (const [name, change] of Object.entries({"別の職員": () => actor(2), "別の利用者": () => {home.user = {staff_id: 9}; return draw();},
        "新しい版": () => {row = none; return draw();}, "期限切れ": () => {h.run("Date").now = () => now() + 24 * 3600e3;}})) {
        lost = await first();
        await change();
        await submit();
        assert.equal(seen.recipient, "", name);
        assert.match(seen.description, /前の送信が後から反映されると、二重の記録になります/, name);
        assert.notEqual(sent().request_key, lost.request_key, name);
        h.run("Date").now = now; Object.assign(home, {user: old.user, actor: 1});
      }
      // The review started with the earlier key, so it must not silently send with a new key.
      await first();
      const attempts = h.posts.length;
      await submit(() => {h.run("Date").now = () => now() + 24 * 3600e3;});
      assert.match(seen.description, /同じ内容なら同じ受付番号で/);
      assert.equal(h.posts.length, attempts);
      assert.match(content(view.plan), /同じ番号で送り直せません。交付の履歴を確認/);
      h.run("Date").now = now;
      // A resend does not make the key younger.
      lost = await first();
      h.run("Date").now = () => now() + 60e3; await submit();
      assert.equal(sent().request_key, lost.request_key);
      await check();
      assert.ok(h.run("contactDocDoubts").get(1).deliveries[0].at <= now());
    } finally {
      h.run("Date").now = now; sandbox.newRequestKey = newKey;
      if (operations === undefined) delete home.meta.request_key_ops; else home.meta.request_key_ops = operations;
    }
    h.review(({collect}) => collect ? collect() : true);
    // The reader of a view-only screen is not told about recording.
    await begin(missing, []);
    await button(view.plan, title).onclick(); await quiet(); await check();
    home.readOnly = true; await draw();
    all(/保存結果が分からない交付があります/);
    for (const slot of slots()) assert.doesNotMatch(content(slot), /二重/);
    home.readOnly = false; record = {version: 1, rows: []};
    // Whoever has opened another patient or another screen, or may no longer record, hears nothing about this patient.
    // The patient's own entries say it when they are drawn again, and a page still on its way out sends nothing.
    for (const [name, elsewhere] of Object.entries({"別の患者": {patient: 2}, "別の画面": {mode: "visits"},
      "別の利用者": {user: {staff_id: 9}}, "閲覧のみ": {readOnly: true}, "無効": {enabled: false}, "終了中": {}})) {
      Object.assign(home, old, {actor: 1, patient: 1, notice: null, mode: "patients", readOnly: false});
      h.run("contactDocDoubts").clear(); row = missing; await draw(); h.posts.length = 0;
      h.writes["delivered-document.record"] = () => new Promise((_, fail) => {lose = () => fail(unknown);});
      const left = button(view.plan, title).onclick(), leaving = button(view.coop, title); await quiet();
      Object.assign(home, elsewhere); h.run("hcTurn")(); reads = 0;
      if (name === "終了中") h.run("closingSession = true");
      lose(); await left; await quiet();
      h.run("closingSession = false");
      assert.equal(home.notice, null, name);
      assert.equal(reads, 0, name);
      Object.assign(home, {patient: 1, mode: "patients", user: old.user, readOnly: false, enabled: true});
      h.writes["delivered-document.record"] = () => {throw refusal;};
      await leaving.onclick(); await quiet();
      assert.equal(h.posts.length, 1, name);
      await draw();
      assert.equal(offers().length, 0, name);
      for (const slot of slots()) assert.match(content(slot), UNSETTLED, name);
    }
  } finally {
    document.createElement = create;
    h.run("contactDocDoubts").clear(); host.remove(); Object.assign(home, old); h.restore();
  }
}

async function checkContactDocUnifiedAndHistory() {
  const h = rxWorkspaceHarness();
  const docKind = "pharmacy.emergency_contact_doc";
  const makeItem = (id, over = {}) => ({
    delivery_id: id, patient_id: 1, doc_kind: docKind, template_version: 1,
    delivered_on: "2026-06-01", method: "hand", method_label: "手渡し",
    recipient: "合成 誤記受取人", note: "合成メモ", staff_name: "合成 一郎",
    created_at: 1796000000 + id, reversed_at: null, reversed_by: null,
    label: "連絡先と緊急時の注意事項の文書", state: "active", enabled: true, ...over,
  });
  const makeHistoryReply = (items, currentVersion = 2, {enabled = true} = {}) => {
    const active = items.filter(r => r.state === "active");
    const latest = active[0] || null;
    return {
      patient_id: 1, items,
      kinds: enabled ? {[docKind]: {label: "連絡先と緊急時の注意事項の文書", current_version: currentVersion,
        methods: {hand: "手渡し", bag: "薬袋に記載", mail: "郵送", other: "その他"}}} : {},
      methods: {hand: "手渡し", bag: "薬袋に記載", mail: "郵送", other: "その他"},
      summary: enabled ? {[docKind]: {
        label: "連絡先と緊急時の注意事項の文書", current_version: currentVersion,
        latest, redelivery_needed: Boolean(latest && currentVersion > 0 && latest.template_version < currentVersion),
      }} : {},
    };
  };
  try {
    // 1. All 3 entry points share the 4 delivery fields (delivered_on, method, recipient, note) and on-demand history.
    const doc = {doc_kind: docKind, status: "redelivery_candidate", level: "confirm",
      label: "新しい版（第2版）の渡し直し候補です", current_version: 2, delivered_version: 1, delivered_on: "2026-06-01"};
    const readCoop = async (kind, params) => kind.endsWith("/enrollment")
      ? {record: {patient_id: 1, status: "active", contracted: 1, patient_explained: 1, professions_explained: 1, initial_document_delivered: 0}, contact_document: doc}
      : kind === "hc/delivered-documents" ? sandbox.api(kind, params) : {record: null, items: [], more: false};
    h.writes["delivered-document.record"] = ({values}) => ({ok: true, data: {record: {...values, delivery_id: 9}}});
    const entrySpecs = [
      ["requirements", "新しい版の渡し直しを記録", () => h.run("contactDocumentSection")(1, doc, () => {})],
      ["plans", "連絡先文書の渡し直しを記録", () => h.run("planContactDeliveryStatus")(1, doc, () => {})],
      ["cooperation", "連絡先文書の渡し直しを記録", () => h.run("coopPatientSection")(1, () => true, readCoop)],
    ];
    for (const [name, label, open] of entrySpecs) {
      ++h.run("hc").view;  // 別の画面として開き直す。
      h.reads.length = 0;
      const section = open();
      document.body.append(section);
      await section.registerReady;
      const history = section.querySelector(".contact-doc-history");
      assert.ok(history && !history.open, `${name}: shared history disclosure starts closed`);
      assert.equal(h.reads.filter(([k]) => k === "hc/delivered-documents").length, 0, `${name}: no auto-fetch of history`);
      h.review(({controls, collect}) => {
        const find = key => controls.map(c => c.querySelector?.(`[name="${key}"]`)).find(Boolean);
        const day = find("delivered_on"), method = find("method"), recipient = find("recipient"), note = find("note");
        assert.ok(day && method && recipient && note, `${name}: all 4 delivery fields exist`);
        day.value = "2026-07-10";
        method.value = "bag";
        recipient.value = `合成 ${name} 受取人`;
        note.value = `合成 ${name} メモ`;
        return collect ? collect() : true;
      });
      await button(section, label).onclick();
      await settle();
      assert.equal(h.posts.length, 1, `${name}: posts once`);
      const [path, {values}] = h.posts.pop();
      assert.equal(path, "api/hc/delivered-document.record");
      assert.equal(values.recipient, `合成 ${name} 受取人`);
      assert.equal(values.note, `合成 ${name} メモ`);
      assert.equal(values.method, "bag");
      section.remove();
    }

    // The review uses the server-declared ordered choices. A declaration without bag neither shows nor defaults to it.
    {
      const limited = {...doc, methods: {mail: "郵送", hand: "手渡し"}};
      const section = h.run("contactDocumentSection")(1, limited, () => {});
      document.body.append(section);
      let values = null, initial = null;
      h.review(({controls}) => {
        const method = controls.map(c => c.querySelector?.('[name="method"]')).find(Boolean);
        values = Array.from(method.children).map(option => [option.value, content(option)]);
        initial = method.value;
        return false;
      });
      await button(section, "新しい版の渡し直しを記録").onclick();
      await settle();
      assert.deepEqual(values, [["mail", "郵送"], ["hand", "手渡し"]]);
      assert.equal(initial, "mail");
      section.remove();
    }

    // No declaration means no pharmacy-specific choices are supplemented: the write stays closed.
    {
      const declared = h.model.meta.delivered_methods;
      delete h.model.meta.delivered_methods;
      const undeclared = {...doc};
      delete undeclared.methods;
      const section = h.run("contactDocumentSection")(1, undeclared, () => {});
      document.body.append(section);
      assert.equal(button(section, "新しい版の渡し直しを記録").disabled, true);
      section.remove();
      h.model.meta.delivered_methods = declared;
    }

    // Even one declared method is only preselected. It never confirms the actual delivery by itself.
    {
      const single = {...doc, methods: {mail: "郵送"}};
      const section = h.run("contactDocumentSection")(1, single, () => {});
      document.body.append(section);
      const postsBefore = h.posts.length;
      let choices = null;
      h.review(({controls}) => {
        const method = controls.map(c => c.querySelector?.('[name="method"]')).find(Boolean);
        choices = Array.from(method.children).map(option => [option.value, content(option)]);
        return false;
      });
      await button(section, "新しい版の渡し直しを記録").onclick();
      await settle();
      assert.deepEqual(choices, [["mail", "郵送"]]);
      assert.equal(h.posts.length, postsBefore);
      section.remove();
    }
    h.review(options => options.collect ? options.collect() : true);

    for (const version of [0, 1, 2]) {
      const legacy = {...doc, source: "care_plan", current_version: version, delivered_version: 0, method_label: "手渡し",
        status: version === 2 ? "redelivery_candidate" : version ? "delivered" : "version_unknown",
        label: version ? "交付記録あり" : "現在の版を確認できません。"};
      h.answers["hc/delivered-documents"] = () => makeHistoryReply([], version);
      const section = h.run("contactDocumentSection")(1, legacy, () => {});
      document.body.append(section);
      const history = section.querySelector(".contact-doc-history");
      if (version) {
        history.open = true;
        await history.ontoggle();
        assert.match(content(history), /計画書に交付日の記録あり/);
      } else assert.equal(history, null);
      assert.match(content(section), /交付時の版・渡し方は記録なし/);
      assert.doesNotMatch(content(section), /手渡し|未交付|この記録を打ち消す/);
      section.remove();
    }
    const unknown = h.run("contactDocHistoryState")(makeHistoryReply([makeItem(10)], 0), docKind, doc);
    assert.match(unknown.chipText, /要確認/);
    assert.doesNotMatch(unknown.chipText + unknown.text, /現行版を交付/);

    // 2. Three delivery states are separated cleanly in history: 未交付 / 旧版を交付 / 現行版を交付.
    for (const [items, curVer, expectRx] of [
      [[], 2, /未交付/],
      [[makeItem(11, {template_version: 1})], 2, /旧版を交付/],
      [[makeItem(12, {template_version: 2})], 2, /現行版を交付/],
    ]) {
      h.answers["hc/delivered-documents"] = () => makeHistoryReply(items, curVer);
      const section = h.run("contactDocumentSection")(1, {...doc, current_version: curVer}, () => {});
      document.body.append(section);
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      await hist.ontoggle();
      await settle();
      assert.match(content(hist), expectRx);
      section.remove();
    }

    // 3. Mistaken recipient reversal round-trip: re-verify before confirm, reverse only 1 item, keep original row,
    //    never auto-register a replacement delivery or mix with document.provided.
    {
      let rows = [
        makeItem(21, {template_version: 2, recipient: "合成 誤記の受取人", delivered_on: "2026-07-05"}),
        makeItem(20, {template_version: 1, recipient: "合成 本人", delivered_on: "2026-06-01"}),
      ];
      let parentReloads = 0;
      h.answers["hc/delivered-documents"] = () => makeHistoryReply(rows, 2);
      h.writes["delivered-document.reverse"] = ({id}) => {
        assert.equal(id, 21);
        rows = rows.map(r => r.delivery_id === id
          ? {...r, state: "reversed", reversed_at: 1796009999, reversed_by: "合成 一郎"} : r);
        return {ok: true, data: {record: {delivery_id: 99, reverses: id}}};
      };
      const section = h.run("contactDocumentSection")(1, {...doc, status: "delivered", current_version: 2}, () => {parentReloads++;});
      document.body.append(section);
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      await hist.ontoggle();
      await settle();
      assert.match(content(hist), /合成 誤記の受取人/);
      const reverseButtons = findAll(hist, n => n.tagName?.toLowerCase() === "button" && n.textContent === "この記録を打ち消す");
      assert.equal(reverseButtons.length, 2);
      let seenFields = null;
      h.review(({fields, description}) => {
        seenFields = fields;
        assert.match(description, /元の記録を残して/);
        assert.match(description, /新しい交付.*自動/);
        return true;
      });
      await reverseButtons[0].onclick();
      await settle();
      assert.equal(seenFields.find(([k]) => k === "渡した相手")[1], "合成 誤記の受取人");
      assert.equal(seenFields.find(([k]) => k === "記録番号")[1], "21");
      assert.equal(h.posts.length, 1);
      assert.equal(h.posts[0][0], "api/hc/delivered-document.reverse");
      assert.equal(h.posts[0][1].id, 21);
      assert.ok(h.posts.every(([p]) => !p.includes("document.provided") && !p.includes("provision-reverse") && !p.includes("delivered-document.record")));
      assert.equal(parentReloads, 1);
      assert.match(content(hist), /打ち消し済み[\s\S]*合成 誤記の受取人/);
      assert.match(content(hist), /旧版を交付/);
      assert.equal(findAll(hist, n => n.tagName?.toLowerCase() === "button" && n.textContent === "この記録を打ち消す").length, 1);
      h.posts.length = 0;
      section.remove();
    }

    // 4. already_reversed on POST triggers automatic re-fetch and never creates a new delivery.
    {
      let serverRows = [makeItem(31, {template_version: 2, recipient: "合成 誤記"})];
      let readsAfterPost = 0;
      h.answers["hc/delivered-documents"] = () => {
        if (serverRows[0].state === "reversed") readsAfterPost++;
        return makeHistoryReply(serverRows, 2);
      };
      h.writes["delivered-document.reverse"] = () => {
        serverRows = [{...serverRows[0], state: "reversed", reversed_at: 1796010000, reversed_by: "合成 別職員"}];
        return {ok: false, status: 409, data: {error: "already_reversed", message: "すでに打ち消し済みです"}};
      };
      const section = h.run("contactDocumentSection")(1, {...doc, current_version: 2}, () => {});
      document.body.append(section);
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      await hist.ontoggle();
      await settle();
      h.review(() => true);
      await button(hist, "この記録を打ち消す").onclick();
      await settle();
      assert.ok(readsAfterPost >= 1, "already_reversed re-fetches history");
      assert.match(content(hist), /打ち消し済み/);
      assert.equal(h.posts.length, 1);
      h.posts.length = 0;
      section.remove();
    }

    // 5. Disabled kind (enabled: false) hides reverse button and shows disabled state.
    {
      h.answers["hc/delivered-documents"] = () => makeHistoryReply([makeItem(41, {enabled: false})], 2, {enabled: false});
      const section = h.run("contactDocumentSection")(1, doc, () => {});
      document.body.append(section);
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      await hist.ontoggle();
      await settle();
      assert.match(content(hist), /無効/);
      assert.equal(findAll(hist, n => n.tagName?.toLowerCase() === "button" && n.textContent === "この記録を打ち消す").length, 0);
      section.remove();
    }

    // 6. Template version change noticed on history read disables record button and prompts reload.
    {
      h.answers["hc/delivered-documents"] = () => makeHistoryReply([makeItem(51, {template_version: 2})], 3);
      const section = h.run("contactDocumentSection")(1, {...doc, current_version: 2}, () => {});
      document.body.append(section);
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      await hist.ontoggle();
      await settle();
      assert.match(content(section), /第2版[\s\S]*第3版/);
      assert.equal(button(section, "新しい版の渡し直しを記録").disabled, true);
      section.remove();
    }

    // 7. Double-click while in flight sends only 1 POST.
    {
      let releaseWrite;
      h.writes["delivered-document.record"] = () => new Promise(resolve => {
        releaseWrite = () => resolve({ok: true, data: {record: {delivery_id: 61}}});
      });
      const section = h.run("planContactDeliveryStatus")(1, doc, () => {});
      document.body.append(section);
      h.review(({collect}) => collect());
      const btn = button(section, "連絡先文書の渡し直しを記録");
      const first = btn.onclick();
      await settle();
      await btn.onclick();
      releaseWrite();
      await first;
      await settle();
      assert.equal(h.posts.length, 1, "double-click triggers only 1 POST");
      h.posts.length = 0;
      section.remove();
    }

    // 8. Read-only mode hides record and reverse buttons while keeping history readable with 0 writes.
    {
      const home = h.run("hc");
      home.readOnly = true;
      h.answers["hc/delivered-documents"] = () => makeHistoryReply([makeItem(71)], 2);
      for (const [, , open] of entrySpecs) {
        ++home.view;
        const section = open();
        document.body.append(section);
        await section.registerReady;
        assert.equal(findAll(section, n => n.tagName?.toLowerCase() === "button" && /交付を記録|渡し直しを記録/.test(n.textContent)).length, 0);
        const hist = section.querySelector(".contact-doc-history");
        hist.open = true;
        await hist.ontoggle();
        await settle();
        assert.equal(findAll(hist, n => n.tagName?.toLowerCase() === "button" && n.textContent === "この記録を打ち消す").length, 0);
        assert.match(content(hist), /合成 誤記受取人/);
        section.remove();
      }
      home.readOnly = false;
      assert.equal(h.posts.length, 0);
    }

    // 9. Restricted scope: out-of-scope blocks writes and 403 project_not_allowed fails closed on history.
    {
      const home = h.run("hc");
      home.scope = "staff:2";
      home.scopeResolved = {patients: [999], projects: []};
      const section = h.run("planContactDeliveryStatus")(1, doc, () => {});
      document.body.append(section);
      h.review(({collect}) => collect());
      const rec = findAll(section, n => n.tagName?.toLowerCase() === "button" && /渡し直しを記録/.test(n.textContent))[0];
      if (rec) await rec.onclick();
      await settle();
      assert.equal(h.posts.length, 0, "out-of-scope blocks delivery write");
      h.answers["hc/delivered-documents"] = () => Promise.reject(Object.assign(new Error("forbidden"), {status: 403, code: "project_not_allowed"}));
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      await hist.ontoggle();
      await settle();
      assert.doesNotMatch(content(hist), /合成 誤記受取人/);
      assert.match(content(hist), /権限|見られません|読み込めませんでした/);
      home.scope = "all";
      home.scopeResolved = null;
      section.remove();
    }

    // 10. Actor switch and patient switch during confirmation/in-flight block reverse & discard stale reads.
    {
      const home = h.run("hc");
      let releaseRead;
      h.answers["hc/delivered-documents"] = () => new Promise(resolve => {releaseRead = resolve;});
      const section = h.run("contactDocumentSection")(1, doc, () => {});
      document.body.append(section);
      const hist = section.querySelector(".contact-doc-history");
      hist.open = true;
      const pending = hist.ontoggle();
      home.actor = 2;
      releaseRead(makeHistoryReply([makeItem(91, {recipient: "遅延応答の受取人"})], 2));
      await pending;
      await settle();
      assert.doesNotMatch(content(hist), /遅延応答の受取人/, "stale history response after actor switch is discarded");
      home.actor = 1;
      section.remove();

      h.answers["hc/delivered-documents"] = () => makeHistoryReply([makeItem(92)], 2);
      const section2 = h.run("contactDocumentSection")(1, doc, () => {});
      document.body.append(section2);
      const hist2 = section2.querySelector(".contact-doc-history");
      hist2.open = true;
      await hist2.ontoggle();
      await settle();
      h.review(() => {home.patient = 2; return true;});
      await button(hist2, "この記録を打ち消す").onclick();
      await settle();
      assert.equal(h.posts.length, 0, "patient switch during confirmation aborts reverse POST");
      home.patient = 1;
      section2.remove();
    }
  } finally {h.restore();}
}

async function checkContactDocRedeliveryList() {
  const h = rxWorkspaceHarness();
  const prevSetScreen = sandbox.setScreen;
  const moves = [];
  sandbox.setScreen = (screen, opts) => {moves.push([screen, opts]);};
  try {
    assert.equal(typeof h.run("contactDocRedeliveryCard"), "function");
    h.answers["hc/delivered-documents.redelivery"] = ({doc_kind}) => {
      assert.equal(doc_kind, "pharmacy.emergency_contact_doc");
      return {
        doc_kind, current_version: 3,
        items: [
          {delivery_id: 10, patient_id: 1, patient_name: "合成 対象患者", doc_kind, delivered_on: "2026-06-01",
            delivered_version: 1, current_version: 3, method: "hand", method_label: "手渡し", recipient: "本人"},
          {delivery_id: 11, patient_id: 2, patient_name: "合成 範囲外患者", doc_kind, delivered_on: "2026-06-02",
            delivered_version: 2, current_version: 3, method: "bag", method_label: "薬袋に記載", recipient: "非表示受取人"},
        ],
      };
    };
    const home = h.run("hc");
    home.scope = "staff:1";
    home.scopeResolved = {patients: [1], projects: []};
    const cardNode = h.run("contactDocRedeliveryCard")(() => true);
    document.body.append(cardNode);
    await settle();
    assert.equal(h.reads.length, 0, "redelivery list does not auto-fetch on initial mount");
    const details = cardNode.querySelector(".contact-doc-redelivery");
    assert.ok(details && !details.open);
    details.open = true;
    await details.ontoggle();
    await settle();
    assert.equal(h.reads.filter(([k]) => k === "hc/delivered-documents.redelivery").length, 1);
    assert.equal(h.reads.filter(([k]) => k === "hc/delivered-documents").length, 0, "never loops per-patient");
    const txt = content(cardNode);
    assert.match(txt, /未交付.*含まれません/);
    assert.match(txt, /合成 花子[\s\S]*第1版[\s\S]*第3版/);
    assert.doesNotMatch(txt, /合成 範囲外患者|非表示受取人/);
    assert.match(txt, /患者ID 2[\s\S]*選んだ範囲の外/);
    await button(cardNode, "連絡先文書を開く").onclick();
    assert.deepEqual(JSON.parse(JSON.stringify(moves[0])), ["patients", {patient: 1, tab: "edit", section: "requirements"}]);
    assert.equal(typeof moves[0][1].onShown, "function");
    cardNode.remove();

    // Verify pharmacyRequirements marks its card with registerSection="requirements" for direct return.
    h.answers["hc/pharmacy/requirements"] = () => ({requirements: {
      patient_id: 1, month: "2026-07", monthly_count: 0, monthly_kinds: [], per_kind: {},
      has_count_exception: false, filing: {filed: true}, building_candidates: [], items: [],
      contact_document: {doc_kind: "pharmacy.emergency_contact_doc", status: "redelivery_candidate", current_version: 3,
        delivered_version: 1, label: "第3版を確認"},
    }});
    const reqPart = h.run("pharmacyRequirements")(1, () => true);
    assert.equal(reqPart.node.dataset.registerSection, "requirements");
    document.body.append(reqPart.node);
    try {
      const heading = reqPart.node.querySelector("h3");
      heading.focus();
      await reqPart.node.focusContactDocument();
      const documentHeading = reqPart.node.querySelector(".contact-doc-section")?.querySelector("h4");
      assert.ok(documentHeading, content(reqPart.node));
      assert.equal(document.activeElement, documentHeading);
      heading.focus();
      const delayed = reqPart.node.focusContactDocument();
      reqPart.node.querySelector("button").focus();
      await delayed;
      assert.equal(document.activeElement, reqPart.node.querySelector("button"), "no refocus after another action");
    } finally {
      reqPart.node.remove();
    }

    // module_disabled is reported explicitly and not disguised as 0 candidates.
    h.answers["hc/delivered-documents.redelivery"] = () => Promise.reject(Object.assign(new Error("disabled"), {status: 400, code: "module_disabled"}));
    const disabledCard = h.run("contactDocRedeliveryCard")(() => true);
    document.body.append(disabledCard);
    const d2 = disabledCard.querySelector(".contact-doc-redelivery");
    d2.open = true;
    await d2.ontoggle();
    await settle();
    assert.match(content(disabledCard), /無効|使われていません/);
    assert.doesNotMatch(content(disabledCard), /候補はいません/);
    disabledCard.remove();
  } finally {
    sandbox.setScreen = prevSetScreen;
    h.restore();
  }
}

module.exports = [
  direct(checkRegisterReads),
  whenPharmacy(collected("登録の入口から必要な欄だけを開き、残りの展開で入力を保つ", checkShortcutExpansion)),
  whenPharmacy(collected("事業所の設定は同一患者・担当・権限の読取中だけ共有する", checkRegisterSettings)),
  direct(checkBulkLinkConfirmOnce),
  direct(checkHomecareCreateOutcomeUnknown),
  direct(checkPatientEditComparison),
  direct(checkPrescriptionReads),
  direct(checkPrescriptionEntry),
  whenPharmacy(collected("前回Doの後は受取の転記を出さず参照だけを残す", checkReceiptTransferAfterPreviousCopy)),
  direct(checkPrescriptionCopyShortcut),
  direct(checkPlanRegistrationSummary),
  direct(checkPrescriptionAndPlanAccess),
  whenPharmacy(collected("状態の表にない薬局の操作を出さない", checkPharmacyStateControls)),
  whenPharmacy(collected("交付後に同じ患者の4欄を1回で更新し編集中の計画を保つ", checkContactDocumentSync)),
  whenPharmacy(collected("交付状況の4欄は前の操作者の応答から記録させず、保存中の交代後も読み直す", checkContactDocOperators)),
  whenPharmacy(collected("交付の保存前に始めた読取りが後から届いても、4欄とも未交付へ戻さない", checkContactDocLateReads)),
  whenPharmacy(collected("交付の保存中に押した欄が画面から外れても、結果不明の交付を続けて記録させない", checkContactDocDetachedSave)),
  whenPharmacy(collected("連絡先文書の交付は算定要件・計画・協力薬局で確認した版を記録する", checkContactDeliveryReviewedVersion)),
  whenPharmacy(collected("連絡先文書の下書きが表示と同じ版か確認できなければ、交付を止めて更新を案内する", checkContactDraftVersion)),
  whenPharmacy(collected("連絡先文書交付・同時複数名確認・体制基準年間実績の表示と記録導線", checkPharmacyRulesDom)),
  whenPharmacy(collected("連絡先文書の共通入力・履歴表示・誤記打ち消し往復と権限制御", checkContactDocUnifiedAndHistory)),
  whenPharmacy(collected("連絡先文書の渡し直し候補は必要時だけ開き、未交付と分離して患者文書へ復帰する", checkContactDocRedeliveryList)),
  direct(checkRxMobileGate),
  direct(checkRxPatientCaution),
];
