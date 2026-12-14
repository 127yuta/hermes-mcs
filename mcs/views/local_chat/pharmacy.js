"use strict";
// Pharmacy module screens: prescription history in the patient register and on the visit sheet.
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/pharmacy/.
// Occupation-specific error wording lives here, not in the core screen.
Object.assign(HC_ERRORS, {
  already_ended: "この期間はすでに終わっています。",
  pharmacist_required: "この確定は薬剤師が行います。薬剤師の資格のある職員でやり直してください。",
  prescription_voided: "取り消し済みの処方は直せません。先に取消しを戻してください。",
  source_merged: "この処方元はすでに別の処方元にまとめられています。まとめ先を選んでください。",
});
function carePlanForm(patientId, record, onSaved, revise = false) {
  const form = el("form", null, "hc-form");
  // 見直しの横並び（#795）: 前の版の内容と、処方の違い・前の版の後に入った訪問の記録の要点を隣に出す
  if (revise && record) {
    const panel = el("div", null, "hc-quiet careplan-review");
    api("hc/pharmacy/care-plan-review", {id: record.plan_id}).then(data => {
      if (!data) return;
      const bits = [];
      const diff = (data.prescription_diff || "").trim();
      const diffHead = el("p"); diffHead.append(el("b", "処方の違い")); bits.push(diffHead);
      for (const line of diff.split("\n").filter(Boolean)) bits.push(el("p", line));
      const notes = (data.record_highlights || []);
      const recHead = el("p"); recHead.append(el("b", "前の版の後に入った訪問の記録")); bits.push(recHead);
      if (!notes.length) bits.push(el("p", "まだありません。"));
      for (const note of notes) bits.push(el("p", `${note.summary}${note.status === "draft" ? "（下書き）" : ""}`));
      panel.replaceChildren(...bits);
    }).catch(() => {});
    const wrap = el("details", null, "card");
    wrap.append(el("summary", "前の版との違い"), panel);
    form.append(wrap);
  }
  const FIELDS = [["disease", "病名", 200], ["policy", "薬学的管理の方針", 500], ["instructed_by", "指示した医師", 100],
    ["instructed_on", "指示の日", "date"], ["instruction_note", "指示の内容", 500], ["consent_on", "同意の日", "date"],
    ["consent_note", "同意の記録", 200], ["first_explanation_on", "最初の説明の日", "date"],
    ["emergency_doc_on", "緊急時の文書の日", "date"], ["management", "管理の内容", 500], ["guidance", "指導の内容", 1000],
    ["frequency", "頻度", 100], ["valid_from", "有効な期間の始まり", "date"]];
  const inputs = {};
  for (const [key, label, kind] of FIELDS) {
    const wrap = el("label", null, "hc-field");
    wrap.append(el("span", label));
    let input;
    if (kind === "date") {input = el("input"); input.type = "date";}
    else {input = el("textarea"); input.rows = 2; input.maxLength = kind;}
    if (record && record[key]) input.value = record[key];
    inputs[key] = input;
    wrap.append(input);
    form.append(wrap);
  }
  const save = el("button", revise ? "見直しの版として保存する" : "保存する", "btn primary"); save.type = "button";
  const state = el("span", "", "hc-quiet");
  save.onclick = async () => {
    const values = Object.fromEntries(FIELDS.map(([key]) => [key, inputs[key].value || ""]));
    try {
      if (revise) {
        await hcPost("pharmacy/care-plan.revise", {id: record.plan_id, values, expected_version: record.version});
      } else if (record) {
        await hcPost("pharmacy/care-plan.update", {id: record.plan_id, values, expected_version: record.version});
      } else {
        await hcPost("pharmacy/care-plan.create", {values: {...values, patient_id: patientId}});
      }
      await onSaved();
    } catch (error) {state.textContent = error.message;}
  };
  form.append(el("div", null, "hc-actions", save, state));
  return form;
}

function visitRecordForm(patientId, record, onSaved, correct = false) {
  const LABELS = [["adherence", "服用の状況"], ["storage", "保管の状況"], ["leftover", "残薬"], ["concurrent", "併用している薬・食品"],
    ["condition_change", "体調の変化"], ["interactions", "相互作用の確かめ"], ["support", "服用の支援"], ["guidance", "指導の内容"],
    ["consultation", "相談・連絡"], ["points", "留意点"], ["patient_specific", "患者個別の確認結果（確定に必須）"]];
  const form = el("form", null, "hc-form");
  const inputs = {};
  if (!record) {
    const visitRow = el("div", null, "hc-inline"), picker = el("select");
    picker.append(el("option", "どの訪問の記録か選ぶ", null, {value: ""}));
    api("hc/visits", {patient: patientId}).then(data => {
      for (const visit of (data.items || []).filter(v => (v.kind || "").startsWith("pharmacy."))) {
        const node = el("option", `${dayLabel(visit.visit_date)}${visit.start_time ? ` ${visit.start_time}` : ""}（${visit.status}）`);
        node.value = String(visit.visit_id); picker.append(node);
      }
    }).catch(() => {});
    visitRow.append(picker);
    inputs.__visit = picker;
    form.append(visitRow);
  }
  for (const [key, label] of LABELS) {
    const wrap = el("label", null, "hc-field");
    wrap.append(el("span", label));
    const input = el("textarea"); input.rows = 2; input.maxLength = 1000;
    if (record) input.value = record[key] || "";
    inputs[key] = input;
    wrap.append(input);
    form.append(wrap);
  }
  const leftoverNone = el("input"); leftoverNone.type = "checkbox";
  if (record && record.leftover_none) leftoverNone.checked = true;
  const noneWrap = el("label", null, "hc-inline"); noneWrap.append(leftoverNone, el("span", "残薬はなかった"));
  form.append(noneWrap);
  let reasonInput = null;
  if (correct) {
    reasonInput = el("input"); reasonInput.placeholder = "訂正の理由（必須）"; reasonInput.maxLength = 200;
    form.append(el("div", null, "hc-inline", reasonInput));
  }
  const save = el("button", correct ? "訂正として保存する" : "保存する", "btn primary"); save.type = "button";
  const state = el("span", "", "hc-quiet");
  save.onclick = async () => {
    const values = Object.fromEntries(LABELS.map(([key]) => [key, inputs[key].value]));
    values.leftover_none = leftoverNone.checked ? 1 : 0;
    try {
      if (correct) {
        if (!reasonInput.value.trim()) {state.textContent = "訂正の理由を入れてください。"; return;}
        await hcPost("pharmacy/visit-record.correct", {id: record.record_id, values, reason: reasonInput.value.trim(),
          expected_version: record.version});
      } else if (record) {
        await hcPost("pharmacy/visit-record.update", {id: record.record_id, values, expected_version: record.version});
      } else {
        if (!inputs.__visit.value) {state.textContent = "どの訪問の記録か選んでください。"; return;}
        await hcPost("pharmacy/visit-record.create", {values: {...values, visit_id: parseInt(inputs.__visit.value, 10), patient_id: patientId}});
      }
      await onSaved();
    } catch (error) {state.textContent = error.message;}
  };
  form.append(el("div", null, "hc-actions", save, state));
  return form;
}


const RX_LINE = [["drug_name", "薬剤名（必須）"], ["dose", "用量"], ["usage", "用法"], ["days", "日数", "number"], ["started_on", "服用開始日", "date"], ["ended_on", "服用終了日", "date"]];
const RX_LINE_KINDS = {regular: "毎日使う薬", prn: "頓用", topical: "外用", injection: "注射", other: "その他"};
const RX_TIMINGS = {morning: "朝", noon: "昼", evening: "夕", bedtime: "眠前", waking: "起床時"};
function rxStructuredRow(line, row) {
  // What kind of medicine, when and how much: filled from the usage text by the server's rules, fixed by hand.
  const box = el("div", null, "rx-structured"), kind = el("select");
  kind.name = "line_kind"; kind.setAttribute("aria-label", "区分");
  kind.append(el("option", "区分（未設定）", null, {value: ""}));
  for (const [value, label] of Object.entries(RX_LINE_KINDS)) kind.append(el("option", label, null, {value}));
  kind.value = line.line_kind || "";
  const times = el("span", null, "rx-timings");
  for (const [value, label] of Object.entries(RX_TIMINGS)) {
    const wrap = el("label", null, "rx-timing"), check = el("input");
    check.type = "checkbox"; check.name = `timing-${value}`; check.checked = (line.timings || []).includes(value);
    wrap.append(check, el("span", label)); times.append(wrap);
  }
  const number = (name, label, value, step) => {
    const input = el("input"); input.type = "number"; input.name = name; input.min = name === "per_day" ? 1 : 0;
    if (step) input.step = step;
    input.placeholder = label; input.setAttribute("aria-label", label);
    if (value != null) input.value = value;
    return input;
  };
  const perDay = number("per_day", "1日の回数", line.per_day), quantity = number("daily_quantity", "1日の量", line.daily_quantity, "any");
  const unit = el("input"); unit.name = "quantity_unit"; unit.placeholder = "単位"; unit.setAttribute("aria-label", "単位"); unit.value = line.quantity_unit || "";
  const interval = number("interval_days", "間隔（日）", line.interval_days);
  const read = el("input"); read.type = "hidden"; read.name = "usage_read"; read.value = line.usage_read || "";
  for (const input of [kind, ...times.querySelectorAll("input"), perDay, quantity, unit, interval])
    input.addEventListener("input", () => { if ([kind, perDay, quantity, unit, interval].some(node => node.value) || times.querySelector("input:checked")) read.value = "manual"; });
  box.append(kind, times, perDay, quantity, unit, interval, read);
  row.append(box);
  return box;
}
async function rxReadUsage(row) {
  // The server reads the fixed spellings; the screen only shows what came back, and the person saves what they keep.
  const dose = row.querySelector('[name="dose"]')?.value || "", usageText = row.querySelector('[name="usage"]')?.value || "";
  if (!dose.trim() && !usageText.trim()) return;
  const data = await api("hc/pharmacy/usage", {dose, usage: usageText}).catch(() => null);
  if (!data || !row.isConnected) return;
  const read = data.read, kind = row.querySelector('[name="line_kind"]'), usageRead = row.querySelector('[name="usage_read"]');
  let filled = false;
  if (read.line_kind && kind && !kind.value) { kind.value = read.line_kind; filled = true; }
  for (const [value] of Object.entries(RX_TIMINGS)) {
    const check = row.querySelector(`[name="timing-${value}"]`);
    if (check && !check.checked && read.timings.includes(value)) { check.checked = true; filled = true; }
  }
  for (const [name, value] of [["per_day", read.per_day], ["daily_quantity", read.daily_quantity], ["interval_days", read.interval_days]]) {
    const input = row.querySelector(`[name="${name}"]`);
    if (input && !input.value && value != null) { input.value = value; filled = true; }
  }
  const unit = row.querySelector('[name="quantity_unit"]');
  if (unit && !unit.value && read.quantity_unit) { unit.value = read.quantity_unit; filled = true; }
  if (filled && usageRead) usageRead.value = "rule";
  const note = row.querySelector(".rx-unread");
  if (note) note.textContent = read.unread.length ? `読めなかった部分: ${read.unread.join("、")}` : "";
}
async function rxFillPeriodEnd(row) {
  // The server counts start + days - 1; the screen only shows what came back as the row's initial value.
  const started = row.querySelector('[name="started_on"]')?.value || "", days = row.querySelector('[name="days"]')?.value || "";
  const end = row.querySelector('[name="ended_on"]');
  if (!end || end.value || !started || !days) return;
  const kind = row.querySelector('[name="line_kind"]')?.value || "";
  if (["prn", "topical", "injection"].includes(kind)) return;  // lines outside the counting stay empty
  const data = await api("hc/pharmacy/period-end", {started_on: started, days}).catch(() => null);
  if (data?.ended_on && row.isConnected && !end.value) end.value = data.ended_on;
}
function rxLineRow(line = {}) {
  const row = el("div", null, "rx-line"), inputs = el("div", null, "hc-inline"), picked = el("p", null, "hc-note"), choices = el("div", null, "rx-choices");
  for (const [key, label, type] of RX_LINE) {
    const input = el("input"); input.name = key; input.placeholder = label; input.setAttribute("aria-label", label); input.type = type || "text"; input.autocomplete = "off";
    input.value = line[key] ?? ""; if (type === "number") {input.min = "1"; input.max = "365";}
    // A date field shows no placeholder, so its name stays visible beside it.
    if (type === "date") {const labelled = el("label", null, "rx-date"); labelled.append(el("span", label), input); inputs.append(labelled);}
    else inputs.append(input);
  }
  const name = inputs.querySelector('[name="drug_name"]');
  // The master code stays with the line it was chosen for; typing a different name drops it.
  const pick = item => {
    row.dataset.code = item.code || ""; row.dataset.system = item.code_system || ""; row.dataset.name = item.name || "";
    picked.textContent = item.code ? `薬剤マスター: ${item.code}` : "";
  };
  pick({code: line.drug_code, code_system: line.code_system, name: line.drug_name});
  name.addEventListener("input", () => {picked.hidden = row.dataset.name !== name.value.trim();});
  const search = el("button", "マスターから選ぶ", "text-button"); search.type = "button";
  search.onclick = async () => {
    const query = name.value.trim();
    if (!query) {choices.replaceChildren(el("p", "薬剤名の一部を入力してから選んでください。", "hc-note")); return;}
    search.disabled = true;
    try {
      const data = await api("drugs", {q: query});
      if (name.value.trim() !== query) return;
      choices.replaceChildren();
      for (const item of data.items) {
        const choice = el("button", [item.name, item.generic_name, item.unit].filter(Boolean).join(" · "), "text-button"); choice.type = "button";
        choice.onclick = () => {name.value = item.name; pick(item); picked.hidden = false; choices.replaceChildren();};
        choices.append(choice);
      }
      if (!data.items.length) choices.append(el("p", data.status === "active" ? "薬剤マスターに一致する薬剤がありません。" : "薬剤マスターが有効になっていないため選べません。薬剤名だけで登録できます。", "hc-note"));
    } catch (error) {choices.replaceChildren(el("p", "薬剤マスターを検索できませんでした。", "hc-note"));}
    finally {search.disabled = false;}
  };
  const usageInput = inputs.querySelector('[name="usage"]');
  if (usageInput) usageInput.addEventListener("blur", () => rxReadUsage(row));
  for (const name of ["started_on", "days"]) {
    const input = inputs.querySelector(`[name="${name}"]`);
    if (input) input.addEventListener("input", () => rxFillPeriodEnd(row));
  }
  const unread = el("p", null, "hc-note rx-unread");
  row.append(unread);
  rxStructuredRow(line, row);
  const remove = el("button", "削除", "text-button"); remove.type = "button"; remove.onclick = () => row.remove();
  inputs.append(search, remove); row.append(inputs, picked, choices);
  return row;
}
function rxLines(form) {
  return [...form.querySelectorAll(".rx-line")].map(row => {
    const value = name => row.querySelector(`[name="${name}"]`).value.trim();
    const line = {drug_name: value("drug_name"), dose: value("dose"), usage: value("usage"), days: value("days") ? Number(value("days")) : null,
      line_kind: value("line_kind"),
      timings: [...row.querySelectorAll(".rx-timings input:checked")].map(check => check.name.replace("timing-", "")),
      per_day: value("per_day") ? Number(value("per_day")) : null,
      daily_quantity: value("daily_quantity") ? Number(value("daily_quantity")) : null,
      quantity_unit: value("quantity_unit"), interval_days: value("interval_days") ? Number(value("interval_days")) : null,
      usage_read: value("usage_read"),
                  started_on: value("started_on") || null, ended_on: value("ended_on") || null};
    if (row.dataset.code && row.dataset.name === line.drug_name) {line.code_system = row.dataset.system; line.drug_code = row.dataset.code;}
    return line;
  });
}
function rxForm(patientId, record, onSaved, copiedFrom = null) {
  const form = el("form", null, "hc-form"), message = el("p", null, "state-note"), lines = el("div");
  if (copiedFrom) {
    const notice = el("p", "処方の内容を写した下書きです。交付日は空いています。保存を押すまで台帳には何も書かれません。", "state-note");
    form.append(notice);
  }
  // The prescription input carries the patient's allergy causes where the entry happens.
  const notice = el("p", null, "hc-caution"); notice.hidden = true; form.append(notice);
  api("hc/patient", {patient: patientId}).then(data => {
    const lines = allergyLines(data.patient.allergies);
    if (lines.length) { notice.textContent = lines.join("　／　"); notice.hidden = false; }
  }).catch(() => {});
  // Picking a source the office already knows keeps spellings folded; free input still works.
  const wrap = el("div", null, "hc-field"), picked = el("div", null, "hc-inline");
  wrap.append(el("span", "過去の処方元から選ぶ", "hc-quiet"), picked); wrap.hidden = true;
  api("hc/pharmacy/sources", {patient: patientId}).then(data => {
    if (!form.isConnected) return;
    const seen = new Set(), ordered = [...(data.patient_items || []), ...(data.items || [])].filter(row => !row.merged_into && !seen.has(row.source_id) && seen.add(row.source_id));
    for (const source of ordered.slice(0, 12)) {
      const choice = el("button", [source.name, source.department].filter(Boolean).join(" · "), "text-button"); choice.type = "button";
      choice.onclick = () => {
        form.querySelector('[name="institution"]').value = source.name;
        form.querySelector('[name="department"]').value = source.department || "";
      };
      picked.append(choice);
    }
    if (picked.childElementCount) wrap.hidden = false;
  }).catch(() => {});
  for (const [key, label, type] of [["issued_on", "処方日（必須）", "date"], ["institution", "医療機関"], ["department", "診療科"], ["prescriber", "処方医"], ["note", "メモ", "textarea"]]) {
    form.append(field([key, label, type], record?.[key], "rx"));
    if (key === "department") form.append(wrap);
  }
  for (const line of record?.lines || [{}]) lines.append(rxLineRow(line));
  const more = el("button", "薬剤を追加", "text-button"); more.type = "button"; more.onclick = () => lines.append(rxLineRow());
  const save = el("button", record && !copiedFrom ? "保存" : "登録", "button button-primary");
  // One dosing start date for the sheet, copied into empty line rows; each line can differ afterwards.
  const masterWrap = el("div", null, "hc-field"), master = el("input");
  master.type = "date"; master.setAttribute("aria-label", "服用開始日（まとめて）");
  masterWrap.append(el("span", "服用開始日（入れると空の行すべてに入り、行ごとに変えられます）", "hc-quiet"), master);
  master.addEventListener("input", () => {
    for (const row of lines.querySelectorAll(".rx-line")) {
      const input = row.querySelector('[name="started_on"]');
      if (input && !input.value) { input.value = master.value; rxFillPeriodEnd(row); }
    }
  });
  form.append(el("h4", "薬剤"), masterWrap, lines, more, save, message);
  // The pharmacist confirms the dosing periods; editing dates or days afterwards drops the confirmation.
  if (record && !copiedFrom) {
    const state = el("div", null, "hc-inline");
    const label = el("span", record.period_confirmed_at ? "服用期間は確定済みです" : "服用期間は確定待ちです",
                     record.period_confirmed_at ? "hc-quiet" : "hc-caution");
    state.append(label);
    if (!record.period_confirmed_at && !record.voided_at) {
      const go = el("button", "服用期間を確定する（薬剤師）", "text-button"); go.type = "button";
      go.onclick = async () => {
        go.disabled = true;
        try {
          await hcPost("pharmacy/prescription.confirm-periods", {id: record.prescription_id, expected_version: record.version});
          await onSaved(record);
        } catch (error) { fail(error); go.disabled = false; }
      };
      state.append(go);
    }
    form.append(state);
  }
  let current = record && !copiedFrom ? record : null;
  form.onsubmit = async event => {
    event.preventDefault(); save.disabled = true; message.textContent = "";
    for (const node of form.querySelectorAll(".invalid")) node.classList.remove("invalid");
    const values = {issued_on: form.querySelector('[name="issued_on"]').value, institution: form.querySelector('[name="institution"]').value,
                    department: form.querySelector('[name="department"]').value,
                    prescriber: form.querySelector('[name="prescriber"]').value, note: form.querySelector('[name="note"]').value, lines: rxLines(form)};
    let data;
    try {
      data = current ? await hcPost("pharmacy/prescription.update", {id: current.prescription_id, values, expected_version: current.version})
                     : await hcPost("pharmacy/prescription.create", {values: {...values, patient_id: patientId, ...(copiedFrom ? {copied_from: copiedFrom} : {})}});
    } catch (error) {
      saveFailed(error, save, message, !current);
      for (const name of error.fields || []) {
        const [top, index, key] = name.split(".");
        const target = top === "lines" && index ? lines.children[Number(index) - 1]?.querySelector(`[name="${key || "drug_name"}"]`) : form.querySelector(`[name="${top}"]`);
        (target?.closest(".hc-field") || target)?.classList.add("invalid");
      }
      return;
    }
    current = data.record;
    await afterSave(save, message, onSaved);
  };
  return form;
}
function rxTable(lines) {
  // One 服用期間 column holds both dates, so the headings match the cells.
  const labels = [...RX_LINE.slice(0, 4).map(([, label]) => label.replace("（必須）", "")), "服用期間", "区分"];
  const {table, body} = rowTable(labels);
  for (const line of lines) {
    const row = el("tr");
    // Each cell names its field, which phones show in place of the hidden column headings.
    const period = line.started_on || line.ended_on ? `${line.started_on ? dayLabel(line.started_on) : ""}〜${line.ended_on ? dayLabel(line.ended_on) : ""}` : "";
    const kind = line.line_kind ? RX_LINE_KINDS[line.line_kind] || "" : "未設定";
    [line.drug_name, line.dose, line.usage, line.days ? `${line.days}日分` : "", period, kind].forEach((value, index) => {
      const cell = el("td", value || "—", value ? null : "hc-none"); cell.dataset.label = labels[index]; row.append(cell);
    });
    body.append(row);
  }
  table.classList.add("rx-table");
  return table;
}
function rxSummary(rx) {
  const box = el("div", null, "rx-summary"), head = el("div", null, "rx-head");
  head.append(el("b", dayLabel(rx.issued_on)), el("span", [rx.institution, rx.department, rx.prescriber].filter(Boolean).join(" · ") || "医療機関・処方医は未登録", "hc-quiet"));
  if (rx.voided_at) head.append(el("span", `取消し（${RX_VOID_KINDS[rx.void_kind] || rx.void_kind}）`, "hc-caution"));
  box.append(head, rxTable(rx.lines));
  if (rx.note) box.append(el("p", rx.note, "hc-note"));
  return box;
}


// ---------- 在宅協力薬局 ----------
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
const COOP_ENROLLMENT_FORM = [
  ["status", "制度の利用状態", "select", COOP_STATUS], ["contracted", "患者との契約", "checkbox", false], ["contracted_on", "契約日", "date"],
  ["patient_explained", "患者・家族への説明と事前同意", "checkbox", false],
  ["professions_explained", "関係職種への説明", "checkbox", false],
  ["professions_explained_detail", "説明した職種"],
  ["initial_document_delivered", "初回交付文書を交付", "checkbox", false], ["initial_document_delivered_on", "初回交付日", "date"],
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
function coopCaseValues(values) {
  for (const key of ["base_amount", "transport_amount", "rate_percent"]) {
    if (values[key] === "") values[key] = key === "base_amount" ? null : key === "transport_amount" ? 0 : 150;
    else values[key] = Number(values[key]);
  }
  values.physician_requested = values.physician_requested === "yes" ? 1 : values.physician_requested === "no" ? 0 : null;
  return values;
}
function coopCaseForm(patientId, record, onSaved) {
  const shaped = record ? {...record,
    physician_requested: record.physician_requested == null ? "unknown" : record.physician_requested ? "yes" : "no",
    base_amount: record.base_amount ?? "", transport_amount: record.transport_amount ?? 0, rate_percent: record.rate_percent ?? 150} : null;
  const form = recordForm("pharmacy/cooperation/case", COOP_CASE_FORM, shaped, onSaved,
    {fixed: {patient_id: patientId}, idField: "case_id", transform: coopCaseValues,
     groups: specGroups(COOP_CASE_FORM, [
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
    hint.textContent = `点数表の提案額は ${suggested.toLocaleString()}円です。精算条件は未確定のため、入力前に確認してください。`;
    apply.hidden = false;
  };
  apply.onclick = () => {if (suggested != null) base.value = String(suggested);};
  category.addEventListener("change", refreshSuggestion); band.addEventListener("change", refreshSuggestion);
  form.append(hint, apply);
  refreshSuggestion();
  return form;
}
function coopEnrollmentForm(patientId, record, onSaved) {
  const form = el("form", null, "hc-form"), message = el("p", null, "state-note");
  for (const item of COOP_ENROLLMENT_FORM) form.append(field(item, record?.[item[0]], "cooperation"));
  if (!record) form.querySelector('[name="backup_pharmacy_name"]').value = "八幡薬剤師会薬局";
  const save = el("button", record ? "保存" : "制度利用を登録", "button button-primary");
  form.append(save, message);
  form.onsubmit = async event => {
    event.preventDefault(); save.disabled = true; message.textContent = "";
    try {
      const values = formValues(form, COOP_ENROLLMENT_FORM);
      values.patient_id = patientId;
      await hcPost("pharmacy/cooperation/enrollment.save", {values, expected_version: record?.version ?? null});
      await afterSave(save, message, onSaved);
    } catch (error) {
      saveFailed(error, save, message, !record);
      for (const name of error.fields || []) form.querySelector(`[name="${name}"]`)?.closest(".hc-field")?.classList.add("invalid");
    }
  };
  return form;
}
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
function coopTriStateShape(record) {
  if (!record) return null;
  const shaped = {...record};
  for (const key of ["terminal_cancer_or_injectable_narcotics", "medical_narcotics", "pca", "sterile", "distance_within_16km"])
    shaped[key] = record[key] == null ? "unknown" : record[key] ? "yes" : "no";
  return shaped;
}
function coopProfileValues(values) {
  for (const key of ["terminal_cancer_or_injectable_narcotics", "medical_narcotics", "pca", "sterile", "distance_within_16km"])
    values[key] = values[key] === "yes" ? 1 : values[key] === "no" ? 0 : null;
  return values;
}
function coopProfileForm(patientId, record, onSaved) {
  const shaped = coopTriStateShape(record);
  const form = el("form", null, "hc-form hc-form-grouped"), message = el("p", null, "state-note");
  for (const [title, fields] of specGroups(COOP_PROFILE_FORM, [
    ["識別・連絡", ["management_no", "shared_address", "shared_contact", "emergency_contact", "nursing_contact", "caremanager_contact", "other_professions_contact"]],
    ["医療・保険", ["insurance_type", "care_level", "primary_doctor_name", "primary_doctor_institution", "primary_doctor_after_hours", "visit_frequency"]],
    ["服薬・リスク", ["plan_summary", "medication_history_summary", "medication_management_note", "allergy_side_effect", "interaction_note",
      "terminal_cancer_or_injectable_narcotics", "medical_narcotics", "narcotics_note", "pca", "sterile"]],
    ["訪問時", ["visit_caution", "distance_within_16km"]]])) {
    const group = el("fieldset", null, "hc-group"), grid = el("div", null, "hc-group-fields");
    grid.append(...fields.map(item => field(item, shaped?.[item[0]], "cooperation-profile")));
    group.append(el("legend", title), grid); form.append(group);
  }
  const save = el("button", record ? "保存" : "患者情報を登録", "button button-primary");
  form.append(save, message);
  form.onsubmit = async event => {
    event.preventDefault(); save.disabled = true; message.textContent = "";
    try {
      const values = coopProfileValues(formValues(form, COOP_PROFILE_FORM));
      values.patient_id = patientId;
      await hcPost("pharmacy/cooperation/profile.save", {values, expected_version: record?.version ?? null});
      await afterSave(save, message, onSaved);
    } catch (error) {
      saveFailed(error, save, message, !record);
      for (const name of error.fields || []) form.querySelector(`[name="${name}"]`)?.closest(".hc-field")?.classList.add("invalid");
    }
  };
  return form;
}
const COOP_CONTACT_FORM = [
  ["received_at", "受付日時"], ["receiver_name", "受けた者"], ["caller_kind", "連絡してきた方", "select", COOP_CALLER],
  ["caller_detail", "連絡者の詳細"], ["subject", "用件", "textarea"], ["core_contact_result", "基幹薬局への連絡結果", "textarea"],
  ["response_kind", "当薬局の対応", "select", COOP_CONTACT_RESPONSE], ["response_detail", "対応の詳細", "textarea"], ["note", "メモ", "textarea"]];
function coopContactForm(patientId, record, onSaved) {
  return recordForm("pharmacy/cooperation/contact", COOP_CONTACT_FORM, record, onSaved,
    {fixed: {patient_id: patientId}, idField: "contact_id"});
}
const COOP_INCIDENT_FORM = [
  ["incident_kind", "種別", "select", COOP_INCIDENT_KIND], ["occurred_at", "発生日時"], ["scene", "発生した場面", "select", COOP_INCIDENT_SCENE],
  ["summary", "内容（事実のみ）", "textarea"], ["patient_impact", "患者への影響", "select", COOP_INCIDENT_IMPACT],
  ["response", "行った対応", "textarea"], ["explanation_state", "主治医・家族への説明", "select", COOP_EXPLANATION],
  ["cause", "原因と考えられること", "textarea"], ["prevention", "再発防止策", "textarea"],
  ["report_state", "報告状態", "select", COOP_REPORT_STATE]];
function coopIncidentForm(patientId, record, onSaved) {
  return recordForm("pharmacy/cooperation/incident", COOP_INCIDENT_FORM, record, onSaved,
    {fixed: {patient_id: patientId}, idField: "incident_id"});
}
async function copyCoopTemplate(button, params) {
  button.disabled = true;
  const old = button.textContent;
  try {
    const data = await api("hc/pharmacy/cooperation/template", params);
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(data.text);
    else {
      const area = el("textarea"); area.value = data.text; area.style.position = "fixed"; area.style.opacity = "0";
      document.body.append(area); area.select(); document.execCommand("copy"); area.remove();
    }
    button.textContent = "写しました";
    setTimeout(() => {button.textContent = old;}, 1600);
  } catch (error) {
    button.textContent = old;
    fail(error);
  } finally {button.disabled = false;}
}
function coopTemplateButton(label, params) {
  const button = el("button", label, "text-button"); button.type = "button";
  button.onclick = () => copyCoopTemplate(button, params);
  return button;
}
function coopChecklist(record) {
  const missing = [];
  if (!record?.contracted && !record?.contracted_on) missing.push("契約");
  if (!record?.patient_explained) missing.push("患者説明");
  if (!record?.professions_explained) missing.push("職種説明");
  if (!record?.initial_document_delivered) missing.push("初回文書");
  return missing;
}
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
  const amount = row.settlement_amount == null ? "" : `${row.settlement_amount.toLocaleString()}円`;
  return [coopStateText(row), row.requested_at ? row.requested_at.slice(0, 16).replace("T", " ") : "手入力",
          clipped(row.reason || row.request_details), amount];
}
const COOP_EVENT_KIND = {plan_share: "計画共有", request: "依頼", availability: "可否回答", report: "訪問報告",
  plan_change: "変更共有", urgent: "急変連絡", settlement_confirmation: "精算確認", direct_contact: "直接連絡", termination: "連携終了"};
function coopEventList(caseId, holder) {
  api("hc/pharmacy/cooperation/case", {id: caseId}).then(data => {
    if (!holder.isConnected) return;
    if (!data.events.length) {holder.replaceChildren(el("p", "この案件に対応付いたMCS投稿はありません。", "hc-quiet")); return;}
    const list = el("ul", null, "hc-identity-list");
    for (const event of data.events) {
      const item = el("li");
      item.append(el("span", `テンプレート${event.template_no}・${COOP_EVENT_KIND[event.event_kind] || event.event_kind}`),
        el("span", ` ${event.posted_at ? event.posted_at.slice(0, 16).replace("T", " ") : "日時不明"}・${event.organization || event.sender_name || "送信者不明"}`, "hc-quiet"));
      if (event.project_id) {
        const open = el("button", "部屋を開く", "reply-link"); open.type = "button"; open.onclick = () => openMcs(event.project_id).catch(fail);
        item.append(" ", open);
      }
      list.append(item);
    }
    holder.replaceChildren(el("h4", "取り込んだMCS投稿"), list);
  }).catch(() => {if (holder.isConnected) holder.replaceChildren(el("p", "MCS投稿の対応付けを読み込めませんでした。", "state-note"));});
}

function coopCaseEditor(patientId, row, reload) {
  const wrap = el("div");
  const tools = el("div", null, "hc-inline");
  tools.append(coopTemplateButton("依頼文を写す", {kind: "request", patient: patientId, case: row.case_id}),
               coopTemplateButton("返信文を写す", {kind: "availability", patient: patientId, case: row.case_id}),
               coopTemplateButton("報告文を写す", {kind: "report", patient: patientId, case: row.case_id}));
  const events = el("div"); coopEventList(row.case_id, events);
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
function coopPatientSection(patientId, current) {
  return registerSection("在宅協力薬局", async (box, reload) => {
    const [enrollmentAnswer, caseAnswer, eventAnswer, profileAnswer, contactAnswer, incidentAnswer] = await Promise.all([
      api("hc/pharmacy/cooperation/enrollment", {patient: patientId}).catch(() => null),
      api("hc/pharmacy/cooperation/cases", {patient: patientId}).catch(() => null),
      api("hc/pharmacy/cooperation/events", {patient: patientId}).catch(() => null),
      api("hc/pharmacy/cooperation/profile", {patient: patientId}).catch(() => null),
      api("hc/pharmacy/cooperation/contacts", {patient: patientId}).catch(() => null),
      api("hc/pharmacy/cooperation/incidents", {patient: patientId}).catch(() => null)]);
    if (!current()) return;
    if (!enrollmentAnswer || !caseAnswer || !eventAnswer || !profileAnswer || !contactAnswer || !incidentAnswer) {box.replaceChildren(el("p", "在宅協力薬局の記録を読み込めませんでした。", "state-note")); return;}
    const enrollment = enrollmentAnswer.record, nodes = [];
    const summary = el("div", null, "hc-inline");
    if (enrollment) {
      summary.append(chip(COOP_STATUS[enrollment.status] || enrollment.status, enrollment.status === "active" ? "info" : "muted"));
      const missing = coopChecklist(enrollment);
      summary.append(el("span", missing.length ? `未完了: ${missing.join("・")}` : "開始手続きはそろっています", missing.length ? "visit-caution" : "hc-quiet"));
      const edit = el("button", "制度利用を編集", "text-button"); edit.type = "button";
      const holder = el("div"); edit.onclick = () => {
        holder.hidden = !holder.hidden;
        if (!holder.hidden && !holder.firstChild) holder.append(coopEnrollmentForm(patientId, enrollment, reload));
      };
      nodes.push(summary, edit, holder);
    } else {
      nodes.push(el("p", "制度利用はまだ登録されていません。契約・説明・初回文書の進捗をここで管理します。", "hc-quiet"),
                 coopEnrollmentForm(patientId, null, reload));
    }
    const notices = (eventAnswer.items || []).filter(event => !event.case_id).slice(0, 3);
    for (const event of notices)
      nodes.push(el("p", `${COOP_EVENT_KIND[event.event_kind] || "MCS投稿"}・${event.posted_at ? event.posted_at.slice(0, 16).replace("T", " ") : "日時不明"}`, event.event_kind === "urgent" ? "visit-caution" : "hc-note"));
    if (enrollment?.status === "ended")
      nodes.push(el("p", `連携は終了しています${enrollment.ended_on ? `（${enrollment.ended_on}）` : ""}。新しい代行依頼は登録できません。`, "visit-caution"));
    const tools = el("div", null, "hc-inline");
    tools.append(coopTemplateButton("計画共有文を写す", {kind: "plan_share", patient: patientId}),
                 coopTemplateButton("変更共有文を写す", {kind: "plan_change", patient: patientId}),
                 coopTemplateButton("急変連絡文を写す", {kind: "urgent", patient: patientId}),
                 coopTemplateButton("連携終了文を写す", {kind: "termination", patient: patientId}));
    nodes.push(coopDetails("MCSに貼る文面", "必要なときだけ開きます", [tools]));
    const profile = profileAnswer.record, profileNodes = [];
    const profileLine = el("div", null, "hc-inline");
    profileLine.append(el("strong", "患者情報"),
      el("span", profile?.management_no ? `管理番号 ${profile.management_no}` : "管理番号 未登録", profile?.management_no ? "hc-quiet" : "visit-caution"));
    if (profileAnswer.missing?.length) profileLine.append(el("span", `不足: ${profileAnswer.missing.join("・")}`, "visit-caution"));
    else profileLine.append(el("span", "共有に必要な項目はそろっています", "hc-quiet"));
    profileNodes.push(profileLine);
    if (profile) profileNodes.push(el("p", [
      profile.insurance_type === "medical" ? "医療保険" : profile.insurance_type === "care" ? "介護保険" : "保険区分不明",
      profile.primary_doctor_name ? `主治医 ${profile.primary_doctor_name}` : null,
      profile.visit_frequency ? `訪問 ${profile.visit_frequency}` : null,
      profile.terminal_cancer_or_injectable_narcotics ? "末期悪性腫瘍・注射麻薬あり" : null,
      profile.medical_narcotics ? "医療用麻薬あり" : null].filter(Boolean).join("・"), "hc-note"));
    const profileEdit = el("button", profile ? "患者情報を編集" : "患者情報を登録", "text-button"); profileEdit.type = "button";
    const profileHolder = el("div"); profileHolder.hidden = true;
    profileEdit.onclick = () => {
      profileHolder.hidden = !profileHolder.hidden;
      if (!profileHolder.hidden && !profileHolder.firstChild) profileHolder.append(coopProfileForm(patientId, profile, reload));
    };
    profileNodes.push(profileEdit, profileHolder);
    if (profileAnswer.patient_proposals?.length) {
      const apply = el("button", "空欄の患者登録に反映", "text-button"); apply.type = "button";
      apply.onclick = async () => {
        apply.disabled = true;
        try {
          // the versions this screen already showed — no second read that could differ from what was confirmed
          await hcPost("pharmacy/cooperation/profile.apply-patient", {patient: patientId,
            expected_version: profileAnswer.patient_version, expected_profile_version: profile.version});
          await reload();
        } catch (error) {apply.disabled = false; fail(error);}
      };
      profileNodes.push(el("p", "共有情報で埋められる患者登録の空欄:", "hc-note"),
        ...profileAnswer.patient_proposals.map(item => el("p", `${item.label}: ${item.proposed}`, "hc-note")), apply);
    }
    const profileMissing = profileAnswer.missing || [];
    const profileDetail = `${profile?.management_no ? `管理番号 ${profile.management_no}` : "管理番号未登録"}${profileMissing.length ? `・不足${profileMissing.length}項目` : "・共有項目はそろっています"}`;
    nodes.push(coopDetails("患者情報", profileDetail, profileNodes, !profile || !profile.management_no || profileMissing.length > 0));
    const contactRows = rowTable(["受付", "連絡者", "用件", "対応"]);
    const contactRow = row => expandRow([row.received_at || "—", COOP_CALLER[row.caller_kind] || row.caller_kind, clipped(row.subject), COOP_CONTACT_RESPONSE[row.response_kind] || row.response_kind],
      () => {
        const wrap = el("div"), line = el("div", null, "hc-inline");
        line.append(coopTemplateButton("直接連絡文を写す", {kind: "direct_contact", patient: patientId, contact: row.contact_id}));
        wrap.append(line, coopContactForm(patientId, row, reload));
        return wrap;
      }, 4);
    if (!contactAnswer.items.length) contactRows.body.append(emptyRow("直接連絡の記録はまだありません。", 4));
    const contactAdd = adder("＋ 直接連絡を記録", () => coopContactForm(patientId, null, reload));
    nodes.push(coopDetails("直接連絡", `${contactAnswer.items.length}${contactAnswer.more ? "件以上" : "件"}`, [
      contactRows.table,
      historyPages(contactRows.body, contactAnswer, contactRow, offset => api("hc/pharmacy/cooperation/contacts", {patient: patientId, offset}), "以前の直接連絡を表示", current),
      contactAdd.button, contactAdd.area]));
    const incidentRows = rowTable(["発生", "種別", "場面", "報告"]);
    const incidentRow = row => expandRow([row.occurred_at || "—", COOP_INCIDENT_KIND[row.incident_kind] || row.incident_kind, COOP_INCIDENT_SCENE[row.scene] || row.scene, COOP_REPORT_STATE[row.report_state] || row.report_state],
      () => {
        const wrap = el("div"), line = el("div", null, "hc-inline");
        line.append(coopTemplateButton("報告文を写す", {kind: "incident_report", incident: row.incident_id}));
        wrap.append(line, coopIncidentForm(patientId, row, reload));
        return wrap;
      }, 4);
    if (!incidentAnswer.items.length) incidentRows.body.append(emptyRow("事故・ヒヤリハット・苦情の記録はまだありません。", 4));
    const incidentAdd = adder("＋ 事故・苦情を記録", () => coopIncidentForm(patientId, null, reload));
    nodes.push(coopDetails("事故・ヒヤリハット・苦情", `${incidentAnswer.items.length}${incidentAnswer.more ? "件以上" : "件"}・報告文では管理番号を使います`, [
      el("p", "報告文には氏名・生年月日・住所を書かず、患者は管理番号で示します。", "hc-note"), incidentRows.table,
      historyPages(incidentRows.body, incidentAnswer, incidentRow, offset => api("hc/pharmacy/cooperation/incidents", {patient: patientId, offset}), "以前の記録を表示", current),
      incidentAdd.button, incidentAdd.area]));
    if (caseAnswer.items.length)
      nodes.push(el("p", `過去の代行案件 ${caseAnswer.items.length}${caseAnswer.more ? "件以上" : "件"}。同一患者への頻回代行はできないため、今回も臨時の事情があるか確認してください。`, "hc-note"));
    const {table, body} = rowTable(["状態", "依頼日時", "内容", "精算"]);
    const caseRow = row => expandRow(coopCaseSummary(row), () => coopCaseEditor(patientId, row, reload), 4);
    if (!caseAnswer.items.length) body.append(emptyRow("代行案件はまだありません。", 4));
    box.replaceChildren(...nodes, table,
      historyPages(body, caseAnswer, caseRow, offset => api("hc/pharmacy/cooperation/cases", {patient: patientId, offset}), "以前の代行案件を表示", current));
  }, {label: "＋ 代行案件を登録する", form: added => coopCaseForm(patientId, null, added)});
}
async function markCoopSettlement(row, settlementStatus, reload) {
  await hcPost("pharmacy/cooperation/case.update", {
    id: row.case_id, values: {settlement_status: settlementStatus}, expected_version: row.version});
  await reload();
}
function settlementActions(row, reload) {
  const box = el("span", null, "hc-inline");
  for (const [status, label] of [["confirmed", "確認"], ["invoiced", "請求"], ["paid", "支払"]]) {
    if (row.settlement_status === status) continue;
    const button = el("button", label, "reply-link"); button.type = "button";
    button.onclick = async event => {
      event.stopPropagation(); button.disabled = true;
      try {await markCoopSettlement(row, status, reload);} catch (error) {button.disabled = false; fail(error);}
    };
    box.append(button);
  }
  return box;
}

function monthValue(date = new Date()) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}`;
}
async function showCooperationScreen(options = {}) {
  const current = hcScreen(); markPatient(null);
  shell.heading("在宅協力薬局", "案件と精算");
  hcMain(el("p", "読込中…", "empty"));
  const [enrollments, requested, accepted, unlinked] = await Promise.all([
    api("hc/pharmacy/cooperation/enrollments").catch(() => null),
    api("hc/pharmacy/cooperation/cases", {status: "requested"}).catch(() => null),
    api("hc/pharmacy/cooperation/cases", {status: "accepted"}).catch(() => null),
    api("hc/pharmacy/cooperation/events/unlinked").catch(() => null)]);
  if (!current()) return;
  if (!enrollments || !requested || !accepted || !unlinked) {
    hcMain(el("p", "在宅協力薬局の記録を読み込めませんでした。「更新」で読み直してください。", "empty state-note")); return;
  }
  const page = el("div");
  const preparing = enrollments.items.filter(row => coopChecklist(row).length && row.status !== "ended");
  const enrollmentRows = rowTable(["患者", "管理番号", "状態", "未完了"]);
  for (const row of enrollments.items) {
    const line = el("tr"), open = el("button", row.patient_name, "hc-toggle"); open.type = "button";
    open.onclick = () => {hc.patientView = "register"; showHcPatient(row.patient_id, "edit");};
    const missing = coopChecklist(row);
    const issues = [...missing, ...(row.profile_missing || [])];
    const first = el("td"); first.append(open);
    line.append(first, el("td", row.management_no || "未登録", row.management_no ? null : "visit-caution"),
                el("td", COOP_STATUS[row.status] || row.status),
                el("td", issues.length ? issues.join("・") : "完了", issues.length ? "visit-caution" : null));
    enrollmentRows.body.append(line);
  }
  if (!enrollments.items.length) enrollmentRows.body.append(emptyRow("制度利用の患者はまだいません。", 4));
  const enrollmentCard = card(`制度利用 ${enrollments.items.length}件${preparing.length ? `・手続き不足 ${preparing.length}件` : ""}`, [enrollmentRows.table], {wide: true});
  const workRows = rowTable(["患者", "状態", "依頼日時", "内容"]);
  const openCount = requested.items.length + accepted.items.length;
  const workRow = row => {
    const line = el("tr"), open = el("button", row.patient_name || `患者${row.patient_id}`, "hc-toggle"); open.type = "button";
    open.onclick = () => {hc.patientView = "register"; showHcPatient(row.patient_id, "edit");};
    const first = el("td"); first.append(open);
    line.append(first, el("td", coopStateText(row)), el("td", row.requested_at ? row.requested_at.slice(0, 16).replace("T", " ") : "—"),
                el("td", row.reason || row.request_details || "—"));
    return line;
  };
  // requested first, then accepted: one tbody each so older pages stay inside their own group
  const requestedBody = el("tbody"), acceptedBody = el("tbody");
  workRows.table.append(requestedBody, acceptedBody);
  workRows.body.remove();
  if (!openCount) requestedBody.append(emptyRow("回答待ち・訪問後報告待ちの案件はありません。", 4));
  const requestedMore = historyPages(requestedBody, requested, workRow,
    offset => api("hc/pharmacy/cooperation/cases", {status: "requested", offset}), "以前の依頼中を表示", current);
  const acceptedMore = historyPages(acceptedBody, accepted, workRow,
    offset => api("hc/pharmacy/cooperation/cases", {status: "accepted", offset}), "以前の引受け済を表示", current);
  const workCard = card("滞留の確認", [el("p", "依頼中は可否回答、引受け済は訪問後報告を確認してください。MCSで緊急度が高いものは電話連絡も確認します。", "hc-note"), workRows.table, requestedMore, acceptedMore], {wide: true});
  const unlinkedRows = rowTable(["種類", "日時", "投稿元", "内容"]);
  const unlinkedRow = event => {
    const line = el("tr");
    const first = el("td"), open = el("button", `テンプレート${event.template_no}`, "hc-toggle"); open.type = "button";
    open.onclick = () => openMcs(event.project_id).catch(fail); first.append(open);
    const excerpt = el("td"); excerpt.append(clipped((event.body_excerpt || "").replace(/\n/g, " ")));
    line.append(first, el("td", event.posted_at ? event.posted_at.slice(0, 16).replace("T", " ") : "—"),
                el("td", event.organization || event.sender_name || "—"), excerpt);
    return line;
  };
  if (!unlinked.items.length) unlinkedRows.body.append(emptyRow("患者未確定のMCS投稿はありません。", 4));
  const linkReview = el("button", "MCSとの対応付けを確認", "text-button"); linkReview.type = "button";
  linkReview.onclick = () => setScreen("patients", {view: "register", section: "links"});
  const unlinkedMore = historyPages(unlinkedRows.body, unlinked, unlinkedRow,
    offset => api("hc/pharmacy/cooperation/events/unlinked", {offset}), "以前の患者未確定の投稿を表示", current);
  const unlinkedCard = card("患者未確定のMCS投稿", [el("p", "患者の部屋と対応付くと、次の定期処理で案件へ反映します。施設共用部屋には自動で患者を割り当てません。", "hc-note"), unlinkedRows.table, unlinkedMore, linkReview], {wide: true});
  const month = el("input"); month.type = "month"; month.value = options.month || monthValue(); month.setAttribute("aria-label", "対象月");
  const settlementBox = el("div");
  let settlementTurn = 0;
  const loadSettlement = async () => {
    const turn = ++settlementTurn, shownMonth = month.value;
    settlementBox.replaceChildren(el("p", "読込中…", "hc-quiet"));
    const data = await api("hc/pharmacy/cooperation/settlement", {month: shownMonth}).catch(() => null);
    if (turn !== settlementTurn || !current()) return;
    if (!data) {settlementBox.replaceChildren(el("p", "精算の集計を読み込めませんでした。", "state-note")); return;}
    const rows = rowTable(["患者", "状態", "10割相当", "交通費", "精算額", "精算状態"]);
    for (const row of data.items) {
      const line = el("tr"), open = el("button", row.patient_name || `患者${row.patient_id}`, "hc-toggle"); open.type = "button";
      open.onclick = () => {hc.patientView = "register"; showHcPatient(row.patient_id, "edit");};
      const first = el("td"); first.append(open);
      line.append(first, el("td", `${COOP_CASE_STATUS[row.status] || row.status}${row.management_no ? `・管理番号${row.management_no}` : ""}`), el("td", row.base_amount == null ? `提案${row.suggested_base_amount ? row.suggested_base_amount.toLocaleString() : "—"}円` : `${row.base_amount.toLocaleString()}円`),
                  el("td", `${row.transport_amount.toLocaleString()}円`), el("td", row.settlement_amount == null ? "—" : `${row.settlement_amount.toLocaleString()}円`));
      const state = el("td"); state.append(el("span", COOP_SETTLEMENT_STATUS[row.settlement_status] || row.settlement_status), " ", settlementActions(row, loadSettlement));
      line.append(state);
      rows.body.append(line);
    }
    if (!data.items.length) rows.body.append(emptyRow("この月の精算対象はありません。", 6));
    const copy = coopTemplateButton("確認文を写す", {kind: "settlement", month: shownMonth});
    const confirmAll = el("button", "未確認をすべて確認済にする", "text-button"); confirmAll.type = "button";
    confirmAll.disabled = !data.unconfirmed;
    confirmAll.onclick = async () => {
      confirmAll.disabled = true;
      try {
        for (const row of data.items.filter(item => item.settlement_status === "unconfirmed"))
          await hcPost("pharmacy/cooperation/case.update", {id: row.case_id, values: {settlement_status: "confirmed"}, expected_version: row.version});
      } catch (error) {fail(error);}
      // confirmed or not, the table shows what the ledger actually holds now
      await loadSettlement();
    };
    settlementBox.replaceChildren(el("p", `合計 ${data.case_count}件・精算額 ${data.settlement_total.toLocaleString()}円（交通費 ${data.transport_total.toLocaleString()}円を含む）・未確認 ${data.unconfirmed}件`, "hc-note"), rows.table, copy, confirmAll);
  };
  month.onchange = loadSettlement;
  loadSettlement();
  const periodBar = el("div", null, "hc-inline");
  periodBar.append(el("span", "対象月", "hc-quiet"), month);
  const settlementCard = card("月次精算", [settlementBox], {wide: true});
  const performanceBox = el("div");
  let performanceTurn = 0;
  const loadPerformance = async () => {
    const turn = ++performanceTurn, shownMonth = month.value;
    performanceBox.replaceChildren(el("p", "読込中…", "hc-quiet"));
    const data = await api("hc/pharmacy/cooperation/performance", {month: shownMonth, months: 3}).catch(() => null);
    if (turn !== performanceTurn || !current()) return;
    if (!data) {performanceBox.replaceChildren(el("p", "実績集計を読み込めませんでした。", "state-note")); return;}
    const row = data.record;
    const facts = el("ul", null, "hc-list");
    for (const text of [`登録患者 ${row.active_patients}人（医療${row.medical_patients}・介護${row.care_patients}・不明${row.unknown_insurance_patients}）`,
      `代行依頼 ${row.request_count}件・応需 ${row.accepted_count}件・応需不可 ${row.declined_count}件`,
      `直接連絡 ${row.direct_contact_count}件・算定できない対応 ${row.nonbillable_count}件`,
      `当日共有 ${row.same_day_report_rate == null ? "未集計" : `${row.same_day_report_rate}%`}・事故等 ${Object.values(row.incident_counts).reduce((sum, value) => sum + value, 0)}件`])
      facts.append(el("li", text));
    const copy = coopTemplateButton("実績報告の下書きを写す", {kind: "performance_report", month: shownMonth, months: 3});
    const preview = el("pre", data.text, "hc-preview");
    performanceBox.replaceChildren(facts, copy, preview);
  };
  loadPerformance();
  month.addEventListener("change", loadPerformance);
  const performanceCard = card("実績報告（3か月）", [el("p", "患者名・生年月日・住所を出さず、患者を特定しない件数だけを集計します。記述欄は手入力です。", "hc-note"), performanceBox], {wide: true});
  const metric = (value, label, warn = false) => {
    const item = el("div", null, `hc-metric${warn ? " warn" : ""}`);
    item.append(el("b", String(value)), el("span", label));
    return item;
  };
  const overview = el("div", null, "hc-overview");
  overview.append(metric(`${openCount}${requested.more || accepted.more ? "以上" : ""}`, "滞留の案件", openCount > 0),
                  metric(`${unlinked.items.length}${unlinked.more ? "以上" : ""}`, "患者未確定の投稿", unlinked.items.length > 0),
                  metric(enrollments.items.length, "制度利用の患者"), metric(preparing.length, "手続き不足", preparing.length > 0));
  page.append(overview, tabbedPanels([
    ["work", "対応", [workCard, unlinkedCard]],
    ["patients", "利用患者", [enrollmentCard]],
    ["settlement", "精算・報告", [periodBar, settlementCard, performanceCard]]], "work").node);
  hcMain(page);
}
hcScreens.register("pharmacy.cooperation", {
  label: "在宅協力", order: 46, nav: true, available: () => hc.enabled && hc.meta.modules?.some(module => module.name === "pharmacy"),
  listKind: "none", show: options => showCooperationScreen(options)
});

hcScreens.register("pharmacy.episode", {
  label: "訪問記録", order: 45, nav: true, available: () => hc.enabled,
  listKind: "hc", usesPatientSheet: true,
  show(options) {
    const patientId = options.patient ?? options.id ?? hc.patient;
    if (patientId != null) return showHcPatient(patientId, "sheet");
    shell.heading("訪問記録", "患者を選んでください");
    const open = el("button", "患者の一覧を開く", "button hc-phone-only"); open.type = "button"; open.onclick = () => shell.openList(true);
    const hint = el("div", null, "hc-start"); hint.append(el("p", "患者の一覧から選ぶと、訪問時の情報を表示します。", "hc-quiet"), open);
    hcMain(hint);
  }
});

// A void keeps the row readable: the reason and the actor are part of the history, and undoing needs a note too.
const RX_VOID_KINDS = {wrong_patient: "患者の取り違え", entry_error: "入力の誤り", reissued: "出し直しで不要", duplicate: "二重の登録", other: "その他"};
function rxVoidForm(rx, refresh) {
  const box = el("div", null, "hc-inline"), kind = el("select");
  for (const [value, label] of Object.entries(RX_VOID_KINDS)) kind.append(el("option", label, null, {value}));
  const note = el("input"); note.placeholder = "理由のメモ（「その他」では必須）"; note.setAttribute("aria-label", "理由のメモ");
  const go = el("button", "取消しを確定", "button"); go.type = "button";
  go.onclick = async () => {
    if (!confirm(`${dayLabel(rx.issued_on)}の処方を取り消しますか？行は残り、見込み日やお知らせの計算から外れます。`)) return;
    go.disabled = true;
    try {
      await hcPost("pharmacy/prescription.void", {id: rx.prescription_id, kind: kind.value, note: note.value.trim(), expected_version: rx.version});
      await refresh();
    } catch (error) { fail(error); go.disabled = false; }
  };
  box.append(kind, note, go);
  return box;
}
function rxRestore(rx, refresh) {
  const box = el("div", null, "hc-inline"), note = el("input");
  note.placeholder = "戻す理由（必須）"; note.setAttribute("aria-label", "戻す理由");
  const go = el("button", "取消しを戻す", "button"); go.type = "button";
  go.onclick = async () => {
    go.disabled = true;
    try {
      await hcPost("pharmacy/prescription.restore", {id: rx.prescription_id, note: note.value.trim(), expected_version: rx.version});
      await refresh();
    } catch (error) { fail(error); go.disabled = false; }
  };
  box.append(note, go);
  return box;
}
async function rxCopy(rx, format, position) {
  // The server writes the output record first; without the record no text comes back.
  const data = await hcPost("pharmacy/prescription.copy-text", {id: rx.prescription_id, format, position});
  const text = data.record.text;
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return text;  // browsers that refuse the clipboard get a selectable box instead
  }
}
function rxCopyButtons(rx, refresh) {
  const box = el("div", null, "hc-inline");
  const copy = async (format, position, button) => {
    button.disabled = true;
    try {
      const copied = await rxCopy(rx, format, position);
      if (copied === true) { button.textContent = "写しました"; setTimeout(() => { button.textContent = button.dataset.label; button.disabled = false; }, 1500); }
      else {
        const area = el("textarea", null, "hc-copybox"); area.value = copied; area.rows = 6; area.readOnly = true;
        box.append(el("p", "クリップボードに入れられませんでした。枠の文字を選んで写してください。", "state-note"), area);
        area.focus(); area.select();
        button.disabled = false;
      }
    } catch (error) { fail(error); button.disabled = false; }
  };
  for (const [format, label] of [["full", "全体を写す"], ["diff", "前回との違いを写す"]]) {
    const button = el("button", label, "text-button"); button.type = "button"; button.dataset.label = label;
    button.onclick = () => copy(format, null, button);
    box.append(button);
  }
  (rx.lines || []).forEach((line, index) => {
    const button = el("button", `「${line.drug_name}」だけ写す`, "text-button"); button.type = "button"; button.dataset.label = `「${line.drug_name}」だけ写す`;
    button.onclick = () => copy("line", index + 1, button);
    box.append(button);
  });
  return box;
}
function rxDraftFrom(rx, patientId, refresh) {
  // Any row of the history opens as a draft with an empty issue date; nothing is saved until the person saves it.
  const box = el("div", null, "hc-inline");
  const go = el("button", "この処方から作る", "text-button"); go.type = "button";
  go.onclick = () => {
    const area = el("div");
    const draft = {...rx, issued_on: "", prescription_id: undefined, version: undefined, voided_at: null, copied_from: rx.prescription_id};
    area.append(rxForm(patientId, {...draft, lines: rx.lines.map(line => ({...line}))}, refresh, rx.prescription_id));
    box.replaceChildren(area);
  };
  box.append(go);
  return box;
}
const COVERAGE_METHODS = {card: "被保険者証", online: "オンラインの資格確認", hearing: "本人や家族から聞いた", facility: "施設からの情報", other: "その他"};
function coverageForm(patientId, onSaved) {
  // Clerk-level staff register it; the kind and period decide the insurance of each day, never an assumption.
  const form = el("form", null, "hc-form"), message = el("p", null, "state-note");
  const kind = el("select", null, null, {name: "kind"});
  kind.append(el("option", "医療保険", null, {value: "medical"}), el("option", "介護保険", null, {value: "care"}));
  kind.value = "care";
  const level = el("select", null, null, {name: "care_level"});
  for (const value of ["", "要支援1", "要支援2", "要介護1", "要介護2", "要介護3", "要介護4", "要介護5"])
    level.append(el("option", value || "（介護の区分なし）", null, {value}));
  const method = el("select", null, null, {name: "confirmed_method"});
  for (const [value, label] of Object.entries(COVERAGE_METHODS)) method.append(el("option", label, null, {value}));
  const fields = [["started_on", "適用の開始日（必須）", "date"], ["ended_on", "適用の終了日（続いているなら空）", "date"],
                  ["cert_valid_until", "認定の有効期間の終了日（任意）", "date"], ["confirmed_on", "確認した日（必須）", "date"]];
  const inputs = {};
  form.append(el("h4", "保険の登録"));
  const row1 = el("div", null, "hc-inline");
  row1.append(el("label", "保険の別"), kind, el("label", "介護の区分"), level, el("label", "確認の方法"), method);
  form.append(row1);
  for (const [name, label, type] of fields) {
    const input = el("input", null, null, {type, name}); inputs[name] = input;
    form.append(el("label", label), input);
  }
  const note = el("input", null, null, {type: "text", name: "note", maxlength: 200, placeholder: "メモ（任意）"});
  form.append(note);
  const save = el("button", "登録", "button button-primary"); save.type = "submit";
  form.append(save, message);
  form.onsubmit = async event => {
    event.preventDefault();
    save.disabled = true;
    try {
      const values = {patient_id: patientId, kind: kind.value, care_level: kind.value === "care" ? level.value : "",
                      confirmed_method: method.value, note: note.value.trim()};
      for (const name of Object.keys(inputs)) values[name] = inputs[name].value;
      await hcPost("pharmacy/coverage.create", {values});
      form.remove();
      if (onSaved) await onSaved();
    } catch (error) { fail(error); message.textContent = error.message; save.disabled = false; }
  };
  return form;
}
async function coverageBlock(patientId, reload, current) {
  const box = el("div", null, "hc-coverage");
  const data = await api("hc/pharmacy/coverages", {patient: patientId}).catch(() => null);
  if (!current() || !data) return box;
  box.append(el("h4", "保険"));
  if (!data.items.length) box.append(el("p", "保険の登録はまだありません。登録がない日は「未登録」のまま出し、決め込みません。", "hc-quiet"));
  for (const row of data.items) {
    const line = el("div", null, "hc-inline");
    const period = `${row.started_on} 〜 ${row.ended_on || "（続いている）"}`;
    const level = row.care_level ? `・${row.care_level}` : "";
    line.append(el("span", `${data.kinds[row.kind] || row.kind}${level}：${period}`));
    if (row.cert_valid_until) line.append(el("span", `認定は${row.cert_valid_until}まで`, "hc-quiet"));
    if (!row.ended_on) {
      const end = el("button", "終了日を入れる", "text-button"); end.type = "button";
      end.onclick = async () => {
        const day = prompt("適用の終了日（YYYY-MM-DD）");
        if (day === null) return;
        end.disabled = true;
        try {
          await hcPost("pharmacy/coverage.update", {id: row.coverage_id, values: {ended_on: day.trim()}, expected_version: row.version});
          await reload();
        } catch (error) { fail(error); end.disabled = false; }
      };
      line.append(end);
    }
    box.append(line);
  }
  const add = el("button", "＋ 保険の期間を登録する", "text-button"); add.type = "button";
  add.onclick = () => { add.replaceWith(coverageForm(patientId, reload)); };
  box.append(add);
  box.append(await countExceptionBlock(patientId, reload, current));
  return box;
}

// 「回数の例外: あり」の印（末期の悪性腫瘍等で医療保険の週2回・月8回の例外がある人）。病名からは判定しない。
async function countExceptionBlock(patientId, reload, current) {
  const box = el("div");
  const data = await api("hc/pharmacy/count-exceptions", {patient: patientId}).catch(() => null);
  if (!current() || !data) return box;
  box.append(el("h4", "回数の例外"));
  const open = data.items.filter(row => !row.ended_on);
  if (!open.length) box.append(el("p", "回数の例外の印はありません。", "hc-quiet"));
  for (const row of data.items) {
    const line = el("div", null, "hc-inline");
    line.append(el("span", `回数の例外: あり（${row.started_on} 〜 ${row.ended_on || "（続いている）"}）${row.note ? ` — ${row.note}` : ""}`));
    if (!row.ended_on) {
      const end = el("button", "終了日を入れる", "text-button"); end.type = "button";
      end.onclick = async () => {
        const day = prompt("例外の終了日（YYYY-MM-DD）");
        if (day === null) return;
        end.disabled = true;
        try {
          await hcPost("pharmacy/count-exception.end", {id: row.exception_id, ended_on: day.trim(), expected_version: row.version});
          await reload();
        } catch (error) { fail(error); end.disabled = false; }
      };
      line.append(end);
    }
    box.append(line);
  }
  const add = el("button", "＋ 回数の例外を付ける", "text-button"); add.type = "button";
  add.onclick = async () => {
    const started = prompt("例外の開始日（YYYY-MM-DD）。末期の悪性腫瘍・麻薬注射・中心静脈栄養など、医療保険で週2回かつ月8回までの例外がある人だけに付けます");
    if (started === null) return;
    const note = prompt("根拠のメモ（任意）") || "";
    add.disabled = true;
    try {
      await hcPost("pharmacy/count-exception.create", {patient: patientId, values: {started_on: started.trim(), ended_on: "", note: note.trim()}});
      await reload();
    } catch (error) { fail(error); add.disabled = false; }
  };
  box.append(add);
  return box;
}

hc.modules.pharmacy = {
  // The register section: prescriptions as rows that open to their edit form, newest first.
  patient(patientId, current) {
    const previsit = registerSection("訪問前の1枚", async (box, reload) => {
      const data = await api("hc/pharmacy/previsit-sheet", {patient: patientId}).catch(() => null);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "訪問前の1枚を読み込めませんでした。", "state-note")); return;}
      const sheet = data.sheet, nodes = [];
      const diff = sheet.prescription_diff || {};
      const diffStates = {none: "処方の記録がまだありません", first_only: "最初の処方だけがあります。前回との違いはまだ出ません",
                          no_change: "前回の処方から変わりはありません", ok: ""};
      nodes.push(el("h4", "前回の処方との違い"));
      if (diff.state !== "ok") nodes.push(el("p", diffStates[diff.state] || "", "hc-quiet"));
      for (const item of diff.items || [])
        nodes.push(el("p", typeof item === "string" ? item : JSON.stringify(item), "hc-quiet"));
      nodes.push(el("h4", "次の予定の目安"));
      nodes.push(el("p", sheet.expected_next ? `${sheet.expected_next}` : "目安はまだ出ません", "hc-quiet"));
      nodes.push(el("h4", "前回からの持ち越し"));
      const carry = sheet.carryover || {};
      if (!carry.items || !carry.items.length) nodes.push(el("p", carry.state === "none" ? "確定した訪問の記録がまだありません" : "該当なし", "hc-quiet"));
      for (const item of carry.items || []) nodes.push(el("p", `${item.label}: ${item.text}`, "hc-quiet"));
      if (sheet.note) nodes.push(el("p", sheet.note, "hc-quiet"));
      box.replaceChildren(...nodes);
    });
    const prescriptions = registerSection("処方", async (box, reload) => {

      const data = await api("hc/pharmacy/prescriptions", {patient: patientId}).catch(error => {if (box.childElementCount) throw error; return null;});
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "処方の記録を読み込めませんでした。", "state-note")); return;}
      const {table, body} = rowTable(["処方日", "医療機関", "処方医", "薬剤"]);
      const rxRow = rx => {
        const cells = [dayLabel(rx.issued_on), rx.institution, rx.prescriber, el("span", rx.lines.map(line => line.drug_name).join("、"), "hc-clip")];
        if (rx.voided_at) {
          cells[0] = `${dayLabel(rx.issued_on)}（取消し：${RX_VOID_KINDS[rx.void_kind] || rx.void_kind}）`;
          return expandRow(cells, () => {
            const box = el("div");
            box.append(el("p", `取消し：${RX_VOID_KINDS[rx.void_kind] || rx.void_kind}${rx.void_note ? ` — ${rx.void_note}` : ""}`, "hc-caution"), rxSummary(rx), rxCopyButtons(rx, reload), rxRestore(rx, reload));
            if (rx.void_kind === "wrong_patient") {
              // Re-entry to the right patient: both names are confirmed side by side before the draft opens.
              const row = el("div", null, "hc-inline"), picker = el("select");
              picker.append(el("option", "正しい患者を選ぶ", null, {value: ""}));
              for (const entry of ledgerPatients()) if (entry.patient_id !== patientId)
                picker.append(el("option", entry.name, null, {value: entry.patient_id}));
              const open = el("button", "この患者へ下書きを作る", "text-button"); open.type = "button";
              open.onclick = () => {
                const target = ledgerPatients().find(entry => entry.patient_id === Number(picker.value));
                if (!target) return;
                const source = ledgerPatients().find(entry => entry.patient_id === patientId);
                if (!confirm(`元の患者: ${source?.name || patientId}（ID ${patientId}）\n写す先の患者: ${target.name}（ID ${target.patient_id}）\nこの2人で合っていますか？`)) return;
                box.append(rxForm(target.patient_id, {...rx, issued_on: ""}, reload, rx.prescription_id));
                open.disabled = true;
              };
              row.append(picker, open);
              box.append(el("h4", "患者の取り違え: 正しい患者へ写し直す"), row);
            }
            return box;
          }, 4);
        }
        return expandRow(cells, () => {
          const box = el("div");
          box.append(rxForm(patientId, rx, reload), el("h4", "写す・下書きに使う"), rxCopyButtons(rx, reload), rxDraftFrom(rx, patientId, reload),
                     el("h4", "この処方を取り消す"), rxVoidForm(rx, reload));
          return box;
        }, 4);
      };
      if (!data.items.length) body.append(emptyRow("処方の記録はまだありません。", 4));
      // Folded-spelling candidates only ever list: merging is a deliberate write with a reason, and can be undone.
      const merging = api("hc/pharmacy/sources").then(found => {
        if (!(found.candidates || []).length) return null;
        const detail = el("details", null, "hc-note");
        detail.append(el("summary", `同じ処方元かもしれない表記が${found.candidates.length}組あります`));
        for (const pair of found.candidates) {
          const line = el("div", null, "hc-inline");
          const go = el("button", "1つにまとめる", "text-button"); go.type = "button";
          go.onclick = async () => {
            const note = prompt(`「${pair.from.name}」を「${pair.into.name}」にまとめる理由（必須）`);
            if (note === null) return;
            go.disabled = true;
            try {
              await hcPost("pharmacy/source.merge", {from: pair.from.source_id, into: pair.into.source_id, note: note.trim(), expected_version: pair.from.version});
              await reload();
            } catch (error) { fail(error); go.disabled = false; }
          };
          line.append(el("span", `${pair.from.name}${pair.from.department ? `（${pair.from.department}）` : ""} → ${pair.into.name}${pair.into.department ? `（${pair.into.department}）` : ""}`), go);
          detail.append(line);
        }
        return detail;
      }).catch(() => null);
      const coverage = await coverageBlock(patientId, reload, current);
      const mergeCandidates = await merging;
      if (!current()) return;
      box.replaceChildren(...[mergeCandidates, coverage].filter(Boolean), table, historyPages(body, data, rxRow, offset => api("hc/pharmacy/prescriptions", {patient: patientId, offset}), "以前の処方を表示", current));
    }, {label: "＋ 処方を登録する", form: added => rxForm(patientId, null, added)});
    const requirements = registerSection("算定の確認", async (box, reload) => {
      const month = siteToday().slice(0, 7);
      const data = await api("hc/pharmacy/requirements", {patient: patientId, month}).catch(() => null);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "算定の確認を読み込めませんでした。", "state-note")); return;}
      const req = data.requirements, nodes = [];
      nodes.push(el("p", `${month} の確認の目安です。回数の数え方や届出の要否は、一次資料で確かめるまで目安として出します。`, "hc-quiet"));
      if (!req.items.length) nodes.push(el("p", "確認することがありません。", "state-note"));
      for (const item of req.items)
        nodes.push(el("p", item.label, item.level === "confirm" ? "hc-caution" : "hc-quiet"));
      const candidates = req.building_candidates || [];
      const open = candidates.filter(candidate => candidate.confirmed === null);
      if (open.length) {
        nodes.push(el("h4", "同じ建物の可能性のある患者"));
        for (const candidate of open) {
          const row = el("div", null, "hc-inline");
          row.append(el("span", candidate.name));
          const yes = el("button", "同じ建物", "text-button"); yes.type = "button";
          const no = el("button", "別の建物", "text-button"); no.type = "button";
          const answer = answerValue => async () => {
            if (!confirm(`${candidate.name} はこの患者と${answerValue ? "同じ" : "別の"}建物にいる、で合っていますか？`)) return;
            try {
              await hcPost("pharmacy/building.confirm", {patient_a: Math.min(patientId, candidate.patient_id),
                patient_b: Math.max(patientId, candidate.patient_id), same_building: answerValue, note: "",
                expected_version: candidate.confirmation_version || 0});
              await reload();
            } catch (error) {fail(error);}
          };
          yes.onclick = answer(true); no.onclick = answer(false);
          row.append(yes, no);
          nodes.push(row);
        }
      }
      nodes.push(el("p", "確かめるだけで、請求の判断は人が行います。", "hc-quiet"));
      box.replaceChildren(...nodes);
    });
    const RECORD_LABELS = {adherence: "服用の状況", storage: "保管の状況", leftover: "残薬", concurrent: "併用している薬・食品",
      condition_change: "体調の変化", interactions: "相互作用の確かめ", support: "服用の支援", guidance: "指導の内容",
      consultation: "相談・連絡", points: "留意点", patient_specific: "患者個別の確認結果（確定に必須）"};
    const visitRecords = registerSection("訪問の記録", async (box, reload) => {
      const data = await api("hc/pharmacy/visit-records", {patient_id: patientId}).catch(() => null);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "訪問の記録を読み込めませんでした。", "state-note")); return;}
      const rows = [];
      for (const record of data.records) {
        const entry = el("div", null, "hc-absence");
        const head = el("div", null, "hc-inline");
        head.append(el("span", `${dayLabel((record.visit_date || "").slice(0, 10)) || `記録 ${record.record_id}`}`),
                    el("span", record.status === "confirmed" ? "確定" : "下書き", record.status === "confirmed" ? "hc-quiet" : "hc-caution"));
        entry.append(head);
        const bits = Object.entries(RECORD_LABELS).filter(([key]) => record[key]).map(([key, label]) => `${label}: ${record[key]}`);
        if (record.leftover_none) bits.push("残薬: なし");
        if (bits.length) entry.append(el("p", bits.join("。"), "hc-quiet"));
        const actions = el("div", null, "hc-actions");
        if (record.status === "draft") {
          const confirmButton = el("button", "確定する（薬剤師）", "btn"); confirmButton.type = "button";
          confirmButton.onclick = async () => {
            if (!record.patient_specific) {fail(new Error("患者個別の確認結果を入れてから確定してください。")); return;}
            if (!confirm("この記録を確定します。確定した記録は書き換わらず、あとの修正は訂正として残ります。よろしいですか？")) return;
            try {
              await hcPost("pharmacy/visit-record.confirm", {id: record.record_id, expected_version: record.version});
              await reload();
            } catch (error) {fail(error);}
          };
          const editButton = el("button", "直す", "text-button"); editButton.type = "button";
          editButton.onclick = () => entry.append(visitRecordForm(patientId, record, reload));
          actions.append(confirmButton, editButton);
        } else {
          const correctButton = el("button", "訂正する", "text-button"); correctButton.type = "button";
          correctButton.onclick = () => entry.append(visitRecordForm(patientId, record, reload, true));
          actions.append(correctButton);
        }
        entry.append(actions);
        rows.push(entry);
      }
      if (!rows.length) rows.push(el("p", "訪問の記録はまだありません。確定は薬剤師だけができ、確定した記録は訂正でしか変わりません。", "state-note"));
      box.replaceChildren(...rows);
    }, {label: "＋ 訪問の記録を書く", form: added => visitRecordForm(patientId, null, added)});
    const reports = registerSection("医師・ケアマネジャーへの報告", async (box, reload) => {
      const [data, recordsData] = await Promise.all([
        api("hc/pharmacy/reports", {patient_id: patientId}).catch(() => null),
        api("hc/pharmacy/visit-records", {patient_id: patientId}).catch(() => null)]);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "報告の記録を読み込めませんでした。", "state-note")); return;}
      const METHOD_LABELS = {hand: "手渡し", fax: "FAX", mail: "郵送", electronic: "電磁的方法", other: "その他"};
      const rows = [];
      const confirmedRecords = (recordsData?.records || []).filter(record => record.status === "confirmed");
      for (const report of data.reports) {
        const entry = el("div", null, "hc-absence"), head = el("div", null, "hc-inline");
        head.append(el("span", `${report.recipient_kind === "physician" ? "医師" : "ケアマネジャー"}${report.recipient ? `: ${report.recipient}` : ""}`),
                    el("span", report.provided_on ? `${dayLabel(report.provided_on)}に提供（${METHOD_LABELS[report.provided_method] || report.provided_method}）`
                      : report.status === "confirmed" ? "確定・未提供" : "下書き", "hc-quiet"));
        entry.append(head);
        const actions = el("div", null, "hc-actions"), state = el("span", "", "hc-quiet");
        if (report.status === "draft") {
          const confirmButton = el("button", "確定する（薬剤師）", "btn"); confirmButton.type = "button";
          confirmButton.onclick = async () => {
            try {
              await hcPost("pharmacy/report.confirm", {id: report.report_id, expected_version: report.version});
              await reload();
            } catch (error) {state.textContent = error.message;}
          };
          actions.append(confirmButton);
        } else if (!report.provided_on) {
          const print = el("button", "書面を開く", "text-button"); print.type = "button";
          print.onclick = async () => {
            const doc = await api("hc/pharmacy/report-document", {id: report.report_id}).catch(() => null);
            if (!doc) {state.textContent = "書面を読み込めませんでした。"; return;}
            const win = window.open("", "_blank");
            if (win) {win.document.write(doc.document.html || doc.document); win.document.close();}
          };
          const provided = el("button", "提供したことを記録", "text-button"); provided.type = "button";
          provided.onclick = async () => {
            const method = prompt("方法を選んでください（1: 手渡し、2: FAX、3: 郵送、4: 電磁的方法、5: その他）", "2");
            const methods = {1: "hand", 2: "fax", 3: "mail", 4: "electronic", 5: "other"};
            if (!methods[method]) return;
            const day = prompt("提供した日（YYYY-MM-DD）", siteToday());
            if (!day) return;
            try {
              await hcPost("pharmacy/report.provided", {id: report.report_id, expected_version: report.version,
                values: {provided_method: methods[method], provided_on: day}});
              await reload();
            } catch (error) {state.textContent = error.message;}
          };
          actions.append(print, provided);
        }
        entry.append(actions, state);
        rows.push(entry);
      }
      if (confirmedRecords.length) {
        const draftRow = el("div", null, "hc-inline");
        const recordPicker = el("select");
        recordPicker.append(el("option", "どの記録から作るか選ぶ", null, {value: ""}));
        for (const record of confirmedRecords) {
          const node = el("option", `記録 ${record.record_id}（${dayLabel((record.visit_date || "").slice(0, 10)) || ""}）`);
          node.value = String(record.record_id); recordPicker.append(node);
        }
        const kindPicker = el("select");
        kindPicker.append(el("option", "医師", null, {value: "physician"}), el("option", "ケアマネジャー", null, {value: "caremanager"}));
        const recipientInput = el("input"); recipientInput.placeholder = "相手の名前・施設（100字まで）"; recipientInput.maxLength = 100;
        const draftButton = el("button", "報告の下書きを作る", "btn"); draftButton.type = "button";
        const state = el("span", "", "hc-quiet");
        draftButton.onclick = async () => {
          if (!recordPicker.value) {state.textContent = "記録を選んでください。"; return;}
          try {
            await hcPost("pharmacy/report.draft", {record_id: parseInt(recordPicker.value, 10), recipient_kind: kindPicker.value,
              recipient: recipientInput.value});
            await reload();
          } catch (error) {state.textContent = error.message;}
        };
        draftRow.append(recordPicker, kindPicker, recipientInput, draftButton, state);
        rows.push(el("h4", "新しい報告"), draftRow);
      }
      if (!rows.length) rows.push(el("p", "確定した訪問の記録から報告を作れます。提供の事実だけを記録し、送信は人が行います。", "state-note"));
      box.replaceChildren(...rows);
    });
    const carePlans = registerSection("薬学的管理指導計画", async (box, reload) => {
      const data = await api("hc/pharmacy/care-plans", {patient_id: patientId}).catch(() => null);
      if (!current()) return;
      if (!data) {box.replaceChildren(el("p", "計画の記録を読み込めませんでした。", "state-note")); return;}
      const rows = [];
      const materials = await api("hc/pharmacy/care-plan-materials", {patient: patientId}).catch(() => null);
      if (materials && materials.materials) {
        const bits = [];
        if (!materials.materials.conditions.length) bits.push("病名: 未登録");
        if (!materials.materials.prescriptions.length) bits.push("処方: 未登録");
        if (!materials.materials.coverage) bits.push("保険: 未登録");
        if (!materials.materials.pharmacists.length) bits.push("担当の薬剤師: 未登録");
        if (bits.length) rows.push(el("p", `台帳にない材料があります（${bits.join("・")}）。空のままにし、推測では埋めません。`, "hc-quiet"));
      }
      for (const plan of data.plans || []) {
        const entry = el("div", null, "hc-absence"), head = el("div", null, "hc-inline");
        head.append(el("span", `${plan.valid_from ? dayLabel(plan.valid_from) : "期間の始まり 未入力"}から`),
                    el("span", plan.status === "confirmed" ? "確定" : "下書き", plan.status === "confirmed" ? "hc-quiet" : "hc-caution"));
        if (plan.disease) head.append(el("span", plan.disease, "hc-quiet"));
        entry.append(head);
        const bits = [["policy", "方針"], ["management", "管理"], ["guidance", "指導"], ["frequency", "頻度"]]
          .filter(([key]) => plan[key]).map(([key, label]) => `${label}: ${plan[key]}`);
        if (bits.length) entry.append(el("p", bits.join("。"), "hc-quiet"));
        const actions = el("div", null, "hc-actions"), state = el("span", "", "hc-quiet");
        if (plan.status === "draft") {
          const editButton = el("button", "直す", "text-button"); editButton.type = "button";
          editButton.onclick = () => entry.append(carePlanForm(patientId, plan, reload));
          const confirmButton = el("button", "確定する（薬剤師）", "btn"); confirmButton.type = "button";
          confirmButton.onclick = async () => {
            if (!confirm("この計画を確定します。確定した版だけが書類として出せます。よろしいですか？")) return;
            try {
              await hcPost("pharmacy/care-plan.confirm", {id: plan.plan_id, expected_version: plan.version});
              await reload();
            } catch (error) {state.textContent = error.message;}
          };
          actions.append(editButton, confirmButton);
        } else {
          const reviseButton = el("button", "見直す", "text-button"); reviseButton.type = "button";
          reviseButton.onclick = () => entry.append(carePlanForm(patientId, plan, reload, true));
          actions.append(reviseButton);
        }
        const print = el("button", plan.status === "confirmed" ? "書面を出す" : "下書きの書面を出す", "text-button"); print.type = "button";
        print.onclick = async () => {
          try {
            const doc = await hcPost("pharmacy/care-plan-document.issue", {patient: patientId, draft: plan.status !== "confirmed"});
            const win = window.open("", "_blank");
            if (win) {win.document.write(doc.document.html || doc.document); win.document.close();}
          } catch (error) {state.textContent = error.message;}
        };
        actions.append(print);
        entry.append(actions, state);
        rows.push(entry);
      }
      if (!data.plans || !data.plans.length) rows.push(el("p", "計画はまだありません。確定は薬剤師だけができます。", "state-note"));
      box.replaceChildren(...rows);
    }, {label: "＋ 計画を作る", form: added => carePlanForm(patientId, null, added)});
    const cooperation = coopPatientSection(patientId, current);
    return [previsit, prescriptions, cooperation, requirements, visitRecords, reports, carePlans];

  },
  // The visit-sheet card: today's insurance first (unregistered stays unregistered), then the latest prescriptions.
  sheet(part) {
    const kindNames = {medical: "医療保険", care: "介護保険"};
    const nodes = [];
    if ("coverage" in part) {
      const coverage = part.coverage;
      const level = coverage && coverage.care_level ? `（${coverage.care_level}）` : "";
      nodes.push(el("p", coverage ? `保険: ${kindNames[coverage.kind] || coverage.kind}${level}` : "保険: 未登録", "hc-quiet"));
      if (part.count_exception) nodes.push(el("p", "回数の例外: あり", "hc-caution"));
    }
    if (part.cooperation_enrollment) {
      const enrollment = part.cooperation_enrollment, missing = coopChecklist(enrollment);
      const note = el("p", null, missing.length ? "visit-caution" : "hc-note");
      note.textContent = `在宅協力薬局: ${COOP_STATUS[enrollment.status] || enrollment.status}` +
        (missing.length ? `（開始手続き 未完了: ${missing.join("・")}）` : "（開始手続き済）");
      nodes.push(note);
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
    for (const event of (part.cooperation_events || []).filter(item => !item.case_id && (item.event_kind === "urgent" || item.event_kind === "plan_change")))
      nodes.push(el("p", `${COOP_EVENT_KIND[event.event_kind] || "MCS投稿"}・${event.posted_at ? event.posted_at.slice(0, 16).replace("T", " ") : "日時不明"}`, event.event_kind === "urgent" ? "visit-caution" : "hc-note"));
    nodes.push(...part.prescriptions.map(rxSummary));

    return card(part.label, nodes.length ? nodes : [el("p", "処方の記録はまだありません。", "hc-quiet")]);
  },
};
