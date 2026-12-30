"use strict";

const assert = require("node:assert/strict");
const {document, Element, StubEvent, content, button, settle} = require("./runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("./rx_support");

const plain = value => JSON.parse(JSON.stringify(value));
const countRows = panel => panel.querySelectorAll(".rx-prep-counts").map(row => row.children.map(item => item.textContent));
const drug = (n, extra = {}) => rxElectronicLine("合成錠 " + n + "mg", {
  drug_code: String(690000000 + n), timings: ["morning", "evening"], per_day: 2, ...extra});
const group = (group_no, positions, timing = "morning", kind = "one_pack") =>
  ({group_no, positions, kind, label: "合成組" + group_no, note: "", timings: [timing]});
const rule = (number, fields) => ({kind: "packing", status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "group", number}], value: {method: "one_pack"}, ...fields});

async function withEditor(lines, extra, run, source) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const show = Element.prototype.showModal, close = Element.prototype.close, active = document.activeElement;
  const record = rxPreviousRecord({lines, rp_numbers: lines.map(l => l.rp_no), mixes: [], prep_groups: [],
    instructions: [], period_confirmed_at: null, ...extra});
  const form = h.run("rxForm")(1, record, () => {}, source?.(record));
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
  const days = () => {
    form.querySelector(".rx-page-find").click();
    const range = dialog.querySelector(".rx-batch-range");
    range.value = "selected";
    range.dispatchEvent(new StubEvent("change", {bubbles: true}));
    button(dialog, "該当する剤の日数を変更").click();
    const owner = grid.bulkDays.closest("dialog") || form;
    const radio = owner.querySelector('[name="day_group"]');
    if (radio) {
      assert.equal(radio.value, "7");
      radio.checked = true;
      radio.listeners.change();
      for (const box of owner.querySelector(".rx-day-rows").querySelectorAll("input")) {
        box.checked = true;
        box.listeners.change();
      }
    }
    return owner;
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
    await run({h, record, form, rows, grid, state, bar, open, toggle, menu, days});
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
    const summary = edit.panel.querySelector(".rx-batch-caption");
    assert.equal(summary.getAttribute("role"), "status");
    assert.deepEqual(countRows(summary), [["選択12薬"], ["変更候補12薬"]]);
    assert.match(content(summary.querySelector(".state-note")), /^候補の12薬は\s*薬剤師未確認$/);
    assert.match(content(summary), /朝.*粉砕/);
    edit.set("start", "2026-12-05");
    edit.set("end", "2026-12-04");
    assert.ok(old.disabled);
    assert.deepEqual(countRows(summary), [["選択12薬"]]);
    assert.doesNotMatch(content(summary), /薬剤師未確認/);
    edit.set("end", "2026-12-08");
    assert.match(content(summary), /朝.*2026-12-05〜2026-12-08.*粉砕/);
    assert.match(content(summary.querySelector(".state-note")), /^候補の12薬は\s*薬剤師未確認$/);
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
  // A page is not the selection. Keep the checked keys even if the keyboard
  // moves a drug off the page or an unrelated drug becomes visible.
  await withEditor(Array.from({length: 60}, (_, i) => drug(i + 1, {rp_no: i + 1})), {},
    async ({rows, grid, toggle, open, state, bar, form, h}) => {
      for (const i of [2, 31, 59]) toggle(i);
      rows[31].dataset.pageAway = rows[59].dataset.pageAway = "1";
      const before = state(), subset = open("group.separate");
      assert.notEqual(form.dataset.unsaved, "true");
      assert.deepEqual(countRows(subset.panel), [["選択5薬", "表示3薬", "表示外2薬"], ["変更候補3薬", "対象外2薬"]]);
      const outside = button(subset.panel, "表示外の2薬も候補に含める");
      const status = subset.panel.querySelector(".rx-batch-caption");
      subset.select("member", 4, false);
      assert.equal(outside.textContent, "表示外の1薬も候補に含める");
      assert.deepEqual(countRows(status), [["選択5薬", "表示3薬", "表示外1薬", "選び直して除外1薬"], ["変更候補3薬", "対象外1薬"]]);
      const outcomes = subset.panel.querySelectorAll(".rx-prep-outcome");
      assert.match(outcomes[0].textContent, /朝.*別包を追加/);
      assert.equal(outcomes[3].textContent, "対象外　表示範囲外の薬です。");
      assert.equal(outcomes[4].textContent, "今回の変更から除外");
      assert.doesNotMatch(content(status), /薬剤師未確認/);
      subset.select("member", 3, false);
      assert.ok(outside.hidden);
      assert.doesNotMatch(content(status), /表示外/);
      assert.deepEqual(countRows(status), [["選択5薬", "選び直して除外2薬"], ["変更候補3薬"]]);
      assert.equal(subset.accept.disabled, false);
      subset.select("member", 3, true);
      assert.equal(outside.hidden, false);
      assert.equal(outside.textContent, "表示外の1薬も候補に含める");
      subset.select("member", 4, true);
      assert.equal(outside.textContent, "表示外の2薬も候補に含める");
      button(subset.panel, "変更できる3薬だけを選ぶ").click();
      assert.ok(outside.hidden);
      assert.doesNotMatch(content(status), /表示外/);
      rows[6].dataset.pageAway = "1";
      subset.apply();
      assert.deepEqual(state()[0].prep_groups[0].positions, [1, 2, 3]);
      button(bar, "直前の包装変更を戻す").click();
      assert.deepEqual(state(), before);
      const all = open("group.separate");
      button(all.panel, "表示外の2薬も候補に含める").click();
      const selectedStatus = all.panel.querySelector(".rx-batch-caption");
      all.select("member", 3, false);
      assert.match(content(selectedStatus), /表示外の1薬を含む/);
      all.select("member", 4, false);
      assert.doesNotMatch(content(selectedStatus), /表示外/);
      all.select("member", 3, true);
      all.select("member", 4, true);
      assert.match(content(selectedStatus), /表示外の2薬を含む/);
      rows[1].dataset.pageAway = rows[2].dataset.pageAway = "1";
      delete rows[31].dataset.pageAway;
      all.apply();
      all.accept.click();
      assert.deepEqual(state()[0].prep_groups.map(g => g.positions), [[1, 2, 3, 32, 60]]);
      button(bar, "直前の包装変更を戻す").click();
      assert.deepEqual(state(), before);
      assert.equal(document.activeElement, rows[0].op);
      assert.equal(grid.readSelection().selected.length, 5);
      assert.equal(h.posts.length, 0);
    });
  await withEditor([drug(1), drug(2), drug(3)], {}, async ({rows, toggle, open, state, bar}) => {
    toggle(2);
    const before = state(), batch = open("group.separate");
    batch.set("label", "合成の組");
    batch.select("member", 2, false);
    rows[1].dataset.pageAway = "1";
    batch.accept.click();
    assert.deepEqual(state(), before);
    assert.match(content(batch.panel), /ページに表示する薬が変わりました.*表示外は1薬/);
    assert.doesNotMatch(content(batch.panel), /変更候補|を追加/);
    assert.equal(document.activeElement, button(batch.panel, "ページに関係なくチェックした薬を確認"));
    button(batch.panel, "ページに関係なくチェックした薬を確認").click();
    assert.equal(batch.field("label").value, "合成の組");
    batch.apply();
    assert.deepEqual(state()[0].prep_groups[0].positions, [1, 2]);
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), before);
    const review = open("group.separate");
    button(review.panel, "表示外の1薬も候補に含める").click();
    toggle(2); toggle(2);
    review.accept.click();
    assert.deepEqual(state(), before);
    assert.match(content(review.panel), /変わりました/);
  });
  const injections = [3, 4].map(n => drug(n, {rp_no: 2, form: "5", line_kind: "injection", mix_no: 1,
    mixing: true, days: null, timings: [], per_day: null, unit: "mL", usage: "静脈内点滴"}));
  for (const method of ["group.one_pack", "group.crush"]) await withEditor([drug(1), drug(2), ...injections],
    {mixes: [{mix_no: 1, rp_no: 2, ratio_text: "1:2", note: ""}]}, async ({open, toggle, state, bar}) => {
      toggle(2); toggle(3);
      const before = state(), edit = open(method, "all");
      assert.ok(edit.accept.disabled);
      assert.match(content(edit.panel), /注射薬と希釈液/);
      button(edit.panel, "変更できる2薬だけを選ぶ").click();
      edit.apply();
      assert.deepEqual(state()[0].prep_groups[0].positions, [1, 2]);
      assert.deepEqual(state()[0].lines.slice(2), before[0].lines.slice(2));
      bar.querySelector("button").click();
      assert.deepEqual(state(), before);
    });
  const medication_changes = [{position: 1, role: "continue", relation: "stop", evidence: "change_reason",
    confirmation: "confirmed", starts_on: "2026-12-20"}];
  await withEditor([drug(1), drug(2, {rp_no: 2})], {medication_changes}, async ({form, toggle}) => {
    toggle(1);
    form.querySelector(".rx-page-find").click();
    const dialog = document.body.querySelector("dialog"), range = dialog.querySelector(".rx-batch-range");
    for (const scope of ["page", "selected"]) {
      range.value = scope;
      range.listeners.change();
      assert.ok(button(dialog, "該当する剤の日数を変更").disabled);
      assert.match(content(dialog), /変更理由のある訂正/);
    }
  });
  const lines = [drug(1), drug(2), drug(3), drug(4, {rp_no: 2, form: "2"}), drug(5, {rp_no: 3})];
  await withEditor(lines, {prep_groups: [group(1, [3], "evening", "separate")]},
    async ({grid, rows, open, toggle, bar, state}) => {
      for (let i = 2; i < 5; i++) toggle(i);
      rows[3].dataset.pageAway = rows[4].dataset.pageAway = "1";
      const before = state();
      const edit = open("group.one_pack", "evening");
      assert.deepEqual(countRows(edit.panel), [["選択5薬", "表示3薬", "表示外2薬"], ["変更候補2薬", "対象外3薬"]]);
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

async function checkPrepBatchCell() {
  const pair = [1, 2].map(n => drug(n, {one_pack: true, drug_name: "合成同名錠 5mg"}));
  const pack = {...group(1, [1, 2]), timings: ["evening", "morning"]};
  await withEditor(pair, {prep_groups: [pack]}, async ({form, grid, rows, open, bar, state, h}) => {
    const original = grid.prep.groups[0];
    open("instruction.crush").apply();
    const applied = state(), oldUndo = button(bar, "直前の加工変更を戻す");
    const same = open("instruction.crush");
    assert.ok(same.accept.disabled);
    assert.deepEqual(countRows(same.panel)[1], ["変更候補0薬", "変更なし2薬"]);
    assert.doesNotMatch(content(same.panel.querySelector(".rx-prep-summary")), /薬剤師未確認/);
    for (const row of same.panel.querySelectorAll(".rx-prep-comparison")) assert.match(content(row), /粉砕・薬剤師未確認/);
    same.dialog.close();
    const view = name => form.querySelector('[data-rx-view="' + name + '"]').click();
    const edit = () => {
      view("dose");
      const list = form.querySelector(".rx-dose-grid").querySelector("tbody");
      const source = list.children[1].querySelector('[data-label="夕"]').querySelector(".rx-dose-source");
      source.open = true;
      source.ontoggle();
      button(source, "この薬の夕だけを編集（全期間）").click();
      return button(grid.prepPanel, "入力に反映");
    };
    edit().click();
    assert.deepEqual(state(), applied);
    assert.equal(bar.querySelector("button"), oldUndo);
    const apply = edit(), kind = grid.prepPanel.querySelector('[name="prep_kind"]');
    kind.value = "separate";
    kind.onchange();
    grid.prepPanel.querySelector('[name="prep_label"]').value = "夕包";
    apply.click();
    assert.ok(!button(bar, "直前の加工変更を戻す"));
    assert.deepEqual(state()[0].prep_groups.map(g => [g.kind, g.timings, g.positions]), [
      ["one_pack", ["morning"], [1, 2]], ["one_pack", ["evening"], [1]], ["separate", ["evening"], [2]],
    ]);
    assert.deepEqual(state()[1], applied[1]);
    assert.match(content(bar), /剤1 薬剤2.*夕.*別包.*夕包/);
    assert.doesNotMatch(content(bar), /朝|一包化|2薬/);
    view("dose"); view("order");
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), applied);
    assert.equal(grid.prep.groups[0], original);
    assert.ok(bar.hidden && document.activeElement === rows[1].inputs.drug_name);
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepBatchStale() {
  const edits = [
    ({rows}) => {rows[1].inputs.drug_name.value = "合成錠 35mg";},
    ({grid}) => {grid.rps()[0].inputs.usage.value = "合成用法";},
    ({grid}) => {grid.prep.groups[0] = {...grid.prep.groups[0]};},
    ({rows}) => {rows[0].loadedPosition = 2;},
    ({rows}) => {rows[1].dataset.selected = "";},
    ({grid, rows}) => {grid.toggleSelection(rows[1]); grid.toggleSelection(rows[1]);},
    ({rows}) => {rows[1].dataset.pageAway = "1";},
    ({record}) => {record.version++;},
    ({record}) => {record.paper_origin.version++;},
    ({grid}) => {grid.prepContext().receipt.version++;},
    ({grid}) => {grid.prepContext().read.source.draft.source_version = "09";},
    ({grid}) => {grid.prepContext().read.source.draft.read_id = "synthetic-retake";},
    ({grid, rows}) => {grid.prepContext().read.source.ids.set(rows[0], 3);},
    ({grid}) => {grid.prepContext().read.source.draft.checks.push({kind: "instruction_unresolved"});},
    ({grid}) => {grid.prepContext().read.source.draft.checks.push({kind: "prep", reason: "ambiguous_scope"});},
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
    const batch = ctx.open("instruction.crush");
    assert.ok(!batch.accept.disabled);
    edit(ctx);
    const after = ctx.state();
    batch.accept.click();
    assert.deepEqual(ctx.state(), after);
    assert.match(content(batch.panel), /変わりました/);
    assert.equal(ctx.h.posts.length, 0);
  }, record => ({
    read: {source_kind: "rx", source_version: "08", read_id: "synthetic", date_basis: "issued", checks: [], record},
    receipt: {receipt_id: 1, version: 3},
  }));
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
    assert.ok(!bar.querySelector("button"), "changing operators must retire the visible undo immediately");
    undo.click();
    assert.ok(!bar.querySelector("button"));
    assert.match(content(bar), /担当者.*編集権限.*戻せません/);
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

async function checkPrepEmptyMix() {
  const mix = {mix_no: 1, rp_no: 2, ratio_text: "1:2", note: ""};
  const mixed = [3, 4].map(n => drug(n, {rp_no: 2, mix_no: 1, mixing: true}));
  await withEditor([drug(1), drug(2), ...mixed], {mixes: [mix]}, async ({grid, rows, open, bar, state}) => {
    const original = state();
    open("group.separate").apply();
    grid.prepTarget("mixes", 1).click();
    button(grid.prepPanel, "入力に反映").click();
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), original);
    grid.removeRow(rows[3]);
    grid.removeRow(rows[2]);
    grid.legend.querySelector(".rx-prep-edit").click();
    button(grid.prepPanel, "混合を解除").click();
    assert.equal(grid.prep.mixes.length, 0);
    assert.ok(grid.undoBar.hidden && bar.hidden);
    assert.ok(document.activeElement === rows[0].inputs.drug_name);
    const before = state();
    open("group.one_pack").apply();
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), before);
  });
}

function pendingEnd({h, form}, rp, input = rp.inputs.started_on, value = "2026-12-01") {
  let deliver;
  h.answers["hc/pharmacy/period-end"] = () => new Promise(resolve => {deliver = resolve;});
  h.type(form, value, input);
  assert.ok(rp.carry().calculating);
  return async (ended_on = "2026-12-07") => {
    deliver({ended_on});
    await rp.periodRead;
  };
}

async function checkPrepResumedPeriod() {
  const pair = [1, 2].map(n => drug(n, {one_pack: true}));
  await withEditor(pair, {prep_groups: [group(1, [1, 2], "evening")]}, async ({grid, rows, form, h, state, open}) => {
    const [rp] = grid.rps(), replies = [];
    h.answers["hc/pharmacy/period-end"] = () => new Promise(resolve => replies.push(resolve));
    h.type(form, "2026-12-01", rp.inputs.started_on);
    const prior = rp.carry(), first = rp.periodRead;
    rp.pausePeriod();
    rp.resumePeriod();
    rp.resumePeriod(prior);
    assert.equal(replies.length, 2);
    replies[0]({ended_on: "2026-12-07"});
    await first;
    assert.ok(rp.carry().calculating);
    replies[1]({ended_on: null});
    await rp.periodRead;
    rp.resumePeriod(prior);
    assert.equal(replies.length, 2);
    assert.ok(rp.carry().calculationFailed);
    assert.match(content(rp.head), /期間を確認/);
    const before = state(), batch = open("group.separate");
    assert.ok(batch.accept.disabled);
    assert.match(content(batch.panel), /剤1の終了日を計算できません/);
    batch.dialog.close();
    grid.prepTarget("prep_groups", 1).openCell(rows[1], {key: rows[1].dataset.key, timing: "evening"});
    grid.prepPanel.querySelector('[name="prep_kind"]').value = "separate";
    button(grid.prepPanel, "入力に反映").click();
    assert.match(content(grid.prepPanel), /剤1の終了日を計算できません/);
    assert.deepEqual(state(), before);
    assert.equal(h.posts.length, 0);
  });
}

async function checkPartialPrepTargets() {
  const lines = [1, 2, 3, 4].map(n => drug(n, {rp_no: n <= 2 ? 1 : 2, one_pack: true}));
  const prep_groups = [group(1, [1, 2]), group(2, [3, 4])];
  const targets = [1, 2].map(number => ({scope: "group", number}));
  const instructions = [rule(1, {targets}), rule(1, {targets, kind: "processing", value: {method: "crush"}}),
    rule(1, {targets: [{scope: "line", number: 1}]})];
  await withEditor(lines, {prep_groups, instructions}, async ctx => {
    const {grid, bar, rows, state, h} = ctx, panel = grid.instructionPanel;
    await pendingEnd(ctx, grid.rps()[1])(null);
    const before = state();
    grid.prepTarget("prep_groups", 1).click();
    button(grid.prepPanel, "まとめを外す").click();
    const partial = state();
    assert.equal(partial[0].prep_groups.length, 1);
    for (const number of [1, 2]) {
      assert.equal(grid.displayRx().instructions[number - 1].stale, "target");
      const item = grid.instructions[number - 1];
      assert.deepEqual(grid.prepOperation("instruction", null, item).candidates.map(r => r.dataset.key),
        rows.slice(2).map(r => r.dataset.key));
      grid.instructionTarget(number).click();
      for (const label of ["この指示を外す", "指示を反映"]) {
        button(panel, label).click();
        assert.match(content(panel), /剤2の終了日を計算できません/);
        assert.deepEqual(state(), partial);
      }
      button(panel, "やめる").click();
    }
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), before);
    grid.instructionTarget(1).click();
    const second = panel.querySelectorAll('[name="ix_target"]')[1];
    second.checked = false;
    second.dispatchEvent(new StubEvent("change", {bubbles: true}));
    button(panel, "指示を反映").click();
    assert.match(content(panel), /剤2の終了日を計算できません/);
    button(panel, "やめる").click();
    assert.deepEqual(state(), before);
    grid.instructionTarget(3).click();
    button(panel, "この指示を外す").click();
    assert.equal(grid.instructions.length, 2);
    assert.equal(h.posts.length, 0);
  });
  // A missing source number must neither hide a known target nor select another group.
  const unresolved = rule(1, {targets: [{scope: "group", number: 99}, targets[1]]});
  await withEditor(lines, {prep_groups, instructions: [unresolved]}, async ctx => {
    const {grid, rows} = ctx;
    const end = pendingEnd(ctx, grid.rps()[1]);
    assert.equal(grid.displayRx().instructions[0].targets.length, 0);
    assert.deepEqual(grid.instructionRows(grid.instructions[0], rows).map(r => r.dataset.key),
      rows.slice(2).map(r => r.dataset.key));
    grid.instructionTarget(1).click();
    button(grid.instructionPanel, "この指示を外す").click();
    assert.match(content(grid.instructionPanel), /剤2の終了日を計算しています/);
    button(grid.instructionPanel, "やめる").click();
    await end();
    grid.instructionTarget(1).click();
    button(grid.instructionPanel, "この指示を外す").click();
    assert.equal(grid.instructions.length, 0);
  });
}

async function checkPrepPendingPeriod() {
  await checkPartialPrepTargets();
  const pair = [drug(1, {one_pack: true}), drug(2, {one_pack: true, rp_no: 2})];
  await withEditor(pair, {prep_groups: [group(1, [1, 2])]}, async ctx => {
    const {grid, state, bar, h, form} = ctx, rp = grid.rps()[1];
    const end = pendingEnd(ctx, rp);
    grid.prepTarget("prep_groups", 1).click();
    grid.prepPanel.querySelectorAll('[name="prep_member"]')[1].checked = false;
    for (const label of ["まとめを外す", "入力に反映"]) {
      button(grid.prepPanel, label).click();
      assert.match(content(grid.prepPanel), /剤2の終了日を計算しています/);
      assert.deepEqual(state()[0].prep_groups[0].positions, [1, 2]);
    }
    button(grid.prepPanel, "やめる").click();
    await end(null);
    const before = state();
    grid.prepTarget("prep_groups", 1).click();
    button(grid.prepPanel, "まとめを外す").click();
    assert.match(content(grid.prepPanel), /剤2の終了日を計算できません。日数と開始日を確認/);
    assert.deepEqual(state(), before);
    assert.ok(bar.hidden);
    button(grid.prepPanel, "やめる").click();
    h.type(form, "2026-12-07", rp.inputs.ended_on);
    const corrected = state();
    grid.prepTarget("prep_groups", 1).click();
    button(grid.prepPanel, "まとめを外す").click();
    assert.equal(grid.prep.groups.length, 0);
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), corrected);
  });
  const instructions = [rule(1, {targets: [{scope: "line", number: 1}]}),
    rule(2, {kind: "processing", targets: [{scope: "line", number: 1}], value: {method: "crush"}})];
  await withEditor([drug(1), drug(2, {pack_exclusion: "light"}), drug(3, {rp_no: 2, pack_exclusion: "light"})],
    {instructions}, async ctx => {
      const {grid, state, bar} = ctx;
      await pendingEnd(ctx, grid.rps()[0])(null);
      const before = state();
      for (const number of [1, 2]) {
        grid.instructionTarget(number).click();
        button(grid.instructionPanel, "この指示を外す").click();
        assert.match(content(grid.instructionPanel), /剤1の終了日を計算できません/);
        button(grid.instructionPanel, "やめる").click();
      }
      grid.prepTarget("exclusions", 2).click();
      button(grid.prepPanel, "包外を解除").click();
      assert.match(content(grid.prepPanel), /剤1の終了日を計算できません/);
      button(grid.prepPanel, "やめる").click();
      assert.deepEqual(state(), before);
      grid.prepTarget("exclusions", 3).click();
      button(grid.prepPanel, "包外を解除").click();
      assert.equal(grid.rows()[2].line.pack_exclusion, "");
      button(bar, "直前の包装変更を戻す").click();
      assert.deepEqual(state(), before);
    });
  await withEditor([drug(1), drug(2)], {}, async ctx => {
    const {grid, state, bar, open, h} = ctx, [rp] = grid.rps();
    const end = pendingEnd(ctx, rp), edit = open("instruction.crush");
    edit.set("start", "2026-12-20");
    edit.set("end", "2026-12-21");
    assert.ok(edit.accept.disabled);
    assert.match(content(edit.panel), /終了日を計算/);
    edit.accept.click();
    assert.equal(state()[1].length, 0);
    await end();
    assert.ok(edit.accept.disabled);
    assert.match(content(edit.panel), /服用期間外/);
    edit.set("start", "2026-12-05");
    edit.set("end", "2026-12-07");
    edit.apply();
    assert.equal(state()[1][0].ends_on, "2026-12-07");
    assert.ok(!grid.displayRx().instructions[0].stale);
    button(bar, "直前の加工変更を戻す").click();
    assert.equal(state()[1].length, 0);
    assert.equal(rp.inputs.ended_on.value, "2026-12-07");
    assert.equal(h.posts.length, 0);
  });
  await withEditor([drug(1), drug(2)], {}, async ctx => {
    const {grid, open, state, form, h} = ctx, [rp] = grid.rps();
    const end = pendingEnd(ctx, rp), edit = open("instruction.crush");
    await end(null);
    assert.ok(edit.accept.disabled);
    assert.match(content(edit.panel), /終了日を計算できません/);
    edit.dialog.close();
    h.type(form, "2026-12-07", rp.inputs.ended_on);
    open("instruction.crush").apply();
    assert.equal(state()[1].length, 1);
  });
  await withEditor([drug(1), drug(2)], {paper_origin: {version: 1, trace: {row_ids: [1, 2], excluded: []}}}, async ctx => {
    const {grid, record, open, state, bar} = ctx;
    const end = pendingEnd(ctx, grid.rps()[0]), edit = open("instruction.crush");
    record.paper_origin.version++;
    await end();
    assert.ok(edit.accept.disabled);
    assert.match(content(edit.panel), /変わりました/);
    edit.dialog.close();
    assert.equal(state()[1].length, 0);
    open("group.separate").apply();
    record.paper_origin.version++;
    button(bar, "直前の包装変更を戻す").click();
    assert.match(content(bar), /戻せません/);
    assert.equal(state()[0].prep_groups.length, 1);
  });
  await withEditor([drug(1), drug(2)], {}, async ctx => {
    const {grid, toggle, rows, state, bar} = ctx, [rp] = grid.rps();
    toggle(1);
    const end = pendingEnd(ctx, rp);
    grid.openInstruction("processing", rows[0]);
    const status = grid.instructionPanel.querySelector('[name="ix_status"]');
    status.value = "confirmed";
    status.onchange();
    button(grid.instructionPanel, "指示を反映").click();
    assert.match(content(grid.instructionPanel), /終了日を計算/);
    button(grid.instructionPanel, "やめる").click();
    assert.equal(state()[1].length, 0);
    grid.openPrep("group", rows[0]);
    button(grid.prepPanel, "入力に反映").click();
    assert.match(content(grid.prepPanel), /終了日を計算/);
    assert.equal(grid.prep.groups.length, 0);
    await end();
    button(grid.prepPanel, "入力に反映").click();
    assert.match(content(grid.prepPanel), /変わりました/);
    assert.equal(grid.prep.groups.length, 0);
    button(grid.prepPanel, "やめる").click();
    grid.openPrep("group", rows[0]);
    button(grid.prepPanel, "入力に反映").click();
    assert.deepEqual(state()[0].prep_groups[0].positions, [1]);
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state()[0].prep_groups, []);
    assert.equal(rp.inputs.ended_on.value, "2026-12-07");
  });
  await withEditor([drug(1), drug(2, {rp_no: 2})], {}, async ctx => {
    const {grid, open, bar, state} = ctx;
    const end = pendingEnd(ctx, grid.rps()[1]), edit = open("group.separate");
    assert.ok(edit.accept.disabled);
    edit.select("member", 1, false);
    edit.apply();
    await end();
    assert.deepEqual(state()[0].prep_groups[0].positions, [1]);
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state()[0].prep_groups, []);
    assert.equal(grid.rps()[1].inputs.ended_on.value, "2026-12-07");
  });
}

async function checkPrepRestoredPeriod() {
  for (const remove of [false, true]) await withEditor([drug(1), drug(2, {rp_no: 2})], {}, async ctx => {
    const {h, form, grid, rows, days, bar, state, open} = ctx, rp = grid.rps()[1];
    await pendingEnd(ctx, rp)(null);
    if (remove) {
      grid.removeRow(rows[1]);
      grid.undo();
    } else {
      h.answers["hc/pharmacy/period-end"] = {ended_on: "2026-12-14"};
      const owner = days();
      h.type(owner, "14", grid.bulkDays);
      await h.applyBatch(button(owner, "日数を反映"));
      await rp.periodRead;
      assert.equal(rp.inputs.days.value, "14");
      assert.equal(rp.inputs.ended_on.value, "2026-12-14");
      button(bar, "日数を戻す").click();
    }
    assert.equal(rp.inputs.days.value, "7");
    assert.match(rp.periodWarning.textContent, /計算できません/);
    const before = state(), edit = open("instruction.crush");
    edit.set("start", "2026-12-20");
    edit.set("end", "2026-12-21");
    edit.accept.click();
    assert.deepEqual(state(), before, "a failed calculation still blocks both targets after undo");
    assert.ok(edit.accept.disabled);
    assert.match(content(edit.panel), /剤2の終了日を計算できません/);
    edit.dialog.close();
    grid.openPrep("group", rows[1]);
    button(grid.prepPanel, "入力に反映").click();
    assert.match(content(grid.prepPanel), /計算できません/);
    button(grid.prepPanel, "やめる").click();
    await pendingEnd(ctx, rp)();
    open("instruction.crush").apply();
    assert.equal(state()[1][0].targets.length, 2);
    // Only the day-count trial and its recheck may run. Undo and packaging stay local.
    assert.deepEqual(h.posts.map(([path, body]) => [path, body.schedule_preview?.expected_revision]),
      remove ? [] : [["api/hc/pharmacy/prescription.preview", undefined], ["api/hc/pharmacy/prescription.preview", "a".repeat(64)]]);
  });
}

async function checkPrepMovePeriod() {
  const lines = [1, 2].map(n => drug(n, {started_on: "2026-12-01"}));
  for (const failed of [1, 0]) await withEditor(lines, {}, async ctx => {
    const {grid, rows, h, form, menu, bar, open, state} = ctx;
    grid.split(rows[1]);
    const rp = grid.rps()[failed];
    h.type(form, "8", rp.inputs.days);
    await rp.periodRead;
    await pendingEnd(ctx, rp, rp.inputs.days, "7")(null);
    const before = state(), undo = button(bar, "行の操作を戻す");
    const warning = "剤" + rp.number + "の終了日を計算できません";
    for (const key of ["j", "m"]) {
      menu(1);
      h.press(form, key);
      if (key === "m") h.press(form, "1");
      assert.deepEqual(state(), before, "a failed end and an untouched blank end cannot be merged");
      assert.ok(content(form).includes(warning));
      assert.equal(document.activeElement, rows[1].inputs.drug_name);
      assert.equal(button(bar, "行の操作を戻す"), undo);
    }
    // Undoing the split would also merge the rows after a new, failed calculation.
    undo.click();
    assert.deepEqual(state(), before);
    assert.match(content(bar), /戻せません/);
    assert.equal(document.activeElement, rp.inputs.days);
    const edit = open("instruction.crush");
    edit.set("start", "2026-12-20");
    edit.set("end", "2026-12-21");
    edit.accept.click();
    assert.ok(edit.accept.disabled && content(edit.panel).includes(warning));
    assert.deepEqual(state(), before);
    edit.dialog.close();
    for (const group of grid.rps()) h.type(form, "2026-12-07", group.inputs.ended_on);
    assert.ok(grid.joinPrevious(grid.rps()[1]));
    assert.ok(!content(form).includes(warning));
    assert.equal(h.posts.length, 0);
  });
  await withEditor(lines, {}, async ctx => {
    const {grid, rows, bar, h, open} = ctx, [first] = grid.rps();
    grid.split(rows[1]);
    assert.ok(grid.joinPrevious(grid.rps()[1]), "two original blank ends still match");
    grid.moveRow(rows[1], null);
    const second = grid.rps()[1];
    const end = pendingEnd(ctx, second, second.inputs.days, "7");
    button(bar, "行の操作を戻す").click();
    assert.equal(grid.rpOf(rows[1]), second, "preserve a new read even before its result arrives");
    await end(null);
    await pendingEnd(ctx, first, first.inputs.days, "7")(null);
    assert.ok(grid.joinPrevious(second), "two failed calculations still match");
    assert.ok(first.carry().calculationFailed);
    assert.ok(open("instruction.crush").accept.disabled);
    assert.equal(h.posts.length, 0);
  });
  await withEditor(lines, {}, async ctx => {
    const {grid, rows, form, h, bar} = ctx, [first] = grid.rps();
    h.type(form, "7", first.inputs.days);
    await first.periodRead;
    grid.split(rows[1]);
    const second = grid.rps()[1];
    for (const days of ["8", "7"]) {
      h.type(form, days, second.inputs.days);
      await second.periodRead;
    }
    button(bar, "行の操作を戻す").click();
    assert.equal(grid.rpOf(rows[1]), first, "undo is safe after recalculating the same end");
    assert.equal(first.inputs.ended_on.value, "2026-12-07");
  });
}

async function checkPrepUndoNumbering() {
  const lines = [drug(1), drug(2, {rp_no: 2}), drug(3, {rp_no: 3, supplements: [{kind: "2", text: "一包化"}]})];
  for (const action of ["join", "move"]) await withEditor(lines, {}, async ctx => {
    const {grid, rows, bar, open, toggle, state, h} = ctx;
    const before = state(), [first, second, third] = grid.rps();
    if (action === "join") assert.ok(grid.joinPrevious(second));
    else grid.moveRow(rows[1], first);
    assert.equal(third.number, 2);
    button(bar, "行の操作を戻す").click();
    assert.equal(document.activeElement, rows[1].inputs.drug_name);
    assert.deepEqual(state(), before);
    assert.deepEqual(Array.from(grid.displayRx().lines, line => line.rp_no), before[0].lines.map(line => line.rp_no));
    assert.match(content(third.head), /剤3・1薬/);
    assert.equal(third.inputs.days.getAttribute("aria-label"), "剤3 日数");

    // An unselected drug in the restored second Rp cannot satisfy the third Rp's supplement.
    toggle(1);
    toggle(2);
    const edit = open("line.excluded", null);
    edit.set("reason", "light");
    assert.deepEqual(countRows(edit.panel)[1], ["変更候補1薬", "対象外1薬"]);
    const last = edit.panel.querySelectorAll('[name="batch_member"]')[1];
    assert.match(content(last.closest("label")), /剤3 薬剤1.*同じ剤の一包化の補足/s);
    assert.ok(edit.accept.disabled);
    edit.accept.click();
    assert.deepEqual(state(), before);
    edit.dialog.close();

    await pendingEnd(ctx, third)(null);
    const failed = open("instruction.crush");
    assert.match(content(failed.panel), /剤3の終了日を計算できません/);
    assert.ok(failed.accept.disabled);
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepRowPeriod() {
  const lines = [drug(1), drug(2), drug(3, {rp_no: 2})];
  for (const action of ["join", "split", "remove"]) await withEditor(lines, {}, async ctx => {
    const {form, grid, rows, bar, open, state, h} = ctx, [first, second] = grid.rps();
    const end = pendingEnd(ctx, first, form.querySelector('[name="start_all"]'));
    if (action === "join") assert.ok(grid.joinPrevious(second));
    if (action === "split") grid.split(rows[1]);
    if (action === "remove") grid.removeRow(rows[1]);
    await end(null);
    assert.ok(first.carry().calculationFailed);
    delete h.answers["hc/pharmacy/period-end"];
    if (action === "remove") grid.undo();
    else button(bar, "行の操作を戻す").click();
    await Promise.all(grid.rps().map(rp => rp.periodRead));
    assert.equal(grid.rps()[0], first);
    assert.equal(grid.rps()[1], second);
    assert.equal(grid.rpOf(rows[1]), first);
    // Only the detached rp had its read cancelled. A live one keeps the failure.
    assert.equal(second.inputs.ended_on.value, action === "join" ? "2026-12-07" : "");
    assert.equal(h.reads.filter(([path]) => path === "hc/pharmacy/period-end").length, action === "join" ? 2 : 1);
    const edit = open("instruction.crush");
    edit.set("start", "2026-12-20");
    edit.set("end", "2026-12-21");
    edit.accept.click();
    assert.deepEqual(state()[1], [], action);
    assert.ok(edit.accept.disabled);
    assert.match(content(edit.panel), /剤1の終了日を計算できません/);
    assert.equal(h.posts.length, 0);
  });
  await withEditor(lines, {}, async ctx => {
    const {grid, h, form, bar} = ctx, [first, second] = grid.rps();
    const end = pendingEnd(ctx, first, form.querySelector('[name="start_all"]'));
    assert.ok(grid.joinPrevious(second));
    await end();
    delete h.answers["hc/pharmacy/period-end"];
    button(bar, "行の操作を戻す").click();
    assert.equal(first.inputs.ended_on.value, "2026-12-07");
    h.type(form, "8", first.inputs.days);
    await Promise.all([first.periodRead, second.periodRead]);
    assert.equal(first.inputs.ended_on.value, "2026-12-08", "undo must keep a calculated end automatic");
  });
}

async function checkPrepOtherPeriod() {
  await withEditor([drug(1), drug(2), drug(3, {rp_no: 2})], {}, async ctx => {
    const {h, grid, form, rows, open, bar, state} = ctx, other = grid.rps()[1];
    const end = pendingEnd(ctx, other);
    open("instruction.crush").apply();
    await end();
    button(bar, "直前の加工変更を戻す").click();
    assert.deepEqual(state()[1], []);
    assert.equal(other.inputs.ended_on.value, "2026-12-07");
    grid.openPrep("group", rows[0]);
    button(grid.prepPanel, "入力に反映").click();
    const undo = button(bar, "直前の包装変更を戻す");
    // Even retyping the calculated date makes it an individually entered end.
    h.type(form, "2026-12-07", other.inputs.ended_on);
    undo.click();
    assert.match(content(bar), /戻せません/);
    assert.equal(state()[0].prep_groups.length, 1);
  });
  const instructions = [rule(3, {targets: [{scope: "line", number: 3}], value: {method: "separate"}})];
  await withEditor([drug(1), drug(2), drug(3, {rp_no: 2, started_on: "2026-12-01"})], {instructions}, async ctx => {
    const {grid, open, bar, state, h} = ctx, other = grid.rps()[1];
    const end = pendingEnd(ctx, other);
    assert.equal(grid.displayRx().instructions[0].stale, "");
    open("group.separate").apply();
    await end();
    assert.equal(grid.displayRx().instructions[0].stale, "course");
    assert.match(content(grid.instructionTarget(1)), /用法・期間を再確認/);
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state()[0].prep_groups, []);
    assert.deepEqual(state()[1], instructions);
    assert.equal(other.inputs.ended_on.value, "2026-12-07");
    assert.ok(grid.instructionNeedsCheck(1));
    assert.match(content(grid.instructionTarget(1)), /用法・期間を再確認/);
    // The display omits the stale value. A real change to it must still retire undo.
    grid.openPrep("group", grid.rows()[0]);
    button(grid.prepPanel, "入力に反映").click();
    grid.instructions[0].value.method = "one_pack";
    button(bar, "直前の包装変更を戻す").click();
    assert.match(content(bar), /戻せません/);
    assert.equal(state()[0].prep_groups.length, 1);
    assert.equal(state()[1][0].value.method, "one_pack");
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepMixPeriod() {
  const mixes = [{mix_no: 1, rp_no: 2, ratio_text: "1:2", note: ""}];
  const mixed = [3, 4].map(n => drug(n, {rp_no: 2, mix_no: 1, mixing: true, started_on: "2026-12-01"}));
  const instructions = [{kind: "mixing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "mix", number: 1}],
    value: {method: "compound", mix_scope: "explicit_split", components: [
      {line_no: 3, ratio: "1", order: 1}, {line_no: 4, ratio: "2", order: 2}]}}];
  for (const edit of ["none", "end", "instruction"]) await withEditor([drug(1), drug(2), ...mixed], {mixes, instructions}, async ctx => {
    const {form, h, grid, rows, open, bar} = ctx, other = grid.rps()[1];
    const mix = grid.prep.mixes[0], item = grid.instructions[0];
    h.type(form, "8", other.inputs.days);
    const end = pendingEnd(ctx, other, other.inputs.days, "7");
    assert.equal(grid.displayRx().instructions[0].stale, "");
    open("group.separate").apply();
    const undo = button(bar, "直前の包装変更を戻す");
    await end();
    assert.equal(grid.displayRx().instructions[0].stale, "target");
    assert.match(content(grid.instructionTarget(1)), /対象を再確認/);
    if (edit === "end") h.type(form, "2026-12-07", other.inputs.ended_on);
    if (edit === "instruction") item.value.components[0].ratio = "3";
    undo.click();
    if (edit === "none") {
      assert.equal(grid.prep.groups.length, 0);
      assert.equal(document.activeElement, rows[0].op);
      assert.deepEqual(plain(item.value), instructions[0].value);
    } else {
      assert.match(content(bar), /戻せません/);
      assert.equal(grid.prep.groups.length, 1);
    }
    assert.equal(other.inputs.ended_on.value, "2026-12-07");
    assert.equal(grid.prep.mixes[0], mix);
    assert.equal(grid.instructions[0], item);
    assert.ok(grid.mixPlan().changes.has(1));
    if (edit === "none") {
      open("group.crush", "all").apply();
      assert.deepEqual(plain(grid.prep.groups[0].keys), plain(rows.slice(0, 2).map(row => row.dataset.key)));
      button(bar, "直前の加工変更を戻す").click();
      assert.ok(grid.mixPlan().changes.has(1));
      ctx.toggle(2);
      const related = open("group.crush", "all");
      assert.ok(related.accept.disabled);
      assert.match(content(related.panel), /混合の対象を確認/);
    }
    assert.match(content(grid.instructionTarget(1)), /対象を再確認/);
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepBusyUndo() {
  for (const edit of ["date", "delete", "mix"]) await withEditor([drug(1), drug(2),
    ...[3, 4].map(n => drug(n, {rp_no: 2, mix_no: 1, mixing: true}))],
  {mixes: [{mix_no: 1, rp_no: 2, ratio_text: "1:2", note: ""}]}, async ({h, grid, form, open, bar, state}) => {
    open("instruction.crush").apply();
    const undo = button(bar, "直前の加工変更を戻す");
    if (edit === "mix") {
      grid.prepTarget("mixes", 1).click();
      h.type(form, "1:3", grid.prepPanel.querySelector('[name="prep_ratio"]'));
      button(grid.prepPanel, "入力に反映").click();
      assert.equal(grid.prep.mixes[0].ratio_text, "1:3");
    } else {
      grid.instructionTarget(1).click();
      if (edit === "delete") button(grid.instructionPanel, "この指示を外す").click();
      else {
        h.type(form, "2026-12-05", grid.instructionPanel.querySelector('[name="ix_starts_on"]'));
        button(grid.instructionPanel, "指示を反映").click();
        assert.equal(grid.instructions[0].starts_on, "2026-12-05");
      }
    }
    assert.equal(grid.instructions.length, edit === "delete" ? 0 : 1);
    assert.ok(!bar.hidden && !bar.querySelector("button"));
    assert.match(content(bar), /変わったため戻せません.*調剤欄.*追加指示/);
    const after = state();
    undo.click();
    assert.deepEqual(state(), after);
  });
  await withEditor([drug(1), drug(2, {rp_no: 2})], {}, async ({h, grid, form, days, open, bar}) => {
    open("group.separate").apply();
    const obsolete = button(bar, "直前の包装変更を戻す"), owner = days();
    h.type(owner, "14", grid.bulkDays);
    await h.applyBatch(button(owner, "日数を反映"));
    const [first, second] = grid.rps();
    assert.deepEqual([first.inputs.days.value, second.inputs.days.value], ["14", "14"]);
    h.type(form, "9", second.inputs.days);
    obsolete.click();
    button(bar, "日数を戻す").click();
    assert.deepEqual([first.inputs.days.value, second.inputs.days.value], ["7", "9"]);
    assert.equal(grid.prep.groups.length, 1);
    assert.ok(!bar.querySelector("button"));
  });
  for (const instruction of [true, false]) await withEditor([drug(1), drug(2)], {}, async ctx => {
    const {form, grid, days, open, bar, state, h} = ctx, before = state();
    open("group.separate").apply();
    const applied = state(), summary = content(bar), undo = button(bar, "直前の包装変更を戻す");
    if (instruction) grid.instructionPanel.querySelector(".rx-ix-add").click();
    const owner = instruction ? form : days();
    const input = instruction ? grid.instructionPanel.querySelector('[name="ix_starts_on"]') : grid.bulkDays;
    const value = instruction ? "2026-12-03" : "14";
    undo.click();
    assert.ok(bar.querySelector("button") === undo);
    assert.match(content(bar), instruction ? /追加指示.*やめる/ : /一括入力をやめる/);
    h.type(owner, value, input);
    undo.click();
    assert.ok(owner.contains(input));
    assert.equal(input.value, value);
    assert.deepEqual(state(), applied);
    if (instruction) button(grid.instructionPanel, "やめる").click();
    else button(owner, "一括入力をやめる").click();
    assert.ok(bar.querySelector("button") === undo);
    assert.equal(content(bar), summary);
    undo.click();
    assert.deepEqual(state(), before);
    assert.ok(bar.hidden);
    assert.equal(h.posts.length, 0);
  });
}

async function checkPrepUnchanged() {
  await withEditor([drug(1), drug(2)], {}, async ({h, grid, form, open, bar, state, toggle, rows}) => {
    const before = state(), picker = form.querySelector(".rx-source-picker");
    h.answers["hc/pharmacy/sources"] = {items: [{source_id: 1, name: "合成候補"}]};
    await picker.reload();
    const select = picker.querySelector("select");
    open("group.one_pack").apply();
    const undo = button(bar, "直前の包装変更を戻す");
    h.type(form, "1", select);
    select.onchange();
    assert.ok(bar.querySelector("button") === undo);
    grid.prepTarget("prep_groups", 1).click();
    h.type(form, "未反映", grid.prepPanel.querySelector('[name="prep_note"]'));
    button(grid.prepPanel, "やめる").click();
    assert.ok(bar.querySelector("button") === undo);
    grid.prepTarget("prep_groups", 1).click();
    button(grid.prepPanel, "入力に反映").click();
    assert.ok(bar.querySelector("button") === undo);
    undo.click();
    assert.deepEqual(state(), before);
    toggle(1);
    grid.openPrep("exclude", rows[0]);
    h.type(form, "light", grid.prepPanel.querySelector('[name="prep_reason"]'));
    button(grid.prepPanel, "入力に反映").click();
    grid.prepTarget("exclusions", 1).click();
    button(grid.prepPanel, "入力に反映").click();
    button(bar, "直前の包装変更を戻す").click();
    assert.deepEqual(state(), before);
    toggle(1);
    open("group.separate").apply();
    button(picker, "処方元を入力").click();
    assert.equal(form.querySelector('[name="institution"]').value, "合成候補");
    assert.ok(!bar.querySelector("button"));
    assert.match(content(bar), /戻せません/);
  });
}

async function checkPrepBatchConfirmation() {
  const checked = rule(1, {kind: "processing", value: {method: "crush", confirmation: {status: "confirmed",
    confirmed_by: 1, evidence_version: "合成資料", evidence_date: "2026-12-01"}}});
  const morning = (...numbers) => ({...checked, timings: ["morning"], targets: numbers.map(number => ({scope: "line", number}))});
  await withEditor([drug(1), drug(2)], {instructions: [morning(1, 2)]}, async ({open}) => {
    const edit = open("instruction.crush");
    const status = edit.panel.querySelector(".rx-prep-summary");
    assert.deepEqual(countRows(status)[1], ["変更候補0薬", "変更なし2薬"]);
    assert.doesNotMatch(content(status), /薬剤師未確認/);
    for (const row of edit.panel.querySelectorAll(".rx-prep-comparison")) assert.match(content(row), /粉砕・薬剤師確認済み/);
    assert.ok(edit.accept.disabled);
  });
  await withEditor([drug(1), drug(2, {rp_no: 2})], {instructions: [morning(2)]}, async ({open, rows, state, bar}) => {
    rows[1].dataset.pageAway = "1";
    const before = state(), edit = open("instruction.crush", null);
    const status = edit.panel.querySelector(".rx-prep-summary");
    const outside = button(edit.panel, "表示外の1薬も候補に含める");
    assert.equal(outside.hidden, false);
    edit.select("timing", 2, true);
    assert.deepEqual(countRows(status)[1], ["変更候補0薬", "対象外2薬"]);
    assert.doesNotMatch(content(status), /薬剤師未確認/);
    assert.ok(edit.accept.disabled && outside.hidden);
    edit.select("timing", 2, false);
    edit.select("timing", 1, true);
    assert.deepEqual(countRows(status), [["選択2薬", "表示1薬", "表示外1薬"], ["変更候補1薬", "変更なし1薬"]]);
    assert.match(content(status), /候補の1薬は\s*薬剤師未確認/);
    assert.ok(!edit.accept.disabled && outside.hidden);
    edit.select("member", 0, false);
    assert.deepEqual(countRows(status)[1], ["変更候補0薬", "変更なし1薬"]);
    assert.doesNotMatch(content(status), /薬剤師未確認/);
    assert.ok(edit.accept.disabled && outside.hidden);
    edit.select("member", 0, true);
    assert.match(content(status), /候補の1薬は\s*薬剤師未確認/);
    edit.select("timing", 1, false);
    edit.select("timing", 3, true);
    assert.equal(outside.hidden, false);
    assert.ok(!button(edit.panel, "変更できる1薬だけを選ぶ").hidden);
    outside.click();
    assert.match(content(status), /候補の2薬は\s*薬剤師未確認/);
    edit.apply();
    assert.deepEqual(state()[1][1].timings, ["evening"]);
    button(bar, "直前の加工変更を戻す").click();
    assert.deepEqual(state(), before);
  });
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
  await checkPrepBatchHiddenLimits();
}

async function checkPrepBatchHiddenLimits() {
  const lines = Array.from({length: 21}, (_, i) => drug(i + 1, {rp_no: i + 1}));
  const prep_groups = Array.from({length: 19}, (_, i) => group(i + 1, [i + 3], "morning", "separate"));
  const instructions = Array.from({length: 239}, (_, i) => ({
    kind: "schedule", status: "unknown", origin: {kind: "manual"}, targets: [{scope: "line", number: 3}],
    starts_on: new Date(Date.UTC(2026, 0, i + 1)).toISOString().slice(0, 10),
  }));
  await withEditor(lines, {prep_groups, instructions}, async ({rows, open, state}) => {
    const outside = edit => button(edit.panel, "表示外の1薬も候補に含める");
    const include = edit => {
      assert.deepEqual(countRows(edit.panel)[1], ["変更候補1薬", "対象外1薬"]);
      assert.ok(!outside(edit).hidden);
      outside(edit).click();
      assert.deepEqual(countRows(edit.panel)[1], ["変更候補2薬"]);
      edit.apply();
    };
    rows[1].dataset.pageAway = "1";
    include(open("group.crush"));
    assert.equal(state()[0].prep_groups.length, 20);
    // A new instruction on an existing group does not create a 21st group.
    rows[1].dataset.pageAway = "1";
    const reuse = open("instruction.crush");
    reuse.set("group", "20");
    include(reuse);
    const full = state();
    assert.equal(full[1].length, 240);
    assert.deepEqual(full[1][239].targets, [{scope: "group", number: 20}]);
    rows[1].dataset.pageAway = "1";
    for (const [method, reason] of [["group.crush", /20組まで/], ["instruction.crush", /240件まで/]]) {
      const edit = open(method, "evening");
      assert.deepEqual(countRows(edit.panel), [["選択2薬", "表示1薬", "表示外1薬"], ["変更候補0薬", "対象外2薬"]]);
      assert.ok(outside(edit).hidden && edit.accept.disabled);
      for (const row of edit.panel.querySelectorAll(".rx-prep-outcome")) assert.match(content(row), reason);
      edit.dialog.close();
    }
    assert.deepEqual(state(), full);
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

module.exports = {checkPrepBatchEntry, checkPrepBatchRange, checkPrepBatchBindings, checkPrepBatchCell, checkPrepBatchStale,
  checkPrepEmptyMix, checkPrepPendingPeriod, checkPrepResumedPeriod, checkPrepRestoredPeriod, checkPrepRowPeriod,
  checkPrepOtherPeriod, checkPrepMixPeriod, checkPrepMovePeriod, checkPrepUndoNumbering, checkPrepBusyUndo, checkPrepUnchanged,
  checkPrepBatchConfirmation, checkPrepBatchRegister};
