"use strict";
// Links from other lists to one appointment or one round: what is read again, where it lands and the way back.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, settle} = require("../runtime");
const {collected} = require("../registry");

const run = code => vm.runInContext(code, sandbox);
const DAY = "2026-06-18", MOVED = "2026-06-20";
const visit = (id, extra = {}) => ({visit_id: id, patient_id: id, patient_name: "合成 患者" + id, kind: "core.other", status: "planned",
  staff_id: 1, staff_name: "合成 職員一", visit_date: DAY, start_time: "10:00", created_at: 1000 + id, version: 1, ...extra});
const round = (id, visits, extra = {}) => ({round_id: id, facility_id: 5, facility_name: "合成施設", unit_id: null, unit_name: null,
  round_date: DAY, start_time: "10:00", status: "planned", note: "", staff_id: visits[0].staff_id, staff_name: visits[0].staff_name,
  version: 1, created_at: 5000 + id, visits_digest: "synthetic", visits, ...extra});
const other = {staff_id: 2, staff_name: "合成 職員二"};

// The moves are kept instead of followed, and ``land`` hands one to the visit screen as setScreen would.
async function withLists(check, attrs = {}) {
  const hc = run("hc"), before = {...hc}, realNow = run("Date.now"), focused = document.activeElement;
  const saved = Object.fromEntries(["api", "setScreen", "leaveEditors", "AbortController", "matchMedia"].map(name => [name, sandbox[name]]));
  const h = {hc, moves: [], reads: [], visits: [], rounds: [], meetings: [], answers: {}};
  h.page = () => hc.page;
  h.land = async (move = h.moves.at(-1)) => {
    assert.equal(move.screen, "visits");
    hc.mode = "visits";
    document.body.focus();
    await run("hcScreens").definition("visits").show(move.options);
    await settle();
    return document.activeElement;
  };
  h.staff = () => hc.page.querySelector(".day-visits").selectedStaff();
  try {
    sandbox.AbortController = AbortController;
    run("Date.now = () => Date.UTC(2026, 5, 16, 0)");
    Object.assign(hc, {enabled: true, routes: false, actor: 1, user: null, csrf: "synthetic", notice: null, mode: "office", scope: "all",
      scopeResolved: null, officeWide: true, visitPeriod: null, day: null, dayStaff: null, facilityView: null, readOnly: false, chartOrigin: null,
      staff: [{staff_id: 1, name: "合成 職員一", active: true}, {staff_id: 2, name: "合成 職員二", active: true}],
      meta: {qualifications: {}, roles: {}, visit_kinds: {"core.other": "合成の訪問"}, event_kinds: {}, modules: []}, ...attrs});
    sandbox.setScreen = async (screen, options = {}) => {h.moves.push({screen, options});};
    sandbox.api = async (key, params = {}) => {
      h.reads.push([key, {...params}]);
      const answer = h.answers[key];
      if (answer instanceof Error) throw answer;
      if (answer) return answer(params);
      if (key === "hc/visits") return {items: h.visits.filter(row => row.patient_id === params.patient && row.visit_id === params.visit)};
      if (key === "hc/schedule") return {visits: h.visits.filter(row => row.visit_date === params.date), events: []};
      if (key === "hc/rounds") return {items: h.rounds.filter(row => row.round_date === params.date)};
      if (key === "hc/meetings-on") return {items: h.meetings};
      if (key === "hc/days") return {days: Array.from({length: 7}, (_, i) => ({date: run("shiftDay")(params.from, i),
        planned: 0, done: 0, cancelled: 0, by_staff: {}}))};
      throw new Error("unexpected read: " + key);
    };
    await check(h);
  } finally {
    run("Date").now = realNow;
    for (const key of Object.keys(hc)) if (!(key in before)) delete hc[key];
    Object.assign(hc, before); Object.assign(sandbox, saved);
    document.activeElement = focused;
  }
}
// One link on a list, pressed as the lists press it.
function link(options) {
  const host = new Element("div"), node = new Element("button");
  host.append(node);
  document.body.append(host);
  run("hc").page = host;
  node.onclick = () => run("openDayVisit")(node, {patient: 7, visit: 7, date: DAY, label: "合成の一覧で選んだ訪問", ...options});
  return {host, node};
}

async function checkOneVisit() {
  await withLists(async h => {
    // Same person twice on one day, and the wanted one belongs to a colleague and is already done.
    h.visits = [visit(8, {patient_id: 7}), visit(7, {...other, start_time: "15:00", status: "done"})];
    h.hc.dayStaff = {actor: 1, key: 1};
    const {node} = link();
    await node.onclick();
    assert.deepEqual(h.reads, [["hc/visits", {patient: 7, visit: 7}]]);
    const {options} = h.moves[0];
    assert.equal(options.date, DAY);
    const focus = await h.land();
    assert.equal(focus.dayRecord.visitId, 7);
    assert.equal(h.staff(), "all");
    assert.deepEqual({...h.hc.dayStaff}, {actor: 1, key: 1}, "the usual staff filter is kept");
    // A visit of the same number registered again is not the one that was chosen.
    h.visits[1] = {...h.visits[1], created_at: 1};
    assert.match(content(await h.land()), /合成の一覧で選んだ訪問を現在の一覧で確認できません/);
    for (const status of ["planned", "cancelled"]) {
      h.visits[1] = visit(7, {...other, status});
      assert.equal((await h.land()).dayRecord.visitId, 7, status);
    }
  });
}

async function checkMovedOrMissing() {
  await withLists(async h => {
    const {host, node} = link();
    await node.onclick();
    assert.equal(h.moves.length, 0);
    assert.match(content(host), /この訪問を確認できません。一覧を更新してください/);
    h.visits = [visit(7, {visit_date: MOVED})];
    await node.onclick();
    assert.equal(h.moves.length, 0, "a moved visit is explained before the list is left");
    assert.match(content(host), /訪問日が.*6月20日.*に変わっています/);
    assert.doesNotMatch(content(host), /確認できません/);
    button(host, "変更後の訪問を開く").onclick();
    assert.equal(h.moves[0].options.date, MOVED);
    assert.equal((await h.land()).dayRecord.visitId, 7);
  });
  await withLists(async h => {
    const {host, node} = link();
    h.answers["hc/visits"] = new Error("offline");
    await node.onclick();
    assert.match(content(host), /確認できませんでした。通信状態を確かめて、もう一度押してください/);
    for (const items of [undefined, [visit(7), visit(7)], [visit(7, {patient_id: 8})], [visit(7, {visit_date: "2026-02-30"})]]) {
      h.answers["hc/visits"] = () => ({items});
      await node.onclick();
      assert.match(content(host), /この訪問を確認できません/);
    }
    assert.equal(h.moves.length, 0);
  });
}

async function checkLastPressAndScope() {
  await withLists(async h => {
    h.visits = [visit(7), visit(9)];
    const pending = [];
    h.answers["hc/visits"] = params => new Promise(resolve => pending.push(() => resolve({items: h.visits.filter(row => row.visit_id === params.visit)})));
    const {host, node} = link(), second = new Element("button");
    host.append(second);
    const first = node.onclick();
    const last = run("openDayVisit")(second, {patient: 9, visit: 9, date: DAY, label: "別の訪問"});
    assert.equal(host.querySelectorAll(".state-note").length, 1);
    pending[1](); await last;
    pending[0](); await first;
    assert.deepEqual(h.moves.map(move => move.options.chartTarget.visitId), [9]);
    // Neither another operator nor a list already left can be taken to the visit.
    const actor = node.onclick();
    h.hc.actor = 2;
    pending[2](); await actor;
    h.hc.actor = 1;
    const left = node.onclick();
    node.isConnected = false;  // a detached stub keeps its children connected
    pending[3](); await left;
    assert.equal(h.moves.length, 1);
    node.isConnected = true;
    Object.assign(h.hc, {scope: "facility:5", scopeResolved: {patients: [9], projects: []}});
    await node.onclick();
    assert.equal(pending.length, 4, "a patient outside the range is not read");
    assert.match(content(host), /「全体」にすると開けます/);
    host.remove();
  });
}

const roundMove = extra => ({screen: "visits", options: {date: DAY, roundTarget: {date: DAY, roundId: 3, facilityId: 5, visits: [31],
  label: "合成施設の巡回", current: run("careScopeGuard")(), ...extra}}});
async function checkOneRound() {
  await withLists(async h => {
    const mine = [visit(21, {round_id: 2}), visit(22, {round_id: 2})];
    const wanted = [visit(31, {...other, round_id: 3}), visit(32, {...other, round_id: 3})];
    h.visits = [...mine, ...wanted];
    h.rounds = [round(2, mine), round(3, wanted, {start_time: "14:00"})];
    h.hc.dayStaff = {actor: 1, key: 1};
    // The meeting brings a colleague after the round is drawn. The round must stay.
    h.meetings = [{meeting_id: 1, meeting_date: DAY, patient_id: 1, staff_ids: [9], start_time: "09:00"}];
    const focus = await h.land(roundMove());
    assert.match(content(focus), /合成 患者31[\s\S]*合成 患者32/);
    assert.ok(focus.matches(".round-card"));
    assert.equal(h.staff(), "all");
    assert.equal(h.hc.dayStaff.key, 1);
    assert.equal(h.page().querySelectorAll(".round-card").length, 2);
    // Choosing a colleague afterwards is an ordinary choice again.
    await h.page().querySelector(".day-staff").querySelectorAll("button").find(tab => /職員二/.test(tab.textContent)).onclick();
    assert.equal(h.staff(), 2);
    assert.equal(h.page().querySelectorAll(".round-card").length, 1);
    await h.land(roundMove());
    assert.equal(h.staff(), 2, "a filter that already shows the round is kept");
    h.rounds[1] = {...h.rounds[1], status: "cancelled", visits: wanted.map(row => ({...row, status: "cancelled"}))};
    h.visits = [...mine, ...h.rounds[1].visits];
    const cancelled = await h.land(roundMove());
    assert.ok(cancelled.matches(".round-card") && /中止/.test(content(cancelled)));
  });
}

// The pressed button leaves the page with the failed day, and a browser then puts the focus on the body.
async function again(retry) {
  const reading = retry.onclick();
  document.body.focus();
  await reading;
  await settle();
}
async function checkRoundNotFound() {
  await withLists(async h => {
    const rows = [visit(31, {round_id: 3})];
    h.visits = rows; h.rounds = [round(3, rows)];
    for (const extra of [{roundId: 4}, {facilityId: 6}, {created: 1}, {visits: [99]}]) {
      const focus = await h.land(roundMove(extra));
      assert.match(content(focus), /合成施設の巡回を現在の一覧で確認できません。.*6月18日.*すべての訪問を表示しています/);
      assert.equal(h.staff(), "all");
    }
    // The part of a round that a range shows is listed visit by visit. The first patient does not stand in for it.
    h.rounds = [round(3, rows, {split: true, partial: true})];
    assert.match(content(await h.land(roundMove())), /一部の患者だけが表示範囲にあるため、訪問ごとに並べています/);
    h.rounds = [round(3, rows)];
    h.answers["hc/rounds"] = new Error("offline");
    assert.match(content(await h.land(roundMove())), /合成施設の巡回を読み込めませんでした/);
    delete h.answers["hc/rounds"];
    await again(button(h.page(), "もう一度読み込む"));
    assert.ok(document.activeElement.matches(".round-card"), "a retry still looks for the round");
    h.answers["hc/schedule"] = new Error("offline");
    const retry = await h.land(roundMove());
    assert.equal(retry.textContent, "もう一度読み込む");
    delete h.answers["hc/schedule"];
    await again(retry);
    assert.ok(document.activeElement.matches(".round-card"));
    const stale = await h.land(roundMove({current: () => false}));
    assert.equal(stale, document.body);
  });
}

async function checkWayBack() {
  await withLists(async h => {
    h.visits = [visit(7)];
    let opened = 0, valid = true;
    const checkReturn = {current: () => valid, label: "合成の一覧に戻る", open: () => {opened++;}};
    await link({checkReturn}).node.onclick();
    const back = () => button(h.page(), "合成の一覧に戻る");
    const focus = await h.land();
    back().onclick();
    assert.equal(opened, 1);
    // Opening the chart and coming back to the day keeps the way back to the list.
    focus.onclick();
    const {chartOrigin} = h.moves.at(-1).options;
    assert.equal(chartOrigin.checkReturn, checkReturn);
    await h.land({screen: "visits", options: {date: DAY, chartTarget: chartOrigin}});
    assert.ok(back());
    await run("changeScheduleDay")(DAY, {period: {mode: "month", current: () => true}});
    await settle();
    assert.ok(back(), "the month keeps it too");
    // An open edit is settled before the list is told to restore its place.
    await h.land(h.moves[0]);
    const form = new Element("form"), field = new Element("input");
    form.append(field); h.page().append(form);
    run("trackEditor")(form, true);
    let asked = 0;
    sandbox.leaveEditors = async () => {asked++;};
    back().onclick();
    assert.deepEqual([asked, opened], [1, 1]);
    run("trackEditor")(form, false);
    form.remove();
    valid = false;
    back().onclick();
    assert.equal(opened, 1);
  });
}

module.exports = [
  collected("a list opens one visit whatever its staff or status", checkOneVisit),
  collected("a moved or missing visit is explained on its list", checkMovedOrMissing),
  collected("only the last link and its own range may leave", checkLastPressAndScope),
  collected("a list opens one round", checkOneRound),
  collected("a round that cannot be shown leaves its reason", checkRoundNotFound),
  collected("the way back to the list", checkWayBack),
];
