"use strict";
// Helpers the chat suites share.
const vm = require("node:vm");
const {document, sandbox, tick} = require("./runtime");

// Every check starts from a clean deck, stubs only what it reads, and puts the sandbox back in
// its finally block, so a failure in one never leaves state behind for the next.
const a1Day = 1793491200;
function a1Post(id, extra = {}) {
  return {project_id: 101, message_id: id, parent_id: null, patient_name: "合成 花子", posted_at_ts: a1Day + id * 10,
    body_state: "full", body_text: `合成の本文 ${id}`, sender_name: "合成 職員", summary_lines: [], summary_zones: [],
    confirmations: [], attachments: [], metadata_flags: [], patient_context: [], ...extra};
}
const a1Run = code => vm.runInContext(code, sandbox);
const a1Flush = async () => {for (let i = 0; i < 60; i++) await tick();};
function a1Col(key) {return document.getElementById("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);}
async function a1Open(api, {cols = [], actor = null} = {}) {
  sandbox.api = api;
  a1Run(`hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = ${JSON.stringify(actor)}; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}`);
  a1Run('chatColumnState.clear(); chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.notice = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.feedCollapsed = false; chatWorkspace.density = "standard"; state.chatCols = []; chatSavedPosts.clear(); chatFlow = null; chatFlowEnded = null; chatPeopleCache = null');
  a1Run(`chatWorkspace.columns = ${JSON.stringify(["feed", ...cols.map(project => `p${project}`)])}`);
  sandbox.location.hash = "";
  await a1Run('setScreen("chats")');
  await a1Flush();
}
async function a1Close(saved) {
  sandbox.api = saved.api;
  if (saved.openDetail) sandbox.openDetail = saved.openDetail;
  connectByParent = false;
  try {a1Run("closeChatSwitcher(); closeChatSavedTray({restore: false}); closeChatFlow({restore: false}); closeDetail()");} catch {}
  a1Run(`chatFlow = null; chatFlowEnded = null; chatPeopleCache = null; chatWorkspace.notice = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.feedCollapsed = false; chatWorkspace.density = "standard"; hc.actor = ${JSON.stringify(saved.actor)}`);
  sandbox.location.hash = "";
  await a1Run('setScreen("patients", {view: "mcs"})');
  a1Run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; state.chatCols = []; chatSavedPosts.clear()');
}
function a1Saved() {return {api: sandbox.api, openDetail: sandbox.openDetail, actor: a1Run("hc.actor")};}

// The fixtures answer in the S-1 shape: a column read names the rooms it read (project_ids, in unit
// order) and its column_state, and every row its unit (unit_id, the unit's first room) and unit_kind.
// The patient list is held back (its next page still out, or a search for another name) wherever the
// check is about not depending on it. The deck's memory of what the server said is cleared before and
// after each check, so the older-server checks that follow never see it.
function a2Post(id, project, extra = {}) {
  return a1Post(id, {project_id: project, unit_id: project, unit_kind: "patient", ...extra});
}
function a2Column(rooms, rows, extra = {}) {
  return {items: rows, next_cursor: null, replies: [], replies_truncated: false, replies_next_cursor: null,
    project_ids: rooms, column_state: rooms.length ? "ok" : "no_access", ...extra};
}
function a2ForgetUnits() {
  a1Run('if (typeof chatServerUnits !== "undefined") chatServerUnits = null; if (typeof chatRoomUnits !== "undefined") chatRoomUnits.clear()');
}
const a2Columns = () => a1Run('chatWorkspace.columns.join(",")');
const a2Hash = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, "")).get("cols");
async function a2Close(saved) {
  try {a1Run("closeChatCompare({restore: false})");} catch {}
  await a1Close(saved);
  a1Run("state.patients = []; state.patientPage = {q: \"\", cursor: null}");
  a2ForgetUnits();
}

// The visit-change checks answer the room's panel route in its own shape (page, pages, head) and record
// every read, so a period that must not read can be checked. Every check restores the ledger switch.
function a2bPanel(project, {pages = 1, page = 0, items = null} = {}) {
  return {snapshot: {generation_id: "g-a2b"}, section: "changes", unit_kind: "patient", project_ids: [project],
    panel: {title: "変化", head: [], items: items || [{text: `合成の変化 ${project}-${page}`, message_id: 1}], notes: [], page, pages}};
}
function a2bVisitApi(reads, answer = values => a2bPanel(values.project)) {
  return async (kind, values) => {
    if (kind === "panel" || kind === "hc/sheet-brief") {reads.push([kind, {...values}]); return answer(values, kind);}
    if (kind !== "chats") return {items: [], next_cursor: null};
    if (values?.project == null) return {items: [], next_cursor: null, replies: []};
    return a2Column([values.project], [a2Post(1, values.project)]);
  };
}

module.exports = {a1Day, a1Post, a1Run, a1Flush, a1Col, a1Open, a1Close, a1Saved, a2Post, a2Column, a2ForgetUnits,
  a2Columns, a2Hash, a2Close, a2bPanel, a2bVisitApi};
