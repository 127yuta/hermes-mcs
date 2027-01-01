"use strict";

function rxPrescriptionEditionLabel(rx) {
  const {prescription_id: id, version} = rx || {};
  if (!Number.isSafeInteger(id) || id < 1) return "";
  const edition = Number.isSafeInteger(version) && version > 0 ? `第${version}版` : "版不明";
  return `処方ID ${id}・${edition}`;
}

function rxPeriodText(start, end) {
  if (!start && !end) return "";
  return `${start ? dayLabel(start) : ""}〜${end ? dayLabel(end) : ""}`;
}
// The prescription form and the product dictionary use different form codes.
// Pharmacy collections still group lines by the existing kind for visit and period calculations.
const RX_LINE_KINDS = {regular: "内服", prn: "頓用", topical: "外用", injection: "注射", other: "その他"};
const RX_EP_FORMS = {"1": "内服", "2": "頓服", "3": "外用", "4": "内服滴剤", "5": "注射", "6": "医療材料", "9": "不明"};
const RX_EP_SUPPLEMENTS = {"1": "漸減", "2": "一包化", "3": "隔日", "4": "粉砕", "5": "用法の続き", "6": "部位", "7": "1回使用量"};
function rxSupplementText({kind, text}) {
  const label = RX_EP_SUPPLEMENTS[kind] || "補足";
  return text && text !== label ? label + " " + text : label;
}
const RX_EP_KINDS = {"1": "regular", "2": "prn", "3": "topical", "4": "other", "5": "injection", "6": "other", "9": "other"};
const RX_CODE_SYSTEMS = {mhlw_medicine: "医薬品", yj: "YJ", general_name: "一般名", mhlw_material: "医療材料"};
// Only these non-receipt code systems have an identifier intended for display.
const rxPublicDrugCode = line => ["yj", "general_name"].includes(line.code_system) ? line.drug_code || line.code : "";
const RX_EP_BASIS = form => form === "1" ? "1日量" : form === "2" ? "1回量" : form ? "全量" : "分量";
const RX_TIMINGS = {morning: "朝", noon: "昼", evening: "夕", bedtime: "眠前", waking: "起床時"};
const rxTimings = timings => Object.keys(RX_TIMINGS).filter(key => timings?.includes(key)).map(key => RX_TIMINGS[key]).join("・");

// The endpoints are inclusive. An omitted date or time does not restrict the instruction.
function rxPeriodsOverlap(a, b) {
  return !(a.ends_on && b.starts_on && a.ends_on < b.starts_on || b.ends_on && a.starts_on && b.ends_on < a.starts_on);
}

function rxPrepTimingsOverlap(...items) {
  const ranges = items.map(item => item.timings).filter(times => times?.length);
  return !ranges.length || ranges[0].some(t => ranges.every(times => times.includes(t)));
}

// The lists of pharmacy_rp.py (the routes owner-decided, #1097): codes are stored, names are shown.
const RX_ROUTES = {subcutaneous: "皮下", intravenous: "静脈", intramuscular: "筋肉", continuous_sc: "持続皮下", central_venous: "中心静脈", peripheral_iv_drip: "点滴静注（末梢）", continuous_iv: "持続静注", epidural: "硬膜外", other: "その他"};

// The editor and history must show the same route, quantities and time basis.
const RX_IX_TIME_UNITS = {hour: "時間", day: "日", minute: "分"};
function rxInstructionRateLabel(rate) {
  return `${rate.amount}${rate.numerator_unit || "単位不明"}${rate.per_kg ? "/kg" : ""}/${RX_IX_TIME_UNITS[rate.time_unit] || "時間単位不明"}`;
}

const RX_IX_KINDS = {
  schedule: "服用スケジュール",
  packing: "一包化・別包・包外（詳細）",
  processing: "加工（粉砕・半割・脱カプセル・簡易懸濁）",
  mixing: "混合（詳細）",
  topical_mix: "外用混合（軟膏・基剤・部位）",
  powder_liquid_mix: "散剤・液剤混合（賦形剤・分包）",
  injection: "注射（経路・手技・濃度・間隔）",
  injection_mix: "混注（調製・希釈液・総液量）",
  continuous_infusion: "持続注射（流量・濃度・適用日時）",
  narcotic_pca: "麻薬PCA（基礎流量・ボーラス・交付形態）",
};
// The dispensing board and the prescription editor describe the same comparison axes.
const RX_IX_AXES = {
  period: "期間", timings: "服用時点", method: "方法", quantity: "数量", route: "経路",
  pattern: "服用パターン", components: "構成薬", dose: "用量", concentration: "濃度", diluent: "希釈液",
  rate: "流量", basal_rate: "基礎流量", bolus: "追加投与", duration: "投与時間", total_volume: "総液量",
  administrator: "投与者", applied_at: "適用日時", bags: "調製数", base: "基剤", calendar_days: "暦日数",
  change_kind: "変更区分", confirmation: "薬剤師確認", container: "容器", containers: "容器",
  cycle: "周期", dates: "指定日", delivery_form: "交付形態", device: "器具", device_kind: "器具の種類",
  direction: "用法", dispensed_units: "交付数", dosage_form: "剤形", dose_days: "服用日数",
  excipient: "賦形剤", exclusion_reason: "除外理由", finish_mode: "仕上げ方", finish_quantity: "仕上がり量",
  group_label: "包の名称", hourly_limit: "追加投与の上限", interval: "間隔", lockout_minutes: "追加投与の間隔",
  mix_scope: "混合の範囲", mode: "指示方法", narcotic_status: "麻薬の区分", packets: "分包",
  pca_status: "PCAの使用", per_day: "1日の回数", prep_mode: "調製方法", prn: "頓用条件",
  product_digest: "製品", ratio_text: "配合比", reason: "理由", site: "部位", start_basis: "開始の基準",
  status: "指示の状態", steps: "投与の順序", target_ingredient: "対象成分", technique: "手技",
  total_drug: "薬剤の総量", value: "内容", weekdays: "曜日", note: "指示の補足", exclusion_note: "包外の補足",
  presence: "指示の有無", targets: "対象",
};
function rxInstructionAxes(axes = []) {
  return [...new Set(axes.map(key => Object.hasOwn(RX_IX_AXES, key) ? RX_IX_AXES[key] : "内容"))].join("・");
}
function rxPriorInstructionLabel(entry, previous = "前回", editions) {
  const kind = (RX_IX_KINDS[entry.kind] || "追加指示").split("（")[0];
  const changed = rxInstructionAxes(entry.changed_axes);
  const uncertain = rxInstructionAxes(entry.uncomparable_axes);
  const status = entry.status === "different" ? "変更あり" : entry.status === "same" ? "変更なし" : "照合できず・要確認";
  const fields = [changed, uncertain && "要確認 " + uncertain].filter(Boolean);
  const positions = (values, prefix, number, instructions) => {
    if (!values?.length) return "";
    const label = prefix + values.join("・") + "行目";
    const item = Number.isSafeInteger(number) && instructions?.[number - 1];
    if (!item || item.kind !== entry.kind || !rxIsInfusion(item)) return label;
    return rxInstructionLine(label, "追加指示" + number, item.status === "confirmed"
      ? rxInfusionTime(item.value) : RX_IX_STATES[item.status]);
  };
  const where = [positions(entry.previous_positions, previous, entry.previous_number, editions?.previous),
    positions(entry.current_positions, "今回", entry.current_number, editions?.current)].filter(Boolean).join(" → ");
  return {kind, status, axes: fields.length ? "（" + fields.join("、") + "）" : "", where,
    interval: rxPrnIntervalComparison(entry, previous, "今回")};
}
const RX_IX_STATES = {
  confirmed: "確定指示",
  unknown: "不明（要確認）",
  not_applicable: "該当なし",
  omitted: "記載なし",
  none: "指示なし",
  conflict: "矛盾あり（要確認）",
};
const RX_IX_CONFIRM_STATES = {
  unconfirmed: "未確認",
  confirmed: "薬剤師確認済み",
  contraindicated: "不可（実施不可）",
  unknown: "不明",
};
const RX_IX_SCHED_PATTERNS = {
  daily: "毎日", every_other_day: "隔日", weekdays: "曜日指定", specific_dates: "指定日",
  cycle: "服用・休薬周期", alternating: "交互投与", titration: "漸増・漸減", prn_conditional: "条件付き頓用",
};
const RX_IX_WEEKDAYS = {mon: "月", tue: "火", wed: "水", thu: "木", fri: "金", sat: "土", sun: "日"};
const RX_IX_START_BASES = {specified_date: "指定日", after_current_finish: "手元の薬が終了後", first_dose: "初回服用", unknown: "不明"};
const RX_IX_PROC_METHODS = {crush: "粉砕", divide: "半割", decapsulate: "脱カプセル", suspend: "簡易懸濁"};
const RX_IX_PROC_ROUTES = {oral: "経口", enteral_tube: "経管（胃ろう・経鼻）", other: "その他"};
const RX_IX_CONT_ROUTES = {
  continuous_sc: "持続皮下", continuous_iv: "持続静注", central_venous: "中心静脈",
  epidural: "硬膜外", peripheral_iv_drip: "末梢点滴", other: "その他",
};

const RX_IX_BASES = {product: "製剤量", ingredient: "原薬量", potency: "力価"};
const RX_INJECTION_TECHNIQUES = {single: "単回", intermittent: "間欠", drip: "点滴", continuous: "持続", self_injection: "自己注射"};
const RX_INJECTION_INGREDIENT_UNITS = ["mg", "μg", "g", "単位", "mEq"];
const RX_INJECTION_MODES = {admixture: "混注", reconstitute_partial: "溶解後一部使用", dilute_add: "希釈液追加",
  dilute_to_volume: "指定の全量に希釈", single_fill: "単独充填", at_use: "用時調製"};
function rxInjectionModeLabel(mode) {
  return Object.hasOwn(RX_INJECTION_MODES, mode) ? RX_INJECTION_MODES[mode] : "調製方法を要確認";
}
const RX_INJECTION_CONTAINERS = {bag: "バッグ", syringe: "シリンジ", cassette: "カセット",
  pump_reservoir: "ポンプ用容器", bottle: "ボトル", other: "その他の容器"};
const RX_IX_MEANINGS = {single: "1回", day: "1日", total: "全量", preparation: "1調製", container: "1容器"};
const rxInstructionDose = (q, label) => [
  label || RX_IX_MEANINGS[q.meaning], RX_IX_BASES[q.basis], rxRecordedQuantity(q.amount, q.unit),
].filter(Boolean).join(" ");
const rxInstructionLine = (...fields) => fields.filter(Boolean).join("　");
const rxIsInfusion = item => item.kind === "continuous_infusion" || item.kind === "narcotic_pca";
function rxInstructionEdition(rx) {
  return [rx?.prescription_id, rx?.version].every(n => Number.isSafeInteger(n) && n > 0)
    ? `処方ID ${rx.prescription_id} 第${rx.version}版` : "";
}
const rxInstructionFlag = (label, value) => typeof value === "boolean" ? label + (value ? "あり" : "なし") : "";

// Live IDs survive undo. Saved records and the final review already use the displayed numbers.
function rxMixLabel(original, numbers) {
  const current = numbers ? numbers.get(original) : original;
  return current ? `混合${current}` : `元の混合${original}`;
}

// A view action keeps its reference, so the table can find the same button again.
function rxViewAction(text, jump, ref, cls = "text-button") {
  if (!jump) return el("span", text);
  const button = el("button", text, cls, {type: "button", onclick: () => jump(ref, button)});
  button.rxViewRef = ref;
  return button;
}

// Read the stored line references in this revision. Neither a repeated name nor a
// component's array index identifies its prescription line.
function rxTargetLines(targets, {lines = [], prep_groups = [], rp_numbers, rows, mixNumbers}) {
  const labels = [], positions = new Set();
  for (const {scope, number} of targets) {
    if (scope === "line") {positions.add(number); continue;}
    labels.push(({rp: "剤" + number, group: "調製グループ" + number, mix: rxMixLabel(number, mixNumbers), prescription: "処方全体"})[scope]);
    if (scope === "group") {
      const group = prep_groups.find(g => g.group_no === number);
      for (const n of group?.positions || []) positions.add(n);
    } else {
      lines.forEach((line, index) => {
        // Keep the display position. An unfinished or cleared drug is not a spare row.
        if ((scope === "prescription" || scope === "rp") && rows && line.spare) return;
        if (scope === "prescription" || scope === "rp" && (line.rp_no ?? rp_numbers?.[index]) === number ||
            scope === "mix" && line.mix_no === number) positions.add(index + 1);
      });
    }
  }
  return {labels, positions};
}

function rxInstructionTargets(targets, rx, value) {
  const {labels, positions} = rxTargetLines(targets, rx);
  const {lines = []} = rx;
  const components = new Map((value.components || []).map(c => [c.line_no, c]));
  const drugs = [];
  for (const number of [...positions].sort((a, b) => a - b)) {
    const name = number + "行目 " + (lines[number - 1]?.drug_name || "対象を要確認");
    const c = components.get(number);
    if (c) drugs.push(name + " " + rxInstructionComponentFields(c, value).join(" "));
    else if (value.diluent?.line_no === number) drugs.push(name + "（希釈液）");
    else if (components.size) drugs.push(name);
    else labels.push(name);
  }
  return {where: labels.filter(Boolean).join("・"), drugs};
}

function rxInstructionComponentFields(c, value) {
  const role = {active: "主薬", base: "基剤", base_solution: "基本液", additive: "添加剤",
    diluent: value.prep_mode ? "希釈液" : "希釈剤", other: "その他"}[c.role];
  const ratioBasis = {mass: "質量", volume: "体積", equal: "等量", other: "その他"}[c.ratio_basis];
  return [role, c.strength && "規格・濃度 " + c.strength,
    c.withdraw_volume && "採取量 " + rxInstructionDose(c.withdraw_volume),
    c.ingredient_amount && "成分量 " + rxInstructionDose(c.ingredient_amount),
    c.dispensed_units_used && "使用本数 " + c.dispensed_units_used + "本",
    c.quantity && "配合量 " + rxInstructionDose(c.quantity),
    c.product_quantity && rxInstructionDose(c.product_quantity), c.ingredient_quantity && rxInstructionDose(c.ingredient_quantity),
    c.order && "配合順 " + c.order,
    c.ratio ? `比率（${ratioBasis || "基準の記載なし"}） ${c.ratio}` : ratioBasis && "比率の基準 " + ratioBasis,
    c.tube_size && "市販チューブ " + rxInstructionDose(c.tube_size), c.tube_count && "チューブ数 " + c.tube_count + "本",
    ({before: "溶解前", after: "溶解後"})[c.reconstitution], rxInstructionFlag("別包", c.separate_pack),
  ].filter(Boolean);
}

function rxInstructionAdditionFields(label, addition, drugName) {
  const modes = {added: "指定量を加える", q_s_to_total: "指定の全量にする"};
  const amount = addition.volume || addition.quantity;
  const source = drugName && drugName !== addition.name ? " " + drugName : "";
  return [[label, addition.name, addition.line_no && `（${addition.line_no}行目${source}）`].filter(Boolean).join(" "),
    modes[addition.mode], amount && rxInstructionDose(amount)].filter(Boolean);
}

function rxInstructionMixture(v) {
  const parts = [({compound: "調剤時に混合", at_use: "用時混合"})[v.method],
    ({same_rp: "同じ剤の混合", explicit_split: "混合する薬を指定", single_agent: "単剤"})[v.mix_scope],
    ({each_amount: "各製剤の量", total_amount: "全量指定", q_s_to_total: "全量まで加える",
      equal_ratio: "等量", as_needed: "適量"})[v.finish_mode],
    RX_INJECTION_CONTAINERS[v.container],
    v.quantity && "調製量 " + rxInstructionDose(v.quantity), v.finish_quantity && "仕上がり " + rxInstructionDose(v.finish_quantity)];
  for (const [label, addition] of [["希釈液", v.diluent], ["基剤", v.base], ["賦形剤", v.excipient]]) {
    if (addition) parts.push(rxInstructionAdditionFields(label, addition).join(" "));
  }
  const {containers, packets, site} = v;
  const lines = [rxInstructionLine(...parts)];
  if (site) lines.push(rxInstructionLine(site.frequency && "回数 " + site.frequency, site.condition && "塗布条件 " + site.condition));
  if (containers) lines.push(rxInstructionLine("容器数 " + containers.count,
    ({jar: "軟膏容器", tube: "チューブ", bottle: "ボトル", pump: "ポンプ", other: "その他の容器"})[containers.kind],
    containers.per_container && "容器ごとの量 " + rxInstructionDose(containers.per_container),
    rxInstructionFlag("調剤時の容器変更", containers.dispensing_changed)));
  if (packets) lines.push(rxInstructionLine(packets.per_packet && "1包の量 " + rxInstructionDose(packets.per_packet),
    packets.packets_per_dose && "1回" + packets.packets_per_dose + "包", packets.measure_unit && "計量単位 " + packets.measure_unit,
    rxInstructionFlag("不均等な分包", packets.uneven)));
  return lines;
}

// Use the original unit in every view. The daily limit is checked in that unit too.
const RX_PRN_INTERVALS = {
  min_interval_hours: {unit: "時間", max: 720, day: 24},
  min_interval_minutes: {unit: "分", max: 43200, day: 1440},
};
const rxIsMinutePrn = item => item?.kind === "schedule" && item.status === "confirmed" &&
  item.value?.pattern === "prn_conditional" && Object.hasOwn(item.value, "min_interval_minutes");
const rxHasPrnMinutes = items => Array.isArray(items) && items.some(rxIsMinutePrn);

function rxPrnNumber(value, unit, max) {
  const valid = Number.isInteger(value) && value > 0 && value <= max;
  const missing = value == null || value === "";
  return {text: missing ? "未記載" : valid ? value + unit : value + "（要確認）", valid, missing};
}

function rxPrnInterval(value) {
  const keys = Object.keys(RX_PRN_INTERVALS).filter(key => Object.hasOwn(value, key));
  if (keys.length > 1) return {text: "単位重複（要確認）", valid: false};
  const key = keys[0] || "min_interval_hours";
  const {unit, max, day} = RX_PRN_INTERVALS[key];
  const interval = rxPrnNumber(value[key], unit, max);
  return {...interval, conflict: interval.valid && (value.max_per_day - 1) * value[key] >= day};
}

function rxPrnIntervalComparison(entry, before, after) {
  const pair = entry.prn_intervals;
  if (entry.kind !== "schedule" || !pair?.before || !pair.after) return "";
  return "最短間隔　" + before + " " + rxPrnInterval(pair.before).text + " → " + after + " " + rxPrnInterval(pair.after).text;
}

function rxInstructionPeriod({starts_on, ends_on}) {
  return rxInstructionLine(starts_on && "適用開始 " + starts_on, ends_on && "適用終了 " + ends_on);
}

function rxInstructionSchedule(v) {
  const parts = [v.start_basis && "開始の根拠 " + RX_IX_START_BASES[v.start_basis],
    v.calendar_days && "暦日数 " + v.calendar_days + "日", v.dose_days && "実服用日数 " + v.dose_days + "日",
    v.quantity && "指示量 " + rxInstructionDose(v.quantity), v.per_day && "1日" + v.per_day + "回",
    v.cycles && v.cycles + "周期", ({on: "服用から", off: "休薬から", unknown: "開始時点不明"})[v.phase],
    ({increase: "漸増", decrease: "漸減", custom: "個別に指定"})[v.direction],
    v.max_times && "投与可能回数 " + v.max_times + "回", v.max_per_day && "1日の上限 " + v.max_per_day + "回",
    v.pattern === "prn_conditional" && "最短間隔 " + rxPrnInterval(v).text];
  if (v.dates?.length > 3) parts.push(v.dates.join("・"));
  const lines = [rxInstructionLine(...parts)];
  for (const [index, step] of (v.steps || []).entries()) {
    const times = step.timings?.map(key => RX_TIMINGS[key]).join("・");
    lines.push([`第${index + 1}段階`, step.starts_on && "開始 " + step.starts_on, step.ends_on && "終了 " + step.ends_on,
      step.days && step.days + "日間", times, step.per_day && "1日" + step.per_day + "回", step.quantity && rxInstructionDose(step.quantity)]
      .filter(Boolean).join(" "));
  }
  return lines;
}

function rxInjectionParts(v) {
  const supply = v.dispensed_units, delivery = [];
  if (supply) {
    delivery.push(supply.count && supply.unit ? `交付${supply.count}${supply.unit}` : "交付数・単位を要確認");
    if (supply.per_unit) {
      const label = supply.per_unit.meaning === "container" ? `1${supply.unit || "容器"}あたり` :
        supply.per_unit.meaning === "total" ? "要確認（内容量欄の全量）" : "要確認（内容量の区分不明）";
      delivery.push(rxInstructionDose(supply.per_unit, label));
    }
    if (supply.total_quantity) delivery.push(rxInstructionDose(supply.total_quantity, "交付総量"));
  }
  const q = v.dose;
  const dose = q && ["投与量", RX_IX_BASES[q.basis] || "基準を要確認", (RX_IX_MEANINGS[q.meaning] || "量の区分不明 ") +
    rxRecordedQuantity(q.amount, q.unit)].filter(Boolean).join(" ");
  return {route: RX_ROUTES[v.route] || v.route, technique: RX_INJECTION_TECHNIQUES[v.technique], delivery, dose};
}

function rxInjectionUseFields(v) {
  const device = {pen: "ペン", cartridge: "カートリッジ", vial: "バイアル", ampoule: "アンプル",
    syringe: "シリンジ", bag: "バッグ", pump: "ポンプ", other: "その他"}[v.device];
  const actor = {patient: "本人", family: "家族", nurse: "看護師", physician: "医師", unknown: "不明"}[v.administrator];
  const parts = [device && "器具 " + device, actor && "投与者 " + actor, v.site && "注射部位 " + v.site,
    v.concentration && "濃度 " + rxRecordedQuantity(v.concentration.amount, v.concentration.unit)];
  if (v.interval) {
    const {pattern, every, times_per_day, condition} = v.interval;
    const period = {once: "1回のみ", daily: "毎日", every_n_hours: every && every + "時間ごと", every_n_days: every && every + "日ごと",
      weekly: "毎週", prn: "必要時", continuous: "持続"}[pattern];
    parts.push(period ? "間隔 " + period : "間隔を要確認", times_per_day && "1日" + times_per_day + "回", condition && "投与条件 " + condition);
  }
  return parts.filter(Boolean);
}

function rxRateNeedsWeight(rate) {
  return rate?.per_kg === true && !rate.weight_kg;
}

function rxInfusionTime(value) {
  return value?.applied_at ? "適用日時 " + value.applied_at.replace("T", " ") : "適用時点 未確定（日時の記載なし）";
}

function rxInstructionInfusion(v, pca) {
  const rate = v.rate || v.basal_rate;
  const {concentration: c, duration, hourly_limit: limit, delivery_form: form} = v;
  const change = {initial: "新規開始", rate_change: "流量変更", concentration_change: "濃度変更",
    pump_change: "機器変更", resume: "再開", hold: "一時中止"}[v.change_kind];
  const lines = [
    rxRateNeedsWeight(rate) && "指示に体重の記載がないため、流量を比較できません。",
    rxInstructionLine(rxInfusionTime(v),
      change, ({continuous: "持続", intermittent: "間欠"})[v.mode]),
    rxInstructionLine(v.target_ingredient && "対象成分 " + v.target_ingredient, pca && "機器 " + (v.device_kind || "未記載"),
      rate?.weight_kg && "体重 " + rate.weight_kg + "kg", rate?.per_kg === false && "体重あたりの指定なし",
      c ? `濃度 ${c.numerator_amount}${c.numerator_unit}/${c.denominator_amount}${c.denominator_unit}` : pca && "濃度 未記載"),
    rxInstructionLine(v.total_volume && "総液量 " + rxInstructionDose(v.total_volume), v.total_drug && "総薬量 " + rxInstructionDose(v.total_drug),
      duration && "予定時間 " + duration.amount + RX_IX_TIME_UNITS[duration.unit]),
  ];
  if (pca && v.pca_status === "enabled") {
    lines.push(rxInstructionLine("追加1回量 " + (v.bolus ? rxInstructionDose(v.bolus) : "未記載"),
      "ロックアウト時間 " + (v.lockout_minutes ? v.lockout_minutes + "分" : "未記載")));
    lines.push(limit ? rxInstructionLine("追加投与の上限（" + (limit.window_hours ? limit.window_hours + "時間" : "対象時間不明") + "）", limit.max_boluses && limit.max_boluses + "回",
      limit.max_amount && "上限量 " + rxInstructionDose(limit.max_amount)) : "追加投与の上限 未記載");
  }
  if (form) {
    const container = {tamper_evident_pump: "改ざん防止ポンプ", prefilled_syringe: "プレフィルドシリンジ",
      ampoule: "アンプル", vial: "バイアル", bag: "バッグ", other: "その他"}[form.container];
    const recipient = {patient_or_family: "患者・家族へ交付", nurse_proxy: "看護師代理受領",
      pharmacy_to_nurse: "薬局から看護師へ直接引渡し", unknown: "不明"}[form.recipient];
    lines.push(rxInstructionLine(container && "交付容器 " + container, recipient && "交付先 " + recipient),
      rxInstructionLine(rxInstructionFlag("改ざん防止の確認", form.tamper_evident_checked), rxInstructionFlag("流量固定の確認", form.flow_lock_checked),
        rxInstructionFlag("本人依頼の確認", form.patient_request_confirmed), rxInstructionFlag("医師指示の確認", form.prescriber_order_confirmed)));
  }
  return lines;
}

// The recorded bolus is decimal. Its limit can be a fraction in the same unit and basis.
function rxBolusExceedsLimit({bolus, hourly_limit}) {
  const limit = hourly_limit?.max_amount;
  if (!limit || !bolus || limit.unit !== bolus.unit || limit.basis !== bolus.basis) return false;
  const dose = rxDoseUnits(bolus.amount);
  const [maximum, divisor] = rxDoseRatio(limit.amount);
  return dose !== null && maximum !== null && dose * divisor > maximum;
}

// A recorded check is valid only for the recipient and container it describes.
const RX_PCA_DELIVERY = {
  patient_or_family: {keys: ["tamper_evident_checked", "flow_lock_checked"], container: "tamper_evident_pump",
    message: "患者・家族への交付は改ざん防止ポンプを使い、改ざん防止と流量固定を確認してください。"},
  nurse_proxy: {keys: ["patient_request_confirmed", "prescriber_order_confirmed"],
    message: "看護師の代理受領は本人依頼と医師指示を確認してください。"},
  pharmacy_to_nurse: {keys: ["prescriber_order_confirmed"],
    message: "薬局から看護師への引渡しは医師指示を確認してください。"},
};
function rxPcaDeliveryRule(form) {
  const rule = RX_PCA_DELIVERY[form?.recipient];
  if (!rule) return {keys: [], missing: "recipient", message: "薬剤師確認には交付先を確定してください。"};
  const missing = !form.container || rule.container && form.container !== rule.container
    ? "container" : rule.keys.find(key => form[key] !== true);
  return {...rule, missing};
}

// Keep the original evidence visible, but apply the current dispensing requirements
// to the PCA instruction itself, even when additional doses are disabled.
function rxInstructionConfirmation(item) {
  if (item.status !== "confirmed" || !["processing", "narcotic_pca"].includes(item.kind)) return null;
  const status = item.value?.confirmation?.status || "unconfirmed";
  const pca = item.kind === "narcotic_pca" && status === "confirmed" ? item.value : null;
  const missing = pca ? ["applied_at", "device_kind", "basal_rate", "concentration"].filter(key => !pca[key]) : [];
  if (pca?.pca_status === "enabled") {
    for (const key of ["bolus", "lockout_minutes"]) if (!pca[key]) missing.push(key);
  }
  const overLimit = !!pca && rxBolusExceedsLimit(pca);
  const delivery = pca && rxPcaDeliveryRule(pca.delivery_form);
  const reconfirm = missing.length > 0 || rxRateNeedsWeight(pca?.basal_rate) || overLimit ||
    !!pca && (pca.narcotic_status !== "narcotic" || !["enabled", "disabled"].includes(pca.pca_status) || !!delivery.missing);
  return {status: reconfirm ? "unconfirmed" : status, missing, overLimit, reconfirm,
    deliveryProblem: delivery?.missing && delivery.message};
}

function rxInstructionConfirmationLabel(check, detailed) {
  if (check.reconfirm) return "調剤には薬剤師の再確認が必要";
  if (detailed && check.status === "unconfirmed") return "薬剤師未確認（要確認）";
  if (detailed && check.status === "unknown") return "薬剤師の確認状態不明";
  return RX_IX_CONFIRM_STATES[check.status] || "薬剤師の確認状態不明";
}

function rxInstructionOrigin(item) {
  const source = {prescription: "前の処方", dispensing: "調剤記録"}[item.origin?.kind];
  return source && item.origin.version && `根拠 ${source}（第${item.origin.version}版）`;
}

// Without a prescription this is the short edit button. Review and history
// supply the same saved shape, including the resolved positions of this version.
function rxInstructionSummary(item, rx) {
  const kind = RX_IX_KINDS[item.kind] || "追加指示";
  const parts = [rx ? kind.split("（")[0] : kind];
  const v = item.status === "confirmed" ? item.value || {} : {};
  const details = [];
  if (item.status !== "confirmed") {
    parts.push(RX_IX_STATES[item.status] || "状態不明（要確認）");
  } else if (item.kind === "schedule") {
    parts.push(RX_IX_SCHED_PATTERNS[v.pattern] || v.pattern);
    if (v.weekdays?.length) parts.push(v.weekdays.map(d => RX_IX_WEEKDAYS[d] || d).join("・"));
    if (v.on_days && v.off_days) parts.push(`${v.on_days}日服用/${v.off_days}日休薬`);
    if (v.condition) parts.push("頓用条件 " + v.condition);
    if (v.dates?.length) parts.push(v.dates.length < 4 ? v.dates.join("・") : v.dates.length + "日指定");
    if (v.steps?.length) parts.push(`${v.steps.length}段階`);
    if (rx) details.push(...rxInstructionSchedule(v));
    else if (v.pattern === "prn_conditional") parts.push((item._needsReconfirm ? "前回の" : "") + "最短間隔 " + rxPrnInterval(v).text);
  } else if (item.kind === "packing") {
    if (rx) parts[0] = "包装";
    parts.push(({one_pack: "一包化", separate: "別包", excluded: "包外"})[v.method], v.group_label);
    const reasons = {...RX_PACK_EXCLUSIONS, crushed_separate: "粉砕後に別包", powder: "散剤", timing: "服用時点", dosage_form: "剤形"};
    if (v.reason) details.push("別包の理由 " + (reasons[v.reason] || "要確認"));
    if (v.exclusion_reason) details.push("包外の理由 " + (reasons[v.exclusion_reason] || "要確認"));
    if (v.exclusion_note) details.push("包外の補足 " + v.exclusion_note);
  } else if (item.kind === "processing") {
    parts.push(RX_IX_PROC_METHODS[v.method] || v.method);
    if (v.route) parts.push(RX_IX_PROC_ROUTES[v.route] || v.route);
    if (v.quantity) details.push("加工量 " + rxInstructionDose(v.quantity));
  } else if (rxIsInfusion(item)) {
    const pca = item.kind === "narcotic_pca";
    if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
    if (v.rate?.amount) parts.push("流量 " + rxInstructionRateLabel(v.rate));
    if (v.basal_rate?.amount) parts.push("基礎 " + rxInstructionRateLabel(v.basal_rate));
    else if (pca && rx) parts.push("基礎流量 未記載");
    if (rx && v.narcotic_status) parts.push(v.narcotic_status === "narcotic" ? "麻薬区分 麻薬" : "麻薬区分 不明");
    if (pca) parts.push(({enabled: "PCAあり", disabled: "PCAなし"})[v.pca_status] || "PCA不明");
    if (rx) details.push(...rxInstructionInfusion(v, pca));
    else if (v.pca_status === "enabled" && v.bolus) {
      parts.push("追加 " + rxRecordedQuantity(v.bolus.amount, v.bolus.unit), v.lockout_minutes && "ロックアウト " + v.lockout_minutes + "分");
    } else if (item.kind === "continuous_infusion" && v.applied_at) parts.push(v.applied_at.replace("T", " "));
    if (!rx && rxRateNeedsWeight(v.rate || v.basal_rate)) parts.push("体重未記載・流量比較不可");
  } else if (item.kind === "injection") {
    const {route, technique, delivery, dose} = rxInjectionParts(v);
    parts.push(route, technique, ...delivery, dose || "投与量の記載なし");
    if (rx) details.push(rxInstructionLine(...rxInjectionUseFields(v)));
  } else if (item.kind === "injection_mix") {
    const mode = rxInjectionModeLabel(v.prep_mode);
    if (!rx) parts[0] = mode;
    else if (v.prep_mode !== "admixture") parts.push(mode);
    if (v.bags) parts.push(`調製${v.bags}個`);
    if (v.total_volume?.amount) parts.push("仕上がり " + rxInstructionDose(v.total_volume));
  } else if (item.kind === "topical_mix") {
    if (!rx && v.base?.name) parts.push(`基剤 ${v.base.name}`);
    if (v.site?.location) {
      const side = {left: "左", right: "右", bilateral: "両側", unspecified: "左右指定なし"}[v.site.laterality];
      parts.push("部位 " + v.site.location + (side ? "（" + side + "）" : ""));
    }
  } else if (item.kind === "powder_liquid_mix") {
    if (v.dosage_form) parts.push(({powder: "散剤", granule: "顆粒", dry_syrup: "ドライシロップ", liquid: "液剤"})[v.dosage_form]);
    if (v.packets?.count) parts.push(`${v.packets.count}包`);
  } else if (item.kind === "mixing") {
    if (v.ratio_text) parts.push("原本の比率 " + v.ratio_text);
  }
  const confirmation = rxInstructionConfirmation(item);
  if (confirmation) parts.push(rxInstructionConfirmationLabel(confirmation, Boolean(rx)));
  if (confirmation?.reconfirm) {
    if (rx && confirmation.deliveryProblem) details.push(confirmation.deliveryProblem);
    if (confirmation.overLimit) {
      if (rx) details.unshift("追加1回量が上限量を超えています。");
      else parts.push("追加1回量が上限量を超えています");
    }
    if (rx && confirmation.missing.length) {
      details.unshift("確認記録はありますが、" + rxInstructionAxes(confirmation.missing) + "の記載がありません。");
    }
  }
  if (item.timings?.length) parts.push(item.timings.map(t => RX_TIMINGS[t] || t).join("・"));
  if (item._needsReconfirm) parts.push("前回Do再確認要");
  if (!rx) return rxInstructionLine(...parts);

  const {where, drugs} = rxInstructionTargets(item.targets || [], rx, v);
  const period = rxInstructionPeriod(item);
  if (["mixing", "topical_mix", "powder_liquid_mix", "injection_mix"].includes(item.kind)) {
    details.push(...rxInstructionMixture(v));
  }
  const check = v.confirmation;
  return [rxInstructionLine(where, ...parts), period, ...details, ...drugs,
    v.note && "補足 " + v.note,
    check && rxInstructionLine(check.evidence_source && "根拠資料 " + check.evidence_source,
      check.evidence_version && "根拠の版 " + check.evidence_version, check.evidence_date && "確認日 " + check.evidence_date),
    check?.note && "確認メモ " + check.note,
    rxInstructionOrigin(item),
  ].filter(Boolean).join("\n");
}

const RX_PACK_EXCLUSIONS = {moisture: "吸湿", light: "遮光", size: "大きさ", shape: "形", physician: "医師の指示",
  preference: "本人や家族の希望", prn: "頓用", other: "その他"};
const RX_PREP_KINDS = {one_pack: "一包化", crush: "粉砕", separate: "別包"};
// The fields every line of one rp shares (pharmacy_rp.RP_SHARED).
const RX_SHARED = ["usage", "line_kind", "kind_source", "timings", "per_day", "interval_days", "days", "times",
  "started_on", "ended_on", "route", "administration", "direction"];
const RX_INPUT = {
  drug_name: {maxLength: 180}, usage: {maxLength: 150}, comment: {maxLength: 200},
  days: {min: "1", max: "999"}, times: {min: "1", max: "999"}, per_day: {min: "1", max: "99"},
  interval_days: {min: "1", max: "31"}, administration: {maxLength: 100},
};
// A saved line or group must keep the same ordinal when loaded into the RP table.
// Legacy records without RP numbers can use individual rows, never inferred RP targets.
function rxCheckedTargets(rx) {
  if (!rx?.prescription_id || rx.rows || rx.unreadable_targets) return rx;
  const lines = rx.lines || [], shown = rx.rp_numbers;
  const targets = (rx.instructions || []).flatMap(item => item.targets || []).filter(t => t?.scope === "rp");
  const stored = lines.some(line => line.rp_no != null);
  if (!stored && !targets.length && !shown?.length) return rx;
  let count = 0;
  const valid = (!shown?.length || shown.length === lines.length) && lines.every(({rp_no}, i) => {
    const number = stored || targets.length ? rp_no : shown[i];
    // A removed line may leave a gap. Only RP targets require every number to remain.
    if (!Number.isInteger(number) || number < 1 || number < count || (targets.length && number > count + 1)) return false;
    count = number;
    return !shown?.length || shown[i] === count;
  });
  if (valid && targets.every(t => Number.isInteger(t.number) && t.number > 0 && t.number <= count)) return rx;
  return {...rx, unreadable_targets: ["instructions"], instructions: [], prep_groups: [], mixes: []};
}

// The rp of each line as stored, else neighbours whose shared fields are equal (pharmacy_rp.rp_numbers).
function rxRpNumbers(lines) {
  if (lines.length && lines.every(line => Number.isInteger(line.rp_no))) return lines.map(line => line.rp_no);
  const shared = line => JSON.stringify(RX_SHARED.map(key => line[key] ?? null));
  let current = 0, previous = null;
  return lines.map(line => {
    const key = shared(line);
    if (!current || key !== previous) {current++; previous = key;}
    return current;
  });
}
const RX_EP_ERRORS = {
  "drug_name.selection": "薬品情報が変わりました。候補を選び直してください。",
  drug_name: "薬品名とコードを照合してください。名称は180バイトまでです。",
  code_system: "薬品のコード種別と剤形を確認してください。",
  drug_code: "医薬品・材料は9桁、YJ・一般名は12桁です。原本を確認してください。",
  "drug_code.patient_choice": "患者希望用の請求コードは使用できません。処方の薬品コードを原本で確認してください。",
  usage: "正式な用法名を確認してください。原文は150バイトまでです。",
  "direction.form": "用法に合う剤形を選んでください。",
  "direction.form.product": "薬品と剤形が合いません。原本を確認してください。",
  "direction.form_name": "剤形名は不明の場合のみ6バイトまでです。",
  "direction.code": "用法を検索し直して、候補から選んでください。",
  "direction.edition": "用法マスタの版が変わりました。再読み込みが必要です。",
  "direction.extra": "用法の続きに条件や時刻、回数を記入してください。",
  "direction.side": "部位に左・右・両側のいずれかを明記してください。",
  "direction.site": "部位の補足を追加してください。",
  "direction.site_mismatch": "用法と部位が合いません。",
  "direction.single": "補足の1回使用量と薬の分量が合いません。",
  "direction.supplements": "補足は重複を避け、1件150バイトまでで記入してください。",
  "dosage.amount": "分量は0より大きい数で、整数6桁・小数5桁までです。",
  "dosage.amount.sheet": "この薬品はシート数を整数で記録します。原本を確認してください。",
  "dosage.amount.cycle7": "原本と照合してください。個数での記録条件は1日1回・1個、7日分の整数倍です。",
  "dosage.amount.cycle28": "原本と照合してください。錠数での記録条件は1日1回・1錠、28日分の整数倍です。",
  "dosage.unit": "薬品の単位を確認してください。18バイトまでです。",
  "dosage.potency": "非力価・力価のいずれかを選んでください。",
  "dosage.standard_unit": "換算先の標準単位を確認してください。",
  "dosage.conversion": "処方の単位と標準単位が異なる場合のみ、標準単位と換算係数を入力してください。",
  "dosage.single": "1回量は1日量以下で、回数があれば合計を1日量に合わせてください。",
  "dosage.portions": "不均等量は2〜5回分です。回数と1日量の合計を確認してください。",
  route: "投与経路と用法を確認してください。",
  interval_days: "間隔は1〜31日の整数です。隔日の場合は2日です。",
  timings: "服用時点が用法と合いません。",
  per_day: "1日の回数を用法に合わせてください。頓用や回数に幅がある用法では空欄にします。",
};
// Keep recorded decimals and fractions as text. Do not join the amount to a numeric package size.
function rxRecordedQuantity(value, unit = "") {
  return String(value === "" || value == null ? "—" : value) + (/^[\p{N}.．,，]/u.test(unit) ? " " : "") + (unit || "");
}
function rxPortionCode(code) {
  return "時点コード" + (code === "空欄" ? "「空欄」" : " " + (code || "空欄"));
}
// The paper view preserves even wholly blank 221 slots. The prescription and its copy omit an empty series.
function rxPortionText(amounts, codes) {
  if (!Array.isArray(codes) || codes.length !== amounts.length) return amounts.join("・");
  return amounts.map((amount, i) => amount + "（" + rxPortionCode(codes[i]) + "）").join("・");
}
// The server validates the numbers. Allow only its spelling changes and the prescribed
// rounding of 211. Compare as strings, including each of the doses and both sides of a fraction.
function rxReviewedAmount(value, coefficient = false) {
  if (!/^[0-9０-９]+(?:[.．/／][0-9０-９]+)?$/.test(value)) return value;
  const text = value.normalize("NFKC");
  if (text.includes("/")) return text.split("/").map(part => part.replace(/^0+(?=\d)/, "")).join("/");
  const [whole, tail = ""] = text.split(".");
  const head = whole.replace(/^0+(?=\d)/, "");
  if (coefficient && tail.length > 5) {
    const digits = String(BigInt(head + tail.slice(0, 5)) + (tail[5] >= "5" ? 1n : 0n)).padStart(6, "0");
    return rxReviewedAmount(digits.slice(0, -5) + "." + digits.slice(-5));
  }
  const fraction = tail.replace(/0+$/, "");
  return fraction ? head + "." + fraction : head;
}
// Compare as reviewed by the prescription preview. Keep the original spelling
// in the fields, the comparison panel and the request.
function rxReviewedDosage(dose) {
  if (!Array.isArray(dose?.portions) ||
      ![dose.amount, dose.single, dose.conversion, dose.unit, dose.standard_unit, ...dose.portions]
        .every(value => typeof value === "string")) return dose;
  return {...dose, amount: rxReviewedAmount(dose.amount), single: rxReviewedAmount(dose.single),
    portions: dose.portions.map(value => rxReviewedAmount(value)), conversion: rxReviewedAmount(dose.conversion, true),
    unit: dose.unit.normalize("NFKC"), standard_unit: dose.standard_unit.normalize("NFKC")};
}
// Keep the same decimal notation for the fields, the confirmation and the history.
const RX_QUANTITY = new Intl.NumberFormat("ja-JP", {useGrouping: false, maximumSignificantDigits: 17});
function rxQuantity(amount, unit) {
  const gap = /^[\p{N}.．,，]/u.test(unit || "") ? " " : "";
  return RX_QUANTITY.format(amount) + gap + (unit || "");
}
const rxNumber = value => String(value ?? "").trim() === "" ? null : Number(value);
// A value changed by the screen tells the form it changed, as typing would (dirty tracking and problems listen).
// The event is marked: the field's own listeners tell it from typing, so a filled value is not taken for a hand one.
// ``byStaff`` is a value the staff chose from a list (a drug, a usage, a source): the field still tells it from typing,
// but the form counts it as the staff's own edit, unlike a value the screen derived.
function rxNotify(node, {byStaff = false} = {}) {
  if (!node.dispatchEvent) return;
  const event = new Event("input", {bubbles: true});
  event.rxFilled = true;
  if (byStaff) event.rxByStaff = true;
  node.dispatchEvent(event);
}
// An input the staff made: typed, or chosen from a list.
const rxByStaff = event => !event?.rxFilled || event.rxByStaff === true;
const rxInput = (row, key) => row.querySelector(`[name="${key}"]`);
function rxControl(name, value, label, attrs = {}) {
  const text = typeof value === "number" && attrs.inputMode === "decimal" ? rxQuantity(value) : String(value ?? "");
  const input = el("input", null, "", {name, value: text, autocomplete: "off", ...attrs});
  input.setAttribute("aria-label", label);
  Object.assign(input, RX_INPUT[name] || {});
  return input;
}
// Controls the Enter key walks through, in the order of the page (design 3.4).
function rxEnter(control) {control.dataset.enter = "1"; return control;}

// Keep the dictionary spelling (including full-width digits) and its ambiguity
// check. Emphasis helps compare strengths but never participates in matching.
function rxPrescriptionChoice(item, id, items) {
  const option = rxDrugChoice(item, id, items);
  const label = option.querySelector(".rx-choice-name");
  const marks = option.querySelector(".rx-choice-marks");
  const parts = item.name.split(/([0-9０-９]+(?:[.,．，][0-9０-９]+)*\s*(?:mcg|mg|μg|g|ml|ｍｇ|ｍＬ|ｇ|㎎|㎍|㎖|[%％]|錠|カプセル|包|滴|単位))/iu);
  if (parts.length > 1) {
    label.textContent = "";
    label.append(...parts.map((part, i) => i % 2 ? el("strong", part) : part));
  }
  option.append(marks);
  option.setAttribute("aria-label", [item.name, option.querySelector(".rx-choice-sub").textContent,
    ...[...marks.children].map(mark => mark.textContent)].filter(Boolean).join("、"));
  return option;
}

function drugPicker(row, name, line) {
  const current = el("p", "", "rx-code hc-quiet", {role: "status"});
  const choices = el("div", null, "rx-choices", {id: name.id + "-choices", role: "listbox", "aria-label": "薬剤の候補"});
  const {drug_code: code, code_system: system, unit} = row.inputs;
  // A chosen or saved receipt identifier stays in the model. Only mount the manual
  // controls while specifying a drug by hand, never as a readout of a receipt number.
  const entry = el("div", null, "rx-product-entry");
  const fields = el("div", null, "rx-product-codes", system, code);
  const manual = el("button", "候補にない薬", "text-button", {type: "button"});
  const retry = el("button", "再検索", "text-button rx-drug-retry", {type: "button", hidden: true});
  const cancel = el("button", "元の薬に戻す", "text-button rx-drug-cancel", {type: "button", hidden: true});
  const showManual = () => {
    if (entry.firstChild !== fields) entry.replaceChildren(fields);
  };
  const showEntry = () => {
    if (system.value && code.value && !rxPublicDrugCode({code_system: system.value, drug_code: code.value})) entry.replaceChildren();
    else if (code.value || system.value) showManual();
    else if (name.value.trim()) entry.replaceChildren(manual);
    else entry.replaceChildren();
  };
  row.manualEntry = () => entry.firstChild === fields;
  row.showProductEntry = showEntry;
  row.productEntry = entry;
  // Closing a list on blur must not move an action out from under the pointer.
  for (const action of [manual, retry, cancel]) action.onmousedown = event => event.preventDefault();
  manual.onclick = () => {
    close();
    showManual();
    // The choice now needs two code fields. Refresh the jumps before focus enters the first.
    rxNotify(system);
    system.focus();
  };
  name.setAttribute("role", "combobox");
  name.setAttribute("aria-autocomplete", "list");
  name.setAttribute("aria-controls", choices.id);
  let token = 0, timer, pending, active = -1, searchFor = "";
  let previous = null;
  row.composingDrug = false;
  const close = () => {
    token++;
    searchFor = "";
    if (timer) clearTimeout(timer);
    timer = null;
    pending?.abort();
    pending = null;
    active = -1;
    retry.hidden = true;
    choices.replaceChildren();
    name.removeAttribute("aria-activedescendant");
    name.setAttribute("aria-expanded", "false");
    current.textContent = "";
  };
  const selection = () => ({
    code: row.dataset.code, code_system: row.dataset.system, name: row.dataset.name,
    form_code: row.selectedProduct?.form_code ?? row.dataset.form, unit: row.dataset.masterUnit, selection_digest: row.selectionDigest,
    adopted: row.dataset.adopted === "" ? null : row.dataset.adopted === "1",
    generic_name: row.selectedIngredient, generic: row.selectedProduct?.generic,
  });
  const select = (item, {picked = false, restoring = false} = {}) => {
    const prior = previous?.item || selection();
    const priorDigest = prior.selection_digest;
    row.selectionDigest = typeof item.selection_digest === "string" && /^[a-f0-9]{64}$/.test(item.selection_digest)
      ? item.selection_digest : null;
    row.selectedIngredient = row.selectionDigest ? item.generic_name : null;
    row.selectedProduct = picked ? {generic: item.generic, form_code: item.form_code} : null;
    const next = item.code || "";
    // A copied prescription retains the recorded name, not a live search digest.
    const changed = prior.code && (prior.code !== next || prior.code_system !== item.code_system ||
      (priorDigest && priorDigest !== row.selectionDigest) || rxDrugKey(prior.name) !== rxDrugKey(item.name) ||
      (prior.unit && prior.unit.normalize("NFKC") !== (item.unit || "").normalize("NFKC")));
    const mismatch = !prior.code && unit.value.trim() && item.unit &&
      unit.value.trim().normalize("NFKC") !== item.unit.normalize("NFKC");
    // An unresolved read may carry a full dose before its first selection. Do not carry a
    // product-specific conversion or potency to a new product, including a revised master.
    const reviewRead = picked && !restoring && row.closest("form")?.readOriginal?.(row) &&
      (changed || !priorDigest || !row.selectionDigest);
    if (picked && !restoring && (changed || reviewRead || mismatch)) row.checkAmount("薬品を変更", {product: true, reviewRead});
    if (next) previous = null;
    row.editingProduct = Boolean(previous);
    cancel.hidden = !previous;
    // Keep a recorded amount and its unit together when changing products.
    // Doses typed before picking a drug still get that drug's missing unit.
    if (!row.hasAmount() && (row.masterUnitFilled || (picked && changed))) unit.value = "";
    code.value = next;
    system.value = RX_CODE_SYSTEMS[item.code_system] ? item.code_system : "";
    row.dataset.code = next;
    row.dataset.system = system.value;
    row.dataset.name = item.name || "";
    row.dataset.form = item.form_code == null ? "" : String(item.form_code);
    row.dataset.adopted = item.adopted === true ? "1" : item.adopted === false ? "0" : "";
    row.setMasterUnit(item.unit);
    showEntry();
    close();
    row.refreshMarks();
    row.drugChanged?.();
  };
  cancel.onclick = () => {
    const form = row.closest("form");
    const scope = form?.drugSearchScope?.();
    if (!previous || !row.isConnected || previous.turn !== form?.actorTurn || (scope && !scope())) return;
    name.value = previous.item.name;
    select(previous.item, {picked: previous.picked, restoring: true});
    rxNotify(name, {byStaff: true});
    name.focus();
  };
  select({code: line.drug_code, code_system: line.code_system, name: line.drug_name, form_code: line.form_code,
    unit: line.masterUnit, adopted: line.adopted, selection_digest: line.selection_digest});
  const failure = message => {
    current.textContent = message;
    retry.hidden = false;
  };
  const lookup = async () => {
    if (row.composingDrug || (pending && name.value.trim() === searchFor)) return;
    close();
    const query = name.value.trim(), version = token;
    if (!query) {current.textContent = "薬剤名の一部を入力してください。"; return;}
    const parent = row.parentNode, scope = row.closest("form")?.drugSearchScope?.();
    const fresh = () => version === token && row.isConnected && parent === row.parentNode &&
      name.value.trim() === query && (!scope || scope());
    if (!fresh()) return;
    searchFor = query;
    pending = new AbortController();
    current.textContent = "薬剤マスターを検索しています…";
    try {
      // Adopted and recently used drugs first, ranked before the cut (design 3.12); api/drugs stays ledger-free.
      const data = await api("hc/pharmacy/drug-search", {q: query, prescription: "1"}, {signal: pending.signal});
      if (!fresh()) return;
      if (data.status !== "active") {
        failure({unapproved: "辞書未承認", unconfigured: "辞書未設定"}[data.status] || "辞書を確認できません。");
        return;
      }
      const results = data.items.map((item, i) => {
        const choice = rxPrescriptionChoice(item, choices.id + "-" + i, data.items);
        // Keep focus on the text field so a pointer selection survives blur.
        choice.onmousedown = event => event.preventDefault();
        choice.onclick = () => {
          if (choice.disabled || version !== token) return;
          if (!fresh()) {close(); return;}
          name.value = item.name;
          select(item, {picked: true});
          rxNotify(name, {byStaff: true});
          (row.amountTarget?.() || row.inputs.amount).focus();
        };
        return choice;
      });
      choices.replaceChildren(...results);
      name.setAttribute("aria-expanded", String(data.items.length > 0));
      current.textContent = data.items.length ? rxDrugCount(data) : "候補なし。薬品名や規格を変えて検索できます。";
    } catch {
      if (fresh()) failure("薬品を検索できません。");
    } finally {
      if (version === token && !fresh()) close();
      else if (version === token) pending = null;
    }
  };
  retry.onclick = () => {name.focus(); return lookup();};
  const changed = event => {
    // A cancelled composition can restore the spelling of the selected drug.
    if (row.composingDrug || event?.isComposing) {close(); return;}
    // Some IMEs send the committed input again, even after the reply has arrived.
    const query = name.value.trim();
    if (!event?.rxFilled && query && query === searchFor) {
      // A duplicate input cannot invalidate a request for the same committed edit.
      if (event && !timer) event.rxFilled = true;
      return;
    }
    if (row.dataset.name && query !== row.dataset.name) {
      if (row.dataset.code && row.dataset.system && !event?.rxFilled) {
        previous = {item: selection(), picked: Boolean(row.selectedProduct), turn: row.closest("form")?.actorTurn};
      }
      select({});
    } else if (!row.dataset.name && row.dataset.code) {
      row.dataset.name = query;
      row.syncUnit();
    }
    else close();
    if (!row.dataset.code && !system.value && !event?.rxFilled) showEntry();
    if (event?.rxFilled || !query || row.dataset.code) return;
    searchFor = query;
    const turn = token;
    timer = setTimeout(() => {
      if (turn === token && row.isConnected) return lookup();
    }, 120);
  };
  row.reselectDrug = () => {
    name.focus();
    name.select?.();
    return lookup();
  };
  name.addEventListener("compositionstart", () => {row.composingDrug = true; close();});
  name.addEventListener("compositionend", () => {row.composingDrug = false; changed();});
  name.addEventListener("input", changed);
  name.addEventListener("blur", () => {if (timer || pending || choices.children.length) close();});
  name.addEventListener("keydown", event => {
    if (rxEditingKey(event)) return;
    if (row.composingDrug) {event.stopPropagation(); return;}
    if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey && event.key !== "Tab") return;
    const options = [...choices.children].filter(item => !item.disabled);
    if (event.key === "Escape" && searchFor) {
      event.preventDefault(); event.stopPropagation(); close();
    } else if (event.key === "ArrowDown" && name.value.trim() && !choices.children.length && !pending && !timer) {
      event.preventDefault();
      if (row.dataset.code) row.reselectDrug();
      else lookup();
    } else if (options.length && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      const down = event.key === "ArrowDown";
      if (active >= 0) options[active].setAttribute("aria-selected", "false");
      active = active < 0 ? (down ? 0 : options.length - 1) : (active + (down ? 1 : -1) + options.length) % options.length;
      options[active].setAttribute("aria-selected", "true");
      name.setAttribute("aria-activedescendant", options[active].id);
      options[active].scrollIntoView({block: "nearest"});
    } else if (event.key === "Enter" && (searchFor || (name.value.trim() && !row.dataset.code && !row.manualEntry()))) {
      event.preventDefault();
      if (pending || event.repeat) return;
      if (timer || !searchFor || !retry.hidden) lookup();
      else if (active >= 0) options[active].click();
    } else if (event.key === "Tab" && (choices.children.length || timer || pending)) {
      // Leaving the lookup without a selection never commits a candidate.
      close();
    }
  });
  row.closeDrugPicker = close;
  row.choosingDrug = () => Boolean(row.composingDrug || timer || pending || choices.children.length);
  for (const field of [row.inputs.drug_code, row.inputs.code_system]) field.addEventListener("input", () => {
    if (row.dataset.code === row.inputs.drug_code.value.trim() && row.dataset.system === row.inputs.code_system.value) return;
    row.selectionDigest = row.selectedIngredient = row.selectedProduct = null;
    showManual();
    // A read line may have an amount but no prior product. A paste and the
    // first keystroke must invalidate the same product-specific information.
    const reviewRead = Boolean(row.closest("form")?.readOriginal?.(row));
    if (row.dataset.code || previous || reviewRead) row.checkAmount("薬品の指定を変更", {product: true, reviewRead});
    previous = null;
    row.editingProduct = false;
    cancel.hidden = true;
    if (row.masterUnitFilled && !row.hasAmount()) row.inputs.unit.value = "";
    row.setMasterUnit("");
    row.dataset.code = row.inputs.drug_code.value.trim();
    row.dataset.system = row.inputs.code_system.value;
    row.dataset.name = name.value.trim();
    row.dataset.adopted = row.dataset.form = "";
    close();
    row.refreshMarks();
    row.drugChanged?.();
  });
  return el("div", null, "rx-search", current, retry, choices, cancel);
}

const RX_DOTS = () => {
  const mark = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  mark.setAttribute("viewBox", "0 0 24 24");
  mark.setAttribute("aria-hidden", "true");
  mark.setAttribute("class", "rx-dots");
  for (const y of [5.5, 12, 18.5]) {
    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("cx", "12"); dot.setAttribute("cy", String(y)); dot.setAttribute("r", "1.8");
    mark.append(dot);
  }
  return mark;
};
// The ︙ button of a row; the table opens its menu (design 3.4).
function rxMenuButton(label) {
  const button = el("button", null, "rx-op", {type: "button", "aria-haspopup": "menu", "aria-expanded": "false"});
  button.setAttribute("aria-label", label);
  button.append(RX_DOTS());
  return button;
}

// Compare positive quantities in hundred-thousandths, keeping a fraction's
// denominator intact. Never replace a raw input with this comparison value.
function rxDoseUnits(value) {
  const text = rxReviewedAmount(value);
  if (!/^\d{1,6}(?:\.\d{1,5})?$/.test(text) || text === "0") return null;
  const [whole, decimals = ""] = text.split(".");
  return BigInt(whole + decimals.padEnd(5, "0"));
}
// Match the 211 potency conflict in pharmacy_jahis_rx._apply_conversion while editing.
const RX_COUNTED_UNITS = new Set(["錠", "カプセル", "丸", "包", "枚", "個", "本", "瓶", "管", "筒", "袋", "缶",
  "容器", "キット", "組", "セット", "シート", "カセット", "シリンジ", "ブリスター"]);
function rxEquivalentQuantity(dose, master = dose.standard_unit) {
  const {amount, unit, potency, conversion, standard_unit: standard} = dose;
  if (![amount, unit, conversion, standard, master].every(value => typeof value === "string" && value.trim())) return "";
  const from = unit.normalize("NFKC"), to = standard.normalize("NFKC");
  if (from === to || to !== master.normalize("NFKC") || !["1", "2"].includes(potency) ||
      (potency === "2" && RX_COUNTED_UNITS.has(from))) return "";
  // The recorded amount already reflects the current split. Both factors are in
  // hundred-thousandths, so the product keeps all ten decimal places.
  const quantity = rxDoseUnits(amount), factor = rxDoseUnits(conversion);
  if (!quantity || !factor) return "";
  const digits = String(quantity * factor).padStart(11, "0");
  const value = rxReviewedAmount(digits.slice(0, -10) + "." + digits.slice(-10));
  return "薬価単位 " + rxRecordedQuantity(value, standard) + "相当";
}
function rxConversionDetails(dose, source, position) {
  const {unit, conversion, standard_unit: standard} = dose;
  if (!conversion) return [];
  // A paper original can have a coefficient alone. Never borrow a unit from another layer.
  if (!unit || !standard) return ["単位変換係数 " + conversion, standard && "標準単位 " + standard].filter(Boolean);
  const parts = ["換算 " + rxRecordedQuantity("1", unit) + "＝" + rxRecordedQuantity(conversion, standard)];
  if (source && source.read_source_kind !== "techo" && source.source_kind !== "techo" &&
      source.header?.read_source_kind !== "techo" && !source.unverified_products?.includes(position)) {
    const equivalent = rxEquivalentQuantity(dose, source.product_units?.[position]);
    if (equivalent) parts.push(equivalent);
  }
  return parts;
}
function rxDoseRatio(value) {
  const text = rxReviewedAmount(value);
  if (/^[1-9]\d*\/[1-9]\d*$/.test(text) && text.length <= 12) {
    const [top, bottom] = text.split("/");
    return [BigInt(top) * 100000n, BigInt(bottom)];
  }
  return [rxDoseUnits(text), 1n];
}
// null distinguishes an invalid dose from a valid one that disagrees with
// the amount. Only the editor can compare against an upper bound without a count.
function rxDoseMatchesTotal(value, count, total) {
  const [dose, divisor] = rxDoseRatio(value);
  if (!dose) return null;
  if (!total) return false;
  return count === null ? dose <= total * divisor : dose * BigInt(count) === total * divisor;
}
// 221 fixes the number and order of doses. 241 requires a single dose and an explicit
// frequency. Only the original scan row can supply either constraint.
function rxReadDoseCounts(row) {
  const form = row.closest("form");
  if (row.epForm !== "1" || !form?.readOriginal?.(row)) return null;
  const dose = row.line.dosage;
  const details = form.grid.record.paper_instruction_extract?.dosage_details;
  const source = Number.isInteger(row.loadedPosition) && Array.isArray(details) &&
    details.find(item => item?.line === row.loadedPosition);
  const count = source?.single_count;
  if (Number.isInteger(count) && count >= 1 && count <= 99) return {singleCount: count};
  // A conflicting 221 leaves both draft amounts blank. Its original
  // instruction fixes only the slot count, so the amounts can be corrected.
  const assigned = dose?.portions?.length ? dose.portions : null;
  const original = assigned || (!dose?.amount && source?.portions);
  if (!Array.isArray(original) || original.length < 2 || original.length > row.portions.length) return null;
  return {readCount: original.length, readPortions: source?.portions_conflict ? null : assigned};
}

function rxChangedPortions(original, parts) {
  return original.flatMap((amount, n) => rxDoseUnits(amount) !== rxDoseUnits(parts[n] || "") ? [n] : []);
}

function rxDoseSupplementIssues(rp, prefix, readCount, matchesDose) {
  return rp.directions.conflictingSupplements(readCount, matchesDose).map(({input, text, shared}) =>
    [input, shared ? text : prefix + text, "direction.extra", shared]);
}

// Keep local validation and the open editor on the same fixed-precision calculation.
function rxPortionCheck(row, open, proposedDaily = undefined) {
  const parts = rxPortions(row), daily = proposedDaily ?? row.dailyCount;
  const total = rxDoseUnits(row.inputs.amount.value.trim());
  const {readCount = 0, singleCount = 0, readPortions} = rxReadDoseCounts(row) || {};
  const state = {parts, total, readCount, singleCount};
  const original = readCount || singleCount;
  const rp = row.closest(".rx-rp");
  if (original) {
    const prefix = readCount ? "読み取った内訳は" + readCount + "回分です。" : "原本では1日" + singleCount + "回です。";
    const issues = rxDoseSupplementIssues(rp, prefix, original);
    if (daily !== original && (daily || singleCount)) {
      const {per_day, usage} = rp.inputs;
      const target = per_day.readOnly || Number(per_day.value) === original ? usage : per_day;
      const message = target === usage ? "用法を確認してください。" : "用法と1日の回数を確認してください。";
      issues.unshift([target, prefix + message, "per_day"]);
      return {...state, countIssues: issues, pending: issues[0][1]};
    }
    if (issues.length) state.countIssues = issues;
    // A switched 241 still needs its single dose. Do not request extra slots
    // or report a balanced total for an alternative the scan cannot accept.
    if (singleCount) return {...state, pending: "原本に1回量の記載があります。"};
  }
  if (!parts.length && !readCount && !open) return state;
  const unit = row.inputs.unit.value.trim().normalize("NFKC");
  if (row.more.single.value.trim()) state.pending = "1回量と不均等量のどちらかを入力してください。";
  else if (row.epForm !== "1") state.pending = "内服の1日量を確認してください。";
  else if (!total) state.pending = "1日量を確認してください。";
  else if (!unit || /[\s,"'\p{C}]/u.test(unit) || /^[\d.]+$/.test(unit) || new TextEncoder().encode(unit).length > 18) {
    state.pending = unit ? RX_EP_ERRORS["dosage.unit"] : "単位を入力してください。";
    if (unit) state.issue = [row.inputs.unit, state.pending];
  } else if (!row.inputs.potency.value || row.amountCheck || row.editingProduct) {
    state.pending = "薬品と用量・単位・力価区分を確認してください。";
  } else if (rp) state.pending = rp.directions.countProblem();
  if (!parts.length && !readCount) return state;
  const at = (index, hint, message) => ({...state, hint, issue: [row.portions[index], (index + 1) + "回目" + message]});
  const count = daily || readCount || Math.max(2, parts.length);
  const validCount = Number.isInteger(count) && count >= 2 && count <= row.portions.length;
  if (!validCount || parts.length > count) {
    const extra = parts.findIndex((part, i) => part && (!validCount || i >= count));
    const message = readCount ? "読み取った内訳は" + count + "回分です。" : "1日" + count + "回の用法を確認してください。";
    return at(extra, readCount ? "原本を確認" : "用法の回数を確認", "の量が残っています。" + message);
  }
  let sum = 0n;
  for (let i = 0; i < count; i++) {
    if (!parts[i]) return at(i, "未入力", "の量を入力してください。");
    const dose = rxDoseUnits(parts[i]);
    if (dose === null) return at(i, "正の数で整数6桁・小数5桁まで", "の" + RX_EP_ERRORS["dosage.amount"]);
    sum += dose;
  }
  if (!state.pending) {
    if (readPortions) state.readChanges = rxChangedPortions(readPortions, parts);
    // Only a complete, balanced breakdown can provide a missing comparison.
    if (!original && rp) {
      const entered = !daily && sum === total ? parts.length : 0;
      const prefix = daily ? "用法は1日" + daily + "回です。" : entered ? "入力した内訳は" + entered + "回分です。" : "";
      const issues = rxDoseSupplementIssues(rp, prefix, 0, entered ? n => n === entered : null);
      if (issues.length) state.countIssues = issues;
    }
    if (state.countIssues && sum === total) state.pending = state.countIssues[0][1];
    else state.sum = sum;
  }
  return state;
}
const RX_SINGLE_FROM_PORTIONS = "原本の1回量を確認。各回が空欄なら「1回量に戻す」を選べます。";
function rxDoseProblems(row, check = rxPortionCheck(row), proposedDaily = undefined) {
  const {parts, total, sum, issue, readCount, singleCount} = check, single = row.more.single;
  const value = single.value.trim();
  if (!parts.length && !value && !readCount && !singleCount) return [];
  const issues = [];
  if (readCount && !parts.length && value) {
    issues.push([single, "原本には各回の量があります。1回量を空にして「不均等」で入力してください。"]);
    return issues.concat(check.countIssues || []);
  }
  if (singleCount && !value) {
    const target = row.portionTarget("single");
    issues.push([target, target === row.portionTotal ? RX_SINGLE_FROM_PORTIONS : "原本の1回量を入力してください。", "dosage.single"]);
  }
  if (parts.length && value) issues.push([single, "不均等量と1回量は併記できません。"]);
  if (row.epForm !== "1") {
    const message = row.epForm === "2" && !parts.length && value ?
      "頓服では" + single.rxFieldName + "を空にしてください。" : "1回量の併記・不均等量は内服のみです。";
    issues.push([parts.length ? row.portions[0] : single, message]);
  }
  const daily = singleCount || (proposedDaily ?? row.dailyCount);
  if (parts.length || readCount) {
    if (issue) issues.push(issue);
    else if (!total && row.inputs.amount.value.trim()) issues.push([row.inputs.amount, RX_EP_ERRORS["dosage.amount"]]);
    else if (sum !== undefined && sum !== total) {
      issues.push([row.portionTotal, "内訳合計と1日量が合いません。各回の量と1日量を確認してください。"]);
    } else if (check.readChanges) {
      for (const n of check.readChanges) {
        issues.push([row.portions[n], (n + 1) + "回目の量が原本と異なります。", "dosage.portions"]);
      }
    }
  } else if (value) {
    const [dose, divisor] = rxDoseRatio(value);
    // A 241 fraction must first be a possible single dose without a count.
    // Compare by cross multiplication, including a count supplied only in 181.
    const matches = dose && total && dose <= total * divisor ? count => dose * BigInt(count) === total * divisor : null;
    const original = singleCount && rxDoseUnits(row.line.dosage.amount);
    if (!dose) issues.push([single, "1回量は正の数か、分子と分母を合わせて11桁までの分数で入力してください。"]);
    else if (original) {
      // A matching 241 is independent of edits to either the usage or the daily amount.
      if (dose * BigInt(singleCount) !== original * divisor) {
        issues.push([single, "原本の1回量と1日の回数を確認してください。", "dosage.single"]);
      } else if (total !== original) {
        issues.push([row.inputs.amount, "原本の1日量を確認してください。", "dosage.single"]);
      }
    } else if (total && (!matches || Number.isInteger(daily) && daily >= 1 && daily <= 99 && !matches(daily))) {
      issues.push([single, RX_EP_ERRORS["dosage.single"]]);
    }
    const rp = row.closest(".rx-rp");
    if (!daily && matches && rp && row.epForm === "1" && !rp.directions.countProblem()) {
      issues.push(...rxDoseSupplementIssues(rp, "1回量×回数が1日量と合いません。", 0, matches));
    }
  }
  // Explicit usage counts are reported once for the Rp. The breakdown still
  // needs their result to avoid showing a misleading match in the open panel.
  if (check.countIssues && (readCount || singleCount || !daily)) issues.push(...check.countIssues);
  return issues;
}

// The stored dose belongs to the row loaded by rxStoredLines (or the current scan).
// Never join by drug name, displayed row number, or a guessed order of meal times.
function rxPortionReference(row, {parts, readChanges}) {
  const grid = row.closest("form")?.grid;
  const record = grid?.portionSource?.(row);
  if (!record) return {};
  const {read, saved, codes} = record, dose = saved.dosage;
  const original = dose.portions;
  if (!Array.isArray(original) || !original.length) return {};
  // The scan fixes amounts by slot even if the timing codes cannot be attached.
  const reference = {dose, changed: readChanges};
  const recorded = Array.isArray(codes) && codes.length > 0;
  if (recorded && (codes.length !== original.length || !codes.every(code => typeof code === "string"))) {
    return {...reference, note: "元の時点コードと各回の対応を確認できません。原本を確認してください。" +
      codes.filter(code => typeof code === "string").map(rxPortionCode).join("・")};
  }
  const current = {...rxDrugValues(row), ...grid.rpOf(row).values()};
  // The scan omits blank schedule fields. The editor shows a fixed master count
  // even when 111 omitted it. Compare that projection only for the same usage.
  const interval = read ? saved.interval_days ?? null : saved.interval_days;
  const perDay = read ? saved.per_day ?? row.line.direction_master?.per_day ?? null : saved.per_day;
  const changed = readChanges ?? rxChangedPortions(original, parts);
  const aligned = !row.editingProduct && !row.amountCheck && row.epForm === "1" && !saved.unreadable_direction &&
    current.direction.code && current.drug_code && !current.dosage.single &&
    current.per_day === perDay && current.interval_days === interval &&
    ["drug_name", "drug_code", "code_system", "usage", "direction"].every(key => rxEqual(current[key], saved[key])) &&
    rxEqual([...current.timings].sort(), [...(saved.timings || [])].sort()) &&
    rxDoseUnits(current.dosage.amount) === rxDoseUnits(dose.amount) &&
    current.dosage.unit === dose.unit && current.dosage.potency === dose.potency &&
    (!row.dailyCount || row.dailyCount === original.length) && parts.length <= original.length;
  if (!aligned || changed.length > 1) {
    if (!recorded) return reference;
    const amounts = original.map(value => rxRecordedQuantity(value, dose.unit));
    return {...reference, note: "時点コードと各回の対応を確認できません。元の記録　" + rxPortionText(amounts, codes)};
  }
  return {codes: recorded ? codes : null, dose, changed};
}

// The sum uses only the prescribed unit on this line. A conversion, a dispensed
// quantity or an additional instruction never contributes to it.
function rxPortionComparison(row, check, unit) {
  const {sum, total, issue, pending} = check;
  if (pending) return pending;
  const daily = "1日量 " + rxRecordedQuantity(rxReviewedAmount(row.inputs.amount.value.trim()), unit);
  if (issue) return daily;
  if (sum === undefined) return daily + "　各回の量を入力してください。";
  const digits = String(sum).padStart(6, "0");
  const amount = rxReviewedAmount(digits.slice(0, -5) + "." + digits.slice(-5));
  const comparison = daily + " ／ 内訳合計 " + rxRecordedQuantity(amount, unit);
  if (!check.readChanges?.length) return comparison + (total === sum ? "（一致）" : "（不一致）");
  const slots = check.readChanges.map(n => n + 1).join("・");
  return comparison + (total === sum ? "（1日量と同じ）" : "（不一致）") + "　" + slots + "回目の量が原本と異なります。";
}

// A drug's optional 241 single amount and 221 portions are mutually exclusive.
// Never erase a filled one on a view change or hide an extra amount after the count falls.
function rxAmountDetails(row, id, toggle, summary, basis) {
  const {single, standard_unit: standard, conversion, comment} = row.more;
  const unitInput = row.inputs.unit;
  summary.id = id + "-summary";
  toggle.setAttribute("aria-describedby", summary.id);
  const unitText = el("span", "", "rx-master-unit");
  row.unitBox = el("div", null, "rx-unit-box", unitInput, unitText);
  row.unitBox.revealField = () => {if (unitInput.hidden) lockUnit(false);};
  const changeUnit = el("button", "単位を変更", "text-button rx-unit-change", {type: "button"});
  const useMaster = el("button", "", "text-button rx-unit-reset", {type: "button"});
  function lockUnit(locked) {
    row.masterUnitFilled = locked;
    unitInput.readOnly = locked;
    unitInput.hidden = locked;
    unitText.hidden = !locked;
    unitText.textContent = locked ? unitInput.value : "";
    unitText.classList.toggle("rx-long-unit", locked && unitInput.value.length >= 4);
    changeUnit.hidden = !locked;
    useMaster.hidden = locked || !row.dataset.masterUnit;
  }
  row.setMasterUnit = value => {
    const unit = (value || "").trim();
    row.dataset.masterUnit = unit;
    if (unit && !unitInput.value.trim()) unitInput.value = unit;
    row.syncUnit();
    row.unitBox.title = unit ? "処方の単位　" + unit : "";
    useMaster.textContent = unit ? unit + " に戻す" : "";
    lockUnit(Boolean(unit && unitInput.value.trim().normalize("NFKC") === unit.normalize("NFKC")));
    refresh();
  };
  changeUnit.onclick = () => {
    lockUnit(false);
    unitInput.focus();
    unitInput.select();
  };
  useMaster.onclick = () => {
    if (!row.dataset.masterUnit) return;
    unitInput.value = row.dataset.masterUnit;
    lockUnit(true);
    refresh();
    rxNotify(unitInput, {byStaff: true});
    row.inputs.amount.focus();
  };
  const portions = row.portions;
  const singleField = rxLabeled("1回量", single);
  // A retained oral dose and the new PRN amount can both be called 1回量.
  // Keep the quantity column wide enough for its value when adding context.
  const labelDose = (input, caption, base, context) => {
    const label = context + base;
    if (input.rxFieldName !== label) {
      input.rxFieldBase = base;
      input.rxFieldName = label;
      if (context && caption === basis) caption.replaceChildren(context, el("br"), base);
      else caption.textContent = label;
    }
    const name = row.drugLabel + " " + label;
    if (input.getAttribute("aria-label") !== name) input.setAttribute("aria-label", name);
  };
  const captions = portions.map((input, n) => {
    const suffix = id + "-slot-" + n;
    const unit = el("span", "", "", {id: suffix + "-unit"});
    const note = el("span", "", "rx-portion-note", {id: suffix + "-note"});
    input.setAttribute("aria-describedby", unit.id + " " + note.id);
    note.style.whiteSpace = "pre-line";
    note.style.overflowWrap = "anywhere";
    return {unit, note};
  });
  const divided = portions.map((input, n) => {
    const label = rxLabeled((n + 1) + "回目", input);
    label.firstChild.style.whiteSpace = "normal";
    label.firstChild.append(captions[n].unit);
    label.append(captions[n].note);
    return label;
  });
  const group = el("div", null, "rx-portions rx-portion-fields", {id: id + "-portions", role: "group",
    "aria-label": "不均等量"}, ...divided);
  // Wrap whole fields, allowing for six digits, a decimal point and five decimal places.
  group.style.display = "flex";
  group.style.alignItems = "start";
  for (const label of divided) label.style.flexBasis = "calc(12ch + var(--space-32))";
  const total = row.portionTotal = el("div", "", "rx-portion-total rx-more-name", {tabIndex: -1, role: "group"});
  total.rxFieldName = "用量内訳";
  const source = el("div", "", "rx-portion-source");
  source.style.overflowWrap = "anywhere";
  const live = el("span", "", "sr-only", {role: "status", "aria-atomic": "true"});
  const comparison = el("div", null, "rx-portion-problem", total, source, live);
  const switcher = el("button", "不均等", "text-button rx-portion-toggle", {type: "button", "aria-controls": group.id});
  const problem = el("span", "", "hc-caution rx-portion-problem", {role: "status"});
  const split = el("div", null, "rx-portion-fields", singleField, comparison, group, switcher, problem);
  const units = el("details", null, "rx-units", el("summary", "単位換算"), changeUnit, useMaster,
    el("div", null, "rx-conversion", rxLabeled("標準単位", standard), rxLabeled("単位変換係数", conversion)));
  units.open = Boolean(standard.value || conversion.value);
  row.moreLabel = el("span", "", "rx-more-name");
  row.moreBox = el("section", null, "rx-more", row.moreLabel, split, rxLabeled("コメント", comment), units);
  const panel = el("tr", null, "rx-detail rx-amount-row", {id: id + "-detail", hidden: true},
    el("td", null, "", {colSpan: 6}, row.moreBox));
  row.amountRow = panel;
  panel.drug = row;
  let uneven = portions.some(input => input.value);
  let status = "", announced = "";
  function showPortions(check) {
    const unit = unitInput.value.trim();
    const text = rxPortionComparison(row, check, unit);
    // F8 reads the target's name before opening it. Keep the hidden panel silent.
    total.rxFieldDetail = "不均等量の内訳全体　" + text;
    const name = row.drugLabel + "　" + total.rxFieldDetail;
    if (total.getAttribute("aria-label") !== name) total.setAttribute("aria-label", name);
    if (panel.hidden) return;
    const {codes, dose, changed, note} = rxPortionReference(row, check);
    status = check.issue?.[1] || text;
    if (total.textContent !== text) total.textContent = text;
    if (source.textContent !== (note || "")) source.textContent = note || "";
    captions.forEach(({unit: suffix, note}, n) => {
      const label = "（" + (unit || "単位未入力") + "）";
      const detail = [codes && n < codes.length && rxPortionCode(codes[n]),
        changed?.includes(n) && "元の量 " + rxRecordedQuantity(dose.portions[n], dose.unit),
        check.issue?.[0] === portions[n] && check.hint].filter(Boolean).join("\n");
      if (suffix.textContent !== label) suffix.textContent = label;
      if (note.textContent !== detail) note.textContent = detail;
      note.hidden = !detail;
    });
  }
  // Without a slot number, focus the breakdown as a whole. A populated single
  // dose cannot be switched away without an explicit edit.
  row.portionTarget = key => {
    if (split.hidden) return row.inputs.amount;
    if (key === "single") return singleField.hidden ? total : single;
    return !uneven && (switcher.hidden || single.value.trim()) ? single : total;
  };
  // Shared directions can change without an input event on this drug. Keep
  // the closed summary and the open comparison on the same validation result.
  let summaryParts = [], invalidSummary = false;
  row.doseProblems = (proposedDaily = undefined) => {
    if (proposedDaily !== undefined) {
      return rxDoseProblems(row, rxPortionCheck(row, false, proposedDaily), proposedDaily);
    }
    const check = rxPortionCheck(row, !panel.hidden && uneven);
    const issues = rxDoseProblems(row, check);
    if (!row.closest("form")?.rxComposing) {
      if (uneven) showPortions(check);
      const issue = issues[0]?.[1] || check.countIssues?.[0][1];
      const extra = issue && (panel.hidden || !uneven) && !summaryParts.includes(issue);
      const text = (extra ? [...summaryParts, issue] : summaryParts).join(" ／ ");
      if (summary.textContent !== text) summary.textContent = text;
      summary.classList.toggle("hc-caution", invalidSummary || Boolean(issue));
    }
    return issues;
  };
  const announce = () => {
    if (panel.hidden || !uneven || row.closest("form")?.rxComposing || announced === status) return;
    live.textContent = announced = status;
  };
  for (const input of [row.inputs.amount, unitInput, row.inputs.potency, ...portions]) {
    input.addEventListener("change", announce);
    input.addEventListener("blur", announce);
  }
  let residuals;
  row.refreshEvidence = () => {
    if (residuals && !residuals.current()) {
      residuals.dispose();
      residuals = null;
    }
    if (!panel.hidden && !residuals && row.closest("form")?.getAttribute("aria-busy") !== "true")
      residuals = residualCorrection(row);
    residuals?.refresh();
  };
  const refresh = () => {
    row.refreshEvidence();
    const parts = rxPortions(row);
    const unit = row.inputs.unit.value.trim();
    const daily = row.dailyCount;
    const count = Number.isInteger(daily) && daily >= 2 && daily <= 5 ? daily : 5;
    const value = single.value.trim();
    const retained = row.epForm === "2" && value;
    labelDose(row.inputs.amount, basis, RX_EP_BASIS(row.epForm), retained ? "頓服の" : "");
    labelDose(single, singleField.firstChild, "1回量", retained ? "内訳の" : "");
    split.hidden = row.epForm !== "1" && !value && !parts.length;
    if (parts.length) uneven = true;
    else if (value || daily && (daily < 2 || daily > 5)) uneven = false;
    group.hidden = comparison.hidden = !uneven;
    singleField.hidden = uneven && !value;
    divided.forEach((label, n) => {label.hidden = n >= Math.max(count, parts.length);});
    switcher.hidden = !uneven && Boolean(daily && (daily < 2 || daily > 5));
    switcher.textContent = uneven ? "1回量に戻す" : "不均等";
    switcher.setAttribute("aria-expanded", String(uneven));
    const amount = value => value && rxRecordedQuantity(value, unit);
    const raw = row.inputs.amount.value.trim();
    const factor = conversion.value.trim(), target = standard.value.trim();
    const normalized = rxReviewedAmount(factor);
    const revised = /^\d{1,6}\.\d{6,}$/.test(normalized) ? rxReviewedAmount(normalized, true) : normalized;
    const invalid = raw && !rxDoseUnits(raw);
    const factorUnits = rxDoseUnits(revised);
    const stored = factor && factorUnits && revised !== normalized
      ? "（登録時 " + rxRecordedQuantity(revised, target) + "）" : "";
    const details = [
      // Keep a long typed unit readable after focus moves. A master unit already wraps.
      (raw.length > 5 || (!unitInput.hidden && unit.length > 4)) &&
        (raw ? row.inputs.amount.rxFieldName + " " + amount(raw) : "単位 " + unit),
      value && single.rxFieldName + " " + amount(value),
      parts.length && "不均等 " + parts.map(text => amount(text) || "—").join("・"),
      factor && "換算 " + rxRecordedQuantity("1", unit || "（単位未入力）") + "＝" +
        rxRecordedQuantity(factor, target || "（標準単位未入力）") + stored,
      factorUnits && !row.amountCheck && !row.editingProduct && rxEquivalentQuantity({
        amount: raw, unit, potency: row.inputs.potency.value, conversion: revised, standard_unit: target,
      }, row.dataset.masterUnit),
      target && !factor && "標準単位 " + target,
      comment.value.trim() && "コメント",
    ];
    if (invalid) details.push(RX_EP_ERRORS["dosage.amount"]);
    if (factor && !factorUnits) details.push("換算係数を確認してください。");
    summaryParts = details.filter(Boolean);
    invalidSummary = Boolean(invalid || factor && !factorUnits);
    row.doseProblems();
    toggle.setAttribute("aria-label", row.drugLabel + "の用量内訳とコメント");
    problem.textContent = "";
  };
  switcher.onclick = () => {
    const filled = (uneven ? portions : [single]).find(input => input.value.trim());
    if (filled) {
      problem.textContent = (uneven ? "各回の量" : single.rxFieldName) + "を空にしてから切り替えてください。";
      filled.focus();
      return;
    }
    uneven = !uneven;
    live.textContent = "";
    refresh();
    announced = status;
    // Switching views changes the destination of a pending rejection, not the submitted values.
    const form = row.closest("form");
    if (!form?.rxComposing) form?.grid.refreshProblems?.();
    (uneven ? portions[0] : single).focus();
  };
  const expand = show => {
    if (toggle.getAttribute("aria-expanded") === String(show)) return;
    panel.hidden = !show;
    live.textContent = "";
    toggle.setAttribute("aria-expanded", String(show));
    toggle.textContent = show ? "閉じる" : "内訳";
    refresh();
    announced = status;
  };
  panel.revealField = () => expand(true);
  // The last amount can be cleared before switching back to the single-dose view.
  // A later correction must make the requested breakdown visible before focusing it.
  group.revealField = comparison.revealField = () => {
    if (uneven || split.hidden || switcher.hidden) return;
    uneven = true;
    refresh();
  };
  toggle.setAttribute("aria-controls", panel.id);
  expand(false);
  row.openMore = () => {
    expand(true);
    (split.hidden ? comment : uneven ? portions[0] : single).focus();
  };
  toggle.onclick = () => panel.hidden ? row.openMore() : expand(false);
  for (const input of [single, ...portions, standard]) input.addEventListener("keydown", event => {
    if (event.key !== "Enter" || rxEditingKey(event) || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    if (event.repeat) return;
    const next = portions[portions.indexOf(input) + 1];
    if (input === standard) conversion.focus();
    else if (input !== single && next && rxShown(next, panel)) next.focus();
    else comment.focus();
  });
  panel.addEventListener("keydown", event => {
    if (event.key !== "Escape" || rxEditingKey(event) || event.target?.closest?.("details")?.open) return;
    event.preventDefault();
    expand(false);
    toggle.focus();
  });
  return refresh;
}

function rxDrugForField(field) {
  return field?.closest?.(".rx-drug") || field?.closest?.(".rx-amount-row")?.drug;
}

let rxRowSerial = 0;
// Each medicine owns a 201 amount. A per-administration amount and 221 subdivisions
// are entered separately and can never replace that amount.
function rxLineRow(line = {}) {
  const row = el("tr", null, "rx-drug");
  row.line = {...line};
  row.dataset.key = String(++rxRowSerial);
  const id = "rx-drug-" + row.dataset.key;
  const dose = line.dosage || {};
  const name = rxEnter(rxControl("drug_name", line.drug_name, "薬剤名", {id, placeholder: "薬品名・規格"}));
  const system = rxEnter(rxSelect("code_system", {"": "コード種別", ...RX_CODE_SYSTEMS}, line.code_system));
  const code = rxEnter(rxControl("drug_code", line.drug_code, "薬品コード", {placeholder: "薬品コード", spellcheck: false}));
  const amount = rxEnter(rxControl("amount", dose.amount, "分量", {inputMode: "decimal"}));
  const unit = rxEnter(rxControl("unit", dose.unit, "単位", {placeholder: "単位"}));
  const potency = rxEnter(rxSelect("potency", {"": "力価区分", "1": "非力価", "2": "力価"}, dose.potency));
  const marks = el("span", null, "rx-marks chips");
  const basis = el("span", "分量", "rx-amount-label");
  const prep = el("div", null, "rx-prep-cell");
  const op = rxMenuButton("薬剤の操作");
  const detail = el("button", "内訳", "text-button rx-amount-detail", {type: "button"});
  const extra = el("span", "", "rx-amount-summary");
  const changed = el("span", "", "", {id: id + "-amount-change"});
  amount.setAttribute("aria-describedby", changed.id + " " + id + "-summary");
  const confirm = el("button", "用量を確認", "text-button", {type: "button"});
  confirm.rxFieldName = "用量確認";
  const check = el("div", null, "rx-review-note", changed, confirm);
  check.hidden = true;
  const portions = Array.from({length: 5}, (_, n) =>
    rxControl("portion_" + (n + 1), dose.portions?.[n], (n + 1) + "回目", {inputMode: "decimal"}));
  const single = rxControl("single", dose.single, "1回量", {placeholder: "分数可"});
  const standard = rxControl("standard_unit", dose.standard_unit, "標準単位");
  const conversion = rxControl("conversion", dose.conversion, "単位変換係数", {inputMode: "decimal"});
  const comment = rxControl("comment", line.comment, "コメント");
  row.inputs = {drug_name: name, code_system: system, drug_code: code, amount, unit, potency};
  row.potencyCleared = false;
  row.more = {single, ...Object.fromEntries(portions.map(input => [input.name, input])),
    standard_unit: standard, conversion, comment};
  row.portions = portions;
  const update = rxAmountDetails(row, id, detail, extra, basis);
  row.hasAmount = () => [amount, potency, single, ...portions, standard, conversion].some(input => input.value.trim());
  // Keep the last accepted basis on the medicine through a blank form, move or undo.
  let acceptedForm = "", pendingChange = "", reviewRead = false, productChanged = false, explicitUnit = "";
  const currentUnit = () => unit.value.trim().normalize("NFKC");
  const differentUnit = () => row.dataset.masterUnit && currentUnit() !== row.dataset.masterUnit.normalize("NFKC");
  // A dose cannot be confirmed between clearing the previous medicine and choosing its replacement.
  confirm.rxPrerequisite = () => {
    if (!name.value.trim()) return name;
    if (!system.value || !code.value.trim()) {
      if (!row.manualEntry()) return name;
      return system.value ? code : system;
    }
    return currentUnit() ? null : unit;
  };
  let acceptedUnit = currentUnit();
  const amountWarning = () => {
    const changedUnit = acceptedUnit && row.hasAmount() && currentUnit() !== acceptedUnit;
    const changedForm = row.epForm && acceptedForm && row.epForm !== acceptedForm;
    changed.textContent = (row.editingProduct && row.hasAmount() ? "薬品の選択中" : pendingChange) ||
      (changedUnit ? "単位を変更" : "") || (changedForm ? "剤形を変更" : "");
    if (changedUnit && (standard.value || conversion.value)) changed.textContent += "。内訳の単位換算も確認してください。";
    if (productChanged && !row.editingProduct) {
      if (reviewRead && !potency.value) changed.textContent += "。力価区分を選び直してください。";
      else if (potency.value) changed.textContent += "。力価区分は" + (potency.value === "1" ? "非力価" : "力価") + "です。";
      if (differentUnit()) {
        changed.textContent += " 選んだ薬の単位は" + row.dataset.masterUnit + "です。単位を入力し直すか、内訳で単位換算を確認してください。";
      }
      const groups = row.closest("form")?.grid?.prep?.groups || [];
      const preparation = new Set(groups.filter(group => group.keys.includes(row.dataset.key)).map(group => RX_PREP_KINDS[group.kind]));
      if (row.line.one_pack) preparation.add("一包化");
      if (row.line.mix_no || row.line.mixing) preparation.add("混合");
      if (preparation.size) changed.textContent += " " + [...preparation].join("・") + "も確認してください。";
    }
    check.hidden = !changed.textContent;
    confirm.disabled = Boolean(confirm.rxPrerequisite());
    row.amountCheck = check.hidden ? null : confirm;
  };
  row.checkAmount = (reason, {product = false, reviewRead: resetPotency = false} = {}) => {
    if (!row.hasAmount()) return;
    if (product) {
      productChanged = true;
      explicitUnit = standard.value = conversion.value = "";
      if (resetPotency) {
        // Keep the reason for a blank across successive edits to the product code.
        row.potencyCleared ||= Boolean(potency.value);
        potency.value = "";
        reviewRead = true;
      }
    }
    pendingChange = reason;
    amountWarning();
    update();
  };
  row.syncUnit = () => {
    if (!row.hasAmount() || !acceptedUnit) acceptedUnit = currentUnit();
    amountWarning();
  };
  confirm.onclick = () => {
    if (confirm.rxPrerequisite()) return;
    if (reviewRead && !potency.value) {potency.focus(); return;}
    // Some products allow alternate units without a conversion. Require an
    // explicit choice and leave the actual exceptions to the product validator.
    if (productChanged && differentUnit() && explicitUnit !== currentUnit() &&
        !(standard.value.trim() && conversion.value.trim())) {
      unit.focus();
      unit.select();
      return;
    }
    acceptedUnit = currentUnit();
    pendingChange = "";
    productChanged = reviewRead = false;
    if (row.epForm) acceptedForm = row.epForm;
    amountWarning();
    rxNotify(amount, {byStaff: true});
    amount.focus();
  };
  const amountFields = [amount, unit, potency, single, ...portions, standard, conversion];
  // Accept a first manual unit after the whole edit (e.g. m → mL).
  unit.addEventListener("blur", row.syncUnit);
  for (const input of [...amountFields, comment]) input.addEventListener("input", event => {
    if (input === potency) row.potencyCleared = false;
    if (input === unit && !event.rxFilled) {row.masterUnitFilled = false; explicitUnit = currentUnit();}
    if (input === unit && document.activeElement === unit && row.hasAmount()) amountWarning();
    else if (input !== comment) row.syncUnit();
    if (input !== comment && input !== unit && acceptedForm && acceptedForm !== row.epForm && !pendingChange) {
      row.checkAmount("剤形を変更");
    }
    update();
  });
  row.showBasis = (form, count) => {
    row.dailyCount = Number(count) || 0;
    row.epForm = form || "";
    if (!row.hasAmount() || !acceptedForm) acceptedForm = row.epForm;
    amountWarning();
    update();
  };
  row.refreshMarks = () => {
    const list = [];
    if (row.dataset.adopted === "1") list.push(chip("採用薬", "muted"));
    if (row.dataset.adopted === "0") list.push(chip("未採用", "warn"));
    if (row.review && !row.review.done) list.push(chip("要確認", "warn"));
    if (row.copiedComment && comment.value.trim()) list.push(chip("コメントを写した", "muted"));
    marks.replaceChildren(...list);
  };
  comment.addEventListener("input", row.refreshMarks);
  const picker = drugPicker(row, name, line);
  const codes = row.productEntry;
  const nameCell = el("td", null, "rx-c-name", el("div", null, "rx-name", marks, name), picker, codes);
  if (line.drug_name && !line.direction) {
    const history = [RX_LINE_KINDS[line.line_kind], line.usage, line.dose && "用量 " + line.dose,
      line.daily_quantity != null && "1日量 " + rxQuantity(line.daily_quantity, line.quantity_unit),
      line.total_quantity != null && "総量 " + rxQuantity(line.total_quantity, line.total_unit),
      line.per_day && "1日" + line.per_day + "回", rxTimings(line.timings),
      line.interval_days && "間隔 " + line.interval_days + "日"].filter(Boolean).join(" ／ ");
    if (history) nameCell.append(el("details", null, "rx-recorded-text", el("summary", "登録時の原文"), el("p", history)));
  }
  row.append(el("th", null, "rx-c-no", {scope: "rowgroup"}), nameCell,
    el("td", null, "rx-c-qty", el("div", null, "rx-amount", basis, amount, row.unitBox,
      el("div", null, "rx-amount-meta", detail)), extra, check),
    el("td", null, "rx-c-potency", potency), el("td", null, "rx-c-prep", prep), el("td", null, "rx-c-op", op));
  row.op = op;
  row.parts = {marks, prep, codes, detail};
  return row;
}
// Compare the actual data, not JSON member order.
function rxEqual(left, right) {
  if (left === right) return true;
  if (!left || !right || typeof left !== "object" || typeof right !== "object" ||
      Array.isArray(left) !== Array.isArray(right)) return false;
  const fields = Object.keys(left);
  return fields.length === Object.keys(right).length &&
    fields.every(key => Object.hasOwn(right, key) && rxEqual(left[key], right[key]));
}

// Preserve a hole in the middle. The validator must report it, not shift a later dose to an earlier slot.
function rxPortions(row) {
  const parts = row.portions.map(input => input.value.trim());
  while (parts.at(-1) === "") parts.pop();
  return parts;
}
function rxDrugValues(row) {
  const text = input => input.value.trim();
  const {drug_name, drug_code, code_system, amount, unit, potency} = row.inputs;
  const {comment, single, standard_unit, conversion} = row.more;
  return {drug_name: text(drug_name), code_system: code_system.value, drug_code: text(drug_code),
    ...(row.selectionDigest ? {selection_digest: row.selectionDigest} : {}),
    dosage: {amount: text(amount), unit: text(unit), potency: potency.value, single: text(single),
      portions: rxPortions(row), standard_unit: text(standard_unit), conversion: text(conversion)},
    comment: text(comment), one_pack: row.line.one_pack === true || null, mixing: row.line.mixing === true || null,
    mix_no: Number.isInteger(row.line.mix_no) ? row.line.mix_no : null,
    pack_exclusion: row.line.pack_exclusion || "", pack_exclusion_note: row.line.pack_exclusion_note || ""};
}
