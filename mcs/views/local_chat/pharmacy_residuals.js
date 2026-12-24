"use strict";
const RESIDUAL_ACTIONS = {unknown: "未定", continue: "継続使用", adjust: "調整", return: "返納",
  disposal_consult: "廃棄相談", take_back: "持ち帰り"};
const RESIDUAL_REASONS = {"": "未記入", forgot: "飲み忘れ", stopped: "中止", prn: "頓服", surplus: "余り", other: "その他"};
const RESIDUAL_DESTINATIONS = {returned_to: "返納", disposed: "処分", kept_at_office: "薬局で保管"};
const RESIDUAL_STATES = {none: "残薬なし", unchecked: "未確認", present: "残薬あり"};

function residualBase(row) {
  return {item_key: row.item_key, expected_version: row.version};
}

async function residualForm(patient, reload, row = {}) {
  const spec = [["drug_name", "薬剤名（必須）"], ["quantity", "数量（未計数なら空欄）", "number"],
    ["unit", "単位"], ["reason", "残った理由", "select", RESIDUAL_REASONS], ["storage", "保管状態"],
    ["appearance", "外観"], ["action", "対応", "select", RESIDUAL_ACTIONS],
    ["reuse", "この薬の残薬を活用する", "checkbox", false], ["note", "メモ", "textarea"]];
  if (!row.item_key) spec.unshift(["visit_id", "訪問", "select", await rxPaperChoices(patient, true)]);
  const form = rxPaperForm("残薬を保存", "residual.save", spec, row, reload, values => {
    if (values.quantity !== "" && !values.unit.trim()) return "数量の単位を入力してください。";
    const code = drug.dataset.code || "", system = drug.dataset.system || "";
    return {...(row.item_key ? residualBase(row) : {}), values: {...values, patient_id: patient,
      visit_id: row.visit_id || Number(values.visit_id) || null, quantity: values.quantity === "" ? null : Number(values.quantity),
      drug_code: code, code_system: system}};
  }, [rxPatient(patient)]);
  const drug = form.querySelector('[name="drug_name"]');
  drug.dataset.code = row.drug_code || "";
  drug.dataset.system = row.code_system || "";
  drug.addEventListener("input", () => {drug.dataset.code = ""; drug.dataset.system = "";});
  paperDrugSearch(drug, item => {
    if (item.code_system && item.code) {drug.dataset.code = item.code; drug.dataset.system = item.code_system;}
  });
  form.querySelector('[name="quantity"]').step = "any";
  return form;
}

function residualDescription(row) {
  return el("div", null, "", el("strong", [row.drug_name, row.quantity == null ? "未計数" : row.quantity + row.unit,
    row.removed && "取消済み"].filter(Boolean).join("・")),
    el("p", [row.visit_date, RESIDUAL_REASONS[row.reason], row.storage, row.appearance, RESIDUAL_ACTIONS[row.action],
      row.reuse && "活用する", row.note, row.taken_at, row.taken_at && row.taken_quantity + row.unit,
      RESIDUAL_DESTINATIONS[row.disposition], row.disposition_to].filter(Boolean).join("・")));
}

function residualEntry(row, reload) {
  const patient = row.patient_id, node = residualDescription(row), base = residualBase(row);
  const context = [rxPatient(patient), ["薬剤", row.drug_name]];
  node.append(rxPaperList("変更履歴", "residual.history", patient, () => true, residualDescription, null, {item_key: row.item_key}));
  const uses = row.uses || [];
  const active = uses.some(use => !use.cancelled_at);
  if (row.remaining != null) node.append(el("p", "残り " + row.remaining + row.unit));
  for (const use of uses) node.append(residualUseEntry(row, use, reload));
  if (row.reuse && !row.taken_at && row.remaining > 0) {
    node.append(restrictToActor(rxPaperAction("使った残薬を記録", () => residualUseForm(row, reload)),
      () => hc.resident && rxProfession()));
  }
  if (active) return node;
  if (!row.taken_at) {
    node.append(rxPaperAction("残薬を直す", () => residualForm(patient, reload, row)));
    if (row.quantity > 0) node.append(rxPaperAction("持ち帰り・返納を記録", () => {
      const form = rxPaperForm("完了を記録", "residual.take-back", [
        ["taken_at", "日時（必須）", "datetime-local"], ["taken_by", "担当（必須）", "staff"],
        ["taken_quantity", "数量 " + row.unit + "（必須）", "number"],
        ["disposition", "処分区分（必須）", "select", {"": "選択してください", ...RESIDUAL_DESTINATIONS}],
        ["disposition_to", "処分・返納・保管先（必須）"]
      ], {taken_at: rxReceivedNow(), taken_by: hc.actor}, reload,
      values => ({...base, values: {...values, taken_quantity: Number(values.taken_quantity)}}), context);
      form.querySelector('[name="taken_quantity"]').step = "any";
      return form;
    }));
    node.append(rxPaperAction("残薬から提案を作る", () => inquiryDraft(patient, reload, {
      category: "residual", kind: "proposal", target_drug: row.drug_name, visit_id: row.visit_id,
      visit_date: row.visit_date, residual_item_key: row.item_key})));
  }
  node.append(rxPaperAction("残薬記録を取り消す", () => rxPaperForm("取消を記録", "residual.remove",
    [["reason", "取消理由（必須）"]], {}, reload, values => ({...base, ...values}), context)));
  return node;
}

async function residualChecks(patient, reload) {
  const choices = await rxPaperChoices(patient, true);
  const select = field(["visit_id", "確認する訪問", "select", choices], "", "residual");
  const input = select.querySelector("select"), area = el("div", null, "", {"aria-live": "polite"});
  input.onchange = async () => {
    const visit = Number(input.value);
    area.replaceChildren();
    if (!visit) return;
    try {
      const {check} = await api("hc/pharmacy/residuals", {patient, visit});
      if (visit !== Number(input.value)) return;
      area.append(el("p", RESIDUAL_STATES[check.state]));
      if (check.conflict) area.append(el("p", "残薬の確認結果が一致しません。薬歴と数量を確認してください。", "hc-caution"));
      if (check.state !== "present" || check.conflict) area.append(rxPaperForm("確認結果を保存", "residual.check",
        [["state", "確認結果", "select", {unchecked: "未確認", none: "残薬なし"}]], {state: check.declared}, reload,
        values => ({expected_version: check.version, values: {...values, patient_id: patient, visit_id: visit}}),
        [rxPatient(patient), ["訪問", choices[visit]]]));
    } catch {
      if (visit === Number(input.value)) area.replaceChildren(el("p", "確認結果を読み込めませんでした。"));
    }
  };
  return el("div", null, "", select, area);
}

function pharmacyResiduals(patient, current) {
  return rxPaperList("残薬", "residuals", patient, current, residualEntry, reload => el("div", null, "",
    rxPaperAction("訪問ごとの確認", () => residualChecks(patient, reload)),
    rxPaperAction("薬ごとの残薬を記録", () => residualForm(patient, reload))));
}

function residualPeriod(plan) {
  if (!plan.suggested_days) return "日数案を計算できません";
  return plan.suggested_days + "日分" + (plan.suggested_end ? "（" + plan.started_on + "〜" + plan.suggested_end + "）" : "");
}

async function residualUseForm(row, reload) {
  const versions = new Map(), choices = await rxPaperChoices(row.patient_id, false, versions);
  const form = rxPaperForm("活用を記録", "residual.use", [
    ["prescription", "反映した処方（必須）", "select", choices],
    ["measure", "入力単位", "select", {quantity: row.unit, days: "日分"}],
    ["amount", "使った量（必須）", "number"]
  ], {measure: "quantity"}, reload, values => {
    const prescription = Number(values.prescription);
    return {...residualBase(row), prescription, prescription_version: versions.get(prescription),
      [values.measure === "days" ? "days" : "used_quantity"]: Number(values.amount)};
  }, [rxPatient(row.patient_id), ["薬剤", row.drug_name], ["残り", row.remaining + row.unit]], async body => {
    const {plan} = await hcPost("pharmacy/residual.preview", body, {quiet: true});
    return [["差し引く数量", plan.used_quantity + row.unit], ["残薬分の服用期間案", residualPeriod(plan)],
      ["処方の扱い", "処方は変更しません。服用期間は処方の画面で確認してください。"]];
  });
  form.querySelector('[name="amount"]').step = "any";
  return form;
}

function residualUseEntry(row, use, reload) {
  const label = [use.issued_on, use.institution, use.used_quantity + row.unit, use.cancelled_at ? "活用取消済み" : "活用済み",
    use.voided_at ? "処方は取消済み" : use.current_version !== use.prescription_version && "処方の版が更新されました"].filter(Boolean).join("・");
  const area = el("div", null, "", el("p", label));
  if (use.cancelled_at) {area.append(el("p", use.reason)); return area;}
  area.append(el("p", "残薬分の服用期間案　" + residualPeriod(use)));
  area.append(rxPaperAction("処方と服用期間を確認", async () => {
    const data = await api("hc/pharmacy/prescriptions", {patient: row.patient_id, id: use.prescription_id});
    const rx = data.items[0];
    if (rx?.patient_id !== row.patient_id || rx.prescription_id !== use.prescription_id) throw new Error("処方を照合できませんでした。");
    const entry = rxEntry(rx, reload);
    entry.open = true;
    return entry;
  }));
  area.append(restrictToActor(rxPaperAction("活用を取り消す", () => rxPaperForm("活用を取り消す", "residual.cancel-use",
    [["reason", "取消理由（必須）"]], {}, reload, values => ({...residualBase(row), prescription: use.prescription_id, ...values}),
    [rxPatient(row.patient_id), ["薬剤", row.drug_name], ["活用", label]])), () => hc.resident && rxProfession()));
  return area;
}
