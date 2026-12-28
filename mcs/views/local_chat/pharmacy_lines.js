"use strict";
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
// The lists of pharmacy_rp.py (the routes owner-decided, #1097): codes are stored, names are shown.
const RX_ROUTES = {subcutaneous: "皮下", intravenous: "静脈", intramuscular: "筋肉", continuous_sc: "持続皮下", central_venous: "中心静脈", peripheral_iv_drip: "点滴静注（末梢）", continuous_iv: "持続静注", epidural: "硬膜外", other: "その他"};

// The editor and history must show the same route, quantities and time basis.
function rxInstructionRateLabel(rate) {
  const timeUnits = {hour: "時間", day: "日", minute: "分"};
  return `${rate.amount}${rate.numerator_unit}${rate.per_kg ? "/kg" : ""}/${timeUnits[rate.time_unit] || rate.time_unit}`;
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
  pattern: "服用パターン", components: "構成薬", dose: "用量", concentration: "濃度", diluent: "溶解液",
  rate: "流量", basal_rate: "基礎流量", bolus: "追加投与", duration: "投与時間", total_volume: "総液量",
  administrator: "投与者", applied_at: "適用日時", bags: "調製数", base: "基剤", calendar_days: "暦日数",
  change_kind: "変更区分", confirmation: "薬剤師確認", container: "容器", containers: "容器",
  cycle: "周期", dates: "指定日", delivery_form: "交付形態", device: "器具", device_kind: "器具の種類",
  direction: "用法", dispensed_units: "交付数", dosage_form: "剤形", dose_days: "服用日数",
  excipient: "賦形剤", exclusion_reason: "除外理由", finish_mode: "仕上げ方", finish_quantity: "仕上がり量",
  group_label: "包の名称", hourly_limit: "時間あたり上限", interval: "間隔", lockout_minutes: "追加投与の間隔",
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
function rxPriorInstructionLabel(entry) {
  const kind = (RX_IX_KINDS[entry.kind] || "追加指示").split("（")[0];
  const changed = rxInstructionAxes(entry.changed_axes);
  const uncertain = rxInstructionAxes(entry.uncomparable_axes);
  const status = entry.status === "different" ? "変更あり" : entry.status === "same" ? "変更なし" : "照合できず・要確認";
  const fields = [changed, uncertain && "要確認 " + uncertain].filter(Boolean);
  return {kind, status, axes: fields.length ? "（" + fields.join("、") + "）" : ""};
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
const RX_IX_PROC_METHODS = {crush: "粉砕", divide: "半割", decapsulate: "脱カプセル", suspend: "簡易懸濁"};
const RX_IX_PROC_ROUTES = {oral: "経口", enteral_tube: "経管（胃ろう・経鼻）", other: "その他"};
const RX_IX_CONT_ROUTES = {
  continuous_sc: "持続皮下", continuous_iv: "持続静注", central_venous: "中心静脈",
  epidural: "硬膜外", peripheral_iv_drip: "末梢点滴", other: "その他",
};

const rxInstructionDose = (q, label) => [
  label || ({single: "1回", day: "1日", total: "全量", preparation: "1調製", container: "1容器"})[q.meaning],
  ({product: "製剤量", ingredient: "原薬量", potency: "力価"})[q.basis], q.amount + q.unit,
].filter(Boolean).join(" ");
function rxInstructionSummary(item) {
  const kind = RX_IX_KINDS[item.kind] || item.kind;
  const parts = [kind];
  if (item.status !== "confirmed") {
    parts.push(RX_IX_STATES[item.status] || item.status);
    if (item._needsReconfirm) parts.push("前回Do再確認要");
    return parts.join("　");
  }
  const v = item.value || {};
  if (item.kind === "schedule") {
    parts.push(RX_IX_SCHED_PATTERNS[v.pattern] || v.pattern);
    if (v.weekdays?.length) parts.push(v.weekdays.map(d => RX_IX_WEEKDAYS[d] || d).join("・"));
    if (v.on_days && v.off_days) parts.push(`${v.on_days}日服用/${v.off_days}日休薬`);
    if (v.condition) parts.push(v.condition);
    if (v.dates?.length) parts.push(v.dates.length < 4 ? v.dates.join("・") : v.dates.length + "日指定");
    if (v.steps?.length) parts.push(`${v.steps.length}段階`);
  } else if (item.kind === "packing") {
    parts.push(({one_pack: "一包化", separate: "別包", excluded: "包外"})[v.method] || v.method);
    if (v.group_label) parts.push(v.group_label);
  } else if (item.kind === "processing") {
    parts.push(RX_IX_PROC_METHODS[v.method] || v.method);
    if (v.route) parts.push(RX_IX_PROC_ROUTES[v.route] || v.route);
    parts.push(RX_IX_CONFIRM_STATES[v.confirmation?.status || "unconfirmed"]);
  } else if (item.kind === "continuous_infusion") {
    if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
    if (v.rate?.amount) parts.push(rxInstructionRateLabel(v.rate));
    if (v.applied_at) parts.push(v.applied_at.replace("T", " "));
  } else if (item.kind === "narcotic_pca") {
    if (v.route) parts.push(RX_IX_CONT_ROUTES[v.route] || v.route);
    if (v.basal_rate?.amount) parts.push("基礎 " + rxInstructionRateLabel(v.basal_rate));
    if (v.pca_status === "enabled" && v.bolus?.amount) parts.push(`PCA ${v.bolus.amount}${v.bolus.unit}（${v.lockout_minutes || "?"}分）`);
    parts.push(RX_IX_CONFIRM_STATES[v.confirmation?.status || "unconfirmed"]);
  } else if (item.kind === "injection") {
    if (v.route) parts.push(RX_ROUTES[v.route] || v.route);
    if (v.technique) parts.push(({single: "単回", intermittent: "間欠", drip: "点滴", continuous: "持続", self_injection: "自己注射"})[v.technique]);
    const supply = v.dispensed_units;
    if (supply) {
      parts.push(`交付${supply.count}${supply.unit}`);
      if (supply.per_unit) {
        const label = supply.per_unit.meaning === "container" ? `1${supply.unit}あたり` :
          supply.per_unit.meaning === "total" ? "要確認（内容量欄の全量）" : "要確認（内容量の区分不明）";
        parts.push(rxInstructionDose(supply.per_unit, label));
      }
      if (supply.total_quantity) parts.push(rxInstructionDose(supply.total_quantity, "交付総量"));
    }
    if (v.dose) parts.push(`${v.dose.meaning === "day" ? "1日" : "1回"}${v.dose.amount}${v.dose.unit}`);
  } else if (item.kind === "injection_mix") {
    if (v.prep_mode) parts.push(({admixture: "混注", reconstitute_partial: "溶解後一部使用", dilute_add: "希釈液追加",
      dilute_to_volume: "指定の全量に希釈", single_fill: "単独充填", at_use: "用時調製"})[v.prep_mode]);
    if (v.bags) parts.push(`調製${v.bags}個`);
    if (v.total_volume?.amount) parts.push("仕上がり " + rxInstructionDose(v.total_volume));
  } else if (item.kind === "topical_mix") {
    if (v.base?.name) parts.push(`基剤 ${v.base.name}`);
    if (v.site?.location) parts.push(`部位 ${v.site.location}`);
  } else if (item.kind === "powder_liquid_mix") {
    if (v.dosage_form) parts.push(({powder: "散剤", granule: "顆粒", dry_syrup: "ドライシロップ", liquid: "液剤"})[v.dosage_form]);
    if (v.packets?.count) parts.push(`${v.packets.count}包`);
  } else if (item.kind === "mixing") {
    if (v.ratio_text) parts.push(v.ratio_text);
  }
  if (item.timings?.length) parts.push(item.timings.map(t => RX_TIMINGS[t] || t).join("・"));
  if (item._needsReconfirm) parts.push("前回Do再確認要");
  return parts.filter(Boolean).join("　");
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
  manual.onclick = () => {close(); showManual(); system.focus();};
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
function rxDoseRatio(value) {
  const text = rxReviewedAmount(value);
  if (/^[1-9]\d*\/[1-9]\d*$/.test(text) && text.length <= 12) {
    const [top, bottom] = text.split("/");
    return [BigInt(top) * 100000n, BigInt(bottom)];
  }
  return [rxDoseUnits(text), 1n];
}
function rxDoseProblems(row) {
  const parts = rxPortions(row), single = row.more.single;
  const value = single.value.trim();
  if (!parts.length && !value) return [];
  const issues = [];
  if (parts.length && value) issues.push([single, "不均等量と1回量は併記できません。"]);
  if (row.epForm !== "1") {
    issues.push([parts.length ? row.portions[0] : single, "1回量の併記・不均等量は内服のみです。"]);
  }
  const daily = row.dailyCount, total = rxDoseUnits(row.inputs.amount.value.trim());
  if (parts.length) {
    const gap = parts.indexOf("");
    if (gap >= 0 || parts.length === 1) {
      issues.push([row.portions[gap >= 0 ? gap : 1], RX_EP_ERRORS["dosage.portions"]]);
    } else if (daily && parts.length !== daily) {
      const index = Number.isInteger(daily) && daily >= 2 && daily <= 5 ? Math.min(parts.length, daily) : 0;
      issues.push([row.portions[index], "1日" + daily + "回の用法と不均等量の回数が合いません。"]);
    } else {
      const doses = parts.map(rxDoseUnits), invalid = doses.indexOf(null);
      if (invalid >= 0) issues.push([row.portions[invalid], "各回の" + RX_EP_ERRORS["dosage.amount"]]);
      else if (total && doses.reduce((sum, dose) => sum + dose, 0n) !== total) {
        issues.push([row.portions[0], "不均等量の合計と1日量が合いません。"]);
      }
    }
  } else if (value) {
    const [dose, divisor] = rxDoseRatio(value);
    if (!dose) issues.push([single, "1回量は正の数か、分子と分母を合わせて11桁までの分数で入力してください。"]);
    else if (total && (Number.isInteger(daily) && daily >= 1 && daily <= 99
      ? dose * BigInt(daily) !== total * divisor : dose > total * divisor)) {
      issues.push([single, RX_EP_ERRORS["dosage.single"]]);
    }
  }
  return issues;
}

// A drug's optional 241 single amount and 221 portions are mutually exclusive.
// Never erase a filled one on a view change or hide an extra amount after the count falls.
function rxAmountDetails(row, id, toggle, summary) {
  const {single, standard_unit: standard, conversion, comment} = row.more;
  const unitInput = row.inputs.unit;
  summary.id = id + "-summary";
  toggle.setAttribute("aria-describedby", summary.id);
  row.doseProblems = () => rxDoseProblems(row);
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
  const divided = portions.map((input, n) => rxLabeled((n + 1) + "回目", input));
  const group = el("div", null, "rx-portions", {id: id + "-portions"}, ...divided);
  const switcher = el("button", "不均等", "text-button rx-portion-toggle", {type: "button", "aria-controls": group.id});
  const problem = el("span", "", "hc-caution rx-portion-problem", {role: "status"});
  const split = el("div", null, "rx-portion-fields", singleField, group, switcher, problem);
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
  const refresh = () => {
    const parts = rxPortions(row);
    const unit = row.inputs.unit.value.trim();
    const daily = row.dailyCount;
    const count = Number.isInteger(daily) && daily >= 2 && daily <= 5 ? daily : 5;
    const value = single.value.trim();
    split.hidden = row.epForm !== "1" && !value && !parts.length;
    if (parts.length) uneven = true;
    else if (value || daily && (daily < 2 || daily > 5)) uneven = false;
    group.hidden = !uneven;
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
    const issue = row.doseProblems()[0]?.[1];
    const invalid = raw && !rxDoseUnits(raw);
    const stored = factor && rxDoseUnits(revised) && revised !== normalized
      ? "（登録時 " + rxRecordedQuantity(revised, target) + "）" : "";
    const details = [
      // Keep a long typed unit readable after focus moves. A master unit already wraps.
      (raw.length > 5 || (!unitInput.hidden && unit.length > 4)) &&
        (raw ? RX_EP_BASIS(row.epForm) + " " + amount(raw) : "単位 " + unit),
      value && "1回量 " + amount(value),
      parts.length && "不均等 " + parts.map(text => amount(text) || "—").join("・"),
      factor && "換算 " + rxRecordedQuantity("1", unit || "（単位未入力）") + "＝" +
        rxRecordedQuantity(factor, target || "（標準単位未入力）") + stored,
      target && !factor && "標準単位 " + target,
      comment.value.trim() && "コメント",
    ];
    if (invalid) details.push(RX_EP_ERRORS["dosage.amount"]);
    if (factor && !rxDoseUnits(revised)) details.push("換算係数を確認してください。");
    if (issue) details.push(issue);
    summary.textContent = details.filter(Boolean).join(" ／ ");
    summary.classList.toggle("hc-caution", Boolean(invalid || issue || factor && !rxDoseUnits(revised)));
    toggle.setAttribute("aria-label", row.drugLabel + "の用量内訳とコメント");
    problem.textContent = "";
  };
  switcher.onclick = () => {
    const filled = (uneven ? portions : [single]).find(input => input.value.trim());
    if (filled) {
      problem.textContent = (uneven ? "各回の量" : "1回量") + "を空にしてから切り替えてください。";
      filled.focus();
      return;
    }
    uneven = !uneven;
    refresh();
    (uneven ? portions[0] : single).focus();
  };
  const expand = show => {
    panel.hidden = !show;
    toggle.setAttribute("aria-expanded", String(show));
    toggle.textContent = show ? "閉じる" : "内訳";
  };
  panel.revealField = () => expand(true);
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
  const potency = rxEnter(rxSelect("potency", {"": "選択", "1": "非力価", "2": "力価"}, dose.potency));
  const marks = el("span", null, "rx-marks chips");
  const basis = el("span", "分量", "rx-amount-label");
  const prep = el("div", null, "rx-prep-cell");
  const op = rxMenuButton("薬剤の操作");
  const detail = el("button", "内訳", "text-button rx-amount-detail", {type: "button"});
  const extra = el("span", "", "rx-amount-summary");
  const changed = el("span", "", "", {id: id + "-amount-change"});
  amount.setAttribute("aria-describedby", changed.id + " " + id + "-summary");
  const confirm = el("button", "用量を確認", "text-button", {type: "button"});
  const check = el("div", null, "rx-review-note", changed, confirm);
  check.hidden = true;
  const portions = Array.from({length: 5}, (_, n) =>
    rxControl("portion_" + (n + 1), dose.portions?.[n], (n + 1) + "回目", {inputMode: "decimal"}));
  const single = rxControl("single", dose.single, "1回量", {placeholder: "分数可"});
  const standard = rxControl("standard_unit", dose.standard_unit, "標準単位");
  const conversion = rxControl("conversion", dose.conversion, "単位変換係数", {inputMode: "decimal"});
  const comment = rxControl("comment", line.comment, "コメント");
  row.inputs = {drug_name: name, code_system: system, drug_code: code, amount, unit, potency};
  row.more = {single, ...Object.fromEntries(portions.map(input => [input.name, input])),
    standard_unit: standard, conversion, comment};
  row.portions = portions;
  const update = rxAmountDetails(row, id, detail, extra);
  row.hasAmount = () => [amount, potency, single, ...portions, standard, conversion].some(input => input.value.trim());
  // Keep the last accepted basis on the medicine through a blank form, move or undo.
  let acceptedForm = "", pendingChange = "", reviewRead = false, productChanged = false, explicitUnit = "";
  const currentUnit = () => unit.value.trim().normalize("NFKC");
  const differentUnit = () => row.dataset.masterUnit && currentUnit() !== row.dataset.masterUnit.normalize("NFKC");
  // A dose cannot be confirmed between clearing the previous medicine and choosing its replacement.
  const canConfirm = () => Boolean(name.value.trim() && system.value && code.value.trim() && currentUnit());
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
    confirm.disabled = !canConfirm();
    row.amountCheck = check.hidden ? null : confirm;
  };
  row.checkAmount = (reason, {product = false, reviewRead: resetPotency = false} = {}) => {
    if (!row.hasAmount()) return;
    if (product) {
      productChanged = true;
      explicitUnit = standard.value = conversion.value = "";
      if (resetPotency) {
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
    if (!canConfirm()) return;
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
    const text = RX_EP_BASIS(row.epForm);
    basis.textContent = text;
    amount.setAttribute("aria-label", row.drugLabel + " " + text);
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
