"use strict";
// Visit maps, route plans and offline map updates.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, listeners, document, sandbox, content, find, button, tick, settle, reply} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const routeDay = "2099-04-02";
const routeVisit = (id, more = {}) => ({visit_id: id, key: "p-" + id, reason: "missing", patient_id: id, patient_name: "合成 " + id,
  kind: "pharmacy.home_visit", start_time: null, time_confirmed: false, conflict: null, ...more});
const routeStopRow = (id, more = {}) => ({id, key: "p-" + id, visit_id: id, visit_ids: [id], visits: 1, patient_id: id,
  patient_name: "合成 " + id, kinds: ["pharmacy.home_visit"], start_time: "10:00", time_confirmed: false, arrival: "10:00",
  car_arrival: "09:55", finish: "10:30", leave: "10:35", travel_seconds: 170, walk_seconds: 0, wait_seconds: 300,
  service_seconds: 1800, ...more});
const routePlan = more => ({date: routeDay, staff_id: 2, version: "v1", mode: "roads", ready: true, targets: 1, placed: 1,
  departure: "09:50", return_at: "10:40", stops: [routeStopRow(21)], legs: [], choices: [routeStopRow(21)], excluded: [],
  unlocated: [], unscheduled: [], invalid_round_visits: [], map: {items: []}, changes: [], can_apply: false, blocked: false,
  totals: {elapsed_seconds: 28980, travel_seconds: 170, walk_seconds: 0, service_seconds: 1800, wait_seconds: 300,
    break_seconds: 0, blocked_seconds: 0, distance_m: 1200}, ...more});
const routeError = code => Object.assign(new Error("合成の失敗"), {code, fields: []});
// ``answer`` stands in for the server. Every request is kept as sent.
async function withRouteScreen(answer, body) {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home}, hiddenBefore = document.hidden;
  const saved = {hcPost: sandbox.hcPost, visitDrawing: sandbox.visitDrawing, visitPlaceEditor: sandbox.visitPlaceEditor,
    reviewAction: sandbox.reviewAction, setScreen: sandbox.setScreen, readPatientRows: sandbox.readPatientRows,
    changeScheduleDay: sandbox.changeScheduleDay, fail: sandbox.fail}, focused = document.activeElement;
  const requests = [], editors = [];
  try {
    Element.prototype.reportValidity = () => true;
    Object.assign(home, {enabled: true, visitMap: true, routes: true, actor: 2, scope: "all", resident: false, routeState: "ready",
      staff: [{staff_id: 2, name: "合成 担当", qualifications: ["pharmacy.pharmacist"], active: true},
        {staff_id: 9, name: "合成 退職", qualifications: [], active: false}],
      meta: {...home.meta, modules: [{name: "pharmacy"}], qualifications: {}, roles: {}, meeting_kinds: {},
        visit_kinds: {"pharmacy.home_visit": "訪問", "pharmacy.task.collection": "集金"}}});
    sandbox.visitDrawing = () => ({draw() {}, edit: () => false, clear() {}});
    sandbox.visitPlaceEditor = (place, actions) => {editors.push(actions); return new Element("section");};
    sandbox.hcPost = async (op, params, options) => {
      requests.push([op, JSON.parse(JSON.stringify(params))]);
      return answer(op, params, requests.filter(([name]) => name === op).length, options?.signal);
    };
    const card = run("routeCard")(routeDay), {panel} = card;
    panel.open = true;
    await panel.ontoggle();
    await body({run, home, card, panel, requests, editors, sent: op => requests.filter(([name]) => name === op).map(([, p]) => p),
      find: label => panel.querySelectorAll("button").find(b => content(b).includes(label))});
  } finally {
    delete Element.prototype.reportValidity;
    document.hidden = hiddenBefore;
    Object.assign(home, before);
    if (!Object.hasOwn(before, "dayStaff")) delete home.dayStaff;
    for (const [key, value] of Object.entries(saved)) sandbox[key] = value;
    document.activeElement = focused;
  }
}
const routeMap = (more = {}) => ({state: "ready", origin: [135, 34], map_version: "m1", roads: [],
  items: [1, 2, 3].map(id => ({key: "p-" + id, facility: false, status: "missing", position: null, visits: 1, people: 1, absent: 0})), ...more});

async function checkRouteTrialFailures() {
  let reply = () => routePlan();
  await withRouteScreen((op, params, turn) => op === "route.map" ? routeMap() : reply(turn), async ({home, card, panel, sent}) => {
    await card.pick(2);
    const form = panel.querySelector(".route-form"), result = panel.querySelector(".route-result");
    const calculate = () => form.onsubmit({preventDefault() {}});
    await calculate();
    assert.ok(panel.querySelector(".route-order-box"));
    // Reordering submits a different form. It must still check the original times before routing.
    const timing = form.querySelector(".map-times"), reorder = panel.querySelector(".route-order-box").querySelector("form");
    const startBreak = timing.querySelector('[name="break_start"]'), endBreak = timing.querySelector('[name="break_end"]');
    startBreak.value = "12:10";
    startBreak.dispatchEvent({type: "input"});
    timing.open = false;
    await reorder.onsubmit({preventDefault() {}});
    assert.equal(sent("route.plan").length, 1, "a missing end must not start another calculation");
    assert.ok(timing.open);
    assert.equal(document.activeElement, endBreak);
    assert.equal(endBreak.getAttribute("aria-invalid"), "true");
    assert.match(content(document.getElementById(endBreak.getAttribute("aria-describedby"))), /休憩終了を指定/);
    button(timing, "休憩の指定を解除").click();
    assert.equal(startBreak.value, "");
    assert.equal(endBreak.value, "");
    assert.equal(endBreak.getAttribute("aria-invalid"), null);
    for (const [code, text] of [["route_busy", /ほかのルートを計算中/], ["payload_too_large", /絞り込んで/],
      ["outcome_unknown", /計算結果を受け取れませんでした。もう一度計算してください/], [undefined, /読み込めませんでした/]]) {
      reply = () => {throw routeError(code);};
      await calculate();
      assert.match(content(result), text);
      assert.doesNotMatch(content(result), /保存/);
      assert.ok(panel.querySelector(".route-order-box"), String(code) + " keeps the order");
      assert.ok(panel.querySelector(".map-target"), String(code) + " keeps the map list");
      assert.equal(form.querySelector("button").disabled, false);
    }
    // The same request continues, and at most six more times.
    let start = sent("route.plan").length;
    reply = turn => {if (turn - start < 3) throw routeError("route_timeout"); return routePlan();};
    await calculate();
    const turns = sent("route.plan").slice(start);
    assert.equal(turns.length, 3);
    assert.deepEqual(turns[2], turns[0]);
    assert.match(content(result), /10:40 帰着予定/);
    start = sent("route.plan").length;
    const notes = [];
    reply = () => {notes.push(content(result)); throw routeError("route_timeout");};
    await calculate();
    assert.equal(sent("route.plan").length - start, 7);
    assert.match(notes[1], /道路を調べています（続き 1回目）/);
    assert.match(notes[6], /続き 6回目/);
    assert.match(content(result), /時間内に終わりませんでした。もう一度押すと続きから計算します/);
    assert.ok(panel.querySelector(".route-order-box"));
    // A changed condition stops the continuation.
    start = sent("route.plan").length;
    reply = () => {form.querySelector("input").oninput(); throw routeError("route_timeout");};
    await calculate();
    assert.equal(sent("route.plan").length - start, 1);
    assert.match(content(result), /再計算後に反映/);
    // So does another operator, and then nothing of the old one stays.
    start = sent("route.plan").length;
    reply = () => {home.actor = 99; throw routeError("route_timeout");};
    await calculate();
    assert.equal(sent("route.plan").length - start, 1);
    assert.equal(panel.querySelector(".map-target"), null);
    home.actor = 2;
    for (const code of ["project_not_allowed", "not_qualified", "actor_required", "version_conflict"]) {
      await card.pick(2);
      reply = () => routePlan();
      await calculate();
      assert.ok(panel.querySelector(".route-order-box"));
      reply = () => {throw routeError(code);};
      await calculate();
      assert.equal(panel.querySelector(".route-order-box"), null, code + " clears the order");
      assert.equal(panel.querySelector(".map-target"), null, code + " clears the map list");
    }
    // Someone who has left keeps their own visits on the map, without a calculation.
    await card.pick(9);
    assert.equal(sent("route.map").at(-1).staff, 9);
    assert.match(content(panel.querySelector(".map-tools").querySelector("select")), /合成 退職（非稼働）/);
    assert.equal(form.querySelector("button").disabled, true);
    assert.match(content(form), /非稼働の職員の予定は、地図だけを表示します/);
    await card.pick("none");
    assert.equal(sent("route.map").at(-1).staff, "none");
    await card.pick("all");
    assert.equal(sent("route.map").at(-1).staff, null);
  });
}

async function checkRouteExclusions() {
  const run = code => vm.runInContext(code, sandbox), label = run("travelLabel");
  assert.deepEqual([28980, 170, 30, 0, 3600, 1800].map(label), ["8時間3分", "約3分", "1分未満", "0分", "1時間", "30分"]);
  const reasons = run("Object.keys(ROUTE_REASON)");
  assert.ok(reasons.includes("manual_destination"));
  for (const reason of reasons) assert.match(run("routeExclusion")(routeVisit(1, {reason})).why, /。.+。$/);
  const home = run("hc"), meta = home.meta;
  home.meta = {...meta, visit_kinds: {}};
  try {routeExclusionRows(run); routeLunchRows(run);} finally {home.meta = meta;}
}
function routeLunchRows(run) {
  const {timing, lunch, times, values, explain, editBreak, check} = run("routeTiming")("near_stop");
  assert.match(content(timing), /12:00〜13:00[\s\S]*直前の訪問先付近/);
  assert.equal(lunch.parentNode.hidden, true);
  assert.deepEqual({...values()}, {}, "the server decides the fallback for this office");
  times[2].value = "12:15";
  times[2].dispatchEvent({type: "input"});
  assert.ok(times[3].required && !lunch.parentNode.hidden);
  button(timing, "13:15までの1時間にする").click();
  assert.equal(times[3].value, "13:15");
  assert.match(content(timing.querySelector("summary")), /12:15〜13:15/);
  assert.equal(check(), true);
  const custom = {break_start: "12:15", break_end: "13:15"};
  assert.deepEqual({...values()}, {...custom, lunch_return: true});
  lunch.checked = false;
  assert.deepEqual({...values()}, custom);
  lunch.checked = true;
  explain("shift_return", true);
  assert.deepEqual({...values()}, custom, "manual leg durations do not include a separate return trip");
  assert.ok(lunch.disabled);
  explain("shift_return");
  assert.match(content(timing), /休憩時間をずらして事業所に戻ります/);
  times[3].value = "12:45";
  assert.equal(check(), true, "an explicitly requested duration is retained");
  assert.match(content(timing), /30分/);
  times[0].value = "12:30"; times[1].value = "12:00";
  assert.equal(check(), false);
  assert.equal(document.activeElement, times[1]);
  times[1].value = "15:00";
  assert.equal(check(), false);
  assert.equal(document.activeElement, times[2]);
  times[0].value = "09:00"; times[3].value = "15:01";
  assert.equal(check(), false);
  assert.equal(document.activeElement, times[3]);
  times[0].value = times[1].value = "";
  times[2].value = "23:30";
  times[2].dispatchEvent({type: "input"});
  assert.doesNotMatch(content(timing), /00:30/);
  for (const input of times.slice(2)) input.value = "";
  times[3].dispatchEvent({type: "input"});
  assert.ok(!times[2].required && lunch.parentNode.hidden);
  assert.deepEqual({...values()}, {});
  const result = new Element("div"), table = run("routeTable"), chosen = [];
  const rest = {start: "12:15", end: "13:15", after_stop: 1, automatic: true, location: "office"};
  const plan = routePlan({break_info: rest, stops: [routeStopRow(1), routeStopRow(2, {arrival: "14:00"})],
    legs: [{to: 1}, {to: "lunch", departure: "12:00", arrival: "12:10", travel_seconds: 600}, {to: 2, departure: "13:15"}]});
  table(result, plan, (...args) => chosen.push(args));
  const rows = result.querySelector(".route-list").children;
  assert.equal(rows.length, 2, "the break is not numbered as a visit");
  assert.match(content(rows[0].querySelector(".route-break")), /昼休憩[\s\S]*12:15〜13:15[\s\S]*時間を調整[\s\S]*12:10 事業所着[\s\S]*13:15 再出発/);
  rows[1].querySelector(".map-link").onclick();
  assert.deepEqual(chosen, [["p-2", 2]]);
  assert.match(content(run("routeBreakRow")({...plan, legs: [], break_info: {...rest, location: "stop"}})), /1番の付近/);
  table(result, routePlan({break_info: {...rest, after_return: true}}), () => {});
  assert.equal(result.querySelector(".route-list").querySelector(".route-break"), null);
  assert.match(content(result.querySelector(".route-break")), /帰着後の昼休憩[\s\S]*時間には含みません/);
  const stops = [routeStopRow(1), routeStopRow(2), routeStopRow(3, {key: "p-2"})];
  table(result, routePlan({ready: false, break_unavailable: true, targets: 3, placed: 3, stops}), () => {},
    {editBreak, previous: routePlan({stops: [stops[0], stops[2], stops[1]]})});
  const missing = result.querySelector(".route-break-missing");
  assert.match(content(missing), /1時間の昼休憩を確保できません/);
  assert.doesNotMatch(content(result), /一部を除外|帰着後の昼休憩/);
  assert.match(content(result), /3件中3件・2か所[\s\S]*順番が変わった地点 1か所/);
  assert.equal(result.querySelector(".route-list").children.length, 3);
  missing.querySelector("button").onclick();
  assert.equal(timing.open, true);
  assert.equal(document.activeElement, times[2]);
  assert.deepEqual({...values()}, {}, "editing the lunch time does not choose a time automatically");
}
function routeExclusionRows(run) {
  const result = new Element("div"), table = run("routeTable");
  const clash = routeVisit(31, {reason: "window", start_time: "10:15", time_confirmed: true,
    conflict: {type: "visit", name: "合成 21", start_time: "10:00"}});
  const meeting = routeVisit(32, {reason: "availability", conflict: {type: "commitment"}});
  const collect = routeVisit(33, {key: null, reason: "manual_destination"});
  table(result, routePlan({stops: [routeStopRow(21, {outside_preference: true})], excluded: [collect, clash, meeting]}),
    () => {}, {fixes: [clash]});
  const text = content(result);
  assert.ok(text.indexOf("次の1件を直すと反映できます") < text.indexOf("帰着予定"), "what to fix comes before the timetable");
  assert.match(text, /ほかに試算に含めていない訪問　2件/);
  const rows = result.querySelectorAll(".map-unplaced").flatMap(list => list.children).map(content);
  assert.equal(rows.length, 3);
  assert.match(rows[0], /合成 31（患者ID 31）[\s\S]*10:15（連絡済み）[\s\S]*10:00 の訪問（合成 21）と重なります。/);
  assert.match(rows[1], /訪問先を自動で決めない用件です/);
  assert.doesNotMatch(rows[1], /地図で見る|位置を確認する/);
  assert.match(rows[2], /会議・予定と重なります/);
  const shared = run("routeExclusionList")([1, 2].map(id => routeVisit(id, {key: "f-9", reason: "absent"})), () => {});
  assert.equal(shared.children.length, 1);
  assert.match(content(shared), /合成 1（患者ID 1）、合成 2（患者ID 2）[\s\S]*（2件）/);
  assert.match(content(result.querySelector(".route-stop")), /希望の時間帯の外/);
  const journey = result.querySelector(".route-stop").querySelector(".route-journey");
  assert.equal(journey.open, true, "keep the times visible when there is only one stop");
  assert.equal(content(journey.querySelector("summary")), "移動 約3分");
  assert.equal(content(journey.querySelector(".route-leg")), "到着 09:55　出発 10:35");
  assert.match(content(journey), /待機 5分　訪問 30分　終了 10:30/);
  assert.equal(button(result, "全件の内訳を開く"), null);
  assert.match(content(result.querySelector(".route-more")), /時間の内訳/);
  const [totals] = run("routeTotals")({totals: {elapsed_seconds: 2221, travel_seconds: 1321}});
  assert.match(content(totals), /出発から帰着まで\s+約38分[\s\S]*車移動\s+約22分/);
  // The next attempt starts from this plan, followed by what did not fit, by time.
  const jobs = [routeStopRow(1, {start_time: "15:00"}), routeStopRow(2, {start_time: null}), routeStopRow(3), routeStopRow(4, {start_time: "09:00"})];
  const editor = run("routeOrderEditor")(routePlan({choices: jobs, stops: [jobs[2]]}), {}, () => {}, () => {});
  const order = editor.querySelectorAll(".map-order-row").map(content);
  assert.deepEqual(order.map(row => row.match(/患者ID (\d)/)[1]), ["3", "4", "1", "2"]);
  assert.deepEqual(order.map(row => /前回は入らず/.test(row)), [false, true, true, true]);
}

async function checkRoutePlaces() {
  let map = () => routeMap({state: "manual", origin: null}), place = params => ({key: params.target, version: "seen"});
  let write = () => ({ok: true});
  await withRouteScreen((op, params) => op === "route.map" ? map() : op === "route.location" ? place(params) :
    op === "route.location.save" ? write() : routePlan(), async ({home, card, panel, editors, find, requests}) => {
    const status = () => content(panel.querySelector(".map-status"));
    const guide = () => content(panel.querySelector(".route-guide"));
    assert.match(guide(), /事業所の位置を登録[\s\S]*事業所周辺の地図を取得[\s\S]*訪問先の位置を確認（残り3か所）/);
    assert.match(guide(), /管理者に設定を依頼してください/);
    assert.match(guide(), /「移動時間を手入力」で試算できます/);
    assert.equal(find("設定を開く"), undefined);
    Object.assign(home, {resident: false, officeWide: true, readOnly: false});
    home.staff[0].admin = true;
    await find("更新").onclick();
    const moved = [];
    sandbox.setScreen = async (key, options) => {moved.push([key, options.section]);};
    await find("設定を開く").onclick();
    assert.deepEqual(moved, [["office", "settings"]]);
    map = () => routeMap();
    await find("更新").onclick();
    assert.equal(panel.querySelector(".route-setup"), null);
    // A read that fails is not a save, and the list stays.
    place = () => {throw routeError("outcome_unknown");};
    await find("次の未確認へ（残り3か所）").onclick();
    assert.match(status(), /読み込めませんでした/);
    assert.doesNotMatch(status(), /保存|登録/);
    assert.equal(panel.querySelectorAll(".map-target").length, 3);
    place = params => ({key: params.target, version: "seen"});
    await find("次の未確認へ").onclick();
    assert.equal(requests.at(-1)[1].target, "p-2", "the next one follows the place just visited");
    assert.equal(editors.at(-1).picking(null), false, "the editor learns when the map cannot be tapped");
    // An input that can be sent again is kept with the reason beside it.
    write = () => {throw routeError("synthetic_unknown");};
    await editors.at(-1).save({purpose: "entrance"});
    assert.match(content(panel.querySelector(".map-place-wrap")), /入力した内容は残しています/);
    write = () => ({ok: true});
    const list = panel.querySelector(".map-targets");
    list.scrollTop = 40;
    map = () => {const data = routeMap(); data.items[1].position = [135, 34]; return data;};
    await editors.at(-1).save({purpose: "entrance"});
    assert.match(status(), /^位置を登録しました。3地点/);
    assert.equal(list.scrollTop, 40);
    assert.equal(document.activeElement, find("次の未確認へ（残り2か所）"));
    await find("次の未確認へ").onclick();
    assert.equal(requests.at(-1)[1].target, "p-3");
    map = () => {throw routeError("outcome_unknown");};
    await editors.at(-1).save({purpose: "entrance"});
    assert.match(status(), /^位置を登録しました。読み込めませんでした/, "a saved place is still reported as saved");
    // Changing tabs hides the panel and drops its map. A returning reader gets a fresh map.
    map = () => routeMap();
    await withRouteVisibility(panel, async visibility => {
      await visibility(true);
      assert.equal(panel.children[2].hidden, true);
      assert.equal(panel.querySelector(".map-target"), null);
      await visibility(false);
      assert.equal(panel.children[2].hidden, false);
      assert.match(status(), /画面を離れたため、地図と試算を消しました/);
      assert.ok(panel.querySelector(".map-target"));
    });
  });
}

// A place this person only goes along to is on the map, but no route stops there: it is not waiting to be confirmed.
async function checkRouteCompanionPlaces() {
  const along = extra => {
    const data = routeMap({state: "manual", origin: null});
    Object.assign(data.items[0], {visits: 1, joined: 1});
    Object.assign(data.items[1], {visits: 2, joined: 1});
    Object.assign(data.items[2], {visits: 1}, extra);
    return data;
  };
  let map = () => along();
  await withRouteScreen((op, params) => op === "route.map" ? map() : {key: params.target, version: "seen"}, async ({panel, find, requests}) => {
    const guide = () => content(panel.querySelector(".route-guide"));
    assert.equal(panel.querySelectorAll(".map-target").length, 3);
    assert.match(guide(), /訪問先の位置を確認（残り2か所）/);
    await find("次の未確認へ（残り2か所）").onclick();
    assert.equal(requests.at(-1)[1].target, "p-2", "the first one a route stops at");
    map = () => {const data = along({position: [135, 34]}); data.items[1].position = [135, 34]; return data;};
    await find("更新").onclick();
    assert.match(guide(), /訪問先の位置を確認\s*済み/);
    assert.equal(find("次の未確認へ"), undefined);
  });
}

async function withRouteVisibility(panel, body) {
  const known = {MutationObserver: sandbox.MutationObserver, addEventListener: sandbox.addEventListener};
  const count = (listeners.visibilitychange ||= []).length;
  try {
    sandbox.MutationObserver = class {observe() {} disconnect() {}};
    sandbox.addEventListener = () => {};
    await panel.ontoggle();
    await body(hidden => {document.hidden = hidden; return listeners.visibilitychange[count]();});
  } finally {
    panel.open = false;
    panel.ontoggle();
    listeners.visibilitychange.length = count;
    for (const [key, value] of Object.entries(known)) {
      if (value === undefined) delete sandbox[key]; else sandbox[key] = value;
    }
  }
}

const routeCandidates = params => ({date: params.date, staff_id: 2, activities: ["pharmacy.task.collection"], history: [], commitments: [],
  items: [], missing: [], unassigned: [], target: 8, work_start: "09:00", work_end: "18:00"});
async function openRouteDraft({panel, find}) {
  find("自動提案・緊急訪問").onclick();
  const criteria = panel.querySelector(".suggest-criteria");
  for (const input of criteria.querySelectorAll("input").filter(i => i.type === "number")) input.valueAsNumber = Number(input.value);
  await criteria.onchange();
  const form = panel.querySelector(".suggest-form");
  return {form, make: form.querySelector(".button-primary"), propose: () => form.onsubmit({preventDefault() {}}),
    mode: form.querySelectorAll("select").find(s => s.options.some(o => o.value === "estimate"))};
}

async function checkRouteReadCancellation() {
  const previous = sandbox.AbortController;
  let hold, pending;
  function answer(op, params, turn, signal) {
    if (op === hold) return new Promise(resolve => {pending = {signal, resolve};});
    if (op === "route.map") return routeMap();
    if (op === "route.candidates") return routeCandidates(params);
    throw new Error(op);
  }
  async function interrupt(op, launch, change, late) {
    hold = op; pending = null;
    const request = launch();
    await settle();
    assert.equal(pending.signal.aborted, false, op);
    hold = null;
    await change();
    assert.equal(pending.signal.aborted, true, op);
    pending.resolve(late);
    await request;
    await settle();
  }
  try {
    sandbox.AbortController = AbortController;
    await withRouteScreen(answer, async view => {
      const {card, panel, find, editors} = view;
      const refresh = () => card.pick(2);
      await interrupt("route.map", refresh, refresh, routeMap({items: []}));
      assert.equal(panel.querySelectorAll(".map-target").length, 3);
      await interrupt("route.location", () => find("次の未確認へ").onclick(), refresh, {key: "p-1"});
      assert.equal(editors.length, 0);
      const trial = panel.querySelector(".route-form");
      await interrupt("route.plan", () => trial.onsubmit({preventDefault() {}}),
        () => trial.querySelector("input").oninput(), routePlan());
      assert.equal(panel.querySelector(".route-order-box"), null);
      await interrupt("route.candidates", () => find("自動提案・緊急訪問").onclick(),
        () => find("地図・訪問順の試算").onclick(), routeCandidates({date: routeDay}));
      assert.equal(panel.querySelector(".suggest-form"), null);
      const draft = await openRouteDraft(view);
      await interrupt("route.suggest", draft.propose, () => draft.form.onchange(), routePlan());
      assert.equal(panel.querySelector(".route-list"), null);
      assert.equal(draft.make.disabled, false);
    });
  } finally {
    if (previous === undefined) delete sandbox.AbortController; else sandbox.AbortController = previous;
  }
}

async function checkRouteSelection() {
  const fresh = id => ({patient_id: id, name: "合成 " + id, runout: routeDay, day: routeDay, source: "entered_end"});
  const data = {...routeCandidates({date: routeDay}), items: [fresh(1), fresh(2), fresh(3)],
    unassigned: [routeVisit(4, {can_prioritize: true}), routeVisit(5, {can_prioritize: false})]};
  await withRouteScreen(op => op === "route.map" ? routeMap() : op === "route.candidates" ? data : routePlan(), async view => {
    const {panel, run, sent} = view, {form, propose} = await openRouteDraft(view);
    const inputs = form.querySelector(".suggest-candidates").querySelectorAll("input");
    const tally = (n, m) => assert.deepEqual(form.querySelectorAll(".suggest-tally").map(content),
      Array(2).fill("新規 " + n + "件 ・ 担当未定 " + m + "件"));
    tally(3, 0);
    inputs[3].checked = true;
    inputs[3].onchange();
    tally(3, 1);
    button(form, "計算条件へ").onclick();
    assert.equal(document.activeElement.textContent, "計算条件");
    button(form, "候補に戻る").onclick();
    assert.equal(document.activeElement, inputs[3]);
    button(form, "新規をすべて外す").onclick();
    tally(0, 1);
    assert.equal(sent("route.suggest").length, 0);
    await propose();
    assert.deepEqual(sent("route.suggest").at(-1).patient_ids, []);
    assert.deepEqual(sent("route.suggest").at(-1).unassigned_ids, [4]);
    assert.ok(panel.querySelector(".route-order-box"));
    button(form, "新規をすべて選ぶ").onclick();
    tally(3, 1);
    assert.equal(panel.querySelector(".route-order-box"), null, "a bulk change invalidates the proposed order");
    assert.equal(sent("route.suggest").length, 1);
    assert.equal(sent("route.apply").length, 0);

    // A different urgent patient may already be checked. Its new-visit box must not look selected.
    const list = run("routeCandidatesList")(data, () => {}, null, () => {});
    list.prioritize(4, 0);
    const checks = list.box.querySelectorAll("input");
    assert.deepEqual(checks.map(c => c.checked), [false, false, false, true, false]);
    checks[1].checked = true;
    list.prioritize(2, 4);
    assert.equal(checks[1].disabled, true);
    assert.equal(checks[1].checked, false);
    assert.equal(list.box.querySelectorAll(".suggest-urgent-note").filter(n => !n.hidden).length, 1);
    button(list.box, "新規をすべて選ぶ").onclick();
    assert.deepEqual([...list.selection().patient_ids], [1, 3]);
    assert.deepEqual([...list.selection().unassigned_ids], []);
    const changed = run("routeCandidatesList")({...data, items: [fresh(3), fresh(2), fresh(1)]}, () => {}, null, () => {});
    changed.restore(list.choices(), 2);
    assert.deepEqual([...changed.selection().patient_ids], [3, 1]);
    assert.equal(changed.box.querySelectorAll("input")[1].disabled, true);
    list.prioritize(0, 2);
    assert.equal(checks[1].disabled, false);
    assert.equal(checks[1].checked, false);
    assert.equal(run("routeCandidatesList")({...data, items: [], unassigned: []}, () => {}).review, null);
  });
}

async function checkRouteUrgentRestore() {
  const fresh = id => ({patient_id: id, name: "合成 " + id, runout: routeDay, day: routeDay, source: "entered_end"});
  const data = {...routeCandidates({date: routeDay}), items: [fresh(1)],
    unassigned: [routeVisit(4, {can_prioritize: true}), routeVisit(5, {can_prioritize: true}), routeVisit(6, {can_prioritize: true})]};
  await withRouteScreen(op => op === "route.map" ? routeMap() : op === "route.candidates" ? data : routePlan(), async view => {
    const {panel} = view;
    sandbox.readPatientRows = async () => [{patient_id: 51, name: "合成 甲", status: "active"}, {patient_id: 52, name: "合成 乙", status: "active"}];
    const {form} = await openRouteDraft(view);
    const inputs = form.querySelector(".suggest-candidates").querySelectorAll("input");
    inputs[1].checked = true; inputs[1].onchange();
    inputs[2].checked = true; inputs[2].onchange();
    const urgent = form.querySelector(".suggest-urgent");
    urgent.open = true;
    await urgent.ontoggle();
    const pick = urgent.querySelectorAll("select").at(-1);
    pick.value = "51"; pick.onchange();
    assert.deepEqual([...inputs].map(i => i.checked), [false, false, false, false], "the first urgent choice sets the rest aside");
    assert.equal(form.querySelector(".suggest-restore").hidden, true, "nothing is offered while the urgent patient is chosen");
    // Switching from urgent A to urgent B must not overwrite what was set aside.
    pick.value = "52"; pick.onchange();
    // A choice made by hand during the urgent mode is respected.
    inputs[3].checked = true; inputs[3].onchange();
    pick.value = ""; pick.onchange();
    const offer = form.querySelector(".suggest-restore");
    assert.equal(offer.hidden, false);
    assert.match(content(offer), /選択を戻す（2件）/);
    offer.querySelector("button").onclick();
    assert.deepEqual([...inputs].map(i => i.checked), [false, true, true, true],
      "one operation restores exactly the stashed visits and keeps the manual choice");
    assert.equal(offer.hidden, true, "the offer is used up once");
    // Nothing stashed means nothing is offered after the next urgent trial.
    inputs[1].checked = false; inputs[1].onchange();
    inputs[2].checked = false; inputs[2].onchange();
    inputs[3].checked = false; inputs[3].onchange();
    pick.value = "51"; pick.onchange();
    pick.value = ""; pick.onchange();
    assert.equal(form.querySelector(".suggest-restore").hidden, true, "an empty stash restores nothing");
    assert.equal(view.sent("route.suggest").length, 0, "restoring a selection never calculates or saves anything");

    // Revalidation: a visit that became impossible to restore is excluded with a reason.
    const unit = view.run("routeCandidatesList")(data, () => {}, null, () => {});
    const boxes = unit.box.querySelectorAll("input");
    boxes[1].checked = true; boxes[2].checked = true;
    const saved = unit.stash();
    assert.equal(saved.size, 2);
    assert.deepEqual([unit.restorable(saved).ok, unit.restorable(saved).blocked], [2, 0]);
    boxes[1].disabled = true;
    assert.deepEqual([unit.restorable(saved).ok, unit.restorable(saved).blocked], [1, 1]);
    // A candidate that has only a patient id is never stashed, because it is not unique across days.
    boxes[0].checked = true;
    assert.equal(unit.stash().size, 2);
    // A visit whose version changed since the stash is a different input: the stored choice cannot move onto it (#1153).
    const versioned = view.run("routeCandidatesList")({...data,
      unassigned: data.unassigned.map(row => ({...row, version: 1}))}, () => {}, null, () => {});
    const vbox = versioned.box.querySelectorAll("input");
    vbox[1].checked = true;
    const kept = versioned.stash();
    const shifted = view.run("routeCandidatesList")({...data,
      unassigned: data.unassigned.map(row => ({...row, version: row.visit_id === 4 ? 2 : 1}))}, () => {}, null, () => {});
    assert.deepEqual([shifted.restorable(kept).ok, shifted.restorable(kept).blocked], [0, 1],
      "a version bump makes the stashed visit unrestorable");
    const same = view.run("routeCandidatesList")({...data,
      unassigned: data.unassigned.map(row => ({...row, version: 1}))}, () => {}, null, () => {});
    assert.deepEqual([same.restorable(kept).ok, same.restorable(kept).blocked], [1, 0],
      "the same version is restored in place");
  });
}

async function checkRouteCriteria() {
  let finish, fail = false;
  const answer = (op, params, turn) => {
    if (op === "route.map") return routeMap();
    if (op === "route.candidates") {
      if (fail) throw routeError("route_busy");
      return {...routeCandidates(params), staff_id: params.staff};
    }
    if (op === "route.suggest") return turn === 1 ? new Promise(resolve => {finish = resolve;}) : routePlan();
    throw new Error(op);
  };
  await withRouteScreen(answer, async view => {
    const {home, panel, sent, run} = view;
    home.staff.push({staff_id: 3, name: "合成 代行", qualifications: ["pharmacy.pharmacist"], active: true});
    sandbox.readPatientRows = async () => [{patient_id: 51, name: "合成 訪問", status: "active"}];
    const {form, propose} = await openRouteDraft(view);
    const criteria = panel.querySelector(".suggest-criteria"), person = criteria.querySelector("select");
    const buffer = criteria.querySelectorAll("input").filter(i => i.type === "number").at(-1);
    const activity = form.querySelector(".suggest-activity"), urgent = form.querySelector(".suggest-urgent");
    for (const section of [activity, urgent]) {
      section.open = true;
      await section.ontoggle();
      const pick = section.querySelectorAll("select").at(-1);
      pick.value = "51"; pick.onchange();
      const minutes = section.querySelectorAll("input").find(i => i.type === "number");
      minutes.valueAsNumber = 35; minutes.checkValidity = () => true;
    }
    activity.querySelector("select").value = "pharmacy.task.collection";
    const time = activity.querySelectorAll("input").find(i => i.type === "time");
    time.value = "14:15"; time.oninput(); time.checkValidity = () => true;
    activity.querySelectorAll("input").find(i => i.type === "checkbox").checked = true;
    button(activity, "案に追加").onclick();
    activity.querySelectorAll("select").at(-1).value = ""; // The browser selects the placeholder on reset.
    form.querySelector('[name="break_start"]').value = "12:10";
    form.querySelector('[name="break_end"]').value = "13:10";
    const planned = propose();
    assert.equal(sent("route.suggest").length, 1);
    const before = sent("route.suggest")[0];
    assert.equal(before.activities[0].time_confirmed, true);
    assert.equal(before.urgent_patient_id, 51);
    buffer.value = "10"; buffer.valueAsNumber = 10;
    criteria.oninput();
    fail = true;
    await criteria.onchange();
    finish(routePlan());
    await planned;
    assert.equal(panel.querySelector(".route-order-box"), null, "a late answer cannot restore the old proposal");
    assert.match(content(panel.querySelector(".suggest-activities") || new Element("div")), /14:15.*連絡済み/);
    await propose();
    assert.equal(sent("route.suggest").length, 1, "a failed lookup must not submit stale conditions");
    fail = false;
    await criteria.onsubmit({preventDefault() {}});
    await panel.querySelector(".suggest-form").onsubmit({preventDefault() {}});
    assert.deepEqual(sent("route.suggest")[1], {...before, buffer: 10});
    let discard = false, asked = 0;
    sandbox.reviewAction = async () => {asked++; return discard;};
    const switchStaff = async () => {person.value = "3"; criteria.oninput(); await criteria.onchange();};
    await switchStaff();
    assert.equal(asked, 1); assert.equal(person.value, "2");
    assert.match(content(panel.querySelector(".suggest-activities")), /14:15/);
    assert.equal(panel.querySelector(".suggest-urgent").querySelector("select").value, "51");
    discard = true;
    await switchStaff();
    assert.equal(asked, 2);
    assert.equal(panel.querySelector(".suggest-activities").children.length, 0);
    assert.equal(panel.querySelector(".suggest-urgent").querySelector("select").value, "");
    assert.equal(run("editingControls")(panel).length, 0);
  });
}

async function checkRouteSavedStaff() {
  let finish;
  const change = {visit_id: 21, patient_id: 21, name: "合成 訪問", kind: "pharmacy.home_visit", before: "10:30", after: "10:00", assigned: true};
  await withRouteScreen((op, params) => {
    if (op === "route.map") return routeMap();
    if (op === "route.candidates") return {...routeCandidates(params), staff_id: params.staff};
    if (op === "route.suggest") return routePlan({date: params.date, staff_id: params.staff, can_apply: true, review: "digest", changes: [change]});
    if (op === "route.apply") return new Promise(resolve => {finish = resolve;});
    throw new Error(op);
  }, async view => {
    const {home, panel, find, sent} = view;
    home.staff.push({staff_id: 3, name: "合成 代行", qualifications: ["pharmacy.pharmacist"], active: true});
    home.dayStaff = {actor: 2, key: 2};
    const returned = [];
    sandbox.changeScheduleDay = value => {returned.push([typeof value === "function" ? value() : value, home.dayStaff.key]);};
    sandbox.reviewAction = async () => true;
    await openRouteDraft(view);
    const criteria = panel.querySelector(".suggest-criteria"), day = criteria.querySelector("input");
    criteria.querySelector("select").value = "3";
    day.value = "2099-04-03";
    criteria.oninput(); await criteria.onchange();
    await panel.querySelector(".suggest-form").onsubmit({preventDefault() {}});
    const pending = find("変更を確認して反映").onclick();
    await settle();
    assert.equal(sent("route.apply")[0].staff, 3);
    assert.ok(criteria.inert);
    day.value = "2099-04-04";
    criteria.oninput(); await criteria.onchange();
    finish({ok: true, count: 1, batch_id: 3});
    await pending;
    assert.deepEqual(returned, [["2099-04-03", 3]]);
    assert.equal(view.run("editingControls")(panel).length, 0);
  });
}

async function checkManualRouteDraft() {
  const version = "a".repeat(64), mapVersion = "b".repeat(64), choices = [21, 22, 23].map(id => routeStopRow(id));
  const plan = routePlan({mode: "manual", choices, version, stops: []});
  const answer = op => op === "route.map" ? routeMap({state: "manual", map_version: mapVersion}) : plan;
  await withRouteScreen(answer, async ({card, panel, sent, home}) => {
    const saved = sandbox.bindEditorDraft, bindings = [];
    sandbox.bindEditorDraft = (form, key, current) => bindings.push({key: JSON.parse(JSON.stringify(key)), current});
    try {
      await card.pick(2);
      const request = () => panel.querySelector(".route-form").onsubmit({preventDefault() {}});
      await request();
      const editor = panel.querySelector(".route-order-box");
      assert.deepEqual(bindings[0].key, ["routeMinutes", routeDay, 2, version, mapVersion, [21, 22, 23], []]);
      assert.equal(bindings[0].current(), true);
      assert.equal(editor.querySelector(".route-position").dataset.noDraft, "true");
      button(editor.querySelector(".map-order-row"), "下へ").onclick();
      assert.deepEqual(bindings.at(-1).key.slice(-2), [[22, 21, 23], []]);
      button(editor.querySelector(".map-order-row"), "保留").onclick();
      assert.deepEqual(bindings.at(-1).key.slice(-2), [[22, 21, 23], [22]]);
      assert.equal(sent("route.plan").length, 1, "binding drafts cannot recalculate");
      home.actor = 9;
      assert.equal(bindings.at(-1).current(), false);
      home.actor = 2;
      for (const [key, value] of [["staff_id", 9], ["date", "2099-04-03"], ["version", ""]]) {
        const before = plan[key];
        plan[key] = value;
        await card.pick(2);
        await request();
        plan[key] = before;
      }
      assert.equal(bindings.length, 3, "mismatched days, staff and missing revisions cannot bind drafts");
    } finally {sandbox.bindEditorDraft = saved;}
  });
}

async function checkRoutePositions() {
  await withRouteScreen(() => routeMap(), async ({run}) => {
    const choices = [4, 7, -2, -5].map(id => routeStopRow(id, {new: id < 0, locked: id === 4, urgent: id === -2}));
    const options = [], initial = {choices, stops: choices, review: true};
    const editor = run("routeOrderEditor")(routePlan(initial), {}, data => options.push(data), () => {});
    const rows = () => editor.querySelectorAll(".map-order-row"), menus = () => editor.querySelectorAll(".route-position");
    const move = (from, to) => {const menu = menus()[from]; menu.value = String(to); menu.onchange();};
    const submit = () => editor.querySelector("form").onsubmit({preventDefault() {}});
    const result = new Element("div"), container = new Element("div");
    container.append(editor);
    editor.open = false;
    run("routeTable")(result, routePlan({...initial, stops: choices.slice(2)}), () => {}, {editor: container});
    const journeys = result.querySelectorAll(".route-journey");
    assert.equal(journeys.length, 2);
    assert.ok(journeys.every(item => !item.open));
    assert.match(journeys[1].querySelector("summary").getAttribute("aria-label"), /2番.*移動 約3分.*到着・出発/);
    assert.match(content(result.querySelector(".route-destination")), /緊急/);
    journeys[0].open = true;
    journeys[0].ontoggle();
    button(result, "全件の内訳を開く").onclick();
    assert.ok(journeys.every(item => item.open));
    button(result, "全件の内訳を閉じる").onclick();
    assert.ok(journeys.every(item => !item.open));
    assert.equal(options.length, 0, "showing travel details never recalculates the draft");
    const firstHit = result.querySelector(".route-jump");
    assert.match(firstHit.getAttribute("aria-label"), /1番.*合成 -2/);
    firstHit.onclick();
    assert.equal(editor.open, true);
    assert.equal(document.activeElement, menus()[2], "a visit missing from the timetable still has an editor slot");
    assert.deepEqual(rows().map(row => Boolean(button(row, "保留"))), [false, false, false, true]);
    move(0, 0);
    assert.equal(button(editor, "1つ戻す").disabled, true, "reselecting a slot is not a hold");
    move(3, 0);
    assert.equal(document.activeElement, menus()[0]);
    assert.match(menus()[0].getAttribute("aria-label"), /合成 -5.*の順番/);
    assert.match(content(editor), /4番を1番に移しました/);
    assert.deepEqual(menus().map(m => m.value), ["0", "1", "2", "3"]);
    button(rows()[0], "保留").onclick();
    assert.equal(options.length, 0, "edits wait for an explicit recalculation");
    submit();
    assert.deepEqual([...options[0].order], [-5, 4, 7, -2]);
    assert.deepEqual([...options[0].hold], [-5]);
    assert.equal(options[0].version, "v1");
    button(editor, "1つ戻す").onclick();
    button(editor, "1つ戻す").onclick();
    submit();
    assert.deepEqual([...options[1].order], [4, 7, -2, -5]);
    assert.deepEqual([...options[1].hold], []);
    assert.equal(document.activeElement, rows()[3]);
  });
}

async function checkRouteDraftFailures() {
  let reply = () => routePlan(), map = () => routeMap();
  const answer = (op, params, turn) => op === "route.map" ? map() : op === "route.candidates" ? routeCandidates(params) : reply(turn);
  await withRouteScreen(answer, async view => {
    const {panel, sent, find, card, home} = view;
    // The trial says it changes nothing, and hands its staff member and day to the screen that can.
    await card.pick(2);
    await panel.querySelector(".route-form").onsubmit({preventDefault() {}});
    assert.match(content(panel.querySelector(".route-onward")), /この結果は予定に反映されません/);
    find("この担当と日付で自動提案を開く").onclick();
    await settle();
    assert.equal(sent("route.candidates").at(-1).staff, 2);
    assert.equal(sent("route.candidates").at(-1).date, routeDay);
    await find("地図・訪問順の試算").onclick();
    let draft = await openRouteDraft(view);
    assert.equal(draft.mode.value, "roads");
    const {form, make, propose} = draft;
    await propose();
    assert.ok(panel.querySelector(".suggest-output").querySelector(".route-list"));
    const heading = panel.querySelector(".suggest-output").querySelector("h4");
    assert.match(content(heading).trim(), /^訪問ルートの自動提案\n.+\n.+$/);
    for (const code of ["route_busy", "outcome_unknown", "payload_too_large"]) {
      reply = () => {throw routeError(code);};
      await propose();
      assert.equal(panel.querySelector(".suggest-form"), form, code + " keeps the inputs");
      assert.ok(panel.querySelector(".route-order-box"), code + " keeps the order");
      assert.equal(make.disabled, false);
      assert.doesNotMatch(content(panel), /保存結果/);
    }
    const start = sent("route.suggest").length;
    reply = turn => {if (turn - start < 4) throw routeError("route_timeout"); return routePlan();};
    await propose();
    const turns = sent("route.suggest").slice(start);
    assert.equal(turns.length, 4);
    assert.deepEqual(turns[3], turns[0]);
    assert.match(content(panel), /1件を配置しました/);
    reply = () => {form.onchange(); throw routeError("route_timeout");};
    const stopped = sent("route.suggest").length;
    await propose();
    assert.equal(sent("route.suggest").length - stopped, 1, "a changed input stops the continuation");
    assert.equal(make.disabled, false);
    reply = () => {throw routeError("urgent_already_booked");};
    await propose();
    assert.match(content(panel.querySelector(".suggest-output")), /この日の訪問予定がすでにあります[\s\S]*その患者の訪問予定を開く/);
    assert.equal(panel.querySelector(".suggest-form"), form);
    reply = () => {throw routeError("project_not_allowed");};
    await propose();
    assert.equal(panel.querySelector(".suggest-form"), null);
    await find("地図・訪問順の試算").onclick();
    map = () => routeMap({state: "manual"});
    await find("更新").onclick();
    draft = await openRouteDraft(view);
    assert.equal(draft.mode.value, "estimate", "without roads the estimate is offered first");
    assert.equal(home.actor, 2);
  });
  // What the server refuses is what the reader is asked to fix, the urgent visit first.
  const run = code => vm.runInContext(code, sandbox);
  const excluded = [routeVisit(1, {reason: "started"}), routeVisit(2, {reason: "manual_destination", kind: "pharmacy.task.collection"}),
    routeVisit(3), routeVisit(-4), routeVisit(-5, {start_time: "10:00"}), routeVisit(6, {patient_id: 60, reason: "started"}),
    routeVisit(-60, {patient_id: 60, kind: "pharmacy.task.collection"})];
  const request = {urgent_patient_id: 60, unassigned_ids: []};
  const fixes = run("routeFixes")(routePlan({blocked: true, excluded, urgent_visit_id: 6}), request);
  assert.equal(fixes.urgent.visit_id, 6);
  assert.deepEqual([...fixes.rows].map(row => row.visit_id), [6, 3, -5]);
  assert.equal(run("routeFixes")(routePlan({excluded}), request).rows.length, 0);
}

async function checkRouteDraftApply() {
  const change = {visit_id: 21, patient_id: 21, name: "合成 21", kind: "pharmacy.home_visit", before: "10:30", after: "10:00", assigned: true};
  await withRouteScreen((op, params, n) => op === "route.map" ? routeMap() : op === "route.candidates" ? routeCandidates(params) :
    routePlan({changes: [change], break_unavailable: n < 3, blocked: n === 1, can_apply: n !== 1}), async view => {
    const {form, propose} = await openRouteDraft(view);
    const output = view.panel.querySelector(".suggest-output");
    for (let i = 0; i < 2; i++) {
      await propose();
      assert.match(content(output.querySelector(".suggest-confirm")), /昼休憩を確保できないため.*反映できません/);
      assert.doesNotMatch(content(output), /直すと反映できます/);
      assert.equal(view.find("変更を確認して反映"), undefined, "a contradictory response cannot offer a write");
      view.find("休憩時刻を調整").onclick();
      assert.equal(document.activeElement.name, "break_start");
      assert.equal(document.activeElement.closest(".map-times").open, true);
      assert.equal(document.activeElement.closest("form"), form);
    }
    assert.equal(view.sent("route.apply").length, 0);
    const start = form.querySelector('[name="break_start"]'), end = form.querySelector('[name="break_end"]');
    start.value = "12:25"; end.value = "12:15";
    await propose();
    assert.equal(view.sent("route.suggest").length, 2, "an inverted break must stay on the device");
    assert.equal(document.activeElement, end);
    assert.match(content(form), /休憩開始より後/);
    button(form, "13:25までの1時間にする").click();
    await propose();
    assert.equal(view.sent("route.suggest")[2].options.break_end, "13:25");
    assert.equal(output.querySelector(".route-break-missing"), null);
    assert.ok(view.find("変更を確認して反映"));
  });
  let apply = () => {throw routeError("route_plan_expired");};
  const answer = (op, params) => op === "route.map" ? routeMap() : op === "route.candidates" ? routeCandidates(params) :
    op === "route.suggest" ? routePlan({review: "digest", can_apply: true, changes: [change]}) : apply();
  await withRouteScreen(answer, async view => {
    const {panel, sent, find} = view, {form, propose} = await openRouteDraft(view);
    sandbox.reviewAction = async () => true;
    await propose();
    const request = sent("route.suggest").at(-1);
    assert.equal(request.options.depart_time, undefined);
    find("変更を確認して反映").onclick();
    await settle();
    const [body] = sent("route.apply");
    assert.deepEqual(body, {...request, confirmed: true, review: "digest", options: {...request.options, depart_time: "09:50"}});
    assert.match(content(panel.querySelector(".suggest-output")), /案の出発時刻を過ぎました。もう一度計算してください/);
    assert.equal(find("変更を確認して反映"), undefined, "an expired plan cannot be sent again");
    assert.equal(panel.querySelector(".suggest-form"), form);
    assert.equal(document.activeElement, find("もう一度計算する"));
    await find("もう一度計算する").onclick();
    assert.deepEqual(sent("route.suggest").at(-1), request, "the server chooses a new departure");
    assert.ok(find("変更を確認して反映"));
    apply = () => {throw routeError("route_busy");};
    find("変更を確認して反映").onclick();
    await settle();
    assert.match(content(panel.querySelector(".suggest-output").querySelector(".record-result")), /ほかのルートを計算中/);
    assert.ok(find("変更を確認して反映"), "a busy server leaves the plan to be sent again");
  });
}

async function checkRouteUnknownApply() {
  const change = {visit_id: 21, patient_id: 21, name: "合成 21", kind: "pharmacy.home_visit", before: "10:30", after: "10:00"};
  let loseReply;
  const answer = (op, params) => {
    if (op === "route.map") return routeMap();
    if (op === "route.candidates") return {...routeCandidates(params), staff_id: params.staff};
    if (op === "route.suggest") return routePlan({staff_id: params.staff, date: params.date, review: "digest", can_apply: true, changes: [change]});
    if (op === "route.apply") return new Promise((_, reject) => {loseReply = () => reject(routeError("outcome_unknown"));});
    throw new Error(op);
  };
  for (const away of [false, true]) await withRouteScreen(answer, async view => {
    const {card, panel, find, home, sent} = view;
    home.staff.push({staff_id: 3, name: "合成 代行", qualifications: ["pharmacy.pharmacist"], active: true});
    sandbox.reviewAction = async () => true;
    const reads = [], failures = [];
    sandbox.fail = error => failures.push(error.message);
    sandbox.changeScheduleDay = resolve => {
      if (!reads.length) {reads.push("cancelled"); return false;}
      const day = resolve();
      reads.push([day, home.dayStaff.key]);
      if (reads.length === 2) throw new Error("合成の再取得失敗");
    };
    await withRouteVisibility(panel, async visibility => {
      await openRouteDraft(view);
      const criteria = panel.querySelector(".suggest-criteria");
      criteria.querySelector("select").value = "3";
      criteria.querySelector("input").value = "2099-04-03";
      criteria.oninput(); await criteria.onchange();
      const form = panel.querySelector(".suggest-form");
      await form.onsubmit({preventDefault() {}});
      const pending = find("変更を確認して反映").onclick();
      await settle();
      if (away) await visibility(true);
      loseReply();
      await pending;
      if (!away) await visibility(true);
      const message = panel.querySelector(".record-result");
      assert.ok(message?.hidden, "hide the receipt as well as the map while away");
      await visibility(false);
      const read = () => find("画面を更新する");
      assert.ok(read(), "the lost write must still have a read-back after switching tabs");
      assert.equal(message.hidden, false);
      assert.match(content(message), /合成 代行.*反映できたか確認できません/);
      assert.ok(form.closest(".route-auto").parentNode.hidden);
      assert.doesNotMatch(content(panel), /まだ訪問予定には反映していません|ルートを再計算してください/);
      assert.equal(panel.querySelector(".route-list"), null);
      const count = sent("route.candidates").length;
      for (let retry = 0; retry < 2; retry++) {
        await read().onclick();
        assert.ok(read(), "cancelling or failing the reload cannot unlock the old proposal");
        criteria.oninput(); await criteria.onchange();
        form.onchange(); await form.onsubmit({preventDefault() {}});
        assert.ok(read());
        assert.equal(sent("route.candidates").length, count);
        assert.equal(sent("route.suggest").length, 1);
      }
      await card.pick(2);
      panel.querySelector("summary").onclick({preventDefault() {assert.fail("collapsing retains the read-back");}});
      panel.open = false; await panel.ontoggle();
      panel.open = true; await panel.ontoggle();
      assert.ok(read(), "a staff filter change and panel reopen are not a fresh schedule read");
      await read().onclick();
      assert.deepEqual(failures, ["合成の再取得失敗"]);
      assert.deepEqual(reads, ["cancelled", ["2099-04-03", 3], ["2099-04-03", 3]]);
      assert.equal(sent("route.apply").length, 1);
      await visibility(true);
      home.actor = 3;
      await visibility(false);
      assert.equal(read(), undefined, "never restore a previous operator's confirmation");
      assert.equal(panel.open, false);
    });
  });
}

async function checkVisitMapView() {
  const run = code => vm.runInContext(code, sandbox), create = document.createElement;
  const close = (a, b, gap = 1e-6) => assert.ok(Math.abs(a - b) <= gap, `${a} is not within ${gap} of ${b}`);
  const fit = run("mapFit")([[135, 34], [135.1, 34.1]], {width: 400, height: 300});
  const back = fit.from(...fit.at([135.03, 34.02]));
  close(back[0], 135.03); close(back[1], 34.02);
  close(fit.at([135.05, 34.05])[0], 200); close(fit.at([135.05, 34.05])[1], 150);
  const near = run("mapFit")([[135, 34], [135.1, 34.1]], {width: 400, height: 300, zoom: 4, center: [135, 34]});
  close(near.at([135, 34])[0], 200);
  close(near.pixels / fit.pixels, 4, .01);

  // The last place each label was painted, as the reader would find it.
  const marks = new Map(), context = new Proxy({}, {
    get: (target, key) => key === "fillText" ? (text, x, y) => marks.set(text, [x, y - 4.5]) : target[key] ?? (() => {}),
    set: (target, key, value) => {target[key] = value; return true;}});
  const drawings = [];
  const make = (items, chosen = [], overlap = null) => {
    const box = create("div"), drawing = run("visitDrawing")(box, {items, roads: [], origin: null}, key => chosen.push(key), overlap);
    drawings.push(drawing);
    return {box, drawing, canvas: box.querySelector("canvas")};
  };
  try {
    document.createElement = tag => {
      const node = create(tag);
      if (tag === "canvas") Object.assign(node, {clientWidth: 400, clientHeight: 300, getContext: () => context,
        getBoundingClientRect: () => ({left: 0, top: 0})});
      return node;
    };
    const overlaps = [];
    const {box, drawing, canvas} = make([{key: "p-1", position: [135, 34]}, {key: "p-2", position: [135.1, 34.1]},
      {key: "p-3", position: [135.1, 34.1]}, {key: "p-4", position: null}], [], keys => overlaps.push([...keys]));
    const span = () => marks.get("2")[0] - marks.get("1")[0], press = text => box.querySelectorAll("button").find(b => b.textContent === text).onclick();
    drawing.draw("p-4", null, null);
    const whole = span();
    press("拡大"); press("拡大");
    const zoomed = span(), first = [...marks.get("1")];
    close(zoomed / whole, 2.56, .01);
    drawing.draw("p-4", [135.05, 34.05], null);
    drawing.draw("p-4", [135.051, 34.05], null);
    close(span(), zoomed);
    close(marks.get("1")[0], first[0]); close(marks.get("1")[1], first[1]);
    drawing.draw("p-4", [135.5, 34.5], null);
    close(span() / zoomed, 1, .02);
    close(marks.get("仮")[0], 200); close(marks.get("仮")[1], 150);
    press("全体");
    assert.ok(marks.get("仮")[0] < 400 && marks.get("1")[0] > 0, "the whole view includes the provisional point");
    drawing.draw("p-1", null, null);
    close(span(), whole);

    const tap = ([x, y]) => {
      canvas.onpointerdown({isPrimary: true, button: 0, clientX: x, clientY: y, pointerId: 1});
      canvas.onpointerup({isPrimary: true, clientX: x, clientY: y, pointerId: 1});
    };
    tap(marks.get("2"));
    assert.match(content(box), /2・3番が重なっています/);
    assert.equal(document.activeElement, canvas, "a tap hands one-finger drags to the map");
    const plan = {stops: [{key: "p-2"}, {key: "p-1"}, {key: "p-3"}], legs: [],
      break_info: {after_stop: 2, location: "stop", start: "12:00", end: "13:00", automatic: true}};
    drawing.draw("p-1", null, plan);
    const flag = box.querySelector(".map-break-flag");
    assert.match(content(flag), /昼休憩[\s\S]*2番の付近[\s\S]*12:00〜13:00/);
    assert.equal(flag.hidden, false);
    drawing.draw("p-1", null, {...plan, break_info: null, break_unavailable: true});
    assert.equal(flag.hidden, false);
    assert.ok(flag.classList.contains("docked"));
    assert.match(content(flag), /昼休憩を確保できません.*時刻表を確認/s);
    assert.doesNotMatch(content(flag), /2番の付近|12:00/);
    drawing.draw("p-1", null, {...plan, break_info: null});
    assert.equal(flag.hidden, true);
    drawing.draw("p-1", null, plan);
    assert.match(content(flag), /12:00〜13:00/);
    assert.doesNotMatch(content(flag), /確保できません/);
    tap(marks.get("1·3"));
    assert.deepEqual(overlaps.at(-1), ["p-2", "p-3"]);
    assert.match(content(box), /1・3番が重なっています/, "a drawn route is read by its visiting order");
    assert.equal(run("overlapText")([{index: 4, stops: [2]}, {index: 6, stops: []}], true).split("が")[0], "2番と番号のない地点1か所");

    // Map longitude scale depends on the new centre's latitude. Use the vertical span.
    const distance = () => marks.get("2")[1] - marks.get("1·3")[1];
    press("拡大");
    const enlarged = distance();
    close(enlarged, (300 - 90) * 1.6);
    drawing.draw("p-2", null, plan);
    close(distance(), enlarged);
    close(marks.get("1·3")[0], 200);
    drawing.draw("p-3", null, plan);
    close(distance(), enlarged);
    close(marks.get("1·3")[0], 200);
    drawing.draw("p-1", null, null);
    assert.equal(flag.hidden, true);
    let handled = 0;
    const key = (name, more = {}) => canvas.onkeydown({key: name, preventDefault() {handled++;}, ...more});
    const before = marks.get("1")[0];
    key("ArrowRight");
    close(marks.get("1")[0], before - 80);
    key("+");
    assert.ok(span() > whole);
    key("Tab"); key("+", {ctrlKey: true});
    assert.equal(handled, 2, "other keys stay with the browser");

    const blank = make([{key: "p-1", position: null}]), answers = [];
    assert.equal(blank.drawing.edit(point => answers.push(point)), false);
    assert.deepEqual(answers, [null]);
    assert.ok(!blank.canvas.classList.contains("picking"));
    blank.drawing.draw("p-1", [135, 34], null);
    assert.equal(blank.drawing.edit(() => {}), true, "entered coordinates give the map a place to draw");
    assert.ok(blank.canvas.classList.contains("picking"));
  } finally {
    document.createElement = create;
    for (const drawing of drawings) drawing.clear();
  }
}
async function checkVisitPlaceEditor() {
  const run = code => vm.runInContext(code, sandbox), review = sandbox.reviewAction;
  const detail = {key: "p-1", name: "合成 花子", address: "合成市1-1", version: "seen", position: null, purpose: null,
    walk_minutes: 0, can_edit: true, candidates: [{source: "region", position: [135, 34]}],
    members: [{name: "合成 花子", patient_id: 1, absent: false, next: "2099-04-02", staff: []}]};
  const forms = [];
  const make = picking => {
    const seen = {previews: [], closed: 0, busy: null};
    const pane = run("visitPlaceEditor")(detail, {date: "2099-04-01", close: () => {seen.closed++;}, picking,
      preview: point => seen.previews.push(point), save: async () => {seen.busy = form.getAttribute("aria-busy");}});
    const form = pane.querySelector("form");
    for (const input of form.querySelectorAll("input")) {
      Object.defineProperty(input, "valueAsNumber", {get() {return this.value === "" ? NaN : Number(this.value);}});
      Object.defineProperty(input, "validity", {get() {return {valid: this.value !== ""};}});
    }
    forms.push(form);
    const button = text => pane.querySelectorAll("button").find(node => node.textContent.startsWith(text));
    return {...seen, seen, pane, form, button, hint: pane.querySelectorAll("p").find(node => /基準となる地点がない/.test(node.textContent))};
  };
  try {
    let usable = false;
    const {seen, pane, form, button, hint} = make(() => usable);
    assert.equal(button("地図で位置を指定").disabled, true);
    assert.equal(hint.hidden, false);
    assert.match(hint.textContent, /先に設定で事業所の位置を登録/);
    assert.match(content(pane), /次の予定 2099\/4\/2/);
    assert.equal(run("editingControls")(pane).length, 0, "an untouched form is not a draft");
    usable = true;
    pane.querySelector(".map-candidate").onclick();
    assert.equal(seen.previews.length, 1);
    assert.equal(button("地図で位置を指定").disabled, false, "the first coordinates make the map usable");
    assert.equal(hint.hidden, true);
    assert.equal(run("editingControls")(pane).length, 1, "a chosen candidate is an unsaved input");
    let asked = 0, accept = false;
    sandbox.reviewAction = async () => {asked++; return accept;};
    await button("閉じる").onclick();
    assert.deepEqual([asked, seen.closed], [1, 0]);
    accept = true;
    await form.onsubmit({preventDefault() {}});
    assert.equal(seen.busy, "true", "leaving during a save must not look like an ordinary draft");
    assert.equal(form.getAttribute("aria-busy"), null);
    await button("閉じる").onclick();
    assert.equal(seen.closed, 1);

    // A caller that forwards no answer still learns it from the pending pick.
    const older = make(fn => {fn?.(null);});
    assert.equal(older.button("地図で位置を指定").disabled, false);
    older.button("地図で位置を指定").onclick();
    assert.equal(older.button("地図で位置を指定").disabled, true);
    assert.equal(older.button("地図で位置を指定").getAttribute("aria-pressed"), "false");
    assert.equal(older.hint.hidden, false);
    let pick = null;
    const placed = make(fn => {pick = fn; return true;});
    placed.button("地図で位置を指定").onclick();
    pick([135.01, 34.01]);
    assert.equal(placed.form.querySelector('[name="longitude"]').value, "135.01");
    assert.equal(pick, null, "one tap ends the pick");
    assert.equal(run("editingControls")(placed.pane).length, 1, "a tapped position is an unsaved input");
  } finally {
    sandbox.reviewAction = review;
    for (const form of forms) run("trackEditor")(form, false);
  }
}
async function checkMapStatusPolling() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), savedHome = {...home};
  const saved = {api: sandbox.api, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout};
  const row = (id, more = {}) => ({update_id: id, started: 1766000000, finished: 1766000100, status: "ready", radius: 25,
    edition: "2026-12-18", bytes: 1234, ...more});
  const list = (from, to) => Array.from({length: from - to + 1}, (_, i) => row(from - i));
  const current = {...row(5), available: true, moved: false, outdated: true, arcs: 5};
  const page = {revision: "v1", center: [135, 34], default_radius: 25, current, previous: null, more: true,
    job: {update_id: 30, status: "running", radius: 25}, history: [row(30, {status: "running", finished: null}), ...list(29, 21)]};
  const controls = new Map(), waits = [];
  let next = null, live = true, failure = null, reads = 0;
  try {
    Object.assign(home, {actor: 31, view: 1, resident: false});
    for (const [key, value] of [["lat", "34"], ["lon", "135"]]) {
      const control = document.createElement("input");
      control.value = value;
      controls.set("core.office." + key, {control});
    }
    sandbox.setTimeout = (fn, ms) => {next = fn; waits.push(ms); return 1;};
    sandbox.clearTimeout = () => {next = null;};
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/map-status");
      reads++;
      if (failure) throw failure;
      return params.before ? {...page, history: list(params.before - 1, 11), more: false} : {...page};
    };
    const {box} = run("mapDownloadSettings")(() => live, controls);
    await new Promise(setImmediate);
    const rows = box.querySelector(".map-history-rows"), button = text => box.querySelectorAll("button").find(b => b.textContent === text);
    const status = box.querySelector(".map-download-state").querySelector("p");
    assert.equal(rows.children.length, 10);
    assert.match(content(box), /地図の作り方が新しくなりました。もう一度ダウンロードすると/);

    await button("さらに前の履歴を表示").onclick();
    assert.equal(rows.children.length, 20);
    const reached = rows.children[10];
    assert.equal(document.activeElement, reached);
    await next();
    assert.equal(rows.children.length, 20);
    assert.equal(rows.children[10], reached, "polling keeps the older rows and the focus on them");
    assert.equal(button("さらに前の履歴を表示").hidden, true);

    failure = Object.assign(new Error("合成の通信失敗"), {code: "connection_failed"});
    await next();
    assert.match(status.textContent, /自動で確認し直しています/);
    assert.equal(button("ダウンロードを中止").hidden, false);
    assert.equal(button("ダウンロードを中止").disabled, false);
    assert.equal(button("状態を再読み込み").hidden, false);
    for (let i = 0; i < 6; i++) await next();
    assert.deepEqual(waits.slice(-7), [3200, 6400, 12800, 25600, 30000, 30000, 30000]);

    failure = null;
    page.history = [row(31), row(30), ...list(29, 22)];
    await next();
    assert.equal(waits.at(-1), 1600);
    assert.equal(button("状態を再読み込み").hidden, true);
    assert.equal(rows.children.length, 21);
    assert.equal(rows.children[11], reached);
    assert.match(content(rows.children[1]), /更新完了/, "a finished attempt replaces its running row");

    current.moved = true;
    await next();
    assert.match(content(box), /事業所の位置が変わりました/);
    assert.doesNotMatch(content(box), /地図の作り方が新しくなりました/);

    failure = Object.assign(new Error("合成の拒否"), {code: "admin_required", status: 403});
    await next();
    assert.equal(button("ダウンロードを中止").hidden, true);
    assert.match(status.textContent, /取得状況を確認できません/);
    assert.equal(next, null, "a refusal is not polled again");

    failure = null;
    await button("状態を再読み込み").onclick();
    const seen = reads;
    live = false;
    await next();
    assert.equal(reads, seen, "leaving the page stops the polling");
  } finally {Object.assign(sandbox, saved); Object.assign(home, savedHome);}
}

function checkMeetingOnlyStaff() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const previousFocus = document.activeElement;
  const meeting = {meeting_id: 5, patient_id: 9, patient_name: "合成患者9", kind: "core.care_team_meeting", start_time: "14:00",
    end_time: "14:45", staff_ids: [1, 2], place: "合成会議室"};
  const visit = {visit_id: 1, patient_id: 1, patient_name: "合成患者1", staff_id: 1, staff_name: "合成 1", status: "planned",
    kind: "visit", start_time: "10:00"};
  const draw = items => run("dayBoard")("2026-06-16", {items, events: []}, {items: []});
  try {
    Object.assign(home, {enabled: true, scope: "all", actor: 7, dayStaff: undefined,
      staff: [1, 2].map(id => ({staff_id: id, name: "合成 " + id, active: true})),
      meta: {qualifications: {}, roles: {}, visit_kinds: {}, event_kinds: {}, meeting_kinds: {"core.care_team_meeting": "サービス担当者会議"}}});
    const board = draw([visit]), people = () => board.querySelector(".day-staff").querySelectorAll("button").map(node => node.textContent);
    assert.deepEqual(people(), ["全員", "合成 1", "合成 2"], "active staff can be chosen before a meeting or first visit");
    assert.equal(board.querySelector(".day-staff-mine"), null, "do not offer a shortcut to a staff member outside the picker");
    const staffTabs = board.querySelector(".day-staff").querySelector(".tabs");
    assert.equal(staffTabs.getAttribute("role"), "tablist");
    assert.equal(staffTabs.closest(".board-options"), null, "the picker is visible without opening the toolbar");
    board.showMeetings([meeting]);
    assert.deepEqual(people(), ["全員", "合成 1", "合成 2"], "someone with only a meeting can be chosen");
    assert.match(content(board.querySelector(".board-tools-label")), /時間表・予定追加/);
    board.querySelector(".day-staff").querySelectorAll("button").at(-1).onclick();
    assert.match(content(board.querySelector(".day-entries")), /合成患者9/);
    assert.doesNotMatch(content(board.querySelector(".day-entries")), /合成患者1/);
    assert.equal(staffTabs.children[2].getAttribute("aria-selected"), "true");
    assert.equal(staffTabs.children[2].tabIndex, 0);
    assert.equal(staffTabs.children[2].getAttribute("aria-controls"), board.querySelector(".day-entries").id);
    assert.equal(home.actor, 7, "viewing a colleague must not switch operators");
    // The choice is kept across days, including the time before the meetings arrive.
    const next = draw([visit]);
    assert.doesNotMatch(content(next.querySelector(".day-entries")), /合成患者1/);
    assert.match(content(next.querySelector(".day-entries")), /合成 2の予定/);
    next.showMeetings([meeting]);
    assert.doesNotMatch(content(next.querySelector(".day-entries")), /合成患者1/);
    home.dayStaff = undefined;
    const only = draw([]), counts = only.querySelector(".day-filters").querySelector(".chips");
    assert.equal(counts.hidden, true);
    only.showMeetings([meeting]);
    assert.equal(counts.hidden, false);
    assert.match(content(counts), /会議 1/);
    // Carrying a staff choice to tomorrow must not hide a meeting with
    // no attendees and the only way to clear the filter at the same time.
    home.dayStaff = {actor: 7, key: 1};
    const unassigned = draw([visit]), nobody = {...meeting, staff_ids: []};
    unassigned.showMeetings([nobody]);
    const buttons = unassigned.querySelector(".day-staff").querySelectorAll("button");
    assert.deepEqual(buttons.map(node => node.textContent), ["全員", "合成 1", "合成 2", "未定"]);
    assert.equal(unassigned.querySelector(".meeting-card"), null, "the individual filter is still in effect");
    buttons.at(-1).onclick();
    assert.ok(unassigned.querySelector(".meeting-card"));
    assert.equal(unassigned.querySelector(".visit-wrap"), null);
    assert.equal(unassigned.querySelectorAll(".time-grid-visit").length, 1);
    assert.equal(unassigned.querySelector(".day-output").hidden, true);
    unassigned.querySelector(".day-staff-clear").onclick();
    assert.equal(unassigned.querySelectorAll(".time-grid-visit").length, 2);
    assert.ok(unassigned.querySelector(".visit-wrap"));
    assert.match(content(unassigned.querySelector(".output-target")), /全員/);
    assert.equal(unassigned.querySelector(".day-staff-clear"), null);
    // Later meetings can add a third or fourth option without losing keyboard focus.
    const two = draw([visit, {...visit, visit_id: 2, staff_id: 2, staff_name: "合成 2"}]);
    const focused = two.querySelector(".day-staff").querySelectorAll("button")[2];
    focused.focus();
    two.showMeetings([nobody]);
    assert.ok(two.contains(focused));
    assert.equal(document.activeElement, focused);
    const three = draw([1, 2, 3].map(id => ({...visit, visit_id: id, staff_id: id})));
    three.querySelector(".day-staff").querySelector("button").focus();
    three.showMeetings([nobody]);
    assert.equal(document.activeElement, three.querySelector(".day-staff").querySelector("button"));
    assert.equal(three.querySelector(".day-staff").querySelector("select").options.length, 5);
  } finally {Object.assign(home, before); document.activeElement = previousFocus;}
}

async function checkUrgentSelectionDiscarded() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction}, focused = document.activeElement;
  const open = () => run("visitPlanner")({day: {value: "2026-11-27"}, time: {value: "09:00"}, kind: {value: ""},
    minutes: {value: "60", validity: {valid: true}}, save: {}, form: new Element("form"), current: () => true, reload() {}});
  try {
    Object.assign(home, {enabled: true, scope: "all", actor: null, staff: [], meta: {qualifications: {}, roles: {}, visit_kinds: {}}});
    sandbox.api = async () => ({items: [{patient_id: 31, name: "合成 いち", status: "active"}]});
    sandbox.reviewAction = async () => true;
    const first = open();
    first.box.open = true;
    await first.box.ontoggle();
    const pick = first.box.querySelectorAll("select")[1];
    pick.value = "31"; pick.onchange();
    // The chat screen refreshes without reloading the page, so nothing else would forget the selection.
    await run("leaveEditors")(document.body, () => {}, {reloading: true});
    const second = open();
    second.restore();
    assert.equal(content(second.box.querySelector(".urgent-chosen")), "");
  } finally {
    run("holdUrgentDraft(null)");
    Object.assign(sandbox, saved); Object.assign(home, before); document.activeElement = focused;
  }
}

async function checkUnreadPatientSuggestion() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), before = {...home};
  const saved = {api: sandbox.api, hcPost: sandbox.hcPost, notifEnabled: sandbox.notifEnabled, pollNotifications: sandbox.pollNotifications};
  const oldShow = Element.prototype.showModal, oldClose = Element.prototype.close, stack = document.getElementById("notif-toasts");
  const writes = [];
  let dialog;
  try {
    Element.prototype.showModal = function() {this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    Object.assign(home, {enabled: true, actor: 1, scope: "all", readOnly: false, staff: [{staff_id: 1, name: "合成職員", active: true}]});
    Object.assign(sandbox, {notifEnabled: () => true, pollNotifications: async () => {}});
    sandbox.hcPost = async (op, body) => {writes.push(body.values); return {record: {task_id: 78, assignee_staff_id: 1}};};
    let settle;
    sandbox.api = async kind => kind === "hc/patients" ? new Promise((_, reject) => {settle = reject;}) : {settings: {}};
    sandbox.openQuickTaskDialog({projectId: 101, mcsMessageId: 9, suggestedPatientId: 7, dueDate: "2027-01-05", defaultTitle: "合成の依頼"});
    dialog = document.body.querySelector(".compose-dialog");
    const form = dialog.querySelector("form"), sent = form.onsubmit({preventDefault() {}});
    const again = form.onsubmit({preventDefault() {}});
    settle(new Error("合成の読取り失敗"));
    await Promise.all([sent, again]);
    assert.equal(writes.length, 0, "the reader sees that the patient was taken out before anything is stored");
    assert.match(content(dialog), /候補を確認できなかったため、外しました/);
    assert.match(content(dialog.querySelector(".compose-patient")), /患者を選ぶ/);
    assert.equal(run("editingControls")(dialog).length, 0, "dropping a suggestion is not an edit of the reader's");
    await form.onsubmit({preventDefault() {}}); await tick();
    assert.equal(writes.length, 1);
    assert.equal(writes[0].patient_id, undefined);
    assert.equal(writes[0].project_id, 101);
    // The same holds when the failure is already known before the first press.
    dialog.remove(); writes.length = 0;
    sandbox.openQuickTaskDialog({projectId: 101, mcsMessageId: 10, suggestedPatientId: 7, dueDate: "2027-01-05", defaultTitle: "合成の依頼"});
    dialog = document.body.querySelector(".compose-dialog");
    settle(new Error("合成の読取り失敗"));
    await tick();
    await dialog.querySelector("form").onsubmit({preventDefault() {}}); await tick();
    assert.equal(writes.length, 0);
    assert.match(content(dialog), /候補を確認できなかったため、外しました/);
    await dialog.querySelector("form").onsubmit({preventDefault() {}}); await tick();
    assert.equal(writes.length, 1);
  } finally {
    dialog?.remove(); stack.replaceChildren(); run("hc.notice = null");
    Object.assign(sandbox, saved); Object.assign(home, before);
    Element.prototype.showModal = oldShow; Element.prototype.close = oldClose;
  }
}

module.exports = [
  collected("route trial failures", checkRouteTrialFailures),
  collected("route exclusions and labels", checkRouteExclusions),
  collected("route places", checkRoutePlaces),
  collected("route places gone along to", checkRouteCompanionPlaces),
  collected("manual route minutes and draft identity", checkManualRouteDraft),
  collected("route positions and undo", checkRoutePositions),
  whenPharmacy(collected("discarded route reads", checkRouteReadCancellation)),
  whenPharmacy(collected("route candidate selection", checkRouteSelection)),
  whenPharmacy(collected("route criteria and unsaved stops", checkRouteCriteria)),
  whenPharmacy(collected("route saved staff and date", checkRouteSavedStaff)),
  whenPharmacy(collected("route draft failures", checkRouteDraftFailures)),
  whenPharmacy(collected("route draft apply", checkRouteDraftApply)),
  whenPharmacy(collected("route apply read-back", checkRouteUnknownApply)),
  collected("visit map view", checkVisitMapView),
  collected("visit place editor", checkVisitPlaceEditor),
  collected("map status polling", checkMapStatusPolling),
  collected("meeting-only staff on the day", checkMeetingOnlyStaff),
  collected("urgent selection discarded", checkUrgentSelectionDiscarded),
  whenPharmacy(collected("route urgent selection restore", checkRouteUrgentRestore)),
  collected("unread patient suggestion", checkUnreadPatientSuggestion),
];
