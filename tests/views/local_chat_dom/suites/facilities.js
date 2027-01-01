"use strict";
// Facility rounds, the facility board and the settings history.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, document, sandbox, realApi, content, button, settle, runTimers, reply} = require("../runtime");
const {direct} = require("../registry");

// ---------- Facility rounds and the facility card (schedule.js roundCard, round_planner.js roundForm and facilities.js facilityCard) ----------
async function checkFacilityRounds() {
  const run = code => vm.runInContext(code, sandbox), tick = async () => {for (let i = 0; i < 30; i++) await Promise.resolve();};
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.staff = [{staff_id:1,name:"合成 薬剤師",active:true}]; hc.meta = {qualifications:{},roles:{},visit_kinds:{"pharmacy.home_visit":"訪問"}}');
  const sent = [];
  sandbox.api = realApi;
  run("hc.navLoaded = false");  // the badge read after a write is checked in checkNavBadges
  const answer = data => async (url, options) => {sent.push({url, body: options?.body ? JSON.parse(options.body) : null}); return typeof data === "function" ? data(url) : data;};
  // The round card shows a child's absence and sends the version it shows; a refusal names the resident.
  sandbox.round = {round_id: 7, version: 3, visits_digest: "a".repeat(64), status: "planned", facility_id: 2, unit_id: 5, round_date: "2026-11-24", staff_id: null, start_time: "10:00",
    facility_name: "見本ホーム", unit_name: "北棟", note: "", visits: [
      {visit_id: 1, patient_id: 11, patient_name: "合成 花子", kind: "pharmacy.home_visit", status: "planned", room_label: "201", absence_kind: "hospital"},
      {visit_id: 2, patient_id: 12, patient_name: "合成 太郎", kind: "pharmacy.home_visit", status: "planned", room_label: "202", absence_kind: null}]};
  const previousAppointment = {...sandbox.round.visits[0], staff_id: 1, staff_name: "合成 旧担当", start_time: "23:30",
    visit_date: sandbox.round.round_date};
  const different = {...sandbox.round, staff_id: 2, visits: [previousAppointment, sandbox.round.visits[1]]};
  const blocked = run("roundCard")(different);
  assert.match(content(blocked), /予定 23:30・担当 合成 旧担当/);
  assert.match(content(blocked), /巡回と予定が異なる/);
  const completion = card => card.querySelectorAll("button").find(node => node.textContent === "巡回を実施済みにする");
  assert.equal(completion(blocked).disabled, true);
  const moved = {...sandbox.round, visits: [{...sandbox.round.visits[0], residency_mismatch: 1, room_label: "転居先501"}]};
  const movedBox = run("roundCard")(moved);
  assert.equal(completion(movedBox).disabled, true);
  assert.match(content(movedBox), /巡回先と当日の入居先が一致しません/);
  assert.doesNotMatch(content(movedBox), /転居先501/);
  assert.doesNotMatch(run("roundDecision")(moved, "round.cancel").controls.map(content).join(" "), /転居先501/);
  const duplicate = run("roundCard")({...sandbox.round, visits: [1, 3].map(id => ({...sandbox.round.visits[0], visit_id: id, duplicate_patient: 1}))});
  assert.equal(completion(duplicate).disabled, true);
  assert.match(content(duplicate), /重複・訪問番号 1[\s\S]*重複・訪問番号 3/);
  assert.ok(!completion(run("roundCard")({...sandbox.round, visits: [{...moved.visits[0], status: "cancelled"}, sandbox.round.visits[1]]})).disabled);
  assert.match(run("roundFailure")({code: "invalid_fields", fields: ["residency_mismatch", "patient:11"]}, new Map([[11, "合成 花子"]])), /入居先.*合成 花子/);
  assert.match(run("roundFailure")({code: "invalid_fields", fields: ["staff_companion", "patient:11"]}, new Map([[11, "合成 花子"]])), /同行.*合成 花子/);
  assert.match(run("roundDecision")(different, "round.update", {staff_id: 2, start_time: "10:00"}).controls.map(content).join(" "),
    /予定 23:30・担当 合成 旧担当/, "show the appointment being realigned");
  const overnight = {...previousAppointment, status: "done", actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1};
  const partlyDone = run("roundCard")({...different, visits: [overnight, sandbox.round.visits[1]]});
  assert.match(content(partlyDone), /実際 23:40〜翌 00:25/);
  assert.ok(!completion(partlyDone).disabled, "a completed member keeps its own earlier appointment");
  const openEnd = run("roundCard")({...different, status: "done", visits: [{...overnight, actual_end_time: null, actual_end_next_day: null}]});
  assert.match(content(openEnd), /実際 23:40〜（終了は未入力）/);
  assert.match(run("visitChecks")({warnings: [], leaves_round: true}, false).map(content).join(" "), /巡回から外れます/);
  assert.match(content(run("visitReviewList")([{...previousAppointment, leaves_round: true}], "復元")), /巡回から外して個別に復元/);
  // Additional residents need a reviewed kind even when the last child moved away.
  const oldApi = sandbox.api, current = run("hc"), oldScope = current.scope, oldResolved = current.scopeResolved;
  current.scope = "all";
  current.meta.visit_kinds["pharmacy.delivery"] = "配薬のみ";
  let candidatesDigest = "b".repeat(64), asked;
  sandbox.api = async (_kind, params) => (asked = {...params}, {facility_id: 2, unit_id: 5, round_date: "2026-11-24", digest: candidatesDigest,
    items: [{patient_id: 33, name: "合成 追加", absence_kind: "hospital"}]});
  try {
    for (const suggested of ["pharmacy.home_visit", null, "unavailable"]) {
      const round = {...sandbox.round, visits: suggested ? sandbox.round.visits : [], suggested_kind: suggested};
      const added = [];
      const area = run("roundAdder")(round, (...args) => added.push(args));
      document.body.append(area);
      area.open = true;
      await area.listeners.toggle();
      const form = area.querySelector("form"), [who, kind] = form.querySelectorAll("select");
      who.selectedIndex = 1; who.value = "33"; who.onchange();
      assert.equal(kind.value, suggested === "pharmacy.home_visit" ? suggested : "");
      assert.equal(form.querySelector("button").disabled, !kind.value);
      if (!kind.value) {
        await form.onsubmit({preventDefault() {}});
        assert.equal(added.length, 0);
      }
      kind.value = "pharmacy.delivery"; kind.onchange();
      area.open = false; await area.listeners.toggle();
      area.open = true; await area.listeners.toggle();
      assert.equal(who.value, "33");
      assert.equal(kind.value, "pharmacy.delivery");
      assert.equal(form.dataset.unsaved, "true");
      assert.equal(form.querySelector("button").disabled, false);
      who.selectedIndex = 1;  // the DOM stub does not synchronise selectedIndex on value assignment
      await form.onsubmit({preventDefault() {}});
      const [[op, values, candidate, digest]] = added;
      assert.equal(op, "round.add");
      assert.equal(values.patient_id, 33);
      assert.equal(values.kind, kind.value);
      assert.equal(digest, "b".repeat(64));
      const review = run("roundDecision")(round, op, values, candidate);
      assert.match(JSON.stringify(review.fields), /合成 追加.*入院中.*訪問種別.*配薬のみ/);
      area.open = false; await area.listeners.toggle();
      candidatesDigest = "c".repeat(64);
      area.open = true; await area.listeners.toggle();
      assert.equal(who.value, "");
      assert.ok(form.querySelector("button").disabled);
      assert.match(content(area), /候補が変わりました/);
      candidatesDigest = "b".repeat(64);
      area.remove();
    }
    // The server lists who lives there on the round's day, and today's residents never narrow that list.
    Object.assign(current, {scope: "unit:5", scopeResolved: {patients: [], projects: []}});
    const added = [], area = run("roundAdder")(sandbox.round, (...args) => added.push(args));
    document.body.append(area);
    area.open = true;
    await area.listeners.toggle();
    assert.equal(asked.scope, "unit:5");
    const form = area.querySelector("form"), [who, kind] = form.querySelectorAll("select");
    who.selectedIndex = 1; who.value = "33"; kind.value = "pharmacy.delivery"; kind.onchange();
    current.scope = "home";
    await form.onsubmit({preventDefault() {}});
    assert.equal(added.length, 0, "a choice listed under another scope is not sent");
    current.scope = "unit:5";
    await form.onsubmit({preventDefault() {}});
    assert.equal(added.length, 1);
    area.remove();
  } finally {
    sandbox.api = oldApi; current.scope = oldScope; current.scopeResolved = oldResolved; delete current.meta.visit_kinds["pharmacy.delivery"];
  }
  const roundBox = run("roundCard(round)");
  assert.match(content(roundBox), /合成 花子[\s\S]*入院中/);
  const buttons = roundBox.querySelectorAll("button").map(node => node.textContent);
  assert.ok(buttons.includes("巡回を実施済みにする") && buttons.includes("巡回を取り消す") && buttons.includes("巡回を保存"));
  const priorReview = sandbox.reviewAction;
  let decision;
  const finish = roundBox.querySelectorAll("button").find(node => node.textContent === "巡回を実施済みにする");
  sandbox.reviewAction = async options => {decision = options; return false;};
  await finish.onclick();
  assert.equal(sent.length, 0);
  assert.match(JSON.stringify(decision.fields), /見本ホーム.*北棟.*2026年11月24日.*2件/);
  assert.match(decision.controls.map(content).join(" "), /不在[\s\S]*合成 花子[\s\S]*患者ID 11[\s\S]*入院中[\s\S]*合成 太郎/);
  sandbox.reviewAction = async () => {run("hc.actor = 2"); return true;};
  await finish.onclick();
  assert.equal(sent.length, 0, "do not submit for a different actor");
  run("hc.actor = 1");
  sandbox.reviewAction = async () => true;
  sandbox.fetch = answer({ok: false, status: 400, json: async () => ({error: "visit_not_qualified", fields: ["patient:12"]})});
  roundBox.querySelectorAll("button").find(node => node.textContent === "巡回を実施済みにする").onclick();
  await tick();
  assert.deepEqual([sent.at(-1).url, sent.at(-1).body.id, sent.at(-1).body.expected_version], ["api/hc/round.complete", 7, 3]);
  assert.equal(sent.at(-1).body.expected_digest, sandbox.round.visits_digest);
  assert.match(content(roundBox), /必要な資格[\s\S]*（合成 太郎）/);
  sandbox.fetch = answer({ok: false, status: 400, json: async () => ({error: "invalid_fields", fields: ["staff_id"]})});
  roundBox.querySelectorAll("button").find(node => node.textContent === "巡回を実施済みにする").onclick();
  await tick();
  assert.match(content(roundBox), /担当を決めてから実施済みに/);
  sandbox.fetch = answer({ok: true, status: 200, json: async () => ({record: {}, warnings: [{code: "staff_unavailable", title: "合成会議", label: "会議"}]})});
  await roundBox.querySelector("form").onsubmit({preventDefault() {}});
  await tick();
  assert.deepEqual([sent.at(-1).url, sent.at(-1).body.expected_version, sent.at(-1).body.values.start_time], ["api/hc/round.update", 3, "10:00"]);
  assert.match(content(roundBox), /保存しました。担当には「合成会議」（会議）があるため/);
  sandbox.fetch = answer({ok: true, status: 200, json: async () => ({record: {}, warnings: [
    {code: "staff_meeting_overlap", label: "担当職員の会議と重なります"},
    {code: "staff_visit_overlap", label: "担当職員の別の訪問と重なります"},
    {code: "staff_unavailable", event_date: "2026-11-25", title: "合成研修", label: "研修"}]})});
  const lateRound = run("roundCard")({...sandbox.round, round_id: 8, start_time: "23:00"});
  await lateRound.querySelector("form").onsubmit({preventDefault() {}});
  await tick();
  assert.equal(sent.at(-1).body.id, 8);
  assert.match(content(lateRound), /担当職員の会議と重なります。担当職員の別の訪問と重なります。担当には.*11\/25\(水\)の「合成研修」/);
  assert.match(run('visitWarning({code:"visit_overlap", visit_date:"2026-11-24", start_time:"23:00", title:"合成", label:"訪問"})'),
    /11\/24\(火\) 23:00の訪問/);
  const twoDays = {start: "2026-11-24", end: "2026-11-25", visits: {
    1: {...previousAppointment, start_time: "23:45"}, 2: {...sandbox.round.visits[1], visit_date: "2026-11-25", start_time: "00:30"}}};
  const overlap = run("checkFinding")({rule: "staff_time_overlap", visits: [1, 2], detail: {}}, twoDays);
  const priorScreen = sandbox.setScreen, opened = [];
  try {
    sandbox.setScreen = (screen, {date}) => opened.push([screen, date]);
    for (const action of overlap.querySelectorAll("button")) action.onclick();
    assert.deepEqual(opened, [["visits", twoDays.start], ["visits", twoDays.end]]);
  } finally {sandbox.setScreen = priorScreen;}
  const limited = run("checkFinding")({rule: "staff_time_overlap", visits: [1], detail: {}, hidden: 1}, twoDays);
  assert.equal(limited.querySelectorAll("button").length, 1);
  assert.doesNotMatch(content(limited), /11\/25|00:30/);
  // A round write shows its warnings on the card only, not a second time as the screen's note.
  assert.equal(run("hc.notice"), null);
  // Every warning the server can return has its own wording; an unknown code adds nothing.
  assert.equal(run('warningText({round_date: "2026-12-07"}, [{code: "patient_has_visit", patient_name: "合成 花子"}, {code: "unknown"}])'),
    `${run('dayLabel("2026-12-07")')}の予定を保存しました。合成 花子には、この日にほかの訪問も登録されています。時間を確かめてください。`);
  assert.equal(run('warningText({}, [{code: "unknown"}])'), null);
  const savedWrites = sent.length;
  await finish.onclick();
  assert.equal(sent.length, savedWrites, "an old version cannot be reused after saving");
  sandbox.fetch = async () => {sent.push({url: "unknown"}); throw new Error("offline");};
  const uncertain = run("roundCard(round)");
  const stop = uncertain.querySelectorAll("button").find(node => node.textContent === "巡回を取り消す");
  await stop.onclick(); await stop.onclick();
  assert.equal(sent.length, savedWrites + 1);
  assert.match(content(uncertain), /結果を確認できませんでした[\s\S]*画面を更新する/);
  sandbox.reviewAction = priorReview;
  // The round form lists the chosen unit's residents on the chosen day and re-reads them when the unit changes.
  sandbox.facility = {facility_id: 2, name: "見本ホーム", active: 1, version: 1, residents: 3, absent: 1, units: [
    {unit_id: 5, name: "北棟", active: 1}, {unit_id: 6, name: "南棟", active: 1}, {unit_id: 9, name: "旧棟", active: 0}],
    contacts: [], residencies: [
      {residency_id: 1, version: 2, patient_id: 11, name: "合成 花子", birth_date: "1940-01-02", unit_id: 5, started_on: "2026-01-01", ended_on: null, room_label: "201", absence_kind: "hospital"},
      {residency_id: 2, version: 1, patient_id: 13, name: "合成 花子", birth_date: "1942-03-04", unit_id: 6, started_on: "2026-01-01", ended_on: null, room_label: "301", absence_kind: null},
      {residency_id: 3, version: 1, patient_id: 12, name: "合成 太郎", birth_date: null, unit_id: 5, started_on: "2026-01-01", ended_on: null, room_label: "202", absence_kind: null}]};
  const residents = {5: [{patient_id: 11, name: "合成 花子", birth_date: "1940-01-02", room_label: "201", absence_kind: "hospital"}, {patient_id: 12, name: "合成 太郎", room_label: "202", absence_kind: null},
                         {patient_id: 14, name: "合成 次郎", room_label: "203", absence_kind: null, patient_status: "ended"}],
                     6: [{patient_id: 13, name: "合成 花子", birth_date: "1942-03-04", room_label: "301", absence_kind: null}]};
  sandbox.fetch = answer(url => {
    const params = new URLSearchParams(url.split("?")[1]), unit = params.get("unit");
    return {ok: true, status: 200, json: async () => ({items: residents[unit], facility_id: 2, facility_name: "見本ホーム",
      unit_id: Number(unit), unit_name: unit === "5" ? "北棟" : "南棟", round_date: params.get("date"), digest: "snapshot-" + unit})};
  });
  const form = run("roundForm(facility)");
  await tick();
  const unitPick = form.querySelector("select");
  assert.deepEqual(unitPick.options.map(node => node.textContent), ["北棟", "南棟"], "an ended unit is not offered");
  const checks = () => form.querySelectorAll("input").filter(node => node.type === "checkbox").map(node => [node.value, node.checked]);
  // A resident whose service has ended starts unticked and says so, as the default round leaves them out.
  assert.deepEqual(checks(), [["11", false], ["12", true], ["14", false]]);
  assert.match(content(form), /合成 花子・201[\s\S]*入院中/);
  assert.match(content(form), /合成 次郎・203\s*利用終了/);
  assert.equal(run('roundNotes({record: {skipped: [{name: "合成 花子", absence_kind: "hospital", patient_status: "active"}, {name: "合成 次郎", absence_kind: null, patient_status: "ended"}]}})'),
    "入院・外泊・休止中の1名は含めていません（合成 花子・入院）。利用が休止・終了の1名は含めていません（合成 次郎・終了）。");
  unitPick.value = "6"; unitPick.listeners.change(); await tick();
  assert.deepEqual(checks(), [["13", true]]);
  sandbox.reviewAction = async options => {decision = options; return false;};
  const beforeCreate = sent.length;
  await form.onsubmit({preventDefault() {}});
  assert.equal(sent.length, beforeCreate);
  assert.match(JSON.stringify(decision.fields), /見本ホーム.*南棟/);
  assert.match(decision.controls.map(content).join(" "), /合成 花子・301[\s\S]*患者ID 13/);
  sandbox.reviewAction = async () => true;
  sandbox.fetch = answer({ok: false, status: 409, json: async () => ({error: "version_conflict"})});
  await form.onsubmit({preventDefault() {}});
  assert.deepEqual([sent.at(-1).url, sent.at(-1).body.expected_candidates, sent.at(-1).body.values.patient_ids],
    ["api/hc/round.create", "snapshot-6", [13]]);
  assert.match(content(form), /確認中に内容が変わりました/);
  sandbox.fetch = answer({ok: false, status: 503, json: async () => ({error: "storage_unavailable"})});
  unitPick.listeners.change(); await tick();
  assert.match(content(form), /入居者を読み込めませんでした/);
  assert.equal(form.querySelectorAll("button").find(node => node.textContent === "巡回内容を確認").disabled, true);
  assert.ok(form.dataset.unsaved, "a failed read keeps the round draft guarded");
  form.isConnected = false;
  run("editingControls(document.body)"); // Simulate the observer after the test unmounts this form.
  // The same person can move units more than once. Future placements are bookings, not more residents.
  const today = run("siteToday()"), tomorrow = run("shiftDay(siteToday(), 1)"), later = run("shiftDay(siteToday(), 2)");
  const present = {...sandbox.facility.residencies[0], started_on: today, ended_on: today};
  const planned = {...present, unit_id: 6, room_label: "303", residency_id: 21, started_on: tomorrow, ended_on: tomorrow};
  const pending = {...planned, room_label: "304", residency_id: 22, started_on: later, ended_on: null};
  const moving = {...sandbox.facility, residents: 1, residencies: [present, planned, pending]};
  {
    let resolveRows, rejectRows;
    const load = () => new Promise((resolve, reject) => {resolveRows = resolve; rejectRows = reject;});
    const panel = sandbox.residentsPanel(moving, load, () => {});
    document.body.append(panel);
    const field = panel.querySelector("input"), add = panel.querySelector("button");
    assert.ok(add.disabled);
    assert.ok(panel.querySelector(".is-loading"));
    field.value = "301"; field.oninput(); field.focus();
    rejectRows(new Error("合成の読込失敗")); await tick();
    assert.ok(add.disabled);
    panel.querySelector(".read-problem").querySelector("button").onclick();
    resolveRows([{patient_id: 810, name: "合成 八"}]); await tick();
    assert.equal(add.disabled, false);
    assert.equal(field.value, "301");
    assert.equal(document.activeElement, field);
    assert.equal(panel.querySelector(".read-problem"), null);
    assert.equal(panel.querySelector(".is-loading"), null);
    panel.remove();
  }
  const people = sandbox.residentsPanel(moving, [], () => {});
  assert.match(content(people), /入居中 1人　入居予定 2件/);
  assert.equal(people.querySelectorAll(".resident-entry").length, 3);
  const search = people.querySelector("input");
  search.value = "304"; search.oninput();
  assert.match(content(people), /表示 1 \/ 3件/);
  assert.match(content(people), /入居中 0人　入居予定 1件/);
  assert.match(content(sandbox.facilityCard(moving, [])), /入居中 1人[\s\S]*今日不在 1人[\s\S]*入居予定 2件/);
  const beforeStayReview = sandbox.reviewAction;
  const nextStay = sandbox.departureForm(moving, pending, () => {});
  nextStay.querySelector('[name="ended_on"]').value = later;
  sandbox.reviewAction = async options => {decision = options; return false;};
  await nextStay.onsubmit({preventDefault() {}});
  assert.match(JSON.stringify(decision.fields), /入居予定の居室.*南棟.*304/);
  assert.doesNotMatch(JSON.stringify(decision.fields), /現在の居室/);
  const closedStay = sandbox.residencyForm(moving, [], present, () => {});
  await closedStay.onsubmit({preventDefault() {}});
  assert.match(JSON.stringify(decision.fields), /最終日/);
  const currentStay = sandbox.departureForm(moving, {...present, ended_on: null}, () => {});
  currentStay.querySelector('[name="ended_on"]').value = today;
  await currentStay.onsubmit({preventDefault() {}});
  assert.match(JSON.stringify(decision.fields), /現在の居室.*北棟.*201/);
  sandbox.reviewAction = beforeStayReview;
  const units = sandbox.unitList(moving, () => {}).querySelectorAll(".resident-entry");
  assert.match(content(units[0]), /入居中 1人/);
  assert.match(content(units[1]), /入居中 0人　入居予定 2件/);

  // The facility card counts absent residents, names who is away today, and tells same-name residents apart.
  sandbox.fetch = answer({ok: true, status: 200, json: async () => ({items: []})});
  const box = run("facilityCard(facility, [])");
  await tick();
  const text = content(box);
  assert.match(text, /入居中 3人[\s\S]*今日不在 1人/);
  assert.match(text, /今日不在　合成 花子（1940\/01\/02）（入院中）/);
  assert.match(text, /合成 花子（1942\/03\/04）/);
  const button = label => box.querySelectorAll("button").find(node => node.textContent === label);
  assert.equal(box.querySelectorAll("form").length, 0, "the directory doesn't render editors for every resident");
  await button("施設情報").onclick();
  assert.match(content(box), /施設の情報を編集/);
  await button("ユニット").onclick();
  assert.ok(button("ユニットを終える"));
  await button("入居者").onclick();
  button("入居の変更").onclick();
  const edit = box.querySelector("form");
  assert.equal(edit.querySelectorAll("button").some(node => node.textContent.includes("退去")), false);
  sandbox.fetch = answer({ok: false, status: 409, json: async () => ({error: "version_conflict"})});
  await edit.onsubmit({preventDefault() {}});
  assert.deepEqual([sent.at(-1).url, sent.at(-1).body.expected_version], ["api/hc/residency.update", 2]);
  button("退去の記録").onclick();
  const leave = box.querySelectorAll("form").find(node => node.querySelector('[name="ended_on"]'));
  const beforeLeave = sent.length;
  await leave.onsubmit({preventDefault() {}});
  assert.equal(sent.length, beforeLeave, "no implicit last day");
  leave.querySelector('[name="ended_on"]').value = "2026-11-24";
  sandbox.reviewAction = async options => {decision = options; return false;};
  await leave.onsubmit({preventDefault() {}});
  assert.equal(sent.length, beforeLeave);
  assert.match(JSON.stringify(decision.fields), /合成 花子.*患者ID 11.*見本ホーム.*201.*2026年11月24日/);
  sandbox.reviewAction = async () => true;
  await leave.onsubmit({preventDefault() {}});
  assert.deepEqual([sent.at(-1).url, sent.at(-1).body.expected_version, sent.at(-1).body.ended_on], ["api/hc/residency.end", 2, "2026-11-24"]);
  sandbox.reviewAction = priorReview;
  sandbox.fetch = () => new Promise(() => {});
}

// ---------- Settings change history (settings.js) ----------
async function checkSettingsHistory() {
  // One stored change must render as a row; the history once threw and left the settings tab loading.
  const card = vm.runInContext(`settingsHistoryCard({items: [{at: 1766000000, actor: "管理 花子", key: "k", label: "通知の時間", before: 1, after: 2, reason: "合成の理由"}], more: false}, {}, () => true)`, sandbox);
  const rows = card.querySelectorAll("tbody")[0].querySelectorAll("tr");
  assert.equal(rows.length, 1);
  assert.match(content(rows[0]), /管理 花子[\s\S]*通知の時間[\s\S]*合成の理由/);
  const denied = vm.runInContext('settingsHistoryCard({admin_required: true, items: [], more: false}, {}, () => true)', sandbox);
  assert.match(content(denied), /設定の変更履歴は管理者のみ確認できます/);
  assert.equal(denied.querySelector("tbody"), null);
  const date = vm.runInContext('settingControl("date", {type:"str",format:"date"}, false)', sandbox);
  let problem = "invalid";
  date.setCustomValidity = text => {problem = text;};
  date.listeners.input();
  assert.equal(problem, "");
  // The kinds of visit are ticked by name, and kept as one value.
  const kinds = vm.runInContext(`(() => {
    const saved = hc.meta, meta = {type: "str", format: "visit_kinds", label: "連絡不要の種類", value: "one"};
    hc.meta = {...saved, visit_kinds: {one: "合成の訪問", "sample.task.cash": "合成の集金", two: "合成の配達"}, manual_destinations: []};
    try {
      const control = settingControl("kinds", meta, false), boxes = [...control.querySelectorAll("input")];
      const first = readSettingControl(control, meta).value;
      if (boxes.length !== 2) throw new Error("an errand never asks for a contact, so it is not offered");
      boxes[1].checked = true;
      return [first, readSettingControl(control, meta).value, formatSettingValue("one,two", meta)];
    } finally {hc.meta = saved;}
  })()`, sandbox);
  assert.equal(kinds.join(" / "), "one / one,two / 合成の訪問・合成の配達");
  const api = sandbox.api;
  try {
    sandbox.api = async () => ({items: [{key: "test", reason: "合成再読"}], more: false});
    const failed = vm.runInContext("settingsHistoryCard({error:true}, {}, () => true)", sandbox);
    await failed.querySelector("button").onclick();
    assert.match(content(failed), /合成再読/);
    assert.equal(document.activeElement, failed.querySelector("h3"));
    const paged = vm.runInContext("settingsHistoryCard({items:[{key:'test'}], more:true}, {}, () => true)", sandbox);
    await paged.querySelector("button").onclick();
    assert.equal(document.activeElement, paged.querySelector("tbody").children[1]);
  } finally {sandbox.api = api;}
  await checkOfficeReloads();
  await checkMapDownloadSettings();
  await checkMapDownloadPolling();
  await checkMapViewport();
  await checkMapCoverageHints();
}

// ---------- Installation settings on the office page, for a signed-in administrator only ----------
async function checkInstallSettings() {
  const run = code => vm.runInContext(code, sandbox), hc = run("hc"), previous = {...hc};
  const existing = new Set(run("changedEditors").keys());
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, opsPost: sandbox.opsPost,
    awaitOpsReceipt: sandbox.awaitOpsReceipt, newRequestKey: sandbox.newRequestKey, matchMedia: sandbox.matchMedia};
  const sticky = {matches: false, addEventListener(type, listener) {this.rotate = listener;}};
  const focus = document.activeElement, reads = [], posts = [], reviews = [], receipts = [];
  const user = {staff_id: 31, name: "合成 管理者"};
  const admin = {enabled: true, mode: "office", view: 1, actor: user.staff_id, user, resident: true,
    officeWide: true, readOnly: false, staffAdmin: true, csrf: "synthetic",
    staff: [{...user, admin: true, active: true, qualifications: []}], meta: {...hc.meta}};
  let version = "a".repeat(64), team = false, answer = false, finish, late, readFailure, hasOperator = false;
  let periodic = false, stamps = false;
  const revision = "b".repeat(64);
  const settings = () => ({version, tenant_label: "合成の種別", restart_notice: "収集と通知が一時停止します。", sections: [
    {id: "collection", title: "投稿の取得", impact: "次の収集から使います。", fields: [
      {key: "self_posts", type: "bool", label: "自分の投稿", value: false, specified: true, help: "自分の投稿も取得します。"}]},
    {id: "team", title: "参加メンバーの取得", impact: "次の収集から使います。", fields: [
      {key: "care_team_metadata", type: "bool", label: "参加メンバーの職種の取得", value: team,
        specified: true, help: "合成の職種を取得します。"}]},
    {id: "notifications", title: "通知", impact: "通知の対象が変わります。", fields: [
      {key: "notify_max_age_h", type: "number", label: "通知対象の期間", value: 2.5,
        min: 0, minExclusive: true, max: 1e9, specified: true, nullable: true}]},
    {id: "urgent", title: "再確認", impact: "再確認の条件が変わります。", fields: [
      {key: "urgency_escalation.mode", label: "再確認通知", type: "choice", value: "off",
        choices: [{value: "off", label: "オフ"}, {value: "shadow", label: "記録だけ"}]},
      {key: "urgency_escalation.room_cooldown_min", type: "number", label: "同じ送り先への間隔", value: null,
        min: 0, minExclusive: true, max: 1e9, nullable: true}]},
    {id: "stamps", title: "送信者", impact: "次の送信から使います。", fields: hasOperator ? [
      {key: "stamps.enabled", type: "bool", label: "送信", value: stamps, specified: true, help: "送信の有無"}] : []},
    {id: "periodic", title: "まとめ配信", impact: "次の定期処理から使います。", fields: [
      {key: "periodic_summary.enabled", type: "bool", label: "まとめ配信", value: periodic, specified: true}]},
    {id: "monitoring", title: "状態監視", impact: "警告の基準が変わります。", fields: [
      {key: "health.tick_interval_s", type: "number", label: "状態監視の基準間隔", value: 600,
        min: 0, minExclusive: true, max: 86400, specified: false}]},
  ]});
  const dictionary = () => ({version, dictionary: {mode: "off", current: false, edition: "20261214", rows: 3, revision,
    terms_url: "https://example.invalid/terms", source_url: "https://example.invalid/source",
    current_edition: "", review_on: "", can_build: true}});
  const open = () => hc.page.querySelector(".settings-install-open");
  const panel = () => hc.page.querySelector(".install-settings");
  const select = async name => {await panel().querySelector(`button[data-section="${name}"]`).onclick(); await settle();};
  const field = name => panel().querySelector(`[name="${name}"]`);
  const edit = (input, value) => {
    if (input.type === "checkbox") input.checked = value;
    else input.value = value;
    for (const type of ["input", "change"]) {
      const event = new StubEvent(type, {bubbles: true});
      input.dispatchEvent(event);
      input["on" + type]?.(event);
    }
  };
  const submit = input => {
    const form = input.closest(".install-section");
    assert.equal(form.tagName, "form");
    const save = [...form.querySelectorAll("button")].find(node => node.type === "submit");
    assert.ok(save && !save.disabled);
    return form.onsubmit({preventDefault() {}});
  };
  try {
    sandbox.api = async (kind, params = {}) => {
      if (kind === "hc/settings") return {settings: {
        key: {label: "合成設定", topic: "事業所情報", type: "int", value: 1, version: 1},
        other: {label: "訪問時間", topic: "訪問予定", type: "int", value: 10, version: 2},
        same: {label: "代表電話", topic: "事業所情報", type: "str", value: "", version: 3},
      }};
      if (kind !== "hc/install-settings") return {items: [], more: false};
      reads.push({...params});
      if (readFailure) {const error = readFailure; readFailure = null; throw error;}
      if (late) return new Promise(resolve => {late = resolve;});
      return params.section === "dictionary" ? dictionary() : settings();
    };
    sandbox.reviewAction = async review => {reviews.push(review); return answer;};
    sandbox.newRequestKey = () => `00000000-0000-4000-8000-${String(posts.length + 1).padStart(12, "0")}`;
    const queue = async (route, body) => {
      posts.push([route, JSON.parse(JSON.stringify(body))]);
      return {outcome: "queued", command_id: body.command_id, payload_hash: "c".repeat(64)};
    };
    sandbox.opsPost = queue;
    sandbox.awaitOpsReceipt = receipt => {
      receipts.push(receipt);
      return new Promise(resolve => {finish = resolve;});
    };
    Object.assign(hc, admin);
    const settingsRead = sandbox.api;
    let returned = 0;
    const entry = {section: "settings", focusSetting: "same", returnTo: {
      label: "報告書作成に戻る", current: () => hc.actor === 31, open: () => {returned++;}
    }};
    sandbox.api = async route => {
      assert.equal(route, "hc/settings");
      throw new Error("合成の読取失敗");
    };
    await run("showOffice")(entry);
    sandbox.api = settingsRead;
    await button(hc.page, "もう一度読み込む").onclick();
    await settle();
    assert.equal(document.activeElement.name, "same");
    await button(hc.page.querySelector(".settings-return"), entry.returnTo.label).onclick();
    assert.equal(returned, 1);
    assert.equal(posts.length, 0);
    const other = document.createElement("button");
    document.body.append(other);
    try {
      for (const retry of [false, true]) {
        if (retry) {
          sandbox.api = async () => {throw new Error("合成の設定取得失敗");};
          await run("showOffice")(entry);
        }
        let release;
        sandbox.api = route => route === "hc/settings" ? new Promise(resolve => {
          release = () => resolve(settingsRead(route));
        }) : settingsRead(route);
        const pending = retry ? button(hc.page, "もう一度読み込む").onclick() : run("showOffice")(entry);
        await settle();
        other.focus();
        release();
        await pending;
        await settle();
        assert.ok(hc.page.querySelector('[name="same"]'));
        assert.equal(document.activeElement === other, true, "読込中に移った焦点を設定欄に戻さない");
        document.body.focus();
      }
    } finally {
      other.remove();
      sandbox.api = settingsRead;
    }
    for (const overrides of [{staffAdmin: false}, {user: null}, {resident: false, user: null}, {officeWide: false},
      {readOnly: true}, {actor: 32}]) {
      Object.assign(hc, admin, overrides);
      await run("showOfficeSettings()");
      assert.equal(open(), null, "a selected operator, viewer or restricted session cannot open installation settings");
      assert.equal(panel(), null);
      const search = hc.page.querySelector(".settings-find");
      const found = hc.page.querySelector(".settings-matches");
      const jump = hc.page.querySelector(".settings-index").querySelector("select");
      assert.doesNotMatch(content(jump), /文書の表し方/);
      search.value = "文書の表し方";
      search.oninput();
      assert.equal(found.querySelector("button"), null, "a hidden card is not a search destination");
      search.value = "訪問予定";
      search.oninput();
      assert.match(content(found), /訪問予定/);
      search.dispatchEvent(new StubEvent("compositionstart"));
      search.value = "電話";
      search.oninput({isComposing: true});
      assert.equal(found.hidden, true);
      search.dispatchEvent(new StubEvent("compositionend"));
      assert.equal(found.hidden, false);
      assert.doesNotMatch(content(found), /訪問予定/);
      assert.match(content(found), /事業所情報　代表電話/);
      assert.match(content(jump), /事業所情報.*訪問予定/s);
      assert.equal([...jump.querySelectorAll("option")].filter(item => item.textContent === "事業所情報").length, 1);
    }
    Object.assign(hc, admin, {resident: false, user: null, meta: {...admin.meta, write_level: "read_only"}});
    await run("showOfficeSettings()");
    assert.equal(hc.page.querySelector(".settings-form").querySelector("input").disabled, true);
    assert.match(content(hc.page), /閲覧専用/);
    Object.assign(hc, admin);
    sandbox.matchMedia = query => query.includes("min-height: 531px") ? sticky : saved.matchMedia?.(query);
    await run("showOfficeSettings()");
    assert.equal(open().tagName, "button");
    assert.deepEqual(reads, [], "no settings are fetched before the administrator opens them");
    const office = hc.page.querySelector(".settings-form").querySelector("input");
    edit(office, "2");
    const officeBar = office.closest(".settings-input").nextElementSibling;
    assert.equal(officeBar, office.closest("form").querySelector(".settings-actions"));
    await open().onclick(); await settle();
    assert.deepEqual(reads, [{}]);
    assert.ok(content(panel().querySelector(".install-identity")).includes("テナント種別　合成の種別"));
    assert.equal(panel().querySelector(".install-identity").querySelector("select"), null);
    const adminSearch = hc.page.querySelectorAll(".settings-find").find(
      input => input.getAttribute("aria-label") === "導入・運用の設定を検索");
    const matches = panel().querySelector(".settings-matches");
    adminSearch.focus();
    adminSearch.value = "基準間隔";
    adminSearch.oninput();
    assert.match(content(matches), /状態監視・バックアップ　状態監視の基準間隔/);
    assert.equal(matches.querySelector("button").scrollOptions.block, "nearest");
    assert.equal(document.activeElement, adminSearch);
    await matches.querySelector("button").onclick();
    const tick = field("health.tick_interval_s");
    assert.equal(document.activeElement, tick);
    assert.equal(adminSearch.value, "");
    const tickBox = tick.closest(".settings-input"), tickBar = tick.closest("form").querySelector(".settings-actions");
    assert.notEqual(tickBox.nextElementSibling, tickBar, "focus alone must not move a button under the pointer");
    edit(tick, "30");
    assert.equal(tickBox.nextElementSibling, tickBar);
    sticky.matches = true;
    sticky.rotate();
    assert.equal(tickBar.parentNode, tick.closest(".record-actions"));
    assert.equal(officeBar.parentNode, office.closest(".record-actions"));
    sticky.matches = false;
    sticky.rotate();
    assert.equal(tickBox.nextElementSibling, tickBar);
    assert.equal(office.closest(".settings-input").nextElementSibling, officeBar);
    assert.equal(tick.value, "30");
    assert.equal(document.activeElement, tick);
    for (const invalid of ["", "0", "86401", "Infinity", "-2"]) {
      edit(tick, invalid);
      await submit(tick);
      assert.equal(reviews.length, 0);
    }
    edit(tick, "6.5");
    await submit(tick);
    assert.ok(reviews.pop().fields.some(([, diff]) => diff === "600 → 6.5"));
    edit(tick, "600");
    assert.equal(tickBar.parentNode, tick.closest(".record-actions"));
    assert.deepEqual(tick.closest("form").querySelectorAll(".settings-actions"), [tickBar]);
    await select("notifications");
    const age = field("notify_max_age_h");
    edit(age, "");
    await submit(age);
    assert.ok(reviews.pop().fields.some(([, diff]) => diff === "2.5 → 制限なし"));
    edit(age, "2.5");
    await select("urgent");
    const mode = field("urgency_escalation.mode");
    const interval = field("urgency_escalation.room_cooldown_min");
    assert.equal(interval.value, "");
    edit(mode, "shadow");
    await submit(mode);
    assert.equal(document.activeElement, interval);
    assert.equal(reviews.length, 0);
    edit(interval, "0.5");
    await submit(mode);
    assert.ok(reviews.pop().fields.some(([, diff]) => diff === "未設定 → 0.5"));
    edit(mode, "off");
    edit(interval, "");
    assert.deepEqual(posts, []);
    await select("team");
    const teamBox = () => field("care_team_metadata");
    assert.equal(teamBox().type, "checkbox");
    assert.equal(teamBox().checked, false);
    edit(teamBox(), true);
    assert.match(open().textContent, /未保存/);
    edit(teamBox(), false);
    assert.doesNotMatch(open().textContent, /未保存/, "reversing the only change clears the top-level marker");
    edit(teamBox(), true);
    assert.deepEqual(reads, [{}], "ordinary sections never fetch the dictionary");
    await select("dictionary");
    assert.deepEqual(reads, [{}, {section: "dictionary"}]);
    assert.equal(field("mode").tagName, "select");
    assert.equal(field("terms_confirmed").type, "checkbox");
    assert.equal(field("policy_confirmed").type, "checkbox");
    assert.ok(!field("terms_confirmed").checked && !field("policy_confirmed").checked, "both confirmations start unchecked");
    await select("team");
    assert.equal(teamBox().checked, true, "changing sections preserves the unsaved selection");
    assert.ok(hc.page.contains(office) && office.value === "2", "the office editor keeps its separate unsaved input");
    await submit(teamBox()); await settle();
    assert.equal(reviews[0].reason.limit, 200);
    assert.match(reviews[0].description, /収集と通知が一時停止/);
    assert.match(reviews[0].reason.label, /必須/);
    assert.ok(reviews[0].fields.some(([label, diff]) => label === "参加メンバーの職種の取得" && diff === "オフ → オン"));
    assert.deepEqual(posts, [], "cancelling review never approves the change");
    answer = "   ";
    await submit(teamBox());
    assert.deepEqual(posts, [], "spaces are not a reason");
    answer = "  合成の変更理由  ";
    const sending = submit(teamBox());
    await settle();
    assert.deepEqual(posts, [["api/hc/install-settings", {section: "team", changes: {care_team_metadata: true},
      version, command_id: "00000000-0000-4000-8000-000000000001", reason: "合成の変更理由", confirm_human: true}]]);
    assert.equal(receipts.length, 1);
    assert.equal(receipts[0].command_id, posts[0][1].command_id);
    assert.equal(receipts[0].payload_hash, "c".repeat(64));
    assert.deepEqual(reads, [{}, {section: "dictionary"}], "queue admission is not a saved setting");
    team = true; version = "d".repeat(64);
    readFailure = Object.assign(new Error("synthetic unavailable"), {status: 503});
    finish({outcome: "applied", last: "applied"});
    await sending; await settle();
    assert.deepEqual(reads, [{}, {section: "dictionary"}, {}], "read the new settings after the receipt");
    assert.match(content(panel()), /保存後の設定を取得できません/);
    const held = teamBox().closest(".install-section");
    assert.ok(run("changedEditors").has(held) && held.dataset.unsaved && held.querySelector("fieldset").disabled);
    const again = teamBox().closest(".install-section").onsubmit({preventDefault() {}});
    await settle();
    assert.equal(posts.length, 1, "a failed refresh after approval must not repeat the approved change");
    await again;
    team = false; // The inbox has a receipt but the write to the file is still outstanding.
    await button(panel(), "もう一度読み込む").onclick(); await settle();
    assert.match(content(held), /現在の設定と一致しません/);
    assert.ok(run("changedEditors").has(held) && held.dataset.unsaved && held.querySelector("fieldset").disabled);
    assert.equal(teamBox().checked, true);
    assert.match(open().textContent, /未保存/);
    await button(held, "入力を元に戻す").onclick();
    await held.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 1, "an applied receipt with the old value must not permit a duplicate write");
    team = true;
    const verifySaved = button(held, "保存状態を確認");
    verifySaved.focus();
    await verifySaved.onclick(); await settle();
    assert.match(content(document.activeElement), /今回の変更は保存しました/);
    assert.equal(document.activeElement.getAttribute("role"), "status");
    assert.equal(run("changedEditors").has(held), false);
    assert.deepEqual(reads.at(-1), {});
    assert.match(content(panel()), /今回の変更は保存しました/);
    await select("team");
    assert.equal(teamBox().checked, true);
    await select("dictionary");
    edit(field("mode"), "on");
    const reviewed = reviews.length;
    await submit(field("mode"));
    assert.equal(document.activeElement, field("terms_confirmed"));
    edit(field("terms_confirmed"), true);
    await submit(field("mode"));
    assert.equal(document.activeElement, field("policy_confirmed"));
    assert.equal(reviews.length, reviewed, "the dictionary requires both confirmations before review");
    edit(field("policy_confirmed"), true);
    const converting = submit(field("mode"));
    await settle();
    assert.deepEqual(posts[1], ["api/hc/install-settings", {section: "dictionary",
      changes: {mode: "on", revision, terms_confirmed: true, policy_confirmed: true},
      version, command_id: "00000000-0000-4000-8000-000000000002", reason: "合成の変更理由", confirm_human: true}]);
    assert.equal(receipts[1].command_id, posts[1][1].command_id);
    finish({outcome: "rejected", error: "settings_changed", last: "rejected"});
    await converting; await settle();
    assert.equal(posts.length, 2, "a conflicting dictionary review cannot be resubmitted automatically");
    const conflict = field("mode").closest(".install-section");
    assert.ok(button(conflict, "変更を確認").disabled);
    answer = false;
    await button(conflict, "最新の設定を確認").onclick();
    assert.match(reviews.at(-1).accept, /破棄/);
    assert.equal(field("mode").value, "on", "declining to discard retains the original edit");
    answer = true;
    await button(conflict, "最新の設定を確認").onclick(); await settle();
    assert.equal(field("mode").value, "off");
    assert.ok(hc.page.contains(office) && office.value === "2", "discarding one edit does not discard daily settings");

    await select("collection");
    const draft = field("self_posts");
    edit(draft, true);
    await select("stamps");
    const roster = hc.page.querySelector(".stamp-operators");
    const beforeOperator = reads.length;
    assert.equal(field("stamps.enabled"), null);
    button(panel(), "スタンプ送信者の設定を開く").onclick();
    version = "8".repeat(64);
    hasOperator = true;
    roster.onOperatorChange();
    assert.equal(reads.length, beforeOperator, "do not fetch settings in the background");
    await open().onclick(); await settle();
    assert.equal(field("stamps.enabled").checked, false);
    assert.equal(reads.length, beforeOperator + 1);
    assert.equal(field("self_posts"), draft);
    assert.equal(draft.checked, true);
    hasOperator = false;
    version = "9".repeat(64);
    await roster.onOperatorChange(); await settle();
    assert.equal(field("stamps.enabled"), null, "last removal hides the obsolete switch");
    assert.equal(field("self_posts").checked, true);
    // Publication may not have finished when the first operator list was
    // read. Returning from the daily tab must recheck as long as it is pending.
    const stampWork = run("stampOperatorChanges");
    stampWork.set(hc.user, {staff_id: 2, allowed: true, applied: true});
    try {
      button(panel(), "スタンプ送信者の設定を開く").onclick();
      hasOperator = true;
      version = "6".repeat(64);
      await open().onclick(); await settle();
      assert.equal(field("stamps.enabled").checked, false);
      assert.equal(field("self_posts"), draft);
      button(panel(), "スタンプ送信者の設定を開く").onclick();
      hasOperator = false;
      version = "7".repeat(64);
      await open().onclick(); await settle();
      assert.equal(field("stamps.enabled"), null);
      assert.equal(field("self_posts").checked, true);
    } finally {stampWork.delete(hc.user);}
    // #1968 設定を編集中に別の区画の監視を再読する。権限を失った後の応答は採用しない。
    const beforeMonitor = [reads.length, posts.length, receipts.length];
    const permissions = {localAI: hc.localAI, tenantAdmin: hc.tenantAdmin};
    Object.assign(hc, {localAI: true, tenantAdmin: true});
    const monitor = run("modelProgressPanel")(() => true);
    const paths = [];
    let resumeMonitor;
    sandbox.api = async (path, ...args) => {
      if (path !== "ops/model.progress") return settingsRead(path, ...args);
      paths.push(path);
      if (paths.length === 1) throw new Error("合成の回線断");
      return new Promise(resolve => {resumeMonitor = resolve;});
    };
    await monitor.load();
    assert.match(content(monitor.box), /処理状況を取得できません/);
    await select("collection");
    assert.equal(field("self_posts"), draft);
    assert.equal(draft.checked, true);
    const failed = content(monitor.box);
    const retryMonitor = button(monitor.box, "進捗を更新").onclick();
    assert.deepEqual(paths, ["ops/model.progress", "ops/model.progress"]);
    assert.deepEqual([reads.length, posts.length, receipts.length], beforeMonitor);
    edit(draft, false);

    // Revocation while reviewing must clear the old editor without contacting the write endpoint.
    await select("team");
    edit(teamBox(), false);
    sandbox.reviewAction = async () => {hc.staffAdmin = false; hc.tenantAdmin = false; return "合成の変更理由";};
    await submit(teamBox());
    resumeMonitor({patients: {total: 0}, work: null});
    await retryMonitor;
    await monitor.load();
    assert.equal(content(monitor.box), failed);
    assert.equal(paths.length, 2);
    assert.equal(field("self_posts"), null);
    assert.deepEqual([posts.length, receipts.length], beforeMonitor.slice(1));
    Object.assign(hc, permissions);
    sandbox.api = settingsRead;
    assert.equal(posts.length, 2);
    assert.equal(teamBox(), null);
    hc.staffAdmin = true;
    sandbox.reviewAction = async review => {reviews.push(review); return answer;};
    await run("showOfficeSettings()");
    readFailure = Object.assign(new Error("synthetic forbidden"), {status: 403});
    await open().onclick(); await settle();
    assert.equal(panel().querySelector(".install-section"), null);
    assert.match(content(panel()), /管理者の権限/);
    const deniedAt = reads.length;
    await button(hc.page, "業務設定").onclick();
    assert.ok(panel().hidden);
    await open().onclick(); await settle();
    assert.equal(panel().hidden, false);
    assert.match(content(panel()), /管理者の権限/);
    assert.equal(reads.length, deniedAt, "switching back after denial keeps the notice without a retry");
    await run("showOfficeSettings()");
    await open().onclick(); await select("team");
    edit(teamBox(), false);
    answer = "合成の変更理由";
    sandbox.opsPost = async () => {throw new Error("forbidden");};
    await submit(teamBox());
    assert.equal(teamBox(), null, "a server denial removes the settings from the page");
    assert.equal(receipts.length, 2, "a refusal has no receipt to follow");

    await run("showOfficeSettings()");
    await open().onclick(); await select("team");
    edit(teamBox(), false);
    sandbox.opsPost = async (route, body) => {
      posts.push([route, body]);
      throw Object.assign(new Error("connection_lost"), {unknown: true});
    };
    await submit(teamBox());
    await button(panel(), "保存状態を確認").onclick(); await settle();
    assert.equal(teamBox().checked, false, "an inconclusive read-back must keep the submitted values");
    const uncertain = teamBox().closest(".install-section");
    await uncertain.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 3, "do not resubmit a change whose result is still unknown");
    team = false; version = "e".repeat(64);
    const verifyUnknown = button(uncertain, "保存状態を確認");
    verifyUnknown.focus();
    await verifyUnknown.onclick(); await settle();
    assert.match(content(document.activeElement), /依頼した内容と一致/);
    assert.equal(document.activeElement.getAttribute("role"), "status");
    assert.match(content(panel()), /依頼した内容と一致/);
    assert.equal(posts.length, 3);

    // The previous dictionary read may finish after the new settings have already reopened the section.
    await run("showOfficeSettings()");
    await open().onclick(); await select("team");
    sandbox.opsPost = queue;
    edit(teamBox(), true);
    const saving = submit(teamBox());
    await settle();
    late = true;
    const looking = select("dictionary");
    await settle();
    const release = late, older = dictionary(); late = null;
    assert.equal(typeof release, "function");
    older.dictionary.mode = "reference";
    team = true; version = "f".repeat(64);
    finish({outcome: "applied", last: "applied"});
    await settle();
    release(older);
    await Promise.all([saving, looking]); await settle();
    assert.equal(field("mode").value, "off", "a late dictionary response cannot leave the new pane blank or stale");

    // Follow the real receipt reader for a server-side loss of permission, with no timers.
    const api = sandbox.api;
    let lookups = 0;
    sandbox.api = async (kind, ...args) => {
      if (kind !== "ops/receipt") return api(kind, ...args);
      lookups++;
      throw Object.assign(new Error("forbidden"), {status: 403});
    };
    sandbox.awaitOpsReceipt = async (receipt, read) => {
      const result = await read(receipt);
      return result.outcome === "rejected" ? result : read(receipt);
    };
    await select("team");
    edit(teamBox(), false);
    await submit(teamBox());
    assert.equal(lookups, 1, "receipt polling stops on an authorization refusal");
    assert.equal(teamBox(), null);
    assert.match(content(panel()), /管理者の権限/);

    // The saved values come from the settings GET. Availability comes only
    // from a fresh session, including when there is no external destination.
    Object.assign(hc, {login: "synthetic-login", personalViewer: false, summary: false,
      stamps: "sending_disabled", navLoaded: true});
    let sessionReads = 0, unavailable = false;
    sandbox.api = async (kind, ...args) => {
      if (kind !== "session") return api(kind, ...args);
      ++sessionReads;
      if (unavailable) throw Object.assign(new Error("unavailable"), {status: 503});
      return {resident: true, user, login: hc.login, csrf: hc.csrf, device: hc.device, read_only: false,
        personal_viewer: false, staff_admin: true, homecare: true, summary: periodic,
        stamps: stamps ? true : "sending_disabled"};
    };
    hasOperator = true;
    sandbox.awaitOpsReceipt = async () => ({outcome: "applied"});
    await run("showOfficeSettings()");
    await open().onclick(); await settle();
    const summaryButton = () => document.getElementById("hc-modes").querySelectorAll("button")
      .some(item => item.screenKey === "summary");
    for (const value of [true, false]) {
      await select("periodic");
      edit(field("periodic_summary.enabled"), value);
      periodic = value; version = (value ? "1" : "2").repeat(64);
      await submit(field("periodic_summary.enabled")); await settle();
      assert.equal(hc.summary, value);
      assert.equal(summaryButton(), value, "refresh the navigation without leaving the settings screen");
      await select("stamps");
      edit(field("stamps.enabled"), value);
      stamps = value; version = (value ? "3" : "4").repeat(64);
      unavailable = !value;
      await submit(field("stamps.enabled")); await settle();
      if (unavailable) {
        assert.equal(hc.stamps, null, "a failed check cannot keep the old send permission");
        assert.match(content(panel()), /今回の変更は保存しました/);
        const count = posts.length;
        unavailable = false;
        const verify = button(panel(), "利用可否を確認"), notice = verify.parentNode;
        verify.focus();
        await verify.onclick();
        assert.equal(document.activeElement, notice, "announce the result when the retry button is gone");
        assert.equal(posts.length, count, "only retry the session read");
      }
      assert.equal(hc.stamps, value || "sending_disabled");
    }
    assert.equal(sessionReads, 5);
    const permissionList = hc.page.querySelector(".stamp-operators");
    let rosterReads = 0;
    const accessApi = sandbox.api;
    sandbox.api = async (kind, ...args) => {
      if (kind !== "hc/stamp-operators") return accessApi(kind, ...args);
      rosterReads++;
      return {version, enabled: stamps, account_configured: true, operators: [{...user, active: true, allowed: true}]};
    };
    button(panel(), "スタンプ送信者の設定を開く").onclick();
    permissionList.ontoggle(); await settle();
    assert.match(content(permissionList), /送信は停止中/);
    await open().onclick(); await select("stamps");
    edit(field("stamps.enabled"), true);
    stamps = true; version = "5".repeat(64);
    await submit(field("stamps.enabled")); await settle();
    assert.equal(rosterReads, 1, "do not fetch the hidden roster");
    button(panel(), "スタンプ送信者の設定を開く").onclick(); await settle();
    assert.equal(rosterReads, 2, "returning to an already expanded roster refreshes the approval version");
    assert.doesNotMatch(content(permissionList), /送信は停止中/);
    assert.match(content(permissionList), /登録済み/);
    await open().onclick(); await select("stamps");
    sandbox.opsPost = async () => {throw new Error("enqueue_failed");};
    edit(field("stamps.enabled"), false);
    await submit(field("stamps.enabled"));
    const entered = field("stamps.enabled").closest(".install-section");
    assert.equal(entered.querySelector("fieldset").disabled, false);
    assert.match(content(entered), /受け付けられません/);
    assert.equal(field("stamps.enabled").checked, false);
    sandbox.opsPost = queue;
    sandbox.awaitOpsReceipt = (receipt, read) => new Promise(resolve => {
      finish = async () => resolve(await read(receipt));
    });
    let receiptReads = 0;
    sandbox.api = async (kind, ...args) => {
      if (kind !== "ops/receipt") return accessApi(kind, ...args);
      receiptReads++;
      return {receipt: {outcome: "applied"}};
    };
    for (const key of ["stamps.enabled", "periodic_summary.enabled"]) {
      const count = posts.length, prior = sessionReads;
      await run("showOfficeSettings()");
      await open().onclick(); await select(key === "stamps.enabled" ? "stamps" : "periodic");
      edit(field(key), key !== "stamps.enabled");
      const inFlight = submit(field(key));
      await settle();
      run("hcTurn()");
      if (key === "stamps.enabled") stamps = false;
      else periodic = true;
      version = (stamps ? "6" : "7").repeat(64);
      await finish(); await inFlight; await settle();
      assert.equal(sessionReads, prior + 1, "a saved access change belongs to this login after leaving settings");
      assert.equal(posts.length, count + 1);
      assert.equal(hc.stamps, "sending_disabled");
      assert.equal(summaryButton(), periodic);
    }
    assert.equal(receiptReads, 2);
    // If the file is still old at receipt time, leaving must not strand
    // a permission. Neither a previous session read nor a menu change is
    // confirmation. Only the original login follows the pending switch.
    for (const key of ["stamps.enabled", "periodic_summary.enabled"]) {
      stamps = periodic = true;
      hc.stamps = true;
      run("hcNav.syncSummaryAvailability(true)");
      const count = posts.length, prior = sessionReads;
      await run("showOfficeSettings()");
      await open().onclick(); await select(key === "stamps.enabled" ? "stamps" : "periodic");
      edit(field(key), false);
      const writing = submit(field(key));
      await settle();
      run("hcTurn()");
      await finish(); await writing; await settle();
      const permission = () => key === "stamps.enabled" ? hc.stamps : hc.summary;
      assert.equal(permission(), null);
      assert.equal(sessionReads, prior);
      await run("checkResidentSession({fresh:true})");
      assert.equal(permission(), null, "a session seeing the old file must not restore access");
      const owner = hc.user;
      hc.user = {...owner};
      await run("showOfficeSettings()");
      await open().onclick(); await settle();
      assert.equal(sessionReads, prior + 1, "a different login cannot resume the check");
      hc.user = owner;
      if (key === "stamps.enabled") stamps = false;
      else periodic = false;
      version = (stamps ? "8" : "9").repeat(64);
      await run("showOfficeSettings()");
      await open().onclick(); await settle();
      assert.equal(sessionReads, prior + 2);
      assert.equal(posts.length, count + 1);
      assert.equal(permission(), key === "stamps.enabled" ? "sending_disabled" : false);
      assert.equal(summaryButton(), periodic);
      assert.equal(run("pendingInstallAccess()"), undefined);
    }
    assert.equal(receiptReads, 4);
    const delayedReceipt = sandbox.awaitOpsReceipt, originalApi = sandbox.api;
    // A timeout doesn't release the switch. A later read can prove a rejection
    // or an applied write, even after a navigation that retired the editor.
    for (const key of ["stamps.enabled", "periodic_summary.enabled"]) {
      const stamping = key === "stamps.enabled";
      const name = stamping ? "stamps" : "periodic";
      const permission = () => stamping ? hc.stamps : hc.summary;
      for (const outcome of ["applied", "rejected"]) {
        const before = posts.length;
        stamps = periodic = true;
        hc.stamps = true;
        run("hcNav.syncSummaryAvailability(true)");
        let final = false, attempts = 0;
        sandbox.api = async (kind, ...args) => {
          if (kind !== "ops/receipt") return accessApi(kind, ...args);
          assert.equal(args[0].command_id, posts.at(-1)[1].command_id);
          assert.equal(args[0].payload_hash, "c".repeat(64));
          attempts++;
          return {receipt: final ? {outcome, error: "settings_changed"} : {outcome: "unknown"}};
        };
        await run("showOfficeSettings()");
        await open().onclick(); await select(name);
        edit(field(key), false);
        const writing = submit(field(key));
        await settle();
        assert.equal(permission(), null, "suspend while the receipt is outstanding");
        run("hcTurn()");
        await finish(); await writing; await settle();
        assert.equal(permission(), null);
        await run("checkResidentSession({fresh:true})");
        assert.equal(permission(), null);
        await run("showOfficeSettings()");
        await open().onclick(); await select(name);
        const blocked = field(key).closest(".install-section");
        assert.equal(blocked.querySelector("fieldset").disabled, true);
        assert.match(content(panel()), /保存状態を確認/);
        edit(field(key), false);
        await blocked.onsubmit({preventDefault() {}});
        edit(field(key), true);
        assert.equal(posts.length, before + 1, "do not ask to approve the same change again");
        final = true;
        if (outcome === "applied") {
          if (stamping) stamps = false;
          else periodic = false;
          version = (stamping ? "c" : "d").repeat(64);
        }
        await button(panel(), "保存状態を確認").onclick(); await settle();
        assert.equal(attempts, 3, "check only on receipt, return and explicit recheck");
        assert.equal(permission(), outcome === "rejected" ? true : stamping ? "sending_disabled" : false);
        assert.equal(field(key).closest(".install-section").querySelector("fieldset").disabled, false);
        assert.equal(posts.length, before + 1);
        assert.equal(run("pendingInstallAccess()"), undefined);
        if (outcome === "rejected") assert.match(content(panel()), /拒否.*別の変更.*選び直/);
      }
    }
    const enterSettings = async () => {
      await run("showOfficeSettings()");
      await open().onclick(); await settle();
    };
    const disable = async (name, key) => {
      await select(name);
      edit(field(key), false);
      await submit(field(key)); await settle();
    };
    const enableBoth = () => {
      stamps = periodic = hc.stamps = true;
      run("hcNav.syncSummaryAvailability(true)");
    };
    // Two switches can be outstanding. A read started before publication
    // must not slip between resolving the first and looking up the second.
    {
      enableBoth();
      const before = posts.length, checks = sessionReads;
      sandbox.awaitOpsReceipt = async () => ({outcome: "unknown"});
      await enterSettings();
      await disable("stamps", "stamps.enabled");
      await disable("periodic", "periodic_summary.enabled");
      run("hcTurn()");
      const lookups = [];
      let releaseSession, releaseReceipt;
      sandbox.api = async (kind, ...args) => {
        if (kind === "session" && !releaseSession) {
          const old = await accessApi(kind, ...args);
          return new Promise(resolve => {releaseSession = () => resolve(old);});
        }
        if (kind !== "ops/receipt") return accessApi(kind, ...args);
        const key = args[0].command_id;
        lookups.push(key);
        if (key === posts[before][1].command_id) return {receipt: {outcome: "applied"}};
        return new Promise(resolve => {releaseReceipt = resolve;});
      };
      const background = run("checkResidentSession({fresh:true})");
      await settle();
      stamps = false; version = "1".repeat(64);
      const first = enterSettings();
      await settle();
      assert.deepEqual(lookups, posts.slice(before).map(([, body]) => body.command_id));
      const retired = panel(), original = content(retired);
      run("hcTurn()");
      releaseSession(); await background;
      assert.equal(hc.stamps, null, "leaving during the second receipt cannot unmask a pre-publication session");
      assert.equal(hc.summary, null);
      const next = enterSettings();
      await settle();
      assert.equal(lookups.length, 2, "both visits share the in-flight receipt read");
      releaseReceipt({receipt: {outcome: "rejected", error: "settings_notification_not_configured"}});
      await Promise.all([first, next]);
      assert.equal(content(retired), original);
      assert.equal(sessionReads, checks + 2, "one fresh session reconciles the two resolved changes");
      assert.equal(hc.stamps, "sending_disabled");
      assert.equal(hc.summary, true);
      assert.match(content(panel()), /まとめ配信.*拒否.*通知の接続と送り先/);
      await select("periodic");
      assert.equal(field("periodic_summary.enabled").closest("fieldset").disabled, false);
      assert.equal(run("pendingInstallAccess()"), undefined);
      assert.equal(posts.length, before + 2);
    }
    // Only a definite refusal of the POST releases the hold. A refusal
    // while looking up an accepted request says nothing about its outcome.
    {
      enableBoth();
      const before = posts.length, checks = sessionReads;
      sandbox.api = accessApi;
      sandbox.opsPost = async (route, body) => {
        posts.push([route, body]);
        throw Object.assign(new Error("forbidden"), {status: 403});
      };
      await enterSettings();
      await disable("stamps", "stamps.enabled");
      assert.match(content(panel()), /管理者の権限/);
      assert.equal(field("stamps.enabled"), null, "the refused panel stays closed");
      assert.equal(run("pendingInstallAccess()"), undefined);
      assert.equal(sessionReads, checks + 1);
      assert.equal(hc.stamps, true, "the fresh session decides access after a refused POST");
      await enterSettings();
      assert.match(content(panel()), /スタンプ.*拒否.*管理者の権限とログイン/);
      await select("stamps");
      assert.equal(field("stamps.enabled").closest("fieldset").disabled, false);
      sandbox.opsPost = queue;
      sandbox.awaitOpsReceipt = (receipt, read) => read(receipt);
      let response = "forbidden", lookups = 0;
      sandbox.api = async (kind, ...args) => {
        if (kind !== "ops/receipt") return accessApi(kind, ...args);
        lookups++;
        if (response === "forbidden") throw Object.assign(new Error("forbidden"), {status: 403});
        return {receipt: {outcome: response}};
      };
      await disable("stamps", "stamps.enabled");
      assert.match(content(panel()), /管理者の権限/);
      await enterSettings();
      assert.match(content(panel()), /管理者の権限/);
      assert.equal(hc.stamps, null);
      assert.equal(sessionReads, checks + 1);
      response = "unknown";
      await enterSettings();
      await select("stamps");
      assert.equal(field("stamps.enabled").closest("fieldset").disabled, true);
      assert.ok(button(panel(), "保存状態を確認"));
      // Saving another section must leave the outstanding read reachable.
      sandbox.awaitOpsReceipt = async () => ({outcome: "applied"});
      await select("team");
      edit(teamBox(), !team);
      team = !team; version = "2".repeat(64);
      await submit(teamBox()); await settle();
      assert.match(content(panel()), /今回の変更は保存しました/);
      assert.equal(lookups, 3, "an unrelated save does not poll another request");
      await select("stamps");
      const retry = button(panel(), "保存状態を確認");
      assert.ok(retry && !retry.disabled, "the disabled editor still has a working recheck");
      assert.equal(field("stamps.enabled").closest("fieldset").disabled, true);
      response = "applied"; stamps = false; version = "3".repeat(64);
      retry.focus();
      await retry.onclick(); await settle();
      assert.equal(document.activeElement.getAttribute("role"), "status");
      assert.match(content(document.activeElement), /現在の設定を確認/);
      assert.equal(button(panel(), "保存状態を確認"), null);
      assert.equal(field("stamps.enabled").closest("fieldset").disabled, false);
      assert.equal(hc.stamps, "sending_disabled");
      assert.equal(lookups, 4);
      assert.equal(posts.length, before + 3);
    }
    // A restart can rotate the token without changing the signed-in
    // operator. A refused POST cannot have a receipt to look up later.
    for (const [name, key] of [["stamps", "stamps.enabled"], ["periodic", "periodic_summary.enabled"]]) {
      enableBoth();
      const before = posts.length, checks = sessionReads;
      sandbox.api = accessApi;
      sandbox.opsPost = async (route, body) => {
        posts.push([route, body]);
        hc.csrf += "-rotated";
        throw new Error("screen_changed");
      };
      await enterSettings();
      await disable(name, key);
      assert.equal(field(key), null, "the form with the old token was closed");
      assert.match(content(panel()), /有効期限.*設定を開き直して/);
      await enterSettings();
      await select(name);
      assert.match(content(panel()), /拒否/);
      assert.equal(run("pendingInstallAccess()"), undefined);
      assert.equal(field(key).closest("fieldset").disabled, false);
      assert.equal(sessionReads, checks + 1);
      assert.equal(posts.length, before + 1);
      assert.equal(hc.stamps, true);
      assert.equal(hc.summary, true);
    }
    // The POST contract, not the presence of a translated error message,
    // determines whether the old request can still have been accepted.
    for (const error of ["settings_unavailable", "bad_request", "untranslated_refusal", "connection_lost"]) {
      enableBoth();
      const before = posts.length, checks = sessionReads;
      sandbox.opsPost = async (route, body) => {
        posts.push([route, body]);
        hc.csrf += "-rotated";
        throw Object.assign(new Error(error), {unknown: error === "connection_lost"});
      };
      await enterSettings();
      await disable("stamps", "stamps.enabled");
      await enterSettings();
      await select("stamps");
      const unknown = error === "connection_lost";
      assert.equal(field("stamps.enabled").closest("fieldset").disabled, unknown, error);
      if (unknown) {
        assert.equal(hc.stamps, null);
        assert.equal(sessionReads, checks);
        stamps = false;
        await button(panel(), "保存状態を確認").onclick(); await settle();
      } else {
        assert.match(content(panel()), /スタンプ.*拒否/);
        assert.equal(hc.stamps, true);
      }
      assert.equal(run("pendingInstallAccess()"), undefined);
      assert.equal(posts.length, before + 1);
      assert.equal(sessionReads, checks + 1);
    }
    // If the server accepted instead, keep the actual receipt for the
    // same login. An old screen never polls using the new token.
    {
      enableBoth();
      const before = posts.length;
      let lookups = 0;
      sandbox.opsPost = async (route, body) => {
        hc.csrf += "-renewed";
        return queue(route, body);
      };
      sandbox.api = async (kind, ...args) => {
        if (kind !== "ops/receipt") return accessApi(kind, ...args);
        lookups++;
        assert.equal(args[0].command_id, posts[before][1].command_id);
        return {receipt: {outcome: "rejected", error: "settings_invalid"}};
      };
      await enterSettings();
      await disable("periodic", "periodic_summary.enabled");
      assert.equal(lookups, 0);
      assert.equal(hc.summary, null);
      await enterSettings();
      assert.equal(lookups, 1);
      assert.match(content(panel()), /拒否.*組み合わせ/);
      assert.equal(posts.length, before + 1);
      assert.equal(hc.summary, true);
    }
    // Showing a refusal on return must preserve the separate retry for
    // session availability. A retry reads only the session, never the POST.
    for (const [name, key, parallel] of [
      ["stamps", "stamps.enabled", false], ["periodic", "periodic_summary.enabled", false],
      ["stamps", "stamps.enabled", true], ["periodic", "periodic_summary.enabled", true],
    ]) {
      enableBoth();
      const before = posts.length, checks = sessionReads;
      let failSession;
      sandbox.api = async (kind, ...args) => {
        if (kind === "ops/receipt") return {receipt: {outcome: "unknown"}};
        if (kind !== "session" || failSession) return accessApi(kind, ...args);
        return new Promise((resolve, reject) => {
          failSession = () => reject(Object.assign(new Error("unavailable"), {status: 503}));
        });
      };
      if (parallel) {
        sandbox.opsPost = queue;
        sandbox.awaitOpsReceipt = async () => ({outcome: "unknown"});
        await enterSettings();
        if (name === "stamps") await disable("periodic", "periodic_summary.enabled");
        else await disable("stamps", "stamps.enabled");
      }
      sandbox.opsPost = async (route, body) => {
        posts.push([route, body]);
        throw new Error("settings_invalid");
      };
      await enterSettings();
      await select(name);
      edit(field(key), false);
      const writing = submit(field(key));
      await settle();
      await button(hc.page, "業務設定").onclick();
      failSession();
      await writing;
      await open().onclick(); await settle();
      assert.match(content(panel()), /拒否.*組み合わせ/);
      assert.equal(name === "stamps" ? hc.stamps : hc.summary, null);
      assert.ok(button(panel(), "利用可否を確認"));
      await button(hc.page, "業務設定").onclick();
      await open().onclick(); await settle();
      const retry = button(panel(), "利用可否を確認");
      assert.ok(retry, "a hidden failed session is still actionable");
      await retry.onclick(); await settle();
      assert.equal(name === "stamps" ? hc.stamps : hc.summary, true);
      assert.equal(sessionReads, checks + 1);
      assert.equal(button(panel(), "利用可否を確認"), null);
      if (parallel) {
        assert.equal(name === "stamps" ? hc.summary : hc.stamps, null);
        assert.equal(run("installAccessState().results.size"), 0);
        sandbox.api = async (kind, ...args) => kind === "ops/receipt" ?
          {receipt: {outcome: "rejected", error: "settings_invalid"}} : accessApi(kind, ...args);
        await button(panel(), "保存状態を確認").onclick(); await settle();
      }
      assert.equal(hc.stamps, true);
      assert.equal(hc.summary, true);
      assert.equal(posts.length, before + (parallel ? 2 : 1));
      assert.equal(run("installAccessState()"), undefined);
    }
    sandbox.opsPost = queue;
    // A new approval supersedes the refusal for this switch. The result
    // of the write and this login's availability can settle independently.
    for (const [name, key] of [["stamps", "stamps.enabled"], ["periodic", "periodic_summary.enabled"]]) {
      const stamping = name === "stamps", otherKey = stamping ? "periodic_summary.enabled" : "stamps.enabled";
      const permission = () => stamping ? hc.stamps : hc.summary;
      const revisit = async () => {
        await button(hc.page, "業務設定").onclick();
        await open().onclick(); await settle();
      };
      enableBoth();
      const before = posts.length, approvals = reviews.length, checks = sessionReads;
      sandbox.api = accessApi;
      sandbox.awaitOpsReceipt = async () => ({outcome: "rejected", error: "settings_invalid"});
      unavailable = true;
      await enterSettings();
      await disable(name, key);
      assert.match(content(panel()), /拒否.*組み合わせ/);
      assert.ok(button(panel(), "利用可否を確認"));
      assert.equal(permission(), null);
      unavailable = false;
      sandbox.awaitOpsReceipt = async () => ({outcome: "applied"});
      if (stamping) stamps = false;
      else periodic = false;
      version = "5".repeat(64);
      await submit(field(key)); await settle();
      await revisit();
      assert.match(content(panel()), /今回の変更は保存しました/);
      assert.doesNotMatch(content(panel()), /拒否|利用可否を確認/);
      assert.equal(permission(), stamping ? "sending_disabled" : false);
      assert.equal(posts.length, before + 2);
      assert.equal(reviews.length, approvals + 2, "the second write needs its own approval");

      // The other switch still has no result. Returning reloads the settings
      // and must retain the session-only retry for the successful enable.
      const lookups = [];
      let resolved = false;
      sandbox.api = async (kind, ...args) => {
        if (kind !== "ops/receipt") return accessApi(kind, ...args);
        lookups.push(args[0].command_id);
        return {receipt: {outcome: resolved ? "rejected" : "unknown", error: "settings_invalid"}};
      };
      sandbox.awaitOpsReceipt = (receipt, read) => read(receipt);
      await disable(stamping ? "periodic" : "stamps", otherKey);
      const held = field(otherKey), heldRequest = posts.at(-1)[1].command_id;
      sandbox.awaitOpsReceipt = async () => ({outcome: "applied"});
      await select(name);
      edit(field(key), true);
      stamps = periodic = true; version = "6".repeat(64);
      unavailable = true;
      await submit(field(key)); await settle();
      assert.match(content(panel()), /今回の変更は保存しました.*利用可否を確認/s);
      unavailable = false;
      await revisit();
      assert.equal(permission(), null);
      assert.equal(summaryButton(), false);
      const retry = button(panel(), "利用可否を確認");
      assert.ok(retry, "a successful write still needs a way to recover from a session 503");
      assert.equal(sessionReads, checks + 3);
      const settingsReads = reads.length;
      retry.focus();
      await retry.onclick(); await settle();
      assert.equal(document.activeElement.getAttribute("role"), "status");
      assert.equal(sessionReads, checks + 4);
      assert.equal(reads.length, settingsReads, "only the session needs another read");
      assert.deepEqual(lookups, [heldRequest, heldRequest], "poll the outstanding receipt only on submission and return");
      assert.equal(permission(), true);
      assert.equal(stamping ? hc.summary : hc.stamps, null);
      assert.equal(button(panel(), "利用可否を確認"), null);
      assert.equal(field(otherKey), held);
      assert.ok(held.closest("fieldset").disabled && !held.checked);
      assert.deepEqual([...run("pendingInstallAccess()").keys()], [otherKey]);
      resolved = true;
      await select(stamping ? "periodic" : "stamps");
      await button(panel(), "保存状態を確認").onclick(); await settle();
      assert.equal(run("installAccessState()"), undefined);
      assert.equal(posts.length, before + 4);
      assert.equal(reviews.length, approvals + 4);
    }
    // A settings tab round trip can invalidate the view while the receipt
    // is in flight. Only the current view may consume a refusal.
    {
      enableBoth();
      const before = posts.length;
      let releaseReceipt, reads = 0;
      sandbox.awaitOpsReceipt = async () => ({outcome: "unknown"});
      sandbox.api = async (kind, ...args) => {
        if (kind !== "ops/receipt") return accessApi(kind, ...args);
        reads++;
        return new Promise(resolve => {releaseReceipt = resolve;});
      };
      await enterSettings();
      await disable("stamps", "stamps.enabled");
      run("hcTurn()");
      const entering = enterSettings();
      await settle();
      assert.equal(typeof releaseReceipt, "function");
      await button(hc.page, "業務設定").onclick();
      const returning = open().onclick();
      await settle();
      releaseReceipt({receipt: {outcome: "rejected", error: "settings_changed"}});
      await Promise.all([entering, returning]); await settle();
      assert.match(content(panel()), /拒否.*別の変更.*選び直/);
      assert.equal(reads, 1);
      assert.equal(posts.length, before + 1);
      assert.equal(run("pendingInstallAccess()"), undefined);
    }
    // Return to the panel before the original save receives its rejection.
    // An older form still owns the screen until the pending read completes.
    {
      enableBoth();
      const before = posts.length;
      let rejectStamp, applied = false;
      sandbox.api = async (kind, ...args) => kind === "ops/receipt" ?
        {receipt: {outcome: applied ? "applied" : "unknown"}} : accessApi(kind, ...args);
      sandbox.awaitOpsReceipt = async () => ({outcome: "unknown"});
      await enterSettings();
      await disable("periodic", "periodic_summary.enabled");
      sandbox.awaitOpsReceipt = () => new Promise(resolve => {rejectStamp = resolve;});
      const sending = disable("stamps", "stamps.enabled");
      await settle(); await settle();
      assert.equal(typeof rejectStamp, "function");
      await button(hc.page, "業務設定").onclick();
      await open().onclick(); await select("team");
      rejectStamp({outcome: "rejected", error: "settings_changed"});
      await sending; await settle();
      assert.match(content(panel()), /拒否.*別の変更.*選び直/);
      assert.equal(hc.summary, null);
      assert.equal(hc.stamps, true);
      applied = true; periodic = false;
      await button(panel(), "保存状態を確認").onclick(); await settle();
      assert.equal(posts.length, before + 2);
      assert.equal(run("installAccessState()"), undefined);
    }
    // Only outstanding changes need a fresh read on return. It must not
    // hide a field the user has already focused in the meantime.
    for (const outstanding of [false, true]) {
      enableBoth();
      const before = posts.length;
      let releaseSession, applied = false;
      sandbox.awaitOpsReceipt = async () => ({outcome: "unknown"});
      sandbox.api = async (kind, ...args) => {
        if (kind === "ops/receipt") {
          if (args[0].command_id === posts[before][1].command_id) {
            return {receipt: {outcome: "rejected", error: "settings_changed"}};
          }
          return {receipt: {outcome: applied ? "applied" : "unknown"}};
        }
        if (kind === "session" && !releaseSession) {
          return new Promise(resolve => {releaseSession = () => resolve(accessApi(kind, ...args));});
        }
        return accessApi(kind, ...args);
      };
      await enterSettings();
      await disable("stamps", "stamps.enabled");
      await disable("periodic", "periodic_summary.enabled");
      if (!outstanding) {applied = true; periodic = false;}
      run("hcTurn()");
      const checking = enterSettings();
      await settle();
      assert.equal(typeof releaseSession, "function");
      await button(hc.page, "業務設定").onclick();
      const returning = open().onclick();
      await select("team");
      const other = field("care_team_metadata");
      other.focus();
      late = true;
      releaseSession();
      await settle();
      assert.equal(panel().querySelector(".install-layout").hidden, false);
      assert.equal(typeof late === "function", outstanding);
      if (outstanding) late(settings());
      late = null;
      await Promise.all([checking, returning]); await settle();
      assert.ok(/拒否.*別の変更.*選び直/.test(content(panel())), "the next view must keep the first refusal");
      assert.ok(other === document.activeElement && other === field("care_team_metadata"));
      assert.equal(hc.summary, outstanding ? null : false);
      assert.equal(hc.stamps, true);
      if (outstanding) {
        applied = true; periodic = false;
        await button(panel(), "保存状態を確認").onclick(); await settle();
      }
      assert.equal(posts.length, before + 2);
      assert.equal(run("installAccessState()"), undefined);
    }
    // No receipt was returned. Until the values can be verified, keep the
    // same recovery control and leave another field's focus and draft alone.
    for (const [section, key, dirty, moveAway] of [
      ["collection", "self_posts", false], ["collection", "self_posts", true],
      ["dictionary", "mode", false], ["dictionary", "mode", false, true],
      ["urgent", "urgency_escalation.mode", false],
    ]) {
      enableBoth();
      const before = posts.length;
      sandbox.api = accessApi;
      sandbox.opsPost = async (route, body) => {
        posts.push([route, body]);
        throw Object.assign(new Error("connection_lost"), {unknown: true});
      };
      await enterSettings();
      await disable("periodic", "periodic_summary.enabled");
      run("hcTurn()");
      await run("checkResidentSession({fresh:true})");
      assert.equal(hc.summary, null);
      await enterSettings();
      await select("periodic");
      assert.equal(field("periodic_summary.enabled").closest("fieldset").disabled, true);
      const retry = button(panel(), "保存状態を確認");
      retry.focus();
      await retry.onclick();
      assert.equal(button(panel(), "保存状態を確認"), retry);
      assert.equal(document.activeElement, retry);
      await select(section);
      const other = field(key);
      if (dirty) edit(other, true);
      late = true;
      retry.focus();
      const checking = retry.onclick();
      await settle();
      other.focus();
      periodic = false; version = "4".repeat(64);
      const latest = settings();
      if (section === "urgent") latest.sections.find(s => s.id === section).fields[1].value = 42;
      late(latest); late = moveAway ? true : null;
      const away = panel().querySelector('button[data-section="team"]');
      if (moveAway) {
        await settle();
        assert.equal(typeof late, "function");
        away.focus();
        late(dictionary()); late = null;
      }
      await checking; await settle();
      assert.equal(hc.summary, false);
      if (section === "collection") {
        assert.ok(field(key) === other, "another focused control must survive the receipt check");
        assert.equal(other.checked, dirty);
      } else {
        assert.equal(field(key).value, "off");
        if (section === "urgent") assert.equal(Number(field("urgency_escalation.room_cooldown_min").value), 42);
      }
      assert.ok(document.activeElement === (moveAway ? away : field(key)), section + " must retain the reader's focus");
      assert.equal(button(panel(), "保存状態を確認"), null);
      assert.equal(posts.length, before + 1);
      if (dirty) edit(other, false);
      sandbox.opsPost = queue;
    }
    // A detached editor cannot deliver its own rejection. Carry only a
    // known reason to the same login, even if another login visits first.
    for (const error of ["settings_invalid", "synthetic-unlisted-message"]) {
      enableBoth();
      const before = posts.length, login = hc.login;
      let resolveReceipt;
      sandbox.api = accessApi;
      sandbox.awaitOpsReceipt = () => new Promise(resolve => {resolveReceipt = resolve;});
      await enterSettings();
      await select("periodic");
      edit(field("periodic_summary.enabled"), false);
      const writing = submit(field("periodic_summary.enabled"));
      await settle();
      const retired = panel(), original = content(retired);
      run("hcTurn()");
      resolveReceipt({outcome: "rejected", error});
      await writing;
      assert.equal(content(retired), original);
      assert.equal(hc.summary, true);
      assert.deepEqual([...run("installAccessState()").results.values()].map(result => ({...result})),
        [{id: "periodic", refusal: error === "settings_invalid" ? error : "unknown"}], "retain only recognized codes across screens");
      hc.login = "synthetic-other-login";
      await enterSettings();
      assert.doesNotMatch(content(panel()), /拒否|synthetic-unlisted-message/);
      hc.login = login;
      await enterSettings();
      assert.match(content(panel()), error === "settings_invalid" ?
        /まとめ配信.*拒否.*設定の組み合わせ/ : /まとめ配信.*拒否.*配信元のMac/);
      assert.doesNotMatch(content(panel()), /synthetic-unlisted-message|合成の変更理由|入力は残っています/);
      await select("periodic");
      assert.equal(field("periodic_summary.enabled").closest("fieldset").disabled, false);
      assert.equal(posts.length, before + 1);
    }
    sandbox.api = originalApi;
    sandbox.awaitOpsReceipt = async () => ({outcome: "applied"});
    const beforeReturn = posts.length;
    periodic = true;
    await run("showOfficeSettings()");
    await open().onclick(); await select("collection");
    const unsent = field("self_posts");
    edit(unsent, true);
    await select("periodic");
    edit(field("periodic_summary.enabled"), false);
    await submit(field("periodic_summary.enabled")); await settle();
    const previousEditor = field("periodic_summary.enabled").closest(".install-section");
    assert.ok(previousEditor.dataset.unsaved);
    await button(hc.page, "業務設定").onclick();
    periodic = false;
    version = "e".repeat(64);
    await open().onclick(); await settle();
    const replacement = field("periodic_summary.enabled").closest(".install-section");
    assert.notEqual(replacement, previousEditor);
    assert.equal(replacement.querySelector("fieldset").disabled, false);
    assert.equal(replacement.dataset.unsaved, undefined);
    assert.doesNotMatch(content(replacement), /保存状態を確認/);
    assert.equal(field("self_posts"), unsent);
    assert.equal(unsent.checked, true);
    assert.equal(posts.length, beforeReturn + 1);
    edit(unsent, false);
    sandbox.awaitOpsReceipt = delayedReceipt;
    periodic = true;
    await run("showOfficeSettings()");
    await open().onclick(); await select("periodic");
    edit(field("periodic_summary.enabled"), false);
    const oldLogin = submit(field("periodic_summary.enabled"));
    await settle();
    const previousChecks = sessionReads;
    run("hcTurn()");
    hc.user = {...user};
    await finish(); await oldLogin; await settle();
    assert.equal(receiptReads, 4, "a replacement login cannot follow the previous receipt");
    assert.equal(sessionReads, previousChecks);
    hc.user = user;
    sandbox.api = api;
    await run("showOfficeSettings()");
    late = true;
    const pending = open().onclick();
    await settle();
    assert.equal(typeof late, "function");
    hc.user = {staff_id: 32, name: "合成 別の管理者"}; hc.actor = 32;
    late(settings());
    await pending; await settle();
    assert.equal(hc.page.querySelector('button[data-section="team"]'), null, "a late answer belongs to the previous login");
  } finally {
    for (const editor of run("changedEditors").keys()) if (!existing.has(editor)) run("trackEditor")(editor, false);
    Object.assign(sandbox, saved);
    for (const key of Object.keys(hc)) if (!Object.hasOwn(previous, key)) delete hc[key];
    Object.assign(hc, previous);
    document.activeElement = focus;
  }
}

// ---------- The office's closed days and holidays (office_calendar.js, #1178) ----------
async function checkOfficeCalendar() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), savedHome = {...home};
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
  const thisYear = Number(run("siteToday()").slice(0, 4));
  const day = {entry_id: 4, day: `${thisYear}-01-01`, kind: "holiday", name: "元日", version: 3};
  const pages = {[thisYear]: {year: thisYear, entries: [day], revision: 3, confirmed: false, version: 0}};
  const asked = [], posts = [], reviews = [], focused = document.activeElement;
  const plain = value => JSON.parse(JSON.stringify(value));
  try {
    home.actor = 1;
    sandbox.showNotice = () => {};
    sandbox.api = async (path, query) => {
      asked.push([path, query.year]);
      return pages[query.year] || {year: Number(query.year), entries: [], revision: 0, confirmed: false, version: 0};
    };
    sandbox.reviewAction = async review => {reviews.push(review); return true;};
    sandbox.hcPost = async (op, body) => {
      posts.push(plain({op, body}));
      return {record: {entry_id: 9, version: 1, ...body.values, year: body.year, confirmed: body.confirmed}};
    };
    const reader = run("officeCalendarCard")(() => true, false);
    await settle();
    assert.deepEqual(asked, [["hc/office-calendar", String(thisYear)]]);
    assert.match(content(reader), /祝日　元日/);
    assert.match(content(reader), /この年の登録は未確認です/);
    assert.deepEqual(reader.querySelectorAll("button").map(node => node.textContent), ["前年", "翌年"], "a reader only reads");

    const box = run("officeCalendarCard")(() => true, true);
    await settle();
    const heading = box.querySelector("h3");
    assert.ok(button(box.querySelector(".card-head"), "＋ 日を追加"), "the add button stays beside the heading");
    // The browser drops the focus to the page when the pressed button is disabled or removed.
    document.activeElement = document.body;
    button(box, "この年の登録を確認済みにする").onclick(); await settle();
    assert.equal(document.activeElement, heading, "a reader continues at the heading after a write");
    assert.deepEqual(posts.pop(), {op: "office-calendar.confirm-year",
      body: {year: thisYear, confirmed: true, expected_version: 0, expected_revision: 3}});
    assert.match(content(box), /祝日　元日/, "the list is read again after a write");
    button(box, "削除").onclick(); await settle();
    assert.deepEqual(posts.pop(), {op: "office-calendar.remove", body: {day: day.day, expected_version: 3}});
    assert.equal(reviews.length, 2);

    button(box, "＋ 日を追加").onclick();
    const form = box.querySelector("form"), field = name => form.querySelector(`[name="${name}"]`);
    field("day").value = day.day;
    await form.onsubmit({preventDefault() {}});
    assert.equal(posts.length, 0, "a registered day is not sent again");
    assert.match(content(form), /この日は登録済みです/);
    field("day").value = `${thisYear + 1}-01-02`; field("kind").value = "closed"; field("name").value = "年始休み";
    document.activeElement = document.body;
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(document.activeElement, heading);
    assert.deepEqual(posts.pop(), {op: "office-calendar.save", body: {expected_version: 0,
      values: {day: `${thisYear + 1}-01-02`, kind: "closed", name: "年始休み"}}});
    assert.equal(asked.at(-1)[1], String(thisYear + 1), "the saved day's year is shown");
    assert.match(content(box), /土日だけを休みとして数えます。祝日は登録されていません。/);

    for (const [last, stopped, open] of [["9999-12-31", "翌年", "前年"], ["0001-01-01", "前年", "翌年"]]) {
      button(box, "＋ 日を追加").onclick();
      const edge = box.querySelector("form");
      edge.querySelector('[name="day"]').value = last;
      await edge.onsubmit({preventDefault() {}}); await settle();
      assert.equal(asked.at(-1)[1], last.slice(0, 4));
      assert.equal(button(box, stopped).disabled, true, "no step leaves the years the server reads");
      assert.equal(button(box, open).disabled, false);
    }
    button(box, "＋ 日を追加").onclick();
    const back = box.querySelector("form");
    back.querySelector('[name="day"]').value = `${thisYear + 1}-01-03`;
    await back.onsubmit({preventDefault() {}}); await settle();
    assert.equal(button(box, "前年").disabled, false);

    pages[thisYear] = {year: thisYear, entries: [], revision: 5, confirmed: true, version: 1};
    // Safari leaves the focus on the page when a button is clicked.
    document.activeElement = document.body;
    button(box, "前年").onclick(); await settle();
    assert.equal(document.activeElement, document.body, "changing the year does not move the focus");
    assert.match(content(box), /この年の登録は確認済みです。登録した日はありません。/);
    assert.ok(button(box, "確認済みを取り消す"));
    sandbox.api = async () => {throw new Error("合成の失敗");};
    button(box, "翌年").onclick(); await settle();
    assert.match(content(box), /休業日・祝日を読み込めませんでした/);
    assert.doesNotMatch(content(box), /祝日は登録されていません/, "a failed read is not an empty year");
  } finally {
    Object.assign(sandbox, previous);
    document.activeElement = focused;
    Object.assign(home, savedHome);
  }
}

// ---------- Proposed ways of writing documents (document_adaptations.js, #1113) ----------
async function checkDocumentAdaptations() {
  const run = code => vm.runInContext(code, sandbox);
  const home = run("hc"), savedHome = {...home};
  const previous = {api: sandbox.api, hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, showNotice: sandbox.showNotice};
  const open = {proposal_id: 7, version: 2, status: "proposed", patient_count: 3, evidence_count: 4, expires_at: 1790000000,
    scope_label: "合成 職員", document_label: "合成の文書", label: "文末", value_label: "敬体", default_label: "常体"};
  let page = {available: true, collecting: true, applying: false, rules: [],
    items: [open, {...open, proposal_id: 8, status: "approved", applicable: true, conflict: false, rule_version: 0}]};
  const asked = [], posts = [], reviews = [], notices = [], focused = document.activeElement;
  const names = box => box.querySelectorAll("button").map(node => node.textContent);
  try {
    Object.assign(home, {actor: 1, resident: true, officeWide: true});
    sandbox.showNotice = text => {notices.push(text);};
    sandbox.api = async (path, query) => {asked.push([path, query.actor]); return page;};
    sandbox.reviewAction = async review => {reviews.push(review); return "合成の理由";};
    sandbox.hcPost = async (op, body) => {
      posts.push(JSON.parse(JSON.stringify({op, body})));
      return op.endsWith("collect") ? {created: 0} :
        /\.(apply|stop|rollback)$/.test(op) ?
          {record: {rule_id: 30, rule_version: body.expected_version + 1, applied: !op.endsWith("stop")}} :
        {record: {proposal_id: body.id, status: op.endsWith("approve") ? "approved" : "dismissed", version: 3}};
    };
    // The settings screen builds the card, and so starts its first read, before the card joins the page.
    document.activeElement = document.body;
    connectByParent = true;
    const box = run("documentAdaptationsCard")(() => true, true);
    connectByParent = false;
    assert.equal(box.isConnected, false);
    assert.equal(document.activeElement, document.body, "the first read does not take the focus");
    run("el")("div").append(box);
    assert.equal(box.hidden, true, "nothing is shown before the office is known to have a declared way of writing");
    await settle();
    assert.equal(box.hidden, false);
    const heading = box.querySelector("h3");
    // The browser drops the focus to the page when the pressed button is disabled or removed.
    const body = () => box.querySelector(".hc-section-body");
    const press = async name => {document.activeElement = document.body; button(box, name).onclick(); await settle();};
    assert.deepEqual(asked, [["hc/document-adaptations", 1]]);
    assert.match(content(box), /文末: 敬体[\s\S]*標準は常体　患者3人・修正4件/);
    assert.deepEqual(names(box), ["承認する", "見送る", "候補を集める"], "an approved proposal cannot be applied while applying is off");
    await press("承認する");
    assert.equal(document.activeElement, heading, "a reader continues at the heading after a write");
    assert.deepEqual(posts.pop(), {op: "document-adaptation.approve", body: {id: 7, expected_version: 2, reason: "合成の理由"}});
    assert.match(reviews[0].description, /続けて「適用する」を押します/);
    await press("見送る");
    assert.equal(document.activeElement, heading, "a reader continues at the heading after a write");
    assert.deepEqual(posts.pop(), {op: "document-adaptation.dismiss", body: {id: 7, expected_version: 2, reason: "合成の理由"}});
    await press("候補を集める");
    assert.equal(document.activeElement, heading, "a reader continues at the heading after a write");
    assert.deepEqual(posts.pop(), {op: "document-adaptation.collect", body: {}});
    assert.equal(notices.at(-1), "新しい候補はありません。");
    assert.match(content(body()), /新しい候補はありません。/, "the section says it too, not only the top of the page");
    // While the answer is awaited the button keeps the focus and refuses a second press.
    const post = sandbox.hcPost, waiting = [], elsewhere = document.createElement("input");
    sandbox.hcPost = () => new Promise((resolve, reject) => waiting.push({resolve, reject}));
    const start = button(box, "候補を集める");
    document.activeElement = document.body;
    start.onclick(); start.onclick();
    assert.equal(waiting.length, 1);
    assert.ok(!start.disabled && document.activeElement === start, "a natively disabled button would drop the focus");
    waiting[0].resolve({created: 2}); await settle();
    assert.equal(document.activeElement, heading);
    assert.match(content(body()), /候補を2件追加しました。/);
    const again = button(box, "候補を集める");
    again.onclick();
    document.activeElement = elsewhere;
    waiting[1].reject(new Error("合成の失敗")); await settle();
    assert.match(content(body()), /合成の失敗/);
    assert.equal(document.activeElement, elsewhere, "a reader who moved on is left alone");
    assert.equal(again.getAttribute("aria-disabled"), null, "it can be pressed again");
    sandbox.hcPost = post;
    assert.equal(reviews.length, 2, "collecting asks for no confirmation");

    // Applying is a separate operation, and a rule in effect can be stopped or replaced by its earlier value.
    const rule = {rule_id: 20, rule_version: 3, expires_at: 1790000000, state: "applied", scope_label: "合成 職員",
      document_label: "合成の文書", label: "文末", value_label: "敬体", default_label: "常体", earlier_label: "合成の書き方"};
    page = {...page, applying: true, rules: [rule, {...rule, rule_id: 21, state: "conflict", earlier_label: null},
      {...rule, rule_id: 22, state: "stopped", value_label: null, expires_at: null, earlier_label: null},
      {...rule, rule_id: 23, state: "unavailable", label: "今は使えない表し方", value_label: null, default_label: null,
        earlier_label: null}],
      items: [page.items[1], {...page.items[1], proposal_id: 9, applicable: false, conflict: true}]};
    const ruled = run("documentAdaptationsCard")(() => true, true);
    run("el")("div").append(ruled);
    await settle();
    assert.deepEqual(names(ruled), ["停止する", "前の版へ戻す", "停止する", "停止する", "適用する", "候補を集める"]);
    assert.match(content(ruled), /適用中[\s\S]*ほかの範囲と値が違うため[\s\S]*標準（常体）[\s\S]*今は使えない表し方: 今は使えない値[\s\S]*不要なら停止してください[\s\S]*同じ範囲に、違う値の承認があります/);
    button(ruled, "適用する").onclick(); await settle();
    assert.deepEqual(posts.pop(), {op: "document-adaptation.apply", body: {id: 8, expected_version: 0, reason: "合成の理由"}});
    button(ruled, "停止する").onclick(); await settle();
    assert.deepEqual(posts.pop(), {op: "document-adaptation.stop", body: {id: 20, expected_version: 3, reason: "合成の理由"}});
    assert.match(reviews.at(-1).description, /確定した文書は変わりません/);
    button(ruled, "前の版へ戻す").onclick(); await settle();
    assert.deepEqual(posts.pop(), {op: "document-adaptation.rollback", body: {id: 20, expected_version: 3, reason: "合成の理由"}});
    page = {...page, applying: false};
    const paused = run("documentAdaptationsCard")(() => true, true);
    await settle();
    assert.deepEqual(names(paused), ["停止する", "停止する", "停止する", "候補を集める"], "only stopping stays while applying is off");
    assert.match(content(paused), /いまは標準の表し方で作っています/);
    page = {...page, applying: true};

    home.resident = false;
    const reader = run("documentAdaptationsCard")(() => true, true);
    await settle();
    assert.deepEqual(names(reader), [], "a launch without a sign-in only reads");
    home.resident = true;
    page = {available: true, collecting: false, applying: false, rules: [], items: []};
    const off = run("documentAdaptationsCard")(() => true, true);
    await settle();
    assert.match(content(off), /候補はありません[\s\S]*有効にします/);
    assert.deepEqual(names(off), []);
    page = {available: false, collecting: false, applying: false, rules: [], items: []};
    const none = run("documentAdaptationsCard")(() => true, true);
    await settle();
    assert.equal(none.hidden, true);
    sandbox.api = async () => {throw new Error("合成の失敗");};
    const failed = run("documentAdaptationsCard")(() => true, true);
    await settle();
    assert.equal(failed.hidden, false);
    assert.match(content(failed), /読み込めませんでした/);
    assert.doesNotMatch(content(failed), /候補はありません/, "a failed read is not an empty list");
    button(failed, "もう一度読み込む").onclick(); await settle();
    assert.equal(document.activeElement, failed.querySelector("h3"), "a reader on the replaced button continues at the heading");
    const count = asked.length;
    assert.equal(run("documentAdaptationsCard")(() => true, false).hidden, true);
    assert.equal(asked.length, count, "only an administrator asks");
  } finally {
    connectByParent = false;
    Object.assign(sandbox, previous);
    document.activeElement = focused;
    Object.assign(home, savedHome);
  }
}

// ---------- The facility's one sheet (facility_sheet.js, #1184) ----------
async function checkFacilitySheet() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), savedHome = {...home}, savedApi = sandbox.api;
  const focused = document.activeElement;
  const item = values => ({label: "合成の変更点", value: "合成錠A 1錠 → 2錠", started_on: "2026-12-15", caution: "", basis: [], ...values});
  const row = (patient_id, display_name, modules) => ({patient_id, display_name, unit_id: 5, room_label: "201", round_order: 1, modules});
  const page = {day: "2026-12-20", facility: {facility_id: 2, name: "見本ホーム"}, unit_id: null, outside: true,
    modules: [{module: "first", label: "合成職種A"}, {module: "second", label: "合成職種B"}], unavailable: [], items: [
      row(11, "合成 花子（201・ゴウセイ ハナコ）", {first: [item()], second: [item({value: "合成職種Bの項目", started_on: null})]}),
      row(12, "見本 太郎", {first: [item({value: "比べられません。", started_on: null, caution: "確かめてください。"})]})]};
  sandbox.sheetFacility = {facility_id: 2, name: "見本ホーム", units: [{unit_id: 5, name: "北棟", active: 1}, {unit_id: 9, name: "旧棟", active: 0}]};
  sandbox.sheetOpened = [];
  const asked = [];
  let answer = page;
  try {
    home.scope = "all";
    sandbox.api = async (path, query) => {asked.push([path, {...query}]); if (answer instanceof Error) throw answer; return answer;};
    const box = run("facilitySheet(sheetFacility, id => sheetOpened.push(id))");
    await settle();
    assert.deepEqual(asked.pop(), ["hc/facility-sheet", {facility: 2, day: run("siteToday()")}]);
    const text = content(box);
    assert.match(text, /入居者 2人[\s\S]*MCSの表示範囲の外に、表示していない入居者がいます。/);
    assert.match(text, /合成 花子（201・ゴウセイ ハナコ）[\s\S]*北棟　201[\s\S]*合成職種A[\s\S]*合成錠A 1錠 → 2錠[\s\S]*開始日 2026年12月15日[\s\S]*合成職種B[\s\S]*合成職種Bの項目/);
    assert.match(text, /見本 太郎[\s\S]*比べられません。[\s\S]*確かめてください。[\s\S]*合成職種B[\s\S]*項目はありません。/);
    box.querySelectorAll(".resident-name")[1].onclick();
    assert.deepEqual([...sandbox.sheetOpened], [12]);

    const day = box.querySelector('[name="day"]'), unit = box.querySelector('[name="unit"]');
    assert.deepEqual(unit.options.map(option => option.textContent), ["すべてのユニット", "北棟"], "an ended unit is not offered");
    // A module that could not be read is named at the top and beside each resident, never as an absence of items.
    answer = {...page, modules: [page.modules[0]], unavailable: [page.modules[1]]};
    day.value = "2026-12-21"; unit.value = "5"; day.onchange(); await settle();
    assert.deepEqual(asked.pop(), ["hc/facility-sheet", {facility: 2, day: "2026-12-21", unit: "5"}]);
    assert.match(content(box), /合成職種Bの項目を読み込めませんでした。/);
    assert.match(content(box).split("見本 太郎")[1], /合成職種Bの項目は読み込めませんでした。/);
    assert.doesNotMatch(content(box), /項目はありません/);

    answer = new Error("合成の失敗");
    unit.onchange(); await settle();
    assert.match(content(box), /申し送り項目を読み込めませんでした。/);
    assert.doesNotMatch(content(box), /入居者 \d+人/);
    // The retry's button goes with the failure; the focus stays where the residents are now listed.
    const list = box.querySelector(".read-problem").parentNode;
    sandbox.api = async () => {document.activeElement = document.body; return page;};
    await button(list, "もう一度読み込む").onclick();
    assert.match(content(list), /入居者 2人/);
    assert.equal(document.activeElement, list);
    // Back from a chart after the unit shown before has ended.
    sandbox.api = async (path, query) => {asked.push([path, {...query}]); return page;};
    sandbox.sheetLeft = {day: "2026-12-20", unit: "9"};
    const back = run("facilitySheet(sheetFacility, () => {}, sheetLeft)");
    await settle();
    assert.deepEqual(asked.pop(), ["hc/facility-sheet", {facility: 2, day: "2026-12-20"}]);
    assert.notEqual(back.querySelector('[name="unit"]').value, "9", "the choice never goes blank");
    const before = asked.length;
    day.value = ""; day.onchange(); await settle();
    assert.equal(asked.length, before, "no day, no read");
  } finally {
    sandbox.api = savedApi;
    Object.assign(home, savedHome);
    delete sandbox.sheetFacility; delete sandbox.sheetOpened; delete sandbox.sheetLeft;
    document.activeElement = focused;
  }
}

// ---------- The facility's windows above the tabs (facilities.js facilityWindows, #593) ----------
async function checkFacilityWindows() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), savedHome = {...home}, savedApi = sandbox.api;
  const contact = (contact_id, role, time_band, phone) => ({contact_id, role, time_band, phone, name: "", note: ""});
  const place = {facility_id: 2, name: "見本ホーム", active: 1, version: 1, residents: 0, absent: 0, units: [], residencies: []};
  const strip = contacts => {
    sandbox.windowFacility = {...place, contacts};
    return run('facilityCard(windowFacility, [], "info")');
  };
  try {
    home.scope = "all";
    sandbox.api = async () => ({items: []});
    const empty = strip([]);
    assert.match(content(empty.querySelector(".facility-windows")), /窓口の登録がありません/);
    const card = strip([contact(1, "看護の窓口", "日中", "03-0000-0001"), contact(2, "夜間の窓口", "", "内線 2"),
      contact(3, "事務", "平日", "03-0000-0003"), contact(4, "相談員", "", "03-0000-0004")]);
    const box = card.querySelector(".facility-windows"), text = content(box);
    assert.match(text, /看護の窓口　日中[\s\S]*03-0000-0001[\s\S]*夜間の窓口[\s\S]*内線 2[\s\S]*事務　平日/);
    assert.doesNotMatch(text, /相談員|窓口の登録がありません/);
    assert.deepEqual(box.querySelectorAll(".tel").map(node => node.href), ["tel:0300000001", "tel:0300000003"]);
    await button(box, "連絡先を開く（ほか1件）").onclick();
    assert.match(content(card.querySelector(".facility-contacts")), /相談員/);
    assert.equal(button(card, "連絡先").getAttribute("aria-pressed"), "true");
    // A facility no longer used has no 連絡先 tab to lead to.
    sandbox.windowFacility = {...place, active: 0, contacts: []};
    assert.equal(run('facilityCard(windowFacility, [], "info")').querySelector(".facility-windows"), null);
  } finally {
    sandbox.api = savedApi;
    Object.assign(home, savedHome);
    delete sandbox.windowFacility;
    run("hc.facilityView = null");
  }
}

async function checkMapViewport() {
  const home = vm.runInContext("hc", sandbox), savedHome = {...home}, badgeReads = [];
  const saved = {csrfPost: sandbox.csrfPost, api: sandbox.api, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout};
  let timer = null, requests = 0;
  const original = [134.9, 33.9, 135.1, 34.1], other = [134.99, 33.99, 135.01, 34.01];
  const canvas = {isConnected: true};
  const backdrop = vm.runInContext("visitBackdrop", sandbox)(canvas, {generation: 6}, () => {});
  try {
    Object.assign(home, {enabled: true, navLoaded: true, navCounts: {}, scope: "all"});
    sandbox.setTimeout = fn => {timer = fn; return 1;};
    sandbox.clearTimeout = () => {timer = null;};
    sandbox.api = async route => {badgeReads.push(route); return {counts: {}, days: []};};
    sandbox.csrfPost = async (path, body, token) => {
      if (path === "api/hc/route.location.save") return {ok: true, data: {ok: true}};
      assert.equal(path, "api/hc/route.background");
      assert.equal(token, home.csrf);
      assert.equal(body.actor, home.actor);
      assert.equal(body.generation, 6);
      requests++;
      return {ok: true, data: {lines: [[1, [135, 34], [135.01, 34]]], partial: true}};
    };
    assert.match(backdrop.frame(original).hint, /読み込/);
    await timer();
    const ready = backdrop.frame(original);
    assert.match(ready.hint, /一部省略/);
    backdrop.frame(other);
    assert.equal(backdrop.frame(original).hint, ready.hint, "returning to a cached view clears pending status");
    if (timer) await timer();
    assert.equal(requests, 1);
    assert.deepEqual(badgeReads, [], "a background read must not refresh navigation counts");
    await sandbox.hcPost("route.location.save", {}, {quiet: true});
    await vm.runInContext("pendingBadges?.done", sandbox);
    assert.deepEqual(badgeReads, ["followups", "hc/days"], "a successful write still refreshes both counts");
    const previous = sandbox.AbortController;
    try {
      sandbox.AbortController = AbortController;
      let signal, finish;
      sandbox.csrfPost = (path, body, token, options) => new Promise(resolve => {
        signal = options.signal; finish = resolve;
      });
      backdrop.frame(other);
      const pending = timer();
      assert.equal(signal.aborted, false);
      backdrop.clear();
      assert.equal(signal.aborted, true);
      finish({ok: true, data: {lines: [[2, [135, 34], [135.01, 34]]]}});
      await pending;
      assert.equal(backdrop.frame(other).lines.length, 0, "a late response cannot repopulate the cleared map");
      assert.equal(timer, null);
    } finally {
      if (previous === undefined) delete sandbox.AbortController; else sandbox.AbortController = previous;
    }
  } finally {backdrop.clear(); Object.assign(sandbox, saved); Object.assign(home, savedHome);}
}

async function checkMapCoverageHints() {
  const home = vm.runInContext("hc", sandbox), savedHome = {...home};
  const saved = {csrfPost: sandbox.csrfPost, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout};
  const canvas = {isConnected: true};
  const backdrop = vm.runInContext("visitBackdrop", sandbox)(canvas, {generation: 6}, () => {});
  let timer = null;
  try {
    Object.assign(home, {enabled: true, navLoaded: true, navCounts: {}, scope: "all"});
    sandbox.setTimeout = fn => {timer = fn; return 1;};
    sandbox.clearTimeout = () => {timer = null;};
    const cases = [
      [{lines: [], partial: false, coverage: "outside", can_download: false}, /この範囲の背景道路は保存されていません。必要な場合は管理者に相談/],
      [{lines: [], partial: false, coverage: "outside", can_download: true}, /この範囲の背景道路は保存されていません。設定の「訪問地図」/],
      [{lines: [[1, [135, 34], [135.01, 34]]], partial: false, coverage: "partial", can_download: true}, /表示範囲の一部は保存範囲外です。設定の「訪問地図」/],
      [{lines: [], partial: false, coverage: "inside", can_download: true}, /この表示範囲に背景の線はありません/],
    ];
    for (const [index, [data, expected]] of cases.entries()) {
      sandbox.csrfPost = async () => ({ok: true, data});
      const bounds = [134.9 + index * .01, 33.9, 135.1 + index * .01, 34.1];
      assert.match(backdrop.frame(bounds).hint, /読み込/);
      await timer();
      assert.match(backdrop.frame(bounds).hint, expected);
    }
  } finally {backdrop.clear(); Object.assign(sandbox, saved); Object.assign(home, savedHome);}
}

async function checkMapDownloadSettings() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), savedHome = {...home};
  const saved = {api: sandbox.api, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  const posts = [], controls = new Map();
  const page = {revision: "v1", center: [135, 34], history: [], default_radius: 25};
  let accept = false, live = true;
  try {
    Object.assign(home, {actor: 31, view: 1, resident: false});
    for (const [key, value] of [["lat", "34"], ["lon", "135"]]) {
      const control = document.createElement("input");
      control.value = value;
      controls.set("core.office." + key, {control});
    }
    sandbox.api = async (route, params) => {
      assert.equal(route, "hc/map-status");
      assert.equal(params.actor, 31);
      return {...page};
    };
    sandbox.reviewAction = async spec => {
      assert.match(spec.description, /患者情報は送りません/);
      return accept;
    };
    sandbox.hcPost = async (op, body) => {
      posts.push([op, body]);
      const row = {update_id: 1, finished: 1766000000, status: "ready", radius: body.radius,
        available: true, edition: "2026-12-18", bytes: 1234, arcs: 5};
      Object.assign(page, {revision: "v2", history: [row], current: row});
      return {ok: true, update_id: 1};
    };
    const {box} = run("mapDownloadSettings")(() => live, controls);
    await new Promise(setImmediate);
    const radius = box.querySelector(".map-radius"), submit = () => box.querySelector("form").onsubmit({preventDefault() {}});
    const button = box.querySelector(".button-primary");
    assert.equal(button.textContent, "地図をダウンロード");
    assert.equal(radius.value, "25");
    const lat = controls.get("core.office.lat").control;
    lat.value = "33"; lat.listeners.input();
    assert.equal(button.disabled, true);
    lat.value = "34"; lat.listeners.input();
    assert.equal(button.disabled, false);
    let issue = "";
    radius.setCustomValidity = msg => {issue = msg;};
    radius.reportValidity = () => false;
    radius.valueAsNumber = 0; await submit();
    assert.match(issue, /0より大きい/);
    radius.value = "8.75"; radius.valueAsNumber = 8.75; radius.oninput();
    await submit();
    assert.equal(posts.length, 0, "dismissing confirmation must not start an acquisition");
    accept = true;
    await submit();
    assert.equal(JSON.stringify(posts), JSON.stringify([["map.download", {confirmed: true, revision: "v1", radius: 8.75}]]));
    assert.match(content(box.querySelector(".map-history")), /更新完了.*8.75 km.*2026年12月18日/s);
    sandbox.reviewAction = async () => {live = false; return true;};
    await submit();
    assert.equal(posts.length, 1, "approval after changing screens must not submit the previous request");
  } finally {Object.assign(sandbox, saved); Object.assign(home, savedHome);}
}

// The status is read every 1.6 s during a download. Older rows stay open and only the stage is announced.
async function checkMapDownloadPolling() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), savedHome = {...home};
  const saved = {api: sandbox.api, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout};
  const focused = document.activeElement, entry = id => ({update_id: id, status: "ready", started: 1766000000, finished: 1766000100,
    radius: id, edition: "2026-12-18", bytes: 100});
  const page = {revision: "v1", center: [135, 34], default_radius: 25, history: [entry(9), entry(8)], more: true,
    job: {update_id: 10, status: "running", radius: 25, progress: {stage: "downloading", done: 10, size: 100}}};
  const controls = new Map(["lat", "lon"].map(key => ["core.office." + key, {control: document.createElement("input")}]));
  let poll = null, answerOlder = null;
  const asked = [];
  try {
    Object.assign(home, {actor: 31, view: 1, resident: false});
    sandbox.setTimeout = fn => {poll = fn; return 1;};
    sandbox.clearTimeout = () => {};
    sandbox.api = async (_route, params) => {
      if (!params.before) return JSON.parse(JSON.stringify(page));
      asked.push(params.before);
      return new Promise(resolve => {answerOlder = resolve;});
    };
    const {box} = run("mapDownloadSettings")(() => true, controls);
    await settle();
    const rows = box.querySelector(".map-history-rows"), more = button(box, "さらに前の履歴を表示");
    const status = box.querySelector(".map-download-state").querySelector("p");
    const step = async () => {await poll(); await settle();};
    assert.equal(status.textContent, "地域データをダウンロード中。");
    assert.match(content(box), /25 km 10%/);
    const reading = more.onclick();
    page.job.progress.done = 40;
    await step();
    answerOlder({history: [entry(7)], more: true});
    await reading;
    assert.equal(rows.children.length, 3, "a poll that overtakes the older page does not discard it");
    const older = rows.children[2];
    assert.equal(document.activeElement, older);
    page.job.progress.done = 50;
    await step();
    assert.equal(rows.children[2], older);
    assert.equal(status.textContent, "地域データをダウンロード中。", "the share is not announced");
    assert.match(content(box), /25 km 50%/);
    const next = more.onclick();
    assert.deepEqual(asked, [8, 7], "the next page continues after the last row shown");
    page.history = [{...entry(9), status: "restored"}, entry(8)];
    page.job.progress = {stage: "building", done: 0, size: 0};
    await step();
    answerOlder({history: [entry(6)], more: false});
    await next;
    assert.equal(rows.children.length, 2, "a changed first page starts over and refuses the earlier answer");
    assert.equal(more.hidden, false);
    assert.equal(status.textContent, "地図と道路を作成中。");
  } finally {Object.assign(sandbox, saved); Object.assign(home, savedHome); document.activeElement = focused;}
}

async function checkOfficeReloads() {
  const run = code => vm.runInContext(code, sandbox), home = run("hc"), savedHome = {...home};
  const previous = {api: sandbox.api, staffEntry: sandbox.staffEntry, reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  try {
    const staff = [{staff_id: 31, name: "合成の職員", kana: "ゴウセイ", admin: true, active: true, qualifications: []}];
    Object.assign(home, {staff, actor: 31, openStaffId: null, mode: "office", view: 1, resident: false});
    let refresh;
    sandbox.staffEntry = (...args) => {refresh = args[2]; return previous.staffEntry(...args);};
    sandbox.api = async () => ({items: staff});
    run("showStaff()");
    const tools = () => home.page.querySelector(".staff-tools");
    const input = tools().querySelector("input"), status = tools().querySelector("select");
    input.value = "ごうせい"; input.oninput();
    status.value = "admin"; status.onchange();
    await refresh(31);
    assert.equal(tools().querySelector("input").value, "ごうせい");
    assert.equal(tools().querySelector("select").value, "admin");
    const findStaff = () => tools().querySelector("input");
    const visibleStaff = () => home.page.querySelectorAll(".staff-entry").filter(node => !node.hidden);
    findStaff().value = "合成の職員"; findStaff().oninput();
    const savedStaff = {staff_id: 32, name: "別の見本", active: true, admin: false, qualifications: []};
    sandbox.api = async () => ({items: [...staff, savedStaff]});
    await refresh(32);
    assert.equal(findStaff().value, "合成の職員");
    assert.equal(visibleStaff().length, 2, "keep the saved member visible outside the current search");
    assert.match(content(home.page.querySelector(".directory-results")), /条件外/);
    assert.equal(visibleStaff()[1].open, true);
    findStaff().dispatchEvent(new StubEvent("compositionstart"));
    findStaff().value = "変換中"; findStaff().oninput({isComposing: true});
    findStaff().oninput({});
    assert.equal(visibleStaff().length, 2);
    findStaff().dispatchEvent(new StubEvent("compositionend"));
    assert.equal(visibleStaff().length, 0);
    button(home.page, "検索条件をリセット").click();
    assert.equal(visibleStaff().length, 2);
    assert.equal(document.activeElement, findStaff());
    assert.equal(findStaff().value, "");
    assert.equal(tools().querySelector("select").value, "all");
    findStaff().value = "ごうせい"; findStaff().oninput();
    tools().querySelector("select").value = "admin"; tools().querySelector("select").onchange();
    sandbox.api = async () => ({items: null});
    await refresh(31);
    assert.match(content(home.page), /最新の職員一覧を取得できません/);
    sandbox.api = async () => ({items: staff});
    await home.page.querySelector(".read-problem").querySelector("button").onclick();
    assert.equal(tools().querySelector("input").value, "ごうせい");
    let release;
    sandbox.api = async kind => kind === "hc/staff" ? new Promise(resolve => {release = resolve;}) : {items: []};
    const pending = refresh(31);
    home.page.querySelectorAll("button").find(node => node.textContent === "監査ログ").click();
    release({items: staff});
    await pending;
    assert.ok(home.page.querySelector(".audit-log-list"), "a late refresh cannot return to the staff list");

    sandbox.api = async kind => kind === "hc/settings" ?
      {settings:{key:{label:"合成設定", type:"int", value:1, version:1}}} : kind === "hc/inference-purposes" ?
        {purposes: [
          {label: "合成の有効用途", state: "ready",
            evaluation: {cases: 10, error: 0, held: 0.1, dropped: 0, bad_refs: 0},
            decisions: {accepted: 3, edited: 2, rejected: 1}},
          ...["off", "no_report", "expired", "contract_changed", "model_changed"].map(state =>
            ({label: "合成の用途", state})),
        ]} : {items:[], more:false};
    let confirmations = 0;
    sandbox.reviewAction = async () => ++confirmations === 1 ? "合成変更" : false;
    sandbox.hcPost = async () => {throw Object.assign(new Error("合成の更新競合"), {code:"version_conflict"});};
    await run("showOfficeSettings()");
    for (const reason of ["利用できます", "設定が無効", "評価報告がありません", "期限が切れ", "指示文", "モデルが変わり",
      "保存時の欄の累計", "採用 3", "修正して採用 2", "不採用 1"]) {
      assert.ok(content(home.page).includes(reason), reason);
    }
    const form = home.page.querySelector(".settings-form"), field = form.querySelector("input");
    const editSetting = control => control.dispatchEvent(new StubEvent("input", {bubbles: true}));
    field.value = "2"; editSetting(field);
    await form.onsubmit({preventDefault() {}});
    await new Promise(setImmediate);
    await form.querySelector(".record-result").querySelector("button").onclick();
    assert.equal(confirmations, 2, "a conflict reload must confirm the unsaved edit");
    assert.equal(home.page.querySelector(".settings-form"), form);
    assert.equal(field.value, "2");
    run("trackEditor")(form, false);
    const broken = {invalid: true, value: null, version: 3};
    sandbox.api = async kind => kind === "hc/settings" ? {settings: {
      key: {label: "合成設定", type: "int", value: 1, version: 1},
      floor: {...broken, label: "下限", type: "int", default: 500},
      names: {...broken, label: "職員名", type: "bool", default: true},
      level: {...broken, label: "範囲", type: "enum", default: "read_only", enum: ["read_only"]},
      office: {...broken, label: "事業所名", type: "str", default: ""},
      lat: {...broken, label: "緯度", type: "number", nullable: true, default: null},
      restricted: {...broken, label: "制限", type: "str", default: "", resident_required: true},
    }} : {items: [], more: false};
    const known = run("hc.meta").modules, declared = {type: "int", value: 1, version: 1};
    run("hc.meta").modules = [{name: "core", label: "共通"}, {name: "pharmacy", label: "薬局"}, {name: "nursing", label: "合成職種"}];
    const readSettings = sandbox.api;
    sandbox.api = async kind => kind === "hc/settings" ? {settings: Object.fromEntries(["core", "pharmacy", "nursing", "unlisted"]
      .map(module => [`${module}.key`, {...declared, label: "合成設定", module}]))} : {items: [], more: false};
    await run("showOfficeSettings()");
    const headings = content(home.page.querySelector(".settings-form"));
    for (const heading of ["共通設定", "薬局設定", "合成職種設定", "その他の設定"]) assert.ok(headings.includes(heading), heading);
    assert.doesNotMatch(headings, /unlisted|nursing/, "an internal module name is never shown");
    run("hc.meta").modules = known;
    sandbox.api = readSettings;
    let approved;
    sandbox.reviewAction = async review => {approved = review.fields; return false;};
    await run("showOfficeSettings()");
    const repair = home.page.querySelector(".settings-form");
    assert.match(content(repair), /要再設定/);
    const numbers = repair.querySelectorAll("input"), choices = repair.querySelectorAll("select");
    assert.ok(!numbers[1].required);
    assert.equal(choices[0].value, "");
    assert.equal(choices[1].value, "");
    const lat = numbers.find(node => node.name === "lat");
    const hint = lat.getAttribute("aria-describedby");
    assert.ok(hint);
    lat.validity = {badInput: true}; editSetting(lat);
    assert.equal(button(repair, "入力を元に戻す").disabled, false, "partial numbers still protect the edit");
    numbers[0].value = "1.5"; editSetting(numbers[0]);
    await repair.onsubmit({preventDefault() {}}); await new Promise(setImmediate);
    assert.equal(approved, undefined, "invalid entries never reach review");
    const errors = repair.querySelector(".form-problems");
    assert.equal(document.activeElement, errors);
    assert.match(content(errors), /合成設定\s+整数/);
    assert.match(content(errors), /緯度\s+数値/);
    assert.equal(lat.getAttribute("aria-invalid"), "true");
    numbers[0].value = "2"; editSetting(numbers[0]);
    const jump = button(repair, "入力エラー 1か所");
    jump.onclick();
    assert.equal(document.activeElement, lat);
    lat.validity = {badInput: false};
    button(repair, "入力を元に戻す").onclick();
    assert.equal(document.activeElement, numbers[0]);
    assert.ok(errors.hidden && jump.hidden);
    assert.equal(lat.getAttribute("aria-describedby"), hint, "reset restores the setting help");
    assert.equal(lat.getAttribute("aria-invalid"), null);
    numbers[0].value = "2"; editSetting(numbers[0]);
    await repair.onsubmit({preventDefault() {}}); await new Promise(setImmediate);
    assert.equal(approved.length, 1, "saving another field must not silently set defaults");
    choices[0].value = "false"; editSetting(choices[0]);
    await repair.onsubmit({preventDefault() {}}); await new Promise(setImmediate);
    assert.equal(approved[1][1], "無効な設定 → 無効");
    button(repair, "入力を元に戻す").onclick();
    assert.equal(choices[0].value, "");
    const unset = repair.querySelectorAll(".setting-unset");
    assert.equal(unset.length, 2, "only editable invalid settings that allow a blank");
    const clear = box => {box.checked = true; box.oninput(); editSetting(box);};
    clear(unset[1]);
    assert.equal(button(repair, "変更を確認して保存").disabled, false);
    lat.value = "35"; lat.oninput(); editSetting(lat);
    assert.equal(unset[1].checked, false);
    await repair.onsubmit({preventDefault() {}}); await new Promise(setImmediate);
    assert.equal(approved[0][1], "無効な設定 → 35");
    clear(unset[1]);
    assert.equal(lat.value, "");
    button(repair, "入力を元に戻す").onclick();
    assert.ok(unset.every(box => !box.checked));
    assert.equal(button(repair, "変更を確認して保存").disabled, true);
    clear(unset[0]); clear(unset[1]);
    let submitted;
    sandbox.reviewAction = async review => {approved = review.fields; return "合成理由";};
    sandbox.hcPost = async (op, body) => {submitted = {op, body}; throw new Error("合成失敗");};
    await repair.onsubmit({preventDefault() {}}); await new Promise(setImmediate);
    assert.equal(approved[1][1], "無効な設定 → 未設定");
    assert.deepEqual(JSON.parse(JSON.stringify(submitted)), {op: "settings.update", body: {
      reason: "合成理由", changes: [{key: "office", value: "", expected_version: 3}, {key: "lat", value: null, expected_version: 3}],
    }});
    const bar = repair.querySelector(".settings-actions");
    assert.match(content(bar), /合成失敗/);
    let writes = 0;
    sandbox.hcPost = async () => {writes++; throw Object.assign(Error("合成の結果不明"), {code: "outcome_unknown"});};
    await repair.onsubmit({preventDefault() {}});
    await repair.onsubmit({preventDefault() {}});
    assert.equal(writes, 1, "the read-back stays outside the disabled settings controls");
    assert.equal(repair.querySelector(".record-actions").disabled, true);
    assert.doesNotMatch(content(bar), /合成失敗/);
    assert.ok(button(repair.querySelector(".record-result"), "画面を更新する"));
    run("trackEditor")(repair, false);
    let stored = 1;
    sandbox.api = async kind => kind === "hc/settings" ?
      {settings: {key: {label: "合成設定", type: "int", value: stored, version: 1}}} : {items: [], more: false};
    sandbox.hcPost = async (_op, body) => {stored = body.changes[0].value; return {updated: [{key: "key", version: 2}]};};
    await run("showOfficeSettings()");
    const editing = home.page.querySelector(".settings-form"), old = editing.querySelector("input");
    old.value = "3"; editSetting(old);
    document.body.focus();
    await editing.onsubmit({preventDefault() {}});
    const notice = home.page.querySelector(".hc-notice");
    assert.equal(document.activeElement, notice);
    button(notice, "保存した項目へ").click();
    const saved = home.page.querySelector(".settings-form").querySelector("input");
    assert.notEqual(saved, old);
    assert.equal(saved.value, "3");
    assert.equal(document.activeElement, saved);
  } finally {
    Object.assign(sandbox, previous);
    Object.assign(home, savedHome);
  }
}

// ---------- Facility board and the facility directory's waiting counts and next round (facilities.js) ----------
async function checkFacilityBoard() {
  const run = code => vm.runInContext(code, sandbox), tick = async () => {for (let i = 0; i < 30; i++) await Promise.resolve();};
  const days = ["2026-10-28", "2026-10-29", "2026-10-30", "2026-10-31", "2026-11-01", "2026-11-02", "2026-11-03"];
  const cells = state => days.map(date => ({date, state, marks: []}));
  sandbox.boardData = {days, today: "2026-11-03", facility: {facility_id: 2, name: "見本ホーム"}, open_computed: true, outside: 1, not_selected: 0,
    totals: {residents: 4, waiting: 2, waiting_people: 1, uncounted: 2, absent: 1},
    units: [{unit_id: 5, name: "北棟", residents: 2, waiting: 2, waiting_people: 1, uncounted: 0, absent: 0, patient_ids: [11, 12]},
            {unit_id: 6, name: "南棟", residents: 1, waiting: 0, waiting_people: 0, uncounted: 1, absent: 1, patient_ids: [13]},
            {unit_id: null, name: "ユニット未設定", residents: 1, waiting: 0, waiting_people: 0, uncounted: 1, absent: 0, patient_ids: [14]}],
    items: [
      {patient_id: 11, name: "合成 花子", display_name: "合成 花子（201）", room_label: "201", unit_id: 5, state: "ok", project_id: 1, waiting: 2, complete: true, open: {task: 1, urgent: 1}, status: "緊急1・依頼1", next_visit: "2026-11-05", absence_kind: null, days: cells("complete")},
      {patient_id: 12, name: "合成 太郎", display_name: "合成 太郎（202）", room_label: "202", unit_id: 5, state: "ok", project_id: 2, waiting: 0, complete: true, open: {}, status: "", absence_kind: null, days: cells("complete")},
      {patient_id: 13, name: "見本 次郎", display_name: "見本 次郎", room_label: "301", unit_id: 6, state: "ok", project_id: 3, waiting: 0, complete: false, open: {}, status: "", absence_kind: "hospital", days: cells("incomplete")},
      {patient_id: 14, name: "見本 三郎", display_name: "見本 三郎", room_label: "", unit_id: null, state: "unlinked", project_id: null, waiting: null, complete: false, open: null, status: "", absence_kind: null, days: []}]};
  run("hc.facilityView = null; hc.chartOrigin = null");
  const view = run("facilityBoardView(boardData)");
  const text = content(view);
  assert.match(text, /北棟[\s\S]*入居 2人・確認項目あり 1人（2件）/);
  // A unit with an uncounted resident never claims "なし".
  assert.match(text, /南棟[\s\S]*入居 1人・不在 1人・未集計 1人/);
  assert.doesNotMatch(text, /確認項目あり 0人/);
  assert.match(text, /合成 花子（201）[\s\S]*確認項目 2件[\s\S]*合成 太郎（202）[\s\S]*確認項目なし/);
  // The row breaks its open items down by kind in the inbox's words, urgent first and emphasised.
  const kinds = view.querySelector(".facility-kind-list");
  assert.deepEqual(kinds.children.map(node => [node.textContent, node.className]), [["緊急 1", "chip chip-urgent"], ["依頼 1", "facility-kinds"]]);
  assert.match(text, /合成 花子（201）[\s\S]*次回訪問 (?:2026\/)?11\/5/);
  assert.doesNotMatch(text, /緊急1・依頼1/, "the server's status string is not repeated beside the breakdown");
  // Kinds this version does not know never show their internal name, and are added up under one label.
  assert.equal(run('itemKindLabel("synthetic_kind")'), "その他の確認項目");
  assert.deepEqual([...run('facilityOpenKinds({synthetic_a: 2, task: 1, synthetic_b: 1, urgent: 1})')].map(node => node.textContent),
    ["緊急 1", "依頼 1・その他の確認項目 3"]);
  // One line for the whole facility; no next round without the directory's facility.
  const summary = content(view.querySelector(".facility-board-summary"));
  assert.match(summary, /確認項目あり 1人（2件）[\s\S]*うち緊急 1人[\s\S]*未集計 2人[\s\S]*不在 1人/);
  assert.doesNotMatch(summary, /次の施設訪問/);
  const partiallyCovered = run(`facilityBoardRow({...boardData.items[1], days: boardData.items[1].days.map(
    (day, i) => i === 4 || i === 5 ? {...day, state: "unverified"} : day)})`);
  assert.match(content(partiallyCovered.querySelector(".board-coverage")), /(?:2026\/)?11\/1.*〜(?:2026\/)?11\/2.*取得未確認/);
  assert.equal(run('facilityBoardRow(boardData.items[1])').querySelector(".board-coverage"), null);
  assert.equal(run('facilityBoardRow({...boardData.items[2], waiting: null})').querySelector(".board-coverage").textContent, "取得不足");
  // The meaning of 取得不足 shows because a resident has it; 未確認 does not appear on this board.
  assert.match(text, /「取得不足」は一部または全部が未取得です。未集計の方は確認項目の件数に含みません。/);
  assert.doesNotMatch(text, /「未確認」/);
  assert.doesNotMatch(text, /MCS集計/, "no snapshot time is invented when the answer has none");
  // An incomplete fetch or a missing room is never a zero.
  assert.match(text, /見本 次郎[\s\S]*入院中[\s\S]*確認項目 未確定（取得不足）/);
  assert.match(text, /見本 三郎[\s\S]*居室未登録[\s\S]*確認項目 未集計（MCSの部屋が未連携）/);
  assert.doesNotMatch(text.split("見本 三郎")[1], /確認項目 0件|確認項目なし/);
  assert.match(text, /MCS表示範囲外　1人/);
  assert.ok(!view.querySelector(".board-help").open);
  assert.equal(content(view.querySelector(".board-person")).split("201").length, 2);
  const twin = run("facilityBoardView")({...sandbox.boardData, items: [sandbox.boardData.items[0],
    {...sandbox.boardData.items[0], patient_id: 12}]});
  assert.deepEqual(twin.querySelectorAll(".board-person").map(node => content(node).match(/患者ID (\d+)/)?.[1]), ["11", "12"]);
  const residentRows = () => view.querySelectorAll("tbody").flatMap(body => body.querySelectorAll("tr"));
  const rowsOf = () => residentRows().filter(row => !row.hidden);
  const [unitPick, waitingPick] = view.querySelectorAll("select");
  assert.deepEqual(waitingPick.options.map(option => option.textContent), ["全員", "確認項目あり　1人", "緊急あり　1人"]);
  waitingPick.value = "waiting"; waitingPick.onchange();
  const sections = view.querySelectorAll("section");
  assert.deepEqual(sections.map(node => node.hidden), [false, true, true]);
  assert.deepEqual(rowsOf().filter(row => !row.parentNode?.parentNode?.parentNode?.hidden).map(row => row.querySelector("b").textContent), ["合成 花子（201）"]);
  // A zero from an incomplete fetch is not known either, so it is counted among the excluded.
  assert.match(content(view), /確認項目が未集計の2人は含みません/);
  // 緊急あり: an unread or incomplete row is not known to have no urgent item either.
  waitingPick.value = "urgent"; waitingPick.onchange();
  assert.deepEqual(sections.map(node => node.hidden), [false, true, true]);
  assert.match(content(view), /緊急あり　1人を表示　確認項目が未集計の2人は含みません/);
  // The filter counts follow the selected unit.
  waitingPick.value = "all"; unitPick.value = "6"; unitPick.onchange();
  assert.deepEqual(sections.map(node => node.hidden), [true, false, true]);
  assert.deepEqual(waitingPick.options.map(option => option.textContent), ["全員", "確認項目あり　0人", "緊急あり　0人"]);
  // The unit and filter are kept for the same facility's next board (another panel, or the return from a chart).
  waitingPick.value = "waiting"; waitingPick.onchange();
  const again = run("facilityBoardView(boardData)");
  assert.deepEqual(again.querySelectorAll("select").map(select => select.value), ["6", "waiting"]);
  const elsewhere = run("facilityBoardView({...boardData, facility: {facility_id: 3, name: \"別ホーム\"}})").querySelectorAll("select");
  assert.ok(elsewhere[0].value !== "6" && elsewhere[1].value !== "waiting", "another facility's board starts unfiltered");
  waitingPick.value = "all"; waitingPick.onchange();
  unitPick.value = ""; unitPick.onchange();
  assert.ok(rowsOf().length >= 4);
  // Every unit table names its columns: the resident, then the seven days.
  const heads = view.querySelectorAll("thead")[0].querySelectorAll("th").map(cell => cell.textContent);
  assert.equal(heads.length, 8);
  assert.equal(heads[0], "入居者");
  assert.equal(heads[7], "11/3");
  // Seven day cells per linked resident; the unlinked one gets one cell that names the reason.
  assert.equal(residentRows()[0].querySelectorAll("td").length, 7);
  assert.equal(residentRows()[3].querySelectorAll("td").length, 1);
  // A snapshot without the item table says the counts are not yet tallied, once above the units.
  run("hc.facilityView = null");
  sandbox.bareItems = sandbox.boardData.items.map(row => ({...row, waiting: null, open: null, days: row.days.length ? cells("complete") : []}));
  const bare = run("facilityBoardView({...boardData, open_computed: false, outside: 0, items: bareItems})");
  const uncounted = content(bare);
  assert.match(uncounted, /まだ集計されていません。0件ではありません/);
  assert.match(uncounted, /入居 2人・確認項目 未集計/);
  assert.match(content(bare.querySelector(".facility-board-summary")), /^確認項目 未集計/m);
  assert.doesNotMatch(content(bare.querySelector(".facility-board-summary")), /人（|なし/);
  assert.equal((uncounted.match(/集計されていません/g) || []).length, 1, "the reason is not repeated on every row");
  assert.match(uncounted, /合成 花子（201）[\s\S]*確認項目 未集計\n/);
  assert.deepEqual(bare.querySelectorAll("select")[1].options.map(option => option.textContent), ["全員", "確認項目あり　未集計", "緊急あり　未集計"]);
  // No incomplete or unverified day and nothing uncounted to explain: no meaning note at all.
  assert.ok(!bare.querySelector(".board-help"));
  assert.doesNotMatch(uncounted, /表示範囲の外/);
  // Directory chips: a failed MCS read is 未取得, and the next round names its day.
  assert.equal(run("facilityWaitingChip(null)").textContent, "確認項目 未取得");
  assert.equal(run("facilityWaitingChip({residents: 3, waiting: 3, waiting_people: 1, uncounted: 0, incomplete: 1})").textContent, "確認項目あり 1人（3件）・取得不足あり");
  // A linked room whose count was not tallied says so instead of calling it unfetched.
  assert.equal(run("facilityRowWaiting({state: \"ok\", waiting: null})"), "確認項目 未集計");
  assert.equal(run("facilityWaitingChip({residents: 3, waiting: 3, waiting_people: 1, uncounted: 1})").textContent, "確認項目あり 1人（3件）・未集計 1人");
  assert.equal(run("facilityWaitingChip({residents: 2, waiting: 0, waiting_people: 0, uncounted: 2})").textContent, "未集計 2人");
  assert.equal(run("facilityWaitingChip({residents: 0})"), null);
  assert.equal(run('nextRoundLabel(null)'), "次の施設訪問　予定なし");
  assert.equal(run('nextRoundLabel({round_date: "2026-11-20", start_time: "09:00", unit_name: "北棟"})'), `次の施設訪問　${run('dayLabel("2026-11-20")')} 09:00　北棟`);
  // The board tab reads api/facility-board for this facility and the selected scope.
  const asked = [];
  sandbox.api = async (kind, values) => {asked.push([kind, {...values}]); return sandbox.boardData;};
  run('hc.scope = "unit:5"');
  const card = run('facilityCard({...facility, next_round: null}, [], "board", {residents: 3, waiting: 2, waiting_people: 1, uncounted: 1})');
  await tick();
  assert.deepEqual(asked, [["facility-board", {facility: 2, scope: "unit:5", actor: 1}]]);
  const cardText = content(card);
  assert.match(cardText, /確認項目あり 1人（2件）・未集計 1人[\s\S]*次の施設訪問　予定なし/);
  assert.match(cardText, /合成 花子（201）/);
  assert.ok(card.querySelector(".board-panel"), "the board reuses the patient board's one-person-per-row phone layout");
  // Keep the same identifier as in search, including while the waiting count changes.
  assert.equal(card.querySelector("summary").getAttribute("aria-label"), "見本ホーム　施設ID 2　確認項目あり 1人（2件）・未集計 1人");
  const other = run('facilityCard({...facility, facility_id: 3, active: false}, [], null, "pending")');
  const heading = other.querySelector("summary");
  assert.equal(heading.getAttribute("aria-label"), "見本ホーム　施設ID 3　利用終了　確認項目 読み込み中");
  other.showWaiting(null);
  assert.equal(heading.getAttribute("aria-label"), "見本ホーム　施設ID 3　利用終了　確認項目 未取得");
  // The board's snapshot time, and the next round as plain text when none is planned.
  assert.match(content(card.querySelector(".facility-board-summary")), /次の施設訪問　予定なし/);
  assert.ok(!card.querySelector(".facility-next-round"));
  // From the board: a resident's chart, with a way back that lasts only for that chart.
  const moves = [], savedSetScreen = sandbox.setScreen;
  sandbox.setScreen = (key, options = {}) => {run("hc").chartOrigin = options.chartOrigin || null; moves.push([key, {...options}]);};
  const chartMove = (patient, extra = {}) => {
    const [key, {chartOrigin, ...options}] = moves.pop();
    assert.deepEqual([key, options, chartOrigin.screen, chartOrigin.patientId], ["patients", {patient, fromPatient: true, ...extra}, "facilities", patient]);
  };
  const headingReturns = patient_id => {
    sandbox.chartPatient = {patient_id, name: "合成 花子", kana: "", birth_date: null, status: "active"};
    run('patientHeading(chartPatient, "sheet")');
    delete sandbox.chartPatient;
    return document.getElementById("patient-chips").querySelectorAll(".notice-return");
  };
  run("scroller().scrollTop = 640");
  card.querySelector('.board-person[data-patient-id="11"]').onclick();
  chartMove(11);
  assert.deepEqual(run("JSON.stringify(hc.facilityView.back)"), JSON.stringify({facility_id: 2, patient_id: 11, scroll: 640}));
  assert.equal(headingReturns(12).length, 0, "another patient's chart has no way back");
  // The patient heading itself carries the button (homecare.js patientHeading).
  const [back, ...rest] = headingReturns(11);
  assert.deepEqual([back.textContent, rest.length], ["見本ホームのボードへ戻る", 0]);
  back.onclick();
  assert.deepEqual(moves.pop(), ["facilities", {chartReturn: true}]);
  assert.equal(headingReturns(11).length, 0, "the way back ends with the next screen change");
  // An unlinked resident's row says what to do next and opens that chart's 登録内容.
  const guide = card.querySelector(".facility-row-guide");
  assert.equal(content(guide).trim(), "登録内容を開く");
  assert.match(guide.querySelector("button").title, /MCSの部屋を対応付ける/);
  guide.querySelector("button").onclick();
  chartMove(14, {tab: "edit"});
  // With a planned round, the summary opens that round and comes back to its own line.
  const planned = run('facilityCard({...facility, next_round: {round_id: 31, facility_id: facility.facility_id, round_date: "2026-11-20", start_time: "10:00", unit_name: "北棟"}}, [], "board", null)');
  await tick();
  const round = planned.querySelector(".facility-next-round");
  assert.equal(round.textContent, `次の施設訪問　${run('dayLabel("2026-11-20")')} 10:00　北棟`);
  round.onclick();
  const [screen, {date, roundTarget, checkReturn}] = moves.pop();
  assert.deepEqual([screen, date, roundTarget.roundId, roundTarget.facilityId, roundTarget.date, roundTarget.label],
    ["visits", "2026-11-20", 31, run("facility.facility_id"), "2026-11-20", "見本ホームの巡回"]);
  assert.equal(checkReturn.label, "見本ホームのボードへ戻る");
  checkReturn.open();
  assert.deepEqual(moves.pop(), ["facilities", {}]);
  assert.equal(run("hc.facilityView.returning"), true);
  assert.equal(run("hc.facilityView.back.round"), true);
  run('restoreFacilityPlace')(planned, run("hc.facilityView.back"));
  assert.equal(document.activeElement, round);
  Object.assign(run("hc.facilityView"), {back: null, returning: false});
  // From 申し送り項目 the way back names that panel and keeps its day and unit.
  run('openFacilityResident(facility, 11, "", {day: "2026-11-19", unit: "5"})');
  chartMove(11);
  assert.equal(headingReturns(11)[0].textContent, "見本ホームの申し送り項目へ戻る");
  assert.equal(run("JSON.stringify(hc.facilityView.back.sheet)"), JSON.stringify({day: "2026-11-19", unit: "5"}));
  sandbox.setScreen = savedSetScreen;
  sandbox.boardData.snapshot = {generation_id: "g", generated_at: 1793664600};
  assert.match(content(run("facilityBoardView(boardData)").querySelector(".board-tools")), new RegExp(`MCS集計 ${run("postTime(1793664600)")}時点`));
  delete sandbox.boardData.snapshot;
  sandbox.api = async () => {throw new Error("合成の失敗");};
  const failed = run('facilityCard(facility, [], "board", null)');
  await tick();
  assert.match(content(failed), /確認項目 未取得[\s\S]*施設ボードを読み込めませんでした/);
  // The directory draws before the whole-scope waiting read answers, then fills each card in.
  run('hc.scope = "all"');
  let answer;
  const pending = new Promise(resolve => {answer = resolve;});
  sandbox.api = async (kind, values) => {
    if (kind === "hc/facilities") return {items: [{...sandbox.facility, next_round: {round_date: "2026-11-20", start_time: null, unit_name: "北棟"}}]};
    if (kind === "hc/patients") return {items: []};
    if (kind === "facility-board") return values?.facility ? sandbox.boardData : pending;
    throw new Error(`unexpected ${kind}`);
  };
  await run("showFacilities()");
  await tick();
  const page = document.getElementById("panel-view");
  assert.match(content(page), /確認項目 読み込み中[\s\S]*次の施設訪問/);
  assert.match(content(page), /合成 花子（201）/, "a single facility opens on its board");
  answer({items: [{facility_id: 2, residents: 3, waiting: 2, waiting_people: 1, uncounted: 0}]});
  await tick();
  assert.match(content(page), /確認項目あり 1人（2件）/);
  assert.doesNotMatch(content(page), /確認項目 読み込み中/);
  // Back from a resident's chart: the same facility, panel, unit and filter, the scroll, and focus on that resident.
  const others = [{...sandbox.facility, facility_id: 7, name: "合成荘", next_round: null},
                  {...sandbox.facility, facility_id: 8, name: "見本の里", next_round: {round_date: "2026-11-10", start_time: "09:00", unit_name: null}},
                  {...sandbox.facility, facility_id: 2, name: "見本ホーム", next_round: {round_date: "2026-11-20", start_time: null, unit_name: "北棟"}},
                  {...sandbox.facility, facility_id: 9, name: "終了ホーム", active: 0, next_round: null}];
  let counts;
  const counted = new Promise(resolve => {counts = resolve;});
  sandbox.api = async (kind, values) => {
    if (kind === "hc/facilities") return {items: others};
    if (kind === "hc/patients") return {items: [
      {patient_id: 41, name: "合成対象", in_launch_scope: true},
      {patient_id: 42, name: "合成別範囲", in_launch_scope: false},
      {patient_id: 43, name: "合成全体"}]};
    if (kind === "facility-board") return values?.facility ? sandbox.boardData : counted;
    throw new Error(`unexpected ${kind}`);
  };
  run('hc.facilityView = {id: 2, panel: "board", board: {facility_id: 2, unit: "5", filter: "waiting"}, back: {facility_id: 2, patient_id: 11, scroll: 480}}');
  run("scroller().scrollTop = 0; hc.facilitySort = 'name'");
  // As the return button on the chart does, through the screen's own registration.
  const comeBackToFacility = () => {
    run("scroller().scrollTop = 0");
    return run("hcScreens").definition("facilities").show({chartReturn: true});
  };
  await comeBackToFacility();
  await tick();
  const names = () => page.querySelectorAll(".facility-card").map(node => node.querySelector("strong").textContent);
  const opened = page.querySelectorAll(".facility-card").filter(node => node.open);
  assert.deepEqual(opened.map(node => node.querySelector("strong").textContent), ["見本ホーム"]);
  assert.deepEqual(opened[0].querySelector(".facility-board").querySelectorAll("select").map(select => select.value), ["5", "waiting"]);
  assert.equal(run("scroller().scrollTop"), 480);
  assert.equal(document.activeElement, opened[0].querySelector('.board-person[data-patient-id="11"]'));
  assert.equal(run("hc.facilityView.back"), null, "the scroll comes back once");
  // The directory orders: by next round (none last), and by waiting once the counts arrive (unknown last).
  const sortPick = page.querySelectorAll("select")[0];
  assert.deepEqual(names(), ["合成荘", "見本の里", "見本ホーム", "終了ホーム"]);
  sortPick.value = "next"; sortPick.onchange();
  assert.deepEqual(names(), ["見本の里", "見本ホーム", "合成荘", "終了ホーム"]);
  sortPick.value = "waiting"; sortPick.onchange();
  assert.deepEqual(names(), ["合成荘", "見本の里", "見本ホーム", "終了ホーム"], "all still reading: the name order");
  counts({items: [{facility_id: 7, residents: 2, waiting: 0, waiting_people: 0, uncounted: 2},
                  {facility_id: 8, residents: 3, waiting: 1, waiting_people: 1, uncounted: 0},
                  {facility_id: 2, residents: 3, waiting: 5, waiting_people: 2, uncounted: 0}]});
  await tick();
  assert.deepEqual(names(), ["見本ホーム", "見本の里", "合成荘", "終了ホーム"]);
  assert.equal(run("hc.facilitySort"), "waiting");
  {
    const directory = page.querySelector(".facility-directory");
    const search = directory.querySelector(".facility-tools").querySelector("input");
    const results = directory.querySelector(".facility-results"), reset = results.querySelector("button");
    const filter = async value => {search.value = value; search.listeners.input({isComposing: false}); await runTimers();};
    const arrow = (key, extra = {}) => {
      let handled = false;
      directory.listeners.keydown({target: document.activeElement, key, preventDefault() {handled = true;}, ...extra});
      return handled;
    };
    const [home, village, , ended] = directory.querySelectorAll(".facility-heading");
    await filter("ホーム");
    assert.match(content(results), /2 \/ 4施設が該当/);
    assert.doesNotMatch(content(results), /編集中/);
    search.focus();
    assert.equal(arrow("ArrowDown", {keyCode: 229}), false);
    assert.equal(arrow("ArrowDown", {shiftKey: true}), false);
    assert.ok(arrow("ArrowDown"));
    assert.equal(document.activeElement, home);
    assert.ok(arrow("ArrowDown"));
    assert.equal(document.activeElement, ended);
    assert.ok(!ended.parentNode.open, "focus alone does not open an ended facility");
    assert.ok(arrow("ArrowUp"));
    assert.equal(document.activeElement, home);
    assert.ok(arrow("ArrowUp"));
    assert.equal(document.activeElement, search);
    await filter("見本の里");
    assert.ok(arrow("ArrowDown"));
    assert.equal(document.activeElement, village, "hidden rows are skipped at the head too");
    const editor = new Element("input");
    home.parentNode.append(editor);
    sandbox.trackEditor(editor, true, "合成の編集");
    await filter("該当なし");
    assert.match(content(results), /0 \/ 4施設が該当（ほかに編集中の1施設を表示）/);
    assert.equal(home.parentNode.hidden, false);
    sandbox.trackEditor(editor, false);
    editor.remove();
    await filter("ホーム");
    await filter("該当なし");
    assert.match(content(results), /該当する施設はありません/);
    const status = results.querySelector("span");
    let statusText = status.textContent, statusWrites = 0;
    Object.defineProperty(status, "textContent", {configurable: true, get: () => statusText, set: value => {statusWrites++; statusText = value;}});
    search.listeners.compositionstart();
    for (const value of ["ほ", "ほー", "ほーむ"]) {
      search.value = value;
      search.listeners.input({isComposing: true});
    }
    assert.equal(statusWrites, 0, "three composing inputs leave the facility list and count unchanged");
    assert.match(status.textContent, /該当する施設はありません/);
    search.value = "ホーム";
    search.listeners.compositionend();
    search.listeners.input({isComposing: false});
    await runTimers();
    assert.equal(statusWrites, 1, "the confirmed value and duplicate input redraw once");
    assert.match(status.textContent, /2 \/ 4施設が該当/);
    search.listeners.compositionstart();
    search.value = "別";
    search.listeners.input({isComposing: true});
    search.value = "ホーム";
    search.listeners.compositionend();
    await runTimers();
    assert.equal(statusWrites, 1, "a cancelled conversion keeps the committed condition");
    Object.defineProperty(status, "textContent", {configurable: true, writable: true, value: statusText});
    reset.onclick();
    assert.equal(search.value, "");
    assert.equal(document.activeElement, search);
    assert.equal(reset.hidden, true);
    assert.ok(directory.querySelectorAll(".facility-card").every(card => !card.hidden));
  }
  // Arriving by the navigation while that chart was shown: the facility and panel open again, but neither the
  // scroll nor the focus comes back.
  run('hc.facilityView.back = {facility_id: 2, patient_id: 11, scroll: 480}');
  document.activeElement = null;
  run("scroller().scrollTop = 0");
  await run("hcScreens").definition("facilities").show();
  await tick();
  assert.equal(run("scroller().scrollTop"), 0, "the navigation does not restore the board's scroll");
  assert.equal(document.activeElement, null, "nor the focus on the resident");
  assert.deepEqual(page.querySelectorAll(".facility-card").filter(node => node.open).map(node => node.querySelector("strong").textContent), ["見本ホーム"]);
  assert.equal(run("hc.facilityView.back"), null);
  // Back to 申し送り項目: its day, unit, scroll and focus return with the first read, and with that read only.
  {
    const before = sandbox.api, asked = [], left = {day: "2026-11-19", unit: "5"};
    const sheetPage = {day: left.day, facility: {facility_id: 2, name: "見本ホーム"}, unit_id: 5, outside: false,
      modules: [{module: "first", label: "合成職種A"}], unavailable: [], items: [11, 12].map(patient_id => (
        {patient_id, display_name: `合成 ${patient_id}`, unit_id: 5, room_label: "201", round_order: 1, modules: {}}))};
    let answers;
    sandbox.api = async (kind, values) => {
      if (kind !== "hc/facility-sheet") return before(kind, values);
      asked.push({...values});
      return answers.shift()();
    };
    const comeBack = async (...reads) => {
      answers = reads; asked.length = 0; document.activeElement = null;
      sandbox.sheetLeft = left;
      run('hc.facilityView = {id: 2, panel: "sheet", board: null, returning: false, back: {facility_id: 2, patient_id: 12, scroll: 360, sheet: sheetLeft}}');
      await comeBackToFacility();
      await tick();
      return page.querySelector(".facility-sheet");
    };
    const ready = () => sheetPage;
    let sheet = await comeBack(ready);
    assert.deepEqual(asked, [{facility: 2, ...left}]);
    assert.equal(sheet.querySelector('[name="day"]').value, left.day);
    assert.equal(sheet.querySelector('[name="unit"]').value, left.unit);
    assert.equal(run("scroller().scrollTop"), 360);
    const resident = sheet.querySelectorAll(".resident-name")[1];
    assert.equal(resident.dataset.patientId, "12");
    assert.equal(document.activeElement, resident);
    // The first read fails: the retry lists the same day and unit, without jumping to the old place.
    sheet = await comeBack(() => {throw new Error("合成の失敗");}, ready);
    assert.match(content(sheet), /申し送り項目を読み込めませんでした/);
    sheet.querySelectorAll("button").at(-1).onclick();
    await tick();
    assert.deepEqual(asked, [{facility: 2, ...left}, {facility: 2, ...left}]);
    assert.match(content(sheet), /入居者 2人/);
    assert.equal(run("scroller().scrollTop"), 0);
    assert.ok(!sheet.querySelectorAll(".resident-name").includes(document.activeElement));
    // Another day is chosen before the first read answers: neither answer moves the reader.
    let finish;
    sheet = await comeBack(() => new Promise(resolve => {finish = resolve;}), ready);
    const day = sheet.querySelector('[name="day"]');
    day.value = "2026-11-20"; day.onchange();
    await tick();
    finish(sheetPage);
    await tick();
    assert.equal(asked.at(-1).day, "2026-11-20");
    assert.match(content(sheet), /入居者 2人/);
    assert.equal(run("scroller().scrollTop"), 0);
    assert.equal(document.activeElement, null);
    sandbox.api = before;
    delete sandbox.sheetLeft;
    run('hc.facilityView = null; hc.chartOrigin = null');
  }
  // A scope-bound read may still be pending when the actor changes, including A -> B -> A.
  {
    const before = sandbox.api, reads = [], late = [];
    let directoryReads = 0;
    run('hc.scope = "unit:5"; hc.actor = 1');
    sandbox.api = async (kind, params) => {
      if (kind === "hc/facilities") directoryReads++;
      if (kind !== "facility-board") return before(kind, params);
      reads.push([params.actor, params.facility || 0]);
      if (reads.length <= 2) return new Promise(resolve => late.push(() => resolve(params.facility ?
        {...sandbox.boardData, items: []} :
        {items: [{facility_id: 2, residents: 3, waiting: 99, waiting_people: 1, uncounted: 0}]})));
      return params.facility ? sandbox.boardData : counted;
    };
    await run('showFacilities(2, "board")'); await tick();
    const directory = page.querySelector(".facility-directory"), panel = page.querySelector(".facility-board");
    const search = directory.querySelector(".facility-tools").querySelector("input");
    search.value = "見本"; search.listeners.input({isComposing: false}); await runTimers();
    assert.match(content(directory), /確認項目 読み込み中/);
    for (const actor of [2, 1]) {
      run(`hc.actor = ${actor}`);
      for (const target of [directory, panel]) {
        assert.ok(target.classList.contains("actor-restricted"));
        target.refreshActor();
      }
      await tick();
      assert.match(content(directory.querySelector(".facility-heading")), /確認項目あり 2人（5件）/);
      assert.match(content(panel), /合成 花子（201）/);
    }
    late.forEach(finish => finish()); await tick();
    assert.equal(reads.length, 6);
    assert.deepEqual(reads.map(([actor]) => actor), [1, 1, 2, 2, 1, 1]);
    assert.equal(directoryReads, 1);
    assert.equal(search.value, "見本");
    assert.doesNotMatch(content(directory), /99件|確認項目 読み込み中/);
    assert.match(content(panel), /合成 花子（201）/);
    sandbox.api = before;
    run('hc.scope = "all"; hc.actor = 1');
  }
  // A failed aggregate never turns into zero. Retry that read alone without dropping text or edits.
  {
    const before = sandbox.api;
    const requests = [];
    let directoryReads = 0, finishPrevious;
    run('hc.scope = "unit:5"; hc.actor = 1');
    sandbox.api = async (kind, params) => {
      if (kind === "hc/facilities") directoryReads++;
      if (kind !== "facility-board" || params?.facility) return before(kind, params);
      requests.push({...params});
      if (requests.length === 1) throw new Error("合成の失敗");
      if (requests.length === 2) return {items: [null]};
      if (requests.length === 3) return new Promise(resolve => {finishPrevious = resolve;});
      return counted;
    };
    await run("showFacilities()"); await tick();
    const search = page.querySelector(".facility-tools").querySelector("input");
    const problem = page.querySelector(".facility-count-problem"), retry = problem.querySelector("button");
    assert.match(content(problem), /施設ごとの確認項目を取得できません/);
    assert.match(content(page.querySelector(".facility-heading")), /確認項目 未取得/);
    search.value = "見本"; search.listeners.input({isComposing: false}); await runTimers();
    const editor = new Element("input");
    page.querySelector(".facility-card").append(editor);
    sandbox.trackEditor(editor, true, "合成の編集");
    run('hc.scope = "mine"');
    await retry.onclick();
    assert.deepEqual(requests, [{scope: "unit:5", actor: 1}], "the old directory cannot issue a read under a new scope");
    run('hc.scope = "unit:5"; hc.actor = 2');
    retry.focus(); await retry.onclick();
    assert.deepEqual(requests.at(-1), {scope: "unit:5", actor: 2}, "retry uses the current operator");
    assert.equal(problem.querySelector("button"), retry, "an invalid response can be retried");
    const stale = retry.onclick();
    assert.equal(typeof finishPrevious, "function");
    run("hc.actor = 3");
    finishPrevious({items: [{facility_id: 2, residents: 3, waiting: 99, waiting_people: 1, uncounted: 0}]});
    await stale;
    assert.equal(problem.querySelector("button"), retry, "a previous operator's response cannot clear the error");
    assert.doesNotMatch(content(page), /99件/);
    await retry.onclick();
    assert.equal(directoryReads, 1);
    assert.equal(requests.length, 4);
    assert.deepEqual(requests.at(-1), {scope: "unit:5", actor: 3});
    assert.equal(problem.children.length, 0);
    assert.equal(document.activeElement, page.querySelector(".facility-results").firstElementChild);
    assert.equal(search.value, "見本");
    assert.ok(page.contains(editor));
    assert.equal(page.querySelectorAll(".facility-tools").length, 1);
    assert.match(content(page.querySelector(".facility-heading")), /確認項目あり 2人（5件）/);
    sandbox.trackEditor(editor, false);
    sandbox.api = before;
    run('hc.scope = "all"; hc.actor = 1');
  }
  await run('showFacilities(2, "people")');
  await tick();
  const placement = page.querySelector(".facility-residents");
  const register = placement.querySelectorAll("button").find(button => button.textContent === "入居を登録");
  assert.ok(register && !register.disabled);
  register.onclick();
  const options = placement.querySelector('[name="patient"]').querySelectorAll("option");
  assert.deepEqual(options.map(item => item.value).filter(Boolean), ["41", "43"]);
  run("hc.facilitySort = 'name'; hc.facilityView = null");
  sandbox.api = realApi;
}

// ---------- Actual times entered while completing a round (schedule.js roundActualEditor), in the real review dialog ----------
async function checkRoundActualTimes() {
  const run = code => vm.runInContext(code, sandbox), proto = Element.prototype;
  const home = run("hc"), {enabled, actor, csrf, navLoaded} = home;
  const network = run("connection"), {lost, timer, recovery} = network;
  const names = ["showModal", "close", "setCustomValidity", "checkValidity"];
  const previous = {proto: names.map(name => [name, Object.getOwnPropertyDescriptor(proto, name)]),
    fetch: sandbox.fetch, observer: sandbox.ResizeObserver, changeDay: sandbox.changeScheduleDay};
  run('hc.enabled = true; hc.actor = 1; hc.csrf = "synthetic"; hc.navLoaded = false');
  proto.showModal = function() {this.open = true;};
  proto.close = function() {this.open = false; this.onclose?.();};
  proto.setCustomValidity = function(text) {this.validationMessage = text; this.validity = {customError: Boolean(text)};};
  proto.checkValidity = function() {return !this.validity?.customError;};
  sandbox.ResizeObserver = class {observe() {} disconnect() {}};
  const sent = [];
  const answer = (data, ok, status) => {
    sandbox.fetch = async (url, options) => {sent.push({url, body: JSON.parse(options.body)}); return reply(data, ok, status);};
  };
  const visit = (id, patient, name) => ({visit_id: id, patient_id: patient, patient_name: name, kind: "pharmacy.home_visit",
    status: "planned", room_label: String(200 + id), absence_kind: null});
  const round = {round_id: 70, version: 3, visits_digest: "a".repeat(64), status: "planned", facility_id: 2, unit_id: 5,
    round_date: "2026-11-24", staff_id: null, start_time: "10:00", facility_name: "見本ホーム", unit_name: "北棟", note: "",
    visits: [visit(1, 11, "合成 花子"), visit(2, 12, "合成 太郎")]};
  const open = card => {
    const answered = button(card, "巡回を実施済みにする").onclick();
    const dialog = document.body.querySelectorAll(".action-review").at(-1), form = dialog.querySelector("form");
    const [first, second] = dialog.querySelectorAll(".round-actual").map(node => {
      const input = name => node.querySelector(`[name="${name}"]`);
      return {node, start: input("actual_start_time"), end: input("actual_end_time"), mark: input("actual_end_next_day")};
    });
    return {dialog, form, answered, first, second, submit: () => form.onsubmit({preventDefault() {}})};
  };
  const type = (input, value) => {input.value = value; input.dispatchEvent(new StubEvent("input", {bubbles: true}));};
  const tickMark = input => {input.checked = true; input.dispatchEvent(new StubEvent("change", {bubbles: true}));};
  const shown = ({start, end, mark}) => [start.value, end.value, Boolean(mark.checked)];
  const kept = card => !card.querySelectorAll("p").find(node => node.textContent.startsWith("入力した実際の時刻")).hidden;
  try {
    // A completed round opens the day. Do not feed its independent GETs to the POST-only stub.
    const refreshed = [];
    sandbox.changeScheduleDay = day => {refreshed.push(day);};
    const card = run("roundCard")(round);
    assert.equal(kept(card), false);
    let review = open(card);
    assert.equal(review.dialog.querySelectorAll(".round-actual").length, 2, "each planned resident has its own times");
    assert.match(content(review.first.node), /実際の時刻を入れる（任意）/);
    // A wrong entry keeps the review open and says whose it is.
    type(review.first.end, "10:20");
    type(review.second.start, "23:40"); type(review.second.end, "00:25");
    review.submit();
    assert.equal(review.dialog.open, true);
    assert.equal(sent.length, 0);
    const problems = content(review.dialog.querySelector(".form-problems"));
    assert.match(problems, /2か所[\s\S]*合成 花子：実際の終了を入れるときは[\s\S]*合成 太郎：[\s\S]*終了は翌日/);
    type(review.first.start, "10:02");
    tickMark(review.second.mark);
    assert.match(content(review.second.node), /実際 23:40〜翌 00:25/, "a folded resident shows what was entered");
    answer({error: "invalid_fields", fields: ["actual_end_time", "patient:12"]}, false);
    review.submit();
    assert.equal(review.dialog.open, false);
    await review.answered;
    assert.equal(sent.at(-1).url, "api/hc/round.complete");
    assert.deepEqual([sent.at(-1).body.expected_version, sent.at(-1).body.expected_digest], [3, round.visits_digest]);
    assert.deepEqual(sent.at(-1).body.actuals, [
      {visit_id: 1, actual_start_time: "10:02", actual_end_time: "10:20", actual_end_next_day: 0},
      {visit_id: 2, actual_start_time: "23:40", actual_end_time: "00:25", actual_end_next_day: 1}]);
    assert.match(content(card), /実際の時刻を確かめてください[\s\S]*（合成 太郎）/);
    assert.equal(kept(card), true);
    // A refusal keeps the entries on this card, and a stale round keeps them for the redrawn one.
    review = open(card);
    assert.deepEqual([shown(review.first), shown(review.second)], [["10:02", "10:20", false], ["23:40", "00:25", true]]);
    answer({error: "version_conflict"}, false, 409);
    review.submit(); await review.answered;
    assert.match(content(card), /画面を更新する/);
    const redrawn = run("roundCard")({...round, version: 4});
    assert.equal(kept(redrawn), true);
    review = open(redrawn);
    assert.deepEqual([shown(review.first), shown(review.second)], [["10:02", "10:20", false], ["23:40", "00:25", true]]);
    // Another operator does not see them; going back does not drop them.
    button(review.dialog, "戻る").onclick(); await review.answered;
    assert.equal(kept(redrawn), true);
    run("hc.actor = 2");
    assert.equal(kept(run("roundCard")({...round, version: 4})), false);
    run("hc.actor = 1");
    review = open(redrawn);
    type(review.first.start, ""); type(review.first.end, "");
    answer({record: {}, warnings: [{code: "staff_unavailable", title: "合成会議", label: "会議"}]}, true);
    review.submit(); await review.answered;
    assert.equal(sent.at(-1).body.expected_version, 4);
    assert.deepEqual(sent.at(-1).body.actuals.map(row => row.visit_id), [2], "only the residents with times are sent");
    assert.equal(kept(redrawn), false, "a saved round leaves no draft");
    assert.equal(run("roundActualDrafts.size"), 0);
    // The answer can arrive after the card left the screen or the operator changed: only the sender's times are cleared.
    for (const switched of [false, true]) {
      if (switched) {
        run("hc.actor = 2");
        const other = open(run("roundCard")(round));
        type(other.first.start, "11:11");
        button(other.dialog, "戻る").onclick(); await other.answered;
        run("hc.actor = 1");
      }
      const left = run("roundCard")(round);
      review = open(left);
      type(review.first.start, "10:02");
      let release;
      sandbox.fetch = () => new Promise(resolve => {release = () => resolve(reply({record: {}, warnings: []}));});
      review.submit(); await settle();
      assert.equal(typeof release, "function");
      assert.equal(run("roundActualDrafts.has('1:70')"), true, "nothing is dropped before the answer");
      if (switched) run("hc.actor = 2");
      else left.querySelector(".record-operations").isConnected = false;
      release(); await review.answered;
      assert.equal(run("roundActualDrafts.has('1:70')"), false);
      assert.equal(run("roundActualDrafts.has('2:70')"), switched, "another operator's times stay");
      assert.equal(run("pageDrafts.size"), switched ? 1 : 0);
    }
    run("keepRoundActuals")(round, []);
    run("hc.actor = 1");
    answer({record: {}, warnings: []}, true);
    // Without any entry the request is the one sent before the times existed.
    const blank = run("roundCard")(round);
    review = open(blank);
    assert.deepEqual(shown(review.first), ["", "", false]);
    review.submit(); await review.answered;
    assert.equal(Object.hasOwn(sent.at(-1).body, "actuals"), false);
    // A half-typed time reads as "" and no script can set it: going back keeps the control itself, still refused.
    const half = run("roundCard")(round), blanks = sent.length;
    review = open(half);
    const typed = review.first.end;
    let partial = true;
    Object.defineProperty(typed, "validity", {configurable: true, set() {},
      get() {return {badInput: partial, customError: Boolean(typed.validationMessage)};}});
    type(review.first.start, "10:02");
    typed.dispatchEvent(new StubEvent("focusout", {bubbles: true}));
    review.submit();
    assert.equal(typed.getAttribute("aria-invalid"), "true");
    button(review.dialog, "戻る").onclick(); await review.answered;
    assert.equal(kept(half), true);
    review = open(half);
    assert.ok(review.first.end === typed, "the half-typed control is shown again");
    assert.deepEqual(shown(review.first), ["10:02", "", false]);
    assert.deepEqual([typed.getAttribute("aria-invalid"), typed.closest(".hc-field").querySelector(".field-problem")], [null, null]);
    assert.match(content(review.first.node), /実際の時刻を確かめてください/);
    review.submit();
    assert.equal(review.dialog.open, true);
    assert.equal(sent.length, blanks, "a start alone is not sent in its place");
    // Alone it is a draft as well, and once completed it is an ordinary time.
    type(review.first.start, "");
    assert.equal(run("roundActualDrafts.size"), 1);
    partial = false;
    type(review.first.start, "10:02"); type(typed, "10:20");
    review.submit(); await review.answered;
    assert.deepEqual(sent.at(-1).body.actuals, [{visit_id: 1, actual_start_time: "10:02", actual_end_time: "10:20", actual_end_next_day: 0}]);
    assert.equal(run("roundActualDrafts.size"), 0);
    // A round someone else completed meanwhile drops the entries that can no longer be sent.
    review = open(run("roundCard")(round));
    type(review.first.start, "10:02");
    button(review.dialog, "戻る").onclick(); await review.answered;
    assert.equal(run("roundActualDrafts.size"), 1);
    run("roundCard")({...round, status: "done", visits: round.visits.map(row => ({...row, status: "done"}))});
    assert.equal(run("roundActualDrafts.size"), 0);
    assert.equal(run("roundDecision")(round, "round.cancel").controls.some(node => node.querySelector(".round-actual")), false);
    await settle();
    assert.ok(refreshed.length && refreshed.every(day => day === round.round_date));
    assert.deepEqual([network.lost, network.timer, network.recovery], [lost, timer, recovery]);
  } finally {
    run("for (const draft of roundActualDrafts.values()) trackPageDraft(draft, false); roundActualDrafts.clear()");
    sandbox.changeScheduleDay = previous.changeDay;
    Object.assign(home, {enabled, actor, csrf, navLoaded});
    for (const dialog of document.body.querySelectorAll(".action-review")) dialog.remove();
    for (const [name, held] of previous.proto) {
      if (held) Object.defineProperty(proto, name, held);
      else delete proto[name];
    }
    sandbox.fetch = previous.fetch;
    if (previous.observer) sandbox.ResizeObserver = previous.observer;
    else delete sandbox.ResizeObserver;
  }
}

async function checkFacilityOperatorSwitch() {
  const hc = vm.runInContext("hc", sandbox), state = vm.runInContext("state", sandbox);
  const previous = {...hc}, {onSelect, onSearch} = state, focus = document.activeElement;
  const doc = Object.create(document), ids = new Map();
  doc.body = document.createElement("body");
  doc.getElementById = id => {
    if (!ids.has(id)) ids.set(id, document.createElement(id === "hc-actor" ? "select" : "div"));
    return ids.get(id);
  };
  const staff = [1, 2].map(staff_id => ({staff_id, name: "合成 職員" + staff_id, active: true}));
  const facility = {facility_id: 3, name: "合成ホーム", version: 3, active: true, units: [], residencies: [], contacts: []};
  const data = {session: {homecare: true, csrf: "synthetic"}, "hc/staff": {items: staff},
    "hc/meta": {write_level: "nonclinical_write"}, "hc/facilities": {items: [facility]}, "facility-board": {items: []}};
  const noop = () => {}, decisions = [], drops = [], writes = [];
  let approve = () => true;
  const stubs = {document: doc, loadSections: noop, loadScopeBar: () => true, watchScreenLinks: noop,
    installAccountMenu: noop, installQuickCreate: noop, restoreScreenFromHash: noop, checkSnapshotGeneration: noop,
    startNotificationCenter: noop, updateAccountMenu: noop, chatCheckEpoch: noop, fail: error => {throw error;},
    api: async route => structuredClone(data[route]), csrfPost: async route => {writes.push(route);},
    reviewAction: decision => {decisions.push(decision.title); return approve();},
    clearEditorDraft: (form, options) => {if (options?.leaving) {drops.push(hc.actor); return Promise.resolve(true);}}};
  const saved = Object.fromEntries(Object.keys(stubs).map(name => [name, sandbox[name]]));
  try {
    Object.assign(sandbox, stubs);
    Object.assign(hc, {actor: 1, patient: null, mode: "facilities", scope: "all", page: null, facilityView: null});
    await sandbox.initHomecare();
    const actor = doc.getElementById("hc-actor"), choose = value => {actor.value = value; return actor.onchange();};
    await sandbox.showFacilities(3, "units");
    const open = () => {
      button(hc.page, "ユニットを登録").onclick();
      return hc.page.querySelector(".unit-form").querySelector("input");
    };
    const type = (field, value) => {field.value = value; field.dispatchEvent(new StubEvent("input", {bubbles: true}));};
    const first = open(), page = hc.page;
    type(first, "合成の東棟");
    approve = () => false;
    await choose("2");
    assert.deepEqual(decisions, ["未保存の入力があります"]);
    assert.deepEqual([hc.actor, String(actor.value), first.value], [1, "1", "合成の東棟"]);
    // A newer edit and a different assignment each invalidate the pending decision.
    approve = () => {type(first, "合成の西棟"); return true;};
    await choose("2");
    const revision = hc.assignmentRevision;
    approve = () => {hc.assignmentRevision = "changed"; return true;};
    await choose("2");
    assert.equal(hc.page, page);
    assert.equal(hc.actor, 1);
    assert.deepEqual(drops, []);
    hc.assignmentRevision = revision;
    approve = () => true;
    // A conflicting draft version keeps this editor with its owner, even after approval.
    sandbox.clearEditorDraft = async () => false;
    await assert.rejects(choose("2"), /一時保存の破棄を確認できません/);
    assert.equal(hc.actor, 1);
    assert.equal(hc.page, page);
    assert.equal(first.value, "合成の西棟");
    sandbox.clearEditorDraft = stubs.clearEditorDraft;
    await choose("2");
    assert.deepEqual(drops, [1]);
    assert.notEqual(hc.page, page);
    assert.equal(hc.actor, 2);
    assert.equal(hc.page.querySelector(".unit-form"), null);
    const next = open();
    assert.equal(next.value, "");
    type(next, "合成の南棟");
    await choose("");
    assert.equal(hc.actor, null);
    assert.deepEqual(drops, [1, 2]);
    const unassigned = open();
    type(unassigned, "最初の選択前");
    await choose("1");
    assert.equal(hc.actor, 1);
    assert.equal(hc.page.contains(unassigned), true);
    await button(hc.page.querySelector(".facility-units"), "取り消す").onclick();
    assert.equal(hc.page.querySelector(".unit-form"), null);
    assert.deepEqual(writes, []);
  } finally {
    Object.assign(sandbox, saved);
    Object.assign(state, {onSelect, onSearch});
    for (const key of Object.keys(hc)) if (!Object.hasOwn(previous, key)) delete hc[key];
    Object.assign(hc, previous);
    document.activeElement = focus;
  }
}

module.exports = [
  direct(checkFacilityOperatorSwitch),
  direct(checkFacilityRounds),
  direct(checkRoundActualTimes),
  direct(checkFacilityBoard),
  direct(checkSettingsHistory),
  direct(checkInstallSettings),
  direct(checkOfficeCalendar),
  direct(checkDocumentAdaptations),
  direct(checkFacilitySheet),
  direct(checkFacilityWindows),
];
