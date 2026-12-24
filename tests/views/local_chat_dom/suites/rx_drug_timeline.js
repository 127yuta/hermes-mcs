"use strict";
// 薬の年表（#1425）: bars, gaps, words, keys, the empty and failed reads, stale answers and the two other views.
const assert = require("node:assert/strict"), vm = require("node:vm");
const {StubEvent, document, sandbox, content, find, findAll, button, settle} = require("../runtime");
const {collected, whenPharmacy} = require("../registry");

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
function dtData(fields = {}) {
  const item = (prescription_id, position, start, end, extra = {}) => ({prescription_id, position, issued_on: start,
    temporary: false, line_kind: "regular", mark: "period", start, end, derivation: "started_days", reason: null,
    lane: 0, changes: null, added: false, comparison: "first", ...extra});
  return {
    from: "2026-07-01", to: "2026-12-31", today: "2026-12-24", history_revision: "r1", earlier_on: "2026-06-01",
    voided_count: 2, has_history: true,
    prescriptions: [dtRx(11, "2026-08-01", [dtLine(1, "合成薬A錠", "1")]),
      dtRx(12, "2026-09-01", [dtLine(1, "合成薬A錠", "2"), dtLine(2, "合成頓服", "1", {line_kind: "prn", days: null, times: 5,
        direction: {form: "2", form_name: "", code: "0X0XXXXXXXXX0000", supplements: []}})]),
      dtRx(13, "2026-09-20", [dtLine(1, "合成薬A錠", "3", {days: 3})], {prescription_kind: "temporary"})],
    rows: [
      {key: "code:a", name: "合成薬A錠", code_system: "mhlw_medicine", drug_code: "690000011",
        items: [item(11, 1, "2026-08-01", "2026-08-14", {derivation: "issue_day_substituted"}),
          item(12, 1, "2026-09-01", "2026-09-14", {changes: ["変更 合成薬A錠（1日量 1錠 → 2錠）"], comparison: "ok"}),
          item(13, 1, "2026-09-20", "2026-09-22", {temporary: true, comparison: "temporary"})],
        gaps: [{from: "2026-08-15", to: "2026-08-31", days: 17, estimated: true}]},
      {key: "code:b", name: "合成頓服", code_system: "mhlw_medicine", drug_code: "690000012",
        items: [item(12, 2, "2026-09-01", null, {mark: "point", line_kind: "prn", derivation: null, added: true,
          changes: [], comparison: "ok"})], gaps: []},
    ],
    absences: [{absence_id: 1, kind: "hospital", started_on: "2026-08-20", ended_on: "2026-08-25"}],
    visits: [{visit_id: 7, visit_date: "2026-09-10", kind: "pharmacy.home_visit", status: "done"},
      {visit_id: 6, visit_date: "2026-08-25", kind: "pharmacy.home_visit", status: "done"},
      {visit_id: 8, visit_date: "2026-11-01", kind: "pharmacy.home_visit", status: "planned"}],
    ...fields};
}
function dtHarness(answers) {
  const requests = [];
  let live = true;
  const read = (kind, params) => {
    requests.push({kind, params});
    const next = answers.shift();
    return typeof next === "function" ? next() : next instanceof Error ? Promise.reject(next) : Promise.resolve({timeline: next});
  };
  const box = sandbox.drugTimeline(1, () => live, read);
  document.body.append(box);
  return {box, requests, leave: () => {live = false; box.remove();}};
}
const key = (target, name) => {
  const event = new StubEvent("keydown", {bubbles: true, cancelable: true});
  event.key = name;
  target.dispatchEvent(event);
  return event;
};
const marks = box => findAll(box, node => node.tagName === "button" && String(node.className).split(" ").includes("dt-mark"));
const label = node => node.getAttribute("aria-label") || "";
// Short dates carry the year only outside the current year, so expectations use the page's own formatter.
const day = date => vm.runInContext("dayLabel", sandbox)(date);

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
    const bars = all.filter(node => node.className.includes("dt-bar"));
    assert.equal(bars.length, 4);
    const changed = bars.find(node => node.className.includes("dt-changed"));
    assert.equal(label(changed), `合成薬A錠、服用期間 ${day("2026-09-01")}〜${day("2026-09-14")}、1日量 2錠、処方元 合成医院、変更`);
    assert.equal(changed.dataset.from, "2026-09-01");
    assert.equal(changed.dataset.to, "2026-09-14");
    assert.ok(Number(changed.style["--span"]) > 0 && Number(changed.style["--from"]) > 0);
    const estimated = bars.find(node => node.className.includes("dt-estimated"));
    assert.match(label(estimated), /交付日から数えた目安/);
    assert.match(estimated.textContent, /1日量 1錠/);
    assert.match(bars.find(node => node.className.includes("dt-temporary")).textContent, /臨時/);
    const point = bars.find(node => node.className.includes("dt-point"));
    assert.match(point.textContent, /頓/);
    assert.equal(label(point), `合成頓服、処方日 ${day("2026-09-01")}、1回量 1錠、処方元 合成医院、期間を数えない薬、この処方元で新しく出た薬`);
    const gap = all.find(node => node.className.includes("dt-gap"));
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
    const target = all.find(node => node.className.includes("dt-changed"));
    target.onclick();
    const detail = find(h.box, node => node.className === "dt-detail");
    assert.equal(document.activeElement, detail);
    assert.match(content(detail), /前回との違い[\s\S]*1日量 1錠 → 2錠/);
    assert.match(content(detail), /服用開始日と日数から計算/);
    assert.ok(button(detail, "この処方を開く"));
    key(detail, "Escape");
    assert.equal(document.activeElement, target, "Escape returns to the bar the detail came from");
    all.find(node => node.className.includes("dt-gap")).onclick();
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
  const item = (prescription_id, position, start, end, extra) => ({prescription_id, position, issued_on: start, temporary: false,
    line_kind: "regular", mark: "period", start, end, derivation: "started_days", reason: null, lane: 0, changes: null,
    added: false, comparison: "first", switched_from: null, ...extra});
  return dtData({
    prescriptions: [dtRx(11, "2026-08-01", [dtLine(1, "合成薬A錠", "1")]),
      dtRx(12, "2026-09-01", [dtLine(1, "合成薬B錠", "2"), base.prescriptions[1].lines[1]])],
    rows: [
      {key: "code:a", name: "合成薬B錠", members: ["code:a", "code:c"], code_system: "mhlw_medicine", drug_code: "690000013",
        items: [item(11, 1, "2026-08-01", "2026-08-14", {drug_key: "code:a", drug_name: "合成薬A錠"}),
          item(12, 1, "2026-09-01", "2026-09-14", {drug_key: "code:c", drug_name: "合成薬B錠", comparison: "ok",
            switched_from: {key: "code:a", name: "合成薬A錠"}, changes: ["薬 合成薬A錠 → 合成薬B錠"]})], gaps: []},
      {key: "code:b", name: "合成頓服", members: ["code:b"], code_system: "mhlw_medicine", drug_code: "690000012",
        items: [item(12, 2, "2026-09-01", null, {mark: "point", line_kind: "prn", derivation: null, drug_key: "code:b",
          drug_name: "合成頓服"})], gaps: []},
    ],
    links: [{link_id: 5, version: 1, created_by: 7, created_at: 1797000000, a: {key: "code:a", name: "合成薬A錠", found: true},
      b: {key: "code:c", name: "合成薬C錠", found: false}}],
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
    if (select) select.value = "code:b";
    return options.collect ? options.collect() : true;
  };
  sandbox.dtCanLink = () => true;
  try {
    const h = dtHarness([dtJoined(), dtJoined(), dtJoined()]);
    try {
      button(h.box, "年表を開く").onclick();
      await settle();
      const switched = marks(h.box).find(node => node.textContent.includes("⇄切替"));
      assert.ok(switched, "the bar where the drug changes carries the switch in words");
      assert.match(label(switched), /^合成薬B錠、服用期間.*、切替$/);
      switched.onclick();
      const detail = find(h.box, node => node.className === "dt-detail");
      assert.match(content(detail), /切替[\s\S]*合成薬A錠 から切り替え/);
      await button(detail, "同じ薬の続きとして結ぶ").onclick();
      await settle();
      assert.equal(reviews[0].title, "同じ薬の続きとして結びますか？");
      assert.equal(reviews[0].fields[0][0], "患者");
      const options = findAll(reviews[0].controls[0], node => node.tagName === "option").map(node => node.textContent);
      assert.deepEqual(options, ["選んでください", `合成頓服（最新の処方日 ${day("2026-09-01")}）`], "only the other rows, unranked");
      assert.deepEqual(posts, [["pharmacy/drug-link.create", {patient: 1, a: "code:c", b: "code:b"}]]);
      assert.equal(h.requests.length, 2, "the timeline is read again after a join");
      assert.equal(document.activeElement.textContent, "合成薬B錠", "focus returns to the joined row");
      const links = find(h.box, node => node.className === "dt-links");
      assert.match(content(links), /結んだ薬[\s\S]*合成薬A錠 ⇄ 合成薬C錠（合成薬C錠は有効な処方に見つかりません）/);
      const remove = button(links, "外す");
      assert.equal(remove.getAttribute("aria-label"), "合成薬A錠 と 合成薬C錠 の結びを外す");
      await remove.onclick();
      await settle();
      assert.equal(reviews[1].title, "結びを外しますか？");
      assert.deepEqual(posts[1], ["pharmacy/drug-link.remove", {id: 5, expected_version: 1}]);
      assert.equal(h.requests.length, 3);
    } finally {
      h.leave();
    }
    sandbox.dtCanLink = () => false;
    const other = dtHarness([dtJoined()]);
    try {
      button(other.box, "年表を開く").onclick();
      await settle();
      marks(other.box).find(node => node.textContent.includes("⇄切替")).onclick();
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

module.exports = [
  whenPharmacy(collected("1425 checkDrugTimelineReadsOnlyWhenOpened", checkDrugTimelineReadsOnlyWhenOpened)),
  whenPharmacy(collected("1425 checkDrugTimelineWordsCarryEveryMark", checkDrugTimelineWordsCarryEveryMark)),
  whenPharmacy(collected("1425 checkDrugTimelineKeysAndDetail", checkDrugTimelineKeysAndDetail)),
  whenPharmacy(collected("1425 checkDrugTimelineEmptyAndFailed", checkDrugTimelineEmptyAndFailed)),
  whenPharmacy(collected("1425 checkDrugTimelineDropsStaleAnswers", checkDrugTimelineDropsStaleAnswers)),
  whenPharmacy(collected("1425 checkDrugTimelineDayAndViews", checkDrugTimelineDayAndViews)),
  whenPharmacy(collected("1425 checkDrugTimelinePrintsOnlyWhatWasRecorded", checkDrugTimelinePrintsOnlyWhatWasRecorded)),
  whenPharmacy(collected("1425 checkDrugTimelineJoinsAndRemovesDrugs", checkDrugTimelineJoinsAndRemovesDrugs)),
];
