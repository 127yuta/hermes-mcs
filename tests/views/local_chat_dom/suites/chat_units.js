"use strict";
// Chat wave 2a (A2): one column per patient, column states and the comparison by unit.
const assert = require("node:assert/strict");
const {document, ioFire, sandbox, content, find, tick} = require("../runtime");
const {a1Day, a1Post, a1Run, a1Flush, a1Col, a1Open, a1Saved, a2Post, a2Column, a2ForgetUnits, a2Columns,
  a2Hash, a2Close} = require("../chat_support");
const {rxPreviousRecord} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

// ---------- 波2a (A2-1〜A2-16, #1061〜#1071): the unit contract on screen, each run through collectCheck ----------
const a2Mounted = () => document.getElementById("timeline").querySelectorAll(".chat-col").length;
const a2OpenRows = () => document.getElementById("chat-open-list").querySelectorAll(".chat-open-row").length;
// Rooms 11 and 22 are one chart's two rooms as the server pairs them (paired.on); the feed carries
// another patient only, so nothing but a column's own answer can name them.
function a2PairApi(asked, paired) {
  return async (kind, values) => {
    // The list holds none of these rooms; the deck is told its next page is still out (state.patientPage).
    if (kind === "patients") return {items: [], next_cursor: null};
    if (kind !== "chats") return {items: [], next_cursor: null};
    asked.push(values?.project ?? "feed");
    if (values?.project == null) return {items: [a2Post(1, 90, {patient_name: "合成 べつ"})], next_cursor: null, replies: []};
    const rooms = paired.on && [11, 22].includes(values.project) ? [11, 22] : [values.project];
    return a2Column(rooms, rooms.map(room => a2Post(room, room, {unit_id: rooms[0]})));
  };
}

// A2-1 (#1061): a column's key and rooms come from the answer's project_ids alone. The patient list
// has not reached the chart (its next page is still out), so only the server can say that rooms 11
// and 22 are one patient: in either order, from a restored link, and on a phone that shows the
// restored columns one at a time, the deck settles on one column keyed by the unit's first room.
// Where the list disagrees with the answers, the key follows the answers and stays when the list
// arrives again.
async function checkChatA2OneColumnPerPatient() {
  const saved = a1Saved(), mobile = sandbox.mobileColumns;
  const asked = [], paired = {on: true};
  const api = a2PairApi(asked, paired);
  const incomplete = () => a1Run('state.patients = []; state.patientPage = {q: "", cursor: "合成-次ページ"}');
  try {
    a2ForgetUnits();
    await a1Open(api);
    incomplete();
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "11 then 22: the chart's second room focuses the open column");
    assert.equal(a2Mounted(), 2, "one patient column on the page");
    assert.equal(a2Hash(), "11", "the link names the unit once");

    paired.on = false;
    await a1Run("refreshChatDeck(() => true)");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "a same-generation split forgets room 22 even when absent from the feed");
    paired.on = true;

    await a2Close(saved);
    await a1Open(api);
    incomplete();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "22 then 11: a column opened by the second room takes the unit's key from its answer");
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "the first room then focuses that column");
    assert.equal(a2Mounted(), 2);

    await a2Close(saved);
    await a1Open(api);
    incomplete();
    sandbox.location.hash = "#screen=chats&cols=22,11";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "a restored cols=22,11 settles on one column once both are read");
    assert.equal(a2Mounted(), 2);
    assert.equal(a2Hash(), "11", "the restored link is rewritten to the unit's key");

    // A phone shows one column at a time: the restored pair waits unread; showing the second room's
    // column reads it, and the pair becomes one column, listed once in 「開いている患者」.
    await a2Close(saved);
    sandbox.mobileColumns = () => true;
    await a1Open(api);
    incomplete();
    sandbox.location.hash = "#screen=chats&cols=22,11";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    a1Run("focusChatColumn(22); openChatSwitcher()");
    const waitingRow = document.getElementById("chat-switcher").querySelectorAll(".chat-switcher-section")[1].querySelector(".chat-switcher-row");
    await a1Flush();
    waitingRow.onclick();
    assert.equal(a2Columns(), "feed,p11", "the shown room's answer merges the pair");
    assert.equal(a2OpenRows(), 1, "「開いている患者」 lists the patient once");
    assert.equal(a1Run("chatWorkspace.activeKey"), "p11", "the selection follows to the merged column");
    sandbox.mobileColumns = mobile;

    // The list pairs 11 and 22, the server reads them apart: each room keeps its own column.
    await a2Close(saved);
    paired.on = false;
    await a1Open(api);
    sandbox.a2Rows = [{project_id: 11, project_ids: [11, 22], patient_name: "合成 花子", message_count: 2}];
    a1Run("state.patients = a2Rows.map(row => ({...row})); patientList()");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "rooms the server reads apart keep their own columns, whatever the list pairs");
    a1Run("patientList()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "the list drawn again does not merge them");

    // The list lists the rooms apart, the server pairs them: one column.
    await a2Close(saved);
    paired.on = true;
    await a1Open(api);
    sandbox.a2Rows = [{project_id: 11, patient_name: "合成 花子", message_count: 1}, {project_id: 22, patient_name: "合成 花子", message_count: 1}];
    a1Run("state.patients = a2Rows.map(row => ({...row})); patientList()");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "rooms the server pairs share one column although the list lists them apart");
    a1Run("patientList()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "and the list drawn again does not split them");
  } finally {
    sandbox.mobileColumns = mobile;
    await a2Close(saved);
  }
}

// A2-1 (#1061), the allowed remainder: while both columns of one patient are unread hidden columns (a
// phone restoring cols=22,11 on the feed), nothing has named their rooms yet, so 「開いている患者」 lists
// them twice. Neither is read until it is shown.
async function checkChatA2UnreadPairListedTwice() {
  const saved = a1Saved(), mobile = sandbox.mobileColumns;
  const asked = [];
  try {
    a2ForgetUnits();
    sandbox.mobileColumns = () => true;
    await a1Open(a2PairApi(asked, {on: true}));
    a1Run('state.patients = []; state.patientPage = {q: "", cursor: "合成-次ページ"}');
    sandbox.location.hash = "#screen=chats&cols=22,11";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    assert.deepEqual(asked.filter(project => project !== "feed"), [], "the hidden columns are not read");
    assert.equal(a2Columns(), "feed,p22,p11", "both restored columns wait under their own keys");
    assert.equal(a2OpenRows(), 2, "「開いている患者」 lists the unread pair twice until one is shown");
  } finally {
    sandbox.mobileColumns = mobile;
    await a2Close(saved);
  }
}

// A2-1 (#1061), an older server: answers without project_ids or unit_id keep the patient list's way.
// Two rooms opened before the list arrives are two columns; the list's pair row merges them.
async function checkChatA2OlderServerUsesList() {
  const saved = a1Saved();
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "patients") return {items: [], next_cursor: null};
      if (kind !== "chats") return {items: [], next_cursor: null};
      if (values?.project == null) return {items: [a1Post(1, {project_id: 90})], next_cursor: null, replies: []};
      return {items: [a1Post(values.project, {project_id: values.project})], next_cursor: null, replies: []};
    });
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "without the list an older server's rooms stay apart");
    sandbox.a2Rows = [{project_id: 11, project_ids: [11, 22], patient_name: "合成 花子", message_count: 2}];
    a1Run("state.patients = a2Rows.map(row => ({...row})); patientList()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "the list's pair row merges them");
    assert.equal(a2Hash(), "11");
  } finally {await a2Close(saved);}
}

// A2-1 (#1061), the merge: room 11's column has read (alone, as the server then read it) when the
// server pairs it with room 22, and the reader opens 22. Its column waits under its own key until its
// answer names the unit; then the column that has read stays and the new one goes, handing over what
// the reader had on it: the selection, the maximized view, the keyboard place and the visit flow's
// bar. The saved post stays.
async function checkChatA2MergeKeepsState() {
  const saved = a1Saved();
  const asked = [], paired = {on: false};
  const pair = a2PairApi(asked, paired);
  let gate = null;
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "chats" && values?.project === 22 && gate) await gate;
      return pair(kind, values);
    });
    a1Run('state.patients = []; state.patientPage = {q: "", cursor: "合成-次ページ"}');
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "room 11 opens alone while the server reads it alone");
    a1Col("p11").querySelector(".chat-save").onclick();
    assert.equal(a1Run("chatSavedPosts.size"), 1, "a post of room 11 is saved");
    paired.on = true;
    let release = null;
    gate = new Promise(resolve => {release = resolve;});
    void a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "room 22 waits under its own key until its answer names the unit");
    a1Run('chatMaximize("p22")');
    a1Run('chatFlow = {sig: chatScopeSig(), date: "2026-12-20", steps: [{visitId: 1, patientId: 1, project: 22, name: "合成 花子", time: "09:00", visitDate: "2026-12-20"}], at: 0}; syncChatFlowBars()');
    assert.ok(a1Col("p22").querySelector(".chat-flow-bar"), "the flow's bar is on room 22's column");
    a1Run('chatColumnState.get("p22").headEls.title.focus()');
    release();
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "the column that has read stays and the new one goes");
    assert.equal(a1Run('chatColumnState.get("p11").loaded'), true, "the kept column keeps its window");
    assert.equal(a1Run("chatWorkspace.activeKey"), "p11", "the selection moves to the kept column");
    assert.equal(a1Run("chatWorkspace.maximized"), "p11", "so does the maximized view");
    assert.ok(a1Col("p11").contains(document.activeElement), "and the keyboard place");
    assert.equal(a1Run("chatSavedPosts.size"), 1, "the saved post stays");
    assert.notEqual(a1Run("chatFlow"), null, "the visit flow goes on");
    assert.ok(a1Col("p11").querySelector(".chat-flow-bar"), "with its bar on the kept column");
  } finally {
    a1Run("chatFlow = null");
    await a2Close(saved);
  }
}

// A2-1 (#1061), a failed column: a column whose first read failed holds nothing, and gives way to the
// column of room 22 whose answer names the same unit. A column that holds a read window keeps it when
// a later read (a refresh, a next page) failed: the window is what the reader was reading.
async function checkChatA2FailedColumnYields() {
  const saved = a1Saved();
  const asked = [], paired = {on: false};
  const pair = a2PairApi(asked, paired);
  let fail = false;
  const open = async () => {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (fail && kind === "chats" && values?.project === 11) throw Object.assign(new Error("合成の失敗"), {code: "snapshot_unavailable"});
      return pair(kind, values);
    });
    a1Run('state.patients = []; state.patientPage = {q: "", cursor: "合成-次ページ"}');
  };
  try {
    // The first read fails: nothing to keep.
    fail = true;
    await open();
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    assert.ok(a1Run('Boolean(chatColumnState.get("p11").error) && !chatColumnState.get("p11").items.length'), "room 11's first read failed");
    paired.on = true;
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "one column for the patient");
    assert.equal(a1Run('chatColumnState.get("p11").error'), null, "the column whose first read failed gave way");
    assert.equal(a1Run('chatColumnState.get("p11").items.some(row => row.project_id === 22)'), true,
      "the kept column is the one that read both rooms");

    // A read window, then a failed refresh: the window stays.
    await a2Close(saved);
    fail = false;
    paired.on = false;
    await open();
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    fail = true;
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.ok(a1Run('Boolean(chatColumnState.get("p11").error) && chatColumnState.get("p11").items.length > 0'),
      "room 11's column holds a window and its refresh failed");
    a1Run('globalThis.a2Kept = chatColumnState.get("p11")');
    paired.on = true;
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "one column for the patient");
    assert.equal(a1Run('chatColumnState.get("p11") === a2Kept'), true, "the column with a read window is kept");
  } finally {
    a1Run("globalThis.a2Kept = null");
    await a2Close(saved);
  }
}

// A2-1 (#1061), closing a stale column: rooms 11 and 22 open apart, then a new generation pairs them.
// Room 11's column reads the pair; room 22's column is hidden and has not read again. Its close button
// closes that column, never room 11's, and the visit flow on room 11 goes on with its saved post.
async function checkChatA2CloseStaleColumn() {
  const saved = a1Saved(), generation = a1Run("state.generation");
  const asked = [], paired = {on: false};
  try {
    a2ForgetUnits();
    a1Run('state.generation = "g-a21c-1"; pendingSnapshot(null)');
    await a1Open(a2PairApi(asked, paired));
    a1Run('state.patients = []; state.patientPage = {q: "", cursor: "合成-次ページ"}');
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "the rooms open apart while the server reads them apart");
    a1Col("p11").querySelector(".chat-save").onclick();
    a1Run('setActiveChatColumn("p11")');
    ioFire(a1Col("p22"), false);
    await a1Flush();
    paired.on = true;
    a1Run('pendingSnapshot({generation_id: "g-a21c-2", generated_at: "2026-12-20T00:00:00Z"})');
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.equal(a1Run('JSON.stringify(chatColumnState.get("p11").unit)'), "[11,22]", "room 11's column read the pair");
    assert.equal(a1Run('chatColumnState.get("p22").stale'), true, "room 22's column waits, stale");
    a1Run('chatFlow = {sig: chatScopeSig(), date: "2026-12-20", steps: [{visitId: 1, patientId: 1, project: 11, name: "合成 花子", time: "09:00", visitDate: "2026-12-20"}], at: 0}; syncChatFlowBars()');
    a1Col("p22").querySelector(".chat-col-close").onclick();
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11", "the close button closes its own column");
    assert.equal(a1Run("chatSavedPosts.size"), 1, "room 11's saved post stays");
    assert.notEqual(a1Run("chatFlow"), null, "the visit flow on room 11 goes on");
  } finally {
    a1Run("chatFlow = null; pendingSnapshot(null); state.generation = " + JSON.stringify(generation));
    await a2Close(saved);
  }
}

// A2-1 (#1061), a column's unit is the answer of its own generation: room 11's column read 11 and 22
// as one patient, then hid. A new generation reads them apart; the hidden column has not read again,
// so its old unit is not trusted, and opening room 22 opens its own column.
async function checkChatA2StaleUnitNotTrusted() {
  const saved = a1Saved(), generation = a1Run("state.generation");
  const asked = [], paired = {on: true};
  try {
    a2ForgetUnits();
    a1Run('state.generation = "g-a21s-1"; pendingSnapshot(null)');
    await a1Open(a2PairApi(asked, paired));
    a1Run('state.patients = []; state.patientPage = {q: "", cursor: "合成-次ページ"}');
    await a1Run("openOrFocusChatColumn(11)");
    await a1Flush();
    assert.equal(a1Run('JSON.stringify(chatColumnState.get("p11").unit)'), "[11,22]", "the column read both rooms");
    // The selected column always counts as shown: the reader moves to the feed, then the column scrolls away.
    a1Run('setActiveChatColumn("feed")');
    ioFire(a1Col("p11"), false);
    await a1Flush();
    paired.on = false;
    a1Run('pendingSnapshot({generation_id: "g-a21s-2", generated_at: "2026-12-20T00:00:00Z"})');
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("p11").stale'), true, "the hidden column waits to read the new generation");
    await a1Run("openOrFocusChatColumn(22)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p11,p22", "room 22 opens its own column, not the stale one");
  } finally {
    a1Run("pendingSnapshot(null); state.generation = " + JSON.stringify(generation));
    await a2Close(saved);
  }
}

// A2-2 (#1061, D-05): column_state tells the column's states apart. no_access keeps the column open
// with the patient list's reason, worded as the collecting account's, never the reader's; unknown_room
// closes the column and says so in the feed; ok with no posts keeps the usual words.
async function checkChatA2ColumnStates() {
  const saved = a1Saved();
  const status = key => content(a1Col(key).querySelector(".empty"));
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      if (values?.project == null) return {items: [], next_cursor: null, replies: []};
      if ([77, 78].includes(values.project)) return a2Column([], [], {column_state: "no_access"});
      if (values.project === 79) return a2Column([79], [a2Post(1, 79)], {column_state: "unknown_room"});
      return a2Column([values.project], []);
    });
    sandbox.a2Rows = [{project_id: 77, patient_name: "合成 七子", fetch_state: "forbidden", fetch_reason_label: "閲覧権限なし", message_count: 0}];
    a1Run("state.patients = a2Rows.map(row => ({...row})); patientList()");
    await a1Run("openOrFocusChatColumn(77)");
    await a1Flush();
    assert.ok(a1Col("p77"), "a room closed to the collection keeps its column open");
    assert.match(status("p77"), /収集に使う MCS アカウント/, "the column says the collecting account cannot read the room");
    assert.match(status("p77"), /閲覧権限なし/, "with the patient list's own reason");
    assert.equal(a1Col("p77").querySelector(".chat-filter-tally").textContent, "", "do not report an unreadable room as zero");
    assert.equal(a1Col("p77").querySelector(".chat-filters").querySelector(".chat-filter-count").textContent, "");
    assert.doesNotMatch(status("p77"), /保存済みの投稿はありません/, "a closed room is not shown as an empty one");
    assert.doesNotMatch(status("p77"), /あなた|操作者/, "the words never blame the reader's permissions");
    await a1Run("openOrFocusChatColumn(78)");
    await a1Flush();
    assert.match(status("p78"), /収集に使う MCS アカウント/, "without a list row the column still says why");
    await a1Run("openOrFocusChatColumn(80)");
    await a1Flush();
    assert.match(status("p80"), /この患者の保存済みの投稿はありません/, "an empty room that is read keeps the usual words");
    assert.equal(a1Col("p80").querySelector(".chat-filter-tally").textContent, "読込み済み 0件");
    await a1Run("openOrFocusChatColumn(79)");
    await a1Flush();
    assert.ok(!a2Columns().split(",").includes("p79"), "a room the snapshot does not know closes its column");
    assert.match(content(a1Col("feed").querySelector(".chat-deck-notice")), /MCS ID 79[\s\S]*見つからない/, "the feed says which column closed and why");
  } finally {await a2Close(saved);}
}

// A2-3 (#1063): the reader's place is a reply older than the first replies window (read with
// 「以前の返信を表示」). After a new generation the column restarts; parent pages never hold a reply,
// so no parent page is read in search of it, and the column says at once that the place is lost.
async function checkChatA2ReplyAnchorNoParentSearch() {
  const saved = a1Saved(), generation = a1Run("state.generation");
  const asked = [];
  const reply = (id, ts) => a1Post(id, {parent_id: 1, posted_at_ts: a1Day + ts});
  const first = () => ({items: [a1Post(10), a1Post(9), a1Post(8)], next_cursor: "c1",
    replies: [reply(50, 95)], replies_truncated: true, replies_next_cursor: "r1"});
  try {
    a2ForgetUnits();
    a1Run('state.generation = "g-a23-1"; pendingSnapshot(null)');
    await a1Open(async (kind, values) => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      asked.push({cursor: values?.cursor ?? null, replies: values?.replies_cursor ?? null});
      if (values?.replies_cursor) return {items: [], next_cursor: null, replies: [reply(52, 40)], replies_next_cursor: null};
      if (values?.cursor) return {items: [a1Post(Number(values.cursor.slice(1)) + 1)], next_cursor: `c${Number(values.cursor.slice(1)) + 1}`, replies: []};
      return first();
    });
    a1Col("feed").querySelector(".chat-replies-more").onclick();
    await a1Flush();
    assert.ok(a1Run('chatColumnState.get("feed").items.some(row => row.message_id === 52)'), "the earlier reply joined the window");
    a1Run('(function(){const cs = chatColumnState.get("feed"); cs.anchor = {message: "101:52", delta: 0}; cs.scrollTop = 300;})()');
    asked.length = 0;
    a1Run('pendingSnapshot({generation_id: "g-a23-2", generated_at: "2026-12-20T00:00:00Z"})');
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.deepEqual(asked.filter(entry => entry.cursor), [], "no parent page is read to look for a reply");
    assert.match(content(a1Col("feed").querySelector(".chat-col-posts")), /元の位置を復元できません/, "the lost place is said at once");
    assert.equal(a1Run('chatColumnState.get("feed").seek'), null, "nothing is left searching");
  } finally {
    a1Run("pendingSnapshot(null); state.generation = " + JSON.stringify(generation));
    await a2Close(saved);
  }
}

// A2-4 (#1064 #1065): the replies opened inside cards read through the deck's loader. Ten columns
// with an open thread each, seven of them scrolled away: a new generation reads the shown columns'
// threads within the three-read limit and none of the hidden ones; a hidden column reads its thread
// when it is shown.
async function checkChatA2InlineThreadsQueued() {
  const saved = a1Saved(), generation = a1Run("state.generation");
  const projects = Array.from({length: 10}, (_, at) => 101 + at);
  const threads = [];
  let inflight = 0, peak = 0, patients = 0, probes = 0;
  let waiting, release;
  try {
    a2ForgetUnits();
    a1Run('state.generation = "g-a24-1"; pendingSnapshot(null)');
    await a1Open(async (kind, values) => {
      inflight += 1;
      peak = Math.max(peak, inflight);
      try {
        if (kind === "patients") patients++;
        if (kind === "generation") probes++;
        await tick();
        if (kind === "thread") {
          threads.push(values.project);
          if (waiting) await waiting;
          return {project_id: values.project, items: [a1Post(2, {project_id: values.project, parent_id: 1, body_text: `合成の返信 ${values.project}`})], next_cursor: null};
        }
        if (kind !== "chats") return {items: [], next_cursor: null};
        if (values?.project == null) return {items: [], next_cursor: null, replies: []};
        return a2Column([values.project], [a2Post(1, values.project, {stored_replies: 1, reply_count: 1})]);
      } finally {inflight -= 1;}
    }, {cols: projects});
    for (const project of projects) a1Col(`p${project}`).querySelector(".chat-inline-replies-toggle").onclick();
    await a1Flush();
    assert.deepEqual([...threads].sort(), projects, "every column opened its thread");
    for (const project of projects.slice(3)) ioFire(a1Col(`p${project}`), false);
    await a1Flush();
    threads.length = 0;
    peak = inflight;
    patients = 0;
    a1Run('pendingSnapshot({generation_id: "g-a24-2", generated_at: "2026-12-20T00:00:00Z"})');
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.deepEqual(threads.filter(project => project > 103), [], "hidden columns read no thread on a new generation");
    assert.equal(patients, 1, "the refreshed list shares the slots with open threads");
    assert.ok(peak <= 3, `at most three reads run at once (peak ${peak})`);
    assert.deepEqual([...threads].sort(), [101, 102, 103], "each shown column reads its open thread once");
    ioFire(a1Col("p105"), true);
    await a1Flush();
    assert.deepEqual(threads.filter(project => project > 103), [105], "a hidden column reads its thread when shown");

    // Reopening three more threads fills every slot. A refresh that waits until the reader leaves is obsolete.
    waiting = new Promise(resolve => {release = resolve;});
    for (const id of [106, 107, 108]) ioFire(a1Col(`p${id}`), true);
    await a1Flush();
    assert.equal(inflight, 3);
    const checks = probes;
    const queued = a1Run("refreshChatDeck()");
    await tick();
    assert.equal(probes, checks, "the generation check waits too");
    await a1Run('setScreen("today")');
    release();
    await queued;
    assert.equal(probes, checks, "no queued probe starts after leaving the deck");
  } finally {
    release?.();
    a1Run("pendingSnapshot(null); state.generation = " + JSON.stringify(generation));
    await a2Close(saved);
  }
}

// A2-4 (#1063): 「前回の訪問からの変化」 reads through the same three slots. Five columns open their
// changes for a period at once: the two hidden ones wait until shown, and no more than three reads
// run at a time.
async function checkChatA2VisitChangesQueued() {
  const saved = a1Saved();
  const projects = [201, 202, 203, 204, 205];
  const panels = [];
  let inflight = 0, peak = 0;
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      inflight += 1;
      peak = Math.max(peak, inflight);
      try {
        await tick();
        if (kind === "panel") {
          panels.push(values.project);
          return {snapshot: {generation_id: "g-a24v"}, section: "changes", unit_kind: "patient",
            panel: {title: "変化", head: [], items: [{text: `合成の変化 ${values.project}`, message_id: 1}], notes: [], page: 0, pages: 1}};
        }
        if (kind !== "chats") return {items: [], next_cursor: null};
        if (values?.project == null) return {items: [], next_cursor: null, replies: []};
        return a2Column([values.project], [a2Post(1, values.project)]);
      } finally {inflight -= 1;}
    }, {cols: projects});
    for (const project of projects.slice(3)) ioFire(a1Col(`p${project}`), false);
    await a1Flush();
    peak = inflight;
    for (const project of projects) {
      a1Run(`chatColumnState.get("p${project}").visitPeriod = "day"`);
      a1Col(`p${project}`).querySelector(".chat-visit-toggle").onclick();
    }
    await a1Flush();
    assert.deepEqual([...panels].sort(), [201, 202, 203], "the shown columns read their changes; the hidden ones wait");
    assert.ok(peak <= 3, `at most three reads run at once (peak ${peak})`);
    ioFire(a1Col("p205"), true);
    await a1Flush();
    assert.deepEqual(panels.filter(project => project > 203), [205], "a hidden column reads its changes when shown");
  } finally {await a2Close(saved);}
}

// A2-5 (#1067): a reply that is new to the column but older than its newest reply arrived late. The
// pill counts it apart from the new replies, as it lands inside the window, not at the top.
async function checkChatA2LateReplies() {
  const saved = a1Saved();
  const reply = (id, ts) => a1Post(id, {parent_id: 1, posted_at_ts: a1Day + ts});
  let replies = [reply(50, 25)];
  try {
    a2ForgetUnits();
    await a1Open(async kind => kind === "chats"
      ? {items: [a1Post(3), a1Post(2), a1Post(1)], next_cursor: null, replies: replies.map(row => ({...row})), replies_next_cursor: null}
      : {items: [], next_cursor: null});
    const news = () => a1Col("feed").querySelector(".chat-new-pill");
    replies = [reply(51, 27), ...replies];
    await a1Run("refreshChatDeck()");
    await a1Flush();
    const posts = a1Col("feed").querySelector(".chat-col-posts");
    posts.listeners.scroll({});
    assert.match(news().textContent, /返信 1件/, "a newer reply below the newest root remains pending at the top");
    a1Run('chatSetFilters(chatColumnState.get("feed"), new Set(["attachment"]))');
    assert.equal(news().disabled, true);
    assert.match(news().textContent, /絞り込み対象外/);
    news().onclick();
    assert.equal(a1Run('chatColumnState.get("feed").filters.has("attachment")'), true);
    a1Run('chatSetFilters(chatColumnState.get("feed"), new Set())');
    news().onclick();
    assert.equal(posts.querySelector('[data-message="101:51"]').scrollOptions.block, "start");
    assert.equal(news(), null);
    a1Run('chatColumnState.get("feed").scrollTop = 200');
    replies = [reply(52, 28), ...replies];
    await a1Run("refreshChatDeck()");
    await a1Flush();
    news().onclick();
    assert.equal(posts.querySelector('[data-message="101:52"]').scrollOptions.block, "start");
    a1Run('chatColumnState.get("feed").scrollTop = 200');
    replies = [reply(60, 40), ...replies, reply(55, 22)];
    await a1Run("refreshChatDeck()");
    await a1Flush();
    const pill = a1Col("feed").querySelector(".chat-new-pill");
    assert.ok(pill, "the refresh raises the pill");
    assert.match(pill.textContent, /あとから届いた返信 1件/, "a reply older than the newest reply is counted as late");
    assert.match(pill.textContent, /返信 1件/, "only the newer reply counts as a new reply");
    assert.doesNotMatch(pill.textContent, /返信 2件/);
    pill.onclick();
    a1Col("feed").querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === "change").onclick();
    posts.scrollTop = 0;
    posts.listeners.scroll({});
    replies = [reply(61, 50), ...replies];
    await a1Run("refreshChatDeck()");
    await a1Flush();
    posts.listeners.scroll({});
    assert.match(news().textContent, /返信 1件.*投稿順で見る/);
    news().onclick();
    assert.equal(a1Run('chatColumnState.get("feed").feedView'), "time");
    assert.equal(posts.querySelector('[data-message="101:61"]').scrollOptions.block, "start");
    assert.equal(news(), null);

    a1Run(`{
      const cs = chatColumnState.get("feed");
      cs.pendingDiff.unknown = true;
      chatDiffAdd(cs.pendingDiff, "101:61", "edits");
      chatDiffAdd(cs.pendingDiff, "101:99", "deleted");
      chatSetFilters(cs, new Set(["reply"]));
    }`);
    assert.equal(news().disabled, false);
    news().onclick();
    assert.match(news().textContent, /件数は確認できません/);
    assert.match(news().textContent, /読込範囲外/);
    assert.doesNotMatch(news().textContent, /絞り込み対象外/);
    a1Run('chatSetFilters(chatColumnState.get("feed"), new Set())');
    assert.match(news().textContent, /削除 1件.*読込範囲外/);
    news().onclick();
    assert.equal(news(), null);
  } finally {await a2Close(saved);}
}

// A2-7 (#1067): with a chosen period the panel's own unit_kind decides whether the room is a
// facility's shared room. The room's row is not in the list, so only the answer can say so.
async function checkChatA2PeriodSharedRoom() {
  const saved = a1Saved();
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "panel") return {snapshot: {generation_id: "g-a27"}, section: "changes", unit_kind: "shared",
        panel: {title: "変化", head: [], items: [{text: "合成の変化 一", message_id: 1}, {text: "合成の変化 二", message_id: 2}], notes: [], page: 0, pages: 1}};
      if (kind !== "chats") return {items: [], next_cursor: null};
      if (values?.project == null) return {items: [], next_cursor: null, replies: []};
      return a2Column([55], [a2Post(1, 55, {unit_kind: "shared", patient_name: "合成 施設"})]);
    }, {cols: [55]});
    a1Run('chatColumnState.get("p55").visitPeriod = "day"');
    a1Col("p55").querySelector(".chat-visit-toggle").onclick();
    await a1Flush();
    const visit = a1Col("p55").querySelector(".chat-visit");
    assert.match(content(visit), /合成の変化 一/, "the period's changes are listed");
    assert.equal(visit.querySelector(".chat-visit-count"), null, "a shared room's changes are not counted as the patient's");
    assert.match(content(visit), /施設で共有しています/, "the panel says the room is shared");
  } finally {await a2Close(saved);}
}

// A2-10 (#1068): 患者別 groups by the rows' unit_id and labels by unit_kind. The list is searched for
// another name, so it knows none of these rooms: the chart's two rooms are still one group, the
// shared room keeps its label, and a room of unknown kind is never called shared.
async function checkChatPatientReview() {
  const saved = a1Saved(), home = a1Run("hc"), previous = home.meta;
  const calls = [], evidence = [], byId = id => document.getElementById(id);
  const mcs = {kind: "patient_room", project_id: 101, project_ids: [101, 102]};
  const row = {id: "entry", project_id: 102, message_id: 14, subject: "family", reported_subject: "patient",
    source: "合成の投稿14", source_kind: "chat", text_kind: "quote", text: "合成の記載", quote: "合成の記載",
    details: [{key: "residual_quantity", label: "残薬", value: "3包"}], temporal: {period: "past"},
    mention: {negated: true}, posted_at_ts: a1Day};
  const review = {project_id: 101, sections: [
    {key: "adherence", label: "残薬・服薬", items: [row], total: 1},
    {key: "requests", label: "依頼・返答", total: 1, items: [{...row, id: "other", text_kind: "action",
      action: "合成の依頼", reply_conflict: true, reply_events: [{message_id: 15, reply_state: "cancel"}]}]},
  ], measurements: {items: [{day: "2026-10-01", label: "体温", value: "36.5", unit: "℃",
    condition: "安静", project_id: 101, message_id: 18, posted_at_ts: a1Day}], incomplete: true,
    unconfirmed: 2, reasons: ["read_failed", "source_limit"]}};
  const patient = {patient_id: 31, name: "合成の本人", caution_note: "合成の注意"};
  const rx = {issued_on: "2026-10-01", previous: {issued_on: "2026-09-10"}, comparison_state: "ok",
    order_ts: a1Day, differences: ["合成の処方変更"], difference_count: 1, comparison_caution: "合成の比較注意"};
  const data = {patient, mcs, review, review_project_ids: [101, 102],
    workspace_modules: {pharmacy: {prescription_events: {items: [rx], total: 1}}}};
  let answer = data, linkedId = 31, column;
  const oldOpen = sandbox.openLinkedMessage;
  const auth = {resident: home.resident, user: home.user, readOnly: home.readOnly};
  const opened = [];
  try {
    a2ForgetUnits();
    home.meta = {...previous, modules: [{name: "pharmacy"}]};
    let resolveRoom;
    const firstRoom = new Promise(resolve => {resolveRoom = resolve;});
    await a1Open(async (kind, params) => {
      if (kind === "chats" && params.project === 101) await firstRoom;
      if (kind === "chats") return params.project === 103 ? a2Column([103], [a2Post(10, 103)]) :
        a2Column([101, 102], [a2Post(9, 101)]);
      if (kind === "hc/patient-workspace") {calls.push({...params}); return answer;}
      if (kind === "hc/sheet-post") {
        evidence.push({...params});
        const items = [{attachment_id: 84, message_id: params.message, state: "downloaded", name: "合成書類"}];
        const message = a2Post(params.message, params.project, {reply_count: 0, stored_replies: 0, attachments: items});
        return {patient_id: linkedId, mcs, data: {message, project_id: params.project, items}};
      }
      return {items: [], next_cursor: null};
    }, {cols: [101, 103]});
    Object.assign(home, {resident: true, user: {staff_id: 7}, readOnly: false});
    sandbox.openLinkedMessage = (project, id, source) => opened.push([project, id, source.patient]);
    column = a1Col("p101");
    const button = column.querySelector(".chat-review-open"), detail = byId("detail-content");
    assert.equal(button.disabled, true, "wait for the patient's column before offering a review");
    assert.equal(a1Col("p103").querySelector(".chat-review-open").disabled, false, "other columns stay usable");
    resolveRoom();
    await a1Flush();
    assert.equal(button.disabled, false, "the room is now known");
    assert.equal(calls.length, 0, "no panel reads while opening the deck");
    await button.onclick();
    assert.deepEqual(calls, [{patient: undefined, project: 101, part: "chat"}]);
    assert.equal(button.getAttribute("aria-expanded"), "true");
    const room = {kind: "patient_room", project_id: 101};
    const single = {patient, mcs: room, review: {project_id: 101, sections: []}};
    assert.equal(sandbox.chatReviewMatches(single, {room}), true);
    assert.equal(sandbox.chatReviewMatches(single, {room, patient: 42}), false);
    const preview = {...row, mention: {}, quote: "合成の残薬は3包", details:
      [...row.details, {key: "followup", label: "予定", value: "来週"}]};
    const summary = input => content(sandbox.reviewPostSummary(input).querySelector("summary"));
    assert.equal(summary(preview), "残薬 3包");
    assert.equal(summary({...preview, assertion: "negated"}), "記載箇所");
    assert.equal(summary({...preview, category: "observations"}), "記載箇所");
    assert.equal(summary({...preview, summary_allowed: false}), "記載箇所");
    for (const [revision_state, label] of [["retracted", "撤回済み"], ["corrected", "訂正前"], ["source_withdrawn", "根拠未確認"]]) {
      const revised = {...preview, revision_state};
      assert.equal(summary(revised), "記載箇所");
      assert.ok(sandbox.reviewContext(revised).includes(label));
    }
    assert.match(content(detail), /合成の注意/);
    assert.match(content(detail), /測定記録を取得できません/);
    assert.match(content(detail), /50出典/);
    assert.match(content(detail), /家族.*記載対象 本人.*過去.*否定/);
    assert.doesNotMatch(content(detail), /3包/, "a negative mention must not turn into an affirmative number");
    assert.equal(!!detail.querySelector(".review-excerpt").open, false);
    assert.match(content(detail), /安静[\s\S]*36.5 ℃/);
    assert.match(content(detail), /完了・取消の記録あり/);
    assert.match(content(detail), /合成の依頼/);
    if (home.modules.pharmacy) {
      const day = detail.querySelector(".review-rx").parentElement;
      assert.ok(day.contains(detail.querySelector(".review-value")), "use the written date, never the date of posting");
      assert.match(content(day), /同日内は順不同[\s\S]*合成の比較注意[\s\S]*合成の処方変更/);
    } else assert.doesNotMatch(content(detail), /合成の処方変更/);
    detail.querySelector(".review-nav").querySelectorAll("button")[1].click();
    const group = detail.querySelector(".review-group");
    group.open = true;
    group.ontoggle();
    const excerpt = group.querySelector(".review-excerpt");
    excerpt.open = true;
    excerpt.ontoggle();
    await group.querySelector(".chat-review-source").onclick();
    assert.deepEqual(evidence.map(item => item.part), ["evidence", "attachments"]);
    assert.equal(evidence[0].project, 102);
    assert.equal(evidence[0].message, 14);
    assert.equal(evidence[0].part, "evidence");
    assert.equal(evidence[0].patient, 31);
    assert.ok(detail.querySelector(".post-original").open);
    assert.equal(byId("detail-title").textContent, patient.name);
    const action = label => find(detail, item => item.tagName === "button" && item.textContent === label);
    const previousPatient = home.patient;
    for (const selected of [null, 42]) {
      home.patient = selected;
      await action("MCSの詳細で開く").onclick();
    }
    home.patient = previousPatient;
    assert.deepEqual(opened, [[102, 14, 31], [102, 14, 31]]);
    assert.ok(action("添付・記録の状態"));
    const href = find(byId("message-info"), item => item.tagName === "a" && item.href.includes("mcs-attachment"))?.href;
    assert.deepEqual(Object.fromEntries(new URLSearchParams(href.split("?")[1])),
      {id: "84", project: "102", patient: "31", message: "14", projects: "101,102", scope: "all", chat: "1"});
    a1Run('chatMaximize("p103")');
    a1Run("closeDetailByReader()");
    await a1Flush();
    assert.ok(detail.querySelector(".chat-review-source"), "a maximized sibling must not stall the visible panel");
    a1Run("chatRestoreLayout({focus:false})");
    assert.equal(calls.at(-1).patient, 31, "return is pinned to the original ledger patient");
    assert.equal(document.activeElement, detail.querySelector(".chat-review-source"));
    const returned = detail.querySelector(".review-excerpt");
    assert.ok(returned.open, "the excerpt stays open when the reader returns to this entry");
    returned.open = false;
    returned.ontoggle();
    const reply = detail.querySelector(".review-replies");
    reply.open = true;
    await reply.querySelector(".chat-review-source").onclick();
    assert.equal(evidence.at(-1).message, 15);
    a1Run("closeDetailByReader()");
    await a1Flush();
    const restored = detail.querySelector(".review-replies");
    assert.ok(restored.open);
    assert.ok(!detail.querySelector(".review-excerpt").open, "a closed excerpt stays closed after reading a reply");
    assert.equal(document.activeElement, restored.querySelector(".chat-review-source"));
    linkedId = 42;
    await detail.querySelector(".chat-review-source").onclick();
    assert.equal(button.getAttribute("aria-expanded"), "false");
    assert.doesNotMatch(content(detail), /合成の注意|合成の記載/);
    const invalid = [{...data, review_project_ids: [101]}, {...data, mcs: {...mcs, kind: "facility_group"}},
      {...data, clinical_restricted: true}, {...data, review: {...review, sections:
        [{items: [{...row, project_id: 999}]}]}}];
    for (answer of invalid) {
      await button.onclick();
      assert.match(content(detail), /照合できません/);
      assert.doesNotMatch(content(detail), /合成の注意|合成の記載/);
      a1Run("closeDetail()");
    }
    const close = byId("close-detail");
    if (!byId("detail").contains(close)) byId("detail").append(close);
    answer = data;
    await button.onclick();
    // Restarting the limited post window disables the opener before a new page arrives.
    a1Run('chatResetWindow(chatColumn("p101")); renderChatPosts(chatColumn("p101"))');
    assert.equal(button.disabled, true);
    close.focus();
    a1Run("closeDetailByReader()");
    assert.ok(document.activeElement === column.querySelector(".chat-col-title-button"),
      "closing during a reload skips the disabled opener and returns to this column");
    await a1Run('chatReadColumn(chatColumn("p101"), {restart: true})');
    await a1Flush();
    assert.equal(button.disabled, false);
    await button.onclick();
    close.focus();
    a1Run("closeDetailByReader()");
    assert.ok(document.activeElement === button, "the loaded column restores focus to the opener");

    let finish;
    answer = new Promise(done => {finish = done;});
    const reading = button.onclick();
    await a1Flush();
    assert.ok(document.activeElement === close);
    a1Run('chatSetStale(chatColumn("p101"), true)');
    assert.equal(button.disabled, true, "a stale column must wait for a current result");
    assert.ok(document.activeElement === column.querySelector(".chat-col-title-button"),
      "the current column keeps focus when its review can no longer be opened");
    const other = a1Col("p103").querySelector(".chat-review-open");
    other.focus();
    button.sync();
    assert.ok(document.activeElement === other, "a background refresh leaves focus in the other column");
    finish(data);
    await reading;
    assert.equal(button.getAttribute("aria-expanded"), "false");
    assert.doesNotMatch(content(detail), /合成の注意|合成の記載/);
  } finally {
    home.meta = previous;
    sandbox.openLinkedMessage = oldOpen;
    Object.assign(home, auth);
    await a2Close(saved);
  }
}
async function checkChatReviewSourceOrder() {
  const saved = a1Saved(), controller = sandbox.AbortController, pending = [];
  const mcs = {kind: "patient_room", project_id: 101}, patient = {patient_id: 31, name: "合成の本人"};
  const items = [14, 15].map(id => ({id, project_id: 101, message_id: id, posted_at_ts: a1Day + id,
    text: "合成の記載", source: "合成の投稿" + id}));
  const review = {project_id: 101, sections: [{key: "requests", label: "依頼", total: 2, items}]};
  try {
    a2ForgetUnits();
    sandbox.AbortController = AbortController;
    await a1Open((kind, params, {signal} = {}) => {
      if (kind === "chats" && params.project === 101) return a2Column([101], [a2Post(9, 101)]);
      if (kind === "hc/patient-workspace") return {patient, mcs, review};
      if (kind === "hc/sheet-post") {
        const message = a2Post(params.message, 101, {reply_count: 0, stored_replies: 0});
        const data = {project_id: 101, message};
        return new Promise((resolve, reject) => pending.push({signal, reject, message: params.message,
          finish: () => resolve({patient_id: 31, mcs, data})}));
      }
      return {items: [], next_cursor: null, replies: []};
    }, {cols: [101]});
    await a1Col("p101").querySelector(".chat-review-open").onclick();
    const detail = document.getElementById("detail-content");
    const [first, second] = detail.querySelectorAll(".chat-review-source");
    const previous = first.onclick(), latest = second.onclick();
    await second.onclick();
    assert.deepEqual(pending.map(read => read.message), [15, 14]);
    assert.equal(pending[0].signal.aborted, true);
    assert.equal(pending[1].signal.aborted, false);
    pending[1].reject(new Error("合成の取得失敗"));
    await latest;
    pending[0].finish();
    await previous;
    assert.equal(first.getAttribute("aria-busy"), null);
    assert.equal(second.textContent, "再取得");
    assert.match(content(detail), /投稿を取得できませんでした/);
    const older = first.onclick(), retry = second.onclick();
    pending[3].finish();
    await retry;
    pending[2].reject(new Error("合成の遅延エラー"));
    await older;
    assert.match(content(detail), /合成の本文 14/);
    assert.doesNotMatch(content(detail), /合成の本文 15|投稿を取得できませんでした/);
    assert.equal(first.textContent, "原文");
    assert.equal(second.getAttribute("aria-busy"), null);
  } finally {
    sandbox.AbortController = controller;
    await a2Close(saved);
  }
}
async function checkChatPatientInfo() {
  const saved = a1Saved(), original = sandbox.openPatient, picked = [], calls = [];
  let header = {kind: "patient_room", patient: {patient_id: 31}};
  try {
    a2ForgetUnits();
    sandbox.openPatient = id => picked.push(id);
    await a1Open(async (kind, params) => {
      if (kind === "hc/linked") {calls.push([params.project, params.header]); return header;}
      if (kind === "chats") return a2Column([101], [a2Post(9, 101)]);
      return {items: [], next_cursor: null};
    }, {cols: [101]});
    const button = a1Col("p101").querySelector(".chat-patient-info");
    assert.equal(calls.length, 0, "opening the column needs no ledger lookup");
    await button.onclick();
    assert.deepEqual(calls, [[101, 1]]);
    assert.deepEqual(picked, [31]);
    header = {kind: "facility_group", patient: {patient_id: 99}, residents: 1};
    await button.onclick();
    const note = a1Col("p101").querySelector(".chat-open-note");
    assert.ok(note && note.getAttribute("role") === "status");
    assert.match(content(note), /患者一覧から入居者を選んでください/);
    header = {kind: "patient_room", patient: null};
    await button.onclick();
    assert.match(content(note), /患者との対応付けを確認できません/);
    assert.doesNotMatch(content(note), /入居者/);
    let resolve;
    header = new Promise(done => {resolve = done;});
    const pending = button.onclick();
    a1Run("hc.linkRequest++");
    resolve({kind: "patient_room", patient: {patient_id: 98}});
    await pending;
    assert.equal(content(note), "", "a superseded read cannot re-display the previous room notice");
    assert.deepEqual(picked, [31], "a shared room, missing link or superseded request cannot select a person");
    assert.equal(button.disabled, false);
    header = new Promise(done => {resolve = done;});
    const beforePost = button.onclick();
    await a1Run("openDetail({project_id: 102, message_id: 10}, {fromEvidence: true})");
    assert.equal(a1Run("state.detailProject"), 102);
    resolve({kind: "patient_room", patient: {patient_id: 33}});
    await beforePost;
    assert.deepEqual(picked, [31], "a later post detail supersedes the patient link");
    a1Run("closeDetail()");
    header = new Promise(done => {resolve = done;});
    const delayed = button.onclick();
    await a1Col("p101").querySelector(".chat-review-open").onclick();
    resolve({kind: "patient_room", patient: {patient_id: 32}});
    await delayed;
    assert.deepEqual(picked, [31], "a late patient link must not displace the user's review panel");
    a1Run("closeDetail()");
    header = {kind: "facility_group", residents: 1};
    await button.onclick();
    assert.match(content(note), /共有部屋/);
    const count = calls.length;
    a1Run('chatForgetState("scope")');
    assert.equal(content(note), "", "a new reader must not see the former room lookup");
    assert.equal(calls.length, count);
    header = {kind: "patient_room", patient: null};
    await button.onclick();
    assert.match(content(note), /対応付けを確認できません/);
    a1Run('chatAdoptUnit(chatColumnState.get("p101"), [100, 101])');
    assert.equal(content(note), "", "a new representative room requires its own lookup");
    assert.equal(calls.length, count + 1);
  } finally {
    sandbox.openPatient = original;
    await a2Close(saved);
  }
}

async function checkChatA2PatientGroupsByUnit() {
  const saved = a1Saved();
  const rows = [a2Post(5, 55, {unit_kind: null, patient_name: "合成 種別不明"}), a2Post(4, 44, {unit_kind: "shared", patient_name: "合成 施設"}),
    a2Post(3, 33, {patient_name: "合成 あお"}), a2Post(2, 22, {unit_id: 11, patient_name: "合成 あお"}), a2Post(1, 11, {patient_name: "合成 あお"})];
  try {
    a2ForgetUnits();
    await a1Open(async kind => kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null});
    sandbox.a2Rows = [{project_id: 99, patient_name: "合成 べつ", message_count: 1}];
    a1Run('state.patients = a2Rows.map(row => ({...row})); state.patientPage = {q: "合成 べつ", cursor: null}; patientList()');
    await a1Flush();
    a1Col("feed").querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === "patient").onclick();
    const groups = a1Col("feed").querySelectorAll(".chat-group");
    assert.equal(groups.length, 4, "one group per unit: the chart's two rooms are one group while the list is searched elsewhere");
    const chart = groups.find(card => content(card).includes("投稿2"));
    assert.ok(chart, "the chart's group holds both rooms' posts");
    assert.match(content(groups.find(card => content(card).includes("合成 施設"))), /施設の共有部屋/, "the shared room keeps its label");
    assert.doesNotMatch(content(groups.find(card => content(card).includes("合成 種別不明"))), /施設の共有部屋/, "a room of unknown kind is never called shared");
  } finally {await a2Close(saved);}
}

// A2-11 (#1068): two people with the same name read apart in 患者別: each group names its MCS ids
// and place under the name, from the list when it knows them and from the rows when it does not.
async function checkChatA2SameNameGroups() {
  const saved = a1Saved();
  const rows = [a2Post(3, 33, {patient_name: "合成 あお"}), a2Post(2, 22, {unit_id: 11, patient_name: "合成 あお"}), a2Post(1, 11, {patient_name: "合成 あお"})];
  const subs = () => a1Col("feed").querySelectorAll(".chat-group").map(card => content(card.querySelector(".chat-group-sub") || {textContent: "", children: []}));
  try {
    a2ForgetUnits();
    await a1Open(async kind => kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null});
    sandbox.a2Rows = [{project_id: 11, project_ids: [11, 22], patient_name: "合成 あお", station_name: "合成 東ステーション", message_count: 2},
      {project_id: 33, patient_name: "合成 あお", station_name: "合成 西ステーション", message_count: 1}];
    a1Run("state.patients = a2Rows.map(row => ({...row})); patientList()");
    await a1Flush();
    a1Col("feed").querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === "patient").onclick();
    let lines = subs();
    assert.equal(lines.length, 2, "two same-named people are two groups");
    assert.ok(lines.some(line => /MCS ID 11 \/ 22[\s\S]*合成 東ステーション/.test(line)), "the chart's group names its rooms and place");
    assert.ok(lines.some(line => /MCS ID 33[\s\S]*合成 西ステーション/.test(line)), "the other person's group names theirs");
    a1Run('state.patients = []; state.patientPage = {q: "合成 べつ", cursor: null}; patientList()');
    await a1Flush();
    lines = subs();
    assert.ok(lines.some(line => /MCS ID 11 \/ 22/.test(line)), "without the list the rows still name the chart's rooms");
    assert.ok(lines.some(line => /MCS ID 33/.test(line)));
  } finally {await a2Close(saved);}
}

// A2-12 (#1068): the 患者別 range note says what it summed: the conditions applied with their counts,
// and how to read further, parents and replies apart.
async function checkChatA2PatientRangeNote() {
  const saved = a1Saved();
  const reply = a1Post(20, {parent_id: 2, posted_at_ts: a1Day + 25});
  let answer = {items: [a1Post(3), a1Post(2)], next_cursor: "c1", replies: [reply], replies_next_cursor: null};
  const note = () => content(a1Col("feed").querySelector(".chat-group-scope"));
  const patientView = () => a1Col("feed").querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === "patient").onclick();
  try {
    a2ForgetUnits();
    await a1Open(async kind => kind === "chats" ? {...answer} : {items: [], next_cursor: null});
    patientView();
    assert.match(note(), /過去の投稿の続きは投稿順の表示で/, "more parents: the note says where they are read");
    assert.doesNotMatch(note(), /以前の返信/, "and does not promise earlier replies");
    a1Run('chatSetFilters(chatColumnState.get("feed"), new Set(["reply"]))');
    assert.match(note(), /読込み済みの範囲（投稿2件・返信1件）のうち、絞込み「返信」に当たる投稿0件・返信1件/, "a filtered grouping counts what it shows");
    await a2Close(saved);
    answer = {items: [a1Post(3), a1Post(2)], next_cursor: null, replies: [reply], replies_next_cursor: "r1"};
    await a1Open(async kind => kind === "chats" ? {...answer} : {items: [], next_cursor: null});
    patientView();
    assert.match(note(), /以前の返信の続きは投稿順の表示で/, "more replies only: the note says so");
    assert.doesNotMatch(note(), /過去の投稿/, "and does not promise more parents");
    // 「判定できない投稿も表示」: the posts no condition can decide are shown, and counted apart from
    // the matches.
    await a2Close(saved);
    answer = {items: [a1Post(3, {summary_zones: [{key: "action", label: "依頼", items: [{text: "合成の依頼"}]}], summary_state: "done"}), a1Post(2)],
      next_cursor: null, replies: [], replies_next_cursor: null};
    await a1Open(async kind => kind === "chats" ? {...answer} : {items: [], next_cursor: null});
    patientView();
    a1Run('{const cs = chatColumnState.get("feed"); chatSetFilters(cs, new Set(["action"])); cs.showUndecided = true; renderChatPosts(cs);}');
    assert.match(note(), /絞込み「依頼」に当たる投稿1件・返信0件/, "the shown undecidable post is not counted as a match");
    assert.match(note(), /判定できない投稿1件・返信0件/, "it is counted apart");
  } finally {await a2Close(saved);}
}

// A2-16 (#1071, D-11): two saved posts compare when the server puts them in one patient's unit now
// (unit_id, unit_kind "patient" of each post read again, evidence) and that is the unit they were saved
// in. The list is searched for another name, so only the server can say it. A shared room, another
// person, a unit with a room the ledger links as a facility's shared room, and a room of unknown kind
// never compare; nor do two posts whose rooms were separated after saving, or any pair while the
// ledger's links cannot be read. Each post read again names its unit's rooms (unit_project_ids) as the
// server pairs them at that read, and each must hold the other's room. mode "base" runs the plain pairs,
// "ledger" the ledger's links, "separated" a separation after saving, "split" a separation between the
// two reads, "nounit" reads that name no unit, "mixed" a reference saved without a unit beside one with,
// so that each shows its own failure.
async function checkChatA2CompareByUnit(mode = "base") {
  const saved = a1Saved();
  const rows = [
    a2Post(9, 306, {patient_name: "合成 入居者"}),
    a2Post(8, 308, {unit_id: 305, unit_kind: null, patient_name: "合成 種別不明"}), a2Post(7, 307, {unit_id: 306, patient_name: "合成 入居者"}),
    a2Post(6, 306, {patient_name: "合成 入居者"}), a2Post(5, 305, {unit_kind: null, patient_name: "合成 種別不明"}),
    a2Post(4, 304, {unit_kind: "shared", patient_name: "合成 施設"}), a2Post(3, 303, {patient_name: "合成 さくら"}),
    a2Post(2, 302, {unit_id: 301, patient_name: "合成 さくら"}), a2Post(1, 301, {patient_name: "合成 さくら"}),
    // A row as an older server sent it: no unit.
    a1Post(10, {project_id: 301, patient_name: "合成 さくら"})];
  // How the server pairs the rooms now (unit -> its rooms, in unit order) and each unit's kind.
  const unitRooms = {301: [301, 302], 303: [303], 304: [304], 305: [305, 308], 306: [306, 307]};
  const unitOf = room => Number(Object.keys(unitRooms).find(unit => unitRooms[unit].includes(room)));
  const unitKinds = {304: "shared", 305: null};
  const evidence = [];
  let separated = false, peopleFail = false;
  const tray = () => document.getElementById("chat-tray");
  const pick = key => tray().querySelector(`.chat-tray-row[data-key="${key}"]`).querySelector(".chat-tray-pick");
  const pair = (a, b) => {
    for (const node of tray().querySelectorAll(".chat-tray-pick")) if (node.getAttribute("aria-pressed") === "true") node.onclick();
    pick(a).onclick();
    pick(b).onclick();
  };
  const compare = () => tray().querySelector(".chat-tray-compare");
  const hint = () => content(tray().querySelector(".chat-tray-hint"));
  const reopen = async () => {
    a1Run("closeChatSavedTray({restore: false})");
    a1Col("feed").querySelector(".chat-saved-open").onclick();
    await a1Flush();
  };
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "people") {
        if (peopleFail) throw Object.assign(new Error("合成の失敗"), {code: "snapshot_unavailable"});
        // The ledger links unit 306 as a facility's shared room; the server names a unit by its first room.
        return {items: [{patient_id: 9, project_id: 306, mcs_state: "in_scope", link_kind: "facility_group"}]};
      }
      if (kind === "evidence") {
        evidence.push(`${values.project}:${values.message}`);
        const row = rows.find(item => item.project_id === values.project && item.message_id === values.message);
        const {unit_id, unit_kind, ...plain} = row;
        if (mode === "nounit") return {message: plain};
        // A post read again names its unit as the server pairs the rooms at that read.
        let unit = unitOf(row.project_id), rooms = unitRooms[unit];
        // Separated after saving: room 302 is its own.
        if (separated && row.project_id === 302) {unit = 302; rooms = [302];}
        // Separated between the two reads: 302 was read paired, 301 alone. Both name unit 301.
        if (mode === "split" && row.project_id === 301) rooms = [301];
        return {message: {...plain, unit_id: unit, unit_project_ids: rooms, unit_kind: unit in unitKinds ? unitKinds[unit] : "patient"}};
      }
      return kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null};
    });
    // "mixed": the list pairs rooms 301 and 302, so only the unit rule (not the list) can refuse the pair.
    sandbox.a2Rows = mode === "mixed" ? [{project_id: 301, project_ids: [301, 302], patient_name: "合成 さくら", message_count: 3}]
      : [{project_id: 99, patient_name: "合成 べつ", message_count: 1}];
    a1Run('state.patients = a2Rows.map(row => ({...row})); state.patientPage = {q: "合成 べつ", cursor: null}; patientList()');
    await a1Flush();
    for (const node of a1Col("feed").querySelectorAll(".chat-save")) node.onclick();
    assert.equal(a1Run("chatSavedPosts.size"), 10, "every post is saved");
    if (mode === "separated") {
      // After saving, the ledger separated rooms 301 and 302: the posts read again name two units.
      separated = true;
      a1Col("feed").querySelector(".chat-saved-open").onclick();
      await a1Flush();
      pair("301:1", "302:2");
      assert.equal(compare().disabled, true, "posts separated after saving never compare");
      assert.match(hint(), /患者を確かめられないため比較できません/, "and the tray says the patient cannot be confirmed");
      compare().onclick();
      await a1Flush();
      assert.equal(document.getElementById("chat-compare").querySelectorAll(".chat-compare-card").length, 0,
        "the comparison does not show them side by side either");
      return;
    }
    if (["split", "nounit", "mixed"].includes(mode)) {
      a1Col("feed").querySelector(".chat-saved-open").onclick();
      await a1Flush();
      if (mode === "mixed") {
        pair("301:10", "302:2");
        assert.equal(compare().disabled, true, "a reference saved without a unit never compares with one saved with a unit");
        assert.match(hint(), /患者を確かめられないため比較できません/, "and the tray says the patient cannot be confirmed");
        return;
      }
      pair("301:1", "302:2");
      assert.equal(compare().disabled, true, mode === "split" ? "a pair separated between the two reads never compares"
        : "posts read again without a unit never compare");
      assert.match(hint(), /患者を確かめられないため比較できません/, "and the tray says the patient cannot be confirmed");
      return;
    }
    if (mode === "ledger") {
      a1Col("feed").querySelector(".chat-saved-open").onclick();
      await a1Flush();
      pair("306:6", "306:9");
      assert.equal(compare().disabled, true, "no room of a unit with a room the ledger links as a facility's shared room compares");
      // The ledger's links cannot be read: no pair compares.
      peopleFail = true;
      await reopen();
      pair("301:1", "302:2");
      assert.equal(compare().disabled, true, "without the ledger's links no pair compares");
      assert.match(hint(), /患者を確かめられないため比較できません/, "and the tray says the patient cannot be confirmed");
      return;
    }
    a1Col("feed").querySelector(".chat-saved-open").onclick();
    await a1Flush();
    assert.equal(evidence.length, 10, "the tray reads every saved post again");
    pair("301:1", "302:2");
    assert.equal(compare().disabled, false, "two posts of one patient's unit compare while the list is searched elsewhere");
    compare().onclick();
    await a1Flush();
    assert.equal(document.getElementById("chat-compare").querySelectorAll(".chat-compare-card").length, 2, "the comparison shows both posts");
    a1Run("closeChatCompare({restore: false})");
    a1Col("feed").querySelector(".chat-saved-open").onclick();
    await a1Flush();
    pair("301:1", "303:3");
    assert.equal(compare().disabled, true, "another person's post never compares");
    pair("301:1", "304:4");
    assert.equal(compare().disabled, true, "a facility's shared room never compares");
    pair("306:6", "307:7");
    assert.equal(compare().disabled, true, "a room the ledger links as a facility's shared room never compares");
    pair("305:5", "308:8");
    assert.equal(compare().disabled, true, "rooms of unknown kind never compare");
    assert.match(hint(), /患者を確かめられないため比較できません/, "and the tray says why in its own words");
  } finally {await a2Close(saved);}
}

function checkChatUnreadablePrescription() {
  const rx = {issued_on: "2026-12-08", previous: {issued_on: "2026-12-01"}, differences: [], difference_count: 0};
  const rows = [
    {...rx, comparison_state: "unreadable_targets", comparison_caution: "前回の指示の対象薬が不明です。原本を確認してください。",
      lines: ["合成薬A"], body_line_count: 1},
    {...rx, comparison_state: "unreadable_targets"},
    {...rx, comparison_state: "unreadable_direction", comparison_caution: "今回の処方に読めない行があります。"},
    {...rx, comparison_state: "ok"},
  ];
  const events = sandbox.rxReviewEvents({prescription_events: {items: rows}}, document.createElement("div"));
  const texts = events.map(event => content(event.node()));
  assert.match(texts[0], /前回の指示の対象薬[\s\S]*合成薬A/);
  assert.match(texts[1], /指示の対象の薬を特定できません。原本を確認してください/);
  assert.match(texts[2], /今回の処方に読めない行/);
  for (const text of texts.slice(0, 3)) {
    assert.doesNotMatch(text, /比較項目の変更なし|発行分と比較|比べる前回の処方はありません|前回の処方の用法/);
  }
  assert.match(texts[3], /比較項目の変更なし/);
}

// Two prescriptions of one day and source whose first eight changes read alike, as the ledger lists them.
const a2Changes = Array.from({length: 8}, (_, i) => `合成薬${i + 1}　1錠 → 2錠`);
const a2Rx = (id, extra = {}) => ({prescription_id: id, version: 2, issued_on: "2026-10-01", received_at: "2026-10-01T10:00",
  institution: "合成クリニック", department: "内科", prescriber: "合成 四郎", comparison_state: "ok",
  previous: {prescription_id: 3, version: 1, issued_on: "2026-09-10", institution: "合成クリニック", department: "内科"},
  differences: a2Changes, difference_count: 8, lines: [], body_line_count: 0, ...extra});

function checkChatPrescriptionIdentity() {
  const show = (items, extra = {}) => {
    const target = document.createElement("div");
    const nodes = sandbox.rxReviewEvents({prescription_events: {items, total: items.length, ...extra}}, target).map(event => event.node());
    return {target: content(target), rows: nodes.map(content), nodes};
  };
  const {rows, nodes} = show([a2Rx(8, {version: 1, received_at: "2026-10-01T15:30", prescriber: "合成 五郎", difference_count: 9}), a2Rx(7)]);
  assert.match(rows[0], /医師　合成 五郎 ・ 受付　2026-10-01 15:30 ・ 処方ID 8・第1版/);
  assert.match(rows[1], /医師　合成 四郎 ・ 受付　2026-10-01 10:00 ・ 処方ID 7・第2版/);
  assert.match(rows[0], /ほか6件[\s\S]*9件中8件を表示/, "a ninth change is counted, not hidden");
  assert.doesNotMatch(rows[1], /件中/);
  assert.ok(nodes.every(node => !node.querySelector(".pharmacy-evidence")), "nothing to open without a checked patient");
  // A row that nothing on the list resembles stays as short as before.
  for (const other of [{issued_on: "2026-10-02"}, {institution: "別の合成クリニック"}, {department: "外科"}]) {
    for (const text of show([a2Rx(8, other), a2Rx(7)]).rows) assert.doesNotMatch(text, /処方ID|受付|医師/);
  }
  // Two editions of one number are told apart as well, and a missing number is said, never counted out from the order.
  assert.match(show([a2Rx(7, {version: 3}), a2Rx(7)]).rows.join("\n"), /処方ID 7・第3版[\s\S]*処方ID 7・第2版/);
  const missing = show([a2Rx(null), a2Rx(7, {version: null})]).rows;
  assert.match(missing[0], /処方IDは未取得/);
  assert.match(missing[1], /処方ID 7・版不明/);
  // The other side of a comparison is one of two look-alikes: name the one it was compared with.
  const compared = show([a2Rx(9, {issued_on: "2026-10-08", previous: a2Rx(7)}), a2Rx(8), a2Rx(7)]).rows;
  assert.match(compared[0], /発行分（処方ID 7・第2版）と比較/);
  assert.doesNotMatch(compared[1], /発行分（/);
  const body = {comparison_state: "no_same_source", previous: null, differences: [], difference_count: 0, lines: ["一", "二", "三"]};
  assert.match(show([a2Rx(7, {...body, body_line_count: 4})]).rows[0], /ほか1件[\s\S]*4件中3件を表示/);
  assert.doesNotMatch(show([a2Rx(7, {...body, body_line_count: 3})]).rows[0], /件中/);
  const many = Array.from({length: 14}, (_, i) => a2Rx(i + 1, {issued_on: `2026-09-${10 + i}`}));
  assert.match(show(many, {total: 15, truncated: true}).target, /処方 15件のうち最新14件/);
  assert.equal(show(many).target, "");
}

// The row opens the edition it speaks of beside the posts. Everything that answers late, for another
// patient or for another edition shows nothing of the prescription.
async function checkChatPrescriptionDetail() {
  const saved = a1Saved(), home = a1Run("hc"), previous = home.meta, byId = id => document.getElementById(id);
  const auth = {resident: home.resident, user: home.user, readOnly: home.readOnly, scopeResolved: home.scopeResolved};
  const mcs = {kind: "patient_room", project_id: 101};
  const post = {id: "entry", project_id: 101, message_id: 14, subject: "patient", source: "合成の投稿14", source_kind: "chat",
    text_kind: "quote", text: "合成の記載", quote: "合成の記載", details: [], posted_at_ts: a1Day};
  let items = [a2Rx(8), a2Rx(7)], reads = [], reply = null, opens = 0;
  const record = (id, extra = {}) => rxPreviousRecord({prescription_id: id, patient_id: 31, version: 2, note: `合成の全体${id}`, ...extra});
  const detail = byId("detail-content");
  const rows = () => detail.querySelectorAll(".review-rx");
  const row = id => rows()[items.findIndex(item => item.prescription_id === id)];
  const full = id => row(id).querySelectorAll("details").find(node => node.querySelector(".pharmacy-evidence"));
  const more = id => row(id).querySelectorAll("details").find(node => /^ほか/.test(content(node.querySelector("summary"))));
  const set = (node, open) => {node.open = open; return node.ontoggle();};
  // A browser fires toggle for the sections a new view draws open.
  const fire = async () => {for (const node of detail.querySelectorAll("details")) if (node.open) await node.ontoggle?.();};
  const control = label => find(detail, node => node.tagName === "button" && node.textContent === label);
  const review = () => a1Col("p101").querySelector(".chat-review-open");
  const reopen = async () => {a1Run("closeDetail()"); await a1Flush(); reads = []; reply = null; await review().onclick();};
  try {
    a2ForgetUnits();
    home.meta = {...previous, modules: [{name: "pharmacy"}]};
    await a1Open(async (kind, params) => {
      if (kind === "chats") return params.project === 101 ? a2Column([101], [a2Post(9, 101)]) : {items: [], next_cursor: null, replies: []};
      if (kind === "hc/patient-workspace") {
        opens++;
        return {patient: {patient_id: 31, name: "合成の本人"}, mcs, review: {project_id: 101, sections:
          [{key: "adherence", label: "残薬・服薬", items: [post], total: 1}]},
          workspace_modules: {pharmacy: {prescription_events: {items, total: items.length}}}};
      }
      if (kind === "hc/pharmacy/prescriptions") {
        reads.push({...params});
        return reply ? reply(params) : {items: [record(params.id)], more: false};
      }
      if (kind === "hc/sheet-post") return {patient_id: 31, mcs, data: {project_id: 101,
        message: a2Post(params.message, 101, {reply_count: 0, stored_replies: 0}), items: []}};
      return {items: [], next_cursor: null};
    }, {cols: [101], actor: 7});
    Object.assign(home, {resident: true, user: {staff_id: 7}, readOnly: false, staff: [{staff_id: 7}, {staff_id: 9}]});
    await review().onclick();
    assert.equal(rows().length, 2);
    assert.deepEqual(reads, [], "nothing is read before a row is opened");
    assert.match(full(7).querySelector("summary").getAttribute("aria-label"), /^処方の内容を見る.*処方ID 7・第2版$/);
    await set(more(7), true);
    await set(full(7), true);
    assert.deepEqual(reads, [{patient: 31, id: 7, actor: 7}]);
    assert.match(content(full(7)), /処方ID 7・第2版[\s\S]*見本錠A 5mg[\s\S]*合成の全体7/);
    assert.doesNotMatch(content(row(8)), /合成の全体/);

    // A post is read and closed: the reader is back in the same review with the same rows open.
    reads = [];
    await detail.querySelector(".chat-review-source").onclick();
    a1Run("closeDetailByReader()"); await a1Flush(); await fire();
    assert.deepEqual([full(7).open, more(7).open, Boolean(full(8).open), Boolean(more(8).open)], [true, true, false, false]);
    assert.deepEqual(reads.map(call => call.id), [7]);
    assert.match(content(full(7)), /合成の全体7/);
    // The list comes back in another order, then with another edition, then without the prescription.
    const post_ = async next => {
      await detail.querySelector(".chat-review-source").onclick();
      items = next; reads = [];
      a1Run("closeDetailByReader()"); await a1Flush(); await fire();
    };
    await post_([a2Rx(7), a2Rx(8)]);
    assert.deepEqual([full(7).open, Boolean(full(8).open), reads.map(call => call.id)], [true, false, [7]]);
    await post_([a2Rx(7, {version: 3}), a2Rx(8)]);
    assert.deepEqual([Boolean(full(7).open), Boolean(full(8).open), reads], [false, false, []]);
    assert.equal(content(detail).match(/処方ID 7・第2版は第3版に更新されています。/g).length, 1);
    await post_(items);
    assert.doesNotMatch(content(detail), /更新されています/, "it is said once");
    items = [a2Rx(8), a2Rx(7)];
    await reopen();
    await set(full(7), true);
    await post_([a2Rx(8)]);
    assert.deepEqual([Boolean(full(8).open), reads], [false, []]);
    assert.match(content(detail), /開いていた処方ID 7・第2版を、いまの一覧で確認できません/);
    // One number and edition listed twice cannot be opened: the list itself is in doubt.
    items = [a2Rx(7), a2Rx(7), a2Rx(null), a2Rx(8, {version: null})];
    await reopen();
    assert.equal(detail.querySelectorAll(".pharmacy-evidence").length, 0);
    items = [a2Rx(8), a2Rx(7)];

    // The answer is about someone else, another number, another edition or a cancelled prescription.
    for (const wrong of [{patient_id: 32}, {prescription_id: 8}, {version: null}]) {
      await reopen();
      reply = () => ({items: [record(7, wrong)], more: false});
      await set(full(7), true);
      assert.match(content(full(7)), /処方を照合できません/);
      assert.doesNotMatch(content(detail), /合成の全体|見本錠A/);
    }
    for (const [change, text] of [[{version: 3}, /第3版に更新されています/], [{version: 3, voided_at: 1796000000, void_kind: "wrong_patient"}, /取消済み/]]) {
      items = [a2Rx(8), a2Rx(7)];
      await reopen();
      reply = () => ({items: [record(7, change)], more: false});
      await set(full(7), true);
      assert.match(content(full(7)), text);
      assert.doesNotMatch(content(detail), /合成の全体|見本錠A/);
      const count = opens;
      items = change.voided_at ? [a2Rx(8)] : [a2Rx(8), a2Rx(7, {version: 3})];
      reply = null; reads = [];
      await control("経過を更新").onclick(); await a1Flush(); await fire();
      assert.equal(opens, count + 1);
      assert.deepEqual(reads, [], "the new edition waits to be opened");
      assert.doesNotMatch(content(detail), /更新されています|確認できません/, "the reader already knows");
      if (!change.voided_at) assert.ok(document.activeElement === full(7).querySelector("summary"), "the focus is back at the same prescription");
    }
    items = [a2Rx(8), a2Rx(7)];
    await reopen();
    reply = () => {throw Object.assign(new Error(), {status: 403, code: "forbidden"});};
    await set(full(7), true);
    assert.doesNotMatch(content(detail), /合成の全体|見本錠A/);
    reply = () => {throw new Error("合成の通信失敗");};
    await set(full(7), false); await set(full(7), true);
    assert.match(content(full(7)), /処方の内容を読み込めませんでした/);
    reply = null;
    await full(7).querySelector(".read-problem").querySelector("button").onclick(); await a1Flush();
    assert.match(content(full(7)), /合成の全体7/, "a failed read can be tried again in place");

    // Late answers: the row was closed, the operator or the range changed, or the reader left the screen.
    const leave = {
      closed: () => set(full(7), false),
      detail: () => a1Run("closeDetailByReader()"),
      actor: () => {home.actor = 9; a1Run("chatCheckEpoch()");},
      scope: () => {Object.assign(home, {scope: "mine", scopeResolved: {patients: [], projects: []}}); a1Run("chatCheckEpoch()");},
      screen: () => a1Run('setScreen("patients", {view: "mcs"})'),
    };
    for (const [name, go] of Object.entries(leave)) {
      await reopen();
      let finish;
      reply = () => new Promise(done => {finish = done;});
      const waiting = set(full(7), true), panel = full(7);
      await a1Flush();
      assert.match(content(panel), /処方の内容を読み込んでいます/);
      await go();
      finish({items: [record(7)], more: false});
      await waiting; await a1Flush();
      assert.doesNotMatch(content(panel) + content(detail), /合成の全体|見本錠A/, name);
      if (name === "closed") {
        reply = null;
        await set(panel, true);
        assert.match(content(panel), /合成の全体7/, "opening it again reads it again");
      }
      if (name === "actor") home.actor = 7;
      if (name === "scope") Object.assign(home, {scope: "all", scopeResolved: null});
      if (["actor", "scope"].includes(name)) {a1Run("chatCheckEpoch()"); await a1Run("refreshChatDeck()"); await a1Flush();}
    }
  } finally {
    home.meta = previous;
    home.scope = "all";
    Object.assign(home, auth);
    await a2Close(saved);
  }
}

module.exports = [
  collected("A2-1 checkChatA2OneColumnPerPatient", checkChatA2OneColumnPerPatient),
  collected("A2-1r checkChatA2UnreadPairListedTwice", checkChatA2UnreadPairListedTwice),
  collected("A2-1o checkChatA2OlderServerUsesList", checkChatA2OlderServerUsesList),
  collected("A2-1m checkChatA2MergeKeepsState", checkChatA2MergeKeepsState),
  collected("A2-1e checkChatA2FailedColumnYields", checkChatA2FailedColumnYields),
  collected("A2-1c checkChatA2CloseStaleColumn", checkChatA2CloseStaleColumn),
  collected("A2-1s checkChatA2StaleUnitNotTrusted", checkChatA2StaleUnitNotTrusted),
  collected("A2-2 checkChatA2ColumnStates", checkChatA2ColumnStates),
  collected("A2-3 checkChatA2ReplyAnchorNoParentSearch", checkChatA2ReplyAnchorNoParentSearch),
  collected("A2-4 checkChatA2InlineThreadsQueued", checkChatA2InlineThreadsQueued),
  collected("A2-4v checkChatA2VisitChangesQueued", checkChatA2VisitChangesQueued),
  collected("A2-5 checkChatA2LateReplies", checkChatA2LateReplies),
  collected("A2-7 checkChatA2PeriodSharedRoom", checkChatA2PeriodSharedRoom),
  collected("checkChatPatientInfo", checkChatPatientInfo),
  collected("chat patient review", checkChatPatientReview),
  whenPharmacy(collected("chat unreadable prescription", checkChatUnreadablePrescription)),
  whenPharmacy(collected("同日・同じ処方元の処方を番号と版で見分け、上限と未取得を隠さない", checkChatPrescriptionIdentity)),
  whenPharmacy(collected("処方経過の行から同じ版の内容だけを開き、読んでいた場所と開閉に戻る", checkChatPrescriptionDetail)),
  collected("chat review source order", checkChatReviewSourceOrder),
  collected("A2-10 checkChatA2PatientGroupsByUnit", checkChatA2PatientGroupsByUnit),
  collected("A2-11 checkChatA2SameNameGroups", checkChatA2SameNameGroups),
  collected("A2-12 checkChatA2PatientRangeNote", checkChatA2PatientRangeNote),
  collected("A2-16 checkChatA2CompareByUnit", checkChatA2CompareByUnit),
  collected("A2-16l checkChatA2CompareByUnit ledger", () => checkChatA2CompareByUnit("ledger")),
  collected("A2-16s checkChatA2CompareByUnit separated", () => checkChatA2CompareByUnit("separated")),
  collected("A2-16p checkChatA2CompareByUnit split", () => checkChatA2CompareByUnit("split")),
  collected("A2-16n checkChatA2CompareByUnit nounit", () => checkChatA2CompareByUnit("nounit")),
  collected("A2-16m checkChatA2CompareByUnit mixed", () => checkChatA2CompareByUnit("mixed")),
];
