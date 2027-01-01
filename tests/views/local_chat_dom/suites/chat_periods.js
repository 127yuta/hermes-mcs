"use strict";
// Chat wave 2b (A2): periods, the visit flow and the comparison.
const assert = require("node:assert/strict");
const {document, sandbox, content} = require("../runtime");
const {a1Post, a1Run, a1Flush, a1Col, a1Open, a1Close, a1Saved, a2Post, a2ForgetUnits, a2Close, a2bPanel,
  a2bVisitApi} = require("../chat_support");
const {collected} = require("../registry");
const {visitParts} = require("./visit_parts");

// ---------- 波2b (A2-6〜A2-20, #1067・#1070・#1071): periods, the visit flow and the comparison, each run through collectCheck ----------
// A wall-clock time in Japan, as the datetime field writes it, and the epoch second it names.
function a2bJstField(offsetSeconds) {
  const text = new Date(sandbox.Date.now() + offsetSeconds * 1000 + 9 * 3600e3).toISOString().slice(0, 16);
  return {text, ts: Math.floor(Date.parse(`${text}:00+09:00`) / 1000)};
}
const a2bToggle = key => a1Col(key).querySelector(".chat-visit-toggle");

// A2-6 (#1067): 「指定日時以降」. A date and time typed in Japan time reads the room's panel from that
// second; with nothing typed, or a time still to come, nothing is read and the panel says why.
async function checkChatA2bSincePeriod() {
  const saved = a1Saved();
  const reads = [];
  try {
    a2ForgetUnits();
    await a1Open(a2bVisitApi(reads), {cols: [101]});
    a2bToggle("p101").onclick();
    await a1Flush();
    const select = a1Col("p101").querySelector(".chat-visit-period");
    assert.ok(select.options.some(option => option.value === "since"), "the periods offer 「指定日時以降」");
    reads.length = 0;
    select.value = "since";
    select.onchange();
    await a1Flush();
    const visit = () => a1Col("p101").querySelector(".chat-visit");
    assert.deepEqual(reads, [], "nothing is read before a date and time are typed");
    assert.match(content(visit()), /日時を入れてください/, "the panel asks for the date and time");
    assert.ok(visit().querySelector(".chat-visit-since"), "the panel offers a date and time field");
    // The controls stay mounted while the results change.
    const submit = async value => {
      const form = visit().querySelector(".chat-visit-since");
      form.querySelector("input").value = value;
      await form.onsubmit({preventDefault() {}});
      await a1Flush();
    };
    await submit("");
    assert.deepEqual(reads, [], "an empty field is not read");
    assert.match(content(visit()), /日時を入れてください/);
    await submit(a2bJstField(2 * 86400).text);
    assert.deepEqual(reads, [], "a time still to come is not read");
    assert.match(content(visit()), /未来の日時は選べません/, "and the panel says why");
    const past = a2bJstField(-2 * 86400);
    await submit(past.text);
    assert.equal(reads.length, 1, "a past time reads once");
    assert.equal(reads[0][0], "panel", "through the room's panel route");
    assert.equal(reads[0][1].since, past.ts, "from the second typed, read as Japan time");
    assert.match(content(visit()), /起点: .*（指定日時以降）/, "the start names the chosen period");
    assert.equal(a2bToggle("p101").textContent, "指定日時以降の変化", "the heading follows the period");

    let finish;
    sandbox.api = a2bVisitApi(reads, () => new Promise(resolve => {finish = resolve;}));
    const form = visit().querySelector(".chat-visit-since"), input = form.querySelector("input");
    input.focus();
    await submit(past.text);
    assert.ok(input === visit().querySelector(".chat-visit-since-input"));
    const draft = a2bJstField(-86400).text;
    input.value = draft; input.oninput();
    finish(a2bPanel(101));
    await a1Flush();
    assert.ok(form === visit().querySelector(".chat-visit-since"));
    assert.ok(document.activeElement === input);
    assert.equal(input.value, draft);
    assert.equal(reads.length, 2, "typing a new start does not apply it");
    assert.equal(reads.at(-1)[1].since, past.ts);
    assert.equal(form.querySelector("p").hidden, false);
    input.value = past.text; input.oninput();
    assert.equal(form.querySelector("p").hidden, true);
  } finally {await a2Close(saved);}
}

// A2-8 (#1067): the panel's heading names its period and changes with it; across pages the count line
// says which page of how many is shown (the panel carries no total of its own).
async function checkChatA2bPeriodHeading() {
  const saved = a1Saved();
  const reads = [];
  try {
    a2ForgetUnits();
    await a1Open(a2bVisitApi(reads, values => a2bPanel(values.project, {pages: 2, page: values.page || 0})), {cols: [101]});
    a1Run('chatColumnState.get("p101").visitPeriod = "day"');
    a1Col("p101").querySelector(".chat-visit").sync();
    assert.equal(a2bToggle("p101").textContent, "直近24時間の変化", "the closed panel's heading names the period");
    a2bToggle("p101").onclick();
    await a1Flush();
    assert.equal(a2bToggle("p101").textContent, "直近24時間の変化", "and so does the open one");
    const select = a1Col("p101").querySelector(".chat-visit-period");
    select.value = "week";
    select.onchange();
    await a1Flush();
    assert.equal(a2bToggle("p101").textContent, "直近7日の変化", "changing the period changes the heading");
    const visit = () => a1Col("p101").querySelector(".chat-visit");
    assert.match(content(visit().querySelector(".chat-visit-count") || {textContent: "", children: []}), /全2ページ中 1ページ目/,
      "the first of two pages says so");
    visit().querySelector(".chat-visit-pager").querySelectorAll("button").find(node => node.textContent === "次のページ").onclick();
    await a1Flush();
    assert.match(content(visit()), /合成の変化 101-1/, "the second page is shown");
    assert.match(content(visit().querySelector(".chat-visit-count") || {textContent: "", children: []}), /全2ページ中 2ページ目/,
      "and the count line names it");
  } finally {await a2Close(saved);}
}

// A2-9 (#1067, D-08): without the ledger there is no visit to count from, but the periods still read the
// room's own panel. The panel is offered, 「前回の訪問から」 is not, the default period reads the panel
// route and the visit brief is never asked. Runs in both script sets; it names no pharmacy script.
async function checkChatA2bPeriodsWithoutLedger() {
  const saved = a1Saved(), ledger = a1Run("hc.enabled");
  const reads = [];
  try {
    a2ForgetUnits();
    await a1Open(a2bVisitApi(reads));
    a1Run("hc.enabled = false");
    await a1Run("openOrFocusChatColumn(101)");
    await a1Flush();
    assert.ok(a2bToggle("p101"), "a column offers its changes without the ledger");
    assert.match(a2bToggle("p101").textContent, /の変化$/, "under a period's heading");
    assert.doesNotMatch(a2bToggle("p101").textContent, /前回の訪問/, "never the visit's");
    a2bToggle("p101").onclick();
    await a1Flush();
    const select = a1Col("p101").querySelector(".chat-visit-period");
    assert.ok(select, "the period is chosen in the panel");
    assert.deepEqual(JSON.parse(JSON.stringify(select.options.map(option => option.value))).includes("visit"), false,
      "「前回の訪問から」 is not offered");
    assert.ok(reads.length >= 1, "the default period reads");
    assert.deepEqual(reads.map(([kind]) => kind).filter(kind => kind !== "panel"), [], "only the room's panel route, never the visit brief");
    assert.match(content(a1Col("p101").querySelector(".chat-visit")), /合成の変化 101-0/, "and the changes are listed");
  } finally {
    a1Run(`hc.enabled = ${JSON.stringify(ledger)}`);
    await a2Close(saved);
  }
}

// The visit flow's harness: two visits of one patient on one day (A2-13), or two patients' visits
// (A2-14). The schedule is read again at every step, so a check can change it between steps.
function a2bFlowApi(date, visits, extra = {}) {
  return async (kind, values) => {
    if (kind in extra) return extra[kind](values);
    if (kind === "people") return {items: [{patient_id: 1, project_id: 201, mcs_state: "in_scope"}, {patient_id: 2, project_id: 202, mcs_state: "in_scope"}]};
    if (kind === "hc/schedule") return {visits: visits.map(row => ({...row})), events: []};
    if (kind === "hc/rounds") return {items: []};
    if (kind === "chats") return {items: [], next_cursor: null, replies: []};
    return {items: [], next_cursor: null};
  };
}
function a2bVisit(id, patient, time, staff, date) {
  return {visit_id: id, patient_id: patient, patient_name: patient === 1 ? "合成 一郎" : "合成 次郎", start_time: time, staff_id: staff,
    staff_name: `合成 職員${staff}`, status: "planned", kind: null, visit_date: date, note: "", memo: null, series_id: null, round_id: null};
}

// A2-13 (#1070): 「訪問メモを開く」 names the step's own visit. Two visits of one patient on one day: from
// the second step, the patient's 訪問・業務 lists that day and the second visit's row is open and focused.
async function checkChatA2bMemoOpensItsVisit() {
  const saved = a1Saved(), parts = visitParts();
  const date = a1Run("siteToday()");
  const visits = [a2bVisit(21, 1, "09:00", 7, date), a2bVisit(22, 1, "15:00", 7, date)];
  const asked = [];
  try {
    await a1Open(a2bFlowApi(date, visits, {
      "hc/patient": () => ({patient: {patient_id: 1, name: "合成 一郎", status: "active"}, mcs: {project_id: 201}, team: []}),
      "hc/visits": values => {asked.push({...values}); return {items: [visits[1], visits[0]].map(row => ({...row})), more: false, next_visit: null};},
    }), {actor: 7});
    await a1Run(`startChatFlow([{visitId: 21, patientId: 1, name: "合成 一郎"}, {visitId: 22, patientId: 1, name: "合成 一郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await a1Flush();
    a1Col("p201").querySelector(".chat-flow-next").onclick();
    await a1Flush();
    assert.equal(a1Run("chatFlow.at"), 1, "the flow is on the second visit");
    a1Col("p201").querySelector(".chat-flow-memo").onclick();
    await a1Flush();
    const main = document.getElementById("panel-view");
    parts.keep(main.querySelector(".visit-edit"));
    const row = time => main.querySelectorAll(".hc-toggle").find(node => content(node).includes(time));
    assert.ok(row("15:00") && row("09:00"), "the day's two visits are listed");
    assert.equal(document.activeElement, row("15:00"), "the second visit's row has the focus");
    assert.equal(row("15:00").getAttribute("aria-expanded"), "true", "and is open on its memo");
    assert.equal(row("09:00").getAttribute("aria-expanded"), "false", "the other visit of the day stays closed");
    assert.ok(asked.length && asked.every(values => values.on === date), "the history is read for the visit's day");
  } finally {
    a1Run("chatFlow = null");
    try {await a1Close(saved);} finally {parts.close();}
  }
}

// A2-14 (#1070): a flow started from 「自分の担当」 ends when a later visit is no longer the operator's.
// A flow started from 「本日の訪問」 does not depend on who visits, and goes on.
async function checkChatA2bMineFlowEndsOnStaffChange() {
  const saved = a1Saved();
  const date = a1Run("siteToday()");
  const visits = [a2bVisit(31, 1, "09:00", 7, date), a2bVisit(32, 2, "10:00", 7, date)];
  const startFrom = async kind => {
    a1Col("feed").querySelector(".chat-flow-open").onclick();
    await a1Flush();
    const sheet = document.body.querySelector(".chat-flow");
    sheet.querySelectorAll(".chat-feed-view").find(node => node.dataset.kind === kind).onclick();
    for (const id of ["31", "32"]) sheet.querySelectorAll(".chat-flow-pick").find(node => node.dataset.visit === id).onclick();
    sheet.querySelector(".chat-flow-start").onclick();
    await a1Flush();
  };
  try {
    await a1Open(a2bFlowApi(date, visits), {actor: 7});
    await startFrom("mine");
    assert.equal(a1Run("chatFlow?.at"), 0, "the operator's flow opens its first visit");
    visits[1].staff_id = 8;
    visits[1].staff_name = "合成 職員8";
    a1Col("p201").querySelector(".chat-flow-next").onclick();
    await a1Flush();
    assert.equal(a1Run("chatFlow"), null, "a visit handed to another staff member ends the operator's flow");
    assert.equal(a1Run("chatWorkspace.activeKey"), "p201", "the reader stays on the column they were reading");
    const ended = a1Col("p201").querySelector(".chat-flow-ended");
    assert.ok(ended, "the column says why");
    assert.match(content(ended), /担当が変わった/, "the reason names the change of staff");
    assert.match(content(ended), /選び直して/);
    a1Run("chatFlowEnded = null; syncChatFlowBars()");
    // The day's flow is not about who visits: the same change goes on.
    visits[1].staff_id = 7;
    await startFrom("today");
    visits[1].staff_id = 8;
    a1Col("p201").querySelector(".chat-flow-next").onclick();
    await a1Flush();
    assert.equal(a1Run("chatFlow?.at"), 1, "a flow of the day's visits goes on to the next patient");
  } finally {
    a1Run("chatFlow = null; chatFlowEnded = null");
    await a1Close(saved);
  }
}

// A2-15 (#1071): a reply opened inside the card can be saved for later like any card. Saving keeps a
// reference only. A thread closed and opened again shows the saved state of now, not of when it was drawn.
async function checkChatA2bInlineReplySave() {
  const saved = a1Saved();
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "thread") return {project_id: values.project, items: [a1Post(51, {parent_id: 50, body_text: "合成の返信 51"})], next_cursor: null};
      return kind === "chats" ? {items: [a1Post(50, {stored_replies: 1, reply_count: 1})], next_cursor: null, replies: []} : {items: [], next_cursor: null};
    });
    const toggle = () => a1Col("feed").querySelector(".chat-inline-replies-toggle");
    toggle().onclick();
    await a1Flush();
    const reply = () => a1Col("feed").querySelector(".chat-inline-reply");
    assert.ok(reply(), "the reply opens inside the card");
    assert.equal(a1Col("feed").querySelector(".reply-link").textContent, "詳細");
    assert.match(a1Col("feed").querySelector(".reply-link").getAttribute("aria-label"), /詳細・返信 1件/);
    assert.equal(reply().querySelector(".reply-link").textContent, "詳細");
    assert.ok(!reply().querySelectorAll(".chip").some(chip => chip.textContent === "返信"));
    const button = () => reply().querySelector(".chat-save");
    assert.ok(button(), "the reply offers 「あとで確認」");
    assert.equal(button().dataset.key, "101:51", "for the reply itself");
    button().onclick();
    assert.equal(button().getAttribute("aria-pressed"), "true", "the reply is saved");
    assert.deepEqual(JSON.parse(a1Run('JSON.stringify(Object.keys(chatSavedPosts.get("101:51")).sort())')),
      ["changedAt", "generation", "message", "parent", "project", "savedAt"], "as a reference only, no text and no name");
    assert.equal(a1Run('chatSavedPosts.get("101:51").parent'), 50, "with the post it answers");
    toggle().onclick();
    a1Run('chatSavedPosts.delete("101:51"); syncChatSaved()');
    toggle().onclick();
    await a1Flush();
    assert.equal(button().getAttribute("aria-pressed"), "false", "opened again, the reply shows it is no longer saved");
  } finally {await a2Close(saved);}
}

// The comparison's harness: posts of one patient's two rooms (unit 301), saved from the feed, picked in
// the tray and compared. Each post read again names its unit as the server pairs the rooms.
async function a2bCompare(rows) {
  await a1Open(async (kind, values) => {
    if (kind === "people") return {items: []};
    if (kind === "evidence") {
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
  return document.getElementById("chat-compare").querySelectorAll(".chat-compare-card");
}
const a2bZones = count => [{key: "condition", label: "状態", total: count, items: Array.from({length: count}, (_, at) => ({text: `合成の条件 ${at + 1}`}))}];

// A2-17 (#1071): a side with more than eight condition lines shows eight and says how many more there are.
async function checkChatA2bCompareMoreLines() {
  const saved = a1Saved();
  try {
    a2ForgetUnits();
    const cards = await a2bCompare([a2Post(2, 302, {unit_id: 301, summary_state: "done", summary_lines: ["合成の要約"], summary_zones: a2bZones(10)}),
      a2Post(1, 301, {summary_state: "done", summary_lines: ["合成の要約"], summary_zones: a2bZones(3)})]);
    assert.equal(cards.length, 2, "the two posts compare");
    for (const side of cards) {
      const original = side.querySelector(".post-original");
      assert.equal(original.open, false, "each comparison side starts with its original folded");
      assert.ok(original.querySelector(".chat-compare-body"));
      assert.ok(!original.contains(side.querySelector(".chat-compare-zones")));
    }
    const raw = {body_state: "full", body_text: "合成の原文", summary_lines: ["合成の短い要約"]};
    assert.equal(content(a1Run("chatTraySnippet")(raw)).trim(), "合成の短い要約");
    assert.equal(content(a1Run("chatTraySnippet")({body_state: "unknown"})).trim(), "本文未取得");
    const noSummary = {...raw, summary_state: "pending", summary_state_label: "要約 処理待ち"};
    assert.equal(content(a1Run("chatTraySnippet")(noSummary)).trim(), "要約 処理待ち");
    assert.doesNotMatch(content(a1Run("chatCompareCard")(noSummary)), /合成の短い要約/);
    const ten = cards.find(card => content(card).includes("合成の条件 10") || content(card).includes("合成の条件 9") || card.querySelectorAll("li").length >= 8);
    assert.ok(ten, "the side with ten lines is shown");
    assert.match(content(ten), /ほか2件/, "ten lines show eight and say two more");
    assert.doesNotMatch(content(cards.find(card => card !== ten)), /ほか\d+件/, "three lines show all three");
  } finally {await a2Close(saved);}
}

// A2-20 (#1071): each side says what the comparison cannot show from it: the post's attachments, and a
// post whose analysis is still to come or whose text is not fetched yet.
async function checkChatA2bCompareStates() {
  const saved = a1Saved();
  try {
    a2ForgetUnits();
    const cards = await a2bCompare([
      a2Post(2, 302, {unit_id: 301, body_state: "preview", body_text: "", summary_state: "pending", summary_state_label: "要約 処理待ち", summary_lines: [], summary_zones: []}),
      a2Post(1, 301, {summary_state: "done", summary_lines: ["合成の要約"], summary_zones: a2bZones(1), attachments: [{state: "stored", count: 2}]})]);
    assert.equal(cards.length, 2, "the two posts compare");
    const withFiles = cards.find(card => content(card).includes("合成の条件 1"));
    const pending = cards.find(card => card !== withFiles);
    assert.ok(withFiles && pending, "each side is shown");
    assert.match(content(withFiles), /添付 2件/, "the side with attachments says so");
    assert.match(content(pending), /要約 処理待ち/, "the side still to be analysed says so, in the card's words");
    assert.equal(content(pending).match(/本文未取得/g)?.length, 1);
    assert.equal(pending.querySelector(".chat-compare-original").textContent, "詳細を開く");
    assert.doesNotMatch(content(withFiles), /要約 |本文未取得/, "the analysed side says neither");
    assert.doesNotMatch(content(pending), /添付/, "a post without attachments names none");
  } finally {await a2Close(saved);}
}

// A2-20 (#1071): a post whose summary failed says so as its card does, never that it waits.
async function checkChatA2bCompareFailedSummary() {
  const saved = a1Saved();
  try {
    a2ForgetUnits();
    const cards = await a2bCompare([
      a2Post(2, 302, {unit_id: 301, summary_state: "failed", summary_state_label: "要約 作成失敗", summary_lines: [], summary_zones: []}),
      a2Post(1, 301, {summary_state: "done", summary_lines: ["合成の要約"], summary_zones: a2bZones(1)})]);
    assert.equal(cards.length, 2, "the two posts compare");
    const failed = cards.find(card => !content(card).includes("合成の条件 1"));
    assert.match(content(failed), /要約 作成失敗/, "a failed summary is named as failed");
    assert.doesNotMatch(content(failed), /解析待ち|処理待ち/, "never as waiting");
  } finally {await a2Close(saved);}
}

// A2-15 (#1071): a reply saved from inside its card compares by the unit, like any post. The list
// pairs rooms 301 and 302 (so the list alone would let them through); the reply of room 301 and the
// post of room 302 compare only when the posts read again name one unit holding both rooms. "separated"
// reads the two rooms apart, "split" reads one unit id with two room sets (both cannot confirm the
// patient), "other" pairs the reply with another patient's post (a different patient, said as such).
async function checkChatA2bReplyCompareByUnit(mode) {
  const saved = a1Saved();
  const reply = a1Post(51, {project_id: 301, parent_id: 1, body_text: "合成の返信 51"});
  const rows = [a2Post(3, 303, {patient_name: "合成 べつ"}), a2Post(2, 302, {unit_id: 301}), a2Post(1, 301, {stored_replies: 1, reply_count: 1})];
  try {
    a2ForgetUnits();
    await a1Open(async (kind, values) => {
      if (kind === "people") return {items: []};
      if (kind === "thread") return {project_id: values.project, items: [{...reply}], next_cursor: null};
      if (kind === "evidence") {
        const row = [...rows, reply].find(item => item.project_id === values.project && item.message_id === values.message);
        const {unit_id, unit_kind, ...plain} = row;
        const rooms = row.project_id === 303 ? [303] : mode === "separated" || (mode === "split" && row.project_id === 301) ? [row.project_id] : [301, 302];
        return {message: {...plain, unit_id: mode === "split" && row.project_id !== 303 ? 301 : rooms[0], unit_project_ids: rooms, unit_kind: "patient"}};
      }
      return kind === "chats" ? {items: rows, next_cursor: null, replies: []} : {items: [], next_cursor: null};
    });
    sandbox.a2Rows = [{project_id: 301, project_ids: [301, 302], patient_name: "合成 さくら", message_count: 3}];
    a1Run('state.patients = a2Rows.map(row => ({...row})); patientList()');
    await a1Flush();
    a1Col("feed").querySelector(".chat-inline-replies-toggle").onclick();
    await a1Flush();
    a1Col("feed").querySelector(".chat-inline-reply").querySelector(".chat-save").onclick();
    a1Col("feed").querySelectorAll(".chat-save").find(node => node.dataset.key === (mode === "other" ? "303:3" : "302:2")).onclick();
    assert.equal(a1Run("chatSavedPosts.size"), 2, "the reply and the post are saved");
    a1Col("feed").querySelector(".chat-saved-open").onclick();
    await a1Flush();
    const tray = document.getElementById("chat-tray");
    for (const node of tray.querySelectorAll(".chat-tray-pick")) node.onclick();
    const compare = tray.querySelector(".chat-tray-compare");
    const hint = content(tray.querySelector(".chat-tray-hint"));
    if (mode === "separated" || mode === "split") {
      assert.equal(compare.disabled, true, mode === "split" ? "one unit id read with two room sets never compares"
        : "rooms read apart never compare, whatever the list pairs");
      assert.match(hint, /患者を確かめられないため比較できません/, "the tray says the patient cannot be confirmed");
    } else if (mode === "other") {
      assert.equal(compare.disabled, true, "a reply never compares with another patient's post");
      assert.match(hint, /別の患者/, "the tray says the posts are another patient's");
      assert.doesNotMatch(hint, /患者を確かめられない/, "not that the patient cannot be confirmed");
    } else {
      assert.equal(compare.disabled, false, "a reply and a post of one unit compare");
    }
  } finally {await a2Close(saved);}
}

// A2-14 (#1070): each chosen visit keeps the list it was chosen from. Visits chosen under 「自分の担当」
// stay the operator's even when the start is pressed under 「本日の訪問」; visits chosen under 「本日の
// 訪問」 do not depend on who visits even when the start is pressed under 「自分の担当」.
async function checkChatA2bFlowOriginPerStep(chosenUnder) {
  const saved = a1Saved();
  const date = a1Run("siteToday()");
  const visits = [a2bVisit(31, 1, "09:00", 7, date), a2bVisit(32, 2, "10:00", 7, date)];
  const startedUnder = chosenUnder === "mine" ? "today" : "mine";
  try {
    await a1Open(a2bFlowApi(date, visits), {actor: 7});
    a1Col("feed").querySelector(".chat-flow-open").onclick();
    await a1Flush();
    const sheet = document.body.querySelector(".chat-flow");
    const tab = key => sheet.querySelectorAll(".chat-feed-view").find(node => node.dataset.kind === key).onclick();
    tab(chosenUnder);
    for (const id of ["31", "32"]) sheet.querySelectorAll(".chat-flow-pick").find(node => node.dataset.visit === id).onclick();
    tab(startedUnder);
    sheet.querySelector(".chat-flow-start").onclick();
    await a1Flush();
    assert.equal(a1Run("chatFlow?.at"), 0, "the flow opens its first visit");
    visits[1].staff_id = 8;
    a1Col("p201").querySelector(".chat-flow-next").onclick();
    await a1Flush();
    if (chosenUnder === "mine") {
      assert.equal(a1Run("chatFlow"), null, "a visit chosen as the operator's ends the flow once handed to another staff member");
      assert.match(content(a1Col("p201").querySelector(".chat-flow-ended")), /担当が変わった/);
    } else {
      assert.equal(a1Run("chatFlow?.at"), 1, "a visit chosen from the day's visits goes on whoever visits");
    }
  } finally {
    a1Run("chatFlow = null; chatFlowEnded = null");
    await a1Close(saved);
  }
}

// A2-6 (#1067): the field's own rules: the browser's checks do not stand in for the panel's reasons
// (novalidate), and a time before 1970 is refused with its reason and not read.
async function checkChatA2bSinceFieldRules() {
  const saved = a1Saved();
  const reads = [];
  try {
    a2ForgetUnits();
    await a1Open(a2bVisitApi(reads), {cols: [101]});
    a1Run('chatColumnState.get("p101").visitPeriod = "since"; chatColumnState.get("p101").visitChangesOpen = true');
    a1Col("p101").querySelector(".chat-visit").sync();
    await a1Flush();
    const visit = () => a1Col("p101").querySelector(".chat-visit");
    const form = visit().querySelector(".chat-visit-since");
    assert.ok(form, "the panel offers a date and time field");
    assert.equal(form.noValidate, true, "the panel gives its own reasons, not the browser's");
    reads.length = 0;
    form.querySelector("input").value = "1969-12-31T08:00";
    await form.onsubmit({preventDefault() {}});
    await a1Flush();
    assert.deepEqual(reads, [], "a time before 1970 is not read");
    assert.match(content(visit()), /1970年より前/, "and the panel says why");

    // The next operator must see the whole list, without replaying the previous period.
    const cs = a1Run('chatColumnState.get("p101")');
    a1Run('chatSetFilters(chatColumnState.get("p101"), new Set(["action"]))');
    form.querySelector("input").value = a2bJstField(-3600).text;
    await form.onsubmit({preventDefault() {}});
    await a1Flush();
    assert.ok(cs.visitSince && reads.length && cs.unfilteredPlace && cs.filters.size);
    reads.length = 0;
    a1Run("hc.actor = 2; chatCheckEpoch()");
    await a1Flush();
    assert.deepEqual(reads.map(([kind]) => kind), ["hc/sheet-brief"], "reopen at the default instead of the previous time range");
    assert.equal(visit().querySelector(".chat-visit-since"), null);
    assert.equal(cs.visitSinceText, "");
    assert.equal(cs.visitSince, null);
    assert.equal(cs.filters.size, 0);
    assert.equal(cs.unfilteredPlace, null);
    assert.ok(a1Col("p101").querySelector(".post"), "the previous filter no longer hides the post");
  } finally {await a2Close(saved);}
}

// A2-13 (#1070): the visit stays the target until its day is drawn: a first read that failed and is read
// again still lands on the visit. A visit not in its day's records opens no other row and says so.
async function checkChatA2bMemoLandsAfterRetry(mode) {
  const saved = a1Saved(), parts = visitParts();
  const date = a1Run("siteToday()");
  const visits = [a2bVisit(21, 1, "09:00", 7, date), a2bVisit(22, 1, "15:00", 7, date), a2bVisit(23, 1, "18:00", 7, date)];
  let failures = mode === "retry" ? 1 : 0;
  try {
    await a1Open(a2bFlowApi(date, visits, {
      "hc/patient": () => ({patient: {patient_id: 1, name: "合成 一郎", status: "active"}, mcs: {project_id: 201}, team: []}),
      // The day's records hold visits 21 and 22 only: 23 was moved since the flow read the schedule.
      "hc/visits": () => {
        if (failures-- > 0) throw Object.assign(new Error("合成の失敗"), {code: "snapshot_unavailable"});
        return {items: [visits[1], visits[0]].map(row => ({...row})), more: false, next_visit: null};
      },
    }), {actor: 7});
    const target = mode === "retry" ? 22 : 23;
    await a1Run(`startChatFlow([{visitId: ${target}, patientId: 1, name: "合成 一郎"}], {sig: chatScopeSig(), date: ${JSON.stringify(date)}})`);
    await a1Flush();
    a1Col("p201").querySelector(".chat-flow-memo").onclick();
    await a1Flush();
    const main = document.getElementById("panel-view");
    const row = time => main.querySelectorAll(".hc-toggle").find(node => content(node).includes(time));
    if (mode === "retry") {
      const problem = main.querySelector(".read-problem");
      assert.ok(problem, "the first read failed and offers to read again");
      await problem.querySelector("button").onclick();
      await a1Flush();
      parts.keep(main.querySelector(".visit-edit"));
      assert.ok(row("15:00"), "the day is drawn after reading again");
      assert.equal(document.activeElement, row("15:00"), "and still lands on the visit");
      assert.equal(row("15:00").getAttribute("aria-expanded"), "true");
    } else {
      const missing = main.querySelector(".visit-target-missing");
      assert.ok(missing, "a visit not in its day's records is said to be missing");
      assert.equal(document.activeElement, missing, "the note has the focus");
      assert.ok(main.querySelectorAll(".hc-toggle").every(node => node.getAttribute("aria-expanded") === "false"), "no other row is opened");
    }
  } finally {
    a1Run("chatFlow = null");
    try {await a1Close(saved);} finally {parts.close();}
  }
}

module.exports = [
  collected("A2-6 checkChatA2bSincePeriod", checkChatA2bSincePeriod),
  collected("A2-8 checkChatA2bPeriodHeading", checkChatA2bPeriodHeading),
  collected("A2-9 checkChatA2bPeriodsWithoutLedger", checkChatA2bPeriodsWithoutLedger),
  collected("A2-13 checkChatA2bMemoOpensItsVisit", checkChatA2bMemoOpensItsVisit),
  collected("A2-14 checkChatA2bMineFlowEndsOnStaffChange", checkChatA2bMineFlowEndsOnStaffChange),
  collected("A2-15 checkChatA2bInlineReplySave", checkChatA2bInlineReplySave),
  collected("A2-17 checkChatA2bCompareMoreLines", checkChatA2bCompareMoreLines),
  collected("A2-20 checkChatA2bCompareStates", checkChatA2bCompareStates),
  collected("A2-16r checkChatA2bReplyCompareByUnit separated", () => checkChatA2bReplyCompareByUnit("separated")),
  collected("A2-16q checkChatA2bReplyCompareByUnit same", () => checkChatA2bReplyCompareByUnit("same")),
  collected("A2-14m checkChatA2bFlowOriginPerStep mine", () => checkChatA2bFlowOriginPerStep("mine")),
  collected("A2-14t checkChatA2bFlowOriginPerStep today", () => checkChatA2bFlowOriginPerStep("today")),
  collected("A2-20f checkChatA2bCompareFailedSummary", checkChatA2bCompareFailedSummary),
  collected("A2-6v checkChatA2bSinceFieldRules", checkChatA2bSinceFieldRules),
  collected("A2-13r checkChatA2bMemoLandsAfterRetry retry", () => checkChatA2bMemoLandsAfterRetry("retry")),
  collected("A2-13m checkChatA2bMemoLandsAfterRetry missing", () => checkChatA2bMemoLandsAfterRetry("missing")),
  collected("A2-16t checkChatA2bReplyCompareByUnit split", () => checkChatA2bReplyCompareByUnit("split")),
  collected("A2-16x checkChatA2bReplyCompareByUnit other", () => checkChatA2bReplyCompareByUnit("other")),
];
