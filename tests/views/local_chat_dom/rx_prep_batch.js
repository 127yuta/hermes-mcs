"use strict";

const assert = require("node:assert/strict");
const {document, Element, StubEvent, content, button, settle} = require("./runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("./rx_support");

const plain = value => JSON.parse(JSON.stringify(value));
const drug = (n, extra = {}) => rxElectronicLine("合成錠 " + n + "mg", {
  drug_code: String(690000000 + n), timings: ["morning", "evening"], per_day: 2, ...extra});
const group = (group_no, positions, timing = "morning", kind = "one_pack") =>
  ({group_no, positions, kind, label: "合成組" + group_no, note: "", timings: [timing]});
const rule = (number, fields) => ({kind: "packing", status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "group", number}], value: {method: "one_pack"}, ...fields});

async function withEditor(lines, extra, run) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const show = Element.prototype.showModal, close = Element.prototype.close, active = document.activeElement;
  const record = rxPreviousRecord({lines, rp_numbers: lines.map(l => l.rp_no), mixes: [], prep_groups: [],
    instructions: [], period_confirmed_at: null, ...extra});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  const grid = form.grid, rows = grid.rows(), bar = grid.history.bar;
  const state = () => plain([grid.collect(), grid.collectInstructions(), grid.rows().map(r => [r.dataset.key, r.loadedPosition])]);
  let dialog;
  const menu = index => {rows[index].inputs.drug_name.focus(); h.press(form, "ContextMenu");};
  const toggle = index => {menu(index); h.press(form, " ");};
  const open = (method, timing = "morning") => {
    menu(0);
    const item = form.querySelectorAll(".rx-menu-item").find(node => content(node).includes("選んだ薬の包装・加工"));
    assert.ok(item && !item.disabled);
    item.click();
    assert.ok(dialog?.open);
    const panel = dialog.querySelector(".rx-prep-editor");
    const field = name => panel.querySelector('[name="batch_' + name + '"]');
    const set = (name, value) => h.type(panel, value, field(name));
    const select = (name, index, checked) => {
      const input = panel.querySelectorAll('[name="batch_' + name + '"]')[index];
      input.checked = checked;
      input.dispatchEvent(new StubEvent("input", {bubbles: true}));
    };
    set("method", method);
    if (timing) select("timing", ["all", "morning", "noon", "evening"].indexOf(timing), true);
    const accept = panel.querySelector(".button-primary");
    const apply = () => {assert.equal(accept.disabled, false, content(panel)); accept.click(); assert.equal(dialog.open, false);};
    return {panel, set, select, field, accept, apply, dialog};
  };
  try {
    Element.prototype.showModal = function() {dialog = this; this.open = true;};
    Element.prototype.close = function() {this.open = false; this.onclose?.();};
    await settle();
    toggle(0);
    menu(0);
    assert.ok(form.querySelectorAll(".rx-menu-item").find(n => content(n).includes("選んだ薬の包装・加工")).disabled);
    h.press(form, "Escape");
    toggle(1);
    await run({h, record, form, rows, grid, state, bar, open, toggle, menu});
  } finally {
    if (dialog?.open) dialog.close();
    if (show) Element.prototype.showModal = show; else delete Element.prototype.showModal;
    if (close) Element.prototype.close = close; else delete Element.prototype.close;
    form.remove();
    document.activeElement = active;
    h.restore();
  }
}

async function checkPrepBatchEntry() {
  const lines = Array.from({length: 12}, (_, i) => drug(i + 1));
  lines.push(drug(13, {rp_no: 2}));
  await withEditor(lines, {}, async ({h, grid, rows, open, toggle, bar, state, form, menu}) => {
    for (let i = 2; i < 12; i++) toggle(i);
    const before = state();
    const edit = open("instruction.crush");
    const old = edit.accept;
    edit.set("start", "2026-12-05");
    edit.set("end", "2026-12-04");
    assert.ok(old.disabled);
    edit.set("end", "2026-12-08");
    edit.panel.listeners.compositionstart();
    old.click();
    assert.deepEqual(state(), before);
    edit.panel.listeners.compositionend();
    edit.apply();
    old.click();
    assert.equal(h.posts.length, 0);
    assert.deepEqual(state()[0], before[0]);
    const applied = state(), [crush] = applied[1];
    assert.equal(applied[1].length, 1);
    assert.deepEqual(crush.targets, Array.from({length: 12}, (_, i) => ({scope: "line", number: i + 1})));
    assert.deepEqual(crush.timings, ["morning"]);
    assert.equal(crush.starts_on, "2026-12-05");
    assert.equal(crush.ends_on, "2026-12-08");
    assert.deepEqual(crush.value, {method: "crush"});
    assert.ok(grid.instructionNeedsCheck(1));
    assert.match(content(bar), /朝.*粉砕.*12薬/);
    const choose = mode => form.querySelector('[data-rx-view="' + mode + '"]').click();
    choose("dose"); choose("prep"); choose("order");
    toggle(1);
    assert.deepEqual(state(), applied);
    button(bar, "直前の加工変更を戻す").click();
    assert.deepEqual(state(), before);
    assert.ok(document.activeElement === rows[0].op);
    assert.equal(rows[1].dataset.selected, "");
    assert.ok(bar.hidden);

    toggle(1);
    open("instruction.crush").apply();
    const first = state();
    const second = open("group.separate");
    second.set("label", "B");
    for (let i = 1; i < 12; i++) second.select("member", i, false);
    second.apply();
    assert.deepEqual(state()[0].prep_groups, [{group_no: 1, kind: "separate", label: "B", note: "", timings: ["morning"], positions: [1]}]);
    assert.equal(state()[1].length, 1);
    assert.ok(!button(bar, "直前の加工変更を戻す"));
    const undo = button(bar, "直前の包装変更を戻す");
    undo.click(); undo.click();
    assert.deepEqual(state(), first);
    assert.ok(bar.hidden);
    // The normal G action is also a single operation, even after a batch.
    for (let i = 1; i < 12; i++) toggle(i);
    menu(0); h.press(form, "g");
    grid.prepPanel.querySelector('[name="prep_kind"]').value = "separate";
    button(grid.prepPanel, "入力に反映").click();
    assert.deepEqual(state()[0].prep_groups[0].positions, [1]);
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), first);
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepBatchRange() {
  const lines = [drug(1), drug(2), drug(3), drug(4, {rp_no: 2, form: "2"}), drug(5, {rp_no: 3})];
  await withEditor(lines, {prep_groups: [group(1, [3], "evening", "separate")]},
    async ({grid, rows, open, toggle, bar, state}) => {
      for (let i = 2; i < 5; i++) toggle(i);
      rows[3].dataset.pageAway = rows[4].dataset.pageAway = "1";
      const before = state();
      const edit = open("group.one_pack", "evening");
      assert.match(content(edit.panel), /選択5薬.*表示3薬.*表示外2薬.*変更候補2薬.*対象外3薬/);
      assert.match(content(edit.panel), /別包の組を確認/);
      assert.match(content(edit.panel), /表示範囲外/);
      assert.ok(edit.accept.disabled);
      edit.accept.click();
      assert.deepEqual(state(), before);
      button(edit.panel, "変更できる2薬だけを選ぶ").click();
      assert.match(content(edit.panel), /選び直して除外3薬/);
      edit.apply();
      assert.deepEqual(state()[0].prep_groups[1].positions, [1, 2]);
      assert.deepEqual(state()[0].lines.slice(2), before[0].lines.slice(2));
      button(bar, "直前の包装変更を戻す").click();
      assert.deepEqual(state(), before);
      const more = open("instruction.divide");
      button(more.panel, "表示外の2薬も候補に含める").click();
      assert.ok(more.accept.disabled, "an untimed PRN cannot join the morning order");
      button(more.panel, "変更できる4薬だけを選ぶ").click();
      more.apply();
      assert.deepEqual(state()[1][0].targets.map(t => t.number), [1, 2, 3, 5]);
      assert.equal(grid.instructionNeedsCheck(1), true);
    });
}

async function checkPrepBatchBindings() {
  const lines = Array.from({length: 4}, (_, i) => drug(i + 1, {one_pack: true,
    ...(i < 2 ? {} : {mix_no: 1, mixing: true})}));
  await withEditor(lines, {prep_groups: [group(1, [1, 2]), group(2, [3, 4], "evening")],
    mixes: [{mix_no: 1, rp_no: 1, ratio_text: "1:2", note: ""}], instructions: [rule(2)]},
  async ({grid, state, open, bar, rows}) => {
    const before = state(), [first, second] = grid.prep.groups;
    const outside = open("line.excluded", null);
    outside.set("reason", "other");
    assert.ok(outside.accept.disabled);
    outside.set("exclusion_note", "合成の補足");
    outside.apply();
    assert.equal(grid.prep.groups[0], second);
    assert.equal(second.group_no, 1);
    assert.deepEqual(state()[1][0].targets, [{scope: "group", number: 1}]);
    assert.deepEqual(state()[0].mixes, before[0].mixes);
    for (const line of state()[0].lines.slice(0, 2)) {
      assert.equal(line.one_pack, null);
      assert.equal(line.pack_exclusion, "other");
      assert.equal(line.pack_exclusion_note, "合成の補足");
    }
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), before);
    assert.equal(grid.prep.groups[0], first);
    assert.equal(grid.instructions[0]._preps[0], second);
    const add = open("instruction.one_pack", "all");
    add.set("group", "1");
    add.apply();
    assert.equal(grid.instructions[1]._preps[0], first);
    assert.deepEqual(state()[1][1].targets, [{scope: "group", number: 1}]);
    const remove = open("line.excluded", null);
    remove.set("reason", "light");
    assert.ok(remove.accept.disabled);
    assert.match(content(remove.panel), /組に追加指示/);
    remove.dialog.close();
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), before);
    assert.equal(grid.rows()[0], rows[0]);
  });
}

async function checkPrepBatchStale() {
  const edits = [
    ({rows}) => {rows[1].inputs.drug_name.value = "合成錠 35mg";},
    ({grid}) => {grid.rps()[0].inputs.usage.value = "合成用法";},
    ({grid}) => {grid.prep.groups[0] = {...grid.prep.groups[0]};},
    ({rows}) => {rows[0].loadedPosition = 2;},
    ({rows}) => {rows[1].dataset.selected = "";},
    ({rows}) => {rows[1].dataset.pageAway = "1";},
    ({record}) => {record.version++;},
    ({record}) => {record.paper_origin.version++;},
    ({grid}) => {grid.prepContext().receipt.version++;},
    ({grid}) => {grid.prepContext().read.source.draft.source_version = "09";},
    ({grid}) => {grid.prepContext().read.source.draft.read_id = "synthetic-retake";},
    ({grid, rows}) => {grid.prepContext().read.source.ids.set(rows[0], 3);},
    ({grid}) => {grid.prepContext().read.source.draft.checks.push({kind: "instruction_unresolved"});},
    ({form}) => {form.actorTurn++;},
    ({h}) => {h.model.meta.write_level = "read_only";},
    ({h}) => {h.model.meta.modules = [];},
    ({h}) => {h.model.patient = 2;},
    ({grid}) => {grid.removeRow(grid.rows()[1]); grid.undo();},
  ];
  for (const edit of edits) await withEditor([drug(1), drug(2), drug(3)], {
    prep_groups: [group(1, [3], "evening", "separate")],
    paper_origin: {version: 1, trace: {row_ids: [1, 2, 3], excluded: []}},
  }, async ctx => {
    const draft = {source_kind: "rx", source_version: "08", read_id: "synthetic", date_basis: "issued",
      checks: [], record: ctx.record};
    const read = ctx.h.run("rxReadNotes")(ctx.form, draft);
    const receipt = {receipt_id: 1, version: 3};
    ctx.grid.prepContext = () => ({read, receipt});
    const batch = ctx.open("instruction.crush");
    assert.ok(!batch.accept.disabled);
    edit(ctx);
    const after = ctx.state();
    batch.accept.click();
    assert.deepEqual(ctx.state(), after);
    assert.match(content(batch.panel), /変わりました/);
    assert.equal(ctx.h.posts.length, 0);
  });
  await withEditor([drug(1), drug(2)], {paper_instruction_extract: {unresolved: [{kind: "packing"}]}}, async ({open}) => {
    const batch = open("group.separate");
    assert.ok(batch.accept.disabled);
    assert.match(content(batch.panel), /原本の未確認/);
  });
  await withEditor([drug(1), drug(2)], {}, async ({open, h, form, grid, state, bar}) => {
    open("group.separate").apply();
    const applied = state(), undo = button(bar, "直前の包装変更を戻す");
    h.model.actor = 2;
    form.refreshActorRead();
    grid.refreshPrepUndo();
    undo.click();
    assert.ok(!bar.querySelector("button"));
    assert.match(content(bar), /戻せません/);
    assert.deepEqual(state(), applied);
  });
  await withEditor([drug(1), drug(2), drug(3)], {}, async ({open, grid, h, form, state, bar, rows, record}) => {
    open("group.one_pack").apply();
    h.type(form, "5", rows[2].inputs.amount);
    assert.ok(!bar.querySelector("button"));
    assert.match(content(bar), /戻せません.*調剤欄/);
    assert.equal(state()[0].prep_groups.length, 1);
    open("group.crush").apply();
    const undo = button(bar, "直前の加工変更を戻す");
    h.type(form, "11", grid.rps()[0].inputs.days);
    undo.click();
    assert.equal(grid.rps()[0].inputs.days.value, "11");
    assert.equal(state()[0].prep_groups.length, 2);
    assert.ok(!bar.querySelector("button"));
    open("instruction.crush").apply();
    grid.removeRow(rows[1]);
    assert.ok(!bar.querySelector("button"));
    assert.ok(!grid.undoBar.hidden);
    grid.undo();
    assert.equal(state()[1].length, 1);
    assert.ok(!bar.querySelector("button"));
    open("instruction.divide").apply();
    record.version++;
    button(bar, "直前の加工変更を戻す").click();
    assert.equal(state()[1].length, 2);
    assert.match(content(bar), /戻せません/);
    open("instruction.suspend").apply();
    grid.saved(grid.collect());
    assert.ok(bar.hidden);
    assert.ok(!bar.querySelector("button"));
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepBatchConfirmation() {
  const checked = rule(1, {kind: "processing", value: {method: "crush", confirmation: {status: "confirmed",
    confirmed_by: 1, evidence_version: "合成資料", evidence_date: "2026-12-01"}}});
  await withEditor([drug(1), drug(2)], {prep_groups: [group(1, [1, 2], "morning", "crush")], instructions: [checked]},
    async ({grid, state, bar, open}) => {
      const before = state();
      assert.equal(before[1][0].value.confirmation.status, "confirmed");
      open("group.separate", "evening").apply();
      button(bar, "直前の包装変更を戻す").click();
      assert.deepEqual(state(), before, "an unrelated operation leaves the original check in place");
      grid.legend.querySelector(".rx-prep-edit").click();
      button(grid.prepPanel, "まとめを外す").click();
      assert.equal(state()[1].length, 0);
      button(bar, "直前の加工変更を戻す").click();
      assert.deepEqual(state()[0], before[0]);
      assert.deepEqual(state()[1][0].value.confirmation, {status: "unconfirmed"});
      assert.ok(grid.instructionNeedsCheck(1));
    });
  const full = Array.from({length: 20}, (_, i) => group(i + 1, [i + 3], "morning", "separate"));
  await withEditor(Array.from({length: 22}, (_, i) => drug(i + 1)), {prep_groups: full}, async ({state, open}) => {
    const before = state(), edit = open("group.separate");
    assert.match(content(edit.panel), /20組まで/);
    assert.ok(edit.accept.disabled);
    edit.accept.click();
    assert.deepEqual(state(), before);
  });
}

async function checkPrepBatchRegister() {
  await withEditor([1, 2].map(n => drug(n, {per_day: 1, timings: ["morning"]})), {prescription_id: null},
    async ({grid, state, bar, open, h, form}) => {
      const draw = grid.drawPrepLegend, compare = grid.renderInstructionComparison;
      let draws = 0, comparisons = 0;
      grid.drawPrepLegend = (...args) => {draws++; return draw(...args);};
      grid.renderInstructionComparison = (...args) => {comparisons++; return compare(...args);};
      open("group.separate").apply();
      assert.deepEqual([draws, comparisons], [1, 1]);
      button(bar, "直前の包装変更を戻す").click();
      assert.deepEqual([draws, comparisons], [2, 2]);
      const split = open("instruction.excluded");
      split.set("start", "2026-12-05");
      split.apply();
      const undo = button(bar, "直前の包装変更を戻す");
      const expected = state()[1];
      assert.deepEqual(expected[0].value, {method: "excluded"});
      assert.equal(h.posts.length, 0);
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().length, 1);
      assert.deepEqual(h.created()[0][1].values.instructions, expected);
      assert.ok(bar.hidden);
      assert.ok(!bar.querySelector("button"));
      undo.click();
      assert.deepEqual(state()[1], expected);
      assert.deepEqual(state()[0].prep_groups, []);
      assert.equal(h.updated().length, 0);
    });
}

module.exports = {checkPrepBatchEntry, checkPrepBatchRange, checkPrepBatchBindings, checkPrepBatchStale,
  checkPrepBatchConfirmation, checkPrepBatchRegister};
