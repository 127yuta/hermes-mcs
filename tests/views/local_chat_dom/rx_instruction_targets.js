"use strict";
const assert = require("node:assert/strict");
const {StubEvent, button, content, document, settle} = require("./runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("./rx_support");

async function withPicker(record, exercise) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const form = h.run("rxForm")(1, {...record, period_confirmed_at: null}, () => {});
  document.body.append(form);
  try {
    await settle();
    h.flush();
    await settle();
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const checks = () => editor.querySelectorAll('[name="ix_target"]');
    const fire = (node, type, attrs) => {
      const event = Object.assign(new StubEvent(type, {bubbles: true, cancelable: true}), attrs);
      node.dispatchEvent(event);
      return event;
    };
    const choose = (node, value) => {
      node.value = value;
      node.onchange?.();
      fire(node, "change");
    };
    const pick = (n, checked = true) => {
      const input = checks()[n - 1];
      assert.ok(!input.disabled && !input.parentNode.hidden);
      input.checked = checked;
      fire(input, "input");
      fire(input, "change");
    };
    const filter = text => {
      const input = field("filter");
      input.value = text;
      fire(input, "input");
      h.flush();
    };
    const click = text => {
      const control = button(editor, text);
      assert.ok(control && !control.disabled && !control.hidden, text);
      control.click();
    };
    const toggleRow = n => {
      const row = grid.rows()[n - 1], wasSelected = row.dataset.selected === "1";
      row.op.click();
      const item = form.querySelector(".rx-menu-item");
      assert.equal(item.querySelector("span").textContent, wasSelected ? "この行の選択を解除" : "この行を選ぶ");
      item.click();
      assert.equal(row.getAttribute("aria-selected"), String(!wasSelected));
      assert.equal(document.activeElement, row.inputs.drug_name);
    };
    const selected = () => Array.from(grid.instructionInput.rxTargets(), row => grid.rows().indexOf(row) + 1);
    const counts = () => editor.querySelector(".rx-ix-counts").textContent;
    await exercise({h, form, grid, editor, field, fire, checks, pick, selected, counts, filter, click, toggleRow,
      set: (name, value) => choose(field(name), value)});
  } finally {form.remove(); h.restore();}
}

async function checkInstructionResume() {
  const record = rxPreviousRecord({period_confirmed_at: null});
  await withPicker(record, async ({h, form, grid, field, fire, filter, checks, pick, set, click}) => {
    h.answers["hc/pharmacy/prescriptions"] = {items: [record]};
    grid.openInstruction("packing", grid.rows()[0]);
    const guide = form.querySelector(".rx-entry-return"), back = button(guide, "編集に戻る");
    const interrupt = async () => {
      form.entryVisibility(true);
      await form.entryVisibility(false);
      h.flush();
      await settle();
    };
    const search = field("filter"), scope = field("scope");
    for (const input of [search, checks()[1], scope]) {
      input.focus();
      fire(input, "focusin");
      await interrupt();
      assert.ok(!guide.hidden && !back.hidden);
      const current = form.drugSearchScope(), posts = h.posts.length;
      if (input === search) filter("見本");
      else if (input === scope) {
        assert.ok(!fire(scope, "keydown", {key: "ArrowUp"}).defaultPrevented);
        scope.value = "rp";
        fire(scope, "input");
        set("scope", "rp");
      } else pick(2);
      h.flush();
      await settle();
      assert.ok(guide.hidden && current(), input.name);
      assert.equal(form.dataset.unsaved, undefined);
      assert.equal(h.posts.length, posts);
    }
    set("scope", "line");
    search.focus();
    fire(search, "focusin");
    h.answers["hc/patient"] = {patient: {...h.patient, version: h.patient.version + 1}};
    await interrupt();
    assert.ok(guide.hidden && document.activeElement === search);
    await interrupt();
    assert.ok(guide.hidden, "focus alone cannot restore the discarded position");
    filter("見本錠");
    document.activeElement = document.body;
    form.focusEntry();
    assert.equal(document.activeElement, search);
    search.setSelectionRange(1, 3);
    await interrupt();
    assert.ok(!guide.hidden && !back.hidden);
    search.setSelectionRange(0, 0);
    back.click();
    assert.equal(document.activeElement, search);
    assert.deepEqual([search.selectionStart, search.selectionEnd], [1, 3]);
    click("絞り込みを解除");
    set("status", "unknown");
    click("指示を反映");
    grid.instructionTarget(1).click();
    const editing = field("filter");
    editing.focus();
    fire(editing, "compositionstart");
    assert.equal(form.rxComposing, editing);
    for (const ctrlKey of [false, true]) {
      assert.ok(!fire(editing, "keydown", {key: "Enter", keyCode: 13, isComposing: false, ctrlKey}).defaultPrevented);
    }
    await settle();
    assert.ok(form.querySelector(".form-problems").hidden);
    click("指示を反映");
    click("この指示を外す");
    assert.equal(grid.instructions.length, 1);
    fire(editing, "compositionend");
    assert.ok(!form.rxComposing);
    click("この指示を外す");
    assert.equal(grid.instructions.length, 0);
  });
}

async function checkInstructionTargets() {
  await checkInstructionResume();
  await withPicker(rxPreviousRecord(), async ({h, form, grid, pick, selected, click, set, toggleRow}) => {
    const before = JSON.stringify(grid.collect()), requests = [h.reads.length, h.posts.length];
    const current = grid.displayScope();
    for (const marked of [true, false]) {
      toggleRow(1);
      h.flush();
      await settle();
      assert.equal(grid.rows()[0].dataset.selected === "1", marked);
      assert.ok(current());
      assert.equal(form.dataset.unsaved, undefined);
      assert.deepEqual([h.reads.length, h.posts.length], requests);
    }
    grid.openInstruction("packing");
    pick(3);
    pick(4);
    toggleRow(1);
    assert.deepEqual(selected(), [3, 4]);
    assert.equal(form.dataset.unsaved, undefined);
    assert.equal(JSON.stringify(grid.collect()), before);
    set("status", "unknown");
    click("指示を反映");
    assert.deepEqual(Array.from(grid.collectInstructions()[0].targets, t => t.number), [3, 4]);
    assert.equal(form.dataset.unsaved, "true");
    grid.instructionTarget(1).click();
    assert.deepEqual(selected(), [3, 4]);
    click("やめる");
    grid.openInstruction("packing", grid.rows()[1]);
    assert.deepEqual(selected(), [2]);
    click("やめる");
    grid.instructionPanel.querySelector(".rx-ix-add").click();
    assert.deepEqual(selected(), [1]);
  });
  const lines = Array.from({length: 60}, (_, i) => rxElectronicLine("合成カプセル " + (i % 2 ? "10mg" : "５ｍｇ"), {
    rp_no: Math.floor(i / 12) + 1, drug_code: String(690000001 + i), one_pack: i < 2 || i === 12 || i === 13 || null,
    usage: i < 12 ? "合成の定期用法" : "合成の臨時用法", timings: i < 12 ? ["morning"] : i < 24 ? ["evening"] : [],
  }));
  const prep_groups = [[1, 2], [13, 14]].map((positions, i) => ({
    group_no: i + 1, kind: "one_pack", label: "合成包", timings: lines[positions[0] - 1].timings, note: "", positions,
  }));
  await withPicker(rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups, mixes: []}),
    async ({h, form, grid, editor, field, fire, checks, pick, selected, counts, filter, click, set, toggleRow}) => {
      const before = JSON.stringify(grid.collect()), writes = h.posts.length, reads = h.reads.length;
      toggleRow(60);
      grid.openInstruction("packing");
      assert.deepEqual(selected(), [60]);
      pick(60, false);
      assert.deepEqual(selected(), []);
      const search = field("filter"), status = editor.querySelector(".rx-ix-counts");
      assert.equal(status.getAttribute("role"), "status");
      assert.match(counts(), /表示 60\/60薬.*選択 0薬/);
      fire(search, "compositionstart");
      filter("剤２");
      assert.match(counts(), /表示 60\/60薬/);
      assert.ok(!fire(search, "keydown", {key: "Enter", keyCode: 229}).defaultPrevented);
      fire(search, "compositionend");
      assert.ok(fire(search, "keydown", {key: "Enter"}).defaultPrevented);
      assert.match(counts(), /表示 12\/60薬/);
      fire(search, "keydown", {key: "Escape"});
      filter("かぷせる5mg");
      assert.match(counts(), /表示 30\/60薬/);
      assert.ok(!checks()[0].parentNode.hidden && checks()[1].parentNode.hidden);
      filter("0.5mg");
      assert.match(counts(), /表示 0\/60薬/);
      assert.ok(button(editor, "表示中の0薬を選ぶ").disabled);
      filter("定期用法");
      assert.match(counts(), /表示 12\/60薬/);
      filter("元剤１");
      assert.match(counts(), /表示 12\/60薬/);
      click("表示中の12薬を選ぶ");
      click("表示分を外す");
      for (const n of [1, 3, 5, 7, 9]) pick(n);
      const peers = editor.querySelector(".rx-ix-peers");
      assert.match(content(peers), /同じ包のほかの薬 1薬（対象外）[\s\S]*合成カプセル 10mg/);
      filter("夕");
      assert.match(counts(), /表示 12\/60薬.*選択 5薬（非表示 5薬）/);
      pick(13);
      pick(14);
      const seven = [1, 3, 5, 7, 9, 13, 14];
      assert.deepEqual(selected(), seven);
      click("表示分を外す");
      assert.deepEqual(selected(), seven.slice(0, 5));
      pick(13);
      pick(14);
      filter("該当なし");
      assert.match(counts(), /表示 0\/60薬.*選択 7薬（非表示 7薬）/);
      click("選択済みだけ");
      assert.equal(button(editor, "選択済みだけ").getAttribute("aria-pressed"), "true");
      assert.match(counts(), /表示 7\/60薬.*選択 7薬（非表示 0薬）/);
      pick(1, false);
      assert.ok(document.activeElement === checks()[2]);
      click("絞り込みを解除");
      pick(1);
      set("scope", "group");
      assert.deepEqual(selected(), []);
      assert.match(content(checks()[1].parentNode), /グループ2.*一包化.*合成包.*夕.*2薬[\s\S]*５ｍｇ[\s\S]*10mg/);
      filter("グループ２");
      click("表示中の1組を選ぶ");
      assert.match(counts(), /選択 1組.*反映範囲 2薬/);
      set("scope", "rp");
      assert.deepEqual(selected(), []);
      pick(3);
      assert.equal(selected().length, 12);
      set("scope", "group");
      assert.deepEqual(selected(), [13, 14]);
      set("scope", "line");
      assert.deepEqual(selected(), seven);
      assert.equal(grid.rows()[59].dataset.selected, "1");
      assert.equal(form.dataset.unsaved, undefined);
      assert.equal(JSON.stringify(grid.collect()), before);
      click("やめる");
      h.flush();
      await settle();
      assert.deepEqual([h.posts.length, h.reads.length, h.reviews.length], [writes, reads, 0]);
      assert.equal(form.dataset.unsaved, undefined);
      toggleRow(60);
      grid.openInstruction("packing");
      assert.deepEqual(selected(), []);
      for (const n of seven) pick(n);
      set("status", "unknown");
      filter("夕");
      click("指示を反映");
      assert.equal(grid.instructions.length, 0);
      assert.ok(document.activeElement === button(editor, "絞り込みを解除"));
      click("選択済みだけ");
      click("指示を反映");
      assert.deepEqual(Array.from(grid.collectInstructions()[0].targets, t => t.number), seven);
      grid.instructionTarget(1).click();
      pick(1, false);
      filter("夕");
      click("指示を反映");
      assert.deepEqual(Array.from(grid.collectInstructions()[0].targets, t => t.number), seven);
      click("絞り込みを解除");
      pick(1);
      let edited = 0;
      const apply = grid.prepEdited;
      grid.prepEdited = () => {edited++; apply();};
      click("指示を反映");
      assert.ok(editor.hidden);
      assert.equal(edited, 0, "restoring the original targets makes no prescription edit");
    });
}

async function checkInstructionDiluent() {
  const lines = Array.from({length: 21}, (_, i) => rxElectronicLine("合成注射液" + (i + 1), {
    form: "5", unit: "管", route: "intravenous", drug_code: String(610000001 + i),
    entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1},
  }));
  await withPicker(rxPreviousRecord({lines, rp_numbers: lines.map(() => 1), prep_groups: [], mixes: []}),
    ({grid, editor, field, pick, selected, filter, click, set}) => {
      grid.openInstruction("injection_mix", grid.rows()[0]);
      assert.deepEqual(selected(), [1]);
      set("status", "confirmed");
      const line = field("extra_line_no");
      const options = () => line.options.map(option => option.value);
      assert.deepEqual(options(), ["", "1"]);
      set("imix_prep_mode", "admixture");
      set("imix_bags", "1");
      click("表示中の21薬を選ぶ");
      assert.match(content(editor), /対象の薬を1～20行/);
      assert.equal(field("line_1_role"), null);
      pick(21, false);
      assert.ok(field("line_20_role"));
      assert.equal(options().length, 21);
      set("line_1_role", "active");
      set("line_1_withdraw_volume_amount", "1");
      set("line_1_withdraw_volume_meaning", "preparation");
      set("extra_line_no", "2");
      filter("注射液１");
      assert.equal(line.value, "2");
      click("絞り込みを解除");
      click("表示分を外す");
      assert.deepEqual(options(), [""]);
      assert.equal(line.value, "");
      assert.match(content(editor), /希釈液に指定した2行目が対象外/);
      pick(1);
      click("指示を反映");
      assert.ok(document.activeElement === line);
      assert.equal(grid.instructions.length, 0);
      pick(2);
      assert.equal(line.value, "2");
      pick(2, false);
      pick(3);
      assert.equal(line.value, "");
      assert.deepEqual(options(), ["", "1", "3"]);
      set("extra_line_no", "3");
      set("extra_name", "合成注射液3");
      set("extra_mode", "added");
      set("extra_volume_amount", "2");
      set("extra_volume_meaning", "preparation");
      assert.equal(field("line_1_withdraw_volume_amount").value, "1");
      click("指示を反映");
      assert.match(content(editor), /混注は2薬以上/);
      set("imix_prep_mode", "single_fill");
      click("指示を反映");
      assert.ok(editor.hidden, content(editor).slice(-200));
      const [saved] = grid.collectInstructions();
      assert.equal(saved.value.diluent.line_no, 3);
      assert.deepEqual(Array.from(saved.value.components, c => c.line_no), [1]);
      grid.instructionTarget(1).click();
      assert.equal(field("extra_line_no").value, "3");
      assert.deepEqual(options().sort(), ["", "1", "3"]);
    });
}

async function checkInstructionStaleTargets() {
  const lines = ["A", "B", "C"].map((letter, i) => rxElectronicLine("合成錠" + letter, {
    drug_code: String(690000001 + i), one_pack: true, timings: ["morning"], rp_no: i === 2 ? 2 : 1,
  }));
  const prep_groups = [
    {group_no: 1, kind: "crush", positions: [1], timings: [], label: "", note: ""},
    {group_no: 2, kind: "one_pack", positions: [1, 2, 3], timings: ["morning"], label: "合成包", note: ""},
  ];
  const record = rxPreviousRecord({lines, rp_numbers: [1, 1, 2], prep_groups, mixes: []});
  await withPicker(record, ({grid, click, set, selected, filter, editor, checks, pick}) => {
    const [a, b] = grid.rows(), group = grid.prep.groups[1], keys = [...group.keys];
    const peers = () => editor.querySelector(".rx-ix-peers");
    grid.removeRow(a);
    const [saved] = grid.collect().prep_groups;
    assert.equal(saved.group_no, 1);
    assert.deepEqual(Array.from(saved.positions), [1, 2]);
    grid.openInstruction("packing", b);
    filter("合成錠B");
    assert.deepEqual(selected(), [1]);
    assert.ok(!peers().hidden);
    assert.match(content(peers()), /同じ包のほかの薬 1薬（対象外）[\s\S]*合成錠C/);
    assert.doesNotMatch(content(peers()), /合成錠A/);
    set("scope", "group");
    assert.ok(checks()[0].disabled);
    assert.match(content(checks()[1].parentNode), /グループ2.*2薬[\s\S]*合成錠B[\s\S]*合成錠C/);
    pick(2);
    assert.deepEqual(selected(), [1, 2]);
    click("やめる");
    assert.deepEqual([...group.keys], keys);
    grid.undo();
    assert.equal(grid.rows()[0], a);
    grid.openInstruction("packing", b);
    assert.match(content(peers()), /同じ包のほかの薬 2薬（対象外）[\s\S]*合成錠A[\s\S]*合成錠C/);
    click("やめる");
    grid.removeRow(a);
    grid.openInstruction("packing", b);
    filter("合成錠B");
    set("status", "unknown");
    click("指示を反映");
    assert.deepEqual(Array.from(grid.collectInstructions()[0].targets, t => [t.scope, t.number]), [["line", 1]]);
    assert.deepEqual(Array.from(grid.collect().prep_groups[0].positions), [1, 2]);
    grid.openInstruction("processing");
    set("scope", "group");
    pick(2);
    set("status", "unknown");
    click("指示を反映");
    assert.equal(grid.instructions[1]._preps[0], group);
    assert.deepEqual(Array.from(grid.collectInstructions()[1].targets, t => [t.scope, t.number]), [["group", 1]]);
  });
  await withPicker(record, ({grid, click, set, editor, checks, pick}) => {
    // A second, unresolved pack must not make the known pack look exhaustive.
    const [a, b] = grid.rows();
    grid.prep.groups.push({group_no: 3, kind: "one_pack", keys: [a.dataset.key, b.dataset.key], timings: ["invalid"]});
    grid.openInstruction("packing", b);
    assert.ok(editor.querySelector(".rx-ix-peers").hidden);
    assert.match(content(editor.querySelector(".rx-ix-targets")), /構成を確認/);
    set("status", "unknown");
    click("指示を反映");
    assert.match(document.activeElement.textContent, /構成を確認/);
    assert.ok(!document.activeElement.hidden);
    assert.equal(grid.instructions.length, 0);
    set("scope", "group");
    assert.ok(checks()[2].disabled);
    set("scope", "line");
    pick(2, false);
    pick(3);
    click("指示を反映");
    assert.deepEqual(Array.from(grid.collectInstructions()[0].targets, t => t.number), [3]);
  });
  await withPicker(rxPreviousRecord(), ({grid, click, set, selected, editor, checks}) => {
    const open = () => {grid.openInstruction("packing", grid.rows()[0]); set("status", "unknown");};
    const reject = () => {
      click("指示を反映");
      assert.match(content(editor), /対象の薬・分量・服用時点/);
      assert.equal(grid.instructions.length, 0);
      click("やめる");
    };
    open();
    grid.removeRow(grid.rows()[0]);
    set("scope", "rp");
    set("scope", "line");
    assert.deepEqual(selected(), []);
    assert.ok(editor.querySelector(".rx-ix-targets").disabled);
    reject();
    grid.undo();
    open();
    set("scope", "group");
    checks()[0].checked = true;
    const group = grid.prep.groups[0], keys = group.keys;
    group.keys = keys.slice(1);
    assert.deepEqual(selected(), []);
    reject();
    group.keys = keys;
    open();
    const source = grid.viewSource();
    source.voided_at = 1;
    reject();
    source.voided_at = null;
    open();
    set("scope", "group");
    checks()[0].checked = true;
    group.group_no++;
    reject();
    group.group_no--;
    open();
    set("scope", "mix");
    checks()[0].checked = true;
    grid.rows()[2].line.mix_no = null;
    assert.deepEqual(selected(), []);
    reject();
  });
}

module.exports = {checkInstructionTargets, checkInstructionDiluent, checkInstructionStaleTargets};
