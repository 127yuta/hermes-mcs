"use strict";
// The today board: today's visits, the work left and what is finished, and the way back to an opened line.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, realApi, content, button, settle} = require("../runtime");
const {residentSession} = require("../resident_support");
const {visitParts} = require("./visit_parts");
const {collected, whenPharmacy} = require("../registry");

const DAY = "2026-06-16", KIND = "pharmacy.home_visit";
const visit = (id, attrs = {}) => ({visit_id: id, patient_id: id, patient_name: "合成 患者" + id, staff_id: 1, staff_name: "合成 一",
  start_time: "1" + id + ":00", status: "planned", kind: KIND, visit_date: DAY, version: 3, patient_version: 8, created_at: 10, ...attrs});
const progress = (phase, version = 2) => ({phase, version, departed_at: null, onsite_at: null});
const work = (id, attrs = {}) => ({work_item_id: id, kind: "audit", title: "合成の作業" + id, visit_id: 40 + id, patient_id: id, patient_name: "合成 患者" + id,
  visit_date: DAY, due_date: "2026-06-20", status: "open", priority: "normal", assignee_staff_id: 1, assignee_name: "合成 一",
  blocked_reason: null, ...attrs});
const receipt = (id, attrs = {}) => ({receipt_id: id, patient_id: id, patient_name: "同姓 患者", visit_id: null, visit_date: null,
  received_at: "2026-06-16T08:" + String(id % 60).padStart(2, "0"), channel: "fax", institution: "合成医院", prescriber: "合成 医",
  issued_on: DAY, prescription_id: null, prescription_version: null, version: 2, match: "unlinked", assignment: "mine",
  visit_version: null, episode_id: null, episode_version: null, work_items: [], assignee_staff_id: 1, ...attrs});
function receiptAnswer(rows) {
  const counts = {receipts: rows.length, patients: new Set(rows.map(row => row.patient_id)).size,
    work_items: rows.reduce((count, row) => count + row.work_items.length, 0),
    unlinked: rows.filter(row => row.match === "unlinked").length,
    voided_prescription: rows.filter(row => row.match === "voided_prescription").length};
  for (const key of ["mine", "other_staff", "unassigned", "assignment_conflict", "no_visit", "no_work", "unknown"])
    counts[key] = rows.filter(row => row.assignment === key).length;
  return params => {
    const filtered = rows.filter(row => !params.assignment || row.assignment === params.assignment);
    return {items: filtered.slice(params.offset, params.offset + 50), more: filtered.length > params.offset + 50,
      limit: 50, counts, history_revision: "receipts-1"};
  };
}
const labels = row => content(row.querySelector(".today-board-name").querySelector(".today-item-open"));
const part = (page, name) => page.querySelectorAll("section").find(node => node.getAttribute("aria-label") === name);

function emptyReceiptBacklog() {
  return {items: [], more: false, limit: 50, history_revision: "empty",
    counts: {receipts: 0, patients: 0, work_items: 0, unlinked: 0, voided_prescription: 0,
      mine: 0, other_staff: 0, unassigned: 0, assignment_conflict: 0, no_visit: 0, no_work: 0, unknown: 0}};
}

// One operator in front of the today screen. Every read is answered here; an unknown read is an empty list.
async function withBoard(check, attrs = {}) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, setScreen: sandbox.setScreen, hcPost: sandbox.hcPost, fetch: sandbox.fetch,
    location: sandbox.location, window: sandbox.window, AbortController: sandbox.AbortController};
  const focused = document.activeElement, realNow = run("Date.now"), {title, documentElement} = document;
  const h = {run, home, asked: [], moves: [], posts: [], answers: {},
    reads: route => h.asked.filter(([kind]) => kind === route).map(([, params]) => params),
    async open(options = {}) {
      document.activeElement = document.getElementById("patient-name");
      await run("showToday")({focusHeading: true, ...options});
      await settle();
      return home.page;
    }};
  try {
    sandbox.AbortController = AbortController;
    Object.assign(home, {enabled: true, mode: "today", actor: 1, scope: "all", scopeResolved: null, todayKind: "", user: null,
      resident: false, readOnly: false, notice: null, todayPlaces: new Map(),
      staff: [{staff_id: 1, name: "合成 一", active: true, qualifications: []}],
      meta: {qualifications: {}, roles: {}, visit_kinds: {[KIND]: "訪問"}, modules: [{name: "pharmacy"}], write_level: "nonclinical_write"},
      ...attrs});
    run("Date.now = () => Date.UTC(2026, 5, 16, 0)");
    sandbox.api = async (route, params, options) => {
      h.asked.push([route, {...params}]);
      if (route === "hc/pharmacy/receipts.entry-backlog" && !h.answers[route]) return emptyReceiptBacklog();
      return h.answers[route]?.(params, options) ?? {items: [], acked_items: [], visits: [], counts: {}, next_cursor: null, not_counted: [],
        truncated: false, more: false};
    };
    sandbox.setScreen = async (key, options) => {h.moves.push([key, options]);};
    await check(h);
  } finally {
    // #1982 「今日」の試験は自分の開いた画面を世代の終了とDOMの除去で片付けてから、時計と元の画面を復元する。
    // 残った予定行が次の試験の時計の差で日またぎと判定され、訪問前の読取回数に混ざるのを防ぐ。成功・例外のどちらでも行う。
    try {
      run("hcTurn")();
      for (const node of [...document.querySelectorAll(".hc-today")]) node.remove();
      for (const node of [...document.querySelectorAll(".today-visit-line")]) node.remove();
    } finally {
      run("Date").now = realNow;
      run("closingSession = false");
      if (!("chartOrigin" in before)) delete home.chartOrigin;
      if (!("assignmentRevision" in before)) delete home.assignmentRevision;
      if (!("receiptBacklogPlaces" in before)) delete home.receiptBacklogPlaces;
      Object.assign(home, before);
      Object.assign(sandbox, saved);
      Object.assign(document, {title, documentElement});
      document.activeElement = focused;
    }
  }
}
// The ordered board as the server answers it: filters narrow the rows, the totals stay those of the whole board.
function workAnswer(rows, {size = 50, done = []} = {}) {
  return params => {
    if (params.completed_on) return {items: done, more: false};
    const kept = rows.filter(row => (!params.overdue || row.due_date && row.due_date < params.through) &&
      (params.assignee !== "none" || !row.assignee_staff_id) && (!params.status || row.status === params.status));
    return {items: kept.slice(params.offset, params.offset + size), more: kept.length > params.offset + size, history_revision: "1",
      totals: {count: rows.length, overdue: rows.filter(row => row.due_date && row.due_date < params.through).length,
        unassigned: rows.filter(row => !row.assignee_staff_id).length, blocked: rows.filter(row => row.status === "blocked").length}};
  };
}

async function checkTodayScopeReport() {
  await withBoard(async h => {
    const byId = id => document.getElementById(id);
    const site = byId("site-header"), report = byId("scope-outside"), scope = byId("board-scope");
    const title = document.createElement("div"), oldText = report.textContent, oldHidden = report.hidden;
    const oldQuiet = report.dataset.quiet, oldRooms = report.classList.contains("scope-with-rooms");
    title.append(scope);
    try {
      await h.open();
      assert.equal(report.parentNode, title);
      assert.ok(!site.contains(report));
      const focus = document.activeElement;
      h.run("showOutsideUrgent({outside: {urgent: 2110, incomplete: 3}})");
      assert.equal(report.textContent, "範囲外の緊急 2110件（MCSの投稿に未取得がある部屋 3件）");
      assert.ok(report.classList.contains("scope-with-rooms"));
      assert.equal(document.activeElement, focus);
      await h.open();
      h.run("showOutsideUrgent()");
      assert.equal(report.parentNode, title, "reloading keeps the one live region with the title");
      assert.equal(report.textContent, "範囲外の緊急は数えられませんでした");
      assert.equal(report.hidden, false);
      assert.ok(!report.classList.contains("scope-with-rooms"));
      h.run("showOutsideUrgent({outside: {urgent: 0, incomplete: 3}})");
      assert.equal(report.textContent, "範囲外の緊急は未確定（MCSの投稿に未取得がある部屋 3件）");
      assert.ok(report.classList.contains("scope-with-rooms"));
      assert.equal(report.dataset.quiet, undefined);
      h.run("showOutsideUrgent({outside: {urgent: 0, incomplete: 0}})");
      assert.equal(report.textContent, "範囲外の緊急 0件");
      assert.ok(!report.classList.contains("scope-with-rooms"));
      assert.equal(report.dataset.quiet, "1");
      h.run("hcScreen()");
      assert.equal(report.parentNode, site, "the next screen inherits the current report");
      assert.ok(!title.contains(report));
    } finally {
      h.run("hcViewReads.cancel()");
      report.textContent = oldText;
      report.hidden = oldHidden;
      report.classList.toggle("scope-with-rooms", oldRooms);
      if (oldQuiet === undefined) delete report.dataset.quiet; else report.dataset.quiet = oldQuiet;
      scope.remove();
    }
  }, {scope: "mine", scopeResolved: {patients: [1], projects: []}});
}

async function checkBoardParts() {
  await withBoard(async h => {
    h.answers["hc/schedule"] = () => ({visits: [visit(1, {progress: null}), visit(2, {progress: progress("departed")}),
      visit(3, {progress: progress("onsite")}), visit(4, {status: "done", progress: progress("visit_finished")}),
      visit(5, {kind: "pharmacy.task.collection"})]});
    h.answers["hc/pharmacy/work-items"] = workAnswer([work(1, {due_date: "2026-06-10", priority: "urgent"}),
      work(2, {assignee_staff_id: null, assignee_name: null, due_date: null}), work(3, {status: "blocked", blocked_reason: "合成の中断"})],
    {done: [work(9, {status: "done", completed_at: 1781568000})]});
    const page = await h.open();
    const visits = part(page, "今日の訪問の一覧"), rows = visits.querySelectorAll(".today-board-row");
    assert.deepEqual(rows.map(row => row.dataset.boardRow), ["visit:1", "visit:2", "visit:3"], "errands and finished visits are not left to visit");
    assert.match(content(rows[0]), /合成 患者1（患者ID 1）[\s\S]*訪問[\s\S]*11:00[\s\S]*担当 合成 一[\s\S]*進行の記録なし[\s\S]*詳細/);
    assert.deepEqual(rows.map(row => row.querySelectorAll("button").slice(1).map(node => node.textContent)),
      [["詳細", "訪問を始める"], ["詳細", "到着を記録"], ["詳細"]], "only a read and the one applicable next record");
    button(rows[0], "訪問を始める").onclick();
    assert.deepEqual([h.moves[0][0], h.moves[0][1].date, h.moves[0][1].todayTarget.next.visit_id], ["visits", DAY, 1]);
    const tasks = part(page, "やること");
    assert.deepEqual({...h.reads("hc/pharmacy/work-items").find(params => params.through)}, {through: DAY, order: "due", offset: 0});
    const [late, open, stopped] = tasks.querySelectorAll(".today-board-row");
    assert.equal(late.querySelector(".today-item-open").querySelector(".chip-link").textContent, "訪問の用件・集金を開く");
    assert.match(content(late), /合成 患者1（患者ID 1）[\s\S]*合成の作業1[\s\S]*監査　期限[\s\S]*優先度 緊急[\s\S]*期限超過[\s\S]*未着手[\s\S]*詳細/);
    assert.match(content(open), /期限 なし　業務担当 未定/);
    assert.match(content(stopped), /中断[\s\S]*中断の理由　合成の中断/);
    assert.equal(tasks.querySelectorAll(".card-actions").length, 0, "a line of work only opens its record");
    const finished = page.querySelector(".today-board-finished");
    assert.equal(finished.querySelector("summary").textContent, "完了 2件");
    assert.ok(!finished.open, "what is finished starts folded");
    assert.match(content(finished), /合成 患者4[\s\S]*合成の作業9[\s\S]*監査　完了/);
  });
}

// One detail panel follows the selected row, independently of the list's navigation and record controls.
async function checkTodayRowDetail() {
  await withBoard(async h => {
    const node = id => document.getElementById(id), detail = node("detail"), close = node("close-detail");
    const panel = () => content(node("detail-content")), state = h.run("state"), generation = state.generation;
    const snapshot = {generation_id: "synthetic-today", generated_at: 1781568000};
    const item = {item_id: "a".repeat(32), kind: "urgent", project_id: 61, patient_name: "合成 同名", message_id: 710,
      signal_key: null, reason: "合成の理由", first_seen_at: 10, last_seen_at: 12, age_s: 3600};
    const other = {...item, item_id: "b".repeat(32), project_id: 62, message_id: null, kind: "signal", signal_key: "合成"};
    const task = {...item, item_id: "c".repeat(32), message_id: null, kind: "task", external_target: {target_kind: "task", request_id: 21}};
    const loop = {...item, item_id: "d".repeat(32), kind: "loop", external_target: {target_kind: "loop", loop_artifact_id: 22}};
    const evidence = {kind: "post", message_id: 710, posted_at: 11, text: "合成の根拠"};
    const answer = (row, attrs = {}) => ({snapshot, item: {...row, state: "open", evidence: [evidence], missing: [], ...attrs}});
    let marks, release, signal;
    const deferred = (_, options) => new Promise(resolve => {release = resolve; signal = options.signal;});
    h.answers.followups = params => ({snapshot, items: params.cursor ? [other, task, loop] : [item], counts: {},
      next_cursor: params.cursor ? null : "next"});
    h.answers["hc/followup-marks"] = () => new Promise(resolve => {marks = resolve;});
    h.answers.item = () => answer(item);
    h.answers["hc/schedule"] = () => ({visits: [visit(1)]});
    const attach = !close.parentNode, wasConnected = close.isConnected;
    const {openLinkedMessage, openLinkedPatient} = sandbox, destinations = [];
    sandbox.openLinkedMessage = (...args) => destinations.push(["post", ...args]);
    sandbox.openLinkedPatient = (...args) => destinations.push(["room", ...args]);
    if (attach) detail.append(close);
    state.generation = snapshot.generation_id;
    try {
      const loading = h.open();
      await settle();
      const first = button(h.home.page.querySelector(".work-item-line"), "詳細");
      const visitDetail = button(h.home.page.querySelector(".today-board-row"), "詳細");
      assert.deepEqual(h.reads("item"), [], "no evidence requests until a reader asks");
      await first.onclick();
      assert.deepEqual(h.reads("item"), [{id: item.item_id}]);
      assert.equal(node("detail-title").textContent, "合成 同名");
      assert.equal(node("detail-position").querySelector(".record-number"), null, "a unique name needs no room number");
      assert.match(content(node("detail-position")), /緊急/);
      assert.match(panel(), /記録を照合中[\s\S]*合成の根拠/);
      assert.equal(document.activeElement, close);
      marks({items: [{item_id: item.item_id, action: "confirmed", marked_at: 20}]});
      await loading;
      assert.match(panel(), /確認済み/);
      h.answers["hc/followup-marks"] = () => ({items: []});
      await button(h.home.page.querySelector(".today-queue"), "さらに表示").onclick(); await settle();
      const second = button(h.home.page.querySelectorAll(".work-item-line")[1], "詳細");
      assert.match(content(node("detail-position")), /MCS ID 61[\s\S]*緊急/, "a namesake on the next page also updates the open reader");
      assert.equal(first.getAttribute("aria-expanded"), "true");
      close.focus();
      h.run("closeDetailByReader()");
      assert.equal(first.getAttribute("aria-expanded"), "false");
      assert.equal(document.activeElement, first);
      assert.equal(first.scrollOptions.block, "nearest");

      h.answers.item = deferred;
      const late = first.onclick();
      const reads = h.asked.length;
      visitDetail.onclick();
      assert.equal(h.asked.length, reads);
      assert.ok(signal.aborted);
      release(answer(item)); await late;
      assert.equal(node("detail-title").textContent, "合成 患者1");
      assert.match(content(node("detail-position")), /患者ID 1[\s\S]*訪問/);
      assert.match(panel(), /2026年6月16日.*11:00[\s\S]*担当/);
      assert.doesNotMatch(panel(), /合成の根拠/);
      h.answers.item = () => answer(other, {evidence: [], missing: ["シグナルの記録は見つかっていません"]});
      await second.onclick();
      assert.equal(node("detail-title").textContent, "合成 同名");
      assert.equal(node("detail-position").querySelector(".record-number").textContent, "MCS ID 62");
      assert.match(panel(), /見つかっていないこと[\s\S]*シグナルの記録は見つかっていません/);
      button(node("detail-content"), "MCSの部屋を開く").onclick();
      assert.deepEqual(destinations.pop(), ["room", 62]);
      for (const wrong of [{item_id: other.item_id}, {project_id: 62}, {message_id: 711}, {kind: "task"},
        {signal_key: "別の項目"}, {last_seen_at: 99}, {state: "closed"}, {evidence: [{...evidence, message_id: 711}]},
        {evidence: [{...evidence, project_id: 62}]}]) {
        h.answers.item = () => answer(item, wrong);
        await first.onclick();
        assert.match(panel(), /照合できません/);
        assert.doesNotMatch(panel(), /合成の根拠/);
        assert.ok(button(node("detail-content"), "元の投稿を開く").hidden);
        h.run("closeDetailByReader()");
      }
      // The same room can carry multiple tasks or proposals, including some without a post link.
      const [, , taskDetail, loopDetail] = h.home.page.querySelectorAll(".work-item-line").map(row => button(row, "詳細"));
      for (const [row, opener, title, payload] of [
        [task, taskDetail, "合成の依頼", id => ({facts: {request_id: id, request_title: "合成の依頼"}})],
        [loop, loopDetail, "合成の候補", id => ({loop_candidate: {artifact_id: id}, facts: {loop_description: "合成の候補"},
          evidence: [{kind: "loop_evidence", text: "合成の引用"}]})],
      ]) {
        h.answers.item = () => answer(row, payload(999));
        await opener.onclick();
        assert.match(panel(), /照合できません/);
        assert.ok(!panel().includes(title));
        h.run("closeDetailByReader()");
        h.answers.item = () => answer(row, payload(row.external_target.request_id || row.external_target.loop_artifact_id));
        await opener.onclick();
        assert.ok(panel().includes(title));
        const source = button(node("detail-content"), "元の投稿を開く");
        assert.ok(source && !source.hidden);
        source.onclick();
        assert.deepEqual(destinations.pop(), ["post", 61, 710]);
      }
      // A signal can cite several posts without a message_id of its own. Each excerpt opens just its post.
      const posts = [evidence, {...evidence, message_id: 711, text: "合成の別の根拠"}];
      const links = () => node("detail-content").querySelector(".today-item-evidence").querySelectorAll("button");
      for (const bad of [{message_id: 0}, {message_id: "711"}, {project_id: 61}]) {
        h.answers.item = () => answer(other, {evidence: [evidence, {...posts[1], ...bad}]});
        await second.onclick();
        assert.match(panel(), /照合できません/);
        assert.equal(links().length, 0);
        h.run("closeDetailByReader()");
      }
      h.answers.item = () => answer(other, {evidence: posts});
      for (const [index, post] of posts.entries()) {
        await second.onclick();
        assert.ok(button(node("detail-content"), "MCSの部屋を開く").hidden);
        assert.equal(links().length, 2);
        const link = links()[index];
        assert.ok(content(link.parentNode).includes(post.text));
        link.onclick();
        assert.deepEqual(destinations.pop(), ["post", 62, post.message_id]);
        assert.equal(h.run("todayPlace().opened"), other.item_id);
        link.onclick();
        assert.deepEqual(destinations, [], "the disposed reader cannot navigate again");
      }
      await second.onclick();
      const previous = links()[1];
      state.generation = "new-publication";
      previous.onclick();
      state.generation = snapshot.generation_id;
      h.home.actor = 2;
      previous.onclick();
      h.run("checkPatientStateScope()");
      h.home.actor = 1;
      previous.onclick();
      assert.deepEqual(destinations, [], "even an already rendered excerpt belongs to one publication and reader");
      h.answers.item = () => {throw Object.assign(new Error("合成の非公開情報"), {status: 403});};
      await first.onclick();
      assert.ok(!detail.classList.contains("open"));
      const note = first.closest(".card").querySelector(".today-detail-denied");
      assert.match(content(note), /職員と患者の範囲/);
      assert.equal(note.getAttribute("role"), "alert");
      assert.equal(note.scrollOptions.block, "nearest");
      assert.equal(document.activeElement, first);
      assert.doesNotMatch(content(h.home.page), /非公開情報/);
      // A native dialog returns focus during abort, after the panel checked where focus was.
      for (const returnTo of [document.body, close]) {
        const denied = first.onclick();
        document.activeElement = document.body;
        h.run("detailRun.signal").addEventListener("abort", () => {document.activeElement = returnTo;}, {once: true});
        await denied;
        assert.equal(document.activeElement, first, "the full heading must not return focus to a hidden panel");
      }
      assert.equal(first.closest(".card").querySelectorAll(".today-detail-denied").length, 1);
      h.answers.item = deferred;
      for (const leave of [() => h.run("closeDetailByReader()"), () => {
        h.home.actor = 2; h.run("checkPatientStateScope()"); h.home.actor = 1;
      }, () => {h.home.assignmentRevision = "changed";}]) {
        const pending = first.onclick();
        assert.equal(first.closest(".card").querySelector(".today-detail-denied"), null);
        leave();
        release(answer(item)); await pending;
        assert.ok(!detail.classList.contains("open"));
        assert.doesNotMatch(panel(), /合成の根拠/);
      }
      const before = h.asked.length;
      first.onclick(); visitDetail.onclick();
      assert.equal(h.asked.length, before, "old buttons cannot read in a new assignment");
      assert.ok(!detail.classList.contains("open"));
      assert.deepEqual([h.moves, h.posts], [[], []]);
    } finally {
      h.run("closeDetail()");
      Object.assign(sandbox, {openLinkedMessage, openLinkedPatient});
      state.generation = generation;
      if (attach) {close.remove(); close.isConnected = wasConnected;}
    }
  });
}

function checkHeadingCaptionOverflow() {
  const height = sandbox.innerHeight, style = sandbox.getComputedStyle, active = document.activeElement;
  const frame = document.createElement("header"), group = document.createElement("div");
  const name = document.createElement("h1"), id = document.createElement("span"), meta = document.createElement("span");
  name.textContent = "合成患者・同じ読み方の甲";
  id.textContent = "患者ID 101";
  meta.textContent = "ごうせいかんじゃ・こう　1942-05-14生";
  frame.append(group, meta);
  group.append(name, id);
  frame.offsetWidth = 430;
  frame.scrollHeight = 90;
  name.getBoundingClientRect = () => ({height: 52});
  meta.clientWidth = 420;
  meta.scrollWidth = 518;
  try {
    sandbox.innerHeight = 812;
    sandbox.getComputedStyle = () => ({lineHeight: "26px"});
    const fit = sandbox.recordHeading(name, id, meta), display = group.querySelector(".heading-reveal");
    fit();
    assert.equal(display.hidden, false, "the clipped reading and birth date are available");
    assert.equal(group.classList.contains("short-heading"), false, "the complete name still fits in two lines");
    display.focus();
    sandbox.innerHeight = 310;
    fit();
    assert.equal(group.classList.contains("short-heading"), true, "a shallow window still folds a tall heading");
    sandbox.innerHeight = 812;
    fit();
    assert.equal(document.activeElement, display, "the caption still needs the same button");
    meta.scrollWidth = meta.clientWidth;
    fit();
    assert.equal(display.hidden, true);
    assert.equal(document.activeElement, name);
  } finally {
    sandbox.innerHeight = height;
    sandbox.getComputedStyle = style;
    document.activeElement = active;
  }
}

async function checkTodayFullHeading() {
  await withBoard(async h => {
    h.answers["hc/schedule"] = () => ({visits: [visit(1)]});
    const item = {item_id: "a".repeat(32), project_id: 61, patient_name: "合成の長い氏名".repeat(10),
      kind: "mention", message_id: 710, first_seen_at: 10, last_seen_at: 12};
    let release;
    h.answers.followups = params => params.cursor ? new Promise(resolve => {release = resolve;}) :
      {items: [item], next_cursor: "more"};
    h.answers.item = () => ({snapshot: {generation_id: h.run("state.generation")},
      item: {...item, state: "open", evidence: [], missing: []}});
    const row = (await h.open()).querySelector(".today-board-row"), open = button(row, "詳細");
    const create = document.createElement, dialogs = [], display = document.createElement("button");
    display.getClientRects = () => [{}];
    const changes = new Map(), originalObserver = sandbox.MutationObserver;
    sandbox.MutationObserver = class {
      constructor(update) {this.update = update;}
      observe(target) {changes.set(target, this.update);}
      disconnect() {
        for (const [target, update] of changes) if (update === this.update) changes.delete(target);
      }
    };
    const heading = (title, identity) => {
      const source = {get textContent() {return content(document.getElementById(identity));}};
      sandbox.showHeading(document.getElementById(title), source, display);
      return source;
    };
    document.createElement = function(tag) {
      const node = create.call(this, tag);
      if (tag === "dialog") {
        node.closed = 0;
        node.showModal = () => {node.open = true; dialogs.push(node);};
        node.close = () => {node.closed++; node.open = false; node.onclose();};
      }
      return node;
    };
    try {
      open.onclick();
      heading("detail-title", "detail-position");
      button(dialogs[0], "閉じる").onclick();
      heading("patient-name", "patient-id");
      h.run("closeDetailByReader()");
      assert.equal(dialogs[0].closed, 1, "closing a heading by hand releases its abort listener");
      assert.ok(dialogs[1].open, "a new page heading belongs to a different reader");
      dialogs[1].close();
      assert.equal(changes.size, 0);
      const more = button(h.home.page.querySelector(".today-queue"), "さらに表示").onclick();
      await button(h.home.page.querySelector(".work-item-line"), "詳細").onclick();
      const identity = heading("detail-title", "detail-position");
      assert.doesNotMatch(content(dialogs[2]), /MCS ID/);
      release({items: [{...item, item_id: "b".repeat(32), project_id: 62, message_id: 711}], next_cursor: null});
      await more;
      assert.ok(changes.has(identity), "the full heading observes the identity of its own detail");
      changes.get(identity)();
      assert.match(content(dialogs[2]), /MCS ID 61/);
      assert.doesNotMatch(content(dialogs[2]), /MCS ID 62/);
      h.run("closeDetailByReader()");
      assert.equal(changes.size, 0);
      open.onclick();
      heading("detail-title", "detail-position");
      assert.match(content(dialogs[3]), /合成 患者1[\s\S]*患者ID 1/);
      h.home.actor = 2;
      h.run("checkPatientStateScope()");
      assert.ok(!dialogs[3].isConnected && !dialogs[3].open, "a staff change also retires the copy outside the detail");
      assert.equal(dialogs[3].closed, 1);
      assert.equal(changes.size, 0);
      const title = {textContent: "合成の長い氏名"}, id = {textContent: "患者ID 12"};
      const meta = {textContent: "ゴウセイ 2000-01-01"};
      sandbox.showHeading(title, id, display, {meta});
      assert.match(content(dialogs[4]), /合成の長い氏名[\s\S]*患者ID 12[\s\S]*ゴウセイ 2000-01-01/);
      assert.ok([title, id, meta].every(node => changes.has(node)));
      meta.textContent = "変更後の読み方";
      changes.get(meta)();
      assert.ok(!dialogs[4].isConnected && !dialogs[4].open, "do not leave an outdated patient identifier on screen");
      assert.equal(changes.size, 0);
    } finally {
      document.createElement = create;
      if (originalObserver) sandbox.MutationObserver = originalObserver;
      else delete sandbox.MutationObserver;
      for (const dialog of dialogs) dialog.remove();
      h.run("closeDetail()");
    }
  });
}

async function checkTodayDetailReceipt() {
  await withBoard(async h => {
    const item = {item_id: "a".repeat(32), project_id: 61, patient_name: "合成 担当確認", kind: "mention",
      message_id: 710, first_seen_at: 10, last_seen_at: 12};
    const other = {...item, item_id: "b".repeat(32), project_id: 62, message_id: 711};
    const snapshot = {generation_id: h.run("state.generation")};
    h.answers.followups = () => ({snapshot, items: [item, other], next_cursor: null});
    h.answers.item = ({id}) => ({snapshot, item: {...(id === item.item_id ? item : other), state: "open", evidence: [], missing: []}});
    h.answers["hc/followup-marks"] = () => ({items: [{item_id: item.item_id, action: "confirmed", marked_at: 20}]});
    const list = (await h.open()).querySelector(".today-items"), [card, otherCard] = list.querySelectorAll(".card");
    const detail = () => document.getElementById("detail-content").querySelector(".today-detail-record").textContent;
    const open = () => button(card, "詳細").onclick(), assign = button(card, "自分が担当する");
    const send = () => assign.onclick({stopPropagation() {}});
    const {runOpsCommand} = sandbox;
    let finish, calls = 0;
    try {
      sandbox.runOpsCommand = async () => {
        calls++;
        return {receipt: new Promise(resolve => {finish = resolve;})};
      };
      const pending = send();
      await settle();
      await open();
      assert.match(detail(), /記録の反映を確認しています/);
      finish({outcome: "rejected", error: "request_changed"});
      await pending;
      assert.equal(detail(), card.querySelector(".today-result").textContent);
      assert.match(detail(), /記録できませんでした。.*一覧を開き直し/);
      assert.ok(!assign.disabled);

      sandbox.runOpsCommand = () => new Promise(resolve => {finish = resolve;});
      const preview = send();
      assert.match(detail(), /対象を確認/);
      finish(null);
      await preview;
      assert.equal(detail(), "確認済み", "a cancelled preview restores the previous mark");
      h.run("closeDetailByReader()");

      sandbox.runOpsCommand = async () => {
        calls++;
        return {uncertain: true, receipt: Promise.resolve({outcome: "unknown"}),
          read: () => new Promise(resolve => {finish = resolve;})};
      };
      const uncertain = send();
      await settle();
      await open();
      assert.match(detail(), /一覧で記録の結果を確認/);
      await send();
      assert.equal(calls, 2, "the action cannot be submitted again while the receipt is unknown");
      const lookup = button(card, "処理結果を確認").onclick();
      await button(otherCard, "詳細").onclick();
      finish({outcome: "rejected", error: "request_changed"});
      await lookup; await uncertain;
      assert.equal(detail(), "記録なし", "a late rejection must not replace the next patient's status");
      assert.match(content(card), /記録できませんでした/);
      await open();
      sandbox.runOpsCommand = async () => ({answer: {receipt: {command_id: "synthetic"}}, preview: {payload: {}},
        receipt: Promise.resolve({outcome: "applied"})});
      await send();
      assert.equal(detail(), "担当あり");
      assert.ok(assign.disabled);
    } finally {
      sandbox.runOpsCommand = runOpsCommand;
      h.run("closeDetail()");
    }
  }, {resident: true, user: {staff_id: 1}});
}

async function checkTodayWorkDetail() {
  await withBoard(async h => {
    const rows = [work(1), work(2, {visit_id: 41, patient_id: 1, patient_name: "合成 患者1", status: "blocked", blocked_reason: "合成の中断"})];
    h.answers["hc/pharmacy/work-items"] = workAnswer(rows, {done: [work(3, {status: "done", completed_at: 1781568000})]});
    const page = await h.open(), list = part(page, "やること");
    const [first, second] = list.querySelectorAll(".today-item-detail");
    const title = () => document.getElementById("detail-position").querySelector(".post-reference").textContent.trim();
    const panel = document.getElementById("detail-content");
    const before = h.asked.length;
    try {
      first.onclick();
      assert.equal(title(), "合成の作業1");
      second.onclick();
      assert.equal(title(), "合成の作業2");
      assert.match(content(panel), /中断の理由[\s\S]*合成の中断/);
      assert.equal(h.asked.length, before);
      assert.deepEqual([h.moves, h.posts], [[], []]);
      const picking = button(list, "中断 1件").onclick();
      first.onclick();
      assert.equal(h.run("state.detailOpener"), null, "a filter retires the previous selection before its read returns");
      await picking;
      const filtered = button(list, "詳細");
      filtered.onclick();
      assert.equal(title(), "合成の作業2");
      h.run("closeDetailByReader()");
      assert.equal(h.run("todayBoardPlace().filter"), "blocked");
      assert.equal(list.querySelector(".today-item-detail"), filtered);
      const finished = page.querySelector(".today-board-finished");
      finished.open = true; finished.ontoggle();
      button(finished, "詳細").onclick();
      assert.equal(title(), "合成の作業3");
      assert.match(content(panel), /完了日時/);
      finished.open = false; finished.ontoggle();
      assert.equal(h.run("state.detailOpener"), null);
      filtered.onclick();
      button(panel, "訪問の用件・集金を開く").onclick();
      const [, target] = h.moves.at(-1);
      assert.deepEqual([target.patient, target.section.visit, target.section.date, target.chartOrigin.row], [1, 41, DAY, "work:2"]);
    } finally {h.run("closeDetail()");}
  });
}

async function checkTodayPrescriptionReturn() {
  const navigate = sandbox.setScreen;
  for (const readOnly of [true, false]) await withBoard(async h => {
    const parts = visitParts();
    const {home, run} = h, nav = run("hcNav"), register = nav.registerView, state = run("state"), prior = {...state};
    const patient = {patient_id: 2, name: "合成 患者2", status: "active", version: 8, profile: {support: []}};
    h.answers["hc/schedule"] = () => ({visits: [visit(1), visit(2)]});
    h.answers["hc/patient"] = () => ({patient});
    h.answers["hc/visits"] = () => ({items: [visit(2)], more: false});
    const selected = {patient_id: 2, prescription_id: 7, issued_on: DAY, version: 3, lines: []};
    const confirmed = {...selected, prescription_id: 1, period_confirmed_at: 1};
    let items = [confirmed], saved;
    h.answers["hc/pharmacy/pending-periods"] = () => ({truncated: false, items: [{...selected, name: patient.name,
      institution: "合成医院", missing_start: readOnly}]});
    h.answers["hc/pharmacy/prescriptions"] = () => ({items, more: false});
    const row = key => home.page.querySelectorAll(".today-board-row").find(node => node.dataset.boardRow === key)
      .querySelector(".today-item-open");
    const backTo = async key => {
      const back = document.getElementById("patient-chips").querySelector(".notice-return");
      assert.equal(back.textContent, "今日に戻る");
      // The DOM stub retains focus on detached controls after the patient header is removed.
      document.activeElement = document.body;
      await back.onclick();
      await settle();
      assert.equal(document.activeElement, row(key));
    };
    const expectSelected = () => {
      const hits = home.page.querySelectorAll(".rx-record").filter(item => item.open);
      assert.deepEqual(hits.map(item => item.dataset.registerRecord), ["2:prescription_id:7"]);
      assert.equal(document.activeElement, hits[0].querySelector("summary"));
    };
    const {rxEntry, reviewAction} = sandbox;
    const label = readOnly ? "処方履歴" : "処方登録";
    try {
      sandbox.setScreen = navigate;
      sandbox.hcPost = async route => {h.posts.push(route);};
      // Use the real history and its post-registration callback, without submitting a prescription.
      sandbox.rxEntry = (rx, reload, ...args) => {saved = reload; return rxEntry(rx, reload, ...args);};
      nav.registerView = (id, data, current) => {
        if (current.workTarget?.section === "records") return sandbox.pharmacyPatientFlow(id, current, "records");
        const defaults = sandbox.rxDefaultsSection(id, current, sandbox.api, data.patient);
        const card = sandbox.rxHistory(id, current, null, sandbox.api, defaults.historyChanged);
        card.append(defaults);
        card.dataset.registerSection = "prescriptions";
        return card;
      };
      await navigate("today");
      await settle();
      const open = row("visit:2");
      assert.equal(open.querySelector(".chip-link").textContent, "訪問を開く");
      await open.onclick();
      await settle();
      parts.keep(home.page);
      assert.equal(home.chartOrigin.row, "visit:2");
      await button(home.page.querySelector(".pharmacy-flow"), label).onclick();
      await settle();
      assert.equal(home.patient, 2);
      const step = home.page.querySelector("[aria-current]");
      assert.deepEqual([step.getAttribute("aria-current"), step.textContent], ["step", label]);
      assert.equal(h.reads("hc/patient").at(-1).register_focus, "work");
      assert.equal(h.reads("hc/patient").at(-1).register_entry, "prescriptions");
      if (!readOnly) {
        items = [confirmed, selected];
        await saved(selected, {registered: true});
        await button(home.page.querySelector(".pharmacy-flow"), "訪問記録").onclick();
        await settle();
        parts.keep(home.page);
        const reopen = button(home.page.querySelector(".pharmacy-flow"), label);
        const draft = document.createElement("input");
        home.page.append(draft);
        draft.value = "合成の入力";
        sandbox.trackEditor(draft, true, "訪問記録");
        sandbox.reviewAction = () => false;
        await reopen.onclick();
        assert.ok(sandbox.hasEditors(home.page) && home.page.contains(draft));
        assert.equal(home.chartOrigin.row, "visit:2");
        sandbox.trackEditor(draft, false);
        await reopen.onclick();
        await settle();
        expectSelected();
      }
      await backTo("visit:2");
      for (const route of ["hc/pharmacy/prescriptions", "hc/patient"]) {
        items = [confirmed, selected];
        const answer = h.answers[route];
        h.answers[route] = () => {throw new Error("合成の読込失敗");};
        await row("rx:7").onclick();
        await settle();
        assert.equal(home.page.querySelector(".register-search-hit"), null);
        assert.doesNotMatch(content(home.page), /一覧で確認できません/);
        // A repeated failure still belongs to the same explicit request.
        await button(home.page.querySelector(".read-problem"), "もう一度読み込む").onclick();
        await settle();
        assert.doesNotMatch(content(home.page), /一覧で確認できません/);
        if (route === "hc/patient") {
          assert.equal(document.activeElement, button(home.page.querySelector(".read-problem"), "もう一度読み込む"));
          let reject;
          h.answers[route] = () => new Promise((_, fail) => {reject = fail;});
          const pending = button(home.page.querySelector(".read-problem"), "もう一度読み込む").onclick();
          await settle();
          const refresh = document.getElementById("refresh");
          refresh.focus();
          reject(new Error("合成の読込失敗"));
          await pending;
          await settle();
          assert.equal(document.activeElement, refresh);
        }
        h.answers[route] = answer;
        await button(home.page.querySelector(".read-problem"), "もう一度読み込む").onclick();
        await settle();
        expectSelected();
        assert.doesNotMatch(content(home.page), /一覧で確認できません/);
        await backTo("rx:7");
      }
      // Moving before the patient response must not discard a later history retry.
      const refresh = document.getElementById("refresh");
      const deferPatient = async open => {
        const answer = h.answers["hc/patient"];
        let release;
        h.answers["hc/patient"] = () => new Promise(resolve => {release = resolve;});
        const opening = open();
        await settle();
        refresh.focus();
        h.answers["hc/patient"] = answer;
        release(answer());
        await opening;
        await settle();
        assert.equal(document.activeElement, refresh);
        assert.equal(home.page.querySelector(".register-search-hit"), null);
      };
      for (const outcome of ["success", "retry", "stale", "changed-work"]) {
        const route = "hc/pharmacy/prescriptions", answer = h.answers[route], generation = state.generation;
        if (outcome !== "success") h.answers[route] = () => {throw new Error("合成の読込失敗");};
        await deferPatient(() => row("rx:7").onclick());
        assert.doesNotMatch(content(home.page), /一覧で確認できません/);
        if (outcome !== "success") {
          const retry = () => {
            assert.match(content(home.page), /いつもの調剤方法は未登録です/);
            const buttons = home.page.querySelectorAll("button").filter(node => node.textContent === "もう一度読み込む");
            assert.equal(buttons.length, 1, "the first history page owns the retry, including after another failure");
            return buttons[0].onclick();
          };
          await retry();
          await settle();
          h.answers[route] = answer;
          if (outcome === "stale") state.generation = "new-publication";
          if (outcome === "changed-work") {
            const turn = document.getElementById("heading-actions").firstElementChild.patientTurn;
            turn.workTarget = {...turn.workTarget, prescription: 1};
          }
          await retry();
          await settle();
          if (outcome === "retry") {
            expectSelected();
            assert.equal(Boolean(button(home.page, "直近の処方から写して作る")), !readOnly);
          } else assert.equal(home.page.querySelector(".register-search-hit"), null);
          state.generation = generation;
        }
        await backTo("rx:7");
      }
      let shown = false;
      await deferPatient(() => navigate("patients", {patient: 2, tab: "edit", section: "prescriptions",
        onShown: () => {shown = true;}}));
      assert.equal(shown, false, "moving away still cancels ordinary patient actions");
      await navigate("today");
      await settle();
      for (const failOnRetry of [false, true]) {
        const route = "hc/pharmacy/prescriptions", answer = h.answers[route];
        let reject;
        const pending = () => new Promise((_, fail) => {reject = fail;});
        h.answers[route] = failOnRetry ? () => {throw new Error("合成の読込失敗");} : pending;
        await row("rx:7").onclick();
        await settle();
        if (failOnRetry) {
          h.answers[route] = pending;
          button(home.page.querySelector(".read-problem"), "もう一度読み込む").onclick();
          await settle();
        }
        const back = document.getElementById("patient-chips").querySelector(".notice-return");
        back.focus();
        reject(new Error("合成の読込失敗"));
        await settle();
        assert.equal(document.activeElement, back);
        h.answers[route] = answer;
        await button(home.page.querySelector(".read-problem"), "もう一度読み込む").onclick();
        await settle();
        expectSelected();
        await backTo("rx:7");
      }
      {
        const route = "hc/pharmacy/prescriptions", answer = h.answers[route];
        h.answers[route] = () => {throw new Error("合成の読込失敗");};
        await row("rx:7").onclick();
        await settle();
        let release;
        h.answers[route] = () => new Promise(resolve => {release = resolve;});
        const retry = button(home.page.querySelector(".read-problem"), "もう一度読み込む").onclick();
        await settle();
        const back = document.getElementById("patient-chips").querySelector(".notice-return");
        back.focus();
        release(answer());
        await retry;
        await settle();
        assert.equal(document.activeElement, back);
        assert.equal(home.page.querySelector(".register-search-hit"), null);
        h.answers[route] = answer;
        await backTo("rx:7");
      }
      for (const available of [true, false]) {
        items = available ? [confirmed, selected] : [confirmed];
        await row("rx:7").onclick();
        await settle();
        assert.equal(home.chartOrigin.row, "rx:7");
        if (available) expectSelected();
        else {
          assert.match(content(home.page), /処方ID 7.*一覧で確認できません/);
          assert.equal(home.page.querySelector(".register-search-hit"), null);
          assert.ok(!home.page.querySelector(".rx-record").open);
          assert.doesNotMatch(content(home.page.querySelector(".pharmacy-flow")), /処方ID/);
        }
        await backTo("rx:7");
      }
      assert.deepEqual(h.posts, []);
    } finally {
      Object.assign(sandbox, {rxEntry, reviewAction});
      nav.registerView = register;
      Object.assign(state, prior);
      parts.close();
    }
  }, {readOnly});
}

async function checkBoardFilterAndReturn() {
  await withBoard(async h => {
    const rows = Array.from({length: 8}, (_, index) => work(index + 1, {due_date: "2026-06-10", assignee_staff_id: null, assignee_name: null}));
    rows.push(work(9), work(10, {status: "blocked", blocked_reason: "合成の中断"}));
    h.answers["hc/pharmacy/work-items"] = workAnswer(rows, {size: 6});
    const list = () => part(h.home.page, "やること").querySelector(".today-work-list");
    const shown = () => list().querySelectorAll(".today-board-row").filter(row => !row.hidden);
    await h.open();
    assert.equal(shown().length, 5, "a long list starts folded");
    assert.ok(button(list(), "すべて 10件") && button(list(), "担当なし 8件") && button(list(), "中断 1件"));
    await button(list(), "期限超過 8件").onclick(); await settle();
    assert.equal(h.reads("hc/pharmacy/work-items").at(-1).overdue, 1);
    assert.equal(document.activeElement, button(list(), "期限超過 8件"), "the filter keeps the focus it had");
    button(list(), "ほか 3件を表示").onclick();
    assert.equal(document.activeElement, shown()[5].querySelector(".today-item-open"));
    await button(list(), "さらに表示").onclick(); await settle();
    const order = shown().map(labels);
    assert.equal(order.length, 8);
    shown()[7].querySelector("button").onclick();
    const [screen, target] = h.moves.at(-1);
    assert.deepEqual([screen, target.patient, target.tab, {...target.section}],
      ["patients", 8, "visits", {visit: 48, date: DAY, work: true}]);
    assert.equal(target.chartOrigin.screen, "today");
    const before = h.reads("hc/pharmacy/work-items").length;
    await h.open({noticeTarget: target.chartOrigin});
    assert.deepEqual(h.reads("hc/pharmacy/work-items").slice(before).filter(params => params.through)
      .map(params => [params.overdue, params.offset]), [[1, 0], [1, 6]], "the same filter and the same pages are read again");
    assert.deepEqual(shown().map(labels), order, "the same order comes back");
    assert.equal(document.activeElement, shown()[7].querySelector("button"), "and the line that was opened takes the focus");
    assert.doesNotMatch(content(h.home.page), /元のお知らせを今回の一覧で確認できませんでした/);
    assert.equal(document.activeElement.scrollOptions?.block, "center");
    // A line was opened, but the reader comes to this screen another way: nothing takes the focus or scrolls.
    shown()[7].querySelector("button").onclick();
    await h.open();
    assert.equal(document.activeElement, document.getElementById("patient-name"));
    assert.ok(shown().every(row => !row.querySelector("button").scrollOptions));
    const origin = () => h.moves.at(-1)[1].chartOrigin;
    // The reader has scrolled while the lists were read: the page stays where it is.
    shown()[7].querySelector("button").onclick();
    const scrolling = h.run("showToday")({focusHeading: true, noticeTarget: origin()}), scroller = h.run("scroller")();
    document.activeElement = document.getElementById("patient-name");
    scroller.scrollTop = 240;
    try {
      await scrolling; await settle();
      assert.equal(document.activeElement, document.getElementById("patient-name"));
      assert.ok(shown().every(row => !row.querySelector("button").scrollOptions));
    } finally {scroller.scrollTop = 0;}
    // The line has left the list: the heading is the nearest place that still exists.
    shown()[0].querySelector("button").onclick();
    h.answers["hc/pharmacy/work-items"] = workAnswer(rows.slice(1), {size: 6});
    await h.open({noticeTarget: origin()});
    assert.equal(document.activeElement.textContent, "やること");
    // Focus the reader has already moved is left alone.
    shown()[0].querySelector("button").onclick();
    const field = document.createElement("input");
    const reading = h.run("showToday")({focusHeading: true, noticeTarget: origin()});
    document.activeElement = field;
    await reading; await settle();
    assert.equal(document.activeElement, field);
  });
}

// A list above the opened line is still being read: the line waits for it, or that list would push it out of view.
async function checkBoardReturnWaitsForListsAbove() {
  await withBoard(async h => {
    const schedule = () => ({visits: [visit(1, {progress: null})]});
    const items = workAnswer([work(1), work(2)], {done: [work(9, {status: "done", completed_at: 1781568000})]});
    const tasks = () => part(h.home.page, "やること"), finished = () => h.home.page.querySelector(".today-board-finished");
    const line = (list, key) => list.querySelectorAll(".today-board-row").find(row => row.dataset.boardRow === key)?.querySelector("button");
    const rx = "hc/pharmacy/pending-periods";
    const periods = () => ({truncated: false, limit: 200, items: [{patient_id: 2, name: "合成 患者2", prescription_id: 7, issued_on: DAY,
      institution: "合成医院", missing_start: false}]});
    const rxRows = () => ({querySelectorAll: selector => tasks().querySelectorAll(selector).filter(row => row.dataset.boardRow.startsWith("rx:"))});
    for (const [route, above, list, key, qualifications = []] of [
      // Only a pharmacist's board puts the unconfirmed periods above the work.
      [rx, rxRows, tasks, "work:2", ["pharmacy.pharmacist"]],
      ["hc/schedule", () => part(h.home.page, "今日の訪問の一覧"), tasks, "work:2"],
      ["hc/pharmacy/work-items", tasks, finished, "work:9"],
    ]) {
      const answers = {"hc/schedule": schedule, "hc/pharmacy/work-items": items, [rx]: route === rx ? periods : undefined};
      Object.assign(h.answers, answers);
      h.home.staff = [{staff_id: 1, name: "合成 一", active: true, qualifications}];
      await h.open();
      if (route === rx) assert.equal(line(tasks(), "rx:7").querySelector(".chip-link").textContent, "処方を開く");
      line(list(), key).onclick();
      let release;
      const held = new Promise(resolve => {release = resolve;});
      // Only the list above is held. The finished work comes from the same route and arrives first.
      h.answers[route] = params => params.completed_on ? answers[route](params) : held.then(() => answers[route](params));
      try {
        await h.open({noticeTarget: h.moves.at(-1)[1].chartOrigin});
        assert.equal(above().querySelectorAll(".today-board-row").length, 0, `${route} is still being read`);
        assert.ok(line(list(), key), "the opened line is already drawn");
        assert.equal(document.activeElement, document.getElementById("patient-name"));
        assert.equal(line(list(), key).scrollOptions, undefined, "nothing scrolls while a list above can still grow");
      } finally {release();}
      await settle();
      assert.ok(above().querySelectorAll(".today-board-row").length);
      assert.equal(document.activeElement, line(list(), key), "the line takes the focus once the list above is there");
      assert.equal(document.activeElement.scrollOptions?.block, "center");
    }
    assert.equal(finished().open, true, "the folded list opens for its line");
  });
}

async function checkBoardFailuresStayApart() {
  await withBoard(async h => {
    h.home.scope = "mine";
    h.home.scopeResolved = {patients: [1, 2], projects: []};
    const schedule = () => ({visits: [visit(1, {progress: progress("planned")})]});
    const items = workAnswer([work(2)]);
    const periods = () => ({items: [{patient_id: 2, name: "合成 患者2", prescription_id: 7, issued_on: DAY, institution: "合成医院",
      missing_start: false}, {patient_id: 8, name: "合成 範囲外", prescription_id: 8, issued_on: DAY, institution: "", missing_start: false}],
    truncated: false, limit: 200});
    const fail = () => {throw new Error("合成の失敗");};
    const all = {"hc/schedule": schedule, "hc/pharmacy/work-items": items, "hc/pharmacy/pending-periods": periods};
    const texts = {"hc/schedule": /合成 患者1/, "hc/pharmacy/work-items": /合成の作業2/, "hc/pharmacy/pending-periods": /合成医院/};
    for (const broken of Object.keys(all)) {
      Object.assign(h.answers, all, {[broken]: fail});
      const page = await h.open();
      for (const [route, text] of Object.entries(texts)) {
        if (route === broken) assert.doesNotMatch(content(page), text);
        else assert.match(content(page), text, `${broken} の失敗で ${route} の行が消えない`);
      }
      assert.match(content(page), /読み込めませんでした|取得できませんでした/, "a failed read is not an empty list");
      assert.doesNotMatch(content(page), /合成 範囲外/, "a patient outside the range is never named");
    }
    h.answers["hc/pharmacy/work-items"] = params => params.completed_on ? fail() : items(params);
    Object.assign(h.answers, {"hc/schedule": schedule, "hc/pharmacy/pending-periods": periods});
    const page = await h.open();
    assert.match(content(page.querySelector(".today-board-finished")), /完了 0件（訪問業務は未確認）[\s\S]*完了した訪問業務を取得できませんでした/);
    // The range changes under the screen: the visits go, the other parts are left to their own reads.
    h.home.scopeResolved = {patients: [], projects: []};
    page.querySelector(".today-visit-line").querySelector("button").onclick();
    assert.equal(part(page, "今日の訪問の一覧").hidden, true);
    assert.doesNotMatch(content(part(page, "今日の訪問の一覧")), /合成 患者1/);
    assert.match(content(part(page, "やること")), /合成の作業2/);
  });
}

async function checkBoardWithoutModule() {
  await withBoard(async h => {
    h.home.meta.modules = [];
    h.answers["hc/schedule"] = () => ({visits: [visit(1), visit(2, {status: "done"})]});
    const page = await h.open();
    assert.equal(part(page, "やること"), undefined);
    assert.ok(!h.asked.some(([route]) => route.startsWith("hc/pharmacy/")));
    const visits = part(page, "今日の訪問の一覧");
    const buttons = visits.querySelectorAll("button");
    assert.equal(buttons.length, 2);
    assert.match(content(buttons[0]), /合成 患者1（患者ID 1）[\s\S]*訪問を開く/);
    assert.equal(buttons[1].textContent, "詳細");
    assert.doesNotMatch(content(visits), /進行の記録/);
    assert.equal(page.querySelector(".today-board-finished").querySelector("summary").textContent, "完了 1件");
  });
}

async function checkBoardRecords() {
  await withBoard(async h => {
    let phase = progress("planned"), refuse = null;
    h.answers["hc/schedule"] = () => ({visits: [visit(1, {progress: phase})]});
    sandbox.hcPost = async (op, body, {verify}) => {
      h.posts.push([op, {...body}]);
      if (refuse) throw Object.assign(new Error("合成の拒否"), {code: refuse});
      phase = progress(body.to, phase.version + 1);
      const saved = {run: {visit: visit(1), supported: true, episode: {phase: body.to, version: phase.version}}};
      assert.ok(verify(saved));
      for (const mismatch of [{visit_id: 2}, {patient_id: 2}, {patient_version: 9}, {patient_version: undefined}, {staff_id: 2}, {created_at: 20},
        {version: 4}, {kind: "pharmacy.delivery"}, {status: "done"}])
        assert.ok(!verify({run: {...saved.run, visit: visit(1, mismatch)}}), "the day row still belongs to the same visit");
      assert.ok(!verify({}) && !verify({run: {...saved.run, supported: false}}));
      return saved;
    };
    await h.open();
    const visits = () => part(h.home.page, "今日の訪問の一覧");
    const depart = button(visits(), "出発を記録");
    depart.focus();
    await depart.onclick(); await settle();
    assert.deepEqual(h.posts, [["pharmacy/visit-run.progress",
      {visit: 1, expected_patient_version: 8, expected_visit_version: 3, expected_episode_version: 2, to: "departed"}]]);
    assert.match(visits().querySelector(".record-result").textContent, /出発を記録しました/);
    assert.ok(button(visits(), "到着を記録"), "the row now offers the next record");
    assert.equal(document.activeElement, visits().querySelector(".today-board-row").querySelector("button"));
    for (const [code, text] of [["version_conflict", /記録していません。患者情報か訪問の内容が変わったため、一覧を更新しました/],
      ["outcome_unknown", /記録できたか確認できません/]]) {
      refuse = code;
      const before = [h.posts.length, h.reads("hc/schedule").length];
      await button(visits(), "到着を記録").onclick(); await settle();
      assert.deepEqual([h.posts.length, h.reads("hc/schedule").length], [before[0] + 1, before[1] + 1], "read again, never sent again");
      assert.match(visits().querySelector(".record-result").textContent, text);
    }
    h.home.actor = null;
    const sent = h.posts.length;
    await button(visits(), "到着を記録").onclick();
    assert.equal(h.posts.length, sent, "an operator has to be chosen first");
    h.home.actor = 1;
    h.answers["hc/schedule"] = () => ({visits: [visit(1, {progress: phase, patient_version: undefined})]});
    await h.open();
    const reads = h.reads("hc/schedule").length;
    await button(visits(), "到着を記録").onclick(); await settle();
    assert.equal(h.posts.length, sent, "a legacy board without the patient version must not submit");
    assert.equal(h.reads("hc/schedule").length, reads + 1);
    h.home.readOnly = true;
    await h.open();
    assert.equal(button(visits(), "到着を記録").hidden, true);
  });
}

async function checkReceiptBacklogRow() {
  await withBoard(async h => {
    const rows = [receipt(1), receipt(2), receipt(3, {assignment: "unassigned", assignee_staff_id: null}),
      receipt(4, {assignment: "no_visit", assignee_staff_id: null})];
    h.answers["hc/pharmacy/receipts.entry-backlog"] = receiptAnswer(rows);
    const tasks = part(await h.open(), "やること");
    assert.equal(tasks.querySelector("h4").textContent, "処方箋", "the receipt row is the first compact row");
    const main = tasks.querySelector(".rx-entry-backlog-open");
    assert.match(content(main), /入力待ち 4枚/);
    assert.match(content(main), /自分 2枚・担当なし 1枚・訪問なし 1枚/);
    assert.deepEqual(h.reads("hc/pharmacy/receipts.entry-backlog").map(params => [params.actor, params.assignment, params.offset, params.scope]),
      [[1, undefined, 0, "all"]]);
    await main.onclick();
    assert.equal(JSON.stringify(h.moves.at(-1)), JSON.stringify(["pharmacy.office", {receiptBacklog: {filter: "mine", origin: "today"}}]));
    await button(tasks, "訪問なし 1件").onclick();
    assert.equal(JSON.stringify(h.moves.at(-1)), JSON.stringify(["pharmacy.office", {receiptBacklog: {filter: "no_visit", origin: "today"}}]));
    assert.deepEqual(h.posts, []);
  });
  await withBoard(async h => {
    h.answers["hc/pharmacy/receipts.entry-backlog"] = () => emptyReceiptBacklog();
    const tasks = part(await h.open(), "やること");
    assert.equal(tasks.querySelector(".rx-entry-backlog-open"), null);
    assert.doesNotMatch(content(tasks), /入力待ち/);
    assert.equal(h.reads("hc/pharmacy/receipts.entry-backlog").length, 1);
  });
  await withBoard(async h => {
    let failures = 1;
    h.answers["hc/pharmacy/receipts.entry-backlog"] = () => {
      if (failures--) throw new Error("合成の通信失敗");
      return emptyReceiptBacklog();
    };
    const tasks = part(await h.open(), "やること");
    assert.match(content(tasks), /入力待ちの受取を取得できませんでした/);
    await button(tasks, "もう一度読み込む").onclick();
    await settle();
    assert.equal(tasks.querySelector(".rx-entry-backlog-open"), null);
    assert.equal(h.reads("hc/pharmacy/receipts.entry-backlog").length, 2);
  });
}
async function checkBoardOrderByOccupation() {
  await withBoard(async h => {
    h.answers["hc/pharmacy/work-items"] = workAnswer([work(1)]);
    h.answers["hc/pharmacy/pending-periods"] = () => ({truncated: false, limit: 200, items: [true, false, false].map((missing, index) =>
      ({patient_id: index + 1, name: "合成 患者" + (index + 1), prescription_id: index + 1, issued_on: DAY, institution: "合成医院",
        missing_start: missing}))});
    const orders = {};
    let rows;
    for (const code of ["pharmacy.pharmacist", "core.clerk", "合成の職種"]) {
      h.home.staff = [{staff_id: 1, name: "合成 一", active: true, qualifications: [code]}];
      const tasks = part(await h.open(), "やること");
      orders[code] = tasks.querySelectorAll("h4").map(node => node.textContent);
      const own = tasks.querySelectorAll(".today-board-row").map(row => row.dataset.boardRow).sort();
      assert.deepEqual(own, rows ||= own, "the same lines for everyone");
    }
    const [periods, starts, items] = ["服用期間の確定待ち 2件", "服用開始日の未入力 1件", "訪問業務"];
    assert.deepEqual([...orders["pharmacy.pharmacist"]], [periods, items, starts]);
    assert.deepEqual([...orders["core.clerk"]], [starts, items, periods]);
    assert.deepEqual([...orders["合成の職種"]], [items, periods, starts]);
  });
}

// From the today list to a patient's original post, back to the list and on to the next item, through the real screens.
async function checkTodayWalkthrough() {
  const navigate = sandbox.setScreen;
  await withBoard(async h => {
    sandbox.setScreen = navigate;
    residentSession();
    const {run, home} = h, item = id => ({item_id: String(id).repeat(32), kind: "task", project_id: id, message_id: id * 100,
      patient_name: "合成 患者" + id, reason: "合成の理由", first_seen_at: 1781568000, last_seen_at: 1781568000, opened_at: 1781568000});
    Object.assign(home, {scope: "mine", scopeResolved: {patients: [1, 2], projects: [1, 2]}, todayKind: "task"});
    let hold = null;
    Object.assign(h.answers, {
      followups: () => ({items: [item(1), item(2)], next_cursor: null, not_counted: [], counts: {task: 2}, snapshot: {generated_at: 0}}),
      patients: () => ({items: [1, 2].map(id => ({project_id: id, heading: "合成 患者" + id, message_count: 1})), next_cursor: null}),
      evidence: async params => {
        if (hold) await hold;
        return {message: {project_id: params.project, message_id: params.message, sender_name: "合成 看護師", posted_at_ts: 1781568000,
          body_text: "合成の本文" + params.project, body_state: "full", body_complete: true}};
      },
    });
    const savedState = {...run("state")}, detail = document.getElementById("detail-content");
    const heads = () => home.page.querySelectorAll(".work-item-head");
    const today = async () => {
      document.activeElement = document.getElementById("patient-name");
      await run('setScreen("today")'); await settle();
    };
    try {
      await today();
      assert.equal(heads().length, 2);
      heads()[0].onclick(); await settle();
      assert.equal(run("state.project"), 1);
      assert.match(content(detail), /合成の本文1/);
      run("scroller")().scrollTop = 320;
      await today();
      assert.equal(run("scroller")().scrollTop, 0, "the patient's place is not carried to the list");
      assert.deepEqual([home.mode, home.scope, home.todayKind], ["today", "mine", "task"], "the range and the kind survive the trip");
      const params = h.reads("followups").at(-1);
      assert.deepEqual([params.kinds, params.scope], ["task", "mine"]);
      assert.equal(home.page.querySelectorAll("select").find(node => node.id === "followup-filter").value, "task");
      assert.equal(document.activeElement, heads()[0], "the opened line takes the focus again");
      assert.equal(heads()[0].scrollOptions?.block, "center", "and is scrolled back into view");
      assert.equal(heads()[1].scrollOptions, undefined);
      heads()[1].onclick(); await settle();
      assert.equal(run("state.project"), 2);
      assert.match(content(detail), /合成の本文2/);
      // A task with no post on its list row still has an exact destination in the verified excerpt.
      const task = {...item(1), message_id: null, external_target: {target_kind: "task", request_id: 31}};
      h.answers.followups = () => ({items: [task], next_cursor: null, counts: {task: 1}, snapshot: {generated_at: 0}});
      h.answers.item = () => ({snapshot: {generation_id: run("state.generation")}, item: {...task, state: "open",
        facts: {request_id: 31}, evidence: [{kind: "post", message_id: 109, text: "合成の抜粋"}], missing: []}});
      await today();
      await button(home.page.querySelector(".work-item-line"), "詳細").onclick();
      button(detail, "元の投稿を開く").onclick(); await settle();
      const source = h.reads("evidence").at(-1);
      assert.deepEqual([run("state.project"), source.project, source.message], [1, 1, 109]);
      assert.match(content(detail), /合成の本文1/);
      // The login ends while the board is being read: the page is hidden at once and the late answer draws no name.
      let release;
      const visits = [visit(1, {progress: null, patient_name: "合成 遅着"})];
      h.answers["hc/schedule"] = () => new Promise(resolve => {release = () => resolve({visits});});
      await today();
      document.documentElement = {hidden: false};
      const left = [];
      sandbox.window = {removeEventListener() {}};
      sandbox.location = {hash: "", replace: path => left.push(path)};
      sandbox.api = realApi;
      sandbox.fetch = async () => ({status: 403, ok: false, headers: {get: key => key === "X-MCS-Session" ? "required" : null},
        json: async () => {throw new SyntaxError("not JSON");}});
      run('state.generation = "g"');
      await run("checkSnapshotGeneration()");
      assert.equal(document.documentElement.hidden, true, "the patient's name and post leave the screen with the login");
      assert.equal(left.length, 1);
      release(); await settle();
      assert.doesNotMatch(content(home.page), /合成 遅着/);
    } finally {Object.assign(run("state"), savedState);}
  });
}

// The way back from a waiting contact leads to its own line, never to the ledger's notices.
async function checkContactReturn() {
  await withBoard(async h => {
    h.home.meta.contact_purposes = {};
    const contact = id => ({thread_id: id, contact_id: id, patient_id: id, patient: "合成 患者" + id, purpose_label: "合成の用件",
      recipient_name: "合成 家族", result_label: "不在", contacted_at: "2026-06-15T09:00", next_staff_id: null, due_date: "", overdue: false});
    let items = [contact(1), contact(2)];
    h.answers["hc/contact-followups"] = () => ({items, omitted: 0});
    const box = () => h.home.page.querySelector(".contact-replies");
    const names = () => box().querySelectorAll(".notice-patient"), origin = () => h.moves.at(-1)[1].chartOrigin;
    await h.open();
    names()[1].onclick();
    assert.deepEqual([origin().screen, origin().contact], ["today", 2]);
    await h.open({noticeTarget: origin()});
    assert.equal(document.activeElement, names()[1]);
    assert.doesNotMatch(content(h.home.page), /元のお知らせを今回の一覧で確認できませんでした/);
    items = [contact(1)];
    await h.open({noticeTarget: origin()});
    assert.match(document.activeElement.textContent, /連絡の返事待ち 1件/, "without the line, its list's heading");
    items = [];
    await h.open({noticeTarget: origin()});
    assert.equal(document.activeElement, document.getElementById("patient-name"));
    assert.doesNotMatch(content(h.home.page), /元のお知らせを今回の一覧で確認できませんでした/);
    // Focus the reader has already moved is left alone.
    items = [contact(1), contact(2)];
    const reading = h.run("showToday")({focusHeading: true, noticeTarget: origin()}), field = document.createElement("input");
    document.activeElement = field;
    await reading; await settle();
    assert.equal(document.activeElement, field);
  });
}

// So does the way back from a visit whose contact is open, also when it is further down than the first lines.
async function checkOpenContactReturn() {
  await withBoard(async h => {
    h.home.meta.contact_purposes = {};
    const open = id => visit(id, {start_time: "10:00", contact: {state: "none", recorded: false}});
    let items = Array.from({length: 25}, (_, index) => open(index + 1));
    h.answers["hc/visit-contacts"] = () => ({items});
    const box = () => h.home.page.querySelectorAll(".contact-followups").find(node => !node.matches(".contact-replies"));
    const names = () => box().querySelectorAll(".notice-patient"), origin = () => h.moves.at(-1)[1].chartOrigin;
    await h.open();
    assert.equal(names().length, 20);
    button(box(), "続きを表示（残り5件）").onclick();
    names()[22].onclick();
    assert.deepEqual([origin().screen, origin().visitContact], ["today", 23]);
    await h.open({noticeTarget: origin()});
    assert.equal(names().length, 25);
    assert.equal(document.activeElement, names()[22]);
    assert.doesNotMatch(content(h.home.page), /元のお知らせを今回の一覧で確認できませんでした/);
    items = [open(1)];
    await h.open({noticeTarget: origin()});
    assert.match(document.activeElement.textContent, /連絡が未確定の訪問 1件/, "without the line, its list's heading");
    items = [];
    await h.open({noticeTarget: origin()});
    assert.equal(document.activeElement, document.getElementById("patient-name"));
    assert.doesNotMatch(content(h.home.page), /元のお知らせを今回の一覧で確認できませんでした/);
  });
}

// A visit whose contact is open is named once, in the list above the notices, and never in neither of the two.
async function checkOpenContactsNamedOnce() {
  await withBoard(async h => {
    Object.assign(h.home.meta, {contact_purposes: {}});
    const contact = {state: "none", recorded: false}, member = {contact, round_id: 8, facility_name: "合成施設"};
    const notice = (id, due) => ({notice_id: "core:core.visit_contact:visit:" + id, rule: "core.visit_contact", priority: "normal",
      label: "訪問前の連絡の確定が記録されていない", detail: "訪問前の連絡の記録がありません", patient_id: id, patient: "合成 患者" + id, visit_id: id, due});
    h.answers["hc/notices"] = () => ({acked_items: [{...notice(4, DAY), ack: {ack_id: 1, note: "合成の理由"}}], items: [notice(1, DAY), notice(2, DAY),
      notice(3, DAY), notice(9, "2026-06-18"),
      {notice_id: "core:core.no_next_visit:patient:1", rule: "core.no_next_visit", priority: "high", label: "次の訪問が決まっていない", patient_id: 1, patient: "合成 患者1"}]});
    const answered = () => ({items: [visit(1, {contact}), visit(2, member), visit(3, member), visit(4, {contact})]});
    h.answers["hc/visit-contacts"] = answered;
    const panel = () => h.home.page.querySelectorAll(".contact-followups").find(box => !box.matches(".contact-replies"));
    const notices = () => h.home.page.querySelector(".hc-notices");
    const named = () => notices().querySelectorAll(".notice-row").map(row => row.noticeId);
    const kept = ["core:core.no_next_visit:patient:1", "core:core.visit_contact:visit:9"];
    await h.open();
    assert.match(content(panel()), /連絡が未確定の訪問 4件/, "an acknowledged notice does not take its visit off the list");
    assert.deepEqual([...named()], kept, "a later day is only in the notices");
    assert.match(content(notices()), /台帳のお知らせ 2件[^]*確認済みのお知らせ 1件/);
    // Without the list, every notice stays; read again, the two are in step.
    h.answers["hc/visit-contacts"] = () => {throw new Error("合成の失敗");};
    await h.open();
    assert.match(content(panel()), /訪問前の連絡を読み込めませんでした/);
    assert.match(content(notices()), /台帳のお知らせ 5件/);
    h.answers["hc/visit-contacts"] = answered;
    await button(panel(), "もう一度読み込む").onclick(); await settle();
    assert.match(content(panel()), /連絡が未確定の訪問 4件/);
    assert.deepEqual([...named()], kept);
    // A list kept for its unsaved form no longer tells what it names. Reading it again reads the notices too.
    const track = h.run("trackEditor"), draft = document.createElement("input"), moved = [...kept, "core:core.visit_contact:visit:1"].sort();
    panel().append(draft);
    track(draft, true, "連絡を記録");
    try {
      h.answers["hc/visit-contacts"] = () => ({items: answered().items.slice(1)});
      await h.run("rereadVisitContacts")(); await settle();
      assert.match(content(panel()), /訪問前の連絡の再表示を保留しています/);
      assert.match(content(notices()), /台帳のお知らせ 5件/, "a visit moved to a later day is in the notices meanwhile");
    } finally {track(draft, false);}
    await button(panel(), "訪問前の連絡の表示を更新する").onclick(); await settle();
    assert.match(content(panel()), /連絡が未確定の訪問 3件/);
    assert.deepEqual([...named()].sort(), moved, "it left the list and stays in the notices");
  });
}

// A slow list of open contacts does not hold the notices back, and its answer does not take away what is being recorded.
async function checkNoticesBeforeContacts() {
  await withBoard(async h => {
    Object.assign(h.home.meta, {contact_purposes: {}});
    const notice = {notice_id: "core:core.visit_contact:visit:1", rule: "core.visit_contact", priority: "normal", label: "訪問前の連絡の確定が記録されていない",
      patient_id: 1, patient: "合成 患者1", visit_id: 1, due: DAY};
    const high = {notice_id: "core:core.no_next_visit:patient:2", rule: "core.no_next_visit", priority: "high", label: "次の訪問が決まっていない",
      patient_id: 2, patient: "合成 患者2"};
    h.answers["hc/notices"] = () => ({acked_items: [], items: [notice, high]});
    let release;
    h.answers["hc/visit-contacts"] = () => new Promise(resolve => {
      release = () => resolve({items: [visit(1, {contact: {state: "none", recorded: false}})]});
    });
    const card = () => h.home.page.querySelector(".hc-notices"), rows = () => card().querySelectorAll(".notice-row");
    const early = () => {
      assert.match(content(h.home.page.querySelector(".today-notice-band")), /要対応のお知らせ 1件/);
      assert.equal(rows().length, 2, "the notices are drawn before the list answers");
    };
    await h.open();
    early();
    const count = h.reads("hc/notices").length;
    release(); await settle();
    assert.deepEqual(rows().map(row => row.noticeId), [high.notice_id]);
    assert.equal(h.reads("hc/notices").length, count, "without asking the server again");
    // The dialog's own line stays until the dialog is answered.
    const review = sandbox.noticeReview;
    let answer;
    sandbox.noticeReview = () => new Promise(resolve => {answer = resolve;});
    try {
      await h.open();
      early();
      const line = rows().find(row => row.noticeId === notice.notice_id);
      line.querySelector(".notice-action").onclick();
      release(); await settle();
      assert.ok(rows().includes(line));
      answer(null); await settle();
      assert.deepEqual(rows().map(row => row.noticeId), [high.notice_id]);
    } finally {sandbox.noticeReview = review;}
    // So does a form opened in the notices.
    await h.open();
    early();
    const form = document.createElement("form");
    rows()[0].append(form);
    release(); await settle();
    assert.ok(card().contains(form));
  });
}

async function checkTodayOperatorDraft() {
  await withBoard(async h => {
    const {home, run, answers} = h;
    const state = run("state"), {onSelect, onSearch} = state;
    const doc = Object.create(document), ids = new Map();
    doc.body = document.createElement("body");
    doc.getElementById = id => {
      if (!ids.has(id)) ids.set(id, document.createElement(id === "hc-actor" ? "select" : "div"));
      return ids.get(id);
    };
    const operator = doc.getElementById("hc-actor");
    const noop = () => {};
    const stubs = {document: doc, loadSections: noop, loadScopeBar: () => true, watchScreenLinks: noop, installAccountMenu: noop,
      installQuickCreate: noop, restoreScreenFromHash: noop, checkSnapshotGeneration: noop, startNotificationCenter: noop,
      updateAccountMenu: noop, chatCheckEpoch: noop, reviewAction: async () => false, fail: error => {throw error;}};
    const saved = Object.fromEntries(Object.keys(stubs).map(name => [name, sandbox[name]]));
    const memo = document.createElement("textarea");
    try {
      Object.assign(sandbox, stubs);
      Object.assign(answers, {session: () => ({homecare: true, resident: false, user: null}), "hc/meta": () => home.meta,
        "hc/staff": () => ({items: [1, 2].map(staff_id => ({staff_id, name: "合成" + staff_id, active: true}))})});
      home.actor = null;
      await sandbox.initHomecare();
      assert.equal(home.actor, null);
      answers.followups = () => ({items: [], counts: {urgent: home.actor === 2 ? 2 : 1},
        next_cursor: null, not_counted: [], computed: true});
      const page = await h.open(), card = page.querySelector(".hc-notices");
      const choose = id => {operator.value = String(id); return operator.onchange();};
      const links = () => home.page.querySelector(".today-section-links");
      assert.match(content(links()), /MCS緊急\s*1件/);
      card.append(memo);
      memo.value = "合成の連絡";
      sandbox.trackEditor(memo, true, "連絡を記録");
      await choose(1);
      assert.equal(home.actor, 1);
      assert.equal(home.page, page, "the first selection keeps the unowned memo");
      assert.equal(memo.value, "合成の連絡");
      assert.match(content(links()), /MCS緊急\s*1件/);
      assert.ok(sandbox.hasEditors(page));
      await choose(2);
      assert.equal(home.actor, 1);
      assert.equal(String(operator.value), "1");
      assert.ok(sandbox.hasEditors(page));
      assert.equal(document.activeElement, memo);
      sandbox.reviewAction = async () => true;
      await choose(2);
      assert.equal(home.actor, 2);
      assert.notEqual(home.page, page);
      assert.equal(home.page.contains(memo), false);
      assert.match(content(links()), /MCS緊急\s*2件/);
      // No editor needs confirmation. The new operator still needs fresh links and a working jump.
      await choose(1);
      assert.equal(home.actor, 1);
      assert.match(content(links()), /MCS緊急\s*1件/);
      links().querySelectorAll("button").find(b => content(b).includes("MCS緊急")).onclick();
      assert.equal(document.activeElement.textContent, "MCSの確認項目");
      const followups = answers.followups;
      let complete;
      answers.followups = () => new Promise(resolve => {complete = resolve;});
      const pending = choose(2);
      await settle();
      assert.equal(typeof complete, "function");
      const old = home.page;
      answers.followups = followups;
      await choose(1);
      assert.notEqual(home.page, old);
      complete({...followups(), counts: {urgent: 42}});
      await pending;
      assert.match(content(links()), /MCS緊急\s*1件/);
      assert.doesNotMatch(content(links()), /42件/);
      assert.equal(h.posts.length, 0);
    } finally {
      sandbox.trackEditor(memo, false);
      Object.assign(sandbox, saved);
      Object.assign(state, {onSelect, onSearch});
    }
  });
}

async function checkTodayFilterDraft() {
  await withBoard(async h => {
    h.answers["hc/schedule"] = () => ({visits: [visit(1)]});
    const page = await h.open(), card = page.querySelector(".hc-notices");
    const pick = document.getElementById("followup-filter"), memo = document.createElement("textarea");
    const review = sandbox.reviewAction;
    card.append(memo);
    memo.value = "合成の連絡";
    sandbox.trackEditor(memo, true, "連絡を記録");
    try {
      const choose = async () => {
        pick.value = "urgent";
        pick.dataset.snapshotDirty = "1";
        await pick.onchange();
      };
      let asked = 0;
      sandbox.reviewAction = async () => {asked++; return false;};
      const row = page.querySelector(".today-board-row"), outcome = document.createElement("div");
      outcome.dataset.keepSnapshot = "record";
      outcome.textContent = "合成の結果不明";
      card.append(outcome);
      button(row, "詳細").onclick();
      assert.ok(h.run("state.detailOpener"));
      button(document.getElementById("detail-content"), "訪問を開く").onclick();
      assert.equal(h.run("state.detailOpener"), null);
      assert.deepEqual(h.moves, [], "a pending receipt cannot be lost to a navigation from the panel");
      assert.equal(outcome.dataset.keepSnapshot, "record");
      assert.equal(outcome.textContent, "合成の結果不明");
      assert.equal(memo.value, "合成の連絡");
      assert.ok(sandbox.hasEditors(page));
      assert.equal(asked, 0);
      outcome.remove();
      await choose();
      assert.equal(asked, 1);
      assert.equal(pick.value, "");
      assert.equal(pick.dataset.snapshotDirty, undefined);
      assert.equal(h.home.todayKind, "");
      assert.equal(document.activeElement, memo);
      assert.equal(h.home.page, page);
      assert.ok(sandbox.hasEditors(page));
      // A notice may begin saving before the user finishes deciding.
      sandbox.reviewAction = async () => {card.saving = true; return true;};
      await choose();
      assert.equal(h.home.page, page);
      assert.ok(sandbox.hasEditors(page), "a blocked change keeps the editor protected");
      card.saving = false;
      sandbox.reviewAction = async () => true;
      await choose();
      assert.equal(h.home.todayKind, "urgent");
      assert.notEqual(h.home.page, page);
      assert.equal(sandbox.hasEditors(page), false);
    } finally {
      sandbox.reviewAction = review;
      sandbox.trackEditor(memo, false);
    }
  });
}

async function checkNoticeDraft() {
  await withBoard(async h => {
    const row = id => ({notice_id: "test:" + id, patient_id: id, patient: "合成 " + id, label: "合成の連絡" + id});
    h.answers["hc/notices"] = () => ({items: [row(1), row(2)], acked_items: []});
    const review = sandbox.noticeReview, decision = sandbox.reviewAction, connected = connectByParent;
    const panel = document.getElementById("panel-view"), mounted = panel.isConnected;
    panel.isConnected = connectByParent = true;
    try {
      for (const failed of [false, true]) {
        h.home.actor = null;
        const page = await h.open(), card = page.querySelector(".hc-notices");
        const [first, second] = card.querySelectorAll(".notice-row");
        h.home.actor = 1;
        const form = document.createElement("form"), memo = document.createElement("textarea");
        const add = sandbox.adder("連絡する", () => form, true);
        first.append(add.button, add.area);
        form.append(memo);
        sandbox.guardForm(form, "連絡を記録");
        const type = () => {memo.value = "合成のメモ"; form.listeners.input({target: memo}); memo.focus();};
        let posted = 0;
        sandbox.noticeReview = async () => ({notice_id: "test:2", until: "", note: "合成"});
        const action = second.querySelector(".notice-action"), receipt = second.querySelector(".notice-outcome");
        let same, other, waiting;
        sandbox.hcPost = async () => {
          posted++;
          if (failed) {
            h.home.actor = 2;
            receipt.refreshActor();
            const next = document.createElement("section");
            same = sandbox.noticeRow(next, row(2), false);
            other = sandbox.noticeRow(next, row(1), false);
            waiting = same.querySelector(".notice-outcome").querySelector("button")?.disabled;
          }
          throw Object.assign(new Error(), {code: "outcome_unknown"});
        };
        try {
          if (!failed) type();
          await action.onclick();
          if (!failed) {
            assert.ok(page.querySelector(".hc-today").holdForRecord(), "the operator was chosen after opening Today");
            h.home.actor = 2;
            receipt.refreshActor();
          }
          assert.equal(page.querySelector(".hc-today").holdForRecord(), false);
          assert.equal(action.dataset.keepSnapshot, undefined, "a previous operator's result cannot block refresh");
          assert.ok(receipt.hidden);
          if (failed) {
            assert.ok(waiting && same.querySelector(".notice-action").disabled);
            assert.equal(button(same, "お知らせを更新する").disabled, false);
            assert.ok(!other.querySelector(".notice-action").disabled);
            assert.equal(same.querySelector(".notice-action").dataset.keepSnapshot, undefined);
          }
          h.home.actor = 1;
          receipt.refreshActor();
          assert.equal(action.dataset.keepSnapshot, "notice");
          assert.ok(page.querySelector(".hc-today").holdForRecord());
          const before = h.reads("hc/notices").length;
          if (failed) h.answers["hc/notices"] = () => {type(); throw new Error("合成の取得失敗");};
          await button(second, "お知らせを更新する").onclick();
          assert.equal(h.reads("hc/notices").length - before, failed ? 1 : 0);
          assert.equal(card.querySelector("textarea"), memo);
          assert.equal(memo.value, "合成のメモ");
          assert.ok(sandbox.hasEditors(card));
          const refresh = card.querySelector(".draft-refresh").querySelector("button");
          if (failed) assert.equal(document.activeElement, memo);
          assert.equal(posted, 1);
          let blocked, replacement;
          sandbox.hcPost = async () => {
            blocked = refresh.disabled;
            await sandbox.rereadVisitContacts();
            replacement = card.querySelector(".draft-refresh").querySelector("button");
            blocked = blocked && replacement.disabled;
            throw new Error("合成の記録失敗");
          };
          await first.querySelector(".notice-action").onclick();
          assert.notEqual(refresh, replacement);
          assert.ok(blocked, "a retry in another list cannot release a draft guard during a write");
          assert.equal(replacement.disabled, false);
          let closedBeforeRead;
          h.answers["hc/notices"] = () => {
            closedBeforeRead = !add.area.firstChild && add.area.hidden && add.button.getAttribute("aria-expanded") === "false";
            return {items: [row(1), row(2)], acked_items: []};
          };
          sandbox.reviewAction = async () => true;
          await replacement.onclick();
          assert.ok(closedBeforeRead, "discarded fields cannot be submitted under a new operator while the read waits");
        } finally {sandbox.trackEditor(form, false);}
      }
    } finally {
      sandbox.noticeReview = review;
      sandbox.reviewAction = decision;
      connectByParent = connected;
      panel.isConnected = mounted;
    }
  });
}

module.exports = [
  collected("today protects the previous operator's contact", checkTodayOperatorDraft),
  collected("today queue changes keep unconfirmed input", checkTodayFilterDraft),
  collected("today notice refresh keeps another contact draft", checkNoticeDraft),
  collected("today names an open contact once", checkOpenContactsNamedOnce),
  collected("today notices before the open contacts", checkNoticesBeforeContacts),
  collected("today board return to a waiting contact", checkContactReturn),
  collected("today board return to an open contact", checkOpenContactReturn),
  collected("today scope report follows the active screen", checkTodayScopeReport),
  collected("today shared row and detail reader", checkTodayRowDetail),
  collected("today full heading follows its detail reader", checkTodayFullHeading),
  collected("a clipped patient caption does not shorten a legible name", checkHeadingCaptionOverflow),
  collected("today detail follows only its own record and receipt", checkTodayDetailReceipt),
  whenPharmacy(collected("today board parts", checkBoardParts)),
  whenPharmacy(collected("today work detail and filter", checkTodayWorkDetail)),
  whenPharmacy(collected("today visit to prescription and back to the same row", checkTodayPrescriptionReturn)),
  whenPharmacy(collected("today board filter and return", checkBoardFilterAndReturn)),
  whenPharmacy(collected("today board return waits for the lists above", checkBoardReturnWaitsForListsAbove)),
  whenPharmacy(collected("today board failures stay apart", checkBoardFailuresStayApart)),
  collected("today board without a module", checkBoardWithoutModule),
  whenPharmacy(collected("today board records", checkBoardRecords)),
  whenPharmacy(collected("today receipt backlog row", checkReceiptBacklogRow)),
  whenPharmacy(collected("today board order by occupation", checkBoardOrderByOccupation)),
  collected("today walkthrough and session end", checkTodayWalkthrough),
];

async function checkChangeWorkContactReference() {
  await withBoard(async h => {
    Object.assign(h.home.meta, {write_level: "clinical_confirm", contact_purposes: {}});
    h.home.resident = true;
    h.home.staff[0].qualifications = ["pharmacy.pharmacist"];
    h.answers["hc/schedule"] = () => ({visits: [visit(1)]});
    h.answers["hc/contact-followups"] = () => ({items: [{thread_id: 4, contact_id: 7,
      patient_id: 1, patient: "合成 患者1", purpose_label: "合成の照会", recipient_name: "合成A院",
      result_label: "折返し", contacted_at: DAY + "T09:00", next_staff_id: null, due_date: DAY, due_time: "14:00"}]});
    h.answers["hc/pharmacy/change-worklist"] = () => ({date: DAY, items: [{kind: "contact", id: 4, version: 7,
      patient_id: 1, patient: "合成 患者1", time: "14:00", due: DAY, label: "折返し"}], patients: 1, total: 1});
    const page = await h.open();
    try {
      const work = part(page, "確認を続ける作業");
      assert.match(content(work), /1件は連絡の返事待ちに表示/);
      assert.equal(work.querySelectorAll(".today-board-row").length, 0);
      button(part(page, "今日の訪問の一覧"), "折返し　14:00").onclick();
      assert.equal(document.activeElement, page.querySelector(".contact-replies").querySelector(".notice-row").resume);
    } finally {
      page.querySelector(".hc-today")?.remove();
    }
  });
}
module.exports.push(whenPharmacy(collected("today points to the one existing callback", checkChangeWorkContactReference)));

const reviewRoute = "hc/transcript-review-summary";
const recording = id => ({visit_id: id, patient_id: id, visit_date: DAY, start_time: visit(id).start_time,
  state: "ready_unreviewed", recording_count: 1, review_version: 0,
  resume_target: {audio_id: id + 1, transcript_version: 2, last_segment_n: 14, last_mark_id: null}});

async function checkRecordingReviewWaitsForSchedule() {
  await withBoard(async h => {
    let finish;
    h.answers["hc/schedule"] = () => new Promise(resolve => {finish = resolve;});
    h.answers[reviewRoute] = () => ({items: [recording(3), recording(4)]});
    const page = await h.open(), panel = page.querySelector(".today-audio-resume");
    const line = page.querySelector(".today-visit-line");
    panel.open = true;
    panel.ontoggle();
    assert.match(content(panel), /訪問予定を読み込んでいます/);
    assert.doesNotMatch(content(panel), /ありません/);
    assert.equal(h.reads(reviewRoute).length, 0);
    finish({visits: [visit(3), visit(4, {status: "done"})]});
    await settle();
    assert.match(content(panel), /合成 患者3[\s\S]*合成 患者4/);
    panel.ontoggle();  // The browser may deliver the open event after the rows arrived.
    assert.deepEqual(h.reads(reviewRoute), [{visits: "3,4", staff: 1}]);
    assert.equal(h.reads("hc/schedule").length, 1);

    h.answers["hc/schedule"] = () => {throw new Error("合成の失敗");};
    await line.reread();
    assert.match(content(panel), /訪問予定を読み込めませんでした/);
    assert.doesNotMatch(content(panel), /ありません|合成 患者|続きを確認する/);
    h.answers["hc/schedule"] = () => ({visits: []});
    await button(panel, "もう一度読み込む").onclick();
    assert.match(content(panel), /確認対象の訪問はありません/);
    assert.equal(h.reads(reviewRoute).length, 1, "neither a failed nor an empty schedule has recording ids");
    h.answers["hc/schedule"] = () => ({visits: [visit(3), visit(4)]});
    await button(panel, "訪問予定を更新する").onclick();
    await settle();
    assert.deepEqual(h.reads(reviewRoute).map(q => q.visits), ["3,4", "3,4"]);

    await button(panel, "全担当を表示").onclick();
    panel.open = false;
    panel.ontoggle();
    await line.reread();
    assert.equal(h.reads(reviewRoute).length, 3, "a closed disclosure does not fetch");
    panel.open = true;
    panel.ontoggle();
    await settle();
    assert.deepEqual(h.reads(reviewRoute).at(-1), {visits: "3,4", staff: 1, all_staff: "1"});
    h.home.actor = 2;
    await line.refreshActor();
    await settle();
    assert.deepEqual(h.reads(reviewRoute).at(-1), {visits: "3,4", staff: 2}, "the next operator starts with their own visits");
  });
}

async function checkRecordingReviewExpiresWithSchedule() {
  await withBoard(async h => {
    sandbox.hcPost = async (op, body) => {h.posts.push([op, body.patient, body.visit, body.audio]);};
    h.answers["hc/schedule"] = () => ({visits: [visit(3)]});
    h.answers[reviewRoute] = () => ({items: [recording(3)]});
    const page = await h.open(), panel = page.querySelector(".today-audio-resume");
    const line = page.querySelector(".today-visit-line");
    assert.equal(h.reads(reviewRoute).length, 0);
    panel.open = true;
    panel.ontoggle();
    await settle();
    const old = ["続きを確認する", "確認済み", "今回は使わない", "あとで確認", "更新", "全担当を表示"]
      .map(label => button(panel, label));
    const refresh = button(panel, "更新");
    let late, pending, finish;
    h.answers[reviewRoute] = (_, {signal}) => new Promise(resolve => {
      pending = signal;
      late = () => resolve({items: [recording(3)]});
    });
    refresh.focus();
    refresh.onclick();
    assert.doesNotMatch(content(panel), /合成 患者3|続きを確認する/);
    await old[1].onclick();
    assert.deepEqual(h.posts, [], "a summary refresh expires the previous actions immediately");
    h.answers["hc/schedule"] = () => new Promise(resolve => {finish = resolve;});
    const reading = line.reread();
    assert.ok(pending.aborted);
    assert.equal(document.activeElement, panel.querySelector("summary"));
    assert.match(content(panel), /訪問予定を読み込んでいます/);
    assert.match(content(part(page, "今日の訪問の一覧")), /合成 患者3/, "record refresh keeps the board in place");
    h.answers[reviewRoute] = () => ({items: [recording(7)]});
    finish({visits: [visit(7)]});
    await reading;
    await settle();
    late();
    await settle();
    assert.match(content(panel), /合成 患者7/);
    assert.doesNotMatch(content(panel), /合成 患者3/);
    for (const control of old) await control.onclick();
    assert.deepEqual([h.posts, h.moves], [[], []]);
    assert.deepEqual(h.reads(reviewRoute).map(q => q.visits), ["3", "3", "7"]);
    await button(panel, "更新").onclick();
    assert.deepEqual(h.reads(reviewRoute).at(-1), {visits: "7", staff: 1});
    await button(panel, "確認済み").onclick();
    assert.deepEqual(h.posts, [["audio.review.save", 7, 7, 8]]);

    h.answers[reviewRoute] = () => ({items: [{...recording(7), patient_id: 3}]});
    await button(panel, "更新").onclick();
    assert.match(content(panel), /訪問予定と録音の対象を確認できませんでした/);
    assert.doesNotMatch(content(panel), /確認済み|続きを確認する/);
    const retry = button(panel, "もう一度読み込む");
    h.run("hcScreen()");
    const count = h.reads(reviewRoute).length;
    await retry.onclick();
    assert.equal(h.reads(reviewRoute).length, count);
  });
}

// 録音は済んだ訪問にも付く。続きの確認は、予定ではなくカルテの訪問と同じ発言を開く。
async function checkRecordingReviewOpensItsStatement() {
  await withBoard(async h => {
    h.answers["hc/schedule"] = () => ({visits: [visit(4, {status: "done"})]});
    h.answers[reviewRoute] = () => ({counts: {ready_unreviewed: 1}, items: [recording(4)]});
    const page = await h.open(), panel = page.querySelector(".today-audio-resume");
    panel.open = true;
    panel.ontoggle();
    await settle();
    button(panel, "続きを確認する").onclick();
    const [screen, options] = h.moves.at(-1);
    assert.deepEqual([screen, options.patient, options.tab, options.chartOrigin.screen], ["patients", 4, "visits", "today"]);
    assert.deepEqual(JSON.parse(JSON.stringify(options.section)),
      {visit: 4, date: DAY, audioResume: {audio_id: 5, version: 2, segment: 14}});
  });
}
// V02 / P2: top summary links expose unsettled contacts and failures in one click without writes,
// distinguish past unconfirmed visits from upcoming ones, and return to the opened visit row.
async function checkTodaySectionLinksAndPastVisits() {
  await withBoard(async h => {
    const {home, run} = h;
    // 10:30 JST on 2026-06-16 (UTC 01:30).
    run("Date.now = () => Date.UTC(2026, 5, 16, 1, 30)");
    let releaseContacts = null, failVisitContacts = false, visitContactItems = [
      {visit_id: 6, patient_id: 6, patient_name: "合成 患者6", visit_date: DAY, start_time: "14:00", kind: KIND,
        staff_id: 1, staff_name: "合成 一", round_id: null, facility_name: "",
        contact: {state: "none", recorded: false, ask_before_done: true}},
      {visit_id: 7, patient_id: 7, patient_name: "合成 患者7", visit_date: "2026-06-17", start_time: "10:00", kind: KIND,
        staff_id: 1, staff_name: "合成 一", round_id: null, facility_name: "",
        contact: {state: "in_progress", recorded: true, result_label: "折返し待ち", recipient_name: "長女", contacted_at: "2026-06-15T16:00:00+09:00"}},
    ];
    let followupItems = [
      {thread_id: 301, contact_id: 401, patient_id: 6, patient: "合成 患者6", purpose_label: "訪問日時の調整",
        recipient_name: "本人", result_label: "折返し待ち", contacted_at: "2026-06-15T15:00:00+09:00",
        next_staff_id: 1, due_date: "2026-06-15", overdue: true, visit_id: 6, visit_date: DAY, others: 0},
    ];
    let noticeItems = [
      {notice_id: "n-dup", patient_id: 6, patient: "合成 患者6", rule: "core.visit_contact", visit_id: 6, priority: "high", label: "訪問前の連絡が未確定", detail: "重複抑制"},
      {notice_id: "n-high", patient_id: 3, patient: "合成 患者3", rule: "core.no_next_visit", priority: "high", label: "次の訪問が決まっていない", detail: "要対応"},
    ];
    let urgentCount = 1;
    h.answers["hc/schedule"] = () => ({visits: [
      visit(1, {start_time: "09:30", progress: null}),
      visit(2, {start_time: "09:45", progress: progress("onsite")}),
      visit(3, {start_time: "11:00", progress: null}),
      visit(4, {start_time: "11:00", progress: null}),
      visit(5, {patient_id: 1, patient_name: "合成 患者1", start_time: "13:00", progress: null}),
      visit(6, {start_time: "14:00", progress: null}),
      visit(7, {start_time: null, progress: null}),
      visit(8, {start_time: "10:00", status: "cancelled"}),
      visit(9, {start_time: "10:10", kind: "pharmacy.task.collection"}),
    ]});
    h.answers["hc/visit-contacts"] = () => {
      if (failVisitContacts) throw new Error("合成: 連絡取得失敗");
      if (releaseContacts === "hold") return new Promise(resolve => {releaseContacts = () => resolve({items: visitContactItems});});
      return {items: visitContactItems};
    };
    h.answers["hc/contact-followups"] = () => ({items: followupItems, omitted: 0});
    h.answers["hc/notices"] = () => ({items: noticeItems, acked_items: [], tallies: [], unavailable: []});
    h.answers.followups = () => ({items: [], counts: urgentCount ? {urgent: urgentCount} : {}, next_cursor: null, not_counted: [], computed: true});
    sandbox.hcPost = async (...args) => {h.posts.push(args); return {};};

    // Pending contact read must be shown as loading, never silently zero.
    releaseContacts = "hold";
    const loadingOpen = h.open();
    await settle();
    const pendingNav = home.page.querySelector(".today-section-links");
    assert.equal(pendingNav.hidden, false);
    assert.match(content(pendingNav), /未確定の連絡を確認中/);
    releaseContacts();
    await loadingOpen;

    const page = home.page;
    const visitLine = page.querySelector(".today-visit-line");
    assert.match(content(visitLine), /今日の訪問 残り 7件[\s\S]*予定時刻を過ぎた記録未確認 1件[\s\S]*この先の予定 11:00[\s\S]*同時刻にほか1件/);

    // Past unconfirmed chip appears only on 09:30 (not on 09:45 onsite, 11:00, or same patient's 13:00).
    const rows = part(page, "今日の訪問の一覧").querySelectorAll(".today-board-row");
    assert.match(content(rows[0]), /予定時刻経過/);
    assert.doesNotMatch(content(rows[1]), /予定時刻経過/);
    assert.doesNotMatch(content(rows[2]), /予定時刻経過/);
    assert.doesNotMatch(content(rows[4]), /予定時刻経過/);

    // Top links expose all 4 sections without breaking notice deduplication (1 high notice, not 2).
    const links = page.querySelector(".today-section-links");
    assert.equal(links.hidden, false);
    assert.match(content(links), /未確定の連絡[\s\S]*2件/);
    assert.match(content(links), /連絡の返事待ち[\s\S]*1件/);
    assert.match(content(links), /要対応のお知らせ[\s\S]*1件/);
    assert.match(content(links), /MCS緊急[\s\S]*1件/);

    // One click jumps focus to the heading without any write.
    links.querySelectorAll("button").find(node => content(node).includes("未確定の連絡")).onclick();
    assert.equal(h.posts.length, 0);
    assert.equal(document.activeElement.textContent, "今日・明日の連絡が未確定の訪問 2件");

    // Starting the 6th (folded) visit carries checkReturn and returning unfolds and focuses that row.
    const more = part(page, "今日の訪問の一覧").querySelector(".today-board-more");
    more.onclick();
    const sixth = part(page, "今日の訪問の一覧").querySelectorAll(".today-board-row").find(row => row.dataset.boardRow === "visit:6");
    button(sixth, "訪問を始める").onclick();
    const [dest, opts] = h.moves.at(-1);
    assert.equal(dest, "visits");
    assert.equal(opts.todayTarget.next.visit_id, 6);
    assert.equal(opts.checkReturn.label, "今日に戻る");

    // Clear unfolded memory and verify returning to visit:6 unfolds it and restores focus.
    home.todayPlaces.clear();
    let returnedOptions = null;
    const origSetScreen = sandbox.setScreen;
    sandbox.setScreen = async (_key, options) => {returnedOptions = options;};
    opts.checkReturn.open();
    sandbox.setScreen = origSetScreen;
    await h.open(returnedOptions);
    const landedSixth = part(home.page, "今日の訪問の一覧").querySelectorAll(".today-board-row").find(row => row.dataset.boardRow === "visit:6");
    assert.equal(landedSixth.hidden, false, "returning to a folded visit row unfolds it");
    assert.equal(document.activeElement, landedSixth.querySelector("button"));

    // Operator switch clears the previous operator's link counts immediately.
    const activeLinks = home.page.querySelector(".today-section-links");
    assert.equal(activeLinks.hidden, false);
    activeLinks.refreshActorRead();
    assert.equal(activeLinks.hidden, true);
    assert.equal(content(activeLinks).trim(), "");

    // Rereading visit contacts down to 0 removes the link cleanly; failure shows failure, never zero.
    const vcPanel = home.page.querySelectorAll(".contact-followups").find(node => !node.classList.contains("contact-replies"));
    visitContactItems = [];
    await vcPanel.reread();
    assert.doesNotMatch(content(activeLinks), /未確定の連絡/);
    failVisitContacts = true;
    await vcPanel.reread();
    assert.match(content(activeLinks), /未確定の連絡[\s\S]*取得失敗/);

    // When every secondary section is empty, the top link bar stays hidden.
    failVisitContacts = false;
    followupItems = [];
    noticeItems = [];
    urgentCount = 0;
    await h.open();
    assert.equal(home.page.querySelector(".today-section-links").hidden, true);
  }, {meta: {qualifications: {}, roles: {}, visit_kinds: {[KIND]: "訪問"}, modules: [{name: "pharmacy"}],
    write_level: "nonclinical_write", contact_purposes: {visit: "訪問日時の調整"}}});
}
module.exports.push(collected("today section links, past unconfirmed visits, and return", checkTodaySectionLinksAndPastVisits));

module.exports.push(collected("today recordings wait for a settled schedule", checkRecordingReviewWaitsForSchedule));
module.exports.push(collected("today recordings expire old reads and actions with the schedule", checkRecordingReviewExpiresWithSchedule));
module.exports.push(collected("today recordings open the statement in the chart", checkRecordingReviewOpensItsStatement));
