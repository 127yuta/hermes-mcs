"use strict";
// Direct targets, notification links, the summary, the patient scope and the today screen.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, listeners, Option, sandbox, realApi, content, find, button, tick, settle, timers, pharmacyLoaded, chatBreakpoint} = require("../runtime");
const {residentSession, requestForm} = require("../resident_support");
const {direct} = require("../registry");

async function checkDirectPatientTargets() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const row = project_id => ({project_id, heading: "合成 同名", message_count: 1});
  const asks = [];
  const previous = {api: sandbox.api, openDetail: sandbox.openDetail};
  let complete;
  try {
    run('hc.enabled = true; hc.scope = "all"; hc.mode = "office"; state.lastProject = 1');
    byId("patient-search").value = "";
    sandbox.api = async (kind, params = {}) => {
      asks.push([kind, params]);
      if (kind === "evidence") return new Promise(resolve => {complete = resolve;});
      if (kind === "patients" && params.q === "33") throw new Error("合成 照合失敗");
      return {items: [row(1), row(2), row(220)], next_cursor: null};
    };
    for (const project of ["22", "0", "1e4", "", "9007199254740993"]) {
      sandbox.location.hash = "#project=" + project;
      await run("restoreScreenFromHash()");
      assert.equal(run("state.project"), null, "an unavailable target never falls back to the first row");
      assert.match(byId("timeline-status").textContent, /見つかりません|選び直し/);
      assert.equal(new URLSearchParams(sandbox.location.hash.slice(1)).get("project"), project);
    }
    await run("openLinkedMessage(33, 1)");
    assert.equal(run("state.project"), null);
    assert.match(byId("timeline-status").textContent, /取得できません/);
    assert.equal(asks.some(([kind]) => kind === "evidence"), false);
    byId("error").hidden = true;
    run('hc.scope = "home"; hc.scopeResolved = {projects: [1], patients: []}');
    asks.length = 0;
    await run("openLinkedMessage(2, 4)");
    assert.equal(run("state.project"), null);
    assert.equal(asks.some(([kind]) => kind === "evidence"), false, "a link outside the selected scope must not open its post");
    assert.equal(asks.filter(([kind]) => kind === "patients").every(([, p]) => p.scope === "home"), true);
    run('hc.scope = "all"; hc.scopeResolved = null');
    const opened = [];
    sandbox.openDetail = message => opened.push(message);
    const pending = run("openLinkedMessage(1, 4)");
    await new Promise(setImmediate);
    assert.equal(run("state.project"), 1);
    await run("openLinkedPatient(2)");
    complete({message: {project_id: 1, message_id: 4}});
    await pending;
    assert.deepEqual(opened, [], "a late response must not open over another patient's record");
    assert.equal(run("state.project"), 2);
    assert.equal(byId("error").hidden, true);
    const hit = {source: "attachment_ocr", project_id: 2, message_id: 4, page: 3, artifact_id: 8};
    sandbox.openDetail = (message, options) => opened.push(options.hit);
    const selected = run("openLinkedMessage")(2, 4, null, hit);
    await new Promise(setImmediate);
    complete({message: {project_id: 2, message_id: 4}});
    await selected;
    assert.deepEqual(opened, [hit]);
    await checkCollabRoomTargets(run, byId, previous.openDetail);
  } finally {Object.assign(sandbox, previous);}
}

async function checkCollabRoomTargets(run, byId, openDetail) {
  const calls = [], opened = [];
  const pair = {project_id: 21, project_ids: [21, 22], kind: "patient_room"};
  const group = {project_id: 30, kind: "facility_group"};
  const rooms = [pair, group].map(({kind, ...room}) => ({...room, heading: "合成 同名",
    is_group: kind === "facility_group", project_type: kind === "facility_group" ? "group" : "patient", message_count: 1}));
  let verified, evidence;
  sandbox.api = async (kind, params) => {
    calls.push(kind);
    if (kind === "patients") return {items: rooms, next_cursor: null};
    if (kind === "hc/sheet-timeline") {
      assert.equal(params.patient, 7);
      assert.equal(params.project, verified.mcs?.project_id ?? 21);
      return verified;
    }
    if (kind === "evidence") {
      if (typeof evidence === "function") return evidence(params);
      return evidence ?? {message: {project_id: params.project, message_id: params.message}};
    }
    return {items: [], next_cursor: null};
  };
  sandbox.openDetail = message => opened.push([message.project_id, message.message_id]);
  const channel = (mcs, patient_id = 7) => ({patient: {patient_id}, mcs, timeline: {...mcs, items: []}});
  const source = (project_id, mcs_message_id = 9, patient_id = 7) =>
    run("collabRecordLinks")({patient_id, project_id, mcs_message_id})[0];
  for (const data of [channel(pair, 8), channel({...pair, project_ids: [21, 23]}),
    channel({...pair, kind: "facility_group"}), {patient: {patient_id: 7}, mcs: {project_id: null}}]) {
    verified = data;
    calls.length = 0;
    await source(22).onclick();
    assert.equal(run("state.project"), null);
    assert.match(byId("timeline-status").textContent, /紐付け/);
    assert(!calls.includes("evidence") && !calls.includes("timeline"), "no unverified room fallback");
    assert(!sandbox.location.hash.includes("project="));
  }
  verified = channel(pair);
  calls.length = 0;
  await source(22).onclick();
  assert.deepEqual(opened, [[22, 9]]);
  assert.equal(run("state.project"), 21);
  assert.equal(calls.filter(kind => kind === "hc/sheet-timeline").length, 1);
  assert(!calls.includes("hc/patient") && !calls.includes("timeline"));
  verified = channel(group);
  await source(30, null).onclick();
  assert.equal(run("state.project"), 30);
  assert.deepEqual(opened, [[22, 9]], "a room link should not open any post");
  calls.length = 0;
  await source(30, 11, null).onclick();
  assert.deepEqual(opened, [[22, 9], [30, 11]]);
  assert(!calls.includes("hc/sheet-timeline"), "a room-only record has no ledger patient");
  const actor = run("hc.actor");
  try {
    let release;
    verified = new Promise(resolve => {release = resolve;});
    calls.length = 0;
    const pending = source(22).onclick();
    await new Promise(setImmediate);
    assert(calls.includes("hc/sheet-timeline"));
    run("hc").actor = actor === 1 ? 2 : 1;
    release(channel(pair));
    await pending;
    assert.equal(run("state.project"), null);
    assert(!calls.includes("evidence"));
  } finally {run("hc").actor = actor;}
  const roundTrip = () => {
    run("hc").actor = actor === 1 ? 2 : 1;
    run("checkPatientStateScope()");
    run("hc").actor = actor;
    run("checkPatientStateScope()");
  };
  // Returning to the same operator cannot resume an earlier room check or post lookup.
  for (const room of [true, false]) {
    let finish;
    const held = new Promise(resolve => {finish = resolve;});
    verified = room ? held : channel(pair);
    evidence = room ? null : held;
    calls.length = 0;
    const pending = source(22).onclick();
    await new Promise(setImmediate);
    assert(calls.includes(room ? "hc/sheet-timeline" : "evidence"));
    roundTrip();
    finish(room ? channel(pair) : {message: {project_id: 22, message_id: 9}});
    await pending;
    assert.equal(calls.includes("evidence"), !room);
    assert.deepEqual(opened, [[22, 9], [30, 11]]);
    assert.equal(run("state.postLookup"), null);
  }
  // A handover can also happen after the room was verified, while the post is in flight.
  verified = channel(pair);
  for (const field of ["actor", "assignmentRevision"]) {
    const prior = run("hc")[field];
    try {
      let finish;
      evidence = new Promise(resolve => {finish = resolve;});
      calls.length = 0;
      const pending = source(22).onclick();
      await new Promise(setImmediate);
      assert(calls.includes("evidence"));
      run("hc")[field] = prior === 1 ? 2 : 1;
      finish({message: {project_id: 22, message_id: 9}});
      await pending;
      assert.deepEqual(opened, [[22, 9], [30, 11]], "do not show a late post after changing " + field);
      assert.equal(run("state.postLookup"), null);
    } finally {run("hc")[field] = prior;}
  }
  // The lookup can finish before its reply's parent. Exercise the real detail panel, including
  // an interrupted request which completes despite cancellation.
  sandbox.openDetail = openDetail;
  for (const [field, refresh] of [[null], ["actor", false], ["actor", true], ["assignmentRevision", true]]) {
    const prior = run("hc")[field], requests = [];
    let finish;
    evidence = ({project, message}) => {
      requests.push([project, message]);
      if (message === 9) return {message: {project_id: project, message_id: 9, parent_id: 7, body: "合成の返信"}};
      return new Promise(resolve => {finish = resolve;});
    };
    try {
      const pending = source(22).onclick();
      await new Promise(setImmediate);
      assert.deepEqual(requests, [[22, 9], [22, 7]]);
      if (field) {
        run("hc")[field] = prior === 1 ? 2 : 1;
        if (refresh) {
          run("checkPatientStateScope()");
          assert.equal(byId("detail").classList.contains("open"), false);
          run("hc")[field] = prior; // Returning to the previous operator cannot revive that request.
        }
      }
      finish({message: {project_id: 22, message_id: 7, body: "合成の親投稿", stored_replies: 1}});
      await pending;
      await new Promise(setImmediate);
      assert.equal(byId("detail-content").querySelectorAll(".post").length, field ? 0 : 2);
      if (!field) {
        const actor = run("hc.actor");
        run("hc").actor = actor === 1 ? 2 : 1;
        run("checkPatientStateScope()");
        run("hc").actor = actor;
        assert.equal(byId("detail-content").querySelectorAll(".post").length, 0);
      }
    } finally {
      if (field) run("hc")[field] = prior;
      run("closeDetail()");
    }
  }
}

async function checkNotificationLinks() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {api: sandbox.api, openDetail: sandbox.openDetail, addEventListener: sandbox.addEventListener};
  const query = document.querySelector, location = sandbox.location;
  const tick = () => new Promise(setImmediate), opened = [], lookups = [], reads = [];
  const item = key => "#item=" + key.repeat(32);
  let finish, onChange;
  const visit = async hash => {
    sandbox.location = {hash, href: "https://example.invalid/" + hash};
    onChange({newURL: sandbox.location.href});
    await tick();
  };
  try {
    run('hc.enabled = true; hc.mode = "today"; hc.scope = "all"; hc.scopeResolved = null');
    document.querySelector = () => null;
    sandbox.addEventListener = (name, handler) => {if (name === "hashchange") onChange = handler;};
    run("watchScreenLinks()");
    sandbox.openDetail = row => opened.push([row.project_id, row.message_id]);
    sandbox.api = async (kind, params = {}) => {
      if (kind === "patients") return {items: [1, 2].map(project_id => ({project_id, heading: "合成 同名", message_count: 1}))};
      if (kind === "item") {
        const key = params.item[0];
        lookups.push(key);
        const project_id = key === "a" ? 1 : 2;
        const target = {item_id: params.item, project_id, message_id: project_id + 3};
        if (key === "c") return new Promise(resolve => {finish = () => resolve(target);});
        if (key === "d") target.item_id = "b".repeat(32);
        return target;
      }
      if (kind === "evidence") {
        reads.push(params.message);
        return {message: {project_id: params.project, message_id: params.message}};
      }
      return {items: []};
    };
    sandbox.location = {hash: item("a")};
    await run("restoreScreenFromHash()");
    await visit(item("b"));
    assert.deepEqual(opened, [[1, 4], [2, 5]]);
    assert.equal(new URLSearchParams(sandbox.location.hash.slice(1)).get("project"), "2");
    await visit(item("c"));
    assert.equal(run("state.project"), null, "the previous patient leaves the screen while the link is checked");
    await visit(item("a")); finish(); await tick();
    assert.equal(run("state.project"), 1);
    assert.deepEqual(opened, [[1, 4], [2, 5], [1, 4]], "the last link wins");
    for (const hash of [item("a") + "&project=2", item("a") + "&item=" + "b".repeat(32),
      "#item=123", "#project=1&project=2", "#screen=patients&view=register&patient=1&patient=2",
      "#screen=patients&view=register&patient=9007199254740993", "#project=1&patient=2"]) {
      await visit(hash);
      assert.equal(run("state.project ?? hc.patient"), null);
      assert.match(document.getElementById("timeline-status").textContent, /選び直し/);
    }
    assert.deepEqual(lookups, ["a", "b", "c", "a"], "ambiguous links are not looked up");
    await visit(item("d"));
    assert.equal(run("state.project"), null, "an answer for another item is rejected");
    const actor = run("hc.actor");
    finish = null;
    await visit(item("c"));
    assert.equal(typeof finish, "function");
    const status = document.getElementById("timeline-status");
    assert.match(content(status), /照合しています/);
    run("hc").actor = actor === 1 ? 2 : 1;
    run("checkPatientStateScope()");
    assert.equal(status.classList.contains("is-loading"), false);
    assert.match(content(status), /元の通知を開き直して/);
    run("hc").actor = actor;
    run("checkPatientStateScope()");
    finish();
    await tick();
    assert.equal(run("state.project"), null, "an interrupted notification lookup stays retired");
    assert.match(content(status), /元の通知を開き直して/);
    run('hc.scope = "home"; hc.scopeResolved = {projects: [1], patients: []}');
    await visit(item("b"));
    assert.equal(run("state.project"), null);
    assert.match(document.getElementById("timeline-status").textContent, /表示範囲/);
    assert.deepEqual(reads, [4, 5, 4]);
    await visit(item("a"));
    assert.equal(run("state.project"), 1);
    assert.equal(new URLSearchParams(sandbox.location.hash.slice(1)).get("scope"), "home");
  } finally {
    run('hc.scope = "all"; hc.scopeResolved = null');
    sandbox.location = location; document.querySelector = query;
    Object.assign(sandbox, previous);
  }
}

async function checkOpenMcsMissingKeepsTarget() {
  // A patient not found keeps its own id in the address, so 更新 does not open the previous patient.
  const run = code => vm.runInContext(code, sandbox);
  run('hc.enabled = true; hc.meta = {qualifications: {}, roles: {}, visit_kinds: {}}; state.lastProject = 11');
  sandbox.api = async () => ({items: [], next_cursor: null});
  await run("openMcs(22)");
  assert.equal(new URLSearchParams(sandbox.location.hash.slice(1)).get("project"), "22");
}


async function checkSummaryScreen() {
  // まとめ配信: a rail of slots, count badges that filter the picked slot, and one list of posts ordered by section or by patient.
  const run = code => vm.runInContext(code, sandbox), panel = document.getElementById("panel-view");
  const all = (node, test, out = []) => {if (test(node)) out.push(node); for (const child of node.children || []) all(child, test, out); return out;};
  const cls = name => node => node.className.split(" ").includes(name);
  const entry = (pid, mid, name, summary) => ({project_id: pid, message_id: mid, posted_at: 1764910800 + mid, name, summary});
  const record = {id: 2, slot: "2026-12-05T14:00:00+09:00", since: 1764907200, until: 1764910800, upcoming: null, total: 7, other: 2, attachment_only: 0,
    unfetched: 1, skipped: 0, outside_scope: 0, sections: [
      {key: "med_change", title: "処方の変更", short: "処方変更", icon: "🔄", entries: [entry(2, 13, "見本 太郎", "合成薬Bを増量")]},
      {key: "pharmacy", title: "薬局に関係する内容", short: "薬局", icon: "💊", entries: [entry(1, 10, "合成 <b>花子</b>", "合成薬Aの残薬確認"), entry(2, 11, "見本 太郎", null)]},
      {key: "admission", title: "入院の連絡", short: "入院", icon: "🏥", entries: [entry(1, 12, "合成 <b>花子</b>", "合成病院へ入院")]}]};
  const quiet = {...record, id: 1, slot: "2026-12-05T13:00:00+09:00", total: 0, other: 0, unfetched: 0, sections: []};
  const morning = {...quiet, morning_brief: {date: "2026-12-05", rows: [
    {kind: "visit", project_id: 1, project_ids: [1, 3], name: "合成 花子", visit_time: "09:30", reason: "直近の投稿あり"},
    {kind: "action", project_id: 2, name: "見本 太郎", reason: "自分宛返信記録なし"}],
    counts: {ocr_unacknowledged: 2}, ocr_partial: true}};
  const asked = [], opened = [], realOpen = sandbox.openMcs, realMessage = sandbox.openLinkedMessage;
  const searched = (answer, source = "chat") => ({
    ...answer, groups: [{source, count: answer.items.length, more: false,
      ...(answer.scan_interrupted ? {problem: "interrupted"} : {})}]
  });
  sandbox.searchAnswer = searched({items: [], truncated: false, coverage: {range_complete: false, rooms_incomplete: 2, body_unavailable: 3, ocr_pending: 4}});
  sandbox.api = async (kind, values) => {
    if (kind === "search-all") return sandbox.searchAnswer;
    asked.push([kind, values.cursor]);
    return values.cursor ? {items: [quiet], next_cursor: null} : {items: [record], next_cursor: "2"};
  };
  sandbox.openMcs = async id => {opened.push([id]);};
  sandbox.openLinkedMessage = async (id, mid) => {opened.push([id, mid]);};
  try {
    await run("showSummaries()");
    const slots = () => all(panel, cls("summary-slot")), rows = () => all(panel, cls("summary-row"));
    const count = label => all(panel, cls("summary-count")).find(node => content(node).includes(label));
    const placed = () => rows().map(node => [node.dataset.section, find(node, cls("summary-who")).textContent]);
    assert.deepEqual(slots().map(node => node.children.map(child => child.textContent)), [["14:00", "7件", "🔄💊🏥"]]);
    // By section: the posts in the sections' order, each led by its section's icon; a rule marks where the section changes.
    assert.deepEqual(placed(), [["med_change", "見本 太郎"], ["pharmacy", "合成 <b>花子</b>"], ["pharmacy", "見本 太郎"], ["admission", "合成 <b>花子</b>"]]);
    assert.deepEqual(rows().map(node => cls("summary-row-break")(node)), [false, true, false, true]);
    // The icon alone is drawn, and its section's full name is the tooltip; the count badge pairs the icon with its short name.
    const badge = find(rows()[0], cls("summary-badge"));
    assert.equal(badge.textContent, "🔄"); assert.equal(badge.title, "処方の変更");
    assert.deepEqual(count("処方変更").children.map(child => child.textContent), ["🔄", "処方変更", "1"]); assert.equal(count("処方変更").title, "処方の変更");
    // Staff text is drawn as text; a missing summary says so and never reads as "nothing happened". What was not read is said.
    assert.match(content(rows()[2]), /要約なし（本文を確認してください）/);
    assert.match(content(find(panel, cls("summary-notes"))), /本文未取得 1件（内容は未確認）/);
    await find(rows()[2], cls("summary-who")).onclick(); assert.deepEqual(opened, [[2, 11]]);
    assert.match(content(rows()[2]), /MCS ID 2/);
    // Counts that list nothing are plain badges; the others narrow the list and release it again.
    assert.equal(count("その他").tagName, "span"); assert.equal(count("本文未取得").tagName, "span");
    count("入院").onclick(); assert.deepEqual(placed(), [["admission", "合成 <b>花子</b>"]]);
    count("入院").onclick(); assert.equal(rows().length, 4);
    // By patient: the same rows gathered patient by patient, in the order the sections first name each one.
    find(panel, node => node.className === "tab" && node.textContent === "患者ごと").onclick();
    assert.deepEqual(placed(), [["pharmacy", "見本 太郎"], ["med_change", "見本 太郎"], ["pharmacy", "合成 <b>花子</b>"], ["admission", "合成 <b>花子</b>"]]);
    assert.deepEqual(rows().map(node => cls("summary-row-break")(node)), [false, false, true, false]);
    // Older slots join the rail; the arrow keys move the pick, and an empty slot says nothing arrived.
    await find(panel, cls("load-more")).onclick();
    assert.deepEqual(asked, [["summaries", null], ["summaries", "2"]]);
    assert.equal(document.activeElement, slots()[1], "focus the first added slot without changing the picked summary");
    assert.deepEqual(slots().map(node => node.children[1].textContent), ["7件", "新着の記録なし"]);
    assert.equal(rows().length, 4, "loading more keeps the picked slot");
    // The arrows start from the slot that holds the focus, which Tab can move away from the picked one.
    find(panel, cls("summary-slots")).onkeydown({key: "ArrowUp", target: slots()[1], preventDefault() {}});
    assert.equal(document.activeElement, slots()[0]); assert.equal(rows().length, 4);
    find(panel, cls("summary-slots")).onkeydown({key: "ArrowDown", preventDefault() {}});
    assert.equal(document.activeElement, slots()[1]);
    assert.match(content(panel), /13:00 のまとめ[\s\S]*この時間帯に記録された新しい投稿はありません。/);
    assert.equal(count("新着").tagName, "span"); assert.equal(rows().length, 0);
    for (const [key, target] of [["Home", 0], ["End", 1]]) {
      find(panel, cls("summary-slots")).onkeydown({key, preventDefault() {}});
      assert.equal(document.activeElement, slots()[target]);
    }
    // Moving across the phone strip or picking a different time wins over a late page or retry.
    const more = () => find(panel, cls("load-more"));
    let resolve, reads = 0;
    sandbox.api = async (kind, values) => {
      if (!values.cursor) return {items: [record, quiet], next_cursor: "1"};
      reads += 1;
      return new Promise(done => {resolve = done;});
    };
    await run("showSummaries()");
    let left = 100;
    more().getBoundingClientRect = () => ({top: 50, left});
    const earlier = more().onclick();
    assert.equal(more().getAttribute("aria-busy"), "true");
    await more().onclick();
    assert.equal(reads, 1);
    left += 80;
    resolve({items: [{...quiet, slot: "2026-12-05T12:00:00+09:00"}], next_cursor: "0"});
    await earlier;
    assert.equal(slots().length, 3);
    assert.equal(document.activeElement, more(), "horizontal scrolling must not jump to an earlier slot");
    sandbox.api = async () => {throw new Error("合成の失敗");};
    const failed = more().onclick();
    slots()[1].focus(); slots()[1].onclick();
    await failed;
    assert.equal(document.activeElement, slots()[1]);
    assert.equal(slots()[1].getAttribute("aria-current"), "true");
    assert.equal(more().getAttribute("aria-busy"), null);
    assert.equal(all(panel, cls("read-problem")).length, 1);
    sandbox.api = async () => ({items: [], next_cursor: null});
    await more().onclick();
    assert.equal(more().hidden, true);
    assert.equal(all(panel, cls("read-problem")).length, 0);
    assert.match(content(document.activeElement), /表示できるまとめはここまで/);
    // The service can skip an entire page of unreadable records and still return a cursor.
    sandbox.api = async (_, query) => query.cursor ? {items: [quiet], next_cursor: null} : {items: [], next_cursor: "2"};
    await run("showSummaries()");
    assert.equal(find(panel, cls("summary-layout")).hidden, false);
    assert.equal(more().hidden, false);
    await more().onclick();
    assert.equal(slots()[0].getAttribute("aria-current"), "true");
    // The first read's failure is hidden, not removed, once a retry succeeds. The focus is dropped at once or at the next drawing.
    for (const dropped of [true, false]) {
      sandbox.api = async () => {throw new Error("合成の失敗");};
      await run("showSummaries()");
      const problem = find(panel, cls("read-problem"));
      sandbox.api = async () => {
        if (dropped) document.activeElement = document.body;
        return {items: [record], next_cursor: null};
      };
      await problem.querySelector("button").onclick();
      assert.equal(find(panel, cls("summary-status")).hidden, true);
      assert.equal(document.activeElement, find(panel, cls("summary-mode-box")), "the focus stays with the summaries now shown");
    }
    sandbox.api = async kind => kind === "search-all" ? sandbox.searchAnswer : ({items: [morning], next_cursor: null});
    await run("showSummaries()");
    const brief = find(panel, cls("summary-brief"));
    assert.equal(rows().length, 0);
    assert.match(content(brief), /朝の確認事項[\s\S]*09:30 訪問[\s\S]*直近の投稿あり[\s\S]*自分宛返信記録なし/);
    assert.match(content(brief), /配信全体[\s\S]*2件以上/);
    assert.match(content(brief), /MCS ID 1 \/ 3/);
    assert.match(find(brief, cls("summary-who")).getAttribute("aria-label"), /MCS ID 1 \/ 3/);
    await find(brief, cls("summary-who")).onclick(); assert.deepEqual(opened, [[2, 11], [1]]);

    // New data may redraw the first tab but not another one, wherever the focus is.
    const mode = name => find(panel, node => node.className.split(" ").includes("tab") && node.textContent === name).onclick();
    const held = () => Boolean(find(panel, node => node.dataset?.keepSnapshot === "1"));
    assert.equal(held(), false);
    mode("薬剤辞書検索");
    assert.equal(held(), true);
    mode("まとめ配信");
    assert.equal(held(), false);
    find(panel, node => node.className.split(" ").includes("tab") && node.textContent === "全体検索").onclick();
    const searchBox = find(panel, cls("care-search"));
    searchBox.querySelector("input").value = "合成";
    searchBox.querySelector("form").onsubmit({preventDefault() {}});
    await tick(); await tick();
    assert.match(content(searchBox), /検索できた範囲では一致する記録がありません/);
    assert.match(content(searchBox), /検索できていない部分があります（取得が完了していない部屋2件、本文を取得できていない投稿3件、OCRで検索できない添付4件）。/);
    const scopedCoverage = run("searchCoverageText");
    const gaps = sandbox.searchAnswer.coverage;
    assert.match(scopedCoverage(gaps, "attachment_ocr"), /OCRで検索できない添付4件/);
    assert.doesNotMatch(scopedCoverage(gaps, "attachment_ocr"), /本文/);
    assert.match(scopedCoverage(gaps, "chat"), /本文を取得できていない投稿3件/);
    assert.doesNotMatch(scopedCoverage(gaps, "chat"), /OCR/);
    const searchState = run("searchHitState");
    assert.equal(searchState({source: "chat"}), undefined);
    assert.equal(searchState({source: "tasks", status: "in_progress"}), "進行中");
    const home = run("hc"), meta = home.meta;
    try {
      home.meta = {...meta, modules: [{name: "pharmacy"}]};
      assert.equal(searchState({source: "cooperation", status: "accepted"}), pharmacyLoaded ? "引受け" : undefined);
      home.meta.modules = [];
      assert.equal(searchState({source: "cooperation", status: "accepted"}), undefined);
    } finally {home.meta = meta;}
    assert.equal(searchState({source: "chat", status: "constructor"}), undefined);
    assert.equal(searchState({source: "handoffs", last_obtained: true}), "最新の取得に失敗・前回取得分");
    assert.equal(searchState({source: "measurements", historical: true}), "過去の記録");
    assert.equal(searchState({source: "background", subject: "family"}), "家族");
    assert.equal(searchState({source: "background", subject: "unspecified"}), "本人か家族か未判定");
    assert.equal(searchState({source: "background", subject: "constructor"}), "対象未確認");
    if (pharmacyLoaded) {
      // The server says which amounts it hit, in code points. Any typed spelling draws the same marks.
      const amounts = (text, ...found) => found.map(([part, from = 0]) => {
        const at = text.indexOf(part, from), start = Array.from(text.slice(0, at)).length;
        return [start, start + Array.from(part).length];
      });
      const title = "𠮷薬15mg・別の2.5mg・合成５．０ｍｇ・別の5mg/10mL", excerpt = "9.5mg　５．０ｍｇ";
      const prescription = {source: "prescriptions", title, excerpt, prescription_id: 92, patient_id: 1,
        highlight: {title: amounts(title, ["５．０ｍｇ"], ["5mg", title.indexOf("別の5mg")]),
          excerpt: amounts(excerpt, ["５．０ｍｇ"])}};
      for (const terms of [["5mg"], ["5", "mg"], ["5.00mg"]]) {
        const row = run("searchHitRow")(prescription, terms, () => {});
        assert.deepEqual(row.querySelectorAll("mark").map(mark => mark.textContent), ["５．０ｍｇ", "5mg", "５．０ｍｇ"]);
      }
      // A number without a unit is compared as plain text, so the part that matched is marked.
      const plain = run("searchHitRow")({source: "prescriptions", title: "合成15mg", prescription_id: 93, patient_id: 1},
        ["5"], () => {});
      assert.deepEqual(plain.querySelectorAll("mark").map(mark => mark.textContent), ["5"]);
      assert.equal(plain.querySelector(".hit-amount"), null);
      const lateExcerpt = "…合成錠５．００㎎ 合成用法";
      const lateHit = run("searchHitRow")({...prescription, patient_name: "合成 太郎", patient_id: 15,
        title: "見本液15mg/5mL・ほか…", excerpt: lateExcerpt,
        highlight: {title: [], excerpt: amounts(lateExcerpt, ["５．００㎎"])}}, ["5", "mg"], () => {});
      assert.equal(lateHit.querySelector(".hit-title").textContent, "合成 太郎");
      assert.deepEqual(lateHit.querySelectorAll("mark").map(mark => mark.textContent), ["５．００㎎"]);
      assert.equal(lateHit.querySelector(".hit-amount").textContent, "５．００㎎");
      assert.match(content(lateHit), /患者ID 15[\s\S]*５．００㎎[\s\S]*見本液15mg/);
    }
    sandbox.searchAnswer = searched({items: [], truncated: true, scan_interrupted: true,
      coverage: {range_complete: false, scan_interrupted: true}});
    await searchBox.querySelector("form").onsubmit({preventDefault() {}});
    assert.match(content(searchBox), /時間内に検索を完了できませんでした[\s\S]*範囲を絞る/);
    assert.doesNotMatch(content(searchBox), /一致する記録がありません|上限に達した/);
    for (const [why, note] of [["disabled", "添付OCRは設定で無効"], ["settings", "添付OCRの設定を確認できません"], ["unavailable", "添付OCRの記録を参照できません"]]) {
      sandbox.searchAnswer = searched({items: [], coverage: {range_complete: false, ocr_pending: null, ocr_skipped: why}});
      searchBox.querySelector("form").onsubmit({preventDefault() {}});
      await tick(); await tick();
      assert.match(content(searchBox), /検索できた範囲では/);
      assert.ok(content(searchBox).includes(note));
    }
    sandbox.searchAnswer = searched({items: [{source: "chat", project_id: 1, patient_name: "合成 花子", message_id: 10, sender_name: "合成 職員",
      posted_at_ts: 1764910800, excerpt: "合成の一致"}], truncated: false,
      coverage: {range_complete: false, rooms_incomplete: 0, body_unavailable: 1, ocr_pending: 0}});
    searchBox.querySelector("form").onsubmit({preventDefault() {}});
    await tick(); await tick();
    assert.match(content(searchBox), /1件一致[\s\S]*本文を取得できていない投稿1件/);
    const results = [77, 78].map(artifact_id => ({...sandbox.searchAnswer.items[0], source: "attachment_ocr",
      page: 1, artifact_id, source_span: [0, 2], match_text: "合成"}));
    sandbox.searchAnswer = searched({items: results}, "attachment_ocr");
    sandbox.openLinkedMessage = async (_id, _mid, _from, hit) => {opened.push(hit);};
    searchBox.querySelector("form").onsubmit({preventDefault() {}});
    await tick(); await tick();
    for (const link of searchBox.querySelectorAll(".search-hit")) {
      assert.match(link.getAttribute("aria-label"), /添付の1ページを開く/);
      await link.onclick();
    }
    assert.deepEqual(opened.slice(-2), results);
    const action = run("searchHitAction");
    await action({source: "chat", project_id: 1, message_id: 10, reason: "name"})();
    assert.equal(opened.at(-1), null, "a name alone cannot be marked in the body");
    const textHit = {source: "chat", project_id: 1, message_id: 10, reason: "text", source_span: [1, 3]};
    await action(textHit)();
    assert.equal(opened.at(-1), textHit);
    const drugList = document.createElement("div");
    run("renderSummaryDrugSearch")(drugList, {items: [
      {name: "見本錠 5mg", generic_name: "架空成分", code_system: "mhlw_medicine", code: "900000002", unit: "錠"},
      {name: "見本液 1%", code_system: "mhlw_medicine", code: "900000003"},
      {text: "架空成分（成分・fiction-i1）"},
    ]});
    assert.deepEqual(all(drugList, cls("summary-text")).map(node => content(node)),
      ["見本錠 5mg ／ 架空成分 ／ 錠", "見本液 1%", "架空成分（成分・fiction-i1）"]);
    for (const tool of [searchBox, find(panel, cls("summary-drug-search"))]) {
      const input = tool.querySelector("input"), form = tool.querySelector("form");
      const submit = () => form.onsubmit({preventDefault() {}});
      const pending = [];
      sandbox.api = (kind, {q}) => new Promise(resolve => pending.push({q, resolve}));
      input.value = "変更前"; submit();
      input.value = "変更後"; input.oninput?.({});
      pending[0].resolve(searched({items: [{source: "chat", project_id: 1, message_id: 10, text: "変更前の結果", excerpt: "変更前の結果"}]}));
      await tick();
      assert.doesNotMatch(content(tool).replaceAll("\n", ""), /変更前の結果|検索しています/);
      input.listeners.compositionstart();
      submit();
      assert.equal(pending.length, 1);
      input.listeners.compositionend();
      submit();
      assert.equal(pending[1].q, "変更後");
      pending[1].resolve(searched({items: [{source: "chat", project_id: 1, message_id: 10, text: "変更後の結果", excerpt: "変更後の結果"}]}));
      await tick();
      // Highlight marks split the visible phrase across text nodes.
      assert.match(content(tool).replaceAll("\n", ""), /変更後の結果/);
      if (tool === searchBox) assert.equal(tool.querySelector("mark").textContent, "変更後");
      input.value = ""; input.oninput({});
      assert.doesNotMatch(content(tool).replaceAll("\n", ""), /変更後の結果/);
    }
    searchBox.querySelector("input").value = "タブを閉じたら残さない";
    mode("まとめ配信");
    assert.equal(searchBox.querySelector("input").value, "");
    assert.equal(searchBox.querySelectorAll(".search-hit").length, 0);
  } finally {sandbox.openMcs = realOpen; sandbox.openLinkedMessage = realMessage; delete sandbox.searchAnswer;}
}
async function checkSummaryRequests() {
  const previous = {api: sandbox.api, AbortController: sandbox.AbortController};
  const run = code => vm.runInContext(code, sandbox);
  const panel = document.getElementById("panel-view"), pending = [];
  const select = text => button(panel, text).onclick();
  try {
    sandbox.AbortController = AbortController;
    sandbox.api = (kind, query, options) => new Promise((resolve, reject) => {
      pending.push({kind, query, signal: options?.signal, resolve, reject});
    });
    const first = run("showSummaries()");
    select("横断新着集計");
    select("7日");
    select("7日");
    select("再集計");
    assert.deepEqual(pending.map(r => [r.kind, r.query.days]), [["summaries", undefined], ["digest", 1], ["digest", 7]]);
    assert.equal(pending[1].signal.aborted, true);
    assert.equal(pending[2].signal.aborted, false);
    assert.equal(button(panel, "再集計").getAttribute("aria-disabled"), "true");
    const reply = text => ({parts: {containers: [{type: "heading", text}]}});
    pending[2].resolve(reply("最新の合成集計"));
    pending[1].resolve(reply("遅れた合成集計"));
    await tick();
    assert.match(content(panel), /最新の合成集計/);
    assert.doesNotMatch(content(panel), /遅れた合成集計/);
    assert.equal(button(panel, "再集計").getAttribute("aria-busy"), null);
    select("7日");
    assert.equal(pending.length, 3, "selecting the same day range keeps its answer");
    select("再集計");
    pending[3].reject(new Error("合成 集計失敗"));
    await tick();
    select("もう一度読み込む");
    assert.equal(pending[4].query.days, 7);
    select("薬剤辞書検索");
    const search = name => {
      const section = find(panel, node => node.className.split(" ").includes(name));
      section.querySelector("input").value = "合成";
      section.querySelector("form").onsubmit({preventDefault() {}});
    };
    search("summary-drug-search");
    select("全体検索");
    search("care-search");
    assert.deepEqual(pending.slice(4).map(r => r.kind), ["digest", "drug-search", "search-all"]);
    run("hcTurn()");
    for (const item of pending) assert.equal(item.signal?.aborted, true, item.kind);
    for (const item of pending) item.resolve({items: [], next_cursor: null});
    await first;
    await tick();
    assert.doesNotMatch(content(panel), /に失敗しました|読み込めませんでした/);
  } finally {Object.assign(sandbox, previous);}
}

async function checkCareSearch() {
  const run = code => vm.runInContext(code, sandbox);
  const previous = {api: sandbox.api, workspaceFetch: sandbox.workspaceFetch, setScreen: sandbox.setScreen,
    ResizeObserver: sandbox.ResizeObserver};
  const before = run("({actor: hc.actor, scope: hc.scope, scopeResolved: hc.scopeResolved, enabled: hc.enabled, readOnly: hc.readOnly, resident: hc.resident})");
  const reads = [], opened = [];
  const task = {source: "tasks", title: "受け取りの確認", excerpt: "合成連絡", task_id: 87, patient_id: 3};
  const chat = {source: "chat", patient_name: "合成 患者", project_id: 101, message_id: 100, excerpt: "受け取り連絡"};
  const expectedExcerpt = chat.excerpt;
  assert.match(expectedExcerpt, /\S/);
  const broad = {items: [task, chat], groups: [{source: "tasks", count: 1, more: false}, {source: "chat", count: 9, more: true}]};
  try {
    let sent;
    sandbox.workspaceFetch = async (url, options) => {
      sent = {url, options};
      return {ok: true, status: 200, json: async () => broad};
    };
    const query = "合成 相談&A+% / 📝";
    await realApi("search-all", {q: query, group: "all", scope: "home", actor: 8});
    assert.equal(sent.url, "api/search-all?group=all&scope=home&actor=8");
    assert.equal(decodeURIComponent(sent.options.headers["X-MCS-Search"]), query);
    await realApi("hc/audio-recordings", {scope: "mine", actor: 8, q: query, offset: 50});
    assert.equal(sent.url, "api/hc/audio-recordings?scope=mine&actor=8&offset=50&search=1");
    assert.equal(decodeURIComponent(sent.options.headers["X-MCS-Search"]), query);
    sandbox.workspaceFetch = previous.workspaceFetch;
    run('hc.actor = 8; hc.enabled = true; hc.readOnly = false; hc.resident = false; hc.scope = "home"; hc.scopeResolved = {patients: [3], projects: [101]}');
    const tool = run("careSearchSection(() => true)");
    const {box, input} = tool;
    const submit = () => box.querySelector("form").onsubmit({preventDefault() {}});
    const filters = box.querySelectorAll("select"), output = box.querySelector(".search-output");
    // Reset stays in the toolbar as the result list scrolls and as reads replace its children.
    const reset = box.querySelector(".search-controls").querySelector(".search-reset");
    assert.ok(reset.hidden);
    assert.match(reset.getAttribute("aria-label"), /すべての種類に戻る/);
    const resetGroup = () => {
      assert.equal(reset.hidden, false);
      assert.equal(box.querySelector(".search-reset"), reset);
      return reset.onclick();
    };
    const choose = value => {filters[0].value = value; return filters[0].onchange();};
    sandbox.api = async (kind, options) => {
      assert.equal(kind, "search-all");
      reads.push({...options});
      if (options.group === "all") return broad;
      return {items: [chat], groups: [{source: "chat", count: 1, more: false}]};
    };
    sandbox.setScreen = (key, opts) => {opened.push([key, {...opts}]);};
    input.value = "受け取り"; await submit();
    assert.equal(reads.length, 1);
    assert.equal(reads[0].scope, "home");
    assert.equal(reads[0].actor, 8);
    assert.equal(reads[0].order, "relevance");
    assert.deepEqual(output.querySelectorAll(".search-group").map(g => g.getAttribute("aria-label")), ["タスク", "MCS投稿"]);
    assert.equal(output.querySelectorAll(".search-group-head").length, 2);
    assert.match(content(output), /10件一致/);
    assert.equal(output.querySelector(".search-filter").getAttribute("aria-label"), "タスク 1件に絞り込む");
    assert.equal(output.querySelector(".search-more").getAttribute("aria-label"), "MCS投稿の検索結果を一覧表示");
    const oldRow = output.querySelector(".search-hit");
    await choose("tasks");
    assert.equal(reset.hidden, false);
    assert.equal(content(output.querySelector(".search-group-label")), "タスク");
    assert.equal(output.querySelector(".search-group").getAttribute("aria-label"), "タスク");
    assert.equal(output.querySelectorAll(".search-group-head").length, 0);
    assert.equal(output.querySelectorAll(".hit-count").length, 0);
    assert.equal(content(output.querySelector(".search-count")), "1件一致");
    await oldRow.onclick();
    assert.equal(opened.length, 0);
    assert.equal(reads.length, 1); // A complete group needs no second request.
    assert.equal(output.querySelectorAll(".search-hit").length, 1);
    await output.querySelector(".search-hit").onclick();
    assert.deepEqual(opened, [["collab", {id: 87, section: "tasks"}]]);
    await choose("chat");
    assert.equal(reads[1].limit, 100);
    await choose("all");
    assert.ok(reset.hidden);
    assert.equal(output.querySelectorAll(".search-group-label").length, 0);
    await reset.onclick();
    assert.equal(reads.length, 2);
    assert.match(content(output.querySelector(".search-count")), /2件一致/, "reuse the unchanged prefix with the new count");
    filters[1].value = "latest"; await filters[1].onchange();
    assert.equal(reads[2].order, "latest");
    await choose("screens");
    assert.equal(reads.length, 3);
    assert.equal(filters[1].disabled, true);
    const watching = new Map();
    sandbox.ResizeObserver = class {
      constructor(fit) {this.fit = fit;}
      observe(row) {watching.set(this, row);}
      disconnect() {watching.delete(this);}
    };
    await choose("all");
    assert.equal(filters[1].disabled, false);
    // Show all matching types without another search. A resize can make the
    // control redundant; if it held focus the first type must take it over.
    const strip = output.querySelector(".search-filters"), toggle = output.querySelector(".search-types");
    const [[layout, observed]] = watching;
    assert.equal(observed, strip);
    Object.assign(strip, {scrollWidth: 390, clientWidth: 320});
    layout.fit();
    assert.equal(toggle.hidden, false);
    assert.match(content(toggle), /2種類を展開/);
    assert.equal(toggle.getAttribute("aria-label"), "2種類を展開");
    toggle.onclick();
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.equal(toggle.getAttribute("aria-label"), "折りたたむ");
    assert.ok(strip.classList.contains("is-expanded"));
    await strip.children[0].onclick();
    assert.equal(watching.size, 0);
    await resetGroup();
    assert.equal(watching.size, 1);
    assert.equal(reads.length, 3);
    const restored = output.querySelector(".search-types");
    assert.equal(restored.getAttribute("aria-expanded"), "true");
    const restoredStrip = output.querySelector(".search-filters");
    Object.assign(restoredStrip, {scrollWidth: 420, clientWidth: 420});
    restored.focus();
    restored.onclick();
    assert.equal(restored.hidden, true);
    assert.equal(document.activeElement, restoredStrip.children[0]);
    // Expanding a group, then returning to this same response, restores its
    // position and the particular control that opened the group.
    output.scrollTop = 80;
    output.querySelector(".search-filters").scrollLeft = 33;
    await output.querySelector(".search-filter").onclick();
    assert.equal(output.scrollTop, 0);
    assert.equal(document.activeElement, filters[0]);
    await resetGroup();
    assert.equal(output.scrollTop, 80);
    assert.equal(output.querySelector(".search-filters").scrollLeft, 33);
    assert.equal(document.activeElement, output.querySelector(".search-filter"));
    assert.equal(reads.length, 3);
    const cachedApi = sandbox.api;
    sandbox.api = async () => ({items: [chat, {...chat, message_id: 101}], groups: [{source: "chat", count: 9, more: true}]});
    output.scrollTop = 310;
    await output.querySelector(".search-more").onclick();
    assert.match(content(output.querySelector(".search-count")), /9件一致（上位2件を表示）/);
    await resetGroup();
    assert.equal(document.activeElement, output.querySelector(".search-more"));
    assert.equal(output.scrollTop, 310);
    assert.doesNotMatch(content(output.querySelector(".search-count")), /上位/);
    const old = {source: "notifications", title: "合成の返信", excerpt: "取り下げ前の抜粋", root_id: 33};
    const revised = {...old, excerpt: "訂正後の抜粋"};
    for (const scoped of [
      {items: [], groups: [{source: "notifications", count: 0}]},
      {items: [revised], groups: [{source: "notifications", count: 2, more: true}]},
      {items: [], groups: [], missing: ["ledger"]},
      {items: [old], groups: [{source: "notifications", count: 1, problem: "interrupted"}]},
    ]) {
      let allReads = 0;
      sandbox.api = async (_, params) => {
        if (params.group !== "all") return scoped;
        if (++allReads === 1) return {items: [old, task], groups: [
          {source: "notifications", count: 2, more: true}, {source: "tasks", count: 1}]};
        return {items: [task], groups: [{source: "tasks", count: 1}, {source: "notifications", count: 0}]};
      };
      await submit();
      assert.match(content(output), /取り下げ前の抜粋/);
      await output.querySelector(".search-more").onclick();
      await resetGroup();
      assert.equal(allReads, 2);
      assert.doesNotMatch(content(output), /取り下げ前の抜粋/);
      assert.match(content(output), /受け取りの確認/);
    }
    // A failed refresh must not bring back old matches through a filter.
    sandbox.api = async () => {throw new Error("合成の失敗");};
    await submit();
    assert.equal(watching.size, 0);
    assert.ok(output.querySelector(".read-problem"));
    await choose("tasks");
    assert.ok(output.querySelector(".read-problem"));
    sandbox.api = cachedApi;
    await choose("all");
    assert.equal(output.scrollTop, 0);
    const oldActorResult = output.querySelector(".search-hit");
    let finish, started = 0;
    sandbox.api = () => new Promise(resolve => {++started; finish = resolve;});
    const stale = submit();
    assert.equal(output.getAttribute("aria-busy"), "true");
    submit();
    assert.equal(started, 1);
    run("hc.actor = 10");
    box.checkScope();
    finish(broad); await stale;
    assert.equal(input.value, "");
    assert.ok(reset.hidden);
    assert.equal(output.querySelectorAll(".search-hit").length, 0);
    await oldActorResult.onclick();
    assert.equal(opened.length, 1);
    // Only the patient changes. A missing chat row would invalidate both replies before we could test scope.
    // Highlighting replaces the children but leaves the original parent text in this DOM.
    const leafText = (node, visibleOnly) => {
      if (node.children.length) return node.children.map(child => leafText(child, visibleOnly)).join("");
      if (visibleOnly) {
        for (let here = node; here; here = here.parentNode) if (here.hidden) return "";
      }
      return node.textContent;
    };
    for (const patient_id of [3, 4]) {
      const target = {...task, title: "別の範囲", patient_id}, scopedReads = [];
      const expectedTitle = target.title;
      assert.match(expectedTitle, /\S/);
      sandbox.api = async (kind, options) => {
        scopedReads.push([kind, options.group, options.q, options.scope, options.actor]);
        return {...broad, items: [target, chat]};
      };
      input.value = "範囲"; await submit();
      assert.deepEqual(scopedReads, [["search-all", "all", "範囲", "home", 10]]);
      const hits = [...output.querySelectorAll(".search-hit")], problem = output.querySelector(".read-problem");
      if (patient_id === 3) {
        assert.ok(!problem);
        const titles = hits.filter(hit => leafText(hit, true).includes(expectedTitle));
        const excerpts = hits.filter(hit => leafText(hit, true).includes(expectedExcerpt));
        assert.ok(titles.some(taskHit => excerpts.some(chatHit =>
          !taskHit.contains(chatHit) && !chatHit.contains(taskHit))),
          "the in-scope task and chat each have a result row");
      } else {
        assert.ok(problem);
        assert.match(content(problem), /検索結果を確認できませんでした/);
        assert.equal(hits.length, 0);
        assert.doesNotMatch(content(output).replaceAll("\n", ""), /別の範囲/);
        assert.doesNotMatch(leafText(output, false), /別の範囲/);
      }
    }
    for (const data of [
      {items: [], groups: []},
      {...broad, items: [task]},
      {items: [], groups: [{source: "tasks", count: 1}]},
      {items: [{source: "screens", title: "サーバーが作った画面"}], groups: [{source: "screens", count: 1}]},
      {items: [{source: "files", title: "使えない機能"}], groups: [{source: "files", count: 1}]},
      {items: [], groups: [{source: "chat", count: 0, problem: "unexpected"}]},
    ]) {
      sandbox.api = async () => data;
      await submit();
      assert.ok(output.querySelector(".read-problem"), JSON.stringify(data));
      assert.equal(output.querySelectorAll(".search-hit").length, 0);
    }
    sandbox.api = async () => ({items: [], groups: [], missing: ["snapshot", "ledger"]});
    await submit();
    assert.match(content(output), /対象の記録を検索できませんでした/);
    assert.doesNotMatch(content(output), /一致する記録|別の表記/);
    const fileReads = [];
    sandbox.api = async (_kind, params) => {
      fileReads.push(params.group);
      return {items: [], groups: [{source: "attachments", count: 0, more: false}],
        coverage: {range_complete: false, rooms_incomplete: 1, ocr_skipped: "disabled", body_unavailable: 2}};
    };
    await submit();
    await choose("attachments");
    assert.match(content(output), /取得が完了していない部屋1件/);
    assert.doesNotMatch(content(output), /一致する記録はありません|添付OCR|本文を取得できていない/);
    assert.deepEqual(fileReads, ["all"]);
    await resetGroup();
    const attempts = [];
    sandbox.api = async (_kind, params) => {
      attempts.push([params.q, params.group, params.order]);
      return params.group === "all" ? {items: [], groups: [
        {source: "chat", count: 0}, {source: "tasks", count: 0, problem: "interrupted"},
        {source: "files", count: 0, problem: "interrupted"},
        {source: "attachments", count: 0, problem: "incomplete"}]} :
        {items: [task], groups: [{source: "tasks", count: 1}]};
    };
    await submit();
    assert.doesNotMatch(content(output), /別の表記|一致する記録がありません/);
    assert.match(content(output), /時間内に検索を完了できませんでした[\s\S]*添付ファイルは未取得/);
    const retry = output.querySelector(".search-retry-kind");
    assert.equal(output.querySelectorAll(".search-retry-kind").length, 1);
    assert.equal(retry.getAttribute("aria-label"), "タスクだけを検索し直す");
    assert.ok(output.querySelector(".search-coverage").open);
    await retry.onclick();
    assert.deepEqual(attempts, [["範囲", "all", "relevance"], ["範囲", "tasks", "relevance"]]);
    assert.equal(output.querySelectorAll(".search-hit").length, 1);
    await resetGroup();
    assert.equal(document.activeElement, output.querySelector(".search-retry-kind"));
    assert.ok(output.querySelector(".search-coverage").open);
    await retry.onclick();  // Superseded rows cannot launch a new request.
    assert.equal(attempts.length, 2);
    let finishRetry;
    sandbox.api = () => new Promise(resolve => {finishRetry = resolve;});
    const loading = document.activeElement.onclick();
    await resetGroup();
    finishRetry({items: [task], groups: [{source: "tasks", count: 1}]});
    await loading;
    assert.ok(output.querySelector(".search-coverage").open);
    assert.equal(output.querySelectorAll(".search-hit").length, 0);
    sandbox.api = async () => {throw new Error("合成の失敗");};
    await output.querySelector(".search-retry-kind").onclick();
    assert.ok(output.querySelector(".read-problem"));
    sandbox.api = async () => broad;
    await resetGroup();
    assert.equal(output.querySelectorAll(".search-hit").length, 2); // Fresh broad read, not the old timeout.
    input.value = "編集中"; input.oninput(); input.value = ""; input.oninput();
    assert.ok(output.querySelector(".search-guide"));
    await choose("screens");
    assert.ok(filters[1].disabled);
    await resetGroup();
    assert.ok(reset.hidden);
    assert.equal(filters[1].disabled, false);
    assert.equal(document.activeElement, input);
    input.value = "再検索";
    sandbox.api = async () => broad;
    await submit();
    assert.equal(output.querySelector(".search-types").getAttribute("aria-expanded"), "false");
    tool.reset();
    assert.equal(watching.size, 0);
    assert.equal(input.value, "");
    assert.doesNotMatch(content(output), /合成連絡|受け取り/);
    const go = row => run("searchHitAction")(row)();
    await go({source: "visits", visit_id: 17, patient_id: 3, date: "2026-12-13"});
    assert.deepEqual(JSON.parse(JSON.stringify(opened.at(-1))),
      ["patients", {patient: 3, tab: "visits", section: {visit: 17, date: "2026-12-13"}}]);
    if (pharmacyLoaded) {
      await go({source: "work", patient_id: 3, visit_id: 17, work_item_id: 48, date: "2026-12-13"});
      const work = opened.at(-1)[1];
      assert.deepEqual([work.patient, work.tab, work.section.visit, work.section.date, work.section.searchWork.id],
        [3, "visits", 17, "2026-12-13", 48]);
      await go({source: "prescriptions", patient_id: 3});
      assert.deepEqual(opened.at(-1), ["patients", {patient: 3, tab: "edit", section: "prescriptions"}]);
    }
    await go({source: "notifications", task_id: 30});
    assert.deepEqual(opened.at(-1), ["collab", {section: "tasks", id: 30}]);
    await go({source: "staff", staff_id: 9});
    assert.deepEqual(opened.at(-1), ["office", {section: "staff", staff: 9, organization: undefined}]);
    await go({source: "organizations", organization_id: 5});
    assert.deepEqual(opened.at(-1), ["office", {section: "staff", staff: undefined, organization: 5}]);
    await go({source: "facilities", facility_id: 10});
    assert.deepEqual(opened.at(-1), ["facilities", {facility: 10}]);
    // Identical unit and contact names can open different directories. An ID is context, not a match.
    const renderHit = run("searchHitRow");
    for (const [source, field, label] of [["facilities", "facility_id", "施設ID"], ["organizations", "organization_id", "事業所ID"]]) {
      const item = {source, title: "合成　4階受付"};
      for (const id of [4, 5]) {
        const row = renderHit({...item, [field]: id}, ["4"], () => {});
        assert.equal(row.querySelector(".hit-who")?.textContent, `${label} ${id}`);
        assert.equal(row.querySelector(".hit-title").querySelector("mark").textContent, "4");
        assert.equal(row.querySelectorAll("mark").length, 1);
      }
      const entry = renderHit({source, [field]: 4, title: "合成窓口", excerpt: "受付は4階"}, ["4"], () => {});
      const line = entry.querySelector(".hit-excerpt");
      assert.equal(line.querySelector(".hit-who")?.textContent.trim(), `${label} 4`);
      assert.equal(line.querySelector("mark").textContent, "4");
      assert.equal(entry.querySelectorAll("mark").length, 1);
      assert.doesNotMatch(content(renderHit(item, ["4"], () => {})), /施設ID|事業所ID/);
    }
    assert.doesNotMatch(content(renderHit({source: "staff", staff_id: 8, facility_id: 4, organization_id: 5}, [], () => {})), /施設ID|事業所ID/);
    const keyOf = run("searchHitKey");
    const day = {source: "events", date: "2026-12-19", event_id: 10, event_created_at: 15};
    await go(day);
    const [screen, destination] = opened.at(-1);
    assert.deepEqual([screen, destination.date, destination.searchTarget.id, destination.searchTarget.created],
      ["visits", day.date, 10, 15]);
    assert.notEqual(keyOf(day), keyOf({...day, event_created_at: 16}));
    assert.equal(keyOf({...day, event_created_at: null}), null);
    if (pharmacyLoaded) {
      const drug = {source: "adopted", adopted_id: 10};
      await go(drug);
      assert.equal(opened.at(-1)[0], "pharmacy.adopted");
      assert.equal(opened.at(-1)[1].searchTarget.id, drug.adopted_id);
      assert.notEqual(keyOf(drug), keyOf({...drug, adopted_id: 11}));
      assert.equal(run("searchHitState")({...drug, status: "recorded"}), "採用時の薬名");
      assert.equal(run("searchHitState")({...drug, status: "unlisted"}), "現在の辞書にない薬");
      assert.equal(run("searchHitState")({...drug, status: "current"}), undefined);
    }
    // A fresh read, not the earlier excerpt or its row position, drives the return.
    run("installCareSearch()");
    const top = document.getElementById("open-search-all");
    const reply = {...task, kind: "comment", comment_id: 42, excerpt: "合成の初回コメント"};
    const record = (...items) => ({items, groups: [{source: "tasks", count: items.length}]});
    sandbox.api = async () => record(reply, task);
    input.value = "受け取り"; filters[1].value = "latest";
    await choose("tasks");
    await output.querySelector(".search-hit").onclick();
    assert.equal(top.dataset.resume, "1");
    assert.doesNotMatch(top.title, /受け取り|合成/);
    const previousSearch = top.takeSearch();
    assert.equal(top.takeSearch(), null);
    tool.reset();
    const conditions = [];
    sandbox.api = async (_kind, params) => {
      conditions.push([params.q, params.group, params.order]);
      return record(task, {...reply, comment_id: 44}, {...reply, excerpt: "再取得後の内容"});
    };
    await tool.resume(previousSearch);
    assert.equal(reset.hidden, false);
    assert.deepEqual(conditions, [["受け取り", "tasks", "latest"]]);
    assert.equal(document.activeElement, output.querySelectorAll(".search-hit")[2]);
    assert.match(content(document.activeElement), /前回開いた結果[\s\S]*再取得後の内容/);
    const hit = document.activeElement, originalQuery = document.querySelector;
    try {
      const shortcut = overrides => {
        hit.focus();
        const event = {key: "k", target: hit, preventDefault() {this.defaultPrevented = true;}, ...overrides};
        for (const handler of listeners.keydown) handler(event);
        return Boolean(event.defaultPrevented);
      };
      const dialog = new Element("dialog");
      document.querySelector = () => dialog;
      assert.equal(shortcut({ctrlKey: true}), false); // A different dialog has priority.
      dialog.append(box);
      assert.equal(shortcut({metaKey: true, keyCode: 229}), false);
      assert.equal(shortcut({ctrlKey: true, isComposing: true}), false);
      for (const modifiers of [{ctrlKey: true}, {metaKey: true}]) {
        assert.ok(shortcut(modifiers));
        assert.equal(document.activeElement, input);
        assert.equal(input.value, "受け取り");
      }
      assert.equal(conditions.length, 1);
    } finally {document.querySelector = originalQuery;}
    sandbox.api = async () => record(task, {...reply, comment_id: 44});
    await tool.resume(previousSearch);
    assert.doesNotMatch(content(output), /前回開いた結果/);
    await output.querySelector(".search-hit").onclick();
    run("hc.actor = 11; checkCareSearchScope(); hc.actor = 10");
    assert.equal(top.takeSearch(), null);
    top.rememberSearch("合成", "all", "relevance", null);
    run("hc.scopeResolved = {patients:[3],projects:[101]}");
    assert.equal(top.takeSearch(), null);
    top.rememberSearch("合成", "all", "relevance", null);
    timers.at(-1)();
    assert.equal(top.takeSearch(), null);
    const savedGen = run("state.generation");
    const savedWriteLevel = run("hc.meta?.write_level");
    const savedReadOnly = run("hc.readOnly");
    const savedStaffAdmin = run("hc.staffAdmin");
    try {
      // A pending snapshot adopted when opening a search hit must not discard top-bar re-search
      // conditions as long as operator, scope, permissions, and available groups stay identical.
      run('hc.scopeResolved = {patients:[3],projects:[101]}; state.generation = "gen-a"');
      tool.reset();
      run('pendingSnapshot({generation_id: "gen-b", generated_at: "2026-12-31T10:01:00+09:00"})');
      const prevSetScreen = sandbox.setScreen;
      const reopenedCalls = [];
      try {
        sandbox.api = async (_kind, params) => {
          reopenedCalls.push([run("state.generation"), params.q, params.group, params.order]);
          return record({...reply, excerpt: `新版抜粋:${run("state.generation")}`}, task);
        };
        sandbox.setScreen = () => {run("usePendingSnapshot()");};
        input.value = "受け取り"; filters[1].value = "latest";
        await choose("tasks");
        assert.equal(run("state.generation"), "gen-a");
        await output.querySelector(".search-hit").onclick();
        assert.equal(run("state.generation"), "gen-b", "navigation adopts the pending snapshot generation");
        assert.equal(top.dataset.resume, "1");
        const resumed = top.takeSearch();
        assert.ok(resumed, "top search conditions survive a pure snapshot generation update");
        assert.deepEqual([resumed.q, resumed.group, resumed.order], ["受け取り", "tasks", "latest"]);
        tool.reset();
        await tool.resume(resumed);
        assert.deepEqual(reopenedCalls.at(-1), ["gen-b", "受け取り", "tasks", "latest"]);
        assert.match(content(output), /前回開いた結果[\s\S]*新版抜粋:gen-b/);
        assert.doesNotMatch(content(output), /新版抜粋:gen-a/);
      } finally {sandbox.setScreen = prevSetScreen; run("pendingSnapshot(null)");}

      // If permissions, operator, or scope also change alongside a generation update, forget immediately.
      for (const mutate of [
        () => run('state.generation = "gen-c"; hc.actor = 11'),
        () => run('state.generation = "gen-c"; hc.scopeResolved = {patients:[9],projects:[909]}'),
        () => run('state.generation = "gen-c"; hc.readOnly = true'),
        () => run('state.generation = "gen-c"; hc.staffAdmin = true'),
        () => run('state.generation = "gen-c"; hc.meta = {...hc.meta, write_level: "read_only"}'),
      ]) {
        run('state.generation = "gen-b"; hc.actor = 10; hc.scopeResolved = null; hc.readOnly = false; hc.staffAdmin = false');
        run(`hc.meta = {...hc.meta, write_level: ${JSON.stringify(savedWriteLevel)}}`);
        top.rememberSearch("合成", "all", "relevance", null);
        mutate();
        assert.equal(top.takeSearch(), null, "operator, scope, or permission change must still forget remembered top search");
      }
    } finally {
      run("state").generation = savedGen;
      run("hc").readOnly = savedReadOnly;
      run("hc").staffAdmin = savedStaffAdmin;
      run(`hc.meta = {...hc.meta, write_level: ${JSON.stringify(savedWriteLevel)}}`);
      run("pendingSnapshot(null)");
    }
    tool.cancel();
  } finally {
    Object.assign(sandbox, previous);
    Object.assign(run("hc"), before);
  }
}

async function checkCareThreadSearch() {
  const run = code => vm.runInContext(code, sandbox);
  const hc = run("hc"), old = {mode: hc.mode, page: hc.page, actor: hc.actor};
  const oldOpen = sandbox.setScreen, oldFocus = document.activeElement;
  const bar = document.getElementById("open-search-all");
  try {
    run("installCareSearch()");
    hc.actor = 8;
    hc.mode = "collab";
    const staffName = () => "合成職員";
    const member = {body: "合成の折り返し予定", author_staff_id: 9, created_at: 1764910800};
    const go = hit => run("searchHitAction")(hit)();
    let loaded;
    sandbox.setScreen = (screen, options) => {
      assert.equal(screen, "collab");
      loaded = options.onOpened;
    };
    for (const task of [false, true]) {
      const hit = task ? {source: "tasks", task_id: 31, kind: "comment", comment_id: 52}
        : {source: "messages", root_id: 31, message_id: 52};
      const card = task ? run("buildTaskCard")({
        title: "確認", task_id: 31, status: "open", priority: "normal", checklist: [],
        comments: [51, 52, 53].map(comment_id => ({...member, comment_id})),
      }, {staffName}) : run("buildMessageCard")({
        ...member, channel: "general", message_id: 31, priority: "normal",
        replies: [51, 52, 53].map(message_id => ({...member, message_id})),
      }, {staffName});
      const el = run("el");
      hc.page = el("div", null, "", el("div", null, "feed-detail", el("div", null, "feed-card", card)));
      const thread = card.querySelector(".collab-thread");
      const entries = thread.querySelectorAll(".collab-reply-item");
      thread.open = false;
      bar.rememberSearch("予定", "all", "relevance", null);
      await go(hit);
      loaded(42);
      assert.equal(thread.open, false);
      hc.actor = 9;
      loaded(31);
      assert.equal(thread.open, false);
      hc.actor = 8;
      await go(hit);
      loaded(31);
      assert.equal(thread.open, true);
      assert.equal(document.activeElement, entries[1]);
      assert.match(content(entries[1]), task ? /検索したコメント/ : /検索した返信/);
      assert.match(content(entries[1]), /検索結果に戻る/);
      assert.doesNotMatch(content(entries[0]), /検索した/);
      entries[1].remove();
      await go(hit);
      loaded(31);
      assert.match(content(document.activeElement), /現在の内容で確認できませんでした/);
      assert.doesNotMatch(content(entries[2]), /検索した/);
    }
  } finally {
    bar.takeSearch?.();
    document.activeElement = oldFocus;
    sandbox.setScreen = oldOpen;
    Object.assign(hc, old);
  }
}

// The occupation's module owns its kinds. Moving the declaration must not change the menu, its order,
// who is offered a kind, or where a result opens.
async function checkModuleSearchKinds() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const own = ["prescriptions", "records", "reports", "plans", "work", "cooperation", "coverage", "adopted"];
  const old = Object.fromEntries(["enabled", "readOnly", "actor", "scope", "meta"].map(key => [key, hc[key]]));
  const open = sandbox.setScreen, opened = [];
  const offered = () => run("careSearchGroups()").filter(source => own.includes(source));
  try {
    Object.assign(hc, {enabled: true, readOnly: false, actor: 8, scope: "all", meta: {...hc.meta, modules: [{name: "pharmacy"}]}});
    const labels = run("Object.entries(careSearchLabels())").filter(([source]) => own.includes(source));
    if (!pharmacyLoaded) {
      assert.deepEqual([labels.length, offered().length], [0, 0]);
      return;
    }
    assert.equal(labels.map(([source, label]) => source + ":" + label).join(), "prescriptions:処方,records:訪問記録," +
      "reports:報告書,plans:指導計画,work:訪問業務,cooperation:連携,coverage:保険,adopted:採用薬");
    const order = run("Object.keys(careSearchLabels())");
    assert.equal(order[order.indexOf("files") + 1], "prescriptions");
    assert.equal(order[order.indexOf("adopted") + 1], "requests");
    assert.equal(offered().join(), own.join());
    hc.scope = "home";
    assert.equal(offered().join(), own.slice(0, -1).join(), "the office's own drug list stays out of a narrowed scope");
    hc.scope = "all"; hc.meta = {...hc.meta, modules: []};
    assert.equal(offered().length, 0, "a module that is switched off offers nothing");
    assert.equal(run("careSearchLabels().prescriptions"), undefined);
    hc.meta.modules = [{name: "pharmacy"}];
    sandbox.setScreen = (screen, options) => {opened.push([screen, options.tab, options.section].join(":"));};
    const field = {prescriptions: "prescription_id", records: "record_id", reports: "report_id", plans: "plan_id",
      coverage: "coverage_id", cooperation: "case_id"};
    for (const [source, name] of Object.entries(field)) {
      const hit = {source, patient_id: 3, [name]: 37};
      await run("searchHitAction")(hit)();
      assert.equal(opened.at(-1), "patients:edit:" + source);
      assert.equal(run("searchHitKey")(hit), JSON.stringify(["module-record", "pharmacy", source, "3:" + name + ":37"]));
    }
    assert.equal(run("searchHitKey")({source: "cooperation", patient_id: 3, case_id: 1, contact_id: 2}), null);
    assert.notEqual(run("searchHitKey")({source: "work", patient_id: 3, work_item_id: 4}),
      run("searchHitKey")({source: "work", patient_id: 3, work_item_id: 5}));
  } finally {
    sandbox.setScreen = open;
    Object.assign(hc, old);
  }
}

async function checkRegisterSearch() {
  if (!pharmacyLoaded) return;
  const run = code => vm.runInContext(code, sandbox);
  const hc = run("hc"), old = {mode: hc.mode, page: hc.page, actor: hc.actor, patient: hc.patient,
    patientIdentity: hc.patientIdentity};
  const open = sandbox.setScreen, focus = document.activeElement;
  const top = document.getElementById("open-search-all");
  const el = run("el"), register = run("registerRecord");
  try {
    run("installCareSearch()");
    Object.assign(hc, {mode: "patients", actor: 8, patient: 3, patientIdentity: {patient_id: 3}});
    const hit = {source: "prescriptions", patient_id: 3, prescription_id: 37};
    const select = () => run("searchHitAction")(hit)();
    const row = item => register(el("details", null, "demo", el("summary", "同じ処方元")), item, "prescription_id", "pharmacy");
    const page = (data, ready = undefined, read = undefined) => {
      const list = el("div");
      const more = run("historyPages")(list, {items: data, more: Boolean(read)}, row, read,
        "以前の処方を表示", () => true, null, "prescription_id");
      const section = run("registerCard")("処方", [list, more], ready);
      section.dataset.registerSection = "prescriptions";
      hc.page = el("div", null, "", section);
      sandbox.setScreen = (screen, options) => {
        assert.deepEqual([screen, options.patient, options.tab, options.section], ["patients", 3, "edit", "prescriptions"]);
        section.querySelector("h3").focus();
        return options.onShown("edit");
      };
      return {list, more, section};
    };
    const other = {...hit, patient_id: 4}, prior = {...hit, prescription_id: 38};
    top.rememberSearch("合成", "all", "relevance", null);
    const direct = page([other, prior, hit]);
    await select();
    assert.equal(document.activeElement, direct.list.children[2].firstElementChild);
    assert.deepEqual(direct.list.children.map(node => !!node.open), [false, false, true]);
    assert.match(content(direct.section), /検索結果に戻る/);
    const key = run("searchHitKey");
    assert.notEqual(key({...hit, source: "cooperation", incident_id: 37}),
      key({...hit, source: "cooperation", contact_id: 37}));
    for (const data of [[other], [hit, hit], [prior]]) {
      const {section} = page(data);
      await select();
      assert.equal(section.querySelectorAll("details[open]").length, 0);
      assert.match(content(section), /特定できませんでした/);
    }
    for (const change of ["actor", "patient", "focus", "abort"]) {
      let finish;
      const {section} = page([hit], new Promise(done => {finish = done;}));
      const heading = section.querySelector("h3");
      const signal = heading.registerFocus = {aborted: false};
      const pending = select();
      if (change === "actor") hc.actor++;
      if (change === "patient") hc.patientIdentity = {patient_id: 5};
      if (change === "focus") top.focus();
      if (change === "abort") signal.aborted = true;
      finish();
      await pending;
      assert.equal(section.querySelectorAll("details[open]").length, 0);
      hc.actor = 8; hc.patientIdentity = {patient_id: 3};
    }
    const reads = [];
    const {list, more} = page([prior], null, async (offset, id) => {
      reads.push([offset, id]);
      return {items: id ? [hit] : [hit, {...hit, prescription_id: 36}], more: false};
    });
    await select();
    assert.equal(list.firstElementChild.open, true);
    assert.match(content(list), /検索した処方（履歴）/);
    await more.querySelector(".load-more").onclick();
    assert.deepEqual(reads, [[0, 37], [1, undefined]]);
    assert.equal(list.children.length, 3);
    assert.equal(list.querySelectorAll('[data-register-record="3:prescription_id:37"]').length, 1);
    const wrong = page([prior], null, async () => ({items: [other], more: false}));
    await select();
    assert.equal(wrong.list.children.length, 1);
    assert.match(content(wrong.section), /特定できませんでした/);
  } finally {
    top.takeSearch?.();
    document.activeElement = focus;
    sandbox.setScreen = open;
    Object.assign(hc, old);
  }
}

async function checkPatientScope() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const select = byId("hc-scope"), outside = byId("scope-outside");
  select.replaceChildren(new Option("全体", "all"), new Option("担当", "mine"), new Option("個人宅", "home"));
  run('hc.enabled = true; hc.scope = "all"; hc.scopeResolved = null; hc.patient = 2; state.lastProject = 12; hc.actor = 8');
  let release;
  const badgeReads = [];
  sandbox.api = async (kind, {scope, badge, actor}) => {
    if (kind === "hc/scope") {
      if (scope === "home") return new Promise(resolve => {release = resolve;});
      return {scope: "mine", projects: [11], patients: [1]};
    }
    if (kind === "followups") {
      badgeReads.push([scope, badge, actor]);
      return {computed: true, counts: {}, outside: {urgent: 0, incomplete: 1}};
    }
  };
  const late = run('applyScope("home")');
  assert.equal(await run('applyScope("mine")'), true);
  release({scope: "home", projects: [12], patients: [2]});
  assert.equal(await late, false);
  assert.equal(byId("scope-name").textContent, "担当");
  const account = byId("hc-account"), compactScope = byId("hc-account-scope");
  const oldFocus = document.activeElement;
  run('hc.mode = "patients"; installAccountMenu()');
  const guide = byId("hc-bar-help");
  assert.equal(guide.hidden, true);
  select.focus();
  chatBreakpoint.change(true);
  assert.equal(guide.hidden, false);
  const helpTrigger = guide.querySelector(".help-trigger"), note = guide.querySelector(".help-bubble");
  assert.equal(helpTrigger.getAttribute("aria-label"), "画面上部のアイコンの説明");
  assert.match(content(note), /全体検索[\s\S]*操作者と設定/);
  const accountHelp = note.children.find(row => content(row).includes("操作者と設定"));
  assert.equal(accountHelp.querySelector("use").getAttribute("href"), "#i-chevron", "the phone shows a chevron beside the name");
  assert.equal(account.contains(select), true);
  assert.equal(account.open, true);
  assert.equal(document.activeElement, select);
  assert.equal(compactScope.hidden, false);
  assert.equal(compactScope.textContent, "範囲 担当", "a late read must not relabel the phone bar");
  assert.equal(account.querySelector("summary").getAttribute("aria-describedby"), "hc-account-scope");
  select.replaceChildren(new Option("全体", "all"), new Option("施設: さくらホーム", "facility:1"), new Option("ユニット: さくらホーム 東棟", "unit:2"));
  run('syncScopeName("facility:1")');
  assert.equal(byId("scope-name").textContent, "さくらホーム", "the compact label spends its width on the facility name");
  assert.equal(byId("hc-scope").title, "患者の範囲: 施設: さくらホーム");
  run('syncScopeName("unit:2")');
  assert.equal(byId("scope-name").textContent, "さくらホーム 東棟");
  assert.equal(compactScope.textContent, "範囲 さくらホーム 東棟");
  const bell = byId("notif-bell"), hidden = bell.hidden;
  for (const unavailable of [true, false]) {
    bell.hidden = unavailable;
    guide.firstElementChild.listeners.toggle();
    assert.equal(note.children.find(row => content(row).includes("未読")).hidden, unavailable);
  }
  bell.hidden = hidden;
  note.clientHeight = 120;
  note.scrollHeight = 250;
  let stopped = 0;
  const tab = {key: "Tab", preventDefault() {stopped++;}};
  helpTrigger.listeners.keydown(tab);
  assert.equal(document.activeElement, note, "a long explanation can be scrolled after a tap");
  helpTrigger.listeners.keydown({...tab, shiftKey: true});
  note.scrollHeight = 120;
  helpTrigger.listeners.keydown(tab);
  assert.equal(stopped, 1, "a short note and backward navigation keep the native tab order");
  select.focus();
  chatBreakpoint.change(false);
  assert.equal(guide.hidden, true);
  assert.equal(account.contains(select), false);
  assert.equal(byId("hc-scope-bar").parentNode, byId("hc-tools"));
  assert.equal(document.activeElement, select);
  assert.equal(compactScope.hidden, true);
  assert.equal(account.querySelector("summary").getAttribute("aria-describedby"), null);
  document.activeElement = oldFocus;
  select.replaceChildren(new Option("全体", "all"), new Option("担当", "mine"), new Option("個人宅", "home"));
  run('syncScopeName("mine")');
  await run("refreshNavBadges()");
  assert.deepEqual(badgeReads, [["mine", "counts", 8]], "outside totals share the scoped navigation read");
  assert.match(outside.textContent, /未確定（MCSの投稿に未取得がある部屋 1件）/);
  let staleCount;
  sandbox.api = async kind => kind === "followups"
    ? new Promise(resolve => {staleCount = resolve;}) : {days: []};
  const superseded = run("refreshNavBadges()");
  assert.equal(run('hc.patient == null && state.lastProject == null'), true);
  assert.equal(run('scopeParams().scope'), "mine");
  assert.equal(run('scopeParams().actor'), 8);
  sandbox.api = async () => {throw new Error("synthetic");};
  select.value = "home";
  assert.equal(await run('applyScope("home")'), false);
  assert.equal(select.value, "mine");
  staleCount({computed: true, counts: {}, outside: {urgent: 12, incomplete: 0}});
  await superseded;
  assert.match(outside.textContent, /切り替えられません/);
  run("showOutsideUrgent({computed:true, outside:{urgent:2110, incomplete:3}})");
  assert.match(outside.textContent, /緊急 2110件（MCSの投稿に未取得がある部屋 3件）/);
  run("showOutsideUrgent({computed:true, outside:{urgent:0, incomplete:0}})");
  assert.equal(outside.dataset.quiet, "1");
  run("showOutsideUrgent({computed:true, outside:{urgent:0}})");
  assert.match(outside.textContent, /数えられません/);
  assert.equal(outside.dataset.quiet, undefined);
  run("showOutsideUrgent({computed:false})");
  assert.match(outside.textContent, /集計されていません/);
  const visit = patient => ({visit_id: patient, patient_id: patient, patient_name: "合成患者" + patient, round_id: 12, staff_id: 8, status: "planned"});
  const visits = [visit(1), visit(2)];
  // The server already dropped patient 2 and marked the round, which holds a visit outside the scope, as split.
  const board = run("dayBoard")("2026-06-16", {items: [visits[0]]},
    {items: [{round_id: 12, visits: [visits[0]], partial: true, split: true, visits_digest: null}]});
  assert.match(content(board), /一部の患者だけ/);
  assert.match(content(board), /合成患者1/);
  assert.equal(board.querySelector(".round-card"), null);
  assert.equal(board.querySelectorAll(".visit-card").length, 1);
  assert.equal(board.querySelectorAll(".visit-move-toggle").length, 0);
  const notices = new Element("div");
  sandbox.api = async () => ({items: visits, acked_items: [visits[1]]});
  run("loadNotices")(notices); await tick();
  assert.match(content(notices), /台帳のお知らせ 1件/);
  assert.doesNotMatch(content(notices), /確認済みのお知らせ|合成患者2/);
  // A team edit changes the membership of "mine" even when a shared room remains.
  const original = {setScreen: sandbox.setScreen, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const previous = run("({page: hc.page, user: hc.user, roles: hc.meta.roles, staff: hc.staff})");
  const screen = new Element("section"), changes = [];
  const member = {role: "role", staff_id: 8, assignment_id: 101, staff_name: "合成職員"};
  const selected = {patient_id: 1, name: "合成患者1"};
  let assignments, reads = 0;
  const leaveTeam = async () => {
    run("careTeam")(screen, {patient: selected, team: [member]}, async () => {reads++;});
    await button(screen, "担当を外す").onclick();
  };
  try {
    run('hc.user = {staff_id: 8}; hc.meta.roles = {role: {label: "主担当", requires: [], single: true}}; hc.staff = []; hc.patient = 1; state.lastProject = 11');
    run("hc").page = screen;
    sandbox.setScreen = async (mode, options) => {changes.push([mode, options.patient]);};
    sandbox.reviewAction = async () => true;
    sandbox.hcPost = async (op, body) => {
      assert.equal(op, "team.end");
      assert.equal(body.assignment, 101);
      return {ok: true};
    };
    sandbox.api = async (kind, params) => {
      assert.equal(kind, "hc/scope");
      assert.equal(params.actor, 8);
      return assignments;
    };
    assignments = {scope: "mine", projects: [11], patients: [1]};
    const signature = run("chatScopeSig()");
    await leaveTeam();
    assert.equal(reads, 1, "another role keeps the selected patient and refreshes the team");
    assert.equal(run("hc.patient"), 1);
    assert.equal(run("chatScopeSig()"), signature);
    run('chatCheckEpoch(); chatSavedPosts.set("fixture", {project_id: 11})');
    assignments = {scope: "mine", projects: [11], patients: [2]};
    await leaveTeam();
    assert.equal(run("hc.patient"), null);
    assert.equal(run("state.lastProject"), 11, "a second assigned patient still uses this shared room");
    assert.deepEqual(changes, [["patients", undefined]]);
    assert.equal(run("chatSavedPosts.size"), 0);
    assert.notEqual(run("chatScopeSig()"), signature);
    // The server reads the day again for the changed scope: only patient 2 is left, and the round stays split.
    const fresh = run("dayBoard")("2026-06-16", {items: [visits[1]]},
      {items: [{round_id: 12, visits: [visits[1]], partial: true, split: true, visits_digest: null}]});
    assert.doesNotMatch(content(fresh), /合成患者1/);
    assert.match(content(fresh), /合成患者2/);
    run("hc.patient = 2");
    let lateScope;
    assignments = new Promise(done => {lateScope = done;});
    const pendingScope = run("refreshAssignments()");
    assignments = null;
    await run("refreshAssignments()");
    lateScope({scope: "mine", patients: [2], projects: [11]});
    await pendingScope;
    assert.equal(run("scopeAllowsPatient(2) || scopeAllowsProject(11)"), false);
    assert.equal(run("hc.patient"), null);
    assert.equal(run("state.lastProject"), null);
    assert.match(outside.textContent, /担当範囲を確認できません/);
    assert.equal(changes.length, 2, "a late lookup cannot reopen the previous scope");
    assignments = new Promise(done => {lateScope = done;});
    const changingStaff = run("refreshAssignments()");
    run("hc.actor = 9");
    lateScope({scope: "mine", patients: [1], projects: [11]});
    await changingStaff;
    assert.equal(run("scopeAllowsPatient(1)"), false, "another operator's result is ignored");
    run("hc.actor = 8");
    const draft = new Element("textarea");
    draft.value = "合成の入力中の記録";
    screen.append(draft);
    run("trackEditor")(draft, true, "記録");
    const reload = sandbox.loadHcPatients;
    try {
      sandbox.loadHcPatients = async () => {reads++;};
      assignments = {scope: "mine", projects: [11], patients: [1]};
      await run("refreshAssignments()");
      assert.equal(reads, 2, "with another draft present the list still updates");
      assert.equal(changes.length, 2);
      assert.ok(screen.querySelector(".draft-refresh"));
      assert.equal(draft.value, "合成の入力中の記録");
    } finally {
      run("trackEditor")(draft, false);
      sandbox.loadHcPatients = reload;
    }
    // The last assignment can be saved even when the response is lost after navigation.
    screen.replaceChildren();
    run("hc.patient = 1; state.lastProject = 11");
    assignments = {scope: "mine", projects: [], patients: []};
    sandbox.hcPost = async () => {
      screen.querySelector(".record-operations").isConnected = false;
      throw Object.assign(new Error("応答なし"), {code: "outcome_unknown"});
    };
    await leaveTeam();
    assert.equal(run("scopeAllowsPatient(1)"), false, "loss after navigation rechecks the assignment");
    assert.equal(run("hc.patient"), null);
    assert.equal(run("state.lastProject"), null);
    assert.equal(changes.length, 3);
  } finally {
    Object.assign(sandbox, original);
    const state = run("hc");
    state.user = previous.user; state.page = previous.page; state.meta.roles = previous.roles; state.staff = previous.staff;
  }
  await run('applyScope("all")');
  run('hc.actor = null; hc.enabled = false');
}

// The 今日 screen and the nav bar share one follow-ups read: the bar's count comes from the list's counts.
async function checkTodayCountFromList() {
  const run = code => vm.runInContext(code, sandbox), previousApi = sandbox.api, asked = [];
  const previous = run("JSON.stringify({mode: hc.mode, navLoaded: hc.navLoaded, navCounts: hc.navCounts})");
  run('hc.enabled = false; hc.todayKind = "task"; hc.mode = "today"; hc.navLoaded = false; hc.navCounts = {today: null, visits: null}');
  sandbox.api = async kind => {
    asked.push(kind);
    if (kind === "followups") return {items: [], next_cursor: null, not_counted: [], counts: {signal: 2, task: 1}};
    return {items: []};
  };
  try {
    run("renderScreenNav()");
    await run("showToday()");
    await tick();
    assert.deepEqual(asked.filter(kind => kind === "followups"), ["followups"], "the bar does not read the follow-ups a second time");
    const today = document.getElementById("hc-modes").children.find(node => node.screenKey === "today");
    assert.match(content(today), /確認項目 3件/, "the count is the scope's total, whatever the list's kind filter");
  } finally {
    sandbox.api = previousApi;
    run(`hc.todayKind = ""; ({mode: hc.mode, navLoaded: hc.navLoaded, navCounts: hc.navCounts} = ${previous})`);
  }
}
async function checkTodayScreen() {
  const run = code => vm.runInContext(code, sandbox), byId = id => document.getElementById(id);
  const asked = [];
  run('hc.enabled = false; hc.todayKind = ""; hc.resident = false; hc.user = null');
  const item = {item_id: "a".repeat(32), kind: "task", project_id: 1, message_id: 100, patient_name: "合成 花子", reason: "依頼の期限が近いか過ぎています", first_seen_at: 1793491200, last_seen_at: 1793491200, opened_at: 1793491200};
  sandbox.api = async (kind, params) => {
    asked.push([kind, params.cursor || null]);
    if (!params.cursor) return {items: [item], next_cursor: "next", not_counted: [{project_id: 2, patient_name: "合成 太郎", fetch_state: "incomplete", fetch_reason_label: "合成の理由", history_floor: -1, last_complete_fetch: null}]};
    return {items: [{...item, item_id: "b".repeat(32), patient_name: "合成 次郎"}], next_cursor: null, not_counted: []};
  };
  await run("showToday()");
  const page = byId("panel-view");
  const todayText = content(page.querySelector(".work-item-line"));
  assert.ok(todayText.includes("合成 花子") && todayText.indexOf("合成 花子") < todayText.indexOf("依頼")
    && todayText.indexOf("依頼") < todayText.indexOf("場所:")
    && todayText.indexOf("場所:") < todayText.indexOf("理由:")
    && todayText.indexOf("理由:") < todayText.indexOf("経過:")
    && todayText.indexOf("経過:") < todayText.indexOf("状態:")
    && todayText.indexOf("状態:") < todayText.indexOf("詳細"), "work item fields keep their shared order");
  // Patients whose fetch is incomplete are listed apart with the patient list's fetch label, never as zero.
  const uncountedRooms = page.querySelector(".today-uncounted").querySelector("details");
  uncountedRooms.open = true; uncountedRooms.ontoggle();
  assert.match(content(page), /MCSの投稿に未取得がある部屋 1件[\s\S]*確認項目の集計に含まれていない[\s\S]*合成 太郎[\s\S]*一部未取得（合成の理由）/);
  assert.equal(page.querySelector(".help-trigger").getAttribute("aria-label"), "MCSの確認項目の説明");
  const more = page.querySelectorAll("button").find(node => node.textContent === "さらに表示");
  const extra = more.onclick();
  assert.equal(more.getAttribute("aria-busy"), "true");
  assert.equal(more.textContent, "読み込み中…");
  await more.onclick();
  const reading = byId("followup-filter");
  const todayOptions = page.querySelector(".today-toolbar").querySelector(".board-options");
  assert.equal(Boolean(todayOptions.open), false);
  todayOptions.open = true;
  reading.focus();
  await extra;
  assert.equal(document.activeElement, reading, "do not take focus back from the filter while appending work items");
  assert.deepEqual(asked, [["followups", null], ["followups", "next"]]);
  assert.match(content(page), /合成 次郎/);
  assert.equal((content(page).match(/MCSの投稿に未取得がある部屋/g) || []).length, 1, "a later page keeps the first page's uncounted list");
  reading.value = "urgent";
  reading.onchange();
  await tick();
  assert.equal(document.activeElement, byId("followup-filter"));
  assert.equal(byId("followup-filter").value, "urgent");
  const selectedTools = byId("panel-view").querySelector(".today-toolbar").querySelector(".board-options");
  assert.equal(selectedTools.open, true);
  assert.equal(selectedTools.querySelector(".board-tools-state").hidden, false);
  const quick = () => byId("panel-view").querySelector(".today-quick");
  const showKinds = [];
  sandbox.api = async (kind, params) => {
    if (kind !== "followups") return {items: []};
    showKinds.push(params.kinds || "");
    const urgent = {...item, kind: "urgent", item_id: "e".repeat(32), age_s: 50};
    return {items: params.kinds ? [urgent] : [urgent, item], counts: {urgent: 1, task: 1}, next_cursor: null};
  };
  assert.match(quick().textContent, /緊急の絞り込みを解除/);
  await quick().onclick();
  assert.equal(quick().getAttribute("aria-label"), "緊急 1件に絞り込む");
  assert.equal(byId("panel-view").querySelectorAll(".work-item-head").length, 2);
  await quick().onclick();
  assert.equal(document.activeElement, byId("panel-view").querySelector(".today-toolbar").querySelector("h3"));
  assert.equal(byId("followup-filter").value, "urgent");
  const only = byId("panel-view").querySelectorAll(".work-item-line");
  assert.equal(only.length, 1);
  assert.equal(only[0].querySelector(".chip-urgent").textContent, "緊急");
  assert.match(content(only[0]), /経過: 1分未満/);
  await quick().onclick();
  assert.deepEqual(showKinds, ["", "urgent", ""]);
  sandbox.api = async () => ({computed: false, counts: {urgent: 1}, items: []});
  await run("showToday()");
  assert.ok(quick().hidden, "a missing aggregation never supplies a quick count");
  sandbox.api = async () => ({items: [], next_cursor: null, not_counted: []});
  await run("showToday()");
  assert.match(content(byId("panel-view")), /この条件に合う確認項目は見つかりませんでした。/);
  assert.doesNotMatch(content(byId("panel-view")), /MCSの投稿に未取得がある部屋|ありません/);
  const idle = [];
  sandbox.requestIdleCallback = step => idle.push(step);
  try {
    const sources = Array.from({length: 119}, (_, index) => ({project_id: index + 1,
      patient_name: "合成 記録" + index, fetch_state: "incomplete"}));
    sandbox.api = async () => ({items: [], not_counted: sources});
    await run("showToday()");
    const old = page.querySelector(".hc-today");
    const openRooms = () => {const rooms = page.querySelector(".today-uncounted").querySelector("details"); rooms.open = true; rooms.ontoggle();};
    openRooms();
    const started = old.querySelectorAll(".uncounted-patient").length;
    assert.ok(started > 0 && started < sources.length);
    assert.match(content(old), /MCSの投稿に未取得がある部屋 119件/);
    old.isConnected = false;
    sandbox.api = async () => ({items: [], not_counted: sources.slice(0, 90)});
    await run("showToday()");
    openRooms();
    while (idle.length) idle.shift()();
    assert.equal(old.querySelectorAll(".uncounted-patient").length, started);
    assert.equal(page.querySelectorAll(".uncounted-patient").length, 90);
    assert.equal(page.querySelector(".today-uncounted").getAttribute("aria-busy"), null);
  } finally {delete sandbox.requestIdleCallback;}
  // A snapshot from before the follow-up table existed says the follow-ups are not computed yet, not "none".
  sandbox.api = async () => ({items: [], next_cursor: null, computed: false, not_counted: []});
  await run("showToday()");
  assert.match(content(byId("panel-view")), /確認項目はまだ集計されていません。/);
  assert.doesNotMatch(content(byId("panel-view")), /見つかりませんでした/);
  // Without a resident staff session the write buttons do not appear, even when the ledger is on.
  run("hc.enabled = true");
  await run("showToday()");
  assert.equal(byId("panel-view").querySelectorAll("button").filter(node => /^確認を記録/.test(node.textContent)).length, 0);
  // In a resident staff session, marks that cannot be read are said so; marks that were read disable their button.
  residentSession();
  let marksFail = true;
  sandbox.api = async kind => {
    if (kind === "followups") return {items: [item], next_cursor: null, not_counted: []};
    if (kind === "ops/round.marks") return {items: []};
    if (marksFail) throw new Error("x");
    return {items: [{item_id: item.item_id, action: "confirmed", marked_at: item.last_seen_at + 60}]};
  };
  await run("showToday()");
  assert.match(content(byId("panel-view")), /確認操作の記録を取得できませんでした。/);
  assert.equal(byId("panel-view").querySelector(".today-items").querySelector(".card-actions"), null);
  assert.ok(button(byId("panel-view"), "巡回をはじめる").disabled);
  marksFail = false;
  const warnings = byId("panel-view").querySelector(".today-read-warnings");
  assert.match(content(warnings), /確認操作の記録を取得できませんでした/);
  await button(warnings, "もう一度読み込む").onclick();
  await tick();
  const reread = byId("panel-view").querySelector(".today-items");
  assert.match(content(reread.querySelector(".work-item-state")), /確認済み/);
  assert.equal(reread.querySelector(".card-actions").querySelector("button").getAttribute("aria-describedby"),
    reread.querySelector(".work-item-line").id);
  const markedApi = sandbox.api;
  let releaseMarks;
  sandbox.api = async kind => {
    if (kind === "hc/followup-marks") await new Promise(resolve => {releaseMarks = resolve;});
    return markedApi(kind);
  };
  const showing = run("showToday({focusNotices: true})");
  await new Promise(setImmediate);
  const earlyList = byId("panel-view").querySelector(".today-items");
  assert.match(content(earlyList), /記録を照合中/);
  assert.equal(earlyList.querySelector(".card-actions"), null);
  const earlyName = earlyList.querySelector(".work-item-head");
  earlyName.focus();
  releaseMarks(); await showing;
  assert.equal(earlyList.querySelector(".work-item-head"), earlyName);
  assert.equal(document.activeElement, earlyName);
  const buttons = byId("panel-view").querySelectorAll("button").filter(node => /^確認を記録|^確認済み$/.test(node.textContent));
  assert.deepEqual(buttons.map(node => [node.textContent, node.disabled]), [["確認済み", true]]);
  assert.doesNotMatch(content(byId("panel-view")), /取得できませんでした/);
  // A priority change (a due date passing) moves last_seen_at but not opened_at: the mark still counts.
  sandbox.api = async kind => kind === "followups"
    ? {items: [{...item, last_seen_at: item.last_seen_at + 86400}], next_cursor: null, not_counted: []}
    : kind === "ops/round.marks" ? {items: []}
    : {items: [{item_id: item.item_id, action: "confirmed", marked_at: item.last_seen_at + 60}]};
  await run("showToday()");
  const kept = byId("panel-view").querySelectorAll("button").filter(node => /^確認を記録|^確認済み$/.test(node.textContent));
  assert.deepEqual(kept.map(node => [node.textContent, node.disabled]), [["確認済み", true]]);
  // The item id survives a close and reopen: a mark made before the latest reopen leaves the button usable.
  const reopened = {...item, last_seen_at: item.last_seen_at + 3600, opened_at: item.opened_at + 3600};
  sandbox.api = async kind => kind === "followups" ? {items: [reopened], next_cursor: null, not_counted: []}
    : kind === "ops/round.marks" ? {items: []}
    : {items: [{item_id: item.item_id, action: "confirmed", marked_at: item.last_seen_at + 60}]};
  await run("showToday()");
  const again = byId("panel-view").querySelectorAll("button").filter(node => /^確認を記録|^確認済み$/.test(node.textContent));
  assert.deepEqual(again.map(node => [node.textContent, node.disabled]), [["確認を記録…", false]]);
  const closingMenu = byId("panel-view").querySelector(".today-toolbar").querySelector(".board-options");
  const closingDetails = closingMenu.querySelector(".today-history");
  closingMenu.open = true;
  closingDetails.open = true;
  closingMenu.ontoggle();
  assert.equal(closingDetails.open, true, "a visible history still holds the current snapshot");
  closingMenu.open = false;
  closingMenu.ontoggle();
  assert.equal(closingDetails.open, false, "closing the menu releases the hidden history's hold");
  assert.equal(byId("panel-view").querySelectorAll("button").some(node => node.textContent === "巡回をはじめる"), true);
  const stampBatch = button(byId("panel-view"), "了解スタンプをまとめて送る…");
  assert.equal(stampBatch.hidden, false);
  assert.equal(stampBatch.disabled, true, "依頼・緊急などの確認項目は一括了解の対象にしない");
  // The full-screen round is one item at a time, with progress at the top, actions at the bottom and one-step undo.
  const first = {...item, kind: "mention"}, second = {...item, kind: "mention", item_id: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", message_id: 101};
  sandbox.api = async (kind, params) => {
    if (kind === "followups") return {items: [first, second], next_cursor: null, not_counted: [], snapshot: {generated_at: 0}};
    if (kind === "hc/followup-marks") return {items: []};
    if (kind === "ops/round.marks") return {items: []};
    if (kind === "ops/closing.carryover") return {count: 0, items: []};
    if (kind === "ops/closing.history") return {items: []};
    if (kind === "ops/receipt") return {receipt: {outcome: "applied"}};
    if (kind === "evidence") return {message: {message_id: params.message, project_id: params.project, patient_name: "合成 花子", body_text: "合成本文", body_state: "full", source_hash: "a".repeat(64), stamps: [], metadata_flags: []}};
    if (kind === "thread") return {items: []};
    return {items: []};
  };
  let command = 0, writesDuringRound = 0, revision = "b".repeat(64);
  sandbox.opsPost = async (route, body) => route.endsWith("preview")
    ? {payload: {...body, source_hash: revision, command_id: `cmd-${++command}`}, payload_hash: "hash"}
    : {receipt: {command_id: body.payload.command_id, payload_hash: body.payload_hash}, write: ++writesDuringRound};
  await run("showToday()");
  assert.equal(button(byId("panel-view"), "了解スタンプをまとめて送る…").disabled, false,
    "情報共有だけの未確認投稿は一括了解へ進める");
  button(byId("panel-view"), "巡回をはじめる").onclick();
  await tick(); await tick();
  let round = document.body.querySelector(".round-screen");
  assert.ok(round, "round overlay opens");
  assert.match(content(round), /残り 2 件（1\/2）/);
  assert.match(content(round), /合成本文/);
  assert.equal(round.children.at(-1).className, "round-actions");
  // A browser supplies a NodeList. It can be iterated but does not implement Array#map.
  const confirmOne = button(round, "確認を記録");
  const beforeReview = sandbox.reviewAction;
  const original = round.querySelector(".post-original");
  assert.ok(!original.open, "the round opens with its original folded");
  await confirmOne.onclick();
  assert.equal(writesDuringRound, 0, "a later version cannot be confirmed against the original on screen");
  assert.match(content(round.querySelector(".round-status")), /投稿が変わって/);
  revision = "a".repeat(64);
  let reviews = 0;
  sandbox.reviewAction = async options => {
    assert.match(content(options.controls[0]), /合成本文/);
    reviews++;
    return false;
  };
  await confirmOne.onclick();
  assert.equal(reviews, 1, "the closed target is presented before confirming");
  assert.equal(writesDuringRound, 0, "cancelling this review records nothing");
  original.open = true;
  const query = round.querySelectorAll.bind(round);
  round.querySelectorAll = selector => selector === "button" ? query(selector).values() : query(selector);
  confirmOne.onclick();
  round.querySelectorAll = query;
  await tick(); await tick(); await tick();
  assert.match(content(round), /残り 1 件（1\/1）/);
  assert.equal(reviews, 1, "an open original needs no second review");
  sandbox.reviewAction = beforeReview;
  const undo = button(round, "やり直す");
  assert.equal(undo.disabled, false);
  undo.onclick();
  await tick(); await tick(); await tick();
  round = document.body.querySelector(".round-screen");
  assert.match(content(round), /残り 2 件（1\/2）/);
  // The last item remains reversible. A targeted reply shows its root and the other replies only.
  const regular = sandbox.api;
  sandbox.api = async (kind, params) => {
    if (kind === "evidence" && params.message === second.message_id) {
      const answer = await regular(kind, params);
      Object.assign(answer.message, {parent_id: 700, parent_available: true});
      return answer;
    }
    if (kind === "thread" && params.message === 700) {
      const row = id => ({message_id: id, parent_id: 700, project_id: params.project, body_state: "full", body_text: "合成の返信" + id});
      return params.cursor ? {items: [row(701), row(second.message_id)]} : {items: [row(707)], next_cursor: "more"};
    }
    return regular(kind, params);
  };
  round.querySelector(".post-original").open = true;
  await button(round, "確認を記録").onclick(); await tick();
  assert.match(content(round), /確認する返信 · #101[\s\S]*元の投稿 · #700/);
  await button(round, "以前の返信を表示").onclick();
  assert.match(content(round), /合成の返信701[\s\S]*合成の返信707/);
  assert.doesNotMatch(content(round), /合成の返信101/);
  round.querySelector(".post-original").open = true;
  await button(round, "確認を記録").onclick(); await tick();
  assert.match(content(round), /残り 0 件[\s\S]*今回の巡回で2件を記録しました/);
  assert.doesNotMatch(content(round), /1\/0/);
  assert.ok(content(round.querySelector(".round-last")).includes("#101"));
  await button(round, "やり直す").onclick(); await tick();
  assert.match(content(round), /残り 1 件（1\/1）[\s\S]*確認する返信 · #101/);
  sandbox.api = regular;
  button(round, "巡回を終える").onclick();
  assert.equal(document.body.querySelector(".round-screen"), null);
  run('hc.resident = false; hc.user = null; hc.enabled = false');
}
async function checkDelayedLoopAdoption(loop) {
  const run = code => vm.runInContext(code, sandbox);
  const {api, runOpsCommand, reviewAction} = sandbox, panel = document.getElementById("panel-view");
  const other = {...loop, item_id: "d".repeat(32), project_id: 2, message_id: 200, patient_name: "合成 次郎",
    external_target: {target_kind: "loop", loop_artifact_id: 10}};
  let release;
  sandbox.api = async (kind, params) => {
    if (kind === "followups") return {...await api(kind, params), items: [other, loop]};
    if (kind === "item" && params.id === other.item_id) {
      await new Promise(resolve => {release = resolve;});
      return {item: {...other, loop_candidate: {artifact_id: 10, description: "合成の依頼2", adoption_eligible: true}}};
    }
    return api(kind, params);
  };
  const click = control => control.onclick({stopPropagation() {}});
  const begin = async () => {
    await run('setScreen("today")');
    const choices = panel.querySelectorAll("button").filter(control => control.textContent === "このやり取りを依頼にする");
    click(choices[0]);
    assert.ok(choices[0].disabled);
    return choices;
  };
  try {
    await begin();
    await run("openMcs(1)");
    release(); await settle();
    assert.equal(run("state.project"), 1, "a late candidate cannot take the reader back to another patient");
    assert.equal(panel.querySelector(".request-form"), null);
    const choices = await begin();
    await click(choices[1]);
    release(); await settle();
    assert.equal(run("state.project"), 1);
    assert.equal(requestForm().title.value, "合成の訪問確認", "the later choice owns the form");
    sandbox.reviewAction = async () => "合成の理由";
    for (const label of ["確認を記録…", "MCSの外で対応済み"]) {
      const [adopt] = await begin();
      let finish;
      sandbox.runOpsCommand = () => new Promise(resolve => {finish = resolve;});
      const recording = click(button(panel, label));
      await settle();
      release(); await settle();
      assert.ok(panel.contains(adopt), "a late candidate cannot interrupt " + label);
      assert.ok(adopt.disabled, "while the record is pending all card actions remain locked");
      finish(null); await recording;
      assert.equal(adopt.disabled, false);
    }
  } finally {
    Object.assign(sandbox, {api, runOpsCommand, reviewAction});
  }
}
async function checkLoopAdoptionCard() {
  const run = code => vm.runInContext(code, sandbox);
  residentSession();
  run('hc.enabled = true; hc.todayKind = ""; state.project = null');
  const loop = {item_id: "c".repeat(32), kind: "loop", project_id: 1, message_id: 100,
                patient_name: "合成 花子", reason: "合成の依頼候補があります", first_seen_at: 1793491200,
                last_seen_at: 1793491200, opened_at: 1793491200};
  sandbox.api = async (kind, params) => {
    if (kind === "followups") return {items: [loop], next_cursor: null, not_counted: [], snapshot: {generated_at: 0}};
    if (kind === "item") {
      assert.equal(params.id, loop.item_id);
      return {item: {project_id: 1, message_id: 100,
        loop_candidate: {artifact_id: 9, description: "合成の訪問確認", adoption_eligible: true},
        evidence: [{kind: "loop_evidence", source: "Loop候補の引用", text: "木曜の訪問日を確認してください"}]}};
    }
    if (kind === "patients") return {items: [{project_id: 1, heading: "合成 花子", message_count: 1}], next_cursor: null};
    if (kind === "evidence") {
      assert.equal(params.project, 1); assert.equal(params.message, 100);
      return {message: {project_id: 1, message_id: 100, sender_name: "合成 看護師", posted_at_ts: 1793491200,
        body_text: "木曜の訪問日を確認してください", body_state: "full", body_complete: true}};
    }
    if (kind === "ops/closing.carryover") return {count: 0, items: []};
    return {items: [], next_cursor: null};
  };
  await checkDelayedLoopAdoption(loop);
  await run("showToday()");
  const adopt = button(document.getElementById("panel-view"), "このやり取りを依頼にする");
  assert.ok(adopt, "loop cards expose the local adoption action");
  adopt.onclick({stopPropagation() {}});
  await settle();
  // The request form belongs to the patient's room, so adopting opens that room first.
  assert.equal(run("state.project"), 1);
  const form = requestForm();
  assert.equal(form.title.value, "合成の訪問確認");
  assert.match(content(form.form), /Loop候補の根拠/);
  assert.match(content(form.form), /木曜の訪問日を確認してください/);
  assert.match(content(form.form), /候補と元の投稿が同じ依頼であることを確認しました/);
  const source = find(form.form, child => child.className === "request-source");
  assert.ok(source, "the adoption form can open the source post without leaving the form");
  source.open = true;
  await source.listeners.toggle();
  await settle();
  assert.match(content(source), /合成 看護師/);
  assert.match(content(source), /木曜の訪問日を確認してください/);
  // Sending without the match confirmation is refused before any preview.
  const body = vm.runInContext("requestBody", sandbox);
  const request = {mode: "create", project: 1, sourceMessageId: 100, loop: {artifact_id: 9},
    loopConfirmed: {checked: false}, title: {value: "合成の訪問確認"}, assignee: {value: ""}, due: {value: ""}, reason: {value: "合成の理由"}};
  assert.throws(() => body(request), /loop_match_required/);
  request.loopConfirmed.checked = true;
  const sent = body(request);
  assert.equal(sent.loop_artifact_id, 9);
  assert.equal(sent.loop_match_confirmed, true);
  run('hc.resident = false; hc.user = null; hc.enabled = false; state.project = null');
}

async function checkSummarySearchRetention() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), st = run("state");
  const prevApi = sandbox.api, prevAbort = sandbox.AbortController, prevHidden = document.hidden;
  const savedHc = {summary: home.summary, enabled: home.enabled, resident: home.resident, readOnly: home.readOnly,
    actor: home.actor, user: home.user, staffAdmin: home.staffAdmin, scope: home.scope, scopeResolved: home.scopeResolved,
    officeWide: home.officeWide, personalViewer: home.personalViewer, meta: home.meta};
  const savedGen = st.generation;
  const panel = document.getElementById("panel-view");
  const select = text => button(panel, text).onclick();
  const calls = [];
  let searchSeq = 0, failSearch = false;
  try {
    sandbox.AbortController = AbortController;
    Object.assign(home, {summary: true, enabled: true, resident: true, readOnly: false, actor: 10,
      user: {staff_id: 10, admin: false}, staffAdmin: false, scope: "mine",
      scopeResolved: {patients: [3], projects: [101]}, officeWide: false, personalViewer: false,
      meta: {...home.meta, write_level: "clinical_confirm"}});
    st.generation = "gen-1";
    sandbox.api = async (kind, params = {}) => {
      calls.push([kind, {...params}]);
      if (kind === "summaries") return {items: [], next_cursor: null};
      if (kind === "search-all") {
        if (failSearch) throw new Error("合成の検索失敗");
        const seq = ++searchSeq;
        return {
          items: [{source: "chat", patient_name: "合成 患者", project_id: 101, message_id: 500,
            excerpt: `合成根拠#${seq}`}],
          groups: [{source: "chat", count: 1, more: false}],
        };
      }
      if (kind === "drug-search") return {items: [{name: "合成薬"}]};
      return {items: []};
    };

    const visBefore = (listeners.visibilitychange || []).length;
    await run("showSummaries()");
    await tick();
    const searchBox = find(panel, node => node.className.split(" ").includes("care-search"));
    const drugBox = find(panel, node => node.className.split(" ").includes("summary-drug-search"));
    const input = searchBox.querySelector("input");
    const [group, order] = searchBox.querySelectorAll("select");

    // 1. Search in 全体検索 -> switch to 薬剤辞書検索 -> return to 全体検索 within 120s:
    //    results/excerpts are discarded immediately on leave, nothing sent to drug-search, and fresh search runs on return.
    select("全体検索");
    input.value = "合成";
    input.oninput();
    group.value = "chat";
    await group.onchange();
    order.value = "latest";
    await order.onchange();
    await tick();
    assert.match(content(searchBox), /合成根拠#2/);
    const searchCallsBeforeLeave = calls.filter(([k]) => k === "search-all").length;

    select("薬剤辞書検索");
    assert.equal(input.value, "", "hidden search input does not keep query text in DOM");
    assert.doesNotMatch(content(searchBox), /合成根拠#2/, "previous excerpts are discarded immediately on leave");
    assert.equal(drugBox.querySelector("input").value, "", "query is never copied to drug search");
    assert.equal(calls.filter(([k]) => k === "drug-search").length, 0, "drug search is never auto-triggered");

    select("全体検索");
    await tick();
    assert.equal(input.value, "合成");
    assert.equal(group.value, "chat");
    assert.equal(order.value, "latest");
    assert.equal(calls.filter(([k]) => k === "search-all").length, searchCallsBeforeLeave + 1, "runs a fresh re-search on return");
    assert.match(content(searchBox), /合成根拠#3/);
    assert.doesNotMatch(content(searchBox), /合成根拠#2/);

    // 2. Typed-only query (not submitted) restores inputs without unsolicited API search.
    const countBeforeTyped = calls.filter(([k]) => k === "search-all").length;
    input.value = "合成入力のみ";
    input.oninput();
    select("薬剤辞書検索");
    select("全体検索");
    await tick();
    assert.equal(input.value, "合成入力のみ");
    assert.equal(calls.filter(([k]) => k === "search-all").length, countBeforeTyped);

    // 3. Explicit clear, screens group, 120s expiry, document.hidden, generation/actor/scope/permission changes all forget.
    searchBox.querySelector(".search-clear").onclick();
    select("薬剤辞書検索");
    select("全体検索");
    assert.equal(input.value, "", "explicit clear forgets");

    input.value = "設定"; input.oninput();
    group.value = "screens"; await group.onchange();
    select("薬剤辞書検索");
    select("全体検索");
    assert.equal(input.value, "", "screens group is never retained");

    input.value = "合成期限"; input.oninput();
    select("薬剤辞書検索");
    timers.at(-1)();
    select("全体検索");
    assert.equal(input.value, "", "120s timer expiry forgets");

    input.value = "合成非表示"; input.oninput();
    select("薬剤辞書検索");
    document.hidden = true;
    for (const handler of [...(listeners.visibilitychange || [])]) handler();
    document.hidden = false;
    select("全体検索");
    assert.equal(input.value, "", "document.hidden forgets suspended query");

    input.value = "合成表示中非表示"; input.oninput();
    document.hidden = true;
    for (const handler of [...(listeners.visibilitychange || [])]) handler();
    document.hidden = false;
    assert.equal(input.value, "", "document.hidden clears visible inline search");

    for (const mutate of [
      () => {st.generation = "gen-2";},
      () => {home.actor = 11;},
      () => {home.scopeResolved = {patients: [3], projects: [101]};},
      () => {home.readOnly = true;},
      () => {home.staffAdmin = true;},
      () => {home.meta = {...home.meta, write_level: "read_only"};},
    ]) {
      st.generation = "gen-1"; home.actor = 10; home.readOnly = false; home.staffAdmin = false;
      home.scopeResolved = {patients: [3], projects: [101]};
      home.meta = {...home.meta, write_level: "clinical_confirm"};
      searchBox.checkScope();
      input.value = "合成境界"; input.oninput();
      select("薬剤辞書検索");
      mutate();
      select("全体検索");
      assert.equal(input.value, "", "guard mismatch must forget retained condition");
    }

    // 4. Failed fresh re-search on return shows readProblem and never revives previous excerpts.
    st.generation = "gen-1"; home.actor = 10; home.readOnly = false; home.staffAdmin = false;
    home.meta = {...home.meta, write_level: "clinical_confirm"};
    searchBox.checkScope();
    input.value = "合成失敗"; input.oninput();
    await searchBox.querySelector("form").onsubmit({preventDefault() {}});
    await tick();
    select("薬剤辞書検索");
    failSearch = true;
    select("全体検索");
    await tick();
    assert.match(content(searchBox), /全体検索に失敗しました/);
    assert.doesNotMatch(content(searchBox), /合成根拠#/);
    failSearch = false;

    // Leaving summary screen cleans up visibilitychange listener.
    run("hcTurn()");
    assert.equal((listeners.visibilitychange || []).length, visBefore, "summary screen exit removes visibilitychange listener");
  } finally {
    document.hidden = prevHidden;
    sandbox.api = prevApi;
    sandbox.AbortController = prevAbort;
    Object.assign(home, savedHc);
    st.generation = savedGen;
  }
}


// Search-target metadata belongs to the occupation that registered the kind. Two professions can use the
// same numeric field without one row opening as the other's work, and collision registration fails explicitly.
async function checkSearchTargetDeclarations() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc");
  const old = {meta: hc.meta, mode: hc.mode, page: hc.page, actor: hc.actor, patient: hc.patient,
    patientIdentity: hc.patientIdentity, setScreen: sandbox.setScreen};
  const names = ["synthetic_clinic", "synthetic_nursing", "synthetic_collision_a", "synthetic_collision_b"];
  try {
    hc.registerModule("synthetic_clinic", {search: {
      clinic_search_orders: {label: "診療指示", section: "orders",
        records: {order_id: "診療指示"}, target: {name: "診療指示", version: true, lines: true, reload: true}},
      clinic_search_notes: {label: "指示メモ", section: "notes", records: {note_id: "指示メモ"}}}});
    assert.throws(() => hc.registerModule("synthetic_nursing", {search: {clinic_search_orders: {label: "看護指示",
      section: "orders", records: {order_id: "看護指示"}}}}), /two modules/);
    hc.registerModule("synthetic_nursing", {search: {nursing_search_orders: {label: "看護指示", section: "orders",
      records: {order_id: "看護指示"}, target: {name: "看護指示", version: true, lines: true, reload: true}}}});
    hc.registerModule("synthetic_collision_a", {search: {reverse_collision_orders: {label: "甲", section: "orders",
      records: {order_id: "甲"}}}});
    assert.throws(() => hc.registerModule("synthetic_collision_b", {search: {reverse_collision_orders: {label: "乙",
      section: "orders", records: {order_id: "乙"}}}}), /two modules/);
    hc.registerModule("synthetic_collision_b", {search: {reverse_collision_orders_back: {label: "乙", section: "orders",
      records: {order_id: "乙"}}}});
    assert.throws(() => hc.registerModule("synthetic_collision_a", {search: {reverse_collision_orders_back: {label: "甲",
      section: "orders", records: {order_id: "甲"}}}}), /two modules/);

    Object.assign(hc, {mode: "patients", actor: 8, patient: 3, patientIdentity: {patient_id: 3},
      meta: {...hc.meta, modules: [{name: "synthetic_clinic"}, {name: "synthetic_nursing"}]}});
    const el = run("el"), register = run("registerRecord"), openHit = run("openRegisterSearchHit");
    const hit = {source: "clinic_search_orders", patient_id: 3, order_id: 9};
    const nursingHit = {source: "nursing_search_orders", patient_id: 3, order_id: 9};
    assert.notEqual(run("searchHitKey")(hit), run("searchHitKey")(nursingHit));
    const page = () => {
      const clinic = register(el("details", null, "clinic-row", el("summary", "診療指示")),
        {patient_id: 3, order_id: 9}, "order_id", "synthetic_clinic");
      const nursing = register(el("details", null, "nursing-row", el("summary", "看護指示")),
        {patient_id: 3, order_id: 9}, "order_id", "synthetic_nursing");
      const list = el("div", null, "", nursing, clinic);
      const section = run("registerCard")("指示", [list], null);
      section.dataset.registerSection = "orders";
      hc.page = el("div", null, "", section);
      sandbox.setScreen = (screen, options) => {
        section.querySelector("h3").focus();
        return options.onShown("edit");
      };
      return {clinic, nursing, section};
    };

    // The rows arrive in the opposite registration order and share patient, field and ID. Only the declaring module's row opens.
    let current = page();
    await openHit(hit, "orders");
    assert.equal(current.clinic.open, true);
    assert.equal(Boolean(current.nursing.open), false);
    assert.equal(document.activeElement, current.clinic.firstElementChild);

    // A kind without a target declaration keeps the existing unqualified row registration.
    const note = register(el("details", null, "note-row", el("summary", "指示メモ")), {patient_id: 3, note_id: 4}, "note_id");
    const noteSection = run("registerCard")("指示メモ", [el("div", null, "", note)], null);
    noteSection.dataset.registerSection = "notes";
    hc.page = el("div", null, "", noteSection);
    sandbox.setScreen = (screen, options) => {
      noteSection.querySelector("h3").focus();
      return options.onShown("edit");
    };
    await openHit({source: "clinic_search_notes", patient_id: 3, note_id: 4}, "notes");
    assert.equal(note.open, true);

    // No row of the owning occupation is never filled in by the other occupation's same-numbered row.
    current = page();
    current.clinic.remove();
    await openHit(hit, "orders");
    assert.match(content(current.section), /検索した診療指示を特定できませんでした/);
    assert.doesNotMatch(content(current.section), /処方/);
    assert.equal(Boolean(current.nursing.open), false);

    current = page();
    current = page();
    current.clinic.registerVersion = 2;
    await openHit(hit, "orders", {expectedVersion: 3});
    assert.match(content(current.section), /選んだ診療指示の版を確認できません/);
    assert.doesNotMatch(content(current.section), /選んだ処方の版/);
    assert.equal(Boolean(current.clinic.open), false);

    current = page();
    current.clinic.registerVersion = 3;
    current.clinic.openRegisterLine = () => false;
    await openHit(hit, "orders", {expectedVersion: 3, line: 2});
    assert.match(content(current.section), /選んだ診療指示の行を確認できません/);
    assert.doesNotMatch(content(current.section), /選んだ処方の行/);
    assert.equal(Boolean(current.clinic.open), false);
  } finally {
    for (const name of names) delete hc.modules[name];
    sandbox.setScreen = old.setScreen;
    Object.assign(hc, {meta: old.meta, mode: old.mode, page: old.page, actor: old.actor, patient: old.patient,
      patientIdentity: old.patientIdentity});
  }
}

module.exports = [
  direct(checkOpenMcsMissingKeepsTarget),
  direct(checkDirectPatientTargets),
  direct(checkNotificationLinks),
  direct(checkSummaryScreen),
  direct(checkSummaryRequests),
  direct(checkCareSearch),
  direct(checkSummarySearchRetention),
  direct(checkCareThreadSearch),
  direct(checkModuleSearchKinds),
  direct(checkRegisterSearch),
  direct(checkSearchTargetDeclarations),
  direct(checkPatientScope),
  direct(checkTodayScreen),
  direct(checkTodayCountFromList),
  direct(checkLoopAdoptionCard),
];
