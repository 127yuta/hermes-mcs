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

async function checkPumpTargets() {
  await withEditor(({edit, set, field, editor, current, restore, open}) => {
    const toggle = input => {
      input.focus();
      input.checked = !input.checked;
      input.dispatchEvent({type: "change", bubbles: true});
      assert.equal(document.activeElement, input);
    };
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

async function checkInfusionCopy() {
  await withEditor(async ({h, record}) => {
    const previous = {...record, effective_source_id: 21, instructions: [order("narcotic_pca", example), flow]};
    const before = JSON.stringify(previous);
    const {lines, prescription_id: id, version, issued_on, ...header} = previous;
    const source = {...header, prescription_id: id, version, issued_on, drug_count: lines.length, rp_count: 1};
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
        assert.equal(grid.collectInstructions().length, 2);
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
        assert.equal(JSON.stringify(previous), before);
      } finally {box.remove();}
    }
  });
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

module.exports = [checkPcaSubmission, checkPcaDraft, checkPcaContext, checkPcaDelivery, checkPcaLimitsAndCopy,
  checkPumpTargets, checkLinkedSettings, checkInfusionCopy, checkUndatedCopy, checkInfusionEditions]
  .map(check => whenPharmacy(collected("x12 " + check.name, check)));
