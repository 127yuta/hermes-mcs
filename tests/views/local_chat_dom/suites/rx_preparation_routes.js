"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("../runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const item = (kind, number, value, scope = "line") => ({
  kind, value, targets: [{scope, number}], status: "confirmed", origin: {kind: "manual"},
});
const powder = (line_no, amount) => ({line_no, product_quantity: {amount, unit: "g", basis: "product", meaning: "day"}});
const inject = (rp_no, route) => rxElectronicLine("合成注射薬" + rp_no, {
  rp_no, form: "5", route, drug_code: "61000000" + rp_no, unit: "管", administration: "合成指示",
  entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1},
});

async function withEditor(lines, check) {
  const h = rxWorkspaceHarness({pharmacist: true});
  const record = rxPreviousRecord({lines, rp_numbers: lines.map(line => line.rp_no), prep_groups: [], mixes: [],
    period_confirmed_at: null});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const set = (name, value) => {
      const input = field(name);
      assert.ok(input, name);
      if (input.tagName === "select") assert.ok(input.options.some(option => option.value === value), name);
      input.value = value;
      input.onchange?.();
    };
    const edit = (instruction, mode = "edit") => {
      grid.loadInstructions([instruction], {mode});
      grid.openInstruction(instruction.kind, null, grid.instructions[0]);
    };
    const select = (number, checked = true) => {
      const input = editor.querySelectorAll('[name="ix_target"]')[number - 1];
      input.checked = checked;
      input.dispatchEvent({type: "change", bubbles: true});
    };
    const apply = (message, focus) => {
      button(editor, "指示を反映").click();
      if (!message) return assert.ok(editor.hidden, content(editor).slice(-200));
      assert.ok(!editor.hidden, "an invalid instruction must remain in the editor");
      assert.match(content(editor), message);
      assert.equal(document.activeElement?.name, "ix_" + focus);
      const target = document.activeElement, hint = target.parentNode.querySelector(".field-problem");
      assert.match(hint.textContent, message);
      assert.equal(target.getAttribute("aria-invalid"), "true");
      assert.ok(target.getAttribute("aria-describedby").split(" ").includes(hint.id));
      assert.equal(editor.querySelectorAll(".field-problem").length, 1);
    };
    const collect = () => JSON.parse(JSON.stringify(grid.collectInstructions()));
    check({grid, editor, edit, apply, select, set, field, collect});
  } finally {form.remove(); h.restore();}
}

async function checkPowderScopeExpansion() {
  const lines = ["合成散剤A", "合成散剤B"].map((name, i) =>
    rxElectronicLine(name, {unit: "g", drug_code: "69000000" + (i + 1)}));
  await withEditor(lines, ({edit, apply, select, set, field, collect}) => {
    const original = item("powder_liquid_mix", 1, {dosage_form: "powder", components: [powder(1, "1/2")]});
    edit(original);
    set("scope", "rp");
    select(1);
    assert.equal(field("line_2_product_quantity_amount").value, "");
    apply(/製剤量か原薬量/, "line_2_product_quantity_amount");
    assert.deepEqual(collect(), [original]);
    assert.equal(field("line_1_product_quantity_amount").value, "1/2");
    set("line_2_product_quantity_amount", "１／３");
    set("line_2_product_quantity_unit", "g");
    set("line_2_product_quantity_meaning", "day");
    apply();
    assert.deepEqual(collect(), [item("powder_liquid_mix", 1,
      {dosage_form: "powder", components: [powder(1, "1/2"), powder(2, "1/3")]}, "rp")]);

    // Only a retained, unchanged scope and dose can keep a historical omission.
    const partial = item("powder_liquid_mix", 1, original.value, "rp");
    edit(partial);
    apply();
    assert.deepEqual(collect(), [partial]);
    edit(partial);
    set("line_1_product_quantity_amount", "3/4");
    apply(/製剤量か原薬量/, "line_2_product_quantity_amount");
    set("line_1_product_quantity_amount", "1/2");
    set("starts_on", "2026-11-24");
    apply(/製剤量か原薬量/, "line_2_product_quantity_amount");
    set("starts_on", "");
    apply();
    edit(partial, "copy");
    set("status", "confirmed");
    apply(/製剤量か原薬量/, "line_2_product_quantity_amount");
  });
}

async function checkInjectionTargetsAndRoutes() {
  const lines = [inject(1, "continuous_iv"), inject(2, "continuous_sc"), rxElectronicLine("合成内服", {rp_no: 3})];
  await withEditor(lines, ({edit, apply, field, set, collect}) => {
    const quantity = (amount, meaning) => ({amount, unit: "mL", meaning, basis: "product"});
    const supply = {count: 2, unit: "本", per_unit: quantity("1", "total"), total_quantity: quantity("1", "total")};
    const original = item("injection", 1, {route: "continuous_iv", technique: "continuous", dispensed_units: supply});
    edit(original);
    assert.equal(field("inj_supply_per_unit_meaning").value, "total");
    apply(/1容器分/, "inj_supply_per_unit_meaning");
    assert.deepEqual(collect(), [original]);
    set("inj_supply_per_unit_meaning", "container");
    apply(/交付総量/, "inj_supply_total_quantity_amount");
    set("inj_supply_per_unit_amount", "１／２");
    set("inj_supply_total_quantity_unit", "mg");
    apply(/単位/, "inj_supply_total_quantity_amount");
    set("inj_supply_total_quantity_unit", "mL");
    set("inj_supply_per_unit_basis", "potency");
    apply(/量の基準/, "inj_supply_total_quantity_amount");
    set("inj_supply_per_unit_basis", "product");
    apply();
    const corrected = collect()[0];
    assert.deepEqual(corrected.value.dispensed_units, {...supply, per_unit: quantity("1/2", "container")});
    edit(corrected);
    assert.equal(field("inj_supply_per_unit_meaning"), null);
    set("inj_supply_per_unit_amount", "0.5");
    apply();
    assert.equal(collect()[0].value.dispensed_units.per_unit.meaning, "container");
    edit(original);
    for (const key of ["amount", "unit", "basis", "meaning"]) set("inj_supply_per_unit_" + key, "");
    apply();
    assert.deepEqual(collect()[0].value.dispensed_units, {count: 2, unit: "本", total_quantity: supply.total_quantity});
  });
  await withEditor(lines, ({edit, apply, select, set, collect}) => {
    for (const [kind, routeField, fields] of [
      ["continuous_infusion", "cont_route", {rate: {amount: "0.05", numerator_unit: "mL", time_unit: "hour"}}],
      ["narcotic_pca", "pca_route", {narcotic_status: "narcotic", pca_status: "disabled",
        delivery_form: {container: "bag", recipient: "unknown"}, confirmation: {status: "unconfirmed"}}],
      ["injection", "inj_route", {technique: "continuous"}],
    ]) {
      const original = item(kind, 1, {...fields, route: "continuous_iv"});
      edit(original);
      set(routeField, "continuous_sc");
      apply(/投与経路が異なります/, routeField);
      assert.deepEqual(collect(), [original]);
      set(routeField, "continuous_iv");
      select(2);
      apply(/投与経路が異なります/, routeField);
      select(2, false);
      select(3);
      apply(/注射の薬/, "scope");
      select(3, false);
      if (kind === "continuous_infusion") {
        apply(/流量を入力/, "rate_amount");
        set("rate_amount", fields.rate.amount);
        set("rate_numerator_unit", fields.rate.numerator_unit);
        set("rate_time_unit", fields.rate.time_unit);
      }
      apply();
      assert.deepEqual(collect(), [original]);
    }
  });
}

async function checkInjectionCorrectionAndReconfirmation() {
  await withEditor([inject(1, "continuous_iv"), inject(2, "")], ({edit, apply, select, set, collect}) => {
    // An old mismatch is editable. Correcting it must not overwrite the line's route.
    const previous = item("injection", 1, {route: "continuous_sc", technique: "continuous"});
    edit(previous);
    apply(/投与経路が異なります/, "inj_route");
    set("inj_route", "continuous_iv");
    apply();
    assert.equal(collect()[0].value.route, "continuous_iv");

    const pca = item("narcotic_pca", 1, {route: "continuous_iv", narcotic_status: "narcotic", pca_status: "disabled",
      delivery_form: {container: "bag", recipient: "pharmacy_to_nurse", prescriber_order_confirmed: true},
      confirmation: {status: "confirmed", confirmed_by: 1, evidence_version: "合成版", evidence_date: "2026-11-19"}});
    // A prior incomplete confirmation can be viewed and corrected, but cannot be renewed as-is.
    edit(pca);
    set("confirm_status", "confirmed");
    apply(/適用日時/, "pca_applied_at");
    set("pca_applied_at", "2026-11-19T10:00");
    apply(/確認状態を選び直し/, "confirm_status");
    set("confirm_status", "confirmed");
    apply(/医師指示/, "delivery_prescriber_order_confirmed");
    set("delivery_prescriber_order_confirmed", "true");
    apply(/機器の種類/, "pca_device_kind");
    set("pca_device_kind", "合成ポンプ");
    apply(/基礎流量/, "basal_amount");
    set("basal_amount", "0.5");
    set("basal_numerator_unit", "mL");
    set("basal_time_unit", "hour");
    apply(/濃度/, "conc_numerator_amount");
    assert.deepEqual(collect(), [pca]);
    set("confirm_status", "unconfirmed");
    apply();
    assert.equal(collect()[0].value.confirmation.status, "unconfirmed");
    assert.ok(!Object.hasOwn(collect()[0].value, "concentration"));

    Object.assign(pca.value, {applied_at: "2026-11-19T10:00", device_kind: "合成ポンプ",
      basal_rate: {amount: "0.5", numerator_unit: "mL", time_unit: "hour"},
      concentration: {numerator_amount: "1", numerator_unit: "mg", denominator_amount: "2", denominator_unit: "mL"}});
    edit(pca);
    select(2);
    apply(/確認状態を選び直し/, "confirm_status");
    assert.deepEqual(collect(), [pca]);
    set("confirm_status", "unconfirmed");
    apply();
    const updated = collect()[0];
    assert.equal(updated.targets.length, 2);
    assert.equal(updated.value.confirmation.status, "unconfirmed");
    assert.equal(updated.value.confirmation.confirmed_by, undefined);
  });
}

async function checkRestoringMissingComponent() {
  const lines = ["合成散剤A", "合成散剤B"].map((name, i) =>
    rxElectronicLine(name, {unit: "g", drug_code: "69000000" + (i + 1)}));
  await withEditor(lines, ({editor, edit, apply, set, collect}) => {
    const legacy = extra => ({
      ...item("powder_liquid_mix", 1, {dosage_form: "powder", components: [powder(1, "1/2"), ...extra]}),
      targets: [{scope: "line", number: 1}, {scope: "line", number: 2}],
    });
    for (const extra of [[], [{line_no: 2, strength: "合成規格"}]]) {
      const source = legacy(extra);
      edit(source);
      assert.doesNotMatch(content(editor), /元の指示をすべて表示できません/);
      apply(/製剤量か原薬量/, "line_2_product_quantity_amount");
      assert.deepEqual(collect(), [source]);
      set("line_2_product_quantity_amount", "１／３");
      set("line_2_product_quantity_unit", "g");
      set("line_2_product_quantity_meaning", "day");
      apply();
      assert.deepEqual(collect(), [legacy([{...extra[0], ...powder(2, "1/3")}])]);
    }
    const future = legacy([{line_no: 2, future: "合成の未対応項目"}]);
    edit(future);
    set("line_2_product_quantity_amount", "3");
    set("line_2_product_quantity_unit", "g");
    set("line_2_product_quantity_meaning", "day");
    button(editor, "指示を反映").click();
    assert.ok(!editor.hidden);
    assert.match(content(editor), /元の指示をすべて表示できません/);
    assert.deepEqual(collect(), [future]);
  });
}

async function checkDoCourseCorrection() {
  await withEditor([rxElectronicLine("合成散剤", {days: 3, unit: "g"})], ({grid, editor, field, set, apply, collect}) => {
    const old = item("powder_liquid_mix", 1, {dosage_form: "powder", components: [powder(1, "1/2")]});
    const source = {id: 101, version: 4};
    grid.loadInstructions([old], {mode: "copy", source});
    const open = () => grid.openInstruction(old.kind, null, grid.instructions[0]);
    const problems = () => {
      const result = [];
      grid.instructionProblems((_, text) => result.push(text));
      return result;
    };
    open();
    set("status", "confirmed");
    apply();
    assert.deepEqual(collect()[0].origin, {kind: "prescription", ...source});
    const rp = grid.rps()[0];
    for (const [key, next] of [["usage", "合成用法訂正"], ["times", "2"], ["started_on", "2026-12-12"],
      ["ended_on", "2026-12-16"], ["days", "5"]]) {
      const input = rp.inputs[key], original = input.value;
      input.value = next;
      assert.match(problems().join(""), /再確認/, key);
      if (key !== "days") {
        input.value = original;
        assert.deepEqual(problems(), []);
      }
    }
    rp.inputs.days.dispatchEvent({type: "input", bubbles: true});
    assert.match(content(grid.instructionPanel.querySelector(".rx-ix-chip")), /再確認/);
    assert.equal(grid.instructionUnconfirmedForRp(rp), 1);
    assert.match(grid.instructionReviewFields()[0][1], /再確認/);
    open();
    assert.equal(field("status").value, "");
    apply(/状態を選んで/, "status");
    set("status", "confirmed");
    assert.equal(field("line_1_product_quantity_amount").value, "1/2");
    apply();
    assert.deepEqual(collect(), [{...old, origin: {kind: "corrected"}}]);
    assert.deepEqual(problems(), []);
    assert.equal(grid.instructionUnconfirmedForRp(rp), 0);
    grid.rows()[0].more.comment.value = "合成の補足だけ";
    assert.deepEqual(problems(), []);
    grid.openInstruction("processing", grid.rows()[0]);
    const amount = grid.rows()[0].inputs.amount;
    const original = amount.value;
    amount.value = "9";
    apply(/指示の入力中に処方が変わりました。.*「やめる」.*開き直してください/, "scope");
    assert.doesNotMatch(content(editor), /この指示を外す/);
    button(editor, "やめる").click();
    amount.value = original;
    assert.equal(grid.instructions.length, 1);
    grid.rows()[0].inputs.drug_name.value = "別の薬";
    open();
    assert.match(content(editor), /対象の薬・分量・服用時点を原本と照合してください。.*「やめる」で戻り、対象を元に戻します。.*「この指示を外す」を選び、指示を入力し直してください。/);
    assert.doesNotMatch(content(editor), /指示の種類か状態を確認できません/);
    assert.ok(button(editor, "この指示を外す"));
  });
}

async function checkAdmixtureTargets() {
  await withEditor([inject(1, ""), rxElectronicLine("合成内服", {rp_no: 2})], ({edit, apply, select, collect}) => {
    const original = item("injection_mix", 1, {prep_mode: "single_fill", bags: 1, components: [{
      line_no: 1, role: "active", withdraw_volume: {amount: "1", unit: "mL", basis: "product", meaning: "preparation"},
    }]});
    edit(original);
    select(2);
    apply(/2行目は注射ではありません/, "scope");
    assert.deepEqual(collect(), [original]);
    select(2, false);
    apply();
    assert.deepEqual(collect(), [original]);
  });
}

async function checkIndirectPcaMixture() {
  const lines = ["甲", "乙"].map(name => ({...inject(1, "continuous_sc"), drug_name: "合成注" + name,
    mix_no: 1, mixing: true}));
  for (const scope of ["line", "rp"]) {
    const h = rxWorkspaceHarness({pharmacist: true});
    const pca = item("narcotic_pca", 1, {route: "continuous_sc", narcotic_status: "narcotic", pca_status: "disabled",
      device_kind: "合成ポンプ", applied_at: "2026-11-19T10:00",
      basal_rate: {amount: "0.5", numerator_unit: "mL", time_unit: "hour"},
      concentration: {numerator_amount: "1", numerator_unit: "mg", denominator_amount: "2", denominator_unit: "mL"},
      delivery_form: {container: "bag", recipient: "pharmacy_to_nurse", prescriber_order_confirmed: true},
      confirmation: {status: "confirmed", confirmed_by: 1, evidence_version: "合成版", evidence_date: "2026-11-19"}}, scope);
    const rx = rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], instructions: [pca],
      mixes: [{mix_no: 1, rp_no: 1, ratio_text: "1:2", note: ""}]});
    const form = h.run("rxForm")(1, rx, () => {});
    document.body.append(form);
    try {
      await settle();
      const grid = form.grid, mix = grid.prep.mixes[0];
      const status = () => grid.collectInstructions()[0].value.confirmation.status;
      mix.note = "合成追記";
      assert.equal(status(), "confirmed");
      mix.ratio_text = "2:1";
      grid.drawInstructions();
      assert.equal(status(), "unconfirmed");
      assert.match(content(grid.instructionTarget(1)), /関連する注射指示を再確認/);
      mix.ratio_text = "1:2";
      assert.equal(status(), "confirmed");
      grid.rows()[1].line.mix_no = null;
      assert.equal(status(), "unconfirmed");
    } finally {form.remove(); h.restore();}
  }
}

module.exports = [
  whenPharmacy(collected("x12 checkIndirectPcaMixture", checkIndirectPcaMixture)),
  whenPharmacy(collected("x08 checkRestoringMissingComponent", checkRestoringMissingComponent)),
  whenPharmacy(collected("x03_x15 checkDoCourseCorrection", checkDoCourseCorrection)),
  whenPharmacy(collected("x10 checkAdmixtureTargets", checkAdmixtureTargets)),
  whenPharmacy(collected("x08 checkPowderScopeExpansion", checkPowderScopeExpansion)),
  whenPharmacy(collected("x09_x12 checkInjectionTargetsAndRoutes", checkInjectionTargetsAndRoutes)),
  whenPharmacy(collected("x09_x12 checkInjectionCorrectionAndReconfirmation", checkInjectionCorrectionAndReconfirmation)),
];
