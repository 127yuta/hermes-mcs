"use strict";

// Continuous and PCA doses share the rate and concentration formats, not their units or safety gates.
function rxInfusionFields({area, value, kind, section, common, optional, reject, checkInjectionRoute, confirm, checking}) {
  const pca = kind === "narcotic_pca", baseKey = pca ? "basal_rate" : "rate";
  const drug = {mg: "mg", "μg": "μg", g: "g", "単位": "単位"};
  const time = {hour: "時間", day: "日", minute: "分"};
  const routes = {continuous_sc: "持続皮下", continuous_iv: "持続静注", central_venous: "中心静脈",
    epidural: "硬膜外", ...(!pca ? {peripheral_iv_drip: "末梢点滴"} : {}), other: "その他"};
  const main = common(pca ? "麻薬とPCA" : "持続注射の指示", pca ? "ix_pca_" : "ix_cont_");
  main.pick("route", "投与経路", routes);
  // datetime-local discards an existing UTC offset and can drop seconds.
  const stamped = /(?:Z|[+-]\d{2}:\d{2}|:\d{2}:\d{2})$/.test(value.applied_at || "");
  const applied = main.text("applied_at", stamped ? "適用日時（元の時差・秒を含む）" : "適用日時", 30, stamped ? "text" : "datetime-local");
  if (stamped) applied.readOnly = true;
  const rate = section(area, pca ? "基礎流量" : "流量", pca ? "ix_basal_" : "ix_rate_", value[baseKey]);
  rate.decimal("amount", "流量（先頭の0も入力）", false);
  rate.pick("numerator_unit", "単位", {mL: "mL", ...drug});
  rate.pick("time_unit", "時間の単位", time);
  rate.pick("per_kg", "体重あたりの指定", {true: "あり", false: "なし"});
  rate.decimal("weight_kg", "体重（kg）", false);
  const concentration = section(area, "濃度", "ix_conc_", value.concentration, true);
  concentration.decimal("numerator_amount", "成分量", false);
  concentration.pick("numerator_unit", "成分量の単位", drug);
  concentration.decimal("denominator_amount", "液量（mL）", false);
  const base = () => {
    const out = main.read();
    optional(out, baseKey, rate, {amount: "流量", numerator_unit: "流量の単位", time_unit: "時間の単位"});
    if (out[baseKey]) {
      const r = out[baseKey];
      if (r.per_kg !== undefined) r.per_kg = r.per_kg === "true";
      if (r.weight_kg && !r.per_kg) reject("体重を使う指示か原本を確認してください。", rate.inputs.per_kg);
    } else if (!pca) reject("流量を入力してください。", rate.inputs.amount);
    checkInjectionRoute(main, out);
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
    return () => ({...base(), ...total.read()});
  }
  main.pick("narcotic_status", "麻薬区分", {narcotic: "麻薬", unknown: "不明"});
  main.text("device_kind", "機器の種類", 60);
  const enabled = main.pick("pca_status", "PCA", {enabled: "PCAあり", disabled: "PCAなし", unknown: "不明"});
  main.text("note", "補足", 200);
  const bolus = section(area, "追加投与", "ix_pca_", value);
  bolus.quantity("bolus", "ボーラス量", "mL mg μg 単位", "product ingredient potency", null, false);
  bolus.integer("lockout_minutes", "ロックアウト時間（分）", 1440);
  const limit = section(area, "追加投与の上限", "ix_limit_", value.hourly_limit, true);
  limit.integer("window_hours", "対象時間（時間）", 24);
  limit.integer("max_boluses", "上限回数", 60);
  limit.quantity("max_amount", "上限量", "mL mg μg 単位", "product ingredient potency", "total");
  enabled.onchange = () => {bolus.root.hidden = limit.root.hidden = enabled.value !== "enabled";};
  enabled.onchange();
  const delivery = section(area, "交付形態と確認", "ix_delivery_", value.delivery_form);
  delivery.pick("container", "容器", {tamper_evident_pump: "改ざん防止ポンプ", prefilled_syringe: "プレフィルドシリンジ",
    ampoule: "アンプル", vial: "バイアル", bag: "バッグ", other: "その他"});
  delivery.pick("recipient", "交付先", {patient_or_family: "患者・家族へ交付", nurse_proxy: "看護師代理受領",
    pharmacy_to_nurse: "薬局から看護師へ直接引渡し", unknown: "不明"});
  const flags = {tamper_evident_checked: "改ざん防止の確認", flow_lock_checked: "流量固定の確認",
    patient_request_confirmed: "本人依頼の確認", prescriber_order_confirmed: "医師指示の確認"};
  for (const [key, label] of Object.entries(flags)) delivery.flag(key, label);
  const verification = confirm(value.confirmation);
  area.append(verification.block);
  return () => {
    const out = base();
    main.required(out, "narcotic_status", "麻薬区分");
    main.required(out, "pca_status", "PCAの有無");
    if (out.pca_status === "enabled") {
      Object.assign(out, bolus.read());
      bolus.required(out, "bolus", "ボーラス量");
      bolus.required(out, "lockout_minutes", "ロックアウト時間");
      if ((out.bolus.unit === "mL") !== (out.bolus.basis === "product")) reject("ボーラス量の単位と基準を確認してください。", bolus.inputs.bolus);
      optional(out, "hourly_limit", limit, {window_hours: "対象時間"});
      if (out.hourly_limit && !out.hourly_limit.max_boluses && !out.hourly_limit.max_amount) reject("上限量か上限回数を入力してください。", limit.inputs.max_boluses);
    }
    const form = delivery.read();
    delivery.required(form, "container", "容器");
    delivery.required(form, "recipient", "交付先");
    out.delivery_form = form;
    const check = verification.read();
    if (!check) return null;
    if (value.confirmation || check.status !== "unconfirmed" || Object.keys(check).length > 1) out.confirmation = check;
    if (check.status === "confirmed") {
      if (out.narcotic_status !== "narcotic" || out.pca_status === "unknown" || form.recipient === "unknown") {
        reject("薬剤師確認済みとするには麻薬区分・PCA有無・交付先を確定してください。", main.inputs.narcotic_status);
      }
      if (form.recipient === "patient_or_family" &&
          (form.container !== "tamper_evident_pump" || !form.tamper_evident_checked || !form.flow_lock_checked)) {
        reject("患者・家族への交付は改ざん防止ポンプと安全確認の2項目が必要です。", delivery.inputs.container);
      }
      if (form.recipient === "nurse_proxy" && (!form.patient_request_confirmed || !form.prescriber_order_confirmed)) {
        reject("看護師の代理受領は本人依頼と医師指示を確認してください。", delivery.inputs.patient_request_confirmed);
      }
      if (form.recipient === "pharmacy_to_nurse" && !form.prescriber_order_confirmed) {
        reject("薬局から看護師への引渡しは医師指示を確認してください。", delivery.inputs.prescriber_order_confirmed);
      }
      // Loading a prior, incomplete confirmation must still allow correction or transcription.
      if (!checking()) {
        main.required(out, "applied_at", "薬剤師確認に必要な適用日時");
        main.required(out, "device_kind", "薬剤師確認に必要な機器の種類");
        if (!out.basal_rate) reject("薬剤師確認には基礎流量と単位を入力してください。", rate.inputs.amount);
        if (!out.concentration) reject("薬剤師確認には濃度の成分量・単位と液量を入力してください。", concentration.inputs.numerator_amount);
      }
    }
    return out;
  };
}
