"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("./runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, RX_TEST_AM} = require("./rx_support");
const {collected, whenPharmacy} = require("./registry");
const timeline = require("../../fixtures/rx_timeline_cases_e_h.json");

const quantity = (amount, meaning = "day", basis = "product") => ({amount, unit: "錠", meaning, basis});
const drug = (fields = {}) => rxElectronicLine("合成同名錠", {timings: ["morning"], ...fields});
const instruction = (value, fields = {}) => ({kind: "schedule", status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "line", number: 1}], value, ...fields});
const doseDates = plan => Array.from(plan.dates).filter(date => plan.byDate.get(date).some(d => d.kind === "dose"));
function scheduleReader(h) {
  const project = h.run("rxDoseProjection"), resolve = h.run("rxScheduleForRow");
  return (instructions, line = {}, extra = {}) => {
    const record = {issued_on: "2027-12-30", lines: [drug(line)], instructions, ...extra};
    const before = structuredClone(record), model = project(record), result = resolve(model, model.rows[0]);
    assert.deepEqual(record, before);
    return result;
  };
}

function checkRxScheduleDates() {
  const h = rxWorkspaceHarness();
  try {
    const read = scheduleReader(h), start = "2027-12-31", end = "2028-01-12";
    const fields = {starts_on: start, ends_on: end};
    const alternate = {pattern: "every_other_day", start_basis: "specified_date", calendar_days: 13, dose_days: 7};
    const expected = [start, "2028-01-02", "2028-01-04", "2028-01-06", "2028-01-08", "2028-01-10", end];
    const plan = read([instruction(alternate, fields)]);
    assert.deepEqual(doseDates(plan), expected);
    assert.equal(plan.byDate.get("2028-01-01")[0].kind, "excluded");
    assert.deepEqual([plan.first, plan.next, plan.last], [start, "2028-01-02", end]);
    assert.deepEqual(doseDates(read([instruction(alternate, {starts_on: start})])), expected);
    assert.deepEqual(doseDates(read([], {started_on: start, ended_on: end, interval_days: 2})), expected);
    assert.equal(read([], {started_on: start, days: 7}), null);
    assert.equal(read([instruction({pattern: "daily", calendar_days: 7}, {starts_on: start})]), null);
    assert.equal(read([instruction({pattern: "prn_conditional", condition: "合成の条件"})]), null);
    const shifted = read([instruction(alternate, {starts_on: "2028-01-01"})]);
    assert.deepEqual([shifted.first, shifted.next], ["2028-01-01", "2028-01-03"]);
    const odd = [start, "2028-01-01", "2028-01-03"];
    assert.deepEqual(doseDates(read([instruction({pattern: "specific_dates", dates: [...odd].reverse()})])), odd);
    const weekly = {pattern: "weekdays", weekdays: ["mon", "wed", "fri"], calendar_days: 7};
    const week = n => read([instruction({...weekly, dose_days: n}, {starts_on: start})]);
    assert.deepEqual(doseDates(week(3)), [start, "2028-01-03", "2028-01-05"]);
    for (const n of [1, 4]) {
      assert.equal(week(n).dates.length, 0);
      assert.match(week(n).reasons.join(), /実服用日数/);
    }
    assert.deepEqual(doseDates(read([instruction({...weekly, weekdays: ["sun"]}, {starts_on: start})])), ["2028-01-02"]);
    const cycle = {pattern: "cycle", phase: "off", on_days: 2, off_days: 1, cycles: 2, calendar_days: 6};
    const rest = read([instruction(cycle, {starts_on: "2028-02-28"})]);
    assert.equal(rest.byDate.get("2028-02-28")[0].kind, "rest");
    assert.equal(rest.byDate.get("2028-03-02")[0].kind, "rest");
    assert.deepEqual(doseDates(rest), ["2028-02-29", "2028-03-01", "2028-03-03", "2028-03-04"]);
    const on = read([instruction({...cycle, phase: "on", on_days: 7, off_days: 7, calendar_days: 15}, {starts_on: start})]);
    assert.deepEqual([on.change, on.last], ["2028-01-07", "2028-01-14"]);
    assert.equal(doseDates(on).length, 8);
    for (const unresolved of [
      read([instruction({...cycle, phase: "unknown"}, {starts_on: start})]),
      read([instruction({...cycle, cycles: 1}, {starts_on: start})]),
      read([instruction({...alternate, start_basis: "unknown"}, {ends_on: end})], {started_on: start}),
      ...["after_current_finish", "first_dose"].map(start_basis => read([instruction({...alternate, start_basis})])),
      read([instruction({pattern: "every_other_day"}, {ends_on: end})]),
      read([instruction({pattern: "every_other_day"}, {starts_on: start})]),
      read([instruction(alternate, fields)], {interval_days: 3, started_on: start}),
      read([], {started_on: start, interval_days: 2, days: 7}),
      read([], {started_on: start, ended_on: end, interval_days: 2, direction: null, usage_read: "rule"}),
      read([instruction({pattern: "daily"}, fields)], {supplements: [{kind: "3", text: "隔日"}]}),
      read([], {interval_days: 2, started_on: start, ended_on: end}, {instruction_state: "unavailable", instructions: undefined}),
      read([instruction({pattern: "daily"}, fields)], {supplements: [{kind: "1", text: "漸減"}]}),
      ...["1", "3"].map(kind => read([], {supplements: [{kind, text: "合成透析日"}], started_on: start, ended_on: end})),
      ...["unknown", "conflict", "omitted"].map(status => read([instruction(undefined, {status})])),
      ...["2", "3", "5"].map(form => read([instruction(alternate, fields)], {form})),
    ]) {
      assert.equal(unresolved.dates.length, 0);
      assert.ok(unresolved.reasons.length);
    }
    const interval = {interval_days: 2, started_on: start, ended_on: end};
    assert.equal(read(undefined, interval).dates.length, 0);
    assert.deepEqual(doseDates(read(undefined, interval, {header: {patient_id: 1}})), expected);
    assert.equal(read([], {supplements: [{kind: "5", text: "透析日のみ"}]}), null);
    const leap = read([], {started_on: "2027-02-28", ended_on: "2027-03-02", interval_days: 2});
    assert.deepEqual(doseDates(leap), ["2027-02-28", "2027-03-02"]);
    const limit = n => read([instruction({pattern: "every_other_day", calendar_days: n}, {starts_on: start})]);
    assert.equal(limit(3650).dates.length, 3650);
    assert.equal(limit(3651).dates.length, 0);
    const dates = Array.from({length: 61}, (_, n) => h.run("shiftDay")(start, n));
    const listed = dates => read([instruction({pattern: "specific_dates", dates})]);
    assert.deepEqual(doseDates(listed(dates.slice(0, 60))), dates.slice(0, 60));
    for (const invalid of [dates, [start, start], ["2027-02-29"], ["2028-01-01T00:00:00Z"]]) {
      assert.equal(listed(invalid).dates.length, 0);
    }
  } finally {h.restore();}
}

function checkRxScheduleStages() {
  const h = rxWorkspaceHarness();
  try {
    const read = scheduleReader(h), jan = "2028-01-31", feb = "2028-02-01", last = "2028-02-02";
    const first = {starts_on: jan, ends_on: jan, quantity: quantity("2.00"), timings: ["evening"]};
    const second = {starts_on: last, ends_on: last, quantity: quantity("1/2", "single", "potency"), timings: ["morning"]};
    const titrate = steps => instruction({pattern: "titration", direction: "decrease", steps});
    const line = {timings: ["morning", "evening"], per_day: 2, portions: ["1.50", "0.5"], portion_codes: ["合成甲", ""]};
    const plan = read([titrate([second, first])], line);
    assert.deepEqual(doseDates(plan), [jan, last]);
    assert.equal(plan.byDate.get(feb)[0].kind, "gap");
    assert.equal(plan.byDate.get(jan)[0].step, 2);
    assert.equal(plan.courses[0].steps[0].step, 2);
    const unknown = read([instruction({...titrate([first, second]).value, start_basis: "unknown"})], line);
    assert.equal(unknown.dates.length, 0);
    assert.equal(unknown.courses[0].steps.length, 2);
    assert.equal(plan.byDate.get(jan)[0].timings.join(), "evening");
    assert.deepEqual(plan.byDate.get(last)[0].quantity, second.quantity);
    const overlap = read([titrate([{...first, ends_on: last}, second])], line);
    assert.equal(overlap.byDate.get(last).length, 2);
    assert.match(overlap.reasons.join(), /重なって/);
    const partial = read([titrate([{days: 2, quantity: first.quantity}, second])], line);
    assert.deepEqual(doseDates(partial), [last]);
    assert.match(partial.reasons.join(), /第1段階/);
    const alternate = steps => read([instruction({pattern: "alternating", steps}, {starts_on: jan, ends_on: last})], line);
    const parts = Array.from({length: 21}, (_, i) => ({quantity: quantity(String(i + 1))}));
    const alt = alternate(parts.slice(0, 2));
    assert.deepEqual(Array.from(alt.dates, date => alt.byDate.get(date)[0].quantity.amount), ["1", "2", "1"]);
    assert.equal(alternate(parts.slice(0, 20)).courses[0].steps.length, 20);
    assert.equal(alternate(parts).dates.length, 0);
    const one = instruction({pattern: "specific_dates", dates: [jan, feb]}, {timings: ["evening"]});
    const two = instruction({pattern: "specific_dates", dates: [feb, last]}, {timings: ["morning"]});
    const split = read([two, one], line);
    assert.equal(split.courses[0].entry.number, 2);
    assert.equal(split.byDate.get(jan)[0].timings.join(), "evening");
    assert.equal(split.byDate.get(last)[0].timings.join(), "morning");
    assert.equal(split.byDate.get(feb).length, 2);
    assert.equal(split.reasons.length, 0);
    const morning = {...line, started_on: feb, ended_on: last};
    assert.match(read([one], morning).reasons.join(), /指定日の重複・件数・範囲/);
    const scoped = read([{...one, starts_on: jan, ends_on: feb}], morning);
    assert.deepEqual(doseDates(scoped), [jan, feb, last]);
    assert.equal(scoped.byDate.get(jan)[0].timings.join(), "evening");
    assert.equal(scoped.byDate.get(last)[0].timings.join(), "morning");
    assert.equal(scoped.byDate.get(last)[0].entry, null);
    assert.equal(scoped.byDate.get(last)[0].quantity, undefined, "never divide the daily amount");
    const same = read([two, {...two, value: {...two.value, quantity: first.quantity}}], line);
    assert.match(same.reasons.join(), /重なって/);
    assert.equal(same.byDate.get(last).length, 2);
    assert.equal(read([one]).dates.length, 0, "a morning line cannot acquire an evening instruction");
    const master = {...RX_TEST_AM, timings: ["morning"]};
    const coded = read([instruction(two.value)], {timings: []}, {direction_masters: {[master.code]: master}});
    assert.ok(coded.fromCode);
    assert.ok(!read([two], {timings: []}, {direction_masters: {[master.code]: master}}).fromCode);
    const unplaced = read([instruction({pattern: "specific_dates", dates: [jan], per_day: 2})], {timings: []});
    assert.equal(unplaced.byDate.get(jan)[0].timings.length, 0);
    assert.match(unplaced.reasons.join(), /時点/);
  } finally {h.restore();}
}

function checkRxScheduleScope() {
  const h = rxWorkspaceHarness();
  try {
    const project = h.run("rxDoseProjection"), resolve = h.run("rxScheduleForRow");
    const lines = [drug(), drug({drug_code: "690000002"}), drug({rp_no: 2})];
    const item = instruction({pattern: "weekdays", weekdays: ["mon"]},
      {starts_on: "2028-01-01", ends_on: "2028-01-07"});
    const before = project({lines, instructions: [item]});
    const after = project({lines, instructions: []});
    assert.equal(resolve(before, after.rows[0]), null);
    for (const [prior, current] of [[before, after], [after, before]]) {
      assert.notEqual(Boolean(resolve(prior, prior.rows[0])), Boolean(resolve(current, current.rows[0])));
      assert.equal(resolve(current, current.rows[1]), null);
      assert.equal(current.rows[1].slots.join(), "morning");
    }
    for (const [target, total] of [[{scope: "rp", number: 1}, 2], [{scope: "prescription"}, 3]]) {
      const view = project({lines, instructions: [{...item, targets: [target]}]});
      const plans = view.rows.map(row => resolve(view, row)).filter(Boolean);
      assert.equal(plans.length, total);
      for (const plan of plans) assert.equal(plan.byDate.get("2028-01-03")[0].entry, view.instructions[0]);
    }
    const grid = h.run("rxGrid")({lines, rp_numbers: [1, 1, 2]});
    grid.loadInstructions([item], {mode: "edit"});
    const read = () => project(grid.displayRx());
    const original = read(), [row] = grid.rows();
    grid.removeRow(row);
    assert.equal(original.index.current(), false);
    assert.equal(read().instructions[0].stale, "target");
    assert.ok(read().rows.every(row => row.instructions.length === 0));
    grid.undo();
    const restored = read();
    assert.equal(resolve(restored, restored.rows[0]).key, original.rows[0].key);
    const field = grid.rpOf(row).inputs.started_on;
    field.value = "2028-01-04";
    const changed = read();
    assert.equal(changed.instructions[0].stale, "course");
    assert.equal(resolve(changed, changed.rows[0]), null);
    field.value = "";
    const reverted = read();
    assert.equal(resolve(reverted, reverted.rows[0]).first, "2028-01-03");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function checkRxMixedSchedule() {
  const h = rxWorkspaceHarness();
  try {
    assert.ok(timeline.synthetic);
    const read = scheduleReader(h);
    const example = id => timeline.cases.find(c => c.id === id);
    const event = id => example(id).events[0].detail;
    const {first, A, B} = event("G01"), end = example("G01").entry.through;
    const dates = example("G01").expected.facts.dates;
    assert.deepEqual(doseDates(read([instruction({pattern: A}, {starts_on: first, ends_on: end})])), dates.A);
    // The fixture's odd calendar rule is not a stored pattern. Only explicit dates support it.
    assert.equal(read([instruction({pattern: B}, {starts_on: first, ends_on: end})]).dates.length, 0);
    const odd = ["2026-12-31", "2027-01-01", "2027-01-03"];
    assert.deepEqual(doseDates(read([instruction({pattern: "specific_dates", dates: odd})])), dates.B);
    const {weekdays, from, through, dose_days} = event("G02");
    const weekly = instruction({pattern: "weekdays", weekdays, dose_days}, {starts_on: from, ends_on: through});
    const {used_quantity} = example("G02").entry;
    assert.deepEqual(doseDates(read([weekly], {total_quantity: String(used_quantity), days: 3})),
      ["2027-01-04", "2027-01-11", "2027-01-18"]);
    const dialysis = event("G03");
    const note = {supplements: [{kind: "5", text: "透析日"}]};
    assert.equal(read([], note), null);
    assert.deepEqual(doseDates(read([instruction({pattern: "specific_dates", dates: dialysis.dates})], note)),
      ["2027-01-04", "2027-01-06"]);
    const {on, off, phase, cycles} = event("G04");
    const cycle = read([instruction({pattern: "cycle", on_days: on, off_days: off, phase, cycles, calendar_days: 7},
      {starts_on: from})]);
    assert.deepEqual(doseDates(cycle), ["2027-01-04", "2027-01-05", "2027-01-06"]);
    assert.deepEqual([cycle.change, cycle.dates.at(-1)], ["2027-01-07", "2027-01-10"]);
    const {start, steps} = event("G05");
    const taper = read([instruction({pattern: "titration", direction: "custom", steps: steps.map((n, i) => {
      const date = h.run("shiftDay")(start, i);
      return {starts_on: date, ends_on: date, quantity: quantity(String(n))};
    })})]);
    assert.deepEqual(Array.from(taper.dates, date => taper.byDate.get(date)[0].quantity.amount), ["1", "2", "1"]);
    const missing = event("G06"), {portions} = example("G06").entry;
    const lines = [missing.A, missing.B].map((times, i) => drug({rp_no: i + 1, drug_name: "合成G06" + (i + 1),
      per_day: 2, timings: [], amount: "3.00", portions: (i ? portions.B : portions.A).map(String),
      portion_codes: times.map(code => code || "")}));
    const instructions = [
      instruction({pattern: "alternating", steps: [1, 2].map(n => ({quantity: quantity(String(n))}))},
        {starts_on: from, ends_on: "2027-01-05"}),
      instruction({pattern: "specific_dates", dates: [from]}, {targets: [{scope: "rp", number: 2}]}),
    ];
    const root = document.createElement("div");
    h.run("rxDrawDoseView")(root, {lines, instructions}, "dose");
    const view = root.querySelector(".rx-schedule-view");
    assert.match(content(view), /G061.*交互投与.*時点未定.*G062.*服用時点を特定できません/s);
    const detail = view.querySelectorAll(".rx-schedule-days").at(-1);
    detail.open = true; detail.ontoggle();
    detail.querySelector('[data-date="2027-01-04"]').click();
    const selected = content(detail.querySelector(".rx-schedule-selection"));
    assert.match(selected, /1日量 3.00錠.*1錠（時点コード 空欄）・2錠（時点コード evening）/s);
    assert.doesNotMatch(selected, /1回量|追加指示1|合成G061/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

async function checkRxScheduleView() {
  const h = rxWorkspaceHarness();
  try {
    const a = "2027-12-31", b = "2028-01-02";
    const item = instruction({pattern: "titration", direction: "decrease", steps: [
      {starts_on: a, ends_on: a, quantity: quantity("1.00")},
      {starts_on: b, ends_on: b, quantity: quantity("1/2", "single", "potency")},
    ]}, {starts_on: a, ends_on: b, targets: [{scope: "line", number: 2}]});
    const record = rxPreviousRecord({lines: [drug(), drug({drug_code: "690000002"})], prep_groups: [], mixes: [],
      rp_numbers: [1, 1], instructions: [item], period_confirmed_at: null});
    const saved = structuredClone(record);
    const form = h.run("rxForm")(1, record, () => {});
    document.body.append(form);
    await settle();
    const {grid} = form, jump = [];
    const snapshot = () => JSON.stringify([grid.collect(), grid.collectInstructions(), form.dataset.unsaved, h.reads, h.posts]);
    const history = h.run("rxReadView")(record).querySelector(".rx-dose-table");
    const review = h.run("rxDoseTable")(() => record, ref => jump.push(ref));
    const before = snapshot();
    form.querySelector('[data-rx-view="dose"]').click();
    for (const root of [history, review, form.querySelector(".rx-view-body")]) {
      if (root !== form.querySelector(".rx-view-body")) {root.open = true; root.ontoggle();}
      const view = root.querySelector(".rx-schedule-view");
      assert.match(content(view), /2行目.*合成同名錠.*適用開始.*2027-12-31.*1日 製剤量 1.00錠/s);
      const details = view.querySelector(".rx-schedule-days");
      assert.equal(details.querySelectorAll("button").length, 0, "no day controls while closed");
      details.open = true; details.ontoggle();
      const selected = details.querySelector(".rx-schedule-selection");
      const date = value => details.querySelector('[data-date="' + value + '"]');
      date(a).click();
      assert.equal(date(a).getAttribute("aria-pressed"), "true");
      button(details, "次の月").click();
      assert.equal(date(a), null);
      assert.match(content(selected), /2027年12月31日.*追加指示1.*第1段階/s);
      date("2028-01-01").click();
      assert.match(content(selected), /段階の指定なし/);
      assert.doesNotMatch(content(selected), /休薬|錠/);
      date(b).click();
      assert.match(content(selected), /第2段階.*1回 力価 1\/2錠/s);
      button(details, "前の月").click();
      button(details, "第2段階").click();
      assert.equal(date(b).getAttribute("aria-pressed"), "true");
      if (root === history) assert.equal(selected.querySelector("button"), null);
      if (root === review) {
        button(selected, "追加指示1").click();
        assert.equal(jump[0].number, 1);
        h.model.patient = 2;
        button(selected, "追加指示1").click();
        button(details, "前の月").click();
        assert.ok(date(b));
        assert.equal(jump.length, 1);
        h.model.patient = 1;
      }
    }
    assert.equal(snapshot(), before, "selection leaves the draft, period status and network unchanged");
    assert.deepEqual(record, saved);
    const root = document.createElement("div"), draw = h.run("rxDrawDoseView");
    draw(root, record, "prep");
    assert.equal(root.querySelector(".rx-schedule-view"), null);
    draw(root, {...record, version: 4, instructions: []}, "dose");
    assert.equal(root.querySelector(".rx-schedule-view"), null);
    const previous = [];
    grid.loadInstructions([item], {mode: "copy", source: {id: 7, version: 3}, previous});
    const copy = h.run("rxDoseProjection")(grid.displayRx());
    const pending = h.run("rxScheduleForRow")(copy, copy.rows[1]);
    assert.equal(previous.length, 1);
    assert.equal(pending.dates.length, 0);
    assert.match(pending.reasons.join(), /再確認/);
    form.remove();
  } finally {h.restore();}
}

module.exports = [
  whenPharmacy(collected("1727 隔日・曜日・指定日・休薬を暦日と照合し、未定の日付を補わない", checkRxScheduleDates)),
  whenPharmacy(collected("1727 段階と時点の重なり・空白・数量基準を保つ", checkRxScheduleStages)),
  whenPharmacy(collected("1727 行の削除・訂正・取消で日程の対象を差し替えない", checkRxScheduleScope)),
  whenPharmacy(collected("1727 合成G01〜G06で日程と不均等量の時点コードを混同しない", checkRxMixedSchedule)),
  whenPharmacy(collected("1727 入力・履歴・レビューで月を移動し、前回Doで日付を引き継がない", checkRxScheduleView)),
];
