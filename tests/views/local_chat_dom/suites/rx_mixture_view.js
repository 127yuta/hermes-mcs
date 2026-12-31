"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("../runtime");
const {rxChecked, rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const quantity = (amount, unit = "g", basis = "product", meaning = "total") => ({amount, unit, basis, meaning});
const instruction = (kind, number, value) => ({kind, status: "confirmed", origin: {kind: "manual"},
  targets: [{scope: "mix", number}], value});
const mixture = (root, n) => root.querySelectorAll(".rx-pack-set").find(set =>
  set.querySelector("h4").firstChild.textContent === "混合" + n);
const reviewTable = controls => {
  const table = controls.find(node => node.className === "rx-dose-table");
  table.open = true;
  table.ontoggle();
  button(table, "調剤別").click();
  return table;
};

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
    assert.equal(old.rxViewRef.component.source, rows[4]);
    assert.equal(old.rxViewRef.number, 3);
    choose("order");
    old.click();
    assert.equal(grid.instructionInput, null);
    assert.equal(read(), before);
    const check = reason => {
      choose("prep");
      assert.match(content(body), reason);
      assert.match(content(body), /解除の確認.*元の比率 １：２/s);
      assert.match(content(body), /元の混合1　解除の確認/);
      assert.match(content(mixture(body, 1)), /前腕（右）/);
      assert.match(content(mixture(body, 2)), /合成賦形剤/);
      assert.equal(mixture(body, 3), undefined);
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
      b.rxViewRef.component.source === rows[line - 1] && b.rxViewRef.number === number);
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
    assert.match(content(form), /編集中の指示を反映するか、「やめる」を選んでから/, "keep the pending editor");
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
    assert.equal(document.activeElement.rxViewRef?.number, undefined, "never focus a reused ordinal");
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

async function checkMixtureReview(change) {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = mixedRecord();
  rx.instructions[2].value.finish_quantity.amount = "3";
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, source = grid.rows()[3];
    grid.insertRow(grid.rps()[0], null, grid.rows()[0]);
    h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
    let clicked = false;
    h.review(({controls}) => {
      if (change === "levelBefore") h.model.meta.write_level = "clinical_draft";
      const table = reviewTable(controls);
      const action = mixture(table, 2).querySelectorAll(".rx-mix-component")[1];
      assert.match(action.getAttribute("aria-label"), /4行目/);
      if (change === "version") rx.version++;
      action.click();
      clicked = true;
      if (change === "actor") h.model.actor = 2;
      if (change === "levelAfter") h.model.meta.write_level = "clinical_draft";
      return null;
    });
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.reviews.length, 1);
    assert.ok(clicked, "the component action was reached before checking expiry");
    if (change) assert.ok(grid.instructionInput === null, change);
    else {
      assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
      h.type(form, "19");
      button(grid.instructionPanel, "指示を反映").click();
      assert.equal(document.activeElement.rxViewRef.component.source, source);
      assert.equal(document.activeElement.rxViewRef.number, 2);
      assert.match(document.activeElement.getAttribute("aria-label"), /5行目/);
      assert.match(content(mixture(form.querySelector(".rx-view-body"), 2)), /19g/);
      assert.equal(grid.collectInstructions()[0].value.components[0].quantity.amount, "20");
    }
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkMixtureNumbers() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = mixedRecord();
  rx.instructions[2].value.finish_quantity.amount = "3";
  rx.instructions.shift(); // No stale instruction to remove before reviewing the first mixture's release.
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, rows = grid.rows(), body = form.querySelector(".rx-view-body");
    grid.removeRow(rows[0]);
    const right = grid.prep.mixes[1], draft = JSON.stringify(grid.collect());
    assert.equal(right.mix_no, 2);
    assert.match(content(rows[2].parts.prep), /混合1/);
    assert.equal(grid.prepTarget("mixes", 1).prepItem, right);
    const check = table => {
      assert.ok(mixture(table, 1), "the first retained mixture uses display number 1");
      const action = mixture(table, 1).querySelectorAll(".rx-mix-component")[1];
      assert.match(action.getAttribute("aria-label"), /混合1　3行目　合成軟膏B/);
      assert.match(content(mixture(table, 2)), /合成散A/);
      const rules = table.querySelectorAll(".rx-view-rule");
      assert.match(content(rules[0]), /混合1.*前腕（右）/s);
      assert.match(content(rules[1]), /混合2.*合成賦形剤/s);
      return action;
    };
    form.querySelector('[data-rx-view="prep"]').click();
    assert.equal(check(body).rxViewRef.component.source, rows[3]);
    mixture(body, 1).querySelector("h4").firstChild.click();
    assert.equal(grid.prepPanel.querySelector("legend").textContent, "混合1を編集");
    button(grid.prepPanel, "やめる").click();
    form.querySelector('[data-rx-view="dose"]').click();
    assert.doesNotMatch(content(body), /混合3/);
    h.review(({controls}) => {check(reviewTable(controls)).click(); return null;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(h.reviews.length, 1);
    assert.equal(document.activeElement.name, "ix_line_3_quantity_amount");
    button(grid.instructionPanel, "やめる").click();
    assert.equal(document.activeElement, check(body));
    assert.equal(right.mix_no, 2);
    assert.equal(JSON.stringify(grid.collect()), draft);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkMixtureSpareRows() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = mixedRecord();
  rx.instructions[2].value.finish_quantity.amount = "3";
  for (const number of [2, 3]) rx.instructions[number - 1].targets = [{scope: "rp", number}];
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, rows = grid.rows(), body = form.querySelector(".rx-view-body");
    const before = JSON.stringify(grid.collectInstructions());
    const blank = grid.insertRow(grid.rps()[1], null, rows[3]);
    grid.insertRow(grid.rps()[2], null, rows[4]);
    const entries = () => h.run("rxDoseProjection")(grid.displayRx()).instructions;
    assert.deepEqual([...entries()[1].positions], [3, 5]);
    assert.deepEqual([...entries()[2].positions], [7, 8]);
    assert.equal(JSON.stringify(grid.collectInstructions()), before);
    blank.inputs.amount.value = "9";
    assert.equal(entries()[1].stale, "target", "a partially entered row still needs a drug name");
    blank.inputs.amount.value = "";
    form.querySelector('[data-rx-view="prep"]').click();
    assert.doesNotMatch(content(body), /対象の薬を再確認/);
    assert.match(content(mixture(body, 2)), /前腕（右）.*5行目.*合成軟膏B/s);
    assert.match(content(mixture(body, 3)), /7行目.*合成散A.*90mg/s);
    const right = mixture(body, 2).querySelectorAll(".rx-mix-component")[1];
    right.click();
    assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
    button(grid.instructionPanel, "やめる").click();
    assert.equal(document.activeElement.rxViewRef.component.source, rows[3]);
    h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
    h.review(({controls}) => {
      const action = mixture(reviewTable(controls), 3).querySelector(".rx-mix-component");
      assert.match(action.getAttribute("aria-label"), /5行目/);
      action.click();
      return null;
    });
    await form.onsubmit({preventDefault() {}});
    assert.equal(document.activeElement.name, "ix_line_5_product_quantity_amount");
    h.type(form, "80", grid.instructionPanel.querySelector('[name="ix_line_5_ingredient_quantity_amount"]'));
    button(grid.instructionPanel, "指示を反映").click();
    assert.equal(document.activeElement.rxViewRef.component.source, rows[4]);
    assert.match(document.activeElement.getAttribute("aria-label"), /混合3　7行目/);
    assert.match(content(mixture(body, 3)), /原薬量 80mg.*原薬量 180mg/s);
    assert.equal(grid.collectInstructions()[2].value.components[0].line_no, 5);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkUnnamedRowInstructions() {
  for (const scope of ["rp", "prescription"]) {
    const h = rxWorkspaceHarness({pharmacist: true}), rx = mixedRecord();
    rx.instructions[2].value.finish_quantity.amount = "3";
    rx.instructions = scope === "rp" ? [{...rx.instructions[1], targets: [{scope: "rp", number: 2}]}] :
      [{kind: "packing", status: "confirmed", origin: {kind: "manual"}, targets: [{scope: "prescription"}],
        value: {method: "separate", reason: "dosage_form"}}];
    const form = h.run("rxForm")(1, rx, () => assert.fail("edit only"));
    document.body.append(form);
    try {
      await settle();
      const {grid} = form, rp = grid.rps()[1], rows = grid.rows();
      const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
      const before = JSON.stringify(grid.collectInstructions());
      const blank = grid.insertRow(rp, null, rows[3]);
      const stale = () => h.run("rxDoseProjection")(grid.displayRx()).instructions[0].stale;
      const chip = () => grid.instructionTarget(1);
      const problems = () => {
        const list = [];
        grid.instructionProblems((_, text, prefix) => list.push(prefix + text));
        return list;
      };
      const expectState = (expectedStale, expectedChipWarn) => {
        assert.equal(stale(), expectedStale);
        assert.equal(grid.instructionNeedsCheck(1), expectedChipWarn);
        if (expectedChipWarn) {
          assert.match(content(chip()), /対象を再確認/);
          assert.ok(chip().className.includes("chip-warn"));
          assert.ok(grid.instructionSummaryForRp(rp).some(note => note.needs && note.label.includes("対象を再確認")));
        } else {
          assert.doesNotMatch(content(chip()), /対象を再確認/);
          assert.ok(!chip().className.includes("chip-warn"));
          assert.ok(!grid.instructionSummaryForRp(rp).some(note => note.label.includes("対象を再確認")));
        }
      };
      const expectOpenBlocked = pattern => {
        chip().click();
        assert.equal(editor.hidden, false);
        assert.match(content(editor), pattern);
        button(editor, "指示を反映").click();
        assert.equal(editor.hidden, false, "must stay open when blocked");
        assert.match(content(editor), pattern);
        button(editor, "やめる").click();
        assert.equal(editor.hidden, true);
        expectState("target", true);
      };

      const setField = (input, value) => {
        input.value = value;
        input.dispatchEvent({type: "input", bubbles: true});
      };

      // Initial spare row does not invalidate the instruction.
      expectState("", false);
      assert.deepEqual(problems(), []);

      // 1. Amount only -> stale: "target", chip warns, opening warns about unnamed row and blocks apply.
      setField(blank.inputs.amount, "9");
      expectState("target", true);
      assert.ok(problems().some(text => /薬品名が未入力の行があります/.test(text)));
      expectOpenBlocked(/薬品名が未入力の行があります/);

      // 2. Also enter drug name -> still stale: "target", opening warns about changed target and blocks apply.
      setField(blank.inputs.drug_name, "合成追加軟膏");
      expectState("target", true);
      expectOpenBlocked(/対象の薬・分量・服用時点/);

      // 3. Clear drug name (leaving amount) -> still stale: "target", opening warns about unnamed row and blocks apply.
      setField(blank.inputs.drug_name, "");
      expectState("target", true);
      assert.ok(problems().some(text => /薬品名が未入力の行があります/.test(text)));
      expectOpenBlocked(/薬品名が未入力の行があります/);

      // 4. Clear amount -> returns to spare row, stale clears, chip/state recover, and opening allows apply.
      setField(blank.inputs.amount, "");
      expectState("", false);
      assert.deepEqual(problems(), []);
      chip().click();
      assert.equal(editor.hidden, false);
      assert.doesNotMatch(content(editor), /薬品名が未入力の行があります|対象の薬・分量・服用時点/);
      button(editor, "指示を反映").click();
      assert.equal(editor.hidden, true);
      expectState("", false);
      assert.equal(JSON.stringify(grid.collectInstructions()), before);
      assert.equal(h.updated().length + h.created().length, 0);
    } finally {form.remove(); h.restore();}
  }
}

// Reopening a course-flagged packaging instruction ("用法・期間を再確認") and fixing its timing must apply cleanly.
async function checkCourseReviewReapply() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = {
    prescription_id: 91, version: 1, issued_on: "2026-12-21",
    lines: [{rp_no: 1, drug_name: "合成朝薬A", amount: "1", unit: "錠", days: 14,
             direction: {code: "1013044400000000", name: "１日１回朝食後　服用", form: "1", frequency: "1"}}],
    prep_groups: [{group_no: 1, kind: "one_pack", positions: [1], timings: ["morning"], label: "", note: ""}],
    instructions: [{kind: "packing", status: "confirmed", targets: [{scope: "group", number: 1}],
                    timings: ["morning"], value: {method: "one_pack"}}],
  };
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, editor = form.querySelector(".rx-instruction-editor");
    const chip = () => form.querySelector(".rx-ix-chip");
    chip().click();
    editor.querySelector('[name="ix_timing_morning"]').checked = false;
    editor.querySelector('[name="ix_timing_evening"]').checked = true;
    button(editor, "指示を反映").click();
    assert.equal(editor.hidden, true);
    assert.match(content(chip()), /用法・期間を再確認/);
    chip().click();
    editor.querySelector('[name="ix_timing_evening"]').checked = false;
    editor.querySelector('[name="ix_timing_morning"]').checked = true;
    button(editor, "指示を反映").click();
    assert.equal(editor.hidden, true, "course-flagged instruction must apply after fixing timing");
    assert.doesNotMatch(content(chip()), /用法・期間を再確認/);
    assert.deepEqual([...grid.collectInstructions()[0].timings], ["morning"]);
  } finally {form.remove(); h.restore();}
}

async function checkPendingMixtureReview() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = mixedRecord();
  rx.instructions[2].targets = [{scope: "rp", number: 3}];
  rx.instructions[2].value.finish_quantity.amount = "3";
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, first = grid.rows()[4], rp = grid.rpOf(first);
    grid.moveRow(first, null);
    grid.moveRow(first, rp);
    assert.match(grid.mixPlan().changes.get(3).reason, /並び順/);
    grid.insertRow(rp, null, first);
    const draft = JSON.stringify([grid.collect(), grid.collectInstructions()]);
    const check = root => {
      assert.equal(root.querySelectorAll(".rx-mix-component").length, 4, "only the two ointments remain active");
      assert.equal(root.querySelectorAll(".rx-mix-finish").length, 2);
      assert.match(content(root.querySelectorAll(".rx-view-rule")[2]), /合成散B.*180mg.*合成散A.*90mg/s);
    };
    form.querySelector('[data-rx-view="prep"]').click();
    check(form.querySelector(".rx-view-body"));
    let table, release;
    h.review(({controls}) => {
      table = reviewTable(controls);
      release = controls.map(node => node.querySelector('[name="release_mixes"]')).find(Boolean);
      return null;
    });
    await form.onsubmit({preventDefault() {}});
    check(table);
    assert.ok(release.required && !release.checked);
    assert.equal(JSON.stringify([grid.collect(), grid.collectInstructions()]), draft);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

function unnumberedRecord() {
  const rx = mixedRecord();
  rx.mixes = [];
  for (const line of rx.lines) line.mixing = line.mix_no = null;
  rx.instructions[0] = {...instruction("mixing", 1, {method: "compound", mix_scope: "explicit_split",
    ratio_text: "2：1", components: [2, 1].map(line_no => ({line_no, ratio: String(3 - line_no), ratio_basis: "mass"}))}),
    targets: [2, 1].map(number => ({scope: "line", number}))};
  for (const number of [2, 3]) rx.instructions[number - 1].targets = [{scope: "rp", number}];
  rx.instructions[2].value.finish_quantity.amount = "3";
  return rx;
}

async function checkUnnumberedMixtures() {
  const h = rxWorkspaceHarness({pharmacist: true}), rx = unnumberedRecord();
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, body = form.querySelector(".rx-view-body"), rows = grid.rows();
    grid.insertRow(grid.rps()[0], null, rows[0]);
    form.querySelector('[data-rx-view="prep"]').click();
    const action = (root, n) => root.querySelectorAll(".rx-mix-component")[n - 1];
    const sets = body.querySelectorAll(".rx-pack-set");
    assert.equal(body.querySelectorAll(".rx-mix-component").length, 6);
    assert.match(content(sets[1]), /追加指示1.*混合する薬を指定.*2行目.*比率（質量） 2.*3行目.*比率（質量） 1/s);
    assert.match(content(sets[2]), /追加指示2.*前腕（右）.*容器ごとの量/s);
    assert.match(content(sets[3]), /追加指示3.*原薬量 90mg.*1回2包/s);
    assert.doesNotMatch(content(body), /混合\d|undefined/);
    assert.match(action(body, 1).getAttribute("aria-label"), /追加指示1.*2行目.*合成軟膏A/);
    action(body, 1).click();
    assert.equal(document.activeElement.name, "ix_line_1_ratio");
    h.type(form, "3");
    button(grid.instructionPanel, "指示を反映").click();
    assert.equal(document.activeElement, action(body, 1));
    assert.equal(grid.collectInstructions()[0].value.components[1].ratio, "3");
    assert.equal(grid.collect().mixes.length, 0);
    h.review(({controls}) => {action(reviewTable(controls), 6).click(); return null;});
    await form.onsubmit({preventDefault() {}});
    assert.equal(document.activeElement.name, "ix_line_6_product_quantity_amount");
    button(grid.instructionPanel, "やめる").click();
    assert.equal(document.activeElement, action(body, 6));
    assert.equal(document.activeElement.rxViewRef.component.source, rows[5]);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

function checkUnnumberedBoundaries() {
  const h = rxWorkspaceHarness();
  try {
    const root = document.createElement("div"), draw = h.run("rxDrawDoseView");
    const rx = unnumberedRecord(), [split, topical, powder] = rx.instructions;
    draw(root, rx, "prep");
    assert.equal(root.querySelectorAll(".rx-mix-detail").length, 6);
    assert.equal(root.querySelector("button"), null);
    for (const invalid of [
      {...split, value: {...split.value, components: undefined}},
      {...split, value: {...split.value, components: [...split.value.components, split.value.components[1]]}},
      {...topical, value: {...topical.value, components: topical.value.components.slice(0, 1)}},
      {...powder, stale: "course"}, {...split, _needsReconfirm: true}, {...topical, status: "unknown"},
    ]) {
      draw(root, {...rx, instructions: [invalid]}, "prep", () => {});
      assert.equal(root.querySelector(".rx-mix-detail"), null);
      assert.equal(root.querySelector(".rx-mix-finish"), null);
    }
    rx.instructions = [split];
    rx.lines[1].rp_no = rx.rp_numbers[1] = 2;
    draw(root, rx, "prep", () => {});
    assert.equal(root.querySelector(".rx-mix-detail"), null, "two RPs");
    rx.lines[1].rp_no = rx.rp_numbers[1] = 1;
    rx.lines[1].mix_no = 1;
    draw(root, rx, "prep", () => {});
    assert.equal(root.querySelector(".rx-mix-detail"), null, "broken membership");
    rx.lines[0].mix_no = 1;
    rx.mixes = [{mix_no: 1, rp_no: 1, change: "合成の変更"}];
    draw(root, rx, "prep", () => {});
    assert.equal(root.querySelector(".rx-mix-detail"), null, "a pending release never becomes a separate mixture");
  } finally {h.restore();}
}

function splitInstruction(...numbers) {
  return {...instruction("mixing", 1, {method: "compound", mix_scope: "explicit_split",
    components: numbers.map(line_no => ({line_no, quantity: quantity("1")})), finish_quantity: quantity(String(numbers.length))}),
    targets: numbers.map(number => ({scope: "line", number}))};
}

function mixtureRecord(names, instructions, numbered = false) {
  const lines = [...names].map((name, i) => rxElectronicLine("合成散" + name, {unit: "g", days: 1,
    ...(numbered && i < 2 ? {mix_no: 1, mixing: true} : {})}));
  return rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), instructions, prep_groups: [],
    mixes: numbered ? [{mix_no: 1, rp_no: 1, ratio_text: "1：1", note: ""}] : [], period_confirmed_at: null});
}

async function checkMixtureViews(rx, check, move = false) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form;
    if (move) grid.moveRow(grid.rows()[0], null);
    const submitted = {...grid.collect(), instructions: grid.collectInstructions()};
    h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
    form.querySelector('[data-rx-view="prep"]').click();
    check(form.querySelector(".rx-view-body"), true);
    let table;
    h.review(({controls}) => {
      table = reviewTable(controls);
      if (move) {
        const release = controls.map(node => node.querySelector('[name="release_mixes"]')).find(Boolean);
        assert.ok(release.required && !release.checked);
      }
      return null;
    });
    await form.onsubmit({preventDefault() {}});
    check(table, true);
    const history = document.createElement("div");
    h.run("rxDrawDoseView")(history, submitted, "prep");
    check(history, false);
    assert.equal(JSON.stringify({...grid.collect(), instructions: grid.collectInstructions()}), JSON.stringify(submitted));
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

function checkConflict(root, labels) {
  for (const part of ["component", "finish", "detail"]) assert.equal(root.querySelectorAll(".rx-mix-" + part).length, 0, part);
  const warning = root.querySelectorAll(".hc-caution").map(content).find(s => s.includes("組み合わせ"));
  for (const label of labels) assert.ok(warning?.includes(label), label + " must appear in the warning");
}

async function checkNumberedOverlap() {
  const bc = splitInstruction(2, 3);
  await checkMixtureViews(mixtureRecord("ABC", [bc], true), root => {
    checkConflict(root, ["混合1", "追加指示1"]);
    assert.match(content(mixture(root, 1)), /原本の比率 1：1.*合成散A.*合成散B/s);
    assert.match(content(root.querySelector(".rx-view-rule")), /合成散B.*合成散C/s);
  });
  const ab = {...splitInstruction(1, 2), targets: [{scope: "mix", number: 1}]};
  await checkMixtureViews(mixtureRecord("ABC", [ab, bc], true), root => {
    checkConflict(root, ["追加指示1", "追加指示2"]);
    assert.equal(root.querySelectorAll(".rx-view-rule").length, 2);
  });
  const timed = [{...ab, timings: ["morning"]}, {...bc, timings: ["evening"]}];
  await checkMixtureViews(mixtureRecord("ABC", timed, true), root => {
    assert.doesNotMatch(content(root), /組み合わせ/);
    assert.equal(mixture(root, 1).querySelectorAll(".rx-mix-finish").length, 1);
  });
}

function topicalRecord(names, instructions, numbered = 0) {
  const lines = [...names].map((name, i) => rxElectronicLine("合成軟膏" + name, {form: "3", amount: String(10 * (i + 1)), unit: "g",
    ...(i < numbered ? {mix_no: 1, mixing: true} : {})}));
  return rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], instructions,
    period_confirmed_at: null, mixes: numbered ? [{mix_no: 1, rp_no: 1, ratio_text: "", note: ""}] : []});
}

async function checkPartialTopicalOverlap() {
  const topical = (...numbers) => ({...instruction("topical_mix", 1, {method: "compound",
    components: numbers.map(line_no => ({line_no, quantity: quantity(String(10 * line_no))}))}),
    targets: [{scope: "rp", number: 1}]});
  const ab = {...topical(1, 2), targets: [{scope: "line", number: 1}, {scope: "line", number: 2}]};
  ab.value.finish_quantity = quantity("30");
  const bc = topical(3, 2);
  await checkMixtureViews(topicalRecord("ABC", [ab, bc]), root => {
    checkConflict(root, ["追加指示1", "追加指示2"]);
    assert.equal(root.querySelectorAll(".rx-view-rule").length, 2);
  });
  // A partial instruction must not stand in for a numbered mixture covering the entire RP.
  for (const count of [2, 3]) await checkMixtureViews(topicalRecord("ABC", [bc], count), root => {
    checkConflict(root, ["混合1", "追加指示1"]);
    assert.match(content(root.querySelector(".rx-view-rule")), /合成軟膏B.*配合量.*合成軟膏C.*配合量/s);
  });
  for (const other of [topical(2, 1), topical(2)]) await checkMixtureViews(topicalRecord("ABC", [ab, other]), (root, editing) => {
    assert.doesNotMatch(content(root), /組み合わせ/);
    assert.equal(root.querySelectorAll(".rx-mix-finish").length, 1);
    assert.equal(root.querySelectorAll(".rx-mix-component").length, editing ? 2 : 0);
  });
}

async function checkContainerFinish() {
  const pair = instruction("topical_mix", 1, {method: "compound", containers: {count: 3, kind: "jar"},
    components: [{line_no: 1, quantity: quantity("10")}, {line_no: 2, quantity: quantity("20")}],
    finish_quantity: quantity("10", "g", "product", "container")});
  await checkMixtureViews(topicalRecord("AB", [pair], 2), root => {
    const finish = content(mixture(root, 1).querySelector(".rx-mix-finish"));
    assert.match(finish, /仕上がり 1容器 製剤量 10g.*容器数 3/s);
    assert.doesNotMatch(finish, /未入力|30g/);
  });
}

async function checkPendingOverlap() {
  const rx = mixtureRecord("ABCD", [splitInstruction(2, 3), splitInstruction(3, 4)], true);
  await checkMixtureViews(rx, root => {
    checkConflict(root, ["追加指示1", "追加指示2"]);
    const rules = root.querySelectorAll(".rx-view-rule");
    assert.match(content(rules[0]), /合成散B.*合成散C/s);
    assert.match(content(rules[1]), /合成散C.*合成散D/s);
  }, true);
}

function powderInstruction(separate, rp) {
  const components = [3, 2, 1].map(line_no => ({line_no, product_quantity: quantity("1"), separate_pack: separate === line_no}));
  return {...instruction("powder_liquid_mix", 1, {dosage_form: "powder", method: "compound", components,
    finish_quantity: quantity("2")}), targets: rp ? [{scope: "rp", number: 1}] : splitInstruction(3, 2, 1).targets};
}

async function checkSeparateOverlap() {
  const ab = powderInstruction(3, true), bc = powderInstruction(1, false);
  await checkMixtureViews(mixtureRecord("ABC", [ab, bc]), root => {
    checkConflict(root, ["追加指示1", "追加指示2"]);
    const [first, second] = root.querySelectorAll(".rx-view-rule");
    assert.match(content(first), /合成散C.*別包あり/s);
    assert.match(content(second), /合成散A.*別包あり/s);
  });
}

async function checkSingleDrugWithSeparatePack() {
  const ab = splitInstruction(1, 2);
  ab.value.components[0].quantity = quantity("10");
  ab.value.components[1].quantity = quantity("20");
  ab.value.finish_quantity = quantity("30");
  const powder = (...components) => ({...instruction("powder_liquid_mix", 1, {dosage_form: "powder", method: "compound", components}),
    targets: components.map(part => ({scope: "line", number: part.line_no}))});
  const b = {line_no: 2, product_quantity: quantity("20")}, c = {line_no: 3, product_quantity: quantity("1")};
  const show = (instructions, check) => {
    const rx = mixtureRecord("ABC", instructions);
    rx.lines[0].dosage.amount = "10";
    rx.lines[1].dosage.amount = "20";
    return checkMixtureViews(rx, check);
  };
  const bc = powder(b, {...c, separate_pack: true});
  for (const items of [[ab, powder(b)], [ab, bc], [bc, ab]]) await show(items, (root, editing) => {
    assert.doesNotMatch(content(root), /組み合わせ/);
    const groups = root.querySelectorAll(".rx-pack-set");
    const pair = groups[items.indexOf(ab)];
    assert.match(content(pair.querySelector(".rx-mix-finish")), /仕上がり 全量 製剤量 30g/);
    assert.equal(pair.querySelectorAll(".rx-mix-component").length, editing ? 2 : 0);
    if (items.includes(bc)) assert.match(content(groups[items.indexOf(bc)]), /合成散C.*別包あり/s);
  });
  await show([ab, powder(b, c)], root => checkConflict(root, ["追加指示1", "追加指示2"]));
}

async function checkSeparateMatches() {
  const rx = mixtureRecord("ABC", [splitInstruction(1, 2), powderInstruction(3, true)]);
  await checkMixtureViews(rx, (root, editing) => {
    assert.doesNotMatch(content(root), /組み合わせ/);
    assert.equal(root.querySelectorAll(".rx-mix-finish").length, 2);
    assert.equal(root.querySelectorAll(".rx-mix-component").length, editing ? 5 : 0);
    assert.match(content(root.querySelectorAll(".rx-pack-set")[1]), /合成散C.*別包あり.*仕上がり/s);
  });
  // C is the only shared row, and is separate in the first instruction.
  await checkMixtureViews(mixtureRecord("ABCD", [powderInstruction(3, false), splitInstruction(3, 4)]), root => {
    assert.doesNotMatch(content(root), /組み合わせ/);
    assert.equal(root.querySelectorAll(".rx-mix-finish").length, 2);
  });
}

async function checkMixtureRemoval() {
  const h = rxWorkspaceHarness({pharmacist: true}), split = splitInstruction(3, 1, 2);
  delete split.value.finish_quantity;
  Object.assign(split.value.components[0], {quantity: quantity("5"), role: "base"});
  const rx = mixtureRecord("ABC", [split]);
  const form = h.run("rxForm")(1, rx, () => assert.fail("edit only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, editor = grid.instructionPanel, original = JSON.stringify(grid.collectInstructions());
    grid.insertRow(grid.rps()[0], null, grid.rows()[1]);
    const field = name => editor.querySelector('[name="ix_line_3_' + name + '"]');
    const open = () => {
      grid.instructionTarget(1).click();
      const checks = editor.querySelectorAll('[name="ix_target"]');
      assert.doesNotMatch(content(checks[0].parentNode), /基剤|5g/);
      assert.match(content(checks[2].parentNode), /合成散C.*処方行の分量 1g.*基剤.*配合量 全量 製剤量 5g/s);
      return checks[2];
    };
    const toggle = input => {
      input.checked = !input.checked;
      input.dispatchEvent({type: "change", bubbles: true});
    };
    const target = open();
    const amount = field("quantity_amount");
    amount.focus();
    amount.value = "1/";
    amount.dispatchEvent({type: "input", bubbles: true});
    assert.equal(document.activeElement, amount);
    assert.doesNotMatch(content(target.parentNode), /5g/);
    assert.equal(editor.querySelectorAll(".field-problem").length, 0, "preview must not validate a partial edit");
    for (const [name, value] of [["quantity_amount", "1/2"], ["quantity_unit", "mg"], ["role", "additive"]]) {
      const input = field(name);
      input.value = value;
      input.dispatchEvent({type: "input", bubbles: true});
    }
    assert.match(content(target.parentNode), /添加剤.*配合量 全量 製剤量 1\/2mg/s);
    assert.doesNotMatch(content(target.parentNode), /基剤|5g/);
    toggle(target);
    assert.ok(!field("quantity_amount"));
    toggle(target);
    assert.equal(field("quantity_amount").value, "1/2");
    assert.equal(field("quantity_unit").value, "mg");
    assert.equal(field("role").value, "additive");
    button(editor, "やめる").click();
    assert.equal(JSON.stringify(grid.collectInstructions()), original);
    toggle(open());
    button(editor, "指示を反映").click();
    const [applied] = grid.collectInstructions();
    assert.deepEqual(Array.from(applied.value.components, c => c.line_no), [1, 2]);
    assert.deepEqual(Array.from(applied.targets, t => t.number), [1, 2]);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

async function checkOverlappingMixtures() {
  const h = rxWorkspaceHarness({pharmacist: true});
  const lines = ["A", "B", "C"].map(name => rxElectronicLine("合成散" + name, {unit: "g", days: 1}));
  const rx = rxPreviousRecord({lines, rp_numbers: [1, 1, 1], mixes: [], prep_groups: [],
    instructions: [splitInstruction(1, 2), splitInstruction(2, 3)]});
  const form = h.run("rxForm")(1, rx, () => assert.fail("review only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, body = form.querySelector(".rx-view-body");
    const check = root => {
      assert.equal(root.querySelectorAll(".rx-mix-component").length, 0);
      assert.equal(root.querySelectorAll(".rx-mix-finish").length, 0);
      assert.match(content(root.querySelector(".hc-caution")), /追加指示1.*追加指示2.*組み合わせ.*確認/s);
      const drugs = root.querySelectorAll(".rx-view-drug").map(link => link.textContent.split("　").at(-1));
      assert.deepEqual(drugs, root === body ? ["合成散A", "薬品名未入力", "合成散B", "合成散C"] : ["合成散A", "合成散B", "合成散C"]);
      const rules = root.querySelectorAll(".rx-view-rule");
      assert.equal(rules.length, 2);
      assert.match(content(rules[0]), /合成散A.*合成散B/s);
      assert.match(content(rules[1]), /合成散B.*合成散C/s);
    };
    grid.insertRow(grid.rps()[0], null, grid.rows()[1]);
    const before = JSON.stringify(grid.collectInstructions());
    form.querySelector('[data-rx-view="prep"]').click();
    check(body);
    grid.openInstruction("mixing", null, grid.instructions[1], null, {source: grid.rows()[2], field: "quantity_amount"});
    assert.ok(grid.instructionInput === null, "do not reopen an ambiguous component through an old shortcut");
    h.type(form, "合成の訂正", form.querySelector('[name="note"]'));
    let table;
    h.review(({controls}) => {
      table = reviewTable(controls);
      table.querySelectorAll(".rx-view-rule")[1].querySelector("button").click();
      return null;
    });
    await form.onsubmit({preventDefault() {}});
    check(table);
    assert.equal(document.activeElement.name, "ix_kind", "the original instruction is still editable");
    button(grid.instructionPanel, "やめる").click();
    assert.equal(JSON.stringify(grid.collectInstructions()), before);
    assert.equal(h.updated().length + h.created().length, 0);
  } finally {form.remove(); h.restore();}
}

function checkMixtureScopes() {
  const h = rxWorkspaceHarness();
  try {
    const root = document.createElement("div"), draw = h.run("rxDrawDoseView");
    const lines = Array.from({length: 6}, () => rxElectronicLine("同名の合成散", {unit: "g", days: 1}));
    const show = (...instructions) => {
      draw(root, {lines, instructions}, "prep");
      assert.equal(root.querySelectorAll(".rx-view-rule").length, instructions.length);
      return root.querySelectorAll(".rx-mix-finish").length;
    };
    const ab = splitInstruction(1, 2), bc = splitInstruction(2, 3), ba = splitInstruction(2, 1);
    ba.value.method = "at_use";
    assert.equal(show(ab, ba), 2, "the same membership in a different order");
    assert.equal(show({...ab, ends_on: "2026-12-20"}, {...bc, starts_on: "2026-12-21"}), 2);
    assert.equal(show({...bc, starts_on: "2026-12-20"}, {...ab, ends_on: "2026-12-20"}), 0, "inclusive days");
    assert.equal(show({...ab, timings: ["morning"]}, {...bc, timings: ["evening"]}), 2);
    assert.equal(show({...ab, timings: ["morning", "noon"]}, {...bc, timings: ["noon", "evening"]}), 0);
    assert.equal(show(ab, {...bc, timings: ["morning"]}), 0, "unspecified timings cover every slot");
    assert.equal(show(ab, {...bc, stale: "course"}), 1, "stale instructions cannot conflict");
    assert.equal(show(ab, splitInstruction(1, 2, 3)), 0, "a subset is not the same mixture");
    assert.equal(show(ab, bc, splitInstruction(3, 4), splitInstruction(5, 6)), 1, "keep an unrelated combination");
    assert.match(content(root.querySelector(".rx-pack-set")), /追加指示4.*5行目.*6行目/s);
    assert.equal(root.querySelector("button"), null, "history is read only");
  } finally {h.restore();}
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

// The material editor shares the instruction checks: nothing is applied or removed
// once a medicine, its usage or its days changed while the editor stayed open.
async function checkMixtureStaleEditor() {
  for (const [field, value] of [["drug_name", "合成散A 20%"], ["amount", "0.5"], ["usage", "合成の別の用法"], ["days", "5"]]) {
    const h = rxWorkspaceHarness(), rx = mixedRecord();
    rx.instructions[2].value.finish_quantity.amount = "3";
    const form = h.run("rxForm")(1, rx, () => assert.fail("edit only"));
    document.body.append(form);
    try {
      await settle();
      const {grid} = form, body = form.querySelector(".rx-view-body");
      const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
      const row = grid.rows()[4];
      form.querySelector('[data-rx-view="prep"]').click();
      mixture(body, 3).querySelector(".rx-mix-component").click();
      const input = row.inputs[field] || grid.rpOf(row).inputs[field];
      input.value = value;
      input.dispatchEvent({type: "input", bubbles: true});
      const before = JSON.stringify(grid.collectInstructions());
      for (const name of ["指示を反映", "この指示を外す"]) {
        button(editor, name).click();
        assert.equal(editor.hidden, false, field + " " + name);
        assert.match(content(editor), /処方が変わりました/, field + " " + name);
        assert.equal(JSON.stringify(grid.collectInstructions()), before);
      }
    } finally {form.remove(); h.restore();}
  }
}

async function checkMixtureOtherEditor() {
  const h = rxWorkspaceHarness(), rx = mixedRecord();
  rx.instructions[2].value.finish_quantity.amount = "3";
  const form = h.run("rxForm")(1, rx, () => assert.fail("edit only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, body = form.querySelector(".rx-view-body");
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const choose = key => form.querySelector('[data-rx-view="' + key + '"]').click();
    const material = () => mixture(body, 3).querySelector(".rx-mix-component");
    choose("prep");
    material().click();
    const typed = h.type(form, "81", editor.querySelector('[name="ix_line_5_ingredient_quantity_amount"]'));
    for (const view of ["prep", "dose"]) {
      choose(view);
      const other = body.querySelectorAll("button").find(node => node.rxViewRef?.number === 1);
      assert.ok(other, view + " offers the other instruction");
      other.click();
      const notice = form.querySelectorAll(".hc-caution").find(node => /混合3の追加指示3（[^）]+）を編集中です。/.test(content(node)));
      assert.ok(notice && !notice.hidden, view + " names the open instruction");
      assert.equal(body.hidden, false);
      button(notice, "編集欄へ移る").click();
      assert.equal(body.hidden, true, "the editor is in the prescription order");
      assert.equal(document.activeElement.name, "ix_kind");
      assert.ok(editor.contains(typed));
      assert.equal(typed.value, "81");
      assert.ok(notice.hidden);
    }
    choose("dose");
    body.querySelectorAll("button").find(node => node.rxViewRef?.number === 1).click();
    const notice = form.querySelectorAll(".hc-caution").find(node => /を編集中です。/.test(content(node)));
    button(editor, "やめる").click();
    assert.ok(notice.hidden, "closing the editor withdraws the request");
  } finally {form.remove(); h.restore();}
}

async function checkMixtureOtherMaterial() {
  const h = rxWorkspaceHarness(), rx = mixedRecord();
  rx.instructions[2].value.finish_quantity.amount = "3";
  const form = h.run("rxForm")(1, rx, () => assert.fail("edit only"));
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, body = form.querySelector(".rx-view-body");
    const editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const materials = () => mixture(body, 3).querySelectorAll(".rx-mix-component");
    const prep = () => form.querySelector('[data-rx-view="prep"]').click();
    prep();
    materials()[0].click();
    const typed = h.type(form, "1.1", editor.querySelector('[name="ix_line_5_product_quantity_amount"]'));
    prep();
    materials()[1].click();
    assert.equal(body.hidden, true);
    assert.equal(document.activeElement.name, "ix_line_6_product_quantity_amount");
    assert.equal(typed.value, "1.1", "the unapplied input stays");
  } finally {form.remove(); h.restore();}
}

// J05: left and right use the same products. The second instruction lists
// its materials in reverse order and blank form rows are not sent.
async function topicalCorrection(test, pharmacist = true, prepare) {
  const h = rxWorkspaceHarness({pharmacist}), rx = mixedRecord();
  rx.instructions[2].value.finish_quantity.amount = "3";
  prepare?.(rx);
  const form = h.run("rxForm")(1, rx, () => {});
  document.body.append(form);
  try {
    await settle();
    const {grid} = form, row = grid.rows()[3];
    grid.insertRow(grid.rps()[0], null, grid.rows()[0]);
    const check = {instruction_no: 2, line_no: 4, binding: "原料 4 / 版 3", comparison: "partial"};
    const submit = async (checks, review) => {
      h.writes["pharmacy/prescription.preview"] = body => rxChecked(body,
        checks === undefined ? {} : {mix_recheck: checks});
      let failure;
      h.review(options => {
        try {return review ? review(options) : null;}
        catch (error) {failure = error; return null;}
      });
      await form.onsubmit({preventDefault() {}});
      await settle();
      if (failure) throw failure;
    };
    await test({h, form, grid, rx, row, check, submit});
  } finally {form.remove(); h.restore();}
}

async function checkTopicalPartial(pharmacist) {
  await topicalCorrection(async ({h, form, grid, row, check, submit}) => {
    const original = JSON.parse(JSON.stringify(grid.collectInstructions()));
    h.type(grid.table, "25", row.inputs.amount);
    assert.match(content(grid.instructionTarget(2)), /保存前に配合量を確認/);
    assert.equal(grid.mixPlan().changes.size, 0);
    let visits = 0;
    const review = ({controls, collect}) => {
      const parts = controls.filter(node => node.querySelector?.('[name="mix_recheck_2_4"]'));
      assert.equal(parts.length, 1);
      assert.match(content(parts[0]), /追加指示2.*4行目.*合成軟膏B.*前腕（右）.*処方量25gのうち20gを使う/s);
      assert.doesNotMatch(content(parts[0]), /合成軟膏A|前腕（左）|原料 4 \/ 版/);
      const box = parts[0].querySelector("input");
      assert.ok(box.required && !box.checked);
      assert.match(box.getAttribute("aria-label"), /4行目.*処方量 25g.*製剤量 20g/s);
      assert.equal(collect(), null);
      box.checked = true;
      return ++visits === 1 ? null : collect();
    };
    await submit([check], review);
    assert.equal(visits, 1);
    assert.equal(h.updated().length, 0);
    await submit([check], review);
    assert.equal(visits, 2);
    assert.equal(h.updated().length, 1);
    const sent = h.updated()[0][1];
    assert.equal(sent.values.lines[3].dosage.amount, "25");
    assert.deepEqual(sent.values.instructions, original);
    assert.equal(sent.values.mix_recheck, undefined);
    assert.deepEqual(sent.mix_recheck, [{instruction_no: 2, line_no: 4, binding: check.binding, decision: "partial"}]);
    assert.ok(h.posts.filter(([path]) => path.endsWith(".preview")).every(([, body]) => !body.mix_recheck));
  }, pharmacist);
}

async function checkTopicalReturn(blocked, fromTable = false) {
  await topicalCorrection(async ({h, form, grid, row, check, submit}) => {
    h.type(form, blocked ? "15" : "25", row.inputs.amount);
    await submit([{...check, comparison: blocked ? "exceeds" : "partial"}], ({controls}) => {
      if (fromTable) mixture(reviewTable(controls), 2).querySelectorAll(".rx-mix-component")[1].click();
      else button(controls.find(node => node.querySelector?.('[name="mix_recheck_2_4"]')), "4行目の原料を直す").click();
      return null;
    });
    assert.equal(h.reviews.length, blocked ? 0 : 1);
    assert.equal(h.updated().length, 0);
    assert.ok(grid.instructionInput, "the review returned to the live instruction editor");
    assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
    assert.equal(document.activeElement.value, "20");
    if (blocked) assert.match(content(grid.instructionPanel), /処方量 15g.*配合量が処方量を超え/s);
    h.type(form, "14");
    button(grid.instructionPanel, "指示を反映").click();
    const orders = grid.collectInstructions();
    assert.equal(orders[1].value.components.find(c => c.line_no === 4).quantity.amount, "14");
    assert.equal(orders[0].value.components[0].quantity.amount, "20");
    await submit(undefined, ({collect}) => collect());
    assert.equal(h.updated().length, 1);
    assert.ok(!Object.hasOwn(h.updated()[0][1], "mix_recheck"));
  });
}

async function checkTopicalSubset() {
  await topicalCorrection(async ({h, form, grid, row, check, submit}) => {
    const other = grid.rows().find(r => r.inputs.drug_name.value === "合成軟膏C");
    h.type(form, "8", other.inputs.amount);
    assert.equal(grid.displayRx().instructions[1].stale, "", "the other drug is in the RP but not in the mixture");
    assert.equal(grid.collectInstructions()[1].value.components.length, 2);
    const unit = other.inputs.unit.value;
    h.type(form, "mL", other.inputs.unit);
    assert.equal(grid.displayRx().instructions[1].stale, "");
    h.type(form, unit, other.inputs.unit);
    h.type(form, "25", row.inputs.amount);
    assert.equal(grid.displayRx().instructions[1].stale, "amount");
    form.querySelector('[data-rx-view="prep"]').click();
    assert.match(content(form.querySelector(".rx-view-body")), /保存前に配合量を確認/);
    const materials = form.querySelectorAll(".rx-view-rule").flatMap(rule => rule.querySelectorAll(".rx-mix-component"));
    assert.equal(materials.length, 2);
    const selected = materials.find(node => node.rxViewRef.component.source === row);
    assert.ok(selected);
    selected.click();
    assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
    button(grid.instructionPanel, "やめる").click();
    await settle();
    form.querySelector('[data-rx-view="order"]').click();
    const revisit = () => submit([check], ({controls}) => {
      button(controls.find(node => node.querySelector?.('[name="mix_recheck_2_4"]')), "4行目の原料を直す").click();
      return null;
    });
    await revisit();
    assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
    button(grid.instructionPanel, "指示を反映").click();
    assert.ok(!grid.instructionInput);
    await revisit();
    assert.equal(h.reviews.length, 2);
    assert.equal(h.updated().length, 0);
    assert.ok(grid.instructionInput, "a subset of the RP still has an editable material");
    assert.equal(document.activeElement.name, "ix_line_4_quantity_amount");
    assert.equal(document.activeElement.value, "20");
    button(grid.instructionPanel, "指示を反映").click();
    h.type(form, "合成軟膏D", other.inputs.drug_name);
    assert.equal(grid.displayRx().instructions[1].stale, "target", "a replacement still changes the target");
  }, true, rx => {
    rx.instructions.length = 2;
    rx.instructions[1].targets = [{scope: "rp", number: 2}];
    rx.mixes.length = 1;
    rx.lines.length = 4;
    rx.lines.push({...rx.lines[2], drug_name: "合成軟膏C", drug_code: "690000003"});
    for (const line of rx.lines.slice(2)) Object.assign(line, {mixing: false, mix_no: null});
    rx.rp_numbers = rx.lines.map(line => line.rp_no);
    rx.prep_groups = [];
  });
}

async function checkTopicalTubes() {
  for (const other of [null, quantity("1", "本", "product", "single"), quantity("1", "本", "ingredient")]) {
    await topicalCorrection(async ({h, grid, row, check, submit}) => {
      h.type(grid.table, "2", row.inputs.amount);
      await submit([{...check, comparison: "exceeds"}]);
      assert.equal(h.updated().length, 0);
      assert.equal(document.activeElement.name, "ix_line_4_tube_count");
      assert.equal(document.activeElement.value, "3");
      assert.match(content(grid.instructionPanel), /処方量 2本.*チューブ数 3本.*配合量が処方量を超え/s);
      if (other) assert.equal(grid.instructionPanel.querySelector('[name="ix_line_4_quantity_amount"]').value, "1");
    }, true, rx => {
      const material = rx.instructions[1].value.components[0];
      if (other) material.quantity = other;
      else delete material.quantity;
      material.tube_count = 3;
      Object.assign(rx.lines[3].dosage, {amount: "3", unit: "本"});
    });
  }
}

async function checkTopicalGroupRatio() {
  await topicalCorrection(async ({h, form, grid, submit, check}) => {
    h.type(grid.table, "25", grid.rows()[2].inputs.amount);
    const issues = h.run("rxProblems")(form);
    grid.refreshHeads(issues);
    const warnings = issues.map(issue => issue.text).join(" ");
    assert.match(warnings, /元の混合1.*原本の比率.*入力に反映/);
    assert.ok(grid.mixPlan().changes.has(1));
    const original = grid.legend.querySelectorAll(".rx-prep-edit").find(node => node.textContent.includes("元の混合1"));
    assert.ok(original, content(grid.legend));
    original.click();
    assert.equal(grid.prepPanel.querySelector('[name="prep_ratio"]').value, "１：２");
    button(grid.prepPanel, "入力に反映").click();
    assert.match(content(grid.instructionTarget(1)), /保存前に配合量を確認/);
    await submit([{...check, instruction_no: 1, line_no: 2}], ({controls, collect}) => {
      controls.find(node => node.querySelector?.('[name="mix_recheck_1_2"]')).querySelector("input").checked = true;
      return collect();
    });
    assert.equal(h.updated().length, 1);
    const body = h.updated()[0][1];
    assert.equal(body.values.mixes[0].ratio_text, "１：２");
    assert.equal(body.values.instructions[0].value.components[0].quantity.amount, "20");
    assert.equal(body.mix_recheck[0].line_no, 2);
  });
}

async function checkTopicalAlternatives() {
  await topicalCorrection(async ({h, form, grid, row, submit, check}) => {
    h.type(grid.table, "25", row.inputs.amount);
    h.type(grid.table, "mL", grid.rows()[3].inputs.unit);
    grid.rows()[3].amountCheck.onclick();
    const other = {...check, line_no: 3, comparison: "unknown", binding: "別の原料"};
    assert.deepEqual(Array.from(h.run("rxProblems")(form), issue => issue.text), []);
    await submit([other, check], ({controls, collect}) => {
      const fields = controls.filter(node => node.querySelector?.(".rx-confirm-material"));
      assert.equal(fields.length, 2);
      assert.match(content(fields[0]), /10mL.*量の大小を比較できません.*原本で照合した/s);
      assert.match(content(fields[1]), /チューブ.*処方量の一部だけを使う/s);
      assert.doesNotMatch(content(fields[1]), /20g/);
      fields[1].querySelector("input").checked = true;
      assert.equal(collect(), null);
      fields[0].querySelector("input").checked = true;
      return collect();
    });
    assert.equal(h.reviews.length, 1, content(form).slice(-450));
    assert.equal(h.updated().length, 1);
    const body = h.updated()[0][1];
    assert.deepEqual(body.mix_recheck.map(v => [v.line_no, v.decision, v.binding]),
      [[3, "confirmed", other.binding], [4, "partial", check.binding]]);
  }, true, rx => {delete rx.instructions[1].value.components[0].quantity;});
}

async function checkTopicalGuard() {
  await topicalCorrection(async ({h, form, grid, row, check, submit}) => {
    h.type(form, "25", row.inputs.amount);
    for (const bad of [[check, check], [{...check, binding: ""}], [{...check, line_no: 1}],
      [{...check, comparison: "other"}], [{...check, instruction_no: 3, line_no: 6}]]) {
      await submit(bad);
      assert.equal(h.reviews.length, 0);
      assert.match(content(form), /外用混合の原料と処方量を照合できません/);
    }
    await submit([check], ({controls, collect}) => {
      const section = controls.find(node => node.querySelector?.('[name="mix_recheck_2_4"]'));
      section.querySelector("input").checked = true;
      h.model.actor = 2;
      return collect();
    });
    assert.equal(h.reviews.length, 1);
    assert.equal(h.updated().length, 0);
    h.type(form, "合成軟膏C", row.inputs.drug_name);
    assert.ok(grid.mixPlan().changes.has(2));
    assert.match(content(grid.instructionTarget(2)), /対象を再確認/);
  });
}

module.exports = [
  ...[true, false].map(pharmacist => whenPharmacy(collected(
    "外用混合の部分使用を変更した原料だけで確認し、戻った後は指定し直す " + (pharmacist ? "薬剤師" : "事務"),
    () => checkTopicalPartial(pharmacist)))),
  whenPharmacy(collected("配合量が処方量を超えた原料の欄へ戻り、訂正後は確認を使い回さない", () => checkTopicalReturn(true))),
  whenPharmacy(collected("保存前の確認から空行や同名薬を飛ばして該当する配合量を直す", () => checkTopicalReturn(false))),
  whenPharmacy(collected("処方量の変更後も保存前の調剤別から同じ原料を直す", () => checkTopicalReturn(false, true))),
  whenPharmacy(collected("剤の一部だけに配合量を書いた指示を反映後も、保存前の再照合から同じ原料に戻る", checkTopicalSubset)),
  whenPharmacy(collected("処方した本数を超えるときはチューブ数を直す", checkTopicalTubes)),
  whenPharmacy(collected("所属の違う原料、重複した照合、権限変更や薬の差し替えは保存しない", checkTopicalGuard)),
  whenPharmacy(collected("原文の混合比を先に照合し、変更した原料だけに部分使用を明示する", checkTopicalGroupRatio)),
  whenPharmacy(collected("異なる単位やチューブの記載を換算せず、原料ごとの確認を全件求める", checkTopicalAlternatives)),
  whenPharmacy(collected("別の指示を開く操作は編集中の指示を示し、その欄へ移れる", checkMixtureOtherEditor)),
  whenPharmacy(collected("編集中の指示の別の原料を直すと、その薬の量の欄へ移る", checkMixtureOtherMaterial)),
  whenPharmacy(collected("原料を直す欄を開いたまま薬や用法、日数が変わると反映と削除を止める", checkMixtureStaleEditor)),
  whenPharmacy(collected("混合別に左右と容器、原薬量と仕上がりを分け、元の薬と指示を開く", checkMixtureAmounts)),
  whenPharmacy(collected("混合と全行が一致した指示だけを表示し、失効した配合を引き継がない", checkMixtureBindings)),
  whenPharmacy(collected("左の混合と右の単剤で同じ薬を使っても元の行を取り違えない", checkSingleSide)),
  whenPharmacy(collected("全量指定、溶解の前後、不均等な分包から量を補わない", checkMixtureUnits)),
  whenPharmacy(collected("混合の分離と取消、規格や量の変更、賦形剤の訂正をほかの組に広げない", checkMixtureChanges)),
  whenPharmacy(collected("空行を除いた原料ごとの欄を開き、反映と取消で同じ薬と指示へ戻る", checkMixtureFocus)),
  whenPharmacy(collected("解除候補の後も処方順、調剤別、読み上げと保存前の混合番号が一致する", checkMixtureNumbers)),
  whenPharmacy(collected("並べ替えで解除候補になった散剤を保存前の表で剤指定の混合に戻さない", checkPendingMixtureReview)),
  whenPharmacy(collected("剤指定は未使用の空行を飛ばし、訂正後も処方表の元の行番号に戻る", checkMixtureSpareRows)),
  whenPharmacy(collected("薬品名のない行の入力と消去で剤指定・処方全体の追加指示と案内が一致する", checkUnnamedRowInstructions)),
  whenPharmacy(collected("用法・期間を再確認の追加指示は開いて直すと反映できる", checkCourseReviewReapply)),
  whenPharmacy(collected("混合番号のない行指定と剤指定で原料を直し、元の指示と行へ戻る", checkUnnumberedMixtures)),
  whenPharmacy(collected("構成の不一致、失効、別剤、解除候補を番号のない混合に広げない", checkUnnumberedBoundaries)),
  whenPharmacy(collected("番号付き混合と行指定の混合で同じ薬を別の組に使う場合は両方を示す", checkNumberedOverlap)),
  whenPharmacy(collected("剤の一部を明記した外用混合は構成薬だけで重複を調べ、剤全体に広げない", checkPartialTopicalOverlap)),
  whenPharmacy(collected("仕上がりが1容器分なら容器ごとの量を未入力と扱わない", checkContainerFinish)),
  whenPharmacy(collected("解除後に残る指示同士の部分重複を入力中から示す", checkPendingOverlap)),
  whenPharmacy(collected("指示の全対象が同じでも別包を除いた組み合わせが重なれば確認を促す", checkSeparateOverlap)),
  whenPharmacy(collected("別包を除くと1薬の指示は順序にかかわらず他の混合の訂正を妨げない", checkSingleDrugWithSeparatePack)),
  whenPharmacy(collected("同じ組み合わせに別包を添えた指示を重複と扱わない", checkSeparateMatches)),
  whenPharmacy(collected("対象を外す前に編集中の配合量と役割を示し、選び直しと取消で保持する", checkMixtureRemoval)),
  whenPharmacy(collected("同じ行を含む別の混合は入力と保存前の両方で組み合わせを確認する", checkOverlappingMixtures)),
  whenPharmacy(collected("同じ構成や異なる期間・時点の混合と、同時に適用される別の混合を区別する", checkMixtureScopes)),
  whenPharmacy(collected("登録前の表から元の原料を直す", checkMixtureReview)),
  ...["actor", "version", "levelBefore", "levelAfter"].map(change =>
    whenPharmacy(collected("確認中の変更で原料の訂正先を無効にする " + change, () => checkMixtureReview(change)))),
  whenPharmacy(collected("3薬のうち1薬を移動・削除した後に戻し、日数変更で旧比率を現行扱いしない", checkMixtureUndo)),
];
