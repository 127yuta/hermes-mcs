"use strict";
// Today, assignment, meetings and notifications.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, tick} = require("../runtime");
const {collected} = require("../registry");

async function checkTodayVisitLine() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const visit = (id, start, attrs = {}) => ({visit_id: id, patient_id: id, patient_name: "合成 患者" + id, start_time: start,
    status: "planned", kind: "pharmacy.visit", visit_date: "2026-06-16", version: 1, created_at: 10, ...attrs});
  const text = (rows, now = "10:00") => run("visitsLeft")(rows, now).text;
  assert.equal(text([]), "今日の訪問予定はありません");
  assert.equal(text([visit(1, "09:30"), visit(2, "13:30"), visit(3, "11:30"), visit(4, null),
    visit(5, "10:10", {status: "done"}), visit(6, "10:20", {status: "cancelled"}), visit(7, "10:30", {kind: "pharmacy.task.collection"})]),
  "今日の訪問 残り 4件・予定時刻を過ぎた記録未確認 1件・この先の予定 11:30 合成 患者3さん", "done, cancelled and errands are not visits left");
  assert.equal(text([visit(1, "09:30", {progress: {phase: "onsite"}}), visit(2, "11:30")]),
    "今日の訪問 残り 2件・次は 11:30 合成 患者2さん", "a visit already in progress is not counted as unconfirmed");
  assert.equal(text([visit(7, "10:30", {kind: "pharmacy.task.collection"})]), "今日の訪問予定はありません");
  assert.equal(text([visit(1, "09:30", {status: "done"})]), "今日の訪問 残り 0件（実施 1件）");
  assert.equal(text([visit(1, "09:30", {progress: {phase: "planned"}}), visit(2, null)]),
    "今日の訪問 残り 2件・予定時刻を過ぎた記録未確認 1件", "no later time is not shown as a next visit");
  assert.equal(text([visit(2, null)]), "今日の訪問 残り 1件");
  assert.equal(text([visit(1, "09:30"), visit(1, "14:00", {visit_id: 2})]),
    "今日の訪問 残り 2件・予定時刻を過ぎた記録未確認 1件・この先の予定 14:00 合成 患者1さん",
    "same patient with past unconfirmed and future visits keeps both meanings");
  assert.match(text([visit(1, "11:00", {patient_name: "合成 同名"}), visit(2, "12:00", {patient_name: "合成 同名"})]),
    /合成 同名さん（患者ID 1）/);
  assert.match(text([visit(4, "14:00"), visit(5, "14:00"), visit(1, "10:00"), visit(2, "10:00"),
    visit(3, "10:00", {status: "done"}), visit(6, "10:00", {status: "cancelled"}), visit(7, "10:00", {kind: "pharmacy.task.collection"})]),
  /次は 10:00 合成 患者1さん・同時刻にほか1件$/, "only the earliest remaining time contributes to the number");

  const saved = {api: sandbox.api, setScreen: sandbox.setScreen}, home = run("hc"), before = {...home};
  const reads = [], moves = [], realNow = run("Date.now"), targets = [], days = [], checkReturns = [];
  let schedule = {visits: [visit(1, "23:59"), visit(2, "23:58")], events: []};
  try {
    Object.assign(home, {enabled: true, actor: 1, scope: "mine", scopeResolved: {patients: [1], projects: []}, todayKind: "", user: null,
      resident: false, todayPlaces: new Map(), meta: {...home.meta, visit_kinds: {}, modules: []}});
    run("Date.now = () => Date.UTC(2026, 5, 16, 2, 0)");
    sandbox.setScreen = (key, options) => {moves.push([key, options.date]); targets.push(options.todayTarget); checkReturns.push(options.checkReturn);};
    sandbox.api = async (kind, params) => {
      reads.push([kind, params?.date]);
      if (kind === "hc/schedule") {
        days.push({...params});
        if (schedule instanceof Error) throw schedule;
        return schedule;
      }
      return {items: [], acked_items: [], next_cursor: null, not_counted: []};
    };
    await run("showToday()"); await tick(); await tick();
    const line = () => byId("panel-view").querySelector(".today-visit-line");
    const shortcut = line().querySelector("button");
    assert.equal(shortcut.getAttribute("aria-label"), "今日の訪問 残り 1件・次は 23:59 合成 患者1さん。訪問予定を開く");
    assert.match(content(shortcut), /今日の訪問 残り 1件\s+次は 23:59\s+合成 患者1さん/, "only the current scope is counted");
    assert.doesNotMatch(content(line()), /患者2/);
    assert.deepEqual(reads.filter(([kind]) => kind === "hc/schedule"), [["hc/schedule", run("siteToday()")]], "one read for the day");
    assert.deepEqual(days, [{date: "2026-06-16", view: "board", scope: "mine", actor: 1}]);
    line().querySelector("button").onclick();
    assert.deepEqual(moves, [["visits", run("siteToday()")]]);
    assert.equal(targets[0].next.visit_id, 1);
    assert.equal(targets[0].allStaff, false);
    assert.equal(checkReturns[0].label, "今日に戻る");
    assert.doesNotMatch(JSON.stringify(targets[0]), /患者/);
    schedule = {visits: [visit(1, "11:30"), visit(1, "14:00", {visit_id: 3})]};
    await run("showToday()"); await tick(); await tick();
    const first = line().querySelector("button");
    assert.match(content(first), /次は 11:30/);
    assert.doesNotMatch(content(first), /患者ID/, "two visits to one patient are not two patients with the same name");
    const n = reads.length;
    run("Date.now = () => Date.UTC(2026, 5, 16, 2, 31); snapshotNote()");
    assert.equal(first, line().querySelector("button"), "the clock keeps keyboard focus on the same button");
    assert.match(content(first), /予定時刻を過ぎた記録未確認 1件[\s\S]*この先の予定 14:00/);
    assert.equal(reads.length, n, "same-day clock updates do not reread the schedule");
    schedule = {visits: [visit(1, "09:15", {visit_date: "2026-06-17"})]};
    run("Date.now = () => Date.UTC(2026, 5, 16, 15); snapshotNote(); snapshotNote()");
    await tick();
    assert.deepEqual(reads.slice(n), [["hc/schedule", "2026-06-17"]], "one new day in JST, one read");
    assert.match(content(line()), /次は 09:15/);
    home.scopeResolved = {patients: [], projects: []};
    line().querySelector("button").onclick();
    assert.equal(moves.length, 1);
    assert.doesNotMatch(content(line()), /患者1|09:15/);
    assert.equal(targets[0].current(), false);
    const late = visit(1, "12:00", {visit_date: "2026-06-17"});
    for (const failure of [new Error("合成の失敗"), {items: []}, {visits: [visit(1, "11:30")]},
      {visits: [late, late]}, {visits: [{...late, status: "unknown"}]}, {visits: [{...late, start_time: "25:00"}]},
      {visits: [{...late, kind: null}]}, {visits: [{...late, version: 0}]}, {visits: [{...late, created_at: null}]}]) {
      schedule = failure;
      await run("showToday()"); await tick(); await tick();
      assert.match(content(line()), /今日の訪問予定を読み込めませんでした/);
      assert.doesNotMatch(content(line()), /ありません|残り/, "a failed read is not a day without visits");
    }
    schedule = {visits: []};
    home.scopeResolved = null;
    await run("showToday()"); await tick();
    assert.match(content(line()), /今日の訪問予定を読み込めませんでした/, "an unresolved scope is not zero");
    home.scopeResolved = {patients: [], projects: []};
    await button(line(), "訪問予定を更新する").onclick(); await tick();
    assert.match(content(line()), /今日の訪問予定はありません/);
  } finally {run("Date").now = realNow; Object.assign(sandbox, saved); Object.assign(home, before);}
}

async function checkTodayOperator() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen, AbortController: sandbox.AbortController,
    openLinkedMessage: sandbox.openLinkedMessage}, focused = document.activeElement;
  const schedules = [], pages = [], opened = [], realNow = run("Date.now");
  const next = id => ({visit_id: id, patient_id: id, patient_name: "合成 訪問" + id, visit_date: run("siteToday()"),
    version: 1, created_at: 2, start_time: "23:59", status: "planned", kind: "pharmacy.visit"});
  try {
    sandbox.AbortController = AbortController;
    run("Date.now = () => Date.UTC(2026, 5, 16, 0)");
    Object.assign(home, {enabled: true, mode: "today", actor: null, scope: "all", scopeResolved: null,
      todayKind: "", user: null, resident: false, todayPlaces: new Map(), meta: {...home.meta, visit_kinds: {}, modules: []}});
    sandbox.api = async (kind, params, {signal} = {}) => {
      if (kind === "hc/schedule") return new Promise(resolve => schedules.push({resolve, signal}));
      if (kind !== "followups") return {items: [], acked_items: [], counts: {}};
      const page = params.cursor ? 2 : 1;
      pages.push(page);
      return {items: [{item_id: "item" + page, project_id: page, patient_name: "合成の例" + page, message_id: page,
        kind: "task", reason: "合成の確認"}], next_cursor: page === 1 ? "two" : null, counts: {task: 2}};
    };
    sandbox.openLinkedMessage = (project, message) => opened.push([project, message]);
    let target;
    sandbox.setScreen = (_, options) => {target = options.todayTarget;};
    const guest = run("todayPlace()");
    await run("showToday()"); await tick();
    const line = home.page.querySelector(".today-visit-line");
    assert.ok(home.page.querySelectorAll(".actor-restricted").includes(line));
    home.actor = 1;
    const old = line.refreshActor();
    home.actor = 2;
    const fresh = line.refreshActor();
    await tick();
    assert.equal(schedules.length, 3);
    assert.ok(schedules[0].signal.aborted && schedules[1].signal.aborted);
    schedules[2].resolve({visits: [next(21), next(22)]}); await fresh;
    schedules[1].resolve({visits: [next(11)]}); schedules[0].resolve({visits: [next(1)]});
    await old; await tick();
    assert.match(content(line), /合成 訪問21さん[\s\S]*同時刻にほか1件/);
    assert.doesNotMatch(content(line), /合成 訪問1|表示範囲が変わりました/);
    line.querySelector("button").onclick();
    assert.equal(target.next.visit_id, 21);
    assert.ok(target.allStaff);
    await button(home.page, "さらに表示").onclick(); await tick();
    home.page.querySelectorAll(".work-item-head")[1].onclick();
    assert.deepEqual(opened, [[2, 2]]);
    assert.deepEqual([guest.pages, guest.opened], [1, null]);
    assert.equal(run("todayPlace().opened"), "item2");
    assert.ok(run("todayLabels.size"));
    run("hcTurn()");
    assert.ok(target.current(), "navigation alone must not invalidate the visit target");
    assert.equal(run("todayLabels.size + todayNames.size"), 0, "the previous screen releases names and DOM callbacks");
    await run("showToday()"); await tick();
    assert.deepEqual(pages, [1, 2, 1, 2], "the new operator's reading position survives a return");
    assert.equal(document.activeElement, home.page.querySelectorAll(".work-item-head")[1]);
    home.actor = 1;
    assert.equal(target.current(), false);
    run("hcTurn()");
    schedules[3].resolve({visits: []}); await tick();
  } finally {
    run("Date").now = realNow;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.activeElement = focused;
  }
}

// A patient opened from a count beside the notices: the way back opens that count and stands on the patient again.
async function checkReturningToTally() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen}, focused = document.activeElement;
  const person = id => ({patient_id: id, patient: "合成患者" + id});
  let request, tallies = [{label: "合成の理由A", patients: [person(3), person(4)]}, {label: "合成の理由B", patients: [person(4)]}];
  try {
    Object.assign(home, {enabled: true, mode: "today", actor: 1, scope: "all", scopeResolved: null,
      todayKind: "", readOnly: false, todayPlaces: new Map()});
    sandbox.api = async kind => kind === "hc/notices" ? {items: [], acked_items: [], tallies} : {items: [], visits: []};
    sandbox.setScreen = (key, options) => {request = {key, ...options};};
    await run("showToday()"); await tick();
    home.page.querySelectorAll(".notice-group")[1].querySelector(".notice-patient").onclick();
    const {chartOrigin: target} = request;
    assert.deepEqual([request.key, target.patientId, target.tally], ["patients", 4, "合成の理由B"]);
    home.chartOrigin = target;
    const back = () => {
      const reading = run("showToday")({noticeTarget: target, focusHeading: true});
      document.getElementById("patient-name").focus();
      return reading;
    };
    await back();
    const groups = home.page.querySelectorAll(".notice-group");
    assert.equal(document.activeElement, groups[1].querySelector(".notice-patient"));
    assert.deepEqual(groups.map(group => Boolean(group.open)), [false, true]);
    tallies = tallies.slice(0, 1);
    await back();
    assert.match(document.activeElement.textContent, /元のお知らせを今回の一覧で確認できません/, "another count's line is not this one");
  } finally {
    if (!("chartOrigin" in before)) delete home.chartOrigin;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.activeElement = focused;
  }
}

async function checkReturningToNotice() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen}, focused = document.activeElement;
  const row = id => ({notice_id: "test:" + id, patient_id: id, patient: "合成患者" + id,
    rule: "core.no_next_visit", priority: "high", label: "次の訪問が決まっていない", detail: "合成内容"});
  let request, notices = {items: [row(2), row(3)], acked_items: []};
  try {
    Object.assign(home, {enabled: true, mode: "today", actor: 1, scope: "all", scopeResolved: null,
      todayKind: "", readOnly: false, todayPlaces: new Map()});
    sandbox.api = async kind => kind === "hc/notices" ? notices : {items: [], visits: []};
    sandbox.setScreen = (key, options) => {request = {key, ...options};};
    await run("showToday()"); await tick();
    const group = home.page.querySelector(".notice-group");
    group.open = true;
    group.querySelectorAll(".notice-patient")[1].onclick();
    const {chartOrigin: target} = request;
    assert.deepEqual([request.key, request.patient, target.noticeId], ["patients", 3, "test:3"]);
    assert.deepEqual(JSON.parse(JSON.stringify(target)), {screen: "today", patientId: 3, noticeId: "test:3"});
    home.chartOrigin = target;
    assert.equal(run("patientChartOrigin(3)"), target);
    assert.equal(run("patientChartOrigin(2)"), null);
    const back = () => {
      const reading = run("showToday")({noticeTarget: target, focusHeading: true});
      document.getElementById("patient-name").focus();
      return reading;
    };
    notices = {items: [row(3), row(1), row(2)], acked_items: []};
    await back();
    const current = () => document.activeElement?.closest(".notice-row");
    assert.equal(current().noticeId, "test:3");
    assert.equal(current().closest(".notice-group").open, true);
    assert.equal(document.activeElement, current().querySelector(".notice-patient"));
    notices = {items: [row(2)], acked_items: [{...row(3), ack: {ack_id: 9, note: "合成の理由"}}]};
    await back();
    assert.equal(current().closest(".hc-acked-notices").hidden, false, "the latest list decides where the notice is");
    assert.equal(current().noticeId, "test:3");
    notices = {items: [{...row(3), patient_id: 4}], acked_items: []};
    await back();
    assert.match(document.activeElement.textContent, /元のお知らせを今回の一覧で確認できません/);
    assert.equal(current(), null, "a reused notice ID cannot select a different patient");
    let finish;
    notices = new Promise(resolve => {finish = resolve;});
    const late = back();
    home.actor = 2;
    assert.equal(run("patientChartOrigin(3)"), null);
    finish({items: [row(3)], acked_items: []});
    await late;
    assert.equal(document.activeElement, document.getElementById("patient-name"));
  } finally {
    if (!("chartOrigin" in before)) delete home.chartOrigin;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.activeElement = focused;
  }
}

async function checkTodayUncounted() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const api = sandbox.api, home = run("hc"), before = {...home}, focused = document.activeElement;
  let rooms = [{project_id: 21, patient_name: "合成 未取得", fetch_state: "incomplete"}];
  try {
    Object.assign(home, {enabled: false, todayKind: "", resident: false, user: null, todayPlaces: new Map()});
    sandbox.api = async () => ({items: [], next_cursor: null, not_counted: rooms});
    document.activeElement = document.body;
    await run("showToday()");
    const box = byId("panel-view").querySelector(".today-uncounted"), fold = box.querySelector("details");
    assert.match(content(fold.querySelector("summary")), /未取得がある部屋 1件/, "the count is read without opening");
    assert.ok(!fold.open);
    assert.equal(box.querySelectorAll(".uncounted-patient").length, 0, "rooms are drawn when it opens");
    fold.open = true; fold.ontoggle(); fold.ontoggle();
    assert.equal(box.querySelectorAll(".uncounted-patient").length, 1);
    document.activeElement = document.body;
    await run("showToday({focusUncounted: true})");
    const opened = byId("panel-view").querySelector(".today-uncounted").querySelector("details");
    assert.equal(opened.open, true);
    assert.equal(opened.querySelectorAll(".uncounted-patient").length, 1);
    assert.equal(document.activeElement, opened.querySelector("summary"));
    rooms = [];
    document.activeElement = document.body;
    await run("showToday({focusUncounted: true})");
    assert.match(content(byId("panel-view").querySelector(".today-uncounted")), /見つかりませんでした/);
    sandbox.api = async () => {throw new Error("合成の失敗");};
    document.activeElement = document.body;
    await run("showToday({focusUncounted: true})");
    assert.doesNotMatch(content(byId("panel-view").querySelector(".today-uncounted")), /見つかりません/, "a failed read is not an absence");
  } finally {sandbox.api = api; Object.assign(home, before); document.activeElement = focused;}
}

async function checkNoticeGroups() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, setScreen: sandbox.setScreen};
  const row = (id, rule, priority, label) => ({notice_id: "n" + id, patient_id: id, patient: "合成 患者" + id, rule, priority, label});
  let items = [row(1, "core.no_next_visit", "high", "次の訪問が決まっていない"), row(2, "core.overdue_visit", "normal", "予定日を過ぎた訪問が残っている"),
    row(3, "core.no_next_visit", "high", "次の訪問が決まっていない"), row(4, "core.no_next_visit", "high", "次の訪問が決まっていない")];
  const moves = [];
  try {
    Object.assign(home, {enabled: true, actor: 1, scope: "all", readOnly: false});
    sandbox.api = async () => ({items, acked_items: []});
    sandbox.setScreen = (key, options) => moves.push([key, options.patient, options.tab]);
    const card = new Element("section");
    await run("loadNotices")(card);
    const groups = card.querySelectorAll(".notice-group");
    assert.equal(groups.length, 1, "a single notice needs no heading of its own");
    assert.match(content(groups[0].querySelector("summary")), /要対応[\s\S]*次の訪問が決まっていない 3件/);
    assert.ok(!groups[0].open);
    assert.equal(groups[0].querySelectorAll(".notice-row").length, 3);
    assert.equal(card.querySelectorAll(".notice-row").length, 4, "folding drops no notice");
    assert.equal(card.querySelectorAll(".notice-plan").length, 3, "only a missing next visit leads to planning one");
    groups[0].querySelector("summary").onclick();
    groups[0].open = true; groups[0].ontoggle();
    assert.equal(groups[0].scrollOptions?.block, "nearest", "reveal rows opened at the bottom of the screen");
    groups[0].querySelector(".notice-plan").onclick();
    assert.deepEqual(moves, [["patients", 1, "visits"]]);
    // Recording one leaves the group open with the rest.
    sandbox.reviewAction = async () => ({notice_id: "n1", note: "合成の理由"});
    const written = [];
    sandbox.hcPost = async (op, body) => {written.push([op, body.values.notice_id]); items = items.slice(1); return {};};
    const record = groups[0].querySelector(".notice-action");
    assert.equal(record.textContent, "確認を記録…", "the button says it opens a form first");
    await record.onclick(); await tick();
    assert.deepEqual(written, [["notice.ack", "n1"]], "one press records one notice");
    const after = card.querySelector(".notice-group");
    assert.match(content(after.querySelector("summary")), /2件/);
    assert.equal(after.open, true);
    after.ontoggle();
    assert.equal(after.scrollOptions, undefined, "restoring an open group must not scroll past the receipt");
    home.readOnly = true;
    await run("loadNotices")(card);
    assert.equal(card.querySelector(".notice-plan"), null);
  } finally {Object.assign(sandbox, saved); Object.assign(home, before);}
}

function checkPostPatientSuggestion() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const cache = run("chatPeopleCache"), suggest = id => run("postLedgerPatient")(id);
  const person = (id, project, attrs = {}) => ({patient_id: id, project_id: project, name: "合成 同名", link_kind: "patient_room", mcs_state: "in_scope", ...attrs});
  try {
    run("chatPeopleCache = null");
    Object.assign(home, {enabled: true, scope: "all", people: [person(1, 101), person(2, 102, {project_ids: [102, 103]}),
      person(3, 104, {link_kind: "facility_group"}), person(4, 105, {mcs_state: "on_hold"}), person(5, 106), person(6, 106), person(null, 107)]});
    assert.equal(suggest(101), 1);
    assert.equal(suggest(103), 2, "the second room of a pair is the same patient");
    for (const [room, why] of [[104, "a facility's shared room"], [105, "a link on hold"], [106, "two patients"], [107, "a room without a ledger patient"],
      [999, "an unknown room"]]) assert.equal(suggest(room), null, why);
    Object.assign(home, {scope: "mine", scopeResolved: {patients: [2], projects: [101, 102]}});
    assert.equal(suggest(101), null, "a patient outside the scope");
    assert.equal(suggest(102), 2);
    const {notifEnabled, openQuickTaskDialog} = sandbox, presets = [];
    try {
      sandbox.notifEnabled = () => true;
      sandbox.openQuickTaskDialog = data => presets.push(data);
      sandbox.postCollabButtons({project_id: 102, message_id: 9, body_text: "合成本文"}, null).querySelectorAll("button").at(-1).onclick();
      assert.equal(presets[0].suggestedPatientId, 2);
      assert.equal(presets[0].patientId, undefined, "a suggestion is not fixed context");
    } finally {Object.assign(sandbox, {notifEnabled, openQuickTaskDialog});}
  } finally {Object.assign(home, before); sandbox.__cache = cache; run("chatPeopleCache = __cache; delete globalThis.__cache");}
}

async function checkUnassignedTaskFollowUp() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, setScreen: sandbox.setScreen, notifEnabled: sandbox.notifEnabled,
    pollNotifications: sandbox.pollNotifications};
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close;
  const stack = document.getElementById("notif-toasts"), writes = [], moves = [];
  let dialog;
  try {
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    Object.assign(home, {enabled: true, actor: 1, scope: "all", readOnly: false, staff: [{staff_id: 1, name: "合成職員", active: true}]});
    Object.assign(sandbox, {notifEnabled: () => true, pollNotifications: async () => {}, setScreen: (key, options) => moves.push([key, options.section, options.id])});
    let assignee = null;
    sandbox.api = async (kind, params) => kind === "hc/patients" ? {items: [{patient_id: params.id, name: "合成 花子", kana: "", status: "active"}]} : {settings: {}};
    sandbox.hcPost = async (op, body) => {writes.push(body.values); return {record: {task_id: 77, assignee_staff_id: assignee}};};
    const create = async () => {
      stack.replaceChildren();
      sandbox.openQuickTaskDialog({projectId: 101, mcsMessageId: 9, suggestedPatientId: 7, dueDate: "2027-01-05", defaultTitle: "合成の依頼"});
      dialog = document.body.querySelector(".compose-dialog"); await tick();
      assert.match(content(dialog.querySelector(".compose-patient")), /合成 花子/, "the suggested patient is read and shown");
      await dialog.querySelector("form").onsubmit({preventDefault() {}}); await tick();
    };
    await create();
    assert.deepEqual([writes[0].patient_id, writes[0].project_id, writes[0].assignee_staff_id], [7, 101, null]);
    assert.match(content(stack), /未割当で作成しました/);
    await button(stack, "担当を決める").onclick();
    assert.deepEqual(moves, [["collab", "tasks", 77]]);
    assignee = 1;
    await create();
    assert.doesNotMatch(content(stack), /未割当/, "an assigned task needs no follow-up");
  } finally {
    dialog?.remove(); stack.replaceChildren(); run("hc.notice = null");
    Object.assign(sandbox, saved); Object.assign(home, before);
    Element.prototype.showModal = oldShow; Element.prototype.close = oldClose;
  }
}

function checkNotificationGroups() {
  const run = code => vm.runInContext(code, sandbox);
  const item = (id, task, attrs = {}) => ({notification_id: id, entity_type: "tenant_task", entity_id: task, read: false, severity: "normal", ...attrs});
  const make = row => {const card = new Element("article"); card.className = "notif-item"; return card;};
  const list = new Element("div");
  const draw = (items, options = {}) => {
    const drawn = run("notificationNodes")(list, items, make, {sort: "newest", ...options});
    if (options.append) list.append(drawn); else list.replaceChildren(drawn);
  };
  const ids = node => node.children.filter(child => child.className === "notif-item").map(child => child.notice.notification_id);
  const items = [item(9, 1), item(8, 2), item(7, 1, {severity: "urgent"}), item(6, 1, {read: true}),
    item(5, 1, {entity_type: "tenant_message"}), item(4, 1, {entity_type: "mcs_message"})];
  draw(items);
  let box = list.querySelector(".notif-group");
  assert.deepEqual(ids(list), [9, 8, 5, 4], "only notices of one task fold");
  assert.deepEqual(ids(box), [7, 6]);
  assert.equal(list.children.indexOf(box), 1, "the rest follow the latest one");
  assert.ok(!box.open);
  assert.equal(box.querySelector("summary").textContent, "同じタスクの通知 ほか 2件（未読 1件・うち緊急 1件）");
  // A later page joins the group on screen, or makes one behind a card already drawn.
  draw([item(3, 1), item(2, 2)], {append: true});
  assert.deepEqual(ids(box), [7, 6, 3]);
  assert.equal(list.querySelectorAll(".notif-group").length, 2);
  assert.equal(list.querySelectorAll(".notif-item").length, 8, "folding drops no notice");
  // The latest one leaving brings the next one forward; the last one leaving takes the heading with it.
  list.children[0].remove(); run("settleNotificationGroups")(list);
  assert.deepEqual(ids(list), [7, 8, 5, 4]);
  assert.match(box.querySelector("summary").textContent, /ほか 2件/);
  for (const card of box.querySelectorAll(".notif-item")) card.remove();
  run("settleNotificationGroups")(list);
  assert.equal(list.querySelectorAll(".notif-group").length, 1);
  // A re-read keeps what was opened; another order stays flat.
  draw(items); box = list.querySelector(".notif-group"); box.open = true;
  draw(items);
  assert.equal(list.querySelector(".notif-group").open, true);
  draw(items, {sort: "severity"});
  assert.equal(list.querySelector(".notif-group"), null);
  assert.equal(list.querySelectorAll(".notif-item").length, items.length);
}

function checkSystemStatusWording() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const rows = info => Object.fromEntries(run("fileRows")(info));
  try {
    assert.match(rows(undefined)["台帳と添付ファイルの照合"], /未取得/);
    assert.match(rows({available: false})["台帳と添付ファイルの照合"], /取得失敗/);
    const none = rows({available: true, last_backup: null, days_with_content: 0, copy_state: "missing", missing_content: 0, size_mismatch: null, orphan_content: 2});
    assert.equal(none["在宅台帳の日次の写し"], "写しが見つかりません");
    assert.equal(Object.hasOwn(none, "ファイル一覧のある日数"), false, "without a copy there is no count of days");
    assert.equal(none["実体がないファイル"], "0件", "a counted zero stays a zero");
    assert.match(none["サイズが合わないファイル"], /未取得/);
    assert.equal(none["台帳に記載がないファイル"], "2件");
    // Internal setting names are not something the reader can act on.
    Object.assign(home, {resident: true, readOnly: false, user: {staff_id: 1}, staffAdmin: true, officeWide: true, enabled: true,
      meta: {...home.meta, modules: [{name: "synthetic", label: "合成の機能"}]}});
    for (const state of ["sending_disabled", "intake_unavailable", "config_unreadable"]) {
      home.stamps = state;
      const text = run("stampSystemStatus()");
      assert.doesNotMatch(text, /[a-z]+_[a-z_]+|stamps\./);
      assert.match(text, /事業所のMac/);
      if (state === "config_unreadable") assert.match(text, /送信設定を読み取れません/);
    }
    const config = content(run("configSummaryCard")({available: true, homecare_modules: ["synthetic", "internal_name"]}, []));
    assert.match(config, /合成の機能、名称を確認できない機能/);
    assert.doesNotMatch(config, /internal_name/);
    // Every state the server reports has its own line, and an unknown one is not called manual entry.
    home.visitMap = true;
    const route = state => {home.routeState = state; return content(run("el('div', null, '', ...systemDetails({}))")).match(/訪問ルートの計算\n(.+)/)[1];};
    assert.match(route("ready"), /道路データ/);
    assert.match(route("addresses"), /住所の検索/);
    for (const state of ["manual", "unconfigured"]) assert.match(route(state), /手入力/);
    assert.match(route("invalid_region"), /読み取れない/);
    assert.match(route("legacy"), /停止中/);
    for (const state of [null, "later_state"]) assert.match(route(state), /確認できません/);
  } finally {for (const key of Object.keys(home)) if (!Object.hasOwn(before, key)) delete home[key]; Object.assign(home, before);}
}

async function checkPatientPickerFailure() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home}, api = sandbox.api;
  const focused = document.activeElement;
  try {
    Object.assign(home, {enabled: true, scope: "all", actor: 1});
    let answer = async () => {throw new Error("合成の取得失敗");};
    sandbox.api = () => answer();
    const picker = run("scheduledPatientPicker")("合成の患者", {activeOnly: false, exclude: row => row.patient_id === 33});
    const type = text => {picker.search.value = text; picker.search.oninput();};
    // Typing before the answer keeps the loading note, and after a failure keeps the failure and its retry.
    let release;
    answer = () => new Promise((_, reject) => {release = () => reject(new Error("合成の取得失敗"));});
    const first = picker.load();
    type("合成");
    assert.match(content(picker.note), /読み込んでいます/);
    release(); await first;
    type("合成 い"); picker.reset();
    assert.match(content(picker.note), /患者を読み込めませんでした/);
    assert.doesNotMatch(content(picker.note), /該当する患者がいません/);
    assert.equal(picker.pick.disabled, true);
    answer = async () => ({items: [{patient_id: 31, name: "合成 いち", status: "active"}, {patient_id: 32, name: "合成 に", status: "ended"},
      {patient_id: 33, name: "合成 除外", status: "active"}]});
    await picker.note.querySelector("button").onclick();
    assert.equal(document.activeElement, picker.search, "the keyboard position survives the retry button");
    assert.equal(picker.note.querySelector("button").hidden, true);
    assert.doesNotMatch(content(picker.note), /読み込めません|該当する患者がいません/);
    assert.equal(picker.pick.disabled, false);
    assert.deepEqual(picker.pick.options.map(option => option.value), ["", "31", "32"]);
    assert.match(picker.pick.options[2].textContent, /・終了$/);
    type("いない");
    assert.match(content(picker.note), /該当する患者がいません/);
  } finally {
    sandbox.api = api; Object.assign(home, before); document.activeElement = focused;
  }
}

async function checkUrgentSelectionKept() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home}, api = sandbox.api;
  const focused = document.activeElement;
  const open = () => {
    const form = new Element("form"), fields = {day: {value: "2026-11-27"}, time: {value: "09:00"}, kind: {value: ""},
      minutes: {value: "60", validity: {valid: true}}};
    const planner = run("visitPlanner")({...fields, save: {}, form, current: () => true, reload() {}});
    return {form, fields, planner, chosen: () => content(planner.box.querySelector(".urgent-chosen"))};
  };
  try {
    Object.assign(home, {enabled: true, scope: "all", actor: null, staff: [{staff_id: 1, name: "合成 一", active: true}],
      meta: {qualifications: {}, roles: {}, visit_kinds: {}}});
    sandbox.api = async () => ({items: [{patient_id: 31, name: "合成 いち", status: "active"}, {patient_id: 32, name: "合成 に", status: "active"}]});
    const drafts = run("pageDrafts"), others = drafts.size, first = open();
    first.planner.box.open = true;
    await first.planner.box.ontoggle();
    const pick = first.planner.box.querySelectorAll("select")[1];
    for (const id of ["32", "31"]) {pick.value = id; pick.onchange();}
    first.fields.day.value = "2026-11-28"; first.planner.reset();
    assert.equal(run("hasEditors")(first.form), false, "choosing the operator is not held up by a discard question");
    assert.equal(drafts.size, others + 1, "leaving the page still warns");
    home.scope = "facility:5";
    const elsewhere = open();
    elsewhere.planner.restore();
    assert.equal(elsewhere.chosen(), "", "patients chosen in one scope do not appear in another");
    home.scope = "all"; home.actor = 1;
    const second = open();
    second.planner.restore();
    assert.match(second.chosen(), /1\. 合成 に[\s\S]*2\. 合成 いち/);
    assert.equal(second.fields.day.value, "2026-11-28");
    assert.equal(run("hasEditors")(second.form), true, "with an operator it is an ordinary unsaved form");
    assert.equal(drafts.size, others);
    run("trackEditor")(second.form, false);
    const third = open();
    third.planner.restore();
    assert.equal(third.chosen(), "", "a discarded selection does not come back");
  } finally {
    run("holdUrgentDraft(null)");
    sandbox.api = api; Object.assign(home, before); document.activeElement = focused;
  }
}

function checkDayMeetings() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const visit = (id, staff, time) => ({visit_id: id, patient_id: id, patient_name: "合成患者" + id, staff_id: staff,
    staff_name: "合成 " + staff, status: "planned", kind: "visit", start_time: time});
  const meeting = {meeting_id: 5, patient_id: 9, patient_name: "合成患者9", kind: "core.care_team_meeting", start_time: "14:00",
    end_time: "14:45", staff_ids: [1, 2], place: "合成会議室", travel_before: 20, travel_after: 10};
  try {
    Object.assign(home, {enabled: true, scope: "all", actor: 7, dayStaff: undefined,
      staff: [1, 2].map(id => ({staff_id: id, name: "合成 " + id, active: true})),
      meta: {qualifications: {}, roles: {}, visit_kinds: {}, event_kinds: {}, meeting_kinds: {"core.care_team_meeting": "サービス担当者会議"}}});
    const board = run("dayBoard")("2026-06-16", {items: [visit(1, 1, "10:00"), visit(2, 2, "15:00"), visit(3, 1, null)], events: []}, {items: []});
    const entries = board.querySelector(".day-entries"), kept = entries.querySelectorAll(".visit-card");
    board.showMeetings([meeting, {...meeting, meeting_id: 6, patient_name: "合成患者8", patient_id: 8, start_time: "", end_time: ""}]);
    assert.ok(kept.every(card => entries.contains(card)), "cards already on screen are not rebuilt when the meetings arrive");
    assert.match(content(entries), /合成患者1[\s\S]*合成患者9[\s\S]*合成患者2[\s\S]*合成患者3[\s\S]*時刻未定[\s\S]*合成患者8/);
    assert.match(content(entries.querySelector(".meeting-card")), /サービス担当者会議[\s\S]*14:00〜14:45[\s\S]*移動 30分/);
    const row = () => board.querySelector(".day-grid").querySelector("tbody").querySelectorAll("tr").find(tr => /^14:00/.test(content(tr).trim()));
    assert.equal(row().querySelectorAll(".time-grid-visit").length, 2, "each attendee's column holds the meeting");
    assert.match(content(row()), /移動 30分/);
    assert.match(content(board.querySelector(".day-filters").querySelector(".chips")), /予定 3[\s\S]*会議 2/);
    const picker = board.querySelector(".time-grid-picker");
    const scroll = board.querySelector(".time-grid-scroll");
    const columns = scroll.querySelectorAll(".time-grid-staff");
    assert.equal(picker.hidden, false);
    assert.deepEqual(picker.querySelectorAll("option").slice(1).map(option => option.textContent), ["合成 1", "合成 2"]);
    scroll.scrollTop = 340; scroll.scrollLeft = 23;
    scroll.querySelector(".time-grid-hour").getBoundingClientRect = () => ({right: 54});
    columns[1].getBoundingClientRect = () => ({left: 181});
    picker.value = "2"; picker.onchange();
    assert.equal(scroll.scrollLeft, 150, "use the space to the right of the frozen hour");
    assert.equal(scroll.scrollTop, 340);
    assert.equal(picker.value, "", "allow jumping to the same column after panning away");
    assert.equal(columns[1].classList.contains("is-target"), true);
    assert.equal(row().querySelectorAll(".time-grid-visit").length, 2, "jumping to a column must not filter the schedule");
    assert.ok(kept.every(card => entries.contains(card)));
    board.showMeetings([meeting]);
    assert.equal(board.querySelectorAll(".time-grid-staff")[1].classList.contains("is-target"), true);
    board.querySelector(".day-staff").querySelectorAll("button").find(node => node.textContent === "合成 2").onclick();
    assert.equal(picker.hidden, true);
    assert.equal(picker.onchange, null);
    assert.match(content(entries), /合成患者9[\s\S]*合成患者2/);
    assert.equal(row().querySelectorAll(".time-grid-visit").length, 1, "only the chosen person's column is drawn");
    // The visits could not be read: the meetings that were read are still listed.
    const failed = run("dayBoard")("2026-06-16", null, null);
    failed.showMeetings([meeting]);
    assert.match(content(failed), /読み込めませんでした[\s\S]*合成患者9/);
    assert.match(content(run("timeGrid")("2026-06-16", [], [], [], null)), /訪問と職員の予定はありません/);
    home.staff[1].name = home.staff[0].name;
    const sameNames = run("timeGrid")("2026-06-16", [], [], [], [meeting]);
    assert.deepEqual(sameNames.querySelectorAll(".time-grid-staff").map(th => th.textContent),
      ["合成 1（職員ID 1）", "合成 1（職員ID 2）"], "disambiguate attendees exactly once");
  } finally {Object.assign(home, before);}
}

function checkScheduleChartReturn() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = sandbox.setScreen, focused = document.activeElement, area = run("scroller()"), top = area.scrollTop;
  const date = "2026-06-16", row = {visit_id: 8, patient_id: 3, patient_name: "合成患者", start_time: "09:20",
    status: "done", kind: "visit", staff_id: 2, created_at: 100, visit_date: date, note: "画面内のみ"};
  const meeting = {meeting_id: 8, patient_id: 3, patient_name: row.patient_name, start_time: "11:00", created_at: 100,
    kind: "core.care_team_meeting", staff_ids: [1, 2]};
  const draw = (visit = row) => {
    const board = run("dayBoard")(date, {items: [visit], events: []}, {items: []});
    board.showMeetings([meeting]);
    return board;
  };
  try {
    Object.assign(home, {enabled: true, mode: "visits", day: date, actor: 1, scope: "all", dayStaff: {actor: 1, key: "all"},
      staff: [1, 2].map(staff_id => ({staff_id, name: "合成 " + staff_id, active: true})),
      meta: {qualifications: {}, roles: {}, visit_kinds: {}, event_kinds: {}, meeting_kinds: {}}});
    let origin;
    sandbox.setScreen = (key, options) => {
      assert.equal(key, "patients");
      assert.equal(options.patient, 3);
      origin = options.chartOrigin;
    };
    let board = draw();
    board.querySelector(".day-entries").querySelector(".visit-done").click();
    assert.deepEqual(JSON.parse(JSON.stringify(origin)), {screen: "visits", visitId: 8, created: 100,
      patientId: 3, date, staff: "all"}, "no chart text or DOM nodes are kept");
    area.scrollTop = 0;
    document.getElementById("patient-name").focus();
    assert.ok(run("awaitingChartReturn")(origin));
    board.querySelector(".day-entries").querySelector(".visit-done").focus();
    assert.ok(!run("awaitingChartReturn")(origin), "keep focus on the selected control");
    document.getElementById("timeline-panel").focus();
    assert.ok(run("awaitingChartReturn")(origin), "Safari leaves focus on the main panel after tapping a link");
    assert.ok(!run("canFocusCareTarget")(), "panel focus is accepted only for returning to an earlier screen");
    assert.ok(!run("awaitingChartReturn")({...origin, current: () => false}), "ignore a stale visit after scope changes");
    area.scrollTop = 120;
    assert.ok(!run("awaitingChartReturn")(origin), "do not move a reader already scrolling");
    const restore = run("focusDayChartPlace");
    board = draw({...row, start_time: "13:25"});
    restore(board, origin);
    assert.equal(document.activeElement, board.querySelector(".day-entries").querySelector(".visit-done"),
      "follow the same visit even after it moves below the meeting");
    assert.match(content(document.activeElement), /13:25/);
    for (const other of [{patient_id: 4}, {created_at: 101}]) {
      restore(draw({...row, ...other}), origin);
      assert.match(document.activeElement.textContent, /元の訪問を現在の一覧で確認できません/);
    }
    board.querySelector(".time-grid-filter").querySelector("input").checked = true;
    board.querySelectorAll(".time-grid-visit").find(el => el.gridKey === "meeting:8:2").click();
    assert.equal(origin.meetingId, 8);
    board = draw();
    restore(board, origin);
    assert.equal(document.activeElement.gridKey, "meeting:8:2", "the attendee's column must also match");
    assert.equal(board.querySelector(".day-grid").hidden, false);
    assert.equal(board.querySelector(".time-grid-filter").querySelector("input").checked, true);
    assert.ok(board.querySelector(".time-grid-empty").hidden);
    // A late meeting rebuilds the grid, and choosing a staff member rebuilds both views.
    home.readOnly = true;
    home.meta.modules = [{name: "synthetic"}];
    home.modules = {synthetic: {visitWork: {
      supportsFlow: visit => visit.status !== "cancelled",
      marks: () => null, control: () => null, summary: () => null, outstanding: () => null,
    }}};
    const appointment = {...row, kind: "synthetic.visit"};
    board = draw(appointment);
    board.querySelector(".day-entries").querySelector(".visit-done").click();
    origin.work = {prescription: 33, order: 7, orderKind: "regular"};
    const returning = origin;
    restore(board, returning);
    const selection = node => run("dayChartTarget")(node, board.querySelector(".day-visits")).work;
    const gridVisit = () => board.querySelectorAll(".time-grid-visit").find(link => link.gridKey === "visit:8");
    const listVisit = () => board.querySelector(".day-entries").querySelector(".visit-done");
    assert.equal(selection(gridVisit()), returning.work);
    board.showMeetings([]);
    assert.equal(selection(gridVisit()), returning.work);
    board.querySelector(".day-staff").querySelectorAll("button").find(node => node.textContent === "合成 2").click();
    assert.equal(selection(listVisit()), returning.work);
    assert.equal(selection(gridVisit()), returning.work);
    gridVisit().click();
    board = draw(appointment);
    restore(board, origin);
    assert.equal(document.activeElement.gridKey, "visit:8");
    assert.equal(selection(listVisit()), returning.work);
    for (const change of [{status: "cancelled"}, {created_at: 101}, {patient_id: 4}]) {
      board = draw({...appointment, ...change});
      restore(board, returning);
      assert.equal(selection(gridVisit()), undefined);
    }
    board = draw(appointment);
    restore(board, returning);
    home.actor = 2;
    assert.equal(selection(listVisit()), undefined);
    assert.equal(origin.current(), false);
  } finally {
    area.scrollTop = top; document.activeElement = focused; sandbox.setScreen = saved; Object.assign(home, before);
  }
}

function checkDayEntryForms() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  try {
    Object.assign(home, {enabled: true, scope: "all", actor: 1, staff: [{staff_id: 1, name: "合成 一", active: true}],
      meta: {qualifications: {}, roles: {}, visit_kinds: {}, meeting_kinds: {"core.care_team_meeting": "サービス担当者会議"},
        event_kinds: {"core.leave": "休み", "synthetic.errand": "合成の用事"}, unavailable_events: ["core.leave"]}});
    const box = new Element("div");
    box.append(...run("dayEntryForms")("2026-06-16", () => {}));
    const conference = box.querySelector(".day-conference"), own = box.querySelector(".day-staff-event");
    assert.match(content(box), /出席する職員の訪問可能な時間から除きます[\s\S]*この職員の訪問可能な時間から除きます（種類が「合成の用事」のときは除きません）/);
    conference.open = true; conference.listeners.toggle({});
    own.open = true; own.listeners.toggle({});
    assert.equal(conference.open, false, "one form is open at a time");
    assert.equal(own.open, true);
    home.meta.meeting_kinds = {};
    assert.equal(run("dayEntryForms")("2026-06-16", () => {}).find(node => node.tagName === "details").open, true,
      "the only form needs no extra press");
  } finally {Object.assign(home, before);}
}

module.exports = [
  collected("today visit line", checkTodayVisitLine),
  collected("today operator switch", checkTodayOperator),
  collected("return to a ledger notice", checkReturningToNotice),
  collected("return to a count beside the notices", checkReturningToTally),
  collected("today uncounted rooms", checkTodayUncounted),
  collected("ledger notice groups", checkNoticeGroups),
  collected("post patient suggestion", checkPostPatientSuggestion),
  collected("unassigned task follow-up", checkUnassignedTaskFollowUp),
  collected("notification groups", checkNotificationGroups),
  collected("system status wording", checkSystemStatusWording),
  collected("patient picker read failure", checkPatientPickerFailure),
  collected("urgent selection without operator", checkUrgentSelectionKept),
  collected("meetings in day order", checkDayMeetings),
  collected("return from a chart to a schedule entry", checkScheduleChartReturn),
  collected("day entry forms", checkDayEntryForms),
];
