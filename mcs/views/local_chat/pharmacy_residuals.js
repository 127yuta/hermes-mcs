"use strict";
Object.assign(HC_ERRORS, {
  residual_conflict: "同じ訪問に「残薬なし」と残薬の明細があります。薬歴と薬ごとの数量を確認してください。",
  residual_duplicate: "この薬はすでに記録されています。残薬の記録と活用先を確認してください。",
  residual_days_unavailable: "服用日程から日数に換算できません。使った数量を確認してください。",
  residual_recounted: "新しい残薬の記録があります。最新の数量を確認してください。"
});
const RESIDUAL_ACTIONS = {unknown: "未定", continue: "継続使用", adjust: "調整", return: "返納",
  disposal_consult: "廃棄相談", take_back: "持ち帰り"};
const RESIDUAL_REASONS = {"": "未記入", forgot: "飲み忘れ", stopped: "中止", prn: "頓服", surplus: "余り", other: "その他"};
const RESIDUAL_DESTINATIONS = {returned_to: "返納", disposed: "処分", kept_at_office: "薬局で保管"};
const RESIDUAL_STATES = {none: "残薬なし", unchecked: "未確認", present: "残薬あり"};
const RESIDUAL_MEASUREMENT = [["counted_at", "数えた日時（分かる場合）", "datetime-local"],
  ["stock_ref", "別の現物を区別する目印（任意）"]];

function residualBase(row) {
  return {item_key: row.item_key, expected_version: row.version};
}

function residualCountBase(row) {
  return {...residualBase(row), ...(row.count_revision ? {count_revision: row.count_revision} : {})};
}

const RESIDUAL_COUNT_REASONS = {
  count_order: "数えた順序が不明", stock_unknown: "同じ現物か未確認", count_missing: "次の記録は未計数",
  declared_none: "訪問全体で残薬なしの記録あり", declaration_conflict: "残薬の記録が不一致",
  unchecked: "次の訪問では未確認", movement_order: "活用・持ち帰りと実測の順序が不明",
  movement_unit: "単位が不一致", check_balance: "残量が不一致", count_time: "実測日時と訪問が不一致",
  recounted: "新しい実測あり"
};
function residualAvailable(row) {
  if (!row.reuse || row.removed || row.visit_cancelled || row.taken_at || row.recounted_on || row.count_reasons?.length) return null;
  const amount = Object.hasOwn(row, "available_after_reservations") ? row.available_after_reservations :
    Object.hasOwn(row, "available_quantity") || row.count_revision ? row.available_quantity : row.remaining;
  return Number.isFinite(amount) && amount >= 0 ? amount : null;
}

function residualBalance(row) {
  const available = residualAvailable(row), unit = row.unit || "";
  const reasons = [...new Set((row.count_reasons || []).map(key => RESIDUAL_COUNT_REASONS[key] || "実測と履歴を要確認"))];
  const details = [row.used_quantity > 0 && "活用済み " + row.used_quantity + unit,
    row.related_used_quantity > 0 && "関連明細で活用済み " + row.related_used_quantity + unit,
    row.related_taken_quantity > 0 && "関連明細で持ち帰り " + row.related_taken_quantity + unit,
    row.reserved_quantity > 0 && "他の処方で予定 " + row.reserved_quantity + unit,
    row.taken_at && "持ち帰り " + row.taken_quantity + unit,
    Number.isFinite(row.remaining) && "台帳残り " + row.remaining + unit].filter(Boolean);
  const state = row.removed ? "取消済み" : row.visit_cancelled ? "訪問取消済み" : row.taken_at ? "持ち帰り済み" :
    row.recounted_on ? row.recounted_on + "に再計数" : reasons.length ? "要確認　" + reasons.join("・") :
    row.quantity == null ? "" : !row.reuse ? "活用の指定なし" : available == null ? "今回使える量は未確認" :
    (row.reserved_for?.length ? "予定を除いた残り " : "今回使える量 ") + available + unit + (available === 0 && row.quantity > 0 ?
      row.used_quantity === row.quantity ? "（全量活用済み）" : row.reserved_quantity === row.quantity ? "（全量予定済み）" : "" : "");
  return el("div", null, "previsit-lines",
    state ? el("span", state, reasons.length ? "hc-caution" : "") : null,
    details.length && (available != null && available !== row.quantity || row.remaining !== row.quantity ||
      row.related_used_quantity || row.related_taken_quantity || row.reserved_quantity) ?
      el("details", null, "hc-details", el("summary", "実測後の内訳"), el("p", details.join(" ・ "))) : null);
}

// The ledger supplies these keys. Neither a matching name nor an adjacent date links two measurements.
function residualRelated(row, current) {
  const keys = [...new Set(row.related_item_keys || [])].filter(id => Number.isSafeInteger(id) && id > 0 && id !== row.item_key);
  if (!keys.length) return null;
  const panels = keys.map(id => pharmacyReadPanel(row.patient_id, "関連する実測・持ち帰り　明細 " + id,
    async (_reload, _valid, _summary, original) => {
      const page = await original("hc/pharmacy/residuals", {id});
      const other = page.items?.length === 1 && page.items[0];
      if (!other || page.more || other.item_key !== id || other.patient_id !== row.patient_id ||
          !other.related_item_keys?.includes(row.item_key) || other.removed ||
          (other.stock_ref || "") !== (row.stock_ref || "")) throw new Error();
      return residualDescription(other);
    }, {current, cancelReads: true}));
  return panels.length === 1 ? panels[0] : el("details", null, "hc-details",
    el("summary", "関連する実測・持ち帰り " + panels.length + "件"), panels);
}

function residualUnitNotice(form, row, entries = null) {
  if (row.item_key || !row.unit_conflict) return;
  const saved = (row.conflicting_items || []).map(item =>
    item.drug_name + "・" + (item.quantity == null ? "未計数" : item.quantity) + (item.unit || "（単位未記入）") + "（明細 " + item.item_key + "）");
  form.append(el("p", [saved.length ? "保存済み　" + saved.join("、") : "",
    entries ? "同じ薬の可能性があります。処方の規格と単位を確認してください。" :
      "規格と単位を確認するまで保存しません。", "この候補からは保存しません。"
  ].filter(Boolean).join("　"), "hc-caution", {role: "status"}));
  for (const control of form.querySelectorAll("input, button")) control.disabled = true;
  for (const item of row.conflicting_items || []) {
    const entry = entries?.get(item.item_key);
    if (entry) form.append(el("button", "保存済みの明細 " + item.item_key + "へ", "text-button", {type: "button", onclick: () => {
      const target = entry.querySelector('[name="quantity"]') || entry;
      if (target === entry) target.tabIndex = -1;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: "nearest"});
    }}));
  }
}

// The old number belongs to the original unit and stock. A restored draft is not a fresh measurement.
function residualQuantityCheck(form, original) {
  const quantity = form.querySelector('[name="quantity"]'), unit = form.querySelector('[name="unit"]');
  const drug = form.querySelector('[name="drug_name"]'), stock = form.querySelector('[name="stock_ref"]');
  const changed = row => row.quantity != null && (unit.value.trim() !== (row.unit || "") ||
    stock && stock.value.trim() !== (row.stock_ref || "") || drug && (drug.value.trim() !== row.drug_name ||
      drug.dataset.code !== (row.drug_code || "") || drug.dataset.system !== (row.code_system || "")));
  const note = el("p", "", "hc-caution", {hidden: true, role: "status"});
  form.append(note);
  let measured = null;
  const check = () => {
    const row = original();
    note.hidden = !changed(row) || measured === row || quantity.value !== "" && Number(quantity.value) !== row.quantity;
    note.textContent = note.hidden ? "" : "前の実測は" + row.quantity + row.unit + "です。現物を数え直し、数量を入力してください。";
    return note.textContent;
  };
  form.addEventListener("input", event => {
    if ([unit, stock, drug].includes(event.target)) measured = null;
    if (event.target === quantity) measured = !event.draftRestored && quantity.value !== "" &&
      !quantity.validity?.badInput ? original() : null;
    check();
  });
  check.confirmed = () => measured === original() && quantity.value !== "";
  return check;
}

async function residualForm(patient, reload, row = {}, counter = null) {
  const fixed = counter && !counter.free;
  const same = rxPaperReadGuard();
  const current = () => same() && (!counter?.current || counter.current());
  const draft = () => [patient, row.item_key ?? "create", row.version ?? 0, row.visit_id ?? null,
    counter?.visit.version ?? null, counter?.visit.visit_date ?? null, row.item_key ? null : counter?.source ?? null];
  let stopped = null, recount = false, explainQuantity, submitted, distinctFrom;
  const spec = fixed ? [["quantity", row.drug_name, "number"], ["unit", "単位"]] :
    [["drug_name", "薬剤名（必須）"], ["quantity", "数量（未計数なら空欄）", "number"],
    ["unit", "単位"], ["reason", "残った理由", "select", RESIDUAL_REASONS], ["storage", "保管状態"],
    ["appearance", "外観"], ["action", "対応", "select", RESIDUAL_ACTIONS],
    ["reuse", "この薬の残薬を活用する", "checkbox", false], ["note", "メモ", "textarea"]];
  spec.push(...RESIDUAL_MEASUREMENT);
  if (!counter && !row.item_key) spec.unshift(["visit_id", "訪問", "select", await rxPaperChoices(patient, true)]);
  const context = [rxPatient(patient)];
  if (counter) context.push(["訪問", visitWhen(counter.visit)]);
  if (fixed) context.push(["薬剤", row.drug_name]);
  const form = rxPaperForm("残薬を保存", "residual.save", spec, row, reload, values => {
    if (stopped) return "保存内容を照合してください。入力は未保存です。";
    if (recount) return "現物を数え直して数量を入力してください。";
    if (!row.item_key && row.unit_conflict) return "保存を保留しています。上の注意を確認してください。";
    if (fixed && values.quantity === "") return "未確認の薬は保存しません。数えて残っていなければ0を入れてください。";
    if (values.quantity !== "" && !values.unit.trim()) return "数量の単位を入力してください。";
    if (fixed && row.item_key && row.quantity === Number(values.quantity) && row.unit === values.unit.trim() &&
        (row.counted_at || "") === values.counted_at && (row.stock_ref || "") === values.stock_ref.trim())
      return "この数量と単位は保存済みです。";
    const issue = checkQuantity();
    if (issue) return issue;
    const code = fixed ? row.drug_code : drug.dataset.code;
    const system = fixed ? row.code_system : drug.dataset.system;
    const identity = {drug_code: code || "", code_system: system || "", drug_name: fixed ? row.drug_name : values.drug_name.trim()};
    if (distinctFrom != null && (!values.stock_ref.trim() || values.stock_ref.trim() === distinctFrom))
      return "別の現物を区別する目印を入力してください。";
    if (counter?.free && counter.items.some(item => residualMayMatch(item, identity) &&
        (!values.stock_ref.trim() || values.stock_ref.trim() === (item.stock_ref || ""))))
      return "同じ薬の記録があります。保存済みの明細で規格と単位を確認してください。";
    submitted = {...values, patient_id: patient, ...identity,
      visit_id: row.visit_id || Number(values.visit_id) || null, quantity: values.quantity === "" ? null : Number(values.quantity),
      counted_at: values.counted_at || null, stock_ref: values.stock_ref.trim(),
      unit: values.unit.trim(), quantity_confirmed: checkQuantity.confirmed()};
    return {...(row.item_key ? residualCountBase(row) : {}), ...(counter ? {expected_visit_version: counter.visit.version} : {}),
      values: submitted};
  }, context, {draft, onReviewChanged: counter ? compare : null, inline: counter ? {
    current, once: counter.free,
    blocked: () => !row.item_key && row.unit_conflict ? "同じ薬の記録があります。規格と単位を確認してください。" : "",
    recover: (error, reset) => ["residual_duplicate", "outcome_unknown", "residual_recounted", "bad_transition"].includes(error.code)
      ? compare(reset, error.code === "outcome_unknown", error.residualCandidates) : null,
    verify: (record, values) => record.item_key > 0 && record.patient_id === patient &&
      record.visit_id === counter.visit.visit_id && record.quantity === values.quantity &&
      record.unit === values.unit.trim() && record.drug_name === values.drug_name &&
      record.code_system === values.code_system && record.drug_code === values.drug_code &&
      (record.stock_ref || "") === values.stock_ref && (record.counted_at || null) === values.counted_at,
    saved: record => {row = record; return counter.refresh(record);},
  } : null});
  const stock = form.querySelector('[name="stock_ref"]');
  function compare(reset, unknown = false, candidates) {
    const message = form.querySelector(".record-result");
    const active = visitAutosaveGuard(form, message, current);
    const basis = unknown || !row.item_key ? {...row, ...submitted} : row;
    stopped = residualComparison(form, counter.visit, basis, active, (record, action) => {
      row = record;
      stopped = null;
      recount = action === "correct";
      if (counter.free) {
        reset();
        form.querySelector("fieldset").disabled = true;
        return counter.refresh(record, true);
      }
      // Compare subsequent edits against the ledger version just read, preserving the local input.
      if (recount) {
        const controls = spec.map(([name]) => form.querySelector('[name="' + name + '"]'));
        const local = controls.map(control => control.value);
        controls.forEach((control, i) => {control.value = String(record[spec[i][0]] ?? "");});
        const capture = reset.captureSubmitted();
        controls.forEach((control, i) => {control.value = local[i];});
        capture();
      } else reset();
      form.querySelector("fieldset").disabled = !residualCanCorrect(row);
      if (residualCanCorrect(row)) bindEditorDraft(form, ["rxPaper", "residual.save", ...draft()], current);
      message.textContent = recount ? "現物を数え直して数量を入力してください。" : "保存済みの実測を採用しました。";
      checkQuantity();
      explainQuantity();
      counter.refresh(record);
    }, counter.free, candidates, () => {
      stopped = null;
      distinctFrom = basis.stock_ref || "";
      recount = true;
      stock.focus();
      message.textContent = "別の現物を区別する目印を入れ、現物を数え直してください。";
    }, counter.showCandidate);
    return unknown ? "保存結果を確認できません。保存内容を照合してください。" : "明細が変わりました。入力は未保存です。";
  }
  const quantity = form.querySelector('[name="quantity"]');
  quantity.step = "any";
  stock.maxLength = 80;
  const checkQuantity = residualQuantityCheck(form, () => row);
  if (counter) form.addEventListener("input", event => {
    if (stopped) stopped();
    else if (event.target === quantity && !event.draftRestored) recount = false;
  });
  if (fixed) {
    explainQuantity = residualStepper(form, quantity, row.drug_name);
    residualUnitNotice(form, row);
    return form;
  }
  const drug = form.querySelector('[name="drug_name"]');
  drug.dataset.code = row.drug_code || "";
  drug.dataset.system = row.code_system || "";
  drug.addEventListener("input", () => {drug.dataset.code = ""; drug.dataset.system = "";});
  paperDrugSearch(drug, item => {
    if (item.code_system && item.code) {drug.dataset.code = item.code; drug.dataset.system = item.code_system;}
  });
  return form;
}

// Re-read just this visit's residual ledger. A missing saved key is never a licence to create another.
async function residualHeld(patient, visit, before, active) {
  const rows = [];
  try {
    for (;;) {
      const page = await api("hc/pharmacy/residuals", {patient, visit: visit.visit_id, offset: rows.length});
      if (!active() || page.check?.patient_id !== patient || page.check.visit_id !== visit.visit_id ||
          page.check.visit_cancelled || page.check.visit_version != null && page.check.visit_version !== visit.version ||
          page.items.some(item => item.patient_id !== patient || item.visit_id !== visit.visit_id)) return undefined;
      rows.push(...page.items);
      if (!page.more) break;
      if (!page.items.length) return undefined;
    }
    const matches = rows.filter(item => before.item_key ? item.item_key === before.item_key :
      residualMayMatch(before, item) && (item.stock_ref || "") === (before.stock_ref || ""));
    return matches.length > 1 ? undefined : matches[0] || null;
  } catch (error) {
    active(patientReadDenied(error) ? {code: "bad_scope"} : error);
    return undefined;
  }
}

function residualCanCorrect(row) {
  return !row.removed && !row.visit_cancelled && !row.taken_at && !row.recounted_on &&
    !row.count_reasons?.some(reason => ["recounted", "count_missing"].includes(reason)) &&
    !row.uses?.some(use => !use.cancelled_at) && !(row.used_quantity > 0);
}

// Both actions recheck the displayed edition before replacing a local count or resuming its editor.
// The comparison itself is read-only. Edits made during a read invalidate the pending decision.
function residualComparison(form, visit, before, active, apply, free = false, candidates, separate, showCandidate) {
  const field = name => form.querySelector('[name="' + name + '"]');
  const quantity = field("quantity"), unit = field("unit"), stock = field("stock_ref"), time = field("counted_at");
  const local = el("p"), result = el("div", null, "previsit-lines", {role: "status"});
  const read = el("button", "保存内容を照合", "text-button", {type: "button"});
  const panel = el("div", null, "previsit-lines", local, read, result);
  let editing = 0, comparing = false;
  const amount = (value, label) => value == null || value === "" ? "未計数" : value + (label || "（単位未記入）");
  const changed = () => {
    editing++;
    local.textContent = ["入力中（未保存） " + amount(quantity.value, unit.value.trim()), stock.value.trim(),
      time.value.replace("T", " ")].filter(Boolean).join(" ・ ");
  };
  changed();
  const valid = record => record && Number.isSafeInteger(record.item_key) && record.item_key > 0 &&
    Number.isSafeInteger(record.version) && record.version > 0 && record.version >= (before.version || 0) &&
    (!before.count_revision || record.count_revision) && (!before.item_key || before.item_key === record.item_key) &&
    record.drug_name === before.drug_name && (record.drug_code || "") === (before.drug_code || "") &&
    (record.code_system || "") === (before.code_system || "") &&
    (!record.visit_date || record.visit_date === visit.visit_date) && !record.visit_cancelled && !record.removed &&
    (record.quantity === null || Number.isFinite(record.quantity) && record.quantity >= 0 && record.quantity <= 9999 && record.unit);
  const sameStock = record => (!free || field("drug_name").value.trim() === before.drug_name &&
    (field("drug_name").dataset.code || "") === before.drug_code && field("storage").value.trim() === (record.storage || "")) &&
    record.unit === unit.value.trim() && (record.stock_ref || "") === stock.value.trim() &&
    (record.storage || "") === (before.storage || "") && (!before.unit || record.unit === before.unit);
  const compare = async (action = null, seen = null, button = read) => {
    if (comparing || !active() || !form.contains(panel)) return;
    comparing = true;
    const turn = editing;
    const record = await residualHeld(visit.patient_id, visit, before, active);
    comparing = false;
    if (!active() || !form.contains(panel)) return;
    const waiting = document.activeElement === button;
    result.replaceChildren();
    const candidate = !before.item_key && record && !record.removed && !record.visit_cancelled &&
      (!record.visit_date || record.visit_date === visit.visit_date) && candidates?.some(ref =>
      ref.item_key === record.item_key && ref.version === record.version) && residualMayMatch(record, before);
    if (candidate && !valid(record)) {
      result.append(residualDescription(record), el("p", "薬品コードか規格が異なります。保存済みの明細を確認してください。", "hc-caution"));
    } else if (!valid(record)) {
      result.append(el("p", record === undefined ? "保存済みの数を確認できません。通信が戻ったら照合してください。" :
        "同じ明細の有効な版を確認できません。訪問を開き直してください。", "hc-caution"));
    } else {
      const editable = residualCanCorrect(record);
      const identical = seen && record.item_key === seen.item_key && record.version === seen.version &&
        record.count_revision === seen.count_revision && record.quantity === seen.quantity && record.unit === seen.unit &&
        record.stock_ref === seen.stock_ref && record.counted_at === seen.counted_at;
      if (action && turn === editing && identical && sameStock(record) && (action === "adopt" || editable)) {
        if (action === "adopt") {
          quantity.value = record.quantity == null ? "" : String(record.quantity);
          unit.value = record.unit;
          time.value = record.counted_at || "";
          stock.value = record.stock_ref || "";
        }
        panel.remove();
        apply(record, action);
        if (waiting) {
          const target = quantity.disabled ? form : quantity;
          if (target === form) target.tabIndex = -1;
          target.focus({preventScroll: true});
          target.scrollIntoView({block: "nearest"});
        }
        return;
      }
      if (action) result.append(el("p", "照合中に内容が変わりました。もう一度比べてください。", "hc-caution"));
      result.append(el("p", ["保存済み " + amount(record.quantity, record.unit), record.stock_ref,
        record.counted_at?.replace("T", " "), "更新 " + fmt(record.updated_at)].filter(Boolean).join(" ・ ")), residualBalance(record));
      const related = residualRelated(record, active);
      if (related) result.append(related);
      if (!sameStock(record)) result.append(el("p", "単位か現物の目印・保管状態が異なります。元の明細を確認してください。", "hc-caution"));
      else {
        const choose = (label, action) => {
          const button = el("button", label, "button", {type: "button"});
          bindReadButton(button, () => compare(action, record, button));
          return button;
        };
        result.append(el("div", null, "card-actions", choose(free ? "入力を破棄して保存済みを採用" : "保存済みを採用", "adopt"),
          free ? null : editable ? choose("数え直して訂正", "correct") : el("span", "この明細は訂正できません。", "hc-quiet")));
      }
    }
    if (candidate && showCandidate) {
      result.append(el("button", "保存済みの明細 " + record.item_key + "へ", "text-button", {type: "button", onclick: () => {
        if (active() && form.contains(panel)) showCandidate(record);
      }}));
    }
    if (candidate && free && separate && residualCanCorrect(record)) {
      result.append(el("button", "別の現物として数え直す", "text-button", {type: "button", onclick: () => {
        if (!active() || !form.contains(panel)) return;
        panel.remove();
        separate();
      }}));
    }
    if (waiting && button !== read) read.focus({preventScroll: true});
  };
  bindReadButton(read, () => compare());
  form.append(panel);
  return changed;
}

// One medicine's count inside the visit record's draft. Like the draft it is kept shortly after the last change,
// without a button or a review, and it never takes the focus or switches the fields off: the writer is counting.
// A write that gets no answer is settled by reading the ledger, never by sending again blind.
function residualCount(patient, visit, row, current, counted) {
  const name = row.drug_name;
  // The stepper moves the name out of the label, so each field carries the medicine in its own name.
  const quantity = el("input", null, "", {name: "quantity", type: "number", step: "any", value: row.quantity ?? "", autocomplete: "off",
    "aria-label": name + "の数量"});
  const unit = el("input", null, "", {name: "unit", type: "text", value: row.unit || "", autocomplete: "off", "aria-label": name + "の単位"});
  const status = el("div", null, "record-result", {role: "status"});
  const root = el("div", null, "visit-task-form residual-counter", {},
    el("div", null, "work-fields", el("label", null, "hc-field", el("span", name), quantity), el("label", "単位", "hc-field", unit)), status);
  const measurement = el("details", null, "hc-details", el("summary", "実測日時・現物の目印"),
    RESIDUAL_MEASUREMENT.map(spec => rxPaperField(spec, row[spec[0]])));
  root.append(measurement);
  const time = measurement.querySelector('[name="counted_at"]'), stock = measurement.querySelector('[name="stock_ref"]');
  stock.maxLength = 80;
  // #1978 処方行からの移動先として、この薬の計数欄を処方行の薬と同じ鍵で見つけられるようにする。
  root.dataset.drugKey = JSON.stringify([row.code_system || "", row.drug_code || row.drug_name]);
  root.dataset.autosave = "true";
  const explainQuantity = residualStepper(root, quantity, name);
  residualUnitNotice(root, row);
  const active = visitAutosaveGuard(root, status, current);
  let saved = row, sending = null, timer = null, composing = false, stopped = null, doubt = null, recount = false;
  const checkQuantity = residualQuantityCheck(root, () => saved);
  const shown = () => ({quantity: quantity.value === "" ? null : Number(quantity.value), unit: unit.value.trim(),
    counted_at: time.value || null, stock_ref: stock.value.trim()});
  // A medicine that was never saved has nothing to keep until it is counted.
  const unsent = () => {
    if (quantity.validity?.badInput || time.validity?.badInput) return true;
    const now = shown();
    if (now.counted_at !== (saved.counted_at || null) || now.stock_ref !== (saved.stock_ref || "")) return true;
    if (!saved.item_key) return now.quantity !== null;
    return now.quantity !== saved.quantity || now.unit !== (saved.unit || "");
  };
  const open = () => composing || Boolean(sending || doubt || stopped) || unsent();
  const say = (text, again = null) => {
    status.replaceChildren();
    status.textContent = text;
    if (again) status.append(el("button", again, "text-button", {type: "button", onclick: () => save(true)}));
  };
  const mark = () => {
    if (!active()) return;
    const dirty = open();
    trackEditor(root, dirty, name + "の残薬");
    if (dirty) {
      root.dataset.unsaved = "true";
      changedField.set(root, composing || document.activeElement === unit ? unit : quantity);
    } else {
      delete root.dataset.unsaved;
      changedField.delete(root);
    }
  };
  const stop = (text, basis, candidates) => {
    clearTimeout(timer);
    say(text + "入力を残しました。照合できない場合は訪問を開き直してください。");
    stopped = residualComparison(root, visit, basis, active, (record, action) => {
      saved = record;
      stopped = null;
      recount = action === "correct";
      if (!residualCanCorrect(record)) {
        for (const control of root.querySelectorAll("input, button")) control.disabled = true;
        say("保存済みの実測を表示しています。この明細は訂正できません。");
        status.append(residualBalance(record));
      } else say(recount ? "現物を数え直し、数量を入力してください。入力後に自動で保存します。" : "保存済みの実測を採用しました。");
      checkQuantity();
      explainQuantity();
      mark();
      counted?.(record);
    }, false, candidates);
  };
  const refusal = () => {
    const now = shown();
    if (recount) return "現物を数え直し、数量を入力してください。";
    if (!saved.item_key && row.unit_conflict) return "保存を保留しています。上の注意を確認してください。";
    if (quantity.validity?.badInput) return "数量を数字で入力してください。";
    if (time.validity?.badInput) return "数えた日時を最後まで入力してください。";
    if (!saved.item_key && now.quantity === null) return "数量を入力すると、実測日時と現物の目印も保存します。";
    if (now.quantity === null) return "保存した数は空欄に戻せません。数え直した数を入れてください。記録を取り消すときは、患者の「処方」の「残薬」で取り消します。";
    if (!(now.quantity >= 0 && now.quantity <= 9999)) return "数量は0から9999までで入力してください。";
    if (!now.unit) return "数量の単位を入力してください。";
    const issue = checkQuantity();
    if (issue) return issue;
    if (!hc.actor) return HC_ERRORS.actor_required;
    return "";
  };
  const keep = record => {
    saved = record;
    if (root.isConnected) say(composing || unsent() ? "変更した残薬の数や単位は未保存です。" : "保存しました。");
    counted?.(record);
    return true;
  };
  // Answers true when the ledger holds the write, null when it never arrived, false when that is unknown or it differs.
  const resolveDoubt = async () => {
    const {matches, before} = doubt;
    const found = await residualHeld(patient, visit, before, active);
    if (!active()) return false;
    if (found === undefined) {
      say("保存できたか確認できていません。入力は残しています。通信が戻ったら確かめてください。", "保存できたか確かめる");
      return false;
    }
    doubt = null;
    if (matches(found) && residualCanCorrect(found)) return keep(found);
    if (before.item_key ? found?.item_key === before.item_key && found.version === before.version &&
        found.count_revision === before.count_revision && residualCanCorrect(found) : found === null) return null;
    stop(found?.actor_staff_id && found.actor_staff_id !== hc.actor ?
      "別の職員がこの薬の残薬を更新したため、再送を止めました。" :
      "今回の保存が台帳の記録と一致しません。再送を止めました。", before);
    return false;
  };
  const write = async () => {
    if (!active()) return false;
    const sent = shown(), before = saved.item_key ? saved : {...saved, unit: sent.unit, stock_ref: sent.stock_ref}, actor = hc.actor;
    const values = {patient_id: patient, visit_id: visit.visit_id, ...sent, drug_name: name,
      drug_code: row.drug_code || "", code_system: row.code_system || "", quantity_confirmed: checkQuantity.confirmed()};
    const body = {...(before.item_key ? residualCountBase(before) : {}), expected_visit_version: visit.version, values};
    // A different operator can save the same count on the very next version while the reply is lost.
    const matches = record => record?.item_key > 0 && (!before.item_key || record.item_key === before.item_key) &&
      record.version === (before.item_key ? before.version + 1 : 1) && record.patient_id === patient &&
      record.visit_id === visit.visit_id && record.quantity === sent.quantity && record.unit === sent.unit &&
      (record.counted_at || null) === sent.counted_at && (record.stock_ref || "") === sent.stock_ref &&
      record.drug_name === name && record.code_system === values.code_system && record.drug_code === values.drug_code &&
      record.actor_staff_id === actor && !record.taken_at && !record.removed && !record.visit_cancelled;
    say("保存しています…");
    try {
      const data = await hcPost("pharmacy/residual.save", body, {quiet: true, verify: ({record}) => matches(record)});
      return active() && keep(data.record);
    } catch (error) {
      if (!active(error)) return false;
      if (error.code === "outcome_unknown") {
        doubt = {matches, before};
        const told = await resolveDoubt();
        if (told === null && active()) say("保存できていません（応答がありませんでした）。入力は残しています。", "もう一度保存");
        return told === true;
      }
      if (["version_conflict", "not_found", "residual_duplicate", "residual_recounted", "bad_transition", "visit_cancelled"].includes(error.code))
        stop(`保存していません（${error.message}）。`, before, error.residualCandidates);
      else say(`保存できていません（${error.message || "理由不明"}）。入力は残しています。`, "もう一度保存");
      return false;
    }
  };
  // One write at a time. ``now`` is a writer who leaves or asks; the clock hands later changes back to the clock.
  async function save(now = false) {
    clearTimeout(timer);
    timer = null;
    while (sending) await sending;
    // These counts go straight to the ledger. Even leaving must wait for the unit to be converted.
    if (!active() || composing) return;
    if (stopped || !doubt && !unsent()) {mark(); return;}
    const problem = doubt ? "" : refusal();
    if (problem) {say(problem); mark(); return;}
    root.setAttribute("aria-busy", "true");
    // A write that never arrived, with the screen back at what the ledger holds, leaves nothing to send.
    const settled = () => {
      if (!active()) return false;
      if (composing && unsent()) {say("変更した残薬の数や単位は未保存です。"); return false;}
      const problem = unsent() ? refusal() : "";
      if (problem) {say(problem); return false;}
      if (unsent()) return write();
      say(saved.item_key ? "保存しました。" : "");
      return true;
    };
    sending = doubt ? resolveDoubt().then(told => told === null ? settled() : told === true) : write();
    let stored = false;
    try {stored = await sending;} finally {
      sending = null;
      root.removeAttribute("aria-busy");
    }
    if (!active()) return;
    mark();
    if (!stored || stopped || !unsent() || composing) return;
    if (now) return save(true);
    timer = setTimeout(save, RECORD_SAVE_DELAY);
  }
  root.needsSave = () => !stopped && open();
  root.saveNow = () => save(true);
  const changed = event => {
    if (!active()) return;
    clearTimeout(timer);
    if (stopped) {stopped(); mark(); return;}
    if (!composing && event?.target === quantity && !event.draftRestored) recount = false;
    mark();
    if (composing) {
      if (!sending && !doubt) say("変換中の入力は未保存です。");
      return;
    }
    if (!unsent() && !doubt) {if (!sending) say(saved.item_key ? "保存しました。" : ""); return;}
    if (!sending && !doubt) say("");
    timer = setTimeout(save, RECORD_SAVE_DELAY);
  };
  root.addEventListener("compositionstart", () => {composing = true; changed();});
  root.addEventListener("compositionend", () => {composing = false; changed();});
  root.addEventListener("input", changed);
  return root;
}

function residualDescription(row) {
  return el("div", null, "", el("strong", [row.drug_name, row.quantity == null ? "未計数" : "実測 " + row.quantity + row.unit].join("・")),
    row.counted_at || row.stock_ref ? el("p", [row.counted_at?.replace("T", " "), row.stock_ref].filter(Boolean).join(" ・ ")) : null,
    residualBalance(row),
    row.item_key && row.version ? el("p", [row.visit_id && "訪問 " + row.visit_id, "明細 " + row.item_key,
      "第" + row.version + "版"].filter(Boolean).join(" ・ "), "hc-quiet") : null,
    el("p", [row.visit_date, RESIDUAL_REASONS[row.reason], row.storage, row.appearance, RESIDUAL_ACTIONS[row.action],
      row.reuse && residualAvailable(row) > 0 && "活用する", row.note, row.taken_at,
      RESIDUAL_DESTINATIONS[row.disposition], row.disposition_to].filter(Boolean).join("・")));
}

function residualChange(row) {
  const node = residualDescription(row);
  const fields = [row.updated_at != null && "記録日時 " + fmt(row.updated_at),
    row.use_id && "使用記録 " + row.use_id, row.removed && row.removal_reason && "取消理由 " + row.removal_reason];
  if (fields.some(Boolean)) node.append(el("p", fields.filter(Boolean).join(" ・ ")));
  return node;
}

function residualLaterCounts(row) {
  return (row.later_counts || []).map(next => [
    "明細 " + next.item_key, next.visit_id && "訪問 " + next.visit_id,
    next.counted_at?.replace("T", " ") || (next.visit_date || "") + "（実測時刻不明）"
  ].filter(Boolean).join(" ・ ")).join(" ／ ");
}

function residualTakeForm(row, context, reload) {
  const patient = row.patient_id, current = rxPaperReadGuard(), actor = hc.actor;
  const review = [...context], changed = el("div", null, "previsit-lines");
  let checked = row;
  const refresh = async () => {
    const hold = "保存していません。元の明細を確認してください。入力は残しています。";
    const here = () => current() && actor === hc.actor && form.isConnected && patient === hc.patient;
    if (!here()) return hold;
    let page;
    try {
      page = await api("hc/pharmacy/residuals", {patient, id: row.item_key});
    } catch {return hold;}
    const latest = page.items?.length === 1 && page.items[0];
    if (!here() || !latest || page.more || latest.patient_id !== patient || latest.item_key !== row.item_key ||
        latest.version !== row.version || latest.removed || latest.taken_at || latest.visit_cancelled ||
        latest.uses?.some(use => !use.cancelled_at) || !latest.count_revision ||
        latest.count_revision === checked.count_revision) return hold;
    checked = latest;
    const later = residualLaterCounts(latest);
    review.splice(0, review.length, ...context.filter(([label]) => label !== "後の実測"));
    if (later) review.push(["後の実測", later]);
    changed.replaceChildren(residualBalance(latest));
    if (later) changed.append(el("p", "後の実測　" + later, "hc-caution"));
    const related = residualRelated(latest, here);
    if (related) changed.append(related);
    return "実測か使用の記録が変わりました。入力は未保存です。日時と数量を確認してからもう一度登録してください。";
  };
  const form = rxPaperForm("完了を記録", "residual.take-back", [
    ["taken_at", "日時（必須）", "datetime-local"], ["taken_by", "担当（必須）", "staff"],
    ["taken_quantity", "数量 " + row.unit + "（必須）", "number"],
    ["disposition", "処分区分（必須）", "select", {"": "選択してください", ...RESIDUAL_DESTINATIONS}],
    ["disposition_to", "処分・返納・保管先（必須）"]
  ], {taken_at: rxReceivedNow(), taken_by: hc.actor}, reload,
  values => ({...residualCountBase(checked), values: {...values, taken_quantity: Number(values.taken_quantity)}}), review,
  {draft: [patient, row.item_key, row.version], clock: "taken_at", guard: current, onReviewChanged: refresh});
  form.querySelector('[name="taken_quantity"]').step = "any";
  form.prepend(changed);
  return form;
}

function residualEntry(row, reload) {
  const patient = row.patient_id, node = residualDescription(row), base = residualBase(row);
  const context = [rxPatient(patient), ["薬剤", row.drug_name]];
  if (!row.visit_cancelled && !row.removed) node.append(pharmacyHomeObservations(patient, () => node.isConnected,
    {visit: row.visit_id, target: {item_key: row.item_key, version: row.version, unit: row.unit}}));
  node.append(...removalHistory(row));
  node.append(rxPaperList("変更履歴", "residual.history", patient, () => true, residualChange, null, {item_key: row.item_key}));
  const uses = row.uses || [];
  const active = uses.some(use => !use.cancelled_at);
  for (const use of uses) node.append(residualUseEntry(row, use, reload));
  if (row.visit_cancelled) {
    node.append(el("p", "取り消した訪問の記録です。", "hc-caution"));
  } else if (row.recounted_on) {
    const later = residualLaterCounts(row);
    const [year, month, day] = row.recounted_on.split("-");
    if (later) {
      context.push(["後の実測", later]);
      node.append(el("p", "後の実測　" + later, "hc-caution"));
      const related = residualRelated(row, () => node.isConnected);
      if (related) node.append(related);
    } else node.append(el("p", year + "年" + Number(month) + "月" + Number(day) + "日に数え直しています。", "hc-caution"));
  } else if (residualAvailable(row) > 0 || residualAvailable(row) === 0 && row.available_quantity > 0 && row.reserved_for?.length) {
    const label = residualAvailable(row) ? "使った残薬を記録" : "予定した残薬の活用を記録";
    node.append(restrictToActor(rxPaperAction(label, () => residualUseForm(row, reload)),
      () => hc.resident && rxProfession()));
  }
  if (active) return node;
  if (!row.taken_at) {
    node.append(rxPaperAction("残薬を直す", () => residualForm(patient, reload, row)));
    if (row.quantity > 0) node.append(rxPaperAction("持ち帰り・返納を記録", () => residualTakeForm(row, context, reload)));
    node.append(rxPaperAction("残薬から提案を作る", () => inquiryDraft(patient, reload, {
      category: "residual", kind: "proposal", target_drug: row.drug_name, residual_item_key: row.item_key,
      visit_id: row.visit_cancelled ? null : row.visit_id, visit_date: row.visit_date})));
  }
  node.append(rxPaperAction("残薬記録を取り消す", () => rxPaperForm("取消を記録", "residual.remove",
    [["reason", "取消理由（必須）"]], {}, reload, values => ({...base, ...values}), context, {draft: [patient, row.item_key, row.version]})));
  return node;
}

async function residualChecks(patient, reload, current) {
  const inRange = careRangeGuard();
  const here = () => current() && inRange() && hc.patient === patient && scopeAllowsPatient(patient);
  if (!here()) return el("p", "画面を更新してください。");
  const choices = await rxPaperChoices(patient, true);
  if (!here()) return el("p", "画面を更新してください。");
  const select = rxPaperField(["visit_id", "確認する訪問", "select", choices], "");
  const input = select.querySelector("select"), area = el("div", null, "actor-restricted", {"aria-live": "polite"});
  const connected = () => input.isConnected && area.isConnected;
  const reads = sectionRuntime({turn: 0}, "turn");
  let pending = null;
  area.refreshActor = area.refreshActorRead = () => {
    if (!pending || !pending.read.current()) return;
    // The first operator takes over the read. A later switch invalidates it even if the operator switches back.
    if (sameReader(pending.actor)) {pending.actor = hc.actor; return true;}
    reads.cancel();
    pending = null;
    input.value = "";
    area.replaceChildren(el("p", "操作者が変わりました。訪問を選び直してください。"));
  };
  input.onchange = async () => {
    if (!connected()) return;
    const visit = Number(input.value);
    // Clearing the selection also supersedes a pending read of the same visit.
    const read = reads.begin(() => connected() && here() && visit === Number(input.value));
    area.replaceChildren();
    pending = null;
    if (!visit || !read.current()) return;
    pending = {read, actor: hc.actor};
    const currentRead = () => pending?.read === read && area.refreshActor();
    try {
      const {check} = await api("hc/pharmacy/residuals", {patient, visit}, {signal: read.signal});
      if (!currentRead()) return;
      if (check?.patient_id !== patient || check.visit_id !== visit ||
          !Number.isSafeInteger(check.version) || check.version < 0) throw new Error();
      area.append(el("p", RESIDUAL_STATES[check.state]));
      if (check.conflict) area.append(el("p", "残薬の確認結果が一致しません。薬歴と数量を確認してください。", "hc-caution"));
      if (check.state !== "present" || check.conflict) area.append(rxPaperForm("確認結果を保存", "residual.check",
        [["state", "確認結果", "select", {unchecked: "未確認", none: "残薬なし"}]], {state: check.declared}, reload,
        values => ({expected_version: check.version, values: {...values, patient_id: patient, visit_id: visit}}),
        [rxPatient(patient), ["訪問", choices[visit]]]));
    } catch {
      if (currentRead()) area.replaceChildren(el("p", "確認結果を読み込めませんでした。"));
    } finally {
      if (pending?.read === read) pending = null;
    }
  };
  return el("div", null, "", select, area);
}

function pharmacyResiduals(patient, current) {
  return rxPaperList("残薬", "residuals", patient, current, residualEntry, reload => el("div", null, "",
    rxPaperAction("訪問ごとの確認", () => residualChecks(patient, reload, current)),
    rxPaperAction("薬ごとの残薬を記録", () => residualForm(patient, reload))));
}

function residualPeriod(plan, row) {
  if (row && !row.drug_code) return "規格未確認（薬剤名のみ一致）";
  if (!plan.suggested_days) return "日数案を計算できません";
  const days = plan.suggested_days + "日分";
  if (!plan.started_on || !plan.suggested_end) return days;
  const date = value => el("time", value, "rx-period-date", {datetime: value});
  return el("span", days, "", "（", date(plan.started_on), "〜", date(plan.suggested_end), "）");
}

function residualEvidenceText(data, item) {
  const parts = ["記録した数量 " + item.quantity + item.unit];
  const active = item.uses.filter(use => use.cancelled_at == null);
  for (const use of active) {
    parts.push((use.scope === "other_source" ? "別の処方元で活用 " : "活用済み ") + use.used_quantity + item.unit);
  }
  parts.push("残り " + item.remaining + item.unit);
  if (item.reserved_quantity > 0) parts.push("他の処方で予定 " + item.reserved_quantity + item.unit);
  if (Object.hasOwn(item, "available_after_reservations")) {
    const available = item.available_after_reservations;
    parts.push(available == null ? "今回使える量は未確認" : "今回使える量 " + available + item.unit);
  }
  const places = data.places.filter(p => p.current && !p.stale && p.targets.some(t => t.item_key === item.item_key));
  const lines = ["この薬の残薬　" + parts.join("、"), ...places.map(residualPlaceText)];
  if (item.reasons.includes("name_only")) lines.push(item.reasons.includes("check_unit") ?
    "薬剤名のみ一致。規格と処方の単位を確認してください。" : "薬剤名のみ一致。規格を確認してください。");
  if (item.reasons.includes("old_version")) lines.push("活用先の処方が変わっています。");
  const {forecast, adjustments} = data.supply;
  const observed = forecast?.observed;
  if (observed) {
    const scope = observed.covers === "all" ? "手元全部" : "前回分のみ";
    const day = observed.includes_visit_day ? "当日を含む" : "当日を除く";
    lines.push("処方元全体　" + longDay(observed.visit_date) + "に残り" + observed.remaining_days + "日分（" + scope + "、" + day + "）");
    const runout = observed.dates?.runout, calculated = forecast.dates?.runout?.calculated;
    if (!runout) lines.push("残薬から薬が切れる日は算出できません。");
    else if (adjustments.some(a => a.active && a.kind === "runout")) {
      lines.push("残薬からの計算日　" + longDay(runout));
    } else {
      lines.push("薬が切れる見込み　" + longDay(runout) + "（残薬から・確定待ち）",
        "いまの計算日　" + (calculated ? longDay(calculated) : "算出できません"));
    }
  }
  for (const adj of adjustments.filter(a => a.active)) {
    const changed = forecast?.dates?.[adj.kind]?.correction?.observation_state;
    const label = adj.kind === "next" ? "次回処方日の補正 " : "薬が切れる日の補正 ";
    lines.push("処方元全体　" + label + longDay(adj.adjusted_on) +
      (changed ? "。補正に使った残りの日数を再確認してください。" : "") +
      (adj.period_conflict ? "。入力済みの服用期間と合いません。" : ""));
  }
  return lines;
}

function residualPlaceText(p) {
  const checked = "確認 " + (p.observed_at?.replace("T", " ") || "日時不明");
  const scope = p.source === "direct" && !p.witnessed ? "現物の範囲未確認" : "";
  return [homeObservationText(p), checked, scope].filter(Boolean).join(" ・ ");
}

// WebKit can leave focus on a containing pane after a click. A later scroll
// in either the grid or the outer page takes precedence over a pending read.
function watchResidualPosition(action, form, grid) {
  const origin = document.activeElement, port = grid.table.parentElement, page = scroller();
  const startedHere = origin?.contains(action), inner = port.scrollTop, outer = page.scrollTop;
  const follow = watchActionFocus(origin, {reading: true});
  return () => follow() && startedHere && !form.rxComposing && port.scrollTop === inner && page.scrollTop === outer;
}

// loadedPosition is the ordinal in the saved edition. Database positions can have gaps.
// Only retain identifiers, versions and quantities for this row while the editor is covered.
function residualLineEvidence(data, line) {
  const {basis, lines, uses} = data.reconciliation;
  const matches = r => r.line_key === line.line_key && r.position === line.position;
  const check = lines.find(matches);
  const counts = data.counts.filter(c => c.candidate_lines.includes(line.ordinal));
  const inquiries = basis.inquiries?.items?.filter(i => i.inquiry_id === check.prior_inquiry_id ||
    i.inquiry_id === check.course_decision?.inquiry_id).map(i => [i.inquiry_id, i.version, i.status, i.reflected_version]);
  return {
    "実測": JSON.stringify(counts.map(c => [c.item_key, c.quantity, c.counted_at, c.recounted_on, c.removed, c.visit_status])),
    "使用記録": JSON.stringify([uses.filter(u => u.line_key === line.line_key).map(u => [u.use_id, u.version, u.state]),
      counts.map(c => [c.used_quantity, c.related_used_quantity, c.taken_quantity])]),
    "使用予定": JSON.stringify([check.allocation?.revision, ...counts.map(c => [c.other_plans?.reserved_elsewhere || 0, c.other_plans?.reason])]),
    "交付資料": JSON.stringify([check.non_delivery_records, ...basis.dispensing_records.filter(matches)
      .map(r => [r.read_source_id, r.version, r.source_position, r.recheck_required, r.unmatched_reason])]),
    "照会": JSON.stringify([inquiries, check.prior_inquiry_id, check.course_decision?.inquiry_version, check.effective_days,
      basis.effective_after_inquiry.lines.find(matches)?.conflict])
  };
}

function residualCorrection(row) {
  const form = row.closest("form"), grid = form?.grid, rx = grid?.savedComparison?.record() || grid?.record;
  const ordinal = row.loadedPosition, saved = rx?.lines?.[ordinal - 1];
  if (!saved || !Number.isSafeInteger(ordinal) || grid.viewSource?.() !== rx ||
      ![rx.patient_id, rx.prescription_id, rx.version].every(n => Number.isSafeInteger(n) && n > 0)) return;
  const {patient_id: patient, prescription_id: prescription, version} = rx;
  // Older ledgers have no structured dosage. Their original unit belongs to
  // the saved evidence, not the blank dosage control in the correction form.
  const legacy = saved.dosage === null;
  const originalUnit = legacy ? saved.quantity_unit || saved.total_unit || null : saved.dosage?.unit;
  const rpNumber = () => saved.rp_no ?? (legacy && rx.rp_numbers?.length === rx.lines.length
    ? rx.rp_numbers[ordinal - 1] : null);
  const product = ["drug_name", "drug_code", "code_system"];
  const same = line => product.every(k => (line[k] || "") === (saved[k] || ""));
  const matches = () => grid.table.contains(row) && !row.amountRow.hidden && hc.patient === patient && scopeAllowsPatient(patient) &&
    grid.viewSource() === rx && !rx.voided_at && rx.patient_id === patient && rx.prescription_id === prescription &&
    rx.version === version && row.loadedPosition === ordinal && rx.lines[ordinal - 1] === saved &&
    grid.rows().filter(r => r.loadedPosition === ordinal).length === 1 && !row.editingProduct && !row.amountCheck &&
    same(row.line) && product.every(k => row.inputs[k].value.trim() === (saved[k] || "")) &&
    row.inputs.unit.value.trim() === (legacy ? "" : originalUnit);
  const eligible = () => rxProfession() && matches();
  const reads = sectionRuntime({turn: 0}, "turn");
  const button = el("button", "残薬調整を確認", "text-button", {type: "button"});
  const labelButton = () => button.setAttribute("aria-label", row.drugLabel + " " + saved.drug_name + "の" + button.textContent);
  const result = el("div", null, "", {id: row.amountRow.id + "-residual", role: "status", "aria-atomic": "true"});
  const trial = el("div");
  const validDays = /^(0|[1-9]\d{0,2})$/;
  // This hypothetical delivery is local to the comparison, never a field in
  // the prescription draft. Empty, zero and an invalid value are distinct.
  function planInput() {
    const note = el("p", "「内訳」を閉じると入力は消えます。", "hc-note", {id: result.id + "-expiry", hidden: true});
    const input = el("input", null, "", {type: "text", inputMode: "numeric", autocomplete: "off", "aria-describedby": result.id});
    const error = el("span", "", "field-problem", {role: "status"});
    input.addEventListener("input", event => {
      event.stopPropagation?.();
      const value = input.value.trim();
      const invalid = !event.isComposing && value !== "" && !validDays.test(value);
      input.setAttribute("aria-invalid", String(invalid));
      error.textContent = invalid ? "交付日数は0〜999の整数で入力してください。" : "";
      if (plan?.input !== input) return;
      grid.residualEdited();
      plan.edited = true;
      note.hidden = !value;
      input.setAttribute("aria-describedby", value ? result.id + " " + note.id : result.id);
      plan.update?.(invalid || event.isComposing ? undefined : value === "" ? null : Number(value));
    });
    input.addEventListener("change", event => event.stopPropagation());
    input.addEventListener("keydown", event => {
      if (event.key !== "Enter" || event.isComposing || event.keyCode === 229) return;
      event.preventDefault();
      event.stopPropagation();
      trial.querySelector(".rx-schedule-impact")?.scrollIntoView?.({block: "nearest"});
    });
    const label = el("label", "交付日数（日分・任意・試算のみ）", "rx-field", {hidden: true}, input, error);
    const fields = el("div", null, "rx-detail-group", label, note);
    trial.append(fields);
    return {input, label, fields};
  }

  // Evidence follows the last save. The split plan is bound to the edition opened in this grid.
  const split = !legacy && grid.record === rx ? residualSplit(row, grid, rx, eligible) : null;
  const report = el("div", null, "rx-trial-report", button, result);
  const area = el("div", null, "actor-restricted", report, trial, split);
  // The last column is the right side on desktop and the only column on a narrow screen.
  area.dataset.noDraft = "true";
  area.style.gridColumn = "-2 / -1";
  row.moreBox.append(area);
  const compare = !legacy && grid.savedComparison?.record() === rx && grid.savedComparison.bind(row, matches, button);
  const trials = grid.residualTrials ??= new Set();
  const edition = grid.residualTrialEdition ??= sectionRuntime({turn: 0}, "turn");
  let guard, impact, plan, latestRead, inspected;
  const retire = () => {
    trials.delete(checkTrial);
    reads.cancel();
    impact?.reset();
    impact = null;
    result.replaceChildren();
    guard = null;
    if (plan) plan.update = null;
  };
  const clear = () => {
    retire();
    const edited = plan?.input.value;
    if (plan) plan.input.value = "";
    inspected = plan = null;
    trial.replaceChildren();
    if (edited) grid.residualEdited();
    button.textContent = "残薬調整を確認";
    labelButton();
  };
  const manual = () => plan?.basis && plan.input.value.trim() && plan.owns();
  row.residualReview = () => {
    const items = split?.reviewEntries?.() || [];
    if (manual()) {
      const input = plan.input;
      items.push({type: "交付試算", label: "交付試算", detail: row.drugLabel + " " + saved.drug_name,
        residual: true, target: () => plan?.input === input && manual() ? input : null});
    }
    return items;
  };
  const patientEdition = () => JSON.stringify(form.reviewPatient());
  // Keep the submitted row that passed the server's line_digest check. A stock
  // read only describes the saved prescription, not the dose in the editor.
  const trialLine = (lines, positions = []) => {
    const line = (lines || grid.collect(undefined, positions).lines)[ordinal - 1];
    if (positions[ordinal - 1] !== ordinal) return null;
    return JSON.stringify({...line, ended_on: grid.rpOf(row).enteredEnd()});
  };
  const sameLine = (lines, positions) => !plan?.basis ||
    (plan.basis.line != null && plan.basis.line === trialLine(lines, positions));
  const changedLine = "薬の順番・用量・用法などが訂正元と異なります。";
  // Until the same use is verified, edits only update the notice. Clearing
  // the trial lets the next explicit read start from the current record.
  const unverified = (reason, cleared = reason) => {
    const message = el("p", null, "hc-caution rx-trial-hold");
    result.replaceChildren(message);
    plan.update = () => {
      const text = plan.input.value.trim() ? reason + "手入力の試算は未確認です。" : cleared;
      if (message.textContent !== text) message.textContent = text;
    };
    plan.update();
  };
  const invalidateTrial = () => {
    if (!manual()) return clear();
    retire();
    unverified(changedLine);
  };
  const checkTrial = (lines, positions) => {
    if (!grid.table.contains(row)) return clear();
    if (!sameLine(lines, positions)) invalidateTrial();
  };
  const trackTrial = basis => {
    plan.basis = basis;
    trials.add(checkTrial);
  };
  row.pauseEvidence = () => {
    split?.pause();
    if (!manual()) {
      if (plan?.edited || !inspected?.owns()) return clear();
      retire();
      plan = null;
      trial.replaceChildren();
      inspected.paused = true;
      result.append(el("p", "中断前の残薬調整は未確認です。", "hc-quiet"));
      return;
    }
    retire();
    plan.paused = true;
    unverified("");
  };
  row.discardEvidence = () => {
    const focused = plan && document.activeElement === plan.input;
    const affected = plan || guard || inspected;
    clear();
    if (focused && rxShown(button)) button.focus();
    return affected ? result : null;
  };
  grid.resumeResidualTrials ??= (discard = false) => {
    if (discard) {
      // Removed rows can still receive a reply or return through Undo.
      edition.cancel();
      const reports = grid.rows().map(drug => drug.discardEvidence?.()).filter(Boolean);
      return reports.find(node => rxShown(node)) || reports[0];
    }
    // Share one read per return across the open rows of this prescription.
    let pending;
    const read = params => pending ??= api("hc/pharmacy/residuals", params, {signal: globalThis.AbortSignal?.timeout?.(15000)});
    for (const drug of grid.rows()) drug.resumeEvidence?.(read);
  };
  row.resumeEvidence = read => {
    if (inspected?.paused) {
      if (!inspected.owns() || inspected.patient !== patientEdition() || !rxShown(button)) return clear();
      return load(read);
    }
    if (!plan?.paused) return;
    if (!manual() || plan.patient !== patientEdition()) return clear();
    return load(read);
  };
  area.refreshStaff = area.refreshActorRead = () => {
    area.hidden = !eligible();
    if (plan && !plan.owns() || inspected && !inspected.owns()) clear();
    else if (guard && !guard()) {
      if (sameLine()) clear();
      else invalidateTrial();
    }
    labelButton();
  };
  area.refreshActor = () => {
    area.refreshActorRead();
    if (compare) compare.refresh();
    split?.refresh();
  };
  // A denial applies to every open trial for this edition, including other rows.
  function discardTrials() {
    const fallback = grid.resumeResidualTrials(true);
    const target = !fallback || grid.table.contains(row) && rxShown(button) ? result : fallback;
    target.replaceChildren(el("p", "残薬調整を照合できません。処方の版と権限を確かめ、処方を開き直してください。", "hc-caution"));
  }
  function rejectedSource(error) {
    if (!pharmacyReferenceDenied(error) && error?.status !== 404 &&
        !["prescription_voided", "version_conflict", "not_found"].includes(error?.code)) return false;
    discardTrials();
    return true;
  }
  button.onclick = () => load();
  async function load(shared) {
    if (!form.entryResume.ready()) return;
    const previous = manual() ? plan.basis : null;
    const prior = shared && inspected;
    if (previous) {
      retire();
      plan.paused = false;
    } else if (prior) retire();
    else clear();
    const scope = rxWriteScope(form, patient, rx);
    // A read may show just the saved use, without ever creating a trial input.
    const currentEdition = edition.follow();
    // A different entry stage hides the table, but the form still owns this input.
    guard = () => currentEdition() && scope.visible() && scope.writable() && eligible() &&
      rxShown(button, plan?.basis && form.dataset.stage !== "lines" ? grid.table : null);
    if (!guard()) return clear();
    const read = reads.begin();
    // Editing a line retires its projection. Only a newer read supersedes a
    // denial of access to the same prescription and edition.
    latestRead = read;
    const sameEdition = () => currentEdition() && latestRead === read && scope.current() && grid.viewSource() === rx && rx.version === version;
    const current = () => read.current() && guard();
    const onError = error => sameEdition() && rejectedSource(error);
    const loading = "残薬調整を確認しています…";
    if (previous) unverified(loading);
    else result.replaceChildren(el("p", loading));
    const stayed = !shared && document.activeElement === button ? watchResidualPosition(button, form, grid) : null;
    try {
      const params = {patient, prescription, part: "evidence"};
      const data = await (shared ? shared(params) : api("hc/pharmacy/residuals", params, {signal: read.signal}));
      // A shared reply can invalidate the prescription even after the last
      // open line was folded. Only updating this line needs its live read.
      if (!sameEdition()) return;
      const savedRx = data?.reconciliation?.basis?.original_prescription;
      if (data?.patient_id != null && data.patient_id !== patient || data?.prescription_id != null && data.prescription_id !== prescription ||
          data?.version != null && data.version !== version || savedRx?.voided === true ||
          savedRx?.version != null && savedRx.version !== version) return discardTrials();
      if (!current()) return;
      if (previous && !sameLine()) return unverified(changedLine);
      const rec = data.reconciliation, basis = rec.basis, original = basis.original_prescription;
      const source = original.lines.filter(l => l.ordinal === ordinal);
      const [line] = source;
      if (![data, basis].every(d => d.patient_id === patient && d.prescription_id === prescription) ||
          data.version !== version || original.version !== version || original.prescription_id !== prescription ||
          original.voided !== false || source.length !== 1 || !same(line) ||
          !Number.isSafeInteger(line.rp_no) || line.rp_no < 1 || line.rp_no !== rpNumber() ||
          !Number.isSafeInteger(line.position) || line.position < 1 || line.line_key !== `rx:${prescription}:pos:${line.position}` ||
          saved.position != null && saved.position !== line.position || original.lines.some(l => l !== line && l.position === line.position) ||
          line.unit !== originalUnit || line.days !== saved.days) throw new Error();
      const facts = residualCorrectionFacts(data, line, previous, {current, reload: button.onclick, onDenied: onError});
      const evidence = residualLineEvidence(data, line);
      const changes = prior && Object.keys(evidence).filter(key => evidence[key] !== prior.evidence[key]);
      const changed = changes?.length ? "中断中に変更　" + changes.join("・") : "";
      const inspectedScope = grid.evidenceScope();
      inspected = {evidence, patient: patientEdition(), owns: () => currentEdition() && scope.current() &&
        scope.writable() && inspectedScope() && eligible()};
      // Only compare the matched medicine, never the other members of its Rp.
      // Used quantities and actual deliveries are not inputs to the schedule.
      const rp = grid.rpOf(row);
      const originalSchedule = () => {
        const values = rp.values();
        return grid.record === rx && !grid.rpSplit && grid.rpOf(row) === rp &&
          ["days", "usage", "started_on", "per_day", "interval_days"].every(key => values[key] === saved[key]) &&
          (values.ended_on === saved.ended_on || !saved.ended_on && !rp.enteredEnd()) &&
          values.timings.length === saved.timings.length && values.timings.every(time => saved.timings.includes(time));
      };
      const change = (!shared || previous) && !legacy && facts.change && originalSchedule() ? facts.change : null;
      const usage = change?.usage;
      if (previous && (!usage || change.values.use_id !== previous.use_id || change.values.on_hand_days !== previous.on_hand_days ||
          change.stock.item_key !== previous.item_key || change.stock.used_quantity !== previous.used_quantity ||
          change.stock.line_key !== previous.line_key || change.values.current_item_version < previous.current_item_version)) {
        return unverified((changed ? changed + "。" : "") + "同じ使用記録を確認できません。交付日数を消して再読み込み。",
          "今の使用記録を再読み込みしてください。");
      }
      const notice = changed ? [el("p", changed, "hc-caution")] : [];
      result.replaceChildren(...notice, ...(usage ? facts.items.filter(item => !usage.includes(item)) : facts.items));
      // Only the verified original connects the editor's ordinal to a saved prescription row.
      const continuation = pharmacyContinuation({patient, prescription, version, position: line.position},
        () => current() && form.entryResume.ready(), {drug: line.drug_name});
      if (continuation) result.append(continuation);
      if (split && facts.canEstimate && grid.canSplit()) {
        const offer = residualCourseControl(rx, ordinal, () => current() && originalSchedule() && grid.canSplit(),
          null, null, data);
        result.append(offer.box);
      }
      if (change) {
        const {field, values} = change;
        const visible = guard;
        guard = () => visible() && originalSchedule() && sameLine();
        const preview = (input, proposal, verified) => {
          if (!current()) return;
          const requested = input.value;
          const onState = (state, prior) => {
            if (state !== "retired" || prior !== "waiting" && prior !== "loading") return;
            // Replacing this input starts its own check. Switching rows leaves it unfinished.
            if (plan?.basis && input === plan.input && input.value === requested && current())
              verified(false, "残薬調整を再読み込みしてください。");
          };
          impact = grid.scheduleImpact.proposal(input, field, current, {verified, onError, onState});
          trial.append(impact.box);
          impact.show([{rp, rows: [row]}], proposal);
        };
        if (field === "effective_days") preview(button, values);
        else {
          // Recheck the active use before showing its amount or offering a trial.
          if (!plan) {
            const allowed = grid.evidenceScope();
            plan = {...planInput(), patient: patientEdition(),
              owns: () => currentEdition() && scope.current() && scope.writable() && allowed() && eligible() &&
                !grid.rpSplit && grid.rpOf(row) === rp};
          }
          const {input, label, fields} = plan;
          const basis = {...values, ...change.stock, line: previous?.line};
          const caption = el("p", "処方" + line.days + "日分");
          const update = value => {
            if (!current()) return area.refreshActorRead();
            caption.remove();
            impact?.reset();
            if (value === undefined) return;
            preview(input, value === null ? values : {...values, dispensing_plan_days: value}, verified);
          };
          const verified = (ok, reason) => {
            if (!ok) trials.delete(checkTrial);
            if (ok) {
              basis.line ??= trialLine();
              trackTrial(basis);
              plan.update = update;
              if (label.hidden) result.append(...usage);
              else if (plan.rejected) result.replaceChildren(...usage);
              plan.rejected = false;
              label.hidden = false;
            } else if (manual()) {
              // The user may have typed after this evidence read started.
              plan.rejected = true;
              unverified(reason);
            } else {
              const focused = document.activeElement === input;
              plan = null;
              fields.remove();
              for (const item of usage) item.remove();
              result.prepend(el("p", reason, "hc-caution"));
              if (focused) {
                button.focus();
                button.scrollIntoView?.({block: "nearest", inline: "nearest"});
              }
            }
          };
          if (previous) {
            // Do not submit the draft for a calculation on return (another drug may still be in IME).
            const value = input.value.trim();
            if (plan.rejected) {
              // Another row can retire the shared projection before it answers.
              unverified("残薬調整を再読み込みしてください。");
              if (!shared && !form.rxComposing && validDays.test(value))
                preview(input, {...values, dispensing_plan_days: Number(value)}, verified);
              return;
            }
            trackTrial(basis);
            plan.update = update;
            if (validDays.test(value)) caption.textContent += "・手入力の交付試算 " + value + "日分";
            result.replaceChildren(...notice, caption, ...usage);
          } else preview(input, values, verified);
        }
      }
    } catch (error) {
      if (!onError(error) && current()) {
        if (previous) unverified("残薬調整を取得・照合できません。再読み込みしてください。");
        else result.replaceChildren(el("p", "残薬調整を照合できません。処方の版を確認し、もう一度読み込んでください。", "hc-caution"));
      }
    } finally {
      const reveal = stayed?.();
      if (read.current()) {
        if (!guard()) clear();
        else {
          button.textContent = "残薬調整を再読み込み";
          if (reveal && document.activeElement === button) {
            // The focused control may already be at the bottom of a long prescription.
            const target = result.querySelector(".hc-caution") || button;
            target.scrollIntoView?.({block: "nearest", inline: "nearest"});
          }
        }
        area.refreshActor();
      }
    }
  }
  return {current: () => grid.viewSource() === rx && rx.version === version, refresh: area.refreshActor, dispose: () => {
    clear();
    split?.refresh();
    if (compare) compare.dispose();
    area.remove();
  }};
}

// The server, not the editor, owns the evidence. Keep only its short-lived
// handle and the correspondence between saved positions and live drug rows.
function residualSplitEvidence(form, rx) {
  const grid = form.grid;
  const subject = {patient_id: rx.patient_id, id: rx.prescription_id, expected_version: rx.version};
  const post = async (action, params = {}) => {
    try {
      const reply = await csrfPost("api/hc/pharmacy/prescription.recheck", {...subject, actor: hc.actor, action, ...params},
        hc.csrf, {signal: globalThis.AbortSignal?.timeout?.(15000)});
      if (reply.ok && !reply.unknown) return reply.data;
    } catch { /* An unavailable read is never evidence that the answer is unchanged. */ }
  };
  const prepare = async () => {
    const data = await post("prepare");
    const keys = data?.positions;
    if (data?.status !== "prepared" || typeof data.revision !== "string" || !/^[a-f0-9]{64}$/i.test(data.revision) ||
        !Array.isArray(keys) || keys.length !== rx.lines.length || new Set(keys).size !== keys.length ||
        !keys.every((key, i) => Number.isSafeInteger(key) && key > 0 &&
          (rx.lines[i].position == null || rx.lines[i].position === key))) return;
    return data;
  };
  const received = form.querySelector('[name="received_at"]');
  let adopted = null, generation = 0, checkScope = null;
  const notice = el("div", null, "rx-undo-bar rx-evidence-status", {role: "status", hidden: true});
  form.querySelector(".rx-entry-return").after(notice);
  // A deletion or move can renumber an unchanged target. Use the current
  // numbers only while the checked drug still owns the original days field.
  const jumps = [];
  const refreshJumps = () => {
    const shown = new Set();
    for (const {input, jump, matches, row, saved, heading} of jumps) {
      const matched = matches();
      // An unresolved drug must not mask another drug sharing the same field.
      heading.hidden = matched && shown.has(input);
      if (matched) shown.add(input);
      // Another tab or table page can be revealed, a hidden PRN field cannot.
      const disabled = !matched || heading.hidden || !rxShown(input, grid.table);
      const label = matched ? row.drugLabel + " " + saved.drug_name + (disabled ? "（日数欄なし）" : "の日数へ") :
        "訂正元の" + saved.drug_name + "（反映先を確認）";
      if (jump.disabled !== disabled) jump.disabled = disabled;
      if (jump.textContent !== label) jump.textContent = label;
    }
    form.entryResume.refreshEvidence();
  };
  const pause = () => {
    generation++;
    checkScope = null;
    notice.hidden = true;
    notice.replaceChildren();
    jumps.length = 0;
    form.entryResume.refreshEvidence();
  };
  const discard = basis => {
    if (basis?.owner.current() && basis.owner.writable() && rxProfession()) {
      void post("discard", {recheck_id: basis.id});
    }
  };
  const clear = () => {
    pause();
    discard(adopted);
    adopted = null;
    if (grid.viewSource() !== rx && grid.splitEvidence?.clear === clear) {
      notice.remove();
      delete grid.splitEvidence;
    }
  };
  const capture = async (prepared, split, answer, live, apply, periods = new Map()) => {
    const owner = rxWriteScope(form, rx.patient_id, rx), allowed = grid.evidenceScope();
    const rows = new Map(grid.rows().map(row => [prepared.positions[row.loadedPosition - 1], {
      row, key: row.dataset.key, ordinal: row.loadedPosition,
    }]));
    const targets = split.days_by_line.map(({position}) => ({position: prepared.positions[position - 1], sources: ["inquiries"]}));
    if (rows.size !== prepared.positions.length || !prepared.positions.every(key => rows.has(key))) return false;
    const data = await post("capture", {expected_revision: prepared.revision, targets});
    if (data?.status !== "captured" || typeof data.recheck_id !== "string" || !/^[A-Za-z0-9_-]{32}$/.test(data.recheck_id)) return false;
    const basis = {id: data.recheck_id, owner, allowed, split, rows, targets, answer, periods};
    if (!live() || !allowed() || !owner.visible() || !owner.writable() || !grid.canSplit()) {
      discard(basis);
      return false;
    }
    clear();
    adopted = basis;
    apply();
    // Bind the split's days fields before a later edit can move or detach a row.
    for (const target of rows.values()) target.input = grid.rpOf(target.row)?.inputs.days;
    return true;
  };
  const ownsSplit = basis => grid.rpSplit === basis.split && grid.viewSource() === rx &&
    basis.owner.visible() && basis.owner.writable() && rxProfession();
  const available = basis => basis && adopted === basis && basis.allowed() && ownsSplit(basis);
  const report = (scope, basis, data) => {
    const rows = data?.targets;
    const axes = ["packaging", "dates", "current_quantity", "old_packet_impact"];
    const checked = basis && data?.comparable === true && typeof data.revision_changed === "boolean" && rows && !Array.isArray(rows) &&
      basis.targets.every(t => rows[t.position]?.target_id === t.position) &&
      Object.entries(rows).every(([key, item]) => basis.rows.has(item?.target_id) && key === String(item.target_id) &&
        ["changed", "unchanged"].includes(item.status) &&
        axes.every(axis => ["changed", "unchanged"].includes(item.axes?.[axis]?.status)) &&
        (item.status === "changed") === axes.some(axis => item.axes[axis].status === "changed"));
    const changed = checked && Object.values(rows).filter(item => item.status === "changed");
    if (checked && data.status === "unchanged" && !changed.length) return true;
    const context = scope.saving ? "保存前の照合" : "中断後の照合";
    const known = data?.status === "changed" && changed?.length;
    checkScope = scope;
    notice.hidden = false;
    notice.append(el("strong", context + (known ? "　回答・反映先に変更" :
      "　回答を比較できません。訂正元を確認してください。"), "hc-caution"));
    if (known) {
      notice.append(el("span", basis.answer, "rx-batch-caption"));
      for (const item of changed) {
        const {row, key, ordinal, input} = basis.rows.get(item.target_id);
        const saved = rx.lines[ordinal - 1];
        if (!input || !saved?.drug_name) continue;
        const matches = () => grid.table.contains(row) && row.dataset.key === key &&
          row.loadedPosition === ordinal && grid.rpOf(row)?.inputs.days === input &&
          !row.editingProduct && ["drug_name", "drug_code", "code_system"].every(k => row.inputs[k].value.trim() === (saved[k] || ""));
        const current = () => checkScope === scope && !heading.hidden && notice.contains(jump) && available(basis) &&
          matches() && rxShown(input, grid.table);
        const jump = el("button", null, "text-button rx-review-jump",
          {type: "button", onclick: () => {
            if (current() && form.entryResume.ready()) form.entryResume.toEvidence(input, jump, saved.drug_name, current);
          }});
        const change = basis.split.days_by_line.find(entry => entry.position === ordinal);
        const detail = change ? "分離時 " + saved.days + "日 → " + change.days + "日" : "同じ剤・組の薬";
        const heading = el("div", null, "rx-read-heading", jump, el("span", detail, "rx-batch-caption"));
        jumps.push({input, jump, matches, row, saved, heading});
        notice.append(heading);
      }
      refreshJumps();
    }
    return false;
  };
  // Only the scope of a pending check or its warning can survive the loss of
  // the handle. Never keep the old answer, row bindings or jump links.
  const currentCheck = scope => scope.split && ownsSplit(scope) && form.reviewPatient();
  const unavailable = scope => currentCheck(scope) ? report(scope, null, null) : false;
  const compare = async saving => {
    pause();
    const basis = adopted, turn = generation;
    const scope = {split: grid.rpSplit, owner: basis?.owner || rxWriteScope(form, rx.patient_id, rx),
      receivedAt: received.value, saving};
    if (!basis) return unavailable(scope);
    if (!available(basis)) return false;
    checkScope = scope;
    const data = await post("compare", {recheck_id: basis.id});
    if (turn !== generation) return false;
    checkScope = null;
    return available(basis) && report(scope, basis, data);
  };
  const review = () => {
    if (!available(adopted)) return [];
    return adopted.split.days_by_line.filter(entry => adopted.periods.has(entry.position)).map(entry => [
      "訂正元の" + entry.position + "行目 " + rx.lines[entry.position - 1].drug_name,
      residualActions[entry.course_action] + "　" + residualPeriodText(adopted.periods.get(entry.position)),
    ]);
  };
  return {prepare, capture, compare, clear, pause, review, refresh: () => {
    if (!adopted) {
      if (checkScope && !currentCheck(checkScope)) clear();
      return;
    }
    if (grid.rpSplit === adopted.split && adopted.owner.current() && adopted.allowed()) return refreshJumps();
    const scope = checkScope;
    clear();
    if (scope && received.value !== scope.receivedAt) unavailable(scope);
  }};
}

// Read the answer as evidence only. Neither the answer text nor a dispensing proposal supplies a day count.
// Periods and quantities come from the same preview. Never turn a displayed
// estimate into an input, or infer supply dates from the text of an answer.
const residualActions = {residual_first: "残薬を先に使う", shorten: "服用期間を短縮"};
function residualPeriods({course, supply}) {
  const span = p => p.started_on + "〜" + p.ended_on + "（" + p.days + "日分）";
  return ["服用全体　" + span(course), "今回分　" + span(supply)];
}

function residualPeriodText(periods) {
  return residualPeriods(periods).join("　");
}

function residualCourseFits(action, periods, days) {
  const {course, supply} = periods || {};
  if (![course, supply].every(p => Number.isSafeInteger(p?.days) && p.days > 0 && p.days <= 999 &&
      rxDoseValidDay(p.started_on) && rxDoseValidDay(p.ended_on) && shiftDay(p.started_on, p.days - 1) === p.ended_on) ||
      supply.days !== days) return false;
  return course.ended_on === supply.ended_on && (action === "shorten" ?
    course.started_on === supply.started_on : action === "residual_first" && course.started_on < supply.started_on);
}

function residualOfferMatches(offer, rx, request, selected) {
  const line = rx.lines[request.position - 1], positive = v => Number.isSafeInteger(v) && v > 0;
  if (!offer || !["patient_id", "prescription_id", "version"].every(k => offer[k] === rx[k]) ||
      offer.position !== request.position || offer.drug_name !== line.drug_name || offer.original_days !== line.days ||
      offer.days !== (request.days ?? null) || offer.inquiry_id !== (request.inquiry_id ?? null) ||
      offer.inquiry_version !== (request.expected_version ?? null) ||
      selected && (offer.item_key !== selected.item_key || offer.item_version !== selected.version) ||
      typeof offer.revision !== "string" || !offer.revision.trim() || !offer.periods || Array.isArray(offer.periods) ||
      typeof offer.periods !== "object" || !["proposed", "review"].includes(offer.status)) return false;
  if (offer.item_key !== null && (!positive(offer.item_key) || !positive(offer.item_version))) return false;
  const proposed = offer.status === "proposed";
  if (proposed && (!offer.item_key || offer.unit !== "錠" || !Number.isFinite(offer.daily_quantity) ||
      offer.daily_quantity <= 0 || !Number.isFinite(offer.remaining_quantity) || offer.remaining_quantity <= 0 ||
      !Number.isSafeInteger(offer.on_hand_days) || offer.on_hand_days < 0 ||
      !Number.isFinite(offer.remainder_quantity) || offer.remainder_quantity < 0 ||
      !Number.isSafeInteger(offer.requested_days) || offer.requested_days < 0 ||
      offer.requested_days > line.days)) return false;
  const days = request.days ?? offer.requested_days;
  return Object.entries(offer.periods).every(([action, periods]) =>
    days < line.days && residualCourseFits(action, periods, days) && periods.course.started_on === line.started_on &&
    (action === "shorten" || proposed && days === offer.requested_days && periods.course.days === line.days &&
      periods.course.ended_on === line.ended_on));
}

function residualCountText(item) {
  return [item.visit_date && "訪問 " + item.visit_date, "記録 " + fmt(item.recorded_at), item.storage].filter(Boolean).join("　");
}

function residualOfferText(offer) {
  const {on_hand_days: days, remainder_quantity: extra, requested_days: ask} = offer;
  if (offer.status !== "proposed") {
    const why = {days_adjusted: "すでに日数を調整したため、同じ手持ちを再度差し引きません。",
      no_item: "使える残薬の記録を確認できません。", multiple_items: "残薬の記録が複数あります。",
      name_only: "薬剤名のみ一致しています。規格を確認してください。",
      duplicate_lines: "同じ薬が複数の行にあります。", unit: "処方と残薬の単位を確認してください。",
      residual_reserved: "ほかの処方で使用予定のため、今回使える手持ちが足りません。",
      residual_insufficient: "回答の日数を補う手持ちが足りません。",
      residual_duplicate: "すでに使用記録があります。活用先を確認してください。",
      no_remaining: "使える残量がありません。"};
    const stock = residualAllocationText({...offer, reason: null}, offer.unit);
    return [why[offer.reason] || "用法、残量、照会の記録を確認してください。", stock,
      "依頼日数は未確認です。"].filter(Boolean).join(" ");
  }
  return (offer.reserved_elsewhere > 0 || offer.used_quantity > 0 ? residualAllocationText(offer, offer.unit) + "　" : "") +
    "手持ち" + offer.remaining_quantity + "錠・1日" + offer.daily_quantity + "錠　" +
    days + "日分＋余り" + extra + "錠　処方" + offer.original_days + "日分　依頼日数の案 " + ask + "日分" +
    (ask === 0 ? "（処方と交付の扱いは要確認）" : "");
}

// One control per edited line. A count is read only for the requested drug,
// and the list of counts only when the server cannot select a unique record.
function residualAllocationText(allocation, unit) {
  if (!allocation || !unit) return "";
  const {reserved_elsewhere: reserved, available_quantity: available, used_quantity: used,
    outstanding_quantity: pending, required_quantity: required, reason} = allocation;
  const amount = n => Number.isFinite(n) && n > 0;
  return [amount(reserved) && "ほかの処方で" + reserved + unit + "を予定",
    amount(used) && "活用済み" + used + unit,
    amount(pending) && !reason && (used ? "残り" : "手持ちから") + pending + unit + "を使用予定",
    reason && amount(required) && "必要量" + required + unit,
    Number.isFinite(available) && available >= 0 && (used && !reserved ? "残り" : "今回使えるのは") + available + unit,
    reason === "residual_reserved" && "手持ちが不足しています",
    reason === "residual_overallocated" && "使用量が必要量を超えています",
    reason === "residual_allocation_unconfirmed" && "使える手持ちを確認できません"].filter(Boolean).join("・");
}

function residualCourseControl(rx, position, current, answer, invalidate, evidence) {
  const line = rx.lines[position - 1], name = position + "行目 " + line.drug_name;
  const label = answer ? "手持ちと期間を確認" : "残薬から依頼日数を試算";
  const open = el("button", label, "text-button", {type: "button", "aria-label": name + "　" + label});
  const report = el("div", null, "", {role: "status"});
  const box = el("div", null, "", open, report);
  let turn = 0, chosen;
  const clear = () => {
    turn++;
    chosen = null;
    invalidate?.();
    report.replaceChildren();
  };
  const fail = message => {
    const focused = report.contains(document.activeElement);
    clear();
    report.append(el("p", message, "hc-caution"));
    if (focused && open.isConnected && rxShown(open)) open.focus();
  };
  const display = (offer, request, live) => {
    const summary = el("p", residualOfferText(offer));
    report.replaceChildren(el("strong", name), summary);
    if (offer.item_key) report.append(el("p", residualCountText(offer), "hc-quiet"));
    if (!answer) {
      report.append(el("p", "試算のみです。処方と残量は変わりません。", "hc-quiet"));
      return;
    }
    if (request.days !== offer.requested_days && offer.status === "proposed")
      report.append(el("p", "回答で入力した" + request.days + "日分と依頼案が異なります。", "hc-caution"));
    const options = el("div", null, "", {role: "radiogroup", "aria-label": name + "　回答後の扱い"});
    let continuation;
    for (const [action, text] of Object.entries(residualActions)) {
      const period = offer.periods[action];
      if (!period) continue;
      const pick = el("input", null, "", {type: "radio", name: answer.group, value: action});
      pick.addEventListener("input", e => e.stopPropagation());
      pick.addEventListener("change", e => {
        e.stopPropagation();
        if (!pick.checked || !report.contains(pick)) return;
        // The browser has already unchecked the previous choice, even if the prescription is being edited.
        if (!live()) return fail("服用期間を選択できません。訂正元と入力を照合し、手持ちと期間をもう一度確認してください。");
        invalidate();
        chosen = {period, entry: {course_action: action, course_revision: offer.revision,
          ...(request.item_key && {item_key: request.item_key})}};
        continuation?.remove();
        continuation = pharmacyContinuation({patient: offer.patient_id, prescription: offer.prescription_id,
          version: offer.version, position: answer.storedPosition, through: period.course.ended_on},
          () => live() && chosen?.period === period && rx.version === offer.version, {drug: offer.drug_name});
        if (continuation) report.append(continuation);
      });
      const [course, supply] = residualPeriods(period);
      options.append(el("label", null, "rx-batch-check", pick,
        el("span", text, "", el("br"), course, el("br"), supply)));
    }
    if (options.querySelector("input")) {
      report.append(options);
      if (!offer.periods.residual_first) report.append(el("p", request.days < offer.requested_days ?
        "回答の日数を補う手持ちが足りないため、残薬を先に使う案は選べません。" :
        "手持ちを確認できるまで、残薬を先に使う案は選べません。", "hc-quiet"));
    } else report.append(el("p", "服用期間は要確認です。元の期間と回答を確認してください。", "hc-caution"));
  };
  const read = async selected => {
    clear();
    const id = turn, days = answer?.days();
    const owns = () => id === turn && open.isConnected && answer?.days() === days;
    const live = () => owns() && current();
    // Editing another medicine can temporarily prevent a split. Retire this comparison even then.
    const received = () => {
      if (!owns()) return false;
      if (current()) return true;
      fail("入力が変わりました。手持ちと期間をもう一度確認してください。");
      return false;
    };
    if (!live()) return;
    if (answer && !days) {
      report.append(el("p", "回答に合わせて変更後の日数を入力してください。", "hc-caution"));
      return;
    }
    const request = {position, ...(selected && {item_key: selected.item_key}),
      ...(answer && {days, inquiry_id: answer.item.inquiry_id, expected_version: answer.item.version})};
    report.append(el("p", "手持ちと処方を照合しています…"));
    try {
      const {residual_course: offer} = await hcPost("pharmacy/prescription.preview",
        {id: rx.prescription_id, expected_version: rx.version, residual_course_preview: request}, {quiet: true});
      if (!received()) return;
      if (!residualOfferMatches(offer, rx, request, selected)) throw new Error();
      // Publish the choices together so a late failure cannot withdraw a period already used for comparison.
      let counts = [];
      if (offer.reason === "multiple_items" && !selected) {
        const data = evidence || await api("hc/pharmacy/residuals", {patient: rx.patient_id, prescription: rx.prescription_id, part: "evidence"});
        if (!received()) return;
        if (data.patient_id !== rx.patient_id || data.prescription_id !== rx.prescription_id ||
            data.version !== rx.version || data.reconciliation?.basis?.original_prescription?.voided !== false) throw new Error();
        counts = data.counts;
      }
      display(offer, request, live);
      for (const item of counts) {
        const available = residualAvailable(item);
        if (!item.candidate_lines.includes(position) || item.visit_status === "cancelled" ||
            !(item.remaining > 0) || !(available > 0)) continue;
        const select = el("button", residualCountText(item) + "　" + available + item.unit + "で試算",
          "text-button", {type: "button", onclick: () => {if (live() && report.contains(select)) return read(item);}});
        report.append(select);
      }
    } catch {
      if (owns()) fail("処方・残薬・回答を照合できません。最新の記録を確認してください。");
    }
  };
  open.onclick = () => read();
  return {box, clear, choice: () => chosen};
}

function residualSplit(row, grid, rx, eligible) {
  const sources = rx.lines.map((line, index) => ({line, position: index + 1}))
    .filter(({line}) => line.rp_no === rx.lines[row.loadedPosition - 1].rp_no);
  if (!rx.lines[row.loadedPosition - 1].rp_no || !sources.every(({line}) => line.line_kind === "regular" && line.days > 1)) return null;
  const load = el("button", "照会の回答から処方日数を訂正", "text-button", {type: "button"});
  const panel = el("div"), status = el("p", "", "hc-quiet", {role: "status"});
  const box = el("div", null, "", load, status, panel);
  box.style.overflowWrap = "anywhere";
  let turn = 0, sameScope, pauseFields, paused = false;
  const editedDays = () => [...panel.querySelectorAll("input")].filter(input => input.reviewDays && input.value.trim());
  const canReview = () => sameScope?.() && eligible() && !box.hidden;
  box.reviewEntries = () => canReview() ? editedDays().map(input => ({
    type: "照会後の日数案", label: "照会後の日数案", detail: input.reviewDays, residual: true,
    target: () => canReview() && panel.contains(input) && input.value.trim() ? input : null,
  })) : [];
  const reset = () => {
    pauseFields = null;
    sameScope = null;
    turn++;
    paused = false;
    const edited = editedDays().length;
    panel.replaceChildren();
    if (edited) grid.residualEdited();
    status.textContent = "";
  };
  const active = () => eligible() && hc.resident && rxShown(load) && !grid.rpSplit;
  box.pause = () => {
    if (!sameScope || paused) return;
    turn++;
    if (!pauseFields) return reset();
    paused = true;
    // Keep the typed days, but retire the answer, every offer and the comparison together.
    pauseFields();
    pauseFields = null;
    status.textContent = "入力した日数は未反映です。回答を再読み込みして確認してください。";
  };
  box.refresh = () => {
    box.hidden = !eligible() || !hc.resident || !!grid.rpSplit;
    if (box.hidden || sameScope && !sameScope()) reset();
  };
  const changed = "訂正元と入力が異なります。ほかの変更を先に確かめ、訂正元から開き直してください。";
  const stale = "回答または処方の版が変わりました。回答を再読み込みし、訂正元と照合してください。";
  load.onclick = async () => {
    reset();
    if (!active()) return;
    const valid = grid.operationScope(), id = turn;
    const form = row.closest("form");
    sameScope = rxWriteScope(form, rx.patient_id, rx).current;
    const current = () => id === turn && sameScope() && valid() && active() && form.entryResume.ready();
    if (!current()) return;
    if (!grid.canSplit()) {status.textContent = changed; return;}
    status.textContent = "回答を読み込んでいます…";
    const answers = new Map();
    const evidence = grid.splitEvidence ??= residualSplitEvidence(form, rx);
    const prepared = await evidence.prepare();
    if (!current()) return;
    if (!prepared) {
      status.textContent = "訂正元を確認できません。処方の版と閲覧権限を確認し、もう一度読み込んでください。";
      return;
    }
    try {
      const choices = await rxPagedChoices(rx.patient_id, "hc/pharmacy/inquiries.of-prescription", (_, item) => {
        if ((sources.length > 1 || item.category === "residual") && item.prescription_id === rx.prescription_id && item.sent_prescription_version === rx.version &&
            ["inquiry", "proposal"].includes(item.kind) && item.status === "sent" && item.sent_at && item.answered_at && item.answer?.trim() &&
            !item.target_voided_at && !item.target_wrong_patient && (item.target_current_version ?? rx.version) === rx.version &&
            [item.inquiry_id, item.version].every(n => Number.isSafeInteger(n) && n > 0)) answers.set(item.inquiry_id, item);
      }, "", false, {prescription: rx.prescription_id});
      while (current() && rxChoicePages.has(choices)) await rxChoicePages.get(choices).load();
      if (!current()) return;
    } catch {
      if (current()) status.textContent = "回答を取得できません。もう一度読み込んでください。";
      return;
    }
    load.textContent = "照会の回答を再読み込み";
    status.textContent = answers.size ? "回答を確認して、訂正に使う回答を選んでください。" : "この処方の版に対応する回答は見つかりません。";
    for (const item of answers.values()) {
      const title = (item.kind === "proposal" ? "処方提案" : "疑義照会") + item.inquiry_id;
      const select = el("button", title + "で日数を入力", "button", {type: "button"});
      const facts = el("div", null, "rx-inquiry-facts",
        el("strong", title + "・第" + item.version + "版"),
        el("p", [item.target_drug, item.content].filter(Boolean).join("　")),
        el("p", "回答　" + item.answered_at.replace("T", " ") + "　" + item.answer),
        el("p", item.answer_source), select);
      panel.append(facts);
      select.onclick = () => {
        if (!current() || !panel.contains(select)) return;
        select.remove();
        panel.replaceChildren(facts);
        status.textContent = "処方を短縮する薬だけ、変更後の日数を入力してください。空欄の薬は変更しません。交付量だけの調整には使いません。" +
          (item.category === "residual" ? " 変更する薬の手持ちと期間を確認し、回答後の扱いを選んでください。" : "");
        pauseFields = residualSplitFields({row, grid, rx, sources, item, title, current, panel, facts, load, changed, stale, prepared});
      };
    }
  };
  return box;
}

function residualSplitFields({row, grid, rx, sources, item, title, current, panel, facts, load, changed, stale, prepared}) {
  const compare = el("button", "変更前後を比較", "button", {type: "button"});
  const result = el("div", null, "", {role: "status"});
  const form = panel.closest("form");
  const watchResult = (action, live) => {
    const stayed = watchResidualPosition(action, form, grid);
    return () => {
      if (stayed() && live())
        result.firstElementChild?.scrollIntoView?.({block: "nearest", inline: "nearest"});
    };
  };
  let revision = 0;
  const invalidate = () => {
    revision++;
    result.replaceChildren();
  };
  const fields = sources.map(({line, position}) => {
    const input = el("input", null, "", {type: "text", inputMode: "numeric", autocomplete: "off"});
    input.reviewDays = position + "行目 " + line.drug_name;
    const days = () => /^[1-9]\d{0,2}$/.test(input.value.trim()) && Number(input.value) < line.days ? Number(input.value) : null;
    const offer = item.category === "residual" && residualCourseControl(rx, position,
      () => current() && grid.canSplit() && !form.rxComposing,
      {item, days, storedPosition: prepared.positions[position - 1], group: row.amountRow.id + "-supply-" + position}, invalidate);
    input.addEventListener("change", event => event.stopPropagation());
    input.addEventListener("input", event => {
      event.stopPropagation?.();
      if (offer) offer.clear();
      else invalidate();
      grid.residualEdited();
    });
    input.addEventListener("keydown", event => {
      if (event.key !== "Enter" || rxEditingKey(event)) return;
      event.preventDefault();
      event.stopPropagation();
      (offer && days() ? offer.box.querySelector("button") : compare).focus();
    });
    panel.append(rxLabeled(position + "行目 " + line.drug_name + "　処方" + line.days + "日分 → 変更後（日分）", input, "hc-field"));
    if (offer) panel.append(offer.box);
    return {input, line, position, days, offer};
  });
  panel.append(compare, result);
  fields[0].input.focus();
  compare.onclick = async () => {
    if (form.rxComposing) return;
    const attempt = ++revision, source = grid.rpOf(row);
    const entered = fields.map(({input}) => input.value);
    const live = () => current() && revision === attempt && panel.contains(compare) &&
      fields.every(({input}, i) => input.value === entered[i]);
    const show = text => result.replaceChildren(el("p", text, "hc-caution"));
    if (!live()) return;
    const reveal = watchResult(compare, live);
    try {
      if (!grid.canSplit()) return show(changed);
      const days_by_line = [];
      const periods = new Map();
      for (const {input, line, position, days, offer} of fields) {
        const raw = input.value.trim();
        if (!raw) continue;
        if (!days()) {
          input.focus();
          return show(line.drug_name + "は1〜" + (line.days - 1) + "の整数で入力してください。変更しない薬は空欄にします。");
        }
        const choice = offer && offer.choice();
        if (choice) periods.set(position, choice.period);
        days_by_line.push({position, days: days(), ...choice?.entry});
      }
      if (!periods.size && days_by_line.length && (fields.length === 1 || days_by_line.length === fields.length &&
          new Set(days_by_line.map(d => d.days)).size === 1) && item.category === "residual")
        return show("服用期間が未選択です。変更する薬の手持ちと期間を確認してください。");
      if (!days_by_line.length || !periods.size && days_by_line.length === fields.length && new Set(days_by_line.map(d => d.days)).size === 1)
        return show("同じ剤で処方日数が分かれる場合に使えます。変更する薬の日数を確認してください。");
      const request = {inquiry_id: item.inquiry_id, expected_version: item.version, days_by_line};
      result.replaceChildren(el("p", "処方と回答を照合しています…"));
      const {rp_split: {plan, error}} = await hcPost("pharmacy/prescription.preview",
        {id: rx.prescription_id, expected_version: rx.version, rp_split_preview: request}, {quiet: true});
      if (!live()) return;
      if (!grid.canSplit()) return show(changed);
      const mix = /^mixes\.(\d+)\./.exec(error);
      if (mix) {
        show("混合" + mix[1] + "の薬が別の剤に分かれます。先に混合の組成を確認してください。");
        const target = grid.prepTarget("mixes", Number(mix[1]));
        if (target) result.append(el("button", "混合の組成を確認", "text-button", {type: "button",
          onclick: () => {if (live() && target.isConnected) target.openProblem("positions");}}));
        return;
      }
      if (error) return show(error === "version_conflict" || error === "answer" ? stale :
        error === "rp_split.instructions" ? "変更後の日数と追加指示・用法の補足・備考を照合できず、剤を分けられません。原本を確認し、通常の訂正で直してください。" :
        error === "rp_limit" ? "60剤を超えるため分けられません。" :
        "この内容では分けられません。原本と追加指示、調剤グループを確認し、通常の訂正で直してください。");
      const comparison = residualSplitComparison(grid, rx, plan, days_by_line, periods);
      if (!comparison) throw new Error();
      const split = new Set(plan.trace.filter(ref => ref.old_rp === source.number).map(ref => ref.rp_no)).size > 1;
      const apply = el("button", split ? "変更した薬を別の剤に分ける" : "選んだ期間を処方に反映", "button", {type: "button"});
      result.replaceChildren(...comparison, apply);
      apply.onclick = async () => {
        if (!live() || !result.contains(apply) || apply.disabled || form.rxComposing) return;
        const revealFailure = watchResult(apply, live);
        try {
          if (!grid.canSplit() || grid.rpOf(row) !== source) return show(changed);
          apply.disabled = true;
          const answer = title + "・第" + item.version + "版　" + item.answered_at.replace("T", " ") + " 回答";
          const captured = await grid.splitEvidence.capture(prepared, request, answer,
            () => live() && grid.rpOf(row) === source, () => grid.applyRpSplit(plan, request, source, load, title), periods);
          if (!captured && live()) show("回答と訂正元を照合できません。入力した日数を確認し、回答を再読み込みしてください。");
        } finally {
          revealFailure();
        }
      };
    } catch (error) {
      if (live()) show(error.code === "version_conflict" ? stale : "処方と回答を照合できません。回答を再読み込みしてください。");
    } finally {
      reveal();
    }
  };
  return () => {
    facts.remove();
    invalidate();
    for (const {offer} of fields) if (offer) offer.clear();
    for (const action of panel.querySelectorAll("button")) action.disabled = true;
  };
}

function residualSplitComparison(grid, rx, plan, days, periods) {
  const rows = grid.rows(), count = rx.lines.length, changed = new Map(days.map(d => [d.position, d.days]));
  if (rows.length !== count || plan.lines.length !== count || plan.trace.length !== count ||
      plan.mixes.length !== grid.prep.mixes.length || plan.prep_groups.length !== grid.prep.groups.length ||
      plan.review_instructions.length !== grid.instructions.length || new Set(plan.trace.map(t => t.old_line)).size !== count) return;
  const output = [el("strong", "変更前 → 変更後")], groups = new Map();
  const period = line => [line.days != null && line.days + "日分", line.started_on && line.started_on + "から",
    line.ended_on && line.ended_on + "まで"].filter(Boolean).join(" ");
  let number = 0;
  for (const ref of [...plan.trace].sort((a, b) => a.line_no - b.line_no)) {
    const pos = ref.old_line, before = rx.lines[pos - 1], after = plan.lines[ref.line_no - 1];
    const size = changed.get(pos) ?? before.days, choice = periods.get(pos);
    const expected = choice?.supply || (changed.has(pos) ? {started_on: before.started_on, ended_on: null} : before);
    if (!Number.isSafeInteger(pos) || !before || !after || rows[pos - 1].loadedPosition !== pos ||
        grid.rpOf(rows[pos - 1]).number !== before.rp_no || ref.line_no !== output.length ||
        ref.old_rp !== before.rp_no || ref.rp_no !== after.rp_no || after.days !== size ||
        after.drug_name !== before.drug_name ||
        after.drug_code !== before.drug_code || after.code_system !== before.code_system || after.mix_no !== before.mix_no ||
        after.started_on !== expected.started_on || after.ended_on !== expected.ended_on) return;
    const key = JSON.stringify([before.rp_no, size, choice?.supply.started_on, choice?.supply.ended_on]);
    if (!groups.has(key)) groups.set(key, ++number);
    if (groups.get(key) !== ref.rp_no || ref.rp_no !== number) return;
    const origin = !rx.paper_origin ? "" : ref.original_line ?
      "（原本の剤" + ref.original_rp + "・" + ref.original_line + "行目）" : "（原本の行は要確認）";
    const target = "剤" + number + "・" + ref.line_no + "行目";
    output.push(el("p", null, "", el("strong", before.drug_name), origin, el("br"),
      "剤" + ref.old_rp + "・" + pos + "行目 → " + target, el("br"),
      choice ? period(before) + " → " + residualActions[days.find(d => d.position === pos).course_action] + "　" + residualPeriodText(choice) :
      changed.has(pos) ? period(before) + " → " + period(after) + "（終了日は未入力・服用期間は要確認）" : "期間変更なし　" + period(before)));
  }
  for (const mix of grid.prep.mixes) if (plan.mixes[mix.mix_no - 1]?.mix_no !== mix.mix_no) return;
  for (const item of plan.review_instructions) {
    output.push(el("p", "追加指示" + item.instruction_no + "の対象　" + item.positions.join("、") + "行目"));
  }
  if (plan.review.some(key => !key.endsWith(".period")))
    output.push(el("p", "混合の比率、コピー元と今回だけの指定を確認してください。", "hc-caution"));
  output.push(el("p", (periods.size ? "残薬の使用量と照会の反映は別に記録します。" : "") +
    "変更は一時保存されません。ほかの項目は変更せず、通常の訂正で保存してください。", "hc-quiet"));
  return output;
}

// Read the referenced visit only on demand. These are pointers to fields, not
// assertions that counselling or a handover took place.
function residualFollowUp(info, patient, reference) {
  const items = [], valid = n => Number.isSafeInteger(n) && n > 0;
  for (const row of info.records) {
    if (![row.visit_id, row.record_id, row.version].every(valid)) throw new Error();
    const fields = [];
    if (info.explanation_records.includes(row.record_id) && row.fields.includes("guidance")) fields.push("指導の内容");
    if (info.next_visit_prompt_records.includes(row.record_id) && row.fields.includes("points")) fields.push("今後の留意点");
    const title = `訪問記録${row.record_id}・第${row.version}版`;
    items.push(pharmacyEvidence([title, ...fields].join("　"), async () => {
      if (!reference.current()) return null;
      const {records} = await api("hc/pharmacy/visit-records", {patient_id: patient, record_id: row.record_id});
      const record = records?.length === 1 && records[0];
      return reference.current() && record && record.patient_id === patient && record.record_id === row.record_id &&
        record.visit_id === row.visit_id && record.status === "confirmed" && record.version === row.version
        ? pharmacyRecordContents(record) : null;
    }, reference.reload));
    items.push(...residualReportReferences(row, patient, reference));
  }
  if (typeof info.notebook_used === "boolean") items.push(el("p", "手帳の使用欄　" + (info.notebook_used ? "あり" : "なし")));
  if (rxDoseValidDay(info.due_on)) items.push(el("p", "期限　" + info.due_on));
  return items;
}

function residualDecisionFacts(basis, line, check) {
  const choice = check.course_decision, {action, inquiry_id: id, inquiry_version: version, supply, course} = choice;
  const reasons = {course_unselected: "残薬を使う順序と服用期間が未選択です。",
    course_changed: "選択後の薬や期間を確認してください。", answer_changed: "照会の回答か反映先を確認してください。",
    inquiry_conflict: "複数の照会の回答を確認してください。"};
  const hold = reason => ({items: [el("p", "服用期間は要確認です。" +
    (reasons[reason] || "訂正元と照会の回答を照合してください。"), "hc-caution")]});
  if (choice.status !== "selected") return hold(choice.reason);
  const answers = basis.inquiries?.items?.filter(a => a.inquiry_id === id) || [], [answer] = answers;
  if (!Number.isSafeInteger(id) || id < 1 || !Number.isSafeInteger(version) || version < 1 || answers.length !== 1 ||
      !residualCourseFits(action, choice, line.days) || supply.started_on !== line.started_on || supply.ended_on !== line.ended_on ||
      check.planned_days !== course.days || check.started_on !== course.started_on || check.ended_on !== course.ended_on) return hold();
  const pending = answer.status === "sent" && answer.version === version;
  if (!pending && !(["partial", "reflected"].includes(answer.status) && answer.version === version + 1)) return hold();
  return {pending, items: [el("p", null, null, el("strong", "訂正時の選択　" + residualActions[action])),
    el("p", residualPeriodText(choice)),
    el("p", "提案・照会" + id + "・第" + version + "版の回答　" + (pending ? "提案・照会の反映は未記録" :
      answer.status === "partial" ? "一部反映の記録あり" : "反映の記録あり"))]};
}

const residualReportChecks = new Map([
  ["medication_history_unconfirmed", "薬歴"], ["residual_condition_unconfirmed", "残薬の状態"],
  ["storage_unconfirmed", "保管方法"], ["appearance_unconfirmed", "外観"],
]);

const residualDeliveryWarnings = new Map([
  ["zero_and_delivery", "交付と非交付の記録が一致しません。"],
  ["full_stock_and_delivery", "全量を残薬でまかなう記録と交付の記録が両方あります。"],
  ["delivery_inconsistent", "交付の数量または日数が記録によって異なります。"],
  ["delivery_shortage", "記録上の数量が必要量を下回ります。"],
  ["delivery_excess", "記録上の数量が必要量を上回ります。"],
  ["delivery_incomplete", "調剤資料から交付の全量を確認できません。"],
  ["delivery_incomparable", "用量や日数から交付量を比較できません。"],
  ["delivery_unit_mismatch", "交付量の単位が処方と異なります。"],
  ["delivery_stale", "調剤資料を最新の処方と照合してください。"],
  ["delivery_missing", "調剤資料にこの薬の記載が見つかりません。"],
]);

function residualCorrectionFacts(data, line, previous, reference) {
  const {basis, uses, lines} = data.reconciliation;
  const bound = (rows, optional = false) => {
    const matches = rows.filter(r => r.line_key === line.line_key || r.position === line.position);
    if (!matches.length && optional) return null;
    if (matches.length !== 1 || matches[0].line_key !== line.line_key || matches[0].position !== line.position) throw new Error();
    return matches[0];
  };
  const check = bound(lines), effective = bound(basis.effective_after_inquiry.lines);
  const plan = bound(basis.dispensing_plan), delivery = bound(basis.explicit_deliveries, true);
  if (!Array.isArray(check.reasons)) throw new Error();
  if (check.prior_inquiry_id != null && (!Number.isSafeInteger(check.prior_inquiry_id) || check.prior_inquiry_id < 1 ||
      effective.applied_inquiry_id !== check.prior_inquiry_id ||
      effective.days !== check.effective_days)) throw new Error();
  const sameProduct = u => u.drug_system === line.code_system && u.drug_key === (line.drug_code || line.drug_name);
  const linked = uses.filter(u => u.line_key === line.line_key && u.state !== "cancelled" && u.cancelled_at == null);
  const use = linked.find(u => u.state === "active");
  // A reflected use keeps its original prescription and row. Only the reconciled pair binds it here.
  const boundUse = u => {
    if (!sameProduct(u)) return false;
    if (u.prescription_id === data.prescription_id) return u.current_version === data.version && u.line_no === line.ordinal;
    if (![u.inquiry_id, u.prescription_version, u.current_version, u.line_no].every(n => Number.isSafeInteger(n) && n > 0) ||
        u.prescription_version > u.current_version) return false;
    const recorded = data.counts.filter(c => c.item_key === u.item_key && c.version === u.current_item_version)
      .flatMap(c => c.uses || []).filter(r => r.use_id === u.use_id);
    if (recorded.length !== 1 || recorded[0].cancelled_at != null || recorded[0].voided_at != null ||
        recorded[0].content_changed || !["version", "prescription_id", "prescription_version", "current_version",
          "line_no", "used_quantity"].every(k => recorded[0][k] === u[k])) return false;
    return basis.inquiries?.items?.filter(i => i.inquiry_id === u.inquiry_id && ["reflected", "partial"].includes(i.status) &&
      [i.sent_prescription_version, i.reflected_version].every(n => Number.isSafeInteger(n) && n > 0) &&
      (i.prescription_id === u.prescription_id && i.reflected_prescription_id === data.prescription_id &&
        i.sent_prescription_version <= u.current_version && i.reflected_version <= data.version ||
       i.reflected_prescription_id === u.prescription_id && i.prescription_id === data.prescription_id &&
        i.reflected_version <= u.current_version && i.sent_prescription_version <= data.version)).length === 1;
  };
  if (linked.length > 1 || (use?.use_id ?? null) !== check.use_id || linked.some(u => !boundUse(u))) throw new Error();
  // Like _recheck_guards, keep the warning for this product without assigning an old use to a new ordinal.
  const detached = uses.filter(u => u.state === "recheck" && u.line_key == null && u.cancelled_at == null &&
    (sameProduct(u) || u.drug_system === "" && u.drug_key === line.drug_name));
  const hasUse = linked.length > 0 || detached.length > 0;
  const conflict = effective.conflict || plan.recheck_required;
  const deliveryReasons = new Set(check.delivery_reasons || []);
  const reasons = new Set([...check.reasons, ...deliveryReasons]);
  const contradictory = check.delivery_conflict || reasons.has("delivery_conflict");
  const zeroRecords = check.non_delivery_records || [];
  const explicitZero = zeroRecords.length > 0 || data.reconciliation.non_deliveries?.some(r =>
    r.line_key === line.line_key && r.position === line.position && (r.days === 0 || /^0+(?:\.0+)?$/.test(r.amount)));
  const zero = check.zero_delivery_check || explicitZero || reasons.has("zero_delivery");
  const regimen = reasons.has("regimen_changed") || reasons.has("regimen_unconfirmed");
  const prior = check.route === "prior_inquiry" || zero || reasons.has("regimen_changed");
  const uncertain = contradictory || zero || regimen || prior && !check.prior_inquiry_id;
  // The paper instruction can require checks before a reduction, even before anyone has asked for one.
  // Keep those checks visible. Only the read-only estimate may run while they are outstanding.
  const instruction = basis.original_instructions?.status;
  const beforeInquiry = instruction === "inquiry" && check.route === "prior_inquiry" && !reasons.size;
  const beforeReport = instruction === "reduce_inform" && check.route === "review" &&
    effective.regimen_unconfirmed === false && [...reasons].every(reason =>
      residualReportChecks.has(reason) || reason === "regimen_unconfirmed");
  const clear = !uncertain && !reasons.size;
  const canEstimate = !check.not_dispensed && !conflict && !contradictory && !zero && !effective.regimen_changed && !effective.regimen_unconfirmed &&
    !hasUse && !check.prior_inquiry_id && !check.double_reduction_guard && !check.course_decision && !delivery &&
    plan.days === line.days && (clear || beforeInquiry || beforeReport);
  const movements = (data.counts || []).filter(item => (item.taken_at || item.reserved_quantity > 0) &&
    item.candidate_lines?.length === 1 && item.candidate_lines[0] === line.ordinal &&
    item.drug_code && item.drug_code === line.drug_code && item.code_system === line.code_system &&
    item.unit && item.unit === line.unit && !item.recounted_on && item.visit_status !== "cancelled" &&
    !item.reasons?.some(reason => ["removed", "recounted", "visit_cancelled"].includes(reason)));
  const counts = data.counts.filter(c => c.other_plans && c.candidate_lines.length === 1 &&
    c.candidate_lines[0] === line.ordinal && c.unit === line.unit && c.drug_code && c.drug_code === line.drug_code &&
    c.code_system === line.code_system);
  const otherPlans = !check.allocation && counts.length === 1 && counts[0];
  if (canEstimate && clear && !check.follow_up && !movements.length && !reference.fromOrder && !otherPlans && !check.provision_changes?.length)
    return {items: [el("p", "この薬に対応する残薬調整の記録は見つかりません。", "hc-quiet")], canEstimate};
  const record = linked[0];
  const items = record ? data.counts.filter(c => c.item_key === record.item_key) : [];
  const item = items.length === 1 && items[0].version === record.current_item_version && items[0];
  const quantity = item && item.item_key && Number.isFinite(record.used_quantity) && record.used_quantity > 0 &&
    item.candidate_lines.includes(line.ordinal) && item.unit && item.unit === record.unit;
  // A name can identify the recorded quantity for this line, never a supply of confirmed days.
  const byName = quantity && record.state === "recheck" && record.reasons.includes("name_only") &&
    check.reasons.includes("name_only") && item.reasons.includes("name_only") && !item.drug_code &&
    item.drug_name === line.drug_name && Number.isSafeInteger(record.use_id) && record.use_id > 0;
  const stock = use && quantity && Number.isFinite(item.remaining) && item.remaining >= 0 && use.unit === line.unit &&
    item.drug_code && item.drug_code === line.drug_code && item.code_system === line.code_system &&
    !item.reasons.some(r => ["removed", "recounted", "visit_cancelled", "taken_back", "check_unit"].includes(r));
  const days = value => value == null ? "" : value + "日分";
  const amount = (value, unit) => value == null || !unit ? "" : value + unit;
  const title = reference.fromOrder ? "指図の処方" : "訂正元の処方";
  const facts = [el("strong", `${title}${data.prescription_id}・第${data.version}版　${line.ordinal}行目 ${line.drug_name}`)];
  const add = (label, ...values) => facts.push(el("p", label + "　" + (values.filter(Boolean).join("・") || "未確認")));
  const decision = check.course_decision;
  const selection = decision && residualDecisionFacts(basis, line, check);
  // A verified choice awaiting its reflection receipt also carries the double-reduction guard.
  const unconfirmed = reasons.has("residual_item_unconfirmed") && !(selection?.pending && !conflict && !hasUse);
  const warnings = [];
  for (const [key, text] of residualDeliveryWarnings) if (deliveryReasons.has(key)) warnings.push(text);
  if (contradictory) {
    if (check.delivery_reasons == null) warnings.push(residualDeliveryWarnings.get("zero_and_delivery"));
    warnings.push("交付実績と調剤資料を確認してください。");
  } else if (explicitZero) warnings.push("非交付の記録があります。照会状況を確認してください。");
  else if (check.full_stock) warnings.push("手持ちで全量をまかなう記録があります。照会状況を確認してください。");
  else if (zero) warnings.push("交付ゼロの可能性があります。照会状況を確認してください。");
  else if (check.not_dispensed) warnings.push("交付の記録を確認してください。");
  else if (prior && !check.prior_inquiry_id) warnings.push("この薬の照会状況を確認してください。");
  if (regimen) warnings.push(reasons.has("regimen_changed") ? "用法・用量が変わっています。" : "用法・用量の変更は未確認です。");
  const missing = [...residualReportChecks].filter(([reason]) => reasons.has(reason)).map(([, label]) => label);
  if (missing.length) warnings.push(missing.join("・") + "が未確認です。");
  for (const text of warnings) facts.push(el("p", text, "hc-caution"));
  if (conflict || unconfirmed) {
    const reasons = [conflict && "回答が競合", unconfirmed && "減数に使った残薬が不明"];
    facts.push(el("p", "要確認　照会の回答と反映先", "hc-caution"), el("p", reasons.filter(Boolean).join("・")));
  }
  if (byName) {
    const confirm = check.reasons.includes("check_unit") ? "規格と処方の単位" : "規格";
    facts.push(el("p", "薬剤名のみ一致　" + confirm + "を確認", "hc-caution"));
  }
  const explained = ["delivery_conflict", "zero_delivery", "regimen_changed", "regimen_unconfirmed", "residual_item_unconfirmed",
    ...[...deliveryReasons].filter(key => residualDeliveryWarnings.has(key))];
  if (byName) explained.push("name_only", "check_unit");
  const checkUse = (linked.length > 0 && !stock) || detached.some(u => u.resolved_line_key == null);
  if ([...reasons].some(reason => !explained.includes(reason) && !residualReportChecks.has(reason)) ||
      (!conflict && !unconfirmed && !byName && checkUse)) {
    facts.push(el("p", "要確認　残薬の記録と処方を照合してください。", "hc-caution"));
  }
  if (selection) facts.push(...selection.items);
  for (const ref of zeroRecords) add("非交付の調整" + ref.adjustment_id + "・第" + ref.version + "版",
    "元の処方" + ref.source_prescription_id + "・第" + ref.source_prescription_version + "版 " + ref.source_position + "行目");
  const allocation = residualAllocationText(check.allocation, check.delivery_unit);
  if (allocation) add("手持ち", allocation);
  else if (otherPlans) add("実測" + otherPlans.quantity + otherPlans.unit,
    residualAllocationText(otherPlans.other_plans, otherPlans.unit));
  if (prior || check.prior_inquiry_id || decision)
    facts.push(rxInquiryLinks(data, {...reference, id: check.prior_inquiry_id || decision?.inquiry_id,
      course: !check.prior_inquiry_id && !!decision}));
  add(line.days == null && line.times == null ? "処方日数" : "処方", days(line.days), line.times != null && line.times + "回分");
  if (check.original_days != null && check.original_days !== line.days) add("変更前の処方", days(check.original_days));
  if (check.prior_inquiry_id && !conflict) {
    add("照会後の処方", days(check.effective_days), effective.started_on && effective.started_on + "から");
    add("根拠", "照会" + check.prior_inquiry_id, effective.reason);
  }
  if (!conflict) add("現在の交付案", days(plan.days));
  if (delivery) add("交付実績", days(delivery.days), amount(delivery.amount, delivery.unit),
    delivery.times != null && delivery.times + "回分");
  if (check.provision_changes?.length) {
    const states = {use_cancelled: "残薬の使用取消", recounted: "残薬の再計数", use_unconfirmed: "使用記録の再確認"};
    const changes = [...new Set(check.provision_changes.map(k => states[k] || "残薬調整の再確認"))];
    facts.push(el("p", changes.join("・") + "　提供した報告と現在の内訳を確認してください。", "hc-caution"));
    for (const row of check.prior_reports || []) facts.push(...residualReportReferences(row, data.patient_id, reference));
  }
  if (check.follow_up) facts.push(...residualFollowUp(check.follow_up, data.patient_id, reference));
  if (reference.fromOrder || check.not_dispensed || contradictory || deliveryReasons.size || zero || check.follow_up?.notebook_sources?.length) {
    for (const book of basis.dispensing_records) {
      if (book.line_key !== line.line_key || book.position !== line.position ||
          !Number.isSafeInteger(book.read_source_id) || book.read_source_id < 1 || !Number.isSafeInteger(book.version) || book.version < 1) continue;
      const label = `調剤資料${book.read_source_id}・第${book.version}版`;
      const detail = book.unmatched_reason === "missing" ? "手帳に明細なし" :
        book.source ? rxDispensingLineText(book.source) : "対応行を確認できません";
      facts.push(el("details", null, "rx-estimate-source", el("summary", label + (book.recheck_required ? "（要再確認）" : "")),
        el("p", [book.read_at && "取込 " + fmt(book.read_at), book.dispensed_on && "調剤日 " + book.dispensed_on,
          book.source_position && book.source_position + "行目", detail].filter(Boolean).join("　"))));
    }
  }
  for (const entry of movements) {
    const source = el("details", null, "rx-estimate-source", el("summary", "残薬の記録元"),
      el("p", [entry.visit_date, "明細 " + entry.item_key, "第" + entry.version + "版", entry.storage].filter(Boolean).join(" ・ ")));
    // 予定と使える量を上の手持ちの行で示した薬は、記録元だけを足す。
    if (!entry.taken_at && (allocation || otherPlans)) {
      facts.push(source);
      continue;
    }
    const state = entry.taken_at ? "持ち帰り済み " + amount(entry.taken_quantity, entry.unit) :
      "他の処方で予定 " + amount(entry.reserved_quantity, entry.unit);
    const available = entry.remaining == null ? null : residualAvailable(entry);
    const balance = available == null ? "" : " ・ 今回使える量 " + amount(available, entry.unit);
    facts.push(el("p", state + balance, "hc-caution"), source);
  }
  const usageStart = facts.length;
  if (byName) add("使用量", amount(record.used_quantity, record.unit), "服用日数未確認", "使用記録" + record.use_id);
  if (previous && stock) {
    const balance = previous.remaining === item.remaining ? amount(item.remaining, item.unit) + "（変更なし）" :
      amount(previous.remaining, item.unit) + " → " + amount(item.remaining, item.unit);
    facts.push(el("strong", "前回と現在の残薬　" + balance));
  } else if (use) add("手持ち（使用後）", stock ? amount(item.remaining, item.unit) : "未確認");
  if (use) {
    if (use.prescription_id !== data.prescription_id) add("使用先", "処方" + use.prescription_id +
      "・第" + use.prescription_version + "版 " + use.line_no + "行目", "照会" + use.inquiry_id);
    add("使用記録あり", amount(use.used_quantity, use.unit), stock && days(check.active_days), "使用記録" + use.use_id);
    if (stock) {
      add("残薬の確認", item.visit_date || "訪問日不明", "第" + item.version + "版", item.storage);
      for (const place of data.places || []) {
        if (place.current && !place.cancelled && !place.stale && !place.visit_cancelled &&
            place.targets.some(t => !t.stale && t.item_key === item.item_key && t.item_version === item.version))
          add("場所", residualPlaceText(place));
      }
    }
  }
  let change;
  if (!decision && !conflict && !uncertain && !reasons.size && (!linked.length || stock) && line.days > 0) {
    if (check.prior_inquiry_id && Number.isSafeInteger(effective.days) && effective.days > 0 && effective.days !== line.days) {
      change = {field: "effective_days", values: {effective_days: effective.days}};
    } else if (!check.prior_inquiry_id && stock && use.prescription_id === data.prescription_id && Number.isSafeInteger(check.active_days) && check.active_days > 0 &&
        effective.days === line.days && plan.days === line.days) {
      // Bind every trial to the use we showed, even if a replacement covers the same days.
      const {use_id, current_item_version} = use;
      if (![use_id, current_item_version].every(n => Number.isSafeInteger(n) && n > 0)) throw new Error();
      change = {field: "on_hand_days", values: {on_hand_days: check.active_days, use_id, current_item_version},
        stock: {item_key: item.item_key, remaining: item.remaining, used_quantity: use.used_quantity, line_key: line.line_key},
        usage: facts.slice(usageStart)};
    }
  }
  return {items: facts, change, canEstimate};
}

function residualLineLabel(line, position) {
  return [position + "行目", line.drug_name, line.rp_no && "Rp." + line.rp_no, line.usage, line.started_on]
    .filter(Boolean).join(" ・ ");
}

function residualEvidence(selection, records, reasons, row) {
  const area = el("div", null, "hc-quiet", {id: selection.id + "-evidence", role: "status"});
  const field = selection.closest(".hc-field");
  field.classList.add("card-wide");
  area.classList.add("card-wide");
  area.hidden = true;
  field.after(area);
  selection.setAttribute("aria-describedby", [selection.getAttribute("aria-describedby"), area.id].filter(Boolean).join(" "));
  const reads = sectionRuntime({turn: 0}, "turn"), patient = row.patient_id;
  const guard = rxPaperReadGuard();
  const clear = () => {
    area.replaceChildren();
    area.hidden = true;
  };
  selection.addEventListener("input", async () => {
    clear();
    const key = selection.value, [prescription, line] = key.split(":").map(Number);
    const read = reads.begin();
    const current = () => area.isConnected && selection.value === key && guard() &&
      hc.patient === patient && scopeAllowsPatient(patient);
    if (!current() || !reasons.has(key)) return;
    const rx = records.get(prescription);
    const target = residualLineLabel(rx.lines[line - 1], line);
    const result = el("div", null, "", el("p", "残薬の記録を読み込んでいます…"));
    area.append(el("p", `処方${prescription}・第${rx.version}版　${target}`, "hc-note"), result);
    area.hidden = false;
    try {
      const data = await api("hc/pharmacy/residuals", {patient, prescription, part: "evidence"}, {signal: read.signal});
      if (!read.current() || !current()) return;
      if (data.patient_id !== patient || data.prescription_id !== prescription) throw new Error();
      const item = data.counts.find(c => c.item_key === row.item_key);
      if (data.version !== rx.version || item?.version !== row.version ||
          !item.candidate_lines.includes(line) || item.remaining == null || item.remaining !== row.remaining ||
          item.unit !== row.unit) {
        result.replaceChildren(el("p", "処方か残薬の数量を照合できません。画面を更新してください。", "hc-caution"));
        return;
      }
      result.replaceChildren(...residualEvidenceText(data, item).map(text => el("p", text)));
    } catch {
      if (read.current() && current()) {
        result.replaceChildren(el("p", "残薬の記録を読み込めませんでした。", "hc-caution"));
      }
    } finally {
      if (read.current() && !current()) clear();
    }
  });
}

function residualUseProblem(error) {
  const reason = error.fields?.find(key => /^lines[.]\d+[.]residual_/.test(key));
  if (!reason) return error.message;
  const [, number, code] = reason.split(".");
  const message = {residual_reserved: "ほかの処方の予定分を除いた残量を超えています。",
    residual_overallocated: "この処方に充てられる量を超えています。服用期間と使用済みの量を確認してください。",
    residual_allocation_unconfirmed: "現物と使用予定を確認できません。実測と活用の履歴を確認してください。"}[code];
  return message ? number + "行目　" + message : error.message;
}

async function residualUseForm(row, reload) {
  const reservedOnly = residualAvailable(row) === 0 && row.reserved_for?.length;
  const records = new Map();
  const reasons = new Map();
  const choices = await rxPaperChoices(row.patient_id, false, (options, rx, _label, source) => {
    const id = rx.prescription_id;
    records.set(id, rx);
    rx.lines.forEach((line, index) => {
      const matches = row.drug_code ? row.code_system === line.code_system && row.drug_code === line.drug_code :
        row.drug_name === line.drug_name;
      if (!matches) return;
      const reservation = row.reserved_for?.find(t => t.prescription_id === id && t.version === rx.version &&
        t.line_no === index + 1 && t.quantity > 0);
      if (reservedOnly && !reservation) return;
      const key = id + ":" + (index + 1);
      const unit = line.quantity_unit || line.total_unit;
      const reasonsByLine = rx.residual_day_reasons;
      const reason = Array.isArray(rx.instructions) && Array.isArray(reasonsByLine) && reasonsByLine.length === rx.lines.length ?
        reasonsByLine[index] : null;
      reasons.set(key, unit && unit !== row.unit ? "unit" : reason);
      options[key] = [residualLineLabel(line, index + 1), `処方${id}・第${rx.version}版`, source,
        reservation && "予定 " + reservation.quantity + row.unit].filter(Boolean).join(" ・ ");
    });
  }, {residual: "1"});
  if (Object.keys(choices).length === 1 && !rxChoicePages.has(choices))
    return el("p", reservedOnly ? "予定した処方の版を確認できません。残薬を読み直してください。" : "処方にこの薬の行が見つかりません。");
  const why = key => {
    const reason = reasons.get(key);
    if (!row.drug_code && (!key || reason === "" || reason === "quantity"))
      return "規格未確認のため、日数に換算できません。";
    if (!key || reason === "") return "";
    if (reason === "unit") return "残薬と処方の単位が異なります。処方と薬の行を確認してください。";
    if (reason === "paper_schedule_untranscribed") return "服用日程が未転記のため、日数に換算できません。紙の処方せんの原文を確認してください。";
    if (reason === "schedule") return "服用日程から日数に換算できません。";
    if (reason === "quantity") return "単位と1日量が分かる定期内服だけ、日数を入力できます。";
    return "服用日程を確認できないため、日数に換算できません。";
  };
  const units = row.unit === "日分" ? {quantity: "数量（日分）", days: "日数から換算"} :
    {quantity: row.unit, days: "日分"};
  const form = rxPaperForm("活用を記録", "residual.use", [
    ["prescription", "反映した処方と薬の行（必須）", "select", choices],
    ["measure", "入力単位", "select", units],
    ["amount", "使った量（必須）", "number"],
    ...(row.count_revision ? [["used_at", "取り分けた日時（分かる場合）", "datetime-local"]] : [])
  ], {measure: "quantity"}, reload, values => {
    if (!reasons.has(values.prescription)) return "処方と薬の行を選び直してください。";
    if (!["days", "quantity"].includes(values.measure)) return "入力単位を選び直してください。";
    if (reasons.get(values.prescription) === "unit") {
      selection.focus();
      return why(values.prescription);
    }
    if (values.measure === "days" && why(values.prescription)) {
      // The live message already describes this field and clears when the unit changes.
      measure.focus();
      return "";
    }
    const [prescription, line_no] = values.prescription.split(":").map(Number);
    return {...residualCountBase(row), prescription, line_no, prescription_version: records.get(prescription).version,
      ...(row.count_revision && values.used_at ? {used_at: values.used_at} : {}),
      [values.measure === "days" ? "days" : "used_quantity"]: Number(values.amount)};
  }, [rxPatient(row.patient_id), ["残薬", row.drug_name + (row.count_revision ?
    (row.reserved_quantity ? "　予定を除いた残り " : "　今回使える量 ") + residualAvailable(row) : "　台帳残り " + row.remaining) + row.unit]], {
    failure: residualUseProblem,
    draft: [row.patient_id, row.item_key, row.version, [...records.values()].map(rx => [rx.prescription_id, rx.version])],
    reviewInputs: values => [["反映先", choices[values.prescription]],
      ...(values.used_at ? [["取り分けた日時", values.used_at.replace("T", " ")]] : [])],
    preview: async body => {
      let preview;
      try {
        preview = await hcPost("pharmacy/residual.preview", body, {quiet: true});
      } catch (error) {
        throw Object.assign(new Error(residualUseProblem(error)), {code: error.code});
      }
      const {plan, count_revision, allocation_revision, available_for_prescription, quantity_limit} = preview;
      if (allocation_revision) body.allocation_revision = allocation_revision;
      if (body.count_revision && body.count_revision !== count_revision)
        throw Object.assign(new Error("実測後の記録が変わりました。残薬を確認してください。"), {code: "version_conflict"});
      if (count_revision) body.count_revision = count_revision;
      if (body.used_quantity != null && plan.used_quantity !== body.used_quantity)
        throw new Error("差し引く数量が入力と一致しません。残薬を確認してください。");
      const amount = plan.used_quantity + row.unit;
      const limit = Number.isFinite(quantity_limit) ? Math.min(quantity_limit, available_for_prescription) : available_for_prescription;
      return [...(Number.isFinite(limit) ? [["この処方に使える量", limit + row.unit]] : []),
        ["差し引く数量", body.days ? body.days + "日分（" + amount + "）" : amount],
        ["残薬分の服用期間案", residualPeriod(plan, row)], ["処方", "変更しません。服用期間は処方の画面で確認してください。"]];
    }
  });
  const selection = form.querySelector('[name="prescription"]'), measure = form.querySelector('[name="measure"]');
  const amount = form.querySelector('[name="amount"]');
  const days = [...measure.querySelectorAll("option")].find(o => o.value === "days");
  measure.draftDynamicOption = days;
  amount.step = "any";
  const unitField = measure.closest(".hc-field"), amountField = amount.closest(".hc-field");
  const amountName = amountField.firstChild.textContent;
  const note = el("p", "", "hc-quiet", {id: measure.id + "-reason", role: "status"});
  measure.setAttribute("aria-describedby", note.id);
  if (!row.drug_code) amount.setAttribute("aria-describedby", note.id);
  const update = () => {
    const reason = why(selection.value);
    // Keep a restored day count selected until the operator explicitly changes its unit.
    const invalid = !!reason && measure.value === "days";
    // The draft identity includes the initial options. Hide the fixed unit before a line is
    // selected, preserving old drafts, then lock days unless an old entry needs correcting.
    days.disabled = !!selection.value && !!reason && !invalid;
    measure.setAttribute("aria-invalid", String(invalid));
    note.className = invalid ? "hc-caution" : "hc-quiet";
    const fixed = !row.drug_code && measure.value === "quantity";
    unitField.hidden = fixed;
    const field = fixed ? amountField : unitField;
    if (note.parentNode !== field) field.append(note);
    if (!row.drug_code) amountField.firstChild.textContent = fixed ? "使った量（" + row.unit + "・必須）" : amountName;
    const actionable = reason && !fixed && reasons.get(selection.value) !== "unit";
    const help = invalid ? "入力単位を「" + units.quantity + "」に変え、数量を入れ直してください。" :
      "使った数量を「" + row.unit + "」で入力してください。";
    note.textContent = actionable ? help + reason : reason;
    note.hidden = !reason;
  };
  selection.addEventListener("input", update);
  residualEvidence(selection, records, reasons, row);
  let previousUnit = measure.value;
  measure.addEventListener("input", event => {
    if (!event.draftRestored && previousUnit !== measure.value) amount.value = "";
    previousUnit = measure.value;
    update();
    if (!event.draftRestored && unitField.hidden) amount.focus();
  });
  update();
  return form;
}

function residualUseEntry(row, use, reload) {
  const label = [use.issued_on, use.institution, use.rp_no && "Rp." + use.rp_no,
    use.line_no && use.line_no + "行目", use.used_quantity + row.unit, use.cancelled_at ? "活用取消済み" : "活用済み",
    use.voided_at ? "処方は取消済み" : use.content_changed && "処方の内容が変わりました"].filter(Boolean).join("・");
  const area = el("div", null, "", el("p", label));
  if (use.cancelled_at) {area.append(el("p", use.reason)); return area;}
  const historical = !row.drug_code && use.suggested_days;
  area.append(el("p", historical ? "記録時の案　" : "残薬分の服用期間案　", "",
    residualPeriod(use, historical ? null : row), historical ? "（規格未確認）" : ""));
  area.append(rxPaperAction("処方と服用期間を確認", async () => {
    const data = await rxPrescriptionDetail(row.patient_id, use.prescription_id);
    const rx = data.items[0];
    if (rx?.patient_id !== row.patient_id || rx.prescription_id !== use.prescription_id) throw new Error("処方を照合できませんでした。");
    const entry = rxEntry(rx, reload);
    entry.open = true;
    return entry;
  }));
  area.append(restrictToActor(rxPaperAction("活用を取り消す", () => rxPaperForm("活用を取り消す", "residual.cancel-use",
    [["reason", "取消理由（必須）"]], {}, reload, values => ({...residualBase(row), prescription: use.prescription_id, ...values}),
    [rxPatient(row.patient_id), ["薬剤", row.drug_name], ["活用", label]],
    {draft: [row.patient_id, row.item_key, row.version, use.prescription_id]})), () => hc.resident && rxProfession()));
  return area;
}

function residualStepper(form, quantity, name) {
  form.classList.add("residual-counter");
  quantity.min = "0"; quantity.max = "9999"; quantity.placeholder = "未確認";
  quantity.inputMode = "decimal";
  const label = quantity.closest(".hc-field");
  label.before(label.firstChild);
  const guidance = el("span", "", "field-problem", {role: "status", hidden: true});
  const amount = () => Number(quantity.value);
  const fraction = () => quantity.value !== "" && !quantity.validity?.badInput && amount() > 0 && amount() < 1;
  const explain = () => {
    const unit = form.querySelector?.('[name="unit"]')?.value.trim();
    quantity.setAttribute("aria-description", unit ? "単位 " + unit : "単位未記入");
    if (!fraction()) {
      guidance.hidden = true;
      guidance.textContent = "";
      return;
    }
    guidance.textContent = name + (unit ? "（" + unit + "）" : "") + "は1未満です。数を直接入力してください。";
    guidance.hidden = false;
  };
  form.addEventListener("input", explain);
  const canStep = delta => !quantity.validity?.badInput && amount() >= 0 && amount() <= 9999 &&
    (delta > 0 ? amount() + delta <= 9999 : quantity.value !== "");
  quantity.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229) return;
    if (event.key === "ArrowDown" && fraction()) {
      event.preventDefault();
      explain();
      return;
    }
    if ((event.key === "ArrowDown" && !canStep(-1)) || (event.key === "ArrowUp" && !canStep(1))) event.preventDefault();
  });
  const step = delta => {
    const button = el("button", delta > 0 ? "＋" : "−", "button", {type: "button",
      "aria-label": name + (delta > 0 ? "を1増やす" : "を1減らす")});
    button.onclick = () => {
      if (!canStep(delta)) {quantity.focus(); return;}
      if (delta < 0 && fraction()) {
        quantity.focus();
        explain();
        return;
      }
      const current = amount();
      const value = Math.max(0, Number((current + delta).toPrecision(15)));
      if (value > 9999) return;
      if (value === current) {quantity.focus(); return;}
      quantity.value = String(value);
      quantity.dispatchEvent(new Event("input", {bubbles: true}));
    };
    return button;
  };
  const group = el("div", null, "residual-stepper");
  label.before(group);
  group.append(step(-1), label, step(1), guidance);
  explain();
  return explain;
}

// A missing code permits a possible match, never an automatic transfer to a coded product.
function residualMayMatch(a, b) {
  return a.drug_code && b.drug_code && a.code_system === b.code_system ? a.drug_code === b.drug_code :
    rxDrugText(a.drug_name) === rxDrugText(b.drug_name);
}

function residualDrugKey(row) {
  return JSON.stringify([row.code_system || "", row.drug_code || "", row.drug_name, row.unit || ""]);
}

function residualDrugRows(visit, rx, items) {
  const candidates = new Map();
  for (const [index, line] of (rx?.lines || []).entries()) {
    const unit = rx.product_units?.[index + 1] || line.total_unit || line.quantity_unit || "";
    const row = {visit_id: visit.visit_id, drug_name: line.drug_name, rx_position: line.position || index + 1,
      drug_code: line.drug_code, code_system: line.code_system, quantity: null, unit};
    // With no product code, matching names and units in distinct RPs are insufficient evidence.
    if (!row.drug_code) row.source_rp = line.rp_no ?? rx.rp_numbers?.[index];
    const id = JSON.stringify([residualDrugKey(row), row.source_rp]);
    if (candidates.has(id)) {
      // An RP repeated in the same prescription is counted once, but is not a unique observation target.
      candidates.get(id).rx_position = null;
    } else candidates.set(id, row);
  }
  const saved = new Set(items.map(residualDrugKey)), rows = [...items];
  const products = [...candidates.values()];
  for (const row of products) {
    const separate = !row.drug_code && products.some(other => other.source_rp !== row.source_rp &&
      residualDrugKey(other) === residualDrugKey(row));
    if (!separate && saved.has(residualDrugKey(row))) continue;
    const related = items.filter(item => residualMayMatch(row, item));
    // No source unit is not a second product. Leave the existing unit on its saved row only.
    if (!separate && !row.unit && related.length === 1 &&
        residualDrugKey({...row, unit: related[0].unit}) === residualDrugKey(related[0])) continue;
    if (related.length || products.some(other => other !== row && residualMayMatch(row, other))) {
      row.unit_conflict = true;
      row.conflicting_items = related;
    }
    rows.push(row);
  }
  return rows;
}

const residualValidDay = day => isDayValue(day) && Number.isFinite(dayOf(day).getTime()) && shiftDay(day, 0) === day;

async function residualLatestRx(patient, current, visitDate) {
  if (!residualValidDay(visitDate)) return {record: null, skippedFuture: false, unknownVisitDate: true};
  let offset = 0, skippedFuture = false;
  while (current()) {
    const page = await api("hc/pharmacy/prescriptions", {patient, offset});
    if (page.items.some(row => row.patient_id !== patient)) throw new Error();
    const rx = page.items.find(row => {
      if (row.voided_at != null || !residualValidDay(row.issued_on)) return false;
      if (row.issued_on > visitDate) {
        skippedFuture = true;
        return false;
      }
      return true;
    });
    if (rx) return {record: rx, skippedFuture, unknownVisitDate: false};
    if (!page.more) return {record: null, skippedFuture, unknownVisitDate: false};
    if (!page.items.length) throw new Error();
    offset += page.items.length;
  }
}

function residualRxScope(latest) {
  const rx = latest?.record;
  if (rx) {
    const kind = RX_KINDS[rx.prescription_kind] || "定期・臨時は未入力";
    return [dayLabel(rx.issued_on) + "の" + kind + "処方から表示しています。ほかの薬は処方履歴で確認してください。",
      latest.skippedFuture && "訪問後の処方は候補に含めていません。"].filter(Boolean).join(" ");
  }
  if (latest?.unknownVisitDate) return "訪問日が不明なため、処方からの候補は推定しません。保存済みの残薬だけを表示します。";
  if (latest?.skippedFuture) return "訪問日までの処方が見つかりません。訪問後の処方は候補にせず、処方履歴で確認してください。";
  return "訪問日までの処方が見つかりません。保存済みの残薬がある場合だけ表示します。";
}

// A prescription-only observation has no residual key. Show its original targets within this visit,
// without copying them to an item or inferring a match from the name, date or position.
function residualVisitObservations(visit, current) {
  return pharmacyReadPanel(visit.patient_id, "この訪問の現物確認", async (_reload, valid, _summary, original) => {
    const data = await original("hc/pharmacy/home-observations", {});
    if (!valid() || data.patient_id !== visit.patient_id || !Array.isArray(data.items) ||
        data.items.some(row => row.patient_id !== visit.patient_id)) throw new Error();
    const records = new Map(data.items.filter(row => row.visit_id === visit.visit_id)
      .map(row => [[row.observation_id, row.version].join(":"), row]));
    const list = el("div", null, "previsit-lines");
    for (const row of records.values()) {
      const detail = el("details", null, "hc-details", homeObservationSummary(row, row, 1), homeObservationBasis(row, true));
      const sources = row.targets.some(target => target.prescription_id) ? "処方時の現物確認" : "現物確認";
      detail.firstChild.prepend(el("span", [sources, row.place, HOME_PLACE[row.place_kind]].filter(Boolean).join(" ・ ")));
      list.append(detail);
    }
    if (!records.size) list.append(el("p", "この訪問の現物確認の記録は見つかりません。", "hc-quiet"));
    return list;
  }, {current, className: "hc-details", cancelReads: true});
}

// ``inDraft`` is the count inside the visit record's draft: it saves by itself, and "no leftovers" is the draft's own mark.
function visitResiduals(visit, current, inDraft = false) {
  const patient = visit.patient_id;
  const read = offset => api("hc/pharmacy/residuals", {patient, visit: visit.visit_id, offset});
  const checkOf = page => {
    if (page.check?.patient_id !== patient || page.check.visit_id !== visit.visit_id ||
        page.items.some(item => item.patient_id !== patient || item.visit_id !== visit.visit_id)) throw new Error();
    return page.check;
  };
  const box = el("details", null, "hc-details visit-residuals", el("summary", "薬ごとに残薬を数える"));
  box.ontoggle = () => {
    if (!box.open || box.children.length > 1) return;
    const counts = el("div");
    // Share the opening snapshot only. Each save needs a fresh check even if another read is pending.
    const opening = read(0);
    let initialCheck = true, initialRows = true;
    const status = pharmacyPart("残薬の確認結果", current, async () => {
      const page = initialCheck ? opening : read(0);
      initialCheck = false;
      return checkOf(await page);
    }, (check, reload) => {
      const area = el("div", null, "", el("p", "訪問全体　" + RESIDUAL_STATES[check.state], "", {role: "status"}));
      if (check.conflict) area.append(el("p", "薬歴と残薬の確認結果が一致しません。両方を確認してください。", "hc-caution"));
      const state = check.declared === "none" ? "unchecked" : "none";
      if (state === "none" && check.state === "present") return area;
      // Without a separate result for this visit, the draft's mark is the one place to say there are none.
      if (inDraft && !check.version) return area;
      const label = state === "none" ? "残薬なし" : "未確認に戻す";
      area.append(rxPaperForm(label, "residual.check", [], {}, reload, () => {
        if (hasEditors(counts)) return "入力した薬の数量を先に保存してください。";
        return {expected_version: check.version, values: {patient_id: patient, visit_id: visit.visit_id, state}};
      }, [rxPatient(patient), ["訪問", visitWhen(visit)], ["確認結果", RESIDUAL_STATES[state]]]));
      return area;
    });
    const part = pharmacyPart("薬ごとの残薬", current, async () => {
      const items = [];
      while (current()) {
        const pending = initialRows ? opening : read(items.length);
        initialRows = false;
        const page = await pending;
        checkOf(page);
        items.push(...page.items);
        if (!page.more) break;
        if (!page.items.length) throw new Error();
      }
      return items;
    }, items => {
      const saved = el("div"), added = el("div"), entries = new Map(), pending = new Map();
      let updateWarnings;
      const remember = record => {
        const index = items.findIndex(item => item.item_key === record.item_key);
        if (index < 0) items.push(record);
        else items[index] = {...items[index], ...record};
        updateWarnings?.();
        return status.refresh();
      };
      const render = (row, rx = null) => {
        const group = el("div"), reference = el("div");
        if (row.unit_conflict) {
          group.append(el("strong", [row.source_rp && "剤" + row.source_rp, row.drug_name,
            row.unit || "単位未記入"].filter(Boolean).join(" ・ ")));
          residualUnitNotice(group, row, entries);
          return group;
        }
        if (row.item_key) entries.set(row.item_key, group);
        const observe = item => {
          const target = item.item_key ? {item_key: item.item_key, version: item.version, unit: item.unit} :
            {prescription_id: rx.prescription_id, version: rx.version, position: item.rx_position};
          return pharmacyHomeObservations(patient, current, {visit, target});
        };
        let pendingTarget;
        const sync = () => {
          if (!pendingTarget || reference.firstChild?.open || hasEditors(reference)) return;
          const panel = observe(pendingTarget);
          panel.addEventListener("toggle", sync);
          reference.replaceChildren(panel);
          pendingTarget = null;
        };
        const refresh = record => {
          // Never replace an open observation editor or retarget an unsent observation.
          pendingTarget = record;
          pending.delete(row);
          entries.set(record.item_key, group);
          sync();
          return remember(record);
        };
        const recorded = !residualCanCorrect(row);
        const editor = recorded ? residualDescription(row) : inDraft ? residualCount(patient, visit, row, current, refresh) :
          pharmacyPart("残薬の入力欄", current, () => residualForm(patient, () => leaveEditors(counts, part.refresh), row,
            {visit, current, refresh, source: row.item_key ? null : [rx.prescription_id, rx.version, row.rx_position, residualDrugKey(row)]}),
          form => form).box;
        group.append(editor);
        if (!row.item_key) pending.set(row, editor);
        if (recorded) {
          const related = residualRelated(row, current);
          if (related) group.append(related);
        }
        if (row.item_key || row.rx_position) {
          pendingTarget = row;
          sync();
        }
        group.append(reference);
        return group;
      };
      saved.append(...items.map(row => render(row)));
      // A failed prescription read has its own retry. The saved counts and the other editors stay mounted.
      const candidates = pharmacyPart("処方からの残薬候補", current,
        () => residualLatestRx(patient, current, visit.visit_date), latest => {
          const area = el("div", null, "", el("p", residualRxScope(latest), "hc-quiet"));
          const rows = residualDrugRows(visit, latest.record, items).filter(row => !row.item_key);
          const warnings = el("div");
          updateWarnings = (source = residualDrugRows(visit, latest.record, items)) => {
            const notices = source.filter(row => row.unit_conflict);
            for (const [row, editor] of pending) {
              const matches = items.filter(item => residualMayMatch(item, row));
              if (!matches.length) continue;
              // An exact match disappears from the new candidate list. Keep its link in the old position.
              row.conflicting_items = matches;
              if (!notices.some(other => residualDrugKey(other) === residualDrugKey(row))) notices.push(row);
              if (row.unit_conflict) continue;
              row.unit_conflict = true;
              if (!hasEditors(editor)) editor.remove();
              else {
                // Never discard a draft or an open observation when another editor saves the same product.
                for (const control of editor.querySelectorAll("input, button")) control.disabled = true;
                const discard = el("button", "この候補の未保存の入力を破棄", "text-button", {type: "button"});
                discard.onclick = () => leaveEditors(editor, () => {editor.remove(); discard.remove();}, {current});
                editor.after(discard);
              }
            }
            warnings.replaceChildren(...notices.map(row => render(row, latest.record)));
          };
          updateWarnings(rows);
          area.append(warnings, ...rows.filter(row => !row.unit_conflict).map(row => render(row, latest.record)));
          return area;
        });
      const extra = rxPaperAction("候補にない薬を記録", () => {
        const input = pharmacyPart("候補にない薬", current, () =>
          residualForm(patient, () => leaveEditors(counts, part.refresh), {visit_id: visit.visit_id},
            {visit, items, current, free: true, showCandidate: record => {
              if (!entries.has(record.item_key)) {
                added.append(render(record));
                remember(record);
              }
              const group = entries.get(record.item_key);
              const target = group.querySelector('[name="quantity"]') || group;
              if (target === group) group.tabIndex = -1;
              target.focus();
            }, refresh: (record, adopted = false) => {
              added.append(render(record));
              showNotice(adopted ? "保存済みの実測を採用しました。" : "残薬を保存しました。", "done");
              input.refresh();
              return remember(record);
            }}), form => form);
        return input.box;
      });
      return el("div", null, "",
        el("p", "未確認の薬は空欄のままにします。保存済みの未計数の薬は残薬ありに含めます。数えて残っていなければ0を入れ" +
          (inDraft ? "ます。数は下書きと同じく自動で保存します。" : "、薬ごとに保存します。"), "hc-quiet"),
        residualVisitObservations(visit, current), saved, candidates.box, added, extra);
    });
    counts.append(part.box);
    box.append(counts, status.box);
    // The draft's own mark changes the result for the whole visit.
    box.refreshCheck = status.refresh;
  };
  return box;
}
