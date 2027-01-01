"use strict";
// The chat screen in use: change kinds, brief, filters, arrangement, visit flow, reviewed marks and reconnects.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, listeners, document, sandbox, realApi, content, tick, chatBreakpoint, originalMobileColumns} = require("../runtime");
const {a1Day, a1Post, a1Run, a1Flush, a1Col, a1Open, a1Close, a1Saved, a2Columns, a2Hash, a2bPanel, a2bVisitApi} = require("../chat_support");
const {direct} = require("../registry");

async function checkChatPreviousWindow() {
  const saved = a1Saved();
  const snapshot = a1Run("({generation: state.generation, snapshotAt: state.snapshotAt, snapshotWarnings: state.snapshotWarnings})");
  let generation = "previous", reads = 0, release;
  const feed = () => a1Col("feed"), notice = () => feed().querySelector(".chat-previous");
  try {
    a1Run('pendingSnapshot(null); state.generation = "previous"; state.snapshotAt = Date.now()/1000 - 10800; snapshotNote()');
    await a1Open(async kind => {
      if (kind === "generation") return {generation_id: generation, generated_at: Date.now() / 1000};
      if (kind === "chats") {
        reads++;
        if (reads === 2) throw new Error("合成の取得失敗");
        if (reads === 3) await new Promise(resolve => {release = resolve;});
        return {items: [a1Post(reads)], replies: [], next_cursor: null};
      }
      return {items: [], next_cursor: null};
    });
    assert.equal(notice(), null);
    generation = "current";
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.match(content(feed()), /合成の本文 1/);
    assert.match(content(notice()), /前回取得した投稿/);
    assert.match(content(notice()), /合成の取得失敗/);
    const posts = feed().querySelector(".chat-col-posts");
    assert.ok([...feed().children].indexOf(notice()) < [...feed().children].indexOf(posts));
    assert.equal(posts.querySelector(".read-problem"), null);
    a1Run('renderChatPosts(chatColumnState.get("feed"))');
    const retry = notice().querySelector("button");
    await retry.onclick();
    await a1Flush();
    assert.equal(retry.disabled, true);
    assert.match(content(notice()), /前回取得した投稿/);
    release();
    await a1Flush();
    assert.equal(reads, 3);
    assert.equal(notice(), null);
    assert.match(content(feed()), /合成の本文 3/);
    assert.doesNotMatch(content(feed()), /合成の本文 1/);
  } finally {
    release?.();
    sandbox.__savedChatSnapshot = snapshot;
    a1Run("pendingSnapshot(null); Object.assign(state, __savedChatSnapshot); delete globalThis.__savedChatSnapshot; snapshotNote()");
    await a1Close(saved);
  }
}

async function checkPublishedChat() {
  const saved = a1Saved(), active = document.activeElement;
  const previous = a1Run("({generation: state.generation, snapshotAt: state.snapshotAt, snapshotWarnings: state.snapshotWarnings})");
  let generation = "initial", reads = 0;
  try {
    a1Run('pendingSnapshot(null); state.generation = "initial"');
    await a1Open(async kind => {
      if (kind === "generation") return {generation_id: generation, generated_at: a1Day};
      if (kind !== "chats") return {items: [], next_cursor: null};
      reads++;
      const items = [a1Post(1)];
      if (generation !== "initial") items.unshift(a1Post(2, generation === "pending" ?
        {body_complete: true, summary_state: "pending", summary_state_label: "要約 処理待ち"} :
        {body_complete: true, summary_state: "done", summary_lines: ["合成の要約"]}));
      return {items, replies: [], next_cursor: null};
    });
    const poll = async () => {await a1Run("pollSnapshotGeneration()"); await a1Flush();};
    const feed = a1Run('chatColumnState.get("feed")');
    document.activeElement = document.body;
    await poll();
    assert.equal(reads, 1, "an unchanged generation needs no post read");
    generation = "pending";
    feed.postsEl.scrollTop = 150;
    await poll();
    assert.equal(reads, 1, "reading history defers replacement");
    feed.postsEl.scrollTop = 0;
    a1Run("shell.openList(true)");
    document.activeElement = document.body;
    await poll();
    assert.equal(reads, 1, "an open patient list keeps its rows and position");
    a1Run("shell.openList(false)");
    document.activeElement = document.body;
    a1Run('pageDrafts.set("arrival-demo", true)');
    await poll();
    assert.equal(reads, 1, "a draft stays intact");
    a1Run('pageDrafts.delete("arrival-demo")');
    await poll();
    assert.equal(reads, 2, "an idle feed adopts the waiting generation");
    assert.equal(feed.items[0].message_id, 2);
    assert.match(content(feed.postsEl.querySelector(".post-preview")), /要約準備中[\s\S]*合成の本文 2/);
    for (const view of ["patient", "change", "time"]) {
      feed.feedView = view;
      a1Run('renderChatPosts(chatColumnState.get("feed"), {switched: true})');
      assert.match(content(feed.postsEl.querySelector(".post-preview")), /要約準備中[\s\S]*合成の本文 2/);
    }
    generation = "done";
    await poll();
    assert.equal(reads, 3);
    assert.equal(feed.postsEl.querySelector(".post-preview"), null);
    assert.match(content(feed.postsEl), /合成の要約/);
  } finally {
    a1Run('pageDrafts.delete("arrival-demo"); pendingSnapshot(null)');
    await a1Close(saved);
    Object.assign(a1Run("state"), previous);
    document.activeElement = active;
  }
}

// Visit changes read past their first page, or scrolled, are not read again from the start under the reader.
async function checkPublishedChatVisitChanges() {
  const saved = a1Saved(), active = document.activeElement;
  const previous = a1Run("({generation: state.generation, snapshotAt: state.snapshotAt, snapshotWarnings: state.snapshotWarnings})");
  const reads = [];
  let generation = "g-a2b";
  try {
    a1Run('pendingSnapshot(null); state.generation = "g-a2b"');
    const visits = a2bVisitApi(reads, ({project, page}) => {
      const answer = a2bPanel(project, {page, pages: 3});
      answer.snapshot.generation_id = generation;
      // The ledger's default period reads the brief, the room's own periods the panel.
      return {...answer, data: answer, mcs: {project_id: project, since: a1Day}};
    });
    await a1Open(async (kind, values) => kind === "generation" ? {generation_id: generation, generated_at: a1Day} : visits(kind, values),
      {cols: [101]});
    const cs = a1Run('chatColumnState.get("p101")'), panel = () => cs.el.querySelector(".chat-visit-panel");
    const poll = async () => {document.activeElement = document.body; await a1Run("pollSnapshotGeneration()"); await a1Flush();};
    const turn = async label => {
      cs.el.querySelector(".chat-visit-pager").querySelectorAll("button").find(node => content(node) === label).onclick();
      await a1Flush();
    };
    const pages = () => reads.map(([, values]) => values.page).join(",");
    cs.el.querySelector(".chat-visit-toggle").onclick();
    await a1Flush();
    await turn("次のページ");
    assert.equal(pages(), "0,1");
    generation = "g-next";
    await poll();
    assert.equal(pages(), "0,1", "the second page stays under the reader");
    assert.match(content(panel()), /合成の変化 101-1/);
    assert.equal(a1Run("state.generation"), "g-a2b");
    assert.equal(a1Run("pendingSnapshotGeneration?.generation_id"), "g-next", "and the update is offered");

    generation = "g-a2b";
    await turn("前のページ");
    generation = "g-next";
    panel().scrollTop = 40;
    await poll();
    assert.equal(pages(), "0,1,0", "nor is a scrolled first page read again");
    panel().scrollTop = 0;
    await poll();
    assert.equal(pages(), "0,1,0,0", "the start of the changes follows the new generation");
    assert.equal(a1Run("state.generation"), "g-next");

    await turn("次のページ");
    panel().querySelector(".chat-visit-toggle").onclick();
    generation = "g-last";
    await poll();
    assert.equal(a1Run("state.generation"), "g-last", "closed changes hold nothing back");
  } finally {
    a1Run("pendingSnapshot(null)");
    await a1Close(saved);
    Object.assign(a1Run("state"), previous);
    document.activeElement = active;
  }
}

async function checkFailedChatPollOnReturn() {
  const saved = a1Saved(), hidden = document.hidden, navigator = sandbox.navigator;
  const previous = a1Run("({generation: state.generation, resident: hc.resident})");
  let reads = 0, probes = 0, pause, recover = false;
  try {
    document.hidden = false;
    sandbox.navigator = {onLine: true};
    a1Run('pendingSnapshot(null); state.generation = "failed-first"');
    await a1Open(async kind => {
      if (kind === "generation") {
        probes++;
        await pause;
        return {generation_id: "failed-first"};
      }
      if (kind !== "chats") return {items: [], next_cursor: null};
      reads++;
      if (!recover) throw Object.assign(new Error("合成の取得失敗"), {code: reads === 1 ? "connection_failed" : "read_timeout"});
      return {items: [a1Post(7)], replies: [], next_cursor: null};
    });
    a1Run("hc.resident = true");
    const poll = async () => {await a1Run("pollSnapshotGeneration()"); await a1Flush();};
    const counts = [reads], before = probes;
    document.hidden = true;
    await poll();
    counts.push(reads);
    document.hidden = false;
    sandbox.navigator.onLine = false;
    await poll();
    counts.push(reads);
    assert.equal(probes, before);
    // The tab can go away while the generation check is still in flight.
    sandbox.navigator.onLine = true;
    let release;
    pause = new Promise(resolve => {release = resolve;});
    const pending = poll();
    await a1Flush();
    assert.equal(probes, before + 1);
    document.hidden = true;
    release();
    await pending;
    counts.push(reads);
    document.hidden = false;
    await poll();
    counts.push(reads);
    sandbox.navigator.onLine = false;
    await poll();
    counts.push(reads);
    sandbox.navigator.onLine = true;
    recover = true;
    await Promise.all([poll(), poll()]);
    counts.push(reads);
    await poll();
    counts.push(reads);
    assert.deepEqual(counts, [1, 1, 1, 1, 2, 2, 3, 3], "initial, hidden, offline, hidden during probe, visible, offline, online twice, loaded");
    assert.match(content(a1Col("feed")), /合成の本文 7/);
  } finally {
    if (hidden === undefined) delete document.hidden; else document.hidden = hidden;
    if (navigator === undefined) delete sandbox.navigator; else sandbox.navigator = navigator;
    a1Run("hc").resident = previous.resident;
    a1Run("state").generation = previous.generation;
    await a1Close(saved);
  }
}

async function checkFoldedChatReconnect() {
  const saved = a1Saved(), active = document.activeElement, reading = sandbox.readingSnapshot;
  const old = a1Run("connection.recovery");
  let reads = 0;
  try {
    await a1Open(async kind => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      reads++;
      return {items: [a1Post(reads)], replies: [], next_cursor: null};
    });
    const feed = a1Col("feed");
    feed.querySelector(".chat-feed-fold").onclick();
    assert.ok(feed.classList.contains("chat-col-collapsed"));
    sandbox.readingSnapshot = () => false;
    document.activeElement = document.body;
    a1Run("connection.recovery = {}; waitingBand()");
    await a1Run("afterReconnect(true)");
    await a1Flush();
    const band = document.getElementById("connection-band");
    assert.doesNotMatch(content(band), /今すぐ再試行|接続を待っています/);
    assert.equal(reads, 1, "a folded feed stays lazy after reconnect");
    assert.ok(a1Run("connection.recovery"), "a session response has not refreshed any posts");
    await band.querySelector("button").onclick();
    await a1Flush();
    assert.ok(!feed.classList.contains("chat-col-collapsed"));
    assert.equal(reads, 2, "the recovery action opens and reads the folded feed once");
    assert.equal(band.hidden, true);
    assert.equal(a1Run("connection.recovery"), null);
  } finally {
    sandbox.readingSnapshot = reading;
    a1Run("connection").recovery = old;
    a1Run("hideConnectionBand()");
    await a1Close(saved);
    document.activeElement = active;
  }
}

async function checkChatRefreshPatientList() {
  const saved = a1Saved(), byId = id => document.getElementById(id);
  const snapshot = a1Run("({generation: state.generation, snapshotAt: state.snapshotAt, snapshotWarnings: state.snapshotWarnings})");
  const search = byId("patient-search"), filter = byId("patient-filter");
  const initial = [search.value, filter.value];
  const row = id => ({project_id: id, patient_name: "合成 " + id, message_count: 1});
  const calls = [];
  let generation = "old", holdProbe, holdSearch;
  try {
    a1Run('pendingSnapshot(null); state.generation = "old"; state.snapshotAt = Date.now()/1000 - 9000; snapshotNote()');
    await a1Open(async (kind, params) => {
      if (kind === "generation") {
        if (holdProbe) return holdProbe;
        return {generation_id: generation, generated_at: Date.now() / 1000};
      }
      if (kind === "patients") {
        calls.push({...params});
        if (holdSearch) return holdSearch;
        if (generation === "failed") throw new Error("synthetic");
        return {items: [row(generation === "old" ? 11 : 22)], next_cursor: generation + "-cursor"};
      }
      return {items: [], replies: [], next_cursor: null};
    });
    await a1Run("refreshChatDeck()");
    assert.equal(calls.length, 1, "initial load and unchanged generation need only one list read");
    assert.equal(byId("directory-tools").querySelector(".stale-band").hidden, false);
    search.value = "合成"; filter.value = "waiting";
    let finish;
    holdSearch = new Promise(resolve => {finish = resolve;});
    const old = a1Run("previewMcsPatients()");
    holdSearch = null;
    generation = "new";
    await a1Run("refreshChatDeck()");
    assert.equal(calls.length, 3, "one list read for the new generation");
    assert.equal(calls[2].q, "合成");
    assert.equal(calls[2].filter, "waiting");
    assert.equal(calls[2].cursor, null);
    finish({items: [row(33)], next_cursor: "late"});
    await old;
    assert.equal(a1Run("state.patients[0].project_id"), 22);
    assert.equal(a1Run("state.patientPage.cursor"), "new-cursor");
    assert.equal(byId("directory-tools").querySelector(".stale-band").hidden, true);
    generation = "failed";
    await a1Run("refreshChatDeck()");
    assert.equal(a1Run("state.patients.length"), 0);
    assert.equal(a1Run("state.patientPage.cursor"), null);
    assert.equal(byId("patients").querySelector(".patient"), null);
    assert.match(content(byId("patients")), /取得できません/);
    holdProbe = new Promise(resolve => {finish = resolve;});
    a1Run("state.snapshotAt = Date.now()/1000 - 9000; snapshotNote()");
    const pending = a1Run("refreshChatDeck()");
    await a1Run('setScreen("today")');
    finish({generation_id: "later", generated_at: Date.now() / 1000});
    await pending;
    assert.equal(a1Run("state.generation"), "failed", "a late probe cannot retime the next screen");
    assert.equal(a1Run("pendingSnapshotGeneration?.generation_id"), "later");
    assert.equal(byId("panel-view").querySelector(".stale-band").hidden, false);
    assert.equal(calls.length, 4);
  } finally {
    [search.value, filter.value] = initial;
    sandbox.__savedChatSnapshot = snapshot;
    a1Run("pendingSnapshot(null); Object.assign(state, __savedChatSnapshot); delete globalThis.__savedChatSnapshot; snapshotNote()");
    await a1Close(saved);
  }
}

// Refresh differences and the visit-change panel (#1067). The pill counts by kind — new posts,
// replies, late records, posts without a known time, edits, deletions, summaries made again —
// and claims no number when the old newest post is no longer on the first page; that window
// restarts instead of keeping a hole. The visit panel names its start and rule, pages through
// the same generation, reads a chosen period through the room's panel route, and says what it
// cannot link or count.
async function checkChatChangeKinds() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const day = 1793491200;
  const post = (id, ts = day + id, extra = {}) => ({project_id: 101, message_id: id, parent_id: null, patient_name: "合成 花子",
    posted_at_ts: ts, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員",
    summary_lines: [`要約 ${id}`], summary_zones: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: [], ...extra});
  const reply = (id, ts) => ({...post(id, ts), parent_id: 1});
  const range = (hi, lo) => Array.from({length: hi - lo + 1}, (_, i) => hi - i);
  let page = null;
  const calls = [];
  sandbox.api = async (kind, values) => {
    calls.push([kind, {...values}]);
    if (kind === "chats") return typeof page === "function" ? page(values) : page;
    if (kind === "hc/sheet-brief" || kind === "panel") return sandbox.visitAnswer(kind, values);
    return {items: [], next_cursor: null};
  };
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; state.chatCols = []');
  sandbox.location.hash = "";
  try {
    // Fifty posts 100..51 and the newest reply 400; more lies beyond both. Post 96 has no summary
    // yet and post 95 no body yet: their first summary and first body are neither re-analysis nor edit.
    const early = id => id === 96 ? post(96, day + 96, {summary_lines: [], summary_state: "pending"})
      : id === 95 ? post(95, day + 95, {body_state: "missing", body_text: null}) : post(id);
    page = {items: range(100, 51).map(early), next_cursor: "c1", replies: [reply(400, day + 400)],
      replies_truncated: true, replies_next_cursor: "r1"};
    await run('setScreen("chats")');
    await flush();
    const feed = () => run('chatColumnState.get("feed")');
    const pill = () => byId("timeline").querySelector(".chat-feed").querySelector(".chat-new-pill");
    const ids = () => run('chatColumnState.get("feed").items.filter(row => !row.parent_id).map(row => row.message_id).join(",")');
    assert.equal(feed().items.length, 51);
    run('chatColumnState.get("feed").scrollTop = 500');  // the reader is down the column

    // The old newest post is on the new page: exact counts, one per kind.
    page = {items: [post(101), post(200, null), post(100), post(99, day + 99, {body_text: "合成 99 訂正"}),
      post(98, day + 98, {body_state: "deleted", body_text: null}), post(97, day + 97, {summary_lines: ["要約 97 再解析"]}),
      post(40), ...range(96, 54).map(id => post(id))], next_cursor: "c1", replies: [reply(401, day + 401), reply(400, day + 400)],
      replies_truncated: true, replies_next_cursor: "r1"};
    await run("refreshChatDeck()");
    await flush();
    assert.equal(content(pill()).trim(),
      "↑ 新しい投稿 1件・返信 1件・あとから届いた記録 1件・投稿日時が不明な記録 1件・編集 1件・削除 1件・要約の更新 1件",
      "every kind is counted apart; a re-analysis and an unknown time are never new posts");
    assert.equal(feed().cursor, "c1", "a joined window keeps paging from its end");
    // A second refresh before the pill is read counts each post once: 99 edited again stays one edit.
    page = {...page, items: page.items.map(row => row.message_id === 99 ? {...row, body_text: "合成 99 再訂正"} : row)};
    await run("refreshChatDeck()");
    await flush();
    assert.equal(content(pill()).trim(),
      "↑ 新しい投稿 1件・返信 1件・あとから届いた記録 1件・投稿日時が不明な記録 1件・編集 1件・削除 1件・要約の更新 1件",
      "a post changed twice before acknowledging counts once");
    run("chatClearDiff(chatColumnState.get('feed')); syncChatNewPill(chatColumnState.get('feed'))");

    // More than a page arrived: the old newest post is gone from the first page.
    page = {items: range(300, 251).map(id => post(id)), next_cursor: "c9", replies: [reply(401, day + 401)],
      replies_truncated: true, replies_next_cursor: "r1"};
    await run("refreshChatDeck()");
    await flush();
    assert.equal(content(pill()).trim(), "↑ 更新あり（件数は確認できません）", "no number is claimed when the old head is not found");
    assert.equal(ids(), range(300, 251).join(","), "the window restarts from the new page instead of keeping a hole");
    assert.equal(feed().cursor, "c9", "paging continues from the new page");
    // At the top the reader sees the news; the uncertain mark clears like new posts do.
    const postsEl = byId("timeline").querySelector(".chat-feed").querySelector(".chat-col-posts");
    postsEl.scrollTop = 0;
    postsEl.listeners.scroll({});
    assert.equal(pill(), null, "reaching the top acknowledges the update");

    // The newest reply page no longer holds the old newest reply: replies are unknown too.
    run('chatColumnState.get("feed").scrollTop = 500');
    page = {items: range(300, 251).map(id => post(id)), next_cursor: "c9", replies: range(460, 431).map(id => reply(id, day + id)),
      replies_truncated: true, replies_next_cursor: "r7"};
    await run("refreshChatDeck()");
    await flush();
    assert.equal(content(pill()).trim(), "↑ 更新あり（件数は確認できません）", "more replies than a page: no number either");
    assert.equal(feed().repliesCursor, "r7", "the replies continue from the new page's cursor");
    run('setScreen("patients", {view: "mcs"})');

    // The visit panel: start, rule, hold, pages of the same generation, unlinkable items.
    const panelItems = (from, count, extra = {}) => Array.from({length: count}, (_, i) =>
      ({text: `合成の変化 ${from + i}`, group: "新しい報告", message_id: from + i, ...extra}));
    sandbox.visitAnswer = (kind, values) => {
      if (kind === "panel") {
        return {snapshot: {generation_id: "g-visit"}, section: "changes",
          panel: {title: "変化", head: ["前回の訪問: 合成の見出し"], items: [{text: "合成の期間の変化", group: "新しい報告"}], notes: [], page: 0, pages: 1}};
      }
      const pageNo = Number(values.page);
      return {patient_id: 55, snapshot: {generation_id: values.page === 1 && sandbox.visitMoved ? "g-other" : "g-visit"},
        mcs: {project_id: 101, kind: "patient_room", since: day, on_hold: true},
        data: {section: "changes", snapshot: {generation_id: "g-visit"},
          panel: {title: "変化", head: [], items: pageNo ? panelItems(9, 2) : [...panelItems(1, 7), {text: "合成の出典なし", group: "編集"}],
            notes: [], page: pageNo, pages: 2}}};
    };
    sandbox.location.hash = "#screen=chats&cols=101";
    page = values => ({items: [post(1)], next_cursor: null, replies: []});
    await run("restoreScreenFromHash()");
    await flush();
    const column = () => byId("timeline").querySelector('.chat-col[data-project="101"]');
    const visit = () => column().querySelector(".chat-visit");
    visit().querySelector(".chat-visit-toggle").onclick();
    await flush();
    assert.match(content(visit()), /起点: 前回の訪問（/, "the panel names its start");
    assert.match(content(visit()), /取得側の時刻/, "and how a change is judged");
    assert.match(content(visit()), /対応付けは保留中/, "a held link says so");
    assert.match(content(visit()), /根拠の投稿を特定できない項目が1件/, "items without a post say where to look");
    assert.match(content(visit().querySelector(".chat-visit-pager")), /1 \/ 2/, "the panel pages");
    calls.length = 0;
    visit().querySelector(".chat-visit-pager").querySelectorAll("button").find(node => node.textContent === "次のページ").onclick();
    await flush();
    assert.deepEqual(calls.map(([kind, values]) => [kind, values.page]), [["hc/sheet-brief", 1]], "the next page reads the same brief");
    assert.match(content(visit()), /合成の変化 9/, "the ninth change is reachable");
    assert.match(content(visit().querySelector(".chat-visit-pager")), /2 \/ 2/);
    // A page from another generation is not mixed in.
    sandbox.visitMoved = true;
    visit().querySelector(".chat-visit-pager").querySelectorAll("button").find(node => node.textContent === "前のページ").onclick();
    await flush();
    sandbox.visitMoved = false;
    assert.doesNotMatch(content(visit()), /続きを確認できませんでした/, "page 0 of the same generation is fine");
    sandbox.visitAnswer = ((inner) => (kind, values) => {
      const answer = inner(kind, values);
      if (kind === "hc/sheet-brief" && Number(values.page) === 1) answer.snapshot.generation_id = "g-other";
      return answer;
    })(sandbox.visitAnswer);
    visit().querySelector(".chat-visit-pager").querySelectorAll("button").find(node => node.textContent === "次のページ").onclick();
    await flush();
    assert.match(content(visit()), /変化の続きを確認できませんでした/, "a page of another generation is refused");
    assert.doesNotMatch(content(visit()), /合成の変化 9/);

    // A chosen period reads the room's panel route with that start and no scope argument.
    calls.length = 0;
    const select = visit().querySelector(".chat-visit-period");
    select.value = "day";
    select.onchange();
    await flush();
    const [kind, values] = calls.at(-1);
    assert.equal(kind, "panel", "a period reads the panel route");
    assert.equal(values.section, "changes");
    assert.ok(Number.isSafeInteger(values.since) && Math.abs(values.since - (Math.floor(sandbox.Date.now() / 1000) - 86400)) < 120, "since is the period's start");
    assert.equal(values.scope, undefined, "the room route takes no scope argument");
    assert.match(content(visit()), /起点: .*（直近24時間）/, "the start names the chosen period");
    assert.doesNotMatch(content(visit()), /前回の訪問: 合成の見出し/, "the route's visit heading is not shown for a period");
    assert.match(content(visit()), /変化 1件/, "a personal room counts its changes");

    // A facility's shared room is not counted as the patient's changes.
    sandbox.visitAnswer = () => ({patient_id: 55, snapshot: {generation_id: "g-visit"},
      mcs: {project_id: 101, kind: "facility_group", since: null},
      data: {section: "changes", panel: {title: "変化", head: [], items: [{text: "合成の共有室の変化", group: "新しい報告", message_id: 3}], notes: [], page: 0, pages: 1}}});
    select.value = "visit";
    select.onchange();
    await flush();
    assert.match(content(visit()), /起点: 訪問の記録がないため直近7日/, "no visit on record says the fallback");
    assert.match(content(visit()), /件数としては数えません/, "a shared room is not counted as the patient's");
    assert.doesNotMatch(content(visit()), /変化 1件/);

    for (const [code, text] of [["patient_not_linked", /患者台帳と対応付いていないため/],
      ["patient_link_ambiguous", /複数の患者が対応付いているため、誰の訪問を基準にするか決められません/]]) {
      sandbox.visitAnswer = () => {throw Object.assign(new Error(code), {code});};
      select.value = "visit";
      select.onchange();
      await flush();
      assert.match(content(visit()), text);
      assert.match(content(visit()), /期間を選ぶと、その期間の変化を表示します/);
    }
  } finally {
    sandbox.api = saved.api;
    delete sandbox.visitAnswer; delete sandbox.visitMoved;
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// The patient grouping (#1068): one group per chart across its rooms, 「投稿4・返信3」, the
// first three brief lines with the rest one key press away (what it holds is named), every
// report of a repeated sentence kept with its time, sender and room, shared and unresolved
// rooms labelled, the loaded range always stated, and each arrangement keeping its place.
async function checkChatPatientBrief() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const day = 1793491200;
  const zone = (key, text) => ({key, label: key, total: 1, items: [{text}]});
  const post = (id, project, sender, zones = [], extra = {}) => ({project_id: project, message_id: id, parent_id: null,
    patient_name: "合成 花子", posted_at_ts: day + id * 60, body_state: "full", body_text: `合成 ${id}`, sender_name: sender,
    summary_lines: zones.length ? ["合成の要約"] : [], summary_zones: zones, confirmations: [], attachments: [], metadata_flags: [],
    patient_context: [], ...extra});
  const rows = [
    post(1, 101, "合成 職員A", [zone("action", "合成 依頼1"), zone("condition", "残薬あり")]),
    post(2, 101, "合成 職員B", [zone("action", "合成 依頼2"), zone("conditional", "合成 依頼1"),
      {...zone("condition", "残薬あり"), label: "🩺 状態（対象未確認）"}]),
    post(3, 102, "合成 職員C", [zone("action", "合成 依頼3"), zone("condition", "残薬あり")]),
    post(4, 101, "合成 職員A", [zone("action", "合成 依頼4（条件つき）"), zone("unverified", "合成 確かめる")], {urgency: {level: null, label: null, reasons: [], qc_note: "", review: "subject_unconfirmed", review_label: "要確認"}}),
    {...post(5, 101, "合成 職員B"), parent_id: 1}, {...post(6, 102, "合成 職員C"), parent_id: 1}, {...post(7, 101, "合成 職員A"), parent_id: 1},
    {...post(8, 103, "合成 職員D"), patient_name: "合成 不明"}, {...post(9, 104, "合成 職員E"), patient_name: "合成 施設"}];
  sandbox.briefRows = [{project_id: 101, project_ids: [101, 102], patient_name: "合成 花子", message_count: 7},
    {project_id: 104, patient_name: "合成 施設", is_group: true, group_name: "合成 施設", message_count: 1}];
  sandbox.api = async kind => kind === "chats"
    ? {items: rows.filter(row => !row.parent_id).reverse(), replies: rows.filter(row => row.parent_id).reverse(), next_cursor: "c1", replies_next_cursor: null}
    : {items: [], next_cursor: null};
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; state.chatCols = []');
  sandbox.location.hash = "";
  try {
    await run('setScreen("chats")');
    run("state.patients = briefRows.map(row => ({...row})); patientList()");
    await flush();
    const feedEl = () => byId("timeline").querySelector(".chat-feed");
    const posts = () => feedEl().querySelector(".chat-col-posts");
    const view = mode => feedEl().querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === mode);
    posts().scrollTop = 120;
    posts().listeners.scroll({});
    view("patient").onclick();
    assert.equal(posts().scrollTop, 0, "the grouping opens at its own top");
    assert.match(content(feedEl().querySelector(".chat-group-scope")), /読込み済みの範囲（投稿6件・返信3件）[\s\S]*続きは投稿順の表示で/,
      "the loaded range is always stated, parents and replies apart");
    const groups = feedEl().querySelectorAll(".chat-group");
    const chart = groups.find(card => content(card).includes("合成 依頼4"));
    assert.ok(chart, "the chart's two rooms are one group");
    assert.match(content(chart.querySelector(".chat-group-meta")), /投稿4・返信3/, "parents and replies are counted apart");
    assert.match(content(chart.querySelector(".chat-group-meta")), /緊急・要確認 1件/, "posts marked for review are counted");
    assert.match(content(chart), /うち3件は要約を確認できません/, "replies without a confirmed summary are counted too");
    let lines = chart.querySelectorAll(".chat-group-line");
    assert.equal(lines.length, 3, "three brief lines lead");
    const more = chart.querySelector(".chat-group-more");
    assert.equal(more.tagName, "button", "the rest is a button, reachable by keyboard");
    assert.equal(more.textContent, "ほか5件の要点を表示（依頼 1件・条件付き依頼 1件・原文で確かめる 1件）", "the hidden lines name the requests and checks they hold");
    assert.equal(more.getAttribute("aria-expanded"), "false");
    more.onclick();
    const chartNow = () => feedEl().querySelectorAll(".chat-group").find(card => content(card).includes("合成 依頼4"));
    lines = chartNow().querySelectorAll(".chat-group-line");
    assert.equal(lines.length, 8, "every brief line is reachable");
    assert.ok(lines.some(line => content(line).includes("条件付き依頼") && content(line).includes("合成 依頼1")));
    assert.equal(lines.filter(line => content(line).includes("残薬あり")).length, 2);
    assert.ok(lines.some(line => content(line).includes("状態（対象未確認）")));
    const repeated = lines.find(line => content(line).includes("残薬あり"));
    assert.match(content(repeated.querySelector(".chat-group-jump")), /MCS ID 102/, "the newest report names its time, sender and room");
    assert.match(content(repeated.querySelector(".chat-group-jump")), /合成 職員C/);
    const older = repeated.querySelectorAll(".chat-group-ref");
    assert.equal(older.length, 1, "the same sentence from another post keeps its own reference");
    assert.match(older[0].textContent, /合成 職員A · MCS ID 101/, "with its own sender and room");
    assert.equal(chartNow().querySelector(".chat-group-more").getAttribute("aria-expanded"), "true");
    // The related posts open as the seven separate posts, none merged away.
    chartNow().querySelectorAll("button").find(node => /関連投稿7件/.test(node.textContent)).onclick();
    const keys = chartNow().querySelectorAll(".post").map(card => card.dataset.message).sort();
    assert.deepEqual(keys, ["101:1", "101:2", "101:4", "101:5", "101:7", "102:3", "102:6"], "all seven posts stay reachable");
    // Shared and unresolved rooms are their own groups and say so.
    assert.match(content(feedEl().querySelectorAll(".chat-group").find(card => content(card).includes("合成 施設"))), /施設の共有部屋/);
    assert.match(content(feedEl().querySelectorAll(".chat-group").find(card => content(card).includes("合成 不明"))), /患者を確認できない部屋/);
    const timeless = run('chatPatientGroups([{project_id: 999, message_id: 99, patient_name: "合成 時刻不明", posted_at_ts: null, body_state: "full"}])');
    assert.equal(timeless[0].latest, null, "a group with no known post time has no epoch-zero latest time");
    view("change").onclick();
    const sections = posts().querySelectorAll(".chat-change-zone");
    const changes = title => sections.find(section => content(section.querySelector("h3")) === title);
    assert.match(content(changes("条件付き依頼")), /合成 依頼1/);
    assert.match(content(changes("依頼")), /合成 依頼1/);
    const conditions = changes("状態").querySelectorAll(".chat-group-line");
    assert.equal(conditions.length, 3, "room and subject certainty both distinguish reports");
    assert.equal(conditions.filter(line => content(line).includes("対象未確認")).length, 1);
    assert.equal(run('CHAT_FILTERS.find(([key]) => key === "action")[3]({summary_zones: [{key: "conditional", items: [{text: "合成"}]}]})'), true);
    view("patient").onclick();
    // Each arrangement keeps its place.
    posts().scrollTop = 40;
    posts().listeners.scroll({});
    view("time").onclick();
    assert.equal(posts().scrollTop, 120, "the time order returns to where the reader was");
    view("patient").onclick();
    assert.equal(posts().scrollTop, 40, "and the grouping to its own place");
  } finally {
    sandbox.api = saved.api;
    run('chatColumnState.get("feed").feedView = "time"');
    await run('setScreen("patients", {view: "mcs"})');
  }
}

async function checkChatFilters() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const day = 1793491200;
  const zone = (key, text) => ({key, label: key, total: 1, items: [{text}]});
  const post = (id, zones = [], extra = {}) => ({project_id: 101, message_id: id, parent_id: null, patient_name: "合成 花子",
    posted_at_ts: day + id * 60, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員", summary_state: "done",
    summary_lines: zones.length ? ["合成の要約"] : [], summary_zones: zones, confirmations: [], attachments: [], metadata_flags: [],
    patient_context: [], ...extra});
  const rows = [
    post(1, [zone("action", "合成 依頼")], {flags: {mention_self: {value: true}}, sender_own_station: true, sender_self: false}),
    post(2, [zone("medication", "合成 薬剤")], {urgency: {level: null, label: null, reasons: [], qc_note: "", review: "urgent_request", review_label: "要確認"}, flags: {mention_self: {value: false}}}),
    post(3, [], {summary_state: "pending"}),
    post(4, [], {body_state: "missing", summary_state: null}),
    post(5, [], {body_state: "deleted", summary_state: null}),
    // 6 answers every condition (none true); 8 has a summary but cannot say whom it was for.
    post(6, [], {flags: {mention_self: {value: false}}, sender_own_station: false, mention_own_station: false}),
    post(7, [zone("condition", "合成 状態")], {parent_id: 1}),
    post(8)];
  const keysOf = posts => posts.querySelectorAll(".post").map(card => card.dataset.message).sort();
  sandbox.api = async kind => kind === "chats"
    ? {items: rows.filter(row => !row.parent_id).reverse(), replies: rows.filter(row => row.parent_id), next_cursor: null, replies_next_cursor: null}
    : {items: [], next_cursor: null};
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; state.chatCols = []');
  sandbox.location.hash = "";
  try {
    await run('setScreen("chats")');
    await flush();
    const feedEl = () => byId("timeline").querySelector(".chat-feed");
    const posts = () => feedEl().querySelector(".chat-col-posts");
    const bar = () => feedEl().querySelector(".chat-filters");
    const button = key => bar().querySelectorAll(".chat-filter").find(node => node.dataset.filter === key);
    const count = key => button(key).querySelector(".chat-filter-count").textContent;
    const tally = () => bar().querySelector(".chat-filter-tally").textContent;
    const toggle = feedEl().querySelector(".chat-filter-toggle");
    assert.equal(bar().hidden, true, "the bar starts folded");
    const missing = posts().querySelectorAll(".chat-body-retry");
    assert.equal(missing.length, 1, "only an unfetched body offers the refresh check");
    assert.match(content(missing[0]), /「更新」か「更新あり」を押して、本文を取得できたか確かめてください/);
    const quick = feedEl().querySelector(".chat-quick-filters");
    assert.ok(!quick.hidden);
    const drug = quick.querySelector('[data-filter="medication"]');
    assert.equal(drug.querySelector(".chat-filter-count").textContent, "1");
    drug.onclick();
    assert.deepEqual(keysOf(posts()), ["101:2"]);
    assert.equal(drug.getAttribute("aria-pressed"), "true");
    drug.onclick();
    toggle.onclick();
    assert.ok(quick.hidden, "do not show the same filter twice");
    // The first row is the hierarchy すべて・依頼・薬剤・返信・その他; the rest waits behind その他.
    const firstRow = bar().querySelector(".chat-filter-row");
    assert.deepEqual(firstRow.querySelectorAll(".chat-filter").map(node => node.querySelector("span")?.textContent || node.textContent),
      ["すべて", "依頼", "薬剤", "返信", "その他"]);
    assert.equal(bar().querySelector(".chat-filter-more-row").hidden, true, "the other conditions start folded");
    assert.equal(button("all").getAttribute("aria-pressed"), "true");
    assert.equal(count("action"), "1", "each condition counts its loaded matches");
    assert.equal(button("action").getAttribute("aria-label"), "依頼　読込み済みの投稿1件");
    assert.equal(count("reply"), "1");
    assert.equal(tally(), "読込み済み 8件");
    assert.equal(bar().querySelector(".chat-filter-done").getAttribute("aria-describedby"), bar().querySelector(".chat-filter-tally").id);
    const before = keysOf(posts());
    posts().scrollTop = 77;
    posts().listeners.scroll({});
    // Conditions combine with OR, and a post counts once.
    button("action").onclick();
    assert.equal(posts().scrollTop, 0, "show the match and undecided counts at the top of a new result");
    button("medication").onclick();
    assert.deepEqual(keysOf(posts()), ["101:1", "101:2"], "either condition keeps a post");
    const note = posts().querySelector(".chat-filter-note");
    assert.match(content(note), /「依頼・薬剤」のいずれかに当たる投稿2件/);
    assert.equal(tally(), "いずれかに一致 2件\n判定できず 2件");
    assert.match(content(note), /判定できない投稿 2件（解析待ち 1件・本文未取得 1件）/, "undecidable posts are counted apart by reason");
    assert.match(content(note), /削除された投稿1件は絞込みの対象外/, "deleted posts are outside every condition");
    const active = feedEl().querySelector(".chat-filter-active");
    assert.equal(active.hidden, false, "the head names what is applied");
    assert.match(content(active), /絞込み: 依頼・薬剤/);
    assert.equal(button("all").getAttribute("aria-pressed"), "false");
    posts().querySelector(".chat-filter-note").querySelector(".chat-filter-undecided").onclick();
    assert.deepEqual(keysOf(posts()), ["101:1", "101:2", "101:3", "101:4"], "undecidable posts can be read on request");
    assert.equal(tally(), "いずれかに一致 2件\n判定できず 2件も表示");
    // One tap clears everything and returns to where the reader was.
    feedEl().querySelector(".chat-filter-active").querySelector(".chat-filter-clear").onclick();
    assert.deepEqual(keysOf(posts()), before, "clearing shows the whole window again");
    assert.equal(posts().scrollTop, 77, "and returns to the place before filtering");
    assert.equal(document.activeElement, button("all"), "a hidden reset does not leave the reader on the page body");
    assert.equal(feedEl().querySelector(".chat-filter-active").hidden, true);
    // Clearing in another arrangement restores both unfiltered reading positions.
    const switchView = mode => feedEl().querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === mode).onclick();
    switchView("patient");
    posts().scrollTop = 35;
    posts().listeners.scroll({});
    switchView("time");
    button("action").onclick();
    posts().scrollTop = 12;
    posts().listeners.scroll({});
    switchView("patient");
    button("all").onclick();
    assert.equal(posts().scrollTop, 35, "clearing restores the patient groups' own position");
    switchView("time");
    assert.equal(posts().scrollTop, 77, "time order returns to its unfiltered position");
    // The other conditions: three-valued, and a condition nothing loaded can decide is disabled.
    bar().querySelector(".chat-filter-more").onclick();
    assert.equal(bar().querySelector(".chat-filter-more-row").hidden, false);
    assert.equal(bar().querySelector(".chat-filter-more").getAttribute("aria-controls"), bar().querySelector(".chat-filter-more-row").id);
    assert.equal(count("mention_self"), "1", "自分宛て reads the mention flag");
    assert.equal(count("review"), "1", "要確認 reads urgency.review");
    assert.equal(count("own_station"), "1", "自事業所発 reads the sender's station");
    run('(function(){const cs = chatColumnState.get("feed"); cs.items.forEach(row => delete row.mention_own_station); syncChatFilterBar(cs);})()');
    assert.equal(button("own_station_mention").disabled, true, "no loaded post can say whether it was for the station");
    assert.equal(count("own_station_mention"), "—", "an unknown count is not a confirmed zero");
    assert.match(button("own_station_mention").getAttribute("aria-label"), /判定できる情報がありません/);
    assert.match(button("own_station_mention").title, /判定できる情報がありません/);
    run('(function(){const cs = chatColumnState.get("feed"); cs.items.find(row => row.message_id === 6).mention_own_station = false; syncChatFilterBar(cs);})()');
    assert.equal(button("own_station_mention").disabled, false, "one post that can say enables it");
    assert.equal(count("own_station_mention"), "0");
    button("medication").onclick();
    button("review").onclick();
    assert.match(tally(), /^いずれかに一致 1件\n/, "a post satisfying both conditions counts once");
    button("all").onclick();
    button("uncovered").onclick();
    assert.deepEqual(keysOf(posts()), ["101:6"], "only a post every condition answers can match none of them");
    assert.match(content(posts().querySelector(".chat-filter-note")), /判定できない投稿 3件（解析待ち 1件・本文未取得 1件・判定に必要な情報なし 1件）/,
      "a post some condition cannot decide is undecided, not uncovered");
    button("uncovered").onclick();
    button("attachment").onclick();
    assert.match(content(posts().querySelector(".chat-filter-note")), /本文未取得 1件/, "an unfetched body cannot say it has no attachment");
    button("attachment").onclick();
    button("measurements").onclick();
    assert.equal(keysOf(posts()).length, 0);
    const status = posts().querySelector(".empty");
    assert.equal(status.hidden, false);
    assert.match(status.textContent, /この範囲で一致なし/, "no match says so in words");
    toggle.onclick();
    feedEl().querySelector(".chat-filter-active").querySelector(".chat-filter-clear").onclick();
    assert.equal(document.activeElement, toggle, "return to the visible opener when clearing a folded filter");
  } finally {
    sandbox.api = saved.api;
    run('const feedCol = chatColumnState.get("feed"); if (feedCol) {feedCol.filters = new Set(); feedCol.filtersMore = false;}');
    await run('setScreen("patients", {view: "mcs"})');
  }
}

async function checkChatArrangement() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const names = {101: "合成 花子", 102: "合成 次郎", 103: "合成 三郎", 104: "合成 四郎"};
  sandbox.arrangeRows = Object.entries(names).map(([id, name]) => ({project_id: Number(id), patient_name: name, message_count: 1}));
  const asked = [];
  sandbox.api = (kind, values) => {
    if (kind === "patients") return Promise.resolve({items: sandbox.arrangeRows, next_cursor: null});
    if (kind !== "chats") return Promise.resolve({items: [], next_cursor: null});
    asked.push(values?.project ?? "feed");
    const project = values?.project ?? 101;
    return Promise.resolve({items: [{project_id: project, message_id: 1, patient_name: names[project], posted_at_ts: 1793491200,
      body_state: "full", body_text: "合成", sender_name: "合成 職員", summary_lines: [], confirmations: [], attachments: [],
      metadata_flags: [], patient_context: []}], next_cursor: null, replies: []});
  };
  // The open-patients section sits next to the list, so the list needs its parent here.
  byId("patient-browser").append(byId("patients"));
  const deck = () => byId("timeline");
  const col = key => deck().querySelector(`.chat-col[data-chat-key="${key}"]`);
  const order = () => deck().querySelectorAll(".chat-col").map(node => node.dataset.chatKey).join(",");
  const tool = (key, cls) => col(key).querySelector(`.${cls}`);
  const move = (key, dir) => col(key).querySelectorAll(".chat-col-move")[dir < 0 ? 0 : 1];
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.feedCollapsed = false; state.chatCols = []; chatSavedPosts.clear()');
  try {
    sandbox.location.hash = "#screen=chats&cols=101,102,103,104";
    await run("restoreScreenFromHash()");
    run("state.patients = arrangeRows.map(row => ({...row})); patientList()");
    await flush();
    assert.equal(order(), "feed,p101,p102,p103,p104");
    const reads = asked.length;
    // Pinning moves the column to the end of the pinned run, right after the feed.
    tool("p103", "chat-col-pin").onclick();
    assert.equal(order(), "feed,p103,p101,p102,p104", "a pinned column joins the pinned run");
    assert.equal(tool("p103", "chat-col-pin").getAttribute("aria-pressed"), "true");
    assert.equal(params().get("cols"), "103,101,102,104", "the hash follows the order");
    // A pinned column moves only inside the pinned run; the others never cut in front of it.
    assert.equal(move("p103", -1).disabled, true);
    assert.equal(move("p103", 1).disabled, true, "a lone pinned column has nowhere to go");
    assert.equal(move("p101", -1).disabled, true, "the first unpinned column cannot pass the boundary");
    run('chatMoveColumn("p104", 0)');
    assert.equal(order(), "feed,p103,p104,p101,p102", "a move stops at the boundary");
    // Buttons, keys and drag go through the same reorder.
    move("p104", 1).onclick();
    assert.equal(order(), "feed,p103,p101,p104,p102", "the button moves one place");
    let prevented = false;
    col("p104").listeners.keydown({altKey: true, key: "ArrowRight", target: tool("p104", "chat-col-title-button"), preventDefault() {prevented = true;}});
    assert.equal(order(), "feed,p103,p101,p102,p104", "Alt+→ moves one place");
    assert.ok(prevented);
    const field = new Element("input");
    field.tagName = "INPUT";
    col("p104").listeners.keydown({altKey: true, key: "ArrowLeft", target: field, preventDefault() {}});
    assert.equal(order(), "feed,p103,p101,p102,p104", "a key in a text field is left to the field");
    col("p104").querySelector(".chat-col-head").listeners.dragstart({dataTransfer: {setData() {}}});
    col("p101").listeners.drop({preventDefault() {}});
    assert.equal(order(), "feed,p103,p104,p101,p102", "a drop puts the column where the target was");
    // Releasing the pin returns the column to the start of the others.
    tool("p103", "chat-col-pin").onclick();
    assert.equal(order(), "feed,p103,p104,p101,p102");
    assert.equal(tool("p103", "chat-col-pin").getAttribute("aria-pressed"), "false");
    tool("p101", "chat-col-pin").onclick();
    assert.equal(order(), "feed,p101,p103,p104,p102");
    await flush();
    assert.equal(asked.length, reads, "arranging columns reads nothing again");

    // Maximize: one column alone, Esc closes the detail first, then restores the deck.
    col("p104").querySelector(".chat-col-posts").scrollTop = 30;
    col("p104").querySelector(".chat-col-posts").listeners.scroll({});
    deck().scrollLeft = 200;
    deck().listeners.scroll({});
    tool("p102", "chat-col-maximize").onclick();
    assert.equal(run("chatWorkspace.maximized"), "p102");
    assert.equal(col("p104").classList.contains("chat-col-hidden"), true, "the other columns are hidden");
    assert.equal(col("p102").classList.contains("chat-col-max"), true);
    assert.equal(tool("p102", "chat-col-maximize").getAttribute("aria-pressed"), "true");
    assert.equal(params().get("cols"), "101,103,104,102", "the hash holds only the column order");
    assert.equal([...params().keys()].some(name => /max|width/.test(name)), false, "no width or maximized state in the URL");
    assert.equal((sandbox.location.hash || "").includes("合成"), false, "no patient name in the URL");
    run('$("detail").classList.add("open")');
    listeners.keydown.forEach(handler => handler({key: "Escape", target: document.body}));
    assert.equal(run('$("detail").classList.contains("open")'), false, "Esc closes the detail first");
    assert.equal(run("chatWorkspace.maximized"), "p102", "and keeps the column maximized");
    listeners.keydown.forEach(handler => handler({key: "Escape", target: document.body}));
    assert.equal(run("chatWorkspace.maximized"), null, "the next Esc restores the deck");
    assert.equal(col("p104").classList.contains("chat-col-hidden"), false);
    assert.equal(deck().scrollLeft, 200, "the deck returns to where it was");
    assert.equal(col("p104").querySelector(".chat-col-posts").scrollTop, 30, "each column keeps its reading place");
    assert.equal(order(), "feed,p101,p103,p104,p102", "and the order is unchanged");
    // Choosing another patient while maximized restores first, then moves there.
    tool("p102", "chat-col-maximize").onclick();
    await run("focusChatColumn(103)");
    assert.equal(run("chatWorkspace.maximized"), null, "selecting another patient leaves the maximized view");
    assert.equal(run("chatWorkspace.activeKey"), "p103");
    assert.equal(col("p102").classList.contains("chat-col-hidden"), false);
    await flush();
    assert.equal(asked.length, reads, "maximizing and restoring read nothing again");

    // An explicit schedule destination takes precedence over the saved left edge.
    deck().scrollLeft = 0;
    deck().listeners.scroll({});
    await run('setScreen("patients", {view: "mcs"})');
    await run('setScreen("chats", {project: 102})');
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p102");
    assert.equal(col("p102").scrollOptions?.inline, "nearest", "the rightmost patient is brought into view");

    // 「開いている患者」 lists the open columns in deck order and moves to one.
    const openList = byId("chat-open-list");
    assert.ok(openList && !openList.hidden, "the list shows the open patients");
    const openRows = openList.querySelectorAll(".chat-open-row");
    assert.deepEqual(openRows.map(row => row.dataset.chatKey), ["p101", "p103", "p104", "p102"]);
    assert.match(content(openRows[0]), /固定/, "a pinned column says so");
    openRows[2].onclick();
    assert.equal(run("chatWorkspace.activeKey"), "p104", "a row moves to its column");

    // The feed folds to its heading and stops reading; closing the last column brings it back.
    feedFold().onclick();
    function feedFold() {return col("feed").querySelector(".chat-feed-fold");}
    assert.equal(col("feed").classList.contains("chat-col-collapsed"), true);
    assert.equal(feedFold().getAttribute("aria-expanded"), "false", "the fold keeps a way back");
    assert.equal(run('chatColumnShown(chatColumn("feed"))'), false, "a folded feed is not read");
    const prior = order();
    run('chatMaximize("p102")');
    await run('setScreen("chats", {showFeed: true})');
    assert.equal(run("chatWorkspace.activeKey"), "feed");
    assert.equal(run("chatWorkspace.maximized"), null);
    assert.equal(run("chatWorkspace.feedCollapsed"), false);
    assert.equal(order(), prior, "the inbox opens the feed without removing patient columns");
    feedFold().onclick();
    for (const project of [101, 103, 104]) await run(`closeChatColumn(${project})`);
    assert.equal(run("chatWorkspace.feedCollapsed"), true);
    await run("closeChatColumn(102)");
    assert.equal(run("chatWorkspace.feedCollapsed"), false, "closing the last column unfolds the feed");
    assert.equal(col("feed").classList.contains("chat-col-collapsed"), false);
    assert.equal(byId("chat-open-list").hidden, true, "no open patients, no section");
  } finally {
    sandbox.api = saved.api;
    run('$("detail").classList.remove("open"); chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.feedCollapsed = false; chatWorkspace.deckLeft = 0');
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// F3 (#1072): one pass over ten open columns — pin, move, maximize, read a detail, restore, cross to the
// phone width and back. The order, the selection, each reading place and the reads already made all hold.
async function checkChatTenColumnFlow() {
  const saved = a1Saved(), mobileColumns = sandbox.mobileColumns;
  const projects = Array.from({length: 10}, (_, at) => 101 + at), keys = ["feed", ...projects.map(project => `p${project}`)];
  const asked = [];
  const tool = (key, cls) => a1Col(key).querySelector(`.${cls}`);
  const posts = key => a1Col(key).querySelector(".chat-col-posts");
  const scroll = (key, top) => {posts(key).scrollTop = top; posts(key).listeners.scroll({});};
  const shown = () => keys.filter(key => !a1Col(key).classList.contains("chat-col-hidden"));
  const domOrder = () => document.getElementById("timeline").querySelectorAll(".chat-col").map(node => node.dataset.chatKey).join(",");
  const detailOpen = () => document.getElementById("detail").classList.contains("open");
  const escape = () => listeners.keydown.forEach(handler => handler({key: "Escape", target: document.body}));
  const settled = () => a1Run('chatWorkspace.columns.every(key => {const cs = chatColumnState.get(key); return cs.loaded && !cs.loading && !cs.queued;})');
  const arranged = "feed,p107,p103,p101,p102,p104,p105,p106,p108,p110,p109";
  const holds = when => {
    assert.equal(a2Columns(), arranged, `${when}: the order holds`);
    assert.equal(domOrder(), arranged, `${when}: the columns stand in that order`);
    assert.equal(a2Hash(), arranged.replace("feed,", "").replaceAll("p", ""), `${when}: the link keeps the order`);
    assert.equal(a1Run("chatWorkspace.activeKey"), "p110", `${when}: the selected patient stays selected`);
    assert.equal(posts("p110").scrollTop, 20, `${when}: the selected column keeps its reading place`);
  };
  sandbox.mobileColumns = originalMobileColumns;
  chatBreakpoint.matches = false;
  try {
    await a1Open(async (kind, values) => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      asked.push(values?.project ?? "feed");
      const project = values?.project ?? 101;
      return {items: [3, 2, 1].map(id => a1Post(id, {project_id: project, patient_name: `合成 ${project}`})), replies: [], next_cursor: null};
    }, {cols: projects});
    for (let round = 0; round < 10 && !settled(); round++) await a1Flush();
    assert.equal(settled(), true, "the feed and the ten columns finished reading");
    const reads = asked.length;

    tool("p107", "chat-col-pin").onclick();
    tool("p103", "chat-col-pin").onclick();
    a1Col("p110").querySelectorAll(".chat-col-move")[0].onclick();
    assert.equal(a2Columns(), arranged, "pinned columns lead in the order they were pinned, and the last column moved left");
    scroll("p105", 45);
    scroll("p110", 20);

    tool("p110", "chat-col-maximize").onclick();
    assert.deepEqual(shown(), ["p110"], "only the maximized column shows");
    scroll("p105", 0);  // a hidden scroll box drops to 0, as a browser reports it
    sandbox.tenColumnOpener = tool("p110", "chat-col-title-button");
    await a1Run('openDetail(chatColumnState.get("p110").items[0], {opener: tenColumnOpener})');
    await a1Flush();
    assert.equal(detailOpen(), true, "a post of the maximized column opens in the detail");
    escape();
    assert.equal(detailOpen(), false, "Esc closes the detail first");
    assert.deepEqual(shown(), ["p110"], "and the column stays maximized");
    escape();
    await a1Flush();
    assert.deepEqual(shown(), keys, "the next Esc shows every column again");
    holds("restored");
    assert.equal(posts("p105").scrollTop, 45, "a column hidden by the maximized one returns to its reading place");

    chatBreakpoint.change(true);
    await a1Flush();
    assert.deepEqual(shown(), ["p110"], "the phone shows the selected column alone");
    scroll("p105", 0);
    holds("on the phone");
    chatBreakpoint.change(false);
    await a1Flush();
    assert.deepEqual(shown(), keys, "the PC width shows every column again");
    holds("back on the PC");
    assert.equal(posts("p105").scrollTop, 45, "a column the phone hid returns to its reading place");
    assert.deepEqual(["p107", "p103", "p110"].map(key => tool(key, "chat-col-pin").getAttribute("aria-pressed")),
      ["true", "true", "false"], "the pins hold");
    assert.equal(asked.length, reads, "the whole pass reads no column again");
  } finally {
    chatBreakpoint.matches = false;
    sandbox.mobileColumns = mobileColumns;
    delete sandbox.tenColumnOpener;
    document.body.classList.remove("chat-mobile");
    await a1Close(saved);
  }
}

async function checkChatVisitFlow() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, actor: run("hc.actor"), readOnly: run("hc.readOnly"), resident: run("hc.resident"),
    setScreen: sandbox.setScreen, mobileColumns: sandbox.mobileColumns, quick: sandbox.openQuickMessageDialog};
  const date = run("siteToday()");
  // A visit is named by its day and time as the visit list shows them, never by its internal ID.
  const when = time => run(`visitWhen({visit_date: ${JSON.stringify(date)}, start_time: ${JSON.stringify(time)}})`);
  const visit = (id, patient, name, time, staff, extra = {}) => ({visit_id: id, patient_id: patient, patient_name: name, start_time: time,
    staff_id: staff, staff_name: `合成 職員${staff}`, status: "planned", kind: null, visit_date: date, ...extra});
  let visits = [visit(11, 1, "合成 一郎", "09:00", 7), visit(12, 2, "合成 次郎", "10:00", 8), visit(13, 3, "合成 三郎", "11:00", 7),
    visit(14, 1, "合成 一郎", "15:00", 7, {created_at: 124, version: 3}), visit(15, 2, "合成 次郎", "16:00", 8, {status: "cancelled"})];
  const people = [{patient_id: 1, project_id: 201, mcs_state: "in_scope"}, {patient_id: 2, project_id: 202, mcs_state: "in_scope"},
    {patient_id: 3, project_id: null, mcs_state: "on_hold"}, {patient_id: 4, project_id: null, mcs_state: "missing"}];
  const asked = [];
  let writes = 0;
  // A read held open until released, to move elsewhere while it runs.
  let hold = null;
  const holdRead = kind => {let release; hold = {kind, wait: new Promise(resolve => {release = resolve;})}; return () => {hold = null; release();};};
  sandbox.hcPost = async () => {writes += 1; return {};};
  const signals = new Map(), originalAbort = sandbox.AbortController, steps = [];
  let fault = null;
  sandbox.AbortController = AbortController;
  sandbox.api = async (kind, values, {signal} = {}) => {
    asked.push(kind);
    signals.set(kind, signal);
    if (kind === "hc/schedule" && values.view) steps.push(structuredClone(values));
    if (fault?.kind === kind) {
      const error = fault;
      fault = null;
      throw error;
    }
    if (hold?.kind === kind) {const wait = hold.wait; hold.kind = null; await wait;}  // only the first such read waits
    if (kind === "people") return {items: people};
    if (kind === "hc/schedule") {
      if (values.view === "chat-step") return {visits: visits.filter(row => row.patient_id === values.patient &&
        row.visit_id === values.visit && row.visit_date === values.date).map(row => ({...row}))};
      return {visits: visits.map(row => ({...row})), events: []};
    }
    if (kind === "hc/rounds") return {items: [{facility_name: "合成 施設", unit_name: "1階", round_date: date,
      visits: [visit(21, 4, "合成 四郎", null, 7, {room_label: "101号"})]}]};
    if (kind === "chats") return {items: [], next_cursor: null, replies: []};
    return {items: [], next_cursor: null};
  };
  // Normal mode: a signed-in staff session (hc.resident) is where visits are made, so the flow is offered there.
  run('hc.enabled = true; hc.routes = false; hc.resident = true; hc.readOnly = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = 7; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.notice = null; chatWorkspace.feedCollapsed = false; state.chatCols = []; chatFlow = null; chatFlowEnded = null; chatPeopleCache = null');
  sandbox.location.hash = "";
  const sheet = () => document.body.querySelector(".chat-flow");
  const picks = () => sheet().querySelectorAll(".chat-flow-pick");
  const pick = id => picks().find(node => node.dataset.visit === String(id));
  const kindButton = key => sheet().querySelectorAll(".chat-feed-view").find(node => node.dataset.kind === key);
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const bar = () => byId("timeline").querySelectorAll(".chat-flow-bar");
  try {
    await run('setScreen("chats")');
    await flush();
    const opener = byId("timeline").querySelector(".chat-feed").querySelector(".chat-flow-open");
    assert.ok(opener, "the feed offers the visit flow");
    const finishRead = holdRead("hc/schedule");
    opener.onclick();
    await flush();
    sheet().querySelector(".chat-switcher-close").onclick();
    assert.ok(signals.get("hc/schedule")?.aborted && signals.get("people")?.aborted);
    finishRead();
    await flush();
    assert.equal(sheet(), null);
    opener.onclick();
    await flush();
    const finishRounds = holdRead("hc/rounds");
    kindButton("facility").onclick();
    kindButton("today").onclick();
    kindButton("facility").onclick();
    assert.equal(asked.filter(k => k === "hc/rounds").length, 1, "one in-flight read across picker tabs");
    sheet().querySelector(".chat-switcher-close").onclick();
    assert.equal(signals.get("hc/rounds").aborted, true);
    fault = {kind: "hc/rounds", code: "connection_failed"};
    opener.onclick();
    finishRounds();
    await flush();
    assert.equal(asked.filter(k => k === "hc/rounds").length, 1, "opening the picker does not request the rounds");
    // Today's visits in schedule order; unopenable ones stay listed with the reason and next step.
    assert.deepEqual(picks().map(node => node.dataset.visit), ["11", "12", "14"], "only openable visits can be chosen");
    const invalid = sheet().querySelectorAll(".chat-flow-row").filter(row => row.className.includes("invalid"));
    assert.equal(invalid.length, 2);
    assert.match(content(invalid[0]), /合成 三郎[\s\S]*連携を保留/, "a held link says so");
    assert.match(content(invalid[1]), /中止の訪問/, "a cancelled visit says so");
    assert.doesNotMatch(content(sheet().querySelector(".chat-flow-list")), /訪問番号/, "the picker shows no visit ID");
    kindButton("mine").onclick();
    assert.deepEqual(picks().map(node => node.dataset.visit), ["11", "14"], "自分の担当 keeps the operator's visits");
    pick(14).onclick();
    kindButton("facility").onclick();
    await flush();
    const error = sheet().querySelector(".read-problem");
    assert.match(content(error), /巡回/);
    kindButton("today").onclick();
    assert.equal(pick(14).querySelector(".chat-flow-order").textContent, "1");
    kindButton("facility").onclick();
    await sheet().querySelector(".read-problem").querySelector("button").onclick();
    await flush();
    assert.match(content(sheet().querySelector(".chat-flow-list")), /合成 施設 \/ 1階[\s\S]*合成 四郎[\s\S]*101号[\s\S]*連携していません/,
      "rounds list by facility, with the room and the reason");
    kindButton("today").onclick();
    // The order is the order chosen, including the pick before the failed read.
    pick(12).onclick();
    assert.equal(pick(14).querySelector(".chat-flow-order").textContent, "1");
    assert.equal(pick(12).querySelector(".chat-flow-order").textContent, "2");
    const start = sheet().querySelector(".chat-flow-start");
    assert.equal(start.textContent, "選んだ2人を順に開く");
    fault = {kind: "hc/schedule", code: "connection_failed"};
    start.onclick();
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "feed");
    const retry = bar()[0].querySelector(".chat-flow-retry");
    assert.equal(document.activeElement, retry);
    const requests = asked.length;
    retry.onclick();
    retry.onclick();
    await flush();
    assert.equal(asked.slice(requests).filter(k => k === "hc/schedule").length, 1);
    assert.equal(sheet(), null);
    assert.deepEqual(steps.at(-1), {view: "chat-step", date, patient: 1, visit: 14});
    assert.equal(run("chatWorkspace.activeKey"), "p201", "the first chosen patient opens");
    assert.equal(bar().length, 1, "one flow bar, in the current column");
    assert.ok(col("p201").querySelector(".chat-flow-bar"));
    assert.ok(/訪問 1\/2\s*$/m.test(content(bar()[0]).split(when("15:00"))[0] || "") && content(bar()[0]).includes(when("15:00")), "the bar names the step and the visit's day and time");
    assert.doesNotMatch(content(bar()[0]), /訪問番号/, "the bar shows no visit ID");
    assert.match(content(bar()[0].querySelector(".chat-flow-next")), /次の患者へ[\s\S]*合成 次郎（患者ID 2）/, "the next patient by name and ID");
    assert.ok(bar()[0].querySelector(".chat-flow-memo").title.includes(`${when("15:00")}の訪問の行でメモを書けます`),
      "the memo lead names the row by day and time");
    assert.ok(bar()[0].querySelector(".chat-flow-message"), "a message inside the office");
    const quick = [];
    sandbox.openQuickMessageDialog = preset => {quick.push(preset);};
    bar()[0].querySelector(".chat-flow-message").onclick();
    sandbox.openQuickMessageDialog = saved.quick;
    assert.equal(quick[0].contextNote, `${when("15:00")}の訪問`, "the office message names the visit by day and time");
    assert.equal(run(`chatFlowWhen({time: null}, ${JSON.stringify(date)})`), run(`dayLabel(${JSON.stringify(date)})`), "no time: the day only");
    const openTask = sandbox.openVisitTaskDialog;
    try {
      let chosen;
      sandbox.openVisitTaskDialog = row => {chosen = row;};
      bar()[0].querySelector(".chat-flow-task").onclick();
      assert.deepEqual([chosen.visit_id, chosen.patient_id, chosen.status], [14, 1, "planned"]);
    } finally {
      sandbox.openVisitTaskDialog = openTask;
    }
    assert.match(byId("timeline").querySelector(".chat-feed").querySelector(".chat-flow-open").textContent, /訪問の順 1\/2/);
    // 訪問メモ opens the patient's 訪問・業務 tab; coming back keeps the step and the focus.
    const memo = bar()[0].querySelector(".chat-flow-memo");
    assert.equal(memo.textContent, "訪問メモを開く", "the label says what it does: it opens the tab, not a memo");
    memo.onclick();
    await flush();
    assert.equal(run("hc.mode"), "patients", "the memo lead leaves the chat screen for the patient");
    await run('setScreen("chats")');
    await flush();
    assert.equal(run("chatFlow?.at"), 0, "the flow keeps its step across screens");
    assert.equal(bar().length, 1, "the bar is back on return");
    assert.equal(document.activeElement, bar()[0].querySelector(".chat-flow-memo"), "focus returns to the lead that left");
    // 訪問の予定へ goes back to the day the flow was built from.
    const screens = [];
    let target;
    sandbox.setScreen = (mode, options) => {screens.push([mode, options?.date]); target = options.chatVisitTarget;};
    bar()[0].querySelector(".chat-flow-schedule").onclick();
    sandbox.setScreen = saved.setScreen;
    assert.deepEqual(screens, [["visits", date]], "the schedule lead opens the flow's day");
    assert.equal(target.source, "chat");
    assert.equal(target.current(), true);
    assert.equal(sandbox.matchDayVisit(visits, date, target.next).visit_id, 14);
    assert.equal(sandbox.matchDayVisit(visits.map(v => ({...v, version: 4})), date, target.next), null);
    run("chatFlow.back = null");
    await run('openOrFocusChatColumn(208); setActiveChatColumn("p201")');
    await flush();
    const one = bar()[0].querySelector(".chat-flow-next");
    const beforeCount = asked.filter(k => k === "hc/schedule").length;
    fault = {kind: "people", name: "TimeoutError"};
    one.onclick();
    one.onclick();
    assert.equal(asked.filter(k => k === "hc/schedule").length, beforeCount + 1);
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p201");
    assert.equal(run("chatFlow.at"), 0);
    // Closing another column redraws the controls. Neither the old nor the new
    // button may issue a second read or cancel this visit.
    const unblock = holdRead("hc/schedule");
    const original = bar()[0].querySelector(".chat-flow-retry");
    const stepCount = steps.length;
    const proceeding = original.onclick();
    await flush();
    await run("closeChatColumn(208)");
    const redrawn = bar()[0].querySelector(".chat-flow-retry");
    assert.equal(run("chatWorkspace.activeKey"), "p201");
    // The fake DOM only marks the detached bar itself disconnected.
    original.isConnected = bar()[0].contains(original);
    const busy = redrawn.getAttribute("aria-busy");
    original.onclick();
    redrawn.onclick();
    unblock();
    await proceeding;
    await flush();
    assert.equal(steps.length, stepCount + 1, "one retry across the column redraw");
    assert.equal(busy, "true");
    assert.deepEqual(steps.at(-1), {view: "chat-step", date, patient: 2, visit: 12});
    assert.equal(run("chatWorkspace.activeKey"), "p202");
    assert.ok(col("p202").querySelector(".chat-flow-bar"), "the bar moves with the flow");
    assert.equal(col("p201").querySelector(".chat-flow-bar"), null);
    assert.match(content(bar()[0]), /選んだ患者はこれで最後です/);
    bar()[0].querySelector(".chat-flow-end").onclick();
    assert.equal(run("chatFlow"), null);
    assert.equal(bar().length, 0);

    for (const change of [{project_id: 205}, {link_kind: "facility_group"}]) {
      opener.onclick();
      await flush();
      pick(11).onclick();
      fault = {kind: "hc/schedule", code: "connection_failed"};
      sheet().querySelector(".chat-flow-start").onclick();
      await flush();
      const previous = people[0];
      people[0] = {...previous, ...change};
      await bar()[0].querySelector(".chat-flow-retry").onclick();
      assert.equal(run("chatFlow"), null);
      assert.equal(run("chatWorkspace.activeKey"), "p202");
      assert.equal(bar()[0].querySelector(".chat-flow-retry"), null);
      people[0] = previous;
      run("chatPeopleCache = null");
    }
    // Send both HTML and JSON proxy failures through workspaceFetch, reachServer and api.
    // The common band and the flow must agree on what is a lost connection.
    const stub = sandbox.api, fetch = sandbox.fetch;
    try {
      for (const status of [503, 502, 504]) {
        const failed = status === 504 ? "people" : "hc/schedule";
        let path;
        sandbox.api = (kind, values, options) => kind === failed ? realApi(kind, values, options) : stub(kind, values, options);
        sandbox.fetch = async url => {
          path = url;
          return {ok: false, status, json: async () => {
            if (status === 502) throw new SyntaxError("non-JSON proxy failure");
            return {error: "unavailable"};
          }};
        };
        await run(`startChatFlow([{visitId: 11, patientId: 1}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
        assert.ok(path.startsWith("api/" + failed + "?"));
        const query = new URLSearchParams(path.split("?")[1]);
        assert.equal(query.get("view"), failed === "people" ? "chat_links" : "chat-step");
        if (failed === "hc/schedule") {
          assert.deepEqual(["date", "patient", "visit"].map(key => query.get(key)), [date, "1", "11"]);
        }
        assert.equal(run("connection.lost"), status !== 503);
        assert.equal(Boolean(bar()[0].querySelector(".chat-flow-retry")), status !== 503, "HTTP " + status);
        bar()[0].querySelector(".chat-flow-dismiss").onclick();
        run("connectionRestored(); screenReadSucceeded(connection.recovery)");
      }
    } finally {
      sandbox.fetch = fetch;
      sandbox.api = stub;
    }
    for (const error of [{status: 403, code: "connection_failed"}, {name: "AbortError"}, {status: 500}]) {
      fault = {kind: "hc/schedule", ...error};
      await run(`startChatFlow([{visitId: 11, patientId: 1}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
      assert.equal(run("chatFlow"), null);
      assert.equal(bar()[0].querySelector(".chat-flow-retry"), null);
    }
    for (const leave of ["actor", "staff", "patient", "date", "column", "dismiss", "scope", "screen"]) {
      opener.onclick();
      await flush();
      kindButton("mine").onclick();
      pick(11).onclick();
      fault = {kind: "hc/schedule", code: "connection_failed"};
      sheet().querySelector(".chat-flow-start").onclick();
      await flush();
      const button = bar()[0].querySelector(".chat-flow-retry");
      assert.ok(button);
      const before = visits[0];
      if (leave === "actor") run("hc.actor = 8");
      if (leave === "staff") visits[0] = {...before, staff_id: 8};
      if (leave === "patient") visits[0] = {...before, patient_id: 2};
      if (leave === "date") visits[0] = {...before, visit_date: run("shiftDay(siteToday(), 1)")};
      if (leave === "column") run('setActiveChatColumn("feed"); setActiveChatColumn("p202")');
      if (leave === "dismiss") bar()[0].querySelector(".chat-flow-dismiss").onclick();
      if (leave === "scope" || leave === "screen") {
        const release = holdRead("hc/schedule");
        const reading = button.onclick();
        await flush();
        if (leave === "scope") run('chatForgetState("scope")');
        else await run('setScreen("patients", {view: "mcs"})');
        release();
        await reading;
        if (leave === "screen") {
          assert.equal(run("hc.mode"), "patients");
          await run('setScreen("chats")');
          await flush();
        }
      } else await button.onclick();
      assert.equal(run("chatFlow"), null, leave);
      assert.equal(run("chatWorkspace.activeKey"), "p202", leave);
      visits[0] = before;
      run("hc.actor = 7");
    }
    // One patient visited twice: one column, each step keeps its own visit ID.
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}, {visitId: 14, patientId: 1, name: "合成 一郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    assert.ok(content(bar()[0]).includes(when("09:00")));
    bar()[0].querySelector(".chat-flow-next").onclick();
    await flush();
    assert.equal(byId("timeline").querySelectorAll(".chat-col").filter(node => node.dataset.chatKey === "p201").length, 1, "the column is reused");
    assert.ok(/2\/2\s*$/m.test(content(bar()[0]).split(when("15:00"))[0] || "") && content(bar()[0]).includes(when("15:00")), "the second visit keeps its own day and time");

    // A visit cancelled since it was chosen ends the flow and asks to choose again.
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}, {visitId: 12, patientId: 2, name: "合成 次郎", time: "10:00"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    visits = visits.map(row => row.visit_id === 12 ? {...row, status: "cancelled"} : row);
    bar()[0].querySelector(".chat-flow-next").onclick();
    await flush();
    assert.equal(run("chatFlow"), null, "a changed visit ends the flow");
    // The reason shows where the reader is (the current column), with the way on focused.
    const ended = col("p201").querySelector(".chat-flow-ended");
    assert.ok(ended, "the ended flow says why in the current column");
    assert.ok(content(ended).includes(`合成 次郎（${when("10:00")}の訪問）の予定が変わった`), "the ended note names the visit by day and time");
    assert.match(content(ended), /選び直して/);
    assert.equal(document.activeElement, ended.querySelector(".chat-flow-repick"), "focus moves to 選び直す");
    ended.querySelector(".chat-flow-repick").onclick();
    await flush();
    assert.ok(sheet(), "選び直す opens the picker");
    run("closeChatFlow({restore: false})");
    assert.equal(bar().length, 0, "the ended note goes once acted on");
    // A folded feed still shows the ended note (the CSS keeps .chat-flow-bar visible there).
    run('chatFlowEnded = "合成の終了理由"; setActiveChatColumn("feed"); syncChatFlowBars()');
    assert.ok(byId("timeline").querySelector(".chat-feed").querySelector(".chat-flow-ended"));
    byId("timeline").querySelector(".chat-flow-dismiss").onclick();
    assert.equal(bar().length, 0, "閉じる removes the note");
    // Closing the column the flow is on ends the flow.
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}, {visitId: 12, patientId: 2, name: "合成 次郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    run("closeChatColumn(201)");
    assert.equal(run("chatFlow"), null, "closing the current patient's column ends the flow");
    assert.equal(byId("timeline").querySelector(".chat-feed").querySelector(".chat-flow-open").textContent, "訪問の順に開く",
      "the feed's button stops counting steps");
    // A folded feed unfolds on the phone (no fold control there) and folds back on the PC.
    run('chatWorkspace.feedCollapsed = true; syncChatArrangement()');
    const feedEl = byId("timeline").querySelector(".chat-feed");
    assert.ok(feedEl.classList.contains("chat-col-collapsed"));
    sandbox.mobileColumns = () => true;
    run('setActiveChatColumn("feed"); (function(){const cs = chatColumnState.get("feed"); chatCancelRead(cs); chatResetWindow(cs); cs.loaded = false; cs.error = null;})()');
    const readsBefore = asked.filter(kind => kind === "chats").length;
    run('syncChatMobileVisibility(); chatEnsureRead(chatColumn("feed"))');
    assert.equal(feedEl.classList.contains("chat-col-collapsed"), false, "the phone shows the feed unfolded");
    assert.equal(run('chatColumnShown(chatColumnState.get("feed"))'), true, "the unfolded feed counts as shown");
    assert.ok(asked.filter(kind => kind === "chats").length > readsBefore, "and it reads");
    await flush();
    sandbox.mobileColumns = saved.mobileColumns;
    run("syncChatMobileVisibility()");
    assert.ok(feedEl.classList.contains("chat-col-collapsed"), "the PC folds it again");
    run("chatWorkspace.feedCollapsed = false; syncChatArrangement()");
    // A link put on hold after choosing is caught at the step (the people list is read again).
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}, {visitId: 14, patientId: 1, name: "合成 一郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    people[0] = {...people[0], project_id: null, mcs_state: "on_hold"};
    bar()[0].querySelector(".chat-flow-next").onclick();
    await flush();
    people[0] = {...people[0], project_id: 201, mcs_state: "in_scope"};
    assert.equal(run("chatFlow"), null, "a link held since choosing ends the flow");
    assert.ok(byId("timeline").querySelector(".chat-flow-ended"));
    // The ended note names a patient of the old scope: a scope change takes it away.
    run('chatForgetState("scope")');
    assert.equal(run("chatFlowEnded"), null, "a scope change forgets the ended note");
    assert.equal(byId("timeline").querySelector(".chat-flow-ended"), null);
    // A scope or operator change ends it too.
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    run('chatForgetState("scope")');
    assert.equal(run("chatFlow"), null, "a scope change ends the flow");

    // Leaving the chat screen while the next step reads the schedule: no pull back, the flow stops and says why.
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}, {visitId: 12, patientId: 2, name: "合成 次郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    let release = holdRead("hc/schedule");
    bar()[0].querySelector(".chat-flow-next").onclick();
    await flush();
    await run('setScreen("patients", {view: "mcs"})');
    release();
    await flush();
    assert.equal(run("hc.mode"), "patients", "the reader who left is not pulled back to the chats");
    assert.equal(run("chatFlow"), null, "the flow stops");
    assert.match(run("chatFlowEnded"), /画面を移ったため、次の患者を開かずに訪問の流れを止めました/);
    await run('setScreen("chats")');
    await flush();
    assert.match(content(byId("timeline").querySelector(".chat-flow-ended")), /画面を移ったため/, "the reason shows in the flow's bar on return");
    byId("timeline").querySelector(".chat-flow-dismiss").onclick();
    // The pressed 次の患者へ gone from the screen while reading: the next patient does not open.
    await run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎"}, {visitId: 12, patientId: 2, name: "合成 次郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    release = holdRead("hc/schedule");
    const nextButton = bar()[0].querySelector(".chat-flow-next");
    nextButton.onclick();
    await flush();
    nextButton.remove();
    release();
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p201", "a button no longer shown does not open the next patient");
    assert.equal(run("chatFlow"), null);
    run("chatFlowEnded = null; syncChatFlowBars()");

    // From the schedule's screens: a linked patient opens the chat, an unlinked one says why.
    {
      await run("chatPeopleMap()");
      const previous = people[1];
      people[1] = {...previous, project_id: null, mcs_state: "on_hold"};
      const blocked = run('chatOpenButton(2, "合成 次郎")');
      await blocked.querySelector(".chat-open-chat").onclick();
      assert.match(blocked.querySelector(".chat-open-note").textContent, /連携を保留/);
      people[1] = previous;
    }
    const held = run('chatOpenButton(3, "合成 三郎")');
    await held.querySelector(".chat-open-chat").onclick();
    assert.match(held.querySelector(".chat-open-note").textContent, /連携を保留/);
    assert.equal(held.querySelector(".chat-open-note").scrollOptions.block, "nearest");
    // Moving on while the link is read keeps the reader there (same screen re-entered, or the button gone).
    await run('setScreen("patients", {view: "mcs"})');
    for (const leave of ['setScreen("patients", {view: "mcs"})', null]) {
      const moved = run('chatOpenButton(2, "合成 次郎")');
      run("chatPeopleCache = null");
      release = holdRead("people");
      const pressed = moved.querySelector(".chat-open-chat").onclick();
      await flush();
      if (leave) await run(leave); else moved.querySelector(".chat-open-chat").remove();
      release();
      await pressed;
      await flush();
      assert.equal(run("hc.mode"), "patients", `no move to the chats after ${leave ? "moving on" : "the button went"}`);
    }
    // Neither a task begun on this screen nor the next patient the user scrolled to should be displaced.
    const prior = document.activeElement, area = run("scroller()"), top = area.scrollTop;
    for (const move of ["focus", "scroll", "held"]) {
      const row = document.createElement("div");
      row.append(sandbox.chatOpenButton(move === "held" ? 3 : 2, "合成 同名", row));
      const open = row.querySelector(".chat-open-chat");
      open.focus();
      release = holdRead("people");
      const pressed = open.onclick();
      await flush();
      if (move === "focus") document.createElement("input").focus();
      else area.scrollTop += 180;
      const active = document.activeElement;
      release();
      await pressed;
      await flush();
      assert.equal(run("hc.mode"), "patients");
      assert.equal(document.activeElement, active);
      if (move === "held") {
        const note = row.querySelector(".chat-open-note");
        assert.equal(note.parentNode, row);
        assert.match(note.textContent, /連携を保留/);
        assert.equal(note.scrollOptions, undefined);
      }
    }
    area.scrollTop = top;
    document.activeElement = prior;
    const linked = run('chatOpenButton(2, "合成 次郎")');
    await run('setScreen("patients", {view: "mcs"})');
    await linked.querySelector(".chat-open-chat").onclick();
    await flush();
    assert.equal(run("hc.mode"), "chats");
    assert.equal(run("chatWorkspace.activeKey"), "p202", "the schedule opens the patient's column");

    visits = visits.map(row => row.visit_id === 12 ? {...row, status: "planned"} : row);
    people[1] = {...people[1], project_id: 203, mcs_state: "in_scope", link_kind: "facility_group"};
    run('state.patients = [{project_id: 203, patient_name: "合成 施設 共有部屋"}]');
    await run(`startChatFlow([{visitId: 12, patientId: 2, name: "合成 次郎", time: "10:00"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p203");
    assert.equal(col("p203").querySelector(".chat-col-name").textContent, "合成 施設 共有部屋");
    assert.doesNotMatch(content(col("p203").querySelector(".chat-col-head")), /合成 次郎/);
    people[2] = {...people[2], project_id: 203, mcs_state: "in_scope", link_kind: "facility_group"};
    await run('openOrFocusChatColumn(203, {name: "合成 次郎"})');
    await run(`startChatFlow([{visitId: 13, patientId: 3, name: "合成 三郎", time: "11:00"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p203");
    assert.equal(col("p203").querySelector(".chat-col-name").textContent, "合成 施設 共有部屋");
    assert.doesNotMatch(content(col("p203").querySelector(".chat-col-head")), /合成 次郎|合成 三郎/);
    await run("closeChatColumn(203)");

    assert.equal(writes, 0, "the flow writes nothing");
    assert.ok(asked.every(kind => ["people", "hc/schedule", "hc/rounds", "chats", "hc/sheet-brief", "patients", "hc/days", "hc/meetings-on"].includes(kind) || !/post|write/.test(kind)));
  } finally {
    if (originalAbort) sandbox.AbortController = originalAbort;
    else delete sandbox.AbortController;
    sandbox.api = saved.api;
    sandbox.hcPost = saved.hcPost;
    sandbox.setScreen = saved.setScreen;
    sandbox.mobileColumns = saved.mobileColumns;
    sandbox.openQuickMessageDialog = saved.quick;
    hold = null;
    run(`chatFlow = null; chatFlowEnded = null; closeChatFlow({restore: false}); chatPeopleCache = null; chatWorkspace.notice = null; chatWorkspace.feedCollapsed = false; hc.actor = ${JSON.stringify(saved.actor)}; hc.readOnly = ${JSON.stringify(saved.readOnly)}; hc.resident = ${JSON.stringify(saved.resident)}`);
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

async function checkChatReviewFixes() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const day = 1793491200;
  const post = (id, project = 300, extra = {}) => ({project_id: project, message_id: id, parent_id: null, patient_name: "合成 花子",
    posted_at_ts: day + id * 60, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員", summary_state: "done",
    summary_lines: ["合成の要約"], summary_zones: [{key: "action", label: "依頼", items: [{text: `合成 依頼 ${id}`}]}],
    confirmations: [], attachments: [], metadata_flags: [], patient_context: [], ...extra});
  let answer = () => ({items: [post(2, 301), post(1)], next_cursor: "c1", replies: [], replies_next_cursor: "r1"});
  const held = [], kinds = [];
  sandbox.api = (kind, values) => {
    kinds.push(kind);
    if (kind === "chats") {
      const result = answer(values || {});
      return result ? Promise.resolve(result) : new Promise(resolve => held.push(resolve));
    }
    if (kind === "evidence") return Promise.resolve({message: post(Number(values.message), Number(values.project))});
    return Promise.resolve({items: [], next_cursor: null});
  };
  const reset = () => run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear(); chatFlow = null');
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.scopeResolved = null; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  reset();
  try {
    // A column opened before the patient list knows its chart: closing it still drops the
    // saved posts of every room it read.
    sandbox.location.hash = "#screen=chats&cols=300";
    await run("restoreScreenFromHash()");
    await flush();
    run('chatSavedPosts.set("301:2", {project: 301, message: 2, parent: null, generation: null, changedAt: null, savedAt: 1})');
    await run("closeChatColumn(300)");
    assert.equal(run("chatSavedPosts.size"), 0, "the saved post of the other room read by the column is dropped");

    // A toggle inside the posts keeps focus on itself after the re-render.
    const feed = () => run('chatColumnState.get("feed")');
    run('chatColumnState.get("feed").items.push({...chatColumnState.get("feed").items[0], message_id: 9, summary_state: "pending", summary_lines: [], summary_zones: []}); chatSetFilters(chatColumnState.get("feed"), new Set(["action"]))');
    const postsEl = () => byId("timeline").querySelector(".chat-feed").querySelector(".chat-col-posts");
    const undecided = postsEl().querySelector(".chat-filter-undecided");
    undecided.focus();
    undecided.onclick();
    assert.equal(document.activeElement.dataset.focusKey, "undecided", "focus returns to the same toggle");
    assert.ok(postsEl().contains(document.activeElement), "on the re-rendered control");
    run('chatSetFilters(chatColumnState.get("feed"), new Set())');

    // While one read runs, both paging buttons wait and say which is reading.
    answer = () => null;
    run('chatReadColumn(chatColumnState.get("feed"), {replies: true})');
    await flush();
    assert.equal(postsEl().querySelector(".chat-more").disabled, true, "older posts wait while replies read");
    assert.equal(postsEl().querySelector(".chat-replies-more").disabled, true);
    assert.equal(postsEl().querySelector(".chat-replies-more").textContent, "読込中…");
    held.splice(0).forEach(resolve => resolve({items: [], replies: [], next_cursor: null, replies_next_cursor: null}));
    await flush();
    assert.equal(postsEl().querySelector(".chat-more").disabled, false, "and are free again afterwards");
    answer = () => ({items: [post(2, 301), post(1)], next_cursor: "c1", replies: []});

    // The news pill survives a trip away and back.
    run('chatDiffAdd(chatColumnState.get("feed").pendingDiff, "300:1", "edits"); syncChatNewPill(chatColumnState.get("feed"))');
    await run('setScreen("patients", {view: "mcs"})');
    await run('setScreen("chats")');
    await flush();
    assert.ok(byId("timeline").querySelector(".chat-feed").querySelector(".chat-new-pill"), "the pill comes back with the column");
    run("chatClearDiff(chatColumnState.get('feed'))");

    // Off the chat screen a scope change reads no visit panel.
    sandbox.location.hash = "#screen=chats&cols=300";
    await run("restoreScreenFromHash()");
    await flush();
    run('chatColumnState.get("p300").visitChangesOpen = true; chatColumnState.get("p300").visitChanges = null');
    await run('setScreen("patients", {view: "mcs"})');
    kinds.length = 0;
    run('chatForgetState("scope")');
    await flush();
    assert.equal(kinds.filter(kind => kind === "hc/sheet-brief").length, 0, "no visit read while the chat screen is not shown");

    // A scope that closes a column also takes it out of the hash.
    reset();
    run('chatWorkspace.columns = ["feed", "p101", "p102"]; hc.scope = "mine"; hc.scopeResolved = {scope: "mine", projects: [101], patients: []}');
    await run('setScreen("chats")');
    await flush();
    assert.equal(params().get("cols"), "101", "the hash names only the columns still open");
    run('hc.scope = "all"; hc.scopeResolved = null');
    reset();

    const fullDeck = ["feed", ...Array.from({length: 20}, (_, index) => `p${1000 + index}`)];
    const capped = run(`chatCapColumns(${JSON.stringify([...fullDeck, "p2000", "p2001"])})`);
    assert.equal(capped.keys.length, 21, "the hash keeps at most twenty patient columns");
    assert.equal(capped.omitted, 2, "and says how many it did not open");
    run(`chatWorkspace.columns = ${JSON.stringify(fullDeck)}`);
    await run("openOrFocusChatColumn(999)");
    assert.equal(run('chatWorkspace.columns.includes("p999")'), false, "the twenty-first patient column does not open");
    assert.match(run("chatWorkspace.notice"), /患者の列は20人までです/);
    reset();

    // A loaded window stops at five hundred posts; per-post references outside it are dropped.
    await run('setScreen("chats")');
    await flush();
    const limited = run(`(function(){
      const cs = chatColumnState.get("feed");
      cs.items = Array.from({length: 510}, (_, index) => ({project_id: 300, message_id: 1000 - index}));
      cs.cursor = "deep"; cs.loaded = true;
      cs.expandedPosts.add("300:501"); cs.expandedPosts.add("300:500");
      cs.expandedPostsTouched.add("300:501"); cs.expandedPostsTouched.add("300:500");
      for (const set of [cs.expandedPosts, cs.expandedPostsTouched]) {
        set.add("inline:300:501:42");
        set.add("inline:300:500:43");
      }
      cs.expandedPostsTouched.add("inline:300:501:44");
      cs.openReplies.add("300:501"); cs.openReplies.add("300:500");
      cs.inlineThreads.set("300:500", {thread: {remove() {cs.threadRemoved = (cs.threadRemoved || 0) + 1;}}});
      chatDiffAdd(cs.pendingDiff, "300:500", "edits");
      cs.anchor = {message: "300:500", delta: 0}; cs.reviewedKey = "300:500";
      chatEnforcePostLimit(cs);
      syncChatColumnTail(cs);
      return {length: cs.items.length, last: cs.items[cs.items.length - 1].message_id,
        keptExpansion: cs.expandedPosts.has("300:501"), droppedExpansion: cs.expandedPosts.has("300:500"),
        keptInline: cs.expandedPosts.has("inline:300:501:42") && cs.expandedPostsTouched.has("inline:300:501:42"),
        keptClosed: !cs.expandedPosts.has("inline:300:501:44") && cs.expandedPostsTouched.has("inline:300:501:44"),
        droppedInline: !cs.expandedPosts.has("inline:300:500:43") && !cs.expandedPostsTouched.has("inline:300:500:43"),
        keptTouched: cs.expandedPostsTouched.has("300:501"), droppedTouched: cs.expandedPostsTouched.has("300:500"),
        keptReplies: cs.openReplies.has("300:501"), droppedReplies: cs.openReplies.has("300:500"),
        keptThread: cs.inlineThreads.has("300:501"), droppedThread: cs.inlineThreads.has("300:500"), threadRemoved: cs.threadRemoved || 0,
        diff: cs.pendingDiff.kinds.has("300:500"), anchor: cs.anchor, reviewed: cs.reviewedKey};
    })()`);
    assert.equal(limited.length, 500, "the window keeps only five hundred posts");
    assert.equal(limited.last, 501, "the newest five hundred stay");
    assert.equal(limited.keptExpansion, true, "an expansion inside the window stays");
    assert.equal(limited.droppedExpansion, false, "an expansion outside it is dropped");
    assert.equal(limited.keptTouched, true);
    assert.equal(limited.droppedTouched, false);
    assert.equal(limited.keptReplies, true);
    assert.ok(limited.keptInline && limited.keptClosed && limited.droppedInline, "inline originals follow their parent");
    assert.equal(limited.droppedReplies, false);
    assert.equal(limited.droppedThread, false, "the cached thread outside the window is dropped");
    assert.equal(limited.threadRemoved, 1, "and its DOM is detached");
    assert.equal(limited.diff, false, "a pending diff outside the window is dropped");
    assert.equal(limited.anchor, null, "a reading anchor outside the window is dropped");
    assert.equal(limited.reviewed, null, "a review mark outside the window is dropped");
    assert.equal(postsEl().querySelector(".chat-more").hidden, true, "paging stops at the window limit");
    assert.match(content(postsEl().querySelector(".chat-post-limit")), /読込みは500件までです/, "the limit and the search route are explicit");
    run('(function(){const cs = chatColumnState.get("feed"); cs.items = []; cs.cursor = "deep"; syncChatColumnTail(cs);})()');
    assert.equal(postsEl().querySelector(".chat-more").hidden, false, "paging resumes below the window limit");
    assert.ok(!postsEl().querySelector(".chat-post-limit"), "the limit note leaves with the limit");
    run('(function(){const cs = chatColumnState.get("feed"); cs.threadRemoved = 0; chatResetWindow(cs); renderChatPosts(cs); chatReadColumn(cs, {restart: true});})()');
    await flush();

    // The saved tray: removing a row moves focus to the next row, clearing all to 閉じる.
    run('chatSavedPosts.set("300:1", chatSaveRef(chatColumnState.get("feed").items.find(row => row.message_id === 1))); chatSavedPosts.set("301:2", chatSaveRef(chatColumnState.get("feed").items.find(row => row.message_id === 2)))');
    run("openChatSavedTray()");
    await flush();
    const tray = () => document.body.querySelector(".chat-tray");
    const rows = tray().querySelectorAll(".chat-tray-row");
    const trayList = tray().querySelector(".chat-tray-list");
    const realQuerySelectorAll = trayList.querySelectorAll;
    trayList.querySelectorAll = selector => {
      const found = realQuerySelectorAll.call(trayList, selector);
      const nodeList = {length: found.length};
      found.forEach((node, index) => {nodeList[index] = node;});
      Object.defineProperty(nodeList, Symbol.iterator, {value: found[Symbol.iterator].bind(found)});
      return nodeList;
    };
    rows[0].querySelectorAll("button").find(node => node.textContent === "外す").onclick();
    assert.ok(rows[1].contains(document.activeElement), "focus moves to the next row");
    tray().querySelector(".chat-tray-clear").focus();
    tray().querySelector(".chat-tray-clear").onclick();
    assert.equal(document.activeElement, tray().querySelector(".chat-switcher-close"), "clearing all lands on 閉じる");
    run("closeChatSavedTray({restore: false})");

    // The patient grouping keeps its order until the news is accepted.

    sandbox.groupRows = [{project_id: 300, patient_name: "合成 花子", message_count: 1}, {project_id: 400, patient_name: "合成 次郎", message_count: 1}];
    run("state.patients = groupRows.map(row => ({...row})); patientList()");
    answer = () => ({items: [post(5, 300, {patient_name: "合成 花子"}), post(1, 400, {patient_name: "合成 次郎"})], next_cursor: null, replies: []});
    run('(function(){const cs = chatColumnState.get("feed"); chatResetWindow(cs); renderChatPosts(cs); chatReadColumn(cs, {});})()');
    await flush();
    byId("timeline").querySelector(".chat-feed").querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === "patient").onclick();
    const order = () => byId("timeline").querySelector(".chat-feed").querySelectorAll(".chat-group").map(card => card.querySelector("h3").textContent);
    assert.deepEqual(order(), ["合成 花子", "合成 次郎"]);
    run('chatColumnState.get("feed").scrollTop = 300');
    answer = () => ({items: [post(9, 400, {patient_name: "合成 次郎"}), post(5, 300, {patient_name: "合成 花子"}), post(1, 400, {patient_name: "合成 次郎"})], next_cursor: null, replies: []});
    await run("refreshChatDeck()");
    await flush();
    assert.deepEqual(order(), ["合成 花子", "合成 次郎"], "a refresh does not move the patients under the reader");
    assert.match(content(byId("timeline").querySelector(".chat-feed").querySelector(".chat-group-scope")), /並びは更新前のまま/);
    postsEl().scrollTo = () => {};  // the harness has no scrolling
    byId("timeline").querySelector(".chat-feed").querySelector(".chat-new-pill").onclick();
    assert.deepEqual(order(), ["合成 次郎", "合成 花子"], "accepting the news re-sorts");
    // Reading up to the top accepts the news too, and the order follows.
    run('chatColumnState.get("feed").scrollTop = 300');
    answer = () => ({items: [post(11, 300, {patient_name: "合成 花子"}), post(9, 400, {patient_name: "合成 次郎"}), post(5, 300, {patient_name: "合成 花子"}), post(1, 400, {patient_name: "合成 次郎"})], next_cursor: null, replies: []});
    await run("refreshChatDeck()");
    await flush();
    assert.deepEqual(order(), ["合成 次郎", "合成 花子"], "held again under the reader");
    postsEl().scrollTop = 0;
    postsEl().listeners.scroll({});
    assert.equal(run('chatDiffCount(chatColumnState.get("feed"))'), 0);
    assert.deepEqual(order(), ["合成 花子", "合成 次郎"], "reaching the top re-sorts once nothing is left to accept");
  } finally {
    sandbox.api = saved.api;
    held.splice(0).forEach(resolve => resolve({items: [], replies: [], next_cursor: null}));
    run('hc.scope = "all"; hc.scopeResolved = null; chatSavedPosts.clear(); closeChatSavedTray({restore: false}); (function(){const cs = chatColumnState.get("feed"); if (cs) {cs.feedView = "time"; cs.filters = new Set(); chatClearDiff(cs);}})()');
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

async function checkChatReviewedMarker() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  const day = 1793491200;
  const post = id => ({project_id: 101, message_id: id, patient_name: "合成 花子",
    posted_at_ts: day + id, body_state: "full", body_text: `合成の本文 ${id}`, sender_name: "合成 職員",
    summary_lines: [], summary_zones: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  sandbox.api = async kind => kind === "chats" ? {items: [post(3), post(2), post(1)], next_cursor: null, replies: []} : {items: [], next_cursor: null};
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []; chatSavedPosts.clear()');
  await run('setScreen("chats")');
  for (let i = 0; i < 20 && !run('chatColumnState.get("feed").loaded'); i++) await new Promise(resolve => setTimeout(resolve, 0));
  const feedEl = byId("timeline").querySelector(".chat-feed");
  const toggles = () => feedEl.querySelectorAll(".chat-reviewed-toggle");
  assert.equal(toggles().length, 3, "every card offers the review marker");

  // Marking a card must not rebuild the column and hide the focused compact command.
  const density = feedEl.querySelector(".chat-density");
  density.value = "compact"; density.onchange();
  const marker = toggles()[1], menu = marker.closest(".chat-tiers");
  menu.open = true; marker.focus();
  // One tap marks the frontier: the strip names it and no other card carries it.
  marker.onclick();
  assert.ok(marker === toggles()[1] && menu.open && document.activeElement === marker);
  assert.equal(run('chatColumnState.get("feed").reviewedKey'), "101:2", "the mark lands on the tapped card");
  assert.equal(feedEl.querySelectorAll(".chat-reviewed").length, 1, "one card carries the mark");
  const strip = feedEl.querySelector(".chat-reviewed-strip");
  assert.ok(strip, "the strip shows at the frontier");
  assert.match(content(strip), /ここまで確認済み/, "the strip says what it means");
  assert.equal(strip.parentNode.dataset.message, "101:2", "the strip sits on the marked card");
  assert.equal(toggles()[1].getAttribute("aria-pressed"), "true", "the toggle reflects the mark");
  assert.equal(toggles()[0].getAttribute("aria-pressed"), "false", "other cards stay unmarked");

  // Tapping another card moves the frontier; tapping it again clears it.
  toggles()[0].onclick();
  assert.equal(run('chatColumnState.get("feed").reviewedKey'), "101:3", "the frontier moves");
  assert.equal(feedEl.querySelector(".chat-reviewed-strip").parentNode.dataset.message, "101:3", "the strip follows");
  toggles()[0].onclick();
  assert.equal(run('chatColumnState.get("feed").reviewedKey'), null, "a second tap clears the mark");
  assert.ok(!feedEl.querySelector(".chat-reviewed-strip"), "the strip leaves with the mark");
  density.value = "standard"; density.onchange();

  // The mark survives leaving the screen and coming back, like the rest of the deck state.
  toggles()[2].onclick();
  await run('setScreen("patients", {view: "mcs"})');
  await run('setScreen("chats")');
  const back = byId("timeline").querySelector(".chat-feed");
  assert.equal(back.querySelector(".chat-reviewed-strip")?.parentNode?.dataset.message, "101:1", "the frontier survives the round trip");
  await run('setScreen("patients", {view: "mcs"})');
}

module.exports = [
  direct(checkChatChangeKinds),
  direct(checkChatPatientBrief),
  direct(checkChatFilters),
  direct(checkChatArrangement),
  direct(checkChatTenColumnFlow),
  direct(checkChatVisitFlow),
  direct(checkChatReviewFixes),
  direct(checkChatReviewedMarker),
  direct(checkChatRefreshPatientList),
  direct(checkPublishedChat),
  direct(checkPublishedChatVisitChanges),
  direct(checkFailedChatPollOnReturn),
  direct(checkFoldedChatReconnect),
  direct(checkChatPreviousWindow),
];
