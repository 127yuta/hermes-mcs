"use strict";
// 薬の年表（#1425）: bars, gaps, words, keys, the empty and failed reads, stale answers and the two other views.
const assert = require("node:assert/strict"), vm = require("node:vm");
const {StubEvent, document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxElectronicLine, rxFillLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");

// Shared with test_pharmacy_drug_timeline. The ledger checks the lines and bars by value, the overlays by shape.
const SAMPLE = require("../../../fixtures/drug_timeline_reply.json");
const dtSample = () => JSON.parse(JSON.stringify(SAMPLE.reply));
// The drug keys as the server spells them for dtLine's codes (code:<system>:<code>), so lines and rows agree.
const DT_A = "code:mhlw_medicine:690000011", DT_B = "code:mhlw_medicine:690000012", DT_C = "code:mhlw_medicine:690000013";
// Fully synthetic: two drugs, one dose change, one gap, one temporary course, one as-needed drug.
function dtLine(position, drug_name, amount, fields = {}) {
  const base = dtSample().prescriptions[0].lines[0];
  return {...base, position, drug_name, drug_code: "69000001" + position, rp_no: position,
    dosage: {...base.dosage, amount}, ...fields};
}
function dtRx(prescription_id, issued_on, lines, fields = {}) {
  return {...dtSample().prescriptions[0], prescription_id, issued_on, prescription_kind: "", lines, ...fields};
}
// Every key the server sends for a bar, so the material has the reply's own shape.
function dtItem(prescription_id, position, start, end, extra = {}) {
  return {prescription_id, position, drug_key: DT_A, drug_name: "合成薬A錠", issued_on: start, temporary: false,
    line_kind: "regular", mark: "period", start, end, derivation: "started_days", reason: null, start_substituted: false,
    switched_from: null, lane: 0, changes: null, added: false, compared_with: null, confirmed: true, comparison: "first",
    ...extra};
}
function dtRow(key, name, items, extra = {}) {
  return {key, name, code_system: "mhlw_medicine", drug_code: "690000011", members: [key],
    lanes: 1 + Math.max(0, ...items.map(item => item.lane)), items, gaps: [], ...extra};
}
// The sample without what is laid over the bars (purposes, inquiries, dispensing changes, causes and joins).
function dtData(fields = {}) {
  return {...dtSample(), visits: [dtVisit(7, "2026-09-10", "done"), dtVisit(6, "2026-08-25", "done"),
    dtVisit(8, "2026-11-01", "planned")], inquiries: [], prep_changes: [], causes: [], links: [], ...fields};
}
function dtVisit(visit_id, visit_date, status, fields = {}) {
  return {...dtSample().visits[1], visit_id, visit_date, status, purposes: [], purpose_note: "", ...fields};
}
// The marks laid over the bars, as the sample has them: purposes, inquiries with their state, both kinds of
// dispensing change and one joined cause.
function dtMarked(fields = {}) {
  const {visits, inquiries, prep_changes, causes} = dtSample();
  return dtData({visits, inquiries, prep_changes, causes, ...fields});
}
// The clock is fixed for every harness: the windows and the short dates never depend on the day the check runs.
const DT_NOW = Date.UTC(2026, 11, 24, 3, 0);
function dtHarness(answers, now = DT_NOW) {
  const requests = [];
  let live = true;
  const model = vm.runInContext("hc", sandbox), previous = {patient: model.patient, scope: model.scope, actor: model.actor};
  Object.assign(model, {patient: 1, scope: "all", actor: 1});
  const realNow = vm.runInContext("Date.now", sandbox);
  vm.runInContext(`Date.now = () => ${now}`, sandbox);
  const read = (kind, params) => {
    requests.push({kind, params: {...params}});
    const next = answers.shift();
    return typeof next === "function" ? next() : next instanceof Error ? Promise.reject(next) : Promise.resolve({timeline: next});
  };
  const box = sandbox.drugTimeline(1, () => live, read);
  document.body.append(box);
  return {box, requests, leave: () => {
    live = false;
    box.remove();
    Object.assign(model, previous);
    sandbox.__dtNow = realNow;
    vm.runInContext("Date.now = __dtNow; delete globalThis.__dtNow", sandbox);
  }};
}
const key = (target, name) => {
  const event = new StubEvent("keydown", {bubbles: true, cancelable: true});
  event.key = name;
  target.dispatchEvent(event);
  return event;
};
// The press targets; each one's drawn fill (classes, words) is ``mark.fill``.
const marks = box => findAll(box, node => node.tagName === "button" && String(node.className).split(" ").includes("dt-mark"));
const kind = (mark, name) => String(mark.fill?.className || "").split(" ").includes(name);
const label = node => node.getAttribute("aria-label") || "";
// Short dates carry the year only outside the current year: expectations use the page's formatter on the fixed clock.
const day = date => {
  sandbox.__dtNow = vm.runInContext("Date.now", sandbox);
  vm.runInContext(`Date.now = () => ${DT_NOW}`, sandbox);
  try {return vm.runInContext("dayLabel", sandbox)(date);} finally {
    vm.runInContext("Date.now = __dtNow; delete globalThis.__dtNow", sandbox);
  }
};

async function checkDrugTimelineMaterialHasTheServersShape() {
  const sample = dtSample();
  const shape = object => Object.keys(object).sort().join(",");
  const shapes = list => new Set(list.map(shape));
  const lines = reply => reply.prescriptions.flatMap(rx => rx.lines);
  const parts = (reply, name) => reply.rows.flatMap(row => row[name]);
  const known = {lines: shapes([...lines(sample), ...SAMPLE.variants.lines]), prescriptions: shapes(sample.prescriptions),
    items: shapes(parts(sample, "items")), gaps: shapes(parts(sample, "gaps"))};
  for (const name of ["rows", "absences", "visits", "inquiries", "prep_changes", "causes", "links"]) known[name] = shapes(sample[name]);
  for (const data of [dtData(), dtMarked(), dtJoined()]) {
    assert.equal(shape(data), shape(sample), "the reply's own keys");
    const lists = {lines: lines(data), prescriptions: data.prescriptions.map(({...rx}) => rx), items: parts(data, "items"),
      gaps: parts(data, "gaps")};
    for (const name of ["rows", "absences", "visits", "inquiries", "prep_changes", "causes", "links"]) lists[name] = data[name];
    for (const [name, list] of Object.entries(lists)) {
      for (const entry of list) assert.ok(known[name].has(shape(entry)), `${name}: a shape the server never sends: ${shape(entry)}`);
    }
  }
}

async function checkDrugTimelineReadsOnlyWhenOpened() {
  const h = dtHarness([dtData()]);
  try {
    assert.equal(h.requests.length, 0, "the patient screen's first reads stay as they were");
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.deepEqual(h.requests.map(request => request.kind), ["hc/pharmacy/drug-timeline"]);
    assert.equal(h.requests[0].params.patient, 1);
    assert.ok(h.requests[0].params.from < h.requests[0].params.to);
  } finally {h.leave();}
}

async function checkDrugTimelineWordsCarryEveryMark() {
  const h = dtHarness([dtData()]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const all = marks(h.box);
    const bars = all.filter(node => kind(node, "dt-bar"));
    assert.equal(bars.length, 4);
    const changed = bars.find(node => kind(node, "dt-changed"));
    assert.equal(label(changed), `合成薬A錠、服用期間 ${day("2026-09-01")}〜${day("2026-09-19")}、1日量 2錠、処方元 合成医院、変更`);
    assert.equal(changed.dataset.from, "2026-09-01");
    assert.equal(changed.dataset.to, "2026-09-19");
    assert.ok(Number(changed.style["--span"]) > 0 && Number(changed.style["--from"]) > 0);
    const estimated = bars.find(node => kind(node, "dt-estimated"));
    assert.match(label(estimated), /交付日から数えた目安/);
    assert.match(estimated.fill.textContent, /1日量 1錠/);
    assert.match(bars.find(node => kind(node, "dt-temporary")).fill.textContent, /臨時/);
    const point = bars.find(node => kind(node, "dt-point"));
    assert.match(point.fill.textContent, /頓/);
    assert.equal(label(point), `合成頓服、処方日 ${day("2026-09-01")}、1回量 1錠 ／ 総量 5錠、処方元 合成医院、期間を数えない薬、この処方元で新しく出た薬`);
    const gap = all.find(node => kind(node, "dt-gap"));
    assert.equal(label(gap), `合成薬A錠、処方の記録が無い期間 ${day("2026-08-15")}〜${day("2026-08-31")}（17日間）・交付日から数えた目安を含む`);
    const text = content(h.box) + all.map(label).join("\n");
    assert.ok(!/中止|休薬/.test(text), "a gap never reads as a stop");
    assert.match(content(h.box), /取消し済みの処方 2件は含めていません。/);
    assert.ok(content(h.box).includes(`入院 ${day("2026-08-20")}〜${day("2026-08-25")}`));
    assert.equal(findAll(h.box, node => node.className === "dt-visit dt-visit-done").length, 2);
  } finally {h.leave();}
}

async function checkDrugTimelineKeysAndDetail() {
  const h = dtHarness([dtData()]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const all = marks(h.box);
    const stops = all.filter(node => node.tabIndex === 0);
    assert.equal(stops.length, 1, "one mark of the grid is in the tab order");
    const first = stops[0];
    assert.equal(first.dataset.start, "2026-08-01");
    key(first, "ArrowRight");
    assert.equal(document.activeElement.dataset.start, "2026-08-15", "the gap follows the first bar");
    key(document.activeElement, "End");
    assert.equal(document.activeElement.dataset.start, "2026-09-20");
    key(document.activeElement, "Home");
    assert.equal(document.activeElement, first);
    key(first, "ArrowDown");
    assert.match(label(document.activeElement), /^合成頓服/);
    assert.equal(all.filter(node => node.tabIndex === 0).length, 1);
    const target = all.find(node => kind(node, "dt-changed"));
    target.onclick();
    const detail = find(h.box, node => node.className === "dt-detail");
    assert.equal(document.activeElement, detail);
    assert.match(content(detail), /前回との違い[\s\S]*1日量 1錠 → 2錠/);
    assert.match(content(detail), /服用開始日と日数から計算/);
    assert.ok(button(detail, "この処方を開く"));
    key(detail, "Escape");
    assert.equal(document.activeElement, target, "Escape returns to the bar the detail came from");
    all.find(node => kind(node, "dt-gap")).onclick();
    assert.match(content(detail), /ほかの薬局での受け取りも同じように見えます/);
  } finally {h.leave();}
}

async function checkDrugTimelineEmptyAndFailed() {
  const never = dtHarness([dtData({rows: [], prescriptions: [], has_history: false, earlier_on: null, voided_count: 0})]);
  try {
    button(never.box, "年表を開く").onclick();
    await settle();
    assert.match(content(never.box), /処方の記録はまだありません。/);
    assert.ok(!button(never.box, "前の記録（2026年6月）を見る"));
  } finally {never.leave();}
  // No prescription in the window: its visits, inquiries and dispensing changes are still listed, as on paper,
  // with the inquiries it could not read.
  const quiet = dtHarness([dtMarked({rows: [], prescriptions: [], causes: [], inquiries_through: "2026-11-30"})]);
  try {
    button(quiet.box, "年表を開く").onclick();
    await settle();
    const events = find(quiet.box, node => node.className === "dt-events");
    assert.ok(events, "the events are listed without a prescription");
    assert.match(content(events), /実施した訪問・目的/);
    assert.match(content(events), /疑義照会・結果は未確定/);
    assert.match(content(events), /調剤方法の変更・BOX/);
    assert.ok(content(events).includes("の途中までを示しています。残りは「提案・照会」の一覧で確かめてください。"));
  } finally {quiet.leave();}
  const h = dtHarness([dtData({rows: [], prescriptions: []}), dtData(), new Error("合成の失敗"),
    dtData({from: "2025-07-01", to: "2026-06-30"})]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.match(content(h.box), /この期間に処方の記録は見つかりません。/);
    const back = button(h.box, "前の記録（2026年6月）を見る");
    back.onclick();
    await settle();
    assert.equal(h.requests[1].params.to, "2026-06-30");
    assert.equal(marks(h.box).length, 5);
    const span = find(h.box, node => node.tagName === "select");
    span.value = "month:12";
    span.onchange();
    await settle();
    assert.match(content(h.box), /年表を読み込めませんでした。[\s\S]*合成の失敗/);
    assert.equal(marks(h.box).length, 5, "the last timeline stays drawn");
    assert.equal(span.value, "month:6", "the period shown goes back to the one drawn");
    assert.equal(document.activeElement, span);
    await button(h.box, "もう一度読み込む").onclick();
    await settle();
    assert.deepEqual(h.requests[3].params, {patient: 1, from: "2025-07-01", to: "2026-06-30"},
      "the retry asks for the selected year, not the six months kept on screen");
    assert.equal(span.value, "month:12");
    assert.equal(content(h.box.querySelector(".dt-failure")), "");
  } finally {h.leave();}
}

async function checkDrugTimelineGapWithoutBars() {
  const gap = {from: "2026-06-15", to: "2026-12-31", days: 200, estimated: false};
  const empty = dtRow(DT_A, "合成薬A錠", [], {gaps: [gap]});
  const data = dtData({rows: [empty], prescriptions: [], visits: [], absences: [], voided_count: 0});
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const all = marks(h.box);
    assert.equal(all.length, 1);
    assert.ok(kind(all[0], "dt-gap"));
    assert.equal(all[0].dataset.from, data.from);
    assert.equal(all[0].dataset.to, data.to);
    assert.match(label(all[0]), /合成薬A錠、処方の記録が無い期間.*200日間/);
    assert.ok(button(h.box, "前の記録（2026年6月）を見る"));
    const date = find(h.box, node => node.tagName === "input" && node.type === "date");
    date.value = "2026-09-10";
    date.onchange();
    assert.match(content(h.box.querySelector(".dt-day-list")), /合成薬A錠　処方の記録が無い期間/);
    const paper = sandbox.dtPrintSheet({timeline: data, patient_name: "合成 花子", printed_on: "2026-12-24"}, 1);
    assert.match(content(paper), /合成薬A錠[\s\S]*記録なし/);
    assert.equal(paper.querySelector(".dt-gap").style["--span"], "100");
    assert.equal(paper.querySelector(".dt-bar"), null);
    const other = dtRow(DT_B, "合成薬B錠", [dtItem(11, 1, "2026-08-01", "2026-08-14", {drug_key: DT_B})]);
    assert.equal(sandbox.dtLinkAction({data: {rows: [empty, other]}}, other, other.items[0]).length, 0);
  } finally {h.leave();}
}

async function checkDrugTimelineDropsStaleAnswers() {
  let release;
  const slow = () => new Promise(resolve => {release = () => resolve({timeline: dtData()});});
  const h = dtHarness([slow, dtData({rows: [], prescriptions: []})]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    button(h.box, "次の期間").onclick();
    await settle();
    release();
    await settle();
    assert.equal(marks(h.box).length, 0, "an older answer never replaces a newer one");
  } finally {h.leave();}
  const gone = dtHarness([slow]);
  button(gone.box, "年表を開く").onclick();
  await settle();
  gone.leave();
  release();
  await settle();
  assert.equal(marks(gone.box).length, 0, "nothing is drawn after the patient changed");
}

// The visit's state is named by the shared words, which the server may replace.
async function checkDrugTimelineVisitWords() {
  const words = vm.runInContext("VISIT_STATUS", sandbox), before = words.done;
  words.done = "合成の語";
  const h = dtHarness([dtData()]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.ok(button(h.box, `${day("2026-08-25")} 合成の語の訪問を開く`));
  } finally {h.leave(); words.done = before;}
}
async function checkDrugTimelineDayAndViews() {
  const h = dtHarness([dtData()]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const input = find(h.box, node => node.tagName === "input" && node.type === "date");
    input.value = "2026-09-01";
    input.onchange();
    const dayList = find(h.box, node => node.className === "dt-day-list");
    assert.match(content(dayList), /服用期間がかかる薬[\s\S]*合成薬A錠　1日量 2錠/);
    assert.match(content(dayList), /期間を数えない薬（この日に処方）[\s\S]*合成頓服/);
    input.value = "2026-12-01";
    input.onchange();
    assert.match(content(dayList), /この日に服用期間がかかる薬の記録は見つかりません。/);
    const changes = find(h.box, node => node.className === "dt-changes");
    const entries = findAll(changes, node => node.className === "dt-change");
    assert.equal(entries.length, 1, "only the prescription with a change or a new drug is listed");
    assert.match(content(entries[0]), /合成薬A錠：変更 合成薬A錠（1日量 1錠 → 2錠）/);
    assert.match(content(entries[0]), /合成頓服：この処方元で新しく出た薬/);
    const visits = findAll(entries[0], node => node.tagName === "button" && node.textContent.endsWith("の訪問を開く"));
    assert.deepEqual(visits.map(node => node.textContent), [`${day("2026-08-25")} 実施の訪問を開く`, `${day("2026-09-10")} 実施の訪問を開く`]);
    // Nearness joins nothing: no cause is named until a pharmacist joins one, and without one signed in none is offered.
    assert.match(content(entries[0]), /きっかけとして結んだ訪問・照会はありません。/);
    assert.ok(!/原因/.test(content(changes)));
    assert.ok(!button(changes, "きっかけとして結ぶ"));
    assert.match(content(changes), /きっかけを結ぶ・外す操作は、薬剤師が常駐ログインして行います。/);
    const compare = find(h.box, node => node.className === "dt-compare");
    assert.match(content(compare), /この処方に記載なし/);
    assert.equal(h.requests.length, 1, "switching views reads nothing more");
  } finally {h.leave();}
}

// An issue date positions an undated schedule. It must never turn into a start, even on paper or in the day list.
async function checkDrugTimelineScheduleDates() {
  const issued = "2026-11-20", end = "2026-12-10", start = "2026-11-25", last = "2026-11-27";
  const a = "合成薬A錠", b = "合成薬B錠", long = vm.runInContext("longDay", sandbox);
  const missing = {mark: "unknown", start_unknown: true, derivation: null, confirmed: false};
  const data = dtData({prescriptions: [dtRx(11, issued, [dtLine(1, a, "1"), dtLine(2, b, "1")])], rows: [
    dtRow(DT_A, a, [dtItem(11, 1, issued, null, {...missing, reason: "schedule_uncertain", recorded_end: end,
      schedules: [{status: "confirmed", pattern: "daily", ends_on: end}]})]),
    dtRow(DT_B, b, [dtItem(11, 2, issued, null, {...missing, drug_key: DT_B, drug_name: b,
      reason: "schedule_unconfirmed", schedules: [{status: "unknown"}]})]),
  ]});
  const corrected = dtData({prescriptions: [dtRx(11, issued, [dtLine(1, a, "1", {started_on: start, days: 3}),
    dtLine(2, b, "1", {started_on: start})], {version: 2})],
    rows: [dtRow(DT_A, a, [dtItem(11, 1, start, last, {issued_on: issued, derivation: "schedule_calendar_days",
      schedules: [{status: "confirmed", pattern: "daily", starts_on: start, calendar_days: 3}]})]),
    dtRow(DT_B, b, [dtItem(11, 2, start, null, {issued_on: issued, mark: "unknown", drug_key: DT_B, drug_name: b,
      derivation: null, confirmed: false, reason: "schedule_unconfirmed", schedules: [{status: "unknown"}]})])]});
  const h = dtHarness([data, corrected]);
  const printed = timeline => findAll(sandbox.dtPrintSheet({timeline, patient_name: "合成 花子", printed_on: "2026-12-24"}, 1),
    node => node.className === "dt-print-drug").map(node => node.textContent);
  const onDay = date => {
    const input = h.box.querySelector(".dt-day").querySelector("input");
    input.value = date;
    input.onchange();
    return h.box.querySelector(".dt-day-list");
  };
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const [first, second] = marks(h.box);
    const unknown = `交付日 ${day(issued)}・服用開始日不明`, boundary = `記録上の終了日 ${day(end)}`;
    for (const mark of [first, second]) {
      assert.ok(kind(mark, "dt-unknown") && !kind(mark, "dt-period"));
      assert.equal(mark.fill.textContent, "交");
      assert.equal(mark.dataset.from, issued);
      assert.equal(mark.dataset.to, issued);
      assert.ok(label(mark).includes(unknown));
      assert.doesNotMatch(label(mark), /開始 |交付日から数えた目安|終わりの日を計算できません/);
    }
    assert.ok(label(first).includes(boundary));
    assert.match(label(second), /服用スケジュールが未確定/);
    assert.doesNotMatch(label(second), /終了日/);
    assert.deepEqual(printed(data), [`${unknown}・${boundary}`, `${unknown}・服用スケジュールが未確定です`]);
    const table = h.box.querySelector(".dt-compare-table");
    assert.ok(content(table).includes(`交付日 ${day(issued)}`));
    assert.ok(content(table).includes(`服用開始日不明・${boundary}`));
    assert.doesNotMatch(content(onDay("2026-11-19")), /合成薬/);
    assert.ok(content(onDay(issued)).includes(unknown));
    const dayList = onDay(end);
    assert.deepEqual(findAll(dayList, node => node.tagName === "h4").map(node => node.textContent), ["服用期間を特定できない薬"]);
    assert.doesNotMatch(content(dayList), /開始 /);
    const open = find(dayList, node => node.tagName === "button" && node.textContent.includes(boundary));
    open.onclick();
    const detail = h.box.querySelector(".dt-detail");
    assert.ok(content(detail).includes(`服用開始日不明・記録上の終了日 ${long(end)}`));
    assert.ok(content(detail).includes(`交付日 ${long(issued)}`));
    assert.doesNotMatch(content(detail), /開始 |終わりの日を計算できません/);
    const after = content(onDay("2026-12-11"));
    assert.doesNotMatch(after, /合成薬A/);
    assert.match(after, /合成薬B/);

    h.box.refresh();
    await settle();
    const [actual, pending] = marks(h.box), span = `${day(start)}〜${day(last)}`;
    assert.ok(kind(actual, "dt-short") && kind(actual, "dt-period"));
    assert.ok(label(actual).includes(`服用期間 ${span}`));
    assert.doesNotMatch(content(h.box), /服用開始日不明/);
    actual.onclick();
    assert.ok(content(h.box.querySelector(".dt-detail")).includes(`${span}（服用開始日と暦日数から計算）`));
    assert.ok(content(h.box.querySelector(".dt-compare-table")).includes(span));
    const pendingText = `開始 ${day(start)}・服用スケジュールが未確定です`;
    assert.ok(content(h.box.querySelector(".dt-compare-table")).includes(pendingText));
    assert.deepEqual(printed(corrected), [`服用期間 ${span}`, pendingText]);
    pending.onclick();
    assert.ok(content(h.box.querySelector(".dt-detail")).includes(`開始 ${long(start)}・服用スケジュールが未確定です`));
    assert.doesNotMatch(content(onDay(issued)), /合成薬/);
    assert.match(content(onDay(start)), /服用期間がかかる薬[\s\S]*合成薬A/);
    assert.equal(h.requests.length, 2);
  } finally {h.leave();}
}

// One server item can have several dosing marks. Neither its outer bounds nor the days
// between steps belong in the day list, the spoken label, the comparison or the printout.
async function checkDrugTimelineRecordedDosingDays() {
  const issued = "2028-02-26", leap = "2028-02-29", next = "2028-03-04", last = "2028-03-06";
  const a = "合成薬A錠", b = "合成薬B錠", c = "合成薬C錠";
  const quantity = amount => ({amount, unit: "錠", basis: "product", meaning: "single"});
  const step = (amount, timing, fields) => ({quantity: quantity(amount), per_day: 1, timings: [timing], ...fields});
  const dates = {status: "confirmed", pattern: "specific_dates", dates: [leap, next], dose_days: 2};
  const stages = {status: "confirmed", pattern: "titration", direction: "decrease", steps: [
    step("2", "morning", {starts_on: "2028-02-28", ends_on: leap, days: 2}),
    step("0.5", "evening", {starts_on: next, ends_on: last, days: 3}),
  ]};
  const entry = (position, name, start, end, schedules, extra = {}) => dtItem(11, position, start, end, {
    issued_on: issued, drug_key: [DT_A, DT_B, DT_C][position - 1], drug_name: name, schedules, ...extra});
  const data = dtData({from: "2027-10-01", to: "2028-03-31", today: "2028-03-02", visits: [], absences: [],
    prescriptions: [dtRx(11, issued, [dtLine(1, a, "1"), dtLine(2, b, "1"), dtLine(3, c, "1")])],
    rows: [dtRow(DT_A, a, [entry(1, a, leap, next, [dates], {derivation: "schedule_specific_dates", confirmed: false})]),
      dtRow(DT_B, b, [entry(2, b, "2028-02-28", last, [stages], {derivation: "schedule_titration_end"})]),
      dtRow(DT_C, c, [dtItem(11, 3, leap, last, {issued_on: issued, drug_key: DT_C, drug_name: c})])],
  });
  const ambiguous = {status: "confirmed", pattern: "titration", starts_on: leap, ends_on: last,
    steps: [step("2", "morning", {days: 2}), step("1/2", "evening", {days: 3})]};
  const other = {...data, rows: [
    dtRow(DT_A, a, [entry(1, a, leap, last, [ambiguous])]),
    dtRow(DT_B, b, [entry(2, b, leap, last, [{...ambiguous, pattern: "alternating",
      steps: [step("2", "morning"), step("1/2", "evening")]}])]),
    dtRow(DT_C, c, [entry(3, c, leap, last, [{...dates, timings: ["morning"], quantity: quantity("2")}],
      {daily_periods: [{start: leap, end: last, timings: ["evening"]}]})])]};
  const h = dtHarness([data, other], Date.UTC(2028, 2, 2, 3));
  const onDay = date => {
    const input = h.box.querySelector(".dt-day").querySelector("input");
    input.value = date;
    input.onchange();
    return h.box.querySelector(".dt-day-list");
  };
  const bounds = nodes => nodes.map(n => [n.dataset.from, n.dataset.to]);
  const print = timeline => sandbox.dtPrintSheet({timeline, patient_name: "合成患者", printed_on: "2028-03-02"}, 1);
  const periods = sheet => findAll(sheet, node => String(node.className).split(" ").includes("dt-period"));
  const expected = [[leap, leap], [next, next], ["2028-02-28", leap], [next, last], [leap, last]];
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const all = marks(h.box), [first, second, early, late] = all;
    assert.deepEqual(bounds(all), expected);
    assert.deepEqual(bounds(all.map(mark => mark.fill)), expected);
    assert.match(label(first), /指定日 2\/29.*服用期間は未確定/);
    assert.match(label(second), /指定日 3\/4/);
    assert.match(label(early), /第1段階.*朝.*1日1回.*1回 製剤量 2錠/);
    assert.match(label(late), /第2段階.*夕.*1回 製剤量 0.5錠/);
    assert.doesNotMatch(label(late), /1日量 1錠|第1段階/);
    key(first, "ArrowRight");
    assert.equal(document.activeElement, second);
    for (const date of ["2028-03-01", "2028-03-02", "2028-03-03"]) {
      const text = content(onDay(date));
      assert.doesNotMatch(text, /合成薬[AB]|休薬|記録が無い期間/);
      assert.match(text, /合成薬C錠/);
    }
    assert.match(content(onDay(leap)), /合成薬A錠.*指定日[\s\S]*合成薬B錠.*第1段階/);
    const list = onDay(next);
    assert.match(content(list), /合成薬A錠.*指定日[\s\S]*合成薬B錠.*第2段階.*0.5錠/);
    find(list, node => node.tagName === "button" && node.textContent.includes(b)).onclick();
    const detail = h.box.querySelector(".dt-detail");
    assert.match(content(detail), /選んだ日付[\s\S]*3\/4\(土\)〜3\/6\(月\)/);
    assert.equal(content(detail).split("第2段階").length, 2, "the selected step is explained once");
    assert.match(content(detail), /漸減[\s\S]*第1段階.*朝.*2錠[\s\S]*第2段階.*夕.*0.5錠/);
    key(detail, "Escape");
    assert.equal(document.activeElement, late);
    const sheet = print(data);
    assert.deepEqual(bounds(periods(sheet)), expected);
    assert.deepEqual(bounds(periods(print({...data, from: "2028-03-01", to: "2028-03-03"}))),
      [["2028-03-01", "2028-03-03"]], "clipping a sparse course never brings an earlier point into the window");
    for (const box of [sheet, h.box.querySelector(".dt-compare-table")]) {
      assert.match(content(box), /指定日.*2028-02-29・2028-03-04/);
      assert.match(content(box), /指示上の服用日数 2日/);
      assert.doesNotMatch(content(box), /実服用日数/);
      assert.match(content(box), /第1段階.*朝.*2錠[\s\S]*第2段階.*夕.*0.5錠/);
      assert.doesNotMatch(content(box), /2\/29\(火\)〜3\/4\(土\)|2\/28\(月\)〜3\/6\(月\)/);
    }
    h.box.refresh();
    await settle();
    const [undated, alternating, mixed] = marks(h.box);
    for (const mark of [undated, alternating]) {
      assert.ok(!kind(mark, "dt-period"));
      assert.equal(mark.dataset.from, mark.dataset.to);
      mark.onclick();
      const detail = h.box.querySelector(".dt-detail");
      assert.match(content(detail), /第1段階.*朝[\s\S]*第2段階.*夕.*1\/2錠/);
      assert.doesNotMatch(content(detail), /第[12]段階 開始/);
    }
    const reference = print(other);
    assert.deepEqual(bounds(periods(reference)), [[leap, last]]);
    assert.match(content(reference), /毎日.*夕/);
    for (const pattern of [{pattern: "every_other_day"}, {pattern: "weekdays", weekdays: ["mon", "wed"]},
      {pattern: "cycle", on_days: 2, off_days: 1, phase: "unknown"}]) {
      const rule = {status: "confirmed", starts_on: leap, ends_on: last, ...pattern};
      const sheet = print({...data, rows: [dtRow(DT_A, a, [entry(1, a, leap, last, [rule])])]});
      assert.equal(periods(sheet).length, 0, pattern.pattern);
      assert.match(content(sheet), /適用開始 2028-02-29.*適用終了 2028-03-06/);
    }
    const partial = {...stages, steps: [step("2", "morning", {ends_on: leap}), stages.steps[1]]};
    const unknown = print({...data, rows: [dtRow(DT_B, b, [entry(2, b, issued, null, [partial],
      {mark: "unknown", reason: "schedule_uncertain", start_unknown: true, recorded_end: last})])]});
    assert.equal(periods(unknown).length, 0);
    assert.match(content(unknown), /服用開始日不明[\s\S]*第1段階 終了 2028-02-29[\s\S]*第2段階 開始 2028-03-04/);
    assert.doesNotMatch(content(unknown), /第1段階 開始/);
    assert.match(label(mixed), /朝.*2錠/);
    const middle = content(onDay("2028-03-01"));
    assert.match(middle, /服用期間がかかる薬[\s\S]*合成薬C錠.*毎日.*夕/);
    assert.doesNotMatch(middle, /指定日|2錠|第[12]段階/);
    assert.match(middle, /服用日を特定できない薬[\s\S]*合成薬A錠[\s\S]*合成薬B錠/);
    assert.match(content(onDay(next)), /合成薬C錠.*指定日.*朝.*2錠/);
    assert.equal(h.requests.length, 2);
  } finally {h.leave();}
}

// Different timings on one line need their own bounds. A reference and a dosing mark may share a date.
async function checkDrugTimelineMixedTimings() {
  const issued = "2028-02-26", leap = "2028-02-29", end = "2028-03-02", next = "2028-03-04";
  const a = "合成薬A錠", b = "合成薬B錠", c = "合成薬C錠";
  const mornings = {status: "confirmed", pattern: "specific_dates", dates: [leap, next], timings: ["morning"]};
  const evenings = {status: "confirmed", pattern: "every_other_day", timings: ["evening"]};
  const quantity = {amount: "0.5", unit: "錠", basis: "product", meaning: "single"};
  const daily = {status: "confirmed", pattern: "daily", timings: ["evening"], start_basis: "first_dose", quantity};
  const course = (position, drug_key, drug_name, schedule, extra = {}) =>
    dtItem(11, position, leap, next, {issued_on: issued, drug_key, drug_name, schedules: [mornings, schedule], ...extra});
  const data = dtData({from: "2027-10-01", to: "2028-03-31", today: end, visits: [], absences: [],
    prescriptions: [dtRx(11, issued, [dtLine(1, a, "2"), dtLine(2, b, "2"), dtLine(3, c, "2")])],
    rows: [
      dtRow(DT_A, a, [course(1, DT_A, a, {...evenings, starts_on: leap, ends_on: next})]),
      dtRow(DT_B, b, [course(2, DT_B, b, daily, {daily_periods: [{start: leap, end, timings: ["evening"], quantity}]})]),
      dtRow(DT_C, c, [course(3, DT_C, c, {...evenings, calendar_days: 3, bounds: {start: leap, end}})]),
    ]});
  const h = dtHarness([data], Date.UTC(2028, 2, 2, 3));
  const onDay = day => {
    const input = h.box.querySelector(".dt-day").querySelector("input");
    input.value = day;
    input.onchange();
    return h.box.querySelector(".dt-day-list");
  };
  const print = timeline => sandbox.dtPrintSheet({timeline, patient_name: "合成患者", printed_on: end}, 1);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const hits = marks(h.box);
    assert.deepEqual(hits.map(hit => [hit.dataset.from, hit.dataset.to]),
      [[leap, leap], [next, next], [leap, end], [next, next], [leap, leap], [next, next]],
      "an unresolved instruction neither covers the intervening days nor obscures the adjacent press target");
    assert.match(label(hits[0]), /指定日.*朝/);
    assert.doesNotMatch(label(hits[0]), /夕/);
    const list = onDay(end);
    const [known, uncertain] = content(list).split("服用日を特定できない薬");
    assert.match(known, /服用期間がかかる薬[\s\S]*合成薬B錠.*毎日.*夕.*3\/2/);
    assert.match(known, /夕.*0\.5錠/);
    assert.doesNotMatch(known, /合成薬[AC]錠|朝|隔日/);
    assert.match(uncertain, /合成薬A錠.*夕.*隔日[\s\S]*合成薬C錠.*夕.*隔日/);
    assert.doesNotMatch(uncertain, /指定日|朝|合成薬B錠/);
    find(list, node => node.tagName === "button" && node.textContent.includes(a)).onclick();
    const detail = h.box.querySelector(".dt-detail");
    assert.match(content(detail), /服用日は原本で確認[\s\S]*指定日.*朝[\s\S]*隔日.*夕/);
    assert.doesNotMatch(content(detail), /選んだ日付/);
    key(detail, "Escape");
    assert.equal(document.activeElement, hits[0]);
    const one = content(onDay("2028-03-03"));
    assert.match(one, /服用日を特定できない薬[\s\S]*合成薬A錠.*夕.*隔日/);
    assert.doesNotMatch(one, /合成薬[BC]錠/);
    const [specified, other] = content(onDay(next)).split("服用日を特定できない薬");
    assert.match(specified, /合成薬A錠.*指定日.*朝[\s\S]*合成薬B錠.*指定日.*朝[\s\S]*合成薬C錠.*指定日.*朝/);
    assert.doesNotMatch(specified, /毎日|夕/);
    assert.match(other, /合成薬A錠.*夕.*隔日/);
    assert.doesNotMatch(other, /合成薬[BC]錠/);
    hits[2].onclick();
    const sheet = print(data);
    const printedName = findAll(sheet, node => node.className === "dt-print-drug")[1];
    const dailyBar = findAll(sheet, node => String(node.className).split(" ").includes("dt-period"))[2];
    assert.match(content(dailyBar), /毎日.*夕.*0\.5錠/);
    for (const box of [detail, h.box.querySelector(".dt-compare-table"), printedName]) {
      assert.equal(content(box).split("0.5錠").length, 2, "the derived daily dates must not repeat the dose");
      assert.match(content(box), /開始の根拠 初回服用[\s\S]*毎日.*夕.*2\/29\(火\)〜3\/2\(木\)/);
      assert.doesNotMatch(content(box), /毎日.*夕.*2\/29\(火\)〜3\/4\(土\)/);
    }
    const clipped = print({...data, from: "2028-03-03", to: "2028-03-03"});
    const marksInGap = findAll(clipped, node => String(node.className).split(" ").includes("dt-bar"));
    assert.equal(marksInGap.length, 1, "only A still has an unresolved instruction inside this window");
    assert.match(marksInGap[0].className, /\bdt-unknown\b/);
    assert.equal(h.requests.length, 1);
  } finally {h.leave();}
}

// Stage numbers refer to the original shared order. Quantities belonging to other timings
// and frequencies that cannot be split must never appear in a line's labels or its print entry.
async function checkDrugTimelineSharedSteps() {
  const issued = "2028-02-26", first = "2028-02-28", leap = "2028-02-29", later = "2028-03-04", last = "2028-03-06";
  const a = "合成薬A錠", b = "合成薬B錠", c = "合成薬C錠";
  const dose = amount => ({amount, unit: "錠", basis: "product", meaning: "single"});
  const excluded = {not_applicable: true};
  const early = {starts_on: first, ends_on: leap, timings: ["morning"], quantity: dose("2"), per_day: 1};
  const late = {starts_on: later, ends_on: last, timings: ["evening"], quantity: dose("0.5"), per_day: 1};
  const taper = {status: "confirmed", pattern: "titration", direction: "decrease"};
  const specified = {status: "confirmed", pattern: "specific_dates", dates: [leap, later],
    timings: ["morning"], quantity: dose("1"), per_day_unknown: true};
  const course = (position, drug_key, drug_name, rule, start = first, end = last) =>
    dtRow(drug_key, drug_name, [dtItem(11, position, start, end, {issued_on: issued, drug_key, drug_name, schedules: [rule]})]);
  const data = dtData({from: "2027-10-01", to: "2028-03-31", today: "2028-03-02", visits: [], absences: [],
    prescriptions: [dtRx(11, issued, [dtLine(1, a, "1"), dtLine(2, b, "1"), dtLine(3, c, "1")])],
    rows: [course(1, DT_A, a, {...taper, timings: ["morning"], steps: [early, excluded]}),
      course(2, DT_B, b, {...taper, timings: ["evening"], steps: [excluded, late]}),
      course(3, DT_C, c, specified, leap, later)]});
  const uncertain = {starts_on: first, ends_on: leap, quantity_unknown: true, per_day_unknown: true};
  const other = {...data, rows: [
    course(1, DT_A, a, {...taper, timings: ["morning"], steps: [uncertain, excluded]}),
    course(2, DT_B, b, {...taper, steps: [excluded, excluded]}),
    course(3, DT_C, c, {status: "confirmed", pattern: "alternating", steps: [excluded, {timings: ["evening"],
      quantity_unknown: true, per_day_unknown: true}]})]};
  const h = dtHarness([data, other], Date.UTC(2028, 2, 2, 3));
  const onDay = date => {
    const input = h.box.querySelector(".dt-day").querySelector("input");
    input.value = date;
    input.onchange();
    return content(h.box.querySelector(".dt-day-list"));
  };
  const printed = timeline => findAll(sandbox.dtPrintSheet({timeline, patient_name: "合成患者", printed_on: "2028-03-02"}, 1),
    node => node.className === "dt-print-drug").map(content);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const hits = marks(h.box);
    assert.deepEqual(hits.map(m => [m.dataset.from, m.dataset.to]), [[first, leap], [later, last], [leap, leap], [later, later]]);
    const printedLabels = printed(data);
    const compared = findAll(h.box.querySelector(".dt-compare-table"), node => node.tagName === "td").map(content);
    for (let i = 0; i < 3; i++) {
      hits[i].onclick();
      for (const text of [label(hits[i]), content(h.box.querySelector(".dt-detail")), compared[i], printedLabels[i]]) {
        if (i === 0) {
          assert.match(text, /第1段階.*朝.*2錠/);
          assert.doesNotMatch(text, /第2段階|夕|0\.5錠/);
        } else if (i === 1) {
          assert.match(text, /第2段階.*夕.*0\.5錠/);
          assert.doesNotMatch(text, /第1段階|朝|2錠/);
        } else {
          assert.match(text, /1回 製剤量 1錠[\s\S]*この薬の回数は原本で確認/);
          assert.doesNotMatch(text, /1日[12]回|夕/);
        }
      }
    }
    assert.doesNotMatch(onDay(leap), /合成薬B錠|夕|0\.5錠/);
    assert.doesNotMatch(onDay(later), /合成薬A錠|第1段階|2錠/);
    assert.doesNotMatch(onDay("2028-03-02"), /合成薬/);
    h.box.refresh();
    await settle();
    const [projected, unrelated, alternating] = printed(other);
    assert.match(projected, /第1段階.*この薬の用量・回数は原本で確認/);
    assert.doesNotMatch(projected, /第2段階|錠　1日|1日[12]回/);
    assert.match(unrelated, /この薬に該当する段階は原本で確認/);
    assert.doesNotMatch(unrelated, /第[12]段階/);
    assert.match(alternating, /第2段階.*夕.*用量・回数は原本で確認/);
    assert.doesNotMatch(alternating, /第1段階/);
    assert.match(onDay(leap), /合成薬A錠.*朝.*第1段階.*この薬の用量・回数は原本で確認/);
    assert.doesNotMatch(onDay(later), /合成薬[AB]錠/);
    assert.equal(h.requests.length, 2);
  } finally {h.leave();}
}


// The parent window includes another timing's stages. It cannot prolong a partial
// reference or decide on which day a later drug's issue mark is shown.
async function checkDrugTimelineLineWindows() {
  const issued = "2028-02-26", first = "2028-02-28", leap = "2028-02-29", later = "2028-03-04", last = "2028-03-06";
  const a = "合成薬A錠", b = "合成薬B錠", c = "合成薬C錠";
  const excluded = {not_applicable: true};
  const dose = amount => ({amount, unit: "錠", basis: "product", meaning: "single"});
  const taper = {status: "confirmed", pattern: "titration", starts_on: first, direction: "decrease"};
  const early = {ends_on: leap, timings: ["morning"], quantity: dose("2")};
  const late = {starts_on: later, ends_on: last, timings: ["evening"], quantity: dose("0.5")};
  const dates = {status: "confirmed", pattern: "specific_dates", dates: [leap, later],
    quantity_unknown: true, per_day_unknown: true};
  for (const february of [false, true]) {
    const morning = {...taper, ends_on: last, timings: ["morning"], bounds: {start: first, end: leap},
      steps: [february ? {...early, starts_on: first} : early, excluded]};
    const evening = {...taper, timings: ["evening"], bounds: {start: later, end: last}, steps: [excluded, late]};
    const data = dtData({from: february ? "2027-09-01" : "2027-10-01", to: february ? leap : "2028-03-31",
      today: february ? first : "2028-03-02", visits: [], absences: [],
      prescriptions: [dtRx(11, issued, [dtLine(1, a, "1"), dtLine(2, b, "1"), dtLine(3, c, "1")])],
      rows: [
        dtRow(DT_A, a, [dtItem(11, 1, first, last, {issued_on: issued, schedules: [morning]})]),
        dtRow(DT_B, b, [dtItem(11, 2, first, last, {issued_on: issued, drug_key: DT_B, drug_name: b,
          display_start: later, schedules: [evening]})]),
        dtRow(DT_C, c, [dtItem(11, 3, leap, later, {issued_on: issued, drug_key: DT_C, drug_name: c, schedules: [dates]})]),
      ]});
    const both = {...taper, timings: ["morning", "evening"], steps: [early, late], bounds: {start: first, end: last}};
    const combined = {...data, rows: [dtRow(DT_A, a, [dtItem(11, 1, first, last, {issued_on: issued, schedules: [both]})])]};
    const h = dtHarness([data, combined], february ? Date.UTC(2028, 1, 28, 3) : Date.UTC(2028, 2, 2, 3));
    const onDay = date => {
      const input = h.box.querySelector(".dt-day").querySelector("input");
      input.value = date;
      input.onchange();
      return h.box.querySelector(".dt-day-list");
    };
    try {
      button(h.box, "年表を開く").onclick();
      await settle();
      const [firstMark, secondMark, specified] = marks(h.box);
      const sheet = sandbox.dtPrintSheet({timeline: data, patient_name: "合成患者", printed_on: data.today}, 1);
      const printed = findAll(sheet, node => node.className === "dt-print-drug").map(content);
      if (february) {
        assert.ok(kind(secondMark, "dt-later"));
        assert.equal(secondMark.dataset.from, issued);
        assert.equal(secondMark.dataset.to, issued);
        assert.match(label(secondMark), /3月4日.*交付日 2\/26/);
        assert.match(printed[1], /2\/26.*交付・開始予定[\s\S]*第2段階 開始 2028-03-04/);
        assert.match(printed[1], /全段階の適用開始 2028-02-28/);
        const point = find(sheet, node => String(node.className).split(" ").includes("dt-later"));
        assert.equal(point.dataset.from, issued);
        assert.equal(point.dataset.to, issued);
        const list = onDay(issued);
        assert.match(content(list), /表示期間の後に服用を始める薬[\s\S]*合成薬B錠.*3月4日/);
        assert.doesNotMatch(content(list), /1日量/);
        find(list, node => node.tagName === "button" && node.textContent.includes(b)).onclick();
        const detail = h.box.querySelector(".dt-detail");
        assert.match(content(detail), /指示の適用開始 2028年3月4日[\s\S]*第2段階.*0\.5錠/);
        assert.doesNotMatch(content(detail), /第1段階/);
        key(detail, "Escape");
        assert.equal(document.activeElement, secondMark);
        assert.doesNotMatch(content(onDay(leap)), /合成薬B錠/);
      } else {
        assert.ok(!kind(firstMark, "dt-period"));
        assert.match(label(firstMark), /2\/28.*2\/29.*原本で確認/);
        assert.match(content(onDay(leap)), /服用日を特定できない薬[\s\S]*合成薬A錠/);
        assert.doesNotMatch(content(onDay("2028-03-01")), /合成薬|服用日を特定できない薬/);
        assert.doesNotMatch(content(onDay(later)), /合成薬A錠/);
        assert.equal(secondMark.dataset.from, later);
        assert.equal(secondMark.dataset.to, last);
        assert.doesNotMatch(content(onDay(issued)), /合成薬B錠/);
      }
      specified.onclick();
      const compared = findAll(h.box.querySelector(".dt-compare-table"), node => node.tagName === "td").map(content);
      for (const text of [label(specified), content(onDay(leap)), content(h.box.querySelector(".dt-detail")), compared[2], printed[2]]) {
        assert.match(text, /この薬の用量・回数は原本で確認/);
        assert.doesNotMatch(text, /1日2回|3錠/);
      }
      if (!february) {
        // A partial step and a fully dated one can also apply to the same line.
        h.box.refresh();
        await settle();
        assert.match(content(onDay(leap)), /合成薬A錠.*朝/);
        assert.doesNotMatch(content(onDay(leap)), /夕|0\.5錠/);
        assert.doesNotMatch(content(onDay("2028-03-01")), /合成薬/);
        assert.match(content(onDay(later)), /合成薬A錠.*第2段階.*夕.*0\.5錠/);
        assert.doesNotMatch(content(onDay(later)), /服用日を特定できない薬/);
      }
    } finally {h.leave();}
  }
}


// The calendar belongs to the whole taper, even when the first visible step starts
// later. A longer daily instruction must neither hide nor prolong the evening reference.
async function checkDrugTimelineCalendarBounds() {
  const first = "2028-02-28", later = "2028-03-04", end = "2028-03-06", last = "2028-03-12", issued = "2028-02-26";
  const dose = amount => ({amount, unit: "錠", basis: "product", meaning: "single"});
  const evening = {starts_on: later, timings: ["evening"], quantity: dose("0.5"), per_day: 1};
  const rule = {status: "confirmed", pattern: "titration", direction: "decrease", calendar_days: 8,
    timings: ["evening"], steps: [{not_applicable: true}, evening], bounds: {start: later, end}};
  const noon = {start: "2028-03-01", end: last, timings: ["noon"], quantity: dose("1.25"), per_day: 1};
  const daily = {status: "confirmed", pattern: "daily", starts_on: noon.start, ends_on: noon.end,
    timings: noon.timings, quantity: noon.quantity, per_day: 1};
  const a = "合成薬A錠", b = "合成薬B錠";
  const data = dtData({from: "2027-10-01", to: "2028-03-31", today: "2028-03-07", visits: [], absences: [],
    prescriptions: [dtRx(11, issued, [dtLine(1, a, "1"), dtLine(2, b, "2")])],
    rows: [
      // Even an older reply that restarted the calendar may not extend past the course.
      dtRow(DT_A, a, [dtItem(11, 1, first, end, {issued_on: issued, display_start: later,
        schedules: [{...rule, bounds: {start: later, end: "2028-03-11"}}]})]),
      dtRow(DT_B, b, [dtItem(11, 2, first, last, {issued_on: issued, drug_key: DT_B, drug_name: b,
        display_start: noon.start, schedules: [daily, rule], daily_periods: [noon]})]),
    ]});
  const mixed = data.rows[1].items[0];
  const outside = {...rule, bounds: {start: first, end}, steps: [{not_applicable: true}, {...evening, starts_on: "2028-03-09"}]};
  const disjoint = {...data, rows: [dtRow(DT_B, b, [{...mixed, schedules: [daily, outside]}])]};
  const h = dtHarness([data, disjoint], Date.UTC(2028, 2, 7, 3));
  const onDay = day => {
    const input = h.box.querySelector(".dt-day").querySelector("input");
    input.value = day;
    input.onchange();
    return h.box.querySelector(".dt-day-list");
  };
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const hits = marks(h.box);
    assert.deepEqual(hits.map(m => [m.dataset.from, m.dataset.to]), [[later, later], [noon.start, last]]);
    assert.ok(!kind(hits[0], "dt-period"));
    assert.match(label(hits[0]), /夕.*3\/4.*3\/6.*原本で確認/);
    assert.doesNotMatch(content(onDay("2028-03-03")), /合成薬A錠|夕|0\.5錠/);
    const list = onDay(end);
    assert.match(content(list), /昼.*1\.25錠[\s\S]*服用日を特定できない薬[\s\S]*合成薬A錠.*夕[\s\S]*合成薬B錠.*夕/);
    find(list, node => node.tagName === "button" && node.textContent.includes(a)).onclick();
    const detail = h.box.querySelector(".dt-detail");
    assert.match(content(detail), /3\/4.*3\/6.*原本で確認/);
    const sheet = sandbox.dtPrintSheet({timeline: data, patient_name: "合成患者", printed_on: data.today}, 1);
    const printed = findAll(sheet, node => node.className === "dt-print-drug").map(content);
    const compared = findAll(h.box.querySelector(".dt-compare-table"), node => node.tagName === "td").map(content);
    for (const text of [content(detail), ...printed, ...compared]) {
      assert.match(text, /全段階の暦日数 8日[\s\S]*第2段階 開始 2028-03-04 夕.*0\.5錠/);
      assert.doesNotMatch(text, /第1段階|朝|第2段階.*終了|3\/11/);
    }
    assert.doesNotMatch(content(detail), /昼|1\.25錠/);
    key(detail, "Escape");
    assert.equal(document.activeElement, hits[0]);
    for (const day of ["2028-03-07", "2028-03-11", last]) {
      const text = content(onDay(day));
      assert.match(text, /合成薬B錠.*毎日.*昼.*1\.25錠/);
      assert.doesNotMatch(text, /合成薬A錠|夕|0\.5錠|服用日を特定できない薬/);
    }
    assert.doesNotMatch(content(onDay("2028-03-13")), /合成薬/);
    h.box.refresh();
    await settle();
    for (const date of [end, "2028-03-09", last]) {
      const day = content(onDay(date));
      assert.match(day, /昼.*1\.25錠/);
      assert.doesNotMatch(day, /夕|0\.5錠|服用日を特定できない薬/);
    }
  } finally {h.leave();}
}


async function checkDrugTimelineSkippedSchedules() {
  const dates = {next: {correction: {adjusted_on: "2026-12-13"}}, runout: {correction: null}};
  const observed = {visit_id: 7, visit_date: "2026-11-22", remaining_days: 2, includes_visit_day: true, covers: "previous",
    skipped: {schedule_uncertain: 2, schedule_unconfirmed: 1}, dates: {next: "2026-12-11", runout: null}};
  const text = content(sandbox.supplyObserved(1, [{issued_on: "2026-11-20", institution: "合成医院", dates, observed}], () => {}));
  assert.match(text, /服用スケジュールから期間を特定できない　2件、服用スケジュールが未確定　1件/);
  assert.match(text, /残薬からは2026年12月11日.*補正は2026年12月13日/);
  assert.doesNotMatch(text, /undefined|schedule_/);
}

function checkScheduleForecastProvenance() {
  const expected = "2028-03-10", runout = "2028-03-05";
  const methods = {
    schedule_end: "服用スケジュールの終了日", schedule_specific_dates: "最後の指定日",
    schedule_titration_end: "漸増・漸減の最終段階の終了日", schedule_calendar_days: "服用開始日と暦日数から計算",
  };
  for (const [derivation, label] of Object.entries(methods)) {
    const basis = {issued_on: "2028-02-26", end: "2028-03-09", derivation, counted_without_days: 0};
    const first_runout = {date: runout, position: 1, drug_name: "合成薬", derivation};
    const nodes = sandbox.expectedNextNodes({expected, basis, first_runout});
    const details = nodes.find(node => node.tagName === "details");
    assert.ok(!details.open && content(details).includes(`（${label}）`));
    assert.ok(content(nodes.find(node => node.matches(".rx-early"))).includes(`合成薬（${label}）`));
    assert.doesNotMatch(nodes.map(content).join(" "), /計算外|交付日を代用|schedule_|undefined/);
    const route = sandbox.routeNeedText({runout, source: derivation, partial: false});
    assert.ok(route.includes(label));
    assert.doesNotMatch(route, /計算外|schedule_|undefined/);
    assert.ok(sandbox.dtPeriodDetail(dtItem(1, 1, "2028-02-29", basis.end, {derivation})).includes(label));
  }
  const basis = {end: "2028-03-09", derivation: "schedule_end", schedule_unconfirmed: 1, schedule_uncertain: 2};
  const notes = sandbox.expectedNextNodes({expected, basis}).filter(node => node.matches(".hc-caution"));
  assert.equal(notes.length, 2);
  assert.match(content(notes[0]), /服用スケジュールが未確定の1件は計算外/);
  assert.match(content(notes[1]), /服用スケジュールから期間を特定できない2件は計算外/);
  assert.match(sandbox.routeNeedText({runout, source: "schedule_end", partial: true, preferred_weekdays: "0,3"}),
    /服用スケジュールの終了日.*一部計算外.*月木曜/);
  assert.match(sandbox.routeNeedText({runout, source: "adjusted", partial: true}), /薬剤師の補正.*一部計算外/);
}

async function checkDrugTimelinePrintsOnlyWhatWasRecorded() {
  const h = dtHarness([dtData(), dtData({history_revision: "r2"})]);
  const originalPost = sandbox.hcPost, originalPreview = sandbox.showPrintPreview;
  const posts = [], previews = [];
  let answer = () => Promise.resolve({timeline: dtData(), patient_name: "合成 花子", printed_on: "2026-12-24"});
  sandbox.hcPost = (op, body) => {posts.push([op, body]); return answer();};
  sandbox.showPrintPreview = (title, trigger, ...parts) => {previews.push({title, trigger, parts}); return {};};
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.equal(posts.length, 0, "nothing is recorded before 印刷 is pressed");
    const print = button(h.box, "印刷");
    await print.onclick();
    await settle();
    assert.deepEqual(posts.map(([op, body]) => [op, body.patient, body.expected_revision]),
      [["pharmacy/drug-timeline.print", 1, "r1"]]);
    assert.equal(previews.length, 1);
    const sheet = previews[0].parts[0];
    assert.match(content(sheet), /合成 花子[\s\S]*期間[\s\S]*作成日/);
    assert.match(content(sheet), /印の説明/);
    assert.equal(findAll(sheet, node => node.tagName === "button").length, 0, "the paper has no controls");
    assert.equal(findAll(sheet, node => String(node.className).includes("dt-bar")).length, 4, "no drug is left out");
    answer = () => Promise.reject(Object.assign(new Error("合成"), {code: "version_conflict"}));
    await print.onclick();
    await settle();
    assert.equal(previews.length, 1, "a changed record stops the print");
    assert.match(content(h.box), /表示した後に処方・訪問・不在・照会・調剤方法・結んだ薬・きっかけの記録が変わったため、印刷を止めました。/);
    assert.equal(print.disabled, true);
    await print.onclick();
    assert.equal(posts.length, 2, "printing the same out-of-date history is blocked");
    await button(h.box, "もう一度読み込む").onclick();
    await settle();
    assert.equal(print.disabled, false);
    assert.equal(content(h.box.querySelector(".dt-print-problem")), "");
    answer = () => Promise.resolve({timeline: dtData({history_revision: "r2"}), patient_name: "合成 花子", printed_on: "2026-12-24"});
    await print.onclick();
    assert.equal(posts[2][1].expected_revision, "r2");
    assert.equal(previews.length, 2);
  } finally {
    sandbox.hcPost = originalPost;
    sandbox.showPrintPreview = originalPreview;
    h.leave();
  }
}

async function checkDrugTimelineDoesNotPrintAcrossReads() {
  for (const conflict of [false, true]) {
    let finishRead, finishPrint;
    const h = dtHarness([dtData(), () => new Promise(resolve => {
      finishRead = () => resolve({timeline: dtData({history_revision: "r2"})});
    })]);
    const originalPost = sandbox.hcPost, originalPreview = sandbox.showPrintPreview;
    let posts = 0, previews = 0;
    sandbox.hcPost = () => new Promise((resolve, reject) => {
      posts++;
      finishPrint = () => conflict ? reject(Object.assign(new Error("合成"), {code: "version_conflict"}))
        : resolve({timeline: dtData(), patient_name: "合成 花子", printed_on: "2026-12-24"});
    });
    sandbox.showPrintPreview = () => {previews++;};
    try {
      await button(h.box, "年表を開く").onclick();
      await settle();
      const print = button(h.box, "印刷");
      const pending = print.onclick();
      if (conflict) button(h.box, "前の期間").onclick();
      else h.box.refresh();
      assert.equal(print.disabled, true);
      if (conflict) {finishRead(); await settle();}
      finishPrint();
      await pending;
      assert.equal(previews, 0, "an older print response is discarded even before the new data arrives");
      assert.equal(content(h.box.querySelector(".dt-print-problem")), "");
      if (!conflict) {
        assert.equal(print.disabled, true);
        await print.onclick();
        assert.equal(posts, 1);
        finishRead();
        await settle();
      }
      assert.equal(print.disabled, false);
    } finally {
      sandbox.hcPost = originalPost;
      sandbox.showPrintPreview = originalPreview;
      h.leave();
    }
  }
}

async function checkDrugTimelineKeepsOpenInquiry() {
  const original = {reviewAction: sandbox.reviewAction, hcPost: sandbox.hcPost};
  let finish, discard = false, reviewed = 0;
  const h = dtHarness([dtMarked(), () => new Promise(resolve => {finish = () => resolve({timeline: dtMarked()});}), dtMarked()]);
  sandbox.reviewAction = async () => {reviewed++; return discard;};
  sandbox.hcPost = async () => {throw Object.assign(new Error("合成"), {code: "version_conflict"});};
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const body = h.box.querySelector(".dt-body"), print = button(h.box, "印刷");
    const read = button(h.box, "前の期間").onclick();
    const toggle = button(body, "疑義照会を開く");
    toggle.onclick();
    await settle();
    await button(body, "回答を記録").onclick();
    await settle();
    const input = body.querySelector("textarea");
    input.value = "入力中の合成回答";
    input.dispatchEvent(new StubEvent("input", {bubbles: true}));
    assert.ok(sandbox.hasEditors(body));
    finish();
    await read;
    assert.equal(body.querySelector("textarea"), input, "a read started before typing must keep the answer");
    assert.ok(button(body, "薬の年表の表示を更新する"));
    await toggle.onclick();
    assert.equal(reviewed, 1);
    assert.equal(body.querySelector("textarea"), input, "cancelling the close keeps this inquiry");
    await print.onclick();
    assert.equal(print.disabled, true);
    assert.ok(!body.inert, "a print conflict must not trap an open answer");
    h.box.refresh();
    await settle();
    assert.ok(!body.inert);
    assert.equal(h.requests.length, 2, "a save outside the timeline defers the read while editing");
    await button(body, "薬の年表の表示を更新する").onclick();
    assert.equal(body.querySelector("textarea"), input);
    assert.equal(input.value, "入力中の合成回答");
    discard = true;
    await button(body, "薬の年表の表示を更新する").onclick();
    await settle();
    assert.equal(body.querySelector("textarea"), null);
    assert.equal(h.requests.length, 3);
    assert.equal(print.disabled, false);
  } finally {Object.assign(sandbox, original); h.leave();}
}

async function checkDrugTimelinePrintStaysWithOperator() {
  const original = {hcPost: sandbox.hcPost, showPrintPreview: sandbox.showPrintPreview};
  const h = dtHarness([dtData()]);
  let finish, previews = 0;
  sandbox.hcPost = () => new Promise(resolve => {finish = () => resolve({timeline: dtData(),
    patient_name: "合成 花子", printed_on: "2026-12-24"});});
  sandbox.showPrintPreview = () => {previews++;};
  try {
    await button(h.box, "年表を開く").onclick();
    await settle();
    const pending = button(h.box, "印刷").onclick();
    vm.runInContext("hc.actor = 2", sandbox);
    finish();
    await pending;
    assert.equal(previews, 0, "an in-flight print belongs to the previous operator");
  } finally {Object.assign(sandbox, original); h.leave();}
}

// 「同じ薬の続き」: a joined row names each drug and the switch; only a pharmacist joins or removes, after review.
function dtJoined() {
  const base = dtData();
  const a = {drug_key: DT_A, drug_name: "合成薬A錠"}, b = {drug_key: DT_C, drug_name: "合成薬B錠"};
  return dtData({
    prescriptions: [dtRx(11, "2026-08-01", [dtLine(1, "合成薬A錠", "1")]),
      dtRx(12, "2026-09-01", [dtLine(1, "合成薬B錠", "2", {drug_code: "690000013"}), base.prescriptions[1].lines[1]])],
    rows: [
      dtRow(DT_A, "合成薬B錠", [dtItem(11, 1, "2026-08-01", "2026-08-14", a),
        dtItem(12, 1, "2026-09-01", "2026-09-14", {...b, comparison: "ok", compared_with: 11,
          switched_from: {key: DT_A, name: "合成薬A錠"}, changes: ["薬 合成薬A錠 → 合成薬B錠"]})],
      {members: [DT_A, DT_C], drug_code: "690000013"}),
      dtRow(DT_B, "合成頓服", [dtItem(12, 2, "2026-09-01", null, {drug_key: DT_B, drug_name: "合成頓服",
        mark: "point", line_kind: "prn", derivation: null})], {drug_code: "690000012"}),
    ],
    // Every live join is listed: one to a drug no effective prescription carries any more, one that made the row.
    links: [{link_id: 4, version: 1, created_by: 7, created_at: 1796990000, a: {key: DT_A, name: "合成薬A錠", found: true},
      b: {key: "code:mhlw_medicine:690000014", name: "合成薬C錠", found: false}},
    {link_id: 5, version: 1, created_by: 7, created_at: 1797000000, a: {key: DT_A, name: "合成薬A錠", found: true},
      b: {key: DT_C, name: "合成薬B錠", found: true}}],
  });
}

async function checkDrugTimelineJoinsAndRemovesDrugs() {
  const saved = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, dtCanLink: sandbox.dtCanLink};
  const posts = [], reviews = [];
  // The body is made in the page's realm: compare a plain copy.
  sandbox.hcPost = (op, body) => {posts.push([op, JSON.parse(JSON.stringify(body))]); return Promise.resolve({record: {}});};
  sandbox.reviewAction = async options => {
    reviews.push(options);
    const select = options.controls?.length ? find(options.controls[0], node => node.tagName === "select") : null;
    if (select) select.value = DT_B;
    return options.collect ? options.collect() : true;
  };
  sandbox.dtCanLink = () => true;
  try {
    const h = dtHarness([dtJoined(), dtJoined(), dtJoined()]);
    try {
      button(h.box, "年表を開く").onclick();
      await settle();
      const switched = marks(h.box).find(node => node.fill.textContent.includes("⇄切替"));
      assert.ok(switched, "the bar where the drug changes carries the switch in words");
      assert.match(label(switched), /^合成薬B錠、服用期間.*、切替$/);
      switched.onclick();
      const detail = find(h.box, node => node.className === "dt-detail");
      assert.match(content(detail), /切替[\s\S]*合成薬A錠 から切り替え/);
      await button(detail, "同じ薬の続きとして結ぶ").onclick();
      await settle();
      assert.equal(reviews[0].title, "同じ薬の続きとして結びますか？");
      assert.equal(reviews[0].fields[0][0], "患者");
      // Every drug the row already gathers is named before the join, so nothing is joined unseen.
      assert.equal(JSON.stringify(reviews[0].fields[2]), JSON.stringify(["この行にすでに結んだ薬", "合成薬A錠、合成薬B錠"]));
      const options = findAll(reviews[0].controls[0], node => node.tagName === "option").map(node => node.textContent);
      assert.deepEqual(options, ["選んでください", `合成頓服（最新の処方日 ${day("2026-09-01")}）`], "only the other rows, unranked");
      assert.deepEqual(posts, [["pharmacy/drug-link.create", {patient: 1, a: DT_C, b: DT_B,
        a_members: [DT_A, DT_C], b_members: [DT_B]}]], "the rows as confirmed are sent with the join");
      assert.equal(h.requests.length, 2, "the timeline is read again after a join");
      assert.equal(document.activeElement.textContent, "合成薬B錠", "focus returns to the joined row");
      const links = find(h.box, node => node.className === "dt-links");
      assert.match(content(links), /結んだ薬[\s\S]*合成薬A錠 ⇄ 合成薬C錠（合成薬C錠は有効な処方に見つかりません）/);
      const remove = button(links, "外す");
      assert.equal(remove.getAttribute("aria-label"), "合成薬A錠 と 合成薬C錠 の結びを外す");
      await remove.onclick();
      await settle();
      assert.equal(reviews[1].title, "結びを外しますか？");
      assert.deepEqual(posts[1], ["pharmacy/drug-link.remove", {id: 4, expected_version: 1}]);
      assert.equal(h.requests.length, 3);
    } finally {
      h.leave();
    }
    sandbox.dtCanLink = () => false;
    const other = dtHarness([dtJoined()]);
    try {
      button(other.box, "年表を開く").onclick();
      await settle();
      marks(other.box).find(node => node.fill.textContent.includes("⇄切替")).onclick();
      const detail = find(other.box, node => node.className === "dt-detail");
      assert.ok(!button(detail, "同じ薬の続きとして結ぶ"));
      assert.match(content(detail), /同じ薬の続きとして結ぶ操作は、薬剤師が常駐ログインして行います。/);
      const links = find(other.box, node => node.className === "dt-links");
      assert.ok(!button(links, "外す") && /結びを外す操作は、薬剤師が常駐ログインして行います。/.test(content(links)));
      assert.equal(posts.length, 2);
    } finally {
      other.leave();
    }
  } finally {
    Object.assign(sandbox, saved);
  }
}

// The fill keeps its true width and the server's lane; the press target is a separate element (on screen only).
async function checkDrugTimelineFillsKeepTheirWidthAndTheServersLane() {
  const data = dtData();
  data.rows[0].items[2].lane = 5;
  data.rows[0].lanes = 6;
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const temporary = marks(h.box).find(node => kind(node, "dt-temporary"));
    assert.equal(temporary.style["--lane"], "5");
    assert.equal(temporary.fill.style["--lane"], "5");
    assert.equal(temporary.fill.style["--span"], temporary.style["--span"], "the fill is as wide as its days");
    assert.equal(temporary.fill.getAttribute("aria-hidden"), "true");
    // Three days (9px at 375px) drop the side padding and the thick border; a fortnight keeps them.
    assert.ok(kind(temporary, "dt-short"));
    assert.ok(!kind(marks(h.box).find(node => kind(node, "dt-estimated")), "dt-short"));
    assert.ok(!kind(marks(h.box).find(node => kind(node, "dt-point")), "dt-short"), "a point keeps its least width");
    const track = find(h.box, node => node.className === "dt-row").children[1].children[0];
    assert.equal(track.style["--lanes"], "6", "the stack height is the server's lane count");
  } finally {h.leave();}
}

// Each bar of a joined row names its own drug (on paper too); an unconfirmed course and an unreadable comparison say so.
async function checkDrugTimelineNamesEachCourseAndItsState() {
  const data = dtJoined();
  data.rows[0].items[0].confirmed = false;
  data.rows[0].items[1] = {...data.rows[0].items[1], comparison: "unreadable", changes: null};
  const h = dtHarness([data]);
  const originalPost = sandbox.hcPost, originalPreview = sandbox.showPrintPreview, previews = [];
  sandbox.hcPost = () => Promise.resolve({timeline: data, patient_name: "合成 花子", printed_on: "2026-12-24"});
  sandbox.showPrintPreview = (title, trigger, ...parts) => {previews.push(parts[0]); return {};};
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const [older, newer] = marks(h.box).filter(node => kind(node, "dt-bar") && node.fill.textContent.includes("錠"));
    assert.match(older.fill.textContent, /^合成薬A錠 未確定/);
    assert.match(label(older), /^合成薬A錠、.*服用期間は未確定/);
    newer.onclick();
    const detail = find(h.box, node => node.className === "dt-detail");
    assert.match(content(detail), /用法を読めない行があるため、前回の処方と比べられません。/);
    assert.ok(!/違いはありません/.test(content(detail)));
    const input = find(h.box, node => node.tagName === "input" && node.type === "date");
    input.value = "2026-08-05";
    input.onchange();
    assert.match(content(find(h.box, node => node.className === "dt-day-list")), /合成薬A錠　1日量 1錠/);
    assert.ok(!/合成薬B錠/.test(content(find(h.box, node => node.className === "dt-day-list"))));
    await button(h.box, "印刷").onclick();
    await settle();
    assert.ok(findAll(previews[0], node => String(node.className).includes("dt-bar"))
      .some(node => node.textContent.startsWith("合成薬A錠")), "the paper names the drug of each bar");
  } finally {
    sandbox.hcPost = originalPost;
    sandbox.showPrintPreview = originalPreview;
    h.leave();
  }
}

// Joins stay listed and removable when no course is drawn; the voided count stays too.
async function checkDrugTimelineEmptyWindowStillListsJoins() {
  const saved = sandbox.dtCanLink;
  sandbox.dtCanLink = () => true;
  const h = dtHarness([dtData({rows: [], prescriptions: [], voided_count: 1, links: dtJoined().links})]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.match(content(h.box), /取消し済みの処方 1件は含めていません。/);
    const links = find(h.box, node => node.className === "dt-links");
    assert.ok(links && button(links, "外す"));
  } finally {
    sandbox.dtCanLink = saved;
    h.leave();
  }
}

// A saved, voided or corrected prescription redraws an open timeline; a closed one reads nothing.
async function checkDrugTimelineRedrawsAfterAPrescriptionChange() {
  const h = dtHarness([dtData(), dtData({rows: [], prescriptions: []})]);
  try {
    h.box.refresh();
    await settle();
    assert.equal(h.requests.length, 0);
    button(h.box, "年表を開く").onclick();
    await settle();
    h.box.refresh();
    await settle();
    assert.equal(h.requests.length, 2);
    assert.equal(marks(h.box).length, 0, "the voided course is gone from the open timeline");
  } finally {h.leave();}
}

// One press at a time, and a row changed since it was confirmed is sent back for another look.
async function checkDrugTimelineJoinIsPressedOnceAndRefusedWhenRowsChanged() {
  const saved = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, dtCanLink: sandbox.dtCanLink};
  let answer;
  const reviews = [];
  sandbox.dtCanLink = () => true;
  sandbox.reviewAction = options => {
    reviews.push(options);
    find(options.controls[0], node => node.tagName === "select").value = DT_B;
    return new Promise(resolve => {answer = () => resolve(options.collect());});
  };
  sandbox.hcPost = () => Promise.reject(Object.assign(new Error("合成"), {code: "version_conflict"}));
  const h = dtHarness([dtJoined()]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    marks(h.box).find(node => node.fill.textContent.includes("⇄切替")).onclick();
    const join = button(find(h.box, node => node.className === "dt-detail"), "同じ薬の続きとして結ぶ");
    const first = join.onclick();
    join.onclick();
    await settle();
    assert.equal(reviews.length, 1, "a second press while the review is open does nothing");
    answer();
    await first;
    await settle();
    assert.match(content(h.box), /確かめた後に、結んだ薬の記録が変わりました。/);
  } finally {
    Object.assign(sandbox, saved);
    h.leave();
  }
}


// The sample's own change is stripped so a check counts only the courses it adds.
function dtWithoutChanges(data) {
  for (const rx of data.prescriptions) rx.course_changes = [];
  for (const row of data.rows) for (const item of row.items) {
    item.changes = null; item.added = false; item.switched_from = null;
  }
  data.causes = [];
  return data;
}


// The day list separates the expansion's confirmed doses by slot from range inclusion: a rest day of an
// alternate-day course and a substituted start are never read as a confirmed plan (#1817).
async function checkDrugTimelineDayListsDosesBySlot() {
  const data = dtWithoutChanges(dtData({visits: [], inquiries: [], prep_changes: [], causes: []}));
  data.prescriptions.unshift(dtRx(10, "2026-06-28", [dtLine(1, "合成薬A錠", "1")]));
  const points = {};
  for (const d of ["2026-07-01", "2026-07-02", "2026-07-03"]) points[d] = [["morning", "dose"], ["evening", "dose"]];
  data.rows[0].items.unshift(dtItem(10, 1, "2026-07-01", "2026-07-03", {comparison: "ok", day_points: points}));
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const dayInput = find(h.box, node => node.tagName === "input" && node.getAttribute("type") === "date");
    dayInput.value = "2026-07-02";
    dayInput.onchange();
    const dayBox = find(h.box, node => String(node.className).split(" ").includes("dt-day"));
    const heads = findAll(dayBox, node => node.tagName === "h4").map(node => node.textContent);
    assert.ok(heads.includes("朝の服用の予定"), "the morning dose is its own section: " + heads.join(","));
    assert.ok(heads.includes("夕の服用の予定"), "the evening dose is its own section");
    assert.ok(!heads.includes("服用期間がかかる薬"), "a fully scheduled day is not repeated as range inclusion");
    dayInput.value = "2026-07-04";
    dayInput.onchange();
    assert.ok(content(dayBox).includes("この日に服用期間がかかる薬の記録は見つかりません。"), "outside the period nothing is listed");
  } finally {h.leave();}
}

// A rest day of an alternate-day course keeps the range inclusion but is never a confirmed dose,
// and a substituted start is not counted into the plan (#1817).
async function checkDrugTimelineDayRestsAndSubstitutedStartsAreNotPlans() {
  const data = dtWithoutChanges(dtData({visits: [], inquiries: [], prep_changes: [], causes: []}));
  data.prescriptions.unshift(dtRx(10, "2026-06-28", [dtLine(1, "合成薬A錠", "1")]), dtRx(14, "2026-06-28", [dtLine(2, "合成薬B錠", "1")]));
  const points = {"2026-07-01": [["morning", "dose"]], "2026-07-02": [["morning", "rest"]], "2026-07-03": [["morning", "dose"]]};
  data.rows[0].items.unshift(dtItem(10, 1, "2026-07-01", "2026-07-03", {comparison: "ok", day_points: points}));
  const row2 = dtRow(DT_B, "合成薬B錠", [dtItem(14, 1, "2026-07-01", "2026-07-03", {comparison: "ok", start_substituted: true,
    drug_key: DT_B, drug_name: "合成薬B錠",
    day_points: {"2026-07-01": [["morning", "dose"]], "2026-07-02": [["morning", "dose"]], "2026-07-03": [["morning", "dose"]]}})]);
  data.rows.push(row2);
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const dayInput = find(h.box, node => node.tagName === "input" && node.getAttribute("type") === "date");
    dayInput.value = "2026-07-02";
    dayInput.onchange();
    const dayBox = find(h.box, node => String(node.className).split(" ").includes("dt-day"));
    const heads = findAll(dayBox, node => node.tagName === "h4").map(node => node.textContent);
    assert.ok(!heads.includes("朝の服用の予定"), "the rest day has no confirmed morning dose");
    assert.ok(heads.includes("服用期間がかかる薬"), "the rest day stays range inclusion");
    assert.ok(!heads.includes("眠前の服用の予定") && !content(dayBox).includes("の服用の予定"),
      "the substituted start is never a confirmed plan");
    dayInput.value = "2026-07-01";
    dayInput.onchange();
    const heads2 = findAll(dayBox, node => node.tagName === "h4").map(node => node.textContent);
    assert.ok(heads2.includes("朝の服用の予定"), "the dosing day is a confirmed plan");
  } finally {h.leave();}
}

// Two changed courses are moved through one at a time from the change list: the buttons stop at both ends,
// the position is spoken, and each change opens the same detail the timeline mark opens (#1815).
async function checkDrugTimelineChangeNavigation() {
  const data = dtWithoutChanges(dtData({visits: [], inquiries: [], prep_changes: [], causes: []}));
  data.prescriptions.unshift(dtRx(10, "2026-06-28", [dtLine(1, "合成薬A錠", "1")]),
    dtRx(14, "2026-09-05", [dtLine(2, "合成薬A錠", "2")]));
  data.rows[0].items.unshift(dtItem(10, 1, "2026-07-01", "2026-07-14", {comparison: "ok", changes: ["六月の変更"]}),
    dtItem(14, 2, "2026-09-06", "2026-09-20", {comparison: "ok", changes: ["九月の変更"]}));
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const changes = find(h.box, node => node.className === "dt-changes");
    const nav = find(changes, node => String(node.className).split(" ").includes("dt-change-nav"));
    assert.ok(nav, "two changes have the navigation");
    const entries = findAll(changes, node => node.className === "dt-change");
    assert.equal(entries.length, 2);
    assert.ok(content(nav).includes("1 / 2 件目の変化"), "the position starts at the first");
    const back = button(nav, "前の変化へ"), next = button(nav, "次の変化へ");
    assert.equal(back.disabled, true, "no wrap at the start");
    assert.equal(next.disabled, false);
    next.onclick();
    assert.ok(content(nav).includes("2 / 2 件目の変化"), "moving speaks the new position");
    assert.equal(document.activeElement, entries[1], "the move focuses the next change in the list order");
    assert.equal(next.disabled, true, "no wrap at the end");
    back.onclick();
    assert.ok(content(nav).includes("1 / 2 件目の変化"));
    const jump = button(changes, "年表のこの場所を表示");
    assert.ok(jump, "a change reaches the timeline detail");
    jump.onclick();
    assert.ok(content(h.box).includes("九月の変更"), "the detail the mark opens is shown");
  } finally {h.leave();}
}

// One change or none has no navigation to press (#1815).
async function checkDrugTimelineChangeNavigationAbsentWhenNothingToMoveBetween() {
  const data = dtWithoutChanges(dtData({visits: [], inquiries: [], prep_changes: [], causes: []}));
  data.prescriptions.unshift(dtRx(10, "2026-06-28", [dtLine(1, "合成薬A錠", "1")]));
  data.rows[0].items.unshift(dtItem(10, 1, "2026-07-01", "2026-07-14", {comparison: "ok", changes: ["六月の変更"]}));
  const h = dtHarness([data, dtData({rows: [], prescriptions: [], causes: []})]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const changes = find(h.box, node => node.className === "dt-changes");
    assert.equal(findAll(changes, node => String(node.className).split(" ").includes("dt-change-nav")).length, 0,
      "a single change has no extra operation");
  } finally {h.leave();}
}

// A course drawn in the window is a column even when issued before it; visits just outside are listed, not drawn.
async function checkDrugTimelineWindowEdges() {
  const data = dtData({visits: [dtVisit(9, "2026-06-25", "done")]});
  data.prescriptions.unshift(dtRx(10, "2026-06-28", [dtLine(1, "合成薬A錠", "1")]));
  data.rows[0].items.unshift(dtItem(10, 1, "2026-07-01", "2026-07-14", {comparison: "ok", changes: ["合成の変更"]}));
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.equal(findAll(h.box, node => String(node.className).startsWith("dt-visit")).length, 0);
    const changes = find(h.box, node => node.className === "dt-changes");
    assert.ok(button(changes, `${day("2026-06-25")} 実施の訪問を開く`), "a visit just before the window is near");
    const compare = find(h.box, node => node.className === "dt-compare");
    assert.ok(content(compare).includes(day("2026-06-28")), "the course issued before the window is a column");
  } finally {h.leave();}
}

// Twenty drugs of twelve courses each (six months) are all drawn; none is left out.
async function checkDrugTimelineDrawsTwentyDrugs() {
  const prescriptions = [], rows = [];
  for (let n = 0; n < 12; n += 1) {
    const issued = `2026-${String(7 + Math.floor(n / 2)).padStart(2, "0")}-${n % 2 ? "15" : "01"}`;
    prescriptions.push(dtRx(100 + n, issued, Array.from({length: 20}, (_, d) => dtLine(d + 1, `合成薬${d}錠`, "1"))));
  }
  for (let d = 0; d < 20; d += 1) {
    rows.push(dtRow(`code:mhlw_medicine:69000001${d + 1}`, `合成薬${d}錠`, prescriptions.map(rx => dtItem(rx.prescription_id, d + 1, rx.issued_on,
      rx.issued_on.slice(0, 8) + (rx.issued_on.endsWith("01") ? "14" : "28"), {drug_key: `code:mhlw_medicine:69000001${d + 1}`, drug_name: `合成薬${d}錠`}))));
  }
  const h = dtHarness([dtData({prescriptions, rows})]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.equal(marks(h.box).filter(node => kind(node, "dt-bar")).length, 240);
    assert.equal(findAll(h.box, node => node.className === "dt-row").length, 20);
  } finally {h.leave();}
}

// A changed prescription holds the drawn timeline at once: it cannot be pressed or printed until it is read
// again, and a failed read says so outside it, with a retry that still works.
async function checkDrugTimelineIsHeldUntilReadAfterAChange() {
  const originalPost = sandbox.hcPost, posts = [];
  sandbox.hcPost = (...args) => {posts.push(args); return Promise.resolve({});};
  const h = dtHarness([dtData(), new Error("合成の失敗"), dtData({rows: [], prescriptions: []})]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const body = find(h.box, node => node.className === "dt-body");
    h.box.refresh();
    assert.equal(body.inert, true, "the old timeline is held as soon as the change is heard");
    assert.equal(body.getAttribute("aria-busy"), "true");
    await settle();
    assert.equal(body.inert, true, "a failed read keeps the old timeline held");
    const failure = find(h.box, node => node.className === "dt-failure");
    assert.match(content(failure), /処方が変わった後の年表を読み込めませんでした。/);
    await button(h.box, "印刷").onclick();
    await settle();
    assert.equal(posts.length, 0, "a held timeline is never printed");
    await button(failure, "もう一度読み込む").onclick();
    await settle();
    assert.equal(body.inert, false);
    assert.equal(content(failure), "");
    assert.equal(marks(h.box).length, 0, "the voided course is gone");
  } finally {
    sandbox.hcPost = originalPost;
    h.leave();
  }
}

// The prescription list tells the views beside it of a save at once, even while another editor holds the list.
async function checkPrescriptionSaveReachesTheTimelineWhileAnEditorIsOpen() {
  if (vm.runInContext("typeof rxHistory", sandbox) !== "function") return;
  const h = rxWorkspaceHarness();
  try {
    let heard = 0;
    const section = h.run("rxHistory")(1, () => true, () => {heard += 1;});
    document.body.append(section);
    await settle();
    // An unsaved editor elsewhere in the list: the list itself is not redrawn while it is open.
    const held = document.createElement("textarea");
    section.querySelector(".hc-section-body").append(held);
    h.run("trackEditor")(held, true, "合成の編集");
    await button(section, "手入力").onclick(); await settle();
    const form = section.querySelector(".rx-workspace");
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    h.type(form, "合成医院", form.querySelector('[name="institution"]'));
    await rxFillLine(h, form, rxElectronicLine("合成薬B", {days: 5}));
    h.type(form, "2026-12-20", form.querySelector('[name="start_all"]'));
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.equal(h.created().length, 1);
    assert.equal(heard, 1, "the save reached the timeline though the list was held");
    h.run("trackEditor")(held, false);
    section.remove();
  } finally {h.restore();}
}

// A prescription registered from a medication-notebook code reaches the timeline the same way a typed one does.
async function checkNotebookRegistrationReachesTheTimeline() {
  if (vm.runInContext("typeof rxHistory", sandbox) !== "function" || vm.runInContext("typeof rxScanEntry", sandbox) !== "function") return;
  const h = rxWorkspaceHarness();
  const saved = {openScan: sandbox.openScan, rxReadQueue: sandbox.rxReadQueue};
  try {
    let heard = 0, onDraft = null, afterSave = null;
    h.answers["hc/settings"] = {settings: {"pharmacy.read.enabled": {value: true}}};
    sandbox.openScan = (_patient, draft) => {
      onDraft = draft;
      const panel = document.createElement("section");
      panel.append(document.createElement("button"));
      return panel;
    };
    sandbox.rxReadQueue = (...args) => {afterSave = args[args.length - 1];};
    const section = h.run("rxHistory")(1, () => true, () => {heard += 1;});
    document.body.append(section);
    await settle();
    button(section, "QRを読む").onclick();
    onDraft(document.createElement("div"), [], () => {}, () => true);
    await afterSave({patient_id: 1, prescription_id: 50});
    await settle();
    assert.equal(heard, 1, "the notebook registration reached the timeline");
    section.remove();
  } finally {
    Object.assign(sandbox, saved);
    h.restore();
  }
}

// A line the server flagged as unreadable says so in the detail and the compare table, never its stored text.
async function checkDrugTimelineUnreadableUsageIsNamed() {
  const data = dtData();
  data.prescriptions[1].lines[0] = {...data.prescriptions[1].lines[0], usage: "合成の保存文", unreadable_direction: true};
  data.rows[0].items[1] = {...data.rows[0].items[1], changes: null, comparison: "unreadable"};
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    marks(h.box).find(node => node.dataset.start === "2026-09-01" && kind(node, "dt-period")).onclick();
    const detail = find(h.box, node => node.className === "dt-detail");
    assert.match(content(detail), /用法[\s\S]*用法を読み取れません/);
    assert.match(content(detail), /用法を読めない行があるため、前回の処方と比べられません。/);
    assert.ok(!content(detail).includes("合成の保存文"));
    const compare = find(h.box, node => node.className === "dt-compare");
    assert.match(content(compare), /用法を読み取れません/);
    assert.ok(!content(compare).includes("合成の保存文"));
  } finally {h.leave();}
}

// The compare view reads each column's lines by the drug they name, and a course issued in the window that
// starts after it is marked on its issue day.
async function checkDrugTimelineColumnsAndLinesFollowTheIssueDay() {
  const data = dtData();
  // Prescription 12 also carries 合成薬A錠 on a line whose bar is not among the drawn items.
  data.rows[0].items = data.rows[0].items.filter(item => item.prescription_id !== 12);
  data.prescriptions.push(dtRx(14, "2026-12-20", [dtLine(1, "合成薬A錠", "1", {started_on: "2027-01-05"})]));
  data.rows[0].items.push(dtItem(14, 1, "2027-01-05", "2027-01-18", {issued_on: "2026-12-20"}));
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const later = marks(h.box).find(node => kind(node, "dt-later"));
    assert.ok(later, "a course starting after the window is marked");
    assert.equal(later.dataset.start, "2026-12-20");
    assert.ok(later.fill.textContent.includes(`→${day("2027-01-05")}開始`));
    assert.match(label(later), /この期間の後に服用開始/);
    // The day list names it on its issue day, with its start, and opens the same detail.
    const input = find(h.box, node => node.tagName === "input" && node.type === "date");
    input.value = "2026-12-20";
    input.onchange();
    const dayList = find(h.box, node => node.className === "dt-day-list");
    const long = vm.runInContext("longDay", sandbox);
    assert.ok(content(dayList).includes("この日に交付し、表示期間の後に服用を始める薬"));
    assert.ok(find(dayList, node => node.tagName === "button" && node.textContent.startsWith("合成薬A錠")
      && node.textContent.includes(`（開始は${long("2027-01-05")}）`)));
    input.value = "2027-01-05";
    input.onchange();
    assert.ok(!content(dayList).includes("表示期間の後に服用を始める薬"));
    const compare = find(h.box, node => node.className === "dt-compare");
    const cells = findAll(compare, node => node.tagName === "tr").find(tr => tr.firstChild.textContent === "合成薬A錠");
    assert.match(content(cells), /2錠/, "the line of prescription 12 is read by its drug, not by a drawn bar");
  } finally {h.leave();}
}

// A press target stops at the next mark of its lane; the day list opens the same detail, for marks too close to press.
async function checkDrugTimelineTargetsStopAtTheNextMarkAndTheDayListOpensThem() {
  const h = dtHarness([dtData()]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const total = 184;  // 2026-07-01 to 2026-12-31
    const row = marks(h.box).filter(node => node.dataset.lane === "0" && /^合成薬A錠、/.test(label(node)))
      .sort((a, b) => a.dataset.from < b.dataset.from ? -1 : 1);
    assert.deepEqual(row.map(node => node.dataset.from), ["2026-08-01", "2026-08-15", "2026-09-01", "2026-09-20"]);
    // 8/1 to the gap from 8/15 is 14 days; 9/1 to 9/20 is 19 days; the last mark has no next one.
    assert.ok(Math.abs(Number(row[0].style["--room"]) - 14 / total * 100) < 1e-9);
    assert.ok(Math.abs(Number(row[2].style["--room"]) - 19 / total * 100) < 1e-9);
    assert.equal(row[3].style["--room"], undefined);
    const input = find(h.box, node => node.tagName === "input" && node.type === "date");
    input.value = "2026-09-01";
    input.onchange();
    const dayList = find(h.box, node => node.className === "dt-day-list");
    const open = find(dayList, node => node.tagName === "button" && node.textContent.startsWith("合成薬A錠　1日量 2錠"));
    assert.ok(open, "each drug in the day list is a button");
    open.onclick();
    const detail = find(h.box, node => node.className === "dt-detail");
    assert.match(content(detail), /合成薬A錠[\s\S]*前回との違い[\s\S]*1日量 1錠 → 2錠/);
    assert.equal(document.activeElement, detail, "the detail takes the focus");
    key(detail, "Escape");
    assert.equal(document.activeElement, row[2], "Escape returns to the mark whose detail it is");
    input.value = "2026-08-20";
    input.onchange();
    const gap = find(dayList, node => node.tagName === "button" && node.textContent.includes("処方の記録が無い期間"));
    assert.ok(gap, "a gap on that day is listed and opens its detail");
    gap.onclick();
    assert.match(content(detail), /この間の処方は記録にありません。/);
  } finally {h.leave();}
}

// The paper counts each drug row by its lanes or its name's wrapped lines, never shortening the name.
async function checkDrugTimelinePrintCountsWrappedNamesIntoTheSheets() {
  const answer = data => ({timeline: data, patient_name: "合成 花子", printed_on: "2026-12-24"});
  const note = sheet => content(sheet).includes("2枚以上になる場合があります");
  assert.ok(!note(sandbox.dtPrintSheet(answer(dtData()), 1)), "two short rows fit one sheet");
  const rows = (name, count) => Array.from({length: count}, (_, d) => dtRow(`name:${name}${d}`, `${name}${d}`,
    [dtItem(11, 1, "2026-08-01", "2026-08-14", {drug_key: `name:${name}${d}`, drug_name: `${name}${d}`})]));
  // Twenty one-line names (17px each) fit. Long names must wrap, never disappear.
  assert.ok(!note(sandbox.dtPrintSheet(answer(dtData({rows: rows("合成薬", 20)})), 1)));
  const long = "合成の長い名前の薬剤合成の長い名前の薬剤合成の長い名前の薬剤合成";
  const sheet = sandbox.dtPrintSheet(answer(dtData({rows: rows(long, 20)})), 1);
  assert.ok(note(sheet));
  assert.equal(findAll(sheet, node => node.tagName === "th" && node.textContent.startsWith(long)).length, 20, "no name is shortened");
  // A long reason wraps in the list: sixteen short entries fit beside twenty short rows, the same with reasons of
  // 200 characters do not.
  const changes = reason => Array.from({length: 16}, (_, d) => ({...dtSample().prep_changes[1],
    date: `2026-10-${String(d + 1).padStart(2, "0")}`, text: "BOX", reason}));
  assert.ok(!note(sandbox.dtPrintSheet(answer(dtData({rows: rows("合成薬", 20), prep_changes: changes("合成")})), 1)));
  const nine = Array.from({length: 20}, (_, d) => {
    const name = "合成薬の名前見本" + String.fromCharCode(0xff21 + d);
    return dtRow(`name:${name}`, name, [dtItem(11, 1, "2026-08-01", "2026-08-14", {drug_key: `name:${name}`, drug_name: name})]);
  });
  assert.ok(note(sandbox.dtPrintSheet(answer(dtData({rows: nine, prep_changes: changes("合成")})), 1)),
    "the 9em column includes padding and border, so nine full-width characters wrap");
  assert.ok(note(sandbox.dtPrintSheet(answer(dtData({rows: rows("合成薬", 20), prep_changes: changes("合成の理由".repeat(40))})), 1)));
  // A joined row names each drug's run under its name, by the days its bars are drawn on; the runs count as lines.
  const label = vm.runInContext("dayLabel", sandbox);
  const switched = dtRow(DT_B, "合成薬B錠", [dtItem(11, 1, "2026-08-01", "2026-08-14"),
    dtItem(12, 1, "2026-09-01", "2026-09-14", {drug_key: DT_B, drug_name: "合成薬B錠", switched_from: {key: DT_A, name: "合成薬A錠"}})],
  {members: [DT_A, DT_B]});
  const joined = sandbox.dtPrintSheet(answer(dtData({rows: [switched]})), 1);
  const head = find(joined, node => node.tagName === "th" && node.textContent.startsWith("合成薬B錠"));
  assert.deepEqual(findAll(head, node => node.className === "dt-print-drug").map(node => node.textContent),
    [`合成薬A錠 ${label("2026-08-01")}〜${label("2026-08-14")}`, `合成薬B錠 ${label("2026-09-01")}〜${label("2026-09-14")}`]);
  const separate = {...switched, items: [
    dtItem(10, 1, "2026-06-01", null, {mark: "unknown", derivation: null}),
    dtItem(11, 1, "2026-08-01", "2026-08-07"), dtItem(14, 1, "2026-08-20", "2026-08-26"),
    switched.items[1], dtItem(15, 1, "2027-01-05", "2027-01-18", {issued_on: "2026-12-20"}),
  ]};
  const courses = sandbox.dtPrintSheet(answer(dtData({rows: [separate]})), 1);
  assert.deepEqual(findAll(courses, node => node.className === "dt-print-drug").map(node => node.textContent), [
    `合成薬A錠 ${label("2026-06-01")}〜終わり不明`,
    `合成薬A錠 ${label("2026-08-01")}〜${label("2026-08-07")}`,
    `合成薬A錠 ${label("2026-08-20")}〜${label("2026-08-26")}`,
    `合成薬B錠 ${label("2026-09-01")}〜${label("2026-09-14")}`,
    `合成薬A錠 ${label("2026-12-20")}交付・開始予定 ${label("2027-01-05")}〜${label("2027-01-18")}`,
  ]);
  const plain = sandbox.dtPrintSheet(answer(dtData({rows: rows("合成薬", 1)})), 1);
  assert.equal(findAll(plain, node => node.className === "dt-print-drug").length, 0, "a row of one drug names nothing more");
  // Each run wraps to two lines (three when the dates carry the year): five such rows fit, nine do not, though
  // nine one-line rows would.
  const many = count => Array.from({length: count}, (_, d) => ({...switched, key: `${DT_B}${d}`}));
  assert.ok(!note(sandbox.dtPrintSheet(answer(dtData({rows: many(5)})), 1)));
  assert.ok(note(sandbox.dtPrintSheet(answer(dtData({rows: many(9)})), 1)));
}

const DT_PURPOSES = {"pharmacy.purpose.rx_change": "処方変更後の確認", "pharmacy.purpose.leftover": "残薬の確認と調整"};
function dtWithPurposes(work) {
  const model = vm.runInContext("hc", sandbox), meta = model.meta;
  model.meta = {...meta, purpose_labels: DT_PURPOSES};
  return work().finally(() => {model.meta = meta;});
}

async function checkDrugTimelineMarksCarryPurposeStateAndReason() {
  await dtWithPurposes(async () => {
    const h = dtHarness([dtMarked({prep_unreadable: 2})]);
    const originalPost = sandbox.hcPost, originalPreview = sandbox.showPrintPreview;
    const previews = [];
    sandbox.hcPost = () => Promise.resolve({timeline: dtMarked(), patient_name: "合成 花子", printed_on: "2026-12-24"});
    sandbox.showPrintPreview = (title, trigger, ...parts) => {previews.push(parts); return {};};
    try {
      button(h.box, "年表を開く").onclick();
      await settle();
      const context = findAll(h.box, node => String(node.className).startsWith("dt-visit"));
      const names = context.map(node => [node.textContent, label(node), node.getAttribute("role")]);
      assert.deepEqual(names, [
        ["訪", `実施した訪問 ${day("2026-09-10")}・処方変更後の確認`, "img"],
        ["訪", `実施した訪問 ${day("2026-08-25")}・目的は未記入`, "img"],
        ["予", `予定の訪問 ${day("2026-11-01")}・合成のメモ`, "img"],
        ["照", `${day("2026-08-28")} 疑義照会・結果は未確定・合成薬A錠`, "img"],
        ["提", `${day("2026-09-03")} 処方提案・結果確定（反映）・合成薬A錠`, "img"],
        ["調", `${day("2026-09-01")} 調剤方法の変更・一包化 朝・理由 合成の理由`, "img"],
        ["調", `${day("2026-07-15")} 調剤方法の変更・BOX・理由 理由の記録なし`, "img"]]);
      // Told apart by their letters and their border style, not only by colour.
      assert.ok(context.some(node => String(node.className).includes("dt-inquiry")) && context.some(node => String(node.className).includes("dt-prep")));
      const events = find(h.box, node => node.className === "dt-events");
      assert.match(content(events), /実施した訪問・目的 処方変更後の確認、残薬の確認と調整/);
      assert.match(content(events), /予定の訪問・目的 合成のメモ/);
      assert.match(content(events), /調剤方法の変更・一包化 朝・理由 合成の理由/);
      assert.match(content(events), /読み取れない処方が2件/);
      assert.match(content(events), /変化のきっかけ（薬剤師が結んだもの）[\s\S]*の処方 ← .*処方提案・結果確定（反映）.*（結んだ人 合成 薬剤師）/);
      const text = content(h.box) + context.map(label).join("\n");
      assert.ok(!/目的なし|中止|AI/.test(text));
      const legend = find(h.box, node => String(node.className).includes("dt-legend-box"));
      assert.match(content(legend), /照・提[\s\S]*疑義照会・処方提案[\s\S]*調[\s\S]*調剤方法が変わった日/);
      const input = find(h.box, node => node.tagName === "input" && node.type === "date");
      input.value = "2026-09-10";
      input.onchange();
      assert.match(content(find(h.box, node => node.className === "dt-day-list")),
        /この日の訪問・照会・調剤方法の変更[\s\S]*実施した訪問・目的 処方変更後の確認/);
      marks(h.box).find(node => kind(node, "dt-changed")).onclick();
      const detail = find(h.box, node => node.className === "dt-detail");
      assert.match(content(detail), /調剤方法の変更の理由[\s\S]*一包化 朝（理由 合成の理由）[\s\S]*変化のきっかけ[\s\S]*処方提案/);
      await button(h.box, "印刷").onclick();
      await settle();
      const sheet = previews[0][0];
      assert.match(content(sheet), /訪問・照会・調剤方法の変更[\s\S]*疑義照会・結果は未確定[\s\S]*処方変更後の確認/);
      assert.match(content(sheet), /照・提/);
    } finally {
      sandbox.hcPost = originalPost;
      sandbox.showPrintPreview = originalPreview;
      h.leave();
    }
  });
}

async function checkDrugTimelineSeparatesMissingLinesAndKeepsNewDrugChanges() {
  const data = dtData();
  const missing = "合成薬B錠：今回の処方に記載なし 1日量 1錠 合成用法夕";
  const prep = "今回の別包 2行目 合成頓服";
  data.prescriptions[1].course_changes = [missing];
  data.rows[1].items[0].changes = [prep];
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const changes = find(h.box, node => node.className === "dt-changes");
    assert.ok(content(changes).includes(missing));
    assert.ok(content(changes).includes(`合成頓服：この処方元で新しく出た薬、${prep}`));
    marks(h.box).find(node => kind(node, "dt-point")).onclick();
    const detail = content(find(h.box, node => node.className === "dt-detail"));
    assert.ok(detail.includes("前回の同じ処方元の処方にはない薬です。") && detail.includes(prep));
    assert.ok(detail.includes(missing));
  } finally {h.leave();}

  const only = dtData();
  only.prescriptions[1].course_changes = [missing];
  only.rows[0].items[1].changes = [];
  only.rows.pop();
  only.prescriptions[1].lines.pop();
  const single = dtHarness([only]);
  try {
    button(single.box, "年表を開く").onclick();
    await settle();
    const entry = find(single.box, node => node.className === "dt-change");
    assert.deepEqual(findAll(entry, node => node.tagName === "li").map(content), [missing]);
    assert.ok(!marks(single.box).some(node => kind(node, "dt-changed")));
  } finally {single.leave();}
}

// A text that reaches several drugs of one prescription (a preparation group they share) is listed once.
async function checkDrugTimelineListsAChangeSharedByTwoDrugsOnce() {
  const data = dtData();
  const shared = "調剤グループ1 一包化 合成薬A錠・合成薬B錠";
  const own = data.rows[0].items.find(item => item.prescription_id === 12);
  own.changes = [...(own.changes || []), shared];
  own.comparison = "ok";
  data.rows.push(dtRow(DT_C, "合成薬C錠", [dtItem(12, 3, "2026-09-01", "2026-09-14",
    {drug_key: DT_C, drug_name: "合成薬C錠", changes: [shared], comparison: "ok", compared_with: 11})], {drug_code: "690000013"}));
  const h = dtHarness([data]);
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const entry = findAll(find(h.box, node => node.className === "dt-changes"), node => node.className === "dt-change")
      .find(node => findAll(node, li => li.tagName === "li").length);
    const items = findAll(entry, node => node.tagName === "li").map(content);
    assert.equal(items.filter(text => text.includes(shared)).length, 1, items.join(" / "));
    assert.ok(!items.some(text => text.startsWith("合成薬C錠：")), "a drug whose every change is listed above is not listed again");
  } finally {h.leave();}
}

// More inquiries than one read returns: a change past the last day read never says it has no near inquiry, and
// reads its own near days on request.
async function checkDrugTimelineSaysWhereInquiriesWereCutAndReadsAChangesOwn() {
  await dtWithPurposes(async () => {
    const sample = dtSample();
    const data = dtMarked({inquiries_through: "2026-08-20", inquiries: sample.inquiries.filter(row => row.inquiry_id === 22)});
    const near = sample.inquiries.find(row => row.inquiry_id === 21);
    const h = dtHarness([data, () => Promise.resolve({day: "2026-09-01", inquiries: [near], inquiries_through: null})]);
    try {
      button(h.box, "年表を開く").onclick();
      await settle();
      const long = vm.runInContext("longDay", sandbox);
      const events = find(h.box, node => node.className === "dt-events");
      const warning = `照会・提案が多いため、${long("2026-08-20")}の途中までを示しています。残りは「提案・照会」の一覧で確かめてください。`;
      assert.ok(content(events).includes(warning));
      const sheet = sandbox.dtPrintSheet({timeline: data, patient_name: "合成 花子", printed_on: "2026-12-24"}, 1);
      assert.ok(content(sheet).includes(warning));
      const changes = find(h.box, node => node.className === "dt-changes");
      const entry = findAll(changes, node => node.className === "dt-change").find(node => content(node.firstChild).startsWith(long("2026-09-01")));
      assert.ok(!content(entry).includes("照会の記録は見つかりません"), "a cut span is never read as empty");
      assert.match(content(entry), /照会・提案が多いため、この回の前後14日の照会・提案は読み切れていません。/);
      assert.ok(!content(entry).includes("疑義照会・結果は未確定"));
      await button(entry, "この回の前後14日の照会・提案を読む").onclick();
      await settle();
      assert.deepEqual(h.requests[1], {kind: "hc/pharmacy/drug-timeline.inquiries", params: {patient: 1, day: "2026-09-01"}});
      const listed = find(entry, node => node.className === "dt-near-inquiries");
      assert.match(content(listed), /疑義照会・結果は未確定・合成薬A錠/);
      assert.match(content(entry), /前後14日の照会・提案をすべて読みました。/);
      assert.ok(!button(entry, "この回の前後14日の照会・提案を読む"), "nothing is left to read");
    } finally {h.leave();}
    const partial = dtHarness([data, () => Promise.resolve({day: "2026-09-01", inquiries: [near], inquiries_through: "2026-08-28"})]);
    try {
      button(partial.box, "年表を開く").onclick();
      await settle();
      const entry = find(partial.box, node => node.className === "dt-change");
      const read = "この回の前後14日の照会・提案を読む";
      await button(entry, read).onclick();
      await settle();
      const long = vm.runInContext("longDay", sandbox);
      assert.ok(content(entry).includes(`${long("2026-08-28")}の途中までを示しています。残りは「提案・照会」の一覧で確かめてください。`));
      assert.ok(content(entry).includes("疑義照会・結果は未確定・合成薬A錠"));
      assert.ok(!button(entry, read), "repeating the same read cannot fetch the rest");
    } finally {partial.leave();}
  });
}

async function checkDrugTimelineJoinsACauseOnlyWhenPicked() {
  const saved = {hcPost: sandbox.hcPost, reviewAction: sandbox.reviewAction, dtCanLink: sandbox.dtCanLink, setScreen: sandbox.setScreen};
  const posts = [], reviews = [], screens = [];
  let accept = false;
  sandbox.hcPost = (op, body) => {posts.push([op, JSON.parse(JSON.stringify(body))]); return Promise.resolve({record: {}});};
  sandbox.reviewAction = async options => {reviews.push(options); return accept;};
  sandbox.setScreen = (name, params) => {screens.push([name, JSON.parse(JSON.stringify(params))]);};
  sandbox.dtCanLink = () => true;
  await dtWithPurposes(async () => {
    const h = dtHarness([dtMarked(), dtMarked(), dtMarked()]);
    try {
      button(h.box, "年表を開く").onclick();
      await settle();
      const changes = find(h.box, node => node.className === "dt-changes");
      const entry = findAll(changes, node => node.className === "dt-change")[0];
      assert.match(content(entry), /近い日の訪問・照会（選んで結ぶまでは、きっかけになりません）/);
      // The joined inquiry is listed under 「きっかけ」 with who joined it, and is no longer a candidate.
      const joined = find(entry, node => String(node.className).includes("dt-cause"));
      assert.match(content(joined), /処方提案・結果確定（反映）.*（結んだ人 合成 薬剤師・/);
      const candidates = findAll(entry, node => node.className === "dt-candidate");
      const long = vm.runInContext("longDay", sandbox);
      assert.deepEqual(candidates.map(node => content(node.firstChild)), [`実施した訪問 ${long("2026-08-25")}・目的は未記入`,
        `実施した訪問 ${long("2026-09-10")}・処方変更後の確認`, `${long("2026-08-28")} 疑義照会・結果は未確定・合成薬A錠`]);
      assert.equal(posts.length, 0, "listing candidates joins nothing");
      const join = button(candidates[1], "きっかけとして結ぶ");
      assert.match(join.getAttribute("aria-label"), /処方変更後の確認 をこの処方のきっかけとして結ぶ$/);
      await join.onclick();
      await settle();
      assert.equal(posts.length, 0, "a review that is not accepted joins nothing");
      accept = true;
      await join.onclick();
      await settle();
      assert.equal(reviews[1].title, "きっかけとして結びますか？");
      assert.equal(reviews[1].fields[0][0], "患者");
      assert.deepEqual(posts, [["pharmacy/change-cause.create", {prescription_id: 12, expected_prescription_version: 2,
        visit_id: 7, expected_target_version: 1}]]);
      assert.equal(h.requests.length, 2, "the timeline is read again after a join");
      const after = findAll(find(h.box, node => node.className === "dt-changes"), node => node.className === "dt-change")[0];
      const inquiry = findAll(after, node => node.className === "dt-candidate")[2];
      await button(inquiry, "疑義照会を開く").onclick();
      const opened = find(inquiry, node => node.tagName === "details");
      assert.ok(opened && opened.open, "an inquiry opens in place");
      assert.match(content(opened), /合成の照会/);
      const cause = find(after, node => String(node.className).includes("dt-cause"));
      await button(cause, "外す").onclick();
      await settle();
      assert.equal(reviews[2].title, "きっかけから外しますか？");
      assert.deepEqual(posts[1], ["pharmacy/change-cause.remove", {id: 31, expected_version: 1}]);
      assert.equal(h.requests.length, 3);
      button(findAll(find(h.box, node => node.className === "dt-changes"), node => node.className === "dt-candidate")[1],
        `${day("2026-09-10")} 実施の訪問を開く`).onclick();
      assert.deepEqual(screens, [["patients", {patient: 1, tab: "visits", section: {visit: 7, date: "2026-09-10"}}]]);
    } finally {
      h.leave();
      Object.assign(sandbox, saved);
    }
  });
}

async function dtOpenChanges(box) {
  await button(box, "年表を開く").onclick();
  button(box, "変化のあった回").onclick();
  return box.querySelectorAll(".dt-change");
}

async function checkDrugTimelineProtectsNearInquiryEdits() {
  for (const [action, name] of [["回答を記録", "answer"], ["回答を訂正", "reason"], ["記録を取り消す", "reason"]]) {
    const data = dtMarked({inquiries_through: "2026-08-28"});
    const inquiry = data.inquiries.find(row => row.inquiry_id === 21);
    if (action === "回答を訂正") Object.assign(inquiry, {answered_at: "2026-09-01T09:30", answer: "合成の回答", answer_source: "合成医"});
    const reply = {day: "2026-09-01", inquiries: [inquiry], inquiries_through: null};
    let finish;
    const editor = rxWorkspaceHarness({pharmacist: true});
    const h = dtHarness([data, () => new Promise(resolve => {finish = resolve;}), () => Promise.resolve(reply)]);
    try {
      const [row] = await dtOpenChanges(h.box), list = row.querySelector(".dt-near-inquiries");
      const read = button(row, "この回の前後14日の照会・提案を読む"), open = button(list, "疑義照会を開く");
      const pending = read.onclick();
      await read.onclick();
      open.onclick();
      button(list, action).onclick();
      await settle();
      const input = list.querySelector(`[name="${name}"]`);
      input.value = "未保存の合成入力";
      input.dispatchEvent(new StubEvent("input", {bubbles: true}));
      if (action === "回答を訂正") button(list, action).onclick(); // Fold without discarding the correction.
      else input.focus();
      finish({...reply, inquiries: []});
      await pending;
      assert.ok(list.querySelector("form") === input.closest("form"), action + " must survive an empty late reply");
      assert.ok(sandbox.hasEditors(list));
      if (action !== "回答を訂正") assert.equal(document.activeElement, input);
      assert.match(content(row), /読み切れていません/);
      assert.match(content(row), /保留/);
      assert.ok(button(row, read.textContent) === read);
      await read.onclick();
      assert.equal(h.requests.length, 2, "no duplicate or new read over an unsaved edit");
      assert.equal(editor.reviews.length + editor.posts.length, 0);
      editor.review(() => false);
      await open.onclick();
      assert.equal(input.value, "未保存の合成入力");
      assert.ok(sandbox.hasEditors(list));
      editor.review(() => true);
      await open.onclick();
      assert.equal(editor.reviews.at(-1).accept, "入力を破棄して閉じる");
      assert.ok(!sandbox.hasEditors(list));
      read.focus();
      await read.onclick();
      assert.equal(h.requests.length, 3);
      assert.match(content(row), /すべて読みました/);
      assert.equal(document.activeElement, button(list, "疑義照会を開く"));
    } finally {h.leave(); editor.restore();}
  }
}

async function checkDrugTimelineReadsOnlyTheRequestedCandidates() {
  const data = dtMarked({inquiries_through: "2026-08-28"});
  // Another change on the very same day has the same inquiry among its candidates.
  const rx = data.prescriptions.find(row => row.prescription_id === 12);
  data.prescriptions.push({...rx, prescription_id: 10});
  const line = data.rows.find(row => row.items.some(item => item.prescription_id === 12 && item.changes?.length));
  line.items.push({...line.items.find(item => item.prescription_id === 12), prescription_id: 10, lane: line.lanes++});
  const reply = {day: rx.issued_on, inquiries: data.inquiries, inquiries_through: null};
  const editor = rxWorkspaceHarness(), h = dtHarness([data, new Error("合成の読取失敗"), () => Promise.resolve(reply)]);
  try {
    const [first, other] = await dtOpenChanges(h.box), list = first.querySelector(".dt-near-inquiries");
    const read = "この回の前後14日の照会・提案を読む";
    await button(first, read).onclick();
    button(list, "疑義照会を開く").onclick();
    button(list, "回答を記録").onclick();
    await settle();
    const input = list.querySelector("textarea");
    input.value = "合成の下書き";
    input.dispatchEvent(new StubEvent("input", {bubbles: true}));
    await button(first, "もう一度読み込む").onclick();
    assert.equal(h.requests.length, 2, "retry checks this list again before requesting");
    assert.equal(document.activeElement, button(first, read));
    const pending = button(other, read).onclick();
    input.focus();
    await pending;
    assert.match(content(other), /すべて読みました/);
    assert.equal(other.querySelector(".dt-near-inquiries").children.length, 2);
    assert.ok(sandbox.hasEditors(list));
    assert.equal(document.activeElement, input, "do not pull focus away from the other prescription");
    assert.equal(h.requests.length, 3);
  } finally {h.leave(); editor.restore();}
}

async function checkDrugTimelineExpiresNearReads() {
  const data = dtMarked({inquiries_through: "2026-08-28"}), answers = [data];
  const reply = {day: "2026-09-01", inquiries: data.inquiries, inquiries_through: null};
  const h = dtHarness(answers), model = vm.runInContext("hc", sandbox);
  const selectActor = actor => {
    model.actor = actor;
    for (const node of findAll(h.box, n => n.classList.contains("actor-restricted"))) node.refreshActor();
  };
  try {
    const [row] = await dtOpenChanges(h.box), more = row.querySelector(".dt-near-more");
    const read = button(more, "この回の前後14日の照会・提案を読む"), before = content(more);
    for (const change of ["operator", "patient", "range", "period"]) {
      for (const failed of [false, true]) {
        answers.push(failed ? new Error("合成の遅着") : () => Promise.resolve(reply));
        const pending = read.onclick();
        if (change === "operator") {selectActor(2); selectActor(1);}
        if (change === "patient") model.patient = 2;
        if (change === "range") model.scope = "mine";
        if (change === "period") {
          answers.push(new Error("合成の期間取得失敗"));
          await button(h.box, "前の期間").onclick();
        }
        await pending;
        assert.equal(content(more), before, change + " invalidates both success and failure");
        Object.assign(model, {patient: 1, scope: "all"});
      }
    }
    for (const wrong of [{day: "2026-09-02"}, {inquiries: [{...data.inquiries[0], patient_id: 2}]}]) {
      answers.push(() => Promise.resolve({...reply, ...wrong}));
      await read.onclick();
      assert.ok(button(more, "もう一度読み込む"));
    }
    selectActor(null);
    answers.push(() => Promise.resolve(reply));
    const pending = button(more, "もう一度読み込む").onclick();
    selectActor(1);
    button(h.box, "年表").onclick();
    const date = h.box.querySelector(".dt-day").querySelector("input");
    date.focus(); date.value = "2026-09-10"; date.onchange();
    await pending;
    assert.match(content(more), /すべて読みました/, "first choice of operator keeps the read");
    assert.equal(h.requests.at(-1).params.day, reply.day);
    assert.equal(document.activeElement, date);
    assert.ok(button(h.box.querySelector(".dt-failure"), "もう一度読み込む"), "the failed period has its own retry");
  } finally {h.leave();}
}

async function dtWithOperatorSelect(check) {
  // Install the real selector on a separate set of page controls. Keep startup navigation and polls out of the test.
  const editor = rxWorkspaceHarness(), {model, run} = editor, previous = {...model}, focus = document.activeElement;
  const state = run("state"), {onSelect, onSearch} = state, ids = new Map();
  const doc = Object.create(document);
  doc.body = document.createElement("body");
  doc.getElementById = id => {
    if (!ids.has(id)) ids.set(id, document.createElement(id === "hc-actor" ? "select" : "div"));
    return ids.get(id);
  };
  const noop = () => {};
  const stubs = {document: doc, loadSections: noop, loadScopeBar: () => true, watchScreenLinks: noop,
    installQuickCreate: noop, restoreScreenFromHash: noop, checkSnapshotGeneration: noop, startNotificationCenter: noop,
    updateAccountMenu: noop, chatCheckEpoch: noop, fail: error => {throw error;}};
  const saved = Object.fromEntries(Object.keys(stubs).map(name => [name, sandbox[name]]));
  try {
    Object.assign(sandbox, stubs);
    Object.assign(editor.answers, {session: {homecare: true, resident: false, user: null},
      "hc/meta": {...model.meta, write_level: "nonclinical_write"}, "hc/facilities": {items: []},
      "hc/staff": {items: [1, 2].map(staff_id => ({...model.staff[0], staff_id}))},
      "hc/visits": {items: [{patient_id: 1, visit_id: 11, visit_date: "2026-12-11"}]}});
    await sandbox.initHomecare();
    const actor = doc.getElementById("hc-actor");
    assert.ok(!actor.disabled);
    assert.deepEqual(actor.options.map(option => option.value), ["", "1", "2"]);
    await check(editor, value => {actor.value = value; return actor.onchange();});
  } finally {
    document.activeElement = focus;
    Object.assign(sandbox, saved);
    Object.assign(state, {onSelect, onSearch});
    for (const key of Object.keys(model)) if (!Object.hasOwn(previous, key)) delete model[key];
    Object.assign(model, previous);
    editor.restore();
  }
}

async function checkDrugTimelineAndResidualsOnActorSwitch() {
  await dtWithOperatorSelect(async (editor, select) => {
    const {model} = editor;
    for (const firstChoice of [false, true]) for (const failed of [false, true]) {
      const data = dtMarked({inquiries_through: "2026-08-28"});
      const reply = {day: "2026-09-01", inquiries: data.inquiries, inquiries_through: null};
      let deliver;
      const delayed = new Promise(resolve => {deliver = resolve;});
      const afterSwitch = async result => {
        await delayed;
        if (failed) throw Error("合成の遅着");
        return result;
      };
      const chart = dtHarness([data, () => afterSwitch(reply), () => Promise.resolve(reply)]);
      try {
        let reloaded = 0;
        const page = Object.assign(document.createElement("div"), {reloadForActor() {
          assert.equal(sandbox.hasEditors(page), false);
          reloaded++;
        }});
        Object.assign(model, {page, mode: "patients"});
        // The fake DOM's classList.add does not update the className used by querySelectorAll.
        assert.ok(chart.box.classList.contains("actor-restricted"));
        chart.box.className += " actor-restricted";
        const residual = await sandbox.residualChecks(1, () => {}, () => true), visit = residual.querySelector("select");
        const note = document.createElement("input");
        page.append(chart.box, residual, note);
        sandbox.document.body.append(page);
        if (firstChoice) await select("");
        const [row] = await dtOpenChanges(chart.box), more = row.querySelector(".dt-near-more"), before = content(more);
        const read = button(more, "この回の前後14日の照会・提案を読む"), near = read.onclick();
        editor.answers["hc/pharmacy/residuals"] = () => afterSwitch({check: {patient_id: 1, visit_id: 11, version: 7, state: "none"}});
        const start = editor.reads.length;
        visit.value = "11";
        const pending = visit.onchange();
        if (firstChoice) {await select("1"); assert.equal(visit.value, "11");}

        const other = sandbox.el("div", null, "actor-restricted");
        other.refreshActor = () => assert.fail("do not reload unrelated controls before the second decision");
        const entry = sandbox.rxEntry(rxPreviousRecord(), () => {}, "draft");
        page.append(other, entry);
        entry.open = true;
        entry.ontoggle();
        sandbox.trackEditor(note, true, "合成の入力");
        editor.review(() => false);
        await select("2");
        assert.equal(model.actor, 1);
        assert.equal(visit.value, "11", "declining the switch keeps the read");
        // A copy requested before the first prompt becomes a second unsaved draft while that prompt is open.
        const copying = button(entry, "下書きを作る").onclick(), count = editor.reviews.length;
        editor.review(async () => {
          if (editor.reviews.length === count + 1) {
            await copying;
            assert.equal(visit.value, "11", "the first decision has not committed the switch yet");
            return true;
          }
          assert.equal(model.actor, 1, "the earlier operator still owns the late copy");
          assert.equal(visit.value, "11", "a second decision may still cancel the switch");
          return false;
        });
        await select("2");
        assert.equal(editor.reviews.length, count + 2);
        assert.ok(sandbox.hasEditors(entry));
        assert.equal(model.actor, 1);
        assert.equal(reloaded, 0);
        assert.equal(visit.value, "11");
        editor.review(() => true);
        await select("2");
        assert.equal(model.actor, 2);
        assert.equal(reloaded, 1);
        assert.equal(visit.value, "", "expire the read after the operator change");
        if (!firstChoice) {
          other.remove();
          await button(entry, "内容").onclick();
          await select("1");
          visit.focus();
        }
        const active = document.activeElement;
        assert.ok(page.contains(active));
        deliver();
        await Promise.all([near, pending]);
        assert.equal(model.actor, firstChoice ? 2 : 1);
        assert.equal(document.activeElement, active);
        assert.match(content(residual), /訪問を選び直してください/);
        assert.equal(residual.querySelector("form"), null);
        assert.equal(content(more), before);
        assert.equal(chart.requests.length, 2);
        await read.onclick();
        assert.match(content(more), /すべて読みました/);
        assert.equal(chart.requests.length, 3);
        assert.equal(editor.reads.slice(start).filter(([path]) => path === "hc/pharmacy/residuals").length, 1);
        assert.equal(editor.posts.length, 0);
      } finally {chart.leave();}
    }
  });
}

// #1813: the shared axis geometry keeps every edge finite -- no zero-width, negative or NaN ratio --
// across same-day, year-crossing, leap-day, month-end, single-day-overlap, fully-outside and reversed input.
// Moments never enter this geometry: the axis places inclusive calendar dates only, and a day-precision
// record is not a midnight moment, so the two cannot be mixed here by mistake.
function checkTimeAxisSharedGeometry() {
  const place = vm.runInContext("axisPlace", sandbox);
  const inside = vm.runInContext("axisInside", sandbox);
  const ratios = vm.runInContext("axisRatios", sandbox);
  const days = vm.runInContext("axisDayCount", sandbox);
  const clip = vm.runInContext("axisClipRange", sandbox);
  const view = {from: "2026-12-15", to: "2027-01-14"};
  for (const [start, end] of [["2027-01-14", "2027-01-14"], ["2026-12-31", "2027-01-01"], ["2026-12-15", "2027-01-14"],
      ["2026-12-01", "2026-12-31"], ["2026-12-20", "2027-01-05"]]) {
    const placed = place(view, start, end);
    assert.ok(placed, `${start}..${end}`);
    for (const key of ["from", "span"]) assert.ok(Number.isFinite(placed[key]) && placed[key] >= 0, `${key} of ${start}..${end}`);
    assert.ok(placed.span > 0, `span of ${start}..${end}`);
  }
  // A year-crossing range counts both endpoint days, never one.
  assert.equal(days("2026-12-31", "2027-01-01"), 2);
  // 2028 is a leap year: its February has 29 days and a one-day range on 2/29 spans exactly one of them.
  const leap = {from: "2028-02-01", to: "2028-02-29"};
  assert.equal(days("2028-02-01", "2028-02-29"), 29);
  const onLeap = place(leap, "2028-02-29", "2028-02-29");
  assert.equal(onLeap.first, "2028-02-29");
  assert.ok(Math.abs(onLeap.span - 100 / 29) < 1e-9, "one day of 29");
  // Month-end clipping: a band crossing the window end continues after it and clips exactly at the edge.
  const band = place(view, "2027-01-10", "2027-02-10");
  assert.equal(band.last, "2027-01-14");
  assert.equal(band.continues.before, false);
  assert.equal(band.continues.after, true);
  const prior = place(view, "2026-11-01", "2026-12-20");
  assert.equal(prior.first, "2026-12-15");
  assert.equal(prior.continues.before, true);
  assert.equal(prior.continues.after, false);
  // A single overlapping day is inside; fully outside and reversed ranges are not.
  assert.equal(inside(view, "2026-12-15", "2026-12-15"), true);
  assert.equal(place(view, "2027-02-01", "2027-02-10"), null);
  assert.equal(place(view, "2026-11-01", "2026-11-30"), null);
  assert.equal(inside(view, "2027-01-05", "2027-01-01"), false);
  // The edge geometry alone still yields finite ratios for the open-ended input callers place unconditionally.
  const edges = clip(view, "2026-12-20", null);
  assert.equal(edges.first, "2026-12-20");
  assert.equal(edges.last, "2026-12-20");
  const ratio = ratios(view, edges.first, edges.last);
  assert.ok(Number.isFinite(ratio.from) && Number.isFinite(ratio.span) && ratio.span > 0);
}

// --- #1814. Day-count windows: the anchor, the move, the reuse and the reversed input ---
async function checkDrugTimelineDayWindowSpans() {
  const win7 = vm.runInContext("axisDayWindow", sandbox);
  const shiftWin = vm.runInContext("axisShiftWindow", sandbox);
  const validWin = vm.runInContext("axisValidWindow", sandbox);
  const place = vm.runInContext("axisPlace", sandbox);
  const ratios = vm.runInContext("axisRatios", sandbox);
  const long = vm.runInContext("longDay", sandbox);
  // Windows cross the sandbox boundary, so compare their days rather than the object itself.
  const eq = (got, from, to) => {assert.equal(got.from, from); assert.equal(got.to, to);};
  // The chosen day keeps floor((count-1)/2) days before it: 7 days around 1/10 are 1/7〜1/13.
  eq(win7("2027-01-10", 7), "2027-01-07", "2027-01-13");
  eq(win7("2027-01-10", 14), "2027-01-04", "2027-01-17");
  eq(win7("2027-01-10", 28), "2026-12-28", "2027-01-24");
  // The year end, a leap February and an anchor on the first day of the year all stay exact.
  eq(win7("2027-01-02", 7), "2026-12-30", "2027-01-05");
  eq(win7("2028-02-28", 7), "2028-02-25", "2028-03-02");
  eq(win7("2027-12-31", 7), "2027-12-28", "2028-01-03");
  // Moving shifts both edges by exactly the count: next of 1/7〜1/13 is 1/14〜1/20.
  eq(shiftWin({from: "2027-01-07", to: "2027-01-13"}, 1, 7), "2027-01-14", "2027-01-20");
  eq(shiftWin({from: "2027-01-07", to: "2027-01-13"}, -1, 7), "2026-12-31", "2027-01-06");
  // A reversed window is invalid, and it is a separate case from a reversed target range.
  assert.ok(!validWin({from: "2026-01-11", to: "2026-01-10"}), "reversed window");
  assert.ok(validWin({from: "2026-01-10", to: "2026-01-11"}), "sound window");
  const reversed = {from: "2026-01-11", to: "2026-01-10"};
  assert.equal(place(reversed, "2026-01-01", "2026-01-15"), null, "a reversed window holds no days");
  assert.equal(place({from: "2026-01-01", to: "2026-01-31"}, "2026-01-15", "2026-01-01"), null, "a reversed target never overlaps");
  // Geometry on a reversed window still cannot yield NaN or infinite ratios.
  const odd = ratios(reversed, "2026-01-01", "2026-01-15");
  assert.ok(Number.isFinite(odd.from) && Number.isFinite(odd.span), "finite ratios on a reversed window");
  // A sound one-day window is 100%.
  assert.equal(ratios({from: "2026-01-10", to: "2026-01-10"}, "2026-01-10", "2026-01-10").span, 100);

  const spanned = () => {
    const data = dtData();
    // A course still running in November, so the narrowed windows have bars of their own.
    for (const row of data.rows) for (const item of row.items) {
      if (item.mark === "period" && item.end === "2026-09-19") item.end = "2026-11-15";
    }
    return data;
  };
  const h = dtHarness(Array.from({length: 8}, spanned));
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    assert.equal(h.requests.length, 1);
    assert.deepEqual(h.requests[0].params, {patient: 1, from: "2026-07-01", to: "2026-12-31"});
    const rangeOf = () => find(h.box, node => node.className === "dt-range")?.textContent || "";
    const span = find(h.box, node => node.tagName === "select");
    const date = find(h.box, node => node.tagName === "input" && node.type === "date");
    // Choosing a day inside the shown range, then a day-count window centers on that day.
    date.value = "2026-11-10";
    date.onchange();
    span.value = "day:7";
    span.onchange();
    await settle();
    assert.equal(rangeOf(), `${long("2026-11-07")}〜${long("2026-11-13")}`, "7日は選択日を挟む");
    assert.equal(h.requests.length, 1, "the wider read already covers the narrower window: nothing is read again");
    assert.ok(marks(h.box).length > 0, "the narrower window is cut out of the wider answer, bars and all");
    // Next moves both edges by the count itself, never re-centered on the anchor.
    button(h.box, "次の期間").onclick();
    await settle();
    assert.equal(rangeOf(), `${long("2026-11-14")}〜${long("2026-11-20")}`, "next of 11/7〜11/13 is 11/14〜11/20");
    // Re-selecting the same period reads nothing again.
    span.value = "day:7";
    span.onchange();
    await settle();
    assert.equal(h.requests.length, 1, "re-selecting the same period reads nothing");
    // Round trip 7日→28日→6か月 with the chosen day kept: the wider answers come from the copy already read.
    span.value = "day:28";
    span.onchange();
    await settle();
    assert.equal(rangeOf(), `${long("2026-10-28")}〜${long("2026-11-24")}`, "28日は選択日を挟む");
    assert.equal(h.requests.length, 1, "28日は取得済みの範囲で足りる");
    span.value = "month:6";
    span.onchange();
    await settle();
    assert.equal(rangeOf(), `${long("2026-07-01")}〜${long("2026-12-31")}`, "6か月に戻る");
    assert.equal(h.requests.length, 1, "6か月も重複して読まない");
    const kept = find(h.box, node => node.tagName === "input" && node.type === "date");
    assert.equal(kept.value, "2026-11-10", "the chosen day survives the round trip");
    // Moving past the copied range reads exactly the window asked for, no wider.
    span.value = "day:7";
    span.onchange();
    await settle();
    for (let step = 0; step < 7; step++) {
      button(h.box, "次の期間").onclick();
      await settle();
    }
    assert.equal(h.requests.length, 2, "one read once the window leaves the copied range");
    assert.deepEqual(h.requests[1].params, {patient: 1, from: "2026-12-26", to: "2027-01-01"}, "移動した窓だけを読む");
    assert.equal(rangeOf(), `${long("2026-12-26")}〜${long("2027-01-01")}`);
  } finally {h.leave();}
}



// --- #1816. 患者・職員の切替と二重クリック: 旧版の印刷0、遅延応答の破棄 ---
async function checkDrugTimelinePrintDropsStaleTargets() {
  let finishPrint, finishRead;
  const h = dtHarness([() => new Promise(resolve => {finishRead = () => resolve({timeline: dtData()});}), dtData()]);
  const originalPost = sandbox.hcPost, originalPreview = sandbox.showPrintPreview;
  const posts = [];
  let previews = 0;
  sandbox.hcPost = (op, body) => {posts.push([op, body]); return new Promise(resolve => {
    finishPrint = () => resolve({timeline: dtData(), patient_name: "合成 花子", printed_on: "2026-12-24"});
  });};
  sandbox.showPrintPreview = () => {previews++;};
  const model = vm.runInContext("hc", sandbox);
  try {
    button(h.box, "年表を開く").onclick();
    // 患者切替のあとに旧患者の読取応答が遅れて届く: 描画しない。
    model.patient = 2;
    finishRead();
    await settle();
    assert.equal(h.box.querySelector(".dt-body")?.textContent.includes("合成薬A") || false, false, "旧患者の遅延応答は描画しない");
    model.patient = 1;
    finishRead = null;
    // 読み直して印刷を開始し、印刷の応答前に患者を切り替える: 紙面を出さない。
    h.box.refresh();
    await settle();
    const print = button(h.box, "印刷");
    const pending = print.onclick();
    assert.equal(posts.length, 1);
    model.patient = 2;
    finishPrint();
    await pending;
    assert.equal(previews, 0, "患者を切り替えたあとの印刷応答は破棄する");
    // 職員の切替（ログアウト・権限喪失）でも破棄する。
    model.patient = 1;
    const staff = vm.runInContext("hc", sandbox);
    const beforeActor = staff.actor;
    const pending2 = print.onclick();
    assert.equal(posts.length, 2);
    staff.actor = 99;
    finishPrint();
    await pending2;
    assert.equal(previews, 0, "職員が変わったあとの印刷応答は破棄する");
    staff.actor = beforeActor;
    // 二重クリック: 印刷の飛行中は二度目を送らない。
    const first = print.onclick();
    await print.onclick();
    assert.equal(posts.length, 3, "二重クリックは一度だけ記録する");
    finishPrint();
    await first;
    assert.equal(previews, 1);
  } finally {
    model.patient = 1;
    sandbox.hcPost = originalPost;
    sandbox.showPrintPreview = originalPreview;
    h.leave();
  }
}

// --- #1816. 短期の対象範囲をそのまま印刷に渡す ---
async function checkDrugTimelinePrintsTheShownWindow() {
  const h = dtHarness([dtData(), dtData()]);
  const originalPost = sandbox.hcPost, originalPreview = sandbox.showPrintPreview;
  const posts = [];
  sandbox.hcPost = (op, body) => {posts.push([op, body]);
    return Promise.resolve({timeline: dtData(), patient_name: "合成 花子", printed_on: "2026-12-24"});};
  sandbox.showPrintPreview = () => {};
  try {
    button(h.box, "年表を開く").onclick();
    await settle();
    const readWindow = [h.requests[0].params.from, h.requests[0].params.to];
    await button(h.box, "印刷").onclick();
    await settle();
    assert.equal(posts[0][1].from, readWindow[0], "印刷は表示している期間の始めを送る");
    assert.equal(posts[0][1].to, readWindow[1], "印刷は表示している期間の終わりを送る");
    // 期間を変えると印刷の対象も変わる。
    await button(h.box, "前の期間").onclick();
    await settle();
    const secondWindow = [h.requests[1].params.from, h.requests[1].params.to];
    assert.notEqual(secondWindow[0], readWindow[0]);
    await button(h.box, "印刷").onclick();
    await settle();
    assert.equal(posts[1][1].from, secondWindow[0], "期間変更後の印刷は新しい期間を送る");
    assert.equal(posts[1][1].to, secondWindow[1]);
  } finally {
    sandbox.hcPost = originalPost;
    sandbox.showPrintPreview = originalPreview;
    h.leave();
  }
}

module.exports = [
  whenPharmacy(collected("1425 checkDrugTimelineMaterialHasTheServersShape", checkDrugTimelineMaterialHasTheServersShape)),
  whenPharmacy(collected("1425 checkDrugTimelineReadsOnlyWhenOpened", checkDrugTimelineReadsOnlyWhenOpened)),
  whenPharmacy(collected("1425 checkDrugTimelineWordsCarryEveryMark", checkDrugTimelineWordsCarryEveryMark)),
  whenPharmacy(collected("1425 checkDrugTimelineKeysAndDetail", checkDrugTimelineKeysAndDetail)),
  whenPharmacy(collected("1425 checkDrugTimelineEmptyAndFailed", checkDrugTimelineEmptyAndFailed)),
  whenPharmacy(collected("1425 checkDrugTimelineGapWithoutBars", checkDrugTimelineGapWithoutBars)),
  whenPharmacy(collected("1425 checkDrugTimelineDropsStaleAnswers", checkDrugTimelineDropsStaleAnswers)),
  whenPharmacy(collected("訪問の状態の語を共通の表示名から出す", checkDrugTimelineVisitWords)),
  whenPharmacy(collected("1425 checkDrugTimelineDayAndViews", checkDrugTimelineDayAndViews)),
  whenPharmacy(collected("1633 checkDrugTimelineScheduleDates", checkDrugTimelineScheduleDates)),
  whenPharmacy(collected("1633 checkDrugTimelineRecordedDosingDays", checkDrugTimelineRecordedDosingDays)),
  whenPharmacy(collected("1633 checkDrugTimelineMixedTimings", checkDrugTimelineMixedTimings)),
  whenPharmacy(collected("1633 checkDrugTimelineSharedSteps", checkDrugTimelineSharedSteps)),
  whenPharmacy(collected("1633 checkDrugTimelineLineWindows", checkDrugTimelineLineWindows)),
  whenPharmacy(collected("1633 checkDrugTimelineCalendarBounds", checkDrugTimelineCalendarBounds)),
  whenPharmacy(collected("1633 checkDrugTimelineSkippedSchedules", checkDrugTimelineSkippedSchedules)),
  whenPharmacy(collected("1633 checkScheduleForecastProvenance", checkScheduleForecastProvenance)),
  whenPharmacy(collected("1425 checkDrugTimelinePrintsOnlyWhatWasRecorded", checkDrugTimelinePrintsOnlyWhatWasRecorded)),
  whenPharmacy(collected("1425 checkDrugTimelineDoesNotPrintAcrossReads", checkDrugTimelineDoesNotPrintAcrossReads)),
  whenPharmacy(collected("1425 checkDrugTimelineKeepsOpenInquiry", checkDrugTimelineKeepsOpenInquiry)),
  whenPharmacy(collected("1425 checkDrugTimelinePrintStaysWithOperator", checkDrugTimelinePrintStaysWithOperator)),
  whenPharmacy(collected("1816 checkDrugTimelinePrintDropsStaleTargets", checkDrugTimelinePrintDropsStaleTargets)),
  whenPharmacy(collected("1816 checkDrugTimelinePrintsTheShownWindow", checkDrugTimelinePrintsTheShownWindow)),
  whenPharmacy(collected("1425 checkDrugTimelineJoinsAndRemovesDrugs", checkDrugTimelineJoinsAndRemovesDrugs)),
  whenPharmacy(collected("1425 checkDrugTimelineFillsKeepTheirWidthAndTheServersLane", checkDrugTimelineFillsKeepTheirWidthAndTheServersLane)),
  whenPharmacy(collected("1425 checkDrugTimelineNamesEachCourseAndItsState", checkDrugTimelineNamesEachCourseAndItsState)),
  whenPharmacy(collected("1425 checkDrugTimelineEmptyWindowStillListsJoins", checkDrugTimelineEmptyWindowStillListsJoins)),
  whenPharmacy(collected("1425 checkDrugTimelineRedrawsAfterAPrescriptionChange", checkDrugTimelineRedrawsAfterAPrescriptionChange)),
  whenPharmacy(collected("1425 checkDrugTimelineJoinIsPressedOnceAndRefusedWhenRowsChanged", checkDrugTimelineJoinIsPressedOnceAndRefusedWhenRowsChanged)),
  whenPharmacy(collected("1817 checkDrugTimelineDayListsDosesBySlot", checkDrugTimelineDayListsDosesBySlot)),
  whenPharmacy(collected("1817 checkDrugTimelineDayRestsAndSubstitutedStartsAreNotPlans", checkDrugTimelineDayRestsAndSubstitutedStartsAreNotPlans)),
  whenPharmacy(collected("1815 checkDrugTimelineChangeNavigation", checkDrugTimelineChangeNavigation)),
  whenPharmacy(collected("1815 checkDrugTimelineChangeNavigationAbsentWhenNothingToMoveBetween", checkDrugTimelineChangeNavigationAbsentWhenNothingToMoveBetween)),
  whenPharmacy(collected("1425 checkDrugTimelineWindowEdges", checkDrugTimelineWindowEdges)),
  whenPharmacy(collected("1425 checkDrugTimelineDrawsTwentyDrugs", checkDrugTimelineDrawsTwentyDrugs)),
  whenPharmacy(collected("1425 checkDrugTimelineUnreadableUsageIsNamed", checkDrugTimelineUnreadableUsageIsNamed)),
  whenPharmacy(collected("1425 checkDrugTimelineColumnsAndLinesFollowTheIssueDay", checkDrugTimelineColumnsAndLinesFollowTheIssueDay)),
  whenPharmacy(collected("1425 checkDrugTimelineIsHeldUntilReadAfterAChange", checkDrugTimelineIsHeldUntilReadAfterAChange)),
  whenPharmacy(collected("1425 checkPrescriptionSaveReachesTheTimelineWhileAnEditorIsOpen", checkPrescriptionSaveReachesTheTimelineWhileAnEditorIsOpen)),
  whenPharmacy(collected("1425 checkNotebookRegistrationReachesTheTimeline", checkNotebookRegistrationReachesTheTimeline)),
  whenPharmacy(collected("1425 checkDrugTimelineTargetsStopAtTheNextMarkAndTheDayListOpensThem", checkDrugTimelineTargetsStopAtTheNextMarkAndTheDayListOpensThem)),
  whenPharmacy(collected("1425 checkDrugTimelinePrintCountsWrappedNamesIntoTheSheets", checkDrugTimelinePrintCountsWrappedNamesIntoTheSheets)),
  whenPharmacy(collected("1425 checkDrugTimelineMarksCarryPurposeStateAndReason", checkDrugTimelineMarksCarryPurposeStateAndReason)),
  whenPharmacy(collected("1425 checkDrugTimelineJoinsACauseOnlyWhenPicked", checkDrugTimelineJoinsACauseOnlyWhenPicked)),
  whenPharmacy(collected("1425 checkDrugTimelineListsAChangeSharedByTwoDrugsOnce", checkDrugTimelineListsAChangeSharedByTwoDrugsOnce)),
  whenPharmacy(collected("1425 checkDrugTimelineSeparatesMissingLinesAndKeepsNewDrugChanges", checkDrugTimelineSeparatesMissingLinesAndKeepsNewDrugChanges)),
  whenPharmacy(collected("1425 checkDrugTimelineSaysWhereInquiriesWereCutAndReadsAChangesOwn", checkDrugTimelineSaysWhereInquiriesWereCutAndReadsAChangesOwn)),
  whenPharmacy(collected("1425 checkDrugTimelineProtectsNearInquiryEdits", checkDrugTimelineProtectsNearInquiryEdits)),
  whenPharmacy(collected("1425 checkDrugTimelineReadsOnlyTheRequestedCandidates", checkDrugTimelineReadsOnlyTheRequestedCandidates)),
  whenPharmacy(collected("1425 checkDrugTimelineExpiresNearReads", checkDrugTimelineExpiresNearReads)),
  whenPharmacy(collected("drug timeline and residuals on actor switch", checkDrugTimelineAndResidualsOnActorSwitch)),
  whenPharmacy(collected("1813 checkTimeAxisSharedGeometry", checkTimeAxisSharedGeometry)),
  whenPharmacy(collected("1814 checkDrugTimelineDayWindowSpans", checkDrugTimelineDayWindowSpans)),

];
