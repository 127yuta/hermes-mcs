"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("../runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const quantity = (amount, unit = "g", basis = "product", meaning = "total") => ({amount, unit, basis, meaning});
const instruction = (kind, number, value) => ({kind, status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "mix", number}], value});
const mixture = (root, n) => root.querySelectorAll(".rx-pack-set").find(set =>
  set.querySelector("h4").firstChild.textContent === "混合" + n);

function mixedRecord() {
  const lines = [1, 1, 2, 2, 3, 3].map((rp_no, i) => rxElectronicLine(
    rp_no === 3 ? ["合成散A", "合成散B"][i % 2] : ["合成軟膏A", "合成軟膏B"][i % 2], {
      form: rp_no === 3 ? "1" : "3", rp_no, mix_no: rp_no, mixing: true, unit: "g", supplements: [],
      amount: rp_no === 3 ? ["0.3", "0.6"][i % 2] : ["10", "20"][i % 2],
      days: rp_no === 3 ? 3 : null, drug_code: String(690000001 + (rp_no === 3 ? i : i % 2)),
    }));
  lines.push(rxElectronicLine("合成定期錠", {rp_no: 4, one_pack: true}));
  const topical = (n, side, each, count, kind) => instruction("topical_mix", n, {
    method: "compound", finish_mode: "total_amount", site: {location: "前腕", laterality: side, frequency: "1日2回"},
    components: [{line_no: 2 * n, strength: "0.1%", quantity: quantity("20"),
      tube_size: quantity("10", "g", "product", "container"), tube_count: 2},
    {line_no: 2 * n - 1, strength: "0.3%", quantity: quantity("10")}],
    finish_quantity: quantity("30"), containers: {kind, count, per_container: quantity(each, "g", "product", "container"),
      dispensing_changed: n === 2},
  });
  const powder = instruction("powder_liquid_mix", 3, {
    dosage_form: "powder", method: "compound", components: [
      {line_no: 5, strength: "10%", product_quantity: quantity("0.9"), ingredient_quantity: quantity("90", "mg", "ingredient")},
      {line_no: 6, strength: "10%", product_quantity: quantity("1.8"), ingredient_quantity: quantity("180", "mg", "ingredient")}],
    excipient: {name: "合成賦形剤", mode: "added", quantity: quantity("0.3")}, finish_quantity: quantity("3.0"),
    packets: {count: 6, per_packet: quantity("0.5", "g", "product", "preparation"), packets_per_dose: 2, uneven: false},
  });
  return rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), period_confirmed_at: null,
    mixes: [1, 2, 3].map(n => ({mix_no: n, rp_no: n, ratio_text: n === 1 ? "１：２" : "", note: "合成同名"})),
    prep_groups: [{group_no: 1, kind: "one_pack", label: "定期分", positions: [7]}],
    instructions: [topical(1, "left", "10", 3, "jar"), topical(2, "right", "15", 2, "tube"), powder]});
}

function checkMixtureAmounts() {
  const h = rxWorkspaceHarness();
  try {
    const rx = mixedRecord(), before = structuredClone(rx), jumps = [];
    const table = h.run("rxDoseTable")(() => rx, ref => jumps.push(ref));
    table.open = true;
    table.ontoggle();
    button(table, "調剤別").click();
    const left = mixture(table, 1), right = mixture(table, 2), powder = mixture(table, 3);
    assert.match(content(left), /元の剤1.*前腕（左）.*原本の比率 １：２.*全量指定.*仕上がり 全量 製剤量 30g.*容器数 3.*軟膏容器.*10g/s);
    assert.doesNotMatch(content(left), /前腕（右）|15g|3行目|4行目/);
    assert.match(content(right), /元の剤2.*前腕（右）.*容器数 2.*チューブ.*容器ごとの量 1容器 製剤量 15g.*容器変更あり/s);
    assert.doesNotMatch(content(right), /前腕（左）|１：２|1行目|2行目/);
    const [first, second] = right.querySelectorAll(".rx-pack-member");
    assert.match(content(first), /3行目.*規格・濃度 0.3%.*配合量 全量 製剤量 10g/s);
    assert.match(content(second), /4行目.*規格・濃度 0.1%.*20g.*市販チューブ 1容器 製剤量 10g.*チューブ数 2本/s);
    assert.doesNotMatch(content(first) + content(second), /仕上がり|容器ごとの量/);
    const action = second.querySelector(".rx-mix-component");
    assert.match(action.getAttribute("aria-label"), /混合2.*4行目.*合成軟膏B/);
    action.click();
    assert.equal(jumps[0].component.line, rx.lines[3]);
    assert.equal(jumps[0].field, "quantity_amount");
    right.querySelector(".rx-mix-finish").querySelector("button").click();
    assert.deepEqual(jumps.map(ref => ref.number), [2, 2]);
    assert.equal(powder.querySelectorAll(".rx-pack-member").length, 2);
    assert.match(content(powder), /製剤量 0.9g.*原薬量 90mg.*製剤量 1.8g.*原薬量 180mg/s);
    const finish = content(powder.querySelector(".rx-mix-finish"));
    assert.match(finish, /仕上がり 全量 製剤量 3.0g.*合成賦形剤 指定量を加える 全量 製剤量 0.3g/s);
    assert.match(finish, /1包の量 1調製 製剤量 0.5g.*1回2包.*不均等な分包なし.*分包数 6包/s);
    assert.doesNotMatch(content(powder), /2\.7g|5\.7g|3回|90mg.*90mg/s);
    assert.deepEqual(rx, before);
    rx.version++;
    action.click();
    assert.equal(jumps.length, 2, "old edition cannot open a new instruction");
    rx.version--;
    h.model.patient = 2;
    action.click();
    assert.equal(jumps.length, 2, "switching patients invalidates ingredient actions");
    assert.equal(h.posts.length, 0);
  } finally {h.restore();}
}

function checkMixtureBindings() {
  const h = rxWorkspaceHarness();
  try {
    const draw = h.run("rxDrawDoseView"), root = document.createElement("div"), rx = mixedRecord();
    const show = () => {draw(root, rx, "prep"); return mixture(root, 1);};
    const split = instruction("mixing", 1, {method: "compound", mix_scope: "explicit_split", ratio_text: "合成原文 1／2：1",
      components: [{line_no: 2, ratio: "1", ratio_basis: "mass", order: 1, role: "base"},
        {line_no: 1, ratio: "1/2", ratio_basis: "mass", order: 2, role: "active"}]});
    split.targets = [2, 1].map(number => ({scope: "line", number}));
    split.timings = ["morning"];
    split.starts_on = "2026-12-20";
    const [left, right, powder] = rx.instructions;
    rx.instructions = [split, left, right, powder];
    const group = show();
    assert.equal(group.querySelector("button"), null);
    assert.match(content(group), /追加指示1.*朝.*適用開始 2026-12-20.*混合する薬を指定.*合成原文 1／2：1/s);
    assert.match(content(group), /主薬 配合順 2 比率（質量） 1\/2.*基剤 配合順 1 比率（質量） 1/s);
    assert.equal(content(group).match(/仕上がり/g).length, 1);
    assert.equal(group.querySelectorAll(".rx-mix-finish").length, 1);
    split.value.components[0].ratio = "3";
    assert.match(content(show()), /指示の比率 合成原文 1／2：1.*原本の比率 １：２.*基剤 配合順 1 比率（質量） 3/s);
    rx.instructions = [right, powder];
    assert.match(content(show()), /原本の比率 １：２/);
    assert.doesNotMatch(content(show()), /仕上がり|未入力|原料/);
    for (const change of [{stale: "course"}, {stale: "target"}, {_needsReconfirm: true}, {status: "unknown"},
      {targets: [{scope: "line", number: 1}]}, {targets: [{scope: "mix", number: 1}, {scope: "mix", number: 2}]}]) {
      rx.instructions = [{...left, ...change}];
      assert.doesNotMatch(content(show()), /仕上がり|前腕|原料/);
    }
    rx.instructions = [left, right];
    left.value.components.pop();
    assert.match(content(show()), /1行目.*原料の量は未入力.*構成薬と処方行の対応/s);
    assert.doesNotMatch(content(show()), /仕上がり|容器数|前腕/);
    rx.instructions = [{...left, targets: [{scope: "rp", number: 1}]}];
    assert.doesNotMatch(content(show()), /前腕|配合量|未入力|仕上がり/, "the RP may include a standalone drug");
    rx.instructions = [left, right];
    left.value.components.push(left.value.components[0]);
    assert.doesNotMatch(content(show()), /0\.1%|配合量|仕上がり/);
    rx.lines[2].mix_no = null;
    rx.lines[2].mixing = null;
    show();
    assert.doesNotMatch(content(mixture(root, 2)), /部位|容器|配合量/);
    assert.match(content(root), /対象の薬を特定できません/);
    rx.unreadable_targets = true;
    assert.equal(show(), undefined);
    assert.doesNotMatch(content(root), /１：２|合成同名|容器ごとの量/);
  } finally {h.restore();}
}

function checkSingleSide() {
  const h = rxWorkspaceHarness();
  try {
    const rx = mixedRecord(), [left, right] = rx.instructions;
    rx.lines = rx.lines.slice(0, 3);
    rx.rp_numbers = [1, 1, 2];
    rx.mixes = [rx.mixes[0]];
    rx.prep_groups = [];
    rx.lines[2].mix_no = rx.lines[2].mixing = null;
    right.targets = [{scope: "line", number: 3}];
    right.value = {site: right.value.site, components: [right.value.components[1]]};
    rx.instructions = [left, right];
    const root = document.createElement("div"), jumps = [];
    h.run("rxDrawDoseView")(root, rx, "prep", ref => jumps.push(ref));
    const [pair, single] = root.querySelectorAll(".rx-pack-set");
    assert.match(content(pair), /前腕（左）/);
    assert.doesNotMatch(content(pair), /前腕（右）|3行目/);
    assert.match(content(single), /3行目.*合成軟膏A/s);
    assert.doesNotMatch(content(single), /前腕（左）|混合1|仕上がり/);
    single.querySelector(".rx-view-drug").click();
    assert.equal(jumps[0].row.line, rx.lines[2]);
    assert.match(content(root.querySelector(".rx-view-rules")), /前腕（右）/);
  } finally {h.restore();}
}

function checkMixtureUnits() {
  const h = rxWorkspaceHarness();
  try {
    const rx = mixedRecord(), root = document.createElement("div"), [left,, powder] = rx.instructions;
    left.targets = [{scope: "rp", number: 1}];
    left.value.finish_mode = "q_s_to_total";
    left.value.base = {name: "合成基剤", mode: "q_s_to_total"};
    delete left.value.containers.per_container;
    const value = powder.value;
    value.dosage_form = "dry_syrup";
    value.components = [{line_no: 6, ingredient_quantity: quantity("1/3", "mg", "potency"), reconstitution: "after", separate_pack: true},
      {line_no: 5, product_quantity: quantity("0.9"), reconstitution: "before", separate_pack: false}];
    value.finish_quantity = quantity("30", "mL");
    value.excipient = {name: "合成賦形", mode: "q_s_to_total", quantity: quantity("30", "mL")};
    value.packets = {count: 9, measure_unit: "mL", uneven: true};
    rx.mixes[2].note = "未同定の旧包、手元の仕上がり 7.5mL";
    const draw = h.run("rxDrawDoseView");
    draw(root, rx, "prep");
    assert.match(content(mixture(root, 1)), /全量まで加える.*基剤 合成基剤 指定の全量にする.*容器ごとの量は未入力/s);
    const group = content(mixture(root, 3));
    assert.match(group, /ドライシロップ.*0.9g.*溶解前 別包なし.*力価 1\/3mg.*溶解後 別包あり/s);
    assert.match(group, /仕上がり 全量 製剤量 30mL.*指定の全量にする.*計量単位 mL.*不均等な分包あり.*1包の量は未入力/s);
    assert.match(group, /未同定の旧包、手元の仕上がり 7.5mL/);
    assert.doesNotMatch(group, /30g|3\.3|9回|0\.1g|1回\d+包|残り\d+日/);
    assert.doesNotMatch(content(mixture(root, 3).querySelector(".rx-mix-finish")), /7\.5/);
    left.value = {components: [{line_no: 1, ratio: "1"}, {line_no: 2, ratio: "1"}]};
    for (const [mode, label] of [["each_amount", "各製剤の量"], ["equal_ratio", "等量"], ["as_needed", "適量"]]) {
      left.value.finish_mode = mode;
      draw(root, rx, "prep");
      assert.equal(content(mixture(root, 1).querySelector(".rx-mix-finish")).trim().endsWith(label), true);
      assert.doesNotMatch(content(mixture(root, 1)), /30g|容器ごとの量|原料の量は未入力/);
    }
  } finally {h.restore();}
}

async function checkMixtureChanges() {
  const h = rxWorkspaceHarness(), rx = mixedRecord();
  // Use the normalized value saved by the server for the editor round trip.
  rx.instructions[2].value.finish_quantity.amount = "3";
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, rows = grid.rows(), body = form.querySelector(".rx-view-body");
    const choose = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    const read = () => JSON.stringify([grid.collect(), grid.collectInstructions()]);
    const before = read();
    choose("prep");
    const old = mixture(body, 3).querySelector(".rx-mix-component");
    assert.equal(old.rxSource, rows[4]);
    assert.equal(old.rxInstructionNumber, 3);
    choose("order");
    old.click();
    assert.equal(grid.instructionInput, null);
    assert.equal(read(), before);
    const check = reason => {
      choose("prep");
      assert.match(content(body), reason);
      assert.match(content(body), /解除の確認.*元の比率 １：２/s);
      assert.equal(mixture(body, 1), undefined);
      assert.match(content(mixture(body, 2)), /前腕（右）/);
      assert.match(content(mixture(body, 3)), /合成賦形剤/);
      assert.match(content(body), /一包化1.*定期分.*合成定期錠/s);
      assert.doesNotMatch(content(body), /前腕（左）/);
      choose("order");
    };
    grid.split(rows[1]);
    check(/別の剤に分かれました/);
    button(form, "行の操作を戻す").click();
    assert.equal(read(), before);
    grid.removeRow(rows[0]);
    check(/対象の薬剤が変わりました/);
    grid.undo();
    assert.equal(read(), before);
    for (const [input, changed, reason] of [[rows[0].inputs.drug_name, "合成軟膏A 1%", /薬剤名かコード/],
      [rows[0].inputs.amount, "12", /分量か単位/]]) {
      const saved = input.value;
      input.value = changed;
      check(reason);
      input.value = saved;
    }
    const powderName = rows[4].inputs.drug_name;
    powderName.value = "合成散A 20%";
    choose("prep");
    assert.match(content(body), /混合3.*解除の確認.*薬剤名かコード/s);
    assert.equal(mixture(body, 3), undefined);
    assert.doesNotMatch(content(body), /合成賦形剤|原薬量 90mg/);
    assert.match(content(mixture(body, 1)), /前腕（左）/);
    assert.match(content(mixture(body, 2)), /前腕（右）/);
    choose("order");
    powderName.value = rx.lines[4].drug_name;
    choose("prep");
    assert.match(content(mixture(body, 1)), /前腕（左）/);
    assert.equal(read(), before);
    mixture(body, 3).querySelector(".rx-mix-component").click();
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    assert.equal(editor.hidden, false);
    assert.match(content(editor.querySelector("legend")), /追加指示3を編集/);
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    assert.equal(field("line_5_product_quantity_amount").value, "0.9");
    assert.equal(document.activeElement.name, "ix_line_5_product_quantity_amount");
    field("extra_name").value = "合成賦形剤・訂正";
    button(editor, "指示を反映").click();
    assert.ok(editor.hidden, content(editor).slice(-180));
    assert.equal(body.hidden, false);
    assert.equal(document.activeElement, mixture(body, 3).querySelector(".rx-mix-component"));
    assert.match(content(mixture(body, 3)), /0.9g.*1.8g.*合成賦形剤・訂正/s);
    assert.equal(grid.collectInstructions()[2].value.components[1].ingredient_quantity.unit, "mg");
    assert.equal(rx.instructions[2].value.excipient.name, "合成賦形剤");
    mixture(body, 3).querySelector(".rx-mix-component").click();
    field("line_5_ingredient_quantity_amount").value = "80";
    button(editor, "やめる").click();
    assert.equal(document.activeElement, mixture(body, 3).querySelector(".rx-mix-component"));
    assert.match(content(mixture(body, 3)), /90mg.*180mg.*合成賦形剤・訂正/s);
    mixture(body, 3).querySelector(".rx-mix-component").click();
    field("line_5_ingredient_quantity_amount").value = "80";
    button(editor, "指示を反映").click();
    assert.ok(editor.hidden);
    assert.equal(document.activeElement, mixture(body, 3).querySelector(".rx-mix-component"));
    assert.match(content(mixture(body, 3)), /0.9g.*80mg.*1.8g.*180mg.*合成賦形剤・訂正/s);
    assert.match(content(mixture(body, 2)), /前腕（右）/);
    assert.equal(rx.instructions[2].value.components[0].ingredient_quantity.amount, "90");
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkMixtureFocus() {
  const h = rxWorkspaceHarness(), rx = mixedRecord();
  const [rightB, rightA] = rx.instructions[1].value.components;
  delete rightB.quantity;
  delete rightA.quantity;
  Object.assign(rightA, {ratio: "1/2", ratio_basis: "mass"});
  delete rx.instructions[2].value.components[1].product_quantity;
  rx.instructions.push(instruction("mixing", 2, {method: "compound",
    components: [3, 4].map(line_no => ({line_no, ratio: "1", ratio_basis: "equal"}))}));
  const form = h.run("rxForm")(1, rx, () => assert.fail("edit only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, body = form.querySelector(".rx-view-body");
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const rows = grid.rows();
    grid.insertRow(grid.rpOf(rows[0]), null, rows[0]);
    const before = JSON.stringify(grid.collectInstructions());
    const prep = () => form.querySelector('[data-rx-view="prep"]').click();
    const action = (line, number) => body.querySelectorAll(".rx-mix-component").find(b =>
      b.rxSource === rows[line - 1] && b.rxInstructionNumber === number);
    prep();
    for (const [line, number, field, value] of [[3, 2, "ratio", "1/2"], [4, 2, "tube_size_amount", "10"],
      [4, 4, "ratio", "1"], [6, 3, "ingredient_quantity_amount", "180"], [2, 1, "quantity_amount", "20"]]) {
      const link = action(line, number);
      assert.match(link.getAttribute("aria-label"), new RegExp((line + 1) + "行目"));
      link.click();
      assert.equal(document.activeElement.name, "ix_line_" + line + "_" + field);
      assert.equal(document.activeElement.value, value);
      button(editor, "やめる").click();
      assert.equal(document.activeElement, action(line, number));
    }
    assert.equal(JSON.stringify(grid.collectInstructions()), before);
    action(4, 4).click();
    const ratio = h.type(form, "0");
    button(editor, "指示を反映").click();
    assert.equal(editor.hidden, false);
    assert.equal(document.activeElement, ratio);
    prep();
    action(2, 1).click();
    assert.equal(document.activeElement, grid.instructionInput, "resume the pending editor");
    assert.equal(ratio.value, "0");
    assert.match(content(editor.querySelector("legend")), /追加指示4/);
    h.type(form, "2", ratio);
    button(editor, "指示を反映").click();
    assert.equal(document.activeElement, action(4, 4));
    assert.equal(grid.collectInstructions()[3].value.components[1].ratio, "2");
    assert.equal(grid.collectInstructions()[1].value.components[0].tube_size.amount, "10");
    action(4, 2).click();
    button(editor, "この指示を外す").click();
    assert.equal(document.activeElement.rxSource, rows[3]);
    assert.equal(document.activeElement.rxInstructionNumber, undefined, "never focus a reused ordinal");
    const stale = action(4, 3);
    grid.invalidateDisplay();
    stale.click();
    assert.equal(grid.instructionInput, null);
    prep();
    action(4, 3).click();
    h.model.meta.write_level = "clinical_draft";
    button(editor, "この指示を外す").click();
    assert.equal(grid.instructions.length, 3);
    assert.equal(editor.hidden, false);
    button(editor, "やめる").click();
    assert.equal(body.hidden, true, "do not restore across permission changes");
    h.model.meta.write_level = "clinical_confirm";
    prep();
    action(4, 3).click();
    h.model.patient = 2;
    button(editor, "やめる").click();
    assert.equal(body.hidden, true, "do not restore across patient changes");
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkMixtureReview() {
  for (const changeActor of [false, true]) {
    const h = rxWorkspaceHarness({pharmacist: true}), rx = mixedRecord();
    rx.instructions[2].value.finish_quantity.amount = "3";
    const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
    document.body.append(form);
    try {
      await settle();
      const {grid} = form, source = grid.rows()[3];
      grid.insertRow(grid.rps()[0], null, grid.rows()[0]);
      h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
      h.review(({controls}) => {
        const table = controls.find(node => node.className === "rx-dose-table");
        table.open = true;
        table.ontoggle();
        button(table, "調剤別").click();
        const action = mixture(table, 2).querySelectorAll(".rx-mix-component")[1];
        assert.match(action.getAttribute("aria-label"), /4行目/);
        action.click();
        if (changeActor) h.model.actor = 2;
        return null;
      });
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.reviews.length, 1);
      if (changeActor) assert.equal(grid.instructionInput, null);
      else {
        assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
        h.type(form, "19");
        button(grid.instructionPanel, "指示を反映").click();
        assert.equal(document.activeElement.rxSource, source);
        assert.equal(document.activeElement.rxInstructionNumber, 2);
        assert.match(document.activeElement.getAttribute("aria-label"), /5行目/);
        assert.match(content(mixture(form.querySelector(".rx-view-body"), 2)), /19g/);
        assert.equal(grid.collectInstructions()[0].value.components[0].quantity.amount, "20");
      }
      assert.equal(h.updated().length + h.created().length, 0);
    } finally {form.remove(); h.restore();}
  }
}

async function checkMixtureUndo() {
  const h = rxWorkspaceHarness(), rx = mixedRecord();
  rx.lines.splice(6, 0, rxElectronicLine("合成散C", {rp_no: 3, mixing: true, mix_no: 3, days: 3, unit: "g"}));
  rx.rp_numbers = rx.lines.map(line => line.rp_no);
  rx.prep_groups[0].positions = [8];
  rx.mixes[2].ratio_text = "1：2：3";
  rx.instructions[2] = instruction("mixing", 3, {method: "compound",
    components: [5, 6, 7].map(line_no => ({line_no, ratio: String(line_no - 4)}))});
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, rows = grid.rows(), body = form.querySelector(".rx-view-body");
    const choose = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    const before = JSON.stringify([grid.collect(), grid.collectInstructions()]);
    const changed = reason => {
      choose("prep");
      assert.match(content(body), reason);
      assert.match(content(body), /混合3.*解除の確認.*元の比率 1：2：3/s);
      assert.equal(mixture(body, 3), undefined);
      assert.doesNotMatch(content(body), /比率（基準の記載なし）/);
      assert.match(content(mixture(body, 1)), /前腕（左）/);
      assert.match(content(mixture(body, 2)), /前腕（右）/);
      assert.match(content(body), /定期分.*合成定期錠/s);
      choose("order");
    };
    grid.moveRow(rows[5], null);
    changed(/別の剤に分かれました/);
    button(form, "行の操作を戻す").click();
    grid.removeRow(rows[6]);
    changed(/対象の薬剤が変わりました/);
    grid.undo();
    const days = grid.rps()[2].inputs.days;
    days.value = "5";
    changed(/服用時点・期間/);
    days.value = "3";
    choose("prep");
    assert.match(content(mixture(body, 3)), /3薬.*合成散A.*合成散B.*合成散C.*比率（基準の記載なし） 3/s);
    assert.equal(JSON.stringify([grid.collect(), grid.collectInstructions()]), before);
  } finally {form.remove(); h.restore();}
}

module.exports = [
  whenPharmacy(collected("混合別に左右と容器、原薬量と仕上がりを分け、元の薬と指示を開く", checkMixtureAmounts)),
  whenPharmacy(collected("混合と全行が一致した指示だけを表示し、失効した配合を引き継がない", checkMixtureBindings)),
  whenPharmacy(collected("左の混合と右の単剤で同じ薬を使っても元の行を取り違えない", checkSingleSide)),
  whenPharmacy(collected("全量指定、溶解の前後、不均等な分包から量を補わない", checkMixtureUnits)),
  whenPharmacy(collected("混合の分離と取消、規格や量の変更、賦形剤の訂正をほかの組に広げない", checkMixtureChanges)),
  whenPharmacy(collected("空行を除いた原料ごとの欄を開き、反映と取消で同じ薬と指示へ戻る", checkMixtureFocus)),
  whenPharmacy(collected("登録前の表から元の原料を直し、操作者が変わったら開かない", checkMixtureReview)),
  whenPharmacy(collected("3薬のうち1薬を移動・削除した後に戻し、日数変更で旧比率を現行扱いしない", checkMixtureUndo)),
];
