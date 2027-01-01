"use strict";
// Review keyboard, drafts, memos, badges, reports, admin screens, rounds and notification operations.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, listeners, sandbox, realApi, realOpsPost, content, find, button, tick, settle, runTimers, reply
} = require("../runtime");
const {rxWorkspaceHarness, rxPreviousRecord} = require("../rx_support");
const {residentSession} = require("../resident_support");
const {direct, whenPharmacy} = require("../registry");

// Daily screens: patients are named by name (an ID only tells two same-named patients apart), unfinished reads say so,
// notices needing action are not buried, the list's place survives a return, and one name per recorded state.
async function checkDailyWorkUx() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id), previousApi = sandbox.api,
    previousOpen = sandbox.openLinkedMessage;
  residentSession();
  run('hc.enabled = true; hc.todayKind = ""; hc.actor = 1; hc.scope = "all"; hc.todayPlaces = new Map()');
  const item = id => ({item_id: id.repeat(32), kind: "task", project_id: 1, message_id: 100, patient_name: "合成 花子",
    reason: "合成の理由", first_seen_at: 1793491200, last_seen_at: 1793491200, opened_at: 1793491200});
  let carry = {items: [{project_id: 1, message_id: 100, patient_name: "合成 花子", posted_at_ts: 1793491200},
    {project_id: 3, message_id: 300, patient_name: "合成 太郎", posted_at_ts: 1793494800},
    {project_id: 4, message_id: 400, patient_name: "合成 次郎", posted_at_ts: null}]};
  // A second 合成 太郎 (another room) arrives with the work items, after the carried posts are drawn.
  const namesake = {...item("d"), project_id: 5, message_id: 500, patient_name: "合成 太郎"};
  let notices = {items: [{notice_id: 1, patient_id: 7, patient_name: "合成 一郎", priority: "high", label: "合成の知らせ"},
    {notice_id: 2, patient_id: 8, patient_name: "合成 二郎", priority: "normal", label: "合成の知らせ"}], acked_items: []};
  const reads = [];
  let failFirstPage = false, failSecondPage = false, waiting = null, longQueue = false, invalidCursor = false;
  let failRoundMarks = false;
  sandbox.api = async (kind, params = {}) => {
    reads.push([kind, params.cursor || null]);
    if (kind === "ops/closing.carryover") {if (carry instanceof Error) throw carry; return carry;}
    if (kind === "hc/notices") {if (notices instanceof Error) throw notices; return notices;}
    if (kind === "hc/schedule") return {visits: [], events: []};
    if (kind === "followups" && waiting) await waiting;
    if (kind === "ops/round.marks" && failRoundMarks) throw new Error("合成の照合失敗");
    if (kind === "followups" && invalidCursor && params.cursor) {
      throw Object.assign(new Error("合成の一覧変更"), {code: "cursor_scope_or_generation_changed"});
    }
    if (kind === "followups" && longQueue) {
      const at = Number(params.cursor || 1);
      return {items: [item(String(at))], next_cursor: at < 11 ? String(at + 1) : null, not_counted: []};
    }
    if (kind === "followups" && failFirstPage && !params.cursor) throw new Error("合成の初回失敗");
    if (kind === "followups" && failSecondPage && params.cursor === "p2") throw new Error("合成の失敗");
    if (kind === "followups") return params.cursor === "p2" ? {items: [item("b")], next_cursor: "p3", not_counted: []}
      : params.cursor === "p3" ? {items: [item("c")], next_cursor: null, not_counted: []}
      : {items: [item("a"), namesake], next_cursor: "p2", not_counted: []};
    return {items: []};
  };
  try {
    await run("showToday()"); await tick(); await tick();
    const page = byId("panel-view");
    const carried = page.querySelectorAll("button").map(node => node.textContent).filter(text => /の投稿$/.test(text));
    assert.equal(carried.length, 3);
    assert.match(carried[0], /^合成 花子　.+の投稿$/);
    assert.doesNotMatch(carried[0], /MCS ID|#/);
    assert.match(carried[1], /^合成 太郎（MCS ID 3）　/, "a line drawn before its namesake arrived is named again");
    assert.equal(carried[2], "合成 次郎　投稿日時未取得の投稿");
    assert.match(content(page.querySelector(".today-items")), /合成 太郎（MCS ID 5）/);
    assert.doesNotMatch(content(page.querySelector(".today-items")), /MCS ID 1/);
    // Notices needing action are named above the list and lead to the notices.
    const band = page.querySelector(".today-notice-band");
    assert.equal(band.hidden, false);
    assert.equal(page.querySelector(".today-jump").hidden, true, "one visible way to the notice list");
    const toNotices = button(band, "要対応のお知らせ 1件");
    toNotices.onclick();
    assert.equal(document.activeElement.textContent, "台帳のお知らせ 2件");
    const beforeJump = reads.length;
    const toQueue = page.querySelector(".today-return");
    assert.equal(toQueue.getAttribute("aria-label"), "MCSの確認項目へ戻る");
    toQueue.onclick();
    assert.equal(document.activeElement, page.querySelector(".today-queue").querySelector("h3"));
    assert.equal(reads.length, beforeJump, "switching sections must not fetch the page again");
    // Opening an item after reading three pages, then coming back, reads the same pages again and refocuses that item.
    await button(page, "さらに表示").onclick(); await tick();
    await button(page, "さらに表示").onclick(); await tick();
    const third = page.querySelectorAll(".work-item-head").at(-1);
    const opened = [];
    sandbox.openLinkedMessage = (project, message) => opened.push([project, message]);
    third.onclick();
    assert.deepEqual(opened, [[1, 100]]);
    reads.length = 0;
    await run("showToday()"); await tick();
    assert.deepEqual(reads.filter(([kind]) => kind === "followups").map(([, cursor]) => cursor), [null, "p2", "p3"]);
    const back = byId("panel-view").querySelectorAll(".work-item-head");
    assert.equal(back.length, 4);
    assert.equal(document.activeElement, back[3], "focus returns to the item that was opened");
    // The return is used once: a later redraw does not pull focus back to it.
    document.activeElement = null;
    await run("showToday()"); await tick();
    assert.equal(document.activeElement, null);
    // The same post can also be a work item. Return to the exact carry-over button, even after sorting.
    const carryButton = () => byId("panel-view").querySelectorAll("button").find(node => /^合成 花子　.+の投稿$/.test(node.textContent));
    const original = carry.items;
    carry.close_date = "2026-11-01";
    await run("showToday()");
    carryButton().onclick();
    assert.deepEqual(opened.at(-1), [1, 100]);
    document.activeElement = null;
    carry.items = [{...original[0], project_id: 5, patient_name: "合成 対照"}, ...original];
    let continueQueue;
    waiting = new Promise(resolve => {continueQueue = resolve;});
    const slowQueue = run("showToday()");
    await tick();
    assert.equal(document.activeElement, carryButton(), "return to the previous closing before the work queue arrives");
    waiting = null;
    continueQueue();
    await slowQueue; await tick();
    assert.equal(document.activeElement, carryButton(), "return to the source in the previous closing, not another room or the queue");
    document.activeElement = null;
    await run("showToday()");
    assert.equal(document.activeElement, null, "the carry-over return is consumed once");
    for (const changed of [{items: original.slice(1)}, {close_date: "2026-11-02"}, {items: [{...original[0], patient_id: 7}]}]) {
      carryButton().onclick();
      document.activeElement = null;
      const previous = carry;
      carry = {...previous, ...changed};
      await run("showToday()"); await tick();
      assert.equal(document.activeElement, null, "a different closing, missing post or changed patient link cannot substitute");
      carry = previous;
      await run("showToday()");
    }
    carryButton().onclick();
    run('hc.actor = 2; checkPatientStateScope(); hc.actor = 1');
    document.activeElement = null;
    await run("showToday()");
    assert.equal(document.activeElement, null, "a staff handover retires the old return even if the original operator resumes");
    carryButton().onclick();
    const beforePause = carry;
    let finishCarry;
    carry = new Promise(resolve => {finishCarry = resolve;});
    const drawing = run("showToday()");
    await tick();
    const otherTarget = byId("panel-view").querySelector(".work-item-head");
    otherTarget.focus();
    carry = beforePause;
    finishCarry(carry);
    await drawing; await tick();
    assert.equal(document.activeElement, otherTarget, "a late carry-over read must not move the reader");
    document.activeElement = null;
    carry = {items: original};
    // Opened from the statistics' unread notices: the notices, once drawn, take the focus like 「お知らせへ」.
    let finishItems;
    waiting = new Promise(resolve => {finishItems = resolve;});
    const reading = run("showToday({focusNotices: true})");
    await tick();
    assert.equal(document.activeElement?.textContent, "台帳のお知らせ 2件", "notices do not wait for follow-ups");
    const noticeHeading = document.activeElement;
    waiting = null;
    finishItems();
    await reading; await tick();
    assert.equal(document.activeElement, noticeHeading);
    assert.equal(document.activeElement.textContent, "台帳のお知らせ 2件");
    // A re-read that fails part way says so and offers to read again; the pages to read again are kept.
    failSecondPage = true;
    await run("showToday()"); await tick(); await tick();
    const reread = byId("panel-view").querySelectorAll(".read-problem").find(node => /続きを更新できませんでした。/.test(content(node)));
    assert.ok(reread, "a failed re-read is not silent");
    assert.equal(run("todayPlace().pages"), 3);
    failSecondPage = false; reads.length = 0;
    await button(reread, "もう一度読み込む").onclick(); await tick(); await tick();
    assert.deepEqual(reads.filter(([kind]) => kind === "followups").map(([, cursor]) => cursor), [null, "p2", "p3"]);
    assert.ok(!byId("panel-view").querySelectorAll(".read-problem").some(node => /続きを更新できませんでした/.test(content(node))));
    // Partial returns must never send the reader to an unrelated first item.
    const work = () => page.querySelector(".today-items");
    const again = () => button(work().querySelector(".read-problem"), "もう一度読み込む");
    work().querySelectorAll(".work-item-head").at(-1).onclick();
    failSecondPage = true;
    await run("showToday()");
    assert.equal(document.activeElement, again());
    assert.equal(run("todayPlace().opened"), null, "the retry owns the position, not a future visit to Today");
    await again().onclick();
    assert.equal(document.activeElement, again());
    failSecondPage = false;
    failFirstPage = true;
    await again().onclick();
    assert.equal(document.activeElement, again(), "a failed first page preserves the same return");
    failFirstPage = false;
    await again().onclick();
    assert.equal(document.activeElement, work().querySelectorAll(".work-item-head")[3]);
    work().querySelectorAll(".work-item-head")[1].onclick();
    failSecondPage = true;
    await run("showToday()");
    assert.equal(document.activeElement, work().querySelectorAll(".work-item-head")[1], "an earlier page already has the target");
    failSecondPage = false;
    await again().onclick();
    work().querySelectorAll(".work-item-head")[3].onclick();
    failSecondPage = true;
    await run("showToday()");
    const stale = again();
    run("hcTurn()");
    const prior = reads.length;
    await stale.onclick();
    assert.equal(reads.length, prior, "a retry left on an old screen cannot start another read");
    failSecondPage = false;
    document.body.focus();
    await run("showToday()");
    assert.equal(document.activeElement, document.body);
    longQueue = true;
    reads.length = 0;
    Object.assign(run("todayPlace()"), {pages: 11, opened: item("11").item_id});
    await run("showToday()");
    assert.equal(reads.filter(([kind]) => kind === "followups").length, 10, "automatic return still stops at ten pages");
    assert.equal(document.activeElement, document.body, "the first ten pages cannot prove the item is gone");
    await button(page, "さらに表示").onclick();
    assert.equal(work().querySelectorAll(".work-item-head").length, 11);
    longQueue = false;
    run("todayPlace().pages = 3");
    // A successful continuation owns the old failure too. A changed cursor cannot be appended.
    failSecondPage = true;
    await run("showToday()");
    const oldRetry = again();
    failSecondPage = false;
    await button(page, "さらに表示").onclick();
    assert.equal(work().querySelector(".read-problem"), null);
    const loadedPages = reads.length;
    await oldRetry.onclick();
    assert.equal(reads.length, loadedPages);
    invalidCursor = true;
    await button(page, "さらに表示").onclick();
    assert.equal(button(page, "さらに表示"), null);
    assert.match(content(work()), /一覧が変わりました/);
    invalidCursor = false;
    const previousProbe = sandbox.generationProbe;
    try {
      let probes = 0;
      sandbox.generationProbe = async options => {assert.ok(options.readOnly); probes++; return null;};
      await again().onclick();
      assert.equal(probes, 1);
      assert.equal(work().querySelector(".read-problem"), null);
      assert.equal(document.activeElement, page.querySelector(".today-queue").querySelector("h3"));
    } finally {sandbox.generationProbe = previousProbe;}
    // Do not start a round from the first half of a post's records.
    const start = button(page, "巡回をはじめる");
    assert.equal(start.disabled, false);
    let releasePage;
    waiting = new Promise(resolve => {releasePage = resolve;});
    const moreItems = button(page, "さらに表示").onclick();
    assert.equal(start.disabled, true);
    const saveDuringRead = sandbox.runOpsCommand;
    try {
      sandbox.runOpsCommand = async () => ({answer: {receipt: {command_id: "synthetic-overlap"}},
        preview: {payload: {}}, receipt: {outcome: "applied"}});
      await button(work().querySelectorAll(".card")[1], "自分が担当する").onclick({stopPropagation() {}});
      assert.equal(start.disabled, true, "a receipt cannot start a round before a later page settles");
      await start.onclick();
      assert.equal(document.body.querySelector(".round-screen"), null);
    } finally {sandbox.runOpsCommand = saveDuringRead;}
    failRoundMarks = true;
    releasePage();
    await moreItems;
    waiting = null;
    failRoundMarks = false;
    assert.match(content(work().querySelector(".work-item-state")), /一部の記録を取得できません/);
    assert.match(content(page.querySelector(".today-count")), /照合できた項目のうち巡回対象 1件/);
    assert.doesNotMatch(content(page.querySelector(".today-read-warnings")), /直前の記録/);
    run('hcMain(el("div"))'); // A new trip to Today does not keep the previous screen's receipts.
    // Reconnection checks the whole document, while navigation checks the active page.
    const mounted = document.body.contains(page), wasConnected = page.isConnected;
    const command = sandbox.runOpsCommand;
    try {
      if (!mounted) document.body.append(page);
      // Two reasons for the same post must not become a second submission while a receipt is outstanding.
      run("todayPlace().pages = 3");
      failSecondPage = true;
      await run("showToday()");
      let calls = 0;
      sandbox.runOpsCommand = async () => {
        calls++;
        return {answer: {receipt: {command_id: "synthetic"}}, preview: {payload: {}},
          uncertain: true, receipt: {outcome: "unknown"}, read: async () => ({outcome: "applied"})};
      };
      const original = work();
      const saving = button(original, "自分が担当する").onclick({stopPropagation() {}});
      await tick();
      const check = button(original, "処理結果を確認");
      assert.ok(check);
      const mode = run("hc.mode");
      try {
        run('hc.mode = "today"; openMenuScreen("today", {})');
        assert.equal(button(work(), "処理結果を確認"), check, "reselecting Today keeps the only way to check this receipt");
        const draft = document.createElement("textarea");
        original.append(draft);
        draft.value = "合成の未保存メモ";
        sandbox.trackEditor(draft, true, "連絡を記録");
        const leave = sandbox.leaveEditors;
        try {
          sandbox.leaveEditors = () => assert.fail("do not offer to discard a draft before checking the receipt");
          const rooms = run('setScreen("today", {focusUncounted: true})');
          assert.equal(await rooms.catch(assert.fail), false);
          run("connectionFailed(true); connectionRestored(); afterReconnect(true)");
          await button(byId("connection-band"), "もう一度読み込む").onclick();
          assert.equal(button(work(), "処理結果を確認"), check, "recovery must leave the receipt available");
          assert.equal(sandbox.hasEditors(run("hc.page")), true, "a blocked navigation never clears the draft guard");
          assert.equal(draft.value, "合成の未保存メモ");
        } finally {
          run("screenReadSucceeded(connection.recovery)");
          sandbox.leaveEditors = leave;
          sandbox.trackEditor(draft, false);
          draft.remove();
        }
        assert.equal(button(work(), "処理結果を確認"), check, "the collection warning must keep the same receipt");
      } finally {run("hc").mode = mode;}
      await again().onclick();
      const pick = byId("followup-filter");
      pick.value = "urgent";
      pick.dataset.snapshotDirty = "1";
      await pick.onchange();
      assert.equal(pick.value, "");
      assert.equal(pick.dataset.snapshotDirty, undefined);
      await button(page, "巡回をはじめる").onclick();
      assert.equal(document.body.querySelector(".round-screen"), null);
      assert.equal(work(), original);
      assert.equal(button(original, "処理結果を確認"), check);
      failSecondPage = false;
      await button(page, "さらに表示").onclick();
      await button(original.querySelectorAll(".card").at(-1), "自分が担当する").onclick({stopPropagation() {}});
      assert.equal(calls, 1);
      await check.onclick();
      await saving;
      // Recheck before accepting a discard: the notice may start saving while the question is open.
      const draft = document.createElement("textarea"), review = sandbox.reviewAction, actor = run("hc.actor");
      const notice = page.querySelector(".hc-notices");
      original.append(draft);
      sandbox.trackEditor(draft, true, "連絡を記録");
      try {
        run('hc.mode = "today"; connectionFailed(true); connectionRestored(); afterReconnect(true)');
        const refresh = button(byId("connection-band"), "もう一度読み込む");
        for (const reopen of [() => run('setScreen("today")'), () => refresh.onclick()]) {
          sandbox.reviewAction = async () => {notice.saving = true; return true;};
          assert.equal(await reopen(), false);
          assert.equal(notice.saving, true);
          assert.equal(sandbox.hasEditors(run("hc.page")), true);
          assert.match(content(page.querySelector(".today-controls")), /台帳のお知らせ/);
          notice.saving = false;
          sandbox.reviewAction = async () => {run("hc.actor++"); return true;};
          assert.equal(await reopen(), false);
          assert.notEqual(run("hc.actor"), actor);
          assert.equal(sandbox.hasEditors(run("hc.page")), true, "an obsolete approval cannot release the draft");
          run("hc").actor = actor;
        }
        assert.equal(calls, 1);
      } finally {
        run("screenReadSucceeded(connection.recovery)");
        Object.assign(run("hc"), {actor, mode});
        sandbox.reviewAction = review;
        sandbox.trackEditor(draft, false);
        draft.remove();
      }
      assert.match(content(original.querySelector(".work-item-state")), /担当あり/);
      assert.match(content(original.querySelectorAll(".work-item-state").at(-1)), /一部の記録を取得できません/);
      assert.match(content(page.querySelector(".today-count")), /照合できた項目のうち巡回対象 1件/);
      await button(page.querySelector(".today-read-warnings"), "もう一度読み込む").onclick();
      assert.match(content(work().querySelector(".work-item-state")), /一部の記録を取得できません/);
      assert.equal(work().querySelector(".card").querySelector(".card-actions"), null);
      await run("showToday()");
      assert.match(content(work().querySelector(".work-item-state")), /一部の記録を取得できません/);
      assert.equal(calls, 1);
    } finally {
      if (!mounted) {
        page.remove();
        // The mock shell keeps panel-view connected even when it lives outside body.
        page.isConnected = wasConnected;
      }
      sandbox.runOpsCommand = command;
    }
    const outsideApi = sandbox.api, submitOutside = sandbox.submitExternalDoneAction;
    try {
      run('hcMain(el("div")); todayPlace().pages = 1');
      const target = {target_kind: "message", message_id: 100};
      const pair = [{...item("a"), kind: "urgent", external_target: target},
        {...item("b"), kind: "mention", external_target: {message_id: 100, target_kind: "message"}},
        {...item("c"), external_target: {target_kind: "task", request_id: 17, expected_revision: 2}}];
      sandbox.api = async (kind, params) => kind === "followups" ? {items: pair, not_counted: []} : outsideApi(kind, params);
      let sent = 0;
      sandbox.submitExternalDoneAction = async () => {sent++; return {applied: true};};
      const action = n => button(work().querySelectorAll(".card")[n], "MCSの外で対応済み");
      await run("showToday()");
      await action(0).onclick({stopPropagation() {}});
      assert.equal(action(1).disabled, true);
      await action(1).onclick({stopPropagation() {}});
      assert.equal(sent, 1);
      assert.equal(action(2).disabled, false, "a task on the post is a separate target");
      await run("showToday()");
      assert.ok(action(0).disabled && action(1).disabled && !action(2).disabled);
      await action(2).onclick({stopPropagation() {}});
      pair[2].external_target.expected_revision++;
      await run("showToday()");
      assert.equal(action(2).disabled, false, "a newer task revision can be handled separately");
    } finally {
      sandbox.api = outsideApi;
      sandbox.submitExternalDoneAction = submitOutside;
    }
    document.body.focus();
    // One patient's two rooms are one patient by the room pair or the ledger patient; a ledger patient number never
    // matches a room number, and rooms with neither stay one person each.
    run("todayNames.clear(); todayLabels.clear()");
    run(`noteTodayNames([{project_id: 21, patient_id: 5, patient_name: "合成 二部屋"}, {project_id: 22, patient_id: 5, patient_name: "合成 二部屋"},
      {project_id: 5, patient_name: "合成 番号"}, {project_id: 23, patient_id: 5, patient_name: "合成 番号"},
      {project_id: 24, patient_name: "合成 部屋"}, {project_id: 25, patient_name: "合成 部屋"}])`);
    assert.equal(run('todayPatient({project_id: 22, patient_id: 5, patient_name: "合成 二部屋"})'), "合成 二部屋");
    assert.equal(run('todayPatient({project_id: 5, patient_name: "合成 番号"})'), "合成 番号（MCS ID 5）");
    assert.equal(run('todayPatient({project_id: 25, patient_name: "合成 部屋"})'), "合成 部屋（MCS ID 25）");
    // Partial results must never present an unknown count as a confirmed absence.
    notices = {items: [], acked_items: [], unavailable: [{module: "nursing", label: "訪問看護"}]};
    await run("showToday()"); await tick(); await tick();
    const partialCard = byId("panel-view").querySelector(".hc-notices");
    const partialBand = byId("panel-view").querySelector(".today-notice-band");
    assert.match(content(partialBand), /一部未取得/);
    assert.match(content(partialCard), /取得分 0件.*訪問看護/s);
    assert.doesNotMatch(content(partialCard), /未確認のお知らせはありません/);
    notices = {items: [], acked_items: []};
    await button(partialCard, "もう一度読み込む").onclick(); await tick();
    assert.equal(partialBand.hidden, true);
    assert.match(content(partialCard), /未確認のお知らせはありません/);
    const pending = {patient_id: 7, count: 2, valid_for_seconds: 60, valid_until: run("Date.now()") / 1000 + 60};
    carry = {items: [100, 101].map(message_id => ({project_id: 1, patient_id: 7, patient_name: "合成 花子",
      message_id, posted_at_ts: 1793491200, organization: "合成訪問室", profession: "看護師", member_review: pending}))};
    await run("showToday()"); await tick(); await tick();
    const lines = byId("panel-view").querySelector(".today-queue").querySelectorAll("button");
    assert.equal(lines.filter(node => /投稿元.*合成訪問室.*看護師/.test(node.textContent)).length, 2);
    assert.equal(lines.filter(node => /合成 花子.*関係機関で連携先 2件を確認/.test(node.textContent)).length, 1);
    // What a module counts beside its notices shows without any notice, by person, and is never one more notice.
    const person = (id, extra = {}) => ({patient_id: id, patient: "合成患者" + id, ...extra});
    notices = {items: [], acked_items: [], tallies: [
      {label: "処方の記録", patients: [person(1, {recorded: false}), person(1, {recorded: false}), person(2, {recorded: true})]},
      {label: "処方の記録がない", patients: [person(3), person(4)]},
      {label: "全員の記録", patients: [person(5, {recorded: true})]}]};
    await run("showToday()"); await tick(); await tick();
    const counted = byId("panel-view").querySelector(".hc-notices");
    assert.match(content(counted), /台帳のお知らせ 0件[\s\S]*処方の記録 3件中1件[\s\S]*処方の記録がない 2人[\s\S]*全員の記録 1件中1件[\s\S]*未確認のお知らせはありません/);
    assert.equal(byId("panel-view").querySelector(".today-notice-band").hidden, true);
    assert.equal(counted.querySelectorAll(".notice-row").length, 0);
    const folds = counted.querySelectorAll(".notice-group");
    assert.equal(folds.length, 2, "nothing is left to open once every record is found");
    assert.equal(folds[0].querySelectorAll("button").length, 1, "one line per patient still waiting");
    const openPatient = sandbox.openPatient, chosen = [];
    try {
      sandbox.openPatient = (id, options) => chosen.push([id, options.back.screen]);
      button(folds[1], "合成患者4（患者ID 4）").onclick();
    } finally {sandbox.openPatient = openPatient;}
    assert.deepEqual(chosen, [[4, "today"]]);
    folds[1].open = true; folds[1].ontoggle();
    await run("loadNotices")(counted);
    assert.equal(counted.querySelectorAll(".notice-group")[1].open, true, "a redraw keeps what was opened");
    // A failed carry-over read offers a retry, like the other sections; a failed notice read hides the band.
    carry = Object.assign(new Error("合成の失敗"), {});
    notices = new Error("合成の失敗");
    await run("showToday()"); await tick(); await tick();
    const problem = byId("panel-view").querySelector(".read-problem");
    assert.match(content(problem), /前の締めで未確認の投稿を読み込めませんでした。/);
    carry = {items: []};
    await button(problem, "もう一度読み込む").onclick(); await tick();
    assert.equal(byId("panel-view").querySelector(".read-problem")?.problemLabel?.textContent?.includes("前の締め") ?? false, false);
    assert.equal(byId("panel-view").querySelector(".today-notice-band").hidden, true);
    assert.equal(byId("panel-view").querySelector(".today-jump").hidden, false);
    byId("panel-view").querySelector(".today-jump").onclick();
    byId("panel-view").querySelector(".today-return").onclick();
    assert.equal(document.activeElement.textContent, "MCSの確認項目", "a failed notice read has the same way back");
    // A jump while loading stays on the notice heading when it is replaced.
    let finishNotices;
    notices = new Promise(resolve => {finishNotices = resolve;});
    await run("showToday()");
    byId("panel-view").querySelector(".today-jump").onclick();
    const pendingHeading = document.activeElement;
    finishNotices({items: [{priority: "high", patient_id: 7, label: "合成のお知らせ"}], acked_items: []});
    await tick();
    assert.notEqual(document.activeElement, pendingHeading);
    assert.equal(document.activeElement, byId("panel-view").querySelector(".hc-notices").querySelector("h3"));
    assert.equal(document.activeElement.textContent, "台帳のお知らせ 1件");
    notices = new Promise(resolve => {finishNotices = resolve;});
    await run("showToday()");
    byId("panel-view").querySelector(".today-jump").onclick();
    byId("panel-view").querySelector(".today-return").onclick();
    const backToQueue = document.activeElement;
    const refreshed = {items: [{priority: "high", patient_id: 7, label: "合成のお知らせ"}], acked_items: []};
    finishNotices(refreshed);
    await tick();
    assert.equal(document.activeElement, backToQueue, "a late read must not pull focus away from the queue");
    const noticeList = byId("panel-view").querySelector(".hc-notices");
    const area = run("scroller()"), before = area.scrollTop, measure = sandbox.postStart;
    try {
      area.scrollTop = 1500;
      sandbox.postStart = (panel, node) => {
        assert.equal(panel, area); assert.equal(node, noticeList);
        return -1400;
      };
      noticeList.querySelector(".notice-action").focus();
      await run("loadNotices")(noticeList, {message: "確認を記録しました。"});
      assert.equal(document.activeElement, noticeList.querySelector("h3"));
      assert.equal(area.scrollTop, 100, "the result above a long list is in view");
      const otherControl = byId("panel-view").querySelector(".work-item-head");
      otherControl.focus();
      await run("loadNotices")(noticeList, {message: "確認を記録しました。"});
      assert.equal(document.activeElement, otherControl);
      assert.equal(area.scrollTop, 100, "a later action outside the list wins");
    } finally {area.scrollTop = before; sandbox.postStart = measure;}
    // New arrivals and a move to the confirmed list must not change the next patient to read.
    const notice = id => ({notice_id: "test:" + id, patient_id: id, patient_name: "合成 " + id, label: "合成のお知らせ"});
    notices = {items: [notice(7), notice(8), notice(9)], acked_items: []};
    await run("loadNotices")(noticeList);
    const from = noticeList.querySelectorAll(".notice-row")[1];
    from.querySelector(".notice-outcome").focus();
    notices = {items: [notice(10), notice(7), notice(9)], acked_items: [{...notice(8), ack: {ack_id: 1}}]};
    await run("loadNotices")(noticeList, {from, showAcked: true, message: "合成 8の確認を記録しました。"});
    const receipt = noticeList.querySelector(".notice-result");
    assert.equal(document.activeElement, receipt);
    assert.equal(receipt.parentNode.nextElementSibling.noticeId, "test:9");
    const other = receipt.parentNode.nextElementSibling;
    other.querySelector(".notice-patient").focus();
    const origin = noticeList.querySelectorAll(".notice-row").find(row => row.noticeId === "test:7");
    await run("loadNotices")(noticeList, {from: origin, message: "確認を記録しました。"});
    assert.equal(document.activeElement.closest(".notice-row").noticeId, "test:9");
    assert.equal(document.activeElement, document.activeElement.closest(".notice-row").querySelector(".notice-patient"));
    // One name per recorded state, in the list, the round and the closing review.
    assert.equal(run('workItemState({a: {action: "deferred", marked_at: 2}, b: {action: "confirmed", marked_at: 1}})'), "まとめへ移動済み");
    assert.equal(run('workItemState({a: {action: "external_done", marked_at: 1}})'), "MCSの外で対応済み");
    assert.equal(run('workItemState({a: {action: "confirmed", marked_at: 1}})'), "確認済み");
    assert.deepEqual(JSON.parse(JSON.stringify(run("closingFields")({confirmed: 1, assigned: 0, deferred: 2, external_done: 3, unconfirmed: 4}).map(([name]) => name))),
      ["確認済み", "担当あり", "まとめへ移動済み", "MCSの外で対応済み", "未確認"]);
  } finally {
    sandbox.api = previousApi;
    sandbox.openLinkedMessage = previousOpen;
    run('hc.resident = false; hc.user = null; hc.enabled = false; hc.actor = null; hc.todayPlaces = new Map()');
  }
  // The day's staff filter starts on the operator when they have something that day, and a choice carries to the next day.
  run('hc.actor = 2; hc.dayStaff = undefined');
  const visit = (id, staff) => ({visit_id: id, patient_id: id, patient_name: "合成患者" + id, staff_id: staff,
    staff_name: "合成職員" + staff, status: "planned", start_time: "10:00"});
  const day = run("dayBoard")("2026-06-16", {items: [visit(1, 1), visit(2, 2)]}, {items: []});
  assert.equal(day.querySelectorAll(".visit-card").length, 1);
  assert.match(content(day.querySelector(".day-visits")), /合成患者2/);
  assert.doesNotMatch(content(day.querySelector(".day-visits")), /合成患者1/);
  button(day.querySelector(".day-staff"), "合成職員1").onclick(); await tick();
  const next = run("dayBoard")("2026-06-17", {items: [visit(3, 1), visit(4, 2)]}, {items: []});
  assert.match(content(next.querySelector(".day-visits")), /合成患者3/);
  assert.doesNotMatch(content(next.querySelector(".day-visits")), /合成患者4/);
  const absent = run("dayBoard")("2026-06-18", {items: [visit(5, 2), visit(6, 3)]}, {items: []});
  assert.match(content(absent.querySelector(".day-visits")), /合成患者5[\s\S]*合成患者6/, "a person no longer on the roster or schedule is unavailable");
  run('hc.actor = 3');
  await button(day.querySelector(".day-staff"), "全員").onclick();
  assert.equal(run("hc.dayStaff.actor"), 2, "a stale schedule cannot change the new operator's filter");
  const other = run("dayBoard")("2026-06-18", {items: [visit(7, 2), visit(8, 3)]}, {items: []});
  assert.doesNotMatch(content(other.querySelector(".day-visits")), /合成患者7/, "another operator does not inherit the choice");
  const unassigned = {...visit(9, null), staff_name: null};
  for (const items of [[unassigned], [unassigned, visit(1, 1), visit(2, 2), visit(3, 3)]]) {
    run('hc.dayStaff = {actor: hc.actor, key: "none"}');
    const board = run("dayBoard")("2026-06-19", {items}, {items: []});
    const chooser = board.querySelector(".day-staff"), output = board.querySelector(".output-form");
    assert.ok(board.querySelector(".day-output").hidden);
    assert.ok(output.closest(".day-output").hidden, "a remembered unassigned filter must not silently broaden output");
    assert.ok(chooser.querySelector("select") || button(chooser, "全員"));
    await button(board, "担当を全員に切り替える").onclick();
    assert.equal(board.querySelector(".day-output").hidden, false);
    assert.equal(output.closest(".day-output").hidden, false);
    assert.equal(run("hc.dayStaff.key"), "all");
    assert.equal(board.querySelectorAll(".visit-card").length, items.length);
    if (chooser.querySelector("select")) assert.equal(chooser.querySelector("select").value, "all");
  }
  run('hc.actor = null; hc.dayStaff = undefined');
  // The next visit leads the patient's visits, told apart from "none" and from an answer without it.
  const line = data => content(run("nextVisitLine")(data));
  assert.match(line({items: [], next_visit: {visit_date: "2026-06-20", start_time: "09:30"}}), /次の訪問[\s\S]*09:30/);
  assert.match(line({items: [], next_visit: {visit_date: "2026-06-20", start_time: null}}), /時刻未定/);
  assert.match(line({items: [], next_visit: null}), /予定なし/);
  assert.match(line({items: []}), /確認できませんでした/);
  // A patient whose care ended keeps the plan visible, with a note to cancel it; no plan, no note.
  const ended = data => content(run("nextVisitLine")(data, "ended"));
  assert.match(ended({items: [], next_visit: {visit_date: "2026-06-20", start_time: "09:30"}}), /09:30[\s\S]*利用終了の患者に予定が残っています/);
  assert.doesNotMatch(ended({items: [], next_visit: null}), /利用終了/);
  assert.doesNotMatch(line({items: [], next_visit: {visit_date: "2026-06-20", start_time: "09:30"}}), /利用終了/);
  // Two patients of one name are told apart by their patient IDs; a missing room name is never "null".
  const named = run("sameNameLabels")([{patient_id: 4, name: "合成 花子"}, {patient_id: 5, name: "合成 花子"},
    {patient_id: 6, name: "合成 一郎"}]);
  assert.equal(named({patient_id: 5, name: "合成 花子"}), "合成 花子（患者ID 5）");
  assert.equal(named({patient_id: 6, name: "合成 一郎"}), "合成 一郎");
  assert.equal(run("roomName")({patient_name: null}), "名称を確認できない部屋");
  assert.equal(run("groupLabel")(null), "施設グループ");
  assert.equal(run("groupLabel")(3), "施設グループ（入居者3名）");
  // The sheet says when it was read and goes stale after five minutes, so a return to it reads it again.
  const realNow = Date.now;
  try {
    sandbox.__readAt = Date.UTC(2026, 5, 16, 0, 30);
    run("Date.now = () => __readAt");
    const stamp = run("sheetStamp")(7, () => true);
    assert.match(content(stamp), /09:30 時点の内容/);
    assert.ok(stamp.querySelectorAll("button").some(node => node.textContent === "更新する"));
    assert.equal(stamp.stale(), false);
    run("Date.now = () => __readAt + SHEET_STALE_MS");
    assert.equal(stamp.stale(), true);
    // A section the reader opened (a visit's change history) is open again after the re-read; one left closed stays closed.
    const sheet = () => run(`el("div", null, "hc-sheet",
      el("details", null, "visit-history", el("summary", "変更の履歴")), el("details", null, "clinical-history", el("summary", "既往歴　1件")))`);
    const before = sheet();
    before.children[0].open = true;
    const state = run("sheetDetailsState")(before), after = sheet();
    run("restoreSheetDetails")(after, state);
    assert.equal(after.children[0].open, true, "an opened history survives the automatic re-read");
    assert.ok(!after.children[1].open);
  } finally {sandbox.__realNow = realNow; run("Date.now = __realNow; delete globalThis.__realNow; delete globalThis.__readAt");}
}

// Two older rows share a heading. Only the matching edition may recover its lazy child panels.
function checkSheetPrescriptionPanels() {
  const h = rxWorkspaceHarness(), entry = h.run("rxSheetEntry");
  const sheet = (...records) => h.run("el")("div", null, "hc-sheet", ...records.map(rx => entry(rx, false)));
  const first = rxPreviousRecord(), other = {...first, prescription_id: 8};
  try {
    const before = sheet(first, other), row = before.firstElementChild;
    row.open = true;
    row.ontoggle();
    const comparison = row.querySelector(".rx-med-details");
    comparison.open = true;
    comparison.querySelector("summary").textContent = "合成の別見出し";
    const state = h.run("sheetDetailsState")(before);
    const redraw = (...records) => {
      const after = sheet(...records);
      h.run("restoreSheetDetails")(after, state);
      return after.querySelectorAll(".rx-record");
    };
    const [closed, opened] = redraw(other, first);
    assert.equal(closed.open, false);
    assert.equal(opened.open, true);
    assert.equal(opened.querySelector(".rx-med-details").open, true);
    assert.ok(!opened.querySelector(".rx-dose-table").open);
    for (const records of [[other], [first, first], [{...first, version: first.version + 1}], [{...first, patient_id: 2}]]) {
      assert.ok(redraw(...records).every(node => !node.open && !node.querySelector(".rx-med-details")));
    }
  } finally {h.restore();}
}

function checkProblemDescriptions() {
  const form = new Element("form"), input = new Element("input"), problems = sandbox.formProblems(form);
  form.append(input, problems.summary);
  input.setAttribute("aria-describedby", "first second");
  problems.show([{input, text: "入力を確認"}, {input, text: "形式を確認"}], {focus: false});
  const message = problems.messageFor(input);
  assert.equal(content(message), "入力を確認 形式を確認");
  assert.equal(input.getAttribute("aria-describedby"), "first second " + message.id);
  // Another control replaced one hint while this field was marked.
  input.setAttribute("aria-describedby", [message.id, "second", message.id, message.id + "-hint", "later"].join("\t"));
  problems.clear();
  assert.equal(input.getAttribute("aria-describedby"), "second " + message.id + "-hint later");
  problems.show([{input, text: "入力を確認"}], {focus: false});
  input.removeAttribute("aria-describedby");
  problems.unmark(input);
  assert.equal(input.getAttribute("aria-describedby"), null);
}

async function checkNoticeReason() {
  const saved = sandbox.reviewAction;
  try {
    sandbox.reviewAction = options => options;
    const review = sandbox.noticeReview({notice_id: "test:1"}, "合成 患者", false);
    const form = new Element("form"), problems = sandbox.formProblems(form);
    form.append(problems.summary, ...review.controls);
    const until = form.querySelector("input"), note = form.querySelector("textarea");
    note.value = "　";
    assert.equal(review.collect(problems), null);
    assert.match(content(problems.summary), /期限を選ぶか、理由を入力/);
    assert.equal(note.getAttribute("aria-invalid"), "true");
    until.value = "2030-03-01"; until.oninput();
    assert.equal(problems.summary.hidden, true);
    assert.equal(review.collect(problems).until, "2030-03-01");
    until.value = ""; note.value = " 合成の理由 ";
    assert.equal(review.collect(problems).note, "合成の理由");
  } finally {sandbox.reviewAction = saved;}
  const previous = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction};
  const hc = vm.runInContext("hc", sandbox), {actor, readOnly} = hc;
  try {
    Object.assign(hc, {actor: 1, readOnly: false});
    sandbox.reviewAction = options => options;
    for (const [visit_id, label] of [[null, "見込み日"], [7, "予定日"]]) {
      const dated = {notice_id: "test:1", patient_id: 1, patient_name: "合成 患者", visit_id, due: "2030-03-01"};
      assert.match(content(sandbox.noticeRow(new Element("section"), dated, false)), new RegExp(label));
      assert.equal(sandbox.noticeReview(dated, "合成 患者", false).fields[2][0], label);
    }
    for (const [extra, offered] of [[{rule: "core.no_next_visit"}, true], [{rule: "pharmacy.rx_overdue"}, false],
      [{rule: "pharmacy.rx_without_visit", supersedes: "core.no_next_visit"}, true]]) {
      const planned = {notice_id: "test:1", patient_id: 1, patient_name: "合成 患者", ...extra};
      assert.equal(Boolean(button(sandbox.noticeRow(new Element("section"), planned, false), "訪問を予定する")), offered);
    }
    const row = {notice_id: "test:1", patient_id: 1, patient_name: "合成 患者", ack: {ack_id: 17}};
    const choice = {notice_id: row.notice_id, until: "2030-03-01", note: ""};
    sandbox.reviewAction = async () => choice;
    for (const undo of [false, true]) {
      let options;
      sandbox.hcPost = async (op, body, sent) => {
        assert.equal(op, undo ? "notice.unack" : "notice.ack");
        options = sent;
        throw Object.assign(new Error("合成の応答"), {code: "outcome_unknown"});
      };
      const card = new Element("section"), line = sandbox.noticeRow(card, row, undo);
      card.append(line);
      const control = line.querySelector(".notice-action");
      control.focus(); await control.onclick();
      const record = {notice_key: row.notice_id, ack_id: 17, ...(!undo && {until: choice.until})};
      assert.equal(options.verify({record}), true);
      assert.equal(options.verify({}), false);
      assert.equal(options.verify({record: {...record, notice_key: "test:2"}}), false);
      assert.equal(options.verify({record: {...record, ack_id: 0}}), false);
      assert.equal(options.verify({record: {...record, ...undo ? {ack_id: 18} : {until: ""}}}), false);
      assert.equal(control.disabled, true);
      assert.equal(document.activeElement, button(line, "お知らせを更新する"));
    }
  } finally {Object.assign(sandbox, previous); Object.assign(hc, {actor, readOnly});}
}

function checkReviewKeyboard() {
  const saved = {visualViewport: sandbox.visualViewport, innerHeight: sandbox.innerHeight, AbortController: sandbox.AbortController};
  const view = Object.assign(new EventTarget(), {height: 844, offsetTop: 0, scale: 1});
  const dialog = new Element("dialog");
  const sidebar = document.getElementById("sidebar"), style = sidebar.style;
  dialog.style = {setProperty(key, value) {this[key] = value;}, removeProperty(key) {delete this[key];}};
  try {
    Object.assign(sandbox, {visualViewport: view, innerHeight: 844, AbortController});
    assert.equal(sandbox.fitReviewViewport(dialog), undefined, "no keyboard tracking without fields");
    dialog.append(new Element("textarea"));
    const watch = sandbox.fitReviewViewport(dialog);
    const resize = (height, offsetTop, scale = 1) => {
      Object.assign(view, {height, offsetTop, scale});
      view.dispatchEvent(new Event("resize"));
    };
    resize(417, 186);
    assert.equal(dialog.style["--review-space"], "409px");
    assert.equal(dialog.style.insetBlock, "186px 241px");
    view.offsetTop = 500;
    view.dispatchEvent(new Event("scroll"));
    assert.equal(dialog.style.insetBlock, "427px 0px", "ignore rubber-band overscroll");
    resize(417, 12, 2);
    assert.equal(dialog.style.insetBlock, "", "do not jump under pinch zoom");
    assert.equal(dialog.style["--review-space"], undefined);
    resize(417, 0);
    resize(844, 0);
    assert.equal(dialog.style.insetBlock, "");
    assert.equal(dialog.style["--review-space"], undefined);
    watch.abort();
    resize(345, 30);
    assert.equal(dialog.style.insetBlock, "", "no tracking after close");
    sidebar.style = {...dialog.style};
    sandbox.fitPatientViewport(true);
    assert.equal(sidebar.classList.contains("fit-viewport"), true);
    assert.equal(sidebar.style["--list-height"], "345px", "opening above an existing keyboard");
    assert.equal(sidebar.style["--list-top"], "30px");
    view.offsetTop = 800;
    view.dispatchEvent(new Event("scroll"));
    assert.equal(sidebar.style["--list-top"], "499px");
    resize(300, 24, 2);
    assert.equal(sidebar.classList.contains("fit-viewport"), false, "pinch zoom stays native");
    assert.equal(sidebar.style["--list-height"], undefined);
    resize(300, 24);
    sandbox.fitPatientViewport(false);
    resize(240, 10);
    assert.equal(sidebar.style["--list-height"], undefined, "no residual keyboard height after close");
    assert.equal(sidebar.style["--list-top"], undefined);
  } finally {
    sandbox.fitPatientViewport(false);
    sidebar.style = style;
    Object.assign(sandbox, saved);
  }
}

function checkReviewViewport() {
  const saved = sandbox.ResizeObserver, focused = document.activeElement;
  const observed = [], details = new Element("div"), header = new Element("div");
  const identity = new Element("p"), evidence = new Element("div"), input = new Element("input");
  identity.className = "review-subject";
  details.append(header, evidence); header.append(identity); evidence.append(input);
  details.style = {}; header.style = {};
  let update, revealed = 0;
  input.scrollIntoView = () => {revealed++;};
  sandbox.ResizeObserver = class {
    constructor(step) {update = step;}
    observe(node) {observed.push(node);}
  };
  try {
    details.clientHeight = 500; details.scrollHeight = 500;
    header.offsetHeight = 144; identity.offsetHeight = 58;
    sandbox.fitReview(details, header, evidence);
    assert.deepEqual(observed, [details, header, evidence]);
    assert.equal(details.tabIndex, -1);
    assert.equal(header.style.top, "0px");
    input.focus();
    details.clientHeight = 200; update();
    assert.equal(details.tabIndex, 0, "a keyboard user can scroll after rotation");
    assert.equal(header.style.top, "-86px", "keep the patient in view");
    assert.equal(details.style.scrollPaddingBlockStart, "62px");
    assert.equal(revealed, 1);
    details.clientHeight = 136; update();
    assert.equal(header.style.top, "-144px", "allow all content to scroll on very short screens");
    details.clientHeight = 500; update();
    assert.equal(header.style.top, "0px");
    assert.equal(details.tabIndex, -1);
    const reason = new Element("textarea"), notes = new Element("textarea");
    reason.offsetHeight = 158; reason.style = {}; notes.offsetHeight = 74;
    evidence.append(reason, notes);
    details.clientHeight = 260;
    sandbox.fitReview(details, header, evidence);
    assert.equal(header.style.top, "-86px", "the reason has room when only the patient stays visible");
    assert.equal(reason.style.maxHeight, "188px");
    details.clientHeight = 200; update();
    assert.equal(reason.style.maxHeight, "128px", "the caret can reach both ends above the actions");
    assert.equal(notes.style.maxHeight, "128px", "constrain the second task field above the keyboard too");
    details.className = "review-details";
    const scroller = sandbox.scroller;
    try {
      sandbox.scroller = () => assert.fail("focusing review content must not move the page behind it");
      sandbox.focusReadingStart(notes);
      assert.equal(document.activeElement, notes);
    } finally {sandbox.scroller = scroller;}
  } finally {
    document.activeElement = focused;
    if (saved) sandbox.ResizeObserver = saved; else delete sandbox.ResizeObserver;
  }
}

// A delayed read or write belongs to the editor that issued it. Saving a temporary draft is not submission.
async function checkEditorDiscardRecovery() {
  const first = "a".repeat(64), second = "b".repeat(64), third = "c".repeat(64);
  for (const audience of [false, true]) {
    for (const delivery of ["after", "before", "alreadyCleared"]) {
      let revision = first, value = null, deliver, prior;
      const calls = [];
      const stream = sandbox.editorDraftTransport({
        audience, status() {}, live: () => true,
        restored(text) {prior = text;},
        async request(body) {
          calls.push(body.op);
          if (body.op === "read") return {version: revision, value};
          if (body.op === "save") {
            deliver = () => {
              if (revision !== body.version) return false;
              value = body.value;
              revision = second;
              return true;
            };
            throw new TypeError("合成の応答遅延");
          }
          assert.equal(body.version, first);
          if (delivery === "before") deliver();
          if (revision !== body.version) throw {status: 409};
          revision = third;
          return {version: revision, value: null};
        },
      });
      await stream.start();
      stream.change("送信した原稿");
      assert.equal(await stream.flush(), false);
      if (delivery === "alreadyCleared") revision = third;
      const ok = await stream.clear({discard: true});
      if (delivery === "before") {
        assert.equal(ok, false);
        assert.equal(await stream.clear({discard: true}), false);
        assert.equal(prior, "送信した原稿", "the new revision requires a fresh decision");
        assert.equal(await stream.retire(), false);
        assert.equal(calls.filter(op => op === "drop").length, 1);
      } else {
        assert.equal(ok, true);
        assert.equal(deliver(), false, "a delayed save cannot resurrect a discarded draft");
        assert.equal(value, null);
        assert.equal(calls.filter(op => op === "drop").length, delivery === "alreadyCleared" ? 0 : 1);
      }
      stream.stop();
    }
  }
  for (const problem of ["read", "save", "conflict", "audience", "newer", "edited", "changed", "forbidden"]) {
    const calls = [];
    let prior, live = true, confirm;
    const stream = sandbox.editorDraftTransport({
      audience: problem === "audience", status() {}, live: () => live,
      restored(value, choose) {prior = {value, choose};},
      async request(body) {
        calls.push({...body});
        if (body.op === "read") {
          if (calls.length === 1) {
            if (problem === "read") throw new TypeError("初回の通信断");
            if (problem === "forbidden") throw {status: 403};
            return {version: first, value: null};
          }
          assert.equal(body.version, "");
          if (["edited", "changed"].includes(problem)) return new Promise(resolve => {confirm = resolve;});
          if (problem === "newer") return {version: third, value: "別の画面での入力"};
          if (problem === "conflict") return {version: second, value: "元の下書き"};
          return {version: third, value: null};
        }
        if (body.op === "save") {
          if (problem === "save") throw new TypeError("保存時の通信断");
          return {version: second, value: null};
        }
        assert.equal(body.version, second);
        if (problem === "audience") throw new TypeError("破棄したが応答なし");
        if (calls.filter(request => request.op === "drop").length === 1) throw {status: 409};
        return {version: third, value: null};
      },
    });
    await stream.start();
    stream.change("元の下書き");
    await stream.flush();
    if (!["read", "forbidden", "save"].includes(problem)) {
      assert.equal(await stream.clear({leaving: true}), false);
    }
    const stopped = calls.length;
    stream.change("操作を続けた入力");
    await runTimers();
    assert.equal(await stream.clear(), false, "undo cannot retry a failed discard");
    assert.equal(await stream.retire(), false, "a lost receipt cannot authorize a post");
    assert.equal(calls.length, stopped);
    const recovered = stream.clear(problem === "audience" ? {discard: true} : {leaving: true});
    await settle();
    if (problem === "changed") live = false;
    if (problem === "edited") stream.change("確認中に変更");
    confirm?.({version: second, value: "元の下書き"});
    assert.equal(await recovered, !["newer", "edited", "changed", "forbidden"].includes(problem), problem);
    assert.equal(calls.filter(r => r.op === "read").length, problem === "forbidden" ? 1 : 2);
    if (problem === "newer") {
      assert.equal(prior.value, "別の画面での入力");
      assert.equal(await stream.retire(), false);
      assert.equal(await stream.clear({leaving: true}), true);
    }
    assert.equal(calls.filter(r => r.op === "drop").length,
      ["read", "forbidden", "save"].includes(problem) ? 0 : problem === "conflict" ? 2 : 1);
    stream.stop();
  }
}

async function checkEditorDraftTransport() {
  const first = "a".repeat(64), second = "b".repeat(64), third = "c".repeat(64);
  const calls = [], states = [], delays = [], previous = sandbox.setTimeout;
  let respond, choice, active = true;
  const open = (audience = false) => sandbox.editorDraftTransport({
    audience,
    request(body) {calls.push({...body}); return respond(body);},
    status: state => states.push(state), live: () => active,
    restored(value, choose) {choice = {value, choose};},
  });
  let stream;
  try {
    sandbox.setTimeout = (fn, delay) => {delays.push(delay); return previous(fn, delay);};
    let release;
    respond = () => new Promise(resolve => {release = resolve;});
    stream = open();
    const reading = stream.start();
    stream.change("先に入力");
    await settle();
    assert.deepEqual(calls, [{op: "read", version: ""}]);
    release({version: first, value: "前の下書き"});
    await reading;
    await runTimers();
    assert.equal(choice.value, "前の下書き");
    assert.equal(await stream.flush(), false);
    stream.change("取り消す入力");
    assert.equal(await stream.clear(), false);
    assert.equal(await stream.clear({leaving: true}), true, "leaving alone must not retire the unchosen prior draft");
    assert.equal(calls.length, 1);
    const dropping = choice.choose("replace");
    await settle();
    assert.deepEqual(calls.at(-1), {op: "drop", version: first});
    delays.length = 0;
    stream.change("続き");
    stream.change("新しい入力");
    assert.deepEqual(delays, [500, 3000, 500]);
    await runTimers();
    assert.equal(calls.length, 2);
    respond = () => ({version: third, value: null});
    release({version: second, value: null});
    assert.equal(await dropping, false);
    await settle();
    assert.deepEqual(calls.slice(2), [{op: "save", value: "新しい入力", version: second}]);
    assert.equal(states.at(-1), "saved");
    stream.change("新しい入力");
    await runTimers();
    assert.equal(calls.length, 3);
    stream.stop();
    for (const [failure, expected] of [[{status: 409}, "conflict"], [new TypeError("合成の通信断"), "unknown"]]) {
      calls.length = 0;
      respond = ({op}) => {
        if (op === "read") return {version: first, value: null};
        throw failure;
      };
      stream = open();
      await stream.start();
      stream.change("編集中");
      assert.equal(await stream.flush(), false);
      stream.change("変更後");
      await runTimers();
      assert.equal(await stream.clear(), false);
      assert.equal(states.at(-1), expected);
      assert.deepEqual(calls.map(c => c.op), ["read", "save"]);
    }
    calls.length = 0;
    let receiptLost = true;
    respond = ({op}) => {
      if (op === "read") return {version: first, value: null};
      if (op === "save") return {version: second, value: null};
      if (receiptLost) throw new TypeError("合成の通信断");
      return {version: third, value: null};
    };
    stream = open();
    await stream.start();
    stream.change("合成の一時保存");
    await stream.flush();
    assert.equal(await stream.clear({leaving: true}), false);
    receiptLost = false;
    stream.change("確認前の編集");
    await runTimers();
    assert.equal(await stream.clear(), false, "editing back to the original value must not retry a lost deletion");
    assert.equal(await stream.retire(), false, "a failed discard needs an explicit decision before leaving");
    assert.deepEqual(calls.map(c => c.op), ["read", "save", "drop"]);
    assert.equal(await stream.clear({leaving: true}), true);
    assert.deepEqual(calls.slice(-2), [{op: "drop", version: second}, {op: "drop", version: second}]);
    stream.stop();
    calls.length = 0;
    stream = open();
    await stream.start();
    stream.stop();
    for (const stale of [false, true]) {
      calls.length = 0;
      respond = ({op}) => {
        if (op === "read") return {version: first, value: null};
        if (op === "save" || stale) throw {status: 409};
        return {version: second, value: null};
      };
      stream = open(true);
      await stream.start();
      stream.change("連絡");
      assert.equal(await stream.flush(), false);
      stream.change("続き");
      await runTimers();
      assert.equal(await stream.retire(), !stale);
      assert.deepEqual(calls.map(c => c.op), ["read", "save", "drop"]);
      assert.deepEqual(calls.at(-1), {op: "drop", version: first});
    }
    for (const inFlight of [false, true]) {
      calls.length = 0;
      respond = ({op}) => {
        if (op === "read") return {version: first, value: null};
        if (op === "save") return new Promise((resolve, reject) => {release = () => reject({status: 409});});
        return {version: second, value: null};
      };
      stream = open(true);
      await stream.start();
      stream.change("破棄する下書き");
      const save = stream.flush();
      await settle();
      const early = inFlight && stream.clear();
      release();
      assert.equal(await save, false);
      assert.equal(await (early || stream.clear()), true);
      assert.deepEqual(calls.map(c => c.op), ["read", "save", "drop"]);
      assert.deepEqual(calls.at(-1), {op: "drop", version: first});
    }
    for (const expired of [false, true]) {
      calls.length = 0;
      respond = ({version}) => {
        if (version && expired) throw {status: 409};
        return {version: version ? second : first, value: "元の入力"};
      };
      stream = open();
      await stream.start();
      assert.equal(await stream.retire(), false, "unresolved drafts require a choice");
      assert.equal(await stream.verify(), false, "expired or changed drafts must not be restored");
      assert.equal(choice.choose("restore"), false);
      assert.equal(states.at(-1), "conflict");
      assert.deepEqual(calls.map(c => c.version), ["", first]);
    }
    calls.length = 0;
    respond = ({op}) => ({version: op === "read" ? first : second, value: null});
    stream = open();
    stream.change("送信予定");
    assert.equal(await stream.retire(), true);
    await runTimers();
    assert.deepEqual(calls, [{op: "read", version: ""}, {op: "drop", version: first}]);
    assert.equal(await stream.flush(), false);
    calls.length = 0;
    stream = open();
    await stream.start();
    stream.change("数値の前半");
    stream.pause();
    await runTimers();
    assert.equal(calls.length, 1);
    assert.equal(states.at(-1), "invalid");
    stream.change("交代前");
    active = false;
    await runTimers();
    assert.equal(calls.length, 1);
  } finally {
    stream?.stop();
    sandbox.setTimeout = previous;
  }
}

async function checkEditorDraftComposition() {
  for (const inPanel of [false, true]) await draftCompositionInTabs(inPanel);
  await draftCompositionInTabs(false, true);
}

// #1980 復元・置換を選ぶ前に、下書きで実際に変わる欄だけを今の入力と比べて示す。
async function checkDraftDiffPreview() {
  await draftCompositionInTabs(false, false, async ({field, form, emit}) => {
    await settle();
    // 下書きは「以前の合成記録」で、今の入力は空欄。変わるのはこの1欄だけ。
    const diff = form.querySelector(".editor-draft-diff");
    assert.ok(diff, "the restore choice shows which fields the draft would change");
    assert.match(content(diff), /変わる欄を比べる（1欄）/);
    assert.match(content(diff), /下書き：以前の合成記録/);
    assert.match(content(diff), /今の入力：（空欄）/);
    assert.ok(!diff.open, "the comparison stays folded until asked");
  });
}

async function checkDraftRecovery() {
  for (const end of ["pointerup", "pointercancel", "actor"]) {
    await draftCompositionInTabs(false, false, async ({form, field, calls, hc}) => {
      const active = new Set(listeners.pointerup);
      field.dispatchEvent(Object.assign(new sandbox.Event("pointerdown", {bubbles: true}), {pointerId: 7, button: 0}));
      await settle();
      assert.equal(calls.length, 1);
      assert.equal(form.querySelector(".editor-draft"), null);
      const release = (type, pointerId) => {
        for (const listener of [...listeners[type]]) listener({type, pointerId});
      };
      release("pointerup", 9);
      await runTimers();
      assert.equal(form.querySelector(".editor-draft"), null);
      if (end === "actor") {
        hc.actor++;
        form.refreshDraftActor();
      } else {
        release(end, 7);
        if (end === "pointerup") assert.equal(form.querySelector(".editor-draft"), null);
      }
      await runTimers();
      assert.equal(Boolean(form.querySelector(".editor-draft")), end !== "actor");
      assert.deepEqual(new Set(listeners.pointerup), active);
      assert.equal(calls.length, 1);
    });
  }
  await draftCompositionInTabs(false, false, async ({field, form, emit, calls}) => {
    field.value = "先に入力した合成記録";
    emit("input");
    await settle();
    const restore = button(form, "下書きを復元");
    assert.ok(restore.hidden);
    assert.match(content(form), /今の入力は未保存/);
    restore.click();
    emit("focusout");
    await runTimers();
    assert.equal(field.value, "先に入力した合成記録");
    assert.deepEqual(calls.map(c => c.op), ["read"]);
    field.value = ""; emit("input");
    assert.ok(!restore.hidden && !restore.disabled);
    const discard = button(form, "前の下書きを破棄");
    emit("compositionstart");
    discard.click();
    assert.ok(discard.disabled && restore.disabled);
    field.draftInvalid = () => true;
    emit("compositionend");
    discard.click();
    await settle();
    assert.match(content(form), /入力途中/);
    assert.equal(calls.length, 1);
    delete field.draftInvalid;
    field.value = "新しい合成記録"; emit("input");
    button(form, "今の入力で置き換える").click();
    await settle();
    assert.deepEqual(calls.map(c => c.op), ["read", "save"]);
    assert.equal(calls[1].version, "a".repeat(64));
    assert.equal(calls[1].value, JSON.stringify([[0, field.value]]));
    assert.match(content(form), /一時保存済み（未登録）/);
    assert.equal(document.activeElement, field);
  });
  for (const choice of ["today", "explicit", "default"]) {
    await draftCompositionInTabs(false, false, async ({field, detail, form, emit, calls}) => {
      let manual = false;
      field.draftChanged = () => manual;
      field.value = "2030-03-05";
      await settle();
      const restore = button(form, "下書きを復元");
      assert.equal(restore.hidden, false);
      if (choice !== "default") {
        manual = true;
        if (choice === "today") field.value = "2030-03-01";
        emit("input");
        assert.equal(restore.hidden, true, "an explicit choice of the original date counts as an edit");
        restore.click();
        assert.equal(calls.length, 1);
      } else {
        detail.value = "合成の依頼";
        emit("input");
      }
      const date = manual ? [[0, field.value]] : [];
      button(form, "今の入力で置き換える").click();
      await settle();
      assert.equal(calls[1].value, JSON.stringify(manual ? date : [[1, detail.value]]));
      detail.value = "合成の追記";
      detail.dispatchEvent(new sandbox.Event("input", {bubbles: true}));
      emit("focusout");
      await runTimers();
      assert.equal(calls[2].value, JSON.stringify([...date, [1, detail.value]]), choice);
    }, true);
  }
  await draftCompositionInTabs(false, false, async ({form, field, calls}) => {
    await settle();
    let editing = true;
    form.draftRestoreBlock = () => editing ? "指示を入力中" : "";
    form.draftRestoredNote = "一時保存した項目だけを復元しました。";
    form.refreshDraftAvailability();
    const restore = button(form, "下書きを復元"), discard = button(form, "前の下書きを破棄");
    assert.ok(restore.hidden && restore.disabled && discard.hidden && discard.disabled);
    assert.match(content(form), /指示を入力中/);
    await restore.onclick();
    discard.onclick();
    assert.equal(calls.length, 1);
    editing = false;
    form.refreshDraftAvailability();
    await restore.onclick();
    assert.equal(field.value, "以前の合成記録");
    assert.match(content(form), /一時保存した項目だけを復元/);
    assert.deepEqual(calls.map(c => c.op), ["read", "read"]);
  });
  for (const change of ["input", "editor", "patient", "actor", "assignmentRevision", "version", "offline", "parked"]) {
    await draftCompositionInTabs(false, false, async ({hc, field, form, emit, calls}) => {
      await settle();
      let finish;
      sandbox.csrfPost = async (path, body) => new Promise(resolve => {
        calls.push(body);
        finish = () => resolve(change === "offline" ? {ok: false, status: 503} :
          {ok: true, data: {version: (change === "version" ? "b" : "a").repeat(64), value: '[[0,"以前の合成記録"]]'}});
      });
      const discard = button(form, "前の下書きを破棄");
      const checking = button(form, "下書きを復元").onclick();
      await settle();
      assert.ok(discard.disabled);
      assert.match(content(form), /下書きを確認中/);
      discard.click();
      if (change === "parked") document.createElement("div").append(form);
      else if (change === "input") {field.value = "確認中の入力"; emit("input");}
      else if (change === "editor") form.draftRestoreBlock = () => "指示を入力中";
      else if (!["version", "offline"].includes(change)) hc[change] = (hc[change] || 0) + 1;
      finish(); await checking;
      assert.deepEqual(calls.map(c => c.op), ["read", "read"]);
      assert.equal(field.value, change === "input" ? "確認中の入力" : "");
      if (change === "parked") {
        document.body.append(form);
        assert.equal(button(form, "下書きを復元").disabled, false);
      }
      if (change === "input") assert.match(content(form), /今の入力は未保存/);
      if (change === "editor") assert.match(content(form), /指示を入力中/);
      if (change === "offline") assert.match(content(form), /取得できません/);
      if (change === "version") assert.match(content(form), /状態を確認できません/);
    });
  }
}

async function draftCompositionInTabs(inPanel, parked = false, check = null, withDetail = false) {
  const hc = vm.runInContext("hc", sandbox), before = {...hc}, focus = document.activeElement;
  const initialConnect = globalThis.connectByParent;
  const previous = {crypto: sandbox.crypto, AbortController: sandbox.AbortController,
    TextEncoder: sandbox.TextEncoder, csrfPost: sandbox.csrfPost};
  const form = document.createElement("form"), field = document.createElement("textarea"), calls = [];
  // Only select elements have options. The runtime has no bare [data-*] presence selector.
  const detail = withDetail ? document.createElement("textarea") : null;
  if (withDetail) field.value = "2030-03-01";
  for (const input of [field, detail].filter(Boolean)) {
    Object.defineProperty(input, "options", {value: undefined});
    input.hasAttribute = name => input.getAttribute(name) !== null;
  }
  form.matches = selector => selector === "[data-draft-bound]" ? Boolean(form.dataset.draftBound) :
    Element.prototype.matches.call(form, selector);
  const panel = document.createElement("div");
  panel.setAttribute("role", "tabpanel");
  panel.matches = selector => selector === '[role="tabpanel"]' ? panel.getAttribute("role") === "tabpanel" :
    Element.prototype.matches.call(panel, selector);
  panel.append(field);
  if (detail) panel.append(detail);
  form.append(panel);
  document.body.append(form);
  const emit = type => field.dispatchEvent(new sandbox.Event(type, {bubbles: true}));
  try {
    Object.assign(hc, {enabled: true, readOnly: false, actor: 1, patient: 7, csrf: "synthetic", scope: "all",
      meta: {...hc.meta, write_level: "nonclinical_write"}});
    Object.assign(sandbox, {AbortController, TextEncoder, crypto: {subtle: {digest: async () => new Uint8Array(32)}},
      csrfPost: async (path, body) => {
        calls.push({path, ...body});
        return {ok: true, data: {version: "a".repeat(64), value: body.op === "read" ? '[[0,"以前の合成記録"]]' : null}};
      }});
    globalThis.connectByParent = true;
    hc.editorDrafts = false;
    sandbox.bindEditorDraft(form, ["record", "patient", 7]);
    assert.equal(form.dataset.draftBound, undefined);
    delete hc.editorDrafts;
    sandbox.bindEditorDraft(form, ["record", "patient", 7]);
    assert.equal(calls.length, 0);
    emit("focusin");
    if (check) return await check({hc, field, detail, form, emit, calls});
    const strip = document.createElement("div"), tab = document.createElement("button");
    strip.setAttribute("role", "tablist");
    strip.append(tab);
    form.append(strip);
    document.activeElement = inPanel ? field : tab;
    if (parked) form.remove(); // Recipient A is kept for reuse while recipient B is shown.
    else emit("compositionstart");
    await settle();
    if (parked) {
      assert.ok(button(form, "前の下書きを破棄"));
      button(form, "下書きを復元").click();
      button(form, "前の下書きを破棄").click();
      await settle();
      assert.equal(calls.length, 1, "a detached form cannot restore or erase its draft");
      document.body.append(form);
      emit("compositionstart");
    }
    assert.equal(strip.children.length, 1, "a delayed recovery notice must not become a tab");
    const restore = button(form, "下書きを復元");
    assert.ok(!panel.contains(restore), "the notice stays outside panels when focus changes");
    restore.click();
    assert.equal(field.value, "", "an active composition must not be overwritten");
    emit("compositionend");
    restore.click();
    await settle();
    assert.equal(calls[1].op, "read");
    assert.equal(calls[1].version, "a".repeat(64));
    assert.equal(field.value, "以前の合成記録");
    emit("compositionstart");
    field.value = "へん";
    emit("input");
    emit("focusout");
    await runTimers();
    assert.equal(calls.length, 2);
    field.value = "変更した合成記録";
    emit("compositionend");
    await runTimers();
    assert.equal(calls.length, 3);
    assert.deepEqual(calls[2], {path: "api/hc/editor-draft", actor: 1, key: calls[0].key, op: "save", write_level: "nonclinical_write",
      version: "a".repeat(64), value: JSON.stringify([[0, field.value]])});
    assert.match(content(form), /一時保存済み（未登録）/);
    hc.meta.write_level = "read_only";
    field.value = "権限変更後";
    emit("input");
    await runTimers();
    assert.equal(calls.length, 3);
  } finally {
    form.remove();
    globalThis.connectByParent = initialConnect;
    document.activeElement = focus;
    if (!("assignmentRevision" in before)) delete hc.assignmentRevision;
    Object.assign(hc, before);
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete sandbox[key]; else sandbox[key] = value;
    }
  }
}

// Restored from checkPrescriptionRecipient (origin/main): a draft from this patient's prescription re-reads the patient
// and stops when the chart changed, and leaving the chart drops its identity. The recipient picker itself is gone (#1084).
async function checkPrescriptionDraftGuard() {
  const run = code => vm.runInContext(code, sandbox);
  if (run("typeof rxDraftFrom") !== "function") return;
  for (const scenario of ["name", "id", "version", "switch", "renamed"]) {
    const h = rxWorkspaceHarness();
    try {
      const source = rxPreviousRecord();
      h.answers["hc/pharmacy/prescriptions"] = {items: [source], previous: [source]};
      const form = h.run("rxForm")(1, null, () => {});
      await settle();
      const field = form.querySelector('[name="drug_name"]');
      h.type(form, "入力中の薬", field);
      let finish;
      h.answers["hc/patient"] = () => new Promise(resolve => {finish = resolve;});
      const read = form.querySelector(".rx-do").onclick();
      await settle();
      const patient = {...h.patient, version: 3};
      if (scenario === "name") patient.name = "合成 変更後";
      if (scenario === "id") patient.patient_id = 2;
      if (scenario === "version") delete patient.version;
      if (scenario === "switch") {
        h.model.people = [h.patient];
        h.model.patient = 2;
      }
      if (scenario === "renamed") h.model.patientIdentity = {...h.patient, name: "合成 変更後"};
      finish({patient});
      await read;
      // A patient switched during the read is reported on the form that asked (9b775b2edc).
      assert.match(content(form), /患者の情報が変わったため写していません/, scenario);
      if (scenario === "switch") assert.equal(h.model.patient, 2);
      assert.doesNotMatch(content(form), /前回の処方を読み込んでいます/);
      assert.equal(form.querySelector(".rx-do").disabled, false);
      assert.equal(form.querySelector('[name="drug_name"]').value, "入力中の薬");
      assert.equal(form.querySelector('[name="institution"]').value, "");
      assert.equal(h.created().length, 0);
    } finally {h.restore();}
  }

  const model = run("hc"), previous = {...model}, api = sandbox.api;
  const source = {patient_id: 1, name: "合成 元"};
  const requests = [];
  try {
    Object.assign(model, {enabled: true, mode: "patients", patientView: "unified", patient: 1, actor: 4,
      patientIdentity: source, patients: [], people: [], scope: "mine", scopeResolved: {patients: [1, 2, 12], projects: []}});
    assert.match(run("rxPatient(1)[1]"), /合成 元.*患者ID 1/);
    // The same patient ID with another name: only the name check stops the draft.
    sandbox.api = async (kind, args) => {
      requests.push([kind, args.patient]);
      if (requests.length === 1) throw new Error("合成の取得失敗");
      if (kind === "hc/patient") return {patient: {...source, name: "合成 変更後"}};
      throw new Error(kind);
    };
    const box = run("rxDraftFrom")({patient_id: 1}, () => {});
    const go = button(box, "下書きを作る");
    await go.onclick();
    assert.match(content(box), /患者の情報を確認できませんでした/);
    assert.equal(box.querySelector("form"), null);
    await go.onclick();
    assert.deepEqual(requests, [["hc/patient", 1], ["hc/patient", 1]], "the patient of the prescription is read each time");
    assert.match(content(box), /患者の情報が変わりました/);
    assert.equal(box.querySelector("form"), null);
    run("hcScreen()");
    assert.equal(run("rxPatient(1)[1]"), "患者ID 1", "leaving the chart drops its identity");
  } finally {
    Object.assign(model, previous);
    sandbox.api = api;
  }
}

// el(tag, text, cls, attrs) sets the properties the forms are read from: a select posts the option's value, not its label.
async function checkElementAttributes() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.meta = {qualifications: {}, roles: {}, visit_kinds: {"pharmacy.home_visit": "訪問"}}; hc.staff = [{staff_id: 4, name: "合成 職員", active: true}, {staff_id: 9, name: "退職済み", active: false}]');
  const series = run("seriesForm({patient_id: 5}, async () => {})");
  const selects = series.querySelectorAll("select");
  assert.ok(selects.some(select => select.options.some(option => option.value === "pharmacy.home_visit" && option.textContent === "訪問")), "visit kind posts its code");
  assert.ok(selects.some(select => select.options.map(option => option.value).join() === ",4"), "staff posts its id; the empty choice stays empty");
  assert.deepEqual(series.querySelectorAll("input").map(input => input.type), ["date", "date", "time", "date", "hidden", "checkbox"]);
  const remembered = series.querySelectorAll("input").at(-1);
  assert.equal(remembered.hidden, true);
  assert.equal(remembered.getAttribute("data-draft-choice"), "");
  const rule = series.querySelector('[name="rule"]');
  rule.value = "monthly"; rule.listeners.change();
  assert.equal(series.querySelector('[name="weekday"]').closest(".hc-field").hidden, true);
  assert.equal(run('recurrenceText({rule: "monthly", start_date: "2028-01-31", weekday: 0})'), "毎月31日（短い月は月末）");
  assert.ok(button(series, "訪問日を確認"));
  assert.equal(series.querySelectorAll("input")[0].required, true);
  if (typeof sandbox.rxVoidForm === "function") {
    const overrides = {reviewAction: sandbox.reviewAction, api: sandbox.api, hcPost: sandbox.hcPost,
      showPrintPreview: sandbox.showPrintPreview};
    const issued = [], printed = [];
    const previous = run("({enabled: hc.enabled, meta: hc.meta, patient: hc.patient, scope: hc.scope, readOnly: hc.readOnly})");
    let shownId = 2, legacy = false;
    const proof = "c".repeat(64), issueKey = proof.slice(0, 32);
    const documentFor = id => ({patient_id: 1, plan_id: id, version: 4, confirmed: false, watermark: "下書き",
      title: "合成の計画書", fields: [["管理", "<合成>"]], digest: proof,
      ...(!legacy && {issue_key: issueKey, review: {issues: [], notices: [], digest: proof}})});
    try {
      run('Object.assign(hc, {enabled: true, actor: 1, patient: 1, scope: "all", readOnly: false, meta: {...hc.meta, write_level: "clinical_confirm"}})');
      sandbox.api = async (path, query) => {
        assert.equal(path, "hc/pharmacy/care-plan-document");
        assert.equal(query.plan_id, 1);
        assert.equal(query.version, 4);
        return {document: documentFor(shownId)};
      };
      sandbox.reviewAction = async review => {assert.match(review.fields[1][1], /計画 1 .*第4版.*下書き/); return true;};
      sandbox.hcPost = async (path, body) => {issued.push([path, body]); return {document: {...documentFor(1), output_id: 6}};};
      sandbox.showPrintPreview = (title, trigger, paper) => printed.push(content(paper));
      const preview = () => run('planDocumentAction(1, {plan_id: 1, version: 4, status: "draft"}, () => {})');
      await button(preview(), "下書きの書面を確認").onclick();
      assert.equal(issued.length, 0, "a different plan must not be issued");
      shownId = 1;
      legacy = true;
      const old = preview();
      await button(old, "下書きの書面を確認").onclick();
      assert.match(content(old), /発行していません/);
      assert.equal(issued.length, 0, "a preview without a receipt key must not be issued");
      legacy = false;
      await button(preview(), "下書きの書面を確認").onclick();
      assert.deepEqual(JSON.parse(JSON.stringify(issued)), [["pharmacy/care-plan-document.issue",
        {patient: 1, plan_id: 1, expected_version: 4, draft: true, expected_digest: proof,
          expected_check: proof, expected_actor: 1, issue_key: issueKey}]]);
      assert.match(printed[0], /下書き[\s\S]*<合成>/);
      // A closed plan stays mounted, unlike a patient change. Do not reopen it on a late answer.
      const priorNotice = run("hc.notice");
      try {
        for (const stage of ["read", "issue", "actor"]) {
          const detail = document.createElement("details"), card = preview();
          detail.open = true;
          detail.append(card);
          let resume, reviews = 0, issues = 0;
          const wait = new Promise(resolve => {resume = resolve;});
          sandbox.api = async () => {if (stage === "read") await wait; return {document: documentFor(1)};};
          sandbox.reviewAction = async () => {reviews++; return true;};
          sandbox.hcPost = async () => {issues++; await wait; return {document: {...documentFor(1), output_id: 6}};};
          const pending = button(card, "下書きの書面を確認").onclick();
          await settle();
          if (stage === "actor") run("hc.actor = 2");
          else detail.open = false;
          resume();
          await pending;
          assert.equal(reviews, stage === "read" ? 0 : 1);
          assert.equal(issues, stage === "read" ? 0 : 1);
          assert.equal(printed.length, 1, "only the first, still-open plan printed");
          if (stage === "read") assert.match(content(card), /発行していません/);
          if (stage === "issue") {
            assert.match(content(card), /再発行/);
            assert.match(run("hc.notice.text"), /印刷画面は開いていません/);
            assert.doesNotMatch(run("hc.notice.text"), /<合成>/);
          }
        }
      } finally {
        run("hc.actor = 1");
        sandbox.showNotice(priorNotice?.text, priorNotice?.tone);
      }
      // A late response after an operator change is checked by the original operator.
      sandbox.api = async (path, query) => {
        assert.equal(query.actor, 1);
        assert.equal(query.issue_key, issueKey);
        return {receipt: {output_id: 6, digest: proof}};
      };
      const returned = preview();
      await button(returned, "発行記録を確認").onclick();
      assert.match(content(returned), /第4版.*発行済み.*記録 6/);
      assert.equal(printed.length, 1);
      // A negative lookup after a lost response unlocks a fresh review, even if the insurance changed.
      const again = preview(), attempts = [], questions = [];
      let digest = "a".repeat(64), lookups = 0;
      const checkedDoc = () => ({...documentFor(1), digest, issue_key: digest.slice(0, 32),
        review: {issues: [], notices: [], digest}});
      sandbox.api = async (path, query) => {
        if (!query.issue_key) return {document: checkedDoc()};
        lookups++;
        assert.equal(query.issue_key, attempts[0].issue_key);
        return {receipt: null};
      };
      sandbox.reviewAction = async review => {questions.push(review.description); return true;};
      sandbox.hcPost = async (path, body) => {
        attempts.push(body);
        if (attempts.length === 1) throw Object.assign(new Error(), {code: "outcome_unknown"});
        return {document: {...checkedDoc(), output_id: 7}};
      };
      await button(again, "下書きの書面を確認").onclick();
      await button(again, "発行記録を確認").onclick();
      assert.equal(lookups, 1);
      assert.equal(attempts.length, 1);
      digest = "b".repeat(64);
      await button(again, "下書きの書面を確認").onclick();
      assert.equal(attempts.length, 2);
      assert.equal(attempts[1].issue_key, attempts[0].issue_key);
      assert.equal(attempts[1].expected_digest, digest);
      assert.equal(attempts[1].expected_check, digest);
      assert.match(questions[1], /前回の確認後に資料が変わりました/);
    } finally {Object.assign(sandbox, overrides); Object.assign(run("hc"), previous);}
    const report = {report_id: 3, record_id: 4, patient_id: 1, version: 2, status: "confirmed", provided_on: ""};
    assert.match(sandbox.reportState(report), /提供の記録なし/);
    assert.match(sandbox.reportState({...report, provided_on: "2026-11-15"}), /記録済み/);
    assert.match(sandbox.reportState({...report, provided_on: "2026-11-15", provided_date_state: "before_visit"}),
      /提供日の確認が必要/);
    try {
      const doc = {...report, fields: [["宛先", "合成"]], source_version: 2, watermark: ""};
      sandbox.api = async (path, query) => {
        assert.equal(path, "hc/pharmacy/report-document");
        assert.deepEqual(JSON.parse(JSON.stringify(query)), {id: 3, patient_id: 1, version: 2});
        return {document: doc};
      };
      assert.equal(await sandbox.readReportDocument(report), doc);
      for (const patch of [{report_id: 5}, {record_id: 2}, {patient_id: 2}, {version: 3},
        {status: "draft"}, {watermark: "下書き"}, {source_version: null}]) {
        sandbox.api = async () => ({document: {...doc, ...patch}});
        await assert.rejects(() => sandbox.readReportDocument(report), /対象の報告/);
      }
    } finally {Object.assign(sandbox, overrides);}
    const draft = {...report, status: "draft", recipient_kind: "physician", recipient: "合成宛先", created_at: 1793664600};
    const reportData = {kinds: {physician: "医師"}, methods: {hand: "手渡し"}};
    const reportDoc = (row, name) => ({...row, fields: [["患者", name], ["事業所からの連絡・注記", name + " 注記"]],
      watermark: row.status === "draft" ? "下書き" : "", source_version: 3, digest: name});
    const reviews = [], attempts = [], prior = {rxProfession: sandbox.rxProfession, showNotice: sandbox.showNotice};
    const previousMeta = run("hc").meta;
    let reportName = "合成甲", reloads = 0;
    try {
      sandbox.rxProfession = () => true;
      run("hc").meta = {...previousMeta, write_level: "clinical_draft"};
      const limited = sandbox.reportDetails(draft, reportData, reportDoc(draft, reportName), () => {});
      assert.match(content(limited), /報告の確定.*ログイン/);
      assert.equal(button(limited, "報告を確定する"), null);
      run("hc").meta.write_level = "clinical_confirm";
      sandbox.showNotice = () => {};
      sandbox.api = async () => ({document: reportDoc(draft, reportName)});
      sandbox.reviewAction = async review => {reviews.push(review); return true;};
      sandbox.hcPost = async (op, body) => {
        attempts.push([op, body]);
        if (body.expected_digest && body.expected_digest !== reportName) throw Object.assign(Error(), {code: "version_conflict"});
        return {};
      };
      const entry = sandbox.reportEntry(draft, reportData, () => {reloads++;});
      entry.open = true; entry.ontoggle(); await settle();
      assert.match(content(entry), /患者名と事業所の注記.*報告を開いた時点/);
      reportName = "合成乙";
      await button(entry, "報告を確定する").onclick();
      assert.equal(attempts[0][0], "pharmacy/report.confirm");
      assert.equal(attempts[0][1].expected_digest, "合成甲");
      assert.equal(attempts[0][1].expected_record_version, 3);
      assert.match(reviews[0].description, /報告を開いた時点/);
      assert.match(content(entry), /確定していません/);
      await button(entry, "画面を更新する").onclick();
      assert.equal(reloads, 0, "re-reading a changed name or footer must not discard another recipient being edited");
      assert.match(content(entry), /合成乙 注記/);
      await button(entry, "報告を確定する").onclick();
      assert.match(reviews[1].fields[0][1], /合成乙/);
      assert.equal(attempts[1][1].expected_digest, "合成乙");
      assert.equal(reloads, 1);
      const legacy = {...reportDoc(draft, reportName), digest: undefined};
      await button(sandbox.reportDetails(draft, reportData, legacy, () => {}), "報告を確定する").onclick();
      assert.equal(Object.hasOwn(attempts[2][1], "expected_digest"), false);
      assert.equal(Object.hasOwn(attempts[2][1], "expected_visit_version"), false);
      const live = {visit_id: 31, created_at: 123, version: 4, visit_date: "2026-11-14", status: "done", start_time: "23:30",
        actual_start_time: "23:40", actual_end_time: "00:20", actual_end_next_day: 1};
      const reviewed = {...reportDoc(draft, reportName), visit: live};
      const listed = {...draft, visit_id: live.visit_id, visit_created_at: 123};
      sandbox.api = async () => ({document: reviewed});
      assert.equal((await sandbox.readReportDocument(listed)).visit.visit_id, live.visit_id);
      for (const changed of [{visit_id: 32}, {visit_created_at: 124}]) {
        await assert.rejects(() => sandbox.readReportDocument({...listed, ...changed}), {code: "version_conflict"});
      }
      const invalid = {...reviewed, visit: {...live, version: 0}};
      sandbox.api = async () => ({document: invalid});
      await assert.rejects(() => sandbox.readReportDocument(draft), /対象の報告/);
      const stopped = {visit_id: 31, created_at: 123, version: 5, visit_date: "2026-11-14", status: "cancelled", start_time: "23:30"};
      let visit = live;
      sandbox.api = async () => ({document: {...reviewed, visit}});
      const priorReloads = reloads;
      const currentEntry = sandbox.reportEntry(draft, reportData, () => {reloads++;});
      currentEntry.open = true; currentEntry.ontoggle(); await settle();
      assert.match(content(currentEntry), /現在の訪問.*実施.*実際 23:40〜翌 00:20/);
      const originalPost = sandbox.hcPost;
      sandbox.hcPost = async (op, body) => {
        if (body.expected_visit_version !== visit.version) throw Object.assign(Error(), {code: "version_conflict"});
        return originalPost(op, body);
      };
      visit = stopped;
      await button(currentEntry, "報告を確定する").onclick();
      assert.match(reviews.at(-1).fields.find(([key]) => key === "現在の訪問")[1], /訪問番号 31（第4版）/);
      assert.match(content(currentEntry), /確定していません/);
      await button(currentEntry, "画面を更新する").onclick();
      assert.match(content(currentEntry), /現在の訪問.*中止/);
      assert.equal(reloads, priorReloads, "only this report reloads after a change to its visit");
      await button(currentEntry, "報告を確定する").onclick();
      assert.equal(attempts.at(-1)[1].expected_visit_version, 5);
      assert.equal(attempts.at(-1)[1].expected_visit_created_at, 123);
      assert.equal(attempts.at(-1)[1].expected_digest, reviewed.digest);
      assert.match(reviews.at(-1).fields.find(([key]) => key === "現在の訪問")[1], /中止.*第5版/);
      sandbox.hcPost = originalPost;
      const confirmed = {...draft, status: "confirmed", provision_target_date: "2026-11-14"};
      const loaded = reportDoc(confirmed, reportName);
      sandbox.api = async () => ({document: loaded});
      run("hc").meta.write_level = "read_only";
      const lockedEntry = sandbox.reportEntry(confirmed, reportData, () => {});
      lockedEntry.open = true; lockedEntry.ontoggle(); await settle();
      assert.ok(button(lockedEntry, "書面を確認"));
      assert.equal(button(lockedEntry, "提供したことを記録"), null);
      assert.match(content(lockedEntry), /合成乙/);
      run("hc").meta.write_level = "nonclinical_write";
      const confirmedEntry = sandbox.reportEntry(confirmed, reportData, () => {});
      confirmedEntry.open = true; confirmedEntry.ontoggle(); await settle();
      let finish;
      sandbox.api = () => new Promise(resolve => {finish = resolve;});
      sandbox.showPrintPreview = () => printed.push("report");
      const preview = button(confirmedEntry, "書面を確認").onclick();
      confirmedEntry.open = false;
      finish({document: loaded}); await preview;
      assert.equal(printed.includes("report"), false, "a delayed preview does not open on top of a different report");
      confirmedEntry.open = true;
      const moved = button(confirmedEntry, "書面を確認").onclick();
      const model = run("hc"), revision = model.assignmentRevision;
      try {
        model.assignmentRevision = (revision || 0) + 1;
        finish({document: loaded});
        await moved;
        assert.equal(printed.includes("report"), false, "a reassignment must invalidate the preview");
      } finally {model.assignmentRevision = revision;}
      sandbox.api = async () => ({document: {...loaded, visit: stopped}});
      const stale = sandbox.reportDetails(confirmed, reportData, {...loaded, visit: live}, () => {});
      await button(stale, "書面を確認").onclick();
      assert.match(content(stale), /訪問が変わりました/);
      assert.equal(printed.includes("report"), false);
      sandbox.showPrintPreview = (title, trigger, paper) => printed.push(content(paper));
      const fresh = sandbox.reportDetails(confirmed, reportData, {...loaded, visit: stopped}, () => {});
      await button(fresh, "書面を確認").onclick();
      assert.match(printed.at(-1), /合成乙/);
      assert.doesNotMatch(printed.at(-1), /訪問番号|現在の訪問|中止/);
      confirmedEntry.open = true;
      await button(confirmedEntry, "提供したことを記録").onclick();
      const provision = confirmedEntry.querySelector(".report-form");
      assert.match(content(provision.querySelector(".rx-person")), /合成乙.*患者ID 1/);
      provision.querySelector('[name="provided_method"]').value = "hand";
      const day = provision.querySelector('[name="provided_on"]');
      day.value = "2026-11-15";
      day.validity = {valid: true};
      sandbox.reviewAction = async review => {reviews.push(review); return false;};
      await provision.onsubmit({preventDefault() {}});
      assert.match(reviews.at(-1).fields[0][1], /合成乙.*患者ID 1/);
      assert.ok(reviews.at(-1).fields.some(([label, value]) => label === "対象の訪問日" && /2026年11月14日/.test(value)));
      const note = provision.querySelector('[name="provided_note"]');
      note.value = "  合成の拒否後に残すメモ  ";
      sandbox.reviewAction = async review => {reviews.push(review); return true;};
      sandbox.hcPost = async () => {throw Object.assign(new Error("合成の日付拒否"), {code: "provision_before_visit",
        fields: ["provided_on"], provisionTargetDate: "2026-11-14"});};
      await provision.onsubmit({preventDefault() {}});
      assert.match(content(provision), /訪問日は11\/14です。提供日を確認してください。/);
      assert.equal(day["aria-invalid"], "true");
      assert.equal(provision.querySelector('[name="provided_method"]').value, "hand");
      assert.equal(note.value, "  合成の拒否後に残すメモ  ");
      const provided = {...report, provided_on: "2026-11-15", provided_method: "hand"};
      const detail = sandbox.reportDetails(provided, reportData, reportDoc(provided, reportName), () => {});
      assert.match(content(detail), /報告を開いた時点/);
      assert.equal(button(detail, "書面を確認"), null);
    } finally {Object.assign(sandbox, overrides, prior); run("hc").meta = previousMeta;}
    const changes = run(`planDiff({consent_on: "2026-10-10", guidance: "同じ値", management: "元の方法"},
      {guidance: "同じ値", management: "新 <b> & 注記"}, "第2版", "第3版")`);
    assert.match(content(changes), /第2版[\s\S]*元の方法[\s\S]*第3版[\s\S]*新 <b> & 注記/);
    assert.match(content(changes), /同意日[\s\S]*未入力/);
    assert.doesNotMatch(content(changes), /同じ値/);
    assert.match(content(run('planInfo({instruction_note: "医師の内容", consent_note: "同意の記録", emergency_doc_on: "2028-02-29"})')),
      /医師の内容[\s\S]*同意の記録[\s\S]*2028-02-29/);
    {
      // A concurrent edit changes only untouched fields; the operator decides each overlap.
      const draft = run("new Map(PLAN_FIELDS.map(([key]) => [key, document.createElement('textarea')]))");
      const conflicts = document.createElement("div");
      draft.get("management").value = "合成の手入力";
      draft.get("frequency").value = "週1回";
      draft.get("guidance").value = "合成の指導";
      const before = {management: "初回", frequency: "週1回", guidance: "変更前"};
      const saved = {management: "合成の最新", frequency: "月1回", guidance: "", plan_id: 8, version: 3, status: "draft"};
      const unresolved = run("planConflicts")(conflicts, draft, before, saved);
      assert.equal(draft.get("frequency").value, "月1回");
      assert.equal(draft.get("management").value, "合成の手入力");
      assert.equal(unresolved.size, 2);
      assert.equal(draft.get("management").readOnly, true);
      button(conflicts, "入力を残す").click();
      assert.equal(draft.get("management").value, "合成の手入力");
      assert.equal(draft.get("management").readOnly, false);
      assert.equal(unresolved.size, 1);
      button(conflicts, "台帳の内容を使う").click();
      assert.equal(draft.get("guidance").value, "");
      assert.equal(unresolved.size, 0);
    }
    const record = run("pharmacyRecordContents({patient_specific: '見本の確認', leftover_none: 1, leftover: '見本の補足'})");
    assert.match(content(record), /見本の確認/);
    assert.match(content(record), /残薬なし/);
    assert.match(content(record), /見本の補足/);
    assert.match(content(record), /薬物有害事象の有無\s*未記入/);
    assert.match(content(record), /残薬の調整の要否\s*未記入/);
    const selected = run("pharmacyRecordContents({adverse_event:'no', leftover_adjustment:'not_needed'})");
    assert.match(content(selected), /薬物有害事象の有無\s*なし/);
    assert.match(content(selected), /残薬の調整の要否\s*要らない/);
    const voided = run("rxVoidForm({prescription_id: 1, version: 1, issued_on: '2026-12-01'}, () => {})");
    assert.equal(voided.querySelector("select").options[0].value, "", "a reason must be chosen deliberately");
    assert.deepEqual(voided.querySelector("select").options.map(item => item.value),
      ["", "wrong_patient", "entry_error", "reissued", "duplicate", "other"], "void kind posts the enum, not the Japanese label");
    const coverage = run(`periodEditor(1, () => {}, {kinds: {medical: "医療保険", care: "介護保険"},
      care_levels: [""], methods: {card: "被保険者証", online: "オンライン"}, items: []}, {insurance: true})`);
    assert.equal(coverage.querySelector('[name="confirmed_method"]').options[0].value, "");
    assert.equal(run("periodStatus({started_on: '2026-12-01', ended_on: '2026-12-15'}, '2026-12-15')"), "適用中");
    assert.equal(run("periodStatus({started_on: '2026-12-16', ended_on: ''}, '2026-12-15')"), "開始前");
    assert.equal(run("periodStatus({started_on: '2026-12-01', ended_on: '2026-12-14'}, '2026-12-15')"), "終了");
    assert.ok(run("periodConflict([{started_on:'2026-12-10',ended_on:'2026-12-12'}],null,'2026-12-12','')"));
    assert.equal(run("periodConflict([{started_on:'2026-12-10',ended_on:'2026-12-12'}],null,'2026-12-13','')"), undefined);
    assert.deepEqual(coverage.querySelector('[name="kind"]').options.map(option => option.value), ["", "medical", "care"]);
    // Only a period still under care insurance can be checked again, so only its correction asks for that.
    const submit = sandbox.recordActions;
    try {
      for (const [change, asked] of [[{care_level: "要介護2"}, /訂正後に証を再確認/], [{kind: "medical"}, /介護保険証を確認しなくても/]]) {
        let review = null;
        sandbox.recordActions = (...args) => {
          const actions = submit(...args);
          actions.submit = async request => {review = request.review;};
          return actions;
        };
        const fixing = run(`periodEditor(1, () => {}, {kinds: {medical: "医療保険", care: "介護保険"},
          care_levels: ["", "要介護1", "要介護2"], methods: {card: "被保険者証"}, items: []}, {insurance: true, row: {coverage_id: 1,
          version: 1, kind: "care", care_level: "要介護1", started_on: "2026-10-01", ended_on: "", cert_valid_until: "",
          confirmed_on: "2026-10-01", confirmed_method: "card", note: ""}})`);
        for (const [key, value] of Object.entries(change)) fixing.querySelector(`[name="${key}"]`).value = value;
        await fixing.onsubmit({preventDefault() {}});
        assert.match(String(review.fields.find(([name]) => name === "請求・集金")[1]), asked);
      }
    } finally {sandbox.recordActions = submit;}
    assert.equal(coverage.querySelector('[name="started_on"]').type, "date");
  }
}
// A save and the matching receipt update the same navigation counts. The UI deliberately catches failures here.
function operationReads(run, lookup) {
  const api = sandbox.api, home = run("hc"), clock = run("Date"), now = clock.now;
  const {scope, scopeResolved, enabled, navLoaded, navCounts} = home;
  const reads = [];
  assert.equal(run("pendingBadges"), null);
  clock.now = () => Date.UTC(2026, 11, 17, 16);
  Object.assign(home, {scope: "all", scopeResolved: null, enabled: true, navLoaded: true, navCounts: {today: 0, visits: 0}});
  sandbox.api = async (route, params) => {
    reads.push([route, structuredClone(params)]);
    if (route === "followups") return {counts: {task: 2}};
    if (route === "hc/days") return {days: [{planned: 3, done: 1}]};
    return lookup(route, params);
  };
  return {
    reads,
    async checkApplied(expected, writes = 1) {
      await run("pendingBadges?.done");
      const badges = [["followups", {badge: "counts"}], ["hc/days", {from: "2026-12-18", view: "badge"}]];
      assert.deepEqual(reads, [...expected, ...Array(writes).fill(badges).flat()]);
      assert.deepEqual([home.navCounts.today, home.navCounts.visits], [2, 4]);
    },
    restore() {
      clock.now = now;
      Object.assign(home, {scope, scopeResolved, enabled, navLoaded, navCounts});
      sandbox.api = api;
      run('renderNavBadges("today"); renderNavBadges("visits")');
    }
  };
}

async function checkMemoEditor() {
  const run = code => vm.runInContext(code, sandbox), fetch = sandbox.fetch;
  const memo = operationReads(run, route => {
    if (route === "hc/visits") return {items: [{visit_id: 1, status: "planned", memo: {latest: {memo_id: 8, body: "送信後の追記"}}}]};
    throw new Error(`unexpected ${route}`);
  });
  try {await exerciseMemoEditor(run, memo);}
  finally {memo.restore(); sandbox.fetch = fetch;}
}
async function exerciseMemoEditor(run, memo) {
  const errors = document.getElementById("error");
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"');
  // The leave guard is shared by the page: a form an earlier check left edited would keep it.
  const dirtyEditors = () => JSON.parse(JSON.stringify(run("[...changedEditors.values(), ...pageDrafts.values()]")));
  assert.deepEqual(dirtyEditors(), [], "no earlier check leaves an editor dirty");
  const added = new Set();
  sandbox.window = {addEventListener: (type, handler) => added.add(handler), removeEventListener: (type, handler) => added.delete(handler)};
  let reloaded = 0;
  sandbox.reload = async () => {reloaded++;};
  const open = (id, versions = []) => run("memoEditor")({
    visit_id: id, status: "planned", memo: {latest: {body: "既存"}, versions},
  }, sandbox.reload);
  const priorMeta = run("hc.meta");
  try {
    run('hc.meta = {...hc.meta, write_level: "read_only"}');
    const view = run('memoEditor({visit_id: 1, status: "planned", memo: {latest: {body: "最新版", written_by: 1}, versions: [{body: "初版"}]}}, reload)');
    const field = view.querySelector("textarea");
    assert.equal(field.readOnly, true);
    assert.equal(field.value, "最新版");
    assert.match(content(view), /閲覧のみ/);
    assert.match(content(view), /ページを再読み込み/);
    assert.match(content(view), /初版/);
    assert.equal(view.querySelector("button"), null);
    assert.deepEqual(dirtyEditors(), []);
    run('hc.meta = {...hc.meta, write_level: "nonclinical_write"}');
    assert.ok(button(open(1), "メモを保存"));
    run('hc.meta = {...hc.meta, write_level: "clinical_confirm"}');
    assert.ok(button(open(1), "メモを保存"));
  } finally {run("hc").meta = priorMeta;}
  let reads = 0;
  const history = ["初版", "前の版の本文"].map(text => ({get body() {reads++; return text;}}));
  const first = open(1, history), second = open(2);
  assert.equal(reads, 2, "opening a memo renders each prior version once");
  assert.match(content(first), /前の版の本文.*初版/s);
  // The save button and its state line are in the editor (they were built into an ignored argument once).
  assert.ok(button(first, "メモを保存"), "save button is present");
  const [area1, area2] = [first, second].map(box => box.querySelector("textarea"));
  const type = (area, text) => {area.value = text; area.listeners.input();};
  type(area1, "合成の新しい文"); type(area2, "合成の別の文");
  assert.equal(added.size, 1, "one shared leave guard, however many editors are dirty");
  // A failed save keeps the typed text and the 未保存 state.
  sandbox.fetch = async () => reply({error: "invalid_fields", fields: []}, false, 400);
  await button(first, "メモを保存").onclick();
  assert.equal(area1.value, "合成の新しい文", "the input survives a failed save");
  assert.match(content(first), /未保存/);
  assert.ok(!button(first, "メモを保存").disabled, "the save can be pressed again");
  assert.equal(errors.hidden, false);
  assert.equal(reloaded, 0);
  assert.deepEqual(memo.reads, [], "a rejected save does not refresh counts");
  assert.equal(reads, 2, "drafts and rejected writes leave history intact");
  errors.hidden = true; errors.textContent = "";
  // One save does not drop the guard while the other editor is still dirty; the last save does.
  sandbox.fetch = async (_url, init) => {
    const {body, visit} = JSON.parse(init.body);
    return reply({record: {memo_id: visit, visit_id: visit, body}, warnings: []});
  };
  await button(first, "メモを保存").onclick();
  await memo.checkApplied([], 1);
  assert.match(content(first), /保存済み/);
  assert.equal(reads, 4, "a successful write refreshes history once");
  assert.match(content(first), /既存.*前の版の本文.*初版/s);
  assert.equal(added.size, 1, "the other editor is still dirty");
  await button(second, "メモを保存").onclick();
  await memo.checkApplied([], 2);
  assert.deepEqual(dirtyEditors(), [], "both memos are saved and nothing else became dirty meanwhile");
  assert.equal(added.size, 0, "no editor is dirty: no leave prompt");
  assert.equal(reloaded, 2);
  // A late response confirms only the submitted text. Later input is a separate unsaved draft.
  let release;
  sandbox.fetch = (_url, init) => new Promise(resolve => {
    const {expected_memo_id, visit, body} = JSON.parse(init.body);
    assert.equal(expected_memo_id, 1);
    release = () => resolve(reply({record: {memo_id: 3, visit_id: visit, body}, warnings: []}));
  });
  type(area1, "送った文");
  const pending = button(first, "メモを保存").onclick();
  assert.ok(button(first, "メモを保存").disabled);
  type(area1, "送信後の追記");
  release(); await pending;
  await memo.checkApplied([], 3);
  assert.equal(area1.value, "送信後の追記");
  assert.match(content(first), /未保存/);
  assert.equal(added.size, 1);
  sandbox.fetch = async () => reply({error: "version_conflict"}, false, 409);
  await button(first, "メモを保存").onclick();
  assert.equal(area1.value, "送信後の追記");
  assert.ok(button(first, "メモを保存").disabled);
  assert.ok(button(first, "最新のメモを確認"));
  assert.equal(reloaded, 3);
  type(area1, "送った文");
  await memo.checkApplied([], 3);
  const before = memo.reads.length;
  await button(first, "最新のメモを確認").onclick();
  assert.deepEqual(memo.reads.slice(before), [["hc/visits", {patient: undefined, visit: 1}]]);
  assert.equal(area1.value, "送った文", "reading back must not replace edits made during a conflict");
  type(area1, "送信後の追記");
  assert.equal(added.size, 0);
  delete sandbox.window;
}
async function checkPendingBoardReads(run) {
  const original = sandbox.api, controller = sandbox.AbortController, actor = run("hc.actor");
  const requests = [], filter = () => document.getElementById("followup-filter");
  const of = kind => requests.filter(row => row.kind === kind);
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = async (kind, params, {signal} = {}) => {
      if (!["hc/days", "hc/notices", "hc/schedule", "hc/handover", "followups"].includes(kind)) return {items: []};
      return new Promise(resolve => {
        requests.push({kind, signal});
        signal.addEventListener("abort", () => resolve(null), {once: true});
      });
    };
    run('invalidateNavBadges(); hc.mode = "today"; hc.todayKind = ""');
    const first = run("refreshNavBadges()"), page = run("showToday()");
    filter().value = "urgent";
    const urgent = filter().onchange();
    await tick();
    assert.equal(of("followups").length, 2);
    assert.equal(of("hc/schedule").length, 1);
    assert.equal(of("hc/notices").length, 1);
    assert.ok(!of("followups")[0].signal.aborted, "the badge is still waiting for the unfiltered count");
    run("invalidateNavBadges()");
    await tick();
    assert.ok(of("followups")[0].signal.aborted && !of("followups")[1].signal.aborted);
    assert.ok(of("hc/days")[0].signal.aborted);
    filter().value = "task";
    const afterWrite = filter().onchange();
    await tick();
    assert.equal(of("hc/schedule").length, 2, "a new revision cannot reuse an earlier request");
    assert.ok(of("hc/notices")[0].signal.aborted);
    run("hc.actor = 2");
    filter().value = "signal";
    const changed = filter().onchange();
    await tick();
    assert.equal(of("hc/schedule").length, 3, "a change of operator must start new header reads");
    assert.ok(of("hc/notices")[1].signal.aborted);
    run("hcTurn()");
    await Promise.all([first, page, urgent, afterWrite, changed]);
    await tick();
    assert.ok(requests.every(row => row.signal?.aborted), "the last subscriber cancels each remaining read");
  } finally {
    sandbox.AbortController = controller;
    sandbox.api = original;
    run("hc").actor = actor;
    run('hc.todayKind = ""; invalidateNavBadges()');
  }
}
async function checkNavBadgesAndPatientView() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.navLoaded = false; hc.navCounts = {today: null, visits: null}');
  let counts = {signal: 2, task: 1}, reads = 0;
  sandbox.api = async kind => {
    if (kind === "followups") {reads++; return {items: [{item_id: "a"}], counts};}
    if (kind === "hc/days") return {days: [{planned: 1, done: 1}]};
    throw new Error(`unexpected ${kind}`);
  };
  const requestBefore = run("hc.request");
  run("renderScreenNav()");
  await run("refreshNavBadges()");
  const today = () => document.getElementById("hc-modes").children.find(node => node.screenKey === "today");
  assert.match(content(today()), /今日[\s\S]*確認項目 3件/, "the badge counts open follow-ups from the response's counts");
  assert.doesNotMatch(content(today()), /未確認|対応待ち|未対応/);
  const visits = () => document.getElementById("hc-modes").children.find(node => node.screenKey === "visits");
  assert.match(content(visits()), /本日 2件/);
  assert.match(visits().querySelector(".nav-badge").title, /予定と実施の合計 2件（中止を除く）/);
  assert.equal(run("hc.request"), requestBefore, "the badge read does not share the patient list's stale-response counter");
  // Redrawing the bar does not read again; a write does.
  const before = reads;
  run("renderScreenNav()");
  await Promise.resolve();
  assert.equal(reads, before, "no re-read on a redraw");
  counts = {signal: 5};
  sandbox.fetch = async () => reply({record: {}, warnings: []});
  await run('hcPost("check.dismiss", {})');
  for (let i = 0; i < 30; i++) await Promise.resolve();
  assert.equal(run("hc.navCounts.today"), 5, "re-read after a write");
  let releaseWrite;
  const replyNow = sandbox.fetch;
  sandbox.fetch = async () => new Promise(resolve => {releaseWrite = resolve;});
  const earlier = run('hcPost("visit.update", {})');
  run('++hc.view; hc.notice = {text:"次の画面", tone:"done"}');
  releaseWrite(reply({record: {}, warnings: [{code:"patient_has_visit", patient_name:"合成 前患者"}]}));
  await earlier; await new Promise(setImmediate);
  sandbox.fetch = replyNow;
  assert.equal(run("hc.notice.text"), "次の画面", "a late response cannot replace another chart's notice");
  run("hc.notice = null");
  // No honest number, no badge.
  counts = undefined;
  await run("refreshNavBadges()");
  assert.equal(run("hc.navCounts.today"), null);
  assert.doesNotMatch(content(today()), /確認項目|対応待ち/);
  const navApi = sandbox.api, finishes = [], weekReads = [];
  sandbox.api = async (kind, params) => {
    if (kind === "followups") {
      if (params.kinds) return {items: [], counts: {signal: 7}, not_counted: []};
      return new Promise(resolve => finishes.push(n => resolve({items: [], counts: {signal: n}, not_counted: []})));
    }
    if (kind === "hc/days") {
      weekReads.push([params.from, params.view]);
      return {days: [{date: params.from, planned: 2, done: 1}]};
    }
    return {items: []};
  };
  run('invalidateNavBadges(); hc.mode = "today"; hc.todayKind = ""');
  const initial = run("refreshNavBadges()"), view = run("showToday()");
  const week = run("showDay(siteToday())");
  await week;
  assert.equal(weekReads.length, 1, "today's visits join the pending week summary");
  assert.deepEqual(weekReads[0], [run("siteToday()"), "staff"]);
  assert.equal(run("hc.navCounts.visits"), 3, "today's follow-ups are still pending");
  run("renderScreenNav()");
  assert.equal(finishes.length, 1, "the unfiltered landing screen shares the first page with its badge");
  run('hc.todayKind = "signal"');
  await run("showToday()");
  assert.match(content(document.getElementById("panel-view")), /すべて（7件）/);
  run('hc.todayKind = ""; navBadgesStale()');
  assert.equal(finishes.length, 2, "a write cannot share a read started before the write");
  finishes[1](9); await run("pendingBadges.done");
  finishes[0](2); await Promise.all([initial, view]);
  assert.equal(run("hc.navCounts.today"), 9, "late first load cannot overwrite a newer count");
  assert.equal(run("pendingBadges"), null);
  assert.deepEqual(weekReads.slice(1), [[run("siteToday()"), "badge"]], "badge-only refreshes read a single day");
  // A request already sent for a badge cannot serve as the seven-day table.
  const sent = [];
  let completeBadge;
  sandbox.api = async (kind, params) => {
    if (kind === "hc/schedule") return {visits: [], events: []};
    if (kind !== "hc/days") return {items: []};
    sent.push(params.view);
    if (params.view === "badge") return new Promise(resolve => {completeBadge = resolve;});
    return {days: Array.from({length: 7}, (_, i) => ({date: run("shiftDay")(params.from, i),
      planned: 0, done: 0, cancelled: 0, by_staff: {}}))};
  };
  const badgeOnly = run("refreshNavBadges({force: true, followups: false})");
  await tick();
  const table = run("showDay(siteToday())");
  completeBadge({days: [{date: run("siteToday()"), planned: 2, done: 1}]});
  await Promise.all([badgeOnly, table]);
  assert.deepEqual(sent, ["badge", "staff"]);
  assert.equal(run("hc.navCounts.visits"), 3);
  assert.match(content(document.getElementById("panel-view").querySelector(".week-summary")), /予定 0件/);
  sent.length = 0;
  const earlierBadge = run("refreshNavBadges({force: true, followups: false})");
  const loadingWeek = run("showDay(siteToday())");
  const nextBadge = run("refreshNavBadges({force: true, followups: false})");
  await tick();
  assert.deepEqual(sent, ["staff", "badge"], "a same-turn badge refresh must not drop the claimed week");
  completeBadge({days: [{date: run("siteToday()"), planned: 2, done: 1}]});
  await Promise.all([earlierBadge, loadingWeek, nextBadge]);
  assert.match(content(document.getElementById("panel-view").querySelector(".week-summary")), /予定 0件/);
  const requests = [];
  sandbox.api = async (kind, params) => {
    if (kind !== "followups") return {items: [], days: []};
    requests.push([params.badge, params.kinds]);
    if (params.badge === "counts") return {computed: true, counts: {urgent: 4}};
    return {computed: true, counts: {urgent: 4}, items: [], not_counted: []};
  };
  run('invalidateNavBadges(); hc.mode = "patients"; hc.todayKind = ""');
  const numberOnly = run("refreshNavBadges()");
  run('hc.mode = "today"');
  await Promise.all([numberOnly, run("showToday()")]);
  assert.deepEqual(requests, [["counts", undefined], [undefined, undefined]], "counts cannot take the place of a page");
  assert.match(content(document.getElementById("panel-view")), /すべて（4件）/);
  run('invalidateNavBadges(); hc.todayKind = "urgent"');
  await Promise.all([run("refreshNavBadges()"), run("showToday()")]);
  assert.deepEqual(requests.slice(2), [["page", "urgent"]], "the selected kind shares only its own first page");
  await checkPendingBoardReads(run);
  run('hc.todayKind = ""');
  sandbox.api = navApi;
  // The unified list's selected patient survives a reload, and its ledger rows serve the heading and the picker.
  run('hc.mode = "patients"; hc.patientView = "unified"; hc.patient = 7; hc.scope = "all"; hc.patients = []; hc.people = [{patient_id: null, name: "合成 MCSのみ"}, {patient_id: 7, name: "合成 台帳あり"}]');
  assert.equal(run('currentScreenHash().get("patient")'), "7");
  assert.equal(run("JSON.stringify(ledgerPatients().map(row => row.patient_id))"), "[7]");
  run('hc.patientView = "mcs"; state.project = 13');
  assert.equal(run('currentScreenHash().get("patient")'), "7", "a room reached via a patient keeps that origin");
  run("state.project = null");
  assert.equal(run('currentScreenHash().get("patient")'), null, "no patient remains in the link after leaving the room");
  run('hc.patientView = "unified"; hc.patient = null; hc.people = []');
  // Without the home-care ledger the patient screen is the MCS list: the unified one would ask the ledger for people.
  sandbox.api = async kind => {
    if (kind === "session") return {csrf: "x", homecare: false, routes: false, resident: false, user: null, summary: false};
    throw new Error(`unexpected ${kind}`);
  };
  await run("initHomecare()");
  assert.equal(run("hc.patientView"), "mcs");
  run('hc.patientView = "unified"; hc.enabled = true');
  sandbox.api = realApi;
}
async function checkPeriodReport() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.printSheet = null; hc.staff = []');
  const rows = (a, b) => [["訪問", a], ["中止", b]];
  const payload = {
    selected: {start: "2026-12-01", end: "2026-12-07", missing: [], series: {},
               sections: {"訪問日別の実績": rows(10, 2), "患者の増減": [["新規登録", 1, "人"]], "投稿・削除済みを除く": [["投稿", 20]]}},
    previous: {start: "2026-11-24", end: "2026-11-30", missing: [], series: {},
               sections: {"訪問日別の実績": rows(8, 1), "患者の増減": [["新規登録", 2, "人"]], "投稿・削除済みを除く": [["投稿", 12]]}},
    current: {start: "2026-12-14", end: "2026-12-14", missing: [], series: {},
              sections: {"利用中の患者・現在": [["利用中", 5, "人"]], "訪問予定・今日を除く": [["今後7日間", 4]]}},
    choices: {}, favorites: ["投稿・削除済みを除く"], favorite_actors: {"投稿・削除済みを除く": "合成登録者"},
    snapshot: {generation_id: "g1", generated_at: 1797000000}};
  const meeting = "地域包括ケアに関する会議への参加";
  payload.selected.sections["地域連携薬局"] = [[meeting, null, "回"]];
  payload.selected.tables = {staff_load: [{staff_id: 17, visits: 26, emergency: 1, records_confirmed: 20, tasks_done: null}]};
  sandbox.api = async kind => {
    if (kind === "ops/statistics.period") return payload;
    throw new Error(`unexpected ${kind}`);
  };
  sandbox.window = {print: () => printed++};
  const blobs = [];
  sandbox.Blob = class {constructor(parts) {this.parts = parts; blobs.push(this);}};
  sandbox.URL = {createObjectURL: () => "blob:fake", revokeObjectURL() {}};
  let printed = 0;
  const output = run('el("div")');
  await run("renderPeriod")(output, payload, "");
  const text = content(output);
  assert.match(text, /業務月報　2026-12-01 〜 2026-12-07/);
  assert.match(text, /登録: 合成登録者/);
  // The delta is the selected value minus the comparison one.
  const cardOf = title => output.querySelectorAll(".card").find(node => node.querySelector("h3").textContent === title);
  const visitTds = cardOf("訪問日別の実績").querySelectorAll("tr")[1].querySelectorAll("td").map(node => node.textContent);
  assert.deepEqual(visitTds, ["10", "8", "+2"]);
  // The staff report has four values beside the row heading. In narrow rows each needs its own label.
  const staff = cardOf("職員別の負荷（期間内）");
  assert.match(content(staff), /職員ID 17/);
  const staffTable = staff.querySelector("table"), staffRow = staffTable.querySelector("tbody").querySelector("tr");
  assert.equal(staffTable.getAttribute("role"), "table");
  assert.equal(staffTable.getAttribute("aria-label"), "期間内の職員別負荷");
  assert.equal(staffRow.getAttribute("role"), "row");
  assert.equal(staffRow.querySelector("th").getAttribute("role"), "rowheader");
  assert.deepEqual(staffRow.querySelectorAll("td").map(td => td.getAttribute("role")), ["cell", "cell", "cell", "cell"]);
  assert.deepEqual(staff.querySelectorAll("td").map(td => [td.dataset.label, td.textContent]),
    [["訪問件数", "26"], ["緊急対応", "1"], ["記録確定", "20"], ["タスク完了", "対象なし"]]);
  // A pinned section leads its group, ahead of the unpinned ones; the current sections render after their heading.
  const titles = () => output.querySelectorAll(".card").map(node => node.querySelector("h3").textContent);
  const lookup = output.querySelector(".stats-lookup");
  const selector = lookup.querySelector("select"), jump = lookup.querySelector("button");
  assert.deepEqual(selector.options.slice(1).map(option => option.textContent), titles());
  const visitOption = selector.options.find(option => option.textContent === "訪問日別の実績");
  assert.ok(titles().indexOf("投稿・削除済みを除く") < titles().indexOf("訪問日別の実績"), `favorites first: ${titles()}`);
  assert.ok(titles().includes("利用中の患者・現在") && titles().includes("訪問予定・今日を除く"), "current sections render");
  assert.match(text, /現在の状況と今後の予定　2026-12-14/);
  // Starring a section posts the office-shared favorite and reorders the group without a reload.
  const posted = [];
  sandbox.fetch = async (route, options) => {posted.push([route, JSON.parse(options.body)]); return reply({done: true});};
  const star = cardOf("訪問日別の実績").querySelectorAll("button").find(node => node.textContent === "☆ お気に入り");
  await star.onclick(); await settle();
  assert.equal(posted[0][0], "api/hc/statistics.favorite");
  assert.deepEqual(posted[0][1], {section: "訪問日別の実績", favorite: true, actor: 1});
  assert.equal(star.textContent, "★ 登録済み");
  assert.ok(titles().indexOf("訪問日別の実績") < titles().indexOf("患者の増減"), "new favorite pinned without a reload");
  selector.value = visitOption.value;
  jump.onclick();
  assert.ok(document.activeElement === cardOf("訪問日別の実績").querySelector("h3"));
  cardOf("患者の増減").querySelector(".stats-back").onclick();
  assert.ok(document.activeElement === selector);
  assert.equal(selector.options.find(option => option.value === selector.value).textContent, "患者の増減");
  // The monthly report prints from an in-page sheet: the app hides behind the body class, no buttons on paper.
  output.querySelectorAll("button").find(node => node.textContent === "月報を印刷").onclick();
  assert.equal(printed, 1);
  const sheet = document.body.children.find(node => node.className === "print-sheet");
  assert.ok(sheet, "the report prints as a page section");
  assert.equal(document.body.classList.contains("printing"), true);
  const copy = sheet.querySelector(".hc-period");
  assert.equal(copy.querySelectorAll("button").length, 0, "no interactive control reaches the paper");
  assert.equal(copy.querySelectorAll(".card-actions").length, 0);
  assert.match(content(copy), /訪問（件）/);
  // A narrow preview repeats each column heading next to its value. Keep the same order as on paper.
  const cells = cardOf("地域連携薬局").querySelectorAll("td");
  const paper = copy.querySelectorAll(".card").find(node => node.querySelector("h3").textContent === "地域連携薬局");
  assert.deepEqual(cells.map(td => [td.dataset.label, td.textContent]),
    [["対象", "対象なし"], ["比較", "取得できない"], ["差", "計算できない"]]);
  assert.deepEqual(paper.querySelectorAll("th").map(th => th.textContent), ["項目", "対象", "比較", "差", meeting + "（回）"]);
  assert.deepEqual(paper.querySelectorAll("td").map(td => td.textContent), cells.map(td => td.textContent));
  assert.match(content(sheet), /個人の名前は出ません/);
  assert.doesNotMatch(content(sheet), /登録: |合成登録者|職員別の負荷|職員ID 17/);
  assert.match(content(output), /登録: 合成登録者/);
  sheet.querySelectorAll("button").find(node => node.textContent === "閉じる").onclick();
  assert.equal(document.body.classList.contains("printing"), false);
  // The CSV carries only aggregate values and fixed labels, quoted, one row per metric.
  output.querySelectorAll("button").find(node => node.textContent === "集計CSV").onclick();
  assert.equal(blobs.length, 1, "the download is one blob");
  const csvText = blobs[0].parts[0];
  assert.match(csvText, /^\uFEFF"集計期間","比較期間","分類","項目","単位","対象","比較","差"/);
  assert.match(csvText, /"訪問日別の実績","訪問","件","10","8","2"/);
  assert.match(csvText, /\r\n/);
  assert.doesNotMatch(csvText, /合成 患者|合成 薬剤師|分類へ|合成登録者|登録: |職員別の負荷|職員ID 17/);
  // Small monetary differences are significant when the source reports six decimal places.
  const precision = run('el("div")');
  run("renderPeriod")(precision, {...payload,
    selected: {...payload.selected, sections: {"公開月": [["金額", 0.000128, "USD"]]}},
    previous: {...payload.previous, sections: {"公開月": [["金額", 0.000125, "USD"]]}}}, "");
  const money = precision.querySelector(".period-table");
  assert.ok(money.classList.contains("period-large"));
  assert.deepEqual(money.querySelectorAll("td").map(td => td.textContent),
    ["0.000128", "0.000125", "+0.000003"]);
  // The period panel validates its range before it asks the server.
  let periodReads = 0;
  sandbox.api = async () => {periodReads++; throw new Error("must not be called");};
  const panel = run("periodReport(() => true)");
  const start = panel.querySelectorAll("input")[0], end = panel.querySelectorAll("input")[1];
  const calculate = panel.querySelectorAll("button").find(node => node.textContent === "集計する");
  const [preset, compare, kind, subject] = panel.querySelectorAll("select");
  const dateIssue = panel.querySelector(".field-problem");
  start.value = "2026-12-31"; end.value = "2026-12-01";
  await calculate.onclick();
  assert.match(dateIssue.textContent, /終了日は開始日と同じ日/);
  assert.ok(document.activeElement === end);
  assert.equal(end["aria-invalid"], "true");
  assert.equal(end["aria-describedby"], dateIssue.id);
  start.value = "2025-11-30"; start.oninput();
  assert.match(content(panel), /366日以内の期間を指定してください/);
  start.value = ""; start.oninput();
  assert.match(dateIssue.textContent, /開始日の年月日/);
  assert.equal(start["aria-invalid"], "true");
  assert.ok(!end.getAttribute("aria-invalid"));
  start.value = "2000-12-31"; start.oninput();
  assert.match(dateIssue.textContent, /2001年から2098年/);
  preset.value = "0"; preset.onchange();
  assert.ok(dateIssue.hidden && !start.getAttribute("aria-describedby"));
  assert.equal(periodReads, 0);
  // A failed subject lookup is still actionable after edits to the comparison range.
  sandbox.api = async () => {throw new Error("合成・取得失敗");};
  kind.value = "patient"; await kind.onchange();
  const retry = () => panel.querySelector(".read-problem").querySelector("button");
  const firstRetry = retry();
  compare.value = "week"; compare.onchange();
  assert.ok(retry() === firstRetry && calculate.disabled && subject.disabled);
  await retry().onclick();
  assert.ok(document.activeElement === retry());
  sandbox.api = async path => {
    assert.equal(path, "hc/patients");
    return {items: [{patient_id: 2, name: "合成 患者"}]};
  };
  await retry().onclick();
  assert.ok(document.activeElement === subject && !subject.disabled && calculate.disabled);
  assert.ok(!panel.querySelector(".read-problem"));
  subject.value = "2"; subject.onchange();
  assert.ok(!calculate.disabled);
  let finish;
  sandbox.api = async () => {periodReads++; return await new Promise(resolve => {finish = resolve;});};
  calculate.focus();
  const firstRead = calculate.onclick();
  await calculate.onclick();
  assert.equal(periodReads, 1, "ignore repeat activation while calculating");
  assert.equal(calculate["aria-busy"], "true");
  compare.value = "month"; compare.focus(); compare.onchange();
  finish(payload); await firstRead;
  assert.ok(!panel.querySelector(".period-heading") && !calculate.getAttribute("aria-busy"));
  assert.ok(document.activeElement === compare, "an older result must not move focus");
  sandbox.api = async () => payload;
  calculate.focus(); await calculate.onclick();
  assert.ok(document.activeElement === panel.querySelector(".period-heading"));
  delete sandbox.window; delete sandbox.Blob; delete sandbox.URL;
}
async function checkAdminUx() {
  const run = code => vm.runInContext(code, sandbox);
  const text = node => content(node);
  // Trends: a bin with no record inside the verified range is said to be treated as zero, never drawn as a measured
  // zero; a bin past the range is not fetched; a series without a verified range is never padded; partial bins name their days.
  const trend = (series, coverage, start = "2026-12-01", end = "2026-12-31", unit = "週") => {
    const box = run("periodTrends")({投稿: series}, {}, {start, end}, coverage);
    const [metricPick, unitPick] = box.querySelectorAll("select");
    metricPick.value = "投稿"; unitPick.value = unit; unitPick.onchange();
    return box.querySelector(".hc-period-trend");
  };
  const lines = list => list.children.filter(node => node.tagName === "div");
  const covered = trend({"2026-12-02": 3, "2026-12-30": 1}, {投稿: "2026-12-20"});
  const rows = lines(covered).map(text);
  assert.equal(rows.length, 5, rows.join("|"));
  assert.match(rows[0], /2026-11-30（12\/1〜12\/6のみ）[\s\S]*3件/);
  assert.match(rows[1], /2026-12-07\n記録なし（0件として扱っています）/);
  assert.equal(lines(covered)[1].querySelector("meter"), null, "a padded bin draws no meter");
  assert.match(rows[3], /2026-12-21\n未取得（取得範囲より後の期間です）/);
  assert.match(rows[4], /2026-12-28（12\/28〜12\/31のみ）[\s\S]*1件[\s\S]*未取得の可能性/);
  // A partial last bin is checked only for the days the period holds.
  assert.doesNotMatch(text(trend({"2026-12-30": 1}, {投稿: "2026-12-31"})), /未取得/);
  const unknown = trend({"2026-12-02": 3, "2026-12-30": 1}, {});
  assert.equal(lines(unknown).length, 2, "no verified range: only bins with records");
  assert.match(text(unknown), /取得範囲を確認できないため、記録のある区分だけ/);
  assert.doesNotMatch(text(unknown), /0件として扱って|(?:^|\D)0件/);
  // The period table says why a value is blank and signs every difference.
  const output = run('el("div")');
  const report = (sections, extra = {}) => ({start: "2026-12-01", end: "2026-12-07", missing: [], series: {}, sections, ...extra});
  run("renderPeriod")(output, {
    selected: report({"通知": [["カード", null], ["中央値", null, "時間"], ["減った", 2]]}, {unavailable: {"通知": ["カード"]},
      tables: {staff_load: [{staff_id: null, visits: 2, emergency: 0, records_confirmed: null, tasks_done: null}]}}),
    previous: report({"通知": [["カード", 3], ["中央値", null, "時間"], ["減った", 5]]}),
    current: report({}), choices: {}, favorites: [], snapshot: {generation_id: "g", generated_at: 1797000000}}, "");
  const cells = label => output.querySelectorAll("tr").find(row => row.querySelector("th")?.textContent.startsWith(label))
    .querySelectorAll("td").map(cell => cell.textContent);
  assert.deepEqual(cells("カード"), ["取得できない", "3", "計算できない"]);
  assert.deepEqual(cells("中央値"), ["対象なし", "対象なし", "計算できない"]);
  assert.deepEqual(cells("減った"), ["2", "5", "−3"]);
  assert.deepEqual(cells("担当未定"), ["2", "0", "対象なし", "対象なし"]);
  assert.doesNotMatch(text(output), /—/);
  {
    const files = [], saved = {Blob: sandbox.Blob, downloadBlob: sandbox.downloadBlob};
    sandbox.Blob = class {constructor(parts) {this.parts = parts;}};
    sandbox.downloadBlob = blob => files.push(blob.parts.join(""));
    try {output.querySelectorAll("button").find(node => node.textContent === "集計CSV").onclick();}
    finally {Object.assign(sandbox, saved);}
    const rows = files[0].replace(/^\uFEFF/, "").split("\r\n");
    const row = label => rows.find(line => line.includes(`"${label}"`));
    assert.match(row("カード"), /"件","取得できない","3","計算できない"$/);
    assert.match(row("中央値"), /"時間","対象なし","対象なし","計算できない"$/);
    assert.match(row("減った"), /"件","2","5","'-3"$/, "a number stays a number");
  }
  // Choosing a section only selects it; the move button moves the focus.
  const lookup = output.querySelector(".stats-lookup");
  const pick = lookup.querySelector("select"), go = lookup.querySelector("button");
  document.activeElement = pick; pick.value = "0"; pick.onchange?.();
  assert.equal(document.activeElement, pick, "selecting keeps the focus on the list");
  assert.equal(go.textContent, "移動");
  go.onclick();
  assert.equal(document.activeElement.textContent, "通知");
  // Office figures open the list behind them; an unread figure stays plain text.
  const opened = [], saved = {setScreen: sandbox.setScreen, openPatient: sandbox.openPatient, openTaskView: sandbox.openTaskView};
  const officeState = run("hc");
  const previousSection = {mode: officeState.mode, officeSection: officeState.officeSection, officeWide: officeState.officeWide};
  Object.assign(officeState, {mode: "office", officeSection: "stats", officeWide: true});
  sandbox.setScreen = (key, options) => opened.push([key, options || null]);
  sandbox.openPatient = id => opened.push(["patient", id]);
  sandbox.openTaskView = view => opened.push(["tasks", view]);
  try {
    const cards = run("el")("div", null, "", ...run("overviewCards")({
      patients: {no_next: 2, no_team: 1, no_next_patients: [{patient_id: 8, name: "合成 予定なし"}, {patient_id: 9, name: "合成 予定なし二"}],
                 no_team_patients: [{patient_id: 10, name: "合成 担当なし"}],
                 stale: [{patient_id: 7, name: "合成 患者", days_since: 15, has_planned: false}]},
      notices: {open: 4}, collaboration: {tasks: {overdue: 3}},
      staff_load: {items: [{staff_id: 1, name: "合成 薬剤師", week_count: 45, week_target: 40}],
                   over_weekly_guide: [{staff_id: 1, name: "合成 薬剤師", week_count: 41}]}}));
    const button = label => cards.querySelectorAll("button").find(node => (node["aria-label"] || node.textContent).startsWith(label));
    const counted = /「今日」の「連絡が未確定の訪問」に出る分も含みます/, meta = run("hc").meta, enabled = run("hc").enabled;
    try {
      const shown = (purposes, open) => {
        Object.assign(run("hc"), {enabled: true, meta: {...meta, contact_purposes: purposes}});
        return counted.test(content(run("el")("div", null, "", ...run("overviewCards")({notices: {open}}))));
      };
      assert.deepEqual([shown({}, 4), shown({}, 0), shown(undefined, 4)], [true, false, false]);
    } finally {Object.assign(run("hc"), {meta, enabled});}
    // A patient count opens the list of the same patients, each opening that patient's page.
    const listOf = summary => cards.querySelectorAll("details").find(node => node.querySelector("summary").textContent === summary);
    button("次の訪問予定がない患者の一覧").onclick();
    assert.equal(listOf("次の訪問予定がない患者の一覧").open, true);
    assert.equal(document.activeElement, listOf("次の訪問予定がない患者の一覧").querySelector("summary"));
    button("担当職員がいない患者の一覧").onclick();
    assert.equal(listOf("担当職員がいない患者の一覧").open, true);
    button("期限超過のタスク").onclick();
    button("今日の画面でお知らせ").onclick();
    button("合成 予定なし二").onclick();
    button("合成 担当なし").onclick();
    button("合成 患者").onclick();
    assert.deepEqual(JSON.parse(JSON.stringify(opened)), [["tasks", "overdue"], ["today", {focusNotices: true}], ["patient", 9], ["patient", 10], ["patient", 7]]);
    const quiet = run("el")("div", null, "", ...run("overviewCards")({notices: {open: null}, patients: {no_next: 0, no_team: null}}));
    assert.equal(quiet.querySelectorAll("button").filter(node => node["aria-label"]).length, 0, "an unread or zero count is not a link");
    const load = text(cards);
    assert.match(load, /45件\n目安超/);
    assert.doesNotMatch(load, /週40件超/);
    assert.match(load, /今週（月〜日）/);
    assert.match(load, /過ぎた日の予定も含みます/);
    assert.doesNotMatch(load, /これからの予定/);
    assert.match(load, /週40件の確認対象は未取得です/);
    assert.match(load, /週40件を超えた職員　合成 薬剤師（職員ID 1）41件/);
    const model = run("hc"), original = model.meta;
    try {
      model.meta = {visit_kinds: {"synthetic.visit": "合成の定期訪問"}, visit_kind_labels: {"synthetic.off": "無効な職種の訪問"}};
      const description = kinds => text(run("staffOverview")({items: [], weekly_guide_kinds: kinds, over_weekly_guide: []}, "2027-01-03"));
      assert.match(description(["synthetic.off"]), /「無効な職種の訪問」/, "a module that is off keeps the names of its kinds");
      const current = description(["synthetic.visit"]);
      assert.match(current, /12\/28\(月\)〜(?:2027\/)?1\/3\(日\)/);
      assert.match(current, /週40件の確認は「合成の定期訪問」が対象です/);
      assert.doesNotMatch(current, /が対象です。\d/, "an answer without the check's own period names none");
      const guided = text(run("staffOverview")({items: [], weekly_guide_kinds: ["synthetic.visit"], over_weekly_guide: [],
        weekly_guide_periods: [["2027-01-03", "2027-01-09"]]}, "2027-01-03"));
      assert.match(guided, /12\/28\(月\)〜(?:2027\/)?1\/3\(日\)の実施と予定/);
      assert.match(guided, /が対象です。(?:2027\/)?1\/3\(日\)〜(?:2027\/)?1\/9\(土\)の実施と予定を数えます/);
      assert.match(current, /予定チェックとは数え方が異なる場合があります/);
      assert.match(description([]), /週40件の確認はすべての訪問が対象です/);
      assert.match(description(["synthetic.visit", "synthetic.unknown"]), /確認対象は未取得/);
      assert.doesNotMatch(description(["synthetic.unknown"]), /synthetic\.unknown/);
      const week = extra => text(run("staffOverview")({
        items: [{staff_id: 2, name: "合成薬剤師", week_count: 43, week_target: 40}],
        weekly_guide_kinds: ["synthetic.visit"], weekly_guide_periods: [["2027-01-03", "2027-01-09"]], ...extra,
      }, "2027-01-03").querySelector(".stats-staff-guide"));
      assert.match(week({over_weekly_guide: []}), /40件を超えた職員はいません/);
      assert.match(week({}), /確認結果は未取得/);
      for (const periods of [null, [null], [["2027-01-03", "2027-01-08"]], [["bad", "bad"]]]) {
        const missing = week({over_weekly_guide: [], weekly_guide_periods: periods});
        assert.match(missing, /確認期間は未取得/);
        assert.doesNotMatch(missing, /職員はいません|NaN/);
      }
    } finally {model.meta = original;}
  } finally {Object.assign(sandbox, saved); Object.assign(officeState, previousSection);}
  // A configuration error leads the system page; the cloud mode is said in words.
  const [head, sections] = run("systemDetails")({operation: {status: "ok", recorded_at: 100, observed_at: 160},
    config_summary: {available: true, validation_errors: 2, validation_warnings: 5, cloud_llm_budget: {mode: "dry_run", monthly_cost_limit_usd: 150}}});
  assert.equal(head.querySelector("h2").textContent, "運用構成にエラーがあります");
  assert.match(text(head), /エラーが2件[\s\S]*構成チェック/);
  const config = sections.querySelectorAll(".card").at(-1);
  assert.deepEqual(config.querySelectorAll("dt").slice(0, 2).map(node => node.textContent), ["構成チェックのエラー", "構成チェックの警告"]);
  assert.match(text(config), /送信せずに試すだけ\s*月次の費用上限\s*\$150/);
  assert.doesNotMatch(text(config), /dry_run/);
  const periodic = summary => text(run("configSummaryCard")({available: true, ...summary}, []));
  assert.match(periodic({periodic_summary: false, periodic_summary_record_only: true}), /まとめ配信（構成）\s*記録のみ/);
  assert.match(periodic({periodic_summary: true}), /まとめ配信（構成）\s*有効/);
  assert.match(periodic({periodic_summary: false}), /まとめ配信（構成）\s*無効/);
  assert.match(periodic({}), /まとめ配信（構成）\s*未確認/);
  const cloudSummary = budget => run("configSummaryCard")({available: true, cloud_llm_budget: budget}, []);
  const cloudCard = budget => text(cloudSummary(budget));
  const auto = {mode: "auto", daily_cost_limit_usd: 40, monthly_cost_limit_usd: 360,
    default_caps: ["daily_cost_limit_usd", "monthly_cost_limit_usd"]};
  const office = run("hc");
  const permissions = {enabled: office.enabled, resident: office.resident, readOnly: office.readOnly,
    localAI: office.localAI, tenantAdmin: office.tenantAdmin};
  try {
    Object.assign(office, {enabled: true, resident: true, readOnly: false, localAI: true, tenantAdmin: true});
    const active = cloudSummary(auto);
    assert.deepEqual(active.querySelectorAll("dt").slice(-3).map(node => node.textContent),
      ["クラウドLLMの設定", "日次の費用上限", "月次の費用上限"]);
    assert.deepEqual(active.querySelectorAll("dd").slice(-3).map(node => node.textContent),
      ["自動", "$40（既定）", "$360（既定）"]);
    const checkCloud = active.querySelector("button");
    assert.match(checkCloud.textContent, /LLM稼働状況/);
    sandbox.setScreen = (key, options) => opened.push([key, options.section]);
    checkCloud.onclick();
    assert.deepEqual(opened.pop(), ["office", "local-ai"]);
    assert.match(cloudCard({...auto, mode: "on", daily_cost_limit_usd: 0, monthly_cost_limit_usd: null,
      default_caps: []}), /有効\s*日次の費用上限\s*\$0\s*月次の費用上限\s*上限なし/);
    const off = cloudSummary({mode: "off", default_caps: [], daily_cost_limit_usd: null, monthly_cost_limit_usd: null});
    assert.match(text(off), /クラウドLLMの設定\s*無効/);
    assert.deepEqual(off.querySelectorAll("dd").slice(-3).map(node => node.textContent),
      ["無効", "上限なし", "上限なし"]);
    for (const budget of [undefined, {mode: "unknown"}, {mode: "off", daily_cost_limit_usd: null}]) {
      assert.match(cloudCard(budget), /クラウドLLMの設定\s*未確認/);
      assert.doesNotMatch(cloudCard(budget), /上限未設定|上限なし/);
    }
    office.tenantAdmin = false;
    assert.match(cloudCard(auto), /管理者に確認/);
    assert.doesNotMatch(cloudCard(auto), /LLM稼働状況/);
    assert.equal(cloudSummary(auto).querySelector("button"), null);
  } finally {Object.assign(office, permissions); sandbox.setScreen = saved.setScreen;}
  // Attachments: the original opens in a new tab, and one that cannot be opened here points to its MCS room.
  const entry = file => run("attachmentEntry")(file, 1);
  const linkOf = node => find(node, item => item.tagName === "a");
  const session = run("hc"), file = {attachment_id: 1, state: "downloaded", ocr: {}};
  const savedAuth = {resident: session.resident, user: session.user, readOnly: session.readOnly};
  try {
    Object.assign(session, {resident: true, user: {staff_id: 7}, readOnly: false});
    assert.equal(linkOf(entry(file)).textContent, "原本を開く（新しいタブ）");
    assert.equal(linkOf(entry(file)).href, "/api/mcs-attachment?id=1&project=1");
    const original = run("attachmentOriginalUrl");
    assert.equal(original(file, 1, 2, {room: {project_id: 1}, scope: session.scope}), null);
    assert.equal(original(file, 1, 2, {patient: 7, room: {project_id: 3}, scope: session.scope}), null);
    session.readOnly = true;
    assert.equal(linkOf(entry(file)), null);
    Object.assign(session, {resident: false, readOnly: false});
    assert.equal(linkOf(entry(file)), null);
  } finally {Object.assign(session, savedAuth);}
  for (const state of ["failed", "pending", "pruned"]) {
    const link = linkOf(entry({attachment_id: 2, state, mcs_url: "https://example.invalid/projects/medical/1", ocr: {}}));
    assert.equal(link?.textContent, "MCS で原本を確認する（新しいタブ）", state);
    assert.equal(link.href, "https://example.invalid/projects/medical/1");
  }
  assert.equal(linkOf(entry({attachment_id: 3, state: "failed", mcs_url: null, ocr: {}})), null, "a group room has no derived address");
  assert.doesNotMatch(text(entry({attachment_id: 4, state: "downloaded", ocr: {state: "unknown", reason: "config_unreadable"}})), /OCR/);
  const mcsText = text(run("mcsStatsCards")({counts: {}}));
  assert.doesNotMatch(mcsText, /構成要素|投稿者ID不明/);
  assert.match(mcsText, /通知を分けて送った部分（合計）[\s\S]*観測済み・投稿者を特定できない投稿|観測済み・投稿者を特定できない投稿[\s\S]*通知を分けて送った部分（合計）/);
  // Office settings speak Japanese: no setting key, raw choice value or internal badge reaches the staff.
  const priorApi = sandbox.api;
  sandbox.api = async kind => kind === "hc/settings" ? {settings: {"core.security.normal_mode_write_level": {module: "core",
    label: "通常起動で許す操作の範囲", type: "enum", enum: ["read_only", "nonclinical_write", "clinical_draft"], value: "read_only",
    default: "nonclinical_write", version: 1, resident_required: true, security_sensitive: true}}} : {items: [], more: false};
  try {
    await run('showOffice({section: "settings"})');
    const settingsText = text(document.getElementById("panel-view"));
    assert.match(settingsText, /この画面では変更不可/);
    assert.match(settingsText, /既定値: 非臨床の記録まで/);
    assert.doesNotMatch(settingsText, /キー:|read_only|nonclinical_write|常駐必須/);
  } finally {sandbox.api = priorApi;}
}
// An unknown outcome can hide a failed read. Snapshot both directions before the UI handles the lost reply.
function roundFixture(run, payload, digest, outcome, evidence) {
  const original = {opsPost: sandbox.opsPost, reviewAction: sandbox.reviewAction};
  const posts = [], confirmed = [];
  const confirmation = ["api/ops/round.confirm", {payload: structuredClone(payload), payload_hash: digest}];
  const receipt = ["ops/receipt", {command_id: payload.command_id, payload_hash: digest}];
  const observed = operationReads(run, route => {
    if (route === "evidence" && evidence) return evidence();
    if (route === "ops/receipt") return {receipt: {outcome: outcome()}};
    throw new Error(`unexpected ${route}`);
  });
  sandbox.opsPost = async (route, body) => {
    posts.push([route, structuredClone(body)]);
    if (route === "api/ops/round.preview") return {payload, payload_hash: digest};
    if (route !== "api/ops/round.confirm") throw new Error(`unexpected ${route}`);
    confirmed.push(body.payload);
    throw Object.assign(new Error("response lost"), {unknown: true});
  };
  return {
    ...observed, posts, confirmed, receipt, confirmation,
    restore() {observed.restore(); Object.assign(sandbox, original);}
  };
}

async function checkRoundBatches() {
  const run = code => vm.runInContext(code, sandbox);
  const group = run("roundBatch"), send = run("submitRoundBatch");
  const limits = {max_items: 100, entry_bytes: 155, budget: 16148};
  const items = Array.from({length: 104}, (_, i) => ({item_id: String(i), project_id: 23456789,
    message_id: 10000000 + i, kind: "mention", patient_name: "合成 患者"}));
  const extra = [{...items[1], kind: "urgent"}, {...items[1], project_id: 8}];
  const first = group([...extra, ...items], items[0], limits);
  const last = group(items, items.at(-1), limits);
  assert.equal(first.rows.length, 99);
  assert.equal(first.remaining, 5);
  assert.deepEqual([...first.rows, ...last.rows], items);
  assert.equal(group(items, items[0], null).rows.length, 100);
  assert.equal(group(extra, extra[0], limits).rows.length, 0);
  assert.equal(run("batchDuration(850)"), "1秒未満");
  assert.equal(run("batchDuration(61300)"), "約1分2秒");
  assert.equal(run("batchDuration(60000, false)"), "1分");
  const posts = items.slice(0, 2), project = posts[0].project_id;
  const data = posts.map(item => ({project_id: project, message_id: item.message_id, body_state: "full",
    source_hash: "a".repeat(64), body_complete: true, body_text: "合成本文 " + item.item_id, posted_at_ts: 1700000000}));
  const payload = {command_id: "synthetic", project_id: project,
    entries: posts.map(row => ({entry_command_id: "entry" + row.item_id, source_hash: "a".repeat(64), message_id: row.message_id}))};
  const digest = "a".repeat(64);
  let reads = 0, receipts = 0, valid = true, ok = false, response, elapsed = 0;
  const reviews = [];
  const preview = ["api/ops/round.preview", {project_id: 23456789, item_ids: ["0", "1"]}];
  const evidence = ["evidence", {project: 23456789, messages: "10000000,10000001"}];
  const buttonNode = run('el("button", "まとめて確認")'), output = run('el("div")');
  const frame = {status: output, current: () => valid};
  let timer = null;
  sandbox.performance = {now: () => elapsed};
  sandbox.setInterval = callback => {timer = callback; return 1;};
  sandbox.clearInterval = () => {timer = null;};
  const batch = roundFixture(run, payload, digest, () => ++receipts > 1 ? "applied" : "unknown", () => {
    reads++;
    return {project_id: project, items: response};
  });
  sandbox.reviewAction = async options => {
    const review = {};
    reviews.push(review);
    review.estimate = content(options.estimate);
    review.first = content(options.controls[0]);
    review.second = content(options.controls[1]);
    review.required = options.controls[2].querySelector("input").required;
    return ok;
  };
  try {
    for (response of [[data[0]], [...data].reverse(), [data[0], {...data[1], project_id: 12}],
                     [data[0], {...data[1], body_complete: false}], [data[0], {...data[1], body_state: "deleted"}],
                     [data[0], {...data[1], source_hash: "b".repeat(64)}]]) {
      assert.equal(await send(posts, buttonNode, frame), false);
      assert.equal(buttonNode.disabled, false);
    }
    assert.equal(reviews.length, 0);
    response = data;
    assert.equal(await send(posts, buttonNode, frame), false);
    assert.equal(reviews.length, 1);
    assert.equal(reads, 7, "one evidence read per preview");
    assert.equal(batch.confirmed.length, 0, "cancellation does not send the command");
    assert.deepEqual(batch.posts, Array(7).fill(preview));
    valid = false;
    assert.equal(await send(posts, buttonNode, frame), false);
    assert.equal(reads, 7);
    assert.deepEqual(batch.reads, Array(7).fill(evidence));
    assert.deepEqual(batch.posts, Array(8).fill(preview));
    valid = ok = true;
    let release;
    const fetch = sandbox.api;
    sandbox.api = async (route, ...args) => {
      if (route === "evidence") await new Promise(resolve => {release = resolve;});
      return fetch(route, ...args);
    };
    const pending = send(posts, buttonNode, frame);
    await tick();
    elapsed = 65000; timer();
    assert.match(content(output), /1分5秒経過/);
    release(); await tick();
    assert.equal(timer, null, "do not keep a timer after a request finishes");
    assert.equal(buttonNode.disabled, true);
    assert.equal(batch.confirmed.length, 1);
    const commands = [...Array(9).fill(preview), batch.confirmation];
    assert.deepEqual(batch.posts, commands);
    assert.deepEqual(batch.reads, [...Array(8).fill(evidence), batch.receipt]);
    await button(output, "処理結果を確認").onclick();
    assert.equal((await pending).applied, true);
    await batch.checkApplied([...Array(8).fill(evidence), batch.receipt, batch.receipt]);
    assert.equal(batch.confirmed.length, 1, "a receipt recheck cannot send a second batch");
    assert.deepEqual(batch.posts, commands);
    assert.equal(receipts, 2);
    assert.equal(reads, 8);
    assert.equal(reviews.length, 2);
    for (const review of reviews) {
      assert.match(review.estimate, /記録の反映/);
      assert.match(review.first, /合成本文 0/);
      assert.match(review.second, /合成本文 1/);
      assert.equal(review.required, true);
    }
  } finally {
    batch.restore();
    delete sandbox.setInterval; delete sandbox.clearInterval; delete sandbox.performance;
    run("delete batchTimes.roundLoad; delete batchTimes.roundReceipt");
  }
}

// The closing names contacts without a recorded reply and who follows up; a ledger it could not read is not zero.
async function checkClosingContacts() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {opsPost: sandbox.opsPost, reviewAction: sandbox.reviewAction}, staff = run("hc.staff"), scope = run("hc.scope");
  const payload = {command_id: "synthetic", close_date: "2026-11-21", input_hash: "input", project_ids: null};
  let contacts, review;
  sandbox.opsPost = async () => ({payload, payload_hash: "hash", closing: {counts: {}, input_hash: "input", uncounted_count: 0,
    ...(contacts ? {contacts} : {})}});
  sandbox.reviewAction = async shown => {review = shown; return null;};
  const shown = async value => {
    contacts = value;
    review = undefined;
    await run('submitClosing(el("button", "今日を締める"), el("span"))');
    assert.ok(review, "the closing reaches its review");
    return review.fields.find(([name]) => name === "返事の記録がない連絡")?.[1];
  };
  try {
    run('hc.scope = "all"; hc.staff = [{staff_id: 2, name: "合成 担当", active: 1}]');
    assert.equal(await shown({total: 3, by_staff: [{staff_id: 2, count: 1}, {staff_id: null, count: 1}]}),
      "3件（合成 担当 1件、担当未定 1件、ほか 1件）");
    assert.match(review.description, /返事の記録がない連絡は、締めには記録せず「今日」に残ります/);
    assert.doesNotMatch(review.description, /全体/);
    run('hc.scope = "mine"');
    await shown({total: 1, by_staff: []});
    assert.match(review.description, /「今日」に残ります（患者の範囲を「全体」にすると見られます）。/);
    assert.equal(await shown({total: null, by_staff: []}), "未取得");
    assert.doesNotMatch(review.description, /返事の記録がない連絡/, "an unread ledger does not claim that contacts remain");
    assert.equal(await shown({total: 0, by_staff: []}), "0件");
    assert.doesNotMatch(review.description, /返事の記録がない連絡/);
    assert.equal(await shown(null), undefined, "a launch without the care ledger says nothing about contacts");
  } finally {
    Object.assign(sandbox, previous);
    sandbox.savedStaff = staff; run("hc.staff = savedStaff"); delete sandbox.savedStaff;
    run("hc").scope = scope;
  }
}

async function checkTodayApprovalAndReceipt() {
  await checkRoundBatches();
  await checkClosingContacts();
  const run = code => vm.runInContext(code, sandbox);
  const payload = {command_id: "synthetic", project_id: 4, message_id: 9, state: "confirmed"};
  const digest = "b".repeat(64);
  let finish, status = "unknown", reads = 0;
  const round = roundFixture(run, payload, digest, () => {reads++; return status;});
  const preview = ["api/ops/round.preview", {project_id: 4, message_id: 9, state: "confirmed"}];
  const submit = run('el("button", "確認した")'), output = run('el("div")');
  sandbox.testAction = {kind: "round", body: {project_id: 4, message_id: 9, state: "confirmed"},
    button: submit, status: output, applied: "確認済み", failure: "失敗",
    approve: () => new Promise(resolve => {finish = resolve;})};
  try {
    const aborted = run("recordToday(testAction)");
    await tick();
    assert.equal(submit.disabled, true);
    assert.equal(round.confirmed.length, 0, "a pending review does not approve anything");
    finish(null);
    assert.equal(await aborted, false);
    assert.equal(round.confirmed.length, 0);
    assert.equal(submit.disabled, false);
    const detached = run("recordToday(testAction)");
    await tick(); submit.isConnected = false; finish(true);
    assert.equal(await detached, false, "leaving the screen dismisses its pending review");
    assert.equal(round.confirmed.length, 0);
    assert.deepEqual(round.posts, [preview, preview]);
    assert.deepEqual(round.reads, []);
    submit.isConnected = true;
    const confirmed = run("recordToday(testAction)");
    await tick(); finish(true); await tick();
    assert.equal(submit.disabled, true, "an unknown result keeps the original action locked");
    assert.equal(round.confirmed.length, 1); assert.equal(reads, 1);
    assert.equal(round.confirmed[0], payload);
    const commands = [preview, preview, preview, round.confirmation];
    assert.deepEqual(round.posts, commands);
    assert.deepEqual(round.reads, [round.receipt]);
    const check = button(output, "処理結果を確認");
    await check.onclick();
    assert.equal(submit.disabled, true); assert.equal(reads, 2);
    assert.deepEqual(round.reads, [round.receipt, round.receipt]);
    status = "applied";
    await check.onclick();
    assert.equal((await confirmed).commandId, payload.command_id);
    assert.equal(submit.textContent, "確認済み"); assert.equal(reads, 3);
    await round.checkApplied(Array(3).fill(round.receipt));
    assert.equal(round.confirmed.length, 1, "receipt reads never enqueue a second command");
    assert.deepEqual(round.posts, commands);
    const beforeMismatch = round.reads.length;
    await assert.rejects(run('runOpsCommand("round", {project_id: 5})'), /snapshot_changed/);
    assert.equal(round.reads.length, beforeMismatch, "a changed snapshot has no receipt to check");
    assert.equal(round.confirmed.length, 1);
    assert.deepEqual(round.posts, [...commands, ["api/ops/round.preview", {project_id: 5}]]);
    // A closing has no patient room. Match its durable, same-day row, including the exact input.
    const saved = {command_id: "close", close_date: "2026-11-21", input_hash: "input", version: 1};
    let items = [];
    const history = [];
    sandbox.api = async (route, query) => {
      history.push([route, structuredClone(query)]);
      if (!items) throw new Error("cannot read");
      return {items};
    };
    const read = () => run('closingReceipt({command_id: "close"}, {payload: {close_date: "2026-11-21", input_hash: "input"}})');
    assert.equal((await read()).outcome, "unknown");
    items = [{...saved, command_id: "other"}, {...saved, input_hash: "different"}, {...saved, version: 0},
      {...saved, close_date: "2026-11-20"}];
    assert.equal((await read()).outcome, "unknown");
    items.push(saved);
    assert.equal((await read()).outcome, "applied");
    items = null;
    assert.equal((await read()).outcome, "result_unavailable");
    assert.deepEqual(history, Array(4).fill(["ops/closing.history", {date: saved.close_date}]));
  } finally {
    delete sandbox.testAction;
    round.restore();
  }
}

async function checkRoundFailures() {
  const home = vm.runInContext("hc", sandbox);
  const {enabled, csrf, resident, user, navLoaded} = home;
  const {api, fetch, opsPost, queue} = sandbox;
  try {
    await exerciseRoundFailures();
  } finally {
    Object.assign(home, {enabled, csrf, resident, user, navLoaded});
    Object.assign(sandbox, {api, fetch, opsPost, queue});
  }
}

async function exerciseRoundFailures() {
  const run = code => vm.runInContext(code, sandbox), tick = async () => {for (let i = 0; i < 40; i++) await Promise.resolve();};
  run('hc.enabled = true; hc.csrf = "synthetic"; hc.resident = true; hc.user = "u"; hc.navLoaded = true');
  const mark = (index, id) => ({item_id: `i${index}`, project_id: id, message_id: 10 + index, patient_name: `合成 ${index}`, kind: "mention", reason: "合成", first_seen_at: 1});
  sandbox.queue = [mark(1, 1), mark(2, 2)];
  let refuse = false;
  sandbox.api = async (kind, params) => {
    if (kind === "ops/receipt") return {receipt: {outcome: "applied"}};
    throw new Error("no evidence");
  };
  sandbox.fetch = async (route, options) => {
    if (refuse) return reply({error: "stale"}, false, 409);
    return reply(route.endsWith(".preview") ? {payload: {...JSON.parse(options.body), command_id: "c"}, payload_hash: "h"} : {receipt: {command_id: "c", payload_hash: "h"}});
  };
  sandbox.opsPost = realOpsPost;
  const before = document.body.children.length;
  const remaining = overlay => Number(/残り (\d+) 件/.exec(content(overlay))?.[1]);
  await run('showRoundScreen(queue, {mention: "言及"}, {confirmed: "確認した", deferred: "まとめへ回す"})');
  await tick();
  const overlay = document.body.children.at(-1);
  assert.ok(document.body.children.length > before && overlay.className === "round-screen");
  assert.ok(overlay.querySelector("h2"), "the heading is there for focus");
  assert.equal(document.activeElement, overlay.querySelector("h2"), "focus moves to the item heading");
  // The post could not be read: 確認した would confirm what was not seen, so it cannot be pressed.
  assert.match(content(overlay), /投稿を読み込めませんでした/);
  assert.equal(button(overlay, "確認した").disabled, true);
  assert.ok(!button(overlay, "まとめへ回す").disabled);
  // One applied action: the item leaves the queue and 「やり直す」 becomes available.
  await button(overlay, "まとめへ回す").onclick();
  await tick();
  assert.equal(remaining(overlay), 1);
  assert.ok(!button(overlay, "やり直す").disabled);
  // A refused withdrawal keeps the entry and the queue, says why, and can be pressed again.
  refuse = true;
  await button(overlay, "やり直す").onclick();
  assert.equal(remaining(overlay), 1, "the item is not back in the queue");
  assert.match(content(overlay), /やり直せませんでした/);
  assert.ok(!button(overlay, "やり直す").disabled, "the entry is still on the stack");
  // Pressing twice while the write is pending undoes once.
  refuse = false;
  const first = button(overlay, "やり直す").onclick(), second = button(overlay, "やり直す").onclick();
  await Promise.all([first, second]); await tick();
  assert.equal(remaining(overlay), 2, "one withdrawal restores one item");
  assert.equal(button(overlay, "やり直す").disabled, true, "nothing left to undo");
  // Its own exit would load 今日 over this stub: give the page behind back the way that exit does.
  const leave = node => {run("setModal")(node, false); node.remove();};
  leave(overlay);
  // Round screen "MCSの外で対応済み" must pass frame.status as status and frame as 4th argument.
  const externalItem = {...mark(3, 3), external_target: {target_kind: "message", message_id: 13}};
  sandbox.queue = [externalItem];
  const prevSubmitExternal = sandbox.submitExternalDoneAction;
  let capturedExternal = null;
  sandbox.submitExternalDoneAction = async (item, btn, statusNode, frameObj) => {
    capturedExternal = {item, btn, statusNode, frameObj};
    return {applied: true, commandId: "ext-1"};
  };
  try {
    await run('showRoundScreen(queue, {mention: "言及"}, {confirmed: "確認した", external_done: "MCSの外で対応済み"})');
    await tick();
    const extOverlay = document.body.children.at(-1);
    const extBtn = button(extOverlay, "MCSの外で対応済み");
    assert.ok(extBtn, "external_done button is rendered on round screen");
    await extBtn.onclick();
    await tick();
    assert.ok(capturedExternal, "submitExternalDoneAction was called");
    assert.equal(capturedExternal.item.item_id, "i3");
    assert.ok(capturedExternal.frameObj && capturedExternal.statusNode === capturedExternal.frameObj.status,
      "frame.status and frame must be passed in order");
    leave(extOverlay);
    assert.equal(document.getElementById("workspace").inert, false, "the page behind is operable again");
  } finally {
    sandbox.submitExternalDoneAction = prevSubmitExternal;
  }
}

async function checkSuggestionDecisionFocus() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc");
  const {actor, enabled, scope, meta, notice} = home;
  const previous = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const name = "合成 同名", reads = [], writes = [];
  const candidate = (id, patient, patientName = name, kind = "manual") => ({
    suggestion_id: id, patient_id: patient, patient_name: patientName, status: "pending", version: 2, patient_version: 3, kind,
    payload: {op: "visit.create", body: {values: {patient_id: patient, visit_date: "2026-12-30"}}}
  });
  try {
    Object.assign(home, {enabled: true, actor: 1, scope: "all", meta: {transitions: {
      "core.suggestion": {pending: ["adopted", "rejected"]}}}, notice: null});
    sandbox.api = async (path, {before}) => {
      reads.push([path, before]);
      return {items: before == null ? [candidate(84, 101)] : [candidate(83, 102), candidate(82, 103, "合成 別名"),
        candidate(81, 101, name, "other-kind"), candidate(80, 101), candidate(79, 102)],
        next_before: before == null ? 84 : null, kinds: {manual: "訪問の追加"}, reject_reasons: {duplicate: "重複している"}};
    };
    sandbox.reviewAction = async review => {
      if (!review.collect) return true;
      review.controls[0].querySelector("select").value = "duplicate";
      return review.collect();
    };
    let finish;
    sandbox.hcPost = async (op, body) => {
      writes.push([op, body.id, body.reason]);
      if (op === "suggestion.reject") {
        document.body.focus();  // Disabling the fieldset can drop focus before the response arrives.
        return {};
      }
      if (body.id === 80) await new Promise(resolve => {finish = resolve;});
      return {result: {warnings: [{code: "over_daily_target", target: 3, count: 4}]}};
    };
    await run("showSuggestions()");
    const page = home.page.querySelector(".suggestion-page"), tools = page.querySelector(".suggestion-tools");
    const search = tools.querySelector("input"), category = tools.querySelector("select"), receipt = page.querySelector(".decision-receipt");
    const status = page.children.find(node => node.className === "hc-quiet");
    let statusText = status.textContent, statusWrites = 0;
    Object.defineProperty(status, "textContent", {configurable: true, get: () => statusText, set: value => {statusWrites++; statusText = value;}});
    search.listeners.compositionstart();
    for (const value of ["ご", "ごう", "ごうせい"]) {
      search.value = value;
      search.listeners.input({isComposing: true});
    }
    assert.equal(statusWrites, 0, "composing input never rewrites the result count");
    search.value = name;
    search.listeners.compositionend();
    search.listeners.input({isComposing: false});
    await runTimers();
    assert.equal(statusWrites, 1, "the duplicate final input redraws once");
    search.listeners.compositionstart();
    search.value = "合成 別";
    search.listeners.input({isComposing: true});
    search.value = name;
    search.listeners.compositionend();
    await runTimers();
    assert.equal(statusWrites, 1, "a cancelled conversion keeps the committed condition");
    search.listeners.compositionstart();
    search.value = "一致しない";
    search.listeners.compositionend();
    search.listeners.input({isComposing: false});
    await runTimers();
    assert.equal(statusWrites, 2, "a confirmed empty result rewrites the count once");
    assert.match(statusText, /0 \/ 1件を表示（続きあり）　読み込み済みの候補に一致するものがありません。/);
    search.value = name;
    search.listeners.input({isComposing: false});
    await runTimers();
    assert.equal(statusWrites, 3, "restoring the confirmed value rewrites the count once");
    Object.defineProperty(status, "textContent", {configurable: true, writable: true, value: statusText});
    category.value = "manual"; category.onchange();
    await button(page, "次の候補を読み込む").onclick();
    const [first, target, otherName, otherKind, next, last] = page.querySelectorAll(".suggestion-row");
    const decide = async (row, label) => {
      const action = button(row, label);
      action.focus(); action.click(); await tick();
    };
    await decide(target, "不採用の理由を選ぶ");
    assert.ok(!target.isConnected && otherName.hidden && otherKind.hidden);
    assert.equal(search.value, name); assert.equal(category.value, "manual");
    assert.equal(receipt.getAttribute("role"), "status");
    assert.match(receipt.textContent, /患者ID 102.*不採用を記録しました/);
    assert.equal(document.activeElement, next);
    assert.equal(next.tabIndex, -1);
    await decide(last, "変更内容を確認");
    assert.match(receipt.textContent, /採用して記録に反映しました。.*目安3件.*予定が4件/);
    assert.equal(document.activeElement, next, "the last visible row returns to its predecessor");
    await decide(next, "変更内容を確認");
    search.focus(); finish(); await tick();
    assert.ok(!next.isConnected);
    assert.equal(document.activeElement, search, "a late confirmation leaves the new focus alone");
    await decide(first, "変更内容を確認");
    assert.equal(document.activeElement, receipt, "only filtered-out candidates remain");
    assert.match(content(page), /0 \/ 2件を表示/);
    assert.deepEqual(reads, [["hc/suggestions", null], ["hc/suggestions", 84]]);
    assert.deepEqual(writes, [["suggestion.reject", 83, "duplicate"], ["suggestion.accept", 79, undefined],
      ["suggestion.accept", 80, undefined], ["suggestion.accept", 84, undefined]]);
  } finally {
    Object.assign(sandbox, previous);
    Object.assign(home, {actor, enabled, scope, meta, notice});
  }
}

async function checkNotificationOperationsScreen() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), {resident, csrf, user, staffAdmin, readOnly, actor, scope, scopeResolved, mode, patientView, enabled} = home;
  const tick = async () => {for (let i = 0; i < 40; i++) await Promise.resolve();};
  const prevFetch = sandbox.fetch, prevOpsPost = sandbox.opsPost;
  const prevPrompt = sandbox.prompt, prevConfirm = sandbox.confirm, prevAlert = sandbox.alert;
  const prevReviewAction = sandbox.reviewAction;
  const prevSetTimeout = sandbox.setTimeout;
  const prevApplyScope = sandbox.applyScope, prevOpenLinkedPatient = sandbox.openLinkedPatient, prevSetScreen = sandbox.setScreen;
  const prevOpenLinkedMessage = sandbox.openLinkedMessage, prevApi = sandbox.api;
  const room = run("state"), {project, openPatient, panel, observationReader, lastProject} = room;
  const {navLoaded, navCounts, editorDrafts} = home;
  try {
    run('hc.mode = "operations"; hc.enabled = true; hc.resident = true; hc.readOnly = false; hc.csrf = "op-csrf"; hc.actor = 3; hc.user = {staff_id: 3, admin: true}; hc.scope = "all"; hc.scopeResolved = null');
    const definition = run('hcScreens.definition("operations")');
    assert.equal(definition.label, "運用");
    assert.equal(definition.listKind, "none");
    assert.equal(Boolean(run('hcScreens.items.operations.available()')), true);
    run('hc.readOnly = true');
    assert.equal(Boolean(run('hcScreens.items.operations.available()')), false, "read-only stays excluded from operations");
    run('hc.readOnly = false; hc.user = null');
    assert.equal(Boolean(run('hcScreens.items.operations.available()')), false);
    assert.equal(run('hcScreens.definition("operations")'), null);
    run('hc.user = {staff_id: 3, admin: true}');
    const row = run(`operationHoldRow({event_id: 12, kind: "run_failed", created_at: 1793491200,
      updated_at: 1793491260, attempts: 2, retirable: true}, () => {})`);
    const text = content(row);
    assert.match(text, /収集処理の失敗/);
    assert.match(text, /送信結果不明/);
    assert.match(text, /通知 12/);
    assert.match(text, /試行 2回/);
    assert.match(text, /実際に届いたかどうかは断定せず/);
    assert.doesNotMatch(text, /synthetic_crash/);
    assert.ok(button(row, "確認して取り下げる"));
    const unavailable = run(`operationHoldRow({event_id: 13, kind: "run_failed", created_at: 1793491200,
      updated_at: 1793491260, attempts: 1, retirable: false}, () => {})`);
    assert.equal(button(unavailable, "確認して取り下げる"), null);
    assert.match(content(unavailable), /取り下げ不可/);

    // operationsGet uses workspaceFetch (sends X-MCS-CSRF in resident mode) and showOperations renders holds for admins.
    const fetched = [];
    let failRequests = false, returnMissing = false, waitRequests = null;
    run("hc.staffAdmin = true");
    sandbox.fetch = async (route, options = {}) => {
      fetched.push({route, headers: options.headers || {}});
      if (route.startsWith("api/ops/requests-all")) {
        if (waitRequests) await waitRequests;
        if (failRequests) return reply({error: "result_unavailable"}, false, 503);
        const qs = new URLSearchParams(route.split("?")[1] || "");
        const items = returnMissing ? [] : [
          {request_id: 501, project_id: 101, patient_name: "合成 範囲内", source_message_id: 901,
            title: "合成の依頼1", assignee: "合成 担当A", due_date: "2026-12-31", status: "open",
            updated_at: 1793491200, source_state: "ok"},
          {request_id: 502, project_id: 202, patient_name: "合成 範囲外", source_message_id: 902,
            title: "合成の依頼2", assignee: "合成 担当A", due_date: "2027-01-02", status: "open",
            updated_at: 1793491260, source_state: "ok"},
        ];
        return reply({items, truncated: !qs.get("assignee") && !qs.get("mine")});
      }
      return reply({items: [{event_id: 12, kind: "run_failed", created_at: 1793491200,
        updated_at: 1793491260, attempts: 2, retirable: true}], more: false});
    };
    await run("showOperations()");
    assert.equal(fetched.length, 1);
    assert.equal(fetched[0].route, "api/ops/notification-holds");
    assert.equal(fetched[0].headers["X-MCS-CSRF"], "op-csrf", "operationsGet must pass X-MCS-CSRF via workspaceFetch");
    const adminTabs = run("hc.page").querySelectorAll("button").filter(node => node.getAttribute("role") === "tab");
    assert.equal(adminTabs.find(node => node.getAttribute("aria-selected") === "true").textContent, "システム通知の保留");

    // Non-administrator lands directly on MCS依頼: 0 notification-holds reads, 1 requests-all read, 0 extra on tab reselect.
    fetched.length = 0;
    run('hc.staffAdmin = false; hc.user = {staff_id: 4, admin: false}; hc.actor = 4; hc.scope = "mine"; hc.scopeResolved = {patients: [1], projects: [101]}');
    await run("showOperations()");
    await tick();
    assert.equal(fetched.filter(entry => entry.route.includes("notification-holds")).length, 0,
      "a non-administrator does not read operational holds");
    assert.equal(fetched.filter(entry => entry.route.startsWith("api/ops/requests-all")).length, 1,
      "a non-administrator loads MCS requests once on open");
    assert.equal(fetched[0].route, "api/ops/requests-all?status=active&limit=100");
    assert.match(content(run("hc.page")), /システム通知の保留は管理者のみ確認できます/);
    const nonAdminTabs = run("hc.page").querySelectorAll("button").filter(node => node.getAttribute("role") === "tab");
    assert.equal(nonAdminTabs.find(node => node.getAttribute("aria-selected") === "true").textContent, "MCS依頼");
    nonAdminTabs.find(node => node.textContent === "システム通知の保留").onclick();
    nonAdminTabs.find(node => node.textContent === "MCS依頼").onclick();
    await tick();
    assert.equal(fetched.length, 1, "reselecting the MCS依頼 tab must not fetch a second time");

    // Failed initial requests read can be retried cleanly.
    fetched.length = 0; failRequests = true;
    await run("showOperations()");
    await tick();
    assert.match(content(run("hc.page")), /依頼の一覧を読み込めませんでした/);
    failRequests = false;
    await button(run("hc.page"), "もう一度読み込む").onclick();
    await tick();
    assert.equal(fetched.length, 2);
    assert.match(content(run("hc.page")), /100件を超えたため一部だけ表示しています/);

    // Toggling 自分宛てのみ ON -> OFF keeps typed assignee within the same staff/screen, never sends assignee while ON,
    // and distinguishes unsubmitted filter edits from the currently displayed list.
    const reqForm = run("hc.page").querySelector(".ops-requests-filter");
    const mineBox = find(reqForm, node => node.tagName === "input" && node.type === "checkbox");
    const assigneeInput = find(reqForm, node => node.tagName === "input" && node.type !== "checkbox");
    const filterNote = run("hc.page").querySelector(".ops-filter-state");
    assert.match(filterNote.textContent, /表示中の条件: 未完了/);
    assigneeInput.value = "合成 担当A";
    assigneeInput.oninput();
    assert.match(filterNote.textContent, /条件を変更しています/);
    mineBox.checked = true;
    mineBox.onchange();
    assert.equal(mineBox.checked, true);
    assert.equal(assigneeInput.disabled, true);
    assert.equal(assigneeInput.value, "");
    fetched.length = 0;
    await reqForm.onsubmit({preventDefault() {}});
    await tick();
    assert.equal(fetched[0].route, "api/ops/requests-all?status=active&mine=1&limit=100");
    assert.match(filterNote.textContent, /表示中の条件:.*自分宛てのみ/);
    mineBox.checked = false;
    mineBox.onchange();
    assert.equal(assigneeInput.disabled, false);
    assert.equal(assigneeInput.value, "合成 担当A", "turning 自分宛てのみ off restores the typed assignee");
    assert.match(filterNote.textContent, /条件を変更しています/);
    fetched.length = 0;
    await reqForm.onsubmit({preventDefault() {}});
    await tick();
    assert.equal(fetched[0].route, "api/ops/requests-all?status=active&assignee=%E5%90%88%E6%88%90+%E6%8B%85%E5%BD%93A&limit=100");
    assert.doesNotMatch(content(run("hc.page")), /100件を超えたため/);

    // Out-of-scope row switches to 全体, mounts return banner even when openMcs clears hc.page to null,
    // and returning restores the original scope, filter, and target request row.
    const scopeEvents = [];
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/scope");
      return {scope: params.scope, patients: [1], projects: [101]};
    };
    sandbox.applyScope = async (next, options) => {
      const applied = await prevApplyScope(next, options);
      if (applied) scopeEvents.push(next);
      return applied;
    };
    // The in-room editor mounts a page without starting a new screen turn. Exercise both real leave paths.
    const cancelReturn = async restore => {
      const navigate = sandbox.setScreen, before = home.scope;
      let reviews = 0;
      home.editorDrafts = false;
      sandbox.setScreen = prevSetScreen;
      sandbox.reviewAction = async () => {reviews++; return false;};
      run('requestFormPanel({mode: "edit", project: state.project, item: {title: "合成の依頼", status: "open"}})');
      const form = home.page.querySelector(".request-form"), title = form.querySelector("textarea");
      try {
        title.value = "合成の編集中の依頼";
        form.dispatchEvent(new sandbox.Event("input"));
        assert.equal(run("hasEditors(hc.page)"), true);
        await restore.onclick();
        assert.equal(reviews, 1);
        assert.equal(home.scope, before);
        assert.equal(home.mode, "patients");
        assert.equal(title.value, "合成の編集中の依頼");
        assert.equal(run("hasEditors(hc.page)"), true);
        assert.ok(restore.closest(".ops-scope-return")?.isConnected && !restore.disabled,
          "cancelling the leave review keeps the return available");
      } finally {
        sandbox.trackEditor(form, false);
        sandbox.setScreen = navigate;
        sandbox.reviewAction = prevReviewAction;
        home.editorDrafts = editorDrafts;
      }
    };
    const opened = [];
    let waitRoom = null;
    sandbox.openLinkedPatient = async project => {
      opened.push([project]);
      run('hcScreen(); hc.mode = "patients"; hc.patientView = "mcs"; hc.page = null');
      Object.assign(room, {project, openPatient: null});
      if (waitRoom) await waitRoom;
    };
    sandbox.openLinkedMessage = async (project, message) => {
      await sandbox.openLinkedPatient(project);
      opened.at(-1).push(message);
    };
    sandbox.setScreen = (key, opts) => {
      assert.equal(key, "operations");
      home.mode = key;
      return run("showOperations")(opts);
    };
    const outRow = run("hc.page").querySelectorAll(".request-row").find(node => node.dataset.requestId === "502");
    await button(outRow, "全体に切り替えて開く").onclick();
    await tick();
    assert.deepEqual(scopeEvents, ["all"]);
    assert.equal(run("hc.page"), null);
    const viewContent = document.getElementById("view-content");
    const returnBanner = viewContent.querySelector(".ops-scope-return");
    assert.ok(returnBanner, "return banner mounts on #view-content when MCS view has hc.page === null");
    assert.match(content(returnBanner), /範囲を「全体」に切り替えて開きました/);

    await cancelReturn(button(returnBanner, "範囲を元に戻す"));
    // On the states panel the real scope installation retires the observation reader and clears state.project.
    run('hc.page = null; state.panel = "states"; state.observationReader = patientReadGuard(state.project)');
    // Returning restores original scope, MCS依頼 tab, assignee filter, and highlights/focuses request 502.
    fetched.length = 0;
    await button(returnBanner, "範囲を元に戻す").onclick();
    await tick();
    assert.equal(room.project, null, "the old scope removed the out-of-scope room");
    assert.deepEqual(scopeEvents, ["all", "mine"]);
    assert.equal(viewContent.querySelector(".ops-scope-return"), null);
    assert.equal(fetched[0].route, "api/ops/requests-all?status=active&assignee=%E5%90%88%E6%88%90+%E6%8B%85%E5%BD%93A&limit=100");
    assert.equal(document.activeElement?.dataset?.requestId, "502");
    assert.ok(document.activeElement.classList.contains("register-search-hit"));
    assert.match(content(document.activeElement), /元の依頼/);

    // Both in-scope entries keep the applied conditions and row, without touching scope.
    const form = home.page.querySelector(".ops-requests-filter");
    const status = form.querySelector("select");
    status.value = "open";
    status.onchange();
    form.onsubmit({preventDefault() {}});
    await tick();
    const filteredRoute = "api/ops/requests-all?status=open&assignee=%E5%90%88%E6%88%90+%E6%8B%85%E5%BD%93A&limit=100";
    assert.equal(fetched.at(-1).route, filteredRoute);
    for (const [label, target] of [["合成 範囲内", [101]], ["起点の投稿を開く", [101, 901]]]) {
      const inRow = home.page.querySelectorAll(".request-row").find(node => node.dataset.requestId === "501");
      const typed = find(home.page.querySelector(".ops-requests-filter"), node => node.tagName === "input" && node.type !== "checkbox");
      typed.value = "合成 未適用";
      typed.oninput();
      await button(inRow, label).onclick();
      assert.deepEqual(opened.at(-1), target);
      const back = document.getElementById("heading-actions").querySelector(".ops-scope-return");
      assert.ok(back);
      assert.doesNotMatch(content(back), /全体に切り替え|範囲を元に戻す/);
      fetched.length = 0;
      const restore = button(back, "MCS依頼の一覧に戻る");
      if (target.length === 1) await cancelReturn(restore);
      await restore.onclick();
      await tick();
      assert.deepEqual(fetched.map(entry => entry.route), [filteredRoute]);
      assert.equal(home.page.querySelector(".ops-requests-filter").querySelector("select").value, "open");
      assert.equal(document.activeElement.dataset.requestId, "501");
      assert.match(content(document.activeElement), /元の依頼/);
      assert.deepEqual(scopeEvents, ["all", "mine"]);
    }

    // A late room read belongs only to the initiating view, operator and room.
    const initiatingUser = home.user;
    for (const change of ["room", "turn", "staff", "today"]) {
      let release;
      waitRoom = new Promise(resolve => {release = resolve;});
      const out = home.page.querySelectorAll(".request-row").find(node => node.dataset.requestId === "502");
      const opening = button(out, "全体に切り替えて開く").onclick();
      await tick();
      assert.equal(room.project, 202);
      if (change === "room") room.project = 101;
      if (change === "turn") run("hcScreen()");
      if (change === "staff") Object.assign(home, {actor: 9, user: {staff_id: 9}});
      if (change === "today") home.mode = "today";
      release();
      await opening;
      assert.equal(viewContent.querySelector(".ops-scope-return"), null, change);
      waitRoom = null;
      Object.assign(home, {mode: "operations", actor: 4, user: initiatingUser});
      await sandbox.applyScope("mine");
      await run("showOperations()");
      await tick();
    }

    // If the target request is no longer in the list on return, show a status note instead of focusing an unrelated row.
    returnMissing = true;
    await run("showOperations")({
      opsReturn: {tab: "requests", scope: "mine", user: home.user, actor: home.actor,
        readOnly: false, enabled: true, filter: {status: "active", mine: false, assignee: "合成 担当A"},
        requestId: 502, projectId: 202},
    });
    await tick();
    assert.match(content(document.activeElement), /元の依頼は現在の条件の取得済み範囲に見つかりませんでした/);
    returnMissing = false;

    // Starting to edit filters while the return list is still loading must not lose focus when load() finishes.
    let releaseReturnLoad;
    waitRequests = new Promise(resolve => {releaseReturnLoad = resolve;});
    document.activeElement = document.body;
    const loadingReturn = run("showOperations")({
      opsReturn: {tab: "requests", scope: "mine", user: home.user, actor: home.actor,
        readOnly: false, enabled: true, filter: {status: "active", mine: false, assignee: "合成 担当A"},
        requestId: 502, projectId: 202},
    });
    await tick();
    const liveForm = run("hc.page").querySelector(".ops-requests-filter");
    const liveAssignee = find(liveForm, node => node.tagName === "input" && node.type !== "checkbox");
    liveAssignee.focus();
    liveAssignee.value = "合成 担当B";
    liveAssignee.oninput();
    releaseReturnLoad();
    waitRequests = null;
    await loadingReturn;
    await tick();
    assert.equal(document.activeElement, liveAssignee,
      "completing opsReturn load must not steal focus after the operator started editing the filter");
    assert.equal(liveAssignee.value, "合成 担当B");
    assert.match(run("hc.page").querySelector(".ops-filter-state").textContent, /条件を変更しています/);
    const markedRow = run("hc.page").querySelectorAll(".request-row").find(node => node.dataset.requestId === "502");
    assert.ok(markedRow?.classList.contains("register-search-hit"), "the returned row stays visually marked even when focus is not stolen");

    // Scrolling or interacting while loading also prevents stealing focus back to the returned row.
    waitRequests = new Promise(resolve => {releaseReturnLoad = resolve;});
    document.activeElement = document.body;
    const loadingScroll = run("showOperations")({
      opsReturn: {tab: "requests", scope: "mine", user: home.user, actor: home.actor,
        readOnly: false, enabled: true, filter: {status: "active", mine: false, assignee: "合成 担当A"},
        requestId: 502, projectId: 202},
    });
    await tick();
    for (const handler of [...(listeners.wheel || [])]) handler({type: "wheel", target: document.body});
    releaseReturnLoad();
    waitRequests = null;
    await loadingScroll;
    await tick();
    assert.equal(document.activeElement, document.body,
      "scrolling during opsReturn load must not pull focus back to the returned request row");

    // Staff switch invalidates any mounted return banner and ignores stale opsReturn from another operator.
    const previousUser = home.user;
    await run("showOperations")();
    await tick();
    const outRow2 = run("hc.page").querySelectorAll(".request-row").find(node => node.dataset.requestId === "502");
    await button(outRow2, "全体に切り替えて開く").onclick();
    await tick();
    const staleBanner = viewContent.querySelector(".ops-scope-return");
    assert.ok(staleBanner);
    run('hc.user = {staff_id: 9, admin: false}; hc.actor = 9');
    scopeEvents.length = 0;
    await button(staleBanner, "範囲を元に戻す").onclick();
    await tick();
    assert.deepEqual(scopeEvents, [], "a different operator must not trigger the previous operator's scope return");
    assert.equal(viewContent.querySelector(".ops-scope-return"), null);
    fetched.length = 0;
    await run("showOperations")({
      opsReturn: {tab: "requests", scope: "all", user: previousUser, actor: 4,
        readOnly: false, enabled: true, filter: {status: "closed", mine: false, assignee: "合成 担当A"},
        requestId: 502, projectId: 202},
    });
    await tick();
    assert.equal(fetched[0].route, "api/ops/requests-all?status=active&limit=100",
      "stale opsReturn from another staff member must not carry over filter conditions");

    run('hc.staffAdmin = true; hc.user = {staff_id: 3, admin: true}; hc.actor = 3');

    // The scope read belongs to the patient screen, even when the MCS view has no hc.page.
    const beforeReturn = {api: sandbox.api, applyScope: sandbox.applyScope, setScreen: sandbox.setScreen};
    const beforeView = {scope: home.scope, scopeResolved: home.scopeResolved, mode: home.mode, page: home.page, actor: home.actor};
    try {
      let resolveScope, returned = 0;
      Object.assign(home, {scope: "all", scopeResolved: null, mode: "patients", page: null});
      sandbox.applyScope = prevApplyScope;
      sandbox.setScreen = () => {returned++;};
      sandbox.api = route => {
        assert.equal(route, "hc/scope");
        return new Promise(resolve => {resolveScope = resolve;});
      };
      room.project = 202;
      run("opsOfferScopeReturn")({scope: "mine", scopeName: "自分", projectId: 202, user: home.user, actor: home.actor,
        readOnly: home.readOnly, enabled: home.enabled});
      const restoring = button(viewContent, "範囲を元に戻す").onclick();
      await tick();
      home.mode = "today";
      resolveScope({scope: "mine", patients: [1], projects: [101]});
      await restoring;
      assert.equal(home.scope, "all");
      assert.equal(home.scopeResolved, null);
      assert.equal(returned, 0);
      assert.equal(viewContent.querySelector(".ops-scope-return"), null);

      // A successful scope switch still cannot navigate for a newer screen or another operator.
      for (const change of ["turn", "operator"]) {
        Object.assign(home, {mode: "patients", scope: "all", scopeResolved: null});
        room.project = 202;
        sandbox.applyScope = async (next, {current}) => {
          assert.ok(current());
          home.scope = next;
          room.project = null;
          if (change === "turn") run("hcScreen()");
          else home.actor++;
          return true;
        };
        run("opsOfferScopeReturn")({scope: "mine", scopeName: "自分", projectId: 202, user: home.user, actor: home.actor,
          readOnly: home.readOnly, enabled: home.enabled});
        await button(viewContent, "範囲を元に戻す").onclick();
        assert.equal(home.scope, "mine");
        assert.equal(returned, 0, change);
        assert.equal(viewContent.querySelector(".ops-scope-return"), null);
      }
    } finally {
      run("opsClearScopeReturn")();
      Object.assign(sandbox, beforeReturn);
      Object.assign(home, beforeView);
    }

    // retireOperationHold uses reviewAction (never prompt/alert/confirm), reuses a single status node, and guards setTimeout redraw.
    sandbox.prompt = () => {throw new Error("prompt must not be used");};
    sandbox.confirm = () => {throw new Error("confirm must not be used");};
    sandbox.alert = () => {throw new Error("alert must not be used");};
    const reviews = [];
    const scheduled = [];
    sandbox.setTimeout = fn => {scheduled.push(fn);};
    let shouldFail = true;
    sandbox.reviewAction = async opts => {
      reviews.push(opts);
      return opts.reason ? "運用確認済みのため取り下げ" : true;
    };
    sandbox.opsPost = async (route, body) => {
      if (shouldFail) throw new Error("stale_plan");
      if (route.endsWith(".preview")) return {command_id: "cmd-1", plan: {action: "retire_operational_alert", event_id: body.event_id}};
      return {receipt: {outcome: "applied"}};
    };
    let redraws = 0;
    let activeScreen = true;
    const retireRow = sandbox.operationHoldRow(
      {event_id: 12, kind: "run_failed", created_at: 1793491200, updated_at: 1793491260, attempts: 2, retirable: true},
      () => {redraws += 1;},
      () => activeScreen);
    // First attempt fails -> creates one .operation-status, but does not schedule a redraw.
    await button(retireRow, "確認して取り下げる").onclick();
    await tick();
    assert.equal(retireRow.querySelectorAll(".operation-status").length, 1);
    assert.match(content(retireRow), /状態が変わっています/);
    const scheduledAfterFailure = scheduled.length;
    assert.equal(scheduledAfterFailure, 0, "a stale plan is not redrawn automatically");
    // Second attempt succeeds -> reuses the same single .operation-status node (no proliferation)
    shouldFail = false;
    await button(retireRow, "確認して取り下げる").onclick();
    await tick();
    assert.equal(retireRow.querySelectorAll(".operation-status").length, 1, "status element must not proliferate");
    assert.match(content(retireRow), /取り下げました/);
    assert.equal(reviews.length, 3, "reason dialog + reason dialog + confirm dialog via reviewAction");
    assert.ok(reviews[0].reason && reviews[2].accept === "取り下げる");
    assert.ok(scheduled.length > scheduledAfterFailure, "a successful retire schedules the redraw");
    // Navigating away before setTimeout fires must suppress redraw.
    activeScreen = false;
    for (const fn of scheduled) fn();
    assert.equal(redraws, 0, "guarded setTimeout must not redraw after leaving the screen");
  } finally {
    run("opsClearScopeReturn()");
    sandbox.fetch = prevFetch;
    sandbox.opsPost = prevOpsPost;
    sandbox.prompt = prevPrompt;
    sandbox.confirm = prevConfirm;
    sandbox.alert = prevAlert;
    sandbox.reviewAction = prevReviewAction;
    sandbox.setTimeout = prevSetTimeout;
    sandbox.applyScope = prevApplyScope;
    sandbox.openLinkedPatient = prevOpenLinkedPatient;
    sandbox.openLinkedMessage = prevOpenLinkedMessage;
    sandbox.setScreen = prevSetScreen;
    sandbox.api = prevApi;
    Object.assign(room, {project, openPatient, panel, observationReader, lastProject});
    Object.assign(home, {resident, csrf, user, staffAdmin, readOnly, actor, scope, scopeResolved, mode, patientView, enabled,
      navLoaded, navCounts, editorDrafts});
  }
}

// Cross-patient MCS requests page through cursor pages without duplicating rows or losing the return target.
async function checkOperationsRequestPagination() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), {resident, csrf, user, staffAdmin, readOnly, actor, scope, scopeResolved, mode, patientView, enabled, page} = home;
  const room = run("state"), {project, openPatient, panel, observationReader, lastProject} = room;
  const prevFetch = sandbox.fetch, prevSetScreen = sandbox.setScreen, prevOpenLinkedPatient = sandbox.openLinkedPatient;
  const tick = async () => {for (let i = 0; i < 50; i++) await Promise.resolve();};
  const makeItems = count => Array.from({length: count}, (_, index) => {
    const id = index + 1;
    return {request_id: id, project_id: id === 101 ? 210 : 100 + (id % 5), patient_name: id === 101 ? "合成 対象101" : "合成 同名",
      source_message_id: 900 + id, title: `合成の依頼${id}`, assignee: "合成 担当", due_date: id > 100 ? null : "2027-01-05",
      status: id % 5 ? "open" : "in_progress", updated_at: 1793491200 + id, source_state: "ok"};
  });
  let waitHolds = null;
  let count = 0, items = [], failFirst = false, failC2 = false, waitC2 = null, omitTarget = false, legacy = false, staleC2Once = false,
    completeTarget = false, returnedState = "done", waitForTarget = null;
  const rebuild = () => {
    items = makeItems(count);
    if (omitTarget) items = items.map(row => row.request_id === 101 ? {...row, project_id: 999, patient_name: "合成 別患者"} : row);
    if (completeTarget) items = items.filter(row => row.request_id !== 101);
  };
  const fetched = [], opened = [];
  try {
    run('hc.mode = "operations"; hc.enabled = true; hc.resident = true; hc.readOnly = false; hc.csrf = "op-csrf"; hc.actor = 4; hc.user = {staff_id: 4, admin: false}; hc.staffAdmin = false; hc.scope = "all"; hc.scopeResolved = null');
    sandbox.fetch = async route => {
      fetched.push(route);
      if (route === "api/ops/notification-holds" && waitHolds) await waitHolds;
      if (route === "api/requests?project=210&request_id=101") {
        if (waitForTarget) await waitForTarget;
        if (returnedState === "failure") throw new Error("synthetic offline");
        return reply({items: [{request_id: 101, project_id: returnedState === "other" ? 999 : 210,
          status: returnedState === "other" ? "done" : returnedState}]});
      }
      if (!route.startsWith("api/ops/requests-all")) return reply({items: [], more: false});
      const qs = new URLSearchParams(route.split("?")[1] || "");
      const cursor = qs.get("cursor");
      if (!cursor && failFirst) throw new Error("synthetic offline");
      if (cursor === "c2" && waitC2) await waitC2;
      if (cursor === "c2" && staleC2Once) {
        staleC2Once = false;
        return reply({error: "cursor_scope_or_generation_changed"}, false, 400);
      }
      if (cursor === "c2" && failC2) return reply({error: "result_unavailable"}, false, 503);
      const pageNumber = cursor ? Number(cursor.slice(1)) : 1;
      const start = (pageNumber - 1) * 100, pageItems = items.slice(start, start + 100);
      const end = start + pageItems.length, more = end < items.length;
      return reply({items: pageItems, truncated: legacy && !cursor ? true : more,
        next_cursor: legacy ? null : more ? `c${pageNumber + 1}` : null});
    };
    sandbox.openLinkedPatient = async projectId => {
      opened.push(projectId);
      run('hcScreen(); hc.mode = "patients"; hc.patientView = "mcs"; hc.page = null');
      Object.assign(room, {project: projectId, openPatient: null});
    };
    sandbox.setScreen = (key, options) => {
      assert.equal(key, "operations");
      home.mode = key;
      return run("showOperations")(options);
    };
    const open = async options => {await run("showOperations")(options); await tick();};
    const rows = () => run("hc.page").querySelectorAll(".request-row");
    const cursors = () => fetched.map(route => new URLSearchParams(route.split("?")[1] || "").get("cursor"));

    // Exactly 100 rows need no continuation operation or read; 101 rows reach row 101 with one operation.
    count = 100; rebuild(); await open();
    assert.equal(rows().length, 100);
    assert.equal(button(run("hc.page"), "続きを表示"), null);
    assert.deepEqual(cursors(), [null]);
    count = 101; rebuild(); fetched.length = 0; await open();
    assert.equal(rows().length, 100);
    await button(run("hc.page"), "続きを表示").onclick();
    await tick();
    assert.equal(rows().length, 101);
    assert.equal(document.activeElement.dataset.requestId, "101");
    assert.match(document.activeElement.getAttribute("aria-label"), /合成の依頼101.*合成 対象101.*MCS ID 210.*依頼番号 101/);
    assert.equal(button(run("hc.page"), "続きを表示"), null);
    assert.deepEqual(cursors(), [null, "c2"]);

    // A failed segment keeps the first page, retries only that cursor, ignores a double click,
    // and does not apply or steal focus for an unsubmitted assignee edit (including IME composition input).
    count = 201; rebuild(); await open();
    let form = run("hc.page").querySelector(".ops-requests-filter");
    let typed = find(form, node => node.tagName === "input" && node.type !== "checkbox");
    fetched.length = 0;
    typed.listeners.compositionstart();
    typed.value = "合成 担当";
    typed.oninput({isComposing: true});
    form.onsubmit({preventDefault() {}});
    assert.equal(fetched.length, 0, "confirming an IME candidate does not submit the filter");
    typed.listeners.compositionend();
    form.onsubmit({preventDefault() {}});
    form.onsubmit({preventDefault() {}});
    await tick();
    assert.equal(fetched.length, 1, "repeated submits share the in-flight filter read");
    assert.ok(fetched.at(-1).includes("assignee=%E5%90%88%E6%88%90+%E6%8B%85%E5%BD%93"));
    assert.equal(rows().length, 100);
    fetched.length = 0;
    failC2 = true;
    await button(run("hc.page"), "続きを表示").onclick();
    await tick();
    assert.equal(rows().length, 100, "a failed continuation keeps the rows already read");
    assert.match(content(run("hc.page")), /続きの依頼を読み込めませんでした/);
    failC2 = false;
    fetched.length = 0;
    let release;
    waitC2 = new Promise(resolve => {release = resolve;});
    const retry = button(run("hc.page"), "もう一度読み込む");
    const retrying = retry.onclick();
    await Promise.resolve();
    retry.onclick();
    assert.equal(fetched.length, 1, "a double click does not duplicate the continuation read");
    typed.focus();
    typed.value = "合成 未適用";
    typed.oninput({isComposing: true});
    release();
    waitC2 = null;
    await retrying;
    await tick();
    assert.equal(rows().length, 200);
    assert.deepEqual(cursors(), ["c2"], "retry rereads only the failed cursor");
    assert.equal(document.activeElement, typed, "an unsubmitted filter edit keeps focus");
    assert.match(run("hc.page").querySelector(".ops-filter-state").textContent, /条件を変更しています/);
    await button(run("hc.page"), "続きを表示").onclick();
    await tick();
    assert.equal(rows().length, 201);
    assert.equal(button(run("hc.page"), "続きを表示"), null);

    // Returning from the patient restores the applied filter and all three loaded pages, then focuses the exact row.
    const targetRow = rows().find(row => row.dataset.requestId === "101" && row.dataset.projectId === "210");
    await button(targetRow, "合成 対象101").onclick();
    await tick();
    assert.deepEqual(opened, [210]);
    const back = document.getElementById("heading-actions").querySelector(".ops-scope-return");
    assert.ok(back);
    fetched.length = 0;
    staleC2Once = true;
    await button(back, "MCS依頼の一覧に戻る").onclick();
    await tick();
    assert.deepEqual(cursors(), [null, "c2", null, "c2", "c3"],
      "a changed read basis restarts once from the applied first page, then restores the three expanded pages");
    assert.equal(rows().length, 201);
    form = run("hc.page").querySelector(".ops-requests-filter");
    typed = find(form, node => node.tagName === "input" && node.type !== "checkbox");
    assert.equal(typed.value, "合成 担当");
    assert.equal(document.activeElement.dataset.requestId, "101");
    assert.equal(document.activeElement.dataset.projectId, "210");
    assert.match(content(document.activeElement), /元の依頼/);

    // 同名の患者を開いても最後の依頼を再検索せずに同じ担当・状態で復帰する。
    const last = rows().at(-1);
    assert.equal(last.dataset.requestId, "201");
    await button(last, "合成 同名").onclick();
    await tick();
    fetched.length = 0;
    await button(document.getElementById("heading-actions"), "MCS依頼の一覧に戻る").onclick();
    await tick();
    assert.deepEqual(cursors(), [null, "c2", "c3"]);
    assert.equal(document.activeElement.dataset.requestId, "201");
    assert.equal(document.activeElement.dataset.projectId, "101");
    assert.ok(fetched.every(route => {
      const query = new URLSearchParams(route.split("?")[1]);
      return query.get("status") === "active" && query.get("assignee") === "合成 担当";
    }));

    const restore = {tab: "requests", scope: "all", user: home.user, actor: home.actor,
      readOnly: false, enabled: true, filter: {status: "active", mine: false, assignee: "合成 担当"},
      requestId: 150, projectId: 100, status: "in_progress", pagesLoaded: 3, requestIndex: 149};
    // An administrator waits for holds before the requests card mounts. Respect actions during that wait.
    home.staffAdmin = true;
    home.user = {...restore.user, admin: true};
    for (const action of ["focus", "wheel", "idle"]) {
      fetched.length = 0;
      document.activeElement = document.body;
      waitHolds = new Promise(resolve => {release = resolve;});
      const returning = open({opsReturn: {...restore, user: home.user}});
      await tick();
      assert.deepEqual(fetched, ["api/ops/notification-holds"]);
      if (action === "focus") document.getElementById("refresh").focus();
      if (action === "wheel") {
        for (const listener of [...(listeners.wheel || [])]) listener({type: "wheel", target: document.body});
      }
      const active = document.activeElement;
      release();
      waitHolds = null;
      await returning;
      assert.deepEqual(cursors().slice(1), [null, "c2", "c3"]);
      assert.match(content(rows()[149]), /元の依頼/);
      assert.ok(document.activeElement === (action === "idle" ? rows()[149] : active),
        `admin return must respect ${action} during the holds read`);
    }
    home.user = restore.user;
    home.staffAdmin = false;

    // Retrying an interrupted return resumes at the failed segment and focuses the original row,
    // even if it was in the middle of the page rather than the first item appended.
    for (const first of [false, true]) {
      fetched.length = 0;
      failFirst = first;
      failC2 = !first;
      await open({opsReturn: restore});
      assert.equal(rows().length, first ? 0 : 100);
      const again = button(home.page, "もう一度読み込む");
      assert.equal(document.activeElement, again, "the retry action must be reachable when restoration stops");
      const edit = home.page.querySelector(".ops-requests-filter");
      const draft = find(edit, node => node.tagName === "input" && node.type !== "checkbox");
      draft.value = "合成 未適用";
      draft.oninput();
      failFirst = failC2 = false;
      await again.onclick();
      await tick();
      assert.deepEqual(cursors(), first ? [null, null, "c2", "c3"] : [null, "c2", "c2", "c3"]);
      assert.ok(fetched.every(route => new URLSearchParams(route.split("?")[1]).get("assignee") === "合成 担当"));
      assert.equal(draft.value, "合成 未適用");
      assert.equal(rows().length, 201);
      assert.equal(document.activeElement, rows()[149]);
      assert.match(content(document.activeElement), /元の依頼/);
      assert.match(document.activeElement.getAttribute("aria-label"), /元の依頼.*合成の依頼150.*MCS ID 100.*依頼番号 150/);
    }

    // A reader can move without changing the filter. A late continuation cannot steal focus,
    // append to a new filter, or expose the previous operator's rows after a handover.
    for (const action of ["focus", "wheel", "submit", "handover"]) {
      await open();
      waitC2 = new Promise(resolve => {release = resolve;});
      const next = button(home.page, "続きを表示");
      next.focus();
      const reading = next.onclick();
      const filters = home.page.querySelector(".ops-requests-filter");
      const select = filters.querySelector("select");
      const operator = home.actor;
      if (action === "focus") select.focus();
      if (action === "wheel") {
        document.activeElement = document.body;
        for (const listener of [...listeners.wheel]) listener({type: "wheel", target: document.body});
      }
      if (action === "submit") {
        select.value = "open";
        select.onchange();
        filters.onsubmit({preventDefault() {}});
        await tick();
      }
      if (action === "handover") home.actor++;
      release();
      waitC2 = null;
      await reading;
      home.actor = operator;
      assert.equal(rows().length, ["focus", "wheel"].includes(action) ? 200 : 100);
      if (action === "focus") assert.equal(document.activeElement, select);
      if (action === "wheel") assert.equal(document.activeElement, document.body);
    }

    // If the exact patient/request pair disappeared, the explanation stays at its original position;
    // the same request number on another patient is not focused instead.
    omitTarget = true; rebuild(); fetched.length = 0;
    await open({opsReturn: {tab: "requests", scope: "all", user: home.user, actor: home.actor,
      readOnly: false, enabled: true, filter: {status: "active", mine: false, assignee: "合成 担当"},
      requestId: 101, projectId: 210, pagesLoaded: 3, requestIndex: 100}});
    assert.deepEqual(cursors(), [null, "c2", "c3"]);
    assert.match(content(document.activeElement), /元の依頼は現在の条件の取得済み範囲に見つかりませんでした/);
    assert.equal(document.activeElement.nextElementSibling?.dataset?.projectId, "999");
    assert.equal(document.activeElement.dataset?.requestId, undefined);

    // A target completed while away is explained at its old position rather than treated as the same workable request.
    omitTarget = false; completeTarget = true; rebuild();
    const missing = {...restore, user: home.user, actor: home.actor, requestId: 101, projectId: 210,
      status: "open", requestIndex: 100};
    for (const [value, message] of [["done", /元の依頼は「完了」/], ["cancelled", /元の依頼は「取り消し」/],
      ["open", /「受け入れ待ち」.*範囲にはありません/], ["other", /取得済み範囲に見つかりません/],
      ["failure", /状態を確認できません/]]) {
      returnedState = value;
      fetched.length = 0;
      await open({opsReturn: missing});
      assert.equal(fetched.at(-1), "api/requests?project=210&request_id=101");
      assert.deepEqual(cursors(), [null, "c2", null]);
      assert.match(content(document.activeElement), message);
      assert.equal(document.activeElement.nextElementSibling.dataset.requestId, "102");
      assert.equal(document.activeElement.getAttribute("role"), "status");
    }
    returnedState = "done";
    waitForTarget = new Promise(resolve => {release = resolve;});
    await open({opsReturn: missing});
    home.actor++;
    release();
    await tick();
    assert.doesNotMatch(content(home.page), /元の依頼は「完了」/);
    home.actor--;
    waitForTarget = null;
    completeTarget = false;

    // Empty results and the old truncated API do not offer a continuation that would re-add the same first page.
    count = 0; rebuild(); await open();
    assert.match(content(run("hc.page")), /この条件の依頼はありません/);
    assert.equal(button(run("hc.page"), "続きを表示"), null);
    count = 101; legacy = true; rebuild(); await open();
    assert.equal(rows().length, 100);
    assert.equal(button(run("hc.page"), "続きを表示"), null);
    assert.match(content(run("hc.page")), /100件を超えたため一部だけ表示しています/);
    legacy = false;
  } finally {
    run("opsClearScopeReturn()");
    sandbox.fetch = prevFetch;
    sandbox.setScreen = prevSetScreen;
    sandbox.openLinkedPatient = prevOpenLinkedPatient;
    Object.assign(room, {project, openPatient, panel, observationReader, lastProject});
    Object.assign(home, {resident, csrf, user, staffAdmin, readOnly, actor, scope, scopeResolved, mode, patientView, enabled, page});
  }
}

// System announcements (#1313): generic notice kinds, effective date, correction/retraction chips,
// plain-text rendering without HTML execution, HTTPS-only source links, and release-notice compatibility.
async function checkSystemNewsNotices() {
  const prevApi = sandbox.api;
  const markup = "<img src=x onerror=alert(1)><script>alert(2)</script>";
  const items = [
    {
      key: "sysnotice:policy_change:pol-1",
      kind: "policy_change",
      label: "制度・運用",
      tone: "info",
      tag: null,
      at: 1775001600,
      title: `制度の改定案内 ${markup}`,
      summary: "適用日: 2026-04-15 確認してください。",
      body: `1段落目の本文です。\n${markup}\n\n2段落目の補足です。`,
      published_on: "2026-04-01",
      effective_on: "2026-04-15",
      expires_on: "2026-06-30",
      status: "active",
      status_note: null,
      modules: ["pharmacy"],
      source_url: "https://www.mhlw.go.jp/stf/example.html",
      source_label: "厚生労働省 通知",
      url: "https://www.mhlw.go.jp/stf/example.html",
      versions: [],
      rolled_back: false,
      manage: false,
    },
    {
      key: "sysnotice:maintenance:maint-1:corrected",
      kind: "maintenance",
      label: "メンテナンス",
      tone: "warn",
      tag: null,
      at: 1774915200,
      title: "夜間メンテナンス予定",
      summary: "【訂正】時刻を変更しました",
      body: "23時30分から10分間停止します。",
      published_on: "2026-03-31",
      effective_on: "2026-04-02",
      expires_on: null,
      status: "corrected",
      status_note: "開始時刻を23時30分に訂正",
      modules: [],
      source_url: null,
      source_label: null,
      url: null,
      versions: [],
      rolled_back: false,
      manage: false,
    },
    {
      key: "sysnotice:office_notice:off-1:retracted",
      kind: "office_notice",
      label: "事業所向け",
      tone: "",
      tag: null,
      at: 1774828800,
      title: "中止になった案内",
      summary: "【取消】予定を中止しました",
      body: "",
      published_on: "2026-03-30",
      effective_on: null,
      expires_on: null,
      status: "retracted",
      status_note: "予定を中止しました",
      modules: ["nursing"],
      source_url: "javascript:alert(1)",
      source_label: "危険なリンク",
      url: "javascript:alert(1)",
      versions: [],
      rolled_back: false,
      manage: false,
    },
    {
      key: "sysnotice:usage_guide:guide-1",
      kind: "usage_guide",
      label: "使い方の案内",
      tone: "info",
      tag: null,
      at: 1774742400,
      title: "入力手順の案内",
      summary: "手順を確認してください。",
      body: "画面から手順を確認できます。",
      published_on: "2026-03-29",
      effective_on: null,
      expires_on: null,
      status: "active",
      status_note: null,
      modules: [],
      source_url: "http://example.invalid/insecure",
      source_label: "非HTTPS",
      url: "http://example.invalid/insecure",
      versions: [],
      rolled_back: false,
      manage: false,
    },
    {
      key: "sysnotice:updated:v1.5.2:1774656000",
      kind: "updated",
      label: "更新済み",
      tone: "done",
      tag: "v1.5.2",
      at: 1774656000,
      title: "v1.5.2 に更新しました",
      summary: "変わったことを「システムのお知らせ」で確認できます。",
      url: "https://github.com/127yuta/hermes-mcs/releases/tag/v1.5.2",
      versions: [{version: "1.5.2", summary: "合成の要約。", before: "", features: "- 合成機能", fixes: "", notes: "", cut: []}],
      rolled_back: false,
      manage: false,
    },
  ];
  try {
    sandbox.api = async kind => {
      assert.equal(kind, "ops/system.news");
      return {offer: "current", checked_at: 1775001600, readable: true, items};
    };
    const box = document.createElement("section");
    const shown = await sandbox.loadSystemNews(box, () => true);
    assert.equal(shown, true);
    assert.equal(box.querySelectorAll("img").length, 0, "HTML img must not be parsed");
    assert.equal(box.querySelectorAll("script").length, 0, "HTML script must not be parsed");

    const articles = box.querySelectorAll(".news-item");
    assert.equal(articles.length, 5);

    // 1. policy_change: plain text with literal markup, effective/expires dates, safe HTTPS source link.
    const policy = articles[0];
    assert.equal(policy.getAttribute("data-kind"), "policy_change");
    assert.equal(policy.getAttribute("data-status"), "active");
    const policyText = content(policy);
    assert.ok(policyText.includes(markup), "markup renders literally as plain text");
    assert.match(policyText, /制度・運用/);
    assert.match(policyText, /適用日: 2026-04-15/);
    assert.match(policyText, /掲載終了: 2026-06-30/);
    const policyLinks = policy.querySelectorAll("a");
    assert.equal(policyLinks.length, 1);
    assert.equal(policyLinks[0].getAttribute("href"), "https://www.mhlw.go.jp/stf/example.html");
    assert.equal(policyLinks[0].getAttribute("rel"), "noopener noreferrer");
    assert.match(policyLinks[0].textContent, /出典: 厚生労働省 通知/);

    // 2. maintenance (corrected): warn kind chip + 訂正 chip + status note.
    const maint = articles[1];
    assert.equal(maint.getAttribute("data-status"), "corrected");
    assert.match(content(maint), /メンテナンス/);
    assert.match(content(maint), /訂正/);
    assert.match(content(maint), /内容を訂正しました（開始時刻を23時30分に訂正）/);
    assert.equal(maint.querySelectorAll("a").length, 0);

    // 3. office_notice (retracted): 取消 chip + note, javascript: URL rejected.
    const retracted = articles[2];
    assert.equal(retracted.getAttribute("data-status"), "retracted");
    assert.match(content(retracted), /取消/);
    assert.match(content(retracted), /このお知らせは取り消されました（予定を中止しました）/);
    assert.equal(retracted.querySelectorAll("a").length, 0, "javascript: URL must not render as a link");

    // 4. usage_guide: http:// URL rejected.
    const guide = articles[3];
    assert.match(content(guide), /使い方の案内/);
    assert.equal(guide.querySelectorAll("a").length, 0, "non-HTTPS URL must not render as a link");

    // 5. Existing release notice stays compatible.
    const release = articles[4];
    assert.equal(release.getAttribute("data-kind"), "updated");
    assert.match(content(release), /合成の要約/);
    const releaseLinks = release.querySelectorAll("a");
    assert.equal(releaseLinks.length, 1);
    assert.equal(releaseLinks[0].getAttribute("href"), "https://github.com/127yuta/hermes-mcs/releases/tag/v1.5.2");
    assert.match(releaseLinks[0].textContent, /変更履歴の全文（GitHub）/);
  } finally {
    sandbox.api = prevApi;
  }
}

module.exports = [
  direct(checkProblemDescriptions),
  direct(checkNoticeReason),
  direct(checkReviewKeyboard),
  direct(checkReviewViewport),
  direct(checkEditorDraftTransport),
  direct(checkEditorDiscardRecovery),
  direct(checkEditorDraftComposition),
  direct(checkDraftRecovery),
  direct(checkDraftDiffPreview),
  direct(checkPrescriptionDraftGuard),
  direct(checkElementAttributes),
  direct(checkMemoEditor),
  direct(checkNavBadgesAndPatientView),
  direct(checkPeriodReport),
  direct(checkAdminUx),
  direct(checkRoundFailures),
  direct(checkTodayApprovalAndReceipt),
  direct(checkDailyWorkUx),
  whenPharmacy(direct(checkSheetPrescriptionPanels)),
  direct(checkSuggestionDecisionFocus),
  direct(checkNotificationOperationsScreen),
  direct(checkOperationsRequestPagination),
  direct(checkSystemNewsNotices),
];
