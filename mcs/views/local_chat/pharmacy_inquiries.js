"use strict";
const INQUIRY_KIND = {proposal: "処方提案", inquiry: "疑義照会"};
const INQUIRY_CATEGORY = {residual: "残薬調整", duplicate: "重複", interaction: "相互作用",
  form: "剤形", support: "服薬支援", other: "その他"};
const INQUIRY_CHANNEL = {"": "選択してください", phone: "電話", fax: "FAX", visit: "訪問", ict: "ICT"};

async function inquiryDraft(patient, reload, row = {}) {
  const [visits, prescriptions] = await Promise.all([rxPaperChoices(patient, true), rxPaperChoices(patient)]);
  // A late edit must not silently detach a reference that fell outside the recent choices.
  if (row.visit_id && !visits[row.visit_id]) visits[row.visit_id] = row.visit_date + "（登録済みの訪問）";
  if (row.prescription_id && !row.target_voided_at && !prescriptions[row.prescription_id]) prescriptions[row.prescription_id] = "登録済みの対象処方";
  const form = rxPaperForm("下書きを保存", "inquiry.save", [
    ["kind", "種類（必須）", "select", {"": "選択してください", ...INQUIRY_KIND}],
    ["category", "区分（必須）", "select", {"": "選択してください", ...INQUIRY_CATEGORY}],
    ["visit_id", "訪問", "select", visits], ["prescription_id", "対象処方", "select", prescriptions],
    ["target_drug", "対象薬剤"], ["content", "内容（必須）", "textarea"],
    ["rationale", "検討内容と薬学的根拠", "textarea"], ["to_whom", "相手の医師"],
    ["channel", "伝達方法", "select", INQUIRY_CHANNEL]
  ], row.target_voided_at ? {...row, prescription_id: ""} : row, reload, values => ({...(row.inquiry_id ? {id: row.inquiry_id, expected_version: row.version} : {}),
    values: {...values, residual_item_key: row.residual_item_key ?? null, patient_id: patient, visit_id: Number(values.visit_id) || null,
      prescription_id: Number(values.prescription_id) || null}}), [rxPatient(patient)], {
      draft: [patient, row.inquiry_id ?? "create", row.version ?? 0, row.visit_id ?? null, row.residual_item_key ?? null,
        row.prescription_id ?? null, row.target_version ?? null]});
  paperDrugSearch(form.querySelector('[name="target_drug"]'));
  return form;
}

function paperDrugSearch(drug, selected) {
  const search = el("button", "薬剤を検索", "button", {type: "button"});
  const options = el("div", null, "", {role: "status"});
  drug.parentNode.after(el("div", null, "", search, options));
  drug.addEventListener("input", () => options.replaceChildren());
  search.onclick = async () => {
    const q = drug.value.trim();
    if (!q) {drug.focus(); return;}
    search.disabled = true;
    try {
      const data = await api("hc/pharmacy/drug-search", {q});
      if (q !== drug.value.trim()) return;
      options.replaceChildren(el("p", rxDrugCount(data)));
      for (const item of data.items) {
        const choice = rxDrugChoice(item, null, data.items);
        choice.onclick = () => {drug.value = item.name; rxNotify(drug, {byStaff: true}); selected?.(item); drug.focus();};
        options.append(choice);
      }
    } catch {
      options.textContent = "候補を読み込めませんでした。薬剤名を直接入力できます。";
    } finally {search.disabled = false;}
  };
}

// Naming the recipient also leaves the contact record, so the same call is not entered twice (#655).
function inquirySend(row, label, reload, context) {
  return rxPaperAction(label, async () => {
    const data = contactsEnabled() ? await readContacts(row.patient_id).catch(() => null) : {recipients: []};
    const recipients = data?.recipients || [], spec = [["sent_at", "実施日時（必須）", "datetime-local"]];
    if (recipients.length) spec.push(["contact", "連絡の記録に残す相手", "select", {"": "残さない", ...contactChoices(recipients)}]);
    return rxPaperForm(label, "inquiry.send", spec, {sent_at: rxReceivedNow()}, reload, ({sent_at, contact}) => {
      const chosen = recipients.find(person => contactKey(person) === contact);
      return {id: row.inquiry_id, expected_version: row.version, sent_at,
        ...(row.prescription_id ? {prescription_version: row.target_version} : {}),
        ...(chosen ? {contact: {recipient_kind: chosen.kind, recipient_id: chosen.id}} : {})};
    }, data ? context : [...context, ["連絡の記録", "相手を読み込めなかったため、残しません。"]], {
      draft: [row.patient_id, row.inquiry_id, row.version, row.target_version ?? null], clock: "sent_at",
      failure: error => error.fields?.includes("sent_at") ? "実施日時を確かめてください。連絡の記録に残すときは、先の日時を使えません。" : error.message});
  });
}


const RX_ZERO_OUTCOME = {not_dispensed: "今回は交付なし", removed: "処方から外れた"};
const RX_ZERO_ROLE = {continue: "継続予定あり", temporary: "一時的な調整", bridge: "次回までのつなぎ", not_continue: "継続しない"};
const RX_ZERO_PREPARE_STATE = {
  not_answered: "回答を記録すると、残薬による非交付の理由をここで確かめられます。",
  source_unlinked: "元の処方が照会に結び付いていないため、理由はここでは記録できません。",
  series_mismatch: "同じ処方元の後の処方を選んだときだけ、元の薬へ結んで記録できます。",
  source_version_unavailable: "元の処方の当時の版を照合できません。画面を更新して確認してください。",
  line_positions_unavailable: "元の処方行の位置を照合できません。別の薬へ理由を写さず、照会へ戻って確認してください。",
  target_unclear: "回答と反映範囲から元の薬を一意に結べません。断定せず、同じ照会で範囲を確認してください。",
  ambiguous_target: "同じ名前や規格の薬があり、元の行を一意に結べません。別の薬へ理由を写さず、同じ照会で確認してください。",
  drug_mismatch: "対象薬の記載が元の処方行と一致しません。同じ照会で対象を確認してください。",
  unspecific_scope: "回答範囲が不明確です。断定せず、同じ照会で範囲を確認してください。",
  invalid_scope: "反映範囲を元の処方行へ照合できません。同じ照会で範囲を確認してください。"
};

function rxZeroLineDose(line) {
  try {
    const text = rxDose(line);
    if (text) return text;
  } catch {}
  const dose = line?.dosage || {};
  return [dose.amount && dose.unit ? dose.amount + dose.unit : "", dose.potency === "2" ? "（力価）" : ""].join("");
}

function rxZeroExistingFacts(item) {
  return [item.cancelled_at ? "取消済み" : "記録済み", RX_ZERO_OUTCOME[item.outcome] || item.outcome,
    RX_ZERO_ROLE[item.role] || item.role, item.reason,
    item.source_prescription_version && `元の処方 第${item.source_prescription_version}版・${item.source_position}行目`,
    `記録の版 第${item.version}版`].filter(Boolean).join("　");
}

function rxZeroCancel(item, reload, context) {
  return rxPaperAction("非交付理由の記録を取り消す", async () => {
    const key = newRequestKey();
    if (!key) return el("p", "取消しに必要な識別子を作れません。画面を開き直してください。", "hc-caution");
    const requestKey = Date.now() + "-" + key;
    return rxPaperForm("非交付理由の記録を取り消す", "zero-dispense.cancel", [
      ["reason", "取消理由（任意）", "textarea"]
    ], {}, reload, values => ({id: item.adjustment_id, expected_version: item.version, reason: values.reason,
      request_key: requestKey}), [...context, ["対象", rxZeroExistingFacts(item)]], {
      verify: record => record?.adjustment_id === item.adjustment_id && !!record.cancelled_at});
  });
}

function rxZeroDispenseHistory(row, owner, reload, context, editable) {
  if (row.category !== "residual" || !["reflected", "partial"].includes(row.status)) return null;
  return pharmacyReadPanel(row.patient_id, "残薬による非交付の記録", async (_reload, valid, _summary, original) => {
    const data = await original("hc/pharmacy/zero-dispense-adjustments", {inquiry: row.inquiry_id});
    if (!valid() || data.more || !Array.isArray(data.items) ||
        data.items.some(item => item?.patient_id !== row.patient_id || item.inquiry_id !== row.inquiry_id ||
          !Number.isSafeInteger(item.adjustment_id) || item.adjustment_id < 1)) {
      return el("p", "非交付の記録を照合できません。画面を更新してください。", "hc-caution");
    }
    const box = el("div", null, "rx-zero-history");
    if (!data.items.length) {
      box.append(el("p", "この照会に結んだ非交付の明示記録はありません。", "hc-quiet"));
      return box;
    }
    const seen = new Set();
    for (const item of data.items) {
      if (seen.has(item.adjustment_id)) continue;
      seen.add(item.adjustment_id);
      const card = el("section", null, "rx-zero-history-entry", el("p", rxZeroExistingFacts(item)));
      if (item.cancelled_at) card.append(el("p", "取消理由　" + (item.cancel_reason || "未記入"), "hc-quiet"));
      else if (editable) {
        const control = rxZeroCancel(item, reload, context);
        card.append(restrictToActor(control, () => hc.resident && rxProfession()));
      }
      box.append(card);
    }
    return box;
  }, {current: () => owner.open && owner.isConnected, className: "review-evidence rx-zero-history-panel"});
}

function rxZeroDispensePanel(row, inputs, papers, versions) {
  const box = el("section", null, "rx-zero-dispense");
  const note = el("p", "", "hc-quiet", {role: "status"});
  const content = el("div", null, "rx-zero-content");
  box.append(el("h4", "残薬による非交付の理由（任意）"), note, content);
  if (row.category !== "residual") {
    box.hidden = true;
    return {node: box, collect: () => [], reviewFields: () => []};
  }
  const currentScope = rxPaperReadGuard();
  const selections = new Map(), fields = new Map();
  let data = null, readKey = "", turn = 0, timer = null;
  const selectionKey = candidate => [data.source_prescription_id, data.source_prescription_version,
    candidate.source_position, candidate.source_digest].join(":");
  const adjustmentFor = candidate => data?.existing?.find(item =>
    item.prescription_id === data.prescription_id && item.prescription_version === data.prescription_version &&
    item.source_prescription_id === data.source_prescription_id &&
    item.source_prescription_version === data.source_prescription_version &&
    item.source_position === candidate.source_position);
  const validDigest = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  const validData = value => value?.patient_id === row.patient_id && value.inquiry_id === row.inquiry_id &&
    value.inquiry_version === row.version && Number.isSafeInteger(value.prescription_id) &&
    (value.available !== true || Number.isSafeInteger(value.source_prescription_id) &&
    Number.isSafeInteger(value.source_prescription_version)) && value.prescription_version === versions.get(value.prescription_id) && Array.isArray(value.candidates) &&
    value.candidates.every(candidate => Number.isSafeInteger(candidate.source_position) && candidate.source_position > 0 &&
      validDigest(candidate.source_digest) && candidate.line && typeof candidate.line === "object") &&
    Array.isArray(value.existing) && value.existing.every(item => Number.isSafeInteger(item.adjustment_id) &&
      item.patient_id === row.patient_id && !item.cancelled_at);
  function stateText(reason) {
    if (!row.target_drug?.trim() && !inputs.scope.value.trim()) {
      return "手帳に明細なし。残薬のため交付なしは自動選択されていません。元の薬が確かめられる場合だけ明示して記録してください。";
    }
    return RX_ZERO_PREPARE_STATE[reason] || "元の薬を一意に結べません。断定せず、同じ照会で確認してください。";
  }
  function updateSelection(key, patch) {
    selections.set(key, {...selections.get(key), ...patch});
  }
  function inputCard(candidate, editable) {
    const key = selectionKey(candidate), line = candidate.line || {};
    const existing = adjustmentFor(candidate);
    const card = el("section", null, "rx-zero-candidate");
    const drug = [line.drug_name || "薬名未確認", rxZeroLineDose(line)].filter(Boolean).join("　");
    card.append(el("h5", `${candidate.source_position}行目　${drug}`),
      el("p", `元の処方　${data.source_issued_on}　${[data.source_institution, data.source_department].filter(Boolean).join(" ")}　第${data.source_prescription_version}版`),
      el("p", "当時の用法　" + (candidate.line_text || "確認できません"), "hc-note"));
    if (existing) {
      card.append(el("p", rxZeroExistingFacts(existing), "hc-quiet"));
      return card;
    }
    if (!editable) {
      card.append(el("p", "理由の確定は薬剤師が行います。対象の引継ぎだけを確認してください。", "hc-caution"));
      return card;
    }
    const prior = selections.get(key) || {};
    const check = el("input", null, "", {type: "checkbox", name: "zero_record_" + candidate.source_position});
    check.checked = prior.checked === true;
    const outcome = el("select", null, "", {name: "zero_outcome_" + candidate.source_position},
      el("option", "選択してください", "", {value: ""}),
      ...Object.entries(RX_ZERO_OUTCOME).map(([value, label]) => el("option", label, "", {value})));
    outcome.value = prior.outcome || "";
    const role = el("select", null, "", {name: "zero_role_" + candidate.source_position},
      el("option", "選択してください", "", {value: ""}),
      ...Object.entries(RX_ZERO_ROLE).map(([value, label]) => el("option", label, "", {value})));
    role.value = prior.role || "";
    const reason = el("textarea", null, "", {name: "zero_reason_" + candidate.source_position, rows: 2, maxLength: 200});
    reason.value = prior.reason || "";
    const sync = () => {
      const selected = check.checked;
      for (const control of [outcome, role, reason]) control.disabled = !selected;
      updateSelection(key, {checked: selected, outcome: outcome.value, role: role.value, reason: reason.value});
    };
    for (const control of [check, outcome, role, reason]) control.addEventListener("input", sync);
    sync();
    fields.set(key, {check, outcome, role, reason});
    card.append(el("label", null, "hc-check rx-zero-choice", check,
        el("span", "この薬について残薬による非交付の理由を記録する")),
      el("div", null, "rx-zero-fields",
        rxLabeled("非交付の扱い（必須）", outcome), rxLabeled("継続予定（必須）", role),
        rxLabeled("理由（必須・200字まで）", reason)));
    return card;
  }
  function renderData() {
    content.replaceChildren();
    fields.clear();
    const id = data.prescription_id, target = papers.get(id);
    if (target?.patient_id === row.patient_id && target.prescription_id === id && target.version === data.prescription_version) {
      const current = el("section", null, "rx-zero-target", el("h5", "今回の処方"), rxSheetEntry(target, true));
      content.append(current);
    }
    const range = data.reflected_scope || data.target_drug;
    if (range) content.append(el("p", "回答済み範囲　" + range, "hc-quiet"));
    const pharmacist = hc.resident && rxProfession();
    for (const candidate of data.candidates) content.append(inputCard(candidate, pharmacist));
    const others = (data.existing || []).filter(item => !data.candidates.some(candidate => adjustmentFor(candidate)?.adjustment_id === item.adjustment_id));
    for (const item of others) content.append(el("p", "この照会には別の行に記録済みです。重複して入力しないでください。　" + rxZeroExistingFacts(item), "hc-caution"));
    note.textContent = data.candidates.length ? "元の薬を確かめた場合だけ選択してください。何も選ばなければ非交付の記録は作られません。" :
      "反映範囲に結べる元の薬はありません。";
  }
  function renderIdle(text = "") {
    data = null;
    readKey = "";
    content.replaceChildren();
    fields.clear();
    note.textContent = text;
  }
  async function update() {
    const status = inputs.status.value, id = Number(inputs.prescription.value) || null;
    const scope = inputs.scope.value.trim();
    box.hidden = !["reflected", "partial"].includes(status);
    if (!["reflected", "partial"].includes(status)) return;
    if (!id || !Number.isSafeInteger(versions.get(id))) return renderIdle("反映した処方を選ぶと、元の薬と今回の処方をここで照合できます。");
    if (status === "partial" && !scope) return renderIdle("一部反映の範囲を入力すると、元の薬を照合できます。手帳の欠落だけでは交付なしを選びません。");
    const key = JSON.stringify([id, versions.get(id), scope]);
    if (key === readKey && data) return;
    const reading = ++turn;
    readKey = key;
    note.textContent = "元の薬と今回の処方を照合しています…";
    content.replaceChildren();
    try {
      const result = await api("hc/pharmacy/zero-dispense-adjustments", {patient: row.patient_id, part: "prepare",
        inquiry: row.inquiry_id, inquiry_version: row.version, prescription: id, prescription_version: versions.get(id),
        reflected_scope: scope});
      if (reading !== turn || key !== readKey || !box.isConnected || !currentScope()) return;
      if (!validData(result)) throw new Error("照合結果を確認できませんでした。");
      data = result;
      if (!result.available) return renderIdle(stateText(result.reason));
      renderData();
    } catch (error) {
      if (reading !== turn || !box.isConnected || !currentScope()) return;
      renderIdle("元の薬を照合できませんでした。変更は保存せず、同じ照会で確認してください。" + (error?.message ? error.message : ""));
    }
  }
  const updateSoon = () => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(update, 250);
  };
  for (const input of [inputs.status, inputs.prescription]) {
    input.addEventListener("input", update);
    input.addEventListener("change", update);
  }
  inputs.scope.addEventListener("input", updateSoon);
  inputs.scope.addEventListener("change", update);
  function collect() {
    if (!hc.resident || !rxProfession() || !data?.available) return [];
    if (Number(inputs.prescription.value) !== data.prescription_id || inputs.scope.value.trim() !== (data.reflected_scope || "")) {
      inputs.scope.focus();
      return "対象薬か反映範囲が変わりました。理由を別の薬へ写さないため、対象を照合し直してください。";
    }
    const items = [], stale = [];
    for (const candidate of data.candidates) {
      const key = selectionKey(candidate), state = selections.get(key), existing = adjustmentFor(candidate);
      if (!state?.checked || existing) continue;
      const missing = !RX_ZERO_OUTCOME[state.outcome] || !RX_ZERO_ROLE[state.role] || !String(state.reason || "").trim();
      if (missing) {
        const target = fields.get(key);
        (!RX_ZERO_OUTCOME[state.outcome] ? target?.outcome : !RX_ZERO_ROLE[state.role] ? target?.role : target?.reason)?.focus();
        return "残薬による非交付の扱い・継続予定・理由を入力してください。";
      }
      items.push({source_prescription_id: data.source_prescription_id,
        source_prescription_version: data.source_prescription_version,
        source_position: candidate.source_position, source_digest: candidate.source_digest,
        category: "residual", outcome: state.outcome, scope: "linked", role: state.role,
        reason: String(state.reason).trim()});
    }
    for (const [key, state] of selections) {
      if (!state?.checked) continue;
      if (!data.candidates.some(candidate => selectionKey(candidate) === key)) stale.push(key);
    }
    if (stale.length) {
      inputs.scope.focus();
      return "対象薬か反映範囲が変わりました。理由を別の薬へ写さないため、対象を照合し直してください。";
    }
    return items;
  }
  function reviewFields() {
    const items = collect();
    if (!Array.isArray(items)) return [];
    return items.map(item => {
      const candidate = data.candidates.find(row => row.source_position === item.source_position);
      const drug = candidate?.line?.drug_name || item.source_position + "行目";
      return [`非交付の理由（${item.source_position}行目 ${drug}）`,
        [RX_ZERO_OUTCOME[item.outcome], RX_ZERO_ROLE[item.role], item.reason].filter(Boolean).join("　")];
    });
  }
  update();
  return {node: box, collect, reviewFields};
}

async function inquiryResolution(row, reload, context) {
  const versions = new Map(), papers = new Map();
  const prescriptions = await rxPaperChoices(row.patient_id, false, (choices, rx, label) => {
    versions.set(rx.prescription_id, rx.version);
    papers.set(rx.prescription_id, rx);
    choices[rx.prescription_id] = label + " ・ 第" + rx.version + "版";
  });
  let zero = null;
  const form = rxPaperForm("結果を確定", "inquiry.resolve", [
    ["status", "結果（必須）", "select", {"": "選択してください", reflected: "反映", partial: "一部反映", rejected: "不採用"}],
    ["reflected_prescription_id", "反映・一部反映の場合の処方", "select", prescriptions],
    ["reflected_scope", "反映範囲（一部反映では必須）", "textarea"]
  ], {}, reload, values => {
    const id = Number(values.reflected_prescription_id) || null;
    if (values.status === "rejected" ? id || values.reflected_scope : !id) return "反映・一部反映の場合だけ、反映した処方を選択してください。";
    if (values.status === "partial" && !values.reflected_scope.trim()) return "反映した範囲を入力してください。";
    if (id && !Number.isSafeInteger(versions.get(id))) return "反映する処方の版を確認できません。画面を更新してください。";
    const adjustments = zero?.collect() || [];
    if (typeof adjustments === "string") return adjustments;
    return {id: row.inquiry_id, expected_version: row.version, ...values, reflected_prescription_id: id,
      ...(id ? {prescription_version: versions.get(id)} : {}),
      ...(adjustments.length ? {zero_dispense_adjustments: adjustments} : {})};
  }, [...context, ["回答", row.answer], ["回答の根拠", row.answer_source]], {
    reviewInputs: () => zero?.reviewFields() || []});
  const inputs = {
    status: form.querySelector('[name="status"]'),
    prescription: form.querySelector('[name="reflected_prescription_id"]'),
    scope: form.querySelector('[name="reflected_scope"]')
  };
  zero = rxZeroDispensePanel(row, inputs, papers, versions);
  form.querySelector(".work-fields").append(zero.node);
  return form;
}

function inquiryPrescription(row, id, label, owner, reflected) {
  const sent = !reflected && Boolean(row.sent_at);
  const version = reflected ? row.current_version : sent ? row.sent_prescription_version : row.target_version;
  return pharmacyReadPanel(row.patient_id, label, async (_reload, valid, _summary, original) => {
    const current = rxPaperReadGuard();
    const [inquiries, prescriptions] = await Promise.all([
      original("hc/pharmacy/inquiries", {id: row.inquiry_id, ...(sent ? {part: "sent-prescription"} : {})}),
      sent ? null : original("hc/pharmacy/prescriptions", {id})
    ]);
    const latest = inquiries.items[0], rx = sent ? latest?.sent_prescription : prescriptions.items[0];
    if (!current() || !valid() || inquiries.items.length !== 1 || latest?.patient_id !== row.patient_id ||
        latest.inquiry_id !== row.inquiry_id || latest.version !== row.version ||
        (reflected ? latest.reflected_prescription_id : latest.prescription_id) !== id)
      return el("p", "提案・照会と処方を照合できません。画面を更新してください。", "state-note");
    if ((reflected ? latest.reflected_wrong_patient : latest.target_wrong_patient) || rx?.void_kind === "wrong_patient")
      return el("p", "患者の取り違えで取り消した処方のため、内容を表示できません。", "hc-caution");
    if ((sent ? latest.sent_prescription_version !== version || latest.target_current_version !== row.target_current_version :
          prescriptions.items.length !== 1) || rx?.patient_id !== row.patient_id || rx.prescription_id !== id ||
        !Number.isSafeInteger(version) || rx.version !== version)
      return el("p", "提案・照会と処方を照合できません。画面を更新してください。", "state-note");
    if (rx.voided_at) return el("p", "この処方は取消済みです。", "state-note");
    return el("div", null, "", el("p", "対象薬　" + row.target_drug), rxSheetEntry(rx, true));
  }, {current: () => owner.open && owner.isConnected});
}

function inquiryEntry(row, reload, {readOnly = false} = {}) {
  const kind = INQUIRY_KIND[row.kind], state = inquiryState(row);
  const target = row.target_wrong_patient ? "患者の取り違えで対象処方を取消済み" : row.target_voided_at && "対象処方は取消済み";
  const change = row.reflected_wrong_patient ? "患者の取り違えで反映先の処方を取消済み" :
    row.reflected_voided_at ? "反映先の処方は取消済み" :
    row.content_changed ? "反映後に処方の内容が変わりました" : "";
  const summary = el("summary", [kind, row.target_drug, state, change, target, row.sent_at?.slice(0, 10),
    row.answered_at && "回答 " + row.answered_at.slice(0, 10)].filter(Boolean).join("・"));
  summary.style.minHeight = "44px";
  const node = el("details", null, "rx-record", summary);
  const facts = el("div", null, "rx-inquiry-facts", el("p", `${kind} ${row.inquiry_id} ・ 第${row.version}版`, "hc-quiet"));
  const context = [rxPatient(row.patient_id), [kind, row.content], ["根拠", row.rationale],
    ["相手", row.to_whom], ["伝達方法", INQUIRY_CHANNEL[row.channel] || "未記入"]];
  const recorded = ["partial", "reflected", "rejected"].includes(row.status);
  const resolved = recorded && (row.status === "rejected" || row.reflected_version) && row.resolved_at;
  const at = time => time?.replace("T", " ");
  const resultTime = resolved ? fmt(resolved, {year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit"}).replaceAll("/", "-") : "時刻未確認";
  for (const [name, value] of [[kind + "日時", at(row.sent_at)], ...context.slice(1),
    ["区分", INQUIRY_CATEGORY[row.category]], ["訪問", row.visit_date], ["実施者", row.sender],
    ["回答日時", at(row.answered_at)], ["回答", row.answer], ["回答の根拠", row.answer_source],
    ["結果確定（" + state + "）", recorded && resultTime],
    ["反映範囲", row.reflected_scope], ["訂正・取消理由", row.reason]]) {
    if (value) facts.append(el("p", name + "　" + value));
  }
  if (row.prescription_id && row.sent_at && !row.target_wrong_patient) {
    const sent = row.sent_prescription_version ? "伝達時は第" + row.sent_prescription_version + "版" : "伝達時の版は未確認";
    const current = row.target_current_version ? "現在は第" + row.target_current_version + "版" : "現在の版は未確認";
    facts.append(el("p", `対象の処方 ・ ${sent} ・ ${current}`));
  }
  if (row.reflected_prescription_id && !row.reflected_wrong_patient) {
    const current = row.current_version ? "現在は第" + row.current_version + "版" : "現在の版は未確認";
    const then = row.reflected_version ? "反映時は第" + row.reflected_version + "版" : "反映時の版は未確認";
    facts.append(el("p", `反映先の処方 ・ ${then} ・ ${current}`));
  }
  const compare = el("div", null, "rx-inquiry-compare", facts);
  node.append(compare);
  const zeroHistory = rxZeroDispenseHistory(row, node, reload, context, !readOnly);
  if (zeroHistory) compare.append(zeroHistory);
  if (readOnly) return node;
  const panels = [];
  const distinct = row.prescription_id !== row.reflected_prescription_id || row.sent_prescription_version !== row.current_version;
  if (row.prescription_id && !row.target_wrong_patient && distinct && (!row.sent_at || row.sent_prescription_version))
    panels.push(inquiryPrescription(row, row.prescription_id, row.sent_at ? "伝達時の対象処方を開く" : "対象の処方を開く", node, false));
  if (row.reflected_prescription_id && !row.reflected_wrong_patient) panels.push(inquiryPrescription(row, row.reflected_prescription_id,
    row.current_version !== row.reflected_version ? "反映先の現在の処方を開く" : "反映した処方を開く", node, true));
  if (panels.length) {
    compare.append(el("div", null, "rx-inquiry-sources", panels));
    node.ontoggle = () => {if (!node.open) for (const panel of panels) panel.refreshActorRead();};
  }
  node.append(...removalHistory(row));
  if (row.channel === "ict" && row.answered_at) node.append(inquiryReplyEvidence(row));
  const base = {id: row.inquiry_id, expected_version: row.version};
  const clinical = control => restrictToActor(control, () => hc.resident && rxProfession());
  const action = (label, op, spec, defaults = {}, options) => {
    const control = rxPaperAction(label, () =>
      rxPaperForm(label, "inquiry." + op, spec, defaults, reload, values => ({...base, ...values}), context,
        {...options, draft: [row.patient_id, base.id, base.expected_version, "manual"], clock: op === "answer" && !row.answered_at ? "answered_at" : null}));
    node.append(op === "withdraw" && row.status === "sent" ? clinical(control) : control);
  };
  if (row.status === "draft") {
    node.append(rxPaperAction("下書きを直す", () => inquiryDraft(row.patient_id, reload, row)));
    if (row.target_voided_at) node.append(el("p", "下書きで対象処方の選択を見直してください。"));
    else if (row.rationale && row.to_whom && row.channel) {
      node.append(clinical(inquirySend(row, kind + "の実施を記録", reload, context)));
    } else node.append(el("p", "実施の記録には、根拠・相手の医師・伝達方法を入力してください。"));
  }
  if (row.status === "sent") {
    const spec = [["answered_at", "回答日時（必須）", "datetime-local"], ["answer", "回答要点（必須）", "textarea"],
      ["answer_source", "回答者・確認方法（必須）"]];
    if (row.answered_at) {
      const preview = values => [["answered_at", "回答日時"], ["answer", "回答要点"], ["answer_source", "回答者・確認方法"]]
        .filter(([key]) => values[key] !== row[key])
        .map(([key, name]) => [name + "の訂正", row[key] + " → " + values[key]]);
      spec.push(["reason", "訂正理由（必須）"]);
      action("回答を訂正", "answer", spec, {...row, reason: ""}, {preview});
    } else action("回答を記録", "answer", spec, {...row, answered_at: rxReceivedNow()});
    if (!row.answered_at && row.channel === "ict") {
      const showSaved = (saved, notice) => {
        if (!node.isConnected || hasEditors(node)) return false;
        const next = inquiryEntry(saved, reload), heading = next.querySelector("summary");
        next.open = node.open;
        heading.after(notice);
        const focused = node.contains(document.activeElement);
        node.after(next);
        node.remove();
        if (focused) heading.focus({preventScroll: true});
        return true;
      };
      node.append(inquiryReplyPicker(row, reload, context, spec, showSaved));
    }
    if (row.answered_at) node.append(clinical(rxPaperAction("結果を確定", () => inquiryResolution(row, reload, context))));
  }
  if (contactsEnabled() && canWriteNonclinical() && ["draft", "sent"].includes(row.status)) {
    node.append(rxPaperAction("伝える文面を作る", () =>
      contactTextPanel(row.patient_id, "pharmacy.proposal", {drug: row.target_drug, proposal: row.content}, row.inquiry_id, row.version, row.visit_id)));
  }
  if (["draft", "sent"].includes(row.status)) action("記録を取り消す", "withdraw", [["reason", "取消理由（必須）"]]);
  if (row.kind === "proposal" && row.sent_at) node.append(proposalOutcomes(row));
  return node;
}

function pharmacyInquiries(patient, current) {
  return rxPaperList("提案・照会", "inquiries", patient, current, inquiryEntry,
    reload => el("div", null, "", proposalOutcomeList(patient, current), rxPaperAction("下書きを作る", () => inquiryDraft(patient, reload))));
}
pharmacyInquiries.recordOutcomes = record => proposalOutcomes({
  patient_id: record.patient_id, record_id: record.record_id, version: record.version, source_kind: "visit_record"});

function rxInquiryLinks(rx, reference = null) {
  const {patient_id: patient, prescription_id: prescription} = rx;
  const route = "inquiries.of-prescription", id = reference?.id;
  const current = reference?.current || (() => true);
  const matches = row => row?.patient_id === patient &&
    (row.prescription_id === prescription && !row.target_wrong_patient &&
      (row.target_current_version == null || row.target_current_version === rx.version) ||
     row.reflected_prescription_id === prescription && !row.reflected_wrong_patient &&
      (row.current_version == null || row.current_version === rx.version));
  if (id != null) {
    const original = rx.reconciliation.basis.inquiries?.items?.filter(row => row.inquiry_id === id);
    // A course decision can cite a residual proposal. A prior inquiry still requires an inquiry.
    const label = reference.course ? "提案・照会" : "照会";
    return pharmacyEvidence(label + id + "の内容を開く", async () => {
      if (!current() || original?.length !== 1 || !Number.isSafeInteger(original[0].version)) return null;
      const {items} = await api("hc/pharmacy/" + route, {patient, prescription, id});
      const item = items?.length === 1 && items[0];
      if (!current() || !matches(item) || item.inquiry_id !== id || original[0].version !== item.version) return null;
      if (item.kind !== "inquiry" && !(reference.course && item.kind === "proposal" && item.category === "residual")) return null;
      const entry = inquiryEntry(item, null, {readOnly: true});
      entry.open = true;
      return entry;
    }, reference.reload);
  }
  const render = row => matches(row) ? inquiryEntry(row, null, {readOnly: true}) :
    el("p", "対象の処方を確認できません。残薬調整を再読み込みしてください。", "hc-caution");
  return rxPaperList("この処方の提案・照会", route, patient, current,
    reference ? render : inquiryEntry, null, {prescription}, rx.inquiry_count);
}

function visitProposals(visit, current, changed) {
  const patient = visit.patient_id;
  return visitPaperSection(visit, current, changed, "処方の提案・疑義照会", "inquiries",
    row => [INQUIRY_KIND[row.kind], row.target_drug, row.content,
      inquiryState(row)].filter(Boolean).join(" ・ "),
    inline => rxPaperForm("下書きを保存", "inquiry.save", [
      ["kind", "種類（必須）", "select", INQUIRY_KIND],
      ["category", "区分（必須）", "select", {"": "選択してください", ...INQUIRY_CATEGORY}],
      ["target_drug", "対象薬剤"], ["content", "内容（必須）", "textarea"], ["rationale", "検討内容と薬学的根拠", "textarea"]
    ], {kind: "proposal"}, changed, values => ({values: {...values, patient_id: patient, visit_id: visit.visit_id}}),
    [rxPatient(patient), ["訪問", visitWhen(visit)]], {draft: [patient, "create", visit.visit_id, visit.version, visit.visit_date], inline: {...inline,
      verify: (row, values) => row.inquiry_id > 0 && row.visit_id === visit.visit_id && row.status === "draft" &&
        row.kind === values.kind && row.content === values.content.trim()}}), true);
}
