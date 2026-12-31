"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("./runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord, RX_TEST_AM, RX_TEST_12H, RX_TEST_PRN} = require("./rx_support");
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
      ...["1", "3"].map(kind => read([], {supplements: [{kind, text: "合成透析日"}], started_on: start, ended_on: end})),
      ...["unknown", "conflict", "omitted"].map(status => read([instruction(undefined, {status})])),
      ...["2", "3", "5"].map(form => read([instruction(alternate, fields)], {form})),
    ]) {
      assert.equal(unresolved.dates.length, 0);
      assert.ok(unresolved.reasons.length);
    }
    // A confirmed daily instruction supplies its own dates even for a taper.
    // The line must not fill in its missing times, frequency or quantity.
    const taper = read([instruction({pattern: "daily"}, fields)], {supplements: [{kind: "1", text: "漸減"}]});
    assert.deepEqual([taper.first, taper.last, taper.dates.length], [start, end, 13]);
    assert.match(taper.reasons.join(), /用法の補足あり.*原本で確認/);
    for (const date of taper.dates) {
      const [day] = taper.byDate.get(date);
      assert.equal(day.perDay, undefined);
      assert.equal(day.quantity, undefined);
      assert.equal(day.usesLineTimes, false);
      assert.equal(h.run("rxScheduleDayText")(day), "回数・時点は要確認");
    }
    const interval = {interval_days: 2, started_on: start, ended_on: end};
    for (const [bounds, missing, known] of [
      [{started_on: null}, "開始日", "終了日"], [{ended_on: null}, "終了日", "開始日"],
      [{started_on: "2028-02-30"}, "開始日", "終了日"], [{ended_on: "2027-02-29"}, "終了日", "開始日"],
    ]) {
      const unresolved = read([], {...interval, ...bounds});
      assert.equal(unresolved.dates.length, 0);
      assert.ok(unresolved.reasons.join().includes(missing));
      assert.ok(!unresolved.reasons.join().includes(known));
    }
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

async function checkRxScheduleTimingConflict() {
  const h = rxWorkspaceHarness(), start = "2028-01-01", end = "2028-01-05";
  const am = {...RX_TEST_AM, timings: ["morning"]}, direction_masters = {[am.code]: am};
  const line = drug({interval_days: 2, started_on: start, ended_on: end, days: 3});
  const record = rxPreviousRecord({lines: [line], rp_numbers: [1], prep_groups: [], mixes: [], instructions: [], direction_masters});
  const form = h.run("rxForm")(1, record, () => assert.fail("view must not save"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, [rp] = grid.rps();
    const show = timing => {
      for (const box of rp.timingBoxes) box.checked = box.name === "timing-" + timing;
      form.querySelector('[data-rx-view="dose"]').click();
      return form.querySelector(".rx-view-body").querySelector(".rx-schedule-view");
    };
    const conflict = show("evening");
    assert.match(content(conflict), /服用時点が用法と合いません/);
    assert.doesNotMatch(content(conflict), /最初の指定|次の指定|最初の切替|1錠/);
    assert.equal(conflict.querySelector(".rx-schedule-days"), null);
    assert.equal(rp.values().timings.join(), "evening");
    conflict.querySelector(".rx-view-drug").click();
    const corrected = show("morning");
    assert.match(content(corrected), /最初の指定.*2028-01-01.*朝.*次の指定.*2028-01-03.*朝/s);
    const details = corrected.querySelector(".rx-schedule-days");
    details.open = true; details.ontoggle();
    details.querySelector('[data-date="2028-01-03"]').click();
    assert.match(content(details.querySelector(".rx-schedule-selection")), /処方行の記載.*1錠/s);
    const read = scheduleReader(h), evening = {timings: ["evening"]};
    const listed = [instruction({pattern: "specific_dates", dates: [start], quantity: quantity("2")})];
    const saved = read(listed, evening, {direction_masters});
    assert.equal(saved.dates.length, 0);
    assert.match(saved.reasons.join(), /服用時点が用法と合いません。原本を確認してください/);
    const count = read(listed, {per_day: 2}, {direction_masters});
    assert.equal(count.dates.length, 0);
    assert.match(count.reasons.join(), /1日の回数と服用時点/);
    const clock = {entry: RX_TEST_12H, started_on: start, ended_on: end, days: 3, interval_days: 2};
    const masters = {direction_masters: {[RX_TEST_12H.code]: RX_TEST_12H}};
    for (const per_day of [1, null]) {
      const mismatch = read([], {...clock, ...evening, per_day}, masters);
      assert.equal(mismatch.dates.length, 0);
      assert.match(mismatch.reasons.join(), /1日の回数.*原本を確認/);
    }
    assert.deepEqual(doseDates(read([], {...clock, timings: ["morning", "evening"]}, masters)), [start, "2028-01-03", end]);
    const blank = read(listed, {entry: RX_TEST_12H, per_day: 1, timings: []}, masters);
    assert.equal(blank.dates.length, 0);
    assert.match(blank.reasons.join(), /1日の回数/);
    for (const entry of [{...am, name: "別の用法"}, {...am, code: "1011000004000000"}, {...am, timings: []}]) {
      assert.deepEqual(doseDates(read(listed, evening, {direction_masters: {[am.code]: entry}})), [start]);
    }
    const old = {...line.direction, edition: "20200101"};
    assert.deepEqual(doseDates(read(listed, {...evening, direction: old}, {direction_masters})), [start]);
    const twice = {...am, code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2, timings: ["morning", "evening"]};
    const pair = read(listed, {entry: twice, timings: ["evening", "morning"]}, {direction_masters: {[twice.code]: twice}});
    assert.deepEqual(doseDates(pair), [start]);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkRxScheduleFormConflict() {
  const h = rxWorkspaceHarness(), start = "2028-01-01", end = "2028-01-05";
  const record = rxPreviousRecord({lines: [drug({form: "2", timings: []})], rp_numbers: [1], prep_groups: [], mixes: [],
    instructions: [], direction_masters: {[RX_TEST_PRN.code]: RX_TEST_PRN}});
  const form = h.run("rxForm")(1, record, () => assert.fail("view must not save"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, [rp] = grid.rps(), {usage} = rp.inputs;
    for (const [key, value] of Object.entries({form: "1", times: "", days: "3", interval_days: "2", started_on: start, ended_on: end})) {
      h.type(form, value, rp.inputs[key]);
    }
    rp.querySelector('[name="timing-morning"]').checked = true;
    const show = () => {
      // A browser blurs the usage field before the view button acts, which closes its picker.
      usage.dispatchEvent({type: "blur"});
      form.querySelector('[data-rx-view="dose"]').click();
      return form.querySelector(".rx-view-body").querySelector(".rx-schedule-view");
    };
    const model = h.run("rxDoseProjection")(grid.displayRx());
    assert.equal(model.rows[0].formConflict, true);
    assert.ok(h.run("rxProblems")(form).some(problem => problem.input === rp.inputs.form));
    const before = JSON.stringify(grid.collect()), view = show();
    assert.match(content(view), /用法と剤形が一致しません。用法か剤形を選び直してください/);
    assert.doesNotMatch(content(view), /最初の指定|次の指定|最初の切替/);
    assert.equal(view.querySelector(".rx-schedule-days"), null);
    assert.equal(h.run("rxScheduleForRow")(model, model.rows[0]).dates.length, 0);
    view.querySelector(".rx-view-drug").click();
    assert.equal(document.activeElement, grid.rows()[0].inputs.drug_name);
    assert.equal(JSON.stringify(grid.collect()), before);
    h.type(form, RX_TEST_AM.name, usage);
    const draft = show();
    assert.equal(draft.querySelector(".rx-schedule-days"), null);
    draft.querySelector(".rx-view-drug").click();
    usage.focus();
    h.type(form, RX_TEST_AM.code);
    h.press(form, "Enter");
    await settle();
    assert.equal(rp.values().direction.code, RX_TEST_AM.code);
    const corrected = show();
    assert.match(content(corrected), /最初の指定.*2028-01-01.*朝.*次の指定.*2028-01-03.*朝/s);
    const details = corrected.querySelector(".rx-schedule-days");
    details.open = true; details.ontoggle();
    details.querySelector('[data-date="2028-01-03"]').click();
    assert.match(content(details.querySelector(".rx-schedule-selection")), /処方行の記載.*1錠/s);
    const listed = scheduleReader(h)([instruction({pattern: "specific_dates", dates: [start]})],
      {entry: RX_TEST_PRN}, {direction_masters: record.direction_masters});
    assert.equal(listed.dates.length, 0);
    assert.match(listed.reasons.join(), /用法と剤形が一致しません。原本を確認してください/);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkRxScheduleRecheck() {
  const h = rxWorkspaceHarness(), start = "2028-01-01", recheck = "追加指示の対象を再確認してください";
  const alternate = instruction({pattern: "every_other_day"});
  const lines = ["合成隔日錠", "合成毎日錠"].map((drug_name, i) =>
    drug({drug_name, rp_no: i + 1, started_on: start, days: 7}));
  const record = rxPreviousRecord({lines, rp_numbers: [1, 2], prep_groups: [], mixes: [], instructions: [alternate]});
  const form = h.run("rxForm")(1, record, () => assert.fail("view must not save"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, [rp] = grid.rps();
    h.type(form, "6", rp.inputs.days);
    form.querySelector('[data-rx-view="dose"]').click();
    const view = form.querySelector(".rx-view-body").querySelector(".rx-schedule-view");
    assert.ok(content(view).includes(recheck));
    assert.match(content(view), /合成隔日錠/);
    assert.doesNotMatch(content(view), /合成毎日錠|最初の指定|次の指定|最初の切替/);
    assert.equal(view.querySelector(".rx-schedule-days"), null);
    const project = h.run("rxDoseProjection"), resolve = h.run("rxScheduleForRow");
    const read = (rule, fields = {}, others = []) => {
      const item = {...rule, stale: "course", ...fields};
      const model = project({lines: lines.map(line => ({...line, ended_on: "2028-01-07"})),
        instructions: [item, ...others]});
      return model.rows.map(row => resolve(model, row));
    };
    // A confirmed daily instruction on the same drug must not hide the recheck.
    const [kept, other] = read(alternate, {}, [instruction({pattern: "daily"})]);
    assert.ok(kept.reasons.includes(recheck));
    // Every shown date comes from the confirmed instruction, never the stale one or the line.
    assert.ok(kept.dates.length);
    assert.equal([...new Set([...kept.byDate.values()].flat().map(day => day.entry?.number))].join(), "2");
    assert.equal(other, null);
    for (const [rule, fields] of [[alternate, {status: "none", value: undefined}],
      [instruction({pattern: "prn_conditional", condition: "合成の条件"}), {}]]) {
      assert.deepEqual(read(rule, fields), [null, null]);
    }
    // A stale daily instruction needs the same recheck, without any expanded date.
    const [daily, unrelated] = read(instruction({pattern: "daily", calendar_days: 7}, {starts_on: start}));
    assert.ok(daily.reasons.includes(recheck));
    assert.equal(daily.dates.length, 0);
    assert.equal(unrelated, null);
    // A lost target keeps the existing behaviour: ordinary daily drugs stay out of this section.
    assert.deepEqual(read(alternate, {stale: "target"}), [null, null]);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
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

async function checkRxScheduleRecordedDates() {
  const h = rxWorkspaceHarness(), a = "2027-01-04", b = "2027-01-05";
  const q = quantity("1", "single"), dates = {pattern: "specific_dates", dates: [a], per_day: 1, quantity: q};
  const steps = [a, b].map((date, i) => ({starts_on: date, ends_on: date, per_day: 1,
    quantity: i ? quantity("1/2", "single") : q, timings: i ? ["morning"] : []}));
  const values = [{...dates, start_basis: "unknown"}, dates, {pattern: "titration", direction: "decrease", steps},
    {pattern: "specific_dates", dates: [b]}, dates];
  const lines = ["", "透析日", "漸減", "月のみ", ""].map((text, i) => drug({rp_no: i + 1,
    drug_code: "69000000" + (i + 1), started_on: a, ended_on: b, days: 2, single: "1",
    supplements: text ? [{kind: i === 2 ? "1" : "5", text}] : []}));
  const instructions = values.map((v, i) => instruction(v, {targets: [{scope: "line", number: i + 1}]}));
  const record = rxPreviousRecord({issued_on: a, lines, instructions, rp_numbers: [1, 2, 3, 4, 5], prep_groups: [], mixes: []});
  const saved = structuredClone(record), form = h.run("rxForm")(1, record, () => assert.fail("view must not save"));
  document.body.append(form);
  try {
    await settle();
    const snapshot = () => JSON.stringify([form.grid.collect(), form.grid.collectInstructions(), h.posts, h.reads]);
    const before = snapshot(), jumps = [];
    const history = h.run("rxReadView")(record).querySelector(".rx-dose-table");
    const review = h.run("rxDoseTable")(() => record, ref => jumps.push(ref.number), "登録前の確認");
    form.querySelector('[data-rx-view="dose"]').click();
    for (const root of [history, review, form.querySelector(".rx-view-body")]) {
      if (root === history || root === review) {root.open = true; root.ontoggle();}
      const view = root.querySelector(".rx-schedule-view"), details = view.querySelectorAll(".rx-schedule-days");
      assert.equal(details.length, 5);
      for (const [i, detail] of details.entries()) {
        const row = detail.parentNode;
        if (i === 4) {
          assert.match(content(row), /朝.*1日1回.*1回 製剤量 1錠/s);
          continue;
        }
        assert.match(content(row), /回数.*時点.*確認/);
        detail.open = true; detail.ontoggle();
        const date = i === 3 ? b : a;
        detail.querySelector('[data-date="' + date + '"]').click();
        const selected = detail.querySelector(".rx-schedule-selection");
        assert.match(content(selected), /選択日.*追加指示.*回数.*時点.*確認/s);
        assert.doesNotMatch(content(row), /1日1回|処方行の記載/);
        if (i !== 2) assert.doesNotMatch(content(row), /朝/);
        if (i !== 3) assert.match(content(selected), /指示の記載.*1回 製剤量 1錠/s);
        if (i === 2) {
          assert.doesNotMatch(content(selected), /朝/);
          button(detail, "第2段階").click();
          assert.match(content(selected), /第2段階.*指示の記載.*朝.*1回 製剤量 1\/2錠/s);
        }
        if (root === history) assert.equal(selected.querySelector("button"), null);
        if (root === review) button(selected, "追加指示" + (i + 1)).click();
      }
      assert.match(content(root.querySelector(".rx-view-rule")), /1日1回/);
    }
    assert.deepEqual(jumps, [1, 2, 3, 4]);
    assert.equal(snapshot(), before);
    assert.deepEqual(record, saved);
    const read = scheduleReader(h);
    for (const text of ["朝食後", "月のみ"]) {
      const plan = read([instruction(dates, {timings: ["morning"]})], {supplements: [{kind: "5", text}]});
      const [day] = plan.byDate.get(a);
      assert.equal(day.perDay, undefined);
      assert.equal(day.quantity, undefined);
      assert.match(h.run("rxScheduleDayText")(day), /指示の記載.*朝.*1回 製剤量 1錠/);
    }
    const pending = instruction(undefined, {status: "unknown", timings: ["morning"], starts_on: a, ends_on: a});
    const pair = instruction({...dates, per_day: 2, start_basis: "unknown"});
    const split = read([pair, pending], {timings: ["morning", "evening"], per_day: 2});
    const [check, remaining] = split.byDate.get(a);
    assert.equal(check.kind, "check");
    assert.equal(check.check.number, 2);
    assert.equal(remaining.perDay, undefined);
    assert.equal(remaining.quantity, undefined);
    assert.doesNotMatch(h.run("rxScheduleDayText")(remaining), /夕|1日2回/);
    const master = {...RX_TEST_AM, timings: ["morning"]};
    const coded = read([instructions[0]], {timings: []}, {direction_masters: {[master.code]: master}});
    assert.equal(coded.fromCode, false);
    assert.doesNotMatch(h.run("rxScheduleDayText")(coded.byDate.get(a)[0]), /朝|1日1回/);
    assert.equal(read([instruction(dates)], {supplements: [{kind: "2", text: "一包化"}]}).byDate.get(a)[0].perDay, 1);
  } finally {form.remove(); h.restore();}
}

function checkRxScheduleOffDays() {
  const h = rxWorkspaceHarness(), start = "2027-01-04", end = "2027-01-05";
  try {
    const supplements = [{kind: "5", text: "透析日"}];
    for (const [value, label] of [
      [{pattern: "cycle", phase: "on", on_days: 1, off_days: 1}, "休薬"],
      [{pattern: "weekdays", weekdays: ["mon"]}, "指定の対象外"],
      [{pattern: "every_other_day"}, "指定の対象外"],
    ]) {
      for (const [notes, timings, showTime] of [[supplements, [], false], [supplements, ["morning"], true], [[], [], true]]) {
        const rx = {lines: [drug({started_on: start, ended_on: end, supplements: notes})],
          instructions: [instruction(value, {timings})]};
        const root = h.run("rxDoseTable")(() => rx);
        root.open = true; root.ontoggle();
        const days = root.querySelector(".rx-schedule-days");
        days.open = true; days.ontoggle();
        assert.ok(content(days).includes(label));
        days.querySelector('[data-date="' + end + '"]').click();
        const selected = content(days.querySelector(".rx-schedule-selection"));
        assert.ok(selected.includes(label));
        assert.equal(selected.includes("朝"), showTime, selected);
        if (!showTime) assert.doesNotMatch(content(days.parentNode), /朝|1日1回|処方行の記載/);
      }
    }
  } finally {h.restore();}
}

function checkRxScheduleAllocation() {
  const h = rxWorkspaceHarness();
  try {
    const project = h.run("rxDoseProjection"), resolve = h.run("rxScheduleForRow"), draw = h.run("rxDrawDoseView");
    const a = "2028-02-29", b = "2028-03-01", c = "2028-03-02", both = ["morning", "evening"];
    const lines = [drug(), drug({rp_no: 2, timings: ["evening"]})];
    const dates = {pattern: "specific_dates", dates: [a, c], dose_days: 2, per_day: 2};
    const targets = [{scope: "prescription"}];
    const plans = (item, drugs = lines) => {
      const record = {lines: drugs, instructions: [item]}, original = structuredClone(record);
      const model = project(record), plans = Array.from(model.rows, row => resolve(model, row));
      assert.deepEqual(record, original);
      return plans;
    };
    const first = plan => plan.byDate.get(a)[0];
    const total = quantity("6", "total"), single = quantity("1/2", "single", "potency");
    function checkSharedTotal(item, drugs, note) {
      const root = document.createElement("div");
      draw(root, {lines: drugs, instructions: [item]}, "dose");
      const view = root.querySelector(".rx-schedule-view");
      const details = view.querySelectorAll(".rx-schedule-days");
      assert.equal(details.length, 2);
      for (const detail of details) {
        detail.open = true; detail.ontoggle();
        assert.match(content(detail), note);
        button(detail, "次の月").click();
        detail.querySelector('[data-date="' + c + '"]').click();
        assert.match(content(detail.querySelector(".rx-schedule-selection")), note);
      }
      assert.doesNotMatch(content(view), /6錠|1日2回|処方行の記載|時点未定/);
      assert.match(content(root.querySelector(".rx-view-rule")), /全量 製剤量 6錠/, "the original remains visible");
    }
    const sameRp = [drug(), drug({drug_code: "690000002"})];
    for (const timings of [undefined, ["morning"]]) {
      const item = instruction({pattern: "specific_dates", dates: [a, c], quantity: total},
        {targets: [{scope: "rp", number: 1}], timings});
      for (const plan of plans(item, sameRp)) {
        assert.deepEqual(doseDates(plan), [a, c]);
        for (const date of plan.dates) {
          const [day] = plan.byDate.get(date);
          assert.equal(day.quantity, undefined);
          assert.equal(day.doseNote, "この薬の用量は原本で確認");
        }
      }
      checkSharedTotal(item, sameRp, /朝.*この薬の用量は原本で確認/s);
    }
    for (const scope of ["prescription", "rp", "line"]) {
      const refs = scope === "prescription" ? targets : [1, 2].map(number => ({scope, number}));
      for (const timings of [undefined, both]) for (const q of [quantity("3"), total, single]) {
        const item = instruction({...dates, quantity: q}, {targets: refs, timings});
        for (const [i, plan] of plans(item).entries()) {
          assert.deepEqual(doseDates(plan), [a, c]);
          assert.equal(first(plan).timings.join(), both[i]);
          assert.equal(first(plan).perDay, undefined);
          assert.equal(first(plan).quantity, undefined);
          assert.match(first(plan).doseNote, /用量・回数/);
        }
      }
    }
    for (const timings of [undefined, both]) {
      const item = instruction({...dates, quantity: total}, {targets, timings});
      const [only] = plans(item, [drug({timings: both, per_day: 2})]);
      assert.equal(first(only).quantity, total);
      assert.equal(first(only).perDay, 2);
      checkSharedTotal(item, lines, /用量・回数は原本で確認/);
    }
    const shared = {timings: both, per_day: 2, quantity: quantity("3")};
    const evening = {timings: ["evening"], per_day: 1, quantity: quantity("0.5", "single")};
    const alternating = instruction({pattern: "alternating", steps: [shared, evening], dose_days: 3},
      {starts_on: a, ends_on: c, targets});
    const morning = {timings: ["morning"], per_day: 1, quantity: total};
    checkSharedTotal({...alternating, value: {...alternating.value, steps: [morning, evening]}},
      sameRp, /第1段階.*朝.*用量・回数は原本で確認/s);
    const [am, pm] = plans(alternating);
    assert.deepEqual([am.first, am.change, am.next], [a, b, c]);
    assert.deepEqual(doseDates(am), [a, c]);
    assert.equal(first(am).timings.join(), "morning");
    assert.equal(first(am).quantity, undefined);
    assert.equal(first(am).perDay, undefined);
    const excluded = am.byDate.get(b)[0];
    assert.deepEqual([excluded.kind, excluded.step, excluded.quantity, excluded.perDay], ["excluded", 2, undefined, undefined]);
    assert.equal(pm.byDate.get(b)[0].quantity, undefined);
    assert.equal(pm.byDate.get(b)[0].perDay, undefined);
    const [onlyEvening] = plans(alternating, [lines[1]]);
    assert.equal(onlyEvening.byDate.get(b)[0].quantity, evening.quantity);
    assert.equal(onlyEvening.byDate.get(b)[0].perDay, 1);
    const reversed = {...alternating, value: {...alternating.value, steps: [evening, shared]}};
    const [secondOnly] = plans(reversed);
    assert.deepEqual(doseDates(secondOnly), [b]);
    assert.equal(secondOnly.byDate.get(b)[0].step, 2);
    const root = document.createElement("div");
    draw(root, {lines: [lines[0]], instructions: [alternating]}, "dose");
    const view = root.querySelector(".rx-schedule-view"), detail = view.querySelector(".rx-schedule-days");
    detail.open = true; detail.ontoggle();
    assert.equal(button(detail, "第2段階"), null);
    assert.match(content(view), /指示上の服用日数 3日/);
    button(detail, "次の月").click();
    detail.querySelector('[data-date="' + b + '"]').click();
    assert.match(content(detail.querySelector(".rx-schedule-selection")), /第2段階.*指定の対象外/s);
    assert.doesNotMatch(content(view), /時点未定|0\.5錠|3錠|1日2回|処方行の記載/);
    draw(root, {lines: [drug({timings: ["noon"]})], instructions: [alternating]}, "dose");
    assert.equal(root.querySelector(".rx-schedule-days"), null);
    assert.match(content(root.querySelector(".rx-schedule-view")), /該当する段階は原本で確認/);
    const taper = instruction({pattern: "titration", steps: [
      {starts_on: a, ends_on: a, quantity: single, per_day: 2},
      {starts_on: c, ends_on: c, quantity: total, per_day: 2},
    ]}, {targets, timings: both});
    const full = drug({timings: both, per_day: 2, rp_no: 2});
    for (const plan of plans(taper, [lines[0], full])) {
      assert.equal(first(plan).quantity, undefined);
      assert.equal(first(plan).perDay, undefined);
      assert.equal(plan.byDate.get(c)[0].quantity, undefined);
      assert.match(plan.byDate.get(c)[0].doseNote, /用量・回数/);
    }
    const [limited] = plans(taper, [lines[0]]), [complete] = plans(taper, [full]);
    assert.equal(first(limited).quantity, single);
    assert.equal(first(limited).perDay, undefined);
    assert.equal(limited.byDate.get(c)[0].quantity, undefined);
    assert.equal(complete.byDate.get(c)[0].quantity, total);
    assert.equal(first(complete).perDay, 2);
    const [untimed] = plans({...taper, timings: undefined}, [drug({timings: []}), lines[1]]);
    assert.equal(first(untimed).quantity, undefined);
    assert.equal(untimed.byDate.get(c)[0].quantity, undefined);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkRxScheduleUncoveredInterval() {
  const h = rxWorkspaceHarness();
  try {
    const project = h.run("rxDoseProjection"), resolve = h.run("rxScheduleForRow"), draw = h.run("rxDrawDoseView");
    const start = "2028-03-01", next = "2028-03-03", end = "2028-03-05", other = "2028-03-02";
    const pm = drug({rp_no: 2, timings: ["evening"], direction: null, usage: "夕食後", usage_read: "manual",
      started_on: start, ended_on: end, interval_days: 2});
    const lines = [drug(), pm];
    const am = instruction({pattern: "specific_dates", dates: [other], quantity: quantity("6", "total")},
      {targets: [{scope: "prescription"}], timings: ["morning"], starts_on: other, ends_on: other});
    const record = {lines, instructions: [am]}, original = structuredClone(record);
    const model = project(record);
    const morning = resolve(model, model.rows[0]), evening = resolve(model, model.rows[1]);
    assert.deepEqual(doseDates(morning), [other]);
    assert.deepEqual(doseDates(evening), [start, next, end]);
    assert.equal(morning.byDate.get(other)[0].quantity, undefined, "timing does not narrow the original target list");
    assert.deepEqual([evening.first, evening.next, evening.last], [start, next, end]);
    assert.equal(evening.reasons.length, 0);
    assert.equal(evening.courses.length, 1);
    for (const date of evening.dates) {
      const [day] = evening.byDate.get(date);
      assert.equal(day.entry, null);
      assert.equal(day.timings.join(), "evening");
      assert.equal(day.quantity, undefined);
    }
    const root = document.createElement("div");
    draw(root, record, "dose");
    const row = root.querySelector(".rx-schedule-view").lastElementChild;
    assert.match(content(row), /2日ごと.*夕.*2028-03-01.*2028-03-05/s);
    assert.doesNotMatch(content(row), /追加指示|朝|指示の対象外|6錠/);
    const detail = row.querySelector(".rx-schedule-days");
    detail.open = true; detail.ontoggle();
    detail.querySelector('[data-date="' + next + '"]').click();
    assert.match(content(detail.querySelector(".rx-schedule-selection")), /3月3日.*処方行.*夕.*処方行の記載/s);
    assert.doesNotMatch(content(detail), /追加指示|朝|6錠/);
    assert.deepEqual(record, original);
    const read = scheduleReader(h);
    for (const timings of [undefined, ["evening"], ["morning", "evening"]]) {
      const conflict = read([{...am, timings}], pm);
      assert.equal(conflict.dates.length, 0);
      assert.match(conflict.reasons.join(), /間隔と追加指示/);
    }
    const missing = read([am], {...pm, ended_on: null});
    assert.equal(missing.dates.length, 0);
    assert.match(missing.reasons.join(), /終了日/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkRxSchedulePeriodConflict() {
  const h = rxWorkspaceHarness();
  try {
    const start = "2028-03-01", before = "2028-03-04", date = "2028-03-05", after = "2028-03-06", end = "2028-03-07";
    const both = ["morning", "evening"], line = drug({timings: both, per_day: 2, usage: "朝夕食後",
      started_on: start, ended_on: end, amount: "2"});
    const single = quantity("1/2", "single");
    const am = instruction({pattern: "daily", per_day: 1, dose_days: 7, quantity: single},
      {timings: ["morning"], starts_on: start, ends_on: end});
    const conflict = instruction(undefined, {status: "conflict", targets: [{scope: "prescription"}],
      timings: ["morning"], starts_on: date, ends_on: date});
    const record = {lines: [line], instructions: [am, conflict]}, original = structuredClone(record);
    const root = document.createElement("div"), jumps = [];
    h.run("rxDrawDoseView")(root, record, "dose", ref => jumps.push(ref.number));
    const view = root.querySelector(".rx-schedule-view"), detail = view.querySelector(".rx-schedule-days");
    assert.match(content(view), /最初の切替.*2028-03-05.*朝.*期間要確認.*矛盾あり.*夕.*追加指示2.*矛盾あり/s);
    detail.open = true; detail.ontoggle();
    const day = d => detail.querySelector('[data-date="' + d + '"]');
    const selected = detail.querySelector(".rx-schedule-selection");
    const check = text => {
      assert.match(text, /朝.*期間要確認.*矛盾あり/s);
      assert.doesNotMatch(text, /1\/2錠|1日1回/);
      assert.match(text, /夕/);
    };
    check(content(day(date).closest(".rx-pack-member")));
    day(date).click();
    check(content(selected));
    button(selected, "追加指示1").click();
    button(selected, "追加指示2").click();
    assert.deepEqual(jumps, [1, 2]);
    for (const d of [before, after]) {
      day(d).click();
      assert.match(content(selected), /朝.*1日1回.*1\/2錠.*夕/s);
      assert.doesNotMatch(content(selected), /矛盾あり|期間要確認|追加指示2/);
    }
    assert.match(content(root.querySelector(".rx-view-rule")), /1\/2錠/);
    assert.deepEqual(record, original);
    const read = scheduleReader(h);
    for (const status of ["unknown", "conflict", "omitted"]) {
      const plan = read([{...conflict, status, starts_on: before, timings: []}, am], line);
      assert.deepEqual(doseDates(plan), [start, "2028-03-02", "2028-03-03", after, end]);
      for (const d of [before, date]) {
        assert.ok(plan.byDate.get(d).every(item => item.kind === "check" && !item.quantity && !item.perDay));
      }
    }
    const staged = instruction({pattern: "alternating", steps: [
      {quantity: single, timings: ["morning"]}, {quantity: quantity("3"), timings: ["evening"]},
    ]});
    const stage = read([staged, conflict], line).byDate.get(date)[0];
    assert.deepEqual([stage.kind, stage.entry.number, stage.step, stage.check.number], ["check", 1, 1, 2]);
    for (const q of [single, quantity("3"), quantity("6", "total")]) {
      const daily = instruction({pattern: "daily", quantity: q, per_day: 2});
      const plan = read([conflict, daily], line), items = plan.byDate.get(date);
      const pm = items.find(d => d.kind === "dose");
      assert.equal(pm.timings.join(), "evening");
      assert.equal(pm.quantity, q === single ? single : undefined);
      assert.equal(pm.perDay, undefined);
      assert.match(pm.doseNote, /回数/);
      assert.equal(plan.byDate.get(after)[0].quantity, q);
      assert.equal(plan.byDate.get(before)[0].perDay, 2);
    }
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkRxSchedulePendingAfterCourse() {
  const h = rxWorkspaceHarness();
  try {
    const read = scheduleReader(h), start = "2028-03-01", last = "2028-03-02", next = "2028-03-03";
    const day = "2028-03-05", end = "2028-03-07", morning = ["morning"];
    const line = drug({timings: ["morning", "evening"], per_day: 2, started_on: start, ended_on: end});
    const daily = instruction({pattern: "daily", quantity: quantity("1/2", "single"), dose_days: 2},
      {timings: morning, starts_on: start, ends_on: last});
    const pending = instruction(undefined, {status: "conflict", timings: morning, starts_on: next, ends_on: day});
    for (const status of ["conflict", "unknown", "omitted"]) {
      const plan = read([{...pending, status}, daily], line);
      for (const d of plan.dates) {
        const items = plan.byDate.get(d), checks = items.filter(item => item.kind === "check");
        assert.ok(items.some(item => item.kind === "dose" && item.timings.join() === "evening"));
        assert.equal(checks.length, Number(next <= d && d <= day));
        if (checks.length) {
          assert.equal(checks[0].check.number, 1);
          assert.equal(checks[0].timings.join(), "morning");
          assert.ok(!checks[0].quantity && !checks[0].perDay);
        }
        assert.equal(items.some(item => item.kind === "dose" && item.timings.includes("morning")), d <= last);
      }
    }
    // A pending date alone cannot extend the calendar, even between two confirmed periods.
    const later = {...daily, starts_on: "2028-03-06", ends_on: end};
    const only = read([daily, pending, later], {...line, timings: morning, per_day: 1});
    assert.deepEqual(Array.from(only.dates), [start, last, "2028-03-06", end]);
    const combined = read([daily, {...pending, timings: []}], line).byDate.get(day);
    assert.deepEqual(Array.from(combined, item => item.timings.join()).sort(), ["evening", "morning"]);
    assert.ok(combined.every(item => item.kind === "check"));
    const record = {lines: [line], instructions: [daily, pending]}, original = structuredClone(record);
    const root = document.createElement("div"), jumps = [];
    h.run("rxDrawDoseView")(root, record, "dose", ref => jumps.push(ref));
    const detail = root.querySelector(".rx-schedule-days");
    detail.open = true; detail.ontoggle();
    const buttonOn = date => detail.querySelector('[data-date="' + date + '"]');
    const selected = detail.querySelector(".rx-schedule-selection");
    assert.match(content(buttonOn(day).closest(".rx-pack-member")), /朝.*期間要確認.*矛盾あり/s);
    buttonOn(day).click();
    assert.match(content(selected), /追加指示2.*朝.*期間要確認.*矛盾あり/s);
    assert.match(content(selected), /処方行.*夕/s);
    assert.doesNotMatch(content(selected), /追加指示1|1\/2錠/);
    assert.equal(selected.querySelectorAll("button").length, 2);
    button(selected, "追加指示2").click();
    button(selected, "処方行").click();
    assert.equal(jumps[0].number, 2);
    assert.equal(jumps[1].row.position, 1);
    buttonOn(last).click();
    assert.match(content(selected), /追加指示1.*朝.*1\/2錠/s);
    buttonOn(end).click();
    assert.doesNotMatch(content(selected), /朝|期間要確認|追加指示/);
    assert.deepEqual(record, original);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkRxScheduleBoundaries() {
  const h = rxWorkspaceHarness();
  try {
    const read = scheduleReader(h), leap = "2028-02-29", a = "2028-03-01", b = "2028-03-02", c = "2028-03-05";
    const stage = (day, n) => ({starts_on: day, ends_on: day, days: 1, quantity: quantity(n)});
    const taper = {pattern: "titration", direction: "decrease", calendar_days: 2, steps: [stage(a, "2"), stage(c, "1")]};
    for (const [fields, line] of [[{starts_on: a}, {}], [{}, {started_on: a}]]) {
      const plan = read([instruction(taper, fields)], line);
      assert.deepEqual(doseDates(plan), [a]);
      assert.deepEqual([plan.courses[0].end, plan.next, plan.byDate.has(c)], [b, undefined, false]);
      assert.match(plan.reasons.join(), /第2段階.*暦日数/);
      assert.deepEqual(doseDates(read([instruction({...taper, calendar_days: 5}, fields)], line)), [a, c]);
    }
    assert.equal(read([instruction(taper)]).dates.length, 0, "unanchored steps must still fit the calendar");
    const notes = {supplements: [{kind: "3", text: "隔日"}], started_on: a, ended_on: c};
    for (const value of [{pattern: "weekdays", weekdays: ["wed", "thu", "fri"]},
      {pattern: "specific_dates", dates: [a, b]}, {pattern: "cycle", on_days: 2, off_days: 1, phase: "on"},
      {pattern: "daily"}, {...taper, calendar_days: 5}]) {
      const plan = read([instruction(value)], notes);
      assert.equal(plan.dates.length, 0);
      assert.match(plan.reasons.join(), /隔日/);
    }
    const alternate = {pattern: "every_other_day"};
    assert.deepEqual(doseDates(read([instruction(alternate)], notes)), [a, "2028-03-03", c]);
    assert.equal(read([instruction(alternate, {starts_on: b})], notes).dates.length, 0);
    assert.equal(read([], {...notes, interval_days: 3}).dates.length, 0);
    assert.deepEqual(doseDates(read([], {...notes, interval_days: 2})), [a, "2028-03-03", c]);
    const line = {timings: ["morning", "evening"], per_day: 2, started_on: leap, ended_on: b};
    const morning = instruction({...taper, calendar_days: 3, steps: [stage(leap, "2"), stage(b, "1")]},
      {timings: ["morning"]});
    const evening = instruction({pattern: "daily"}, {timings: ["evening"]});
    for (const rules of [[morning, evening], [evening, morning], [morning]]) {
      const plan = read(rules, line), days = plan.byDate.get(a);
      assert.equal(days.find(d => d.kind === "gap").timings.join(), "morning");
      assert.equal(days.find(d => d.kind === "dose").timings.join(), "evening");
      assert.equal(plan.reasons.length, 0);
    }
    const same = read([morning, {...evening, timings: ["morning"]}], line);
    assert.match(same.reasons.join(), /重なって/);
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
    assert.equal(resolve(changed, changed.rows[0]).dates.length, 0);
    assert.match(resolve(changed, changed.rows[0]).reasons.join(), /対象を再確認/);
    field.value = "";
    const reverted = read();
    assert.equal(resolve(reverted, reverted.rows[0]).first, "2028-01-03");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function checkRxScheduleOtherCourse() {
  const h = rxWorkspaceHarness();
  try {
    const project = h.run("rxDoseProjection"), resolve = h.run("rxScheduleForRow");
    const start = "2028-01-01", end = "2028-01-05", dates = [start, "2028-01-03", end];
    const lines = [1, 2].map(rp_no => drug({rp_no, drug_code: "69000000" + rp_no,
      started_on: start, ended_on: end, interval_days: rp_no === 2 ? 2 : null, days: rp_no === 2 ? 3 : 5}));
    for (const scope of ["line", "rp"]) {
      const grid = h.run("rxGrid")({lines, rp_numbers: [1, 2]});
      const item = instruction({pattern: "specific_dates", dates: ["2028-01-02"]}, {targets: [{scope, number: 1}]});
      grid.loadInstructions([item], {mode: "edit"});
      const [first] = grid.rps();
      for (const value of [start, "2028-01-02", start]) {
        first.inputs.started_on.value = value;
        const view = project(grid.displayRx()), [a, b] = view.rows;
        const plan = resolve(view, b);
        assert.deepEqual(doseDates(plan), dates);
        assert.equal(plan.reasons.length, 0);
        if (value === start) assert.deepEqual(doseDates(resolve(view, a)), ["2028-01-02"]);
        else {
          assert.equal(view.instructions[0].stale, "course");
          assert.equal(view.instructions[0].keys.size, 0);
          assert.equal(resolve(view, a).dates.length, 0);
          assert.match(resolve(view, a).reasons.join(), /対象を再確認/);
        }
      }
      grid.removeRow(grid.rows()[0]);
      const removed = project(grid.displayRx());
      assert.equal(removed.instructions[0].stale, "target");
      assert.equal(resolve(removed, removed.rows[0]).dates.length, 0);
    }
    const stale = instruction(undefined, {stale: "course", targets: [{scope: "line", number: 2}]});
    const view = project({lines, instructions: [stale]});
    assert.equal(resolve(view, view.rows[1]).dates.length, 0);
    assert.match(resolve(view, view.rows[1]).reasons.join(), /対象を再確認/);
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
      assert.match(content(details), /表示月 2028年01月/);
      assert.match(content(selected), /選択日 2027年12月31日.*追加指示1.*第1段階/s);
      assert.equal(date("2028-01-01").getAttribute("aria-pressed"), "false");
      button(details, "前の月").click();
      assert.equal(date(a).getAttribute("aria-pressed"), "true");
      button(details, "次の月").click();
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
  whenPharmacy(collected("1727 頓服から内服に変えたら用法を選び直すまで日程と日別の量を表示しない", checkRxScheduleFormConflict)),
  whenPharmacy(collected("1727 用法マスターと服用時点の矛盾を直すまで間隔や指定日から日別の量を表示しない", checkRxScheduleTimingConflict)),
  whenPharmacy(collected("1727 再確認が必要な指示の薬は理由を残し、毎日薬の日付を展開しない", checkRxScheduleRecheck)),
  whenPharmacy(collected("1727 段階と時点の重なり・空白・数量基準を保つ", checkRxScheduleStages)),
  whenPharmacy(collected("1727 起点不明や用法補足があるときは指定日・段階の記載と薬別の回数を区別する", checkRxScheduleRecordedDates)),
  whenPharmacy(collected("1727 用法の補足がある休薬日や対象外の日に処方行の時点を補わない", checkRxScheduleOffDays)),
  whenPharmacy(collected("1727 共有指示を薬と段階の時点に絞り、共通の指示量と回数を割り当てない", checkRxScheduleAllocation)),
  whenPharmacy(collected("1727 朝だけの指定日を処方全体に追加しても夕の隔日指示を保つ", checkRxScheduleUncoveredInterval)),
  whenPharmacy(collected("1727 矛盾する日と時点だけを期間要確認にし、他の指示量を保つ", checkRxSchedulePeriodConflict)),
  whenPharmacy(collected("1727 朝の確定期間が終わっても表示中の日の未確認指示を残し、日を増やさない", checkRxSchedulePendingAfterCourse)),
  whenPharmacy(collected("1727 段階の暦日数と隔日補足を守り、朝の空白と毎夕を区別する", checkRxScheduleBoundaries)),
  whenPharmacy(collected("1727 行の削除・訂正・取消で日程の対象を差し替えない", checkRxScheduleScope)),
  whenPharmacy(collected("1727 指定日の対象の期間を訂正しても別剤の隔日表示を保つ", checkRxScheduleOtherCourse)),
  whenPharmacy(collected("1727 合成G01〜G06で日程と不均等量の時点コードを混同しない", checkRxMixedSchedule)),
  whenPharmacy(collected("1727 入力・履歴・レビューで月を移動し、前回Doで日付を引き継がない", checkRxScheduleView)),
];
