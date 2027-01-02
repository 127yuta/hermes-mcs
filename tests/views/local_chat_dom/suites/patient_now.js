"use strict";
// 患者のいま: the same part on the patient's sheet, the check before a visit and the MCS records. Synthetic records only.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {document, sandbox, content, button, settle, StubEvent} = require("../runtime");
const {collected} = require("../registry");
const ANSWERS = require("../patient_now_answers");

const LINK = {project_id: 11, kind: "patient_room", since: 1768006800};
const run = code => vm.runInContext(code, sandbox);
// Read when a check starts: an earlier suite can move the page's clock.
let today, yesterday;
const seen = (text, day, clock, refs, more = {}) => ({text, observed_at: clock ? `${day}T${clock}:00+09:00` : day,
  precision: clock ? "minute" : "day", refs, ...more});
const state = (item, label, current, previous, more = {}) => ({series: "s-" + label, item, subject: "patient", label, current, previous,
  comparison: previous ? "comparable" : "no_previous", missing: [], ...more});
const concern = (reason, label, refs, more = {}) => ({reason, item: "medication", label, subject: "patient", refs, ...more});
const source = (message, more = {}) => ({source: "chat", message_id: message, attachment_id: null, page: null, revision: 1,
  recorded_at: 1768006800, received_at: 1768007800, ...more});
const SOURCES = Object.fromEntries([1, 2, 3, 4, 5, 6, 7].map(number => ["f" + number, source(number)]));
function now(more = {}) {
  return {version: 1, basis: "previous_observation", status: "ok", attention: [], pending: [], plans: [], sources: SOURCES, rows: [
    state("pain", "安静時の腰痛", seen("3/10", today, "10:30", ["f1"]), seen("6/10", today, "07:30", ["f2"])),
    state("nutrition", "水分量", seen("300 mL", today, "11:00", ["f3"], {corrected: true}), null)], ...more};
}
const DISAGREE = concern("conflicting", "薬A（朝）の使用", ["f4", "f5"]);
const BODIES = {1: "腰痛 3/10", 2: "腰痛 6/10", 3: "訂正します。300 mL", 4: "薬Aを飲んだ", 5: "薬Aを飲んでいない", 6: "家で過ごしたい", 7: "施設も考えたい"};
const brief = (part, more = {}) => ({patient_id: 7, mcs: LINK, data: {since: LINK.since, snapshot: {generation_id: "a"},
  sections: [{key: "changes", title: "変化", items: [], empty: "この範囲で該当する記録は見つかりません", page: 0, pages: 1}],
  ...(part && {now: [{project_id: 11, ...part}]})}, ...more});

// The stub page does not nest the detail's own controls in it.
const leaveDetail = () => {document.activeElement = document.getElementById("detail"); run("closeDetailByReader()");};
// Compared by identity: a failed deepEqual would print the whole page.
const focusOn = (node, why = "focus") => assert.ok(document.activeElement === node, why);
async function withSheet(check) {
  today = run("siteToday()");
  yesterday = run("shiftDay")(today, -1);
  const hc = run("hc"), chat = run("state"), host = document.createElement("div"), focused = document.activeElement;
  const kept = Object.fromEntries(["modules", "meta", "scope", "scopeResolved", "enabled", "patient", "actor", "user", "readOnly", "page", "mode", "resident"]
    .map(key => [key, hc[key]]));
  const room = Object.fromEntries(["project", "openPatient", "panel", "panelPage", "observationReader", "countNotes"].map(key => [key, chat[key]]));
  const stubs = {api: sandbox.api, openPatientTab: sandbox.openPatientTab, invalidatePatient: sandbox.invalidatePatient};
  const lookup = Object.getOwnPropertyDescriptor(document, "querySelector");
  const calls = [], moved = [], lost = [], view = {current: true, host, hc, chat, calls, moved, lost, answer: null};
  document.body.append(host);
  document.querySelector = () => null;
  try {
    Object.assign(hc, {enabled: true, scope: "all", actor: 1, user: null, patient: 7, page: host, mode: "patients", modules: {}, meta: {modules: []}});
    run("stopPatientReads()");
    run("nowOffered = false; nowPlace = null");
    const evidence = (project, message) => ({project_id: project, message_id: message, body_text: BODIES[message], body_state: "full",
      source_revision: 1, sender_name: "合成職員", profession: "看護師", posted_at_ts: 1768006800, stored_replies: 0, reply_count: 0, attachments: []});
    sandbox.api = async (kind, params, options) => {
      calls.push([kind, params]);
      const special = await view.answer?.(kind, params, options);
      if (special !== undefined) return special;
      if (kind === "hc/sheet-post") return {patient_id: 7, mcs: LINK, data: {project_id: params.project, message: evidence(params.project, params.message), items: []}};
      if (kind === "evidence") return {project_id: params.project, message: evidence(params.project, params.message)};
      return {items: []};
    };
    sandbox.openPatientTab = (...args) => {moved.push(args);};
    sandbox.invalidatePatient = () => {lost.push(7); host.replaceChildren();};
    view.show = async (result, link = LINK) => {
      const layout = run("sheetOverview")({patient: {patient_id: 7, name: "合成 花子"}, mcs: link}, () => view.current);
      host.replaceChildren(layout.grid);
      layout.grid.append(run("mcsCard")(link, () => view.current, 7, {project: 11, result: Promise.resolve(result)}, layout.now));
      await settle();
      return layout.now;
    };
    view.open = async (root, label) => {
      const row = root.querySelectorAll(".now-entry").find(node => content(node).includes(label));
      assert.ok(row, label);
      row.open = true;
      await row.ontoggle();
      return row;
    };
    await check(view);
  } finally {
    run("closeDetail()");
    run("nowOffered = false; nowPlace = null");
    host.remove();
    if (lookup) Object.defineProperty(document, "querySelector", lookup);
    else delete document.querySelector;
    Object.assign(sandbox, stubs);
    Object.assign(hc, kept);
    Object.assign(chat, room);
    document.activeElement = focused;
  }
}

const checkExamples = () => withSheet(async view => {
  const hash = run("hashParams().toString()");
  const box = await view.show(brief(now({attention: [DISAGREE], rows: [...now().rows,
    state("patient_wish", "本人の希望", seen("家で過ごしたい", yesterday, "", ["f6"]), null),
    state("family_wish", "家族の希望・不安", seen(null, yesterday, "", ["f7"]), null, {subject: "family"})]})));
  const text = content(box);
  assert.match(text, /安静時の腰痛[\s\S]*3\/10[\s\S]*10:30[\s\S]*前回 6\/10（07:30）/);
  assert.match(text, /水分量[\s\S]*300 mL[\s\S]*11:00[\s\S]*訂正/);
  assert.match(text, /要確認（1件）[\s\S]*薬A（朝）の使用[\s\S]*相反する報告[\s\S]*いまの状態（4件）/, "what needs attention comes first");
  const label = run("dayLabel")(yesterday);
  assert.ok(text.includes(label), "another day is named");
  assert.match(text, /本人の希望[\s\S]*家で過ごしたい[\s\S]*家族の希望・不安[\s\S]*対象 家族[\s\S]*値を読み取れていません/);
  assert.doesNotMatch(text, /AI|700|s-安静/);
  assert.deepEqual(view.calls, [], "the sheet reads nothing more until a row is opened");
  const row = await view.open(box, "薬A");
  assert.match(content(row), /薬Aを飲んだ[\s\S]*薬Aを飲んでいない/, "both reports show with one press");
  assert.deepEqual(view.calls.map(([kind, {part, message, patient}]) => [kind, part, message, patient]),
    [["hc/sheet-post", "evidence", 4, 7], ["hc/sheet-post", "evidence", 5, 7]], "through the patient's verified link");
  // Opening the post in the detail and closing it comes back to the button that opened it.
  const open = button(row, "投稿を開く");
  open.focus();
  await open.onclick();
  await settle();
  assert.match(content(document.getElementById("detail-content")), /薬Aを飲んだ/);
  assert.ok(document.activeElement !== open);
  leaveDetail();
  focusOn(open);
  assert.equal(row.open, true);
  assert.equal(run("sheetInUse()"), true, "a timed re-read leaves the row being read alone");
  row.dispatchEvent(Object.assign(new StubEvent("keydown", {cancelable: true}), {key: "Escape"}));
  row.ontoggle();
  assert.equal(row.open, false);
  focusOn(row.querySelector("summary"));
  assert.equal(row.querySelectorAll(".now-source").length, 0, "a closed row keeps no original");
  assert.equal(run("hashParams().toString()"), hash);
});
const checkAttention = () => withSheet(async view => {
  const many = ["薬B", "薬C", "薬D", "薬E"].map(name => concern("time_unknown", name, ["f1"]));
  let box = await view.show(brief(now({status: "partial", attention: [DISAGREE, {...DISAGREE, reason: "partial_extraction", refs: ["f5", "f6"]},
    concern("allergy_report", "アレルギーの記載", ["f3"], {item: null}), concern("invalidated", "痛み", [], {item: "pain", subject: "unknown"}), ...many],
  pending: [{reason: "awaiting_analysis", count: 2}, {reason: "awaiting_publication", count: null}],
  plans: [{kind: "visit", item: null, label: "訪問・受診", at: `${yesterday}T14:00:00`, precision: "minute", passed: true, refs: ["f6"]}]})));
  const text = content(box);
  assert.match(text, /要確認（6件）[\s\S]*薬の?A?[\s\S]*薬剤の注意（1件）[\s\S]*MCSの記載[\s\S]*いまの状態[\s\S]*予定（1件）[\s\S]*実施は未確認[\s\S]*未反映（2件）[\s\S]*解析待ちの投稿　2件[\s\S]*最新のまとめは未公開/);
  for (const name of ["薬B", "薬C", "薬D", "薬E"]) assert.ok(text.includes(name), "nothing that needs attention is cut");
  const merged = box.querySelectorAll(".now-entry").find(node => content(node).includes("薬A"));
  assert.match(content(merged), /相反する報告[\s\S]*一部を読み取れていません/, "two reasons for one matter share its row");
  await view.open(box, "薬A");
  assert.equal(merged.querySelectorAll(".now-source").length, 3, "the union of their records, each once");
  const gone = box.querySelectorAll(".now-fixed").find(node => content(node).includes("痛み"));
  assert.match(content(gone), /編集・削除済み/);
  const jump = box.querySelector(".sheet-jumps").querySelectorAll("button").find(node => content(node).includes("未反映"));
  jump.onclick();
  assert.match(content(document.activeElement), /未反映（2件）/);
  for (const status of ["unavailable", "partial", "someday"]) {
    box = await view.show(brief(now({status, rows: []})));
    assert.match(content(box), /未確認/);
    assert.doesNotMatch(content(box), /見つかりません|なし/, "an unfinished reading is not an empty one");
  }
  box = await view.show(brief(now({rows: [
    state("pain", "痛み", null, seen("5/10", yesterday, "09:00", ["f1"]), {comparison: "no_current"}),
    state("sleep", "睡眠", seen("5時間", today, "", ["f1"]), seen("7時間", yesterday, "", ["f2"]), {comparison: "not_comparable", missing: ["sleep"]})]})));
  assert.match(content(box), /直近の値は未確認[\s\S]*前回 5\/10[\s\S]*5時間[\s\S]*今日（時刻不明）[\s\S]*比較不可/);
  const sleep = rowWith(box, "5時間");
  assert.match(content(sleep), /睡眠[\s\S]*5時間[\s\S]*比較不可/);
  assert.doesNotMatch(content(sleep), /前回|7時間/, "a value under other conditions is not put beside this one");
  await view.open(box, "5時間");
  assert.match(content(sleep), /原文から決められない項目　睡眠の区分/);
  assert.match(content(sleep), /直近　今日（時刻不明）[\s\S]*腰痛 3\/10[\s\S]*比較不可　[\s\S]*腰痛 6\/10/, "its original is one press away");
  assert.doesNotMatch(content(sleep), /前回|7時間/);
});
const checkWithout = () => withSheet(async view => {
  const box = await view.show(brief(null));
  assert.equal(box.children.length, 0, "a server without the part leaves the sheet as it was");
  assert.match(content(view.host), /変化/);
  assert.equal((await view.show(null)).children.length, 0, "and a failed read names nothing it never offered");
  assert.match(content(view.host), /MCS の記録を確認できませんでした/);
  await view.show(brief(now()));
  const failed = await view.show(null);
  assert.match(content(failed), /患者のいま[\s\S]*MCSの記録は未確認です/);
  assert.match(content(await view.show(null, {project_id: null})), /対応付けていないか/);
  assert.ok(view.host.querySelector(".sheet-toolbar"), "the work beside it stays");
  const foreign = brief(now());
  foreign.data.now[0].project_id = 12;
  assert.doesNotMatch(content(await view.show(foreign)), /3\/10/, "another room's part rejects the answer");
});
const checkLate = () => withSheet(async view => {
  let release;
  const box = await view.show(brief(now({attention: [DISAGREE]})));
  view.answer = (kind, params) => kind === "hc/sheet-post" && params.message === 4 ? new Promise(resolve => {release = resolve;}) : undefined;
  const opening = view.open(box, "薬A");
  await settle();
  const row = box.querySelector(".now-entry");
  assert.match(content(row), /薬Aを飲んでいない/, "one report shows while the other is still read");
  view.current = false;
  release({patient_id: 7, mcs: LINK, data: {project_id: 11, message: {project_id: 11, message_id: 4, body_text: "遅れた原文", body_state: "full", source_revision: 1}}});
  await opening;
  assert.doesNotMatch(content(box), /遅れた原文|薬A|3\/10/, "another patient's turn leaves nothing of the old one");
  view.current = true;
  // One unreadable original leaves the other on screen; an edited one is not shown under the old value.
  let again = await view.show(brief(now({attention: [DISAGREE]})));
  view.answer = (kind, params) => {
    if (kind !== "hc/sheet-post") return undefined;
    if (params.message === 4) throw new Error("合成の切断");
    return {patient_id: 7, mcs: LINK, data: {project_id: 11, message: {project_id: 11, message_id: 5, body_text: "編集後", body_state: "full", source_revision: 2}}};
  };
  let read = content(await view.open(again, "薬A"));
  assert.match(read, /合成の切断[\s\S]*投稿が変わりました/);
  assert.doesNotMatch(read, /編集後/);
  view.answer = null;
  // The operator changes: the part is emptied even before the sheet is read again.
  view.hc.actor = 2;
  again.querySelector(".patient-now").refreshActorRead();
  assert.doesNotMatch(content(again), /薬A|3\/10/);
  view.hc.actor = 1;
  again = await view.show(brief(now({attention: [DISAGREE]})));
  view.answer = kind => kind === "hc/sheet-post" ? {patient_id: 7, mcs: {...LINK, project_id: 12}, data: {project_id: 11}} : undefined;
  await view.open(again, "薬A");
  assert.ok(view.lost.length, "a room that was unlinked takes the patient away");
  assert.doesNotMatch(content(again), /薬A|3\/10/);
});
// The history route takes no patient, so only the open room offers it. A sheet opens the originals, each through its link.
const checkNoHistory = () => withSheet(async view => {
  const box = await view.show(brief(now())), row = await view.open(box, "腰痛");
  assert.match(content(row), /腰痛 3\/10[\s\S]*腰痛 6\/10/);
  assert.doesNotMatch(content(row), /経過を見る/);
  assert.deepEqual(view.calls.map(([kind, {patient, project}]) => [kind, patient, project]),
    [["hc/sheet-post", 7, 11], ["hc/sheet-post", 7, 11]], "nothing is read past the patient's link");
});
const withRoom = (room, part, check) => withSheet(async view => {
  const panel = document.getElementById("panel-view");
  Object.assign(view.chat, {project: 11, openPatient: {project_id: 11, ...room}, panel: "states", panelPage: 0, countNotes: null});
  // Either room of a pair answers with the whole pair, under the room that was asked for.
  const history = (params, more) => ({project_id: params.project, ...room, state_item: params.state_item, snapshot: {generation_id: "a"},
    panel: {title: "経過", items: [], states: [{item: "pain", project_id: params.project, message_id: 2, source_revision: 1, quotes: ["以前の腰痛"]}],
      page: params.page || 0, pages: 2}, ...more});
  const overview = {project_id: 11, ...room, state_item: "overview", snapshot: {generation_id: "a"}, now: part,
    panel: {title: "患者の状態", items: [], empty: "記録なし", page: 0, pages: 1}};
  view.history = {};
  view.answer = (kind, params) => kind !== "panel" ? undefined : params.state_item === "overview" ? overview : history(params, view.history);
  try {
    await run("loadPanel()");
    await check(view, panel);
  } finally {
    panel.replaceChildren();
  }
});
const checkHistory = () => withRoom({}, [{project_id: 11, ...now()}], async (view, panel) => {
  const row = await view.open(panel, "腰痛"), toggle = button(row, "経過を見る");
  toggle.focus();
  await toggle.onclick();
  assert.match(content(row), /以前の腰痛/);
  assert.deepEqual(view.calls.filter(([kind, {state_item}]) => kind === "panel" && state_item !== "overview")
    .map(([, {project, section, state_item}]) => [project, section, state_item]), [[11, "states", "pain"]]);
  focusOn(toggle);
  const post = row.querySelector(".panel").querySelectorAll("button").find(node => node.textContent === "投稿を開く");
  post.focus();
  await post.onclick(); await settle();
  leaveDetail();
  focusOn(post, "the original closes back into the history");
  document.activeElement = document.body;
  await button(row, "次のページ").onclick();
  focusOn(row.querySelector(".panel").querySelector("h2"));
  await toggle.onclick();
  assert.ok(!row.querySelector(".panel"));
  view.history = {snapshot: {generation_id: "b"}, panel: {title: "新しい世代", items: []}};
  await toggle.onclick();
  assert.match(content(row), /記録が更新されました/);
  assert.doesNotMatch(content(row), /新しい世代/);
});
// The row of the second room asks for its own room, and an answer about another room is not drawn under it.
const checkPairedHistory = () => withRoom({project_ids: [11, 12]}, [{project_id: 11, ...now({rows: []})}, {project_id: 12, ...now()}], async (view, panel) => {
  const row = await view.open(panel, "腰痛"), toggle = button(row, "経過を見る");
  assert.deepEqual(view.calls.filter(([kind]) => kind === "evidence").map(([, {project}]) => project), [12, 12]);
  await toggle.onclick();
  assert.match(content(row), /以前の腰痛/);
  assert.equal(view.calls.at(-1)[1].project, 12);
  await toggle.onclick();
  for (const other of [{project_id: 11}, {project_ids: [11, 13]}]) {
    view.history = other;
    await toggle.onclick();
    assert.doesNotMatch(content(row), /以前の腰痛/);
    assert.match(content(row), /記録が更新されました/);
    await toggle.onclick();
  }
});
const checkReturn = () => withSheet(async view => {
  Object.assign(view.hc, {modules: {sample: {name: "sample", stateLinks: {pain: [["sample-timeline", "合成の年表を見る"]]}}}, meta: {modules: [{name: "sample"}]}});
  const part = now({attention: [concern("allergy_report", "アレルギーの記載", ["f3"], {item: null})]});
  let box = await view.show(brief(part));
  run("scroller()").scrollTop = 240;
  button(await view.open(box, "腰痛"), "合成の年表を見る").onclick();
  assert.deepEqual(view.moved.pop(), [7, "edit", "sample-timeline"]);
  run("scroller()").scrollTop = 0;
  document.activeElement = document.body;
  box = await view.show(brief(part));
  const row = box.querySelectorAll(".now-entry").find(node => content(node).includes("腰痛"));
  assert.equal(row.open, true, "back at the row that was left");
  focusOn(row.querySelector("summary"));
  assert.equal(run("scroller()").scrollTop, 240);
  button(await view.open(box, "アレルギー"), "登録済みのアレルギー・副作用歴を見る").onclick();
  assert.deepEqual(view.moved.pop(), [7, "edit", "allergies"]);
  const next = brief(part);
  next.data.snapshot.generation_id = "b";
  box = await view.show(next);
  assert.ok(!box.querySelector(".now-entry[open]"), "another generation starts from the top");
  run("scroller()").scrollTop = 0;
});
const checkRoomPanel = () => withSheet(async view => {
  const panel = document.getElementById("panel-view");
  Object.assign(view.chat, {project: 11, openPatient: {project_id: 11}, panel: "states", panelPage: 0, countNotes: null});
  const overview = more => ({project_id: 11, state_item: "overview", snapshot: {generation_id: "a"},
    panel: {title: "患者の状態", items: [], empty: "記録なし", page: 0, pages: 1}, ...more});
  view.answer = (kind, params) => params.state_item === "overview" ? overview() : undefined;
  await run("loadPanel()");
  const before = content(panel);
  assert.doesNotMatch(before, /患者のいま/);
  view.answer = (kind, params) => params.state_item === "overview" ? overview({now: [{project_id: 11, ...now({attention: [DISAGREE]})}]}) : undefined;
  await run("loadPanel()");
  assert.match(content(panel), /患者の状態[\s\S]*患者のいま[\s\S]*薬A[\s\S]*3\/10/);
  const row = await view.open(panel, "薬A");
  assert.match(content(row), /飲んだ[\s\S]*飲んでいない/);
  assert.ok(view.calls.every(([kind]) => ["panel", "evidence"].includes(kind)));
  view.chat.project = 12;
  await button(row, "経過を見る").onclick();
  assert.doesNotMatch(content(panel), /薬A|3\/10/, "the next room shows nothing of this one");
  // Two rooms are two series. Each keeps its own part, and one out of reach says so.
  Object.assign(view.chat, {project: 11, openPatient: {project_id: 11, project_ids: [11, 12]}});
  view.answer = () => overview({project_ids: [11, 12], now: [{project_id: 11, ...now()}]});
  await run("loadPanel()");
  assert.match(content(panel), /患者のいま（医療者側）[\s\S]*3\/10[\s\S]*患者のいま（患者側）[\s\S]*未確認/);
  view.answer = () => overview({project_ids: [11, 12], now: [{project_id: 13, ...now()}]});
  await run("loadPanel()");
  assert.doesNotMatch(content(panel), /3\/10/);
  panel.replaceChildren();
});
const checkPrevisit = () => withSheet(async view => {
  let part = now({attention: [DISAGREE]});
  view.answer = kind => kind === "hc/sheet-brief" ? brief(part) : undefined;
  const open = async () => {
    const box = run("previsitCheck")({patient_id: 7, name: "合成 花子"}, null, 11, () => view.current);
    view.host.replaceChildren(box);
    box.open = true; await box.ontoggle(); await settle();
    return box;
  };
  const box = await open();
  assert.match(content(box), /患者のいま[\s\S]*薬A[\s\S]*3\/10[\s\S]*要確認・食い違い/);
  assert.match(content(await view.open(box, "薬A")), /飲んだ[\s\S]*飲んでいない/);
  assert.doesNotMatch(content(box), /経過を見る/);
  view.answer = kind => {
    if (kind === "hc/sheet-post") throw Object.assign(new Error("合成の拒否"), {status: 403, code: "forbidden"});
  };
  await view.open(box, "腰痛");
  assert.doesNotMatch(content(box), /薬A|3\/10/, "a refusal empties the whole check");
  part = null;
  view.answer = kind => kind === "hc/sheet-brief" ? brief(part) : undefined;
  assert.doesNotMatch(content(await open()), /患者のいま/);
});
// A part that is not as agreed is named as unconfirmed. What was read beside it, and the cards below, stay on screen.
const unlike = (part, key, value) => {
  const copy = {...part, [key]: value};
  if (value === undefined) delete copy[key];
  return copy;
};
const rowWith = (box, label) => box.querySelectorAll(".now-entry, .now-fixed").find(node => content(node).includes(label));
const checkShapes = () => withSheet(async view => {
  const full = now({attention: [DISAGREE], pending: [{reason: "awaiting_analysis", count: 2}],
    plans: [{kind: "visit", item: null, label: "訪問・受診", at: null, precision: "unknown", passed: null, refs: ["f6"]}]});
  const parts = {attention: [/要確認・薬剤の注意（未確認）/, /薬A/], rows: [/いまの状態（未確認）/, /3\/10/],
    plans: [/予定（未確認）/, /訪問・受診/], pending: [/未反映（未確認）/, /解析待ち/]};
  for (const [key, [named]] of Object.entries(parts)) for (const value of [undefined, null, {}]) {
    const text = content(await view.show(brief(unlike(full, key, value))));
    assert.match(text, named, key);
    assert.match(text, /MCSの投稿で確認してください/);
    for (const [other, [, kept]] of Object.entries(parts)) (other === key ? assert.doesNotMatch : assert.match)(text, kept, `${other} without ${key}`);
    assert.match(content(view.host), /変化[\s\S]*この範囲で該当する記録は見つかりません/, "the MCS records below are still drawn");
  }
  let box = await view.show(brief(unlike(full, "sources", undefined)));
  assert.match(content(box), /原文との対応は未確認です[\s\S]*薬A[\s\S]*3\/10/);
  assert.match(content(await view.open(box, "薬A")), /投稿との対応がない/);
  // One row that cannot be trusted keeps its originals and loses its value. The next row is as it was.
  const pain = full.rows[0], broken = [["current", undefined], ["current", {...pain.current, observed_at: 20270102}], ["current", unlike(pain.current, "refs", undefined)],
    ["current", {...pain.current, text: 3}], ["previous", undefined], ["previous", {...pain.previous, observed_at: {}}], ["missing", undefined], ["label", undefined]];
  for (const [key, value] of broken) {
    box = await view.show(brief({...full, rows: [unlike(pain, key, value), full.rows[1]]}));
    const row = rowWith(box, "内容を確認できません");
    assert.ok(row, key);
    assert.doesNotMatch(content(row), /\d\/10|前回/, `${key}: no value is stated`);
    assert.match(content(box), /水分量[\s\S]*300 mL/);
    row.open = true;
    await row.ontoggle();
    assert.match(content(row), /腰痛 [36]\/10/, "the originals still open");
  }
  box = await view.show(brief({...full, rows: [null, full.rows[1]], attention: [null, unlike(DISAGREE, "refs", undefined), unlike(DISAGREE, "label", undefined), DISAGREE],
    plans: [null, unlike(full.plans[0], "refs", undefined)], pending: [null, ...full.pending]}));
  assert.match(content(box), /要確認（4件）[\s\S]*いまの状態（2件）[\s\S]*300 mL[\s\S]*予定（2件）[\s\S]*未反映（2件）[\s\S]*状況不明[\s\S]*解析待ちの投稿　2件/, "no row is lost");
  // A source with unreadable stamps still leads to its post.
  box = await view.show(brief({...full, sources: {...SOURCES, f4: source(4, {recorded_at: "x", received_at: {}})}}));
  assert.match(content(await view.open(box, "薬A")), /記録 不明[\s\S]*薬Aを飲んだ[\s\S]*薬Aを飲んでいない/);
  const odd = brief(full);
  for (const entries of [[null], [{...full}], {}]) {
    odd.data.now = entries;
    assert.match(content(await view.show(odd)), /この部屋の患者のいまは未確認です/);
    assert.match(content(view.host), /変化/);
  }
});
const checkRoomShapes = () => withRoom({project_ids: [11, 12]}, [null, {project_id: 11, ...unlike(now(), "attention", undefined)}, {project_id: 12, ...now({rows: null})}], async (_view, panel) => {
  assert.match(content(panel), /患者の状態[\s\S]*（医療者側）[\s\S]*要確認・薬剤の注意（未確認）[\s\S]*3\/10[\s\S]*（患者側）[\s\S]*いまの状態（未確認）/);
  assert.doesNotMatch(content(panel), /記録を表示できませんでした/, "the overview of states stays");
});
const checkSubjects = () => withSheet(async view => {
  const about = async subject => {
    const row = unlike(now().rows[0], "subject", subject), box = await view.show(brief(now({rows: [row], attention: [unlike(DISAGREE, "subject", subject)]})));
    return ["薬A", "安静時の腰痛"].map(label => content(rowWith(box, label)).match(/対象 (\S+)/)?.[1] ?? null);
  };
  for (const [subject, word] of [["patient", null], ["family", "家族"], ["other", "ほかの人"], ["unknown", "未確認"],
    ["roommate", "未確認"], ["constructor", "未確認"], ["", "未確認"], [null, "未確認"], [undefined, "未確認"]])
    assert.deepEqual(await about(subject), [word, word], `subject ${subject}`);
  // Only an edited or deleted post leaves nothing to say of the person. The subject of a withdrawn one is the server's finding.
  for (const [reasons, word] of [[["invalidated"], null], [["source_withdrawn"], "未確認"], [["invalidated", "source_withdrawn"], "未確認"]]) {
    const box = await view.show(brief(now({attention: reasons.map(reason => concern(reason, "薬A", [], {subject: "unknown"}))})));
    assert.equal(content(rowWith(box, "薬A")).match(/対象 (\S+)/)?.[1] ?? null, word, reasons.join());
  }
});
const checkComparison = () => withSheet(async view => {
  const current = seen("3/10", today, "10:30", ["f1"]), previous = seen("6/10", today, "07:30", ["f2"]);
  const said = async (...row) => content(rowWith(await view.show(brief(now({rows: [state("pain", "痛み", ...row)]}))), "痛み"));
  assert.match(await said(current, previous), /3\/10[\s\S]*前回 6\/10（07:30）/);
  for (const comparison of ["not_comparable", "someday", undefined, null]) {
    const text = await said(current, previous, {comparison});
    assert.match(text, /3\/10[\s\S]*比較不可/, comparison);
    assert.doesNotMatch(text, /前回|6\/10/, comparison);
  }
  assert.match(await said(current, null), /前回の記録は見つかりません/);
  for (const comparison of ["not_comparable", "someday", undefined])
    assert.match(await said(current, null, {comparison, missing: ["site"]}), /前回の値は未確定/, "an undecided one is not an absent one");
  const unread = await said(seen(null, today, "", ["f1"]), previous, {comparison: "not_comparable", missing: ["value"]});
  assert.match(unread, /値を読み取れていません[\s\S]*比較不可/);
  assert.doesNotMatch(unread, /6\/10/);
});
const checkUndecided = () => withSheet(async view => {
  const said = async (missing, refs) => {
    const box = await view.show(brief(now({rows: [state("pain", "痛み", seen("3/10", today, "", refs), null, {missing})]})));
    const row = rowWith(box, "痛み");
    if (refs.length) await view.open(box, "痛み");
    else assert.equal(row.className, "now-fixed");
    return content(row).match(/原文から決められない項目　(\S+)/)?.[1] ?? null;
  };
  for (const refs of [["f1"], []]) {
    assert.equal(await said(["site", "side", "clock"], refs), "部位・左右・時刻");
    assert.equal(await said(["posture", "value", "constructor", 4], refs), "その他の項目・値", "an unknown one is named once, never dropped");
    assert.equal(await said([], refs), null);
  }
});
const checkCorrected = () => withSheet(async view => {
  const fixed = seen("300 mL", today, "11:00", ["f3"], {corrected: true, correction_refs: ["f1", "f2", "f3"]});
  const box = await view.show(brief(now({rows: [state("nutrition", "水分量", fixed, null)]}))), row = rowWith(box, "水分量");
  assert.match(content(row), /300 mL[\s\S]*訂正/);
  assert.doesNotMatch(content(row), /訂正前/, "the closed row states only the corrected value");
  await view.open(box, "水分量");
  const [newest, before] = row.querySelectorAll(".now-source").reduce((kept, node) => {
    kept[content(node).includes("訂正前の記録") ? 1 : 0].push(content(node));
    return kept;
  }, [[], []]);
  assert.equal(newest.length, 1);
  assert.match(newest[0], /訂正します。300 mL/);
  assert.match(before.join("\n"), /腰痛 3\/10[\s\S]*腰痛 6\/10/, "each earlier version opens as an original");
  assert.equal(before.length, 2);
  const plain = await view.show(brief(now({rows: [state("nutrition", "水分量", {...fixed, correction_refs: undefined}, null)]})));
  assert.match(content(await view.open(plain, "水分量")), /訂正します/);
});
const checkUnknownWords = () => withSheet(async view => {
  const at = `${yesterday}T14:00:00+09:00`, plan = more => ({kind: "other", item: null, label: "用件", at, precision: "minute", passed: null, refs: ["f6"], ...more});
  for (const word of ["someday", "constructor", undefined, null, 4]) {
    const box = await view.show(brief(now({status: word, attention: [concern(word, "薬Z", ["f4"])], pending: [{reason: word, count: null}], plans: [plan({kind: word})],
      rows: [state("pain", "痛み", {...seen("3/10", yesterday, "10:30", ["f1"]), precision: word}, null)]})));
    assert.match(content(box), /患者のいまは未確認です/, word);
    assert.match(content(rowWith(box, "薬Z")), /要確認/);
    assert.match(content(rowWith(box, "痛み")), /3\/10[\s\S]*時点 未確認/);
    assert.doesNotMatch(content(rowWith(box, "痛み")), /10:30/, "a time of unknown precision is not put in order");
    assert.match(content(rowWith(box, "用件")), /予定・条件/);
    assert.match(content(box), /状況不明/);
  }
  for (const [kind, word] of [["visit", "予定"], ["other", "予定"], ["conditional", "条件付き"]])
    assert.ok(rowWith(await view.show(brief(now({plans: [plan({kind})]}))), "用件").querySelectorAll(".chip").some(node => node.textContent === word), kind);
  // An answer that says it read something and holds nothing is neither a finding nor an empty record.
  const bare = {rows: [], attention: [], plans: [], pending: []};
  let text = content(await view.show(brief(now({...bare, status: "ok"}))));
  assert.match(text, /患者のいまは未確認です/);
  assert.doesNotMatch(text, /見つかりません/);
  text = content(await view.show(brief(now({status: "empty"}))));
  assert.match(text, /患者のいまは未確認です[\s\S]*3\/10/);
  assert.match(content(await view.show(brief(now({...bare, status: "empty"})))), /該当する記録は見つかりません/);
});
const checkRooms = () => withRoom({project_ids: [11, 12]}, [{project_id: 11, ...now({attention: [DISAGREE]})}, {project_id: 12, ...now()}], async (_view, panel) => {
  const [medical, patient] = panel.querySelectorAll(".patient-now").map(box => box.querySelectorAll(".now-entry"));
  assert.deepEqual([medical.length, patient.length], [3, 2]);
  for (const row of medical) assert.match(content(row.querySelector("summary")), /医療者側/);
  for (const row of patient) assert.match(content(row.querySelector("summary")), /患者側/);
});
// The server's own answers. Every one of them is read as it is meant: nothing agreed is called unconfirmed.
const ownChips = row => row.querySelector(".state-lines").querySelectorAll(".chip").map(node => node.textContent);
const sourceTexts = row => row.querySelectorAll(".now-source").map(content);
const checkServerAnswers = () => withSheet(async view => {
  const shown = name => view.show(brief(ANSWERS[name]));
  for (const name of Object.keys(ANSWERS).filter(key => key !== "paired_history")) {
    const text = content(await shown(name));
    assert.doesNotMatch(text, /内容を確認できません|この区分は未確認|原文との対応は未確認|時点 未確認|項目 未確認|対象 未確認|状況不明/, name);
  }
  assert.match(content(await shown("plain")), /腰痛（安静時・NRS）[\s\S]*3\/10[\s\S]*10:00[\s\S]*前回 6\/10（[^）]*07:30）/);
  assert.match(content(await shown("wish")), /家族の希望・不安[\s\S]*対象 家族[\s\S]*値を読み取れていません/);
  assert.match(content(await shown("valueless")), /食事・水分（昼食）[\s\S]*値を読み取れていません[\s\S]*前回の記録は見つかりません/);
  assert.match(content(await shown("plans")), /予定（3件）[\s\S]*14:00[\s\S]*実施は未確認です[\s\S]*日時不明[\s\S]*合成薬A[\s\S]*条件付き/);
  let box = await shown("empty");
  assert.match(content(box), /この範囲で該当する記録は見つかりません/);
  assert.doesNotMatch(content(box), /未確認/);
  box = await shown("unavailable");
  assert.equal(content(box).match(/患者のいまは未確認です/g).length, 1, "said once");
  assert.match(content(box), /要確認（1件）[\s\S]*編集・削除された記録[\s\S]*未反映（1件）/);
  box = await shown("lost");
  assert.match(content(box), /痛み[\s\S]*根拠の投稿が編集・削除済み[\s\S]*直近の値は未確認[\s\S]*前回 6\/10/);
  // The revision of every source is the post's present one, so a corrected value and what it replaced both open.
  box = await shown("corrected");
  const corrected = await view.open(box, "腰痛");
  assert.deepEqual(ownChips(corrected), ["訂正"]);
  assert.equal(sourceTexts(corrected).length, 2);
  assert.match(sourceTexts(corrected)[1], /^\s*訂正前の記録　[^（]*07:30[\s\S]*腰痛 3\/10/);
  assert.doesNotMatch(content(corrected), /投稿が変わりました|訂正前の記録（/);
});
// A withdrawn post is named and never opened, neither as its own row nor under another reason of the same matter.
const checkWithdrawn = () => withSheet(async view => {
  const row = await view.open(await view.show(brief(ANSWERS.withdrawn)), "腰痛");
  assert.deepEqual(ownChips(row), ["根拠の取消し", "関係未確認"]);
  assert.deepEqual(view.calls.map(([, {message}]) => message), [1], "only the record that still stands is read");
  assert.match(sourceTexts(row)[0], /関係未確認/);
  for (const reason of ["source_withdrawn", "invalidated"]) {
    const box = await view.show(brief(now({attention: [concern(reason, "薬A", ["f4"]), concern("conflicting", "薬B", ["f4", "f5"])]})));
    assert.equal(rowWith(box, "薬A").className, "now-fixed", "no way into what was taken back");
    view.calls.length = 0;
    await view.open(box, "薬B");
    assert.deepEqual(view.calls.map(([, {message}]) => message), [5]);
  }
});
// What was taken back is not opened from a value or a plan that still cites it, whichever reason names it.
const checkWithdrawnElsewhere = () => withSheet(async view => {
  const visit = (label, refs) => ({kind: "visit", item: null, label, at: today, precision: "day", passed: false, refs});
  for (const reason of ["source_withdrawn", "invalidated"]) {
    const box = await view.show(brief(now({attention: [concern(reason, "薬A", ["f1", "f4"])], rows: [
      state("pain", "痛み", seen("3/10", today, "10:30", ["f1", "f2"]), seen("6/10", today, "07:30", ["f4"])),
      state("nutrition", "水分量", seen("300 mL", today, "11:00", ["f3"], {corrected: true, correction_refs: ["f4", "f3"]}), null),
      state("sleep", "睡眠", seen("5時間", today, null, ["f4"]), null), {label: "読めない行", current: {refs: ["f4", "f5"]}}],
      plans: [visit("訪問", ["f1", "f6"]), visit("受診", ["f4"])]})));
    for (const [label, posts] of [["痛み", [2]], ["水分量", [3]], ["読めない行", [5]], ["訪問", [6]]]) {
      view.calls.length = 0;
      await view.open(box, label);
      assert.deepEqual(view.calls.map(([, {message}]) => message), posts, `${reason}: ${label}`);
    }
    for (const label of ["睡眠", "受診"]) assert.equal(rowWith(box, label).className, "now-fixed", `${reason}: ${label}`);
  }
});
// Reports that disagree can still leave a value of the same record standing. It says so, as does a last value.
const checkDisputed = () => withSheet(async view => {
  let box = await view.show(brief(ANSWERS.disputed));
  assert.deepEqual(ownChips(rowWith(box, "合成薬Aの残薬")), ["相反する報告"]);
  const row = await view.open(box, "時点不明");
  assert.deepEqual(row.querySelectorAll(".now-source").map(node => node.querySelector("strong").textContent),
    ["相反する報告", "相反する報告", "時点不明"], "each original under the reason that cites it");
  box = await view.show(brief(ANSWERS.reported_twice));
  assert.match(content(rowWith(box, "合成薬Aの使用")), /前回 使用あり（[^）]*・相反する報告）/);
  assert.deepEqual(ownChips(rowWith(box, "合成薬Aの使用")), [], "the value of the day after is not disputed");
});
const checkStrictFlags = () => withSheet(async view => {
  for (const word of ["false", 1, {}]) {
    const odd = refs => seen("3/10", yesterday, "10:30", refs, {corrected: word});
    const box = await view.show(brief(now({rows: [state("pain", "痛み", odd(["f1"]), odd(["f2"]))],
      plans: [{kind: "visit", item: null, label: "訪問・受診", at: yesterday, precision: "day", passed: word, refs: ["f6"]}]})));
    assert.doesNotMatch(content(box), /訂正|実施は未確認/);
  }
  const note = async part => (await view.show(brief(now(part)))).querySelector(".patient-now").querySelectorAll("p")[0];
  assert.equal((await note({status: "empty"})).className, "state-note", "an empty answer that holds rows is not a quiet one");
  assert.equal((await note({status: "empty", rows: []})).className, "hc-quiet");
});
// The server joins the histories of a pair. Each group then names its room.
const checkPairedNames = () => withRoom({project_ids: [11, 12]}, [{project_id: 11, ...now({rows: []})}, {project_id: 12, ...now()}], async (view, panel) => {
  view.history = {panel: ANSWERS.paired_history};
  const row = await view.open(panel, "腰痛");
  await button(row, "経過を見る").onclick();
  assert.match(content(row.querySelector(".panel")), /医療者側 · 痛み[\s\S]*医療者側の記録[\s\S]*患者側 · 痛み[\s\S]*患者側の記録/);
});

module.exports = [
  collected("patient now reads the server's own answers", checkServerAnswers),
  collected("patient now opens nothing that was withdrawn", checkWithdrawn),
  collected("patient now opens nothing withdrawn from a value or a plan", checkWithdrawnElsewhere),
  collected("patient now names a disputed value", checkDisputed),
  collected("patient now takes only true as a flag", checkStrictFlags),
  collected("patient now names the rooms of a joined history", checkPairedNames),
  collected("patient now examples on the sheet", checkExamples),
  collected("patient now attention, pending and unfinished readings", checkAttention),
  collected("patient now absent, failed and unlinked", checkWithout),
  collected("patient now late answers and lost access", checkLate),
  collected("patient now offers no unlinked history on the sheet", checkNoHistory),
  collected("patient now history in its row", checkHistory),
  collected("patient now history of the second room", checkPairedHistory),
  collected("patient now returns from another screen", checkReturn),
  collected("patient now in the MCS records", checkRoomPanel),
  collected("patient now before a visit", checkPrevisit),
  collected("patient now opens what was corrected", checkCorrected),
  collected("patient now keeps words it does not know", checkUnknownWords),
  collected("patient now names the room of every row", checkRooms),
  collected("patient now names every undecided item", checkUndecided),
  collected("patient now compares only what the server compared", checkComparison),
  collected("patient now names whose record it is", checkSubjects),
  collected("patient now incomplete answers", checkShapes),
  collected("patient now incomplete answers in the MCS records", checkRoomShapes),
];
