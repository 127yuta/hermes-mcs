"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, settle} = require("./runtime");
const {rxWorkspaceHarness, rxElectronicLine, rxPreviousRecord} = require("./rx_support");
const {whenPharmacy, collected} = require("./registry");

const first = "2028-01-01", seventh = "2028-01-07", change = "2028-01-08", last = "2028-01-14";
const morning = ["morning"], evening = ["evening"];
const drug = (rp_no, name, extra = {}) => rxElectronicLine("合成錠" + name, {rp_no, drug_code: "69000000" + rp_no,
  timings: morning, started_on: first, ended_on: last, days: 14, ...extra});
const freeTextDrug = h => drug(1, "原文", {entry: {code: h.run("RX_EP_DUMMY"), name: "合成の原文用法"}, timings: []});
const both = (rp, name) => drug(rp, name, {entry: {code: "1012040400000000", name: "１日２回朝夕食後　服用", per_day: 2},
  amount: "2", single: "1", timings: ["morning", "evening"]});
const quantity = (amount, basis = "product") => ({amount, unit: "錠", meaning: "single", basis});
const ref = number => ({scope: "line", number});
const instruction = (kind, value, starts_on, ends_on, timings = morning, targets = [ref(1)]) =>
  ({kind, status: "confirmed", targets, value, starts_on, ends_on, timings, origin: {kind: "manual"}});
const pack = (method, start, end, times, targets) => instruction("packing", {method}, start, end, times, targets);
const processRule = (method, start, end = last, targets, amount) => instruction("processing",
  {method, confirmation: {status: "confirmed"}, ...(amount && {quantity: quantity(amount)})}, start, end, morning, targets);
const daily = (amount, start, end, times) => instruction("schedule", {pattern: "daily", quantity: quantity(amount)}, start, end, times);
function mixed() {
  const lines = [both(1, "A"), drug(2, "B", {started_on: change, days: 7, one_pack: true}), drug(3, "E", {one_pack: true})];
  const prep_groups = [{group_no: 1, label: "朝食後", kind: "one_pack", positions: [2, 3], timings: morning}];
  const instructions = [pack("one_pack", first, seventh),
    instruction("packing", {method: "separate", reason: "timing"}, change, last),
    instruction("processing", {method: "crush", confirmation: {status: "confirmed"}}, first, "2028-01-10", evening)];
  return rxPreviousRecord({lines, instructions, prep_groups, rp_numbers: [1, 2, 3], mixes: [], issued_on: first});
}

function compare(h, rx) {
  const model = h.run("rxDoseProjection")(rx);
  return h.run("rxScheduleDiff")(model, new Map(model.rows.map(row => [row, h.run("rxSchedulePeriods")(row)])));
}
function open(panel) {
  panel.open = true;
  panel.ontoggle();
  return panel;
}
function select(panel, day) {
  const field = panel.querySelector("select");
  field.value = day;
  for (const type of ["input", "change"]) field.dispatchEvent(new StubEvent(type, {bubbles: true}));
}
const axes = result => Array.from(result, item => [item.row.position, item.timing, ...item.axes]);
const visible = panel => panel.querySelectorAll(".rx-change-row");

function checkRecordedScheduleChanges() {
  const h = rxWorkspaceHarness();
  try {
    const dates = {pattern: "specific_dates", dates: [change], quantity: quantity("1"), per_day: 1};
    const steps = [first, change].map((starts_on, i) => ({starts_on, ends_on: i ? last : seventh,
      quantity: quantity(i ? "1/2" : "1"), per_day: 1}));
    for (const [value, supplements] of [
      [{...dates, start_basis: "unknown"}, []],
      [dates, [{kind: "5", text: "透析日"}]],
      [{pattern: "titration", steps, direction: "decrease"}, [{kind: "1", text: "漸減"}]],
      [{pattern: "specific_dates", dates: [change]}, [{kind: "5", text: "月のみ"}]],
    ]) {
      const lines = [drug(1, "A", {supplements, single: "1"}), drug(2, "B", {started_on: change})];
      const rx = {lines, instructions: [instruction("schedule", value, undefined, undefined, [])]};
      const [held, normal] = compare(h, rx).compare(change);
      assert.deepEqual([...held.axes], ["前後不明"]);
      assert.deepEqual([...normal.axes], ["期間開始"]);
      assert.match(held.after.warnings.join(), /回数.*時点.*確認/);
      assert.equal(held.after.fields["回数"], undefined);
      assert.equal(held.after.fields["用量"], undefined);
      if (value.steps) {
        assert.doesNotMatch(held.before.warnings.join(), /処方行の1回量/);
        assert.match(held.after.warnings.join(), /処方行の1回量と照合してください/);
        assert.match(held.before.fields["指示の記載"][0], /第1段階.*1回 製剤量 1錠/);
        assert.match(held.after.fields["指示の記載"][0], /第2段階.*1回 製剤量 1\/2錠/);
      }
      const root = document.createElement("div");
      h.run("rxDrawDoseView")(root, rx, "dose");
      const panel = open(root.querySelector(".rx-change"));
      select(panel, change);
      const [row] = visible(panel);
      assert.match(content(row), /前後不明.*選択日 2028-01-08.*追加指示1/s);
      assert.doesNotMatch(content(row.querySelector("strong")), /^朝/);
      for (const side of row.querySelectorAll(".rx-change-side")) {
        assert.doesNotMatch(content(side), /1日1回|服用指定の対象外|用量　/);
      }
    }
  } finally {h.restore();}
}

function checkDailyAndRestRecords() {
  const h = rxWorkspaceHarness();
  try {
    const supplements = [{kind: "5", text: "透析日"}];
    const lines = [drug(1, "連日", {supplements, started_on: change, days: 7}), drug(2, "周期", {supplements})];
    const dailyRule = instruction("schedule", {pattern: "daily", quantity: quantity("1/2"), per_day: 1}, change, last, []);
    const cycle = instruction("schedule", {pattern: "cycle", phase: "on", on_days: 1, off_days: 1}, first, last, [], [ref(2)]);
    const rx = {lines, instructions: [dailyRule, cycle]};
    const panel = open(open(h.run("rxDoseTable")(() => rx)).querySelector(".rx-change"));
    select(panel, change);
    const [dailyRow, cycleRow] = visible(panel);
    const selected = row => content(row.querySelectorAll(".rx-change-side")[1]);
    assert.match(selected(dailyRow), /指示の記載.*1回 製剤量 1\/2錠/s);
    assert.match(selected(cycleRow), /指示の記載.*休薬/s);
    for (const row of [dailyRow, cycleRow]) {
      assert.match(content(row.querySelector("strong")), /前後不明/);
      assert.match(selected(row), /用法の補足あり/);
      assert.doesNotMatch(selected(row), /朝|1日1回|用量　|休薬の指定/);
    }
    const explicit = compare(h, {...rx, instructions: [dailyRule, {...cycle, timings: morning}]}).compare(change);
    assert.match(explicit[1].after.fields["指示の記載"][0], /朝.*休薬/);
    const plain = compare(h, {...rx, lines: [drug(1, "通常", {started_on: change}), lines[1]]}).compare(change);
    assert.deepEqual([...plain[0].axes], ["期間開始"]);
    assert.equal(plain[0].after.fields["回数"][0], "1日1回");
  } finally {h.restore();}
}

function checkRecordedScheduleWarnings() {
  const h = rxWorkspaceHarness();
  try {
    const supplements = [{kind: "1", text: "漸減"}];
    const line = drug(1, "A", {single: "1", supplements});
    const steps = [{starts_on: first, ends_on: seventh, quantity: quantity("1")},
      {starts_on: change, ends_on: last, quantity: quantity("1/2")}];
    const staged = steps => instruction("schedule", {pattern: "titration", direction: "decrease", steps}, first, last, []);
    const rules = [processRule("crush", first), processRule("crush", change)];
    const read = (schedule, extra = rules, lines = [line]) =>
      compare(h, {lines, instructions: [schedule, ...extra]}).compare(change)[0];
    const schedule = staged(steps), calls = [];
    const rx = {lines: [line], instructions: [schedule, ...rules]};
    const table = open(h.run("rxDoseTable")(() => rx, ref => calls.push(ref.number)));
    const panel = open(table.querySelector(".rx-change"));
    select(panel, change);
    const [before, after] = visible(panel)[0].querySelectorAll(".rx-change-side");
    assert.doesNotMatch(content(before), /加工指示が重複|処方行の1回量|追加指示3/);
    assert.match(content(after), /加工指示が重複/);
    assert.match(content(after), /処方行の1回量と照合してください/);
    assert.match(content(after), /指示の記載.*第2段階.*1回 製剤量 1\/2錠/s);
    assert.doesNotMatch(content(after), /1日1回|用量　|服用の指定|朝/);
    for (const link of after.querySelectorAll("button")) link.click();
    assert.deepEqual(calls, [1, 2, 3]);
    const held = read(schedule);
    assert.deepEqual([...held.axes], ["前後不明"]);
    assert.equal(held.after.kind, "unknown");
    assert.equal(held.after.quantity, undefined);
    assert.equal(held.after.fields["回数"], undefined);
    assert.equal(held.after.fields["加工"], undefined);
    assert.doesNotMatch(read(schedule, [rules[0], processRule("suspend", change)]).after.warnings.join(), /加工指示が重複/);
    assert.doesNotMatch(read(schedule, [rules[0], {...rules[1], timings: evening}]).after.warnings.join(), /加工指示が重複/);
    assert.match(read(schedule, [processRule("crush", first, seventh), processRule("crush", "2028-01-09")])
      .after.warnings.join(), /粉砕の指定に空白/);
    assert.match(read(schedule, [{...rules[1], value: undefined, status: "unknown"}]).after.warnings.join(), /加工の範囲未確定/);
    assert.match(read(schedule, [pack("one_pack", first, last), pack("separate", change, last)]).after.warnings.join(),
      /包装指示が重複/);
    const half = drug(1, "A", {single: "0.5", supplements});
    assert.doesNotMatch(read(schedule, rules, [half]).after.warnings.join(), /処方行の1回量/);
    const shared = read({...schedule, targets: [ref(1), ref(2)]}, rules, [line, drug(2, "B")]);
    assert.match(shared.after.warnings.join(), /この薬の用量は原本で確認/);
    assert.doesNotMatch(shared.after.warnings.join(), /処方行の1回量/);
    assert.doesNotMatch(shared.after.fields["指示の記載"].join(), /錠/);
    const unplaced = freeTextDrug(h);
    unplaced.direction.supplements = supplements;
    for (const blocked of [
      read(staged([steps[0], {...steps[1], starts_on: "2028-01-09"}])),
      read(staged([{...steps[0], ends_on: change}, steps[1]])),
      read(instruction("schedule", {pattern: "specific_dates", dates: [change], start_basis: "unknown"}, undefined, last, [])),
      read(schedule, rules, [unplaced]),
      read(schedule, [{...instruction("schedule", undefined, change, change), status: "unknown"}, ...rules]),
    ]) {
      assert.equal(blocked.after.kind, "unknown");
      assert.doesNotMatch(blocked.after.warnings.join(), /加工指示が重複|処方行の1回量/);
      assert.equal(blocked.after.fields["加工"], undefined);
    }
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkUnassignedScheduleTiming(supplement) {
  const h = rxWorkspaceHarness();
  try {
    const line = both(1, "A"), calls = [];
    line.direction.supplements = [supplement];
    const am = daily("1/2", first, last, morning);
    const rules = [first, change].map(start => ({...processRule("crush", start), timings: evening}));
    const rx = {lines: [line, drug(2, "B")], instructions: [am, ...rules]};
    const original = structuredClone(rx);
    const table = open(h.run("rxDoseTable")(() => rx, ref => calls.push([ref.number, ref.timing])));
    const panel = open(table.querySelector(".rx-change"));
    select(panel, change);
    const pm = visible(panel).find(row => content(row.querySelector("strong")).includes("夕"));
    const [before, after] = pm.querySelectorAll(".rx-change-side");
    assert.match(content(after), /加工指示が重複/);
    assert.match(content(before), /追加指示2/);
    assert.doesNotMatch(content(before), /加工指示が重複|追加指示3/);
    assert.doesNotMatch(content(after), /追加指示1|1日1回|1錠|1\/2錠|用量　|加工　/);
    for (const link of after.querySelectorAll("button")) link.click();
    assert.deepEqual(calls, [[2, "evening"], [3, "evening"]]);
    const at = (record, time) => compare(h, record).compare(change).find(item => item.timing === time);
    const held = at(rx, "evening");
    assert.deepEqual([...held.axes], ["前後不明"]);
    for (const state of [held.before, held.after]) {
      assert.equal(state.kind, "unknown");
      assert.equal(state.quantity, undefined);
      assert.deepEqual(Object.keys(state.fields), []);
    }
    assert.match(at(rx, "morning").after.fields["指示の記載"].join(), /1\/2錠/);
    assert.doesNotMatch(content(table.querySelector(".rx-dose-grid")), /合成錠A/);
    assert.match(content(table.querySelector(".rx-dose-grid")), /合成錠B/);
    const outside = content(table.querySelector(".rx-dose-outside"));
    assert.match(outside, /合成錠A.*日ごとの指示を確認/s);
    assert.ok(outside.includes(supplement.text));
    // The display must not change which times a preparation edit can select.
    assert.deepEqual([...h.run("rxDoseProjection")(rx).rows[0].slots], ["morning", "evening"]);
    const ordinary = structuredClone(rx);
    ordinary.lines[0].direction.supplements = [];
    const plain = open(h.run("rxDoseTable")(() => ordinary));
    assert.match(content(plain.querySelector(".rx-dose-grid")), /合成錠A/);
    assert.equal(plain.querySelector(".rx-schedule-view"), null);
    const noSchedule = {...rx, instructions: rules};
    const alone = open(h.run("rxDoseTable")(() => noSchedule));
    assert.match(content(alone.querySelector(".rx-dose-grid")), /合成錠A/);
    if (supplement.kind === "1") assert.match(content(alone.querySelector(".rx-schedule-view")), /補足だけでは日程を特定できません/);
    else assert.equal(alone.querySelector(".rx-schedule-view"), null);
    const pending = {...am, status: "unknown", value: undefined};
    const alternate = structuredClone(rx);
    alternate.lines[0].direction.supplements.push({kind: "3", text: "隔日"});
    for (const blocked of [alternate, {...rx, instructions: [pending, ...rules]},
      {...rx, instructions: [am, ...rules, {...pending, timings: evening}]}]) {
      const state = at(blocked, "evening").after;
      assert.equal(state.kind, "unknown");
      assert.doesNotMatch(state.warnings.join(), /加工指示が重複/);
    }
    for (const field of ["started_on", "ended_on"]) {
      const missing = at({...rx, lines: [{...line, [field]: null}]}, "evening").after;
      assert.doesNotMatch(missing.warnings.join(), /加工指示が重複/);
      assert.equal(missing.kind, "unknown");
    }
    assert.deepEqual(rx, original);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkScheduleChanges() {
  const h = rxWorkspaceHarness();
  try {
    const rx = mixed(), original = structuredClone(rx), diff = compare(h, rx);
    assert.deepEqual([...diff.dates], [first, change, "2028-01-11", "2028-01-15"]);
    assert.equal(diff.edition.version, rx.version);
    const rows = diff.compare(change);
    assert.deepEqual(axes(rows), [[1, "morning", "包装", "理由", "適用期間"], [1, "evening"],
      [2, "morning", "期間開始"], [3, "morning", "対象の薬"]]);
    assert.equal(rows[0].before.date, seventh);
    assert.equal(rows[0].before.fields["包装"][0], "一包化");
    assert.equal(rows[0].after.fields["包装"][0], "別包");
    assert.equal(rows[0].after.fields["理由"][0], "服用時点");
    assert.match(rows[3].after.fields["対象の薬"][0], /2行目 合成錠B・3行目 合成錠E/);
    assert.doesNotMatch(rows[3].before.fields["対象の薬"][0], /合成錠B/);
    assert.deepEqual(axes(diff.compare("2028-01-11")).slice(0, 2), [[1, "morning"], [1, "evening", "加工", "適用期間"]]);
    for (const missing of [{instructions: undefined}, {instructions: [], instruction_state: "unavailable"}]) {
      const unknown = compare(h, {...rx, ...missing}).compare(change);
      assert.ok(unknown.every(row => row.axes[0] === "前後不明" && row.after.warnings.includes("追加指示の有無を確認できません")));
    }
    const opening = diff.compare(first);
    assert.ok(opening.every(row => row.before.kind === "outside"));
    assert.deepEqual(axes(opening), [[1, "morning", "期間開始"], [1, "evening", "期間開始"],
      [2, "morning", "前後不明"], [3, "morning", "期間開始"]]);
    assert.equal(opening[2].after.kind, "outside");
    assert.ok(diff.compare("2028-01-15").every(row => row.after.kind === "outside" && row.axes[0] === "期間終了"));
    assert.deepEqual(rx, original);

    // The displayed row and timing are part of the identity even when names match.
    const same = [drug(1, "A", {usage: "朝食前"}), drug(2, "A", {usage: "朝食後"}), drug(3, "A", {timings: ["waking"]})];
    const before = pack("one_pack", first, seventh, morning, [ref(2), ref(1)]);
    const after = pack("one_pack", change, last, morning, [ref(1), ref(2)]);
    const projection = () => compare(h, {lines: same, instructions: [before, after]}).compare(change);
    assert.deepEqual(axes(projection()), [[1, "morning", "適用期間"], [2, "morning", "適用期間"], [3, "waking"]]);
    before.value.group_label = after.value.group_label = "同じ名前";
    after.targets = [ref(1)];
    const changed = projection();
    assert.deepEqual([...changed[0].axes], ["対象の薬", "適用期間"]);
    assert.notEqual(changed[0].key, changed[1].key);
    const groups = [1, 2].map(n => ({group_no: n, label: "同名", kind: "one_pack", positions: [n], timings: morning}));
    const separate = compare(h, {lines: same, prep_groups: groups, instructions: [pack("excluded", change, last, ["waking"], [ref(3)])]});
    const [a, b, c] = separate.compare(change);
    assert.match(a.after.fields["包装"][0], /一包化1/);
    assert.match(b.after.fields["包装"][0], /一包化2/);
    assert.equal(c.after.fields["包装"][0], "包外");
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkEveningOnly() {
  const h = rxWorkspaceHarness();
  try {
    const line = both(1, "朝夕"), next = "2028-01-09";
    line.timings.reverse();
    const instructions = [pack("one_pack", first, last), pack("one_pack", first, seventh, evening),
      pack("separate", change, change, evening), instruction("processing",
        {method: "crush", confirmation: {status: "confirmed"}}, first, seventh, evening),
      {...instruction("processing", undefined, change, last, evening), status: "none"}];
    const diff = compare(h, {lines: [line], instructions});
    const [am, pm] = diff.compare(change);
    assert.deepEqual(axes([am, pm]), [[1, "morning"], [1, "evening", "包装", "加工", "適用期間"]]);
    assert.equal(am.after.fields["包装"][0], "一包化");
    assert.equal(pm.after.fields["包装"][0], "別包");
    assert.match(pm.before.fields["加工"][0], /粉砕/);
    assert.equal(pm.after.fields["加工"][0], "指示なし");
    const following = diff.compare(next);
    assert.equal(following[0].after.fields["包装"][0], "一包化");
    assert.equal(following[1].after.fields["包装"], undefined, "an earlier package does not resume");
    assert.deepEqual(axes(diff.compare("2028-01-15")), [[1, "morning", "期間終了"], [1, "evening", "期間終了"]]);
    const scope = {scope: "group", number: 1};
    const group = {group_no: 1, kind: "one_pack", positions: [1, 2], timings: morning};
    const grouped = compare(h, {lines: [line, drug(2, "B")], prep_groups: [group],
      instructions: [{...instructions[3], timings: morning, targets: [scope]}]});
    const detail = grouped.compare(change)[0].before.fields;
    assert.match(detail["加工"][0], /粉砕/);
    assert.match(detail["包装"][0], /一包化/);
  } finally {h.restore();}
}

function checkScheduleBoundaries() {
  const h = rxWorkspaceHarness();
  try {
    const line = drug(1, "A"), lines = [line];
    const read = instructions => compare(h, {lines, instructions});
    assert.equal(read([]), null);
    assert.equal(read([pack("one_pack", first, last)]), null);
    assert.equal(read([{...pack("one_pack", change, last), stale: "target"}]), null);
    assert.equal(read([{...pack("separate", change, last), _needsReconfirm: true}]), null);
    assert.equal(read([instruction("injection", {technique: "single"}, change, last)]), null);
    assert.equal(compare(h, {lines: [line, drug(2, "注射", {form: "5", started_on: change})], instructions: []}), null);
    assert.equal(read([instruction("schedule", {pattern: "every_other_day"}, first, last)]), null);
    const between = (a, b) => read([a, b]).compare(change)[0];
    const more = between(daily("1/2", first, seventh), daily("1.00", change, last));
    assert.deepEqual([...more.axes], ["用量", "適用期間"]);
    assert.match(more.before.fields["用量"][0], /1回 製剤量 1\/2錠/);
    assert.match(more.after.fields["用量"][0], /1\.00錠/);
    const same = between(daily("1/2", first, seventh), daily("0.5", change, last));
    assert.deepEqual([...same.axes], ["適用期間"]);
    const note = (text, start, end) => instruction("packing", {method: "separate", reason: "other", note: text}, start, end);
    const words = between(note("夕から中止", first, seventh), note("前回の残薬", change, last));
    assert.deepEqual([...words.axes], ["補足を確認", "適用期間"]);
    assert.equal(words.after.kind, "dose");
    for (const build of [(a, b) => daily("1", a, b), (a, b) => pack("one_pack", a, b)]) {
      const overlap = between(build(first, change), build(change, last));
      assert.match(overlap.after.warnings.join(), /重複/);
      assert.equal(overlap.after.sources.size, 2);
      assert.deepEqual([...overlap.axes], ["前後不明"]);
      const gap = between(build(first, seventh), build("2028-01-09", last));
      assert.match(gap.after.warnings.join(), /空白/);
      assert.deepEqual([...gap.axes], ["前後不明"]);
    }
    const unknown = instruction("schedule", {pattern: "daily", start_basis: "unknown"}, undefined, last);
    assert.match(read([unknown, pack("separate", change, last)]).compare(change)[0].after.warnings.join(), /起点不明/);
    assert.equal(compare(h, {lines: [drug(1, "A", {ended_on: null})], instructions: [], issued_on: seventh}), null);
    const missing = compare(h, {lines: [drug(1, "A", {timings: [], started_on: null})],
      instructions: [pack("separate", change, last)], issued_on: first});
    assert.ok(!missing.dates.includes(first), "never use the prescription date");
    assert.match(missing.compare(change)[0].after.warnings.join(), /時点不明/);
    const conflict = read([{...pack("one_pack", change, last), status: "unknown", value: undefined}]);
    assert.match(conflict.compare(change)[0].after.warnings.join(), /範囲未確定/);
    // A side that already asks to recheck the target does not ask a second time.
    const stale = {...instruction("schedule", {pattern: "every_other_day"}, first, last), stale: "course"};
    const rechecked = compare(h, {lines: [line, drug(2, "B", {started_on: change})], instructions: [stale]}).compare(change);
    const reasons = position => rechecked.find(row => row.row.position === position).after.warnings.join("、");
    assert.match(reasons(1), /追加指示の対象を再確認してください/);
    assert.doesNotMatch(reasons(1), /指示の対象を確認/);
    assert.match(reasons(2), /指示の対象を確認/);
    const show = instructions => open(h.run("rxDoseTable")(() => ({lines, instructions}))).querySelector(".rx-change");
    assert.equal(show([]), null, "a simple daily prescription needs no extra control");
    const panel = open(show([daily("1", first, change), daily("1/2", change, last)]));
    assert.equal(panel.querySelector("select").value, change);
    assert.match(content(visible(panel)[0]), /前後不明.*服用指示が重複.*追加指示1.*追加指示2/s);
    assert.doesNotMatch(content(visible(panel)[0].querySelectorAll(".rx-change-side")[1]), /用量|休薬/);
  } finally {h.restore();}
}

function checkScheduleStages() {
  const h = rxWorkspaceHarness();
  try {
    const start = "2027-12-31", end = "2028-03-01";
    const lines = [drug(1, "段階", {started_on: start, ended_on: end, days: 62})];
    const step = (starts_on, ends_on, amount) => ({starts_on, ends_on, quantity: quantity(amount, "potency")});
    const a = step(start, start, "2"), b = step(first, "2028-01-31", "1.50");
    const c = step("2028-02-01", "2028-02-28", "1"), d = step("2028-02-29", end, "1/2");
    const course = steps => compare(h, {lines, instructions: [instruction("schedule", {pattern: "titration", steps}, start, end)]});
    const diff = course([d, a, b, c]);
    assert.deepEqual([...diff.dates], [start, first, "2028-02-01", "2028-02-29", "2028-03-02"]);
    const leap = diff.compare("2028-02-29")[0];
    assert.deepEqual([leap.before.step, leap.after.step], [4, 1]);
    assert.equal(leap.after.fields["用量"][0], "1回 力価 1/2錠");
    assert.deepEqual([...leap.axes], ["段階", "用量", "適用期間"]);
    assert.match(course([a, b, d]).compare("2028-02-01")[0].after.warnings.join(), /段階に空白/);
    assert.match(course([a, b, {...c, ends_on: d.starts_on}, d]).compare(d.starts_on)[0].after.warnings.join(), /重複/);
    for (const [steps, date, reason] of [
      [[a, b, d], "2028-02-01", /段階に空白/],
      [[a, b, {...c, ends_on: d.starts_on}, d], d.starts_on, /段階が重複/],
    ]) {
      const rx = {lines: [drug(1, "段階", {started_on: start, ended_on: end, days: 62,
        supplements: [{kind: "1", text: "漸減"}]})],
        instructions: [instruction("schedule", {pattern: "titration", direction: "decrease", steps}, start, end)]};
      const root = open(h.run("rxDoseTable")(() => rx)), panel = open(root.querySelector(".rx-change"));
      select(panel, date);
      const row = visible(panel)[0], [before, after] = row.querySelectorAll(".rx-change-side");
      assert.match(content(row), /前後不明/);
      assert.match(content(before), /指示の記載.*段階/);
      assert.doesNotMatch(content(before), reason);
      assert.match(content(after), /用法の補足あり.*原本で確認/);
      assert.match(content(after), reason);
      assert.doesNotMatch(content(after), /休薬|用量　|1日1回/);
    }
    const alternate = compare(h, {lines: [drug(1, "隔日", {interval_days: 2}), drug(2, "連日", {started_on: change})],
      instructions: [], prep_groups: [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: morning}]});
    assert.deepEqual([...alternate.dates], [first, change, "2028-01-15"]);
    const off = alternate.compare(change)[0];
    assert.equal(off.after.kind, "excluded");
    assert.deepEqual([...off.axes], ["服用日の違い", "対象の薬"]);
    const shared = daily("2", change, last);
    shared.targets = [ref(1), ref(2)];
    const bothRows = compare(h, {lines: [drug(1, "A"), drug(2, "B")], instructions: [shared]}).compare(change);
    assert.ok(bothRows.every(({after}) => !after.fields["用量"] && after.warnings.join().includes("原本で確認")));
  } finally {h.restore();}
}

async function checkStepTimes() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const fourth = "2028-01-04";
  const steps = [
    {starts_on: first, ends_on: "2028-01-03", quantity: quantity("2")},
    {starts_on: fourth, ends_on: seventh, timings: morning, quantity: quantity("1")},
    {starts_on: change, ends_on: last, timings: morning, quantity: quantity("1/2")},
  ];
  const schedule = instruction("schedule", {pattern: "titration", direction: "decrease", steps}, first, last);
  delete schedule.timings;
  const rx = rxPreviousRecord({lines: [freeTextDrug(h)], instructions: [schedule], prep_groups: [], mixes: [], rp_numbers: [1], issued_on: first});
  let form;
  try {
    const check = root => {
      const calls = h.reads.length + h.posts.length;
      const panel = open(root.querySelector(".rx-change"));
      select(panel, change);
      assert.equal(visible(panel).length, 1);
      const row = visible(panel)[0];
      assert.match(content(row), /朝.*段階・用量・適用期間/);
      const [before, after] = row.querySelectorAll(".rx-change-side");
      assert.match(content(before), /2028-01-07.*第2段階.*1回 製剤量 1錠.*2028-01-04〜2028-01-07/s);
      assert.match(content(after), /2028-01-08.*第3段階.*1回 製剤量 1\/2錠.*2028-01-08〜2028-01-14/s);
      assert.doesNotMatch(content(row), /前後不明|特定できません/);
      select(panel, fourth);
      const [unknown, known] = visible(panel)[0].querySelectorAll(".rx-change-side");
      assert.match(content(visible(panel)[0]), /朝.*前後不明/);
      assert.match(content(unknown), /第1段階.*服用時点を特定できません/s);
      assert.doesNotMatch(content(unknown), /用量|2錠/);
      assert.match(content(known), /第2段階.*1回 製剤量 1錠/s);
      assert.match(content(root.querySelector(".rx-schedule-view")), /第1段階.*時点未定.*2錠.*服用時点を特定できません/s);
      assert.equal(h.reads.length + h.posts.length, calls);
    };
    check(open(h.run("rxReadView")(rx).querySelector(".rx-dose-table")));
    const draft = structuredClone(rx);
    delete draft.prescription_id;
    delete draft.version;
    form = h.run("rxForm")(1, draft, () => assert.fail("preview only"));
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    form.querySelector('[data-rx-view="dose"]').click();
    check(form);
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    await settle();
    check(open(h.reviews.at(-1).controls.find(node => node.className === "rx-dose-table")));
    assert.equal(h.created().length + h.updated().length, 0);

    // Unknown dates and contradictory counts still block the whole course.
    for (const [initial, reason] of [
      [{days: 3, quantity: quantity("2")}, /第1段階の期間を特定できません/],
      [{...steps[0], timings: morning, per_day: 2}, /服用時点を特定できません/],
    ]) {
      const uncertain = {...schedule, value: {...schedule.value, steps: [initial, ...steps.slice(1)]}};
      const [blocked] = compare(h, {...rx, instructions: [uncertain]}).compare(change);
      assert.deepEqual([...blocked.axes], ["前後不明"]);
      for (const side of [blocked.before, blocked.after]) {
        assert.match(side.warnings.join(), reason);
        assert.equal(side.fields["用量"], undefined);
      }
    }
  } finally {form?.remove(); h.restore();}
}

async function checkInstructionTimes() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const line = freeTextDrug(h);
  const am = [daily("1", first, seventh), daily("1/2", change, last)];
  const instructions = [...am, daily("2", first, last, evening)];
  const rx = rxPreviousRecord({lines: [line], instructions, prep_groups: [], mixes: [], rp_numbers: [1], issued_on: first});
  const read = rules => compare(h, {...rx, instructions: rules}).compare(change);
  let form;
  try {
    assert.deepEqual(axes(read(am)), [[1, "morning", "用量", "適用期間"]]);
    const steps = am.map(({starts_on, ends_on, timings, value}) => ({starts_on, ends_on, timings, quantity: value.quantity}));
    const staged = instruction("schedule", {pattern: "titration", direction: "decrease", steps}, first, last, []);
    assert.deepEqual(axes(read([staged])), [[1, "morning", "段階", "用量", "適用期間"]]);
    const [partial] = read([{...am[0], timings: []}, am[1]]);
    assert.deepEqual([...partial.axes], ["前後不明"]);
    assert.match(partial.before.warnings.join(), /服用時点不明/);
    assert.equal(partial.before.fields["用量"], undefined);
    assert.equal(partial.after.fields["用量"][0], "1回 製剤量 1/2錠");
    const pending = {...instructions[2], _needsReconfirm: true};
    assert.deepEqual(axes(read([pending, pack("separate", change, last)])), [[1, null, "前後不明"]]);
    assert.deepEqual(axes(read([pending, ...am])), [[1, "morning", "用量", "適用期間"]]);
    const separateTimes = compare(h, {lines: [line, drug(2, "朝")],
      instructions: [instructions[2], pack("one_pack", change, last, [], [ref(1), ref(2)])]}).compare(change);
    assert.deepEqual(axes(separateTimes), [[1, "evening", "包装", "対象の薬", "適用期間"],
      [2, "morning", "包装", "対象の薬", "適用期間"]]);
    assert.equal(separateTimes[1].after.fields["対象の薬"][0], "一包化（期間内） 2行目 合成錠朝");

    const draft = {...rx};
    delete draft.prescription_id;
    delete draft.version;
    form = h.run("rxForm")(1, draft, () => assert.fail("preview only"));
    document.body.append(form);
    await settle();
    button(form, "処方内容").click();
    const check = root => {
      const calls = h.reads.length + h.posts.length;
      const panel = open(root.querySelector(".rx-change"));
      assert.equal(visible(panel).length, 1);
      assert.match(content(visible(panel)[0]), /朝.*用量・適用期間.*1回 製剤量 1錠.*追加指示1.*1回 製剤量 1\/2錠.*追加指示2/s);
      button(panel, "全件").click();
      assert.equal(visible(panel).length, 2);
      assert.match(content(visible(panel)[1]), /夕.*変更なし.*2錠.*追加指示3/s);
      const [before, after] = visible(panel)[0].querySelectorAll(".rx-change-side");
      const target = button(after, "追加指示2");
      assert.ok(button(before, "追加指示1"));
      assert.ok(target);
      assert.equal(h.reads.length + h.posts.length, calls);
      return target;
    };
    form.querySelector('[data-rx-view="dose"]').click();
    check(form);
    h.review(options => {
      check(open(options.controls.find(node => node.className === "rx-dose-table"))).click();
      return false;
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    const editor = form.querySelector(".rx-instruction-editor");
    assert.equal(editor.querySelector('[name="ix_starts_on"]').value, change);
    assert.equal(editor.querySelector('[name="ix_timing_morning"]').checked, true);
    assert.equal(editor.querySelector('[name="ix_timing_evening"]').checked, false);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {form?.remove(); h.restore();}
}

function checkMemberStepTimes() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [drug(1, "A", {single: "1", one_pack: true}),
      {...freeTextDrug(h), rp_no: 2, drug_name: "合成錠B", one_pack: true}];
    const prep_groups = [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: []}];
    const staged = steps => instruction("schedule", {pattern: "titration", direction: "decrease", steps}, first, last, [], [ref(2)]);
    const early = {starts_on: first, ends_on: seventh, quantity: quantity("2")};
    const late = {starts_on: change, ends_on: last, quantity: quantity("1/2")};
    const warning = "2行目の範囲未確定";
    for (const [before, after] of [[early, {...late, timings: evening}], [{...early, timings: evening}, late]]) {
      const rx = {lines, prep_groups, instructions: [staged([before, after])]};
      const panel = open(open(h.run("rxDoseTable")(() => rx)).querySelector(".rx-change"));
      select(panel, change);
      for (const filter of ["変更のみ", "全件"]) {
        button(panel, filter).click();
        const [a, b] = visible(panel);
        assert.match(content(a), /朝.*前後不明.*1行目.*合成錠A/s);
        assert.match(content(b), /夕.*前後不明.*2行目.*合成錠B/s);
        const [aSides, bSides] = [a, b].map(row => row.querySelectorAll(".rx-change-side"));
        for (const [i, step] of [before, after].entries()) {
          const am = content(aSides[i]), pm = content(bSides[i]);
          assert.equal(am.includes(warning), !step.timings);
          assert.match(am, /用量.*1錠.*対象の薬.*1行目 合成錠A/s);
          assert.doesNotMatch(am, /合成錠B|服用時点不明/);
          if (step.timings) assert.match(pm, /用量.*対象の薬.*2行目 合成錠B/s);
          else {
            assert.match(pm, /服用時点を特定できません/);
            assert.doesNotMatch(pm, /用量|対象の薬/);
          }
        }
      }
    }
    const known = staged([{...early, timings: morning}, {...late, timings: evening}]);
    const [a] = compare(h, {lines, prep_groups, instructions: [known]}).compare(change);
    assert.deepEqual([...a.axes], ["対象の薬"]);
    assert.match(a.before.fields["対象の薬"][0], /合成錠B/);
    assert.doesNotMatch(a.after.fields["対象の薬"][0], /合成錠B/);
    const alternating = instruction("schedule", {pattern: "alternating", steps: [
      {quantity: quantity("2")}, {timings: evening, quantity: quantity("1/2")},
    ]}, first, last, [], [ref(2)]);
    const [am] = compare(h, {lines, prep_groups, instructions: [alternating, processRule("crush", change)]}).compare(change);
    assert.deepEqual([...am.before.warnings], [warning]);
    assert.deepEqual([...am.after.warnings], []);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function groupSchedule(h, second, instructions) {
  const lines = [drug(1, "A", {single: "1", one_pack: true}),
    {...second, rp_no: 2, drug_name: "合成錠B", drug_code: "690000002", one_pack: true}];
  const prep_groups = [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: []}];
  const rx = {lines, prep_groups, instructions};
  const panel = open(open(h.run("rxDoseTable")(() => rx)).querySelector(".rx-change"));
  select(panel, change);
  return panel;
}

function checkExcludedStep() {
  const h = rxWorkspaceHarness();
  try {
    const b = drug(2, "B", {timings: evening, entry: {code: "1011000004000000", name: "１日１回夕食後　服用", per_day: 1}});
    const steps = [{starts_on: first, ends_on: seventh, timings: evening, quantity: quantity("2")},
      {starts_on: change, ends_on: last, timings: morning, quantity: quantity("1/2")}];
    const rule = instruction("schedule", {pattern: "titration", direction: "decrease", steps}, first, last, [], [ref(2)]);
    const panel = groupSchedule(h, b, [rule]);
    assert.equal(visible(panel).length, 1);
    const [before, after] = visible(panel)[0].querySelectorAll(".rx-change-side");
    assert.match(content(before), /第1段階.*2行目 合成錠B/s);
    assert.match(content(after), /服用指定の対象外.*第2段階/s);
    assert.doesNotMatch(content(after), /範囲未確定|用量|合成錠B/);
    button(panel, "全件").click();
    assert.match(content(visible(panel)[0]), /朝.*変更なし.*合成錠A/s);
    assert.doesNotMatch(content(panel), /前後不明|範囲未確定/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkPendingStepScope() {
  const h = rxWorkspaceHarness();
  try {
    const steps = [{starts_on: first, ends_on: seventh, quantity: quantity("2")},
      {starts_on: change, ends_on: last, timings: evening, quantity: quantity("1/2")}];
    const rule = instruction("schedule", {pattern: "titration", direction: "decrease", steps}, first, last, [], [ref(2)]);
    const pending = {...instruction("schedule", undefined, first, seventh, evening, [ref(2)]), status: "unknown"};
    const panel = groupSchedule(h, freeTextDrug(h), [rule, pending]);
    const [a, b] = visible(panel);
    assert.match(content(a), /朝.*前後不明.*合成錠A.*2行目の範囲未確定/s);
    assert.doesNotMatch(content(a.querySelectorAll(".rx-change-side")[1]), /範囲未確定|合成錠B/);
    const [before, after] = b.querySelectorAll(".rx-change-side");
    assert.match(content(before), /追加指示2.*不明（要確認）/s);
    assert.doesNotMatch(content(before), /用量|2錠/);
    assert.match(content(after), /第2段階.*1\/2錠.*合成錠B/s);
    // A separate check on the next day cannot resolve the preceding step.
    const later = {...pending, timings: ["noon"], starts_on: change, ends_on: last};
    const next = groupSchedule(h, freeTextDrug(h), [rule, later]);
    const [prior, current] = visible(next)[0].querySelectorAll(".rx-change-side");
    assert.match(content(prior), /2行目の範囲未確定/);
    assert.doesNotMatch(content(current), /範囲未確定/);
    assert.match(content(next), /昼.*追加指示2.*不明（要確認）/s);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkPendingTimeOnly() {
  const h = rxWorkspaceHarness();
  try {
    const pending = {...instruction("schedule", undefined, first, seventh, morning, [ref(2)]), status: "unknown"};
    const confirmed = {...daily("1/2", change, last, evening), targets: [ref(2)]};
    const panel = groupSchedule(h, freeTextDrug(h), [pending, confirmed]);
    for (const filter of ["変更のみ", "全件"]) {
      button(panel, filter).click();
      const rows = visible(panel);
      assert.equal(rows.length, 3);
      assert.match(content(rows[0]), /朝.*前後不明.*合成錠A.*2行目の範囲未確定/s);
      assert.doesNotMatch(content(rows[0].querySelectorAll(".rx-change-side")[1]), /範囲未確定/);
      const pm = rows.find(r => /夕.*期間開始/s.test(content(r)));
      assert.match(content(pm), /1\/2錠.*追加指示2/s);
      assert.doesNotMatch(content(pm), /追加指示1|要確認/);
      const check = rows.find(r => /時点不明.*前後不明/s.test(content(r)));
      const [before, after] = check.querySelectorAll(".rx-change-side");
      assert.match(content(before), /朝/);
      assert.match(content(before), /追加指示1.*不明（要確認）/s);
      assert.doesNotMatch(content(before), /用量|対象の薬/);
      assert.doesNotMatch(content(after), /追加指示|要確認|用量/);
    }
    select(panel, "2028-01-15");
    assert.ok(visible(panel).every(r => !/時点不明|追加指示1|要確認/.test(content(r))));
    for (const timings of [morning, ["noon"]]) {
      const checks = groupSchedule(h, freeTextDrug(h), [pending, {...pending, timings}, confirmed]);
      const row = visible(checks).find(r => /時点不明.*前後不明/s.test(content(r)));
      assert.match(content(row), /追加指示1.*追加指示2/s);
      assert.equal(content(row).includes("服用指示が重複"), timings.includes("morning"));
    }
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkUntimedConflict() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [{...freeTextDrug(h), interval_days: 2}];
    const rule = daily("1", first, last, []), separate = pack("separate", change, last, []);
    const calls = [];
    for (const [number, instructions] of [[1, [rule, separate]], [2, [separate, {...rule, starts_on: change}]]]) {
      const table = open(h.run("rxDoseTable")(() => ({lines, instructions}), ref => calls.push(ref)));
      const panel = open(table.querySelector(".rx-change"));
      const reason = content(table.querySelector(".rx-schedule-view").querySelector(".hc-caution"));
      assert.ok(reason.includes("追加指示" + number));
      assert.match(reason, /処方行の間隔と追加指示を照合してください/);
      select(panel, change);
      const [row] = visible(panel);
      assert.match(content(row), /時点不明.*前後不明/);
      const [before, after] = row.querySelectorAll(".rx-change-side");
      for (const side of number === 1 ? [before, after] : [after]) {
        assert.match(content(side), /服用時点不明/);
        assert.ok(content(side).includes(reason));
        assert.doesNotMatch(content(side), /用量|別包|休薬/);
        side.querySelector("button").click();
        assert.equal(calls.at(-1).number, number);
        assert.equal(calls.at(-1).timing, null);
      }
      if (number === 2) assert.doesNotMatch(content(before), /追加指示|照合してください/);
    }
    // A pending time is not a dose time. Its source is still relevant on its own dates.
    const pending = {...rule, status: "unknown", value: undefined, timings: evening, starts_on: change};
    const [item] = compare(h, {lines, instructions: [separate, pending]}).compare(change);
    assert.equal(item.timing, null);
    assert.equal(item.before.kind, "outside");
    assert.match(item.after.warnings.join(), /服用時点不明.*追加指示2/);
    assert.equal(item.after.fields["用量"], undefined);
    for (const [schedule, reason] of [
      [{...rule, starts_on: undefined, value: {pattern: "daily", start_basis: "unknown"}}, /処方行の間隔と追加指示を照合/],
      [{...rule, value: {pattern: "every_other_day", dose_days: 6}}, /候補日数と実服用日数が一致しません/],
    ]) {
      const [conflict] = compare(h, {lines, instructions: [separate, schedule]}).compare(change);
      for (const side of [conflict.before, conflict.after]) {
        assert.ok(side.warnings.some(text => text.includes("追加指示2") && reason.test(text)));
        assert.equal(side.fields["用量"], undefined);
      }
    }
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkChangeCalendar() {
  const h = rxWorkspaceHarness();
  try {
    const a = drug(1, "A", {single: "1", supplements: [{kind: "3", text: "隔日"}]});
    const rx = {lines: [a, drug(2, "B", {started_on: change, days: 7})], instructions: [daily("1", first, last)]};
    const table = open(h.run("rxDoseTable")(() => rx)), panel = open(table.querySelector(".rx-change"));
    const reason = content(table.querySelector(".rx-schedule-view").querySelector(".hc-caution"));
    assert.match(reason, /隔日の補足.*照合/);
    assert.equal(visible(panel).length, 2);
    assert.match(content(visible(panel)[0]), /朝.*前後不明.*合成錠A/s);
    assert.match(content(visible(panel)[1]), /期間開始.*合成錠B/s);
    button(panel, "全件").click();
    for (const side of visible(panel)[0].querySelectorAll(".rx-change-side")) {
      assert.ok(content(side).includes(reason));
      assert.doesNotMatch(content(side), /用量|変更なし/);
    }

    const rule = daily("1", first, last, ["morning", "evening"]);
    rule.value.per_day = 2;
    const pending = {...instruction("schedule", undefined, change, change), status: "unknown"};
    const read = () => compare(h, {lines: [both(1, "朝夕")], instructions: [rule, pending]}).compare(change);
    const [am, pm] = read();
    assert.deepEqual(axes([am, pm]), [[1, "morning", "前後不明"], [1, "evening", "前後不明"]]);
    assert.equal(am.after.fields["用量"], undefined);
    assert.equal(am.after.fields["回数"], undefined);
    assert.equal(pm.before.fields["回数"][0], "1日2回");
    assert.equal(pm.after.fields["用量"][0], "1回 製剤量 1錠");
    assert.equal(pm.after.fields["回数"], undefined);
    assert.match(pm.after.warnings.join(), /回数は原本で確認/);
    for (const meaning of ["day", "total"]) {
      rule.value.quantity = {...quantity("2"), meaning};
      const evening = read()[1].after;
      assert.equal(evening.fields["用量"], undefined);
      assert.match(evening.warnings.join(), /用量・回数は原本で確認/);
    }
    delete rule.value.quantity;
    const [morningCheck, eveningDose] = read();
    assert.equal(morningCheck.after.fields["用量"], undefined);
    assert.equal(eveningDose.after.fields["用量"][0], "1回 製剤量 1錠");
    assert.equal(eveningDose.after.fields["回数"], undefined);
    assert.match(eveningDose.after.warnings.join(), /回数は原本で確認/);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkChangeMethods() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [drug(1, "A", {one_pack: true}), drug(2, "B", {one_pack: true})];
    const group = {group_no: 1, kind: "one_pack", positions: [1, 2], timings: morning, note: "合成の組の補足"};
    const extra = instruction("packing", undefined, change, change, morning, [{scope: "group", number: 1}]);
    for (const status of ["none", "not_applicable", "omitted"]) {
      const diff = compare(h, {lines, prep_groups: [group], instructions: [{...extra, status}]});
      for (const day of [change, "2028-01-09"]) for (const {axes, before, after} of diff.compare(day)) {
        const withExtra = day === change ? after : before;
        for (const field of ["包装", "対象の薬", "補足"]) {
          assert.deepEqual(before.fields[field], after.fields[field]);
          assert.ok(!axes.includes(field));
        }
        assert.equal(withExtra.fields["包装"][0], "一包化1");
        assert.match(withExtra.fields["対象の薬"][0], /合成錠A・2行目 合成錠B/);
        assert.equal(withExtra.fields["補足"][0], group.note);
        if (status === "omitted") {
          assert.equal(withExtra.fields["包装の追加指示"][0], "記載なし");
          assert.deepEqual([...axes], ["前後不明"]);
        } else {
          assert.equal(withExtra.fields["包装の追加指示"][0], status === "none" ? "指示なし" : "該当なし");
          assert.deepEqual([...axes], ["包装の追加指示", "適用期間"]);
        }
      }
    }
    const grouped = compare(h, {lines, prep_groups: [group], instructions: [
      pack("one_pack", first, last, morning, extra.targets), processRule("crush", change, last, extra.targets),
    ]}).compare(change)[0];
    assert.deepEqual([...grouped.axes], ["加工", "適用期間"]);
    assert.equal(grouped.after.fields["対象の薬"].length, 1);
    assert.equal(grouped.after.fields["包装の追加指示"][0], "一包化");
    assert.match(grouped.after.fields["加工"][0], /粉砕.*確認済み/);
    const check = method => compare(h, {lines: [drug(1, "A")],
      instructions: [processRule("crush", first), processRule(method, change)]}).compare(change)[0];
    const combined = check("suspend");
    assert.deepEqual([...combined.axes], ["加工", "適用期間"]);
    assert.equal(combined.after.warnings.length, 0);
    for (const name of ["粉砕", "簡易懸濁"]) assert.ok(combined.after.fields["加工"].some(text => text.includes(name)));
    const overlap = check("crush");
    assert.deepEqual([...overlap.axes], ["前後不明"]);
    assert.match(overlap.after.warnings.join(), /加工指示が重複/);
    assert.equal(overlap.after.sources.size, 2);
  } finally {h.restore();}
}

function checkChangeAssociations() {
  const h = rxWorkspaceHarness();
  try {
    const lines = [drug(1, "A"), drug(2, "B"), drug(3, "C")];
    const ab = [ref(1), ref(2)], ac = [ref(1), ref(3)];
    const read = instructions => compare(h, {lines, instructions}).compare(change)[0];
    const old = [pack("one_pack", first, seventh, morning, ab), processRule("crush", first, seventh, ac)];
    const targets = (packTargets, crushTargets) => read([...old, processRule("crush", change, last, crushTargets),
      pack("one_pack", change, last, morning, packTargets)]);
    assert.deepEqual([...targets([...ab].reverse(), [...ac].reverse()).axes], ["適用期間"]);
    const swapped = targets(ac, ab);
    assert.deepEqual([...swapped.axes], ["対象の薬", "適用期間"]);
    for (const [side, packed, crushed] of [[swapped.before, "B", "C"], [swapped.after, "C", "B"]]) {
      const names = side.fields["対象の薬"];
      assert.ok(names.some(s => s.includes("一包化") && s.endsWith("合成錠" + packed)));
      assert.ok(names.some(s => s.includes("粉砕") && s.endsWith("合成錠" + crushed)));
    }
    const amounts = (crush, suspend) => read([processRule("crush", first, seventh, undefined, "1"),
      processRule("suspend", first, seventh, undefined, "2"), processRule("suspend", change, last, undefined, suspend),
      processRule("crush", change, last, undefined, crush)]);
    assert.deepEqual([...amounts("1", "2").axes], ["適用期間"]);
    assert.deepEqual([...amounts("2/2", "2.00").axes], ["適用期間"]);
    const changed = amounts("2", "1");
    assert.deepEqual([...changed.axes], ["加工量", "適用期間"]);
    for (const [side, crush, suspend] of [[changed.before, 1, 2], [changed.after, 2, 1]]) {
      const doses = side.fields["加工量"];
      assert.ok(doses.some(s => s.includes("粉砕") && s.endsWith(crush + "錠")));
      assert.ok(doses.some(s => s.includes("簡易懸濁") && s.endsWith(suspend + "錠")));
    }
    const fraction = processRule("crush", first, seventh, undefined, "1/2");
    const decimal = processRule("crush", change, last, undefined, "0.5");
    const same = read([fraction, decimal]);
    assert.deepEqual([...same.axes], ["適用期間"]);
    assert.match(same.before.fields["加工量"][0], /粉砕.*1\/2錠/);
    assert.match(same.after.fields["加工量"][0], /粉砕.*0\.5錠/);
    for (const field of [{unit: "g"}, {basis: "potency"}, {meaning: "day"}, {amount: "0.50001"}]) {
      const other = structuredClone(decimal);
      Object.assign(other.value.quantity, field);
      assert.deepEqual([...read([fraction, other]).axes], ["加工量", "適用期間"]);
    }
  } finally {h.restore();}
}

function checkChangePreparationGaps() {
  const h = rxWorkspaceHarness();
  try {
    const ninth = "2028-01-09", tenth = "2028-01-10";
    const lines = [drug(1, "A"), drug(2, "B"), drug(3, "C", {started_on: ninth, days: 6})];
    const group = {group_no: 1, kind: "one_pack", positions: [1, 2], timings: morning};
    const extra = (start, end) => pack("one_pack", start, end, morning, [{scope: "group", number: 1}]);
    const crush = [processRule("crush", first, seventh), processRule("suspend", first), processRule("crush", tenth)];
    for (const [prep_groups, instructions, warning, ongoing] of [
      [[], crush, "粉砕の指定に空白", "簡易懸濁"],
      [[group], [extra(first, seventh), extra(tenth, last)], "包装の指定に空白", "一包化1"],
    ]) {
      const rx = {lines, prep_groups, instructions};
      const panel = open(open(h.run("rxDoseTable")(() => rx)).querySelector(".rx-change"));
      select(panel, ninth);
      for (const filter of ["変更のみ", "全件"]) {
        button(panel, filter).click();
        const row = visible(panel)[0];
        assert.match(content(row), /朝.*前後不明.*合成錠A/s);
        for (const side of row.querySelectorAll(".rx-change-side")) {
          assert.ok(content(side).includes(warning));
          assert.ok(content(side).includes(ongoing));
        }
      }
    }
    const covered = compare(h, {lines, instructions: [...crush, processRule("crush", change, ninth)]});
    assert.deepEqual([...covered.compare(ninth)[0].axes], []);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

function checkChangeView() {
  const h = rxWorkspaceHarness();
  try {
    const rx = mixed(), source = structuredClone(rx);
    const history = h.run("rxReadView")(rx);
    assert.match(content(history), /処方ID 7・第3版/);
    const table = open(history.querySelector(".rx-dose-table"));
    const panel = open(table.querySelector(".rx-change"));
    assert.match(content(panel.querySelector("summary")), /処方ID 7・第3版/);
    assert.match(content(h.run("rxReadView")({...rx, version: null})), /処方ID 7・版不明/);
    const picker = panel.querySelector("select");
    assert.equal(picker.value, change);
    assert.equal(visible(panel).length, 3);
    assert.match(content(visible(panel)[0]), /朝.*包装.*剤1.*合成錠A.*前日 2028-01-07.*一包化.*選択日 2028-01-08.*別包.*服用時点/s);
    assert.match(content(visible(panel)[1]), /期間開始.*合成錠B.*期間外・前後不明/s);
    assert.doesNotMatch(content(panel), /1包|同包済み|セット済み|中止|回収|実施済み|旧包|復帰/);
    assert.equal(panel.querySelector(".rx-view-drug"), null, "history has no editor action");
    button(panel, "全件").click();
    assert.match(content(visible(panel)[1]), /夕.*変更なし.*粉砕/s);
    button(panel, "変更のみ").click();
    const next = button(panel, "次の変更日"), previous = button(panel, "前の変更日");
    next.focus();
    next.click();
    assert.equal(document.activeElement, next);
    assert.equal(picker.value, "2028-01-11");
    assert.equal(visible(panel).length, 1);
    assert.match(content(visible(panel)[0]), /夕.*加工.*粉砕.*加工の記録なし/s);
    next.click();
    next.click();
    assert.equal(next.getAttribute("aria-disabled"), "true");
    assert.equal(picker.value, "2028-01-15");
    previous.click();
    select(panel, first);
    assert.equal(previous.getAttribute("aria-disabled"), "true");
    assert.equal(table.querySelector(".rx-dose-day").value, "");
    const escape = Object.assign(new StubEvent("keydown", {bubbles: true, cancelable: true}), {key: "Escape"});
    picker.dispatchEvent(escape);
    assert.ok(escape.defaultPrevented && !panel.open);
    assert.equal(document.activeElement, panel.querySelector("summary"));
    open(panel);
    const old = content(panel);
    h.model.patient++;
    next.click();
    button(panel, "全件").click();
    assert.equal(content(panel), old);
    assert.deepEqual(rx, source);
    assert.equal(h.reads.length + h.posts.length, 0);
  } finally {h.restore();}
}

async function checkChangeEditor() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const rx = mixed(), saved = structuredClone(rx);
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    button(form, "処方内容").click();
    const grid = form.grid, target = grid.rows()[0].inputs.drug_name;
    const table = form.querySelector(".rx-view-body");
    const choose = () => {
      form.querySelector('[data-rx-view="dose"]').click();
      return open(table.querySelector(".rx-change"));
    };
    const snapshot = () => JSON.stringify([grid.collect(), grid.collectInstructions(), form.dataset.unsaved,
      content(grid.history.bar), content(grid.undoBar), target.selectionStart, target.selectionEnd,
      form.querySelector('[name="rx_rows"]')?.value, h.reads.length, h.posts.length]);
    const navigate = panel => {
      for (let i = 0; i < 2; i++) {
        button(panel, "次の変更日").click();
        button(panel, "全件").click();
        button(panel, "前の変更日").click();
        button(panel, "変更のみ").click();
        select(panel, first);
        select(panel, change);
      }
    };
    target.focus();
    target.setSelectionRange(1, 3);
    target.dispatchEvent(new StubEvent("focusin", {bubbles: true}));
    const before = snapshot(), panel = choose();
    assert.match(content(panel.querySelector("summary")), /編集中.*訂正元 処方ID 7・第3版/);
    navigate(panel);
    assert.equal(snapshot(), before);
    button(form, "処方順").click();
    assert.equal(document.activeElement, target);
    assert.equal(snapshot(), before);

    const original = choose();
    const after = visible(original)[0].querySelectorAll(".rx-change-side")[1];
    button(after, "追加指示2").click();
    assert.equal(table.hidden, true);
    const editor = form.querySelector(".rx-instruction-editor"), field = key => editor.querySelector('[name="ix_' + key + '"]');
    assert.equal(field("starts_on").value, change);
    assert.equal(field("timing_morning").checked, true);
    assert.equal(field("timing_evening").checked, false);
    field("pack_reason").value = "physician";
    button(editor, "指示を反映").click();
    await settle();
    const edited = snapshot(), again = choose();
    assert.match(content(visible(again)[0]), /別包.*医師の指示/s);
    assert.doesNotMatch(content(visible(again)[0]), /理由　服用時点/);
    navigate(again);
    assert.equal(snapshot(), edited);
    h.review(() => false);
    await form.onsubmit({preventDefault() {}});
    await settle();
    const review = open(h.reviews.at(-1).controls.find(node => node.className === "rx-dose-table"));
    const check = open(review.querySelector(".rx-change"));
    assert.match(content(check.querySelector("summary")), /保存前の確認.*訂正元 処方ID 7・第3版/);
    assert.match(content(visible(check)[0]), /別包.*医師の指示/s);
    const beforeReview = snapshot();
    navigate(check);
    assert.equal(snapshot(), beforeReview);
    assert.deepEqual(rx, saved);
    assert.equal(h.created().length + h.updated().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkDraftChangeView() {
  for (const [copied, grouped] of [[false, false], [true, false], [false, true]]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const prep_groups = grouped ? [{group_no: 1, kind: "one_pack", positions: [1, 2], timings: morning, label: "朝", note: ""}] : [];
    const lines = [drug(1, "A"), drug(2, "B", {started_on: change, days: 7})];
    if (grouped) for (const line of lines) line.one_pack = true;
    const rx = rxPreviousRecord({lines, rp_numbers: [1, 2], issued_on: first, prep_groups, mixes: [], instructions: []});
    if (!copied) {delete rx.prescription_id; delete rx.version;}
    const form = h.run("rxForm")(1, rx, () => assert.fail("preview only"),
      copied ? {copiedFrom: {id: 7, version: 3, patient: h.patient}} : {});
    document.body.append(form);
    try {
      await settle();
      button(form, "処方内容").click();
      form.querySelector('[data-rx-view="dose"]').click();
      const label = root => {
        const panel = open(root.querySelector(".rx-change"));
        const rows = visible(panel);
        assert.equal(rows.length, grouped ? 2 : 1);
        if (grouped) assert.match(content(rows[0]), /朝.*対象の薬.*合成錠A/s);
        assert.match(content(rows.at(-1)), /朝.*期間開始.*合成錠B/s);
        return content(panel.querySelector("summary"));
      };
      const edit = label(form);
      assert.match(edit, /編集中/);
      h.review(() => false);
      await form.onsubmit({preventDefault() {}});
      await settle();
      const review = label(open(h.reviews.at(-1).controls.find(node => node.className === "rx-dose-table")));
      assert.match(review, /登録前の確認/);
      for (const heading of [edit, review]) {
        assert.doesNotMatch(heading, /訂正元|保存前/);
        if (copied) assert.match(heading, /写し元 処方ID 7・第3版/);
        else assert.doesNotMatch(heading, /処方ID|第.*版|写し元/);
      }
      assert.equal(h.created().length + h.updated().length, 0);
      assert.ok(h.posts.every(([, body]) => !Object.hasOwn(body.values, "instructions") &&
        !Object.hasOwn(body.values, "instruction_state")), "the display state does not change the request");
    } finally {form.remove(); h.restore();}
  }
}

module.exports = [
  whenPharmacy(collected("1740 起点や補足の照合が必要な薬だけ日別の回数と時点の比較を保留する", checkRecordedScheduleChanges)),
  whenPharmacy(collected("1740 用法の続きがある連日指示と周期の休薬を元の記載として残す", checkDailyAndRestRecords)),
  whenPharmacy(collected("1740 用法の補足で回数を保留しても1回量の照合と包装・加工の重複を残す", checkRecordedScheduleWarnings)),
  whenPharmacy(collected("1740 朝の連日指示と用法の続きがあるときも夕の加工指示を照合する",
    () => checkUnassignedScheduleTiming({kind: "5", text: "透析日"}))),
  whenPharmacy(collected("1740 朝の連日指示と漸減の補足があるときも夕の加工指示を照合する",
    () => checkUnassignedScheduleTiming({kind: "1", text: "漸減"}))),
  whenPharmacy(collected("1740 同じ版の薬・剤・時点ごとに包装と期間開始、組の対象を分ける", checkScheduleChanges)),
  whenPharmacy(collected("1740 夕だけの別包と粉砕の解除は朝に適用せず、以前の包装を再開しない", checkEveningOnly)),
  whenPharmacy(collected("1740 重なり、空白、起点や時点不明を残し、補足を指示に変換しない", checkScheduleBoundaries)),
  whenPharmacy(collected("1740 年末・月末・閏日の段階と隔日の服用日を照合し、共通量を配分しない", checkScheduleStages)),
  whenPharmacy(collected("1740 漸減で時点未指定の段階があっても、朝を指定した段階どうしは前日と比較する", checkStepTimes)),
  whenPharmacy(collected("1740 原文用法でも追加指示の時点ごとに比較し、確認画面から元の指示に戻る", checkInstructionTimes)),
  whenPharmacy(collected("1740 一包化の対象は前日と選択日の段階ごとに照合し、時点未指定の行を残す", checkMemberStepTimes)),
  whenPharmacy(collected("1740 服用指定の対象外と分かる段階は同じ組の別の薬を未確認にしない", checkExcludedStep)),
  whenPharmacy(collected("1740 時点未指定の段階に未確認の指示が重なっても組の範囲は確定しない", checkPendingStepScope)),
  whenPharmacy(collected("1740 ほかの時点にだけ確定指示があっても未確認の理由と指示番号を残す", checkPendingTimeOnly)),
  whenPharmacy(collected("1740 時点不明でも該当日の服用間隔の矛盾と元の追加指示番号を残す", checkUntimedConflict)),
  whenPharmacy(collected("1740 日別の照合理由と、未確認の時点を除いても残る1回量を比較に使う", checkChangeCalendar)),
  whenPharmacy(collected("1740 組の対象薬と追加指示を分け、加工は同じ方法の重複を示す", checkChangeMethods)),
  whenPharmacy(collected("1740 方法ごとに対象薬と加工量の入れ替えを識別し、並べ替えを変更扱いしない", checkChangeAssociations)),
  whenPharmacy(collected("1740 別の加工や一包化の組が続いても追加指示の空白を変更のみに残す", checkChangePreparationGaps)),
  whenPharmacy(collected("1740 履歴で変更日を選択し、全件と変更のみを切り替えても処方を変えない", checkChangeView)),
  whenPharmacy(collected("1740 編集中の位置と未保存状態を保ち、元の朝の指示を直したら比較を更新する", checkChangeEditor)),
  whenPharmacy(collected("1740 新規処方の編集中と登録前の確認で写し元を保存済みの版と区別する", checkDraftChangeView)),
];
