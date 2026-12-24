"use strict";
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {direct, whenPharmacy} = require("../registry");

async function checkDispensingBoard() {
  const run = code => vm.runInContext(code, sandbox);
  const model = run("hc"), shell = run("shell");
  const saved = {api: sandbox.api, hcMain: sandbox.hcMain, hcScreen: sandbox.hcScreen,
    reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const prior = {actor: model.actor, scope: model.scope, staff: model.staff, patients: model.patients, people: model.people,
    meta: model.meta, readOnly: model.readOnly};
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
      return {record: {...row}, prescription: {patient_id: 17, lines: []}, allow_exception: false};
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
    const schedule = find(root, node => node.tagName === "details" && content(node).includes("関連訪問と配達予定を変更"));
    schedule.open = true;
    await schedule.ontoggle();
    const visit = find(schedule, node => node.tagName === "select");
    visit.value = "42";
    visit.selectedOptions = [visit.children[1]];
    const delivery = find(schedule, node => node.type === "date");
    delivery.value = "2026-11-22";
    delivery.validity = {valid: true};
    button(schedule, "予定を保存").click();
    await settle();
    assert.equal(posts[1][0], "pharmacy/dispensing.schedule");
    assert.equal(posts[1][1].episode_id, 42);
    assert.equal(posts[1][1].due_on, "2026-11-22");
    // The list was rebuilt after each save, so closing returns to the same order in the new list.
    first.isConnected = false;  // the synthetic DOM keeps replaced nodes connected
    button(root, "一覧に戻る").click();
    assert.notEqual(open(), first);
    assert.equal(document.activeElement, open());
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
    run("showDispensingBoard({patient: 17, prescription: 23})");
    await settle();
    assert.ok(button(root, "一包化なし・対象外"));
    assert.ok(button(root, "調剤しない（指図を取り消す）"));
    assert.equal(button(root, "指図を作成"), null);
    assert.equal(reads.at(-1)[1].id, 8);
    model.meta.write_level = "read_only";
    run("showDispensingBoard({patient: 17, prescription: 23})");
    await settle();
    assert.match(content(root), /閲覧のみ/);
    for (const label of ["処方から起こす", "完了", "一包化なし・対象外", "作業確認表", "調剤しない（指図を取り消す）"]) {
      assert.equal(button(root, label), null);
    }
    assert.ok(button(root, "一覧に戻る"));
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
module.exports = [whenPharmacy(direct(checkDispensingBoard)), whenPharmacy(direct(checkRegistrationLink))];
