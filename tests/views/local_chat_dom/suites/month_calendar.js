"use strict";
// The months of marks, the calendar on one patient's visits tab, and a pharmacist's own day beside it.
const vm = require("node:vm"), assert = require("node:assert/strict");
const {Element, StubEvent, document, sandbox, content, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

const run = code => vm.runInContext(code, sandbox);
const mark = (date, sign, label, attrs = {}) => ({date, kind: "core.visit.planned", sign, label, detail: "", forecast: false, ...attrs});
const VISITS = [
  mark("2026-06-30", "予", "訪問の予定", {detail: "10:00 訪問"}),
  mark("2026-06-30", "中", "訪問の中止", {kind: "core.visit.cancelled", detail: "訪問"}),
  mark("2026-07-01", "済", "訪問の実施", {kind: "core.visit.done"}),
];
const DATES = [mark("2026-06-30", "処", "処方日", {kind: "pharmacy.rx_issued", detail: "合成医院"}),
  mark("2026-07-14", "見", "次回処方の見込み", {kind: "pharmacy.rx_expected", detail: "合成医院", forecast: true})];
const day = (node, date) => node.querySelectorAll(".calendar-day").find(entry => entry.dataset.date === date);
const signs = (node, date) => day(node, date).querySelectorAll(".calendar-sign").map(entry => entry.textContent);
function press(node, key) {
  const event = Object.assign(new StubEvent("keydown", {bubbles: true, cancelable: true}), {key});
  node.dispatchEvent(event);
  return event;
}

async function withPatient(check, attrs = {}) {
  const home = run("hc"), before = {...home}, focused = document.activeElement, realNow = run("Date.now");
  const names = ["api", "hcPost", "reviewAction", "writeHashParams", "patientVisitForm", "loadHcPatients", "AbortController"];
  const saved = Object.fromEntries(names.map(name => [name, sandbox[name]]));
  const host = new Element("div");
  document.body.append(host);
  const h = {home, host, asked: [], posts: [], reviews: [], hashes: [], answers: {}, refusal: null};
  try {
    sandbox.AbortController = AbortController;
    Object.assign(home, {enabled: true, mode: "patients", patientView: "unified", patientSection: null, patient: 4, calendarMonth: null,
      actor: 1, scope: "all", scopeResolved: null, user: null, resident: false, readOnly: false, notice: null,
      patients: [{patient_id: 4, name: "合成 四"}], people: [],
      staff: [{staff_id: 1, name: "合成 一", active: true, qualifications: ["pharmacy.pharmacist"]}],
      meta: {qualifications: {}, roles: {}, visit_kinds: {}, visit_causes: {}, modules: [], write_level: "clinical_confirm"}, ...attrs});
    run("Date.now = () => Date.UTC(2026, 5, 16, 0)");
    sandbox.api = async (route, params) => {
      h.asked.push([route, {...params}]);
      const answer = h.answers[route];
      if (answer instanceof Error) throw answer;
      return answer?.(params) ?? {items: [], more: false};
    };
    sandbox.hcPost = async (op, body) => {
      h.posts.push([op, body]);
      if (h.refusal) throw h.refusal;
      return {ok: true, record: {}};
    };
    sandbox.reviewAction = async review => {h.reviews.push(review); return true;};
    sandbox.writeHashParams = params => {h.hashes.push(params.toString());};
    sandbox.loadHcPatients = async () => {};
    h.answers["hc/marks"] = ({patient, from, to}) => ({patient_id: patient, from, to, unavailable: [],
      marks: VISITS.filter(row => row.date >= from && row.date <= to)});
    await check(h);
  } finally {
    host.remove();
    run("Date").now = realNow;
    if (!("calendarMonth" in before)) delete home.calendarMonth;
    Object.assign(home, before);
    Object.assign(sandbox, saved);
    document.activeElement = focused;
  }
}
async function opened(h, options = {}) {
  const calendar = run("patientCalendar")(4, Object.assign(() => true, {signal: undefined}), options);
  h.host.replaceChildren(calendar);
  calendar.open = true;
  calendar.ontoggle();
  await settle();
  return calendar;
}

async function checkMonthGridDaysAndKeys() {
  const moves = [], picked = [], marks = [
    mark("2028-02-29", "予", "訪問の予定"), mark("2028-02-29", "済", "訪問の実施", {kind: "core.visit.done"}),
    mark("2028-02-29", "済", "訪問の実施", {kind: "core.visit.done"}),
    mark("2028-02-29", "中", "訪問の中止", {kind: "core.visit.cancelled"}),
    mark("2028-02-29", "見", "合成の見込み", {kind: "other.expected", forecast: true})];
  const grid = run("monthCalendar")({month: "2028-02", today: "2028-02-28", marks, pick: date => picked.push(date),
    show: (month, focus) => moves.push([month, focus])});
  const [february, march] = grid.querySelectorAll("table");
  assert.deepEqual([february, march].map(table => [table.getAttribute("aria-label"), table.querySelectorAll(".calendar-day").length]),
    [["2028年2月", 29], ["2028年3月", 31]], "a leap day belongs to its month");
  assert.deepEqual(signs(grid, "2028-02-29"), ["予", "済2", "中"]);
  assert.match(content(day(grid, "2028-02-29")), /\+1/, "a fourth kind is counted, not dropped");
  assert.equal(day(grid, "2028-02-29").getAttribute("aria-label"),
    "2028年2月29日(火)、訪問の予定 1件、訪問の実施 2件、訪問の中止 1件、合成の見込み 1件");
  assert.match(content(day(grid, "2028-02-28")), /今日/, "today is written, not only coloured");
  assert.match(day(grid, "2028-02-28").getAttribute("aria-label"), /、今日$/);
  const stops = () => grid.querySelectorAll(".calendar-day").filter(entry => entry.tabIndex === 0).map(entry => entry.dataset.date);
  assert.deepEqual(stops(), ["2028-02-28"], "one tab stop for both months");
  for (const [key, date] of [["ArrowRight", "2028-02-29"], ["ArrowRight", "2028-03-01"], ["ArrowUp", "2028-02-23"],
    ["ArrowDown", "2028-03-01"], ["Home", "2028-02-27"], ["End", "2028-03-04"], ["ArrowLeft", "2028-03-03"], ["PageUp", "2028-02-03"]]) {
    const from = document.activeElement?.dataset?.date && grid.contains(document.activeElement) ? document.activeElement : day(grid, "2028-02-28");
    assert.ok(press(from, key).defaultPrevented, key);
    assert.equal(document.activeElement.dataset.date, date, key);
    assert.deepEqual(stops(), [date]);
  }
  assert.deepEqual(moves, []);
  press(day(grid, "2028-02-01"), "ArrowLeft");
  press(day(grid, "2028-03-31"), "PageDown");
  assert.deepEqual(moves, [["2028-01", "2028-01-31"], ["2028-03", "2028-04-30"]], "a key past the edge asks for the next months");
  assert.ok(!press(day(grid, "2028-02-10"), "a").defaultPrevented);
  day(grid, "2028-03-05").onclick();
  assert.deepEqual(picked, ["2028-03-05"]);
}

async function checkPatientCalendarReads() {
  await withPatient(async h => {
    const calendar = await opened(h);
    assert.deepEqual(h.asked, [["hc/marks", {patient: 4, from: "2026-06-01", to: "2026-07-31"}]]);
    assert.deepEqual(signs(calendar, "2026-06-30"), ["予", "中"], "without a module the visits stand alone");
    assert.deepEqual(signs(calendar, "2026-07-01"), ["済"]);
    assert.equal(calendar.querySelector(".read-problem"), null);
    assert.match(content(calendar.querySelector(".calendar-legend")), /予[\s\S]*訪問の予定[\s\S]*中[\s\S]*訪問の中止[\s\S]*済[\s\S]*訪問の実施/);
    assert.match(content(calendar.querySelector(".calendar-list")), /2026年6月30日\(火\)[\s\S]*訪問の予定　10:00 訪問/);
    assert.equal(new URLSearchParams(h.hashes.at(-1)).get("month"), "2026-06");
    await button(calendar, "次の月").onclick(); await settle();
    assert.deepEqual(h.asked.at(-1)[1], {patient: 4, from: "2026-07-01", to: "2026-08-31"});
    const hash = new URLSearchParams(h.hashes.at(-1));
    assert.deepEqual([hash.get("patient"), hash.get("tab"), hash.get("month")], ["4", "visits", "2026-07"]);
    const first = day(calendar, "2026-07-01");
    first.focus(); press(first, "ArrowUp"); await settle();
    assert.equal(document.activeElement.dataset.date, "2026-06-24", "the focus follows the day into the earlier month");
    assert.equal(run("hc.calendarMonth.month"), "2026-06");
    h.answers["hc/marks"] = ({patient, from, to}) => ({patient_id: patient, from, to, marks: VISITS, unavailable: ["合成の職種"]});
    await calendar.refresh(); await settle();
    assert.match(content(calendar), /合成の職種の日付を読み込めませんでした/);
    assert.deepEqual(signs(calendar, "2026-06-30"), ["予", "中"], "one module's failure keeps the visits");
    h.answers["hc/marks"] = new Error("合成の失敗");
    await calendar.refresh(); await settle();
    assert.match(content(calendar), /カレンダーを読み込めませんでした/);
    assert.doesNotMatch(content(calendar), /表示する印はありません/, "a failed read never says there is nothing");
    assert.deepEqual(signs(calendar, "2026-06-30"), []);
    calendar.open = false; calendar.ontoggle();
    assert.equal(run("hc.calendarMonth"), null);
    assert.equal(new URLSearchParams(h.hashes.at(-1)).get("month"), null, "a folded calendar leaves the address");
  });
}

async function checkCalendarInVisits() {
  await withPatient(async h => {
    const dates = [];
    sandbox.patientVisitForm = (_patient, _record, _saved, date) => {dates.push(date); return new Element("form");};
    const asked = [];
    const read = async (route, params) => {asked.push([route, {...params}]); return {items: [], more: false};};
    const {card} = run("patientVisitSection")({patient_id: 4, name: "合成 四"}, () => true, "訪問・業務", read, "", true);
    h.host.replaceChildren(card);
    await card.registerReady;
    assert.deepEqual(h.asked, [], "a folded calendar reads nothing");
    const calendar = card.querySelector(".patient-calendar");
    calendar.open = true; calendar.ontoggle(); await settle();
    await day(calendar, "2026-06-30").onclick();
    const chosen = calendar.querySelector(".calendar-chosen");
    assert.match(content(chosen), /2026年6月30日\(火\)[\s\S]*訪問の予定　10:00 訪問[\s\S]*訪問の中止/);
    button(chosen, "この日に訪問を予定する").onclick(); await settle();
    assert.deepEqual(dates, ["2026-06-30"]);
    await button(chosen, "この日の訪問を見る").onclick(); await settle();
    assert.equal(asked.at(-1)[1].on, "2026-06-30");
    await day(calendar, "2026-07-02").onclick();
    assert.match(content(chosen), /印はありません/);
    assert.equal(button(chosen, "この日の訪問を見る"), null);
    const other = run("patientVisitSection")({patient_id: 4, name: "合成 四"}, () => true, "訪問", read);
    assert.equal(other.card.querySelector(".patient-calendar"), null, "the register keeps its plain visit list");
  });
}

async function checkCalendarFocusAfterChange() {
  let changed;
  const modules = {synthetic: {dayActions: options => {changed = options.changed; return null;}}};
  await withPatient(async h => {
    const calendar = await opened(h);
    await day(calendar, "2026-06-30").onclick();
    const chosen = calendar.querySelector(".calendar-chosen"), other = new Element("input");
    const pressed = new Element("button"), gone = new Element("button"), fieldset = new Element("fieldset");
    h.host.append(fieldset, other, gone);
    fieldset.append(pressed); fieldset.disabled = true;
    gone.remove();
    for (const [name, node] of [["the page", document.body], ["a control its fieldset disabled", pressed], ["a removed control", gone]]) {
      document.activeElement = node;
      await changed();
      assert.equal(document.activeElement, chosen, name);
    }
    other.focus();
    await changed();
    assert.equal(document.activeElement, other, "a reader who moved on is left alone");
  }, {modules, meta: {qualifications: {}, roles: {}, visit_kinds: {}, visit_causes: {}, modules: [{name: "synthetic"}], write_level: "clinical_confirm"}});
}

async function checkCalendarAddress() {
  await withPatient(async h => {
    const request = text => ({...run("hashScreenRequest")(new URLSearchParams(text)).options});
    const {tab, month, patient} = request("screen=patients&patient=4&tab=visits&month=2026-02");
    assert.deepEqual([tab, month, patient], ["visits", "2026-02", 4]);
    for (const text of ["screen=patients&patient=4&tab=visits&month=2026-13", "screen=patients&patient=4&month=2026-02",
      "screen=patients&tab=visits&month=2026-02"]) assert.equal(request(text).month, undefined, text);
    run("preparePatientScreen")({patient: 4, month: "2026-02", view: "unified"});
    const calendar = run("patientCalendar")(4, Object.assign(() => true, {signal: undefined}));
    await calendar.ready;
    assert.ok(calendar.open);
    assert.deepEqual(h.asked.at(-1)[1], {patient: 4, from: "2026-02-01", to: "2026-03-31"});
    run("preparePatientScreen")({patient: 5, view: "unified"});
    assert.equal(run("hc.calendarMonth"), null, "another patient starts from today");
  });
}

const dated = (calculated, correction = null) => ({calculated, correction});
const source = (id, attrs = {}) => ({key: `s${id}`, prescription_id: id, version: 3, issued_on: "2026-06-16", institution: `合成医院${id}`,
  department: null, dates: {next: dated("2026-07-14"), runout: dated("2026-07-14")}, ...attrs});
const enter = (form, values) => {for (const [name, value] of Object.entries(values)) form.querySelector(`[name="${name}"]`).value = value;};
const refused = code => Object.assign(new Error("合成の拒否"), {code, fields: []});

async function checkSupplyCorrection() {
  await withPatient(async h => {
    const corrections = run("supplyCorrections");
    assert.equal(corrections(4, undefined, () => {}), null, "an answer without the sources offers nothing");
    assert.equal(corrections(5, [source(1)], () => {}), null, "only on the open patient's chart");
    const node = corrections(4, [source(1), source(2, {version: 8})], async () => {}, "2026-07-10");
    h.host.replaceChildren(node);
    button(node, "見込み日を直す").onclick();
    const form = node.querySelector("form");
    assert.equal(form.querySelector('[name="basis"]').value, "", "with two sources the prescription is chosen");
    enter(form, {reason: "合成の理由"});
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts, []);
    enter(form, {basis: "2", kind: "runout", date: "2026-07-10"});
    h.refusal = refused("version_conflict");
    await form.onsubmit({preventDefault() {}}); await settle();
    assert.deepEqual(JSON.parse(JSON.stringify(h.posts)), [["pharmacy/supply.adjust", {patient: 4, kind: "runout", date: "2026-07-10",
      reason: "合成の理由", basis_prescription: 2, expected_basis_version: 8}]]);
    assert.match(JSON.stringify(h.reviews[0].fields), /いまの計算日.*2026年7月14日.*新しい日付.*2026年7月10日/);
    assert.equal(form.querySelector('[name="reason"]').value, "合成の理由", "a refused correction keeps its input");
    assert.equal(form.querySelector('[name="date"]').value, "2026-07-10");
    assert.match(content(form), /保存していません[\s\S]*画面を更新する/);
    h.home.staff[0].qualifications = [];
    node.refreshActor();
    assert.ok(node.hidden, "only a pharmacist sees it");
    assert.equal(run("hc.modules.pharmacy.dayActions")({patient: 4, day: "2026-07-10", current: () => true, changed() {}}), null);
  });
}

async function checkSupplyCorrectionTakenBack() {
  await withPatient(async h => {
    const correction = {adjustment_id: 9, version: 2, adjusted_on: "2026-07-10", reason: "合成の理由"};
    const held = source(1, {dates: {next: dated("2026-07-14", correction), runout: dated("2026-07-14")}});
    const node = run("supplyCorrections")(4, [held], async () => {});
    h.host.replaceChildren(node);
    assert.match(content(node), /次回処方の見込み　2026年7月10日\(金\)（補正）[\s\S]*計算日 2026年7月14日[\s\S]*理由　合成の理由/);
    button(node, "見込み日を直す").onclick();
    const form = node.querySelector("form");
    assert.equal(form.querySelector('[name="kind"]').value, "runout", "a corrected day is not offered first");
    enter(form, {kind: "next", date: "2026-07-11", reason: "合成"});
    await form.onsubmit({preventDefault() {}});
    assert.deepEqual(h.posts, [], "a saved correction is never overwritten");
    h.refusal = refused("already_cancelled");
    await button(node, "補正を取り消す").onclick(); await settle();
    assert.deepEqual(JSON.parse(JSON.stringify(h.posts)), [["pharmacy/supply.clear", {id: 9, expected_version: 2}]]);
    assert.match(JSON.stringify(h.reviews[0].fields), /2026年7月10日.*取り消した後.*2026年7月14日/);
    assert.match(content(node), /保存していません[\s\S]*画面を更新する/);
  });
}

async function checkCalendarDayCorrection() {
  await withPatient(async h => {
    h.answers["hc/marks"] = ({patient, from, to}) => ({patient_id: patient, from, to, marks: [...VISITS, ...DATES], unavailable: []});
    h.answers["hc/pharmacy/expected-next"] = () => ({expected: null, correctable: [source(1)]});
    const calendar = await opened(h);
    assert.deepEqual(signs(calendar, "2026-06-30"), ["予", "中", "処"], "three kinds share one day");
    await day(calendar, "2026-07-14").onclick(); await settle();
    const chosen = calendar.querySelector(".calendar-chosen");
    assert.match(content(chosen), /次回処方の見込み　合成医院/);
    button(chosen, "見込み日を直す").onclick();
    assert.equal(chosen.querySelector('[name="date"]').value, "2026-07-14", "the form starts from the chosen day");
  }, {meta: {qualifications: {}, roles: {}, visit_kinds: {}, visit_causes: {}, modules: [{name: "pharmacy"}], write_level: "clinical_confirm"}});
}

const counted = (attrs = {}) => ({observation_id: 7, version: 2, visit_id: 30, visit_date: "2026-06-16", remaining_days: 7,
  includes_visit_day: true, covers: "previous", dates: {next: "2026-07-21", runout: "2026-07-21"}, skipped: {}, over_days: false, ...attrs});

async function checkSupplyObserved() {
  await withPatient(async h => {
    const observed = run("supplyObserved");
    assert.equal(observed(4, [source(1)], () => {}), null, "without a count nothing is added");
    const node = observed(4, [source(1, {observed: counted({skipped: {not_daily: 2}})})], async () => {});
    h.host.replaceChildren(node);
    assert.match(content(node), /残り7日分・訪問日の分を含む・前の薬だけ[\s\S]*2026年7月21日\(火\)（残薬から・確定待ち）[\s\S]*いまの計算日　2026年7月14日/);
    assert.match(content(node), /頓用・外用・注射など　2件/);
    h.refusal = refused("version_conflict");
    await node.querySelectorAll("button").find(entry => entry.textContent === "この日に確定する").onclick(); await settle();
    const [op, body] = JSON.parse(JSON.stringify(h.posts[0]));
    assert.equal(op, "pharmacy/supply.adjust");
    assert.deepEqual([body.kind, body.date, body.basis_prescription, body.expected_basis_version, body.observation,
      body.expected_observation_version], ["next", "2026-07-21", 1, 3, 7, 2]);
    assert.match(content(node), /保存していません[\s\S]*画面を更新する/);
    const correction = {adjustment_id: 9, version: 1, adjusted_on: "2026-07-21", reason: "合成"};
    const done = observed(4, [source(1, {observed: counted(), dates: {next: dated("2026-07-14", correction),
      runout: dated("2026-07-14", correction)}})], () => {});
    assert.doesNotMatch(content(done), /確定待ち/, "a corrected day no longer waits");
  });
}

async function checkSupplyCorrectionAfterRecount() {
  await withPatient(async h => {
    const show = (observed, attrs = {}) => {
      const correction = {adjustment_id: 9, version: 1, adjusted_on: "2026-07-20", reason: "合成の残薬", ...attrs};
      const sources = [source(1, {observed, dates: {next: dated("2026-07-14"), runout: dated("2026-07-14", correction)}})];
      const parts = ["supplyObserved", "supplyCorrections"].map(name => run(name)(4, sources, async () => {}));
      h.host.replaceChildren(...parts.filter(Boolean));
      return parts.map(node => node ? content(node) : "");
    };
    const at = (runout, attrs = {}) => counted({dates: {next: "2026-07-21", runout}, ...attrs});
    let [counts, corrections] = show(at("2026-07-15", {version: 3}), {observation_state: "recounted"});
    assert.match(counts, /薬が切れる見込み　残薬からは2026年7月15日\(水\)です。補正は2026年7月20日\(月\)です。[\s\S]*「補正を取り消す」を押してから/);
    assert.equal(h.host.querySelectorAll("button").filter(entry => entry.textContent === "この日に確定する").length, 1,
      "a day already corrected is not offered again");
    assert.match(corrections, /7月20日\(月\)（補正）[\s\S]*元にした残薬の記録が変わりました/);
    [counts, corrections] = show(at("2026-07-20", {version: 3}), {observation_state: "recounted"});
    assert.doesNotMatch(counts + corrections, /残薬からは|補正を取り消す」|元にした残薬/, "the same day adds nothing");
    [counts, corrections] = show(undefined, {observation_state: "withdrawn"});
    assert.equal(counts, "");
    assert.match(corrections, /元にした残薬の記録は使えなくなりました/);
    [counts, corrections] = show(at("2026-07-15"));
    assert.match(counts, /残薬からは2026年7月15日/);
    assert.doesNotMatch(corrections, /元にした残薬/, "a pharmacist's own day names no count");
    [counts] = show(at(null, {skipped: {no_start: 1}}));
    assert.match(counts, /薬が切れる見込みは残薬から計算できません。[\s\S]*服用開始日が未入力　1件/);
  });
}

async function checkSupplyWaiting() {
  await withPatient(async h => {
    const node = run("supplyObserved")(4, [source(1, {waiting: counted({remaining_days: 0, covers: "all"})})], async () => {});
    h.host.replaceChildren(node);
    assert.match(content(node), /残薬なし・訪問日の分を含む・今回の処方も含む手元の全部　薬剤師の確認待ち/);
    const confirm = button(node, "残りの日数を確認済みにする");
    h.refusal = refused("version_conflict");
    await confirm.onclick(); await settle();
    assert.deepEqual(JSON.parse(JSON.stringify(h.posts)), [["pharmacy/supply-observation.save", {expected_version: 2,
      expected_basis_version: 3, confirm: true, values: {patient_id: 4, visit_id: 30, basis_prescription_id: 1, remaining_days: 0,
        includes_visit_day: true, covers: "all"}}]]);
    h.home.staff[0].qualifications = [];
    confirm.refreshActor();
    assert.ok(confirm.hidden, "only a pharmacist confirms");
  });
}

async function checkVisitSupplyDays() {
  await withPatient(async h => {
    const visit = {patient_id: 4, visit_id: 30, visit_date: "2026-06-16"};
    h.answers["hc/pharmacy/residuals"] = () => ({items: [], check: {patient_id: 4, visit_id: 30},
      supply: [{...source(1), countable: true, skipped: {}, longest_days: 5, observation: null}]});
    const box = run("visitSupplyDays")(visit, () => true);
    h.host.replaceChildren(box);
    assert.deepEqual(h.asked, [], "a folded entry reads nothing");
    box.open = true; box.ontoggle(); await settle();
    const form = box.querySelector("form"), submit = () => form.onsubmit({preventDefault() {}});
    assert.equal(form.querySelector('[name="state"]').value, "unknown", "nothing is taken as checked");
    await submit();
    enter(form, {state: "days", days: "7"});
    await submit();
    assert.deepEqual(h.posts, [], "the visit day's share is never assumed");
    enter(form, {includes: "yes", covers: "previous", days: ""});
    await submit();
    assert.deepEqual(h.posts, [], "clearing days never declares a checked zero");
    assert.deepEqual(h.reviews, [], "there is no zero to confirm");
    enter(form, {days: "7"});
    h.refusal = refused("version_conflict");
    await submit(); await settle();
    assert.deepEqual(JSON.parse(JSON.stringify(h.posts)), [["pharmacy/supply-observation.save", {expected_version: 0,
      expected_basis_version: 3, confirm: true, values: {patient_id: 4, visit_id: 30, basis_prescription_id: 1, remaining_days: 7,
        includes_visit_day: true, covers: "previous"}}]]);
    assert.match(JSON.stringify(h.reviews[0].fields), /処方の5日分より多い残り/);
  });
}

module.exports = [
  collected("month grid days and keys", checkMonthGridDaysAndKeys),
  collected("patient calendar reads", checkPatientCalendarReads),
  collected("patient calendar in visits", checkCalendarInVisits),
  collected("calendar focus after a change", checkCalendarFocusAfterChange),
  collected("patient calendar address", checkCalendarAddress),
  whenPharmacy(collected("supply correction", checkSupplyCorrection)),
  whenPharmacy(collected("supply correction taken back", checkSupplyCorrectionTakenBack)),
  whenPharmacy(collected("supply observed at a visit", checkSupplyObserved)),
  whenPharmacy(collected("supply correction after a recount", checkSupplyCorrectionAfterRecount)),
  whenPharmacy(collected("supply count waiting", checkSupplyWaiting)),
  whenPharmacy(collected("supply days at a visit", checkVisitSupplyDays)),
  whenPharmacy(collected("calendar day correction", checkCalendarDayCorrection)),
];
