"use strict";
// Links from other lists to one appointment or one round: what is read again, where it lands and the way back.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, document, sandbox, content, button, settle, runTimers} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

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
  const saved = Object.fromEntries(["api", "hcPost", "reviewAction", "setScreen", "leaveEditors", "AbortController", "matchMedia"].map(name => [name, sandbox[name]]));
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
// The first visit after a discharge is known by its edition only. Its day comes from the read, not from a guess.
async function checkVisitEdition() {
  await withLists(async h => {
    h.visits = [visit(8, {patient_id: 7}), visit(7, {...other, start_time: "15:00", status: "done", visit_date: MOVED, version: 5})];
    const {host, node} = link({date: undefined, version: 4});
    await node.onclick();
    assert.match(content(host), /訪問の記録が変わりました/);
    assert.equal(h.moves.length, 0);
    const same = link({date: undefined, version: 5});
    await same.node.onclick();
    assert.deepEqual(h.reads.at(-1), ["hc/visits", {patient: 7, visit: 7}]);
    assert.equal(h.moves.length, 1);
    assert.equal(h.moves[0].options.date, MOVED);
    assert.match(content(await h.land()), /合成 患者7|15:00/);
    // Only the version changes between the link's read and the schedule's own read.
    h.visits[1] = {...h.visits[1], version: 6};
    const notice = await h.land();
    assert.equal(notice.dayRecord, undefined);
    assert.match(content(notice), /合成の一覧で選んだ訪問の記録が変わりました/);
    // An existing list that lost its day still explains itself instead of moving.
    const undated = link({date: undefined});
    await undated.node.onclick();
    assert.equal(h.moves.length, 1);
    assert.match(content(undated.host), /変更後の訪問を開く/);
  });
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
    // The day's own return is above every earlier visit. The visit that was opened carries one as well.
    const near = () => h.page().querySelectorAll(".entry-return");
    assert.equal(near().length, 1);
    assert.ok(focus.closest(".visit-wrap").contains(near()[0]));
    assert.equal(near()[0].textContent, "合成の一覧に戻る");
    near()[0].onclick();
    assert.equal(opened, 1);
    // Opening the chart and coming back to the day keeps the way back to the list.
    focus.onclick();
    const {chartOrigin} = h.moves.at(-1).options;
    assert.equal(chartOrigin.checkReturn, checkReturn);
    await h.land({screen: "visits", options: {date: DAY, chartTarget: chartOrigin}});
    assert.ok(back() && near().length === 1);
    await run("changeScheduleDay")(DAY, {period: {mode: "month", current: () => true}});
    await settle();
    assert.ok(back(), "the month keeps it too");
    assert.equal(near().length, 0);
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

// One call told a facility about a whole round. 「今日」 keeps it on one line in both lists.
async function checkContactRounds() {
  await withLists(async h => {
    const early = [visit(21, {round_id: 2}), visit(22, {round_id: 2})];
    const late = [visit(31, {...other, round_id: 3, start_time: "15:00"}), visit(32, {...other, round_id: 3, start_time: "15:00"})];
    h.visits = [...early, ...late];
    h.rounds = [round(2, early), round(3, late, {start_time: "15:00"})];
    h.answers["hc/visit-contacts"] = () => ({items: late.map(row => ({...row, facility_name: "合成施設", contact: {state: "none", recorded: false}}))});
    const panel = run("visitContactPanel")(undefined, sandbox.api);
    document.body.append(panel);
    await panel.loaded;
    button(panel, "合成施設　巡回 2人").onclick();
    assert.match(content(await h.land()), /合成 患者31[\s\S]*合成 患者32/);
    assert.ok(h.page().querySelector(".entry-return").closest(".round-card"));
    const back = () => {
      button(h.page(), "今日に戻る").onclick();
      const {screen, options: {noticeTarget}} = h.moves.at(-1);
      assert.deepEqual([screen, noticeTarget.screen, noticeTarget.current()], ["today", "today", true]);
      return noticeTarget;
    };
    assert.equal(back().visitContact, 31);
    panel.remove();
    h.answers["hc/contact-followups"] = () => ({omitted: 0, items: [{contact_id: 6, thread_id: 5, patient_id: 32, patient: "合成 患者32", visit_id: 32,
      visit_date: DAY, others: 1, purpose_label: "訪問前の連絡", recipient_name: "合成施設", result_label: "不在", contacted_at: "2026-06-16T09:00"}]});
    const replies = run("contactFollowups")(undefined, sandbox.api);
    document.body.append(replies);
    await replies.loaded; await settle();
    const open = button(replies, "訪問予定を開く");
    assert.equal(open.getAttribute("aria-label"), "訪問予定を開く　合成 患者32（患者ID 32）　ほか1人の訪問");
    await open.onclick();
    assert.equal(h.moves.at(-1).options.roundTarget.roundId, 3);
    assert.ok((await h.land()).matches(".round-card"));
    assert.equal(back().contact, 5);
    // The round no longer holds this visit: the visit itself is what the call was about.
    h.visits = [...early, late[0], {...late[1], round_id: null}];
    h.rounds[1] = round(3, [late[0]]);
    await open.onclick();
    assert.equal((await h.land()).dayRecord.visitId, 32);
    replies.remove();
  });
}

// The change worklist names the same call by its round's day. A reply due on another day is not that day.
async function checkWorklistRound() {
  await withLists(async h => {
    const rows = [visit(31, {round_id: 3}), visit(32, {round_id: 3})];
    h.visits = rows; h.rounds = [round(3, rows)];
    Object.assign(h.hc, {resident: true, meta: {...h.hc.meta, write_level: "clinical_confirm", modules: [{name: "pharmacy"}]},
      staff: [{staff_id: 1, name: "合成 職員一", active: true, qualifications: ["pharmacy.pharmacist"]}]});
    const row = {kind: "contact", id: 5, version: 6, patient_id: 31, patient: "合成 患者31", label: "返事待ち", due: "2026-06-17", visit_id: 31, round_day: DAY};
    const place = {screen: "today", row: "change:x", changeWork: true, focus: "x", index: 0, owner: "all", day: "2026-06-16", offset: 0};
    const group = run("changeWorkAction")(row, () => true, () => place, () => {}, () => {});
    const host = new Element("div");
    host.append(group); document.body.append(host); h.hc.page = host;
    await button(group, "予定を開く").onclick();
    await settle();
    assert.equal(h.moves[0].options.date, DAY);
    assert.ok((await h.land()).matches(".round-card"));
    button(h.page(), "今日に戻る").onclick();
    const {noticeTarget} = h.moves.at(-1).options;
    assert.deepEqual([noticeTarget.changeWork, noticeTarget.focus, noticeTarget.owner, noticeTarget.current()], [true, "x", "all", true]);
    const visitPlace = {screen: "visits", date: DAY, patientId: 31, visitId: 31, staff: 1,
      created: rows[0].created_at, period: {mode: "week", owner: "mine"}};
    const scheduled = run("changeWorkAction")(row, () => true, () => visitPlace, () => {}, () => {});
    host.append(scheduled);
    await button(scheduled, "予定を開く").onclick();
    await settle();
    assert.ok((await h.land()).matches(".round-card"));
    button(h.page(), "訪問予定に戻る").onclick();
    const {chartTarget, date} = h.moves.at(-1).options;
    assert.deepEqual([date, chartTarget.visitId, chartTarget.patientId, chartTarget.staff, chartTarget.period.mode,
      chartTarget.current()], [DAY, 31, 31, 1, "week", true]);
    h.moves.length = 0;
    h.visits = [visit(31, {round_id: 3, visit_date: MOVED}), rows[1]];
    await button(group, "予定を開く").onclick();
    await settle();
    assert.equal(h.moves.length, 0);
    assert.match(content(host), /訪問日が2026年6月20日/);
    host.remove();
  });
}

// The last seven days know a visit by its number and day. The facility board also knows the patient.
async function checkBoardVisit() {
  await withLists(async h => {
    h.visits = [visit(8, {patient_id: 7}), visit(7, other)];
    h.answers["hc/visits"] = params => ({items: h.visits.filter(row => params.date ? row.visit_date === params.date :
      row.patient_id === params.patient && row.visit_id === params.visit)});
    const host = new Element("div"), room = {patient_name: "合成 患者7", project_id: 70};
    document.body.append(host); h.hc.page = host;
    const mark = (person, refs, count = refs.length) => {
      const node = run("boardMark")(person, DAY, {kind: "visit", count, ref_count: count, refs});
      host.replaceChildren(node);
      return node;
    };
    const plain = mark(room, [{visit_id: 7}]);
    assert.match(plain.getAttribute("aria-label"), /　訪問予定を開く$/);
    await plain.onclick();
    assert.deepEqual(h.reads.at(-1), ["hc/visits", {date: DAY}]);
    assert.equal((await h.land()).dayRecord.visitId, 7);
    h.hc.page = host;
    await mark({...room, patient_id: 7}, [{visit_id: 7}]).onclick();
    assert.deepEqual(h.reads.at(-1), ["hc/visits", {patient: 7, visit: 7}]);
    assert.equal(h.moves.length, 2);
    await mark(room, [{visit_id: 99}]).onclick();
    assert.equal(h.moves.length, 2);
    assert.match(content(host), /この訪問を確認できません/);
    const day = mark(room, [{visit_id: 7}, {visit_id: 8}]);
    assert.match(day.getAttribute("aria-label"), /この日の訪問一覧を開く$/);
    day.onclick();
    assert.deepEqual({...h.moves.at(-1).options}, {date: DAY});
    host.remove();
  });
}

async function checkUrgentVisit() {
  await withLists(async h => {
    const input = value => ({value, validity: {valid: true}}), form = new Element("form"), message = new Element("div"), sent = [];
    const people = [31, 32].map(id => ({patient_id: id, name: "合成 患者" + id, status: "active", version: 3}));
    h.answers["hc/patients"] = () => ({items: people});
    const proposal = ids => ({staff_id: 1, day: DAY, kind: "core.other", visit_minutes: 30, ordering_note: "", unplaceable: [],
      items: ids.map((id, i) => ({patient_id: id, start_time: `1${i}:00`, end_time: `1${i}:30`})),
      versions: {staff: 1, patients: Object.fromEntries(ids.map(id => [id, 3]))}});
    const register = async ids => {
      Object.assign(h.hc, {page: form, staff: h.hc.staff.map(person => ({...person, version: 1}))});
      sandbox.hcPost = async () => ({proposal: proposal(ids)});
      const {box} = run("visitPlanner")({day: input(DAY), time: input("09:00"), kind: input("core.other"), minutes: input("30"),
        save: {submit: decision => sent.push(decision), message, controls: new Element("fieldset")}, form, current: () => true, reload() {}});
      form.replaceChildren(box, message); document.body.append(form);
      box.open = true; await box.ontoggle(); await settle();
      const [staff, pick] = box.querySelectorAll("select");
      staff.validity = {valid: true}; staff.value = "1"; staff.onchange();
      for (const id of ids) {pick.value = String(id); pick.onchange();}
      await button(box, "予定案を表示").onclick();
      button(box, "登録内容を確認").onclick();
      sent.at(-1).onResult({visits: ids.map((id, i) => visit(100 + id, {patient_id: id, start_time: `1${i}:00`}))});
    };
    h.visits = [visit(9), visit(131, {patient_id: 31})];
    await register([31]);
    await button(message, "登録した訪問を見る").onclick();
    assert.equal((await h.land()).dayRecord.visitId, 131);
    await register([31, 32]);
    button(message, "この日の訪問を見る").onclick();
    assert.deepEqual({...h.moves.at(-1).options}, {date: DAY}, "several new visits are the day's plan");
    form.remove();
  });
}

const MONTH = "2026-05";
const monthVisit = (id, extra = {}) => ({visit_id: id, date: "2026-05-10", status: "planned", kind: "合成の訪問", staff: "合成 職員一", staff_id: 1,
  start_time: "10:00", purposes: [], contact_recorded: null, contact_required: false, actual_start_time: null, actual_end_time: null, ...extra});
const person = (id, visits, name = "合成 患者" + id) => ({patient_id: id, name, planned: visits.length, done: 0, cancelled: 0, visits});
const flag = (code, id, patient) => ({code, visit_id: id, patient_id: patient, date: "2026-05-10"});
const review = (patients, anomalies) => ({month: MONTH, revision: "r1", hash: "h1", reviewed: false, changed_since_review: false,
  last_review_at: null, anomalies, ledger_split: {home: 0, facility: 0}, patients,
  tallies: {by_kind: {}, by_week: {}, tasks: {planned: 0, done: 0, cancelled: 0}}});
async function showMonth(h, data, options = {}) {
  h.answers["hc/monthly-review"] = () => ({review: data});
  Object.assign(h.hc, {mode: "office", outputMonth: MONTH, outputSection: "review"});
  document.body.focus();
  run("officeScreens").items.outputs.show(options);
  await settle();
}
const monthBox = h => h.page().querySelector(".month-people");
const people = h => monthBox(h).querySelectorAll(".month-person");
const filters = h => ({search: monthBox(h).querySelector("input"), code: monthBox(h).querySelector("select")});
function unfold(details) {details.open = true; details.ontoggle(); return details;}
async function backToMonth(h, data) {
  button(h.page(), "月の実績に戻る").onclick();
  const move = h.moves.at(-1);
  assert.equal(move.screen, "office");
  assert.equal(move.options.section, "outputs");
  await showMonth(h, data, move.options);
  return document.activeElement;
}

async function checkMonthLines() {
  await withLists(async h => {
    // Two visits of one patient on one day, one of them with two reasons.
    const rows = [monthVisit(1, {start_time: null}), monthVisit(2, {staff: "未定", staff_id: null}), monthVisit(3, {date: "2026-05-20", status: "done"})];
    await showMonth(h, review([person(7, rows), person(8, [monthVisit(9)])],
      [flag("still_planned", 2, 7), flag("unassigned", 2, 7)]));
    assert.match(content(monthBox(h)), /要確認の訪問 1件（確認項目 2件）/);
    const plain = unfold(people(h)[0]);
    assert.doesNotMatch(content(plain), /ほかの訪問/);
    assert.deepEqual(plain.querySelectorAll("button").map(node => node.getAttribute("aria-label")), [
      "この訪問を開く　合成 患者7（患者ID 7）　2026年5月10日(日) 時刻未定　予定　合成 職員一（職員ID 1）　訪問番号 1",
      "この訪問を開く　合成 患者7（患者ID 7）　2026年5月10日(日) 10:00　予定　担当未定　訪問番号 2　日付を過ぎても予定のまま　担当なし",
      "この訪問を開く　合成 患者7（患者ID 7）　2026年5月20日(水) 10:00　実施　合成 職員一（職員ID 1）"]);
    const {code} = filters(h);
    code.value = "unassigned"; code.onchange();
    assert.match(content(monthBox(h)), /1人 \/ 全2人.*CSVと月の確認は全2人が対象/);
    assert.deepEqual(unfold(people(h)[0]).querySelectorAll(".month-visit").map(line => line.visitId), [2, undefined, 1, 3],
      "the visit that matches comes first and the others stay for comparison");
    assert.match(content(people(h)[0]), /この月のほかの訪問/);
    assert.ok(button(h.page(), "月全体の実績CSV"));
    assert.ok(button(h.page(), "月全体の内容を確認"));
  });
}

async function checkMonthSearchComposition() {
  await withLists(async h => {
    const all = Array.from({length: 200}, (_, i) => person(i + 1, [monthVisit(1000 + i)]));
    await showMonth(h, review(all, all.map((row, i) => flag("unassigned", 1000 + i, row.patient_id))));
    const {search} = filters(h), box = monthBox(h), outer = box.children[3];
    const status = box.querySelectorAll("p").find(node => node.className === "hc-quiet");
    // Like a browser NodeList, the rows are iterable but have no array methods.
    const findAll = outer.querySelectorAll.bind(outer);
    outer.querySelectorAll = selector => {
      const rows = findAll(selector);
      return {length: rows.length, [Symbol.iterator]: () => rows.values()};
    };
    let redraws = 0;
    const replace = outer.replaceChildren;
    outer.replaceChildren = function (...nodes) {redraws++; return replace.apply(this, nodes);};
    assert.equal(people(h).length, 20);
    monthBox(h).querySelector(".output-more").onclick();
    assert.equal(people(h).length, 40);
    const twentyFirst = unfold(people(h)[20]);
    assert.equal(twentyFirst.patientId, 21);
    const unchanged = status.textContent;
    search.listeners.compositionstart();
    for (const value of ["ご", "ごう", "ごうせい"]) {
      search.value = value;
      search.listeners.input({isComposing: true});
    }
    assert.equal(redraws, 0, "three composing inputs do not rebuild the month list");
    assert.equal(status.textContent, unchanged);
    assert.equal(people(h).length, 40);
    search.value = "合成";
    search.listeners.compositionend();
    search.listeners.input({isComposing: false});
    await runTimers();
    assert.equal(redraws, 1, "the confirmed value and duplicate input rebuild once");
    assert.equal(people(h).length, 40, "the open twenty-first person stays inside the rebuilt pages");
    assert.equal(people(h)[20].patientId, 21);
    assert.equal(people(h)[20].open, true);
    assert.equal(h.moves.length, 0);
    assert.equal(h.reads.length, 1, "filtering only uses the initial monthly review");
    search.listeners.compositionstart();
    search.value = "合成 別";
    search.listeners.input({isComposing: true});
    search.value = "合成";
    search.listeners.compositionend();
    await runTimers();
    assert.equal(redraws, 1, "a cancelled conversion keeps the committed condition");
    search.listeners.compositionstart();
    search.value = "患者22";
    search.listeners.input({isComposing: true});
    search.listeners.compositionend();
    await runTimers();
    assert.equal(redraws, 2, "input before compositionend is applied once after confirmation");
    assert.deepEqual(people(h).map(row => row.patientId), [22]);
    assert.ok(!people(h)[0].open, "a disappeared patient is not replaced by a selected neighbour");
  });
}

async function checkMonthReturn() {
  await withLists(async h => {
    const all = Array.from({length: 45}, (_, i) => person(i + 1, [monthVisit(100 + i), monthVisit(200 + i, {start_time: "15:00"})]));
    const flags = all.map((row, i) => flag("unassigned", 200 + i, row.patient_id));
    await showMonth(h, review(all, flags));
    const {search, code} = filters(h);
    search.value = "合成"; search.listeners.input({isComposing: false}); await runTimers();
    code.value = "unassigned"; code.onchange();
    for (let i = 0; i < 2; i++) monthBox(h).querySelector(".output-more").onclick();
    assert.equal(people(h).length, 45);
    unfold(people(h)[2]);
    const line = unfold(people(h)[40]);
    h.visits = [visit(140, {patient_id: 41, visit_date: "2026-05-10"}), visit(240, {patient_id: 41, visit_date: "2026-05-10", start_time: "15:00"})];
    await line.querySelector("button").onclick();
    assert.equal(h.moves[0].options.chartTarget.visitId, 240);
    assert.equal((await h.land()).dayRecord.visitId, 240);
    let focus = await backToMonth(h, review(all, flags));
    assert.equal(filters(h).search.value, "合成");
    assert.equal(filters(h).code.value, "unassigned");
    assert.equal(people(h).length, 45);
    assert.deepEqual(people(h).filter(row => row.open).map(row => row.patientId), [3, 41]);
    assert.match(focus.getAttribute("aria-label"), /患者41.*15:00/);
    // A changed filter match must never open the next patient's record.
    const left = flags.filter(row => row.patient_id !== 41);
    focus = await backToMonthAgain(h, review(all, left));
    assert.equal(filters(h).code.value, "unassigned");
    assert.match(content(focus), /合成 患者41の訪問（2026年5月10日.*）は、今の条件に当たらなくなりました。/);
    const list = focus.parentNode.children, after = list[list.indexOf(focus) + 1];
    assert.equal(after.patientId, 42);
    assert.ok(!after.open);
    assert.deepEqual(people(h).filter(row => row.open).map(row => row.patientId), [3]);
    focus = await backToMonthAgain(h, review(all, []));
    assert.match(content(focus), /今の条件に当たらなくなりました。$/);
    assert.match(content(monthBox(h)), /条件に合う患者はいません/);
    // Moved to another month: the same patient's remaining visits follow.
    focus = await backToMonthAgain(h, review(all.map(row => row.patient_id === 41 ? person(41, [monthVisit(140)]) : row), [flag("unassigned", 140, 41)]));
    assert.match(content(focus), /この月の一覧にありません/);
    // A reader who has already moved on keeps their place. Another operator starts afresh.
    const {options} = h.moves.at(-1);
    h.answers["hc/monthly-review"] = () => ({review: review(all, flags)});
    document.body.focus();
    run("officeScreens").items.outputs.show(options);
    const elsewhere = new Element("input");
    elsewhere.focus();
    await settle();
    assert.equal(document.activeElement, elsewhere);
    h.hc.actor = 2;
    await showMonth(h, review(all, flags), options);
    assert.equal(filters(h).search.value, "");
    assert.equal(people(h).length, 20);
  });
  await withLists(async h => {
    const data = review([person(7, [monthVisit(1), monthVisit(2, {start_time: "15:00"})])], [flag("unassigned", 1, 7)]);
    await showMonth(h, data);
    const {code} = filters(h);
    code.value = "unassigned"; code.onchange();
    h.visits = [visit(2, {patient_id: 7, visit_date: "2026-05-10", start_time: "15:00"})];
    const comparison = unfold(people(h)[0]).querySelectorAll(".month-visit").find(line => line.visitId === 2);
    await comparison.link.onclick();
    assert.equal((await h.land()).dayRecord.visitId, 2);
    const focus = await backToMonth(h, data);
    assert.equal(filters(h).code.value, "unassigned");
    assert.match(focus.getAttribute("aria-label"), /患者7.*15:00/);
    assert.doesNotMatch(content(monthBox(h)), /今の条件に当たらなくなりました/);
  });
}
// The same trip answered by another state of the month.
async function backToMonthAgain(h, data) {
  await showMonth(h, data, h.moves.at(-1).options);
  return document.activeElement;
}

// The morning round of the same facility and the round of another one are on the same day.
async function checkRegisteredRound() {
  await withLists(async h => {
    const rows = [visit(31, {round_id: 3, start_time: "15:00"})], morning = [visit(21, {round_id: 2})], away = [visit(41, {round_id: 4})];
    h.visits = [...morning, ...rows, ...away];
    const saved = round(3, rows, {facility_id: 5, facility_name: "見本ホーム", unit_id: 6, start_time: "15:00"});
    h.rounds = [round(2, morning, {facility_name: "見本ホーム"}), saved, round(4, away, {facility_id: 9})];
    h.answers["hc/round-candidates"] = ({facility, unit, date}) => ({items: [{patient_id: 31, name: "合成 患者31", room_label: "301", absence_kind: null}],
      facility_id: facility, facility_name: "見本ホーム", unit_id: Number(unit), unit_name: "南棟", round_date: date, digest: "synthetic"});
    sandbox.reviewAction = async () => true;
    const facility = {facility_id: 5, name: "見本ホーム", version: 1, active: 1, units: [{unit_id: 6, name: "南棟", active: 1}], residencies: [], contacts: []};
    const register = async record => {
      sandbox.hcPost = async () => ({ok: true, record, warnings: []});
      const form = run("roundForm")(facility);
      document.body.append(form);
      h.hc.page = form;
      form.querySelectorAll("input").find(node => node.type === "date").value = DAY;
      form.querySelector("select").listeners.change();
      await settle();
      await form.onsubmit({preventDefault() {}});
      await settle();
      return form;
    };
    const form = await register(saved);
    button(form, "登録した巡回を見る").onclick();
    const focus = await h.land();
    assert.match(content(focus), /見本ホーム[\s\S]*合成 患者31/);
    assert.ok(focus.matches(".round-card"));
    button(h.page(), "見本ホームの巡回の登録へ戻る").onclick();
    assert.equal(h.moves.at(-1).screen, "facilities");
    assert.deepEqual([h.hc.facilityView.id, h.hc.facilityView.panel, h.hc.facilityView.returning], [5, "plan", false]);
    form.remove();
    // An answer without the round can only offer the day, and says so.
    const bare = await register({});
    assert.equal(button(bare, "登録した巡回を見る"), null);
    button(bare, "この日の訪問を見る").onclick();
    assert.deepEqual({...h.moves.at(-1).options}, {date: DAY});
    bare.remove();
  });
}

// A month mostly holds days that are over. Each status opens its own visit there, and looking writes nothing.
async function checkMonthPastVisits() {
  await withLists(async h => {
    const past = "2026-05-10", posts = [];
    sandbox.hcPost = async (...args) => {posts.push(args);};
    const at = (id, extra) => visit(id, {patient_id: 7, patient_name: "合成 患者7", visit_date: past, ...extra});
    const mates = [at(3, {...other, status: "done", round_id: 3, start_time: "13:00"}),
      visit(31, {...other, status: "done", round_id: 3, start_time: "13:00", visit_date: past})];
    h.visits = [at(1, {status: "done"}), at(2, {...other, status: "cancelled", start_time: "15:00"}), ...mates, at(4, {start_time: "17:00"})];
    h.rounds = [round(3, mates, {round_date: past, status: "done", start_time: "13:00"})];
    h.hc.dayStaff = {actor: 1, key: 1};
    const rows = h.visits.filter(row => row.patient_id === 7);
    const data = review([person(7, rows.map(row => monthVisit(row.visit_id, {status: row.status, start_time: row.start_time, staff_id: row.staff_id})))], []);
    const open = async index => {
      await showMonth(h, data);
      await unfold(people(h)[0]).querySelectorAll("button")[index].onclick();
      return h.land();
    };
    for (const [index, row] of rows.entries()) {
      const focus = await open(index);
      assert.equal(focus.dayRecord?.visitId, row.visit_id, `${row.status} ${row.round_id ? "in a round" : "alone"}`);
      assert.equal(h.page().querySelectorAll(".visit-run").length, 0, "no visit is started");
      assert.equal(h.page().querySelectorAll(".entry-return").length, 1);
    }
    // Handed to a colleague since the month was read: still this visit, not the first person's next one.
    h.visits[0] = {...h.visits[0], ...other, version: 2};
    assert.equal((await open(0)).dayRecord.visitId, 1);
    // Gone between the check and the day: the reason, and no other visit of the same patient.
    await showMonth(h, data);
    await unfold(people(h)[0]).querySelectorAll("button")[0].onclick();
    h.visits = h.visits.slice(1);
    const focus = await h.land();
    assert.match(content(focus), /月の実績で選んだ訪問を現在の一覧で確認できません/);
    assert.equal(focus.dayRecord, undefined);
    assert.deepEqual(posts, []);
    assert.deepEqual({...h.hc.dayStaff}, {actor: 1, key: 1});
  });
}

// The facility names its next round by number and day only. Nothing else on that day may stand in for it.
async function checkNextRound() {
  await withLists(async h => {
    const posts = [];
    sandbox.hcPost = async (...args) => {posts.push(args);};
    const morning = [visit(21, {round_id: 2})], wanted = [visit(31, {...other, round_id: 3, start_time: "15:00"})], away = [visit(41, {round_id: 4})];
    const same = {facility_name: "見本ホーム"};
    const day = () => {
      h.visits = [...morning, ...wanted, ...away];
      h.rounds = [round(2, morning, same), round(3, wanted, {...same, start_time: "15:00"}), round(4, away, {...same, facility_id: 9})];
    };
    h.hc.dayStaff = {actor: 1, key: 1};
    const facility = {facility_id: 5, name: "見本ホーム"};
    const press = async () => {
      const line = run("facilityBoardSummary")({items: [], totals: {}}, {round_id: 3, facility_id: 5, round_date: DAY, start_time: "15:00", unit_name: null}, facility);
      const reads = h.reads.length;
      line.querySelector("button").onclick();
      assert.equal(h.reads.length, reads);
      return h.land();
    };
    const missing = focus => {
      assert.match(content(focus), /見本ホームの巡回を現在の一覧で確認できません。.*すべての訪問を表示しています/);
      assert.equal(focus.matches(".round-card"), false);
      assert.equal(h.page().querySelectorAll(".entry-return").length, 0, "no round is marked as the one asked for");
    };
    day();
    const focus = await press();
    assert.ok(focus.matches(".round-card") && /合成 患者31/.test(content(focus)));
    // Cancelled: the same round, shown as cancelled. The morning round is not offered instead.
    h.rounds[1] = {...h.rounds[1], status: "cancelled", visits: wanted.map(row => ({...row, status: "cancelled"}))};
    h.visits = [...morning, ...h.rounds[1].visits, ...away];
    assert.match(content(await press()), /合成 患者31[\s\S]*中止|中止[\s\S]*合成 患者31/);
    // Moved to another day, or no longer in the range.
    day();
    h.rounds[1].round_date = MOVED;
    h.visits = [...morning, ...wanted.map(row => ({...row, visit_date: MOVED})), ...away];
    missing(await press());
    h.rounds.splice(1, 1);
    missing(await press());
    // The number now belongs to another facility of the same name.
    day();
    h.rounds[1].facility_id = 9;
    missing(await press());
    assert.deepEqual(posts, []);
    assert.deepEqual({...h.hc.dayStaff}, {actor: 1, key: 1});
  });
}

// A move inside one chart, as a link of the register makes it, is still the trip that opened the chart.
async function checkChartWayBack() {
  await withLists(async h => {
    const {hc} = h, nav = run("hcNav"), state = run("state"), prior = {...state}, listKind = document.body.dataset.listKind;
    const drawn = Object.fromEntries(["showPatientsScreen", "loadHcPatients", "renderScreenNav", "writeScreenHash"].map(name => [name, sandbox[name]]));
    const heading = document.getElementById("patient-chips");
    const returns = (patient = 11) => {
      run("patientHeading")({patient_id: patient, name: "合成 患者" + patient, status: "active"}, "edit");
      return heading.querySelectorAll("button").filter(node => /戻る$/.test(node.textContent) && !node.hidden);
    };
    const labels = patient => returns(patient).map(node => node.textContent);
    const go = options => nav.setScreen("patients", options);
    const inside = [{patient: 11, tab: "visits", section: {visit: 7, date: DAY}}, {patient: 11, tab: "edit", section: "prescriptions"}];
    const facility = {facility_id: 5, name: "見本ホーム"};
    const starts = {
      "見本ホームのボードへ戻る": () => {hc.mode = "facilities"; run("openFacilityResident")(facility, 11);},
      "見本ホームの申し送り項目へ戻る": () => {hc.mode = "facilities"; run("openFacilityResident")(facility, 11, "", {day: DAY, unit: "6"});},
      "訪問予定に戻る": () => {hc.mode = "visits"; run("openPatient")(11, {back: {screen: "visits", visitId: 7, date: DAY, created: 1007}});},
    };
    try {
      for (const name of Object.keys(drawn)) sandbox[name] = async () => {};
      sandbox.setScreen = (...args) => nav.setScreen(...args);
      Object.assign(hc, {page: null, patient: null, day: DAY});
      for (const [label, start] of Object.entries(starts)) {
        for (const away of [
          () => go({patient: 12}), () => go({directory: true}), () => nav.setScreen("collab"),
          () => {hc.actor = 2;}, () => {hc.scope = "mine"; hc.scopeResolved = {patients: [11], projects: []};}]) {
          Object.assign(hc, {actor: 1, scope: "all", scopeResolved: null});
          start();
          assert.deepEqual(labels(), [label]);
          for (const step of inside) {
            await go(step);
            assert.deepEqual(labels(), [label], `${label}: ${step.section.visit ? "訪問記録" : "処方"}`);
          }
          assert.deepEqual(labels(12), [], "another patient has no way back");
          const [old] = returns();
          await away();
          if (hc.patient !== 11) await go({patient: 11});
          assert.deepEqual(labels(), [], label + "は移動先が変わると消える");
          if (hc.actor !== 1 || hc.scope !== "all") {
            const mode = hc.mode;
            await old.onclick();
            assert.equal(hc.mode, mode, "a button left from before does nothing");
          }
        }
      }
      // Three steps later, the facility still opens on the resident who was chosen.
      Object.assign(hc, {actor: 1, scope: "all", scopeResolved: null});
      starts["見本ホームの申し送り項目へ戻る"]();
      for (const step of inside) await go(step);
      let shown;
      const {showFacilities} = sandbox;
      sandbox.showFacilities = () => {shown = structuredClone(hc.facilityView);};
      try {await returns()[0].onclick();} finally {sandbox.showFacilities = showFacilities;}
      assert.equal(hc.mode, "facilities");
      assert.deepEqual([shown.returning, shown.back.patient_id, {...shown.back.sheet}], [true, 11, {day: DAY, unit: "6"}]);
    } finally {
      Object.assign(sandbox, drawn);
      Object.assign(state, prior);
      if (hc.mode) run("shell").setMode(hc.mode, "");
      if (listKind === undefined) delete document.body.dataset.listKind; else document.body.dataset.listKind = listKind;
      heading.replaceChildren();
    }
  });
}

// A photo or paper found by the search is looked up again in this patient's own list, and never opened by itself.
async function checkFileSearchHit() {
  await withLists(async h => {
    const layout = Element.prototype.getBoundingClientRect;
    Element.prototype.getBoundingClientRect = () => ({top: 0, bottom: 0});
    const {hc} = h, search = document.getElementById("open-search-all"), name = document.getElementById("patient-name"), posts = [];
    const patient = {patient_id: 7, name: "合成 患者7", status: "active", version: 2, conditions: [], keypersons: []};
    const mcs = {project_id: null, kind: null, since: null};
    const file = (id, extra = {}) => ({file_id: id, patient_id: 7, title: "合成の同じ題名", kind: "document", format: "pdf", size: 620,
      added_at: 1, withdrawn_at: null, ...extra});
    let files = [], details = null;
    const answer = () => ({patient: {patient_id: 7, version: 2}, mcs, sheet_revision: "61:" + DAY, team: [], next_visits: [], recent_visits: [],
      professionals: [], files, modules: {}});
    h.answers["hc/sheet"] = ({part}) => part === "overview" ? {patient, mcs, profile_sections: [], sheet_revision: "61:" + DAY} :
      details ? details() : answer();
    h.answers["hc/audio-consent"] = () => ({patient_id: 7, consent: null, history: [], recording_enabled: false, choices: {recipient: {}, recording: {}}});
    h.answers["hc/patient-collab"] = () => ({patient_id: 7, messages: [], tasks: []});
    h.answers["hc/patient-tags"] = () => ({patient_id: 7, tags: [], tag_ids: [], choices: [], limit: 5, revision: "0:"});
    sandbox.hcPost = async (...args) => {posts.push(args);};
    sandbox.setScreen = (screen, options) => {
      assert.equal(screen, "patients");
      hc.mode = "patients";
      return run("showHcPatient")(options.patient, options.tab, options.section, options.onShown, null, options.workTarget);
    };
    const hit = {source: "files", patient_id: 7, file_id: 31};
    const start = (item = hit) => {
      hc.patient = null;
      search.rememberSearch("合成", "all", "relevance", null);
      name.focus();
      return run("searchHitAction")(item)();
    };
    const open = async item => {await start(item); await settle(); return document.activeElement;};
    const text = () => content(h.page());
    const marks = () => h.page().querySelectorAll("div").filter(node => node.classList.contains("register-search-hit")).length;
    const gone = /検索した写真・書類を現在の一覧で確認できませんでした。/;
    try {
      run("installCareSearch()");
      files = [file(32), file(31), file(30)];
      const focus = await open();
      const row = focus.closest(".file-row");
      assert.equal(row?.dataset.fileId, "31");
      assert.match(content(row), /検索した写真・書類[\s\S]*検索結果に戻る/);
      assert.equal(marks(), 1);
      assert.equal(document.querySelectorAll("dialog").length, 0, "the file itself stays closed");
      // Withdrawn since the search. The one with the same title does not stand in for it.
      for (const left of [[file(32)], []]) {
        files = left;
        const note = await open();
        assert.match(text(), gone);
        assert.ok(h.page().querySelector(".care-search-back"));
        assert.equal(marks(), 0);
        assert.equal(note.closest(".file-row"), null);
      }
      // A failed read is not a missing record. The retry looks for the same one.
      files = [file(32), file(31)];
      details = () => {throw new Error("合成の失敗");};
      await open();
      assert.match(text(), /取得できませんでした/);
      assert.doesNotMatch(text(), gone);
      assert.ok(h.page().querySelector(".care-search-back"), "the results stay within reach");
      details = null;
      await h.page().querySelector(".sheet-loading").querySelector(".read-problem").querySelector("button").onclick();
      await settle();
      assert.equal(document.activeElement.closest(".file-row")?.dataset.fileId, "31");
      // The list itself could not be read, inside a sheet that could.
      files = null;
      await open();
      assert.match(text(), /写真・書類の一覧を読み込めませんでした/);
      assert.doesNotMatch(text(), gone);
      files = [file(31)];
      // Late answers: another place of focus, another operator, another chart.
      for (const change of ["focus", "actor", "patient"]) {
        let finish;
        details = () => new Promise(resolve => {finish = resolve;});
        const pending = start();
        await settle();
        const elsewhere = new Element("input");
        document.body.append(elsewhere);
        if (change === "focus") elsewhere.focus();
        else if (change === "actor") hc.actor = 2;
        else hc.patient = 8;
        const before = document.activeElement;
        finish(answer());
        await pending; await settle();
        assert.equal(document.activeElement, before, change);
        assert.equal(marks(), 0, change);
        elsewhere.remove();
        hc.actor = 1;
      }
      // The range was withdrawn: nothing of the patient stays.
      details = () => {throw Object.assign(new Error("合成"), {code: "bad_scope"});};
      await open();
      assert.equal(hc.patient, null);
      assert.doesNotMatch(text(), /合成 患者7|検索した写真/);
      assert.deepEqual(posts, []);
    } finally {
      search.takeSearch?.();
      if (layout) Element.prototype.getBoundingClientRect = layout; else delete Element.prototype.getBoundingClientRect;
    }
  });
}

module.exports = [
  collected("a list opens one visit whatever its staff or status", checkOneVisit),
  collected("a moved or missing visit is explained on its list", checkMovedOrMissing),
  collected("a visit known by its edition is opened on its day", checkVisitEdition),
  collected("only the last link and its own range may leave", checkLastPressAndScope),
  collected("a list opens one round", checkOneRound),
  collected("a round that cannot be shown leaves its reason", checkRoundNotFound),
  collected("the way back to the list", checkWayBack),
  collected("a registered round is opened, not its day", checkRegisteredRound),
  collected("a told round is opened from both contact lists", checkContactRounds),
  whenPharmacy(collected("a told round is opened from the change worklist", checkWorklistRound)),
  collected("one visit is opened from the last seven days", checkBoardVisit),
  collected("one urgent visit is opened after it is registered", checkUrgentVisit),
  collected("month lines name their visit", checkMonthLines),
  collected("month search waits for IME confirmation", checkMonthSearchComposition),
  collected("the way back to the month", checkMonthReturn),
  collected("a past visit of any status is opened from the month", checkMonthPastVisits),
  collected("only the facility's own next round is opened", checkNextRound),
  collected("a chart keeps its way back through its own parts", checkChartWayBack),
  collected("a photo or paper found by the search", checkFileSearchHit),
];
