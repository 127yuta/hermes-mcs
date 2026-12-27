"use strict";
// Patient sheet, status and activity counts.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, nodes, document, sandbox, content, button, tick, settle, reply} = require("../runtime");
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
    for (const read of [() => stamp.reread(), () => button(stamp, "読み直す").onclick()]) {
      open();
      answer = async () => {throw new Error("合成の通信失敗");};
      await read(); await settle();
      assert.match(content(page), /合成の患者情報/, "a failed read keeps the shown sheet");
      assert.match(content(stamp), /時点の内容[\s\S]*最新の内容を読み込めませんでした。/);
      assert.equal(button(stamp, "読み直す").getAttribute("aria-disabled"), null);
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
    post(3, 1793491300, {organization: "合成訪問室", profession: "看護師"})];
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
    assert.match(content(rows[1]), /合成訪問室.*看護師/);
    assert.match(content(rows[1]), /原文を開く/);
    assert.doesNotMatch(content(rows[0]), /合成訪問室|看護師/);
    rows[1].onclick(); await tick();
    assert.deepEqual(opened, [[102, 3, 7, true]]);
    assert.doesNotMatch(content(rows[0]), /原文を開く/);
    rows[0].onclick(); await tick();
    assert.deepEqual(opened[1], [102, 4, 7, false]);
    const deleted = run("latestPost")({...items.at(-1), body_state: "deleted"}, () => {});
    assert.doesNotMatch(content(deleted), /合成訪問室|看護師|原文を開く/);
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
    for (const op of ["visit-proposal.preview", "pharmacy/adopted-drug.preview", "pharmacy/usage-preset.preview"]) await run("hcPost")(op, {});
    assert.equal(stale, 0, "a lookup leaves the pending counts alone");
    for (const op of ["visit.update", "route.apply", "route.location.save"]) {
      await run("hcPost")(op, {}, {signal});
      assert.equal(signals.has("api/hc/" + op), true);
      assert.equal(signals.get("api/hc/" + op), undefined, op + " must receive a receipt even after a map closes");
    }
    assert.equal(stale, 3, "a write reads them again");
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
