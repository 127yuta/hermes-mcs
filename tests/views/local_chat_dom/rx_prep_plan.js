"use strict";
const assert = require("node:assert/strict");
const {document, settle} = require("./runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("./rx_support");
const table = require("../../fixtures/rx_prep_plan.json");

const plain = value => JSON.parse(JSON.stringify(value));
const drug = (name, fields) => rxElectronicLine(name, {per_day: 2, timings: ["morning", "evening"], ...fields});
const rule = (fields, number = 1, scope = "line") => ({
  status: "confirmed", origin: {kind: "manual"}, targets: [{scope, number}], ...fields,
});
const pack = (positions, timing, group_no = 1, kind = "one_pack") =>
  ({positions, timings: timing ? [timing] : [], group_no, kind, label: "合成組", note: ""});
const request = (keys, fields) => ({keys, visibleKeys: keys, generation: 1,
  type: "instruction", method: "one_pack", timings: ["morning"], ...fields});

// Use the production projection. Only the editor's row nodes and scope guard are stubs.
function project(h, lines, groups = [], instructions = [], mixes = []) {
  const rows = lines.map((_, i) => ({dataset: {key: "drug-" + i}}));
  const prep_groups = groups.map(group => {
    const keys = group.positions.map(n => rows[n - 1].dataset.key);
    return {...group, keys, source: {...group, keys}};
  });
  const rx = {lines, rows, prep_groups, instructions, mixes: mixes.map(mix => ({...mix, source: mix})), displayCurrent: () => true};
  return h.run("rxDoseProjection")(rx);
}

function checkPrepServerCases() {
  const h = rxWorkspaceHarness();
  try {
    assert.equal(table.synthetic, true);
    const plan = h.run("rxPrepPlan");
    for (const [name, test] of Object.entries(table.cases)) {
      const {line, group, prior, add, scope = "line", invalid, code} = test;
      const lines = scope === "mix" ? ["合成錠A", "合成錠B"].map(n => drug(n, {mix_no: 1, mixing: true})) :
        [drug("合成錠A", {one_pack: group?.kind === "one_pack" || null, ...line})];
      const groups = group ? [{group_no: 1, positions: [1], ...group}] : [];
      const mixes = scope === "mix" ? [{mix_no: 1, rp_no: 1, ratio_text: "1:1"}] : [];
      const model = project(h, lines, groups, prior ? [rule(prior)] : [], mixes);
      const keys = model.rows.map(r => r.key);
      const intent = request(keys, {method: add.value.method, reason: add.value.exclusion_reason,
        timings: add.timings ?? null, starts_on: add.starts_on, ends_on: add.ends_on,
        group: scope === "group" ? model.groups[0].source : model.mixes[0]?.source});
      const original = plain([model.rx, intent]);
      const result = plan(model, intent);
      // "invalid" is the server field. "code" also covers combinations the
      // server accepts but the dose view cannot show without a contradiction.
      assert.ok(!invalid || code, name);
      assert.equal(result.ready, !code, name);
      assert.equal(plan(model, intent, result).ready, !code, name);
      if (code) {
        assert.equal(result.excluded[0]?.code, code, name);
        assert.equal(result.after, result.before, name);
        assert.equal(result.targets.length, 0, name);
      } else {
        const {scope: actual, groups: refs, keys: chosen, ...added} = result.after.instructions.at(-1);
        assert.equal(actual, scope, name);
        assert.deepEqual([...chosen], [...keys], name);
        assert.deepEqual(plain({...added, targets: [{scope, number: 1}]}), rule(add, 1, scope), name);
        if (scope === "group") assert.equal(refs[0], model.groups[0]);
        assert.equal(result.after.groups, result.before.groups, name);
        assert.equal(result.after.marks, result.before.marks, name);
      }
      assert.deepEqual(plain([model.rx, intent]), original, name);
    }
  } finally {h.restore();}
}

function checkPrepSelection() {
  const h = rxWorkspaceHarness();
  try {
    const plan = h.run("rxPrepPlan");
    const lines = Array.from({length: 12}, (_, i) => drug("合成同名錠", {rp_no: i + 1, drug_code: String(690000001 + i)}));
    lines[0].pack_exclusion = "light";
    lines[1].drug_name = "";
    lines[2].ended_on = "2026-12-01";
    lines[3].timings = [];
    lines[4].dosage.amount = "2";
    const add = {kind: "packing", value: {method: "one_pack"}, starts_on: "2026-12-02", timings: ["morning"]};
    const model = project(h, lines, [], [rule(add, 6)]);
    const keys = model.rows.map(r => r.key);
    const intent = request([...keys, keys[0]], {visibleKeys: keys.slice(0, -1), starts_on: add.starts_on});
    const result = plan(model, intent);
    assert.deepEqual(plain(result.counts), {selected: 12, changed: 6, unchanged: 1, excluded: 5, hidden: 1, visible: 11, conflicts: 1});
    assert.deepEqual(plain(result.excluded.map(r => r.code)), ["excluded", "empty", "outside", "timing", "hidden"]);
    assert.deepEqual(plain(result.candidates), [keys[4], ...keys.slice(6, 11)]);
    assert.equal(result.rows[5].state, "same");
    assert.equal(result.excluded[0].repair.row, model.rows[0]);
    assert.equal(result.after, result.before);
    assert.equal(result.targets.length, 0);
    const fixed = request(keys.slice(4, 11), {starts_on: add.starts_on});
    const revised = plan(model, fixed);
    assert.equal(revised.ready, true);
    assert.deepEqual(plain(revised.targets), plain(result.candidates));
    assert.equal(revised.after.instructions.length, 2);
    assert.deepEqual(plain(revised.after.instructions[0].keys), [keys[5]]);
    assert.equal(plan(model, fixed, revised).ready, true);
    for (const edit of [{keys: keys.slice(4, 10)}, {visibleKeys: []}, {generation: 2}, {timings: null}, {starts_on: ""}]) {
      const stale = plan(model, {...fixed, ...edit}, revised);
      assert.equal(stale.problem.code, "stale");
      assert.equal(stale.counts.changed, 0);
      assert.equal(stale.after, stale.before);
    }
    for (const bad of [{timings: undefined}, {timings: "morning"}, {timings: ["morning", "morning"]}, {timings: ["unknown"]},
      {starts_on: "2026-12-06", ends_on: "2026-12-05"}, {keys: ["deleted"]}, {visibleKeys: undefined},
      {unresolvedPaper: true}, {generation: undefined}, {confirmation: {status: "confirmed"}},
      {type: "line", method: "excluded", reason: "light"}, {method: "excluded", reason: "other"}]) {
      const rejected = plan(model, {...fixed, ...bad});
      assert.equal(rejected.targets.length, 0, JSON.stringify(bad));
      assert.equal(rejected.after, rejected.before);
    }
    const over = plan(model, request([keys[4]], {type: "group", method: "crush", starts_on: "2026-12-02"}));
    assert.equal(over.problem.code, "unsupported", "a dated proposal cannot become an undated group");
    assert.equal(plan(model, request([keys[4]], {starts_on: "", ends_on: ""})).after.instructions.at(-1).starts_on, undefined);
    assert.equal(plan(model, request([keys[0]], {method: "excluded", reason: "light"})).excluded[0].code, "excluded");
    const confirmed = {kind: "processing", timings: ["morning"], value: {method: "crush", confirmation: {status: "confirmed"}}};
    const processed = project(h, lines, [], [rule(confirmed, 5)]);
    const crush = plan(processed, request([keys[4], keys[5]], {method: "crush"}));
    assert.deepEqual(plain(crush.targets), [keys[5]]);
    assert.deepEqual(plain(crush.after.instructions[0].keys), [keys[4]]);
    assert.equal(crush.after.instructions[1].value.confirmation, undefined);
    assert.equal(plan(processed, request([keys[4]], {method: "crush", timings: null})).excluded[0].repair.number, 1);
    assert.equal(plan(processed, request([keys[4]], {method: "crush", type: "group"})).excluded[0].repair.number, 1);
  } finally {h.restore();}
}

function checkPrepGroupTimings(h, plan) {
  const lines = [drug("合成朝夕", {one_pack: true}),
    drug("合成朝", {one_pack: true, rp_no: 2, per_day: 1, timings: ["morning"]}),
    drug("合成隔日", {one_pack: true, rp_no: 3, interval_days: 2})];
  const both = {...pack([1, 2, 3]), timings: ["morning", "evening"]};
  const model = project(h, lines, [both]), keys = model.rows.map(row => row.key);
  const intent = request(keys, {group: model.groups[0].source, timings: null});
  const partial = plan(model, intent);
  assert.deepEqual(plain(partial.candidates), [keys[0]]);
  assert.deepEqual(plain(partial.excluded.map(row => [row.key, row.code])), [[keys[1], "timing"], [keys[2], "timing"]]);
  assert.equal(partial.ready, false);
  assert.equal(partial.targets.length, 0);
  assert.equal(partial.after, partial.before);
  const pair = project(h, lines.slice(0, 2), [{...both, positions: [1, 2]}]);
  const morning = request(keys.slice(0, 2), {group: pair.groups[0].source});
  const narrowed = plan(pair, morning);
  assert.equal(narrowed.ready, true);
  assert.deepEqual(plain(narrowed.after.instructions[0].timings), ["morning"]);
  assert.equal(plan(pair, {...morning, timings: ["morning", "noon"]}).problem.code, "group");
  const groups = [pack([1], "evening"), pack([1], "morning", 2, "separate")];
  const split = project(h, [lines[0]], groups);
  const all = request([keys[0]], {group: split.groups[0].source, timings: null});
  const scoped = plan(split, all);
  assert.equal(scoped.ready, true);
  assert.equal(scoped.affected.groups.length, 1);
  const {scope, groups: refs, keys: chosen, ...added} = scoped.after.instructions[0];
  assert.deepEqual(plain(chosen), [keys[0]]);
  const display = project(h, [lines[0]], groups, [rule(added, refs[0].group_no, scope)]);
  const applied = [];
  for (const slot of display.rows[0].slots) {
    const marks = h.run("rxDoseMarks")(display.rows[0], slot, () => applied.push(slot));
    assert.ok(!marks.includes("包装の範囲を確認"));
  }
  assert.deepEqual(applied, ["evening"]);
  // Adding the same morning group after the evening instruction is valid too.
  for (const [slot, other] of [["morning", "evening"], ["evening", "morning"]]) {
    const prior = rule({kind: "packing", value: {method: "one_pack"}}, 1, "group");
    const source = project(h, [lines[0]], [pack([1], slot)], [prior]);
    const add = request([keys[0]], {type: "group", method: "separate", timings: [other]});
    const proposed = plan(source, add);
    assert.ok(proposed.ready, "an untimed instruction follows its own group's slots");
    assert.equal(plan(source, add, proposed).ready, true);
    assert.equal(proposed.affected.instructions.length, 0);
    assert.equal(proposed.after.instructions[0].groups[0], source.groups[0]);
    assert.equal(plan(source, {...add, timings: [slot]}).ready, false);
    // Instructions are compared with other instructions on their recorded range.
    assert.equal(plan(source, {...add, type: "instruction"}).excluded[0]?.code, "instruction");
    const unbound = project(h, [lines[0]], [pack([1], slot)], [rule({...prior, targets: [{scope: "line", number: 1}]})]);
    assert.equal(plan(unbound, add).excluded[0]?.code, "instruction");
  }
  const evening = pack([1], "evening"), am = pack([2], "morning", 2);
  const together = rule({kind: "packing", value: {method: "one_pack"},
    targets: [1, 2].map(number => ({scope: "group", number}))});
  const multi = project(h, [lines[0], drug("合成朝夕B", {one_pack: true})], [evening, am], [together]);
  const separate = request([keys[0]], {type: "group", method: "separate"});
  const onlyA = plan(multi, separate);
  assert.ok(onlyA.ready, "the morning group targets another medicine");
  assert.equal(onlyA.affected.instructions.length, 0);
  const bothDrugs = plan(multi, {...separate, keys: keys.slice(0, 2), visibleKeys: keys.slice(0, 2)});
  assert.deepEqual(plain(bothDrugs.candidates), [keys[0]]);
  assert.deepEqual(plain(bothDrugs.excluded.map(row => row.key)), [keys[1]]);
  assert.equal(bothDrugs.targets.length, 0);
}

function checkPrepExclusions(h, plan, whole) {
  const line = drug("合成錠"), outside = {...line, pack_exclusion: "light"};
  const marked = project(h, [outside]), key = marked.rows[0].key;
  for (const type of ["group", "instruction"]) {
    const groups = type === "group" ? [pack([1], "morning", 1, "separate")] : [];
    const rules = type === "instruction" ? [rule({kind: "packing", timings: ["morning"], value: {method: "separate"}})] : [];
    const combined = project(h, [outside], groups, rules);
    assert.ok(h.run("rxDoseMarks")(combined.rows[0], "morning").includes("包装の範囲を確認"));
    const separate = project(h, [line], groups, rules);
    const add = plan(marked, request([key], {type, method: "separate"}));
    const reverse = plan(separate, request([key], whole));
    for (const result of [add, reverse]) {
      assert.equal(result.counts.conflicts, 1);
      assert.ok(result.conflicts[0].reason);
      assert.equal(result.ready, false);
      assert.equal(result.targets.length, 0);
      assert.equal(result.after, result.before);
    }
    assert.equal(add.conflicts[0].repair.row, marked.rows[0]);
    if (type === "group") assert.equal(reverse.conflicts[0].repair.group, separate.groups[0]);
    else assert.equal(reverse.conflicts[0].repair.number, 1);
    assert.equal(plan(separate, request([key], {method: "excluded", timings: ["evening"]})).ready, true);
    assert.equal(plan(marked, request([key], {type, method: "crush"})).ready, true);
  }
}

function checkPrepGroupsAndLimits() {
  const h = rxWorkspaceHarness();
  try {
    const plan = h.run("rxPrepPlan");
    const lines = Array.from({length: 21}, (_, i) => drug("合成錠" + i));
    for (const count of [19, 20]) {
      const groups = Array.from({length: count}, (_, i) => pack([i + 1], "morning", i + 1));
      const model = project(h, lines, groups);
      const result = plan(model, request([model.rows[20].key], {type: "group"}));
      assert.equal(result.ready, count === 19);
      assert.equal(result.after.groups.length, 20);
      assert.equal(result.after.marks[20].one_pack, count === 19 ? true : null);
      if (count === 20) assert.equal(result.excluded[0].code, "limit");
      const same = plan(model, request([model.rows[0].key], {type: "group", label: "合成組"}));
      assert.equal(same.counts.unchanged, 1);
    }
    for (const count of [239, 240]) {
      const rules = Array.from({length: count}, (_, i) =>
        rule({kind: "schedule", status: "unknown", starts_on: new Date(Date.UTC(2026, 0, i + 1)).toISOString().slice(0, 10)}));
      const model = project(h, lines, [], rules);
      const result = plan(model, request([model.rows[0].key], {method: "separate", timings: null}));
      assert.equal(result.ready, count === 239);
      assert.equal(result.after.instructions.length, 240);
      if (count === 240) assert.equal(result.excluded[0].code, "limit");
    }
    const groups = [pack([1, 2], "morning"), pack([2, 3], "evening", 2)];
    const model = project(h, lines, groups);
    const [a, b, c] = model.rows.map(r => r.key);
    const whole = {type: "line", method: "excluded", reason: "light", timings: null};
    checkPrepGroupTimings(h, plan);
    checkPrepExclusions(h, plan, whole);
    const single = plan(model, request([a], whole));
    assert.equal(single.excluded[0].repair.group, model.groups[0]);
    assert.deepEqual(plain(single.affected.reviewKeys), [b]);
    assert.equal(single.after, single.before);
    assert.equal(plan(model, request([a, b], whole)).ready, false, "the evening group would lose B");
    const all = plan(model, request([a, b, c], whole));
    assert.equal(all.ready, true);
    assert.equal(all.after.groups.length, 0);
    assert.equal(all.after.marks.filter(m => m.pack_exclusion).length, 3);
    const byGroup = request([a, b], {group: model.groups[0].source});
    assert.equal(plan(model, byGroup).ready, true);
    for (const edit of [{keys: [a]}, {group: model.groups[1].source}, {group: {...byGroup.group}}, {timings: ["evening"]}]) {
      assert.equal(plan(model, {...byGroup, ...edit}).problem.code, "group");
    }
    const bound = project(h, lines, groups, [rule({kind: "packing", value: {method: "one_pack"}}, 1, "group")]);
    assert.equal(plan(bound, request([a, b, c], whole)).excluded[0].repair.number, 1);
    const both = project(h, lines, [groups[0], pack([1], "morning", 2)]);
    assert.equal(plan(both, request([a])).excluded[0].code, "duplicate");
    const supplemental = project(h, [drug("合成錠", {direction: {form: "1", supplements: [{kind: "2"}]}})]);
    assert.equal(plan(supplemental, request([a], whole)).excluded[0].code, "supplement");
    const mixed = project(h, lines.slice(0, 2).map(line => ({...line, mix_no: 1})), [],
      [rule({kind: "schedule", value: {pattern: "daily"}}, 2)], [{mix_no: 1, ratio_text: "1:2"}]);
    const effect = plan(mixed, request([a], {method: "crush"}));
    assert.deepEqual(plain(effect.affected.reviewKeys), [b]);
    assert.deepEqual(plain(effect.affected.instructions[0].keys), [b]);
    assert.deepEqual(plain(effect.targets), [a]);
    assert.equal(effect.after.mixes, effect.before.mixes);
    assert.equal(effect.after.instructions[0], effect.before.instructions[0]);
  } finally {h.restore();}
}

async function checkLivePrepPlan() {
  const h = rxWorkspaceHarness();
  const lines = ["合成A", "合成B", "合成C"].map(name => drug(name, {one_pack: true}));
  const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], instructions: [], mixes: [],
    prep_groups: [pack([1, 2], "morning"), pack([2, 3], "evening", 2)]});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, plan = h.run("rxPrepPlan"), display = () => h.run("rxDoseProjection")(grid.displayRx());
    const [a, b, c] = grid.rows(), first = a.dataset.key, last = c.dataset.key;
    b.dataset.selected = "1";
    a.inputs.drug_name.focus();
    const intent = request([last], {method: "excluded", reason: "light"});
    const before = () => JSON.stringify([grid.collect(), grid.collectInstructions(), grid.prep, grid.rows().map(r => r.dataset)]);
    const baseline = before(), calls = [h.reads.length, h.posts.length];
    const candidate = plan(display(), intent);
    assert.equal(candidate.ready, true);
    assert.deepEqual(plain(candidate.targets), [last]);
    assert.deepEqual(plain(candidate.after.instructions[0].timings), ["morning"]);
    assert.equal(plan(display(), intent, candidate).ready, true);
    c.inputs.amount.value = "2";
    assert.equal(plan(display(), intent, candidate).problem.code, "stale");
    c.inputs.amount.value = "1";
    assert.equal(before(), baseline);
    assert.equal(document.activeElement, a.inputs.drug_name);
    assert.deepEqual([h.reads.length, h.posts.length], calls);
    const explicit = request([first], {method: "excluded", reason: "light", timings: ["evening"]});
    const initial = plan(display(), explicit);
    assert.equal(initial.ready, true);
    grid.removeRow(b);
    const undo = grid.undoBar.querySelector("button"), missing = before();
    assert.equal(plan(display(), explicit, initial).problem.code, "stale");
    assert.equal(plan(display(), explicit).problem.code, "members");
    assert.equal(before(), missing);
    assert.equal(grid.undoBar.querySelector("button"), undo);
    grid.undo();
    assert.equal(grid.rows()[1], b);
    assert.equal(plan(display(), explicit, initial).problem.code, "stale", "undo cannot renew an old plan");
    const restored = plan(display(), explicit);
    assert.equal(restored.ready, true);
    const rp = grid.rpOf(a);
    grid.removeRow(a);
    const replacement = grid.insertRow(rp, null, b, lines[0]);
    assert.notEqual(replacement.dataset.key, first);
    assert.equal(plan(display(), explicit).problem.code, "selection");
    assert.equal(plan(display(), explicit, restored).counts.changed, 0);
    assert.equal(plan(display(), request([replacement.dataset.key])).ready, false);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkPrepRenumbering() {
  const h = rxWorkspaceHarness();
  const lines = ["合成A", "合成B", "合成C"].map(name => drug(name, {one_pack: true}));
  const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], mixes: [],
    prep_groups: [pack([1], "morning"), pack([2, 3], "evening", 2)],
    instructions: [rule({kind: "packing", value: {method: "one_pack"}, timings: ["evening"]}, 2, "group")]});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, plan = h.run("rxPrepPlan"), display = () => h.run("rxDoseProjection")(grid.displayRx());
    const [a, b, c] = grid.rows(), [first, second] = grid.prep.groups;
    const intent = request([a.dataset.key], {type: "line", method: "excluded", reason: "light", timings: null});
    const remove = plan(display(), intent);
    assert.equal(remove.ready, true);
    assert.equal(remove.after.groups.length, 1);
    assert.equal(remove.after.groups[0].group.source, second);
    assert.equal(remove.after.instructions[0].groups[0].source, second);
    assert.deepEqual(plain(remove.after.instructions[0].keys), [b.dataset.key, c.dataset.key]);
    const other = request([b.dataset.key], {method: "excluded", reason: "light"});
    const prior = plan(display(), other);
    assert.equal(prior.ready, true);
    const apply = h.run("rxApplyPrep");
    apply(grid, {type: "group", item: first, remove: true});
    assert.equal(second.group_no, 1);
    assert.equal(plan(display(), other, prior).problem.code, "stale");
    const fresh = plan(display(), other);
    assert.equal(fresh.ready, true);
    assert.equal(fresh.after.instructions[0].groups[0].source, second);
    assert.deepEqual(plain(fresh.after.instructions[0].keys), [b.dataset.key, c.dataset.key]);
    assert.equal(plan(display(), {...other, timings: ["evening"]}).excluded[0].repair.group.source, second);
    // The existing single-row command still removes every one-pack membership.
    apply(grid, {type: "group", rows: [b, c], values: {kind: "one_pack", timings: ["morning"]}});
    apply(grid, {type: "exclude", row: b, reason: "light", timings: ["morning"]});
    assert.deepEqual(plain(grid.prep.groups.map(g => g.keys)), [[c.dataset.key], [c.dataset.key]]);
    assert.equal(b.line.one_pack, null);
    assert.equal(h.posts.length, 0);
  } finally {form.remove(); h.restore();}
}

module.exports = {checkPrepServerCases, checkPrepSelection, checkPrepGroupsAndLimits, checkLivePrepPlan, checkPrepRenumbering};
