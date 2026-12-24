"use strict";
// 薬の年表（#1425）: bars, gaps, words, keys, the empty and failed reads, stale answers and the two other views.
const assert = require("node:assert/strict"), vm = require("node:vm");
const {StubEvent, document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");
const {rxElectronicLine, rxFillLine, rxWorkspaceHarness} = require("../rx_support");

// The keys the server sends (pinned by test_pharmacy_drug_timeline): material never carries a key it does not send.
const SHAPE = require("../../../fixtures/drug_timeline_shape.json");
// The drug keys as the server spells them for dtLine's codes (code:<system>:<code>), so lines and rows agree.
const DT_A = "code:mhlw_medicine:690000011", DT_B = "code:mhlw_medicine:690000012", DT_C = "code:mhlw_medicine:690000013";
// Fully synthetic: two drugs, one dose change, one gap, one temporary course, one as-needed drug.
function dtLine(position, drug_name, amount, fields = {}) {
  return {position, drug_name, code_system: "mhlw_medicine", drug_code: "69000001" + position, line_kind: "regular",
    usage: "合成用法", days: 14, times: null, started_on: null, ended_on: null, per_day: 1, timings: [],
    direction: {form: "1", form_name: "", code: "0X0XXXXXXXXX0000", supplements: []},
    dosage: {amount, unit: "錠", potency: "1", standard_unit: "", conversion: "", portions: [], single: ""},
    total_quantity: null, total_unit: "", ...fields};
}
function dtRx(prescription_id, issued_on, lines, fields = {}) {
  return {prescription_id, patient_id: 1, issued_on, institution: "合成医院", department: "", prescription_kind: "",
    lines, prep_groups: [], mixes: [], ...fields};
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
function dtData(fields = {}) {
  const prn = {drug_key: DT_B, drug_name: "合成頓服"};
  return {
    from: "2026-07-01", to: "2026-12-31", today: "2026-12-24", history_revision: "r1", earlier_on: "2026-06-01",
    voided_count: 2, has_history: true,
    prescriptions: [dtRx(11, "2026-08-01", [dtLine(1, "合成薬A錠", "1")]),
      dtRx(12, "2026-09-01", [dtLine(1, "合成薬A錠", "2"), dtLine(2, "合成頓服", "1", {line_kind: "prn", days: null, times: 5,
        direction: {form: "2", form_name: "", code: "0X0XXXXXXXXX0000", supplements: []}})]),
      dtRx(13, "2026-09-20", [dtLine(1, "合成薬A錠", "3", {days: 3})], {prescription_kind: "temporary"})],
    rows: [
      dtRow(DT_A, "合成薬A錠", [dtItem(11, 1, "2026-08-01", "2026-08-14", {derivation: "issue_day_substituted", start_substituted: true}),
        dtItem(12, 1, "2026-09-01", "2026-09-14", {changes: ["変更 合成薬A錠（1日量 1錠 → 2錠）"], comparison: "ok", compared_with: 11}),
        dtItem(13, 1, "2026-09-20", "2026-09-22", {temporary: true, comparison: "temporary"})],
      {gaps: [{from: "2026-08-15", to: "2026-08-31", days: 17, estimated: true}]}),
      dtRow(DT_B, "合成頓服", [dtItem(12, 2, "2026-09-01", null, {...prn, mark: "point", line_kind: "prn", derivation: null,
        added: true, changes: [], comparison: "ok", compared_with: 11})], {drug_code: "690000012"}),
    ],
    absences: [{absence_id: 1, kind: "hospital", started_on: "2026-08-20", ended_on: "2026-08-25"}],
    visits: [{visit_id: 7, visit_date: "2026-09-10", kind: "pharmacy.home_visit", status: "done"},
      {visit_id: 6, visit_date: "2026-08-25", kind: "pharmacy.home_visit", status: "done"},
      {visit_id: 8, visit_date: "2026-11-01", kind: "pharmacy.home_visit", status: "planned"}],
    links: [],
    ...fields};
}
// The clock is fixed for every harness: the windows and the short dates never depend on the day the check runs.
const DT_NOW = Date.UTC(2026, 11, 24, 3, 0);
function dtHarness(answers) {
  const requests = [];
  let live = true;
  const realNow = vm.runInContext("Date.now", sandbox);
  vm.runInContext(`Date.now = () => ${DT_NOW}`, sandbox);
  const read = (kind, params) => {
    requests.push({kind, params});
    const next = answers.shift();
    return typeof next === "function" ? next() : next instanceof Error ? Promise.reject(next) : Promise.resolve({timeline: next});
  };
  const box = sandbox.drugTimeline(1, () => live, read);
  document.body.append(box);
  return {box, requests, leave: () => {
    live = false;
    box.remove();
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
  const keys = object => Object.keys(object).sort();
  const data = dtData();
  for (const rx of data.prescriptions) for (const line of rx.lines) {
    assert.deepEqual(Object.keys(line).filter(name => !SHAPE.line.includes(name) && !SHAPE.line_optional.includes(name)), [],
      "a line key the server never sends");
  }
  for (const row of data.rows) {
    assert.deepEqual(keys(row), [...SHAPE.row].sort());
    for (const item of row.items) assert.deepEqual(keys(item), [...SHAPE.item].sort());
    for (const gap of row.gaps) assert.deepEqual(keys(gap), [...SHAPE.gap].sort());
  }
  for (const visit of data.visits) assert.deepEqual(keys(visit), [...SHAPE.visit].sort());
  for (const absence of data.absences) assert.deepEqual(keys(absence), [...SHAPE.absence].sort());
  for (const link of dtJoined().links) assert.deepEqual(keys(link), [...SHAPE.link].sort());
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
    assert.equal(label(changed), `合成薬A錠、服用期間 ${day("2026-09-01")}〜${day("2026-09-14")}、1日量 2錠、処方元 合成医院、変更`);
    assert.equal(changed.dataset.from, "2026-09-01");
    assert.equal(changed.dataset.to, "2026-09-14");
    assert.ok(Number(changed.style["--span"]) > 0 && Number(changed.style["--from"]) > 0);
    const estimated = bars.find(node => kind(node, "dt-estimated"));
    assert.match(label(estimated), /交付日から数えた目安/);
    assert.match(estimated.fill.textContent, /1日量 1錠/);
    assert.match(bars.find(node => kind(node, "dt-temporary")).fill.textContent, /臨時/);
    const point = bars.find(node => kind(node, "dt-point"));
    assert.match(point.fill.textContent, /頓/);
    assert.equal(label(point), `合成頓服、処方日 ${day("2026-09-01")}、1回量 1錠、処方元 合成医院、期間を数えない薬、この処方元で新しく出た薬`);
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
  const h = dtHarness([dtData({rows: [], prescriptions: []}), dtData(), new Error("合成の失敗")]);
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
    span.value = "12";
    span.onchange();
    await settle();
    assert.match(content(h.box), /年表を読み込めませんでした。[\s\S]*合成の失敗/);
    assert.equal(marks(h.box).length, 5, "the last timeline stays drawn");
    assert.equal(span.value, "6", "the period shown goes back to the one drawn");
    assert.equal(document.activeElement, span);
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
    assert.ok(!/原因|きっかけ/.test(content(changes)));
    const compare = find(h.box, node => node.className === "dt-compare");
    assert.match(content(compare), /この処方に記載なし/);
    assert.equal(h.requests.length, 1, "switching views reads nothing more");
  } finally {h.leave();}
}

async function checkDrugTimelinePrintsOnlyWhatWasRecorded() {
  const h = dtHarness([dtData()]);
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
    assert.match(content(h.box), /表示した後に処方・訪問・不在・結んだ薬の記録が変わったため、印刷を止めました。/);
  } finally {
    sandbox.hcPost = originalPost;
    sandbox.showPrintPreview = originalPreview;
    h.leave();
  }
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

// A course drawn in the window is a column even when issued before it; visits just outside are listed, not drawn.
async function checkDrugTimelineWindowEdges() {
  const data = dtData({visits: [{visit_id: 9, visit_date: "2026-06-25", kind: "pharmacy.home_visit", status: "done"}]});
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
    await button(section, "＋ 処方を受け付ける").onclick(); await settle();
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
    assert.match(later.fill.textContent, new RegExp(`→${day("2027-01-05")}開始`));
    assert.match(label(later), /この期間の後に服用開始/);
    const compare = find(h.box, node => node.className === "dt-compare");
    const cells = findAll(compare, node => node.tagName === "tr").find(tr => content(tr).startsWith("合成薬A錠"));
    assert.match(content(cells), /2錠/, "the line of prescription 12 is read by its drug, not by a drawn bar");
  } finally {h.leave();}
}

module.exports = [
  whenPharmacy(collected("1425 checkDrugTimelineMaterialHasTheServersShape", checkDrugTimelineMaterialHasTheServersShape)),
  whenPharmacy(collected("1425 checkDrugTimelineReadsOnlyWhenOpened", checkDrugTimelineReadsOnlyWhenOpened)),
  whenPharmacy(collected("1425 checkDrugTimelineWordsCarryEveryMark", checkDrugTimelineWordsCarryEveryMark)),
  whenPharmacy(collected("1425 checkDrugTimelineKeysAndDetail", checkDrugTimelineKeysAndDetail)),
  whenPharmacy(collected("1425 checkDrugTimelineEmptyAndFailed", checkDrugTimelineEmptyAndFailed)),
  whenPharmacy(collected("1425 checkDrugTimelineDropsStaleAnswers", checkDrugTimelineDropsStaleAnswers)),
  whenPharmacy(collected("1425 checkDrugTimelineDayAndViews", checkDrugTimelineDayAndViews)),
  whenPharmacy(collected("1425 checkDrugTimelinePrintsOnlyWhatWasRecorded", checkDrugTimelinePrintsOnlyWhatWasRecorded)),
  whenPharmacy(collected("1425 checkDrugTimelineJoinsAndRemovesDrugs", checkDrugTimelineJoinsAndRemovesDrugs)),
  whenPharmacy(collected("1425 checkDrugTimelineFillsKeepTheirWidthAndTheServersLane", checkDrugTimelineFillsKeepTheirWidthAndTheServersLane)),
  whenPharmacy(collected("1425 checkDrugTimelineNamesEachCourseAndItsState", checkDrugTimelineNamesEachCourseAndItsState)),
  whenPharmacy(collected("1425 checkDrugTimelineEmptyWindowStillListsJoins", checkDrugTimelineEmptyWindowStillListsJoins)),
  whenPharmacy(collected("1425 checkDrugTimelineRedrawsAfterAPrescriptionChange", checkDrugTimelineRedrawsAfterAPrescriptionChange)),
  whenPharmacy(collected("1425 checkDrugTimelineJoinIsPressedOnceAndRefusedWhenRowsChanged", checkDrugTimelineJoinIsPressedOnceAndRefusedWhenRowsChanged)),
  whenPharmacy(collected("1425 checkDrugTimelineWindowEdges", checkDrugTimelineWindowEdges)),
  whenPharmacy(collected("1425 checkDrugTimelineDrawsTwentyDrugs", checkDrugTimelineDrawsTwentyDrugs)),
  whenPharmacy(collected("1425 checkDrugTimelineUnreadableUsageIsNamed", checkDrugTimelineUnreadableUsageIsNamed)),
  whenPharmacy(collected("1425 checkDrugTimelineColumnsAndLinesFollowTheIssueDay", checkDrugTimelineColumnsAndLinesFollowTheIssueDay)),
  whenPharmacy(collected("1425 checkDrugTimelineIsHeldUntilReadAfterAChange", checkDrugTimelineIsHeldUntilReadAfterAChange)),
  whenPharmacy(collected("1425 checkPrescriptionSaveReachesTheTimelineWhileAnEditorIsOpen", checkPrescriptionSaveReachesTheTimelineWhileAnEditorIsOpen)),
];
