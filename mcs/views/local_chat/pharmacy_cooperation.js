"use strict";
// 在宅協力薬局: per-patient enrollment, shared profile, substitute-visit cases, direct contacts and incidents,
// plus the cross-patient screen of open cases, unlinked MCS posts, monthly settlement and the performance report.
// Uses the core's recordForm, registerSection and hcPost; routes live under api/hc/pharmacy/cooperation/.
Object.assign(RECORD_NAMES, {
  "cooperation-enrollment": "在宅協力の制度利用", "cooperation-profile": "在宅協力の患者情報",
  "cooperation-case": "代行案件", "cooperation-contact": "直接連絡", "cooperation-incident": "事故・苦情の記録",
});
const COOP_STATUS = {preparing: "準備中", active: "利用中", suspended: "休止", ended: "終了"};
const COOP_CASE_STATUS = {requested: "依頼中", accepted: "引受け", declined: "辞退", reported: "報告済", settled: "精算済", cancelled: "取消"};
const COOP_SETTLEMENT_STATUS = {unconfirmed: "未確認", confirmed: "確認済", invoiced: "請求済", paid: "支払済"};
const COOP_URGENCY = {unknown: "不明", low: "低", medium: "中", high: "高"};
const COOP_TRISTATE = {unknown: "不明", yes: "あり", no: "なし"};
const COOP_INSURANCE = {unknown: "不明", medical: "医療保険", care: "介護保険"};
const COOP_SERVICE_CATEGORY = {unknown: "未確認", regular_medical_1: "定期・医療1", regular_medical_2: "定期・医療2〜9人", regular_medical_3: "定期・医療その他",
  regular_care_1: "定期・介護1", regular_care_2: "定期・介護2〜9人", regular_care_3: "定期・介護その他",
  emergency_1: "緊急1", emergency_2: "緊急2", nonbillable: "算定できない"};
const COOP_TIME_BAND = {unknown: "未確認", none: "加算なし・日中", night: "夜間", holiday: "休日", midnight: "深夜"};
const COOP_CALLER = {unknown: "不明", patient: "本人", family: "家族", nursing: "訪問看護", doctor: "医師", other: "その他"};
const COOP_CONTACT_RESPONSE = {unknown: "不明", advice: "助言のみ", doctor_guidance: "主治医へ連絡するよう案内", substitute_visit: "代行訪問を実施", other: "その他"};
const COOP_INCIDENT_KIND = {near_miss: "ヒヤリハット", accident: "事故", complaint: "苦情", privacy: "個人情報の誤送信・漏洩"};
const COOP_INCIDENT_SCENE = {other: "その他", request: "依頼・受付", visit: "訪問・指導", dispensing: "調剤・交付", mcs: "MCS共有", billing: "報告・請求"};
const COOP_INCIDENT_IMPACT = {unknown: "不明", none: "なし", minor: "軽微", treatment_required: "治療を要した"};
const COOP_EXPLANATION = {unnecessary: "不要", done: "済", pending: "未"};
const COOP_REPORT_STATE = {draft: "下書き", reported: "報告済"};
const COOP_EVENT_KIND = {plan_share: "計画共有", request: "依頼", availability: "可否回答", report: "訪問報告",
  plan_change: "変更共有", urgent: "急変連絡", settlement_confirmation: "精算確認", direct_contact: "直接連絡", termination: "連携終了"};
const COOP_ENROLLMENT_FORM = [
  ["status", "制度の利用状態", "select", COOP_STATUS], ["contracted", "患者との契約", "checkbox", false], ["contracted_on", "契約日", "date"],
  ["patient_explained", "患者・家族への説明と事前同意", "checkbox", false],
  ["professions_explained", "関係職種への説明", "checkbox", false],
  ["professions_explained_detail", "説明した職種"],
  ["initial_document_delivered", "協力薬局の初回文書を交付", "checkbox", false],
  ["initial_document_delivered_on", "初回文書の交付日", "date"],
  ["ended_on", "連携終了日", "date"], ["end_reason", "終了理由"],
  ["backup_pharmacy_name", "協力薬局"], ["note", "メモ", "textarea"]];
const COOP_CASE_FORM = [
  ["status", "状態", "select", COOP_CASE_STATUS], ["requested_at", "依頼日時"], ["needed_by", "希望日時"],
  ["reason", "依頼理由", "textarea"], ["request_details", "依頼内容", "textarea"],
  ["visitor_name", "訪問者"], ["planned_visit_at", "訪問予定・実施日時"], ["reported_at", "報告日時"],
  ["report_summary", "報告要約", "textarea"], ["urgency", "緊急性", "select", COOP_URGENCY],
  ["settlement_month", "精算月", "month"],
  ["service_category", "算定区分", "select", COOP_SERVICE_CATEGORY], ["time_band", "時間帯", "select", COOP_TIME_BAND],
  ["physician_requested", "主治医の求め", "select", COOP_TRISTATE], ["physician_name", "求めのあった医師"],
  ["physician_requested_at", "連絡時刻"], ["nonbillable_reason", "算定できない理由"],
  ["base_amount", "10割相当額（円）", "number"],
  ["transport_amount", "交通費（円）", "number"], ["rate_percent", "精算率（%）", "number"],
  ["settlement_status", "精算状態", "select", COOP_SETTLEMENT_STATUS], ["note", "メモ", "textarea"]];
const COOP_PROFILE_FORM = [
  ["management_no", "管理番号"], ["shared_address", "共有された住所"], ["shared_contact", "共有された連絡先"], ["emergency_contact", "緊急連絡先"],
  ["insurance_type", "保険区分", "select", COOP_INSURANCE], ["care_level", "要介護度"],
  ["primary_doctor_name", "主治医"], ["primary_doctor_institution", "医療機関"], ["primary_doctor_after_hours", "主治医の夜間・休日連絡方法", "textarea"],
  ["nursing_contact", "訪問看護"], ["caremanager_contact", "ケアマネジャー"], ["other_professions_contact", "その他関係職種"],
  ["visit_frequency", "訪問頻度"], ["plan_summary", "薬学的管理指導計画", "textarea"], ["medication_history_summary", "薬剤服用歴の要点", "textarea"],
  ["medication_management_note", "服薬管理の注意", "textarea"], ["allergy_side_effect", "アレルギー・副作用歴", "textarea"],
  ["interaction_note", "注意すべき相互作用", "textarea"],
  ["terminal_cancer_or_injectable_narcotics", "末期悪性腫瘍・注射麻薬", "select", COOP_TRISTATE],
  ["medical_narcotics", "医療用麻薬", "select", COOP_TRISTATE], ["narcotics_note", "麻薬の注意点"],
  ["pca", "PCAポンプ等", "select", COOP_TRISTATE], ["sterile", "無菌調剤", "select", COOP_TRISTATE],
  ["visit_caution", "訪問時の注意", "textarea"], ["distance_within_16km", "患家まで16km以内", "select", COOP_TRISTATE]];
const COOP_PROFILE_TRISTATE = ["terminal_cancer_or_injectable_narcotics", "medical_narcotics", "pca", "sterile", "distance_within_16km"];
const COOP_CONTACT_FORM = [
  ["received_at", "受付日時"], ["receiver_name", "受けた者"], ["caller_kind", "連絡してきた方", "select", COOP_CALLER],
  ["caller_detail", "連絡者の詳細"], ["subject", "用件", "textarea"], ["core_contact_result", "基幹薬局への連絡結果", "textarea"],
  ["response_kind", "当薬局の対応", "select", COOP_CONTACT_RESPONSE], ["response_detail", "対応の詳細", "textarea"], ["note", "メモ", "textarea"]];
const COOP_INCIDENT_FORM = [
  ["incident_kind", "種別", "select", COOP_INCIDENT_KIND], ["occurred_at", "発生日時"], ["scene", "発生した場面", "select", COOP_INCIDENT_SCENE],
  ["summary", "内容（事実のみ）", "textarea"], ["patient_impact", "患者への影響", "select", COOP_INCIDENT_IMPACT],
  ["response", "行った対応", "textarea"], ["explanation_state", "主治医・家族への説明", "select", COOP_EXPLANATION],
  ["cause", "原因と考えられること", "textarea"], ["prevention", "再発防止策", "textarea"],
  ["report_state", "報告状態", "select", COOP_REPORT_STATE]];

// Rearranges a flat record specification into meaning groups without changing what is read back or sent.
function coopGroups(spec, groups) {
  return groups.map(([title, keys]) => [title, keys.map(key => {
    const item = spec.find(fieldSpec => fieldSpec[0] === key);
    if (!item) throw new Error(`unknown form field: ${key}`);
    return item;
  })]);
}
const coopTime = value => value ? value.slice(0, 16).replace("T", " ") : "";
const coopYen = value => `${value.toLocaleString()}円`;
// The answers of one save: create/update by id for cases, contacts and incidents; enrollment and profile are kept per patient.
function coopWrite(name, idField, transform = values => values) {
  return (current, values) => current
    ? {op: `pharmacy/cooperation/${name}.update`, body: {id: current[idField], values: transform(values), expected_version: current.version}}
    : {op: `pharmacy/cooperation/${name}.create`, body: {values: transform(values)}};
}
function coopSave(name, patientId, transform = values => values) {
  // These patient singletons start at version 1. Expecting 0 means nobody has registered one yet.
  return (current, values) => ({op: `pharmacy/cooperation/${name}.save`,
    body: {values: {...transform(values), patient_id: patientId}, expected_version: current ? current.version : 0}});
}

function coopCaseValues(values) {
  for (const key of ["base_amount", "transport_amount", "rate_percent"]) {
    if (values[key] === "") values[key] = key === "base_amount" ? null : key === "transport_amount" ? 0 : 150;
    else values[key] = Number(values[key]);
  }
  values.physician_requested = values.physician_requested === "yes" ? 1 : values.physician_requested === "no" ? 0 : null;
  return values;
}
function coopCaseForm(patientId, record, onSaved, prepare = null) {
  const shaped = record ? {...record,
    physician_requested: record.physician_requested == null ? "unknown" : record.physician_requested ? "yes" : "no",
    base_amount: record.base_amount ?? "", transport_amount: record.transport_amount ?? 0, rate_percent: record.rate_percent ?? 150} : null;
  const write = coopWrite("case", "case_id", coopCaseValues);
  const form = recordForm("cooperation-case", COOP_CASE_FORM, shaped, onSaved, {
    fixed: {patient_id: patientId}, createLabel: "代行案件を登録", prepare,
    idField: "case_id", request: (current, values, extra) => {
      // A sibling save can start a new read while recordForm awaits preparation.
      extra.checkReady?.();
      return write(current, values);
    },
    groups: coopGroups(COOP_CASE_FORM, [
      ["依頼", ["status", "requested_at", "needed_by", "urgency", "reason", "request_details"]],
      ["訪問・報告", ["visitor_name", "planned_visit_at", "reported_at", "report_summary"]],
      ["算定区分", ["settlement_month", "service_category", "time_band", "physician_requested", "physician_name", "physician_requested_at", "nonbillable_reason"]],
      ["精算", ["base_amount", "transport_amount", "rate_percent", "settlement_status", "note"]]])});
  const category = form.querySelector('[name="service_category"]'), band = form.querySelector('[name="time_band"]'),
        base = form.querySelector('[name="base_amount"]'), hint = el("p", null, "hc-note"),
        apply = el("button", "提案額を入れる", "text-button");
  apply.type = "button"; apply.hidden = true;
  let suggested = null, suggestionTurn = 0;
  const refreshSuggestion = async () => {
    const turn = ++suggestionTurn;
    suggested = null; apply.hidden = true;
    if (!category.value || category.value === "unknown") {hint.textContent = "算定区分を選ぶと点数表の提案額を表示します。最終額は人が確認します。"; return;}
    const data = await api("hc/pharmacy/cooperation/amount-suggestion", {category: category.value, time_band: band.value}).catch(() => null);
    if (turn !== suggestionTurn || !form.isConnected) return;
    if (!data || data.amount == null) {hint.textContent = "この区分は提案額を自動計算できません。"; return;}
    suggested = data.amount;
    hint.textContent = `点数表の提案額は ${coopYen(suggested)}です。精算条件は未確定のため、入力前に確認してください。`;
    apply.hidden = false;
  };
  apply.onclick = () => {
    if (suggested == null) return;
    base.value = String(suggested);
    base.dispatchEvent(new Event("input", {bubbles: true}));
  };
  category.addEventListener("change", refreshSuggestion); band.addEventListener("change", refreshSuggestion);
  form.append(hint, apply);
  refreshSuggestion();
  return form;
}
// Read once per new enrollment. The office can change its default between patients, even from another screen.
async function fillBackupPharmacy(patientId, input) {
  let touched = false;
  input.addEventListener("input", () => {touched = true;}, {once: true});
  try {
    const data = await pharmacyRegisterSettings(patientId);
    const entry = data?.settings?.["pharmacy.cooperation.default_backup_pharmacy_name"];
    if (!Number.isInteger(entry?.version) || entry.version < 0 || typeof entry.value !== "string") throw new Error();
    // A manual edit, including a deliberate clear, takes precedence over a late reply.
    if (entry.version > 0 && !touched && !input.value) input.value = entry.value;
  } catch (error) {
    if (error.name === "AbortError") return;
    input.after(el("span", "既定の協力薬局名を取得できませんでした。空欄で登録すると事業所の既定値が使われます。",
      "state-note", {role: "status"}));
  }
}
function coopEnrollmentValues(values) {
  if (values.status !== "ended" && (values.ended_on || values.end_reason.trim())) {
    throw new Error("「終了」以外で保存するには、連携終了日と終了理由を確認して、両方を空欄にしてください。");
  }
  return values;
}
function coopEnrollmentForm(patientId, record, onSaved) {
  const form = recordForm("cooperation-enrollment", COOP_ENROLLMENT_FORM, record, onSaved, {
    createLabel: "制度利用を登録", defaults: {backup_pharmacy_name: ""},
    idField: "enrollment_id", request: coopSave("enrollment", patientId, coopEnrollmentValues)});
  if (!record) fillBackupPharmacy(patientId, form.querySelector('[name="backup_pharmacy_name"]'));
  return form;
}
function coopTriStateShape(record) {
  if (!record) return null;
  const shaped = {...record};
  for (const key of COOP_PROFILE_TRISTATE) shaped[key] = record[key] == null ? "unknown" : record[key] ? "yes" : "no";
  return shaped;
}
function coopProfileValues(values) {
  for (const key of COOP_PROFILE_TRISTATE) values[key] = values[key] === "yes" ? 1 : values[key] === "no" ? 0 : null;
  return values;
}
function coopProfileForm(patientId, record, onSaved) {
  return recordForm("cooperation-profile", COOP_PROFILE_FORM, coopTriStateShape(record), onSaved, {
    createLabel: "患者情報を登録", idField: "profile_id", request: coopSave("profile", patientId, coopProfileValues),
    groups: coopGroups(COOP_PROFILE_FORM, [
      ["識別・連絡", ["management_no", "shared_address", "shared_contact", "emergency_contact", "nursing_contact", "caremanager_contact", "other_professions_contact"]],
      ["医療・保険", ["insurance_type", "care_level", "primary_doctor_name", "primary_doctor_institution", "primary_doctor_after_hours", "visit_frequency"]],
      ["服薬・リスク", ["plan_summary", "medication_history_summary", "medication_management_note", "allergy_side_effect", "interaction_note",
        "terminal_cancer_or_injectable_narcotics", "medical_narcotics", "narcotics_note", "pca", "sterile"]],
      ["訪問時", ["visit_caution", "distance_within_16km"]]])});
}
function coopContactForm(patientId, record, onSaved) {
  return recordForm("cooperation-contact", COOP_CONTACT_FORM, record, onSaved,
    {fixed: {patient_id: patientId}, createLabel: "直接連絡を記録", idField: "contact_id", request: coopWrite("contact", "contact_id")});
}
function coopIncidentForm(patientId, record, onSaved) {
  return recordForm("cooperation-incident", COOP_INCIDENT_FORM, record, onSaved,
    {fixed: {patient_id: patientId}, createLabel: "記録する", idField: "incident_id", request: coopWrite("incident", "incident_id")});
}

// A later copy, even from another row, supersedes an outstanding read.
let coopCopyTurn = 0;
async function copyCoopTemplate(button, area, params, label) {
  if (button.disabled) return;
  const turn = ++coopCopyTurn, actor = hc.actor, view = hc.view, patient = hc.patient;
  const current = () => turn === coopCopyTurn && actor === hc.actor && view === hc.view && patient === hc.patient &&
    button.isConnected && !button.closest("[hidden], details:not([open])");
  const incident = params.kind === "incident_report";
  const stale = "報告の対象か内容が変わりました。写していません。画面を更新して確認してください。";
  const read = async () => {
    const doc = await api("hc/pharmacy/cooperation/template", params);
    if (!doc?.text || (incident && (doc.kind !== params.kind || doc.patient_id !== params.patient ||
        doc.incident_id !== params.incident || !Number.isInteger(doc.version) || doc.version !== params.version))) {
      throw new Error(stale);
    }
    return doc.text;
  };
  button.disabled = true;
  area.replaceChildren();
  try {
    const text = await read();
    if (!current()) return;
    if (incident) {
      const accepted = await reviewAction({title: "報告文を写しますか？",
        fields: [rxPatient(params.patient), ["記録番号", String(params.incident)]],
        description: "氏名・住所・生年月日などが文面に残っていないか確認してください。個人を特定できる情報が残っていたら「戻る」を選んでください。",
        controls: [reviewField("写す文面", el("textarea", null, "", {readOnly: true, rows: 12, value: text}))],
        accept: "確認して写す"});
      if (!accepted || !current()) return;
      // The management number or patient details can change without editing this incident.
      if (await read() !== text) throw new Error(stale);
      if (!current()) return;
    }
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      if (!current()) return;
      // Browsers can refuse a write after a read. Offer the same reviewed text for manual selection.
      const field = el("textarea", null, "rx-selectable", {readOnly: true, rows: 6, value: text});
      const close = el("button", "写す文面を閉じる", "text-button", {type: "button"});
      close.onclick = () => {area.replaceChildren(); button.focus();};
      area.append(el("p", "クリップボードに入れられませんでした。枠の文字を選択してコピーしてください。", "state-note", {role: "status"}),
        reviewField("写す文面", field), close);
      field.focus(); field.select();
      return;
    }
    if (!current()) return;
    button.textContent = "写しました";
    setTimeout(() => {button.textContent = label;}, 1600);
  } catch (error) {
    if (current()) area.replaceChildren(el("p", incident && ["not_found", "version_conflict"].includes(error.code)
      ? stale : error.message, "state-note", {role: "alert"}));
  } finally {button.disabled = false;}
}
function coopTemplateButton(label, params) {
  const box = el("span", null, "coop-copy actor-restricted"), button = el("button", label, "text-button"), area = el("div", null, "rx-output coop-copy-output");
  box.refreshActor = () => {++coopCopyTurn; area.replaceChildren(); button.textContent = label;};
  button.type = "button";
  button.onclick = () => copyCoopTemplate(button, area, params, label);
  box.append(button, area);
  return box;
}
function coopChecklist(record) {
  const missing = [];
  if (!record?.contracted && !record?.contracted_on) missing.push("契約");
  if (!record?.patient_explained) missing.push("患者説明");
  if (!record?.professions_explained) missing.push("職種説明");
  // Older responses can include emergency contact deliveries in contact_document_recorded.
  if (!record?.initial_document_delivered && !record?.initial_document_delivered_on) missing.push("初回文書");
  return missing;
}
const coopMissingText = items => `記録が見つかりません（${items.join("・")}）`;
function coopElapsed(row) {
  const started = Date.parse(row.requested_at || "");
  if (!Number.isFinite(started)) return "";
  const hours = Math.max(0, Math.floor((Date.now() - started) / 3600000));
  if (hours >= 48) return `${Math.floor(hours / 24)}日経過`;
  if (hours >= 1) return `${hours}時間経過`;
  return "1時間未満";
}
function coopStateText(row) {
  const base = COOP_CASE_STATUS[row.status] || row.status, elapsed = coopElapsed(row);
  return elapsed && (row.status === "requested" || row.status === "accepted") ? `${base}・${elapsed}` : base;
}
function coopCaseSummary(row) {
  const amount = row.settlement_amount == null ? "" : coopYen(row.settlement_amount);
  return [coopStateText(row), row.requested_at ? coopTime(row.requested_at) : "手入力",
          clipped(row.reason || row.request_details), amount];
}
function coopEventList(caseId, holder, readPage) {
  readPage("hc/pharmacy/cooperation/case", {id: caseId}).then(data => {
    if (!holder.isConnected) return;
    if (!data.events.length) {holder.replaceChildren(el("p", "この案件に対応付いたMCS投稿はありません。", "hc-quiet")); return;}
    const list = el("ul", null, "hc-identity-list");
    // Newest post first. The server lists them as imported, which is not the order they were posted in:
    // a post with no known time goes last, and posts of the same time keep the newer import first.
    // An older import may keep its time only as text, as the patient's list of posts reads it too.
    const posted = event => {
      const seconds = Number.isFinite(event.posted_at_ts) ? event.posted_at_ts : Date.parse(event.posted_at || "") / 1000;
      return Number.isFinite(seconds) ? seconds : -Infinity;
    };
    const events = [...data.events].sort((a, b) => (posted(b) - posted(a)) || b.event_id - a.event_id);
    for (const event of events) {
      const item = el("li");
      item.append(el("span", `テンプレート${event.template_no}・${COOP_EVENT_KIND[event.event_kind] || event.event_kind}`),
        el("span", ` ${event.posted_at ? coopTime(event.posted_at) : "日時不明"}・${event.organization || event.sender_name || "送信者不明"}`, "hc-quiet"));
      if (event.project_id) {
        const open = el("button", "部屋を開く", "reply-link"); open.type = "button"; open.onclick = () => openMcs(event.project_id).catch(fail);
        item.append(" ", open);
      }
      list.append(item);
    }
    holder.replaceChildren(el("h4", "取り込んだMCS投稿"), list);
  }).catch(() => {if (holder.isConnected) holder.replaceChildren(el("p", "MCS投稿の対応付けを読み込めませんでした。", "state-note"));});
}
function coopCaseEditor(patientId, row, reload, readPage) {
  const wrap = el("div");
  const tools = el("div", null, "hc-inline");
  tools.append(coopTemplateButton("依頼文を写す", {kind: "request", patient: patientId, case: row.case_id}),
               coopTemplateButton("返信文を写す", {kind: "availability", patient: patientId, case: row.case_id}),
               coopTemplateButton("報告文を写す", {kind: "report", patient: patientId, case: row.case_id}));
  const events = el("div"); coopEventList(row.case_id, events, readPage);
  wrap.append(tools, events, coopCaseForm(patientId, row, reload));
  return wrap;
}
function coopDetails(label, detail, nodes, open = false) {
  const box = el("details", null, "hc-details"); box.open = open;
  const summary = el("summary");
  summary.append(el("span", label));
  if (detail) summary.append(el("span", detail, "hc-quiet"));
  box.append(summary, ...nodes);
  return box;
}
// A form opened from a button; built on first open so a draft survives closing it again.
function coopToggle(label, makeForm) {
  const button = el("button", label, "text-button"), holder = el("div");
  button.type = "button"; holder.hidden = true;
  button.setAttribute("aria-expanded", "false");
  button.onclick = () => {
    holder.hidden = !holder.hidden;
    button.setAttribute("aria-expanded", String(!holder.hidden));
    if (!holder.hidden && !holder.firstChild) holder.append(makeForm());
  };
  return [button, holder];
}

const coopCaptureRead = promise => promise.then(data => ({ok: true, data}), error => ({ok: false, error}));
const coopDeniedError = results => results.find(res => !res.ok && patientReadDenied(res.error))?.error || null;

// A failed continuation normally stays beside its button. Loss of access retires the whole
// display that issued the read, including any previously loaded pages.
function coopPageReader(read, active, deny) {
  return async (...args) => {
    try {return await read(...args);}
    catch (error) {
      if (active() && patientReadDenied(error)) deny(error);
      throw error;
    }
  };
}

// Patient-linked MCS posts not yet tied to a case: keep the top 3 summary lines, expose
// fetched overflow and any hidden urgent/plan-change posts without auto-fetching all pages.
function coopPatientNotices(patientId, firstAnswer, readPart, active) {
  const rawItems = Array.isArray(firstAnswer?.items) ? firstAnswer.items : [];
  const seenFirst = new Set();
  const firstUnlinked = [];
  for (const event of rawItems) {
    if (!event || (event.patient_id != null && event.patient_id !== patientId)) continue;
    if (event.event_id != null) {
      if (seenFirst.has(event.event_id)) continue;
      seenFirst.add(event.event_id);
    }
    if (!event.case_id) firstUnlinked.push(event);
  }
  const eventLine = event => el("p",
    `${COOP_EVENT_KIND[event.event_kind] || "MCS投稿"}・${event.posted_at ? coopTime(event.posted_at) : "日時不明"}`,
    event.event_kind === "urgent" ? "visit-caution" : "hc-note");
  const head = firstUnlinked.slice(0, 3);
  const nodes = head.map(eventLine);
  let hasMore = Boolean(firstAnswer?.more);
  if (firstUnlinked.length <= 3 && !hasMore) return nodes;

  const headSet = new Set(head);
  const seen = new Set(head.map(event => event.event_id).filter(id => id != null));
  const extraEvents = [];
  const detailSpan = el("span", "", "hc-quiet");
  const updateSummary = () => {
    const urgentCount = extraEvents.filter(event => event.event_kind === "urgent").length;
    const planChangeCount = extraEvents.filter(event => event.event_kind === "plan_change").length;
    const parts = [];
    if (extraEvents.length) parts.push(`ほか ${extraEvents.length}件`);
    else if (head.length) parts.push(`${head.length}件を表示中`);
    else if (hasMore) parts.push(`取得済みの${rawItems.length}件に未紐付けなし`);
    else parts.push("未紐付けの投稿なし");
    if (urgentCount) parts.push(`急変連絡 ${urgentCount}件`);
    if (planChangeCount) parts.push(`変更共有 ${planChangeCount}件`);
    if (hasMore) parts.push("未取得あり");
    detailSpan.textContent = parts.join("・");
    detailSpan.className = urgentCount ? "visit-caution" : "hc-quiet";
  };

  const moreList = el("div", null, "coop-events-list");
  const renderEvent = event => {
    if (!event || event.case_id || (event.patient_id != null && event.patient_id !== patientId) || headSet.has(event)) {
      return document.createDocumentFragment();
    }
    if (event.event_id != null) {
      if (seen.has(event.event_id)) return document.createDocumentFragment();
      seen.add(event.event_id);
    }
    extraEvents.push(event);
    updateSummary();
    return eventLine(event);
  };
  const fetchPage = async offset => {
    if (!active()) throw Object.assign(new Error("表示範囲が変わりました。"), {code: "bad_scope"});
    const page = await readPart("hc/pharmacy/cooperation/events", {patient: patientId, offset});
    if (!active()) throw Object.assign(new Error("表示範囲が変わりました。"), {code: "bad_scope"});
    hasMore = Boolean(page?.more);
    Promise.resolve().then(() => {if (details.isConnected && active()) updateSummary();});
    return {items: Array.isArray(page?.items) ? page.items : [], more: hasMore};
  };

  const summary = el("summary", null, "", el("span", "案件に未紐付けのMCS投稿"), detailSpan);
  const details = el("details", null, "hc-details coop-events-more", summary, moreList);
  const pager = historyPages(moreList, {items: rawItems, more: hasMore}, renderEvent, fetchPage,
    "以前のMCS投稿を読み込む", active);
  details.append(pager);
  updateSummary();
  nodes.push(details);
  return nodes;
}

function coopPatientSection(patientId, current, readPart = api) {
  const title = "在宅協力薬局";
  // ``generation`` is the newest full read and ``shown`` the one on screen: its buttons work until it is replaced.
  let generation = 0, shown = 0, reader = {}, operator = hc.actor, scopeGuard = careScopeGuard(), reread = null, refreshContactDoc = null;
  // An answer asked for under an earlier operator is dropped, a refusal included. Pressing again reads as the present one.
  const readCurrent = async (...args) => {
    const asked = reader;
    const request = readPart.ifCurrent ? readPart.ifCurrent(() => asked === reader, ...args) : readPart(...args);
    const answer = await coopCaptureRead(request);
    if (asked !== reader) throw new Error("操作者が変わりました。もう一度読み込んでください。");
    if (!answer.ok) throw answer.error;
    return answer.data;
  };
  const readDoc = contactDocReader(patientId, readPart);
  const readEnrollment = () => readDoc(() => readCurrent("hc/pharmacy/cooperation/enrollment", {patient: patientId}));
  const knownEnrollment = answer => answer && (answer.record === null ||
    (answer.record?.patient_id === patientId && Object.hasOwn(COOP_STATUS, answer.record.status)));
  // The add form is outside the list and survives a reload. Keep its gate independent of
  // recordForm's own submit lock (saving, an unknown result, or an expired request key).
  let caseBlocked = true, failClosed, blockNewCase;
  const caseReady = () => !caseBlocked && current() && scopeGuard() && scopeAllowsPatient(patientId);
  const prepareCase = async () => {
    const turn = generation;
    const checkReady = () => {
      if (turn !== generation || !caseReady()) throw new Error("在宅協力薬局の記録を確認してから、もう一度登録してください。入力は残しています。");
    };
    const result = await coopCaptureRead(readEnrollment());
    checkReady();
    if (!result.ok && patientReadDenied(result.error)) failClosed(result.error);
    if (!result.ok || !knownEnrollment(result.data)) throw new Error("制度の利用状態を確認できませんでした。代行案件は登録していません。");
    if (result.data.record?.status === "ended") throw new Error("連携が終了しているため、新しい代行依頼は登録できません。入力は残しています。");
    return {checkReady};
  };
  const newCaseForm = added => {
    const form = coopCaseForm(patientId, null, added, prepareCase);
    const save = [...form.children].find(node => node.type === "submit");
    const note = el("p", null, "state-note", {role: "status"});
    form.append(note);
    form.blockRegistration = blocked => {
      save.inert = blocked;
      if (blocked) save.setAttribute("aria-disabled", "true");
      else save.removeAttribute("aria-disabled");
      note.hidden = !blocked;
      note.textContent = blocked ? "登録できません。下の記録と制度の利用状態を確認してください。入力は残しています。" : "";
    };
    form.blockRegistration(caseBlocked);
    // A resend uses its original request key and skips prepare. Guard that path too.
    const submit = form.onsubmit;
    form.onsubmit = event => caseReady() ? submit(event) : event.preventDefault();
    return form;
  };
  const section = registerSection(title, async (box, reload, initial, addCase) => {
    const turn = ++generation;
    scopeGuard = careScopeGuard();
    reread = reload;
    const active = () => current() && turn === shown && scopeGuard() && scopeAllowsPatient(patientId);
    blockNewCase = blocked => {
      caseBlocked = blocked;
      addCase.button.disabled = blocked;
      addCase.area.firstChild?.blockRegistration(blocked);
    };
    failClosed = error => {
      ++generation;
      shown = 0;
      for (const button of box.querySelectorAll("button")) button.disabled = true;
      blockNewCase(true);
      addCase.area.inert = addCase.area.hidden = true;
      addCase.button.setAttribute("aria-expanded", "false");
      box.replaceChildren(readProblem("在宅協力薬局の記録を確認できませんでした。", error, reload));
    };
    blockNewCase(true);
    if (!scopeAllowsPatient(patientId)) {
      failClosed({code: "project_not_allowed"});
      return;
    }
    const [enrollmentRes, caseRes, eventRes, profileRes, contactRes, incidentRes] = await Promise.all([
      coopCaptureRead(readEnrollment()),
      coopCaptureRead(readCurrent("hc/pharmacy/cooperation/cases", {patient: patientId})),
      coopCaptureRead(readCurrent("hc/pharmacy/cooperation/events", {patient: patientId})),
      coopCaptureRead(readCurrent("hc/pharmacy/cooperation/profile", {patient: patientId})),
      coopCaptureRead(readCurrent("hc/pharmacy/cooperation/contacts", {patient: patientId})),
      coopCaptureRead(readCurrent("hc/pharmacy/cooperation/incidents", {patient: patientId}))]);
    if (!current() || turn !== generation || !scopeGuard()) return;
    const parts = {
      enrollment: enrollmentRes, cases: caseRes, events: eventRes,
      profile: profileRes, contacts: contactRes, incidents: incidentRes,
    };
    const denied = !scopeAllowsPatient(patientId)
      ? {code: "project_not_allowed"}
      : coopDeniedError(Object.values(parts));
    if (denied) {
      failClosed(denied);
      return;
    }
    const enrollmentValid = res => res.ok && knownEnrollment(res.data);
    const anyReady = enrollmentValid(parts.enrollment) ||
      [parts.cases, parts.events, parts.profile, parts.contacts, parts.incidents].some(res => res.ok);
    const syncNewCaseButton = () => {
      if (turn !== generation) return;
      const allReady = enrollmentValid(parts.enrollment) &&
        parts.cases.ok && parts.events.ok && parts.profile.ok && parts.contacts.ok && parts.incidents.ok;
      const blocked = !allReady || parts.enrollment.data.record?.status === "ended";
      blockNewCase(blocked);
      if (anyReady) {
        if ((blocked || addCase.area.inert) && addCase.area.firstChild) addCase.area.reveal();
        addCase.area.inert = false;
      }
    };
    syncNewCaseButton();
    if (preserveEditors(box, reload, title)) return;
    shown = turn;
    if (!anyReady) {
      box.replaceChildren(readProblem("在宅協力薬局の記録を読み込めませんでした。",
        Object.values(parts).find(res => !res.ok)?.error || null, reload));
      return;
    }

    const readPage = coopPageReader(readCurrent, active, failClosed);
    const history = (route, field, body, first, render, label) => historyPages(body, first, render,
      (offset, id) => readPage("hc/pharmacy/cooperation/" + route, id ? {patient: patientId, id} : {patient: patientId, offset}),
      label, active, null, field);

    const makeSlot = (key, label, fetchFn, renderFn) => {
      const slot = el("div", null, `coop-part coop-part-${key}`);
      let retrying = false;
      const retry = async () => {
        if (retrying || !active()) return;
        retrying = true;
        slot.replaceChildren(el("p", `${label}を読み込んでいます…`, "hc-quiet", {role: "status"}));
        const res = await coopCaptureRead(fetchFn());
        retrying = false;
        if (!current() || turn !== shown || !scopeGuard()) return;
        if (!scopeAllowsPatient(patientId) || (!res.ok && patientReadDenied(res.error))) {
          failClosed(!scopeAllowsPatient(patientId) ? {code: "project_not_allowed"} : res.error);
          return;
        }
        parts[key] = res;
        syncNewCaseButton();
        draw();
      };
      const draw = () => {
        const res = parts[key];
        const ok = key === "enrollment" ? enrollmentValid(res) : res.ok;
        if (!ok) {
          slot.replaceChildren(readProblem(`${label}を読み込めませんでした。`, res.ok ? null : res.error, retry));
          return;
        }
        slot.replaceChildren(...renderFn(res.data));
      };
      draw();
      return slot;
    };

    const enrollmentSlot = makeSlot("enrollment", "制度利用の記録", readEnrollment, enrollmentAnswer => {
      const enrollment = enrollmentAnswer.record, contactDoc = enrollmentAnswer.contact_document, out = [];
      const savedEnrollment = () => {
        blockNewCase(true);
        return reload();
      };
      const enrollmentForm = () => coopEnrollmentForm(patientId, enrollment, savedEnrollment);
      if (enrollment) {
        const summary = el("div", null, "hc-inline"), missing = coopChecklist(enrollment);
        summary.append(chip(COOP_STATUS[enrollment.status] || enrollment.status, enrollment.status === "active" ? "info" : "muted"),
          el("span", missing.length ? coopMissingText(missing) : "開始手続きの記録あり（初回文書を含む）", missing.length ? "visit-caution" : "hc-quiet"));
        out.push(summary, ...coopToggle("制度利用を編集", enrollmentForm));
      } else {
        out.push(el("p", "制度利用はまだ登録されていません。", "hc-quiet"));
      }
      if (contactDoc) {
        const block = contactDocSlot(patientId, contactDoc, current, (doc, refresh) => {
          const {label, caution} = contactDocDisplay(doc);
          const {box: deliveryBox, button: deliveryButton} = contactDocDeliveryControl(patientId, doc, refresh, {
            buttonClass: "text-button", redeliveryLabel: "連絡先文書の渡し直しを記録",
          });
          return el("div", null, "coop-contact-delivery",
            el("div", null, "hc-inline", el("span", label, caution ? "visit-caution" : "hc-quiet"), deliveryBox),
            contactDocHistoryDetails(patientId, doc, refresh, {
              readPart: readPage, onVersionMismatch: () => {if (deliveryButton) deliveryButton.disabled = true;},
            }));
        }, error => {if (active()) failClosed(error);});
        refreshContactDoc = block.refreshActor;
        out.push(block);
      }
      if (!enrollment) out.push(enrollmentForm());
      if (enrollment?.status === "ended") {
        out.push(el("p", `連携は終了しています${enrollment.ended_on ? `（${enrollment.ended_on}）` : ""}。新しい代行依頼は登録できません。`, "visit-caution"));
      }
      return out;
    });

    const eventsSlot = makeSlot("events", "MCS投稿",
      () => readCurrent("hc/pharmacy/cooperation/events", {patient: patientId}),
      eventAnswer => coopPatientNotices(patientId, eventAnswer, readPage, active));

    const tools = el("div", null, "hc-inline");
    tools.append(coopTemplateButton("計画共有文を写す", {kind: "plan_share", patient: patientId}),
                 coopTemplateButton("変更共有文を写す", {kind: "plan_change", patient: patientId}),
                 coopTemplateButton("急変連絡文を写す", {kind: "urgent", patient: patientId}),
                 coopTemplateButton("連携終了文を写す", {kind: "termination", patient: patientId}));
    const templateDetails = coopDetails("MCSに貼る文面", "必要なときだけ開きます", [tools]);

    const profileSlot = makeSlot("profile", "患者情報",
      () => readCurrent("hc/pharmacy/cooperation/profile", {patient: patientId}),
      profileAnswer => {
        const profile = profileAnswer.record, profileMissing = profileAnswer.missing || [], profileNodes = [];
        const profileLine = el("div", null, "hc-inline");
        profileLine.append(el("strong", "患者情報"),
          el("span", profile?.management_no ? `管理番号 ${profile.management_no}` : "管理番号 未登録", profile?.management_no ? "hc-quiet" : "visit-caution"),
          profileMissing.length ? el("span", `不足: ${profileMissing.join("・")}`, "visit-caution") : el("span", "共有に必要な項目はそろっています", "hc-quiet"));
        profileNodes.push(profileLine);
        if (profile) profileNodes.push(el("p", [
          profile.insurance_type === "medical" ? "医療保険" : profile.insurance_type === "care" ? "介護保険" : "保険区分不明",
          profile.primary_doctor_name ? `主治医 ${profile.primary_doctor_name}` : null,
          profile.visit_frequency ? `訪問 ${profile.visit_frequency}` : null,
          profile.terminal_cancer_or_injectable_narcotics ? "末期悪性腫瘍・注射麻薬あり" : null,
          profile.medical_narcotics ? "医療用麻薬あり" : null].filter(Boolean).join("・"), "hc-note"));
        profileNodes.push(...coopToggle(profile ? "患者情報を編集" : "患者情報を登録", () => coopProfileForm(patientId, profile, reload)));
        if (profile && profileAnswer.patient_proposals?.length) {
          const apply = el("button", "空欄の患者登録に反映", "text-button"); apply.type = "button";
          apply.onclick = async () => {
            apply.disabled = true;
            try {
              // the versions this screen already showed — no second read that could differ from what was confirmed
              await hcPost("pharmacy/cooperation/profile.apply-patient", {patient: patientId,
                expected_version: profileAnswer.patient_version, expected_profile_version: profile.version});
              // The basic-information form holds the patient's earlier values and version: re-read the whole register.
              if (current()) await showHcPatient(patientId, "edit", "cooperation");
            } catch (error) {apply.disabled = false; fail(error);}
          };
          profileNodes.push(el("p", "共有情報で埋められる患者登録の空欄:", "hc-note"),
            ...profileAnswer.patient_proposals.map(item => el("p", `${item.label}: ${item.proposed}`, "hc-note")), apply);
        }
        const profileDetail = `${profile?.management_no ? `管理番号 ${profile.management_no}` : "管理番号未登録"}${profileMissing.length ? `・不足${profileMissing.length}項目` : "・共有項目はそろっています"}`;
        return [coopDetails("患者情報", profileDetail, profileNodes, !profile || !profile.management_no || profileMissing.length > 0)];
      });

    const contactsSlot = makeSlot("contacts", "直接連絡",
      () => readCurrent("hc/pharmacy/cooperation/contacts", {patient: patientId}),
      contactAnswer => {
        const contactRows = rowTable(["受付", "連絡者", "用件", "対応"], {label: "直接連絡"});
        const contactRow = row => registerRecord(expandRow([
          row.received_at || "—", COOP_CALLER[row.caller_kind] || row.caller_kind,
          clipped(row.subject), COOP_CONTACT_RESPONSE[row.response_kind] || row.response_kind],
          () => {
            const wrap = el("div"), line = el("div", null, "hc-inline");
            line.append(coopTemplateButton("直接連絡文を写す", {kind: "direct_contact", patient: patientId, contact: row.contact_id}));
            wrap.append(line, coopContactForm(patientId, row, reload));
            return wrap;
          }, 4), row, "contact_id");
        if (!contactAnswer.items.length) contactRows.body.append(emptyRow("直接連絡の記録はまだありません。", 4));
        const contactAdd = sectionAdder("＋ 直接連絡を記録", added => coopContactForm(patientId, null, added), reload);
        return [coopDetails("直接連絡", `${contactAnswer.items.length}${contactAnswer.more ? "件以上" : "件"}`, [
          contactRows.table,
          history("contacts", "contact_id", contactRows.body, contactAnswer, contactRow, "以前の直接連絡を表示"),
          contactAdd.button, contactAdd.area])];
      });

    const incidentsSlot = makeSlot("incidents", "事故・ヒヤリハット・苦情",
      () => readCurrent("hc/pharmacy/cooperation/incidents", {patient: patientId}),
      incidentAnswer => {
        const incidentRows = rowTable(["発生", "種別", "場面", "報告"], {label: "事故・ヒヤリハット・苦情"});
        const incidentRow = row => registerRecord(expandRow([
          row.occurred_at || "—", COOP_INCIDENT_KIND[row.incident_kind] || row.incident_kind,
          COOP_INCIDENT_SCENE[row.scene] || row.scene, COOP_REPORT_STATE[row.report_state] || row.report_state],
          () => {
            const wrap = el("div"), line = el("div", null, "hc-inline");
            line.append(coopTemplateButton("報告文を写す", {kind: "incident_report", incident: row.incident_id,
              patient: patientId, version: row.version}));
            wrap.append(line, coopIncidentForm(patientId, row, reload));
            return wrap;
          }, 4), row, "incident_id");
        if (!incidentAnswer.items.length) incidentRows.body.append(emptyRow("事故・ヒヤリハット・苦情の記録はまだありません。", 4));
        const incidentAdd = sectionAdder("＋ 事故・苦情を記録", added => coopIncidentForm(patientId, null, added), reload);
        return [coopDetails("事故・ヒヤリハット・苦情", `${incidentAnswer.items.length}${incidentAnswer.more ? "件以上" : "件"}・報告文では管理番号を使います`, [
          el("p", "報告文には氏名・生年月日・住所を書かず、患者は管理番号で示します。", "hc-note"), incidentRows.table,
          history("incidents", "incident_id", incidentRows.body, incidentAnswer, incidentRow, "以前の記録を表示"),
          incidentAdd.button, incidentAdd.area])];
      });

    const casesSlot = makeSlot("cases", "代行案件",
      () => readCurrent("hc/pharmacy/cooperation/cases", {patient: patientId}),
      caseAnswer => {
        const out = [];
        if (caseAnswer.items.length)
          out.push(el("p", `過去の代行案件 ${caseAnswer.items.length}${caseAnswer.more ? "件以上" : "件"}。同一患者への頻回代行はできないため、今回も臨時の事情があるか確認してください。`, "hc-note"));
        const {table, body} = rowTable(["状態", "依頼日時", "内容", "精算"], {label: "代行案件"});
        const caseRow = row => registerRecord(expandRow(coopCaseSummary(row),
          () => coopCaseEditor(patientId, row, reload, readPage), 4), row, "case_id");
        if (!caseAnswer.items.length) body.append(emptyRow("代行案件はまだありません。", 4));
        out.push(table, history("cases", "case_id", body, caseAnswer, caseRow, "以前の代行案件を表示"));
        return out;
      });

    box.replaceChildren(enrollmentSlot, eventsSlot, templateDetails, profileSlot, contactsSlot, incidentsSlot, casesSlot);
  }, {label: "＋ 代行案件を登録する", form: newCaseForm});
  section.dataset.registerSection = "cooperation";
  // Choosing or changing the operator can leave this page mounted. Drop what the earlier one was reading and read again;
  // a form being filled in stays, and the buttons beside it go on working for the operator chosen now.
  section.className += " actor-restricted";
  section.refreshActorRead = () => {
    if (operator === hc.actor) return false;
    operator = hc.actor;
    reader = {};
    blockNewCase(true);
    ++generation;
    scopeGuard = careScopeGuard();
    return true;
  };
  section.refreshActor = () => {
    if (!section.refreshActorRead() || !section.isConnected || !current()) return;
    const ready = Promise.resolve(reread()).catch(fail);
    // It reads for itself only when a draft keeps it on the page.
    refreshContactDoc?.(ready);
  };
  return section;
}
// What the sheet's limit left out, by kind; empty when everything is shown.
function coopSheetRest(label, more, names) {
  const parts = Object.entries(names).filter(([key]) => more?.[key] > 0).map(([key, name]) => `${name} ${more[key]}件`);
  return parts.length ? `${label}はほかに ${parts.join("・")}` : "";
}
// The visit-sheet lines: enrollment progress, the shared profile's cautions, open cases and urgent posts.
// The server picks the cases and posts and counts the rest, which the register section holds.
function coopSheetNodes(part) {
  const nodes = [];
  if (part.cooperation_enrollment) {
    const enrollment = part.cooperation_enrollment, missing = coopChecklist(enrollment);
    nodes.push(el("p", `在宅協力薬局: ${COOP_STATUS[enrollment.status] || enrollment.status}` +
      (missing.length ? `　${coopMissingText(missing)}` : "（開始手続きの記録あり）"), missing.length ? "visit-caution" : "hc-note"));
  }
  if (part.cooperation_profile) {
    const profile = part.cooperation_profile, warnings = [];
    if (profile.terminal_cancer_or_injectable_narcotics) warnings.push("末期悪性腫瘍・注射麻薬あり");
    if (profile.medical_narcotics) warnings.push(`医療用麻薬あり${profile.narcotics_note ? `（${profile.narcotics_note}）` : ""}`);
    if (profile.pca) warnings.push("PCAポンプ等あり");
    if (profile.sterile) warnings.push("無菌調剤が必要");
    if (warnings.length) nodes.push(el("p", `在宅協力の注意: ${warnings.join("・")}`, "visit-caution"));
    if (profile.visit_caution) nodes.push(el("p", `訪問時の注意: ${profile.visit_caution}`, "visit-caution"));
  }
  for (const row of part.cooperation_cases || [])
    nodes.push(el("p", `代行案件: ${COOP_CASE_STATUS[row.status] || row.status}・${row.reason || row.request_details || "内容未入力"}`, "visit-caution"));
  const moreCases = coopSheetRest("代行案件", part.cooperation_cases_more, {requested: COOP_CASE_STATUS.requested, accepted: COOP_CASE_STATUS.accepted});
  if (moreCases) nodes.push(el("p", moreCases, "visit-caution"));
  for (const event of part.cooperation_events || [])
    nodes.push(el("p", `${COOP_EVENT_KIND[event.event_kind] || "MCS投稿"}・${event.posted_at ? coopTime(event.posted_at) : "日時不明"}`, event.event_kind === "urgent" ? "visit-caution" : "hc-note"));
  const moreEvents = coopSheetRest("MCS投稿", part.cooperation_events_more, {urgent: COOP_EVENT_KIND.urgent, plan_change: COOP_EVENT_KIND.plan_change});
  if (moreEvents) nodes.push(el("p", moreEvents, part.cooperation_events_more.urgent ? "visit-caution" : "hc-note"));
  if (moreCases || moreEvents) {
    const {patient_id: patientId} = (moreEvents ? part.cooperation_events : part.cooperation_cases)[0];
    nodes.push(el("button", "在宅協力薬局を開く", "text-button",
      {type: "button", onclick: () => showHcPatient(patientId, "edit", "cooperation")}));
  }
  return nodes;
}

function settlementActions(row, update) {
  const box = el("span", null, "hc-inline");
  for (const [status, label] of [["confirmed", "確認"], ["invoiced", "請求"], ["paid", "支払"]]) {
    if (row.status === "settled" || row.settlement_status === status) continue;
    const button = el("button", label, "reply-link"); button.type = "button";
    button.onclick = async event => {
      event.stopPropagation();
      await update([row], status);
    };
    box.append(button);
  }
  return box;
}
function monthValue(date = new Date()) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}
// A patient name in the cross-patient tables opens that patient's register at the cooperation section, through the
// same screen change as other patient links so the address and 更新 keep the register.
function openCoopPatient(patientId) {
  return setScreen("patients", {patient: patientId, tab: "edit", section: "cooperation"});
}
// The lists cover the whole office (settlement totals must stay whole). A row outside the chosen patient range says so
// and offers switching the range to 全体 before opening; access checks are unchanged. The opened page then offers the
// way back: the earlier range and the list the row came from.
function coopScopedOpen(label, allowed, open, {patientId, projectId, returnToList} = {}) {
  if (allowed) {
    const button = el("button", label, "hc-toggle", {type: "button"});
    button.onclick = open;
    return [button];
  }
  const all = el("button", "全体に切り替えて開く", "text-button", {type: "button"});
  const fromList = hcViewReads.follow(careScopeGuard());
  all.onclick = async () => {
    if (!all.isConnected || !fromList()) return;
    const {scope, mode, user, actor, enabled, readOnly, view} = hc;
    const scopeName = scopeLabel();
    const sameOperator = () => !closingSession && user === hc.user && actor === hc.actor &&
      enabled === hc.enabled && readOnly === hc.readOnly;
    if (!await applyScope("all", {current: fromList}) || hc.scope !== "all" || !sameOperator() ||
        hc.view !== view || hc.mode !== mode || !all.isConnected) return;
    const reader = postReadGuard();
    const opening = open();
    if (projectId != null) {
      const current = hcViewReads.follow(sectionReads.patient.follow(reader));
      await opening;
      if (current() && sameOperator()) offerRoomScopeReturn({scope, scopeName, projectId}, {
        listName: "在宅協力薬局", className: "coop-scope-return", sameOperator, returnToList,
      });
      return;
    }
    // Other pharmacy lists select their register synchronously, before the patient read.
    const patient = patientId ?? hc.patient;
    const sameScreen = hcViewReads.follow(() => sameOperator() && hc.mode === "patients" && hc.patientView === "unified");
    const current = () => sameScreen() && reader() && patient != null && hc.patient === patient &&
      hc.patientIdentity?.patient_id === patient;
    await opening;
    if (current()) coopOfferScopeReturn({scope, scopeName, screen: mode}, current, sameScreen);
  };
  return [el("span", label), el("span", "（選んだ範囲の外）", "hc-quiet"), " ", all];
}
function coopOfferScopeReturn(back, current, sameScreen) {
  const page = hc.page;
  if (!page?.isConnected || hc.scope !== "all" || back.scope === "all") return;
  const name = back.scopeName;
  const restore = el("button", "範囲を元に戻す", "text-button", {type: "button"});
  restore.setAttribute("aria-label", `範囲を「${name}」に戻して一覧へ戻る`);
  const active = () => page === hc.page && restore.isConnected && current();
  restore.onclick = async () => {
    if (!active() || !await applyScope(back.scope, {current: active})) return;
    // Installing the old scope intentionally clears the out-of-scope patient.
    if (sameScreen() && page === hc.page && restore.isConnected && hc.scope === back.scope) await setScreen(back.screen);
  };
  // Not .hc-notice: showNotice() replaces the page's .hc-notice, which belongs to saved writes.
  page.prepend(el("div", null, "hc-inline state-note coop-scope-return", {role: "status"},
    el("span", `範囲を「全体」に切り替えて開きました（元の範囲は「${name}」）。`), restore));
}
function coopPatientButton(row) {
  return el("span", null, "", ...coopScopedOpen(row.patient_name || `患者${row.patient_id}`, scopeAllowsPatient(row.patient_id),
    () => openCoopPatient(row.patient_id), {patientId: row.patient_id}));
}
async function showCooperationScreen(options = {}) {
  const current = hcScreen(); markPatient(null);
  const scopeGuard = careOperatorReadGuard(), {actor: operator} = hc, {unlinkedReturn: target, ...place} = options;
  let closed = false;
  const active = () => !closed && current() && scopeGuard();
  // Whatever is on screen, the first read included, is read again for an operator chosen later, at the same month and tab.
  const show = node => {
    node.className += " actor-restricted";
    node.refreshActor = () => {if (operator !== hc.actor && current()) showCooperationScreen(place).catch(fail);};
    hcMain(node);
  };
  shell.heading("在宅協力薬局", "案件と精算");
  show(el("p", "読込中…", "empty"));
  const workKeys = ["requested", "accepted"];
  const posts = "hc/pharmacy/cooperation/events/unlinked";
  const isTarget = event => target && event.event_id === target.eventId && event.project_id === target.projectId;
  const readUnlinked = async () => {
    const first = await api(posts);
    // Recheck only the original page, never the intervening posts or a cached excerpt.
    if (!active() || !target?.offset || !first.more || first.items.some(isTarget)) return first;
    const older = await coopCaptureRead(api(posts, {offset: target.offset}));
    if (!older.ok && patientReadDenied(older.error)) throw older.error;
    return older.ok ? {...first, pinned: older.data.items.find(isTarget)} : {...first, problem: older.error};
  };
  const reads = {
    enrollments: () => api("hc/pharmacy/cooperation/enrollments"),
    requested: () => api("hc/pharmacy/cooperation/cases", {status: "requested"}),
    accepted: () => api("hc/pharmacy/cooperation/cases", {status: "accepted"}),
    unlinked: readUnlinked,
  };
  const readParts = async keys => Object.fromEntries(await Promise.all(keys.map(async key =>
    [key, await coopCaptureRead(reads[key]())])));
  const finishFocus = target && target.allowFocus !== false ? watchActionFocus(document.activeElement, {reading: true}) : null;
  const officeParts = await readParts(Object.keys(reads));
  const focusReturn = finishFocus?.();
  if (!active()) return;
  const failOffice = error => {
    closed = true;
    show(readProblem("在宅協力薬局の記録を読み込めませんでした。", error, () => showCooperationScreen(place)));
  };
  const officeDenied = coopDeniedError(Object.values(officeParts));
  if (officeDenied || !Object.values(officeParts).some(res => res.ok)) {
    failOffice(officeDenied || Object.values(officeParts).find(res => !res.ok)?.error || null);
    return;
  }
  const page = el("div");
  if (hc.scope !== "all") page.append(el("p", "この画面は事業所全体の記録です。選んだ患者の範囲の外の行は「全体に切り替えて開く」から開けます。", "hc-note"));
  const overview = el("div", null, "hc-overview");
  const metric = (value, label, warn = false) => {
    const item = el("div", null, `hc-metric${warn ? " warn" : ""}`);
    item.append(el("b", String(value)), el("span", label));
    return item;
  };
  const workRowsById = new Map(), moreWork = new Set();
  let workChanged = false;
  const updateOverview = () => {
    const failedLabel = acquisitionLabel("fetch_failed");
    const workOk = !workChanged && officeParts.requested.ok && officeParts.accepted.ok;
    const openCount = workRowsById.size;
    const openLabel = workChanged ? "要再確認" : !workOk ? failedLabel
      : `${openCount}${moreWork.size ? "以上" : ""}`;
    const unlinkedLabel = !officeParts.unlinked.ok ? failedLabel
      : `${officeParts.unlinked.data.items.length}${officeParts.unlinked.data.more ? "以上" : ""}`;
    const enrollOk = officeParts.enrollments.ok;
    const preparingCount = enrollOk
      ? officeParts.enrollments.data.items.filter(row => coopChecklist(row).length && row.status !== "ended").length
      : 0;
    overview.replaceChildren(
      metric(openLabel, "滞留の案件", !workOk || openCount > 0),
      metric(unlinkedLabel, "患者未確定の投稿", !officeParts.unlinked.ok || officeParts.unlinked.data.items.length > 0),
      metric(enrollOk ? officeParts.enrollments.data.items.length : failedLabel, "制度利用の患者", !enrollOk),
      metric(enrollOk ? preparingCount : failedLabel, "手続きの記録を確認", !enrollOk || preparingCount > 0));
  };
  const retryOffice = (keys, redraw) => {
    let retrying = false;
    return async () => {
      if (retrying || !active()) return;
      retrying = true;
      const results = await readParts(keys);
      retrying = false;
      if (!active()) return;
      const denied = coopDeniedError(Object.values(results));
      if (denied) {failOffice(denied); return;}
      Object.assign(officeParts, results);
      redraw();
      updateOverview();
    };
  };

  const enrollmentHolder = el("div");
  const drawEnrollments = () => {
    if (!officeParts.enrollments.ok) {
      enrollmentHolder.replaceChildren(card("制度利用", [
        readProblem("制度利用の患者を読み込めませんでした。", officeParts.enrollments.error,
          retryOffice(["enrollments"], drawEnrollments)),
      ], {wide: true}));
      return;
    }
    const enrollments = officeParts.enrollments.data;
    const preparing = enrollments.items.filter(row => coopChecklist(row).length && row.status !== "ended");
    const enrollmentRows = rowTable(["患者", "管理番号", "状態", "記録の確認"], {label: "制度利用の患者"});
    for (const row of enrollments.items) {
      const line = el("tr"), issues = [...coopChecklist(row), ...(row.profile_missing || [])];
      line.append(el("td", null, "", coopPatientButton(row)), el("td", row.management_no || "未登録", row.management_no ? null : "visit-caution"),
                  el("td", COOP_STATUS[row.status] || row.status),
                  el("td", issues.length ? coopMissingText(issues) : "記録あり", issues.length ? "visit-caution" : null));
      enrollmentRows.body.append(line);
    }
    if (!enrollments.items.length) enrollmentRows.body.append(emptyRow("制度利用の患者はまだいません。", 4));
    enrollmentHolder.replaceChildren(card(`制度利用 ${enrollments.items.length}件${preparing.length ? `・手続きの記録を確認 ${preparing.length}件` : ""}`,
      [enrollmentRows.table], {wide: true}));
  };
  drawEnrollments();

  // Keep the raw pages for their offsets. A case that moved between reads belongs to
  // only one row and one count, with its latest revision winning on either page.
  const workRow = row => {
    const prior = workRowsById.get(row.case_id);
    if (prior && prior.version >= row.version) return document.createDocumentFragment();
    prior?.line.remove();
    const line = plainRow([coopPatientButton(row), coopStateText(row), row.requested_at ? coopTime(row.requested_at) : "—",
      row.reason || row.request_details || "—"]);
    workRowsById.set(row.case_id, {version: row.version, line});
    return line;
  };
  const workBody = el("div", null, "coop-queue");
  const sameWorkHistory = (first, next) => first.history_revision && first.history_revision === next.history_revision;
  const drawWork = (changed = false) => {
    const nodes = [el("p", "依頼中は可否回答、引受け済は訪問後報告を確認してください。MCSで緊急度が高いものは電話連絡も確認します。", "hc-note")];
    workRowsById.clear();
    moreWork.clear();
    // Requested and accepted are two views of the same mutable set. Retry the pair
    // together so a move out of the failed status cannot disappear from both lists.
    const retryWork = retryOffice(workKeys, drawWork);
    // A move can leave a case out of both responses, or shift it past a page boundary.
    // Never combine pages until we know they describe the same two queues.
    const {requested, accepted} = officeParts;
    workChanged = changed || requested.ok && accepted.ok && !sameWorkHistory(requested.data, accepted.data);
    if (workChanged) {
      const focus = document.activeElement?.matches(".load-more") && workBody.contains(document.activeElement);
      workBody.replaceChildren(readProblem("代行案件の履歴が変わりました。依頼中と引受け済を先頭から読み込み直してください。", null, retryWork));
      if (focus) workBody.querySelector("button").focus();
      return;
    }
    const workRows = rowTable(["患者", "状態", "依頼日時", "内容"], {label: "滞留の案件"});
    const pagers = [];
    for (const status of workKeys) {
      const result = officeParts[status], label = status === "requested" ? "依頼中" : "引受け済";
      if (!result.ok) {
        nodes.push(readProblem(`${label}の案件を読み込めませんでした。`, result.error, retryWork));
        continue;
      }
      const body = pagers.length ? el("tbody", null, "", {role: "rowgroup"}) : workRows.body;
      if (pagers.length) workRows.table.append(body);
      const live = () => active() && !workChanged && officeParts[status] === result;
      const readWork = coopPageReader(api, live, failOffice);
      const renderPage = page => {
        if (page.more) moreWork.add(status);
        else moreWork.delete(status);
        return {items: page.items.map(workRow), more: page.more};
      };
      const more = async offset => {
        const page = await readWork("hc/pharmacy/cooperation/cases", {status, offset});
        if (!live()) return;
        if (!sameWorkHistory(result.data, page)) {
          drawWork(true);
          updateOverview();
          return;
        }
        const rendered = renderPage(page);
        updateOverview();
        return rendered;
      };
      pagers.push(historyPages(body, renderPage(result.data), line => line, more, `以前の${label}を表示`, live));
    }
    if (pagers.length) {
      if (!workRowsById.size) workRows.body.append(emptyRow(pagers.length === workKeys.length
        ? "回答待ち・訪問後報告待ちの案件はありません。" : "取得できた区分に滞留の案件はありません。", 4));
      nodes.push(workRows.table, ...pagers);
    }
    workBody.replaceChildren(...nodes);
  };
  drawWork();
  const workCard = card("滞留の確認", [workBody], {wide: true});

  const unlinkedRow = (event, offset) => {
    const first = el("span");
    const {project_id: projectId, event_id: eventId} = event;
    first.append(...coopScopedOpen(`テンプレート${event.template_no}`, scopeAllowsProject(event.project_id),
      () => openMcs(projectId).catch(fail), {projectId, returnToList: allowFocus => setScreen("pharmacy.cooperation", {
        month: place.month, unlinkedReturn: Number.isSafeInteger(eventId) && eventId > 0 ? {eventId, projectId, offset, allowFocus} : null,
      })}));
    const excerpt = el("div", COOP_EVENT_KIND[event.event_kind] || "MCS投稿");
    if (event.body_excerpt?.trim()) {
      excerpt.append(el("details", null, "coop-excerpt", el("summary", "原文の抜粋"), el("p", event.body_excerpt)));
    } else excerpt.append(el("span", "　抜粋なし", "hc-quiet"));
    return plainRow([first, event.posted_at ? coopTime(event.posted_at) : "—",
      event.organization || event.sender_name || "—", excerpt]);
  };
  const linkReview = el("button", "MCSの対応付けを確認", "text-button"); linkReview.type = "button";
  linkReview.onclick = () => setScreen("patients", {section: "links"});
  const unlinkedBody = el("div", null, "coop-queue");
  const drawUnlinked = () => {
    let postTarget;
    const intro = el("p", "自動登録された患者は「登録内容」の「MCS の患者」で対応付けを確認してください。次の定期処理で案件に反映します。カルテや返信先の患者が異なる投稿と、施設の共用部屋の投稿は対象外です。", "hc-note");
    if (!officeParts.unlinked.ok) {
      unlinkedBody.replaceChildren(intro,
        readProblem("患者未確定のMCS投稿を読み込めませんでした。", officeParts.unlinked.error,
          retryOffice(["unlinked"], drawUnlinked)),
        linkReview);
      return;
    }
    const unlinked = officeParts.unlinked.data;
    const unlinkedRows = rowTable(["種類", "日時", "投稿元", "内容"], {label: "患者未確定のMCS投稿"});
    if (!unlinked.items.length) unlinkedRows.body.append(emptyRow("患者未確定のMCS投稿はありません。", 4));
    // A retry replaces the entire table. Only this pager can retire its own pinned row.
    const live = () => active() && unlinkedRows.table.isConnected;
    const readPage = coopPageReader(api, live, failOffice);
    const render = (event, offset) => {
      const line = unlinkedRow(event, offset);
      if (isTarget(event)) {
        postTarget?.remove();
        postTarget = line;
        line.classList.add("register-search-hit");
        line.tabIndex = -1;
        line.firstElementChild.prepend(el("div", "元の投稿", "hit-reason"));
      }
      return line;
    };
    const renderPage = (page, offset) => ({items: page.items.map(event => render(event, offset)), more: page.more});
    if (unlinked.pinned) unlinkedRows.body.append(render(unlinked.pinned, target.offset));
    const more = async offset => {
      const page = await readPage(posts, {offset});
      if (live()) return renderPage(page, offset);
    };
    const unlinkedMore = historyPages(unlinkedRows.body, renderPage(unlinked, 0), line => line, more,
      "以前の患者未確定の投稿を表示", live);
    const notes = [];
    if (target && !postTarget) {
      postTarget = unlinked.problem ? readProblem("元の投稿を読み込めませんでした。", unlinked.problem,
        retryOffice(["unlinked"], drawUnlinked)) :
        el("p", "元の投稿は確認した範囲に見つかりませんでした。一覧が変わった可能性があります。", "state-note", {role: "status"});
      postTarget.tabIndex = -1;
      notes.push(postTarget);
    }
    unlinkedBody.replaceChildren(intro, ...notes, unlinkedRows.table, unlinkedMore, linkReview);
    return postTarget;
  };
  const initialPost = drawUnlinked();
  const unlinkedCard = card("患者未確定のMCS投稿", [unlinkedBody], {wide: true});
  const month = el("input"); month.type = "month"; month.value = options.month || monthValue(); month.setAttribute("aria-label", "対象月");
  const settlementBox = el("div");
  let settlementTurn = 0;
  const loadSettlement = async () => {
    const turn = ++settlementTurn, shownMonth = month.value;
    settlementBox.replaceChildren(el("p", "読込中…", "hc-quiet"));
    const live = () => active() && turn === settlementTurn && month.value === shownMonth;
    const readMonth = coopPageReader(api, live, failOffice);
    const data = await readMonth("hc/pharmacy/cooperation/settlement", {month: shownMonth}).catch(() => null);
    if (!live()) return;
    if (!data) {settlementBox.replaceChildren(readProblem("精算の集計を読み込めませんでした。", null, loadSettlement)); return;}
    const rows = rowTable(["患者", "状態", "10割相当", "交通費", "精算額", "精算状態"], {label: "月次精算"});
    for (const row of data.items) {
      const line = el("tr");
      line.append(el("td", null, "", coopPatientButton(row)), el("td", `${COOP_CASE_STATUS[row.status] || row.status}${row.management_no ? `・管理番号${row.management_no}` : ""}`),
                  el("td", row.base_amount == null ? `提案${row.suggested_base_amount ? row.suggested_base_amount.toLocaleString() : "—"}円` : coopYen(row.base_amount)),
                  el("td", coopYen(row.transport_amount)), el("td", row.settlement_amount == null ? "—" : coopYen(row.settlement_amount)));
      const state = el("td"); state.append(el("span", COOP_SETTLEMENT_STATUS[row.settlement_status] || row.settlement_status), " ", settlementActions(row, update));
      line.append(state);
      rows.body.append(line);
    }
    if (!data.items.length) rows.body.append(emptyRow("この月の精算対象はありません。", 6));
    // Office-wide documents are refused in a restricted launch (#1206) — the launch, not the display filter,
    // decides: the button that would always fail is a note instead.
    const copy = hc.officeWide ? coopTemplateButton("確認文を写す", {kind: "settlement", month: shownMonth})
      : el("p", "精算の確認文は事業所全体の文書のため、範囲を限定した起動では写せません。", "hc-note");
    const confirmAll = el("button", "未確認をすべて確認済にする", "text-button"); confirmAll.type = "button";
    confirmAll.disabled = !data.unconfirmed;
    confirmAll.onclick = () => update(data.items.filter(row => row.settlement_status === "unconfirmed"), "confirmed");
    async function update(items, status) {
      const actor = hc.actor, user = hc.user, scope = hc.scope;
      const visible = () => live() && rows.table.isConnected;
      const active = () => visible() && actor === hc.actor && user === hc.user && scope === hc.scope && !closingSession;
      if (!active() || rows.table.inert || !items.length) return;
      rows.table.inert = true;
      confirmAll.disabled = true;
      try {
        for (const row of items) {
          if (!active()) break;
          await hcPost("pharmacy/cooperation/case.update", {id: row.case_id, values: {settlement_status: status}, expected_version: row.version},
            {quiet: true, verify: data => data.record?.case_id === row.case_id && data.record.settlement_status === status});
        }
      } catch (error) {if (active()) fail(error);}
      if (visible() && !closingSession) await loadSettlement();
    }
    // A restricted launch tallies only its in-scope rows: say so, or the partial sum reads as the month total.
    const scoped = hc.officeWide ? "" : "（この起動の範囲内だけの集計です）";
    settlementBox.replaceChildren(el("p", `合計 ${data.case_count}件・精算額 ${coopYen(data.settlement_total)}（交通費 ${coopYen(data.transport_total)}を含む）・未確認 ${data.unconfirmed}件${scoped}`, "hc-note"), rows.table, copy, confirmAll);
  };
  month.onchange = () => {place.month = month.value; return loadSettlement();};
  loadSettlement();
  const periodBar = el("div", null, "hc-inline");
  periodBar.append(el("span", "対象月", "hc-quiet"), month);
  const settlementCard = card("月次精算", [settlementBox], {wide: true});
  const performanceBox = el("div");
  let performanceTurn = 0;
  const loadPerformance = async () => {
    const turn = ++performanceTurn, shownMonth = month.value;
    performanceBox.replaceChildren(el("p", "読込中…", "hc-quiet"));
    const live = () => active() && turn === performanceTurn && month.value === shownMonth;
    const readMonth = coopPageReader(api, live, failOffice);
    const data = await readMonth("hc/pharmacy/cooperation/performance", {month: shownMonth, months: 3}).catch(() => null);
    if (!live()) return;
    if (!data) {performanceBox.replaceChildren(readProblem("実績集計を読み込めませんでした。", null, loadPerformance)); return;}
    const row = data.record;
    // A restricted launch counts only its in-scope rows and gets no draft text (#1206).
    const scoped = hc.officeWide ? [] : [el("p", "（この起動の範囲内だけの集計です）", "hc-note")];
    const facts = el("ul", null, "hc-list");
    for (const text of [`登録患者 ${row.active_patients}人（医療${row.medical_patients}・介護${row.care_patients}・不明${row.unknown_insurance_patients}）`,
      `代行依頼 ${row.request_count}件・応需 ${row.accepted_count}件・応需不可 ${row.declined_count}件`,
      `直接連絡 ${row.direct_contact_count}件・算定できない対応 ${row.nonbillable_count}件`,
      `当日共有 ${row.same_day_report_rate == null ? "未集計" : `${row.same_day_report_rate}%`}・事故等 ${Object.values(row.incident_counts).reduce((sum, value) => sum + value, 0)}件`])
      facts.append(el("li", text));
    const copy = hc.officeWide ? coopTemplateButton("実績報告の下書きを写す", {kind: "performance_report", month: shownMonth, months: 3})
      : el("p", "実績報告の下書きは事業所全体の文書のため、範囲を限定した起動では写せません。", "hc-note");
    const preview = data.text ? [el("pre", data.text, "hc-preview")] : [];
    performanceBox.replaceChildren(...scoped, facts, copy, ...preview);
  };
  loadPerformance();
  month.addEventListener("change", loadPerformance);
  const performanceCard = card("実績報告（3か月）", [el("p", "患者名・生年月日・住所を出さず、患者を特定しない件数だけを集計します。記述欄は手入力です。", "hc-note"), performanceBox], {wide: true});
  updateOverview();
  page.append(overview, tabbedPanels([
    ["work", "対応", [workCard, unlinkedCard]],
    ["patients", "利用患者", [enrollmentHolder]],
    ["settlement", "精算・報告", [periodBar, settlementCard, performanceCard]]], place.tab || "work", {onSelect: tab => {place.tab = tab;}}).node);
  show(page);
  if (focusReturn && initialPost?.isConnected) {
    initialPost.focus({preventScroll: true});
    initialPost.scrollIntoView({block: "center", inline: "nearest"});
  }
}
hcScreens.register("pharmacy.cooperation", {
  label: "在宅協力", order: 66, navGroup: "care", available: () => hc.enabled && hc.meta.modules?.some(module => module.name === "pharmacy"),
  listKind: "none", show: options => showCooperationScreen(options)
});
