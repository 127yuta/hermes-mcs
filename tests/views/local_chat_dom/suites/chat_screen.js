"use strict";
// The chat screen: cards, identity, new posts, the read window, the loader, replies, the tray and column navigation.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, ioFire, sandbox, content, find, button, tick} = require("../runtime");
const {a1Run} = require("../chat_support");
const {direct} = require("../registry");

async function checkChatScreen() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  const row = (id, project, name, day) => ({project_id: project, message_id: id, patient_name: name,
    posted_at_ts: day, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員"});
  const day = 1793491200;
  const calls = [];
  sandbox.api = async (kind, values) => {
    calls.push([kind, values?.project ?? null, values?.cursor ?? null]);
    if (kind === "chats") return {items: [row(3, 101, "合成 花子", day + 30), row(2, 102, "合成 次郎", day + 20), row(1, 101, "合成 花子", day + 10)], next_cursor: null};
    if (kind === "evidence") return {message: {project_id: values.project, message_id: values.message, body_state: "full",
      body_text: `合成 ${values.message}`, sender_name: "合成 職員", posted_at_ts: day, stored_replies: 0, reply_count: 0}};
    if (kind === "patients") return {items: [], next_cursor: null};
    return {items: [], next_cursor: null};
  };
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
  run('fail(new Error("前の画面の合成エラー"))');
  await run('setScreen("chats", {focusHeading: true})');
  assert.equal(document.activeElement, byId("patient-name"), "the visible heading receives focus after menu navigation");
  assert.equal(run("hc.mode"), "chats");
  assert.equal(byId("error").hidden, true);
  assert.equal(byId("error").textContent, "", "navigation removes the old screen's error");
  assert.equal(document.body.dataset.listKind, "mcs", "the deck keeps the MCS patient list");
  assert.equal(byId("patient-name").textContent, "MCSチャット");
  assert.ok(calls.some(([kind]) => kind === "chats"), "the feed reads the chats route");
  assert.ok(!calls.some(([kind]) => kind === "timeline"), "the feed never opens a single room timeline");
  const timeline = byId("timeline");
  const feedCol = timeline.querySelector(".chat-feed");
  assert.ok(feedCol, "the mixed feed is the permanent first column");
  function checkWarningFocus(column) {
    const focused = document.activeElement;
    const frame = byId("page-head"), height = frame.offsetHeight, previous = run("state.pipeline"), dismissed = run("pipelineDismissed");
    try {
      frame.offsetHeight = 0;
      run('pipelineDismissed = null; state.pipeline = {collection_state: "partial", incomplete_rooms: 1}; syncPipelineBand()');
      const title = column.querySelector(".chat-col-title-button"), close = byId("pipeline-band-close");
      byId("pipeline-band-rooms").focus();
      run('state.pipeline = {collection_state: "failed"}; syncPipelineBand()');
      assert.equal(document.activeElement, title, "a removed warning action returns focus to the visible column title");
      close.focus();
      close.onclick();
      assert.equal(byId("pipeline-band").hidden, true);
      assert.equal(document.activeElement, title, "dismissing the warning skips the clipped page heading");
    } finally {
      frame.offsetHeight = height;
      run("state").pipeline = previous;
      run("value => {pipelineDismissed = value; syncPipelineBand();}")(dismissed);
      focused.focus();
    }
  }
  checkWarningFocus(feedCol);
  assert.match(content(feedCol), /合成 3[\s\S]*合成 2[\s\S]*合成 1/, "posts stay in the newest-first order the server sent");
  assert.equal(feedCol.querySelectorAll(".chat-patient").length, 3, "every feed card names its patient");
  assert.equal(feedCol.querySelectorAll(".date-divider").length, 1, "one day, one divider");
  // The Japan day starts at 15:00 UTC even if this test runner's local clock is already in Japan.
  const clock = run("Date.now"), query = document.querySelectorAll;
  const midnight = Date.parse("2026-11-01T00:00:00+09:00") / 1000;
  const headings = [midnight - 1, midnight, midnight + 16 * 3600, null].map(ts =>
    run("relativeDayHeading")(ts, run("postDay"), "date-divider"));
  try {
    document.querySelectorAll = selector => selector.includes(".date-divider") ? headings : [];
    run(`Date.now = () => ${midnight - 1} * 1000; refreshDayHeadings()`);
    run(`Date.now = () => ${midnight + 86399} * 1000; refreshDayHeadings()`);
    assert.equal(run('chatVisitSince("today")'), midnight);
    assert.match(headings[0].textContent, /^昨日　/);
    assert.match(headings[1].textContent, /^今日　/);
    assert.match(headings[2].textContent, /^今日　/);
    assert.equal(headings[3].textContent, "時刻未取得");
    run(`Date.now = () => ${midnight + 86400} * 1000; refreshDayHeadings()`);
    assert.doesNotMatch(headings[0].textContent, /昨日|今日/);
    assert.match(headings[1].textContent, /^昨日　/);
  } finally {
    document.querySelectorAll = query;
    sandbox.__clock = clock; run("Date.now = __clock; delete globalThis.__clock; refreshDayHeadings()");
  }
  assert.equal(content(feedCol.querySelector(".chat-col-head").firstElementChild).trim(), "すべての患者", "the feed column never takes a patient name");
  assert.equal(params().get("screen"), "chats");
  const invite = feedCol.querySelector(".chat-col-head").querySelector(".chat-invite");
  assert.ok(invite, "the single feed keeps the add button in its heading");

  // The patient banner opens that patient's column beside the feed.
  calls.length = 0;
  const chips = feedCol.querySelectorAll(".chat-patient");
  await chips[1].onclick();
  assert.ok(calls.some(([kind, project]) => kind === "chats" && project === 102), "the banner opens a column for its patient");
  assert.equal(params().get("cols"), "102", "the open columns survive a reload through the hash");
  const col102 = timeline.querySelector('.chat-col[data-project="102"]');
  assert.ok(col102, "the patient column sits in the deck");
  assert.equal(col102.querySelectorAll(".chat-patient").length, 0, "no patient banners inside a patient column");
  assert.ok(col102.querySelector(".chat-col-close"), "a patient column closes");
  assert.match(content(col102.querySelector(".chat-col-head")), /タイムライン/);
  assert.equal(timeline.lastElementChild, invite, "the add button follows the new patient column");

  // The sidebar row toggles a column in this screen, never the patient reader.
  calls.length = 0;
  run('state.patients = [{project_id: 101, patient_name: "合成 花子", message_count: 3}]');
  run("patientList()");
  const rowButton = byId("patients").querySelector(".patient");
  assert.ok(rowButton, "the list renders rows for the deck");
  await rowButton.onclick();
  assert.ok(calls.some(([kind, project]) => kind === "chats" && project === 101), "a list click opens the patient's column");
  assert.ok(!calls.some(([kind]) => kind === "timeline"), "a list click never opens the patient reader");
  assert.equal(rowButton.className, "patient selected", "an open column keeps its row marked");
  assert.equal(params().get("cols"), "102,101", "columns open in click order");

  // Clicking the marked patient again moves to the column; it never closes it.
  calls.length = 0;
  await rowButton.onclick();
  assert.ok(timeline.querySelector('.chat-col[data-project="101"]'), "the second click keeps the column open");
  assert.ok(timeline.querySelector('.chat-col[data-project="102"]'), "other columns stay open");
  assert.equal(params().get("cols"), "102,101", "focusing never rewrites the deck");
  assert.equal(rowButton.className, "patient selected", "the open column keeps its row marked");
  assert.equal(run('chatWorkspace.activeKey'), "p101", "the activation moves focus to the column");

  // Expanding a patient on the phone hides both the page heading and the other columns.
  const columnsMode = sandbox.mobileColumns;
  try {
    sandbox.mobileColumns = () => true;
    run("syncChatMobileVisibility()");
    const selected = timeline.querySelector('.chat-col[data-project="101"]');
    const expand = selected.querySelector(".chat-read-toggle");
    expand.onclick();
    assert.ok(document.body.classList.contains("chat-reading"));
    assert.ok(feedCol.inert && col102.inert && !selected.inert);
    checkWarningFocus(selected);
    expand.onclick();
  } finally {
    sandbox.mobileColumns = columnsMode;
    run("syncChatMobileVisibility()");
  }

  // Only the explicit close control removes a column.
  timeline.querySelector('.chat-col[data-project="101"]').querySelector('.chat-col-close').onclick();
  assert.ok(!timeline.querySelector('.chat-col[data-project="101"]'), "the close control removes the column");
  assert.ok(timeline.querySelector('.chat-col[data-project="102"]'), "other columns stay open");
  assert.equal(params().get("cols"), "102");
  assert.equal(rowButton.className, "patient", "a closed column clears its row mark");
  col102.querySelector('.chat-col-close').onclick();
  assert.equal(params().get("cols"), null);
  assert.ok(!timeline.querySelector('.chat-col[data-project="102"]'));
  assert.equal(invite.parentNode, feedCol.querySelector(".chat-col-head"), "closing the last patient restores the same button");

  // Detail reading opens from a chat card. The deck has no selected patient, so the
  // card's own verified project is the guard; without it the open used to be a no-op.
  assert.equal(run("state.project"), null, "the deck never selects a patient");
  await run("openDetail")({project_id: 101, message_id: 1, body_state: "full", body_text: "合成 1",
    sender_name: "合成 職員", posted_at_ts: day + 10, stored_replies: 0, reply_count: 0});
  assert.match(content(byId("detail-content")), /合成 1/, "detail content renders in the chat deck");
  assert.match(content(byId("detail-position")), /投稿 1/);
  assert.equal(byId("detail-title").textContent, "合成 花子", "a deck detail uses the matching patient's name");
  await run("openDetail")(row(2, 102, "合成 次郎", day + 20));
  assert.equal(byId("detail-title").textContent, "合成 次郎", "a partial list and a nameless evidence read keep the card's own name");
  assert.match(content(byId("detail-position")), /MCS ID 102/);
  assert.match(content(byId("detail-position")), /投稿 2/);
  run("closeDetail()");

  // 「前回の訪問からの変化」: the column reuses the visit sheet's read, and the evidence
  // post opens in the detail reader. hc.enabled is on in this harness.
  const visitPanel = {title: "前回の訪問からの変化", items: [
    {text: "合成の新しい報告", group: "new_report", message_id: 1},
    {text: "合成の編集", group: "edited", message_id: 2}], notes: [], page: 0, pages: 1};
  sandbox.api = async (kind, values) => {
    if (kind === "hc/sheet-brief") {
      assert.equal(values.project, 102, "the column asks by its room, not a ledger patient");
      return {patient_id: 55, mcs: {project_id: 102, kind: "patient_room", since: day},
        data: {section: "changes", panel: visitPanel, snapshot: {generation_id: "g1"}}};
    }
    if (kind === "evidence") return {message: {project_id: values.project, message_id: values.message, body_state: "full",
      body_text: `合成 ${values.message}`, sender_name: "合成 職員", posted_at_ts: day, stored_replies: 0, reply_count: 0}};
    if (kind === "chats") return {items: [row(2, 102, "合成 次郎", day + 20)], next_cursor: null};
    return {items: [], next_cursor: null};
  };
  await chips[1].onclick();
  const col = timeline.querySelector('.chat-col[data-project="102"]');
  const visitToggle = col.querySelector(".chat-visit-toggle");
  assert.ok(visitToggle, "a patient column offers the visit changes");
  visitToggle.onclick();
  assert.match(content(col), /変化を読込んでいます/, "the first open starts the read");
  for (let i = 0; i < 20 && !content(col).includes("合成の新しい報告"); i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.match(content(col), /合成の新しい報告/);
  assert.match(content(col), /合成の編集/);
  const jump = [...col.querySelectorAll("button")].find(node => node.textContent === "根拠の投稿を開く");
  assert.ok(jump, "every change item jumps to its evidence post");
  await jump.onclick();
  assert.match(content(byId("detail-content")), /合成 1/, "the evidence post opens in the detail reader");
  run("closeDetail()");
  col.querySelector(".chat-col-close").onclick();

  // The hash restores the deck; a single-project link opens the same column. A reload
  // drops the in-memory state, so the restored columns read again.
  calls.length = 0;
  sandbox.api = async (kind, values) => {
    calls.push([kind, values?.project ?? null, values?.cursor ?? null]);
    if (kind === "chats") return {items: [row(3, 101, "合成 花子", day + 30), row(2, 102, "合成 次郎", day + 20), row(1, 101, "合成 花子", day + 10)], next_cursor: null};
    if (kind === "patients") return {items: [], next_cursor: null};
    return {items: [], next_cursor: null};
  };
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
  sandbox.location.hash = "#screen=chats&cols=101,102";
  await run("restoreScreenFromHash()");
  assert.equal(run("hc.mode"), "chats");
  assert.ok(calls.some(([kind, project]) => kind === "chats" && project === 101));
  assert.ok(calls.some(([kind, project]) => kind === "chats" && project === 102));
  assert.equal(run("state.project"), null, "the deck never holds a single-patient selection");
  sandbox.location.hash = "#screen=chats&project=101";
  await run("restoreScreenFromHash()");
  assert.ok(timeline.querySelector('.chat-col[data-project="101"]'), "a single-project link opens the column");
  const boardExpand = document.getElementById("board-expand");
  boardExpand.click();
  assert.ok(document.body.classList.contains("board-reading"));
  sandbox.location.hash = "";
  await run('setScreen("patients", {view: "mcs"})');
  assert.equal(document.body.classList.contains("board-reading"), false);
  assert.equal(boardExpand.getAttribute("aria-label"), "本文の表示領域を広げる");
}

async function checkChatChannelIdentity() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  const day = 1793491200;
  const post = (id, project, name) => ({project_id: project, message_id: id, patient_name: name,
    posted_at_ts: day + id, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  // chart 71: rooms 11 (medical) + 22 (patient) — one patient. Room 33 is a different chart
  // with the same patient name; room 44 is a shared facility room with no chart.
  const pair = {project_id: 11, project_ids: [11, 22], patient_name: "合成 あお", message_count: 3};
  const other = {project_id: 33, patient_name: "合成 あお", message_count: 1};
  sandbox.api = async (kind, values) => {
    if (kind === "chats") {
      if (values?.project == null) return {items: [post(4, 11, "合成 あお"), post(3, 22, "合成 あお"), post(2, 33, "合成 あお"), post(1, 44, "合成 施設")], next_cursor: null};
      return {items: [], next_cursor: null};
    }
    if (kind === "patients") return {items: [], next_cursor: null};
    return {items: [], next_cursor: null};
  };
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
  await run('setScreen("chats")');
  const timeline = byId("timeline");
  const feedCol = timeline.querySelector(".chat-feed");
  assert.ok(feedCol, "the feed mounted");

  // The patient list has not loaded yet: the banner for a post in the channel's second
  // room opens a column keyed by that room. Once the chart row arrives, the column migrates
  // to the channel's primary key — the same chart can never appear as two columns.
  const chips = feedCol.querySelectorAll(".chat-patient");
  assert.equal(chips.length, 4, "every feed card names its origin");
  assert.deepEqual(chips.map(chip => chip.querySelector("small").textContent),
    ["MCS ID 11", "MCS ID 22", "MCS ID 33", "MCS ID 44"], "same names and paired rooms retain the exact source ID");
  assert.match(chips[1].getAttribute("aria-label"), /合成 あお、MCS ID 22/);
  assert.match(content(run("chatPatientChip")({project_id: 55})), /MCS ID 55/);
  const text = "合成の長い投稿。".repeat(40);
  const card = run("chatPost")({...post(5, 22, "合成 あお"), body_text: text}, run('chatColumn("feed")'), {feed: true});
  assert.match(content(card.querySelector(".post-end")), /合成 あお[\s\S]*MCS ID 22[\s\S]*原文を閉じる/);
  await chips[1].onclick();
  assert.ok(timeline.querySelector('.chat-col[data-project="22"]'), "before the chart row is known, the column keys by the post's room");
  sandbox.pairRows = [pair, other];
  run("state.patients = pairRows");
  await run("patientList()");
  assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11", "the room-keyed column migrates to the channel primary");
  assert.ok(timeline.querySelector('.chat-col[data-project="11"]'), "the migrated column carries the primary id");
  assert.ok(!timeline.querySelector('.chat-col[data-project="22"]'), "no room-keyed column survives the migration");
  assert.equal(params().get("cols"), "11", "the hash records the stable primary id");

  // Opening either room of the same chart now focuses the one column — never a duplicate.
  await run("openOrFocusChatColumn(22)");
  assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11", "the second room focuses the same column");
  await run("openOrFocusChatColumn(11)");
  assert.equal(run('chatWorkspace.columns.length'), 2, "no duplicate column for the same chart");

  run("shell.openList(true)");
  const listFocus = document.activeElement;
  await run("focusChatColumn(11)");
  assert.equal(document.body.classList.contains("list-open"), true, "a wide drawer stays open for adding more columns");
  assert.equal(document.activeElement, listFocus, "focus stays in the open drawer");
  run("shell.openList(false)");

  // The migrated column closes and reopens through either id without ever duplicating.
  await run("closeChatColumn(11)");
  assert.equal(run('chatWorkspace.columns.join(",")'), "feed", "the migrated column closes by its primary id");
  await run("openOrFocusChatColumn(22)");
  assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11", "reopening either room restores the one column");

  // A same-named post from a different chart is a different person: it never joins the column.
  await chips[2].onclick();
  assert.ok(timeline.querySelector('.chat-col[data-project="33"]'), "the other chart opens its own column");
  assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11,p33", "same names never merge across charts");

  // A shared facility room keeps its own column labeled by the room, never a patient's.
  await chips[3].onclick();
  assert.ok(timeline.querySelector('.chat-col[data-project="44"]'), "the shared room opens as itself");
  assert.equal(run('chatWorkspace.columns.length'), 4, "the shared room never joins a patient column");
  const col44 = timeline.querySelector('.chat-col[data-project="44"]');
  assert.match(content(col44.querySelector(".chat-col-head")), /合成 施設/, "the column is labeled by the room, not a patient");

  // Rows mark by channel: the chart row shows open, the same-named other chart independent.
  const rows = [...byId("patients").querySelectorAll(".patient")];
  const mark = Object.fromEntries(rows.map(row => [row.dataset.project, row.className]));
  assert.equal(mark["11"], "patient open", "the chart row is marked open while its column is open");
  assert.equal(mark["33"], "patient open", "the other chart marks independently once open");
  assert.equal(run("chatWorkspace.activeKey"), "p44", "the last opened room is the selected column, so the rows only show open");

  // The patient grouping counts persons, not rooms: the chart's two rooms are one group,
  // while the same-named other chart and the shared room stay their own groups.
  const viewButton = [...feedCol.querySelectorAll(".chat-feed-view")].find(node => node.textContent === "患者別");
  assert.ok(viewButton, "the feed offers the patient grouping");
  viewButton.onclick();
  const groups = feedCol.querySelectorAll(".chat-group");
  assert.equal(groups.length, 3, "one group per person or place, never per room");
  const merged = [...groups].find(card => content(card).includes("投稿2"));
  assert.ok(merged, "the chart's rooms merge into one group");
  const lines = [...merged.querySelectorAll("button")].find(node => node.textContent === "患者チャットを開く");
  lines.onclick();
  assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11,p33,p44", "the merged group opens the chart column");
  const split = [...groups].filter(card => !content(card).includes("投稿2"));
  assert.equal(split.length, 2, "the other chart and the shared room never merge in");
  assert.ok(split.some(card => content(card).includes("合成 施設")), "the shared room groups under its own name");
  run('setScreen("patients", {view: "mcs"})');
}

async function checkChatNewDiff() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  const day = 1793491200;
  const post = (id, ts, extra = {}) => ({project_id: 101, message_id: id, patient_name: "合成 花子",
    posted_at_ts: ts, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: [], ...extra});
  let items = [post(3, day + 30), post(2, day + 20), post(1, day + 10)];
  sandbox.api = async kind => ({items: kind === "chats" ? items : [], next_cursor: null, replies: []});
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
  await run('setScreen("chats")');
  for (let i = 0; i < 20 && !run('chatColumnState.get("feed").loaded'); i++) await new Promise(resolve => setTimeout(resolve, 0));
  const feedEl = byId("timeline").querySelector(".chat-feed");
  assert.ok(feedEl, "the feed mounted");
  assert.ok(!feedEl.querySelector(".chat-new-pill"), "no pill before anything changes");

  // A refresh with every kind of change: a new post, a new reply, a late-arriving record
  // and an edit. Scrolled away, the pill counts them all by kind.
  run('chatColumnState.get("feed").scrollTop = 200');
  items = [post(6, day + 60), post(5, day + 50, {parent_id: 3}), post(4, day + 5),
    post(3, day + 30, {body_text: "合成 3 編集"}), post(2, day + 20), post(1, day + 10)];
  await run("refreshChatDeck()");
  for (let i = 0; i < 20 && !feedEl.querySelector(".chat-new-pill"); i++) await new Promise(resolve => setTimeout(resolve, 0));
  const pill = feedEl.querySelector(".chat-new-pill");
  assert.ok(pill, "the pill appears after a refresh with news");
  const siblings = [...feedEl.children];
  assert.equal(siblings[siblings.indexOf(pill) + 1], feedEl.querySelector(".chat-col-posts"),
    "a multi-line update sits after the header controls and directly before the reading area");
  assert.match(pill.textContent, /新しい投稿 1件/, "new posts counted");
  assert.match(pill.textContent, /返信 1件/, "replies counted");
  assert.match(pill.textContent, /あとから届いた記録 1件/, "late records counted");
  assert.match(pill.textContent, /編集 1件/, "edits counted");

  // New posts are visible at the top: reading there clears only their kinds, edits stay.
  run('chatColumnState.get("feed").scrollTop = 0');
  feedEl.querySelector(".chat-col-posts").scrollTop = 0;
  // the scroll listener is what clears them; the harness element keeps listeners — dispatch by hand
  feedEl.querySelector(".chat-col-posts").listeners.scroll({});
  const pillAfter = feedEl.querySelector(".chat-new-pill");
  assert.ok(pillAfter, "unseen edits keep the pill");
  assert.ok(!pillAfter.textContent.includes("新しい投稿"), "top-visible kinds clear");
  assert.match(pillAfter.textContent, /編集 1件/, "edits stay until acknowledged");

  // With only edits or late records left, the pill jumps to the first changed card in
  // reading order (here the edit precedes the late record).
  pillAfter.onclick();
  const editedCard = feedEl.querySelector('[data-message="101:3"]');
  assert.ok(editedCard?.scrollOptions, "the pill jumps to the first changed card");
  assert.ok(!feedEl.querySelector(".chat-new-pill"), "acknowledging clears the pill");

  // A refresh without changes never raises the pill.
  await run("refreshChatDeck()");
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.ok(!feedEl.querySelector(".chat-new-pill"), "no diff, no pill");
  run('setScreen("patients", {view: "mcs"})');
}

async function checkChatReadWindow() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  const day = 1793491200;
  const post = (id, ts) => ({project_id: 101, message_id: id, patient_name: "合成 花子",
    posted_at_ts: ts, body_state: "full", body_text: `合成 ${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  // Two pages of history: ids 5..3 with cursor c1, then ids 2..1 with cursor c2 (exhausted
  // only after a third page would follow — c2 stays the live continuation here).
  const pages = {
    first: {items: [post(5, day + 50), post(4, day + 40), post(3, day + 30)], next_cursor: "c1", replies: []},
    second: {items: [post(2, day + 20), post(1, day + 10)], next_cursor: "c2", replies: []},
    third: {items: [], next_cursor: null, replies: []},
  };
  let firstPage = pages.first;
  const cursors = [];
  const savedGeneration = run("state.generation");
  let serverGeneration = "g-synthetic-1";
  run('state.generation = "g-synthetic-1"; pendingSnapshot(null)');
  sandbox.api = async (kind, values) => {
    if (kind === "generation") return {generation_id: serverGeneration, generated_at: 1797000000};
    if (kind !== "chats") return {items: [], next_cursor: null};
    if (!values?.cursor) return firstPage;
    cursors.push(values.cursor);
    return values.cursor === "c1" ? pages.second : pages.third;
  };
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
  await run('setScreen("chats")');
  for (let i = 0; i < 20 && !run('chatColumnState.get("feed").loaded'); i++) await new Promise(resolve => setTimeout(resolve, 0));
  const read = () => run('chatColumnState.get("feed")');
  assert.equal(read().items.length, 3, "the first page loaded");
  const firstCard = read().postsEl.querySelector(".post");
  firstCard.querySelector(".post-original").open = true;

  // Page deeper: the window grows and the continuation cursor advances.
  await run('chatReadColumn(chatColumnState.get("feed"), {page: true})');
  for (let i = 0; i < 20 && read().items.length < 5; i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(read().items.length, 5, "paging extends the window");
  assert.equal(read().postsEl.querySelector(".post"), firstCard, "paging keeps the same card");
  assert.ok(firstCard.querySelector(".post-original").open);
  assert.equal(read().cursor, "c2", "the cursor sits at the window's end");

  // A refresh re-reads the first page only, with one new post at the top. The loaded
  // window and its paging position must survive the replacement.
  firstPage = {items: [post(6, day + 60), post(5, day + 50), post(4, day + 40)], next_cursor: "c1", replies: []};
  await run("refreshChatDeck()");
  for (let i = 0; i < 20 && read().items.length < 6; i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(read().items.length, 6, "the refresh unions instead of discarding deeper pages");
  assert.equal(run('chatColumnState.get("feed").items.map(r => r.message_id).join(",")'), "6,5,4,3,2,1",
    "the union stays in chronological order");
  assert.equal(read().cursor, "c2", "paging continues from the window's end, not the top page");
  assert.ok(!read().exhausted, "the window end is still live");

  // Paging after the refresh consumes the window-end cursor exactly once, with no duplicates.
  await run('chatReadColumn(chatColumnState.get("feed"), {page: true})');
  for (let i = 0; i < 20 && !read().exhausted; i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(cursors.join("|"), "c1|c2", "each continuation cursor is consumed exactly once");
  assert.equal(read().items.length, 6, "no duplicate rows re-enter the window");
  assert.equal(run('chatColumnState.get("feed").items.map(r => r.message_id).join(",")'), "6,5,4,3,2,1",
    "the stream stays whole and ordered");

  // The same in-place refresh on a new snapshot generation: the old window's cursors are void
  // there, so the window is replaced by the new first page and paging follows its cursor; the
  // saved tray of the previous generation is forgotten.
  assert.equal(read().generation, "g-synthetic-1", "the window belongs to the first generation");
  run('chatSavedPosts.set("101:5", chatSaveRef(chatColumnState.get("feed").items[1])); syncChatSavedBadge()');
  firstPage = {items: [post(7, day + 70), post(6, day + 60), post(5, day + 50)], next_cursor: "n1", replies: []};
  // The manual refresh itself is the generation check: the deck adopts the publication it finds,
  // rather than failing every column until the minute timer happens to run.
  serverGeneration = "g-synthetic-2";
  await run("refreshChatDeck()");
  for (let i = 0; i < 20 && read().generation !== "g-synthetic-2"; i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(read().generation, "g-synthetic-2", "the column read the new generation");
  assert.equal(run('chatColumnState.get("feed").items.map(r => r.message_id).join(",")'), "7,6,5",
    "a new generation replaces the window instead of unioning it");
  assert.equal(read().cursor, "n1", "paging continues from the new first page's cursor");
  assert.equal(run("chatSavedPosts.size"), 1, "the saved references outlive the generation; they are checked when opened");
  await run('chatReadColumn(chatColumnState.get("feed"), {page: true})');
  for (let i = 0; i < 20 && !read().exhausted; i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(cursors.join("|"), "c1|c2|n1", "the old generation's cursor is never sent again");

  // A reconnect while the reader is back in a column's history: readingSnapshot cannot see the
  // column's own scroll, so the deck's own check decides. The newer generation waits and the
  // window the reader is in stays; only a column that never loaded would retry by itself.
  const windowBefore = run('chatColumnState.get("feed").items.map(r => r.message_id).join(",")');
  read().postsEl.scrollTop = 200;
  // Only the column's own scroll holds the reader: the screen-wide check sees nothing, so the
  // previous automatic deck refresh would have adopted the new generation here.
  assert.equal(run("readingSnapshot()"), false, "the screen-wide check cannot see the column's scroll");
  assert.equal(run("chatReadingHistory()"), true, "the deck's own check sees it");
  serverGeneration = "g-synthetic-3";
  run("connectionFailed(true); connectionRestored(); afterReconnect(true)");
  for (let i = 0; i < 20; i++) await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(run("pendingSnapshotGeneration?.generation_id"), "g-synthetic-3", "the reconnect probed and found the newer generation");
  assert.equal(read().generation, "g-synthetic-2", "a reconnect does not adopt a generation under a reader in history");
  assert.equal(run('chatColumnState.get("feed").items.map(r => r.message_id).join(",")'), windowBefore,
    "the window the reader is in stays after a reconnect");
  read().postsEl.scrollTop = 0;
  run("hideConnectionBand(); connection.recovery = null; pendingSnapshot(null)");
  run('setScreen("patients", {view: "mcs"})');
  run("state.generation = " + JSON.stringify(savedGeneration));
}

// The column loader: at most three reads at once, waiting reads ranked selected → in view →
// near, hidden columns never read, replaced or closed reads never drawn (the harness has no
// AbortController, so only the read token can tell), failures retried without a stuck queue.
async function checkChatLoader() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const saved = {api: sandbox.api, mobileColumns: sandbox.mobileColumns, ioIntersects: sandbox.ioIntersects,
    IntersectionObserver: sandbox.IntersectionObserver};
  const flush = async () => {for (let i = 0; i < 30; i++) await tick();};
  const day = 1793491200;
  const post = (id, project) => ({project_id: project, message_id: id, patient_name: `合成 ${project}`,
    posted_at_ts: day + id, body_state: "full", body_text: `合成 ${project}-${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  const pending = [];
  const asked = [];
  sandbox.api = (kind, values) => {
    if (kind !== "chats") return Promise.resolve({items: [], next_cursor: null});
    asked.push(values?.project ?? "feed");
    return new Promise((resolve, reject) => pending.push({project: values?.project ?? "feed", values: {...values}, resolve, reject}));
  };
  const answer = async (project, items = null, error = null) => {
    const at = pending.findIndex(entry => entry.project === project);
    assert.ok(at >= 0, `a read for ${project} is out`);
    const [entry] = pending.splice(at, 1);
    if (error) entry.reject(error);
    else entry.resolve({items: items ?? [post(1, project === "feed" ? 101 : project)], next_cursor: null, replies: []});
    await flush();
  };
  const drain = async () => {while (pending.length) await answer(pending[0].project);};
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const fresh = () => {
    run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []; chatReadStats.requests = 0; chatReadStats.peak = 0');
    asked.length = 0;
  };
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  try {
    // PC, ten restored patient columns: feed, 101, 102 and 104 are in view, 103 is only near
    // (inside the prefetch margin), 105..110 are far away.
    const inView = new Set(["feed", "p101", "p102", "p104"]), near = new Set([...inView, "p103"]);
    sandbox.ioIntersects = (target, options) => (options.rootMargin === "0px" ? inView : near).has(target.dataset.chatKey);
    fresh();
    sandbox.location.hash = "#screen=chats&cols=" + Array.from({length: 10}, (_, i) => 101 + i).join(",");
    await run("restoreScreenFromHash()");
    await flush();
    assert.equal(run("chatWorkspace.columns.length"), 11, "every restored column has its frame");
    assert.deepEqual(asked, ["feed", 101, 102], "three reads start, in deck order");
    assert.equal(run("chatReadStats.peak"), 3, "never more than three at once");
    assert.equal(run("chatReadQueue.length"), 2, "the near and the in-view column wait");
    // A free slot goes to the in-view column before the merely near one, although it queued later.
    await answer("feed");
    assert.deepEqual(asked.slice(3), [104], "in view outranks near");
    // Selecting a far column puts it ahead of everything that waits.
    run('setActiveChatColumn("p107")');
    assert.equal(asked.length, 4, "a selection does not exceed the limit");
    await answer(101);
    assert.deepEqual(asked.slice(4), [107], "the selected column reads first");
    await drain();
    assert.deepEqual(asked.map(String).sort(), ["101", "102", "103", "104", "107", "feed"],
      "far columns never read: restored frames are not requests");
    assert.equal(run("chatReadStats.requests"), 6, "the counter matches the requests sent");
    assert.equal(run("chatReadStats.peak"), 3);
    assert.equal(run("chatReadsActive"), 0, "no slot is left taken");
    // Scrolling a far column near reads it; a later callback for a replaced element is ignored.
    const far = col("p108");
    ioFire(far, true);
    await flush();
    assert.equal(asked.at(-1), 108, "a column coming near reads");
    await answer(108);
    assert.equal(run('chatColumnState.get("p108").loaded'), true);

    // 「更新」: shown columns read again at once; a hidden one only takes a mark and reads when shown.
    ioFire(far, false);
    asked.length = 0;
    await run("refreshChatDeck()");
    await flush();
    assert.ok(!asked.includes(108), "a hidden column does not re-read on refresh");
    assert.ok(!asked.includes(109), "a never-read hidden column stays unread");
    assert.equal(col("p108").dataset.stale, "true", "the hidden column carries the refresh mark");
    assert.ok(asked.includes("feed") && asked.includes(101), "shown columns re-read");
    await drain();
    ioFire(col("p108"), true);
    await flush();
    assert.equal(asked.at(-1), 108, "the marked column reads when shown");
    assert.equal(col("p108").dataset.stale, undefined, "the mark clears when the read starts");
    await drain();

    // A replaced read answering late is never drawn, even without AbortController.
    assert.equal(run("globalThis.AbortController"), undefined, "the harness has no AbortController");
    run('chatReadColumn(chatColumnState.get("p101"), {restart: true})');
    run('chatReadColumn(chatColumnState.get("p101"), {restart: true})');
    await flush();
    const [older, newer] = pending.filter(entry => entry.project === 101);
    assert.ok(older && newer, "both reads went out");
    pending.splice(pending.indexOf(newer), 1);
    newer.resolve({items: [post(9, 101)], next_cursor: null, replies: []});
    await flush();
    pending.splice(pending.indexOf(older), 1);
    older.resolve({items: [post(5, 101)], next_cursor: null, replies: []});
    await flush();
    assert.ok(!run('chatColumnState.get("p101").items.some(row => row.message_id === 5)'), "the late, replaced answer is discarded");
    assert.ok(run('chatColumnState.get("p101").items.some(row => row.message_id === 9)'), "the current answer stays");
    assert.equal(run("chatReadsActive"), 0, "both slots came back");

    // Closing a column mid-read: its state is dropped and the late answer never revives it.
    run('globalThis.closedState = chatColumnState.get("p102")');
    run('chatReadColumn(closedState, {restart: true})');
    await flush();
    run("closeChatColumn(102)");
    assert.equal(run('chatColumnState.has("p102")'), false, "closing drops the column's state");
    await answer(102, [post(7, 102)]);
    assert.equal(run('chatColumnState.has("p102")'), false, "the late answer never recreates the state");
    assert.ok(!run('closedState.items.some(row => row.message_id === 7)'), "a closed column's late answer is discarded");

    // One column failing leaves the others and the queue alone; its retry reads again.
    run('chatReadColumn(chatColumnState.get("p103"), {restart: true})');
    run('chatReadColumn(chatColumnState.get("p104"), {restart: true})');
    await flush();
    await answer(103, null, Object.assign(new Error("合成 失敗"), {code: "read_timeout"}));
    await answer(104, [post(8, 104)]);
    assert.ok(run('chatColumnState.get("p104").items.some(row => row.message_id === 8)'), "the other column continues");
    assert.equal(run("chatReadsActive"), 0, "a failure frees its slot");
    const retry = find(col("p103"), node => node.tagName === "button" && /もう一度/.test(node.textContent));
    assert.ok(retry, "the failed column offers a retry");
    asked.length = 0;
    retry.onclick();
    await flush();
    assert.deepEqual(asked, [103], "the retry reads the failed column again");
    await answer(103, [post(6, 103)]);
    assert.ok(run('chatColumnState.get("p103").items.some(row => row.message_id === 6)'), "the retry fills the column");

    // A scope switch while a read is out: the old scope's rows are never drawn; the column
    // reads again in the new scope.
    run('chatReadColumn(chatColumnState.get("feed"), {restart: true})');
    await flush();
    asked.length = 0;
    run("hc.actor = 7");
    await answer("feed", [post(4, 199)]);
    assert.ok(!run('chatColumnState.get("feed").items.some(row => row.project_id === 199)'), "an answer from the previous scope is not drawn");
    assert.deepEqual(asked, ["feed"], "the column reads again in the new scope");
    await drain();
    run("hc.actor = null");
    await drain();
    await run('setScreen("patients", {view: "mcs"})');

    // Mobile: only the selected column reads. Fast A → B → A never duplicates a read, and a
    // waiting read for a column switched away from is dropped, not sent later.
    sandbox.ioIntersects = () => true;
    sandbox.mobileColumns = () => true;
    fresh();
    sandbox.location.hash = "#screen=chats&cols=201,202,203,204";
    await run("restoreScreenFromHash()");
    await flush();
    assert.deepEqual(asked, ["feed"], "mobile restores frames and reads only the selected column");
    run('setActiveChatColumn("p201")');
    run('setActiveChatColumn("p202")');
    run('setActiveChatColumn("p201")');
    await flush();
    assert.deepEqual(asked, ["feed", 201, 202], "A → B → A reads each column once");
    run('setActiveChatColumn("p203")');
    await flush();
    assert.equal(asked.length, 3, "a fourth column waits for a slot");
    run('setActiveChatColumn("p204")');
    await flush();
    assert.equal(run('Boolean(chatColumnState.get("p203").queued)'), false, "the column switched away from leaves the queue");
    await answer("feed");
    assert.deepEqual(asked.slice(3), [204], "the free slot goes to the selected column only");
    await drain();
    assert.ok(!asked.includes(203), "the dropped read is never sent");
    run('setActiveChatColumn("p203")');
    await flush();
    assert.equal(asked.at(-1), 203, "selecting it again reads it");
    await drain();
    assert.ok(run("chatReadStats.peak") <= 3);
    // The header refresh only queues the mobile column. A failed draw still needs the retry.
    run('connectionFailed(true); connectionRestored(); pageDrafts.set("demo", true); afterReconnect(true); pageDrafts.delete("demo")');
    const recovered = byId("connection-band");
    assert.match(content(recovered), /接続が戻りました/);
    await run("refreshChatDeck()");
    await flush();
    await answer(203, null, new Error("synthetic read error"));
    assert.equal(recovered.hidden, false, "a failed read leaves the recovery action available");
    await run("refreshChatDeck()");
    await flush();
    assert.equal(recovered.hidden, false, "queuing a refresh is not a successful read");
    await answer(203, [post(30, 203)]);
    assert.equal(recovered.hidden, true, "refreshing the visible column retires the banner");
    await run('setScreen("patients", {view: "mcs"})');

    fresh();
    sandbox.location.hash = "#screen=chats&cols=201,202,203";
    await run("restoreScreenFromHash()");
    for (const key of ["p201", "p202", "p203"]) run(`setActiveChatColumn("${key}")`);
    assert.ok(run('chatColumnState.get("p203").queued'));
    await run('setScreen("patients", {view: "mcs"})');
    assert.equal(run('chatColumnState.get("p203").queued'), false);
    await drain();
    assert.deepEqual(asked, ["feed", 201, 202], "leaving cancels the unsent mobile column");
    await run('setScreen("chats")');
    await drain();
    assert.deepEqual(asked, ["feed", 201, 202, 203], "return reads only the missing selection");
    await run('setScreen("patients", {view: "mcs"})');

    // A PC without IntersectionObserver reads the columns it shows, three at a time.
    sandbox.mobileColumns = saved.mobileColumns;
    sandbox.IntersectionObserver = undefined;
    fresh();
    sandbox.location.hash = "#screen=chats&cols=301,302,303";
    await run("restoreScreenFromHash()");
    await flush();
    assert.deepEqual(asked, ["feed", 301, 302], "visible columns read without an observer");
    await drain();
    assert.deepEqual(asked, ["feed", 301, 302, 303], "every deck column reads in turn");
    assert.equal(run("chatReadStats.peak"), 3);
  } finally {
    await drain();
    Object.assign(sandbox, saved);
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// Replies past the first window page separately (replies_cursor → replies_next_cursor): the
// parents' cursor never moves, merged rows never repeat, the reader stays on the same post
// when older replies land above it, a deleted root is named as deleted, and an older server
// without the key keeps the truncation note and offers no button.
async function checkChatRepliesContinuation() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const saved = sandbox.api;
  const flush = async () => {for (let i = 0; i < 30; i++) await tick();};
  const day = 1793491200;
  const base = {project_id: 101, patient_name: "合成 花子", body_state: "full", sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []};
  const parent = id => ({...base, message_id: id, posted_at_ts: day + id * 10, body_text: `合成の親 ${id}`});
  const replyRow = (id, ts, card = {sender_name: "合成 職員", snippet: "合成の返信先", posted_at_ts: day, body_state: "full"}) =>
    ({...base, message_id: id, parent_id: 3, posted_at_ts: day + ts, body_text: `合成の返信 ${id}`, reply_card: card});
  let respond = null;
  const asked = [];
  sandbox.api = async (kind, values) => {
    if (kind !== "chats") return {items: [], next_cursor: null};
    asked.push({cursor: values?.cursor ?? null, replies_cursor: values?.replies_cursor ?? null});
    return respond(values || {});
  };
  const original = Element.prototype.getBoundingClientRect;
  try {
    const firstPage = {items: [parent(10), parent(9), parent(8)], next_cursor: "c1",
      replies: [replyRow(50, 95), replyRow(51, 85, {sender_name: "合成 職員", snippet: "合成の消えた本文", posted_at_ts: day, body_state: "deleted"})],
      replies_truncated: true, replies_next_cursor: "r1"};
    respond = () => firstPage;
    run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
    run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
    sandbox.location.hash = "";
    await run('setScreen("chats")');
    await flush();
    const feedEl = () => byId("timeline").querySelector(".chat-feed");
    const ids = () => run('chatColumnState.get("feed").items.map(row => row.message_id).join(",")');
    assert.equal(ids(), "10,50,9,51,8", "first-page replies merge by their own time");
    const button = () => feedEl().querySelector(".chat-replies-more");
    assert.ok(button() && !button().hidden, "a truncated window offers the earlier replies");
    assert.equal(button().textContent, "以前の返信を表示");
    assert.match(content(feedEl().querySelector(".chat-replies-note")), /以前の返信は、読み込むと/, "the note says where earlier replies land");
    const deleted = feedEl().querySelector('[data-message="101:51"]');
    assert.match(content(deleted), /削除された投稿への返信です/, "a deleted root is named as deleted");
    assert.ok(!content(deleted).includes("合成の消えた本文"), "the deleted root's text is not repeated");
    assert.ok(!content(deleted).includes("返信先の本文は未取得"), "a deleted root is not called unfetched");

    // Layout stub: cards stack 100px apart inside the column's scroll port.
    Element.prototype.getBoundingClientRect = function () {
      if (this.className.split(" ").includes("chat-col-posts")) return {top: 0, bottom: 600};
      const posts = this.closest(".chat-col-posts");
      if (!posts || !this.className.split(" ").includes("post")) return {top: 0, bottom: 0};
      const at = posts.querySelectorAll(".post").indexOf(this);
      return {top: at * 100 - posts.scrollTop, bottom: at * 100 + 100 - posts.scrollTop};
    };
    const postsEl = feedEl().querySelector(".chat-col-posts");
    postsEl.scrollTop = 250;
    run('chatColumnState.get("feed").scrollTop = 250');
    const anchorTop = () => feedEl().querySelector('[data-message="101:9"]').getBoundingClientRect().top;
    assert.equal(anchorTop(), -50, "the reader sits inside post 9");

    // Earlier replies: one lands above the reader, one repeats a row the column holds.
    respond = values => {
      assert.equal(values.replies_cursor, "r1", "the replies page asks with the replies cursor");
      assert.equal(values.cursor, undefined, "the replies page never sends the parents' cursor");
      return {items: [], next_cursor: null, replies: [replyRow(52, 97), replyRow(50, 95)], replies_next_cursor: "r2"};
    };
    button().onclick();
    await flush();
    assert.equal(ids(), "10,52,50,9,51,8", "the earlier reply merges once, in time order");
    assert.equal(run('chatColumnState.get("feed").cursor'), "c1", "the parents' cursor stays where it was");
    assert.equal(run('chatColumnState.get("feed").repliesCursor'), "r2", "the replies cursor advances");
    assert.equal(anchorTop(), -50, "the reader stays on the same post after rows land above it");

    // Paging parents keeps the replies position; the parents' page carries no replies.
    respond = values => {
      assert.equal(values.cursor, "c1");
      assert.equal(values.replies_cursor, undefined, "a parent page never sends the replies cursor");
      return {items: [parent(7)], next_cursor: null, replies: [], replies_next_cursor: null};
    };
    feedEl().querySelector(".chat-more").onclick();
    await flush();
    assert.equal(ids(), "10,52,50,9,51,8,7");
    assert.equal(run('chatColumnState.get("feed").repliesCursor'), "r2", "parent paging leaves the replies cursor");
    assert.ok(!button().hidden, "earlier replies are still offered");

    // The last replies page ends the continuation: no button, no note.
    respond = () => ({items: [], next_cursor: null, replies: [replyRow(53, 60)], replies_next_cursor: null});
    button().onclick();
    await flush();
    assert.equal(ids(), "10,52,50,9,51,8,7,53", "the last replies page lands in time order");
    assert.ok(button().hidden, "an exhausted continuation hides the button");
    assert.ok(!feedEl().querySelector(".chat-replies-note"), "and drops the note");
    // A refresh re-reads the first page; the reader's exhausted replies position survives.
    respond = () => firstPage;
    await run("refreshChatDeck()");
    await flush();
    assert.ok(button().hidden, "a refresh does not reopen replies already read to the end");
    delete Element.prototype.getBoundingClientRect;

    // A replies cursor from another generation keeps the loaded posts and asks for 「更新」, which
    // restarts the column from its first page (A1-2).
    run('chatColumnState.clear()');
    await run('setScreen("patients", {view: "mcs"})');
    await run('setScreen("chats")');
    await flush();
    assert.ok(!button().hidden);
    asked.length = 0;
    respond = values => {
      if (values.replies_cursor) throw Object.assign(new Error("合成 世代違い"), {code: "cursor_scope_or_generation_changed"});
      return firstPage;
    };
    button().onclick();
    await flush();
    assert.deepEqual(asked, [{cursor: null, replies_cursor: "r1"}], "a stale replies cursor reads nothing more on its own");
    assert.equal(ids(), "10,50,9,51,8", "the loaded posts stay");
    assert.ok(button().hidden, "the void replies cursor is not offered again");
    assert.match(content(feedEl().querySelector(".chat-window-moved")), /「更新」を押してください/);
    respond = () => firstPage;
    await run("refreshChatDeck()");
    await flush();
    assert.equal(run('chatColumnState.get("feed").repliesCursor'), "r1", "the refreshed first page sets the continuation again");
    assert.equal(feedEl().querySelector(".chat-window-moved"), null, "the note leaves after the refresh");

    // An older server: truncation without the continuation key keeps the note, no button.
    run('chatColumnState.clear()');
    respond = () => ({items: [parent(10)], next_cursor: null, replies: [replyRow(50, 95)], replies_truncated: true});
    await run('setScreen("patients", {view: "mcs"})');
    await run('setScreen("chats")');
    await flush();
    assert.ok(button().hidden, "no continuation button without the key");
    assert.match(content(feedEl().querySelector(".chat-replies-note")), /古い返信はここに並びきらない/, "the truncation note stays");
    const quote = feedEl().querySelector('[data-message="101:50"]');
    assert.match(content(quote), /合成の返信先/, "a live root still quotes its opening");
  } finally {
    if (original) Element.prototype.getBoundingClientRect = original;
    else delete Element.prototype.getBoundingClientRect;
    sandbox.api = saved;
    await run('setScreen("patients", {view: "mcs"})');
  }
}

async function checkChatSavedTray() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api, generation: run("state.generation")};
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('state.generation = "g-tray-1"; pendingSnapshot(null)');
  const day = 1793491200;
  // Chart A has two rooms (101 medical, 102 patient side); 103 is another person with the same
  // name; 104 is a facility's shared room.
  const names = {101: "合成 花子", 102: "合成 花子", 103: "合成 花子", 104: "合成 施設"};
  const post = (id, project) => ({project_id: project, message_id: id, parent_id: null, patient_name: names[project],
    posted_at_ts: day + id, body_state: "full", body_text: `合成の本文 ${id}`, sender_name: "合成 職員", profession: "看護師",
    change_observed_at: null, deleted_observed_at: null,
    summary_lines: [], summary_zones: [{key: "condition", label: "🩺", total: 1, items: [{text: `状態 ${id}`}]}],
    confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  sandbox.trayRows = [
    {project_id: 101, project_ids: [101, 102], patient_name: names[101], message_count: 2},
    {project_id: 103, patient_name: names[103], message_count: 1},
    {project_id: 104, patient_name: names[104], is_group: true, group_name: "合成 施設", message_count: 1}];
  // What a fresh read of each post returns now; an Error is a refused read.
  const current = {"101:1": post(1, 101), "102:2": post(2, 102), "103:3": post(3, 103), "104:4": post(4, 104), "101:5": post(5, 101)};
  const evidence = [];
  sandbox.api = async (kind, values) => {
    // A patient column reads only its own rooms, as the server answers.
    if (kind === "chats") {
      const rows = [post(5, 101), post(4, 104), post(3, 103), post(2, 102), post(1, 101)];
      return {items: values?.project ? rows.filter(row => row.project_id === Number(values.project)) : rows, next_cursor: null, replies: []};
    }
    if (kind === "evidence") {
      evidence.push(`${values.project}:${values.message}`);
      const answer = current[`${values.project}:${values.message}`];
      if (answer instanceof Error) throw answer;
      return {message: {...answer}};
    }
    return {items: [], next_cursor: null};
  };
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; state.chatCols = []; chatSavedPosts.clear()');
  try {
    await run('setScreen("chats")');
    run("state.patients = trayRows.map(row => ({...row})); patientList()");
    await flush();
    const feedEl = byId("timeline").querySelector(".chat-feed");
    const save = key => feedEl.querySelectorAll(".chat-save").find(node => node.dataset.key === key);
    const tray = () => byId("chat-tray");
    const row = key => tray().querySelector(`.chat-tray-row[data-key="${key}"]`);
    const pick = key => row(key).querySelector(".chat-tray-pick");
    const opener = feedEl.querySelector(".chat-saved-open");
    const openTray = async () => {opener.focus(); opener.onclick(); await flush();};

    // Saving keeps a reference only: no text, no name.
    for (const key of ["101:1", "102:2", "103:3", "104:4"]) save(key).onclick();
    assert.equal(run("chatSavedPosts.size"), 4, "saves register in memory");
    assert.equal(save("101:1").getAttribute("aria-pressed"), "true", "the toggle reflects the state");
    assert.deepEqual(Object.keys(run('chatSavedPosts.get("101:1")')).sort(), ["changedAt", "generation", "message", "parent", "project", "savedAt"],
      "a saved post is a reference: room, post, parent, generation and the observed-change mark");
    assert.doesNotMatch(run("JSON.stringify([...chatSavedPosts.values()])"), /合成/, "no text or name is kept");
    assert.match(content(opener), /保存 4/, "the opener counts the saved posts");

    const normal = sandbox.api;
    let delayed;
    sandbox.api = (kind, values) => kind === "evidence" && values.message === 1
      ? new Promise(resolve => {delayed = resolve;}) : normal(kind, values);
    await openTray();
    assert.ok(pick("102:2"), "a slow post does not hide the other checked posts");
    assert.match(content(row("101:1")), /確かめています/);
    delayed({message: current["101:1"]}); await flush();
    assert.ok(pick("101:1"));
    run("closeChatSavedTray()");
    const heldReads = [];
    sandbox.api = kind => kind === "evidence" ? new Promise(resolve => heldReads.push(resolve)) : normal(kind);
    await openTray();
    assert.equal(heldReads.length, 3);
    run("closeChatSavedTray()");
    for (const done of heldReads) done({message: null});
    await flush();
    assert.equal(heldReads.length, 3, "closing stops the remaining reads");
    sandbox.api = normal;
    evidence.length = 0;

    // Every opening reads each reference again; the tray says how long saves live.
    await openTray();
    assert.deepEqual([...evidence].sort(), ["101:1", "102:2", "103:3", "104:4"], "opening the tray reads every saved post again");
    assert.match(content(tray()), /このタブだけ[\s\S]*閉じると消え/, "the tray says the saves live in this tab only");
    assert.match(content(row("101:1")), /合成 花子[\s\S]*合成 職員[\s\S]*状態 1/, "rows show the patient, the sender and the zone line");
    const compare = tray().querySelector(".chat-tray-compare");
    assert.equal(compare.hidden, false);
    assert.equal(compare.disabled, true, "comparison needs two picks");
    // Only two posts of one patient's own chat compare: rooms of one chart yes; a same-named other
    // person or a facility's shared room no.
    pick("101:1").onclick(); pick("103:3").onclick();
    assert.equal(compare.disabled, true, "a same-named other person never compares");
    assert.match(content(tray()), /比較できません/, "the tray says why");
    pick("103:3").onclick(); pick("104:4").onclick();
    assert.equal(compare.disabled, true, "a facility's shared room never compares");
    pick("104:4").onclick(); pick("102:2").onclick();
    assert.equal(compare.disabled, false, "the two rooms of one chart compare");
    evidence.length = 0;
    compare.onclick();
    await flush();
    const dialog = byId("chat-compare");
    assert.ok(dialog?.isConnected, "the comparison opens");
    assert.deepEqual([...evidence].sort(), ["101:1", "102:2"], "the comparison reads both posts again");
    const cards = dialog.querySelectorAll(".chat-compare-card");
    assert.equal(cards.length, 2, "two cards side by side");
    assert.match(content(cards[0]), /元の部屋: MCS ID 101[\s\S]*合成の本文 1/, "each card names its room and leads with the text");
    assert.match(content(cards[1]), /元の部屋: MCS ID 102/);
    for (const card of cards) {
      assert.ok(card.querySelector(".chat-compare-original"), "each card opens the original post");
      assert.ok(card.querySelector(".chat-compare-column"), "and the room's column");
    }
    dialog.querySelector(".chat-switcher-close").onclick();
    assert.equal(document.activeElement, opener, "closing the comparison returns focus to where the tray was opened");

    // A side that no longer holds is not compared; the valid side shows alone with the reason.
    await openTray();
    pick("101:1").onclick(); pick("102:2").onclick();
    current["102:2"] = {...post(2, 102), body_state: "deleted", body_text: null};
    tray().querySelector(".chat-tray-compare").onclick();
    await flush();
    assert.equal(byId("chat-compare").querySelectorAll(".chat-compare-card").length, 1, "only the valid side is shown");
    assert.match(content(byId("chat-compare")), /削除された投稿/, "the other side says why");
    run("closeChatCompare()");

    // An old observation time can survive a second edit, for example when the collector clock goes back.
    const snapshot = {...post(1, 101), change_observed_at: day, source_hash: "a".repeat(64)};
    const savedRef = run("chatSaveRef")(snapshot);
    current["101:1"] = {...snapshot, body_text: "合成の再変更", source_hash: "b".repeat(64)};
    assert.match((await run("chatResolveSaved")(savedRef)).problem || "", /変更されたため/);
    current["101:1"] = snapshot;
    assert.equal((await run("chatResolveSaved")(savedRef)).problem, undefined);

    // An edit, a deletion and a refused read mark the references unusable without old text.
    current["101:1"] = {...post(1, 101), change_observed_at: day + 99, body_text: "合成の新しい本文 1"};
    current["103:3"] = Object.assign(new Error("合成の拒否"), {code: "project_not_allowed"});
    await openTray();
    assert.match(content(row("101:1")), /変更されたため/, "an edited post asks to be checked again");
    assert.equal(pick("101:1"), null, "an edited post cannot be picked");
    assert.match(content(row("102:2")), /削除された投稿/);
    assert.match(content(row("103:3")), /閲覧範囲の外/, "a refused read is out of scope");
    assert.doesNotMatch(content(tray()), /合成の本文 2|合成の本文 3/, "no old text of an unusable post shows");
    assert.ok(pick("104:4").hidden, "only one valid post remains");
    assert.ok(tray().querySelector(".chat-tray-compare").hidden);
    assert.equal(tray().querySelector(".chat-tray-hint").textContent, "");

    // 「すべて外す」 empties the tray.
    tray().querySelector(".chat-tray-clear").onclick();
    assert.equal(run("chatSavedPosts.size"), 0, "clearing all drops every reference");
    assert.match(content(opener), /^[\s\S]*保存[\s\S]*$/);
    assert.doesNotMatch(content(opener), /保存 \d/, "the opener follows");
    run("closeChatSavedTray()");
    assert.equal(run("activeDialogs.size"), 0, "the tray does not leak as a modal");

    // A new generation keeps the references; closing the patient's column drops that patient's.
    current["101:1"] = post(1, 101); current["103:3"] = post(3, 103);
    for (const key of ["101:5", "103:3"]) save(key).onclick();
    await openTray();
    run('pendingSnapshot({generation_id: "g-tray-2", generated_at: "2026-11-07T00:00:00Z"})');
    await run("refreshChatDeck()");
    await flush();
    assert.equal(run("chatSavedPosts.size"), 2, "a new generation keeps the saved references");
    assert.ok(!tray()?.isConnected, "an open tray closes on a new generation");
    await run("openOrFocusChatColumn(101)");
    await flush();
    run("closeChatColumn(101)");
    assert.deepEqual([...run("[...chatSavedPosts.keys()]")], ["103:3"], "closing a column drops its patient's saves");
  } finally {
    sandbox.api = saved.api;
    run('closeChatSavedTray(); closeChatCompare(); chatSavedPosts.clear(); pendingSnapshot(null)');
    run("state.generation = " + JSON.stringify(saved.generation));
    await run('setScreen("patients", {view: "mcs"})');
  }
}


// Column navigation and reading state (#1061-#1063). Re-selecting an open column moves focus
// to its heading and reads nothing again; the list tells open from selected; a changed room
// set reads again; closing forgets the column and moves right → left → feed; patient and
// refused links; the phone switcher (すべて・開いている・患者検索); the reading position
// restored by post across a new generation (at most three pages, then an honest note, and a
// manual scroll stops it); and the forgetting of state on an operator, scope or generation change.
async function checkChatColumnNavigation() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  const saved = {api: sandbox.api, mobileColumns: sandbox.mobileColumns, generation: run("state.generation")};
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const day = 1793491200;
  const names = {101: "合成 花子", 102: "合成 次郎", 103: "合成 三郎"};
  const post = (id, project = 101) => ({project_id: project, message_id: id, patient_name: names[project] || "合成 施設",
    posted_at_ts: day + id, body_state: "full", body_text: `合成 ${project}-${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  const rows = {
    101: {project_id: 101, patient_name: names[101], station_name: "合成 ステーション", message_count: 3},
    102: {project_id: 102, patient_name: names[102], message_count: 2},
    103: {project_id: 103, patient_name: names[103], group_name: "合成 施設", message_count: 1},
  };
  sandbox.navRows = Object.values(rows);
  // Every chats read is recorded as "project|cursor". serve() answers it: an object at once,
  // an Error as a rejection, null holds it for the check to answer.
  const asked = [], held = [], searched = [], visits = [];
  const plain = values => ({items: [post(1, values.project ?? 101)], next_cursor: null, replies: []});
  let serve = plain;
  sandbox.api = (kind, values) => {
    if (kind === "patients") {
      searched.push(values?.q ?? null);
      return Promise.resolve({items: Object.values(rows).filter(row => !values?.q || row.patient_name.includes(values.q)), next_cursor: null});
    }
    if (kind === "hc/scope") return Promise.resolve({scope: values.scope, patients: [], projects: [101]});
    // 「前回の訪問からの変化」 reads wait for the check to answer them.
    if (kind === "hc/sheet-brief") return new Promise(resolve => visits.push({project: values.project, resolve}));
    if (kind !== "chats") return Promise.resolve({items: [], next_cursor: null});
    asked.push(`${values?.project ?? "feed"}|${values?.cursor ?? ""}`);
    const answer = serve(values || {});
    if (answer instanceof Error) return Promise.reject(answer);
    if (answer) return Promise.resolve(answer);
    return new Promise((resolve, reject) => held.push({values: {...values}, resolve, reject}));
  };
  const reads = project => asked.filter(entry => entry.startsWith(`${project}|`));
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const head = key => col(key).querySelector(".chat-col-title-button");
  const rowOf = project => byId("patients").querySelector(`.patient[data-project="${project}"]`);
  const sheet = () => document.body.querySelector(".chat-switcher");
  // Showing the screen reloads the patient list through another route; the check puts its rows back.
  const open = async hash => {
    sandbox.location.hash = hash;
    await run("restoreScreenFromHash()");
    run("state.patients = navRows.map(row => ({...row})); patientList()");
    await flush();
  };
  // Layout for the reading anchor: the posts port starts at 100px, every card is 50px tall.
  Element.prototype.getBoundingClientRect = function () {
    if (this.className.split(" ").includes("chat-col-posts")) return {top: 100, bottom: 600};
    const posts = this.closest(".chat-col-posts");
    if (!posts) return {top: 0, bottom: 0};
    const top = 100 + posts.querySelectorAll(".post").indexOf(this) * 50 - posts.scrollTop;
    return {top, bottom: top + 50};
  };
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('state.generation = "g-nav-1"; pendingSnapshot(null)');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.deckLeft = 0; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear()');
  try {
    // A link lists its columns in any order; the deck and the hash keep that order.
    await open("#screen=chats&cols=103,101,102");
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p103,p101,p102", "a link's column order is kept as written");
    assert.equal(params().get("cols"), "103,101,102", "the hash keeps the same order");
    assert.match(content(head("p101")), /合成 花子[\s\S]*MCS ID 101 · 合成 ステーション/, "the heading names the MCS id and the station");
    assert.match(content(head("p103")), /合成 三郎[\s\S]*MCS ID 103 · 合成 施設/, "and the facility");

    // Ten alternations between open columns: selection and heading focus, no read again.
    const before = asked.length;
    for (let i = 0; i < 10; i++) {
      const project = i % 2 ? 102 : 101;
      await rowOf(project).onclick();
      assert.equal(run("chatWorkspace.activeKey"), `p${project}`, "the row selects its open column");
      assert.equal(document.activeElement, head(`p${project}`), "focus lands on the column's heading button");
    }
    await flush();
    assert.equal(asked.length, before, "ten alternations between open columns read nothing again");
    // The list tells the selected column from the merely open ones.
    assert.equal(rowOf(102).className, "patient selected", "the selected column's row is marked selected");
    assert.equal(rowOf(102).getAttribute("aria-current"), "true");
    assert.equal(rowOf(102).querySelector(".patient-open-mark").textContent, "表示中");
    assert.equal(rowOf(101).className, "patient open", "an open, unselected column's row is marked open");
    assert.equal(rowOf(101).getAttribute("aria-current"), "false");
    assert.equal(rowOf(101).querySelector(".patient-open-mark").textContent, "開いている");

    // The chart gains a room: the column's rows belong to the old set, so it reads again.
    const roomReads = reads(101).length;
    rows[101].project_ids = [101, 105];
    run("state.patients = navRows.map(row => ({...row})); patientList()");
    await flush();
    assert.equal(reads(101).length, roomReads + 1, "a column whose rooms changed reads again");
    run("patientList()");
    await flush();
    assert.equal(reads(101).length, roomReads + 1, "an unchanged room set reads nothing");
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p103,p101,p102", "the column keeps its place");

    // Closing moves right, else left, else to the feed; focus follows to that heading.
    await rowOf(101).onclick();
    run("closeChatColumn(101)");
    assert.equal(run("chatWorkspace.activeKey"), "p102", "the right neighbour takes the selection");
    assert.equal(document.activeElement, head("p102"), "focus follows to its heading");
    assert.equal(run('chatColumnState.has("p101")'), false, "closing forgets the column");
    assert.equal(rowOf(101).className, "patient", "a closed column's row loses its mark");
    assert.equal(rowOf(101).querySelector(".patient-open-mark"), null);
    run("closeChatColumn(102)");
    assert.equal(run("chatWorkspace.activeKey"), "p103", "without a right neighbour the left one is selected");
    assert.equal(document.activeElement, head("p103"));
    run("closeChatColumn(103)");
    assert.equal(run("chatWorkspace.activeKey"), "feed", "the last patient column hands over to the feed");
    assert.equal(document.activeElement, head("feed"));
    // Closing also stops the column's 「前回の訪問からの変化」 read.
    await run("openOrFocusChatColumn(102)");
    await flush();
    run('globalThis.visitAborted = false; chatColumnState.get("p102").visitChanges = {controller: {abort() {visitAborted = true;}}}');
    run("closeChatColumn(102)");
    assert.equal(run("visitAborted"), true, "closing aborts the visit-change read");

    // A patient link selects that column; a column the server refuses closes to the feed.
    await open("#screen=chats&cols=101&project=103");
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p101,p103");
    assert.equal(run("chatWorkspace.activeKey"), "p103", "a patient link selects that patient's column");
    serve = values => values.project === 999 ? Object.assign(new Error("合成の拒否"), {code: "project_not_allowed"}) : plain(values);
    await open("#screen=chats&cols=101,999&project=999");
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p101", "the refused column closes");
    assert.equal(run("chatWorkspace.activeKey"), "feed", "the deck falls back to all patients");
    assert.match(content(col("feed")), /MCS ID 999 の列は開けないため閉じました。/, "the feed says which column closed");
    assert.equal(params().get("cols"), "101", "the refused id leaves the link");
    serve = plain;

    // Phone: only the selected column is operable; the switcher has three sections.
    sandbox.mobileColumns = () => true;
    await open("#screen=chats&cols=101,102&project=101");
    assert.equal(run("chatWorkspace.activeKey"), "p101");
    assert.equal(col("p101").inert, false, "the selected column stays operable");
    assert.equal(col("p102").inert, true, "hidden columns are inert on a phone");
    assert.equal(col("feed").inert, true);
    head("p101").focus();
    head("p101").onclick();
    assert.ok(sheet(), "the heading opens the switcher on a phone");
    assert.deepEqual(sheet().querySelectorAll("h3").map(node => node.textContent), ["すべて", "開いている患者", "患者検索"],
      "the switcher offers all patients, the open columns and a patient search");
    const openRows = sheet().querySelectorAll(".chat-switcher-section")[1].querySelectorAll(".chat-switcher-row");
    assert.equal(openRows.length, 2, "one row per open patient column");
    assert.equal(a1Run("chatSubIds")(null, 101, "MCS ID 101"), "");
    assert.equal(a1Run("chatSubIds")(null, 101, "合成"), "MCS ID 101");
    assert.ok(sheet().querySelector("h3").className.includes("sr-only"));
    assert.match(content(openRows[0]), /合成 花子[\s\S]*MCS ID 101 \/ 105 · 合成 ステーション[\s\S]*表示中/, "rows carry the secondary identifiers");
    sheet().listeners.keydown({key: "Escape", isComposing: true});
    assert.ok(sheet(), "cancelling IME composition keeps the switcher open");
    sheet().listeners.keydown({key: "Escape"});
    assert.equal(sheet(), null, "Esc closes the switcher");
    assert.equal(document.activeElement, head("p101"), "cancelling hands focus back to the opener");
    head("p101").onclick();
    {
      const query = sheet().querySelector(".chat-switcher-input");
      query.value = "三郎";
      const delayed = sheet().querySelector(".chat-switcher-search").onsubmit();
      query.value = "";
      query.listeners.input();
      await delayed;
      assert.equal(sheet().querySelector(".chat-switcher-results").children.length, 0, "ignore stale patient matches");
    }
    await checkSwitcherPages(sheet, rows, head("p101"));
    sheet().querySelector(".chat-switcher-input").value = "三郎";
    await sheet().querySelector(".chat-switcher-search").onsubmit({preventDefault() {}});
    assert.deepEqual(searched.slice(-1), ["三郎"], "the search reuses the patients read");
    const found = sheet().querySelector(".chat-switcher-results").querySelectorAll(".chat-switcher-row");
    assert.equal(found.length, 1);
    assert.match(content(found[0]), /合成 三郎[\s\S]*MCS ID 103 · 合成 施設/, "search results carry the secondary identifiers");
    found[0].onclick();
    await flush();
    assert.equal(sheet(), null, "choosing closes the sheet");
    assert.equal(run("chatWorkspace.activeKey"), "p103", "the chosen patient's column opens and is selected");
    assert.equal(document.activeElement, head("p103"), "focus moves to the new column's heading");
    assert.equal(col("p101").inert, true, "the previous column hides");
    head("p103").onclick();
    sheet().querySelectorAll(".chat-switcher-section")[1].querySelectorAll(".chat-switcher-row")[0].onclick();
    assert.equal(run("chatWorkspace.activeKey"), "p101", "an open column is chosen from the sheet");
    assert.equal(document.activeElement, head("p101"), "focus moves to its heading");
    sandbox.mobileColumns = saved.mobileColumns;

    // An operator change forgets closed columns' state and the saved tray; open columns read again.
    await open("#screen=chats&cols=101");
    assert.equal(run('chatColumnState.has("p103")'), false, "a column the link leaves out is forgotten with it (A3-6)");
    // A closed column's state the operator change must forget (a link no longer leaves one behind).
    run('chatColumn("p103").name = "合成 閉じた列"');
    assert.equal(run('chatColumnState.has("p103") && !chatWorkspace.columns.includes("p103")'), true);
    run('chatSavedPosts.set("101:1", chatSaveRef(chatColumnState.get("p101").items[0])); syncChatSavedBadge()');
    let opened = reads(101).length;
    run("hc.actor = 7; chatCheckEpoch()");
    await flush();
    assert.equal(run('chatColumnState.has("p103")'), false, "an operator change forgets closed columns");
    assert.equal(run("chatSavedPosts.size"), 0, "an operator change empties the saved tray");
    assert.equal(reads(101).length, opened + 1, "the open column reads again for the new operator");
    // The scope bar does the same; a column the new scope excludes is not read.
    await open("#screen=chats&cols=101,102,103");
    await open("#screen=chats&cols=101,102");
    run('chatSavedPosts.set("101:1", chatSaveRef(chatColumnState.get("p101").items[0]))');
    run('chatColumn("p103").name = "合成 閉じた列"');
    assert.equal(run('chatColumnState.has("p103") && !chatWorkspace.columns.includes("p103")'), true);
    opened = reads(101).length;
    const outside = reads(102).length;
    await run('applyScope("合成範囲")');
    await flush();
    assert.equal(run("hc.scope"), "合成範囲");
    assert.equal(run('chatColumnState.has("p103")'), false, "a scope change forgets closed columns");
    assert.equal(run("chatSavedPosts.size"), 0, "a scope change empties the saved tray");
    assert.equal(reads(101).length, opened + 1, "the open column reads again in the new scope");
    assert.equal(reads(102).length, outside, "a column outside the new scope is not read");
    await run('applyScope("all")');
    await flush();

    // The reading position is a post: after a new generation the window restarts and the post
    // is searched for over the next pages, then the reader is put back at the same offset.
    run("closeChatColumn(101)");
    serve = values => values.project === 101 ? {items: [post(5), post(4), post(3)], next_cursor: "a1", replies: []} : plain(values);
    await open("#screen=chats&cols=101,102");
    await open("#screen=chats&cols=101");
    let posts = col("p101").querySelector(".chat-col-posts");
    // Below the top (more than 80px): a reader at the top is shown the newest posts instead (A1-7).
    posts.scrollTop = 100;
    posts.listeners.scroll({});
    assert.equal(run('chatColumnState.get("p101").anchor.message'), "101:3", "the anchor is the first post in view");
    run('chatSavedPosts.set("101:5", chatSaveRef(chatColumnState.get("p101").items[0]))');
    const pagesOf = {"": [[9, 8, 7], "b1"], b1: [[6, 5], "b2"], b2: [[4, 3], null]};
    serve = values => {
      if (values.project !== 101) return plain(values);
      const [ids, next] = pagesOf[values.cursor ?? ""];
      return {items: ids.map(id => post(id)), next_cursor: next, replies: []};
    };
    opened = asked.length;
    run('pendingSnapshot({generation_id: "g-nav-2", generated_at: "2026-11-03T00:00:00Z"})');
    await run("refreshChatDeck()");
    await flush();
    assert.deepEqual(asked.slice(opened).filter(entry => entry.startsWith("101|")), ["101|", "101|b1", "101|b2"],
      "the old cursor is dropped and the post is searched for page by page");
    assert.equal(run('chatColumnState.get("p101").items.map(row => row.message_id).join(",")'), "9,8,7,6,5,4,3");
    assert.equal(run('chatColumnState.get("p101").seek'), null, "the search ends where the post was found");
    assert.equal(posts.scrollTop, 300, "the post is back at the same distance from the top");
    assert.equal(posts.querySelector(".chat-restore-note"), null);
    assert.equal(run('chatColumnState.has("p102")'), false, "a new generation forgets closed columns");
    assert.equal(run("chatSavedPosts.size"), 1, "the saved references stay across a generation");

    // Not found within three pages: the newest posts and an honest note; the reader's own
    // scroll clears the note.
    posts.scrollTop = 100;
    posts.listeners.scroll({});
    assert.equal(run('chatColumnState.get("p101").anchor.message'), "101:7");
    const farPages = {"": [[20, 19], "c1"], c1: [[18], "c2"], c2: [[17], "c3"], c3: [[16], "c4"], c4: [[7], null]};
    serve = values => {
      if (values.project !== 101) return plain(values);
      const [ids, next] = farPages[values.cursor ?? ""];
      return {items: ids.map(id => post(id)), next_cursor: next, replies: []};
    };
    opened = asked.length;
    run('pendingSnapshot({generation_id: "g-nav-3", generated_at: "2026-11-04T00:00:00Z"})');
    await run("refreshChatDeck()");
    await flush();
    assert.deepEqual(asked.slice(opened).filter(entry => entry.startsWith("101|")), ["101|", "101|c1", "101|c2", "101|c3"],
      "the search reads at most three more pages");
    posts = col("p101").querySelector(".chat-col-posts");
    assert.match(content(posts.querySelector(".chat-restore-note")), /元の位置を復元できません/, "a lost position says so");
    assert.equal(posts.scrollTop, 0, "and shows the newest posts");
    posts.listeners.wheel({});
    assert.equal(posts.querySelector(".chat-restore-note"), null, "the reader's own move clears the note");

    // A manual scroll during the search stops it: the pending page is drawn, nothing more is read.
    posts.scrollTop = 100;
    posts.listeners.scroll({});
    assert.equal(run('chatColumnState.get("p101").anchor.message'), "101:18");
    serve = values => {
      if (values.project !== 101) return plain(values);
      return values.cursor ? null : {items: [post(30), post(29)], next_cursor: "d1", replies: []};
    };
    opened = asked.length;
    run('pendingSnapshot({generation_id: "g-nav-4", generated_at: "2026-11-05T00:00:00Z"})');
    await run("refreshChatDeck()");
    await flush();
    assert.deepEqual(asked.slice(opened).filter(entry => entry.startsWith("101|")), ["101|", "101|d1"], "the search asked for the next page");
    posts = col("p101").querySelector(".chat-col-posts");
    assert.ok(run('chatColumnState.get("p101").seek'), "the search is pending");
    posts.scrollTop = 37;  // a scrollbar drag: no wheel, touch or key event
    posts.listeners.scroll({});
    assert.equal(run('chatColumnState.get("p101").seek'), null, "a scroll the page did not make stops the search");
    held.shift().resolve({items: [post(28)], next_cursor: "d2", replies: []});
    await flush();
    assert.ok(!asked.includes("101|d2"), "no further page is read after the reader took over");
    assert.equal(run('chatColumnState.get("p101").restoreFailed'), false, "a stopped search is not a failure");

    // An open 「前回の訪問からの変化」 panel reads again after an operator change and once after a
    // new generation; a stopped read's late answer never lands (the harness has no AbortController).
    serve = plain;
    const toggle = () => col("p101").querySelector(".chat-visit-toggle");
    const panel = (text, project = 101) => ({patient_id: 55, mcs: {project_id: project, kind: "patient_room", since: day},
      data: {section: "changes", panel: {title: "前回の訪問からの変化", items: [{text, group: "new_report", message_id: 1}], notes: [], page: 0, pages: 1}}});
    visits.length = 0;
    toggle().onclick();
    assert.equal(visits.length, 1, "opening the panel reads it");
    visits[0].resolve(panel("合成の変化A"));
    await flush();
    assert.match(content(col("p101")), /合成の変化A/);
    run("hc.actor = 8; chatCheckEpoch()");
    await flush();
    assert.equal(visits.length, 2, "an operator change reads the open panel again");
    assert.doesNotMatch(content(col("p101")), /合成の変化A/, "the previous operator's changes are gone");
    run('pendingSnapshot({generation_id: "g-nav-5", generated_at: "2026-11-06T00:00:00Z"})');
    await run("refreshChatDeck()");
    await flush();
    assert.equal(visits.length, 3, "a refresh with a new generation reads the open panel exactly once");
    visits[1].resolve(panel("合成の古い変化"));
    await flush();
    assert.doesNotMatch(content(col("p101")), /合成の古い変化/, "a stopped read's late answer never lands");
    visits[2].resolve(panel("合成の変化C"));
    await flush();
    assert.match(content(col("p101")), /合成の変化C/, "the current read fills the panel");

    // The deck's horizontal position comes back when the screen is shown again.
    const deck = byId("timeline");
    deck.scrollLeft = 320;
    deck.listeners.scroll({});
    await run('setScreen("patients", {view: "mcs"})');
    deck.scrollLeft = 0;  // a browser resets it when the deck is emptied
    await run('setScreen("chats")');
    await flush();
    assert.equal(deck.scrollLeft, 320, "the deck scrolls back to where it was");
  } finally {
    delete Element.prototype.getBoundingClientRect;
    sandbox.api = saved.api;
    sandbox.mobileColumns = saved.mobileColumns;
    for (const entry of held.splice(0)) entry.resolve({items: [], next_cursor: null, replies: []});
    for (const entry of visits.splice(0)) entry.resolve({});
    run('hc.actor = null; hc.scope = "all"; chatWorkspace.notice = null; chatWorkspace.deckLeft = 0; pendingSnapshot(null); chatSavedPosts.clear()');
    run("state.generation = " + JSON.stringify(saved.generation));
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

async function checkSwitcherPages(sheet, rows, opener) {
  const previous = {api: sandbox.api, AbortController: sandbox.AbortController};
  const reads = [];
  const query = sheet().querySelector(".chat-switcher-input");
  const form = sheet().querySelector(".chat-switcher-search");
  const results = sheet().querySelector(".chat-switcher-results");
  const choices = () => results.querySelectorAll(".chat-switcher-row");
  const active = vm.runInContext("hc", sandbox), actor = active.actor;
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = (kind, params, {signal}) => new Promise((resolve, reject) => {
      assert.equal(kind, "patients");
      reads.push({params, signal, resolve, reject});
    });
    query.value = "合成";
    query.listeners.compositionstart();
    await form.onsubmit();
    assert.equal(reads.length, 0);
    query.listeners.compositionend();
    const first = form.onsubmit();
    await form.onsubmit();
    assert.equal(reads.length, 1, "a repeated submit shares the in-flight search");
    reads[0].resolve({items: [rows[101], {project_id: -1}], next_cursor: "page2"});
    await first;
    assert.equal(choices().length, 1);
    const more = results.querySelector(".load-more"), kept = choices()[0];
    const second = more.onclick();
    await more.onclick();
    assert.equal(reads.length, 2);
    assert.equal(reads[1].params.cursor, "page2");
    reads[1].reject(new Error("合成の一時エラー"));
    await second;
    assert.match(content(results), /続きの患者を検索できませんでした/);
    assert.equal(choices()[0], kept);
    const retry = more.onclick();
    assert.equal(reads[2].params.q, "合成");
    assert.equal(reads[2].params.cursor, "page2");
    reads[2].resolve({items: [rows[102]], next_cursor: null});
    await retry;
    assert.equal(choices().length, 2);
    assert.equal(document.activeElement, choices()[1]);
    assert.equal(more.hidden, true);
    active.actor = 919;
    kept.onclick();
    assert.ok(sheet(), "an old choice cannot open a column under another operator");
    active.actor = actor;
    query.value = "０１";
    query.listeners.input();
    assert.equal(reads[2].signal.aborted, true);
    kept.onclick();
    assert.ok(sheet(), "a changed query invalidates the old rows, even if their click arrives late");
    const exact = form.onsubmit();
    assert.equal(reads[3].params.partial_id, undefined);
    reads[3].resolve({items: [], next_cursor: null});
    await exact;
    const partial = button(sheet(), "IDの一部で探す").onclick();
    assert.equal(reads[4].params.partial_id, 1);
    sheet().querySelector(".chat-switcher-close").onclick();
    assert.equal(reads[4].signal.aborted, true);
    opener.onclick();
    reads[4].resolve({items: [rows[103]]});
    await partial;
    assert.equal(sheet().querySelector(".chat-switcher-results").children.length, 0);
  } finally {
    active.actor = actor;
    Object.assign(sandbox, previous);
  }
}
async function checkChatCardTiers() {
  const run = code => vm.runInContext(code, sandbox);
  run('hc.enabled = true; hc.mode = "chats"; state.project = null');
  // A lead sentence precedes the request, as on the Slack card. Supporting observations
  // remain linked to the original without making every post a wall of controls.
  sandbox.row = {project_id: 101, message_id: 50, sender_name: "合成 職員", posted_at_ts: 1793491200,
    body_state: "full", body_complete: true, body_text: "合成の長めの本文".repeat(20),
    organization: "合成事業所", profession: "看護師", summary_lines: ["記録"], summary_zones: [
      {key: "headline", is_summary: true, label: "", items: [{text: "合成の概要"}]},
      {key: "action", label: "📌", total: 1, items: [{text: "合成の依頼"}]},
      {key: "medication", label: "💊 薬", items: [{text: "合成薬の変更"}]},
      {key: "measurements", label: "🌡 測定", supporting: true, items: [{text: "合成の測定", spans: [[0, 2]]}]},
      {key: "condition", label: "🩺 状態", supporting: true, items: [{text: "合成の状態"}]},
      {key: "unverified", label: "🔎 要確認 2件（対象未確認）", total: 2, items: [{text: "合成の候補"}]}],
    summary_state: "done", stamp_line: "", confirmations: [], attachments: [], metadata_flags: [],
    stamps: null, flags: null, urgency: null, patient_context: []};
  run('chatWorkspace.density = "standard"');
  const standard = run('chatPost(row, chatColumn("feed"), {feed: false})');
  for (const card of [standard, run('chatInlineReply({...row, parent_id: 3})')]) {
    const heading = card.querySelector(".post-heading"), summary = card.querySelector(".post-summary");
    assert.equal(heading.nextElementSibling, summary);
    assert.match(content(heading), /看護師 · 合成事業所/, "profession and organization sit beside the name");
    assert.equal(card.querySelector(".post-organization"), null, "the organization is not folded away");
    assert.match(content(summary.firstElementChild), /合成の概要/);
    assert.match(content(summary.children[1]), /合成の依頼/);
    assert.equal(content(card).split("合成の依頼").length - 1, 1);
    const support = summary.querySelector(".summary-support");
    assert.ok(!support.open);
    assert.match(content(support.firstElementChild), /補足.*測定・状態/);
    assert.match(content(support), /合成の測定.*合成の状態/s);
    assert.doesNotMatch(content(support), /合成の依頼|合成薬|要確認/);
    assert.match(content(summary.children[2]), /合成薬の変更/);
    assert.equal(content(summary.querySelector(".zone-fold").firstElementChild), "🔎 要確認 2件（対象未確認）");
    support.open = true;
    support.querySelector(".zone-source").click();
    const original = card.querySelector(".post-original");
    assert.equal(original.open, true);
    assert.equal(original.querySelector("mark").textContent, "合成");
  }
  const noLead = run('chatPost({...row, summary_zones: row.summary_zones.slice(1)}, chatColumn("feed"))');
  assert.ok(!noLead.querySelector(".summary-support"));
  assert.match(content(noLead.querySelector(".post-summary")), /合成の測定/);
  const pointsOnly = run('chatPost({...row, summary_zones: [{key: "headline", is_summary: false, items: [{text: "要点: 合成"}]}, ...row.summary_zones.slice(1)]}, chatColumn("feed"))');
  assert.ok(!pointsOnly.querySelector(".summary-support"));
  assert.match(content(pointsOnly.querySelector(".post-summary")), /要点: 合成[\s\S]*合成の測定/);
  const detail = run('post(row, true)');
  assert.ok(!detail.querySelector(".summary-support"));
  assert.match(content(detail.querySelector(".post-heading")), /合成事業所/);
  const urgent = run('chatPost({...row, urgency: {label:"至急", reasons:["合成の根拠"]}, summary_zones: [{key:"urgent", items:[{text:"至急"}]}, ...row.summary_zones]}, chatColumn("feed"))');
  assert.equal(content(urgent).split("至急").length - 1, 1);
  urgent.querySelector(".chip-urgent").click();
  assert.equal(urgent.querySelector(".urgency-reasons").hidden, false);
  assert.match(content(urgent.querySelector(".urgency-reasons")), /合成の根拠/);

  run('chatWorkspace.density = "compact"');
  sandbox.rowWarn = {...sandbox.row, message_id: 51, organization: null, body_text: "x", reply_count: 3, stored_replies: 1,
    stamp_line: "既読 2/5", summary_state_label: "要約の対象外"};
  const compact = run('chatPost(rowWarn, chatColumn("feed"), {feed: false})');
  const fold = compact.querySelector(".chat-tiers");
  assert.ok(fold, "compact folds tier-2/3");
  assert.ok(!compact.querySelector(".summary-support").open);
  assert.doesNotMatch(content(fold), /合成の依頼|合成薬の変更|要確認 2件/);
  assert.match(content(fold), /状態・確認・操作/);
  const toggle = fold.querySelector("summary");
  assert.equal(toggle.querySelector(".chat-tiers-short").textContent, "操作");
  assert.equal(toggle.getAttribute("aria-label"), "状態・確認・操作");
  toggle.onclick();
  assert.equal(fold.scrollOptions, undefined);
  fold.open = true;
  fold.listeners.toggle();
  assert.equal(fold.scrollOptions.block, "nearest");
  fold.listeners.keydown({key: "Escape", isComposing: true});
  assert.equal(fold.open, true);
  fold.listeners.keydown({key: "Escape", preventDefault() {}, stopPropagation() {}});
  assert.equal(fold.open, false);
  assert.ok(document.activeElement === toggle);
  assert.match(content(fold), /既読 2\/5/, "the stamp state folds into tier-2/3");
  assert.match(content(fold), /要約の対象外/, "the summary state folds into tier-2/3");
  // the missing-reply warning stays outside the fold
  assert.ok(!content(fold).includes("未取得の返信があります"), "warnings never fold");
  assert.match(content(compact), /未取得の返信があります/);
  assert.ok(compact.querySelector(".reply-link"), "the detail link stays visible");
  run('chatWorkspace.density = "standard"');
}

// Post cards in the chat deck: the 80-character / two-line short rule, no summary restating a
// short post, three densities with a per-column override, observed edits never folded,
// sender-key runs, replies opened in place, and density changes that send nothing.
async function checkChatCardDensity() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const saved = {api: sandbox.api, opsPost: sandbox.opsPost, hcPost: sandbox.hcPost};
  const flush = async () => {for (let i = 0; i < 30; i++) await tick();};
  const day = 1793491200;
  const row = (id, text, extra = {}) => ({project_id: 101, message_id: id, patient_name: "合成 花子", sender_name: "合成 職員",
    posted_at_ts: day + id, body_state: "full", body_complete: true, body_text: text, summary_state: "done",
    summary_lines: ["合成の要約"], summary_zones: [{key: "condition", label: "🩺", total: 1, items: [{text: "合成の状態"}]}],
    stamp_line: "", confirmations: [], attachments: [], metadata_flags: [], patient_context: [], ...extra});
  const calls = [];
  let writes = 0;
  sandbox.opsPost = async () => {writes += 1; return {};};
  sandbox.hcPost = async () => {writes += 1; return {};};
  let feedItems = [];
  sandbox.api = async (kind, values) => {
    calls.push(kind);
    if (kind === "chats") return {items: values?.project == null ? feedItems : feedItems.filter(item => item.project_id === values.project), next_cursor: null, replies: []};
    if (kind === "thread") return {project_id: values.project, items: [
      {...row(301, "合成の返信 一"), parent_id: values.message, posted_at_ts: day + 400},
      {...row(302, "合成の返信 二"), parent_id: values.message, posted_at_ts: day + 500}], next_cursor: null};
    return {items: [], next_cursor: null};
  };
  try {
    run('hc.enabled = true; hc.routes = false; hc.mode = "chats"; hc.scope = "all"; hc.actor = null; state.project = null; chatWorkspace.density = "standard"; chatColumnState.clear()');
    const card = (data, cs = 'chatColumn("feed")') => {sandbox.cardRow = data; return run(`chatPost(cardRow, ${cs}, {feed: false})`);};
    const isOpen = node => Boolean(node.querySelector(".post-original")?.open);
    // 79 / 80 / 81 characters on one line; two and three short lines.
    const text = n => "合".repeat(n);
    for (const n of [79, 80, 81]) {
      const node = card(row(n, text(n)));
      assert.equal(isOpen(node), false, `${n} characters: original starts closed`);
      assert.match(content(node.querySelector(".post-summary")), /合成の状態/);
      assert.match(content(node.querySelector(".post-original")), new RegExp(text(n)));
    }
    for (const body of ["合成の一行目\n合成の二行目", "合成の一行目\n合成の二行目\n合成の三行目", "合成の一行目\n合成の二行目\n"]) {
      assert.equal(isOpen(card(row(90, body))), false);
    }
    const reply = card(row(96, "返信", {parent_id: 11, reply_card: {snippet: "親の抜粋"}}));
    const paired = row(114, "返信", {room_kind: "patient", parent_id: 11, reply_card: {snippet: "親の抜粋"}});
    const inlineReply = run("chatInlineReply")(paired);
    const feedCard = card(paired);
    for (const node of [feedCard, inlineReply, run("post")(paired)]) {
      assert.match(content(node), /患者側/);
      assert.doesNotMatch(content(node), /返信の検索結果/);
      assert.equal(node.querySelectorAll(".chip-info").some(chip => chip.textContent === "返信"),
        node !== inlineReply && node !== feedCard,
        "the thread identifies an inline reply and a feed card leads with whom it answers; other posts keep the label");
    }
    assert.equal(content(feedCard.querySelector(".chat-reply-to")).trim(), "返信（返信先の投稿者は未取得）",
      "an unnamed root is still marked as a reply");
    const orphan = card(row(117, "返信", {parent_id: 11, reply_card: null}));
    assert.equal(content(orphan.querySelector(".chat-reply-to")).trim(), "返信");
    assert.match(content(orphan.querySelector(".chat-reply-quote")), /返信先の投稿は未取得です。/);
    const removed = card(row(118, "返信", {parent_id: 11, reply_card: {sender_name: "合成 看護", body_state: "deleted", snippet: null, posted_at_ts: 1793491200}}));
    assert.match(content(removed.querySelector(".chat-reply-quote")), /削除された投稿への返信です。/);
    assert.ok(removed.querySelector(".chat-reply-quote-state"), "a state note is never cut to one line");
    assert.ok(removed.querySelector(".chat-reply-quote").querySelector(".timestamp"), "a deleted root keeps its time");
    const answered = card(row(119, "投稿", {stored_replies: 1, reply_count: 1,
      last_reply: {posted_at_ts: 1793491200, sender_name: "合成 薬剤", body_state: "full", snippet: "合成の返信", complete: true}}));
    assert.equal(answered.querySelector(".post-content").lastElementChild.className, "post-latest-reply",
      "the latest reply closes the card, below the original and the actions");
    const named = card(row(115, "返信", {parent_id: 11, organization: "合成薬局", profession: "薬剤師",
      reply_card: {sender_name: "合成 看護", snippet: "親の\n抜粋"}}));
    assert.equal(content(named.querySelector(".chat-reply-to")).trim(), "合成 看護さんへの返信");
    assert.ok(named.classList.contains("chat-reply-card") && !card(row(116, "投稿")).classList.contains("chat-reply-card"),
      "only a reply card steps in");
    assert.equal(named.querySelector(".post-content").firstElementChild.className, "chat-reply-quote", "the answer's context comes first");
    assert.match(content(named.querySelector(".chat-reply-quote-text")), /親の 抜粋/);
    assert.equal(named.querySelector(".chat-reply-quote-state"), null, "an excerpt keeps its line limit");
    assert.equal(content(named.querySelector(".post-role")), "薬剤師 · 合成薬局", "profession and organization sit beside the name");
    assert.equal(named.querySelector(".post-organization"), null);
    assert.doesNotMatch(content(named.querySelector(".chat-tiers > summary") || document.createElement("div")), /所属/);
    const quote = reply.querySelector(".chat-reply-quote");
    const attachment = card(row(98, "返信", {parent_id: 13, reply_card: {body_state: "full", snippet: ""}}));
    assert.doesNotMatch(content(attachment.querySelector(".chat-reply-quote")), /本文は未取得/);
    const noZones = row(99, "合成本文", {summary_zones: [], summary_lines: ["分類のない合成要約"]});
    assert.equal(run('chatFilterTest("medication")')(noZones), null);
    const grouped = document.createDocumentFragment();
    run("renderChatChangeView")(run('chatColumn("feed")'), grouped, [noZones]);
    assert.match(content(grouped.querySelector(".chat-plain-summaries")), /分類のない合成要約/);
    assert.ok(!grouped.querySelector(".chat-plain-summaries").open);
    assert.equal(quote.tagName, "div", "the quoted opening is readable without a click");
    assert.match(content(quote), /親の抜粋/);
    // Short posts retain both the condition and its qualifiers.
    const qualified = card(row(91, "母が食べられないと本人が話した", {summary_zones: [
      {key: "condition", label: "🩺", total: 1, items: [{text: "食べられない"}]},
      {key: "others", label: "👪", total: 1, items: [{text: "ご家族の状態"}]},
      {key: "conditional", label: "📎", total: 1, items: [{text: "本人が希望した場合のみ連絡"}]}]}));
    const kept = content(qualified.querySelector(".post-summary"));
    assert.match(kept, /ご家族の状態/, "the family qualifier stays");
    assert.match(kept, /本人が希望した場合のみ連絡/, "a conditional request stays");
    assert.match(kept, /食べられない/);
    // A request-only summary stays visible even on a short post.
    const request = card(row(92, "合成の依頼です", {summary_zones: [{key: "action", label: "📌", total: 1, items: [{text: "合成の依頼"}]}]}));
    assert.match(content(request.querySelector(".post-summary").firstElementChild), /合成の依頼/);
    assert.equal(request.querySelectorAll(".zone").length, 1, "nothing else restates the short text");
    assert.equal(request.querySelector(".zone-act").closest("details"), null);
    // The shared card is unchanged outside the chat deck.
    const plain = run("post")(row(93, text(20)), false);
    assert.ok(plain.querySelector(".post-summary"), "post() keeps its summary for short posts");
    assert.equal(plain.querySelector(".post-original").open, false, "post() keeps the original closed");

    for (const [status, label] of [["pending", "要約 処理待ち"], ["completeness", "要約 抽出漏れの可能性"]]) {
      const waiting = card(row(97, "確認用", {summary_state: status, summary_state_label: label, summary_lines: []}));
      assert.equal(isOpen(waiting), false);
      if (status === "pending") {
        assert.match(content(waiting.querySelector(".post-preview")), /要約準備中[\s\S]*確認用/);
      } else {
        assert.equal(waiting.querySelector(".post-preview"), null);
        assert.ok(content(waiting.querySelector(".chat-footer-keep")).includes(label));
      }
      assert.ok(!waiting.querySelector(".post-summary"));
    }
    // Three densities on a long post with an observed edit and a missing reply.
    const long = row(94, text(200), {change_observed_at: day, flags: {mention_self: {value: true}}, attachments: [{state: "fetched", count: 2}], reply_count: 3, stored_replies: 1, stamp_line: "既読 2/5"});
    run('chatWorkspace.density = "standard"');
    const standard = card(long);
    assert.equal(isOpen(standard), false, "standard keeps a long original closed");
    assert.ok(standard.querySelector(".post-summary"), "standard leads with the summary");
    const states = standard.querySelector(".chat-tiers");
    assert.ok(!states.open);
    assert.match(content(states), /既読 2\/5/);
    assert.doesNotMatch(content(states), /変更を検知|未取得の返信があります/);
    const direct = standard.querySelector(".chat-footer-keep");
    assert.ok(direct.querySelector(".chat-save") && direct.querySelector(".chat-reviewed-toggle"));
    assert.ok(direct.querySelector(".post-original") && direct.querySelector(".reply-link"));
    assert.ok(!states.querySelector(".stamp-picker") && !states.querySelector(".stamp-unavailable"));
    run("hc.actor = 7");
    const actions = card(long).querySelector(".chat-tiers");
    assert.ok(!actions.open && actions.querySelector(".post-collab-actions"));
    assert.match(content(actions.querySelector("summary")), /連絡・タスク/);
    assert.equal(actions.querySelector(".chat-tiers-short").textContent, "連絡・タスク");
    run("hc.actor = null");
    assert.match(content(standard.querySelector(".chat-footer-keep")), /@自分宛て/);
    assert.match(content(standard.querySelector(".chat-footer-keep")), /添付 2件/);
    run('chatWorkspace.density = "compact"');
    const compact = card(long);
    const fold = compact.querySelector(".chat-tiers");
    assert.ok(fold, "compact folds tier-2/3");
    assert.match(content(fold), /既読 2\/5/, "the stamp state folds");
    assert.ok(!content(fold).includes("変更を検知"), "an observed edit never folds");
    assert.match(content(compact), /変更を検知/);
    assert.ok(!content(fold).includes("未取得の返信があります"), "warnings never fold");
    assert.ok(!content(fold).includes("ここで開く"), "the in-place replies stay outside the fold");
    run('chatWorkspace.density = "original"');
    assert.equal(isOpen(card(long)), true, "原文重視 opens the original");
    run('chatWorkspace.density = "standard"');

    // The deck: same-sender runs by sender key within one room and thread.
    feedItems = [
      row(10, "合成 十", {sender_key: "k1"}), row(9, "合成 九", {sender_key: "k1"}),
      row(8, "合成 八", {sender_key: "k2"}), row(7, "合成 七", {sender_key: null}), row(6, "合成 六", {sender_key: null}),
      row(5, "合成 五", {sender_key: "k2", parent_id: 1}), row(4, "合成 四", {sender_key: "k2", parent_id: 1}),
      row(3, "合成 三", {sender_key: "k2", stored_replies: 2, reply_count: 2})].map(item => ({...item, posted_at_ts: day + item.message_id}));
    sandbox.location.hash = "";
    run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []');
    await run('setScreen("chats")');
    await flush();
    const feedEl = () => byId("timeline").querySelector(".chat-feed");
    const cont = id => feedEl().querySelector(`[data-message="101:${id}"]`).classList.contains("chat-post-cont");
    assert.equal(cont(9), true, "the same sender key continues the run");
    assert.equal(cont(8), false, "another sender breaks it, even with the same display name");
    assert.equal(cont(6), false, "missing sender keys never match");
    assert.equal(cont(4), true, "replies to the same parent by the same sender continue");
    assert.equal(cont(3), false, "a root after replies starts a new run");

    // Replies open in place, survive re-renders without a second read, and close.
    const root = () => feedEl().querySelector('[data-message="101:3"]');
    const toggle = root().querySelector(".chat-inline-replies-toggle");
    assert.ok(toggle, "a root with stored replies offers them in place");
    assert.equal(toggle.textContent, "返信 2件");
    assert.equal(toggle.getAttribute("aria-label"), "返信 2件をここで開く");
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    calls.length = 0;
    toggle.onclick();
    await flush();
    assert.deepEqual(calls, ["thread"], "opening reads the thread once");
    assert.match(content(root()), /合成の返信 二[\s\S]*合成の返信 一/, "the replies show inside the card, newest first");
    assert.equal(toggle.getAttribute("aria-expanded"), "true");

    // Open the patient column, then change densities: nothing is sent or re-read.
    await run("openOrFocusChatColumn(101)");
    await flush();
    const patientEl = () => byId("timeline").querySelector('.chat-col[data-chat-key="p101"]');
    calls.length = 0; writes = 0;
    const patientSelect = patientEl().querySelector(".chat-density");
    assert.equal(patientSelect.getAttribute("aria-label"), "この列のカードの表示密度");
    assert.equal(patientSelect.children[0].textContent, "全体と同じ（標準）", "a column follows the deck by default");
    patientSelect.value = "original";
    patientSelect.onchange();
    assert.equal(isOpen(patientEl().querySelector('[data-message="101:10"]')), true, "the column override opens its originals");
    assert.equal(isOpen(feedEl().querySelector('[data-message="101:10"]')), false, "the default feed keeps short originals closed");
    const longIn = el => el.querySelector('[data-message="101:3"]');
    const feedSelect = feedEl().querySelector(".chat-density");
    assert.deepEqual(feedSelect.children.map(node => node.textContent), ["標準", "コンパクト", "原文重視"], "the deck-wide labels");
    feedSelect.value = "compact";
    feedSelect.onchange();
    assert.equal(run("chatWorkspace.density"), "compact");
    assert.equal(patientEl().querySelector(".chat-density").children[0].textContent, "全体と同じ（コンパクト）", "the follow option names the deck density");
    const inside = () => root().querySelectorAll(".chat-inline-reply");
    assert.equal(inside().length, 2);
    assert.ok(inside().every(card => !isOpen(card) && card.querySelector(".chat-tiers").querySelector(".chat-save")),
      "compact folds each reply's save action without reading the thread again");
    const setReplyOpen = (index, open) => {
      const original = inside()[index].querySelector(".post-original");
      original.open = open;
      original.listeners.toggle();
    };
    setReplyOpen(0, true);
    feedSelect.value = "original";
    feedSelect.onchange();
    assert.ok(inside().every(card => isOpen(card) && card.querySelector(".chat-quick-tools").querySelector(".chat-save")));
    inside()[1].querySelector(".post-original").listeners.toggle(); // browser's automatic open
    feedSelect.value = "standard";
    feedSelect.onchange();
    assert.deepEqual(inside().map(isOpen), [true, false], "only the manually opened reply stays open");
    feedSelect.value = "original";
    feedSelect.onchange();
    setReplyOpen(1, false);
    root().querySelector(".chat-inline-replies-toggle").onclick();
    feedSelect.value = "compact";
    feedSelect.onchange();
    root().querySelector(".chat-inline-replies-toggle").onclick();
    assert.deepEqual(inside().map(isOpen), [true, false], "cached replies adopt the density chosen while hidden");
    assert.ok(inside().every(card => card.querySelector(".chat-tiers").querySelector(".chat-save")));
    feedSelect.value = "original";
    feedSelect.onchange();
    assert.deepEqual(inside().map(isOpen), [true, false], "a manually closed reply stays closed in original density");
    feedSelect.value = "compact";
    feedSelect.onchange();
    assert.equal(longIn(feedEl()).dataset.density, "compact", "the feed follows the deck");
    assert.equal(longIn(patientEl()).dataset.density, "original", "the overridden column keeps its own");
    assert.match(content(root()), /合成の返信 一/, "an opened thread survives the re-render");
    patientEl().querySelector(".chat-density").value = "";
    patientEl().querySelector(".chat-density").onchange();
    assert.equal(longIn(patientEl()).dataset.density, "compact", "「全体と同じ」 follows the deck again");
    assert.deepEqual(calls, [], "density changes read nothing again");
    assert.equal(writes, 0, "density changes send nothing");
    feedSelect.value = "standard";
    feedSelect.onchange();
    root().querySelector(".chat-inline-replies-toggle").onclick();
    assert.ok(!content(root()).includes("合成の返信 一"), "closing removes the replies");
    assert.equal(root().querySelector(".chat-inline-replies-toggle").textContent, "返信 2件");
  } finally {
    Object.assign(sandbox, saved);
    run('chatWorkspace.density = "standard"');
    await run('setScreen("patients", {view: "mcs"})');
  }
}

module.exports = [
  direct(checkChatScreen),
  direct(checkChatCardTiers),
  direct(checkChatCardDensity),
  direct(checkChatChannelIdentity),
  direct(checkChatNewDiff),
  direct(checkChatReadWindow),
  direct(checkChatLoader),
  direct(checkChatRepliesContinuation),
  direct(checkChatSavedTray),
  direct(checkChatColumnNavigation),
];
