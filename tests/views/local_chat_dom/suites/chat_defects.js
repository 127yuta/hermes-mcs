"use strict";
// Chat wave 1 (A1): one check per defect.
const assert = require("node:assert/strict");
const {Element, document, sandbox, content} = require("../runtime");
const {a1Day, a1Post, a1Run, a1Flush, a1Col, a1Open, a1Close, a1Saved} = require("../chat_support");
const {collected} = require("../registry");

// ---------- 波1 (A1-1〜A1-11, #1061〜#1071): one check per defect, each run through collectCheck ----------
// A1-1 (#1069): 「要確認」 reads the server's urgency.review, a string ("subject_unconfirmed" or
// "urgent_request") or null. Both strings count; a post without it is not counted.
async function checkChatA1ReviewFilter() {
  const saved = a1Saved();
  const reviewed = (id, review, level = null) => a1Post(id, {summary_lines: ["合成の要約"], summary_state: "done",
    urgency: {level, label: level ? "🚨" : null, reasons: [], qc_note: "", review, review_label: "合成の確認文"}});
  const rows = [reviewed(3, "subject_unconfirmed"), reviewed(2, "urgent_request", "flag"), a1Post(1, {summary_lines: ["合成の要約"], summary_state: "done", urgency: null})];
  try {
    await a1Open(async kind => kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null});
    const feed = a1Col("feed");
    const button = feed.querySelector('.chat-filter[data-filter="review"]');
    assert.equal(button.querySelector(".chat-filter-count").textContent, "2", "要確認 counts both review kinds the server sends");
    button.onclick();
    assert.deepEqual(feed.querySelectorAll(".post").map(card => card.dataset.message), ["101:3", "101:2"], "the filter shows the two posts for review");
    assert.match(button.title, /急ぎの確認依頼/, "the description names the urgent requests it includes");
  } finally {await a1Close(saved);}
}

// A1-2 (#1063): a new generation published while the reader pages back. The page read fails
// with cursor_scope_or_generation_changed (and every read fails until the screen adopts the new
// generation): the loaded posts stay, the column says to read again with 「更新」, nothing is
// read on its own, and 「更新」 restarts the column and searches for the reader's post.
async function checkChatA1PageAfterNewGeneration() {
  const saved = a1Saved();
  const asked = [];
  let moved = false, firstPage = {items: [a1Post(3), a1Post(2), a1Post(1)], next_cursor: "c1", replies: []};
  try {
    await a1Open(async (kind, values) => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      asked.push(values?.cursor ?? null);
      if (moved) throw Object.assign(new Error("合成 世代違い"), {code: "cursor_scope_or_generation_changed"});
      if (values?.cursor === "c2") return {items: [a1Post(1)], next_cursor: null, replies: []};
      return firstPage;
    });
    const feed = a1Col("feed");
    moved = true;
    asked.length = 0;
    feed.querySelector(".chat-more").onclick();
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").items.length'), 3, "the loaded posts stay when the next page cannot be read");
    assert.deepEqual(asked, ["c1"], "nothing else is read on its own");
    assert.match(content(feed.querySelector(".chat-col-posts")), /「更新」で読み直してください/, "the column says how to read again");
    assert.ok(feed.querySelector(".chat-more").hidden, "the void cursor is not offered again");
    // 「更新」: the column restarts from its first page and looks for the post the reader was on.
    moved = false;
    firstPage = {items: [a1Post(5), a1Post(4), a1Post(3)], next_cursor: "c2", replies: []};
    a1Run('(function(){const cs = chatColumnState.get("feed"); cs.anchor = {message: "101:1", delta: 0}; cs.scrollTop = 300;})()');
    asked.length = 0;
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.deepEqual(asked, [null, "c2"], "the refresh reads the first page, then searches for the reader's post");
    assert.ok(a1Run('chatColumnState.get("feed").items.some(row => row.message_id === 1)'), "the reader's post is found again");
    assert.doesNotMatch(content(feed.querySelector(".chat-col-posts")), /「更新」で読み直してください/, "the note leaves after the refresh");
  } finally {await a1Close(saved);}
}

// A1-3 (#1063): closing a column closes the detail of its posts and the switcher sheet; a scope
// or operator change closes them too. The detail of another column stays.
async function checkChatA1CloseClosesDetail() {
  const saved = a1Saved();
  const rows = {101: [a1Post(1)], 103: [a1Post(7, {project_id: 103, patient_name: "合成 次郎"})]};
  try {
    await a1Open(async (kind, values) => {
      if (kind === "chats") return {items: values?.project ? rows[values.project] || [] : [...rows[101], ...rows[103]], next_cursor: null, replies: []};
      if (kind === "evidence") return {message: (rows[values.project] || [])[0]};
      return {items: [], next_cursor: null};
    }, {cols: [101, 103]});
    const detailOpen = () => document.getElementById("detail").classList.contains("open");
    const openFrom = key => {a1Col(key).querySelector(".reply-link").onclick();};
    openFrom("p101");
    await a1Flush();
    assert.ok(detailOpen(), "the card opens its detail");
    await a1Run("closeChatColumn(101)");
    assert.equal(detailOpen(), false, "closing the column closes the detail of its post");
    assert.equal(document.getElementById("detail-content").children.length, 0, "and empties it");
    // The detail of another column stays open.
    openFrom("p103");
    await a1Flush();
    await a1Run("openOrFocusChatColumn(101)");
    await a1Flush();
    await a1Run("closeChatColumn(101)");
    assert.ok(detailOpen(), "closing another column leaves this detail open");
    // A scope or operator change closes it.
    a1Run('chatForgetState("scope")');
    assert.equal(detailOpen(), false, "a scope change closes the detail");
    // The switcher sheet closes with the column it lists.
    await a1Run("openOrFocusChatColumn(101)");
    await a1Flush();
    a1Run("openChatSwitcher()");
    assert.ok(a1Run("chatSwitcherSheet"), "the switcher is open");
    await a1Run("closeChatColumn(101)");
    assert.equal(a1Run("chatSwitcherSheet"), null, "closing a column closes the switcher");
  } finally {await a1Close(saved);}
}

// A1-4 (#1064): a failed read keeps its message and 「もう一度読み込む」 through every redraw
// (density, filters, a round trip through another screen), and the button reads again.
async function checkChatA1ReadErrorSurvivesRedraw() {
  const saved = a1Saved();
  let fail = true;
  try {
    await a1Open(async kind => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      if (fail) throw Object.assign(new Error("合成の失敗"), {code: "synthetic_failure"});
      return {items: [a1Post(2), a1Post(1)], next_cursor: null, replies: []};
    });
    const shown = where => {
      const posts = a1Col("feed").querySelector(".chat-col-posts");
      assert.match(content(posts), /投稿を取得できませんでした/, `the failure stays after ${where}`);
      const retry = posts.querySelectorAll("button").find(node => node.textContent === "もう一度読み込む");
      assert.ok(retry, `the retry stays after ${where}`);
      return retry;
    };
    shown("the read");
    const density = a1Col("feed").querySelector(".chat-density");
    density.value = "compact"; density.onchange();
    shown("a density change");
    a1Run('chatSetFilters(chatColumnState.get("feed"), new Set(["reply"]))');
    shown("a filter");
    a1Run('chatSetFilters(chatColumnState.get("feed"), new Set())');
    await a1Run('setScreen("patients", {view: "mcs"})');
    await a1Run('setScreen("chats")');
    await a1Flush();
    const retry = shown("a round trip");
    fail = false;
    await retry.onclick();
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").items.length'), 2, "the retry reads again");
  } finally {await a1Close(saved);}
}

// A1-5 (#1065): at the 500-post window limit 「以前の返信を表示」 is not offered and the limit
// note covers replies too; a replies page cut by the limit does not advance the replies cursor.
async function checkChatA1PostLimitWithReplies() {
  const saved = a1Saved();
  const roots = Array.from({length: 499}, (_, index) => a1Post(1000 - index));
  const reply = id => a1Post(id, {parent_id: 1000, posted_at_ts: a1Day + id, reply_card: null});
  try {
    await a1Open(async (kind, values) => {
      if (kind !== "chats") return {items: [], next_cursor: null};
      if (values?.replies_cursor === "r1") return {items: [], next_cursor: null, replies: Array.from({length: 30}, (_, index) => reply(100 + index)), replies_next_cursor: "r2"};
      return {items: roots, next_cursor: null, replies: [], replies_truncated: true, replies_next_cursor: "r1"};
    });
    const posts = a1Col("feed").querySelector(".chat-col-posts");
    assert.ok(!posts.querySelector(".chat-replies-more").hidden, "below the limit earlier replies are offered");
    posts.querySelector(".chat-replies-more").onclick();
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").items.length'), 500, "the window keeps five hundred posts");
    assert.equal(a1Run('chatColumnState.get("feed").repliesCursor'), "r1", "replies cut by the limit leave the replies cursor where it was");
    assert.ok(posts.querySelector(".chat-replies-more").hidden, "at the limit earlier replies are not offered");
    assert.match(content(posts.querySelector(".chat-post-limit")), /読込みは500件までです[\s\S]*返信/, "the limit note covers replies");
    const again = posts.querySelector(".chat-post-limit-reset");
    again.focus();
    again.onclick();
    assert.ok(document.activeElement === a1Col("feed").querySelector(".chat-col-title-button"),
      "restarting the post window moves focus before the reset control disappears");
    await a1Flush();
    assert.ok(!posts.querySelector(".chat-post-limit-reset"), "the new window is below the limit");
  } finally {await a1Close(saved);}
}

// A1-6 (#1066, inferred): 原文重視 opens every original by itself; going back to 標準 closes the
// ones it opened. The browser fires "toggle" after a scripted open, which the fake DOM does not:
// the check fires it, as the browser would, before switching back.
async function checkChatA1OriginalDensityReturns() {
  const saved = a1Saved();
  const long = a1Post(1, {body_text: "合成の長い本文".repeat(20), summary_lines: ["合成の要約"], summary_state: "done"});
  try {
    await a1Open(async kind => kind === "chats" ? {items: [long], next_cursor: null, replies: []} : {items: [], next_cursor: null});
    const density = () => a1Col("feed").querySelector(".chat-density");
    const original = () => a1Col("feed").querySelector(".post-original");
    assert.ok(!original().open, "a long post starts with its original closed");
    density().value = "original"; density().onchange();
    assert.ok(original().open, "原文重視 opens the original");
    original().listeners?.toggle?.({});
    assert.equal(original().dataset.densityOpen, "1", "scripted opens allow a confirmed stamp to refresh");
    density().value = "standard"; density().onchange();
    assert.ok(!original().open, "back in 標準 the original 原文重視 opened is closed again");
    // An original the reader opened stays open.
    original().open = true; original().listeners?.toggle?.({});
    density().value = "compact"; density().onchange();
    assert.ok(original().open, "an original the reader opened stays open");
    assert.equal(original().dataset.densityOpen, undefined);
    original().open = false; original().listeners.toggle({});
    density().value = "original"; density().onchange();
    assert.ok(!original().open, "a deliberate close overrides the density");
    original().open = true; original().listeners.toggle({});
    assert.equal(original().dataset.densityOpen, undefined, "keep the reader's disclosure protected");
  } finally {await a1Close(saved);}
}

// A1-7 (#1067, inferred): a reader at the top (within 80px) sees what arrived: the refresh draws
// the new posts and leaves the column at 0. A reader further down keeps the post and gets the pill.
async function checkChatA1TopReaderSeesNews() {
  const saved = a1Saved();
  let page = [a1Post(3), a1Post(2), a1Post(1)];
  const original = Element.prototype.getBoundingClientRect;
  const savedGeneration = a1Run("state.generation");
  try {
    a1Run('state.generation = "g-a1-7a"; pendingSnapshot(null)');
    await a1Open(async kind => kind === "chats" ? {items: page, next_cursor: null, replies: []} : {items: [], next_cursor: null});
    // Layout stub: cards stack 100px apart inside the column's scroll port.
    Element.prototype.getBoundingClientRect = function () {
      if (this.className.split(" ").includes("chat-col-posts")) return {top: 0, bottom: 600};
      const posts = this.closest(".chat-col-posts");
      if (!posts || !this.className.split(" ").includes("post")) return {top: 0, bottom: 0};
      const at = posts.querySelectorAll(".post").indexOf(this);
      return {top: at * 100 - posts.scrollTop, bottom: at * 100 + 100 - posts.scrollTop};
    };
    const posts = () => a1Col("feed").querySelector(".chat-col-posts");
    posts().scrollTop = 0;
    a1Run('chatColumnState.get("feed").scrollTop = 0');
    page = [a1Post(5), a1Post(4), a1Post(3), a1Post(2), a1Post(1)];
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.equal(posts().scrollTop, 0, "a reader at the top stays at the top");
    assert.equal(posts().querySelector(".post").dataset.message, "101:5", "and the newest post is the first card");
    assert.ok(!a1Col("feed").querySelector(".chat-new-pill"), "no pill for news already in view");
    // Further down: the reader stays on the same post and the pill names the news.
    posts().scrollTop = 250;
    a1Run('chatColumnState.get("feed").scrollTop = 250');
    page = [a1Post(7), a1Post(6), a1Post(5), a1Post(4), a1Post(3), a1Post(2), a1Post(1)];
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.equal(posts().scrollTop, 450, "a reader further down stays on the same post");
    assert.match(content(a1Col("feed").querySelector(".chat-new-pill")), /新しい投稿 2件/, "and the pill names the news");
    // News comes with a new snapshot generation: the window restarts, and a reader at the top
    // is shown the newest posts there too instead of a search for the old first card.
    a1Run('chatClearDiff(chatColumnState.get("feed")); syncChatNewPill(chatColumnState.get("feed"))');
    posts().scrollTop = 0;
    a1Run('chatColumnState.get("feed").scrollTop = 0');
    page = [a1Post(9), a1Post(8), a1Post(7), a1Post(6), a1Post(5), a1Post(4), a1Post(3), a1Post(2), a1Post(1)];
    a1Run('pendingSnapshot({generation_id: "g-a1-7b", generated_at: "2026-12-20T01:00:00Z"})');
    await a1Run("refreshChatDeck()");
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").generation'), "g-a1-7b", "the column reads on the new generation");
    assert.equal(posts().scrollTop, 0, "a reader at the top stays at the top across a new generation");
    assert.equal(posts().querySelector(".post").dataset.message, "101:9", "and sees the newest post first");
    assert.equal(a1Run('chatColumnState.get("feed").seek'), null, "no search for the old first card");
  } finally {
    a1Run(`state.generation = ${JSON.stringify(savedGeneration)}; pendingSnapshot(null)`);
    if (original) Element.prototype.getBoundingClientRect = original;
    else delete Element.prototype.getBoundingClientRect;
    await a1Close(saved);
  }
}

// A1-8 (#1069): 変化別 keeps a report of the same sentence in the same room: the line leads with
// the newest and 「同じ内容の報告 ほかN件」 reaches each earlier one. The 21st line is one press away.
async function checkChatA1ChangeRepeats() {
  const saved = a1Saved();
  const zone = text => [{key: "condition", label: "🩺", total: 1, items: [{text}]}];
  const rows = [a1Post(40, {summary_zones: zone("合成 同じ状態"), posted_at_ts: a1Day + 86400}),
    a1Post(39, {summary_zones: zone("合成 同じ状態")}),
    ...Array.from({length: 20}, (_, index) => a1Post(30 - index, {summary_zones: zone(`合成 状態 ${index}`)}))];
  const opened = [];
  try {
    await a1Open(async kind => kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null});
    sandbox.openDetail = row => {opened.push(`${row.project_id}:${row.message_id}`); return Promise.resolve();};
    a1Col("feed").querySelectorAll(".chat-feed-view").find(node => node.dataset.feedView === "change").onclick();
    const section = () => a1Col("feed").querySelector(".chat-change-zone");
    const repeat = section().querySelector(".chat-group-refs");
    assert.ok(repeat, "a repeated report stays reachable");
    assert.match(content(repeat), /同じ内容の報告 ほか1件/, "and says how many");
    repeat.querySelector("button").onclick();
    assert.deepEqual(opened, ["101:39"], "the earlier report opens on its own");
    assert.equal(section().querySelectorAll(".chat-group-line").length, 20, "twenty lines at first");
    section().querySelector(".chat-change-more").onclick();
    const lines = section().querySelectorAll(".chat-group-line");
    assert.equal(lines.length, 21, "the 21st line is one press away");
    lines[20].querySelector(".chat-group-jump").onclick();
    assert.equal(opened[opened.length - 1], "101:11", "and opens its own post");
  } finally {await a1Close(saved);}
}

// A1-9 (#1070): with twenty patient columns open, a step that would need a new column ends the
// flow with the reason and 「選び直す」 in the column the reader is on, which stays selected.
async function checkChatA1FlowAtColumnLimit() {
  const saved = a1Saved();
  const date = a1Run("siteToday()");
  const visits = [{visit_id: 11, patient_id: 1, patient_name: "合成 一郎", start_time: "09:00", staff_id: 7, staff_name: "合成 職員7",
    status: "planned", kind: null, visit_date: date}];
  try {
    await a1Open(async kind => {
      if (kind === "people") return {items: [{patient_id: 1, project_id: 201, mcs_state: "in_scope"}]};
      if (kind === "hc/schedule") return {visits: visits.map(row => ({...row})), events: []};
      if (kind === "chats") return {items: [], next_cursor: null, replies: []};
      return {items: [], next_cursor: null};
    }, {cols: Array.from({length: 20}, (_, index) => 1000 + index)});
    assert.equal(a1Run("chatPatientColumnCount()"), 20, "twenty patient columns are open");
    a1Run('setActiveChatColumn("p1005")');
    await a1Run(`startChatFlow([{visitId: 11, patientId: 1, name: "合成 一郎", time: "09:00"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await a1Flush();
    assert.equal(a1Run("chatFlow"), null, "the flow ends");
    assert.equal(a1Run("chatWorkspace.activeKey"), "p1005", "the reader stays on the column they were reading");
    const ended = a1Col("p1005").querySelector(".chat-flow-ended");
    assert.ok(ended, "the column the reader is on says why");
    assert.match(content(ended), /20人/, "the reason names the column limit");
    assert.ok(ended.querySelector(".chat-flow-repick"), "and offers to choose again");
  } finally {await a1Close(saved);}
}

// A1-10 (#1070): a shared facility room's column says whose visit the flow is on: the bar names
// the patient, the picker row names the room as shared. The column heading still carries no
// resident's name.
async function checkChatA1FlowSharedRoom() {
  const saved = a1Saved();
  const date = a1Run("siteToday()");
  const visits = [{visit_id: 12, patient_id: 2, patient_name: "合成 次郎", start_time: "10:00", staff_id: 8, staff_name: "合成 職員8",
    status: "planned", kind: null, visit_date: date}];
  try {
    await a1Open(async kind => {
      if (kind === "people") return {items: [{patient_id: 2, project_id: 203, mcs_state: "in_scope", link_kind: "facility_group"}]};
      if (kind === "hc/schedule") return {visits: visits.map(row => ({...row})), events: []};
      if (kind === "hc/rounds") return {items: []};
      if (kind === "chats") return {items: [], next_cursor: null, replies: []};
      return {items: [], next_cursor: null};
    });
    a1Run('state.patients = [{project_id: 203, patient_name: "合成 施設 共有部屋"}]');
    a1Col("feed").querySelector(".chat-flow-open").onclick();
    await a1Flush();
    const row = document.body.querySelector(".chat-flow").querySelector(".chat-flow-row");
    assert.match(content(row), /施設で共有する部屋/, "the picker row names the shared room");
    a1Run("closeChatFlow({restore: false})");
    await a1Run(`startChatFlow([{visitId: 12, patientId: 2, name: "合成 次郎", time: "10:00"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await a1Flush();
    const bar = a1Col("p203").querySelector(".chat-flow-bar");
    assert.match(content(bar), /合成 次郎さんの訪問/, "the bar says whose visit it is");
    assert.doesNotMatch(content(a1Col("p203").querySelector(".chat-col-head")), /合成 次郎/, "the heading names no resident");
  } finally {await a1Close(saved);}
}

// A1-11 (#1071): the button that opens 「あとで確認」 shows its words and the count. It is built
// before the column joins the page, as in the browser: connectByParent makes the fake DOM say so.
async function checkChatA1SavedOpenerLabel() {
  const saved = a1Saved();
  try {
    connectByParent = true;
    await a1Open(async kind => kind === "chats" ? {items: [a1Post(3), a1Post(2), a1Post(1)], next_cursor: null, replies: []} : {items: [], next_cursor: null});
    connectByParent = false;
    const opener = a1Col("feed").querySelector(".chat-saved-open");
    assert.match(content(opener), /保存/, "the opener shows its words before anything is saved");
    for (const card of a1Col("feed").querySelectorAll(".chat-save")) card.onclick();
    assert.match(content(opener), /保存 3/, "the opener counts the saved posts");
    assert.ok(opener.title, "and says what it opens");
  } finally {await a1Close(saved);}
}

module.exports = [
  collected("A1-1 checkChatA1ReviewFilter", checkChatA1ReviewFilter),
  collected("A1-2 checkChatA1PageAfterNewGeneration", checkChatA1PageAfterNewGeneration),
  collected("A1-3 checkChatA1CloseClosesDetail", checkChatA1CloseClosesDetail),
  collected("A1-4 checkChatA1ReadErrorSurvivesRedraw", checkChatA1ReadErrorSurvivesRedraw),
  collected("A1-5 checkChatA1PostLimitWithReplies", checkChatA1PostLimitWithReplies),
  collected("A1-6 checkChatA1OriginalDensityReturns", checkChatA1OriginalDensityReturns),
  collected("A1-7 checkChatA1TopReaderSeesNews", checkChatA1TopReaderSeesNews),
  collected("A1-8 checkChatA1ChangeRepeats", checkChatA1ChangeRepeats),
  collected("A1-9 checkChatA1FlowAtColumnLimit", checkChatA1FlowAtColumnLimit),
  collected("A1-10 checkChatA1FlowSharedRoom", checkChatA1FlowSharedRoom),
  collected("A1-11 checkChatA1SavedOpenerLabel", checkChatA1SavedOpenerLabel),
];
