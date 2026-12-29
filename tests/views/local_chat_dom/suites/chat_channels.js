"use strict";
// Chat wave 0 (A4): rooms, the phone breakpoint, density and maximizing.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, listeners, document, sandbox, chatBreakpoint, originalMobileColumns, content, tick
} = require("../runtime");
const {collected} = require("../registry");

// A4-1 (#1061): the separating side. A chart whose rooms split (the pair row loses a room,
// or the pair's row leaves the list while its other room lists on its own) is checked again:
// the column drops the posts of the room that left and reads its rooms afresh, and the room
// that left opens as its own column. No post of the old room set stays drawn.
async function checkChatChannelSeparation() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const day = 1793491200;
  const post = (id, project) => ({project_id: project, message_id: id, patient_name: "合成 あお",
    posted_at_ts: day + id, body_state: "full", body_text: `合成 ${project}-${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  const pairRow = {project_id: 11, project_ids: [11, 22], patient_name: "合成 あお", message_count: 2};
  const single = project => ({project_id: project, patient_name: "合成 あお", message_count: 1});
  // The server pairs rooms 11 and 22 until the check separates them.
  let paired = true;
  const asked = [];
  sandbox.api = async (kind, values) => {
    if (kind === "patients") return {items: [], next_cursor: null};
    if (kind !== "chats") return {items: [], next_cursor: null};
    asked.push(values?.project ?? "feed");
    if (values?.project == null) return {items: [post(4, 11), post(3, 22)], next_cursor: null, replies: []};
    const rooms = paired && [11, 22].includes(values.project) ? [11, 22] : [values.project];
    return {items: rooms.map(room => post(room + 10, room)), next_cursor: null, replies: []};
  };
  const reads = project => asked.filter(entry => entry === project).length;
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const shown = key => col(key).querySelectorAll(".post").map(node => node.dataset.message).sort();
  const list = async rows => {
    sandbox.separationRows = rows;
    run("state.patients = separationRows.map(row => ({...row})); patientList()");
    await flush();
  };
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear()');
  try {
    sandbox.location.hash = "#screen=chats&cols=11";
    await run("restoreScreenFromHash()");
    await list([pairRow]);
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11");
    assert.deepEqual(shown("p11"), ["11:21", "22:32"], "the paired column shows both rooms");

    // The pair row loses a room: the column reads again and keeps only its own room.
    paired = false;
    let before = reads(11);
    await list([single(11), single(22)]);
    assert.equal(reads(11), before + 1, "a column whose chart was separated reads again");
    assert.deepEqual(shown("p11"), ["11:21"], "the separated room's posts leave the column");
    assert.equal(params().get("cols"), "11", "the column keeps its key");
    await run("openOrFocusChatColumn(22)");
    await flush();
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11,p22", "the separated room opens as its own column");
    assert.deepEqual(shown("p22"), ["22:32"]);
    await run("closeChatColumn(22)");

    // Paired again, then separated while the column's own row is no longer listed (a later
    // page or another search): the other room listing on its own is enough to read again.
    paired = true;
    await list([pairRow]);
    assert.deepEqual(shown("p11"), ["11:21", "22:32"], "a re-paired column reads both rooms again");
    paired = false;
    before = reads(11);
    await list([single(22)]);
    assert.equal(reads(11), before + 1, "a column whose other room now lists on its own reads again");
    assert.deepEqual(shown("p11"), ["11:21"], "no post of the room that left stays drawn");
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11", "the column stays open under its key");
  } finally {
    sandbox.api = saved.api;
    run('state.patients = []; chatWorkspace.maximized = null; chatWorkspace.restore = null');
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}


// A4-2 (#1061): ten alternations that mix the open patient list with the feed's patient
// bands: the list's row of one patient and the band of the other room of a paired chart.
// Each patient keeps exactly one column, the selection follows, and nothing reads again.
async function checkChatAlternationWithListAndBand() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const day = 1793491200;
  const post = (id, project, name) => ({project_id: project, message_id: id, patient_name: name,
    posted_at_ts: day + id, body_state: "full", body_text: `合成 ${project}-${id}`, sender_name: "合成 職員",
    summary_lines: [], confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  sandbox.alternationRows = [{project_id: 11, project_ids: [11, 22], patient_name: "合成 あお", message_count: 2},
    {project_id: 33, patient_name: "合成 たか", message_count: 1}];
  const asked = [];
  sandbox.api = async (kind, values) => {
    if (kind === "patients") return {items: sandbox.alternationRows, next_cursor: null};
    if (kind !== "chats") return {items: [], next_cursor: null};
    asked.push(values?.project ?? "feed");
    if (values?.project == null) return {items: [post(4, 11, "合成 あお"), post(3, 22, "合成 あお"), post(2, 33, "合成 たか")], next_cursor: null, replies: []};
    return {items: [post(10 + values.project, values.project, values.project === 33 ? "合成 たか" : "合成 あお")], next_cursor: null, replies: []};
  };
  const feed = () => byId("timeline").querySelector(".chat-feed");
  // The band of the feed card from room 22, the paired chart's second room.
  const band = () => feed().querySelectorAll(".post").find(node => node.dataset.message === "22:3").querySelector(".chat-patient");
  const rowOf = project => byId("patients").querySelector(`.patient[data-project="${project}"]`);
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear()');
  try {
    sandbox.location.hash = "#screen=chats";
    await run("restoreScreenFromHash()");
    run("state.patients = alternationRows.map(row => ({...row})); patientList()");
    await flush();
    await band().onclick();
    await rowOf(33).onclick();
    await flush();
    assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11,p33", "the band opens the chart's column, the row its own");
    const reads = asked.length;
    run("shell.openList(true)");
    for (let i = 0; i < 10; i++) {
      const viaBand = i % 2 === 0;
      await (viaBand ? band() : rowOf(33)).onclick();
      const key = viaBand ? "p11" : "p33";
      assert.equal(run('chatWorkspace.columns.join(",")'), "feed,p11,p33", `alternation ${i + 1}: one column per patient`);
      assert.equal(run("chatWorkspace.activeKey"), key, `alternation ${i + 1}: the ${viaBand ? "band" : "row"} selects its column`);
      assert.equal(document.body.classList.contains("list-open"), true, `alternation ${i + 1}: the wide list stays open`);
    }
    await flush();
    assert.equal(asked.length, reads, "ten mixed alternations read nothing again");
    // The tenth alternation was the row of 33; the band of room 22 then moves the selection back.
    assert.equal(rowOf(33).className, "patient selected");
    assert.equal(rowOf(11).className, "patient open");
    await band().onclick();
    await flush();
    assert.equal(asked.length, reads, "returning through the band reads nothing again");
    assert.equal(rowOf(11).className, "patient selected", "the chart's row shows the selection reached through its other room");
    assert.equal(rowOf(33).className, "patient open");
  } finally {
    sandbox.api = saved.api;
    run("shell.openList(false)");
    run('state.patients = []');
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// A4-3 (#1062): crossing the 899/900px breakpoint goes through chat.js's own media-query
// listener (the harness answers that one query), not a replaced mobileColumns(): at 899px
// only the selected column shows and the others leave focus and reading; back at 900px every
// column shows again in the same order with the same link, and nothing already read reads again.
async function checkChatMobileBreakpoint() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const params = () => new URLSearchParams((sandbox.location.hash || "").replace(/^#/, ""));
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api, mobileColumns: sandbox.mobileColumns};
  const names = {101: "合成 花子", 102: "合成 次郎"};
  sandbox.breakpointRows = Object.entries(names).map(([id, name]) => ({project_id: Number(id), patient_name: name, message_count: 1}));
  const asked = [];
  sandbox.api = (kind, values) => {
    if (kind === "patients") return Promise.resolve({items: sandbox.breakpointRows, next_cursor: null});
    if (kind !== "chats") return Promise.resolve({items: [], next_cursor: null});
    asked.push(values?.project ?? "feed");
    const project = values?.project ?? 101;
    return Promise.resolve({items: [{project_id: project, message_id: 1, patient_name: names[project], posted_at_ts: 1793491200,
      body_state: "full", body_text: "合成", sender_name: "合成 職員", summary_lines: [], confirmations: [], attachments: [],
      metadata_flags: [], patient_context: []}], next_cursor: null, replies: []});
  };
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const hidden = key => col(key).classList.contains("chat-col-hidden");
  const order = () => byId("timeline").querySelectorAll(".chat-col").map(node => node.dataset.chatKey).join(",");
  sandbox.mobileColumns = originalMobileColumns;
  chatBreakpoint.matches = false;
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.feedCollapsed = false; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear()');
  try {
    assert.equal(chatBreakpoint.listeners.size > 0, true, "chat.js listens to the 899px media query");
    sandbox.location.hash = "#screen=chats&cols=101,102";
    await run("restoreScreenFromHash()");
    run("state.patients = breakpointRows.map(row => ({...row})); patientList()");
    await flush();
    await run("focusChatColumn(101)");
    await flush();
    assert.equal(order(), "feed,p101,p102");
    assert.deepEqual(["feed", "p101", "p102"].map(hidden), [false, false, false], "at 900px every column shows");
    const reads = asked.length;

    chatBreakpoint.change(true);
    await flush();
    assert.equal(document.body.classList.contains("chat-mobile"), true, "899px is the phone layout");
    assert.deepEqual(["feed", "p101", "p102"].map(hidden), [true, false, true], "only the selected column shows");
    assert.equal(col("p102").inert, true, "a hidden column leaves focus and reading");
    assert.equal(col("p101").inert, false);
    assert.equal(params().get("cols"), "101,102", "the link keeps every column");

    chatBreakpoint.change(false);
    await flush();
    assert.equal(document.body.classList.contains("chat-mobile"), false, "900px is the PC layout again");
    assert.deepEqual(["feed", "p101", "p102"].map(hidden), [false, false, false], "every column shows again");
    assert.equal(col("p102").inert, false);
    assert.equal(order(), "feed,p101,p102", "the column order survives the round trip");
    assert.equal(params().get("cols"), "101,102");
    assert.equal(run("chatWorkspace.activeKey"), "p101", "the selection survives the round trip");
    assert.equal(asked.length, reads, "crossing the breakpoint and back reads nothing already read");
  } finally {
    chatBreakpoint.matches = false;
    sandbox.api = saved.api;
    sandbox.mobileColumns = saved.mobileColumns;
    run('state.patients = []; document.body.classList.remove("chat-mobile")');
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}


// A4-4 (#1063): an operator change made through the account menu's select (its own
// onchange, wired when the staff session starts) forgets the previous operator's deck state
// exactly like the scope bar: closed columns and the saved tray go, the open column reads
// again; choosing the same operator again changes nothing.
async function checkChatActorSelect() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  // The notification center restarts on the same change; it has its own checks and is held still here.
  const saved = {api: sandbox.api, actor: run("hc.actor"), notifications: sandbox.startNotificationCenter};
  sandbox.startNotificationCenter = () => {};
  const names = {101: "合成 花子", 102: "合成 次郎"};
  sandbox.actorRows = Object.entries(names).map(([id, name]) => ({project_id: Number(id), patient_name: name, message_count: 1}));
  const asked = [];
  sandbox.api = (kind, values) => {
    if (kind === "patients") return Promise.resolve({items: sandbox.actorRows, next_cursor: null});
    if (kind !== "chats") return Promise.resolve({items: [], next_cursor: null});
    asked.push(values?.project ?? "feed");
    const project = values?.project ?? 101;
    return Promise.resolve({items: [{project_id: project, message_id: 1, patient_name: names[project], posted_at_ts: 1793491200,
      body_state: "full", body_text: "合成", sender_name: "合成 職員", summary_lines: [], confirmations: [], attachments: [],
      metadata_flags: [], patient_context: []}], next_cursor: null, replies: []});
  };
  const reads = project => asked.filter(entry => entry === project).length;
  const open = async hash => {
    sandbox.location.hash = hash;
    await run("restoreScreenFromHash()");
    run("state.patients = actorRows.map(row => ({...row})); patientList()");
    await flush();
  };
  const select = byId("hc-actor");
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear()');
  select.value = "";
  try {
    assert.equal(typeof select.onchange, "function", "the staff session start wires the operator select");
    await open("#screen=chats&cols=101,102");
    await open("#screen=chats&cols=101");
    assert.equal(run('chatColumnState.has("p102")'), false, "a column the link leaves out is forgotten with it (A3-6)");
    run('chatColumn("p102").name = "合成 閉じた列"');
    assert.equal(run('chatColumnState.has("p102") && !chatWorkspace.columns.includes("p102")'), true);
    run('chatSavedPosts.set("101:1", chatSaveRef(chatColumnState.get("p101").items[0])); syncChatSavedBadge()');
    let opened = reads(101);
    select.value = "7";
    await select.onchange();
    await flush();
    assert.equal(run("hc.actor"), 7, "the select sets the operator");
    assert.equal(run('chatColumnState.has("p102")'), false, "an operator change from the select forgets closed columns");
    assert.equal(run("chatSavedPosts.size"), 0, "and empties the saved tray");
    assert.equal(reads(101), opened + 1, "the open column reads again for the new operator");
    opened = reads(101);
    select.value = "7";
    await select.onchange();
    await flush();
    assert.equal(reads(101), opened, "choosing the same operator again reads nothing");
    select.value = "";
    await select.onchange();
    await flush();
    assert.equal(run("hc.actor"), null, "clearing the select leaves no operator");
    assert.equal(reads(101), opened + 1, "the open column reads again without an operator");
  } finally {
    sandbox.api = saved.api;
    sandbox.startNotificationCenter = saved.notifications;
    select.value = "";
    run(`hc.actor = ${JSON.stringify(saved.actor)}; state.patients = []; chatSavedPosts.clear()`);
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// A4-7 (#1072): the maximized view under a scope change and Esc from a field or a dialog.
// A maximized column the new scope excludes does not stay maximized or selected (the deck
// falls back to what the scope allows, and a later Esc does not bring it back). Esc in a text
// field is left to the field, and Esc in a dialog closes the dialog first; only a free Esc
// leaves the maximized column.
async function checkChatMaximizeScopeAndEsc() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api};
  const names = {101: "合成 花子", 102: "合成 次郎"};
  sandbox.maximizeRows = Object.entries(names).map(([id, name]) => ({project_id: Number(id), patient_name: name, message_count: 1}));
  const asked = [];
  sandbox.api = (kind, values) => {
    if (kind === "patients") return Promise.resolve({items: sandbox.maximizeRows, next_cursor: null});
    if (kind === "hc/scope") return Promise.resolve({scope: values.scope, patients: [], projects: [101]});
    if (kind !== "chats") return Promise.resolve({items: [], next_cursor: null});
    asked.push(values?.project ?? "feed");
    const project = values?.project ?? 101;
    return Promise.resolve({items: [{project_id: project, message_id: 1, patient_name: names[project], posted_at_ts: 1793491200,
      body_state: "full", body_text: "合成", sender_name: "合成 職員", summary_lines: [], confirmations: [], attachments: [],
      metadata_flags: [], patient_context: []}], next_cursor: null, replies: []});
  };
  const reads = project => asked.filter(entry => entry === project).length;
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const tool = (key, cls) => col(key).querySelector(`.${cls}`);
  const escape = event => {for (const handler of listeners.keydown) handler(event);};
  run('hc.enabled = true; hc.routes = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = null; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.feedCollapsed = false; chatWorkspace.notice = null; state.chatCols = []; chatSavedPosts.clear()');
  try {
    sandbox.location.hash = "#screen=chats&cols=101,102";
    await run("restoreScreenFromHash()");
    run("state.patients = maximizeRows.map(row => ({...row})); patientList()");
    await flush();
    tool("p102", "chat-col-maximize").onclick();
    assert.equal(run("chatWorkspace.maximized"), "p102");
    const outside = reads(102);
    await run('applyScope("合成範囲")');
    await flush();
    assert.equal(run("hc.scope"), "合成範囲");
    assert.notEqual(run("chatWorkspace.maximized"), "p102", "a column the new scope excludes does not stay maximized");
    assert.notEqual(run("chatWorkspace.activeKey"), "p102", "nor selected: the deck falls back to what the scope allows");
    assert.equal(col("p101").classList.contains("chat-col-hidden"), false, "the allowed column shows again");
    assert.equal(reads(102), outside, "the excluded column is not read");
    escape({key: "Escape", target: document.body});
    assert.notEqual(run("chatWorkspace.maximized"), "p102", "a later Esc never returns to the excluded column");
    assert.notEqual(run("chatWorkspace.activeKey"), "p102");
    await run('applyScope("all")');
    await flush();

    // Esc in a text field belongs to the field.
    run('$("detail").classList.remove("open"); shell.openList(false)');
    tool("p101", "chat-col-maximize").onclick();
    assert.equal(run("chatWorkspace.maximized"), "p101");
    const field = new Element("input");
    field.tagName = "INPUT";
    col("p101").append(field);
    escape({key: "Escape", target: field});
    assert.equal(run("chatWorkspace.maximized"), "p101", "Esc in a text field leaves the maximized column alone");
    field.remove();
    // Esc in a dialog closes the dialog and nothing else.
    run("openChatSavedTray()");
    const tray = document.body.querySelector(".chat-tray");
    assert.ok(tray, "the saved tray opens over the maximized column");
    const inDialog = {key: "Escape", target: tray.querySelector(".chat-switcher-close"), defaultPrevented: false,
      preventDefault() {this.defaultPrevented = true;}};
    tray.listeners.keydown(inDialog);
    escape(inDialog);
    assert.equal(document.body.querySelector(".chat-tray"), null, "Esc closes the dialog");
    assert.equal(run("chatWorkspace.maximized"), "p101", "and leaves the maximized column alone");
    escape({key: "Escape", target: document.body});
    assert.equal(run("chatWorkspace.maximized"), null, "a free Esc then restores the deck");
  } finally {
    sandbox.api = saved.api;
    run('closeChatSavedTray(); chatWorkspace.maximized = null; chatWorkspace.restore = null; hc.scope = "all"; state.patients = []');
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// Review fixes over C1–C5: focus after in-column toggles, saved posts of a column opened before
// the list, no visit read off the chat screen, the pill across a remount, paging while another
// read runs, the hash after the scope closes a column, focus in the saved tray, and the patient
// grouping holding its order until the news is accepted.
// A4-6 (#1070): a visit flow started from 施設の巡回. The round's visits are visits of the
// day, so every step checks them against the day's schedule like any visit; the flow opens
// each resident's column in the order chosen, keeps the facility and room on the step,
// writes nothing, and a facility-group link opens the shared room.
async function checkChatFlowFromFacilityRounds() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const flush = async () => {for (let i = 0; i < 60; i++) await tick();};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, opsPost: sandbox.opsPost, actor: run("hc.actor"),
    readOnly: run("hc.readOnly"), resident: run("hc.resident"), scopeResolved: run("hc.scopeResolved")};
  const date = run("siteToday()");
  const visit = (id, patient, name, room) => ({visit_id: id, patient_id: patient, patient_name: name, start_time: null,
    staff_id: 7, staff_name: "合成 職員7", status: "planned", kind: null, visit_date: date, round_id: 1, room_label: room});
  const round = [visit(31, 5, "合成 五郎", "201号"), visit(32, 6, "合成 六郎", "202号")];
  const people = [{patient_id: 5, project_id: 205, mcs_state: "in_scope"},
    {patient_id: 6, project_id: 206, mcs_state: "in_scope", link_kind: "facility_group"}];
  let members = round, dropRound = false;
  const asked = [], scopes = [];
  let writes = 0;
  sandbox.hcPost = async () => {writes += 1; return {};};
  sandbox.opsPost = async () => {writes += 1; return {};};
  sandbox.api = async (kind, params) => {
    asked.push(kind);
    if (kind === "hc/schedule" || kind === "hc/rounds") scopes.push([kind, params.scope, params.actor]);
    if (kind === "people") return {items: people};
    if (kind === "hc/schedule") return {visits: round.map(row => ({...row})), events: []};
    if (kind === "hc/rounds" && dropRound) {
      dropRound = false;
      throw Object.assign(new Error("offline"), {code: "connection_failed"});
    }
    if (kind === "hc/rounds") return {items: [{round_id: 1, facility_name: "合成 施設", unit_name: "2階", round_date: date,
      visits: members?.map(row => ({...row}))}]};
    if (kind === "chats") return {items: [], next_cursor: null, replies: []};
    return {items: [], next_cursor: null};
  };
  const sheet = () => document.body.querySelector(".chat-flow");
  const pick = id => sheet().querySelectorAll(".chat-flow-pick").find(node => node.dataset.visit === String(id));
  const kindButton = key => sheet().querySelectorAll(".chat-feed-view").find(node => node.dataset.kind === key);
  const col = key => byId("timeline").querySelector(`.chat-col[data-chat-key="${key}"]`);
  const bar = () => byId("timeline").querySelectorAll(".chat-flow-bar");
  run('hc.enabled = true; hc.routes = false; hc.resident = true; hc.readOnly = false; hc.mode = "patients"; hc.patientView = "mcs"; hc.patient = null; hc.staff = []; hc.scope = "all"; hc.actor = 7; state.project = null; state.patients = []; state.patientPage = {q: "", cursor: null}');
  run('chatColumnState.clear(); chatWorkspace.columns = []; chatWorkspace.activeKey = "feed"; chatWorkspace.epoch = null; chatWorkspace.maximized = null; chatWorkspace.restore = null; chatWorkspace.notice = null; chatWorkspace.feedCollapsed = false; state.chatCols = []; chatFlow = null; chatFlowEnded = null; chatPeopleCache = null');
  sandbox.location.hash = "";
  try {
    await run('setScreen("chats")');
    await flush();
    byId("timeline").querySelector(".chat-feed").querySelector(".chat-flow-open").onclick();
    await flush();
    kindButton("facility").onclick();
    await flush();
    assert.match(content(sheet().querySelector(".chat-flow-list")), /合成 施設 \/ 2階[\s\S]*合成 五郎[\s\S]*201号[\s\S]*合成 六郎[\s\S]*202号/,
      "the round lists its residents by facility and room");
    pick(31).onclick();
    pick(32).onclick();
    const checks = asked.filter(kind => kind === "hc/schedule").length;
    sheet().querySelector(".chat-flow-start").onclick();
    await flush();
    assert.equal(sheet(), null, "starting closes the picker");
    assert.equal(run("chatWorkspace.activeKey"), "p205", "the first chosen resident opens");
    assert.equal(asked.filter(kind => kind === "hc/schedule").length, checks + 1, "the step checks the day's schedule again");
    assert.equal(run("chatFlow.steps[0].place"), "合成 施設 / 2階", "the step keeps its facility");
    assert.equal(run("chatFlow.steps[0].room"), "201号", "and its room");
    assert.equal(bar().length, 1);
    assert.ok(col("p205").querySelector(".chat-flow-bar"), "the bar sits in the resident's column");
    assert.match(content(bar()[0]), /訪問 1\/2/);
    assert.match(content(bar()[0].querySelector(".chat-flow-next")), /合成 六郎（患者ID 6）/, "the next resident by name and ID");
    bar()[0].querySelector(".chat-flow-next").onclick();
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p206", "a facility-group link opens the shared room");
    assert.equal(asked.filter(kind => kind === "hc/schedule").length, checks + 2, "every step checks again");
    assert.ok(col("p206").querySelector(".chat-flow-bar"), "the bar moves with the flow");
    assert.match(content(bar()[0]), /選んだ患者はこれで最後です/);
    bar()[0].querySelector(".chat-flow-end").onclick();
    assert.equal(run("chatFlow"), null);
    // A round's membership can change while its visit is still in the day's schedule.
    const openRound = async () => {
      byId("timeline").querySelector(".chat-feed").querySelector(".chat-flow-open").onclick();
      await flush();
      kindButton("facility").onclick();
      await flush();
    };
    const moved = {...round[1], residency_mismatch: 1, room_label: "転居先501号"};
    const duplicate = {...round[0], duplicate_patient: 1};
    members = [duplicate, moved];
    await openRound();
    assert.equal(pick(31), undefined, "duplicate visits cannot be chosen in a round");
    assert.equal(pick(32), undefined, "a patient who moved cannot be chosen in the old round");
    const list = content(sheet().querySelector(".chat-flow-list"));
    assert.match(list, /重複/);
    assert.match(list, /入居先が一致しません/);
    assert.doesNotMatch(list, /転居先501号/);
    sheet().querySelector(".chat-switcher-close").onclick();
    members = round;
    await openRound();
    pick(31).onclick();
    members = [duplicate, round[1]];
    sheet().querySelector(".chat-flow-start").onclick();
    await flush();
    assert.equal(run("chatWorkspace.activeKey"), "p206", "the first step also checks for new duplicates");
    assert.match(run("chatFlowEnded"), /重複/);
    for (const [after, reason, retry = false] of [[[round[0], moved], /入居先が一致しません/],
      [[round[0]], /巡回の予定/], [[round[0], {...round[1], room_label: "203号"}], /入居先/],
      [[round[0], {...round[1], residency_id: 44}], /入居先/, true],
      [null, /予定を確かめられなかった/]]) {
      members = round;
      await openRound();
      pick(31).onclick();
      pick(32).onclick();
      kindButton("today").onclick(); // the origin of each choice, not the last visible tab, governs the checks
      sheet().querySelector(".chat-flow-start").onclick();
      await flush();
      assert.equal(run("chatWorkspace.activeKey"), "p205");
      dropRound = retry;
      members = after;
      bar()[0].querySelector(".chat-flow-next").onclick();
      await flush();
      if (retry) await bar()[0].querySelector(".chat-flow-retry").onclick();
      assert.equal(run("chatFlow"), null, "the schedule alone cannot confirm a resident of a round");
      assert.equal(run("chatWorkspace.activeKey"), "p205", "the shared room does not open");
      assert.match(content(col("p205").querySelector(".chat-flow-ended")), reason);
    }
    // The server narrows the day. Someone it lists whom today's scope cannot open stays listed with the reason.
    run('hc.scope = "facility:2"; hc.scopeResolved = {patients: [5], projects: [205]}');
    members = round;
    scopes.length = 0;
    await openRound();
    assert.ok(pick(31));
    assert.equal(pick(32), undefined);
    assert.match(content(sheet().querySelector(".chat-flow-list")), /合成 六郎[\s\S]*いまの範囲に入らない患者です/);
    pick(31).onclick();
    sheet().querySelector(".chat-flow-start").onclick();
    await flush();
    assert.deepEqual(scopes, ["hc/schedule", "hc/rounds", "hc/schedule", "hc/rounds"].map(kind => [kind, "facility:2", 7]),
      "the picker and the step both read the selected scope");
    assert.equal(writes, 0, "a flow started from the rounds writes nothing");
  } finally {
    sandbox.api = saved.api;
    sandbox.hcPost = saved.hcPost;
    sandbox.opsPost = saved.opsPost;
    run(`closeChatFlow({restore: false}); chatFlow = null; chatFlowEnded = null; chatPeopleCache = null; hc.actor = ${JSON.stringify(saved.actor)}; hc.readOnly = ${JSON.stringify(saved.readOnly)}; hc.resident = ${JSON.stringify(saved.resident)}; hc.scope = "all"`);
    run("hc").scopeResolved = saved.scopeResolved;
    sandbox.location.hash = "";
    await run('setScreen("patients", {view: "mcs"})');
  }
}

// A4-5 (#1066, F6): three sentences mixed in one post — a family member's state told by the
// patient, a conditional request and a dated negation — in a short and a long post at each of
// the three densities, checked against a truth table: every sentence stays readable without
// opening anything, the family's state never reads as the patient's own change, the condition
// and the qualifier keep their own lines outside any fold, and 「なし」「本日」 are never cut off.
async function checkChatDensityTruthTable() {
  const run = code => vm.runInContext(code, sandbox);
  const saved = {api: sandbox.api, opsPost: sandbox.opsPost, hcPost: sandbox.hcPost};
  const day = 1793491200;
  let writes = 0;
  sandbox.opsPost = async () => {writes += 1; return {};};
  sandbox.hcPost = async () => {writes += 1; return {};};
  sandbox.api = async () => ({items: [], next_cursor: null});
  // who / condition / negation and time, one row per sentence
  const truth = [
    {sentence: "母が食べられないと本人が話した", zone: "others", label: "👪", line: "母が食べられない（本人の話・家族の状態）", tone: "aside", qualifier: true},
    {sentence: "本人が希望した場合のみ連絡", zone: "conditional", label: "📎", line: "本人が希望した場合のみ連絡", tone: "act", qualifier: true},
    {sentence: "本日は発熱なし", zone: "condition", label: "🩺", line: "本日は発熱なし", tone: "change", qualifier: false},
  ];
  const short = truth.map(row => row.sentence).join("。") + "。";
  const long = short + "\n" + "合成の経過記録".repeat(14);
  const row = (id, text) => ({project_id: 101, message_id: id, patient_name: "合成 花子", sender_name: "合成 職員",
    posted_at_ts: day + id, body_state: "full", body_complete: true, body_text: text, summary_state: "done",
    summary_lines: ["合成の要約"], summary_zones: truth.map(item => ({key: item.zone, label: item.label, total: 1, items: [{text: item.line}]})),
    stamp_line: "既読 1/3", confirmations: [], attachments: [], metadata_flags: [], patient_context: []});
  const card = data => {sandbox.cardRow = data; return run('chatPost(cardRow, chatColumn("feed"), {feed: false})');};
  const outsideFold = (node, line) => !node.querySelector(".chat-tiers")?.contains(line);
  const readable = (node, text) => {
    const original = node.querySelector(".post-original");
    if (original?.open && content(original).includes(text)) return true;
    return node.querySelectorAll(".zone").some(line => outsideFold(node, line) && content(line).includes(text));
  };
  try {
    run('hc.enabled = true; hc.routes = false; hc.mode = "chats"; hc.scope = "all"; hc.actor = null; state.project = null; chatColumnState.clear()');
    assert.ok(Array.from(short).length <= 80 && Array.from(long).length > 80, "one short and one long post");
    for (const density of ["standard", "compact", "original"]) {
      run(`chatWorkspace.density = ${JSON.stringify(density)}`);
      for (const [variant, text, id] of [["short", short, 501], ["long", long, 502]]) {
        const node = card(row(id, text));
        const where = `${density}/${variant}`;
        for (const item of truth) {
          assert.ok(readable(node, item.sentence) || readable(node, item.line), `${where}: 「${item.sentence}」 reads without opening anything`);
          if (item.qualifier) {
            const line = node.querySelectorAll(`.zone-${item.tone}`).find(zone => content(zone).includes(item.line));
            assert.ok(line, `${where}: 「${item.line}」 keeps its own line`);
            assert.ok(outsideFold(node, line), `${where}: 「${item.line}」 never folds`);
          }
        }
        assert.ok(!node.querySelectorAll(".zone-change").some(zone => content(zone).includes("食べられない")),
          `${where}: the family's state never reads as the patient's own change`);
        for (const zone of node.querySelectorAll(".zone").filter(zone => content(zone).includes("発熱"))) {
          assert.match(content(zone), /本日[\s\S]*なし/, `${where}: the negation and the day stay with 発熱`);
        }
        assert.match(content(node), /本日は発熱なし/, `${where}: the original sentence is kept`);
      }
    }
    assert.equal(writes, 0, "showing the densities sends nothing");
  } finally {
    Object.assign(sandbox, saved);
    run('chatWorkspace.density = "standard"; chatColumnState.clear()');
    await run('setScreen("patients", {view: "mcs"})');
  }
}

module.exports = [
  collected("A4-1 checkChatChannelSeparation", checkChatChannelSeparation),
  collected("A4-2 checkChatAlternationWithListAndBand", checkChatAlternationWithListAndBand),
  collected("A4-3 checkChatMobileBreakpoint", checkChatMobileBreakpoint),
  collected("A4-4 checkChatActorSelect", checkChatActorSelect),
  collected("A4-5 checkChatDensityTruthTable", checkChatDensityTruthTable),
  collected("A4-6 checkChatFlowFromFacilityRounds", checkChatFlowFromFacilityRounds),
  collected("A4-7 checkChatMaximizeScopeAndEsc", checkChatMaximizeScopeAndEsc),
];
