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
    await check({form, h, grid, record, editor, field, set, open, edit, apply, current, restore});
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

const order = (kind, value, number = 1) => ({kind, value, status: "confirmed",
  targets: [{scope: "line", number}], origin: {kind: "manual"}});
const flow = order("continuous_infusion", {route: example.route, applied_at: "2026-12-01T18:00:12+09:00",
  rate: {...example.basal_rate, amount: "0.5"}, change_kind: "rate_change"});
const noPump = field => {
  for (const key of ["pca_applied_at", "pca_device_kind", "basal_amount", "conc_numerator_amount", "pca_bolus_amount",
    "pca_bolus_unit", "pca_lockout_minutes", "limit_window_hours", "limit_max_boluses", "limit_max_amount_amount",
    "delivery_tamper_evident_checked", "delivery_flow_lock_checked", "evidence_version", "evidence_date"]) {
    assert.equal(field(key).value, "", key);
  }
};

function toggle(input) {
  input.focus();
  input.checked = !input.checked;
  input.dispatchEvent({type: "change", bubbles: true});
  assert.equal(document.activeElement, input);
}

async function checkContinuousTargets() {
  await withEditor(({grid, field, set, editor, current, apply}) => {
    const original = {...flow.value, concentration: example.concentration, duration: {amount: "1", unit: "hour"}};
    for (const change of [
      () => {const [a, b] = editor.querySelectorAll('[name="ix_target"]'); toggle(b); toggle(a);},
      () => {set("status", "unknown"); toggle(field("timing_evening")); set("status", "confirmed");},
      () => {field("ends_on").value = "2026-12-02"; field("ends_on").dispatchEvent({type: "change", bubbles: true});},
    ]) {
      grid.loadInstructions([order(flow.kind, original)], {mode: "edit"});
      grid.instructionTarget(1).click();
      change();
      for (const key of ["rate_amount", "rate_numerator_unit", "rate_time_unit", "cont_applied_at", "cont_change_kind",
        "conc_numerator_amount", "cont_duration_amount"]) assert.equal(field(key).value, "", key);
      assert.equal(field("cont_applied_at").hidden, false);
      assert.ok(!editor.querySelector(".rx-ix-time"));
      apply("rate_amount", /流量/);
      assert.deepEqual(current(), original);
      set("rate_amount", "2");
      set("rate_numerator_unit", "mg");
      set("rate_time_unit", "day");
      apply();
      assert.deepEqual(current(), {route: example.route, rate: {amount: "2", numerator_unit: "mg", time_unit: "day"}});
    }
  });
}

async function checkIncompletePca() {
  await withEditor(({h, grid, record, edit, field, set, apply, editor, current}) => {
    for (const [delivery_form, missing, reason] of [
      [{recipient: "pharmacy_to_nurse", container: "bag"}, "prescriber_order_confirmed", /医師指示/],
      [{recipient: "nurse_proxy", container: "bag", prescriber_order_confirmed: true}, "patient_request_confirmed", /本人依頼/],
      [{...example.delivery_form, flow_lock_checked: false}, "flow_lock_checked", /流量固定/],
      [{...example.delivery_form, container: "bag"}, "container", /改ざん防止ポンプ/],
    ]) {
      edit({delivery_form});
      const history = content(h.run("rxSummary")({...record, instructions: grid.collectInstructions()}));
      assert.match(history, /薬剤師の再確認/);
      assert.match(history, reason);
      assert.doesNotMatch(history + content(grid.instructionTarget(1)), /薬剤師確認済み/);
      assert.doesNotMatch(content(editor), /元の指示をすべて表示できません/);
      set("confirm_status", "confirmed");
      apply("delivery_" + missing, reason);
      set("delivery_" + missing, missing === "container" ? "tamper_evident_pump" : "true");
      set("confirm_status", "unconfirmed");
      apply();
      assert.equal(current().confirmation.status, "unconfirmed");
      assert.equal(current().delivery_form[missing], missing === "container" ? "tamper_evident_pump" : true);
    }
    edit({delivery_form: undefined});
    set("confirm_status", "unconfirmed");
    apply("delivery_container", /容器/);
    set("delivery_container", "bag");
    apply("delivery_recipient", /交付先/);
    set("delivery_recipient", "pharmacy_to_nurse");
    apply();
    assert.deepEqual(current().delivery_form, {container: "bag", recipient: "pharmacy_to_nurse"});
    edit({delivery_form: {recipient: "pharmacy_to_nurse", container: "bag", future_field: true}});
    set("confirm_status", "unconfirmed");
    button(editor, "指示を反映").click();
    assert.ok(!editor.hidden);
    assert.match(content(editor), /元の指示をすべて表示できません/);
    assert.equal(current().delivery_form.future_field, true);

    const gaps = {confirmation: {status: "unconfirmed"}, device_kind: undefined, applied_at: undefined, concentration: undefined};
    edit({...gaps, applied_at: example.applied_at});
    set("evidence_version", "合成第2版");
    set("pca_device_kind", "合成機器2");
    assert.equal(field("pca_applied_at").value, "");
    for (const [name, value] of [["pca_device_kind", "合成機器2"], ["pca_applied_at", "2026-12-02T18:00"],
      ["conc_numerator_amount", "2"], ["evidence_version", "合成第2版"]]) {
      edit(gaps);
      set(name, value);
      for (const key of ["pca_bolus_amount", "pca_lockout_minutes", "limit_window_hours", "limit_max_amount_amount",
        "limit_max_boluses", "delivery_flow_lock_checked", "delivery_tamper_evident_checked"]) assert.equal(field(key).value, "", name + " " + key);
      if (name === "conc_numerator_amount") {
        apply("conc_numerator_unit", /成分量の単位/);
        set("conc_numerator_unit", "mg");
        set("conc_denominator_amount", "5");
      }
      apply("pca_bolus_amount", /ボーラス/);
    }
    edit({}, "copy");
    set("status", "confirmed");
    for (const [key, value] of Object.entries({pca_pca_status: "enabled", pca_bolus_amount: "0.03", pca_bolus_unit: "mL",
      pca_bolus_basis: "product", pca_lockout_minutes: "20", pca_applied_at: "2026-12-02T18:00", pca_device_kind: "合成機器2",
      conc_numerator_amount: "2", conc_numerator_unit: "mg", conc_denominator_amount: "1", evidence_version: "合成第2版"})) set(key, value);
    assert.equal(field("pca_bolus_amount").value, "0.03");
    assert.equal(field("pca_lockout_minutes").value, "20");
    assert.equal(field("pca_applied_at").value, "2026-12-02T18:00");
  });
}

async function checkPumpTargets() {
  await withEditor(({edit, set, field, editor, current, restore, open}) => {
    for (const change of [() => toggle(field("timing_evening")),
      () => toggle(editor.querySelectorAll('[name="ix_target"]')[1]), () => set("scope", "rp")]) {
      edit();
      set("confirm_status", "confirmed");
      change();
      noPump(field);
      assert.equal(field("confirm_status").value, "");
      assert.equal(field("pca_applied_at").hidden, false);
      assert.deepEqual(current(), example, "an uncommitted selection cannot overwrite the original");
      button(editor, "やめる").click();
      open();
      assert.equal(field("pca_bolus_amount").value, example.bolus.amount);
      assert.equal(field("pca_device_kind").value, example.device_kind);
    }
    edit();
    set("pca_pca_status", "disabled");
    set("status", "unknown");
    toggle(field("timing_evening"));
    toggle(field("timing_evening"));
    set("status", "confirmed");
    set("pca_pca_status", "enabled");
    assert.ok(restore().hidden);
    noPump(field);
  });
}

async function checkLinkedSettings() {
  await withEditor(({grid, field, set, editor, apply, current, open}) => {
    for (const confirmation of [example.confirmation, {status: "unconfirmed"}]) {
      const pump = order("narcotic_pca", {...example, confirmation});
      const before = JSON.stringify(pump);
      for (const [key, input] of [["rate_amount", "0.05"], ["cont_change_kind", "hold"],
        ["cont_change_kind", "pump_change"], ["cont_change_kind", "resume"], ["conc_numerator_amount", "12"]]) {
        grid.loadInstructions([pump, {...flow, value: {...flow.value, concentration: example.concentration}}], {mode: "edit"});
        grid.instructionTarget(2).click();
        set(key, input);
        apply();
        assert.deepEqual(current(), {confirmation: {status: "unconfirmed"}});
        assert.match(content(grid.instructionTarget(1)), /関連する注射指示を再確認/);
        assert.doesNotMatch(grid.instructionReviewFields()[0][1], /0\.02mL|合成機器|薬剤師確認済み/);
        open();
        assert.equal(document.activeElement, field("confirm_status"));
        noPump(field);
        assert.equal(field("pca_pca_status").value, "");
        button(editor, "やめる").click();
        assert.equal(JSON.stringify(pump), before);
      }
      grid.loadInstructions([pump, {...flow, targets: [{scope: "line", number: 2}]}], {mode: "edit"});
      grid.instructionTarget(2).click();
      set("cont_change_kind", "pump_change");
      apply();
      assert.deepEqual(current(), pump.value, "a different line in the same RP is not the same pump");
    }
  });
}

async function withInfusionCopy(instructions, check, {repeatDrug = false, rows} = {}) {
  await withEditor(async ({h, record}) => {
    const previous = {...record, effective_source_id: 21, instructions};
    if (repeatDrug) previous.lines = [record.lines[0], structuredClone(record.lines[0])];
    if (rows) {
      previous.lines = rows;
      previous.rp_numbers = rows.map(row => row.rp_no);
    }
    const before = JSON.stringify(previous);
    const {lines, prescription_id: id, version, issued_on, ...header} = previous;
    const source = {...header, prescription_id: id, version, issued_on, drug_count: lines.length, rp_count: new Set(previous.rp_numbers).size};
    h.answers["hc/pharmacy/prescriptions"] = params => ({previous: [source], items: params.id ? [previous] : [], more: false});
    for (const history of [false, true]) {
      const box = history ? h.run("rxDraftFrom")(previous, () => {}) : h.run("rxForm")(1, null, () => {}, {doFrom: source});
      document.body.append(box);
      try {
        if (history) {
          assert.match(content(box), /持続注射と麻薬PCAの設定は写さず/);
          await button(box, "下書きを作る").onclick();
        }
        await settle();
        const form = history ? box.querySelector("form") : box;
        const {grid} = form, editor = grid.instructionPanel.querySelector(".rx-instruction-editor");
        const field = name => editor.querySelector('[name="ix_' + name + '"]');
        assert.equal(grid.collectInstructions().length, instructions.length);
        await check({h, history, form, grid, editor, field, id, version});
        assert.equal(JSON.stringify(previous), before);
      } finally {box.remove();}
    }
  });
}

async function checkInfusionCopy() {
  await withInfusionCopy([order("narcotic_pca", example), flow], async ({h, history, form, grid, editor, field, id, version}) => {
    for (const [i, item] of grid.collectInstructions().entries()) {
      assert.equal(item.status, "unknown");
      assert.ok(!item.value);
      assert.deepEqual({...item.origin}, {kind: "prescription", id, version});
      grid.instructionTarget(i + 1).click();
      const reference = content(editor.querySelector(".rx-prior-infusion"));
      assert.match(reference, /前回の指示（参考）.*処方ID 7 第3版.*1行目 合成注射薬1/s);
      assert.match(reference, i ? /18:00:12\+09:00.*流量変更/s : /基礎 0\.25mL\/時間.*追加1回量 製剤量 0\.02mL/s);
      assert.equal(field("status").value, "");
      field("status").value = "confirmed";
      field("status").onchange();
      if (i) {
        for (const key of ["cont_applied_at", "cont_change_kind", "rate_amount"]) assert.equal(field(key).value, "");
      } else {
        noPump(field);
        assert.equal(field("confirm_status").value, "unconfirmed");
      }
      field("status").value = "unknown";
      field("status").onchange();
      button(editor, "指示を反映").click();
      assert.ok(editor.hidden);
    }
    assert.ok(grid.collectInstructions().every(item => !item.value));
    if (!history) {
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      await button(form, "同じ内容").onclick();
      await settle();
      assert.equal(h.created().length, 1);
      const payload = h.created()[0][1];
      assert.equal(payload.expected_source_version, version);
      assert.equal(payload.values.instructions.length, 2);
      for (const item of payload.values.instructions) {
        assert.equal(item.status, "unknown");
        assert.ok(!item.value && !item._priorInfusion);
      }
      assert.match(JSON.stringify(h.reviews.at(-1).fields), /前回の指示（参考）.*合成機器/);
    }
  });
}

async function checkSameTargetCopy() {
  const resume = order(flow.kind, {...flow.value, change_kind: "resume", applied_at: "2026-12-01T19:30:15+09:00"});
  for (const clear of [false, true]) await withInfusionCopy([flow, resume], async ({h, history, form, grid, editor, field, version}) => {
    const set = (key, value) => {field(key).value = value; field(key).onchange?.();};
    const apply = () => button(editor, "指示を反映").click();
    for (let i = 1; i <= 2; i++) {
      grid.instructionTarget(clear ? 1 : i).click();
      assert.match(content(editor.querySelector(".rx-prior-infusion")), i === 1 ? /流量変更/ : /再開/);
      if (clear) {button(editor, "この指示を外す").click(); continue;}
      set("status", "unknown");
      apply();
      if (i === 2) {
        assert.equal(document.activeElement, field("status"));
        assert.match(content(editor), /追加指示1.*不明.*重複/);
        assert.equal(grid.collectInstructions().length, 2);
        set("status", "none");
        apply();
        assert.equal(document.activeElement, field("status"));
        assert.match(content(editor), /追加指示1.*指示なし.*重複/);
        assert.ok(grid.instructions[1]._needsReconfirm);
        set("status", "confirmed");
        for (const [key, value] of Object.entries({cont_route: "continuous_sc", cont_applied_at: "2026-12-20T10:15",
          cont_change_kind: "initial", rate_amount: "0.4", rate_numerator_unit: "mL", rate_time_unit: "hour"})) set(key, value);
        apply();
      }
      assert.ok(editor.hidden);
    }
    h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
    const count = h.created().length;
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.created().length, count + 1);
    const payload = h.created().at(-1)[1];
    assert.equal(payload.expected_source_version, version);
    assert.equal(Boolean(payload.expected_previous_key), !history);
    const written = JSON.parse(JSON.stringify(payload.values.instructions));
    if (clear) return assert.deepEqual(written, []);
    assert.deepEqual(written.map(item => item.origin), [{kind: "corrected"}, {kind: "corrected"}]);
    assert.equal(written[0].status, "unknown");
    assert.ok(!written[0].value);
    assert.equal(written[1].value.applied_at, "2026-12-20T10:15");
    assert.equal(written[1].value.rate.amount, "0.4");
  });
}

async function checkCopiedInfusionRows() {
  const later = order(flow.kind, {...flow.value, applied_at: "2026-12-01T19:30:15+09:00"}, 2);
  const dated = {kind: flow.kind, targets: flow.targets, status: "unknown", origin: {kind: "manual"},
    starts_on: "2026-12-01", ends_on: "2026-12-04"};
  for (const repeatDrug of [true, false]) {
    await withInfusionCopy([repeatDrug ? flow : dated, later], async ({h, form, grid, editor, field, history, id, version}) => {
      for (const number of [2, 1]) {
        grid.instructionTarget(number).click();
        assert.equal(field("status").value, "");
        assert.equal(field("starts_on").value, "");
        assert.equal(field("ends_on").value, "");
        const prior = content(editor.querySelector(".rx-prior-infusion"));
        assert.match(prior, number === 2 ? /19:30:15/ : repeatDrug ? /18:00:12/ : /適用開始 2026-12-01.*適用終了 2026-12-04/s);
        field("status").value = "unknown";
        field("status").onchange();
        button(editor, "指示を反映").click();
        assert.ok(editor.hidden);
      }
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      const count = h.created().length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().length, count + 1);
      const payload = h.created().at(-1)[1];
      assert.equal(payload.values.copied_from, id);
      assert.equal(payload.expected_source_version, version);
      assert.equal(Boolean(payload.expected_previous_key), !history);
      assert.deepEqual(payload.values.instructions, [1, 2].map(number => ({
        kind: flow.kind, status: "unknown", targets: [{scope: "line", number}],
        origin: repeatDrug || number === 1 ? {kind: "corrected"} : {kind: "prescription", id, version},
      })));
    }, {repeatDrug});
  }
  await withEditor(async ({grid, h, form}) => {
    const unknown = {kind: flow.kind, targets: flow.targets, status: "unknown", origin: {kind: "manual"}};
    grid.loadInstructions([unknown, {...unknown, status: "none"}], {mode: "edit"});
    const problem = h.run("rxProblems")(form).find(issue => issue.input === grid.instructionTarget(2));
    assert.match(problem.text, /追加指示1.*指示なし.*重複/);
    await form.onsubmit({preventDefault() {}});
    await settle();
    assert.equal(h.posts.length, 0);
    grid.loadInstructions([unknown, {...unknown, timings: ["evening"]}], {mode: "edit"});
    assert.ok(!h.run("rxProblems")(form).some(issue => issue.text.includes("重複")));
  });
}

async function checkCopiedInfusionMatches() {
  const line = (amount, drug = "合成注射薬A", usage = "用法A", rp_no = 1) => rxElectronicLine(drug, {
    form: "5", unit: "管", route: "continuous_sc", amount, usage, rp_no,
  });
  const standard = (amount, standard_unit, conversion = "") => {
    const row = line(amount);
    Object.assign(row.dosage, {standard_unit, conversion});
    return row;
  };
  for (const [first, sibling, unique = false] of [
    [line("1"), line("2")], [line("1"), line("1", "合成注射薬Ａ")], [line("1"), line("1", "合成注射薬A", "用法Ａ", 2)],
    [line("1"), standard("1", "管")], [line("1"), standard("2", "管")],
    [line("1"), {...standard("1", "管"), drug_code: "690000002"}, true],
    [standard("1", "mL", "2"), standard("1", "mg", "2"), true],
  ]) {
    await withInfusionCopy([flow], async ({h, form, grid, editor, field, id, version, history}) => {
      grid.instructionTarget(1).click();
      field("status").value = "unknown";
      field("status").onchange();
      button(editor, "指示を反映").click();
      assert.ok(editor.hidden);
      const retained = {kind: "prescription", id, version};
      const previous = `根拠 前の処方（第${version}版）`;
      if (sibling.dosage.amount === "2") {
        const other = grid.rows()[1];
        assert.deepEqual({...grid.collectInstructions()[0].origin}, retained);
        h.type(form, "1", other.inputs.amount);
        assert.equal(grid.collectInstructions()[0].origin.kind, "corrected");
        assert.doesNotMatch(grid.instructionReviewFields()[0][1], /根拠 前の処方/);
        h.type(form, "2", other.inputs.amount);
        assert.deepEqual({...grid.collectInstructions()[0].origin}, retained);
        assert.ok(grid.instructionReviewFields()[0][1].includes(previous));
        h.type(form, "1", other.inputs.amount);
        grid.instructionTarget(1).click();
        assert.equal(field("status").value, "unknown");
        button(editor, "やめる").click();
        grid.rows()[0].before(other);
      }
      const number = sibling.dosage.amount === "2" ? 2 : 1;
      const origin = unique ? retained : {kind: "corrected"};
      const expected = {kind: flow.kind, status: "unknown", targets: [{scope: "line", number}], origin};
      assert.deepEqual({...grid.displayRx().instructions[0].origin}, origin);
      assert.deepEqual(JSON.parse(JSON.stringify(grid.collectInstructions())), [expected]);
      h.type(form, "2026-12-20", form.querySelector('[name="issued_on"]'));
      const count = h.created().length;
      await form.onsubmit({preventDefault() {}});
      await settle();
      assert.equal(h.created().length, count + 1);
      const payload = h.created().at(-1)[1];
      assert.deepEqual(payload.values.instructions, [expected]);
      const {fields} = h.reviews.at(-1);
      const [, summary] = fields.find(([label]) => label === "追加指示1");
      assert.match(summary, /持続注射.*不明（要確認）/);
      if (unique) assert.ok(summary.includes(previous));
      else assert.doesNotMatch(summary, /根拠 前の処方/);
      assert.ok(fields.find(([label]) => label.includes("写し元"))[1].includes(`処方ID ${id}・第${version}版`));
      assert.deepEqual(payload.values.lines[number === 1 ? 1 : 0].dosage, {...sibling.dosage, amount: "1"});
      assert.equal(payload.values.copied_from, id);
      assert.equal(payload.expected_source_version, version);
      assert.equal(Boolean(payload.expected_previous_key), !history);
    }, {rows: [first, sibling]});
  }
}

async function checkUndatedCopy() {
  await withEditor(({grid, record, set, apply, open}) => {
    const source = {id: record.prescription_id, version: record.version};
    const {applied_at, ...value} = example;
    grid.loadInstructions([order("narcotic_pca", value)], {mode: "copy", source});
    open();
    set("status", "unknown");
    apply();
    const [draft] = grid.collectInstructions();
    assert.equal(draft.origin.kind, "corrected");
    assert.equal(draft.status, "unknown");
    assert.ok(!draft.value);
  });
}

async function checkInfusionEditions() {
  await withEditor(({h, record}) => {
    const at = (change_kind, time, fields = {}) => order("continuous_infusion",
      {...flow.value, applied_at: "2026-12-01T" + time, change_kind, ...fields});
    const missing = order("narcotic_pca", {...example, applied_at: null, lockout_minutes: null, hourly_limit: null,
      basal_rate: {amount: "0.025", numerator_unit: "mg", time_unit: "hour", per_kg: true}});
    const saved = {...record, version: 2, instructions: [flow, order("narcotic_pca", example)]};
    const current = {...record, instructions: [
      at("hold", "18:30:14+09:00"), at("pump_change", "19:00:15+09:00"),
      at("resume", "19:30:16+09:00", {rate: {...flow.value.rate, amount: "0.05"}}),
      at("concentration_change", "19:31:00+09:00", {concentration: {...example.concentration, numerator_amount: "12"}}),
      missing, order("schedule", {pattern: "prn", condition: "合成の頓用条件"}, 2),
      at("initial", "11:11:59Z", {route: "continuous_iv", rate: {amount: "0.25", numerator_unit: "μg", time_unit: "day"}}),
    ], instruction_changes: {drug_timeline: {items: [
      {kind: flow.kind, status: "uncomparable", summary: "流量を比較できません。", before_present: true, after_present: true},
      {kind: flow.kind, status: "different", summary: "変更あり（rate）", changed_axes: ["rate"]},
      {kind: flow.kind, status: "uncomparable", before_present: true, after_present: false},
      {kind: missing.kind, status: "uncomparable", before_present: false, after_present: true, unconfirmed: true},
    ]}}};
    const compare = detail => h.run("rxImpactEvidence")({patient_id: 1, prescription_id: 7, version: 3,
      item: {kind: "visit", saved_version: 2}, detail}, () => {}, () => true, h.run("rxSummary"));
    // The change-impact response keeps the comparison beside both immutable editions.
    const editions = {
      saved: {...saved, instructions: [flow]},
      current: {...record, instructions: [
        order(flow.kind, {...flow.value, rate: {amount: "0.5", numerator_unit: "mg", time_unit: "day"}})]},
      instruction_comparison: {status: "uncomparable", items: [{kind: flow.kind, status: "uncomparable", changed_axes: [],
        uncomparable_axes: ["rate"], previous_positions: [1], current_positions: [1]}]},
    };
    const [original, revised] = compare(editions).querySelector(".rx-change-pair").children;
    assert.match(content(original), /0\.5mL\/時間/);
    assert.doesNotMatch(content(original), /比較不可/);
    assert.match(content(revised), /0\.5mg\/日.*比較不可.*持続注射.*流量.*比較元1行目.*今回1行目/s);
    assert.doesNotMatch(content(revised), /変更あり/);
    assert.doesNotMatch(content(compare({...editions, saved: null})), /比較不可/);
    const later = at("rate_change", "19:30:15+09:00");
    const change = editions.instruction_comparison.items[0];
    const reversed = compare({saved: {...saved, instructions: [flow, later]},
      current: {...record, instructions: [at("rate_change", "19:30:15+09:00", {rate: {...flow.value.rate, amount: "0.4"}}),
        editions.current.instructions[0]]},
      instruction_comparison: {items: [
        {...change, previous_number: 2, current_number: 1, status: "different", changed_axes: ["rate"], uncomparable_axes: []},
        {...change, previous_number: 1, current_number: 2},
      ]}});
    const [changed, uncertain] = reversed.querySelector(".rx-ix-changes-list").children;
    assert.match(content(changed), /変更あり.*比較元1行目.*追加指示2.*今回1行目.*追加指示1.*19:30:15\+09:00/s);
    assert.doesNotMatch(content(changed), /18:00:12|比較不可/);
    assert.match(content(uncertain), /比較不可.*比較元1行目.*追加指示1.*今回1行目.*追加指示2.*18:00:12\+09:00/s);
    assert.doesNotMatch(content(uncertain), /19:30:15|変更あり/);
    const removed = compare({saved: editions.saved, current: {...record, instructions: [], instruction_state: "cleared"},
      instruction_comparison: {items: [{...change, uncomparable_axes: ["presence"], previous_number: 1,
        current_number: null, current_positions: []}]}});
    assert.match(content(removed), /追加指示は解除済み.*比較元1行目.*追加指示1.*18:00:12\+09:00/s);
    assert.doesNotMatch(content(removed), /有無を確認できません|今回1行目/);
    assert.match(content(compare({saved: {...saved, instructions: undefined}, current: record})), /追加指示の有無を確認できません/);
    const snapshots = JSON.stringify({saved, current});
    const pair = compare({saved, current}).querySelector(".rx-change-pair");
    const [older, newer] = pair.children;
    assert.match(content(older), /当時の処方.*第2版.*処方ID 7 第2版/s);
    assert.match(content(newer), /現在の処方.*第3版.*処方ID 7 第3版/s);
    const list = panel => Array.from(panel.querySelector(".rx-ix-summary-list").children, el => el.textContent);
    const oldRows = list(older), rows = list(newer);
    assert.equal(oldRows.length, 2);
    assert.match(oldRows[0], /持続皮下.*流量 0\.5mL\/時間.*18:00:12\+09:00.*流量変更/s);
    assert.match(oldRows[1], /基礎 0\.25mL\/時間.*PCAあり.*追加1回量 製剤量 0\.02mL.*15分.*上限（2時間）.*3回/s);
    assert.doesNotMatch(content(older), /機器変更|再開|0\.05mL/);
    assert.equal(rows.length, 7);
    assert.match(rows[0], /18:30:14\+09:00.*一時中止/);
    assert.match(rows[1], /19:00:15\+09:00.*機器変更/);
    assert.match(rows[2], /0\.05mL\/時間.*19:30:16\+09:00.*再開/s);
    assert.match(rows[3], /濃度変更.*12mg\/5mL/s);
    assert.match(rows[4], /0\.025mg\/kg\/時間.*再確認.*体重の記載がないため、流量を比較できません.*適用時点 未確定/s);
    assert.match(rows[4], /ロックアウト時間 未記載.*追加投与の上限 未記載/s);
    assert.doesNotMatch(rows[4], /薬剤師確認済み|上限なし|頓用/);
    assert.match(rows[5], /2行目 合成注射薬2.*頓用条件/s);
    assert.doesNotMatch(rows[5], /PCA|基礎|追加1回量/);
    assert.match(rows[6], /持続静注.*0\.25μg\/日.*11:11:59Z.*新規開始/s);
    const changes = Array.from(newer.querySelector(".rx-ix-changes-list").children, el => content(el));
    assert.match(changes[0], /比較不可.*流量を比較できません/s);
    assert.doesNotMatch(changes[0], /変更あり/);
    assert.match(changes[1], /変更あり.*持続注射（流量）/s);
    assert.match(changes[2], /比較元の指示/);
    assert.match(changes[3], /要確認.*今回の指示/s);
    assert.doesNotMatch(content(pair), /適用中|次の切替|終了予定|残量|投与済み|undefined/);
    assert.throws(() => compare({saved: current, current}), /処方を照合できません/);
    const history = h.run("rxReadView")({...saved, version: null, instructions: [
      order("narcotic_pca", {...example, pca_status: "unknown", confirmation: {status: "unconfirmed"}})]});
    assert.match(content(history), /処方の版は不明.*PCA不明.*薬剤師未確認/s);
    assert.doesNotMatch(list(history)[0], /追加1回量|ロックアウト時間/);
    assert.equal(JSON.stringify({saved, current}), snapshots);
    assert.equal(h.created().length + h.updated().length, 0);
  });
}

module.exports = [checkPcaSubmission, checkPcaDraft, checkPcaContext, checkPcaDelivery, checkPcaLimitsAndCopy, checkIncompletePca, checkContinuousTargets,
  checkPumpTargets, checkLinkedSettings, checkInfusionCopy, checkSameTargetCopy, checkCopiedInfusionRows, checkCopiedInfusionMatches,
  checkUndatedCopy, checkInfusionEditions]
  .map(check => whenPharmacy(collected("x12 " + check.name, check)));
