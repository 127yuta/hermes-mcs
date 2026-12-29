"use strict";

// Continuous and PCA doses share the rate and concentration formats, not their units or safety gates.
function rxInfusionFields({area, value, kind, section, common, optional, reject, checkInjectionRoute, confirm, checking,
  selected, startsOn, endsOn, scope, selectedTimings, resetInfusion, onTargetsChanged}) {
  const pca = kind === "narcotic_pca", baseKey = pca ? "basal_rate" : "rate";
  area.classList.add("rx-infusion-fields");
  const drug = {mg: "mg", "μg": "μg", g: "g", "単位": "単位"};
  const routes = {...RX_IX_CONT_ROUTES};
  if (pca) delete routes.peripheral_iv_drip;
  const main = common(pca ? "麻薬持続注射" : "持続注射の指示", pca ? "ix_pca_" : "ix_cont_");
  main.pick("route", "投与経路", routes);
  // datetime-local discards an existing UTC offset and can drop seconds.
  const stamped = /(?:Z|[+-]\d{2}:\d{2}|:\d{2}:\d{2})$/.test(value.applied_at || "");
  const applied = main.text("applied_at", "適用日時", 30, stamped ? "text" : "datetime-local");
  const appliedTime = stamped && el("time", value.applied_at.replace("T", " "), "rx-ix-time", {dateTime: value.applied_at});
  if (stamped) {
    applied.hidden = applied.readOnly = true;
    applied.parentNode.append(appliedTime);
  }
  function clearApplied() {
    applied.value = "";
    applied.hidden = applied.readOnly = false;
    applied.type = "datetime-local";
    if (appliedTime) appliedTime.remove();
  }
  const resetNotice = el("p", "", "hc-caution", {role: "status", hidden: true});
  main.block.before(resetNotice);
  const targets = () => ({scope: scope.value, timings: selectedTimings(), rows: selected().map(row => [row.number, row.label]),
    start: startsOn.value, end: endsOn.value});
  let previousTargets = targets();
  function watchTargets(sync) {
    onTargetsChanged(sync);
    for (const input of [startsOn, endsOn]) input.addEventListener("change", sync);
  }
  function targetsChanged() {
    const current = targets();
    const changed = resetInfusion || !rxEqual(current, previousTargets);
    previousTargets = current;
    return changed;
  }
  const rate = section(area, pca ? "基礎流量" : "流量", pca ? "ix_basal_" : "ix_rate_", value[baseKey]);
  rate.decimal("amount", "流量（0を省かず）", false);
  rate.pick("numerator_unit", "単位", {mL: "mL", ...drug});
  rate.pick("time_unit", "時間の単位", RX_IX_TIME_UNITS);
  rate.pick("per_kg", "体重あたりの指定", {true: "あり", false: "なし"});
  rate.decimal("weight_kg", "体重（kg）", false);
  const concentration = section(area, "濃度", "ix_conc_", value.concentration, true);
  concentration.decimal("numerator_amount", "成分量", false);
  concentration.pick("numerator_unit", "成分量の単位", drug);
  concentration.decimal("denominator_amount", "液量（mL）", false);
  const rateText = el("span", "", "rx-infusion-value"), ratio = el("span", "", "rx-infusion-value");
  rate.block.querySelector("legend").append(rateText);
  concentration.root.querySelector("summary").append(ratio);
  const describe = () => {
    const {amount, numerator_unit, time_unit, per_kg, weight_kg} = rate.inputs;
    const r = {amount: amount.value.trim(), numerator_unit: numerator_unit.value, time_unit: time_unit.value,
      per_kg: per_kg.value === "true", weight_kg: weight_kg.value.trim()};
    rateText.textContent = rxInstructionLine(r.amount && r.numerator_unit && r.time_unit && rxInstructionRateLabel(r),
      rxRateNeedsWeight(r) && "体重未記載・流量比較不可");
    const c = concentration.inputs;
    const top = c.numerator_amount.value.trim(), unit = c.numerator_unit.value, bottom = c.denominator_amount.value.trim();
    ratio.textContent = top && unit && bottom ? top + unit + "/" + bottom + "mL" : "";
  };
  describe();
  for (const group of [rate, concentration]) group.block.addEventListener("input", describe);
  const base = () => {
    const out = main.read();
    checkInjectionRoute(main, out);
    optional(out, baseKey, rate, {amount: "流量", numerator_unit: "流量の単位", time_unit: "時間の単位"});
    if (out[baseKey]) {
      const r = out[baseKey];
      if (r.per_kg !== undefined) r.per_kg = r.per_kg === "true";
      if (r.weight_kg && !r.per_kg) reject("体重を使う指示か原本を確認してください。", rate.inputs.per_kg);
    } else if (!pca) reject("流量を入力してください。", rate.inputs.amount);
    optional(out, "concentration", concentration, {numerator_amount: "成分量", numerator_unit: "成分量の単位", denominator_amount: "液量"});
    if (out.concentration) out.concentration.denominator_unit = "mL";
    return out;
  };
  if (!pca) {
    main.pick("mode", "投与方法", {continuous: "持続", intermittent: "間欠"});
    main.pick("change_kind", "変更区分", {initial: "新規開始", rate_change: "流量変更", concentration_change: "濃度変更",
      pump_change: "機器変更", resume: "再開", hold: "一時中止"});
    main.text("target_ingredient", "対象の成分");
    main.text("note", "補足", 200);
    const total = section(area, "液量・薬量・時間", "ix_cont_", value);
    total.quantity("total_volume", "総液量", "mL", "product", "preparation total container");
    total.quantity("total_drug", "総薬量", "mg μg g 単位", "ingredient potency", "preparation total");
    total.quantity("duration", "予定時間", "hour day minute", null, null, false);
    const settings = [...area.querySelectorAll("[name]")].filter(input => input !== main.inputs.route);
    let route = main.inputs.route.value;
    const sync = () => {
      if (route && route !== main.inputs.route.value) clearApplied();
      route = main.inputs.route.value;
      if (!targetsChanged()) return;
      resetInfusion = false;
      if (settings.some(input => input.value)) {
        resetNotice.hidden = false;
        resetNotice.textContent = "指示の対象や期間が変わりました。流量、適用日時などを原本で確認し、入力し直してください。";
      }
      for (const input of settings) input.value = "";
      clearApplied();
      describe();
    };
    main.inputs.route.onchange = sync;
    watchTargets(sync);
    return () => {
      if (!checking()) sync();
      return {...base(), ...total.read()};
    };
  }
  main.pick("narcotic_status", "麻薬区分", {narcotic: "麻薬", unknown: "不明"});
  main.text("device_kind", "機器の種類", 60);
  main.text("note", "補足", 200);
  const extra = common("PCAの追加投与", "ix_pca_");
  const enabled = extra.pick("pca_status", "PCAの有無", {enabled: "PCAあり", disabled: "PCAなし", unknown: "不明"});
  const hint = el("p", "", "hc-caution", {id: "rx-pca-" + ++recordControlId, role: "status"});
  enabled.setAttribute("aria-describedby", hint.id);
  const restore = el("button", "切替前の入力を戻す", "text-button", {type: "button"});
  extra.block.append(hint, restore);
  const bolus = section(area, "追加1回量と間隔", "ix_pca_", value);
  const dose = bolus.quantity("bolus", "ボーラス量", "mL mg μg 単位", "product ingredient potency", null, false);
  bolus.integer("lockout_minutes", "ロックアウト時間（分）", 1440);
  const limit = section(area, "追加投与の上限", "ix_limit_", value.hourly_limit, true);
  limit.integer("window_hours", "対象時間（時間）", 24);
  limit.integer("max_boluses", "上限回数", 60);
  const maximum = limit.quantity("max_amount", "上限量", "mL mg μg 単位", "product ingredient potency", "total");
  const delivery = section(area, "交付形態と確認", "ix_delivery_", value.delivery_form);
  const {recipient, container, checks, showDelivery, checkDelivery} = rxPcaDelivery(delivery, reject);
  const verification = confirm(value.confirmation);
  area.append(verification.block);
  const status = verification.block.querySelector('[name="ix_confirm_status"]');
  const evidence = ["version", "source"].map(key => verification.block.querySelector('[name="ix_evidence_' + key + '"]'));
  const date = verification.block.querySelector('[name="ix_evidence_date"]');
  const proofFields = [...evidence, date, verification.block.querySelector('[name="ix_confirm_note"]')];
  const previous = value.confirmation;
  if (previous?.confirmed_by) {
    const check = rxInstructionConfirmation({kind, status: "confirmed", value});
    status.options[0].textContent = "変更時は再選択";
    verification.block.before(el("p",
      `前回の記録　${check.reconfirm ? "調剤には薬剤師の再確認が必要" : RX_IX_CONFIRM_STATES[previous.status]}　根拠の版 ${previous.evidence_version}　確認日 ${previous.evidence_date}`,
      "hc-quiet"));
  }
  const decision = el("p", "", "hc-caution", {role: "status"});
  verification.block.before(decision);
  const addition = [...bolus.block.querySelectorAll("[name]"), ...limit.block.querySelectorAll("[name]")];
  const {route, device_kind: device, narcotic_status: narcotic} = main.inputs;
  const pumpFields = [device, main.inputs.note, ...Object.values(rate.inputs), ...Object.values(concentration.inputs)];
  const binding = [route, device, applied, narcotic, rate.inputs.numerator_unit, rate.inputs.time_unit,
    rate.inputs.per_kg, rate.inputs.weight_kg, ...Object.values(concentration.inputs)];
  const context = [...binding, ...evidence, date, rate.inputs.amount];
  const controls = [enabled, ...context, ...addition, recipient, container, ...checks];
  const snapshot = nodes => new Map(nodes.map(input => [input, input.value]));
  let before = snapshot(controls), held, expired = false, discarded = false;
  // Filling a gap in an existing order changes the conditions of its saved dose and checks.
  // Once discarded, values entered together in this draft can be filled in any order.
  let priorSettings = [...addition, ...checks].some(input => input.value);

  // The retained draft never contains a basal dose, confirmation or delivery flags.
  function heldLabel() {
    const doseText = (amount, options) => rxInstructionDose({amount: held.get(amount), unit: held.get(options.unit),
      basis: held.get(options.basis)});
    const minutes = held.get(bolus.inputs.lockout_minutes), hours = held.get(limit.inputs.window_hours);
    const count = held.get(limit.inputs.max_boluses);
    return rxInstructionLine("切替前の未反映の入力", "追加1回量 " + doseText(bolus.inputs.bolus, dose),
      minutes && "ロックアウト " + minutes + "分", hours && "対象時間 " + hours + "時間",
      count && "上限 " + count + "回", held.get(limit.inputs.max_amount) && "上限量 " + doseText(limit.inputs.max_amount, maximum));
  }
  function refresh() {
    const active = enabled.value === "enabled";
    for (const group of [bolus, limit]) group.root.hidden = group.block.disabled = !active;
    restore.hidden = !active || !held;
    const message = !enabled.value ? "原本でPCAの有無を確認してください。" :
      !active ? "追加1回量・ロックアウト時間・上限は反映しません。基礎流量は別に扱います。" :
      held ? heldLabel() : discarded ? "指示の条件が変わりました。追加1回量・ロックアウト時間・上限を原本で確認し、入力し直してください。" :
      "基礎流量とは別に、追加1回分を入力してください。";
    if (hint.textContent !== message) hint.textContent = message;
  }
  function expireDecision() {
    if (previous?.confirmed_by) status.options[0].textContent = "今回の状態を選択";
    if (status.value === "confirmed" || status.value === "contraindicated") status.value = previous?.confirmed_by ? "" : "unconfirmed";
    if (!expired) {
      expired = true;
      decision.hidden = false;
      decision.textContent = "前回の確認は引き継ぎません。今回の交付条件を確かめて、確認状態を選び直してください。";
    }
  }
  function sync() {
    // The initial read must check the entire stored value before resetting an obsolete draft.
    const different = targetsChanged();
    const changed = input => input.value !== before.get(input);
    const replaced = input => changed(input) && Boolean(before.get(input));
    const switched = changed(enabled), handover = changed(recipient) || changed(container);
    const revised = input => changed(input) && (priorSettings || before.get(input));
    const settings = different || binding.some(revised);
    const edited = addition.some(changed);
    const newEvidence = evidence.some(revised);
    const changedDose = settings || newEvidence;
    const invalidDraft = !previousTargets.rows.length || handover || different || context.some(changed);
    if (different) {
      if (held || [applied, ...pumpFields, ...proofFields, ...addition].some(input => input.value)) {
        resetNotice.hidden = false;
        resetNotice.textContent = "指示の条件が変わりました。適用日時、機器、基礎流量、濃度、追加投与を原本で確認し直してください。";
      }
      for (const input of [...pumpFields, ...proofFields]) input.value = "";
      describe();
      if (resetInfusion) {
        enabled.value = recipient.value = container.value = "";
        resetInfusion = false;
      }
    }
    const storedTime = value.applied_at && applied.value === value.applied_at;
    if (different || (replaced(device) || replaced(route) || storedTime && changed(device)) && !changed(applied)) clearApplied();
    if (changedDose || handover || switched) {
      for (const input of checks) input.value = "";
      showDelivery();
    }
    if (changedDose) priorSettings = false;
    // A fresh evidence entry is part of the current pharmacist's check. It
    // cannot authenticate an additional dose entered against a different version.
    if (settings || switched || handover || replaced(rate.inputs.amount) || edited ||
        checks.some(input => changed(input) && before.get(input) === "true") ||
        (newEvidence || replaced(date)) && (enabled.value === "enabled" || !status.value)) {
      if (previous?.confirmed_by || status.value === "confirmed" || status.value === "contraindicated") expireDecision();
    }
    if (invalidDraft && held || changedDose && addition.some(input => input.value)) discarded = true;
    if (invalidDraft || edited) held = null;
    if (switched || changedDose || enabled.value !== "enabled") {
      if (switched && before.get(enabled) === "enabled" && !invalidDraft && addition.some(input => input.value)) {
        held = snapshot(addition);
      }
      for (const input of addition) input.value = "";
    } else if ([dose.unit, dose.basis].some(replaced)) {
      discarded = true;
      if (replaced(dose.unit)) dose.basis.value = "";
      for (const input of addition) if (input !== dose.unit && input !== dose.basis) input.value = "";
    } else if ([maximum.unit, maximum.basis].some(replaced)) {
      limit.inputs.max_amount.value = "";
    } else if (edited) discarded = false;
    before = snapshot(controls);
    refresh();
  }
  watchTargets(sync);
  for (const input of controls) input.onchange = sync;
  for (const group of [bolus, limit]) group.block.addEventListener("input", () => {
    if (held) sync();
  });
  restore.onclick = () => {
    sync();
    if (!held || enabled.value !== "enabled") return;
    for (const [input, text] of held) input.value = text;
    held = null;
    sync();
    if (Object.values(limit.inputs).some(input => input.value)) limit.root.open = true;
    bolus.inputs.bolus.focus();
  };
  decision.hidden = true;
  showDelivery();
  refresh();
  return () => {
    if (!checking()) {
      sync();
      if (expired && !status.value) reject("指示を変更したため、薬剤師の確認状態を選び直してください。", status);
    }
    const out = {...base(), ...extra.read()};
    main.required(out, "narcotic_status", "麻薬区分");
    extra.required(out, "pca_status", "PCAの有無");
    if (out.pca_status === "enabled") {
      Object.assign(out, bolus.read());
      bolus.required(out, "bolus", "ボーラス量");
      bolus.required(out, "lockout_minutes", "ロックアウト時間");
      if ((out.bolus.unit === "mL") !== (out.bolus.basis === "product")) reject("ボーラス量の単位と基準を確認してください。", bolus.inputs.bolus);
      optional(out, "hourly_limit", limit, {window_hours: "対象時間"});
      if (out.hourly_limit && !out.hourly_limit.max_boluses && !out.hourly_limit.max_amount) reject("上限量か上限回数を入力してください。", limit.inputs.max_boluses);
      const cap = out.hourly_limit?.max_amount;
      if (cap && (cap.unit !== out.bolus.unit || cap.basis !== out.bolus.basis)) {
        reject("追加1回量と上限量の単位と量の基準をそろえてください。", cap.unit !== out.bolus.unit ? maximum.unit : maximum.basis);
      }
    }
    const form = delivery.read();
    if (!checking()) {
      delivery.required(form, "container", "容器");
      delivery.required(form, "recipient", "交付先");
    }
    if (!checking() || value.delivery_form) out.delivery_form = form;
    const check = verification.read();
    if (!check) return null;
    if (value.confirmation || check.status !== "unconfirmed" || Object.keys(check).length > 1) out.confirmation = check;
    // Read old, incomplete checks losslessly. Applying a confirmation still requires every condition.
    if (!checking() && check.status === "confirmed") {
      if (out.narcotic_status !== "narcotic") reject("薬剤師確認には麻薬区分を確定してください。", main.inputs.narcotic_status);
      if (out.pca_status === "unknown") reject("薬剤師確認にはPCAの有無を確定してください。", enabled);
      checkDelivery(form);
      main.required(out, "applied_at", "薬剤師確認に必要な適用日時");
      main.required(out, "device_kind", "薬剤師確認に必要な機器の種類");
      if (!out.basal_rate) reject("薬剤師確認には基礎流量と単位を入力してください。", rate.inputs.amount);
      if (rxRateNeedsWeight(out.basal_rate)) reject("体重あたりの指示です。薬剤師確認には体重を入力してください。", rate.inputs.weight_kg);
      if (!out.concentration) reject("薬剤師確認には濃度の成分量・単位と液量を入力してください。", concentration.inputs.numerator_amount);
      if (rxBolusExceedsLimit(out)) reject("追加1回量が上限量を超えています。原本を確認してください。", limit.inputs.max_amount);
    }
    return out;
  };
}

// The same rule drives the guidance, order of controls and first correction.
function rxPcaDelivery(delivery, reject) {
  const recipient = delivery.pick("recipient", "交付先", {patient_or_family: "患者・家族へ交付", nurse_proxy: "看護師代理受領",
    pharmacy_to_nurse: "薬局から看護師へ直接引渡し", unknown: "不明"});
  const container = delivery.pick("container", "容器", {tamper_evident_pump: "改ざん防止ポンプ", prefilled_syringe: "プレフィルドシリンジ",
    ampoule: "アンプル", vial: "バイアル", bag: "バッグ", other: "その他"});
  const guidance = el("p", "", "hc-caution", {id: "rx-delivery-" + ++recordControlId, role: "status"});
  recipient.setAttribute("aria-describedby", guidance.id);
  delivery.block.append(guidance);
  const flags = {tamper_evident_checked: "改ざん防止の確認", flow_lock_checked: "流量固定の確認",
    patient_request_confirmed: "本人依頼の確認", prescriber_order_confirmed: "医師指示の確認"};
  for (const [key, label] of Object.entries(flags)) delivery.flag(key, label);
  const keys = Object.keys(flags), checks = keys.map(key => delivery.inputs[key]);
  const optional = el("div", null, "rx-detail-group");
  const other = el("details", null, "", el("summary", "その他の確認（任意）"), optional);
  function showDelivery() {
    const {keys: required, message} = rxPcaDeliveryRule({recipient: recipient.value});
    guidance.textContent = message;
    for (const key of required) delivery.block.append(delivery.inputs[key].parentNode);
    const remaining = keys.filter(key => !required.includes(key));
    for (const key of remaining) optional.append(delivery.inputs[key].parentNode);
    other.open = remaining.some(key => delivery.inputs[key].value);
    delivery.block.append(other);
  }
  function checkDelivery(form) {
    const {missing, message} = rxPcaDeliveryRule(form);
    if (missing) reject(message, delivery.inputs[missing]);
  }
  return {recipient, container, checks, showDelivery, checkDelivery};
}
