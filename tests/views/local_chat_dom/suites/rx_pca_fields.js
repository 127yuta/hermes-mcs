"use strict";
const assert = require("node:assert/strict");
const {button, content, document, settle} = require("../runtime");
const {rxElectronicLine, rxPreviousRecord, rxWorkspaceHarness} = require("../rx_support");
const {collected, whenPharmacy} = require("../registry");

const example = {
  route: "continuous_sc", narcotic_status: "narcotic", device_kind: "合成機器", applied_at: "2026-12-01T17:00:05+09:00",
  basal_rate: {amount: "0.25", numerator_unit: "mL", time_unit: "hour"},
  concentration: {numerator_amount: "1.2", numerator_unit: "mg", denominator_amount: "5", denominator_unit: "mL"},
  pca_status: "enabled", bolus: {amount: "0.02", unit: "mL", basis: "product"}, lockout_minutes: 15,
  hourly_limit: {window_hours: 2, max_boluses: 3, max_amount: {amount: "0.1", unit: "mL", basis: "product", meaning: "total"}},
  delivery_form: {container: "tamper_evident_pump", recipient: "patient_or_family", tamper_evident_checked: true, flow_lock_checked: true},
  confirmation: {status: "confirmed", confirmed_by: 1, evidence_version: "合成第1版", evidence_date: "2026-12-01"},
};

async function withEditor(check, pharmacist = true) {
  const h = rxWorkspaceHarness({pharmacist});
  const lines = [1, 2].map(i => rxElectronicLine("合成注射薬" + i, {
    form: "5", drug_code: "61000000" + i, amount: "8", unit: "管", route: "continuous_sc",
    administration: "合成指示", entry: {name: "合成注射用法", code: "3071000000000011", per_day: 1},
  }));
  const record = rxPreviousRecord({lines, rp_numbers: [1, 1], prep_groups: [], mixes: [], period_confirmed_at: null});
  const form = h.run("rxForm")(1, record, () => {});
  document.body.append(form);
  try {
    await settle();
    const grid = form.grid, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
    const field = name => editor.querySelector('[name="ix_' + name + '"]');
    const set = (name, input) => {
      const control = field(name);
      if (control.tagName === "select") assert.ok(control.options.some(option => option.value === input), name);
      control.value = input;
      control.onchange?.();
    };
    const open = () => grid.openInstruction("narcotic_pca", null, grid.instructions[0]);
    const edit = (overrides = {}, mode = "edit") => {
      grid.loadInstructions([{kind: "narcotic_pca", status: "confirmed", origin: {kind: "manual"},
        targets: [{scope: "line", number: 1}], value: {...example, ...overrides}}], {mode, source: record});
      open();
    };
    const apply = (name, reason) => {
      button(editor, "指示を反映").click();
      if (!name) return assert.ok(editor.hidden, content(editor).slice(-200));
      assert.equal(editor.hidden, false);
      assert.equal(document.activeElement?.name, "ix_" + name);
      assert.match(field(name).parentNode.querySelector(".field-problem").textContent, reason);
    };
    const current = () => JSON.parse(JSON.stringify(grid.collectInstructions()[0].value));
    const restore = () => button(editor, "切替前の入力を戻す");
    await check({form, h, editor, field, set, open, edit, apply, current, restore});
  } finally {form.remove(); h.restore();}
}

async function checkPcaSubmission() {
  for (const choice of ["disabled", "unknown"]) await withEditor(async ({form, h, edit, set, editor, apply, open, field, current, restore}) => {
    edit();
    assert.match(content(field("basal_amount").closest("fieldset").querySelector("legend")), /基礎流量\s*0\.25mL\/時間/);
    assert.match(content(field("conc_numerator_amount").closest("details").querySelector("summary")), /1\.2mg\/5mL/);
    assert.match(content(editor), /前回の記録.*薬剤師確認済み.*合成第1版/);
    set("pca_pca_status", choice);
    assert.match(content(editor), /追加1回量・ロックアウト時間・上限は反映しません/);
    assert.equal(field("pca_bolus_amount").value, "");
    assert.equal(field("limit_window_hours").closest("details").hidden, true);
    assert.equal(field("basal_amount").value, "0.25");
    apply("confirm_status", /確認状態を選び直し/);
    assert.deepEqual(current(), example);
    set("confirm_status", "unconfirmed");
    apply();
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.updated().length, 1);
    const [item] = h.updated()[0][1].values.instructions;
    assert.equal(item.value.pca_status, choice);
    for (const key of ["bolus", "lockout_minutes", "hourly_limit"]) assert.ok(!Object.hasOwn(item.value, key));
    assert.equal(item.value.applied_at, example.applied_at);
    assert.deepEqual(item.value.basal_rate, example.basal_rate);
    assert.deepEqual(item.value.concentration, example.concentration);
    assert.equal(item.value.confirmation.status, "unconfirmed");
    assert.ok(!Object.hasOwn(item.value.confirmation, "confirmed_by"));
    open();
    set("pca_pca_status", "enabled");
    assert.ok(restore().hidden);
    assert.equal(field("pca_bolus_amount").value, "");
  });
}

async function checkPcaDraft() {
  await withEditor(({edit, set, editor, apply, open, field, current, restore}) => {
    edit();
    set("pca_bolus_amount", "0.03");
    set("pca_pca_status", "disabled");
    set("pca_pca_status", "unknown");
    set("pca_pca_status", "enabled");
    assert.equal(restore().hidden, false);
    assert.match(content(editor), /切替前.*0\.03mL/);
    assert.match(content(editor), /ロックアウト 15分.*対象時間 2時間.*上限 3回.*上限量.*0\.1mL/);
    assert.equal(field("pca_bolus_amount").value, "");
    restore().click();
    assert.equal(document.activeElement, field("pca_bolus_amount"));
    assert.equal(field("pca_bolus_amount").value, "0.03");
    assert.equal(field("pca_lockout_minutes").value, "15");
    assert.equal(field("limit_max_amount_amount").value, "0.1");
    assert.equal(field("basal_amount").value, "0.25");
    assert.ok(restore().hidden);
    apply("confirm_status", /選び直し/);
    set("confirm_status", "unconfirmed");
    apply();
    assert.equal(current().bolus.amount, "0.03");
    assert.deepEqual(current().hourly_limit, example.hourly_limit);
    assert.equal(current().confirmation.status, "unconfirmed");
    open();
    set("pca_bolus_amount", "0.3");
    set("pca_pca_status", "disabled");
    button(editor, "やめる").click();
    open();
    assert.equal(field("pca_bolus_amount").value, "0.03");
    assert.ok(restore().hidden);
    set("pca_pca_status", "disabled");
    set("pca_pca_status", "enabled");
    set("pca_bolus_amount", "0.01");
    assert.ok(restore().hidden);
    assert.equal(field("limit_max_amount_amount").value, "");
    assert.equal(field("pca_lockout_minutes").value, "");
  });
}

async function checkPcaContext() {
  await withEditor(({edit, set, field, restore, editor, current, h, apply}) => {
    for (const [name, next] of [
      ["conc_numerator_amount", "12"], ["conc_denominator_amount", "1"], ["conc_numerator_unit", "μg"],
      ["basal_numerator_unit", "mg"], ["basal_time_unit", "day"], ["evidence_version", "合成第2版"],
      ["pca_device_kind", "合成の交換機器"], ["pca_applied_at", "2026-12-01T18:00"],
    ]) {
      edit({applied_at: "2026-12-01T17:00"});
      set("pca_pca_status", "disabled");
      const old = field(name).value;
      set(name, next);
      set(name, old);
      set("pca_pca_status", "enabled");
      assert.ok(restore().hidden, name);
      assert.equal(field("pca_bolus_amount").value, "", name);
      assert.equal(field("basal_amount").value, "0.25");
    }
    edit();
    set("pca_bolus_unit", "mg");
    for (const name of ["pca_bolus_amount", "pca_bolus_basis", "pca_lockout_minutes", "limit_window_hours",
      "limit_max_amount_unit", "limit_max_amount_amount"]) assert.equal(field(name).value, "", name);
    assert.equal(field("pca_bolus_unit").value, "mg");
    assert.equal(field("basal_numerator_unit").value, "mL");
    assert.equal(field("basal_amount").value, "0.25");
    edit();
    field("starts_on").value = "2026-12-02";
    field("starts_on").dispatchEvent({type: "change", bubbles: true});
    assert.equal(field("pca_applied_at").value, "");
    assert.equal(field("delivery_tamper_evident_checked").value, "");
    assert.equal(field("pca_bolus_amount").value, "");
    edit();
    set("confirm_status", "confirmed");
    set("pca_device_kind", "合成の交換機器");
    for (const name of ["pca_applied_at", "pca_bolus_amount", "pca_lockout_minutes", "limit_window_hours",
      "delivery_flow_lock_checked", "confirm_status"]) assert.equal(field(name).value, "", name);
    assert.equal(field("pca_applied_at").hidden, false);
    assert.equal(field("pca_applied_at").type, "datetime-local");
    edit();
    set("pca_pca_status", "disabled");
    const second = editor.querySelectorAll('[name="ix_target"]')[1];
    second.checked = true;
    second.dispatchEvent({type: "change", bubbles: true});
    set("pca_pca_status", "enabled");
    assert.ok(restore().hidden);
    assert.equal(field("pca_applied_at").value, "");
    edit();
    set("pca_pca_status", "disabled");
    h.model.actor = 2;
    set("pca_pca_status", "enabled");
    assert.ok(restore().hidden);
    apply("scope", /処方が変わり/);
    assert.deepEqual(current(), example);
  });
}

async function checkPcaDelivery() {
  await withEditor(({edit, field, set, editor, apply, current}) => {
    edit();
    set("delivery_recipient", "nurse_proxy");
    assert.match(content(editor), /本人依頼と医師指示/);
    for (const key of ["flow_lock_checked", "tamper_evident_checked"]) {
      assert.equal(field("delivery_" + key).value, "");
      assert.equal(field("delivery_" + key).closest("details").open, false);
    }
    assert.ok(!field("delivery_patient_request_confirmed").closest("details"));
    set("confirm_status", "confirmed");
    apply("delivery_patient_request_confirmed", /本人依頼/);
    set("delivery_patient_request_confirmed", "true");
    apply("delivery_prescriber_order_confirmed", /医師指示/);
    set("delivery_prescriber_order_confirmed", "true");
    set("delivery_recipient", "pharmacy_to_nurse");
    assert.equal(field("delivery_prescriber_order_confirmed").value, "");
    assert.equal(field("confirm_status").value, "");
    set("confirm_status", "confirmed");
    apply("delivery_prescriber_order_confirmed", /医師指示/);
    set("delivery_recipient", "unknown");
    set("confirm_status", "confirmed");
    apply("delivery_recipient", /交付先/);
    set("delivery_recipient", "patient_or_family");
    set("delivery_container", "bag");
    set("confirm_status", "confirmed");
    apply("delivery_container", /改ざん防止ポンプ/);
    set("delivery_container", "tamper_evident_pump");
    set("delivery_tamper_evident_checked", "true");
    set("confirm_status", "confirmed");
    apply("delivery_flow_lock_checked", /流量固定/);
    set("confirm_status", "unconfirmed");
    apply();
    assert.deepEqual(current().delivery_form, {container: "tamper_evident_pump", recipient: "patient_or_family", tamper_evident_checked: true});
    assert.equal(current().confirmation.status, "unconfirmed");
    edit({delivery_form: {...example.delivery_form, prescriber_order_confirmed: false}});
    assert.equal(field("delivery_prescriber_order_confirmed").closest("details").open, true);
    apply();
    assert.equal(current().delivery_form.prescriber_order_confirmed, false);
  });
}

async function checkPcaLimitsAndCopy() {
  await withEditor(({edit, set, apply, field, current}) => {
    edit();
    set("pca_bolus_amount", ".2");
    set("confirm_status", "unconfirmed");
    apply("pca_bolus_amount", /先頭の0/);
    set("pca_bolus_amount", "0.2");
    set("limit_max_boluses", "");
    set("confirm_status", "confirmed");
    apply("limit_max_amount_amount", /上限量を超え/);
    set("pca_lockout_minutes", "");
    set("confirm_status", "unconfirmed");
    apply("pca_lockout_minutes", /ロックアウト/);
    edit({basal_rate: {...example.basal_rate, per_kg: true}});
    set("confirm_status", "confirmed");
    apply("basal_weight_kg", /体重/);
    set("confirm_status", "unconfirmed");
    apply();
    assert.equal(current().basal_rate.weight_kg, undefined);
    edit({}, "copy");
    assert.equal(field("status").value, "");
    set("status", "confirmed");
    assert.equal(field("confirm_status").value, "unconfirmed");
    for (const key of ["pca_applied_at", "delivery_flow_lock_checked", "delivery_tamper_evident_checked", "evidence_version"]) {
      assert.equal(field(key).value, "");
    }
  });
  await withEditor(({edit, set, apply, current}) => {
    edit();
    set("confirm_status", "confirmed");
    apply("confirm_status", /薬剤師アカウント/);
    assert.deepEqual(current(), example);
  }, false);
}

module.exports = [checkPcaSubmission, checkPcaDraft, checkPcaContext, checkPcaDelivery, checkPcaLimitsAndCopy]
  .map(check => whenPharmacy(collected("x12 " + check.name, check)));
