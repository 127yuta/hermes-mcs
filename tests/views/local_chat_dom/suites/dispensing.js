"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, direct, whenPharmacy} = require("../registry");

async function openSchedule(root) {
  const schedule = find(root, node => node.tagName === "details" && content(node).includes("関連訪問と配達予定を変更"));
  schedule.open = true;
  await schedule.ontoggle();
  return schedule;
}

async function checkVisitOrders(run, model, root, row) {
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const prior = {enabled: model.enabled, scope: model.scope, scopeResolved: model.scopeResolved, readOnly: model.readOnly};
  const visit = "hc/pharmacy/dispensing.by-visits", detail = "hc/pharmacy/dispensing.order", calls = [];
  const done = {...row, visit_id: 41, step: "set", status: "ready", ready: true, changed: false, voided: false};
  const second = {...done, order_id: 12, prescription_id: 25, step: "input", status: "open", ready: false};
  const target = {patient: 17, visit: 41, order: 8};
  const open = async (options = target) => {
    calls.length = 0;
    run("showDispensingBoard")(options);
    await settle();
  };
  const panel = () => root.querySelector(".dispensing-detail");
  let rows = [done], read = done, destination;
  try {
    Object.assign(model, {enabled: true, scope: "mine", scopeResolved: {patients: [17]}, readOnly: true});
    sandbox.setScreen = (screen, options) => {destination = [screen, options];};
    sandbox.api = async (route, params) => {
      calls.push([route, {...params}]);
      if (route === visit) return {visits: {"41": rows}};
      if (route === "hc/pharmacy/episodes") return {items: [{episode_id: 52, visit_id: 42}]};
      if (route === detail) return {record: read, prescription: {patient_id: 17, prescription_id: read.prescription_id, lines: []}};
      throw new Error("unrelated read");
    };
    await open();
    assert.deepEqual(calls, [[visit, {visit_ids: "41"}], [detail, {id: 8}]]);
    assert.match(content(panel()), /セット完了/);
    assert.match(content(panel()), /閲覧のみ/);
    assert.equal(button(root, "完了"), null);
    await button(root, "一覧に戻る").onclick();
    assert.equal(document.activeElement, root.querySelector(".dispensing-entry"));
    assert.equal(button(root, "絞り込み解除").getAttribute("aria-label"), "訪問の絞り込み解除");
    assert.equal(button(root, "一覧を更新").getAttribute("aria-label"), "調剤指図の一覧を更新");
    await button(root, "絞り込み解除").onclick();
    assert.deepEqual(destination, ["pharmacy.dispensing", undefined]);

    rows = [done, second];
    await open({...target, order: null});
    assert.equal(root.querySelectorAll(".dispensing-entry").length, 2);
    assert.equal(calls.length, 1, "let the operator select between orders");
    read = second;
    const entry = root.querySelectorAll(".dispensing-entry").find(node => content(node).includes("指図 12"));
    await entry.onclick();
    assert.deepEqual(calls.at(-1), [detail, {id: 12}]);
    assert.match(content(panel()), /合成 花子/);
    rows = [second];
    await open();
    assert.equal(calls.length, 1, "do not auto-open a replacement order");
    assert.match(content(root), /指図が変わりました/);
    model.scopeResolved = {patients: []};
    await root.querySelector(".dispensing-entry").onclick();
    assert.equal(calls.length, 1, "a scope change must not read the prior patient's detail");
    model.scopeResolved = {patients: [17]};

    rows = [done];
    for (const change of [{visit_id: 42}, {patient_id: 18}, {prescription_id: 27}, {status: "cancelled"}]) {
      read = {...done, ...change, patient_name: "合成 別人"};
      await open();
      assert.equal(calls.length, 2);
      assert.doesNotMatch(content(panel()), /合成 別人/);
      assert.ok(button(panel(), "再読込") || button(panel(), "一覧を更新"));
    }
    rows = [{...done, patient_id: 19, patient_name: "合成 範囲外"}];
    await open();
    assert.equal(calls.length, 1);
    assert.doesNotMatch(content(root), /合成 範囲外/);
    model.scopeResolved = {patients: []};
    await open();
    assert.deepEqual(calls, []);
    assert.match(content(root), /表示範囲/);

    // Moving the order to another visit still affects the list after the detail closes.
    model.scopeResolved = {patients: [17]};
    model.readOnly = false;
    rows = [done];
    read = done;
    await open();
    let confirmation;
    sandbox.reviewAction = request => {confirmation = request; return false;};
    await button(panel(), "セット確認表").onclick();
    assert.deepEqual(Array.from(confirmation.fields.slice(-2), pair => [...pair]),
      [["関連訪問", "訪問ID 41"], ["配達予定日", row.due_on || "未定"]]);
    async function leaveWhileSaving() {
      const section = await openSchedule(root);
      const related = section.querySelector("select");
      related.value = "52";
      related.selectedOptions = [related.children[1]];
      related.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
      section.querySelector("input").validity = {valid: true};
      let finish;
      sandbox.reviewAction = () => true;
      sandbox.hcPost = () => new Promise(resolve => {finish = resolve;});
      const saving = button(section, "予定を保存").onclick();
      await settle();
      const oldAction = panel().querySelector(".record-operations");
      await button(panel(), "一覧に戻る").onclick();
      assert.equal(panel().children.length, 0);
      // The DOM shim does not disconnect descendants removed by replaceChildren().
      oldAction.isConnected = false;
      assert.equal(document.activeElement, root.querySelector(".dispensing-entry"));
      return async () => {
        rows = [];
        read = {...done, visit_id: 42};
        finish({record: read});
        await saving;
        await settle();
      };
    }
    const complete = await leaveWhileSaving();
    await complete();
    assert.equal(root.querySelectorAll(".dispensing-entry").length, 0);
    assert.equal(panel().children.length, 0);
    assert.equal(document.activeElement, button(root, "絞り込み解除"));

    for (const closeAgain of [false, true]) {
      rows = [done];
      read = done;
      await open();
      const finish = await leaveWhileSaving();
      const reads = () => calls.filter(([path]) => path === detail).length;
      const before = reads();
      const reopening = root.querySelector(".dispensing-entry").onclick();
      await settle();
      assert.equal(reads(), before, "do not read the old visit while its change is in flight");
      assert.equal(button(panel(), "セット確認表"), null);
      if (closeAgain) await button(panel(), "一覧に戻る").onclick();
      await finish();
      await reopening;
      assert.equal(reads(), before + (closeAgain ? 0 : 1));
      if (closeAgain) assert.equal(panel().children.length, 0);
      else assert.match(content(panel()), /この訪問の指図か確認できませんでした/);
      assert.equal(root.querySelectorAll(".dispensing-entry").length, 0);
      assert.equal(button(panel(), "セット確認表"), null);
    }
  } finally {Object.assign(sandbox, saved); Object.assign(model, prior);}
}

async function checkScheduleDraft(root, filter, row) {
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const other = {...row, order_id: 9, prescription_id: 24, patient_id: 18, patient_name: "合成 二郎"};
  const dialogs = [], opened = [];
  let discard = false, writes = 0, visits = 0, fail;
  try {
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: [row, other]};
      if (route.endsWith("/episodes")) visits++;
      if (route.endsWith(".order")) {
        opened.push(params.id);
        if (params.id === other.order_id) return {record: other, prescription: {patient_id: 18, prescription_id: 24, lines: []}};
      }
      return saved.api(route, params);
    };
    sandbox.reviewAction = async ({title}) => {
      dialogs.push(title);
      return title === "関連訪問と配達予定を変更" || discard;
    };
    sandbox.hcPost = async () => {
      writes++;
      if (writes === 1) return new Promise((_, reject) => {
        fail = () => reject(Object.assign(new Error("合成の一時エラー"), {code: "unavailable"}));
      });
      throw Object.assign(new Error("合成の競合"), {code: "version_conflict"});
    };
    await button(root, "更新").onclick();
    await settle();
    const [first, next] = root.querySelectorAll(".dispensing-entry");
    await first.onclick();
    const schedule = await openSchedule(root);
    const visit = schedule.querySelector("select"), date = schedule.querySelector("input");
    const change = control => control.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    change(visit);
    assert.ok(sandbox.hasEditors(root));
    date.value = "2026-11-23";
    date.validity = {valid: true};
    change(date);
    schedule.open = false;
    await schedule.ontoggle();
    schedule.open = true;
    await schedule.ontoggle();
    assert.equal(visits, 1);
    assert.equal(schedule.querySelector("input"), date);
    assert.equal(schedule.querySelector("select").value, "42");
    assert.deepEqual(dialogs, []);
    const previous = filter.value, day = root.querySelector("input");
    filter.value = "ready";
    await filter.onchange();
    assert.equal(filter.value, previous);
    day.value = "2026-11-24";
    await day.onchange();
    assert.equal(day.value, "");
    for (const target of [next, button(root, "一覧に戻る"), button(root, "更新"), button(root, "処方から起こす")]) {
      await target.onclick();
      assert.equal(document.activeElement, visit);
      assert.equal(root.querySelector(".dispensing-detail").querySelector("input"), date);
    }
    assert.deepEqual(dialogs, Array(6).fill("未保存の入力があります"));
    assert.deepEqual(opened, [8]);
    assert.equal(first.getAttribute("aria-current"), "true");
    schedule.open = false;
    await schedule.ontoggle();
    await button(root, "完了").onclick();
    for (const title of ["作業確認表", "セット確認表"]) await button(root, title).onclick();
    assert.deepEqual(dialogs, Array(6).fill("未保存の入力があります"), "do not offer printing stale schedules");
    const resume = "予定の変更に戻る";
    // Real HTML elements expose uppercase tagName. The harness retains the creation spelling.
    assert.equal(schedule.tagName.toUpperCase(), "DETAILS");
    schedule.tagName = "DETAILS";
    assert.equal(findAll(root, node => node.tagName === "button" && node.textContent === resume).length, 1);
    assert.equal(document.activeElement, button(root, resume));
    button(root, resume).onclick();
    assert.equal(schedule.open, true);
    assert.equal(document.activeElement, visit);
    assert.equal(visits, 1);
    visit.value = "";
    visit.selectedOptions = [visit.children[0]];
    change(visit);
    button(root, resume).onclick();
    assert.equal(document.activeElement, date);
    const savedDate = date.value;
    date.value = row.due_on || "";
    change(date);
    assert.equal(button(root, resume), null);
    assert.equal(sandbox.hasEditors(root), false);
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    change(visit);
    date.value = savedDate;
    change(date);
    assert.equal(writes, 0);
    const pending = button(root, "予定を保存").onclick();
    await settle();
    assert.equal(writes, 1);
    await button(root, "一覧に戻る").onclick();
    assert.equal(dialogs.at(-1), "保存結果を確認しています");
    fail();
    await pending;
    assert.equal(date.closest("fieldset").disabled, false);
    assert.equal(date.value, "2026-11-23");
    assert.ok(sandbox.hasEditors(root));
    await button(root, "予定を保存").onclick();
    assert.equal(writes, 2);
    await button(root, "画面を読み直す").onclick();
    assert.equal(dialogs.at(-1), "未保存の入力があります");
    assert.equal(date.value, "2026-11-23");
    assert.ok(sandbox.hasEditors(root));
    assert.deepEqual(opened, [8]);
    discard = true;
    await button(root, "画面を読み直す").onclick();
    assert.deepEqual(opened, [8, 8]);
    assert.equal(sandbox.hasEditors(root), false);
    const another = (await openSchedule(root)).querySelector("input");
    assert.equal(another.value, row.due_on);
    another.value = row.due_on ? "" : "2026-11-25";
    change(another);
    assert.ok(sandbox.hasEditors(root));
    await next.onclick();
    assert.deepEqual(opened, [8, 8, 9]);
    assert.match(content(root.querySelector(".dispensing-detail")), /合成 二郎/);
    assert.equal(sandbox.hasEditors(root), false);
    const count = dialogs.length;
    await button(root, "一覧に戻る").onclick();
    assert.equal(dialogs.length, count);
    assert.equal(document.activeElement, next);
    // A save can finish while the operator is still deciding whether to move.
    for (const move of ["order", "filter-cancel", "filter-accept"]) {
      const before = filter.value;
      const [start, destination] = root.querySelectorAll(".dispensing-entry");
      await start.onclick();
      const edit = await openSchedule(root);
      const related = edit.querySelector("select");
      related.selectedOptions = [related.children[0]];
      const field = edit.querySelector("input");
      field.validity = {valid: true};
      field.value = "2026-12-19";
      change(field);
      let finish, answer;
      sandbox.hcPost = () => new Promise(resolve => {finish = resolve;});
      sandbox.reviewAction = ({title}) => title === "関連訪問と配達予定を変更" ? true :
        new Promise(resolve => {answer = resolve;});
      const saving = button(edit, "予定を保存").onclick();
      await settle();
      if (move !== "order") filter.value = "ready";
      const switching = move === "order" ? destination.onclick() : filter.onchange();
      assert.equal(typeof answer, "function");
      finish({record: row});
      await settle();
      assert.equal(root.querySelector(".dispensing-detail").querySelector("input"), field,
        "keep the selection until the leave prompt is answered");
      answer(move !== "filter-cancel");
      await Promise.all([saving, switching]);
      await settle();
      assert.equal(filter.value, move === "filter-accept" ? "ready" : before);
      const detail = root.querySelector(".dispensing-detail");
      if (move === "filter-accept") assert.equal(detail.children.length, 0);
      else assert.ok(content(detail).includes(move === "order" ? other.patient_name : row.patient_name));
      if (button(root, "一覧に戻る")) await button(root, "一覧に戻る").onclick();
    }
  } finally {Object.assign(sandbox, saved);}
}

async function checkDispensingBoard() {
  const run = code => vm.runInContext(code, sandbox);
  const model = run("hc"), shell = run("shell");
  const saved = {api: sandbox.api, hcMain: sandbox.hcMain, hcScreen: sandbox.hcScreen,
    reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const prior = {actor: model.actor, scope: model.scope, staff: model.staff, patients: model.patients, people: model.people,
    meta: model.meta, readOnly: model.readOnly, enabled: model.enabled, scopeResolved: model.scopeResolved};
  const heading = shell.heading, root = document.createElement("div"), reads = [], posts = [];
  document.body.append(root);
  try {
    const pharmacist = {staff_id: 1, active: true, name: "合成 職員", qualifications: ["pharmacy.pharmacist"]};
    Object.assign(model, {actor: 1, scope: "all", staff: [pharmacist], readOnly: false,
      meta: {...model.meta, write_level: "clinical_confirm"},
      patients: [], people: []});
    shell.heading = () => {};
    sandbox.hcScreen = () => () => true;
    sandbox.hcMain = node => root.replaceChildren(node);
    const today = run("siteToday()");
    const row = {order_id: 8, prescription_id: 23, patient_id: 17, patient_name: "合成 花子", issued_on: "2026-11-20", kind: "regular",
      current_digest: "synthetic", priority: "urgent", due_on: today, status: "open", step: "input", version: 1,
      assignee: null, started: false, events: [], workers: [1]};
    sandbox.api = async (route, params) => {
      reads.push([route, {...params}]);
      if (route.endsWith(".board")) return {items: [{...row}]};
      if (route.endsWith("/episodes")) return {items: [{episode_id: 42, visit_id: 34}]};
      return {record: {...row}, prescription: {patient_id: 17, prescription_id: 23, lines: []}, allow_exception: false};
    };
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => {
      posts.push([op, body]);
      row.step = "packaging"; row.version++;
      return {record: {...row}};
    };
    run("showDispensingBoard()");
    await settle();
    const select = find(root, node => node.tagName === "select");
    select.value = "input"; select.onchange(); await settle();
    assert.equal(reads.at(-1)[1].step, "input");
    const open = () => find(root, node => node.tagName === "button" && content(node).includes("合成 花子"));
    const first = open();
    assert.match(content(first), /至急/);
    assert.match(content(first), /配達 .*今日/s);
    assert.doesNotMatch(content(first), /作業中/);
    assert.equal(first.getAttribute("aria-current"), null);
    first.click(); await settle();
    assert.equal(first.getAttribute("aria-current"), "true");
    const done = button(root, "完了");
    assert.equal(done.type, "button");
    done.focus(); done.click(); await settle();
    assert.equal(posts[0][0], "pharmacy/dispensing.step");
    assert.deepEqual({...posts[0][1]}, {id: 8, expected_version: 1, expected_digest: "synthetic", step: "input", action: "done"});
    assert.match(content(document.activeElement), /一包化/);
    assert.ok(button(root, "一包化なし・対象外"));
    const schedule = await openSchedule(root);
    const visit = find(schedule, node => node.tagName === "select");
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    visit.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
    const delivery = find(schedule, node => node.type === "date");
    delivery.value = "2026-11-22";
    delivery.validity = {valid: true};
    delivery.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
    assert.ok(sandbox.hasEditors(root));
    button(schedule, "予定を保存").click();
    await settle();
    assert.equal(sandbox.hasEditors(root), false);
    assert.equal(posts[1][0], "pharmacy/dispensing.schedule");
    assert.equal(posts[1][1].episode_id, 42);
    assert.equal(posts[1][1].due_on, "2026-11-22");
    // The list was rebuilt after each save, so closing returns to the same order in the new list.
    first.isConnected = false;  // the synthetic DOM keeps replaced nodes connected
    button(root, "一覧に戻る").click();
    assert.notEqual(open(), first);
    assert.equal(document.activeElement, open());
    await checkScheduleDraft(root, select, row);
    assert.equal(open().getAttribute("aria-current"), null);
    Object.assign(row, {step: "audit", priority: "normal", due_on: run("shiftDay")(today, -1), assignee: 1, started: true});
    select.value = "audit"; select.onchange(); await settle();
    const card = open();
    assert.match(content(card), /作業中/);
    assert.match(content(card), /合成 職員/);
    assert.match(content(card), /予定日を過ぎています/);
    assert.doesNotMatch(content(card), /至急|今日/);
    card.click(); await settle();
    assert.equal(findAll(root, node => node.tagName === "legend").length, 5);
    assert.match(content(root), /薬袋・ラベル/);
    assert.doesNotMatch(content(root), /再確認の時刻/);
    assert.equal(button(root, "完了"), null);
    assert.match(content(root), /入力や一包化を担当していない薬剤師/);
    assert.equal(findAll(root, node => node.tagName === "legend").every(legend => legend.closest("fieldset").disabled), true);
    // Choosing an operator in a normal launch is not a signed-in session.
    row.started = false;
    row.workers = [2];
    model.meta.write_level = "nonclinical_write";
    card.click(); await settle();
    assert.match(content(root), /常駐.*ログイン/);
    for (const label of ["始める", "完了", "差し戻す"]) assert.equal(button(root, label), null);
    assert.equal(findAll(root, node => node.tagName === "legend").length, 0);
    assert.ok(button(root, "作業確認表"));
    assert.ok(button(root, "調剤しない（指図を取り消す）"));
    model.meta.write_level = "clinical_confirm";
    pharmacist.qualifications = [];
    card.click(); await settle();
    assert.match(content(root), /薬剤師/);
    assert.equal(button(root, "始める"), null);
    assert.equal(button(root, "差し戻す"), null);
    pharmacist.qualifications = ["pharmacy.pharmacist"];
    card.click(); await settle();
    assert.ok(button(root, "始める") && button(root, "完了") && button(root, "差し戻す"));
    assert.equal(findAll(root, node => node.tagName === "legend").length, 5);
    assert.equal(posts.length, 2);
    assert.doesNotMatch(JSON.stringify(reads), /合成/);
    button(root, "一覧に戻る").click();
    assert.equal(document.activeElement, card);
    Object.assign(row, {step: "set", status: "ready", changed: true, stale: true, assignee: null, started: false});
    card.click(); await settle();
    assert.match(content(root), /処方の内容が変わりました/);
    assert.ok(button(root, "新しい内容で続ける") && button(root, "取り外しを記録") && button(root, "差し戻す"));
    assert.equal(button(root, "作業確認表"), null);
    row.voided = true;
    card.click(); await settle();
    assert.match(content(root), /処方が取り消されました/);
    assert.ok(button(root, "取り外しを記録"));
    assert.equal(button(root, "差し戻す"), null);
    assert.equal(button(root, "新しい内容で続ける"), null);
    Object.assign(row, {step: "packaging", status: "open", changed: false, voided: false, stale: false, assignee: null, started: false});
    const linked = () => run("showDispensingBoard({patient: 17, prescription: 23})");
    const board = "hc/pharmacy/dispensing.board", order = "hc/pharmacy/dispensing.order";
    const initial = {status: "open", offset: 0, focus_patient: 17, focus_prescription: 23};
    const standalone = {patient: 17, prescription: 23, active: "1"};
    reads.length = 0;
    linked();
    await settle();
    // Older servers return no focus result. The listing cannot substitute for the exact lookup.
    assert.deepEqual(reads, [[board, initial], [board, standalone], [order, {id: 8}]]);
    assert.ok(button(root, "一包化なし・対象外"));
    assert.ok(button(root, "調剤しない（指図を取り消す）"));
    assert.equal(button(root, "指図を作成"), null);
    assert.equal(reads.at(-1)[1].id, 8);
    const regularRead = sandbox.api;
    let listing = async () => ({items: [], more: true, focus_order_id: 8});
    sandbox.api = async (route, params) => {
      if (route !== board || !params.focus_patient) return regularRead(route, params);
      reads.push([route, {...params}]);
      return listing();
    };
    reads.length = 0;
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [order, {id: 8}]]);
    assert.ok(button(root, "一包化なし・対象外"));
    model.meta.write_level = "read_only";
    reads.length = 0;
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [order, {id: 8}]]);
    assert.match(content(root), /閲覧のみ/);
    for (const label of ["処方から起こす", "完了", "一包化なし・対象外", "作業確認表", "調剤しない（指図を取り消す）"]) {
      assert.equal(button(root, label), null);
    }
    assert.ok(button(root, "一覧に戻る"));
    reads.length = 0;
    listing = async () => ({items: [], focus_order_id: null});
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial]]);
    assert.match(content(root), /新しい指図は作成できません/);

    reads.length = 0;
    listing = async () => {throw new Error("synthetic");};
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [board, standalone], [order, {id: 8}]]);
    assert.match(content(root), /一覧を取得できませんでした/);
    assert.ok(button(root, "一覧に戻る"));

    // An explicit refresh supersedes the prescription link, even if its response arrives last.
    let resolve;
    reads.length = 0;
    listing = () => new Promise(done => {resolve = done;});
    linked();
    button(root, "更新").click();
    resolve({items: [], focus_order_id: 8});
    await settle();
    assert.deepEqual(reads, [[board, initial], [board, {status: "open", offset: 0}]]);
    assert.equal(button(root, "一覧に戻る"), null);

    reads.length = 0;
    linked();
    Object.assign(model, {enabled: true, scope: "mine", scopeResolved: {patients: []}});
    resolve({items: [{...row}], focus_order_id: 8});
    await settle();
    assert.deepEqual(reads, [[board, initial]]);
    assert.match(content(root), /表示範囲を確認してください/);
    assert.doesNotMatch(content(root), /合成 花子/);
    linked();
    await settle();
    assert.deepEqual(reads.slice(1), [[board, {status: "open", offset: 0}]]);
    model.scope = "all";

    listing = async () => ({items: [], focus_order_id: 8});
    row.prescription_id = 24;
    linked();
    await settle();
    assert.match(content(root), /指図を取得できませんでした/);
    assert.doesNotMatch(content(root), /合成 花子/);
    row.prescription_id = 23;
    button(root, "再読込").click();
    await settle();
    assert.match(content(root), /合成 花子/);

    model.meta.write_level = "clinical_confirm";
    reads.length = 0;
    listing = async () => ({items: [], focus_order_id: null});
    const combinedRead = sandbox.api;
    const prescriptions = "hc/pharmacy/prescriptions";
    sandbox.api = (route, params) => {
      if (route !== prescriptions) return combinedRead(route, params);
      reads.push([route, {...params}]);
      return new Promise(done => {resolve = done;});
    };
    linked();
    await settle();
    assert.deepEqual(reads, [[board, initial], [prescriptions, {patient: 17, id: 23}], ["hc/pharmacy/episodes", {patient: 17}]]);
    model.scope = "mine";
    resolve({items: [{patient_id: 17, prescription_id: 23, lines: []}]});
    await settle();
    assert.match(content(root), /表示範囲を確認してください/);
    assert.equal(button(root, "指図を作成"), null);
    assert.equal(posts.length, 2);
    await checkVisitOrders(run, model, root, row);
  } finally {
    root.remove(); shell.heading = heading; Object.assign(sandbox, saved); Object.assign(model, prior);
  }
}
async function checkRegistrationLink() {
  const original = sandbox.rxEntry;
  let saved;
  const row = {patient_id: 17, prescription_id: 23, copied_from: 9};
  const label = "登録した処方を調剤ボードで開く";
  try {
    sandbox.rxEntry = (_, reload) => {saved = reload; return document.createElement("div");};
    const history = sandbox.rxHistory(17, () => true, null, async () => ({items: [row]}));
    await settle();
    await saved(row);
    assert.equal(button(history, label), null);
    await saved(row, {remaining: []});
    assert.equal(button(history, label), null);
    await saved({...row, prescription_id: 24}, {registered: true});
    assert.ok(button(history, label));
  } finally {sandbox.rxEntry = original;}
}
const edit = (field, value) => {
  field.value = value;
  field.dispatchEvent(new sandbox.Event("change", {bubbles: true}));
};
async function withDispensingDraft(test) {
  const run = code => vm.runInContext(code, sandbox);
  const model = run("hc"), shell = run("shell"), prior = {...model};
  const saved = {api: sandbox.api, hcMain: sandbox.hcMain, reviewAction: sandbox.reviewAction,
    hcPost: sandbox.hcPost, readPatientRows: sandbox.readPatientRows};
  const heading = shell.heading, root = document.createElement("div");
  const row = {order_id: 8, prescription_id: 23, patient_id: 17, patient_name: "合成 花子", issued_on: "2026-11-20",
    kind: "regular", current_digest: "synthetic", priority: "normal", status: "open", step: "audit", version: 1,
    started: false, events: [], workers: [2]};
  const rx = id => ({patient_id: 17, prescription_id: id, issued_on: "2026-11-20", version: 3, lines: []});
  const h = {root, model, row, rx, posts: [], reads: [], reviews: [], discard: false,
    page: () => ({items: [rx(23), rx(24)], more: false}), write: () => ({record: {...row}})};
  document.body.append(root);
  try {
    Object.assign(model, {actor: 1, scope: "all", enabled: true, readOnly: false, meta: {...model.meta, write_level: "clinical_confirm"},
      staff: [{staff_id: 1, active: true, name: "合成 職員", qualifications: ["pharmacy.pharmacist"]}], patients: [], people: []});
    shell.heading = () => {};
    sandbox.hcMain = node => root.replaceChildren(node);
    sandbox.readPatientRows = async () => [{patient_id: 17, name: "合成 花子", status: "active"}];
    sandbox.api = async (route, params) => {
      if (route.endsWith(".board")) return {items: [{...row}]};
      if (route.endsWith(".order")) return {record: {...row}, prescription: rx(row.prescription_id), allow_exception: false};
      if (route.endsWith("/episodes")) return {items: []};
      if (route.endsWith("/prescriptions")) {h.reads.push({...params}); return h.page(params.offset || 0);}
      throw new Error("unexpected read " + route);
    };
    sandbox.reviewAction = async review => {
      h.reviews.push(review);
      return ["未保存の入力があります", "保存結果を確認しています"].includes(review.title) ? h.discard : true;
    };
    sandbox.hcPost = async (op, body) => {h.posts.push([op, body]); return h.write(body);};
    run("showDispensingBoard()");
    await settle();
    h.detail = root.querySelector(".dispensing-detail");
    h.create = async () => {
      await button(root, "処方から起こす").onclick();
      await settle();
      const patient = h.detail.querySelector("select");
      patient.value = "17";
      patient.onchange();
      await settle();
    };
    await test(h);
  } finally {
    for (const editor of sandbox.editingControls(root)) sandbox.trackEditor(editor, false);
    root.remove();
    shell.heading = heading;
    Object.assign(sandbox, saved);
    Object.assign(model, prior);
  }
}

async function checkAuditDraft() {
  await withDispensingDraft(async ({root, detail, row, posts, reviews, model}) => {
    await root.querySelector(".dispensing-entry").onclick();
    const results = detail.querySelectorAll(".cards").filter(item => item.tagName === "fieldset");
    assert.equal(results.length, 5);
    for (const item of results) {
      const [result, person] = item.querySelectorAll("select");
      edit(result, "done");
      edit(person, "1");
    }
    row.started = true;
    row.version++;
    await button(detail, "始める").onclick();
    await settle();
    assert.equal(posts[0][1].action, "start");
    assert.equal(posts[0][1].checks, undefined);
    assert.match(reviews[0].description, /「完了」で記録/);
    assert.equal(detail.querySelector(".cards").querySelector("select").value, "done", "starting must keep audit results");
    assert.ok(sandbox.hasEditors(detail));
    await button(detail, "一覧に戻る").onclick();
    assert.equal(reviews.at(-1).title, "未保存の入力があります");
    assert.equal(document.activeElement, results[0].querySelector("select"));
    const schedule = await openSchedule(root), visit = schedule.querySelector("select"), day = schedule.querySelector("input");
    visit.selectedOptions = [visit.children[0]];
    day.validity = {valid: true};
    edit(day, "2026-11-26");
    await button(detail, "完了").onclick();
    button(detail, "予定の変更に戻る").click();
    assert.equal(document.activeElement, day);
    row.due_on = day.value;
    row.version++;
    await button(schedule, "予定を保存").onclick();
    assert.equal(posts[1][0], "pharmacy/dispensing.schedule");
    assert.equal(detail.querySelector(".cards").querySelector("select").value, "done");
    const review = sandbox.reviewAction;
    sandbox.reviewAction = () => {model.meta.write_level = "nonclinical_write"; return true;};
    await button(detail, "完了").onclick();
    assert.equal(posts.length, 2, "lost permission during review");
    assert.ok(sandbox.hasEditors(detail));
    model.meta.write_level = "clinical_confirm";
    sandbox.reviewAction = review;
    row.step = "stapling";
    row.version++;
    await button(detail, "完了").onclick();
    assert.equal(posts.length, 3);
    assert.equal(posts[2][1].expected_version, 3);
    assert.equal(Object.keys(posts[2][1].checks).length, 5);
    assert.equal(posts[2][1].checks.patient.staff_id, 1);
    assert.equal(reviews.at(-1).title, "監査を完了");
    assert.equal(sandbox.hasEditors(detail), false);
  });
}

async function checkOrderDraft() {
  await withDispensingDraft(async h => {
    await h.create();
    const picker = h.detail.querySelector("select");
    picker.value = "23";
    await picker.onchange();
    const editor = h.detail.querySelector(".record-actions"), visit = editor.querySelectorAll("select")[2];
    visit.selectedOptions = [visit.children[0]];
    let finish;
    h.write = () => new Promise(resolve => {finish = () => resolve({record: {...h.row}});});
    const sent = button(editor, "指図を作成").onclick();
    await settle();
    picker.value = "24";
    await picker.onchange();
    assert.equal(h.reviews.at(-1).title, "保存結果を確認しています", "unchanged defaults are still being saved");
    assert.equal(picker.value, "23");
    assert.equal(h.posts.length, 1);
    finish();
    await sent;
    assert.equal(sandbox.hasEditors(h.root), false);
  });
  await withDispensingDraft(async h => {
    await h.create();
    const picker = h.detail.querySelector("select");
    const pick = id => {picker.value = String(id); return picker.onchange();};
    await pick(23);
    const editor = h.detail.querySelector(".record-actions");
    const priority = editor.querySelectorAll("select")[1], day = editor.querySelector("input");
    edit(priority, "urgent");
    edit(day, "2026-11-26");
    await pick(24);
    assert.equal(picker.value, "23", "declining a change keeps the selected prescription");
    await button(h.root, "患者を選び直す").onclick();
    assert.equal(h.detail.querySelector(".record-actions"), editor);
    assert.equal(day.value, "2026-11-26");
    assert.equal(document.activeElement, priority);
    assert.equal(h.reviews.length, 2);
    h.discard = true;
    await pick(24);
    assert.equal(picker.value, "24");
    assert.notEqual(h.detail.querySelector(".record-actions"), editor);
    assert.equal(h.detail.querySelector(".record-actions").querySelectorAll("select")[1].value, "normal");
    assert.equal(sandbox.hasEditors(h.root), false);
    assert.equal(h.posts.length, 0);
    const selected = h.detail.querySelector(".record-actions"), visit = selected.querySelectorAll("select")[2];
    visit.selectedOptions = [visit.children[0]];
    edit(selected.querySelector("input"), "2026-12-01");
    h.row.prescription_id = 24;
    h.discard = false;
    const save = button(selected, "指図を作成");
    await Promise.all([save.onclick(), save.onclick()]);
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0][1].prescription, 24);
    assert.equal(h.posts[0][1].due_on, "2026-12-01");
    assert.equal(h.reviews.at(-1).title, "調剤の指図を確認");
    assert.equal(sandbox.hasEditors(h.root), false);
    assert.ok(button(h.detail, "始める"));
  });
}

async function checkOlderDispensingPrescriptions() {
  await withDispensingDraft(async h => {
    const skipped = Array.from({length: 20}, (_, i) => ({...h.rx(i + 30),
      ...(i % 2 ? {voided_at: 1} : {lines: [{unreadable_direction: true}]})}));
    let finish;
    h.page = offset => offset ? new Promise(resolve => {finish = resolve;}) :
      {items: skipped, more: true, history_revision: "40"};
    await h.create();
    const more = button(h.detail, "以前の処方を表示");
    assert.doesNotMatch(content(h.detail), /起票できる処方がありません/);
    assert.match(content(h.detail), /未取得/);
    const pending = more.onclick();
    await more.onclick();
    assert.deepEqual(h.reads, [{patient: 17}, {patient: 17, offset: 20}]);
    finish({items: [h.rx(23), h.rx(23)], more: true, history_revision: "40"});
    await pending;
    const picker = h.detail.querySelector("select");
    assert.deepEqual(picker.options.map(option => option.value), ["", "23"]);
    picker.value = "23";
    await picker.onchange();
    const day = h.detail.querySelector(".record-actions").querySelector("input");
    edit(day, "2026-11-26");
    h.page = () => {throw new Error("合成の読込エラー");};
    await more.onclick();
    assert.match(content(h.detail), /読み込めませんでした/);
    h.page = () => ({items: [h.rx(23), h.rx(12)], more: false, history_revision: "40"});
    await more.onclick();
    assert.deepEqual(h.reads.slice(-2).map(params => params.offset), [22, 22]);
    assert.deepEqual(picker.options.map(option => option.value), ["", "23", "12"]);
    assert.equal(button(h.detail, "以前の処方を表示"), null);
    assert.equal(picker.value, "23");
    assert.equal(h.detail.querySelector(".record-actions").querySelector("input"), day);
    assert.ok(sandbox.hasEditors(h.detail));
    assert.equal(h.posts.length, 0);
  });
}

async function checkDispensingPageChanges() {
  await withDispensingDraft(async h => {
    let finish;
    h.page = offset => offset ? new Promise(resolve => {finish = resolve;}) :
      {items: [h.rx(23)], more: true, history_revision: "4"};
    await h.create();
    const more = button(h.detail, "以前の処方を表示"), picker = h.detail.querySelector("select");
    const pending = more.onclick();
    h.model.actor = 2;
    finish({items: [h.rx(22)], more: true, history_revision: "4"});
    await pending;
    h.model.actor = 1;
    assert.deepEqual(picker.options.map(option => option.value), ["", "23"]);
    const mismatch = more.onclick();
    finish({items: [{...h.rx(21), patient_id: 18}], more: true, history_revision: "4"});
    await mismatch;
    assert.match(content(h.detail), /照合できません/);
    const changed = more.onclick();
    finish({items: [h.rx(20)], more: false, history_revision: "5"});
    await changed;
    assert.match(content(h.detail), /処方歴が変わりました/);
    assert.deepEqual(picker.options.map(option => option.value), ["", "23"]);
    await button(h.detail, "もう一度読み込む").onclick();
    const stale = button(h.detail, "以前の処方を表示").onclick();
    await button(h.detail, "患者を選び直す").onclick();
    finish({items: [h.rx(19)], more: false, history_revision: "4"});
    await stale;
    assert.match(content(h.detail), /患者を探す/);
    assert.doesNotMatch(content(h.detail), /処方 19/);
  });
}

module.exports = [whenPharmacy(direct(checkDispensingBoard)), whenPharmacy(direct(checkRegistrationLink)),
  ...[checkAuditDraft, checkOrderDraft, checkOlderDispensingPrescriptions, checkDispensingPageChanges]
    .map(check => whenPharmacy(collected(check.name, check)))];
