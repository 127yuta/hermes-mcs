"use strict";
// Chat wave 3 (C5): focus, entries and small gaps, and the column width.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, listeners, document, ioFire, sandbox, chatBreakpoint, content} = require("../runtime");
const {a1Day, a1Post, a1Run, a1Flush, a1Col, a1Open, a1Close, a1Saved, a2Post, a2ForgetUnits, a2Columns,
  a2Hash, a2Close, a2bVisitApi} = require("../chat_support");
const {direct, collected} = require("../registry");

// ---------- 波3 (C5: A2-18・A2-19・A3-1〜A3-10, #1061〜#1072): focus, entries and small gaps, each run through collectCheck ----------
function checkChatAnchorLayout() {
  const frames = [], previous = sandbox.requestAnimationFrame;
  const posts = new Element("div"), card = new Element("article");
  card.className = "post";
  card.dataset.message = "101:7";
  document.body.append(posts);
  posts.append(card);
  const cs = {postsEl: posts}, anchor = {message: card.dataset.message, delta: -14};
  let before = 146;
  posts.getBoundingClientRect = () => ({top: 91});
  card.getBoundingClientRect = () => ({top: 91 + before - posts.scrollTop});
  const restore = a1Run("chatRestoreAnchor");
  try {
    sandbox.requestAnimationFrame = callback => frames.push(callback);
    for (const mode of ["layout", "scroll", "touch", "remount", "hide"]) {
      before = 146;
      cs.postsEl = posts;
      cs.el = new Element("section");
      assert.equal(restore(cs, anchor), true);
      assert.equal(posts.scrollTop, 160);
      frames.shift()();
      before += 93; // a preceding card acquired its actual height
      if (mode === "scroll") posts.scrollTop = 164;
      if (mode === "touch") a1Run("chatUserMoved")(cs);
      if (mode === "remount") cs.postsEl = new Element("div");
      if (mode === "hide") cs.el.classList.add("chat-col-hidden");
      frames.shift()();
      assert.equal(posts.scrollTop, mode === "layout" ? 253 : mode === "scroll" ? 164 : 160, mode);
      assert.equal(frames.length, 0);
      assert.equal(cs.pendingAlign, null);
    }
  } finally {
    posts.remove();
    if (previous === undefined) delete sandbox.requestAnimationFrame;
    else sandbox.requestAnimationFrame = previous;
  }
}

async function checkChatColumnWidth() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  sandbox.api = async kind => kind === "chats" ? {items: [], next_cursor: null, replies: []} : {items: [], next_cursor: null};
  sandbox.location.hash = "";
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; state.chatCols = []; chatSavedPosts.clear()');
  await run('setScreen("chats")');
  for (let i = 0; i < 20 && !run('chatColumnState.get("feed").loaded'); i++) await new Promise(resolve => setTimeout(resolve, 0));
  const feedEl = byId("timeline").querySelector(".chat-feed");

  // The grip is a labelled window splitter on every column.
  const grip = feedEl.querySelector(".chat-col-grip");
  assert.ok(grip, "the column carries a width grip");
  assert.equal(grip.getAttribute("role"), "separator", "the grip is a separator");
  assert.equal(grip.getAttribute("aria-orientation"), "vertical", "the separator is vertical");
  assert.equal(grip.getAttribute("aria-valuemin"), "280");
  assert.equal(grip.getAttribute("aria-valuemax"), "640");

  // Arrow keys step the width inside the clamp; the column and the grip follow.
  const key = name => grip.listeners.keydown({key: name, preventDefault() {}});
  const measure = feedEl.getBoundingClientRect;
  feedEl.getBoundingClientRect = () => ({width: 974});
  key("ArrowRight");
  assert.equal(run('chatColumnState.get("feed").width'), null, "widening a large automatic column never shrinks it");
  assert.ok(!feedEl.classList.contains("chat-col-sized"));
  feedEl.getBoundingClientRect = measure;
  key("ArrowRight");
  assert.equal(run('chatColumnState.get("feed").width'), 384, "a step widens from the default");
  assert.equal(feedEl.style.flexBasis, "384px", "the column width applies");
  assert.ok(feedEl.classList.contains("chat-col-sized"), "only unsized columns can fill spare desktop width");
  assert.equal(grip.getAttribute("aria-valuenow"), "384", "the grip reports the width");
  key("ArrowLeft"); key("ArrowLeft");
  assert.equal(run('chatColumnState.get("feed").width'), 336, "steps run both ways");
  for (let i = 0; i < 20; i++) key("ArrowLeft");
  assert.equal(run('chatColumnState.get("feed").width'), 280, "the width never goes below the floor");

  // The width is column state: it survives a round trip away and back.
  await run('setScreen("patients", {view: "mcs"})');
  await run('setScreen("chats")');
  const back = byId("timeline").querySelector(".chat-feed");
  assert.equal(back.style.flexBasis, "280px", "the width reapplies on remount");
  assert.ok(back.classList.contains("chat-col-sized"), "the remounted column still respects its width");
  assert.equal(back.querySelector(".chat-col-grip").getAttribute("aria-valuenow"), "280", "the grip follows on remount");
  await run('setScreen("patients", {view: "mcs"})');
}

// The column heading button is the focus target the wave-3 rule names; chatRestoreAnchor is counted by
// wrapping it, and every check puts the wrapper, the phone breakpoint and any layout stub back.
const c5Head = key => a1Col(key).querySelector(".chat-col-title-button");
function c5CountRestores() {
  a1Run("globalThis.c5Restores = []; if (!globalThis.c5RestoreAnchor) globalThis.c5RestoreAnchor = chatRestoreAnchor; " +
    "chatRestoreAnchor = function (cs, anchor) {c5Restores.push(cs.key); return c5RestoreAnchor(cs, anchor);}");
  return () => a1Run('c5Restores.join(",")');
}
function c5UncountRestores() {
  a1Run("if (globalThis.c5RestoreAnchor) {chatRestoreAnchor = c5RestoreAnchor; globalThis.c5RestoreAnchor = null;}");
}
// Reachable by Tab: shown, enabled, and no hidden, inert or hidden-column ancestor.
function c5Reachable(node) {
  if (!node || node.disabled) return false;
  for (let at = node; at; at = at.parentNode) {
    if (at.hidden || at.inert || at.classList?.contains("chat-col-hidden")) return false;
  }
  return true;
}
function c5Rows(project, count = 3, name = `合成 ${project}`) {
  return Array.from({length: count}, (_, at) => a1Post(10 + count - at, {project_id: project, patient_name: name}));
}
const c5Api = (extra = () => null) => async (kind, values) => {
  const answer = await extra(kind, values);
  if (answer) return answer;
  if (kind !== "chats") return {items: [], next_cursor: null};
  if (values?.project != null) return {items: c5Rows(values.project), next_cursor: null, replies: []};
  return {items: [a1Post(3), a1Post(2), a1Post(1)], next_cursor: null, replies: []};
};

// A2-18 (#1071): the original opened from the comparison returns to the same two posts when the reader
// closes the detail, by its close button or by Esc; the pair is read and judged again. A detail closed
// by the program (a screen change, a scope change) does not bring the comparison back.
async function checkChatC5CompareReturnsAfterDetail(route) {
  const saved = a1Saved();
  const rows = [a2Post(2, 302, {unit_id: 301}), a2Post(1, 301)];
  const evidence = [];
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "people") return {items: []};
      if (kind === "evidence") {
        evidence.push(`${values.project}:${values.message}`);
        const row = rows.find(item => item.project_id === values.project && item.message_id === values.message);
        return {message: {...row, unit_id: 301, unit_project_ids: [301, 302], unit_kind: "patient"}};
      }
      return kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null};
    });
    for (const node of a1Col("feed").querySelectorAll(".chat-save")) node.onclick();
    a1Col("feed").querySelector(".chat-saved-open").onclick();
    await a1Flush();
    const tray = document.getElementById("chat-tray");
    for (const node of tray.querySelectorAll(".chat-tray-pick")) node.onclick();
    tray.querySelector(".chat-tray-compare").onclick();
    await a1Flush();
    const sheet = () => a1Run("chatCompareSheet");
    const cards = () => sheet()?.querySelectorAll(".chat-compare-card") || [];
    assert.equal(cards().length, 2, "the two posts compare");
    const openOriginal = async () => {
      cards()[0].querySelector(".chat-compare-original").onclick();
      await a1Flush();
      assert.equal(sheet(), null, "the comparison steps aside for the original");
      assert.ok(document.getElementById("detail").classList.contains("open"), "the original opens in the detail");
    };
    await openOriginal();
    const before = evidence.length;
    if (route === "button") document.getElementById("close-detail").onclick();
    else for (const handler of listeners.keydown) handler({key: "Escape", target: document.body, defaultPrevented: false, isComposing: false});
    await a1Flush();
    assert.equal(document.getElementById("detail").classList.contains("open"), false, "the detail closes");
    assert.ok(sheet(), `closing the detail by ${route === "button" ? "its close button" : "Esc"} returns to the comparison`);
    assert.equal(cards().length, 2, "with the same two posts");
    assert.deepEqual(evidence.slice(before).sort(), ["301:1", "302:2"], "both posts are read and judged again");
    // A detail the program closes does not bring the comparison back.
    await openOriginal();
    a1Run("closeDetail()");
    await a1Flush();
    assert.equal(sheet(), null, "a detail closed by the program does not reopen the comparison");
  } finally {await a2Close(saved);}
}

// A2-18r (#1071): returning to the comparison reads and judges the pair again. A pair whose rooms a link
// took away (their saves went with the column) does not come back; a pair the second judgment refuses comes
// back as a comparison that says it cannot compare, never as two cards.
async function checkChatC5CompareReturnRefused() {
  const saved = a1Saved();
  const rows = [a2Post(2, 302, {unit_id: 301}), a2Post(1, 301)];
  let split = false;
  try {
    a2ForgetUnits();
    const api = async (kind, values) => {
      if (kind === "people") return {items: []};
      if (kind === "evidence") {
        const row = rows.find(item => item.project_id === values.project && item.message_id === values.message);
        const rooms = split && values.project === 301 ? [301] : [301, 302];
        return {message: {...row, unit_id: 301, unit_project_ids: rooms, unit_kind: "patient"}};
      }
      return kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null};
    };
    const sheet = () => a1Run("chatCompareSheet");
    const toOriginal = async () => {
      for (const node of a1Col("feed").querySelectorAll(".chat-save")) if (node.getAttribute("aria-pressed") !== "true") node.onclick();
      a1Col("feed").querySelector(".chat-saved-open").onclick();
      await a1Flush();
      const tray = document.getElementById("chat-tray");
      for (const node of tray.querySelectorAll(".chat-tray-pick")) node.onclick();
      tray.querySelector(".chat-tray-compare").onclick();
      await a1Flush();
      assert.equal(sheet().querySelectorAll(".chat-compare-card").length, 2, "the two posts compare");
      sheet().querySelectorAll(".chat-compare-card")[0].querySelector(".chat-compare-original").onclick();
      await a1Flush();
      assert.ok(document.getElementById("detail").classList.contains("open"), "the original opens");
    };
    await a1Open(api, {cols: [301]});
    await toOriginal();
    await a1Run("showChats({cols: []})");
    await a1Flush();
    assert.equal(a1Run("chatSavedPosts.size"), 0, "the column the link left out took its saves");
    if (document.getElementById("detail").classList.contains("open")) document.getElementById("close-detail").onclick();
    await a1Flush();
    assert.equal(sheet(), null, "a pair that is no longer saved does not come back");

    await a1Open(api);
    await toOriginal();
    split = true;
    document.getElementById("close-detail").onclick();
    await a1Flush();
    assert.ok(sheet(), "the comparison comes back to be judged again");
    assert.equal(sheet().querySelectorAll(".chat-compare-card").length, 0, "a refused pair is not shown side by side");
    assert.match(content(sheet()), /確かめられないため(、)?比較できません/, "the comparison says it cannot compare");
  } finally {await a2Close(saved);}
}

// A2-18c (PR #1141): the original opened from the comparison belongs to its own post's patient, not to the
// button the tray was opened from. Opened from a patient column's 「保存」, closing that patient's column
// closes the detail too, so a save the column took away cannot be made again from a detail left open.
async function checkChatC5CompareDetailClosesWithColumn() {
  const saved = a1Saved();
  const rows = [a2Post(2, 302, {unit_id: 301}), a2Post(1, 301)];
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "people") return {items: []};
      if (kind === "evidence") {
        const row = rows.find(item => item.project_id === values.project && item.message_id === values.message);
        return {message: {...row, unit_id: 301, unit_project_ids: [301, 302], unit_kind: "patient"}};
      }
      return kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null};
    }, {cols: [301]});
    for (const node of a1Col("feed").querySelectorAll(".chat-save")) node.onclick();
    const entry = a1Col("p301").querySelector(".chat-saved-open");
    assert.ok(entry, "the patient column carries its own 「保存」");
    entry.focus();
    entry.onclick();
    await a1Flush();
    const tray = document.getElementById("chat-tray");
    for (const node of tray.querySelectorAll(".chat-tray-pick")) node.onclick();
    tray.querySelector(".chat-tray-compare").onclick();
    await a1Flush();
    const sheet = a1Run("chatCompareSheet");
    assert.equal(sheet.querySelectorAll(".chat-compare-card").length, 2, "the two posts compare");
    sheet.querySelectorAll(".chat-compare-card")[0].querySelector(".chat-compare-original").onclick();
    await a1Flush();
    assert.ok(document.getElementById("detail").classList.contains("open"), "the original opens in the detail");
    await a1Run("closeChatColumn(301)");
    await a1Flush();
    assert.equal(a1Run("chatSavedPosts.size"), 0, "closing the patient's column takes its saves");
    assert.equal(document.getElementById("detail").classList.contains("open"), false,
      "closing the patient's column closes the original opened from the comparison");
    assert.equal(a1Run("chatCompareSheet"), null, "and nothing brings the comparison back");
  } finally {await a2Close(saved);}
}

// A2-19 (#1071): the post detail offers 「あとで確認」 with the card's own control: the post and each reply
// in the thread are saved as references only, and the card in the column shows the same state.
async function checkChatC5DetailSave() {
  const saved = a1Saved();
  const reply = a1Post(51, {project_id: 101, parent_id: 1, body_text: "合成の返信 51"});
  const rows = [a2Post(1, 101, {stored_replies: 1, reply_count: 1})];
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "people") return {items: []};
      if (kind === "thread") return {project_id: values.project, items: [{...reply}], next_cursor: null};
      if (kind === "evidence") return {message: {...[...rows, reply].find(item => item.message_id === values.message)}};
      return kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null};
    });
    a1Col("feed").querySelector(".reply-link").onclick();
    await a1Flush();
    const detail = document.getElementById("detail-content");
    const button = key => detail.querySelectorAll(".chat-save").find(node => node.dataset.key === key);
    assert.ok(button("101:1"), "the detail offers 「あとで確認」 for the post");
    assert.ok(button("101:51"), "and for the reply in its thread");
    const untouched = button("101:51").firstElementChild, mark = button("101:1").firstElementChild;
    assert.match(content(button("101:1")), /一時保存/);
    button("101:1").onclick();
    assert.equal(button("101:1").firstElementChild, mark, "toggling does not rebuild its controls");
    assert.equal(button("101:51").firstElementChild, untouched, "other replies are left alone");
    assert.equal(button("101:1").getAttribute("aria-label"), "あとで確認に一時保存");
    assert.equal(button("101:1").getAttribute("aria-pressed"), "true", "the post is saved from the detail");
    assert.deepEqual(JSON.parse(a1Run('JSON.stringify(Object.keys(chatSavedPosts.get("101:1")).sort())')),
      ["changedAt", "generation", "message", "parent", "project", "savedAt", "unit", "unitKind"], "as a reference only, no text and no name");
    const card = a1Col("feed").querySelectorAll(".chat-save").find(node => node.dataset.key === "101:1");
    assert.equal(card.getAttribute("aria-pressed"), "true", "the column's card shows the same state");
    button("101:51").onclick();
    assert.equal(a1Run('chatSavedPosts.get("101:51").unit'), 101, "a reply takes the unit of the post it answers");
    assert.match(content(a1Col("feed").querySelector(".chat-saved-open")), /保存 2/, "the tray holds both");
  } finally {await a2Close(saved);}
}

// A2-6 (#1067, C4 holdover): the field is read in Japan time to its edge. 1970-01-01 00:00 in Japan is
// accepted and read from the earliest second the server takes (0); a minute earlier is refused. The field
// carries no upper bound fixed when it was drawn (it would go stale); the panel checks on submit.
async function checkChatC5SinceJstBoundary() {
  const saved = a1Saved();
  const reads = [];
  try {
    a2ForgetUnits();
    await a1Open(a2bVisitApi(reads), {cols: [101]});
    a1Run('chatColumnState.get("p101").visitPeriod = "since"; chatColumnState.get("p101").visitChangesOpen = true');
    a1Col("p101").querySelector(".chat-visit").sync();
    await a1Flush();
    const visit = () => a1Col("p101").querySelector(".chat-visit");
    const submit = async value => {
      const form = visit().querySelector(".chat-visit-since");
      form.querySelector("input").value = value;
      await form.onsubmit({preventDefault() {}});
      await a1Flush();
    };
    assert.ok(!visit().querySelector(".chat-visit-since").querySelector("input").max, "no upper bound is fixed into the field when it is drawn");
    reads.length = 0;
    await submit("1970-01-01T00:00");
    assert.equal(reads.length, 1, "the first minute of 1970 in Japan time is read");
    assert.equal(reads[0][1].since, 0, "from the earliest second the server takes");
    assert.doesNotMatch(content(visit()), /1970年より前/);
    await submit("1969-12-31T23:59");
    assert.equal(reads.length, 1, "a minute before 1970 in Japan time is not read");
    assert.match(content(visit()), /1970年より前/, "and the panel says why");
  } finally {await a2Close(saved);}
}

// A3-1 (#1061): choosing a column again from the PC's patient list keeps the list open and says which
// column is shown, through a status inside the list; closing the list puts focus on that column's heading.
async function checkChatC5ListReselection() {
  const saved = a1Saved();
  const path = require("node:path");
  const markup = fs.readFileSync(path.join(path.dirname(process.argv[2]), "index.html"), "utf8");
  const sidebar = markup.match(/<aside id="sidebar"[\s\S]*?<\/aside>/)?.[0] || "";
  assert.match(sidebar, /<[a-z]+ id="chat-list-status"[^>]*role="status"/, "the status sits inside the patient list (#sidebar)");
  try {
    await a1Open(c5Api(), {cols: [101, 102]});
    a1Run('chatColumnState.get("p101").name = "合成 一郎"; chatColumnState.get("p102").name = "合成 二郎"');
    document.getElementById("patients-toggle").focus();
    a1Run("shell.openList(true)");
    document.getElementById("patient-search").focus();
    await a1Run("focusChatColumn(101)");
    assert.equal(document.body.classList.contains("list-open"), true, "the wide list stays open");
    assert.equal(document.activeElement, document.getElementById("patient-search"), "focus stays in the list");
    assert.equal(document.getElementById("chat-list-status").textContent, "合成 一郎の列を表示中", "the list says which column is shown");
    await a1Run("focusChatColumn(102)");
    assert.equal(document.getElementById("chat-list-status").textContent, "合成 二郎の列を表示中");
    a1Run("shell.openList(false)");
    assert.equal(document.activeElement, c5Head("p102"), "closing the list puts focus on the chosen column's heading");
  } finally {
    a1Run("shell.openList(false)");
    await a1Close(saved);
  }
}

// A3-2 (#1061〜#1072): one rule for focus. When the pressed control goes away, is disabled, or its column
// leaves the view, focus moves to that column's heading and the column is brought into view; a control
// that stays keeps focus, with its column in view. After 「さらに過去の投稿を表示」 and 「以前の返信を表示」
// focus moves to the first post added.
async function checkChatC5FocusRule() {
  const saved = a1Saved();
  const asked = [];
  const api = c5Api((kind, values) => {
    if (kind !== "chats") return null;
    asked.push(values?.project ?? "feed");
    if (values?.project === 999) throw Object.assign(new Error("合成の拒否"), {code: "project_not_allowed"});
    if (values?.project != null) return null;
    if (values?.cursor === "c1") return {items: [a1Post(1)], next_cursor: null, replies: []};
    if (values?.replies_cursor === "r1") {
      return {items: [], next_cursor: null, replies: [a1Post(5, {parent_id: 2, posted_at_ts: a1Day + 25})], replies_next_cursor: null};
    }
    return {items: [a1Post(3), a1Post(2)], next_cursor: "c1", replies: [], replies_truncated: true, replies_next_cursor: "r1"};
  });
  const tool = (key, cls) => a1Col(key).querySelector(`.${cls}`);
  const move = (key, dir) => a1Col(key).querySelectorAll(".chat-col-move").find(node => node.dataset.dir === String(dir));
  const unscrolled = (...keys) => {for (const key of keys) a1Col(key).scrollOptions = null;};
  try {
    await a1Open(api, {cols: [101, 102, 103]});
    // 固定: the button stays; it keeps focus and its column comes into view.
    unscrolled("p102");
    tool("p102", "chat-col-pin").focus();
    tool("p102", "chat-col-pin").onclick();
    assert.equal(a2Columns(), "feed,p102,p101,p103");
    assert.equal(document.activeElement, tool("p102", "chat-col-pin"), "固定: the pin keeps focus");
    assert.ok(a1Col("p102").scrollOptions, "固定: the moved column is brought into view");
    // 左へ to the pinned boundary: the button is disabled, so the heading takes focus.
    unscrolled("p103");
    move("p103", -1).focus();
    move("p103", -1).onclick();
    assert.equal(a2Columns(), "feed,p102,p103,p101");
    assert.equal(move("p103", -1).disabled, true, "the move stops at the pinned run");
    assert.equal(document.activeElement, c5Head("p103"), "左へ at the boundary: focus moves to the column's heading");
    assert.ok(a1Col("p103").scrollOptions, "and the column is brought into view");
    // 最大化 and back: the control stays; it keeps focus with its column in view, and the column stays selected.
    tool("p101", "chat-col-maximize").onclick();
    assert.equal(a1Run("chatWorkspace.maximized"), "p101");
    unscrolled("p101");
    tool("p101", "chat-col-maximize").focus();
    tool("p101", "chat-col-maximize").onclick();
    assert.equal(a1Run("chatWorkspace.maximized"), null);
    assert.equal(document.activeElement, tool("p101", "chat-col-maximize"), "元の表示に戻す: the control keeps focus");
    assert.ok(a1Col("p101").scrollOptions, "元の表示に戻す: its column is brought into view");
    assert.equal(a1Run("chatWorkspace.activeKey"), "p101", "the column worked on stays selected");
    // Closing a column that is not selected: focus moves to the selected column's heading, in view.
    unscrolled("p101");
    tool("p103", "chat-col-close").focus();
    await tool("p103", "chat-col-close").onclick();
    assert.equal(document.activeElement, c5Head("p101"), "closing another column hands focus to the selected column's heading");
    assert.ok(a1Col("p101").scrollOptions, "and brings it into view");
    // A column the server refuses closes to the feed; focus follows the selection there.
    await a1Run("openOrFocusChatColumn(999)");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p102,p101", "the refused column closes");
    assert.equal(a1Run("chatWorkspace.activeKey"), "feed");
    assert.equal(document.activeElement, c5Head("feed"), "after a refused column closes, focus is on the feed's heading");
    // 「さらに過去の投稿を表示」: focus moves to the first post added.
    a1Col("feed").querySelector(".chat-more").focus();
    a1Col("feed").querySelector(".chat-more").onclick();
    await a1Flush();
    assert.equal(document.activeElement?.dataset?.message, "101:1", "after older posts load, focus is on the first one added");
    // 「以前の返信を表示」: the same, for the reply merged by its time.
    const replies = a1Col("feed").querySelector(".chat-replies-more");
    assert.equal(replies.hidden, false, "the replies continuation is offered");
    replies.focus();
    replies.onclick();
    await a1Flush();
    assert.equal(document.activeElement?.dataset?.message, "101:5", "after older replies load, focus is on the first one added");
  } finally {await a1Close(saved);}
  for (const [selector, id] of [[".chat-more", 1], [".chat-replies-more", 5]]) {
    const previous = a1Saved();
    try {
      await a1Open(api, {cols: []});
      const button = a1Col("feed").querySelector(selector);
      const posts = a1Col("feed").querySelector(".chat-col-posts");
      button.focus();
      button.onclick();
      posts.scrollTop = 173;
      await a1Flush();
      assert.ok(a1Run('chatColumnState.get("feed").items').some(row => row.message_id === id));
      assert.notEqual(document.activeElement?.dataset?.message, "101:" + id);
      assert.equal(posts.scrollTop, 173, "a scroll while waiting wins over the automatic jump");
    } finally {await a1Close(previous);}
  }
  for (const hidden of ["chat-col-hidden", "chat-col-collapsed"]) {
    const previous = a1Saved();
    try {
      await a1Open(api, {cols: []});
      const cs = a1Run('chatColumnState.get("feed")');
      const more = cs.el.querySelector(".chat-more");
      cs.postsEl.scrollTop = cs.scrollTop = 173;
      more.focus();
      more.onclick();
      cs.el.classList.add(hidden);
      cs.postsEl.scrollTop = 0; // The hidden scroll box has no layout.
      cs.postsEl.dispatchEvent({type: "scroll"});
      await a1Flush();
      assert.ok(cs.items.some(row => row.message_id === 1));
      assert.equal(cs.scrollTop, 173, "paging in a hidden column keeps its place");
      assert.notEqual(document.activeElement?.dataset?.message, "101:1");
      cs.el.classList.remove(hidden);
      a1Run('chatShowPlace(chatColumnState.get("feed"))');
      assert.equal(cs.postsEl.scrollTop, 173);
    } finally {await a1Close(previous);}
  }
  for (const reply of [false, true]) {
    const previous = a1Saved();
    try {
      await a1Open(api, {cols: []});
      const cs = a1Run('chatColumnState.get("feed")');
      const seek = reply ? "101:5" : "101:1";
      cs.items.push(a1Post(reply ? 5 : 1, reply ? {parent_id: 2} : {}));
      cs.anchor = {message: seek, delta: -4};
      cs.postsEl.scrollTop = 172;
      a1Run('chatSetFilters(chatColumnState.get("feed"), new Set(["medication"]))');
      // Refreshing the filtered view discarded the older pages.
      cs.items.pop();
      cs.anchor = null;
      cs.postsEl.scrollTop = 0;
      const calls = asked.length;
      a1Run('chatSetFilters(chatColumnState.get("feed"), new Set())');
      await a1Flush();
      assert.equal(cs.restoreFailed, reply, "report the missing reply without searching parent pages");
      assert.equal(asked.length - calls, reply ? 0 : 1);
      if (!reply) assert.ok(cs.items.some(item => item.message_id === 1));
    } finally {await a1Close(previous);}
  }
}

// A3-2 (#1061): the switcher sheet chooses a patient at the column limit: the sheet closes, the feed says
// why, and focus is on the feed's heading (not on the heading the sheet was opened from, now hidden).
async function checkChatC5FocusAtLimit() {
  const saved = a1Saved(), mobile = sandbox.mobileColumns;
  try {
    sandbox.mobileColumns = () => true;
    await a1Open(c5Api(), {cols: Array.from({length: 20}, (_, index) => 1000 + index)});
    a1Run('setActiveChatColumn("p1000")');
    c5Head("p1000").focus();
    a1Run("openChatSwitcher()");
    a1Run("closeChatSwitcher(); openOrFocusChatColumn(3000)");
    await a1Flush();
    assert.equal(a1Run("chatWorkspace.activeKey"), "feed", "the limit hands the selection to the feed");
    assert.match(content(a1Col("feed")), /患者の列は20人までです/);
    assert.equal(document.activeElement, c5Head("feed"), "focus is on the feed's heading, where the notice is");
  } finally {
    sandbox.mobileColumns = mobile;
    await a1Close(saved);
  }
}

// A3-2y (#1061): focus moves to the first post added only while it is still where the reader asked from
// (the column, or nowhere): a reader who moved on before the answer keeps their place, and a read that was
// cancelled leaves nothing behind that a later automatic read (the place search) would act on.
async function checkChatC5FocusAddedYields() {
  const saved = a1Saved();
  let release = null;
  const api = c5Api((kind, values) => {
    if (kind !== "chats" || values?.project != null) return null;
    if (values?.cursor === "c1") {
      const answer = {items: [a1Post(1)], next_cursor: null, replies: []};
      return release ? answer : new Promise(resolve => {release = () => resolve(answer);});
    }
    return {items: [a1Post(3), a1Post(2)], next_cursor: "c1", replies: []};
  });
  const search = document.getElementById("patient-search");
  try {
    await a1Open(api);
    const more = () => a1Col("feed").querySelector(".chat-more");
    more().focus();
    more().onclick();
    await a1Flush();
    search.focus();
    release();
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").items.some(row => row.message_id === 1)'), true, "the older post is read");
    assert.equal(document.activeElement, search, "a reader who moved on before the answer keeps their place");

    release = null;
    await a1Open(api);
    more().focus();
    more().onclick();
    await a1Flush();
    a1Run('chatCancelRead(chatColumnState.get("feed"))');
    document.activeElement = document.body;
    release = () => {};
    await a1Run('chatReadColumn(chatColumnState.get("feed"), {page: true})');
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").items.some(row => row.message_id === 1)'), true, "the later read adds the post");
    assert.equal(document.activeElement, document.body, "a cancelled read's request does not move focus on a later read");

    // Moving within the same column (to its heading) before the answer is moving on too, for both continuations.
    release = null;
    await a1Open(api);
    more().focus();
    more().onclick();
    await a1Flush();
    c5Head("feed").focus();
    release();
    await a1Flush();
    assert.equal(document.activeElement, c5Head("feed"), "a reader who moved to the column's heading keeps their place");
    let releaseReplies = null;
    await a1Open(c5Api((kind, values) => {
      if (kind !== "chats" || values?.project != null) return null;
      if (values?.replies_cursor === "r1") return new Promise(resolve => {releaseReplies = () => resolve(
        {items: [], next_cursor: null, replies: [a1Post(5, {parent_id: 2, posted_at_ts: a1Day + 25})], replies_next_cursor: null});});
      return {items: [a1Post(3), a1Post(2)], next_cursor: null, replies: [], replies_truncated: true, replies_next_cursor: "r1"};
    }));
    const repliesMore = a1Col("feed").querySelector(".chat-replies-more");
    repliesMore.focus();
    repliesMore.onclick();
    await a1Flush();
    c5Head("feed").focus();
    releaseReplies();
    await a1Flush();
    assert.equal(a1Run('chatColumnState.get("feed").items.some(row => row.message_id === 5)'), true, "the older reply is read");
    assert.equal(document.activeElement, c5Head("feed"), "the same holds after older replies");
  } finally {await a1Close(saved);}
}

// A3-3 (#1062・#1063, presumed): on a phone, a column redrawn while hidden keeps its place (a hidden
// scroll box reads 0 and takes no position), and shown again it is put back once.
async function checkChatC5HiddenColumnKeepsPlace() {
  const saved = a1Saved(), mobile = sandbox.mobileColumns, rect = Object.getOwnPropertyDescriptor(Element.prototype, "getBoundingClientRect");
  const key = 'chatColumnState.get("p101")';
  try {
    sandbox.mobileColumns = () => true;
    await a1Open(c5Api((kind, values) => kind === "chats" && values?.project != null ? {items: c5Rows(values.project, 10), next_cursor: null, replies: []} : null),
      {cols: [101, 102]});
    a1Run('setActiveChatColumn("p101")');
    await a1Flush();
    const column = a1Col("p101"), posts = column.querySelector(".chat-col-posts");
    const hidden = () => column.classList.contains("chat-col-hidden");
    // A browser lays nothing out in a display:none column.
    let top = 0;
    Object.defineProperty(posts, "scrollTop", {configurable: true, get: () => hidden() ? 0 : top, set: value => {if (!hidden()) top = value;}});
    Element.prototype.getBoundingClientRect = function () {
      if (this.closest(".chat-col")?.classList.contains("chat-col-hidden")) return {top: 0, bottom: 0};
      if (this.className.split(" ").includes("chat-col-posts")) return {top: 100, bottom: 600};
      const box = this.closest(".chat-col-posts");
      if (!box) return {top: 0, bottom: 0};
      const at = 100 + box.querySelectorAll(".post").indexOf(this) * 50 - box.scrollTop;
      return {top: at, bottom: at + 50};
    };
    top = 300;
    a1Run(`${key}.scrollTop = 300; ${key}.anchor = {message: "101:14", delta: 0}`);
    a1Run('setActiveChatColumn("p102")');
    assert.ok(hidden(), "the other column hides p101 on a phone");
    a1Run(`renderChatPosts(${key})`);
    assert.equal(a1Run(`${key}.scrollTop`), 300, "a redraw while hidden keeps the column's place");
    const restores = c5CountRestores();
    a1Run('setActiveChatColumn("p101")');
    assert.equal(restores(), "p101", "shown again, the column puts its place back once");
    assert.equal(posts.scrollTop, 300, "at the same place");
  } finally {
    c5UncountRestores();
    if (rect) Object.defineProperty(Element.prototype, "getBoundingClientRect", rect);
    else delete Element.prototype.getBoundingClientRect;
    sandbox.mobileColumns = mobile;
    await a1Close(saved);
  }
}

// A3-4 (#1063, presumed): after a round trip through another screen, the PC deck puts each column's
// place back once, after every column is mounted and shown (not once at mount and again after).
async function checkChatC5RoundTripRestoresOnce() {
  const saved = a1Saved();
  try {
    await a1Open(c5Api(), {cols: [101, 102, 103]});
    a1Run('for (const key of chatWorkspace.columns) {const cs = chatColumnState.get(key); const row = cs.items[0]; cs.anchor = row ? {message: `${row.project_id}:${row.message_id}`, delta: 0} : null;}');
    await a1Run('setScreen("patients", {view: "mcs"})');
    const restores = c5CountRestores();
    await a1Run('setScreen("chats")');
    await a1Flush();
    const counts = {};
    for (const key of restores().split(",").filter(Boolean)) counts[key] = (counts[key] || 0) + 1;
    assert.deepEqual(counts, {feed: 1, p101: 1, p102: 1, p103: 1}, "each column's place is put back once per round trip");
  } finally {
    c5UncountRestores();
    await a1Close(saved);
  }
}

// A3-5 (#1062): the heading button opens the switcher only on a phone: there it announces a dialog; on the
// PC it carries no 「表示を切り替える」 tooltip and no popup. Crossing the breakpoint updates both.
async function checkChatHeadingRotation() {
  const saved = a1Saved(), create = document.createElement;
  try {
    await a1Open(c5Api(), {cols: [101, 102]});
    a1Run('setActiveChatColumn("p102")');
    document.createElement = tag => {
      const node = create(tag);
      if (tag === "dialog") {
        node.showModal = () => {node.open = true; node.focus();};
        node.close = () => {node.open = false; node.onclose();};
      }
      return node;
    };
    for (const key of ["p101", "p102"]) {
      const title = c5Head(key), sub = title.querySelector(".chat-col-sub");
      title.getClientRects = () => a1Col(key).inert ? [] : [{}];
      sub.clientWidth = 80;
      sub.scrollWidth = 130;
      title.onclick();
      const dialog = a1Col(key).querySelector("dialog[open]");
      assert.ok(dialog, "a truncated column title opens the full heading");
      chatBreakpoint.change(true);
      assert.equal(dialog.open, key === "p102", "only the visible column can keep its modal open");
      if (dialog.open) dialog.close();
      assert.equal(document.activeElement, c5Head("p102"));
      chatBreakpoint.change(false);
    }
  } finally {
    document.createElement = create;
    chatBreakpoint.change(false);
    await a1Close(saved);
  }
}

async function checkChatC5HeadingButtonAttrs() {
  const saved = a1Saved(), show = sandbox.showHeading;
  try {
    await a1Open(c5Api(), {cols: [101]});
    for (const key of ["feed", "p101"]) {
      assert.equal(c5Head(key).getAttribute("title"), null, `PC: the ${key} heading carries no switch tooltip`);
      assert.equal(c5Head(key).getAttribute("aria-haspopup"), null, `PC: the ${key} heading opens nothing`);
    }
    chatBreakpoint.change(true);
    for (const key of ["feed", "p101"]) assert.equal(c5Head(key).getAttribute("aria-haspopup"), "dialog", `phone: the ${key} heading opens the switcher`);
    chatBreakpoint.change(false);
    for (const key of ["feed", "p101"]) assert.equal(c5Head(key).getAttribute("aria-haspopup"), null, `back on the PC the ${key} heading opens nothing`);
    const title = c5Head("p101"), sub = title.querySelector(".chat-col-sub");
    let shown;
    sandbox.showHeading = (...args) => {shown = args;};
    sub.clientWidth = 80;
    sub.scrollWidth = 130;
    a1Run("syncChatMobileVisibility()");
    assert.equal(title.getAttribute("aria-haspopup"), "dialog");
    title.onclick();
    assert.equal(shown[0], title.querySelector(".chat-col-name"));
    assert.equal(shown[1], sub);
    assert.equal(shown[2], title);
    assert.equal(shown[3].owner, a1Col("p101"), "the full heading leaves with its patient column");
    shown = null;
    sub.clientWidth = sub.scrollWidth;
    a1Run("syncChatMobileVisibility()");
    assert.equal(title.getAttribute("aria-haspopup"), null);
    title.onclick();
    assert.equal(shown, null);
  } finally {
    sandbox.showHeading = show;
    chatBreakpoint.change(false);
    await a1Close(saved);
  }
}

// A3-6 (#1062・#1063): a link that leaves a column out forgets that column; a link whose columns the scope
// excludes says in the feed how many it closed and which MCS IDs, and keeps none of them in memory.
async function checkChatC5LinkDropsColumns() {
  const saved = a1Saved();
  try {
    await a1Open(c5Api((kind, values) => kind === "hc/scope" ? {scope: values.scope, patients: [], projects: [101]} : null), {cols: [101, 102]});
    a1Run('for (const key of ["p101", "p102"]) {const row = chatColumnState.get(key).items[0]; chatSavedPosts.set(chatSaveKey(row), chatSaveRef(row));} syncChatSaved()');
    assert.equal(a1Run("chatSavedPosts.size"), 2);
    a1Run('chatFlow = {sig: chatScopeSig(), date: "2026-12-20", steps: [{visitId: 1, patientId: 1, project: 102, name: "合成 102", time: "09:00", visitDate: "2026-12-20"}], at: 0}; syncChatFlowBars()');
    const card = a1Col("p102").querySelector(".post");
    sandbox.c5Opener = card;
    await a1Run('openDetail(chatColumnState.get("p102").items[0], {opener: c5Opener})');
    await a1Flush();
    assert.ok(document.getElementById("detail").classList.contains("open"), "the post of the column to drop is open in the detail");
    sandbox.location.hash = "#screen=chats&cols=101";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p101");
    assert.equal(a1Run('chatColumnState.has("p102")'), false, "a column the link leaves out is forgotten");
    assert.equal(a1Run("[...chatSavedPosts.values()].map(ref => ref.project).join(\",\")"), "101",
      "only the dropped column's saved posts go; the kept patient's stay");
    assert.equal(a1Run("chatFlow"), null, "the visit flow on the dropped column ends");
    assert.equal(document.getElementById("detail").classList.contains("open"), false, "the dropped patient's detail closes");
    // A link past the column limit opens 20 and keeps nothing of the rest.
    a1Run('chatColumn("p1120").name = "合成 上限の外"');
    sandbox.location.hash = "#screen=chats&cols=" + Array.from({length: 21}, (_, at) => 1100 + at).join(",");
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    assert.equal(a1Run('chatColumnState.has("p1119")'), true, "the 20th column opens");
    assert.equal(a1Run('chatColumnState.has("p1120")'), false, "a column the limit leaves out is not kept");
    // A patient named apart from a full link (project) is not opened past the limit, nor kept.
    a1Run('chatColumn("p1121").name = "合成 上限の外"');
    await a1Run("showChats({cols: " + JSON.stringify(Array.from({length: 20}, (_, at) => 1100 + at)) + ", project: 1121})");
    await a1Flush();
    assert.equal(a1Run('chatWorkspace.columns.includes("p1121")'), false, "the named patient past the limit does not open");
    assert.equal(a1Run('chatColumnState.has("p1121")'), false, "a named patient the limit leaves out is not kept");
    sandbox.location.hash = "#screen=chats&cols=101";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    await a1Run('applyScope("合成範囲")');
    await a1Flush();
    sandbox.location.hash = "#screen=chats&cols=101,102,103";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p101", "only the column the scope allows opens");
    const notice = a1Col("feed").querySelector(".chat-deck-notice");
    assert.ok(notice, "the feed says why the link's other columns did not open");
    assert.match(content(notice), /閲覧範囲の外のため、2件の列を閉じました（MCS ID 102・103）/);
    assert.equal(a1Run('chatColumnState.has("p102") || chatColumnState.has("p103")'), false, "and keeps none of them in memory");
  } finally {
    await a1Run('applyScope("all")');
    await a1Flush();
    await a1Close(saved);
  }
}

// A3-7 (#1070・#1071): 「保存」 and 「訪問の順に開く」 stay reachable when the feed is folded, when a patient
// column is maximized and on a phone showing a patient column, and they open from there.
async function checkChatC5EntriesEverywhere() {
  const saved = a1Saved();
  const path = require("node:path");
  const css = fs.readFileSync(path.join(path.dirname(process.argv[2]), "mcs.css"), "utf8");
  const entries = key => a1Col(key).querySelector(".chat-deck-entries");
  const opens = (where, key) => {
    const box = entries(key);
    assert.ok(box, `${where}: the entries are in the ${key} column`);
    const tray = box.querySelector(".chat-saved-open"), flow = box.querySelector(".chat-flow-open");
    assert.ok(c5Reachable(tray) && c5Reachable(flow), `${where}: both entries can be reached by Tab`);
    tray.onclick();
    assert.ok(a1Run("chatTraySheet"), `${where}: 「保存」 opens the tray`);
    a1Run("closeChatSavedTray({restore: false})");
    flow.onclick();
    assert.ok(a1Run("chatFlowSheet"), `${where}: 「訪問の順に開く」 opens the picker`);
    a1Run("closeChatFlow({restore: false})");
  };
  try {
    await a1Open(c5Api(), {cols: [101]});
    // Folded feed: the collapse rule leaves the entries shown.
    a1Run('setActiveChatColumn("feed")');
    a1Col("feed").querySelector(".chat-feed-fold").onclick();
    assert.ok(a1Col("feed").classList.contains("chat-col-collapsed"));
    const previousRecovery = a1Run("connection.recovery");
    try {
      a1Run("connection.recovery = {}");
      ioFire(a1Col("p101"), false, options => options.rootMargin === "0px");
      assert.equal(a1Run('chatColumn("p101").near && !chatColumn("p101").inView'), true);
      await a1Run('chatPerformRead(chatColumn("p101"), "first")');
      assert.ok(a1Run("connection.recovery"), "an offscreen prefetch cannot finish recovery for the folded feed");
      ioFire(a1Col("p101"), true, options => options.rootMargin === "0px");
      await a1Run('chatPerformRead(chatColumn("p101"), "first")');
      assert.equal(a1Run("connection.recovery"), null, "the visible patient read completes recovery with an active folded feed");
    } finally {a1Run("connection").recovery = previousRecovery;}
    const kept = css.match(/\.chat-col-collapsed \.chat-col-head > :not\(([^)]*)\)/)?.[1].split(",").map(part => part.trim()) || [];
    assert.ok(kept.includes(".chat-deck-entries"), "a folded feed keeps its entries shown");
    opens("folded feed", "feed");
    a1Col("feed").querySelector(".chat-feed-fold").onclick();
    assert.equal(entries("p101")?.hidden ?? true, true, "on the PC with the feed shown, a patient column adds no second set");
    // Maximized patient column: the feed is hidden, the column carries the entries.
    a1Col("p101").querySelector(".chat-col-maximize").onclick();
    assert.equal(a1Col("feed").inert, true, "the feed is hidden while a column is maximized");
    opens("maximized", "p101");
    a1Run("chatRestoreLayout({focus: false})");
    // Phone showing a patient column.
    chatBreakpoint.change(true);
    a1Run('setActiveChatColumn("p101")');
    assert.equal(a1Col("feed").inert, true, "the phone shows one column");
    const phone = a1Col("p101");
    const toggle = phone.querySelector(".chat-filter-toggle");
    const filters = phone.querySelector(".chat-filters");
    assert.equal(toggle.getAttribute("aria-controls"), filters.id);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    assert.equal(filters.hidden, true);
    assert.equal(phone.querySelector(".chat-quick-filters").hidden, true);
    assert.equal(filters.contains(entries("p101")), true);
    assert.ok(filters.querySelector(".chat-density") && filters.querySelector(".chat-timeline-link"));
    toggle.onclick();
    assert.equal(filters.hidden, false);
    opens("phone", "p101");
    const escape = {key: "Escape", preventDefault() {}, stopPropagation() {}};
    filters.listeners.keydown(escape);
    assert.equal(filters.hidden, true);
    assert.equal(document.activeElement, toggle);
    toggle.onclick({detail: 0});
    assert.equal(document.activeElement.dataset.filter, "all");
    filters.listeners.keydown({...escape, keyCode: 229});
    assert.equal(filters.hidden, false, "a composing Escape is for the input method");
    filters.querySelector(".chat-filter-done").onclick();
    assert.equal(filters.hidden, true);
    assert.equal(document.activeElement, phone.querySelector(".chat-col-posts"));
    toggle.onclick();
    toggle.listeners.keydown(escape);
    assert.equal(filters.hidden, true);
    assert.equal(document.activeElement, toggle);
    const expand = phone.querySelector(".chat-read-toggle");
    const name = phone.querySelector(".chat-col-title-button");
    assert.equal(expand.hidden, false);
    const place = phone.querySelector(".chat-col-posts");
    place.scrollTop = 132;
    expand.click();
    assert.equal(document.body.classList.contains("chat-reading"), true);
    assert.equal(expand.textContent, "戻す");
    assert.equal(document.activeElement, expand, "the moved control keeps keyboard focus");
    assert.equal(phone.querySelector(".chat-read-refresh").hidden, false);
    assert.equal(filters.contains(phone.querySelector(".chat-col-close")), true);
    assert.equal(phone.querySelector(".chat-col-title-button"), name);
    assert.equal(place.scrollTop, 132);
    expand.click();
    assert.equal(document.body.classList.contains("chat-reading"), false);
    assert.equal(phone.querySelector(".chat-col-head").contains(phone.querySelector(".chat-col-close")), true);
    expand.click();
    chatBreakpoint.change(false);
    assert.equal(document.body.classList.contains("chat-reading"), false);
    assert.equal(expand.hidden, true);
    assert.equal(document.activeElement, document.getElementById("board-expand"));
    assert.ok(phone.querySelector(".chat-col-head").contains(entries("p101")));
    assert.equal(phone.querySelectorAll(".chat-density").length, 1);
    chatBreakpoint.change(true);
    assert.equal(document.activeElement, expand, "the active column restores its phone control");
    a1Run('syncScopeName("mine")');
    assert.ok(phone.querySelector(".chat-reading-scope").textContent);
    a1Run('syncScopeName("all")');
    assert.equal(phone.querySelector(".chat-reading-scope").textContent, "");
  } finally {
    chatBreakpoint.change(false);
    await a1Close(saved);
  }
}

// A3-8 (#1069): a condition the loaded posts cannot decide says so in words inside the filter bar (its
// name and the reason), not only in a tooltip; with every condition decidable the line is absent.
async function checkChatC5FilterReasons() {
  const saved = a1Saved();
  const decided = a1Post(1, {summary_state: "done", summary_lines: ["合成の要約"], urgency: {level: null, review: null},
    flags: {mention_self: {value: false}}, sender_own_station: false, mention_own_station: false});
  const reasons = async rows => {
    await a1Open(async kind => kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null});
    a1Col("feed").querySelector(".chat-filter-toggle").onclick();
    return a1Col("feed").querySelector(".chat-filters").querySelector(".chat-filter-reasons");
  };
  try {
    const line = await reasons([a1Post(2, {body_state: "snippet", body_text: ""})]);
    assert.ok(line && !line.hidden, "the bar says which conditions cannot be decided");
    assert.match(content(line), /判定できない条件: [^\n]*添付/, "naming the condition");
    assert.match(content(line), /判定に必要な情報がありません/, "and the reason");
    await a1Close(saved);
    const noZones = await reasons([decided]);
    assert.ok(!noZones.hidden && content(noZones).includes("薬剤"), "plain summaries cannot prove a medication is absent");
    await a1Close(saved);
    const none = await reasons([{...decided, summary_zones: [{key: "condition", label: "状態", items: [{text: "合成の要約"}]}]}]);
    assert.ok(!none || none.hidden, "with every condition decidable the line is absent");
  } finally {await a1Close(saved);}
}

// A3-9 (#1072): Alt+←/→ on the width grip resizes and never moves the column; a link that lists a pinned
// column after an unpinned one opens with the pinned column first.
async function checkChatC5GripAndPinnedOrder() {
  const saved = a1Saved();
  try {
    await a1Open(c5Api(), {cols: [101, 102]});
    const grip = a1Col("p101").querySelector(".chat-col-grip");
    const event = {altKey: true, key: "ArrowRight", target: grip, preventDefault() {}, stopPropagation() {}};
    grip.listeners.keydown(event);
    a1Col("p101").listeners.keydown(event);  // the key bubbles to the column
    assert.equal(a2Columns(), "feed,p101,p102", "Alt+→ on the grip does not move the column");
    a1Col("p102").querySelector(".chat-col-pin").onclick();
    assert.equal(a2Columns(), "feed,p102,p101");
    sandbox.location.hash = "#screen=chats&cols=101,102";
    await a1Run("restoreScreenFromHash()");
    await a1Flush();
    assert.equal(a2Columns(), "feed,p102,p101", "a pinned column listed after an unpinned one opens first");
    assert.equal(a2Hash(), "102,101", "and the link follows");
  } finally {await a1Close(saved);}
}

// A3-10 (#1065・#1066): an older server's feed offers the patient screen next to its truncation note; a
// reply whose post is not fetched says 「未取得」; a card whose text is not fetched says how to read again.
async function checkChatC5Wording() {
  const saved = a1Saved();
  const rows = [a1Post(3, {parent_id: 9, reply_card: null}), a1Post(2, {body_state: "snippet", body_text: ""}), a1Post(1)];
  try {
    await a1Open(async kind => kind === "chats" ? {items: rows, next_cursor: null, replies: [], replies_truncated: true} : {items: [], next_cursor: null});
    const feed = a1Col("feed");
    const card = id => feed.querySelectorAll(".post").find(node => node.dataset.message === `101:${id}`);
    assert.match(content(card(3)), /返信先の投稿は未取得です。/, "a reply's missing post is 「未取得」");
    assert.doesNotMatch(content(card(3)), /保存されていません/);
    assert.match(content(card(2)), /「更新」/, "a card whose text is not fetched says to read again with 「更新」");
    assert.doesNotMatch(content(card(1)), /「更新」/, "a full card says nothing of it");
    const note = feed.querySelector(".chat-replies-note");
    assert.ok(note, "the older server's truncation is noted");
    const link = note.querySelector(".chat-replies-patient");
    assert.ok(link && !link.disabled, "the feed's note offers the patient screen");
    await link.onclick();
    await a1Flush();
    assert.equal(a1Run("hc.mode"), "patients", "and it opens");
  } finally {await a1Close(saved);}
}

module.exports = [
  collected("A2-18 checkChatC5CompareReturnsAfterDetail button", () => checkChatC5CompareReturnsAfterDetail("button")),
  collected("A2-18e checkChatC5CompareReturnsAfterDetail escape", () => checkChatC5CompareReturnsAfterDetail("escape")),
  collected("A2-19 checkChatC5DetailSave", checkChatC5DetailSave),
  collected("A2-6j checkChatC5SinceJstBoundary", checkChatC5SinceJstBoundary),
  collected("A2-18r checkChatC5CompareReturnRefused", checkChatC5CompareReturnRefused),
  collected("A2-18c checkChatC5CompareDetailClosesWithColumn", checkChatC5CompareDetailClosesWithColumn),
  collected("A3-1 checkChatC5ListReselection", checkChatC5ListReselection),
  collected("A3-2 checkChatC5FocusRule", checkChatC5FocusRule),
  collected("A3-2l checkChatC5FocusAtLimit", checkChatC5FocusAtLimit),
  collected("A3-2y checkChatC5FocusAddedYields", checkChatC5FocusAddedYields),
  collected("A3-3 checkChatC5HiddenColumnKeepsPlace", checkChatC5HiddenColumnKeepsPlace),
  collected("A3-4 checkChatC5RoundTripRestoresOnce", checkChatC5RoundTripRestoresOnce),
  collected("A3-5 checkChatC5HeadingButtonAttrs", checkChatC5HeadingButtonAttrs),
  collected("chat full heading follows the visible column on rotation", checkChatHeadingRotation),
  collected("A3-6 checkChatC5LinkDropsColumns", checkChatC5LinkDropsColumns),
  collected("A3-7 checkChatC5EntriesEverywhere", checkChatC5EntriesEverywhere),
  collected("A3-8 checkChatC5FilterReasons", checkChatC5FilterReasons),
  collected("A3-9 checkChatC5GripAndPinnedOrder", checkChatC5GripAndPinnedOrder),
  collected("A3-10 checkChatC5Wording", checkChatC5Wording),
  direct(checkChatColumnWidth),
  direct(checkChatAnchorLayout),
];
