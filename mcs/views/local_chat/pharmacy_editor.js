"use strict";
// #1084 group 2: the prescription workspace. The reception band, the rp table and the rail with the next step.
// Only a saved prescription can have its dates confirmed afterwards; a pharmacist registering a new one with every
// start entered may confirm it in the same approval (design 2.9, owner decision 2).
const RX_KINDS = {"": "未入力", regular: "定期", temporary: "臨時"};
const RX_METHODS = {"": "未入力", manual: "手入力", copy: "複製", import: "取込", read: "読み取り"};
const RX_FORM = [["issued_on", "処方日（必須）", "date"], ["received_at", "受付日時（日本時間）", "datetime-local"],
  ["prescription_kind", "定期・臨時", "select", RX_KINDS], ["institution", "医療機関"], ["department", "診療科"],
  ["prescriber", "処方医"], ["note", "メモ", "textarea"]];
const RX_KEY_HINTS = "↑↓ 候補を選ぶ　Enter 決定・次の欄　Tab・Shift+Tab 次・前の操作　Alt+Enter 行の操作　Esc 候補や詳細を閉じる（編集中の指示は残ります）　Ctrl+Enter（⌘+Enter）確認へ。" +
  " F8 次の要入力　Shift+F8 前の要入力。" +
  " 薬品を選び、用量・単位・力価区分、剤形・用法、日数か回数の順に入力します。Enter で空行を追加せず、次の剤へ進みます。" +
  " 同じ剤に続けて入力するには、力価区分で Shift+Enter を押すか「＋ 薬品を追加」を選びます。";
// Do not attach a new version to the old name on the chart.
function rxPatientMatches(selected, patient) {
  const id = selected?.patient_id;
  return !!id && hc.patient === id && patient?.patient_id === id &&
    typeof selected.name === "string" && selected.name === patient.name && ledgerPatient(id)?.name === selected.name &&
    Number.isSafeInteger(patient.version) && patient.version > 0;
}
function rxPatientReview(patientId, patient, includeAllergies = true) {
  if (!rxPatientMatches(ledgerPatient(patientId), patient)) return null;
  return {expected_patient_id: patientId, expected_patient_version: patient.version,
    ...(includeAllergies && patient.allergies_digest ? {expected_allergies_digest: patient.allergies_digest} : {})};
}
const RX_PATIENT_CHANGED = "患者情報を確認できません。台帳の表示を更新してください。";
function rxPatientHeading(patientId) {
  return el("p", rxPatient(patientId)[1], "rx-person");
}
// Keep the version and allergy check tied to the same patient details that are on screen.
function rxSafetyBand(form, patientId, initial, area = form) {
  const opened = ledgerPatient(patientId);
  const range = careRangeGuard();
  let reviewed = initial;
  const showCaution = patient => {
    if (!patient || !Object.hasOwn(patient, "caution_note")) return;
    area.querySelector(".rx-patient-caution")?.remove();
    if (patient.caution_note) allergies.after(el("p", `患者の注意事項　${patient.caution_note}`, "rx-patient-caution"));
  };
  const allergies = prescriptionAllergies(patientId, initial?.allergies, patient => {
    if (!range() || !rxPatientMatches(opened, patient)) return false;
    reviewed = patient;
    showCaution(patient);
  });
  area.prepend(allergies);
  showCaution(initial || opened);
  form.reviewPatient = () => allergies.ready && rxPatientMatches(opened, reviewed) ?
    rxPatientReview(patientId, reviewed) : null;
  form.allergyFields = () => reviewed.allergies.items.map(item =>
    [ALLERGY_KINDS[item.kind] || item.kind, [item.cause, item.symptom].filter(Boolean).join("　")]);
  return {allergies, opened};
}
function rxSourceLabel(source) {return [source.name, source.department].filter(Boolean).join(" ・ ");}
function rxSourcePicker(form, patientId) {
  const area = el("div", null, "rx-source-picker", {hidden: true});
  // Only the applied institution and department belong to the draft, not this late-arriving picker.
  area.dataset.noDraft = "true";
  let generation = 0;
  const load = async () => {
    const turn = ++generation, scope = rxWriteScope(form, patientId);
    const active = () => turn === generation && scope.current();
    try {
      const data = await api("hc/pharmacy/sources", {patient: patientId, purpose: "entry"});
      if (!active()) return;
      const choices = new Map();
      for (const source of [...(data.patient_items || []), ...(data.items || [])]) {
        if (!source.merged_into && !choices.has(source.source_id)) choices.set(source.source_id, source);
      }
      area.replaceChildren(); area.hidden = !choices.size;
      const institution = rxInput(form, "institution");
      if (data.institutions?.length) {
        const list = el("datalist", null, "", {id: institution.id + "-names"});
        list.append(...data.institutions.map(value => el("option", null, "", {value})));
        institution.setAttribute("list", list.id);
        area.append(list);
      }
      if (!choices.size) return;
      const select = pickList([["", "選択してください"], ...[...choices].map(([id, source]) => [String(id), rxSourceLabel(source)])]);
      const button = el("button", "処方元を入力", "button", {type: "button", disabled: true});
      select.onchange = () => {button.disabled = !select.value;};
      button.onclick = () => {
        const row = choices.get(Number(select.value));
        if (!row || !active() || button.disabled) return;
        const department = rxInput(form, "department");
        institution.value = row.name; department.value = row.department || "";
        rxNotify(institution, {byStaff: true}); rxNotify(department, {byStaff: true});
        select.value = ""; button.disabled = true; institution.focus();
      };
      area.append(reviewField("過去の処方元", select), button);
    } catch (error) {
      if (!active()) return;
      area.hidden = false;
      area.replaceChildren(readProblem("過去の処方元を取得できません。医療機関と診療科は直接入力できます。", error, load));
    }
  };
  area.reload = load;
  load();
  return area;
}

function rxServerProblem(row, rp, name) {
  const [group, part] = name.split(".");
  const key = group === "dosage" || group === "direction" ? part : group;
  const target = group === "direction" && ["extra", "side", "site", "site_mismatch", "supplements", "single"].includes(part)
    ? rp.directions.supplements.at(name.slice("direction.".length))
    : key === "timings" ? rp.timingBoxes[0]
    : key === "portions" ? row.portions[0]
    : (key === "drug_code" || key === "code_system") && !row.manualEntry() ? row.inputs.drug_name
    : key === "line_kind" ? rp.inputs.form
    : row.inputs[key] || row.more[key] || rp.inputs[key] ||
      (group === "direction" ? rp.inputs.usage : group === "dosage" ? row.inputs.amount : row.inputs.drug_name);
  const text = name === "drug_code" && row.inputs.code_system.value === "general_name" ?
    "一般名コードは末尾がZZZの12桁です。原本の種別とコードを確認してください。" :
    RX_EP_ERRORS[name] || RX_EP_ERRORS[group + "." + part] || "入力を確認してください。";
  return {target, text};
}
function rxProblems(form, serverFields = [], order = new Map()) {
  const grid = form.grid, issues = new Map();
  // Keep the place of a corrected field in the current prescription. Only
  // references survive the next edit, never these temporary display offsets.
  const identity = input => input.prepItem || input.instructionItem || input;
  const place = (...inputs) => {
    for (const input of inputs) {
      const key = input && identity(input);
      if (key && !order.has(key)) order.set(key, order.size);
    }
  };
  const issue = (input, text, prefix = "", open = null, {item, part, recheck = false} = {}) => {
    if (!input) return;
    const key = item || identity(input), existing = issues.get(key);
    // A row correction names the same exclusion as its open editor. Keep the
    // specific field and its RP instead of the generic pending-edit message.
    if (existing && (!item || existing.input !== grid.prepInput)) return;
    place(key);
    const row = grid.drugOf(input);
    const ref = key !== input ? {item: key} : {input, row, key: row?.dataset.key, period: !row && grid.rpOf(input)};
    issues.set(key, {input, text, prefix, open, part, recheck, ref});
  };
  const withPrefix = prefix => (input, text, options) => issue(input, text, prefix + "　", null, options);
  if (grid.bulkDays) issue(grid.bulkDays, "日数を反映するか、一括入力をやめてください。");
  // An editor shares the item's position. Only an unsaved new item needs its own slot.
  place(...grid.legend.querySelectorAll(".rx-prep-edit"), grid.prepInput);
  grid.prepProblems?.(issue, serverFields || []);
  if (grid.instructions) place(...grid.instructions.map((_, i) => grid.instructionTarget(i + 1)), grid.instructionInput);
  grid.instructionProblems?.(issue, serverFields || []);
  const issued = rxInput(form, "issued_on");
  const band = rxInput(form, "start_all"), received = rxInput(form, "received_at");
  place(issued, band, received, ...RX_FORM.slice(2).map(([key]) => rxInput(form, key)));
  if (!issued.value) issue(issued, issued.max ? "原本の交付日を入力してください。" : "処方日を入力してください。");
  else if (issued.max && issued.value > issued.max) issue(issued, "交付日が調剤日より後です。原本を確認してください。");
  if (band.validity?.badInput) issue(band, "一括入力の開始日を最後まで入力してください。");
  if (received.validity?.valid === false) issue(received, "受付日時を分まで入力してください。");
  const rows = grid.rows(), namedRows = rows.filter(row => row.inputs.drug_name.value.trim());
  if (form.readOriginal && !rows.some(form.readOriginal)) {
    issue(rows[0]?.inputs.drug_name || rxInput(form, "issued_on"),
      "読み取った薬をすべて外しています。元に戻すか、「やめる」で閉じて手入力から始めてください。");
  }
  if (rows.length > RX_MAX_LINES) issue(rows[RX_MAX_LINES].inputs.drug_name, rxOverLimit(rows.length));
  if (!namedRows.length && !rows.some(grid.needsName)) issue(rows[0]?.inputs.drug_name, "薬剤名を入力してください。", "剤1　");
  grid.rps().forEach((rp, r) => {
    const drugs = grid.rowsOf(rp), prefix = "剤" + (r + 1);
    const get = name => rp.inputs[name];
    const mark = withPrefix(prefix);
    const named = drugs.filter(row => row.inputs.drug_name.value.trim());
    for (const row of drugs) {
      place(...Object.values(row.inputs), row.amountCheck, ...Object.values(row.more), row.op);
      const problem = withPrefix(prefix + " 薬剤" + row.number);
      const {drug_name, code_system, drug_code, potency, amount, unit} = row.inputs;
      if (row.composingDrug) problem(drug_name, "薬品名の変換を確定してください。");
      if (grid.needsName(row) || (!drug_name.value.trim() && form.readOriginal?.(row))) {
        problem(drug_name, "薬剤名を入力するか、行の操作で「この薬剤を外す」を選んでください。");
      }
      if (!drug_name.value.trim()) continue;
      if (form.readOriginal?.(row) && code_system.value === "mhlw_medicine" && !row.selectionDigest) {
        problem(drug_name, "読み取った行の薬は、薬を検索して候補から選んでください。");
      }
      if (!row.manualEntry() && (!code_system.value || !drug_code.value.trim())) {
        problem(drug_name, "薬品を選んでください。見つからない場合は「候補にない薬」から指定できます。");
      } else {
        if (!code_system.value) problem(code_system, "コード種別を選んでください。");
        if (!drug_code.value.trim()) problem(drug_code, "薬品コードを入力してください。");
      }
      if (!amount.value.trim()) problem(amount, RX_EP_BASIS(get("form").value) + "を入力してください。");
      if (!unit.value.trim()) problem(unit, "単位を入力してください。");
      if (!potency.value) problem(potency, RX_EP_ERRORS["dosage.potency"], {recheck: row.potencyCleared});
      if (row.amountCheck) problem(row.amountCheck, "変更後の薬品と用量を確認してください。", {recheck: true});
      for (const [input, text] of row.doseProblems()) problem(input, text);
    }
    place(...Object.values(rp.inputs), ...rp.timingBoxes, ...rp.directions.supplements.fields.map(field => field.input));
    for (const key of ["started_on", "ended_on"]) if (get(key).validity?.badInput) mark(get(key), "日付を最後まで入力してください。");
    if (get("days").validity?.valid === false) mark(get("days"), "日数は1〜999の整数で入力してください。");
    if (get("times").validity?.valid === false) mark(get("times"), "回数は1〜999の整数で入力してください。");
    if (get("started_on").value && get("ended_on").value && get("started_on").value > get("ended_on").value) {
      mark(get("ended_on"), "終了日には開始日以降の日付を入力してください。");
    }
    if (rp.directions.composing()) mark(get("usage"), "用法の変換を確定してください。");
    if (!named.length) return;
    const carry = rp.checkInstructions();
    if (carry) mark(carry, "前の指示を確認してください。", {recheck: true});
    const dosageForm = get("form").value;
    if (!dosageForm) mark(get("form"), "剤形を選んでください。");
    const direction = rp.values().direction;
    const entry = rp.directions.selected();
    if (!direction.code) mark(get("usage"), "用法を候補から選んでください。");
    else if (dosageForm && entry?.forms?.length && !entry.forms.includes(dosageForm)) mark(get("form"), RX_EP_ERRORS["direction.form"]);
    if (dosageForm !== "9" && get("form_name").value.trim()) mark(get("form_name"), RX_EP_ERRORS["direction.form_name"]);
    if (dosageForm === "1" && !get("days").value) mark(get("days"), "日数を入力してください。");
    if (dosageForm === "2" && !get("times").value) mark(get("times"), "回数を入力してください。");
    if (dosageForm === "2" && get("days").value) mark(get("days"), "頓服の日数は空にし、回数を入力してください。");
    if (dosageForm !== "2" && get("times").value) mark(get("times"), "回数を入力するのは頓服だけです。");
    if (dosageForm !== "5") for (const name of ["route", "administration"]) {
      if (get(name).value.trim()) mark(get(name), "注射の投与経路・方法が残っています。");
    }
    for (const {input} of rp.directions.supplements.fields) {
      if (!input.value.trim()) mark(input, "補足を入力するか、不要なら外してください。");
    }
    if (rp.directions.countConflict()) mark(get("per_day"), RX_EP_ERRORS.per_day);
    if (entry?.specify_count && !(Number(get("per_day").value) >= 11)) {
      mark(get("per_day"), "○回の用法には11〜99回を記入します。1〜10回は回数別の用法を選んでください。");
    }
    if (get("per_day").validity?.valid === false) mark(get("per_day"), "1日の回数は1〜99の整数で入力してください。");
    if (get("interval_days").validity?.valid === false) mark(get("interval_days"), "間隔は1〜31の整数で入力してください。");
  });
  for (const key of serverFields || []) {
    const [top, index, ...fields] = key.split(".");
    const row = top === "lines" && namedRows[Number(index) - 1];
    if (row) {
      const rp = grid.rpOf(row);
      const part = fields[0];
      if (part === "pack_exclusion" || part === "pack_exclusion_note") {
        issue(row.op, "包外の理由と補足、一包化の指示を確認してください。", row.drugLabel + "　",
          () => grid.openPrep("exclude", row, row.line, part), {item: row.line, part});
        continue;
      }
      if (part === "mix_no") {
        issue(row.op, "混合は同じ剤の薬を2つ以上選んでください。", row.drugLabel + "　");
        continue;
      }
      const {target, text} = rxServerProblem(row, rp, fields.join("."));
      issue(target, text, rp.getAttribute("aria-label") + " 薬剤" + row.number + "　");
    } else if (RX_FORM.some(([field]) => field === top)) issue(rxInput(form, top), "入力を確認してください。");
  }
  return [...issues.keys()].sort((a, b) => order.get(a) - order.get(b)).map(key => issues.get(key));
}
function rxSameHeader(header, input, patientId) {
  return header?.patient_id === patientId && RX_FORM.every(([key]) => {
    const value = input[key];
    return key === "received_at" && (value === null || value === "") ? header[key] === null || header[key] === "" :
      typeof value === "string" && header[key] === value.trim();
  });
}
function rxSamePrescriptionLine(line, input) {
  if (!line?.direction?.code || !line.dosage?.amount || !line.dosage.unit || !line.dosage.potency) return false;
  const {dosage, selection_digest, ...fields} = input;
  // Only these checkboxes are a set. The display order differs from the ledger's sorted keys.
  fields.timings = [...fields.timings].sort();
  if (!Object.keys(fields).every(key => rxEqual(line[key], fields[key]))) return false;
  return rxEqual(line.dosage, {...dosage, amount: rxReviewedAmount(dosage.amount),
    unit: dosage.unit.normalize("NFKC"), standard_unit: dosage.standard_unit.normalize("NFKC"),
    conversion: rxReviewedAmount(dosage.conversion, true), single: rxReviewedAmount(dosage.single),
    portions: dosage.portions.map(value => rxReviewedAmount(value))});
}
function rxPaperValues(origin) {
  if (!origin) return null;
  const {version, basis, work_digest, ...values} = origin;
  return values;
}
// Corrections keep the original paper row IDs. A copy only identifies the
// selected rows of the version it was made from, never the source paper.
function rxSavedRowLinks(current, copied, positions) {
  if (current?.paper_origin) {
    const paper = rxPaperValues(current.paper_origin);
    if (paper.trace) {
      const {row_ids, excluded} = paper.trace;
      const retained = new Set(positions);
      const removed = row_ids.filter((id, i) => id != null && !retained.has(i + 1));
      paper.trace = {row_ids: positions.map(pos => pos == null ? null : row_ids[pos - 1]),
        excluded: [...excluded, ...removed].sort((a, b) => a - b)};
    }
    return {paper_origin: paper};
  }
  const source = current || copied;
  const registered = source?.three_layer?.layers?.registered?.lines;
  const timed = source?.lines.some((line, i) =>
    (line.portion_codes || registered?.[i]?.portion_codes)?.some(Boolean));
  return timed ? {copy_row_ids: positions} : {};
}
// The preview canonicalizes only set-valued fields, free text, and exact amounts.
// Targets, components and steps stay ordered. Never rewrite the saved response to make it match.
function rxReviewInstruction(value, key) {
  if (Array.isArray(value)) {
    if (key === "dates" || key === "timings") return [...value].sort();
    if (key === "weekdays") {
      const order = Object.keys(RX_IX_WEEKDAYS);
      return [...value].sort((a, b) => order.indexOf(a) - order.indexOf(b));
    }
    return value.map(item => rxReviewInstruction(item));
  }
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([name, item]) => [name, rxReviewInstruction(item, name)]));
  }
  if (typeof value !== "string") return value;
  return ["amount", "ratio", "weight_kg", "numerator_amount", "denominator_amount"].includes(key) ?
    rxReviewedAmount(value.trim()) : value.trim();
}
function rxSameInstructions(received = [], expected = []) {
  return Array.isArray(received) && Array.isArray(expected) && rxEqual(received, expected);
}
function rxMatchesReview(record, checked) {
  return rxSameHeader(checked.header, record, record.patient_id) &&
    (record.issued_on_basis ?? null) === (checked.header.issued_on_basis ?? null) &&
    ["lines", "prep_groups", "mixes"].every(key => rxEqual(record[key], checked[key])) &&
    rxSameInstructions(record.instructions, checked.instructions) &&
    (checked.paper_origin === undefined || rxEqual(rxPaperValues(record.paper_origin), rxPaperValues(checked.paper_origin)));
}

function rxProfession() {
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return !!staff?.active && staff.qualifications?.includes("pharmacy.pharmacist");
}
function rxPeriodConfirmed(record, actor) {
  return record.period_confirmed_by === actor && Number.isFinite(record.period_confirmed_at) && record.period_confirmed_at > 0;
}
function rxWriteScope(form, patientId) {
  const {actor, view, mode, patient, resident} = hc, range = careRangeGuard(), turn = form.actorTurn;
  const level = hc.meta?.write_level;
  // A receipt can still belong to this chart after permission to send has changed.
  const writable = () => level && level === hc.meta?.write_level && resident === hc.resident && rxCanEnter(patientId);
  // Folding the entry can hide its controls without leaving the chart that owns the receipt.
  const current = () => form.isConnected && range() && turn === form.actorTurn && actor === hc.actor && view === hc.view && mode === hc.mode &&
    patient === hc.patient && (!patient || patient === patientId) && scopeAllowsPatient(patientId);
  return {current, visible: () => current() && rxShown(form), writable};
}
async function rxResolveConflict(record, active, label, open, sameVersion, editing = false) {
  if (!active()) return;
  const {patient_id: patient, prescription_id: id} = record;
  const result = await rxPrescriptionDetail(patient, id).catch(() => null);
  if (!active()) return;
  const latest = result?.items?.[0];
  if (latest?.patient_id !== patient || latest.prescription_id !== id ||
      !Number.isSafeInteger(latest.version) || latest.version < record.version || !Array.isArray(latest.lines)) {
    label.textContent = "最新の処方を確認できませんでした。入力を残しています。もう一度お試しください。";
    return;
  }
  if (!latest.voided_at && latest.version === record.version) return sameVersion();
  label.textContent = (latest.voided_at ? "処方が取り消されました。" : "処方が変更されました。") +
    (editing ? "入力は保存していません。" : "今回の確定操作は反映されていません。");
  const fields = [...rxIdentity(latest), ["版", `第${record.version}版 → 第${latest.version}版`]];
  if (latest.note) fields.push(["最新のメモ", latest.note]);
  const accepted = await reviewAction({title: latest.voided_at ? "取り消された処方" : "最新の処方を確認",
    fields, controls: [rxTable(latest.lines, latest)], accept: editing ? "入力を破棄して最新を開く" : "最新を開く"});
  if (accepted && active()) await open(latest);
}
// Clean corrections and period confirmations have no draft to trigger the shared leave guard.
async function rxWrite(form, button, write) {
  if (hasEditors(form)) return write();
  button.setAttribute("aria-busy", "true");
  trackEditor(button, true, "処方");
  try {return await write();}
  finally {
    trackEditor(button, false);
    button.removeAttribute("aria-busy");
  }
}
function rxConfirmation(patientId, record, onSaved, form, lock = null, open = onSaved) {
  const area = el("div", null, "rx-period-status");
  if (record.period_confirmed_at) {
    area.append(el("p", "服用期間は確定済みです。日付・日数・服用間隔の変更後は再確定が必要です。", "hc-quiet"));
    return area;
  }
  const missing = record.lines.filter(line => !line.started_on).length;
  if (missing) {
    area.append(el("p", canWriteNonclinical() ? `開始日を入力して保存してください（残り${missing}件）。` :
      `開始日が未入力の薬剤が${missing}件あります。`, "hc-caution"));
    return area;
  }
  if (!form.reviewPatient) rxSafetyBand(form, patientId);
  if (!canConfirmClinical()) {
    area.append(el("p", canWriteNonclinical() ? "服用期間の確定は、薬剤師が常駐モードでログインして行います。" :
      "服用期間は未確定です。", "hc-quiet"));
    return area;
  }
  const label = el("p", null, "hc-caution", {role: "status"});
  area.append(restrictToActor(el("p", "薬剤師による服用期間の確定待ち", "hc-caution"), () => !rxProfession()), label);
  const confirm = el("button", "服用期間を確定する（薬剤師）", "button", {type: "button"});
  const ready = () => rxShown(confirm) && canConfirmClinical() && rxProfession() && !hasEditors(form) && form.getAttribute("aria-busy") !== "true";
  confirm.onclick = async () => {
    if (confirm.disabled) return;
    if (!ready()) {label.textContent = "編集中の処方を保存してから、服用期間を確定してください。"; return;}
    const review = form.reviewPatient();
    if (!review) {label.textContent = RX_PATIENT_CHANGED; return;}
    const actor = hc.actor;
    const {visible: active} = rxWriteScope(area, patientId);
    const accepted = await reviewAction({title: "保存済みの服用期間を確認", fields: [...rxIdentity(record), ...form.allergyFields()],
      controls: [rxTable(record.lines, record), rxDoseTable(() => record)], accept: "服用期間を確定"});
    if (!accepted || !active() || !ready()) return;
    if (JSON.stringify(review) !== JSON.stringify(form.reviewPatient())) {
      label.textContent = "患者情報が変わりました。もう一度確認してください。";
      return;
    }
    confirm.disabled = true;
    lock?.(true);
    try {
      const {record: saved} = await rxWrite(form, confirm, () => hcPost("pharmacy/prescription.confirm-periods",
        {id: record.prescription_id, expected_version: record.version, ...review}, {verify: ({record: item}) =>
          item?.prescription_id === record.prescription_id && item.patient_id === patientId &&
          Number.isSafeInteger(item.version) && item.version === record.version + 1 && rxPeriodConfirmed(item, actor)}));
      label.textContent = "服用期間を確定しました。";
      if (confirm.isConnected) await refreshAfterWrite(() => onSaved(saved));
    } catch (error) {
      if (!active()) {confirm.disabled = error.code === "outcome_unknown"; return;}
      label.textContent = error.message;
      if (["version_conflict", "prescription_voided"].includes(error.code)) await rxResolveConflict(record, active, label, open, async () => {
        label.textContent = "患者情報の表示を更新します。内容を確認してから再度確定してください。";
        await form.querySelector(".rx-allergies").reload();
      });
      confirm.disabled = error.code === "outcome_unknown";
    } finally {lock?.(false);}
  };
  area.append(restrictToActor(confirm, rxProfession));
  return area;
}
// Now, to the minute, in Japan time: the value of a datetime-local field.
const rxReceivedNow = () => new Date(Date.now() + 9 * 3600e3).toISOString().slice(0, 16);
const rxRpCount = record => new Set(record.rp_numbers?.length === record.lines.length ? record.rp_numbers : rxRpNumbers(record.lines)).size;
function rxDoLabel(source, title) {
  const basis = source.fill_basis;
  const sameDay = basis?.same_day?.length ?? basis?.same_day_count;
  const details = [title, rxFillLabel(basis?.paper)];
  if (sameDay) details.push(`処方ID ${source.prescription_id}・同日交付のほかの処方${sameDay}件`);
  return details.filter(Boolean).join("　");
}
function rxPreviousMenu(menu, place, button, sources, label, choose) {
  menu.show(place, "rx-do-menu", "前回Do の処方元", sources.map((source, index) => {
    const hint = index < 9 ? String(index + 1) : "";
    return {label: rxDoLabel(source, label(source)), hint, keys: hint ? [hint] : [], run: () => choose(source)};
  }), button, button);
}
// Match pharmacy_sources.group_key for a previous prescription and the surviving source returned at save.
const rxDoSourceKey = source => source.effective_source_id != null ? `source:${source.effective_source_id}` :
  "text:" + JSON.stringify([source.institution || "", source.department || ""]);
const sameDoSource = (a, b) => a.patient_id === b.patient_id && a.prescription_id === b.prescription_id && a.version === b.version &&
  rxDoSourceKey(a) === rxDoSourceKey(b) && a.fill_basis?.revision === b.fill_basis?.revision;

// Positions count submitted drugs, excluding spare rows. Shared instructions can cover several changes.
function rxDrawMarks(grid, data) {
  for (const node of grid.diffNodes || []) node.remove();
  grid.diffNodes = [];
  const marks = data?.previous && data.marks;
  if (!marks) {grid.setComparison?.(data); return;}
  const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const seen = new Map();
  const show = (target, state, text) => {
    if (!target) return;
    const labels = seen.get(target) || new Set();
    if (labels.has(text)) return;
    labels.add(text);
    seen.set(target, labels);
    const node = el("span", text, "rx-diff chip chip-" + (state === "uncertain" || state === "missing" ? "warn" : "info"));
    target.append(node);
    grid.diffNodes.push(node);
  };
  const states = {changed: "変更", added: "追加", uncertain: "対応未確定", missing: "今回の処方に記載なし"};
  const describe = field => field.key === "drug_code" ? "薬剤コード" : field.label + " " + field.before + " → " + field.after;
  for (const mark of marks.lines) {
    const row = rows[mark.position - 1];
    if (!row) continue;
    const rp = grid.rpOf(row), name = row.querySelector(".rx-c-name");
    if (!mark.fields.length) show(name, mark.state, states[mark.state]);
    for (const field of mark.fields) {
      const key = field.key;
      const target = ["drug_name", "drug_code"].includes(key) ? name :
        key === "pack_exclusion" ? row.parts.prep :
        key === "potency" ? row.querySelector(".rx-c-potency") :
        ["dose", "daily", "conversion", "portions", "total"].includes(key) ? row.querySelector(".rx-c-qty") :
        ["days", "times"].includes(key) ? rp.inputs[rp.inputs.form.value === "2" ? "times" : "days"].parentNode :
        rp.querySelector(".rx-c-usagefield");
      show(target, mark.state, "変更 " + describe(field));
    }
  }
  for (const entry of data.instruction_comparison?.items || []) {
    if (entry.status === "same") continue;
    const {kind, status, axes} = rxPriorInstructionLabel(entry);
    const text = kind + "　" + status + axes;
    const state = entry.status === "different" && !entry.uncomparable_axes?.length ? "changed" : "uncertain";
    if (!entry.current_positions?.length) show(grid.missing, state, text);
    else for (const pos of entry.current_positions) show(rows[pos - 1]?.querySelector(".rx-c-name"), state, text);
  }
  for (const mark of marks.missing) show(grid.missing, mark.state, "前回" + mark.position + "行目　" + mark.text);
  for (const [kind, items] of [["prep_groups", marks.groups], ["mixes", marks.mixes]]) {
    for (const mark of items) {
      const label = (kind === "mixes" ? "混合" : "調剤グループ") + (mark.number || mark.previous_number);
      const text = [label, states[mark.state], ...mark.fields.map(describe)].join("　");
      if (!mark.number) show(grid.missing, mark.state, "前回" + mark.previous_positions.join("・") + "行目　" + text);
      else {
        show(grid.prepTarget(kind, mark.number), mark.state, text);
        for (const pos of mark.positions) show(rows[pos - 1]?.parts.prep, mark.state, text);
      }
    }
  }
  grid.setComparison?.(data);
}

// A shared visible-time clock keeps no reference to any editor after navigation.
const rxVisibleTime = (() => {
  let hiddenAt = document.hidden ? Date.now() : null, hidden = 0;
  const notify = () => {
    const covered = document.hidden || Boolean(document.documentElement?.hidden);
    for (const form of document.body.querySelectorAll(".rx-workspace")) form.entryVisibility?.(covered);
  };
  document.addEventListener?.("visibilitychange", () => {
    if (document.hidden) hiddenAt ??= Date.now();
    else if (hiddenAt !== null) {hidden += Date.now() - hiddenAt; hiddenAt = null;}
    notify();
  }, {capture: true});
  // A shared screen may be covered for a session check even without leaving the tab.
  if (typeof MutationObserver === "function" && document.documentElement) {
    new MutationObserver(notify).observe(document.documentElement, {attributes: true, attributeFilter: ["hidden"]});
  }
  return () => (hiddenAt ?? Date.now()) - hidden;
})();

function rxEntryCounter(form, origin, now = rxVisibleTime) {
  let last = null, elapsed = 0, keys = 0, mode = "", stopped = false;
  const tick = () => {
    if (stopped || document.hidden) return;
    const time = now();
    if (last !== null) elapsed += Math.min(60000, Math.max(0, time - last));
    last = time;
  };
  form.addEventListener("keydown", event => {
    if (stopped || document.hidden || event.repeat ||
        ["Shift", "Control", "Meta", "Alt", "AltGraph", "CapsLock", "Fn", "NumLock", "ScrollLock", "Symbol"].includes(event.key)) return;
    tick();
    keys++;
  }, true);
  form.addEventListener("input", event => {if (rxByStaff(event)) tick();}, true);
  form.addEventListener("click", tick, true);
  return {
    previous(fromList) {origin = fromList ? "list" : "previous"; mode = ""; tick();},
    choose(value) {mode = value; tick();},
    review() {
      tick();
      last = null;
      return {origin, mode, seconds: Math.round(elapsed / 1000), keys};
    },
    stop() {stopped = true;},
  };
}

// A receipt is a reference for a blank form, never a link or a prescription date.
function rxReceiptReference(row, fields, canUse, edits) {
  const {patient_id: patient, receipt_id: id, version} = row;
  const actor = hc.actor, scope = careRangeGuard();
  const panel = el("div", null, "rx-receipt-reference");
  const note = el("p", "", "hc-quiet", {role: "status"});
  panel.append(el("p", [`受取番号 ${id}`, row.received_at.replace("T", " "), row.channelLabel,
    row.issued_on && "交付日 " + row.issued_on, row.institution, row.prescriber].filter(Boolean).join("・")));
  if (!row.institution && !row.prescriber) return panel;
  const use = el("button", "医療機関・処方医を空欄に入れる", "button", {type: "button"});
  note.textContent = "原本と照合してください。処方への紐付けは別に行います。";
  panel.append(use, note);
  const active = () => panel.isConnected && canUse() && scope() && actor === hc.actor &&
    hc.patient === patient && scopeAllowsPatient(patient) && canWriteNonclinical();
  bindReadButton(use, async () => {
    const generation = edits();
    let data;
    try {
      data = await api("hc/pharmacy/receipts", scopeParams({patient, id, version}));
    } catch {
      if (active()) note.textContent = "受取を確認できませんでした。入力はそのままです。もう一度お試しください。";
      return;
    }
    if (!active()) return;
    const item = data?.items?.length === 1 && data.items[0];
    if (!item || ["patient_id", "receipt_id", "version", "received_at", "channel", "issued_on", "institution", "prescriber"]
        .some(key => (item[key] ?? null) !== (row[key] ?? null))) {
      const follow = document.activeElement === use;
      const warning = el("p", "受取が変わった可能性があります。「未入力の処方箋」の表示を更新してください。", "hc-caution",
        {role: "status", tabIndex: -1});
      panel.replaceChildren(warning);
      if (follow) warning.focus();
      return;
    }
    const names = ["institution", "prescriber"];
    if (edits() !== generation || fields.department.value || names.some(key => fields[key].value && fields[key].value !== item[key])) {
      note.textContent = "入力中の内容があるため、写していません。原本を見ながら入力してください。";
      return;
    }
    for (const key of names) {
      if (!fields[key].value && item[key]) {
        fields[key].value = item[key];
        rxNotify(fields[key], {byStaff: true});
      }
    }
    note.textContent = "受取の内容を反映しました。処方日と受付日時は変えていません。紐付けは別に行います。";
    if (document.activeElement === use) fields.issued.focus();
    use.remove();
  }, active);
  return panel;
}

// The editor is still part of the register. Measure the space below the actual
// patient header and above the navigation, including split views and zoom.
function rxFitWorkspace(form) {
  if (typeof ResizeObserver !== "function" || !form.getBoundingClientRect) return;
  let panel;
  const fit = () => {
    if (!form.isConnected) {observer.disconnect(); return;}
    const scroll = scroller();
    if (scroll !== panel) {
      if (panel) observer.unobserve(panel);
      panel = scroll;
      observer.observe(panel);
    }
    const bottom = scroll === $("timeline-panel") ? scroll.getBoundingClientRect().bottom : scroll.clientHeight;
    const space = bottom - readingEdge(scroll) - (parseFloat(getComputedStyle(scroll).scrollPaddingBottom) || 0);
    if (space > 0) form.style.setProperty("--rx-room", Math.floor(space) + "px");
  };
  const observer = new ResizeObserver(fit);
  observer.observe(form);
  form.fitWorkspace = fit;
}

// Keep the input nodes, their row identities and the page anchor alive while inspecting the same draft.
function rxEntryViews(form, grid, lines, pages, menu, refreshPage, navigation) {
  const body = el("div", null, "rx-view-body", {role: "region", tabIndex: 0, hidden: true});
  const views = [["order", "処方順"], ["prep", "調剤別"], ["dose", "服用・投与"]];
  const bar = rxViewButtons(views, key => select(key, true));
  const notice = el("p", null, "hc-quiet", {role: "status", hidden: true});
  let row = null, back = null, turn = 0;
  lines.prepend(notice);
  lines.append(body);
  const canReturn = () => back && lines.contains(back) && rxShown(back, lines);
  const clearNotice = () => {notice.hidden = true;};
  grid.table.addEventListener("input", clearNotice);
  lines.addEventListener("focusin", ({target}) => {
    if (target.closest(".rx-menu") || !(grid.table.contains(target) ||
        grid.prepPanel?.contains(target) || grid.instructionPanel?.contains(target))) return;
    const source = grid.drugOf(target);
    // Opening the menu by touch focuses its button before the action runs.
    if (source && target === source.op && source === row && canReturn()) return;
    row = source;
    back = target;
  });
  const focus = field => {
    if (!field || !lines.contains(field) || field.disabled) return;
    revealEditorField(field);
    field.focus({preventScroll: true});
    field.scrollIntoView?.({block: "nearest", inline: "nearest"});
  };
  const origin = (key, ref) => {
    const top = body.scrollTop;
    return {label: views.find(([id]) => id === key)[1], heading: body, restore: same => {
      lines.closest(".tabbed-panel").reveal();
      select(key);
      body.scrollTop = top;
      if (!same) return {heading: body, reason: "処方の版が変わりました。最新の表で対象を確認してください。"};
      const matches = [...body.querySelectorAll("button")].filter(button => {
        if (!button.rxViewRef) return false;
        const now = rxViewReference(grid, button.rxViewRef);
        return rxSameReference(now, ref);
      });
      return {field: matches.length === 1 && matches[0], heading: body};
    }};
  };
  function draw(key) {
    const current = ++turn, visible = grid.changeScope();
    rxDrawDoseView(body, grid.displayRx(), key, ref => {
      if (current !== turn || !visible()) return;
      const target = rxViewReference(grid, ref);
      navigation.move(target, origin(key, target));
    });
    const matches = [...body.querySelectorAll(".rx-view-drug")].filter(button => row && button.rxSource === row);
    for (const button of matches) {
      button.setAttribute("aria-current", "true");
      button.append(el("span", "元の行", "rx-view-mark"));
    }
    return matches;
  }
  function select(key, restore = false, fromRow = false) {
    const editing = key === "order";
    if (restore || fromRow) {
      if (!grid.changeScope()() || !rxCanEnter(hc.patient) || grid.pendingChoice()) return;
      const reason = form.rxComposing ? "入力を確定してから、表示を切り替えてください。" :
        !editing && !(fromRow ? [row] : grid.rows()).some(drug => drug.inputs.drug_name.value.trim()) ?
          "薬品名を入力すると、この薬の調剤方法や服用時点を確認できます。" : "";
      if (reason) {
        notice.textContent = reason;
        notice.hidden = false;
        if (!form.rxComposing) focus((fromRow ? row : grid.rows()[0])?.inputs.drug_name);
        return;
      }
    }
    clearNotice();
    menu.close(false);
    lines.dataset.rxView = key;
    bar.show(key);
    body.hidden = editing;
    pages.hidden = !editing;
    if (editing) {
      turn++;
      body.replaceChildren();
      refreshPage();
      if (restore) focus(canReturn() ? back : grid.prepInput || grid.instructionInput);
    } else {
      body.setAttribute("aria-label", views.find(([id]) => id === key)[1] + "・処方全体");
      body.scrollTop = 0;
      const matches = draw(key);
      if (fromRow) (matches.length === 1 ? matches[0] : body).focus({preventScroll: true});
      matches[0]?.scrollIntoView?.({block: "nearest", inline: "nearest"});
    }
  }
  grid.viewDrug = (key, source, trigger) => {
    if (!grid.table.contains(source)) return;
    if (row !== source || back === source.op || !canReturn()) back = trigger;
    row = source;
    select(key, false, true);
  };
  // Validation, F8 and the final dialog all use revealEditorField.
  lines.revealField = () => {if (!body.hidden) select("order");};
  bar.show("order");
  const reset = () => {
    row = back = null;
    clearNotice();
    if (!body.hidden) select("order");
  };
  return {bar, reset, origin, show: select, refresh: () => {if (!body.hidden) draw(lines.dataset.rxView);}};
}

// Keep a return point only in the live form. A backgrounded QR form cannot
// be entered, so check the read and write scopes on return and again on use.
function rxEntryResume(form, grid, focusField, capture, resumePreview) {
  const guide = el("div", null, "rx-undo-bar rx-entry-return", {hidden: true});
  const status = el("span", "", "", {role: "status"});
  const back = el("button", "編集に戻る", "text-button", {type: "button"});
  guide.append(status, back);
  form.prepend(guide);
  // A scan can finish after the shared screen was covered, before this editor existed.
  let point = null, interrupted = document.hidden || document.documentElement?.hidden ? capture() : null;
  const clear = () => {
    point = null;
    guide.hidden = true;
    status.textContent = "";
  };
  const valid = () => point && !document.hidden && point.current() && form.contains(point.field) &&
    rxShown(point.field) && !point.field.closest("details:not([open])") && !point.field.matches(":disabled");
  form.entryVisibility = hidden => {
    if (!hidden) {
      if (document.hidden || document.documentElement?.hidden) return;
      const current = interrupted;
      interrupted = null;
      if (current?.canCompare()) resumePreview();
      if (!valid()) return clear();
      guide.hidden = false;
      status.textContent = point.note;
      return;
    }
    if (interrupted) return;
    interrupted = capture();
    const field = document.activeElement;
    // Skip only the shared screen curtain. A parked form is still hidden.
    if (!form.contains(field) || !rxShown(field, document.documentElement) ||
        !["input", "textarea", "select"].includes(rxTag(field))) return;
    clear();
    const pending = field.closest(".rx-prep-editor") ? grid.prepInput :
      field.closest(".rx-instruction-editor") ? grid.instructionInput : null;
    // The opening row may no longer be selected. Name only the position shared by all current targets.
    const targets = pending?.rxTargets();
    const row = targets ? targets[0] : grid.drugOf(field);
    const rp = row ? grid.rpOf(row) : !targets && field.closest(".rx-rp");
    const shared = rp?.number && (!targets || targets.every(drug => grid.rpOf(drug) === rp));
    const index = shared && row && (!targets || targets.length === 1) ? grid.rowsOf(rp).indexOf(row) : -1;
    const position = shared ? `剤${rp.number}` + (index >= 0 ? `・${index + 1}薬目` : "") : "";
    const kind = grid.instructionPanel?.querySelector('[name="ix_kind"]')?.value;
    const label = pending?.rxLabel || RX_IX_KINDS[kind]?.split("（")[0];
    const note = [position, pending ? (label || "指示") + "の入力途中（未反映）" :
      form.dataset.unsaved === "true" ? "処方の変更は未保存" : "処方の入力途中"].filter(Boolean).join("　");
    point = {field, note, current: interrupted.canReturn, start: field.selectionStart, end: field.selectionEnd, direction: field.selectionDirection};
  };
  back.onclick = () => {
    if (!valid() || form.rxComposing) return clear();
    const {field, start, end, direction} = point;
    clear();
    focusField(field, {preventScroll: true});
    if (start != null && end != null) field.setSelectionRange?.(start, end, direction);
    field.scrollIntoView?.({block: "nearest", inline: "nearest"});
  };
  // Removing the guide on pointer focus could move a button before click.
  for (const type of ["click", "input"]) form.addEventListener(type, () => {if (point) clear();});
  return clear;
}

// The prescription workspace. ``options``: copiedFrom {id, version, issued_on, patient} for a draft from a saved
// prescription; origin {kind, label} for a draft read from elsewhere; doFrom, a source of 前回Do to start with;
// used, the source keys and prescription IDs already saved in this sitting.
function rxForm(patientId, record, onSaved, options = {}) {
  record = rxCheckedTargets(record);
  if (record?.unreadable_targets) return el("p", RX_MISSING_TARGET_NOTICE, "hc-caution", {role: "status"});
  let copiedFrom = options.copiedFrom || null;
  const form = el("form", null, "rx-form rx-workspace actor-restricted", {noValidate: true});
  form.actorTurn = 0;
  const problems = formProblems(form), message = el("p", null, "state-note", {role: "status"});
  const identity = () => rxPatient(patientId);
  const context = el("div", null, "rx-context");
  const {opened, allergies} = rxSafetyBand(form, patientId, copiedFrom?.patient, context);
  let current = record?.prescription_id && !copiedFrom ? record : null;
  let copySource = copiedFrom ? record : null;
  const usedSources = new Set(options.used || []);
  const counter = current || options.origin ? null : rxEntryCounter(form, copiedFrom ? "copy" : "blank");
  // The table reports changes while it is built; the rail listens once it exists.
  let ready = false;
  const grid = rxGrid(record, {patientId, copied: Boolean(copiedFrom), changed: () => changed(), unmark: problems.unmark, edited: () => {edits++;},
    leave: () => {memo.open = true; focusField(note);}, reviewTarget: () => save,
    message: text => {message.dataset.tone = "warn"; message.textContent = text;}, advance: target => advance(target),
    excludeId: () => current?.prescription_id ?? null});
  form.grid = grid;
  grid.viewSource = () => {
    if (current || !copySource || !copiedFrom) return current || copySource;
    const edition = {patient_id: patientId, prescription_id: copiedFrom.id, version: copiedFrom.version};
    if (Object.keys(edition).some(key => copySource[key] != null && copySource[key] !== edition[key])) return null;
    return {...copySource, ...edition};
  };
  grid.actorInfo = () => ({actor: hc.actor, isPharmacist: rxProfession()});
  grid.missing = el("div", null, "rx-missing", {"aria-live": "polite"});
  const menu = rxMenu(form);
  grid.menu = menu;

  // ---- The prescription header precedes the column titles for its medicines.
  const control = (name, value, label, attrs = {}) => {
    const input = el("input", null, "", {name, value: value == null ? "" : String(value), autocomplete: "off", ...attrs});
    input.setAttribute("aria-label", label);
    return input;
  };
  const dateLabel = options.read ? "交付日（必須）" : "処方日（必須）";
  const book = options.read?.source_kind === "techo";
  const issued = rxEnter(control("issued_on", book ? "" : record?.issued_on, dateLabel, {type: "date", required: true}));
  if (current?.dispensed_on) issued.max = current.dispensed_on;
  const institution = rxEnter(control("institution", record?.institution, "医療機関", {maxLength: 100, id: `rx-institution-${++recordControlId}`}));
  const department = rxEnter(control("department", record?.department, "診療科", {maxLength: 60}));
  const prescriber = rxEnter(control("prescriber", record?.prescriber, "処方医", {maxLength: 60}));
  const kind = rxEnter(rxSelect("prescription_kind", RX_KINDS, record?.prescription_kind));
  kind.setAttribute("aria-label", "定期・臨時");
  // An unchosen kind stays a valid record, which the readers treat as an estimate (#1122): say so next to 未入力.
  const kindNote = el("p", "", "hc-quiet rx-kind-note", {role: "status"});
  grid.prescriptionKind = () => kind.value;
  const syncKindNote = () => {
    kindNote.textContent = kind.value ? "" : "未入力は推定扱い";
    for (const rp of grid.rps()) rp.refreshHead();
  };
  for (const type of ["input", "change"]) kind.addEventListener(type, syncKindNote);
  syncKindNote();
  const date = el("div", null, "rx-date", rxLabeled(dateLabel, issued, "rx-field rx-field-date"));
  const sheet = el("div", null, "rx-sheet rx-sheet-row rx-sheet-fields", {role: "group", "aria-label": "処方情報"},
    rxLabeled("医療機関", institution, "rx-field rx-field-wide"),
    rxLabeled("診療科", department), rxLabeled("処方医", prescriber),
    el("div", null, "rx-kind-field", rxLabeled("定期・臨時", kind), kindNote));

  // ---- Reception, dates and source. The original document opens next to the medicine count.
  const received = control("received_at", record?.prescription_id ? record.received_at : rxReceivedNow(), "受付日時（日本時間）", {type: "datetime-local"});
  const startAll = control("start_all", "", "服用開始日（まとめて）", {type: "date"});
  const origin = el("span", current ? "登録済みの処方を訂正" : "手入力", "rx-origin-note");
  const doButton = el("button", null, "button rx-do", {type: "button", disabled: true, "aria-haspopup": "menu"});
  doButton.append(el("b", "前回Do"), el("span", "前回の処方を確かめています…", "rx-do-source"));
  const starts = el("div", null, "rx-starts");
  const originalButton = el("button", "原本を開く", "text-button rx-original-open", {type: "button"});
  const original = el("div", null, "rx-original", {id: `rx-original-${++recordControlId}`});
  originalButton.setAttribute("aria-controls", original.id);
  original.hidden = true;
  const band = el("div", null, "rx-recv", {role: "group", "aria-label": "受付"},
    rxLabeled("受付日時（日本時間）", received), rxLabeled("開始日を一括入力", startAll), doButton);
  if (current || copiedFrom || options.origin) doButton.hidden = true;
  if (options.origin) origin.textContent = `${options.origin.label}から作成`;
  if (copiedFrom) origin.textContent = `${copiedFrom.issued_on ? dayLabel(copiedFrom.issued_on) + "の" : ""}処方から作成`;

  const note = el("textarea", null, "", {name: "note", rows: 2, maxLength: 500, value: record?.note || ""});
  note.value = record?.note || "";
  const memo = el("details", null, "rx-note", el("summary", "メモ"), rxLabeled("メモ（500字まで）", note));
  memo.open = Boolean(note.value);
  const sourcePicker = rxSourcePicker(form, patientId);
  sheet.append(sourcePicker);
  const reception = el("div", null, "rx-reception", band, sheet);
  const pages = el("div", null, "rx-page-tools");
  const shortcuts = el("div", null, "rx-shortcuts", starts);
  const instructions = el("div", null, "rx-adjustments", grid.legend, grid.prepPanel,
    ...(grid.instructionPanel ? [grid.instructionPanel] : []));
  const lines = el("div", null, "rx-lines", shortcuts, instructions, original,
    el("div", null, "rx-grid-scroll", grid.table), grid.missing, grid.undoBar);
  grid.history = rxBatchHistory(grid, () => {edits++; changed();}, lines);
  lines.append(grid.history.bar);
  const navigation = rxInputNavigation(form, patientId, () => paging.bookmark());
  const views = rxEntryViews(form, grid, lines, pages, menu, () => paging.refresh(), navigation);
  const tools = el("div", null, "rx-table-tools", grid.count, views.bar, originalButton, pages);
  const extras = el("div", null, "rx-options", memo,
      el("details", null, "rx-keys hc-quiet", el("summary", "キー操作"), el("p", RX_KEY_HINTS),
        ...[kind, grid.rps()[0].inputs.form, grid.rows()[0].inputs.potency].map(select => el("p", select.title))));

  // ---- The rail: the next step with the one green button, what will change, and what comes after.
  const editLabel = "保存前に確認";
  const save = el("button", current ? editLabel : "登録前に確認", "button button-primary", {type: "submit"});
  const resend = el("button", "同じ内容で再送", "button button-primary rx-resend", {type: "button", hidden: true});
  const nextText = el("p", "", "rx-next-text hc-caution", {id: `rx-next-text-${++recordControlId}`});
  const outlook = el("section", null, "rx-outlook", {"aria-label": "前回との違い"},
    el("h3", "前回との違い"), el("p", current ? "訂正すると、同じ処方元の前回と比べます。" :
      "処方日と必要な欄がそろうと、前回との違いを表示します。", "hc-quiet"));
  const after = el("div", null, "rx-after");
  const toInputs = el("button", "入力に戻る", "text-button rx-jump", {type: "button"});
  const next = el("section", null, "rx-next", {tabIndex: -1, "aria-label": "処方の登録・保存"},
    el("h2", "次にすること", "sr-only"), nextText, save, resend, message, toInputs, navigation.back, navigation.notice);
  const toReview = el("button", "確認欄へ", "text-button rx-jump", {type: "button"});
  toReview.onclick = () => {stages.select("review"); next.focus({preventScroll: true});};
  toInputs.onclick = () => form.focusEntry();
  band.append(toReview);
  const comparison = el("div", null, "rx-comparison", outlook, grid.instructionComparisonBox);
  const rail = el("div", null, "rx-rail", extras, comparison, after);
  // Share the live result across stages. Container queries handle resizing without moving focus.
  const placeComparison = stage => {
    if (stage === "lines") lines.parentNode.append(comparison);
    else if (comparison.parentNode !== rail) rail.insertBefore(comparison, after);
  };
  let initialInstructions = record?.instructions;
  const paperCrush = !initialInstructions && !current && !copiedFrom && options.read?.source_kind === "rx";
  if (paperCrush) {
    // 81/181/281 can mark the same drug. The reader has already resolved their
    // overlap into groups whose members follow row keys, including unnamed rows.
    const crush = record.instruction_drafts?.filter(item => item.kind === "processing" &&
      item.status === "confirmed" && item.value?.method === "crush") || [];
    initialInstructions = [];
    for (const group of record.prep_groups || []) {
      if (group.kind !== "crush" || !group.positions.length) continue;
      const draft = crush.find(item => item.targets.some(t => group.positions.every(pos =>
        t.scope === "line" ? t.number === pos : t.scope === "rp" && t.number === record.lines[pos - 1]?.rp_no)));
      if (draft) initialInstructions.push({...draft, targets: [{scope: "group", number: group.group_no}],
        value: {method: "crush", confirmation: {status: "unconfirmed"}}});
    }
  }
  if (initialInstructions?.length) {
    grid.loadInstructions?.(initialInstructions, {
      mode: current ? "edit" : copiedFrom ? "copy" : paperCrush ? "paperCrush" : "create",
      source: copiedFrom,
    });
  }
  let readFocus = null;
  const begin = record || options.origin ? "lines" : "reception";
  const stages = tabbedPanels([
    ["reception", "受付・処方元", [reception]],
    ["lines", "処方内容", [lines]],
    ["review", "差分・確認", [rail]],
  ], begin, {label: "処方入力の工程", onSelect: stage => {
    if (form.dataset.stage === stage) return;
    menu.close(false);
    form.dataset.stage = stage;
    placeComparison(stage);
    tools.hidden = stage !== "lines";
    readFocus?.place();
    form.fitWorkspace?.();
    if (stage === "lines") paging?.refresh();
    if (stage === "review") readFocus?.review();
  }});
  form.dataset.stage = begin;
  placeComparison(begin);
  const main = stages.node;
  main.className += " rx-main-area rx-tabs";
  main.insertBefore(tools, main.children[1]);
  tools.hidden = begin !== "lines";
  const focusField = (field, options) => {
    if (!field) return;
    const panel = field.closest(".tabbed-panel");
    if (panel?.hidden && main.contains(panel)) panel.reveal();
    if (lines.contains(field)) lines.revealField();
    field.focus(options);
  };
  const reachable = field => rxShown(field, field.closest(".tabbed-panel") || form);
  reception.append(el("button", "処方内容へ", "button rx-forward", {type: "button", onclick: () => {
    const field = grid.rows()[0]?.inputs.drug_name;
    stages.select("lines");
    focusField(field, {preventScroll: true});
  }}));
  // The safety band (design 3.1): the allergies and the patient's own cautions, above every line being entered.
  const heading = rxPatientHeading(patientId);
  heading.tabIndex = -1;
  const state = el("span", "", "rx-entry-state");
  let busy = false, blocked = false, pending = null, sending = false, entryPhase = "";
  const showState = () => {
    let statusCode = current ? (form.dataset.unsaved === "true" ? "unsaved" : "saved") : "unsaved";
    let text = current ? `処方ID ${current.prescription_id}・第${current.version}版` +
      (form.dataset.unsaved === "true" ? "・変更は未保存" : "") : "未登録";
    if (pending) {
      statusCode = "unknown";
      text = "登録結果が不明";
    } else if (entryPhase === "saving") {
      statusCode = "saving";
      text = current ? "保存中" : "登録中";
    } else if (entryPhase === "reviewing") {
      statusCode = "reviewing";
      text = "確認中";
    } else if (entryPhase === "saved_history_failed" && current) {
      statusCode = "saved_history_failed";
      text = `処方ID ${current.prescription_id}・第${current.version}版・登録済み（履歴更新に失敗）`;
    } else if (entryPhase === "conflict") {
      statusCode = "conflict";
      text += "・競合あり";
    } else if (entryPhase === "invalid") {
      statusCode = "invalid";
    }
    form.dataset.rxStatus = statusCode;
    if (state.textContent !== text) state.textContent = text;
  };
  showState();
  heading.append(state);
  let lastField = null, fieldEdition = null, restorePlace = null;
  form.addEventListener("focusin", ({target}) => {
    if (["input", "textarea", "select"].includes(rxTag(target)) && !sourcePicker.contains(target)) {
      lastField = target;
      fieldEdition = grid.sameEdition();
    }
  });
  const resumePreview = () => {
    if (previewPaused && canUseRead()) preview();
  };
  form.focusEntry = () => {
    if (!rxShown(form) || document.hidden || document.documentElement?.hidden || !canUseRead()) return;
    if (form.holdEntry() || !navigation.ready({resuming: true})) return;
    resumePreview();
    form.fitWorkspace?.();
    const shown = input => reachable(input) && !input.closest?.("details:not([open])");
    if (lastField) {
      if (!fieldEdition()) {
        navigation.explain("処方の版が変わりました。最新の処方内容を確認してください。", heading);
        return;
      }
      if (!form.contains(lastField) || lastField.disabled) {
        navigation.explain("前に入力していた欄は現在の処方にありません。処方内容を確認してください。", heading);
        return;
      }
      revealEditorField(lastField);
      focusReadingStart(lastField, form);
      return;
    }
    const missing = readFocus.currentIssues({recheck: true}).find(({input}) => shown(input));
    const target = missing?.input || heading;
    if (target !== heading) revealEditorField(target);
    focusReadingStart(target, form);
  };
  context.prepend(heading);
  context.append(origin, date, next);
  form.append(context, problems.summary, main);
  rxFitWorkspace(form);
  const paging = rxTablePages(form, grid, pages);
  const unreadable = record?.lines?.flatMap((line, i) => line.unreadable_direction ? [i + 1] : []);
  if (unreadable?.length) form.prepend(el("p",
    unreadable.join("・") + "行目の用法を読み取れません。原本で剤形と用法、補足を確認し、同じ剤の分も入力し直してください。", "hc-caution"));

  let read = options.read ? rxReadNotes(form, options.read) : null;
  // A parked form remains connected, but belongs to its original scan and operator.
  const canUseRead = () => !read || !document.documentElement?.hidden && options.canEnterRead?.() !== false;
  grid.changeScope = () => {
    const scope = rxWriteScope(form, patientId);
    return () => !busy && !blocked && !pending && canUseRead() && scope.visible();
  };
  let matchButton = null, matched = null;
  const showMatches = data => {
    if (matched === data) return;
    matched = data;
    if (matchButton) matchButton.updateMatches(data);
    else if (data?.matches?.length) {
      matchButton = rxMatchButton(patientId, data, () =>
        !blocked && !busy && !pending && !current && canUseRead() && rxShown(form));
      if (matchButton) context.append(matchButton);
    }
  };
  // Once a check has shown errors, a fresh response can mark the corrected value again.
  // This outlives the old response, whose targets stop applying as they are edited.
  let applicable = null, invalidDates = new Set();
  const invalidDate = input => input === received ? input.validity?.valid === false : !!input.validity?.badInput;
  const validate = fields => {
    const order = new Map();
    return {issues: rxProblems(form, fields, order), order};
  };
  const refreshProblems = (jump = false, checked = null) => {
    const fields = applicable?.();
    // A locally blocked retry still needs any unrelated server errors.
    const {issues, order} = checked && !fields?.length ? checked : validate(fields);
    invalidDates = new Set(issues.map(issue => issue.input).filter(invalidDate));
    grid.refreshHeads(issues);
    if (applicable && !fields.length) applicable = null;
    return readFocus.refresh(issues, order, jump);
  };
  const receiveIssues = (positions, fields, jump = false) => {
    if (!jump && !applicable && !fields?.length) return false;
    applicable = positions && fields?.length ? () => positions(fields) : null;
    return refreshProblems(jump);
  };
  if (read) {
    form.readOriginal = read.original;
    form.insertBefore(read.top, main);
    showMatches(options.read);
  }
  readFocus = rxReadFocus(form, read?.source, problems, rail, {
    equal: rxEqual, navigation, refreshProblems, next,
  });
  starts.dataset.noDraft = "true";
  const draftsEnabled = hc.editorDrafts !== false && globalThis.crypto?.subtle;
  let rowDraft = null;
  const reset = guardForm(form, "処方");
  band.dataset.draftAnchor = "true";
  if (!record?.prescription_id) received.dataset.draftClock = "true";
  // Even a header-only draft must wait for the open editor. Its controls
  // are deliberately absent from the persisted field list.
  form.draftRestoreBlock = () => grid.prepInput || grid.instructionInput ?
    "前の下書きがあります。入力中の指示を反映するか「やめる」を選んでから、下書きを確認してください。" : "";
  form.draftRestoredNote = "一時保存した項目を復元しました（未登録）。追加指示と薬剤師の確認は下書きに含まれません。原本から再確認してください。";
  const bindPrescription = () => {
    // The scan owns all unsaved documents in memory. Only a confirmed record
    // can later use the normal correction draft path.
    if (read) return;
    if (draftsEnabled && !rowDraft) rowDraft = rxDraftRows(form, grid);
    bindEditorDraft(form, ["prescription", patientId, opened?.version ?? null,
      ...(current ? ["edit", current.prescription_id, current.version] : ["create", copiedFrom?.id ?? null,
        copiedFrom?.version ?? null, options.receipt?.receipt_id ?? null, options.receipt?.version ?? null,
        options.origin?.kind ?? "manual", null])]);
  };
  bindPrescription();
  // ---- Unsaved: a field changed, the rows changed (a drug taken out, moved or split: no field shows it), or a draft
  // never saved. One decision, made after the field comparison, so a field typed back never hides the rest.
  let draft = Boolean(copiedFrom || options.origin), baseline = null, edits = 0;
  const clearGuide = rxEntryResume(form, grid, focusField, () => {
    const allowed = grid.changeScope(), revision = edits, source = current, version = current?.version;
    const {receipt_id, version: receiptVersion} = options.receipt || {};
    const patient = ledgerPatient(patientId), patientVersion = patient?.version, level = hc.meta?.write_level;
    const stage = form.dataset.stage, resident = hc.resident;
    const canCompare = () => allowed() && hc.enabled && resident === hc.resident && (!resident || hc.actor) && canWriteNonclinical() &&
      level && level === hc.meta?.write_level &&
      hc.patient === patientId && patient && patient === ledgerPatient(patientId) && patient.version === patientVersion &&
      current === source && current?.version === version && options.receipt?.receipt_id === receipt_id &&
      options.receipt?.version === receiptVersion && !sending;
    // A pending usage lookup can complete while hidden. Compare the new values, but do not restore a stale selection.
    return {canCompare, canReturn: () => canCompare() && revision === edits && stage === form.dataset.stage};
  }, resumePreview);
  const clearResume = () => {
    clearGuide();
    navigation.clear();
    readFocus.reset();
    applicable = null;
    comparisonReturn = reviewReturn = null;
    restorePlace = lastField = fieldEdition = null;
  };
  form.usageSearchScope = () => rxWriteScope(form, patientId).visible;
  form.drugSearchScope = () => {
    const scope = rxWriteScope(form, patientId), version = edits;
    return () => scope.visible() && edits === version;
  };
  const snapshot = (input = values()) => JSON.stringify([input, read?.terms(), dispensingLink()]);
  const markUnsaved = () => {
    if (!ready) return;
    if (!draft && form.dataset.unsaved === "true") return showState();
    const label = draft ? "作成中の処方" : baseline !== null && snapshot() !== baseline ? "処方" : "";
    if (!label) return showState();
    trackEditor(form, true, label);
    form.dataset.unsaved = "true";
    showState();
  };
  const saved = () => {draft = false; reset(); baseline = snapshot(); showState();};
  for (const type of ["input", "change"]) form.addEventListener(type, event => {
    if (rxByStaff(event)) edits++;
    markUnsaved();
  });
  form.holdEntry = () => {
    if (!sending && !pending && (!busy || current)) return false;
    focusReadingStart(next);
    return true;
  };
  const held = () => grid.rows().filter(row => row.review && !row.review.done).length;
  const refreshNext = () => {
    const count = held();
    nextText.textContent = blocked && !pending ? "入力はこの画面に残しています。ここからは再登録できません。" :
      count ? `要確認 ${count}行を直すか、このまま使うを選んでください。` :
      "";
    nextText.hidden = !nextText.textContent;
    save.disabled = busy || blocked || count > 0;
    save.hidden = !resend.hidden || Boolean(read && pending);
    save.title = current ? "訂正内容を確認して保存" : "登録内容を確認して登録";
    if (nextText.textContent) save.setAttribute("aria-describedby", nextText.id);
    else save.removeAttribute("aria-describedby");
    resend.disabled = busy;
    toInputs.disabled = busy || blocked;
    readFocus.disable(busy || blocked || Boolean(pending));
    for (const button of after.querySelectorAll(".rx-do-next")) button.disabled = busy || blocked;
  };

  // ---- Rows read from elsewhere wait for a person: fix them or keep them (design 3.11).
  const markReviews = () => {
    const lines = record?.lines || [];
    grid.rows().forEach((row, index) => {
      const reason = lines[index]?.needs_review;
      if (!reason || row.review) return;
      row.review = {reason, done: false};
      const keep = el("button", "このまま使う", "text-button", {type: "button"});
      const box = el("p", null, "rx-review-note", el("span", `要確認　${reason}`), keep);
      const done = () => {row.review.done = true; box.remove(); row.refreshMarks(); refreshNext();};
      keep.onclick = done;
      for (const input of Object.values(row.inputs)) input.addEventListener("input", event => {if (rxByStaff(event) && !row.review.done) done();});
      row.querySelector(".rx-c-name").append(box);
      row.refreshMarks();
    });
  };
  if (options.origin) markReviews();

  // ---- The start of every rp left empty (design 3.6). A start the band filled follows the band; a typed one stays.
  const batchStarts = rxBatchStarts(grid, band, startAll, () => changed(), patientId);
  // A native date segment can change validity while value stays "" and
  // no input fires. Delegate to include RPs added or split during editing.
  const checkDate = ({target}) => {
    if (target !== startAll && target !== received && !["started_on", "ended_on"].includes(target.name)) return;
    if (invalidDate(target) !== invalidDates.has(target)) refreshProblems();
  };
  for (const type of ["change", "keyup", "focusout"]) form.addEventListener(type, checkDate);
  const bulk = el("div", null, "rx-bulk-days");
  const batchDays = rxBatchDays(form, bulk, {
    counter, unmark: problems.unmark, changed: () => changed(), message, focusField, patientId,
  });
  const openFinder = rxBatchNavigator(form, patientId, navigation, readFocus,
    (trigger, scope) => batchDays.begin(trigger, scope), (trigger, scope) => batchStarts.choose(trigger, scope));
  const findButton = el("button", "探す", "text-button rx-page-find", {type: "button", "aria-haspopup": "dialog",
    onclick: () => openFinder(findButton)});
  pages.prepend(findButton);

  // ---- The outlook: the difference from the prescription a save would be compared with (design 3.15).
  let previewTimer = null, previewTurn = 0, previewPaused = false, activeReview = null;
  const {dispensingReads} = options;
  const linkage = !current && !copiedFrom && !options.dispensingLink
    ? rxDispensingChoice(patientId, options.read, dispensingReads, issued, () => changed(true)) : null;
  if (linkage) (read ? context : sheet).append(linkage.container);
  let comparedBooks, comparisonList = {}, comparisonReturn = null, reviewReturn = null;
  // A correction has no picker. Its comparison depends on the editions returned by the server.
  function retireComparison(books) {
    if (!current || !dispensingReads?.superseded(books)) return false;
    previewTurn++;
    drawComparison(null);
    outlookFailed("調剤資料が更新されました。もう一度計算して、最新の内容を確認してください。");
    activeReview?.invalidate();
    return true;
  }
  form.refreshDispensing = restored => {
    if (current) return retireComparison(comparedBooks);
    linkage?.refresh(restored);
    const reason = linkage?.expired();
    if (reason) activeReview?.invalidate(reason);
  };
  function dispensingLink() {
    return current ? null : options.dispensingLink || linkage?.selected();
  }
  const values = plan => {
    const positions = [];
    const base = {...formValues(form, RX_FORM), ...grid.collect(plan, positions),
      ...rxSavedRowLinks(current, copySource, positions)};
    const instructions = grid.collectInstructions?.() || [];
    if (instructions.length || grid.hasSavedInstructions?.()) base.instructions = instructions;
    return base;
  };
  const asRequest = (input, linkOverride = null) => {
    if (current) return {id: current.prescription_id, expected_version: current.version, values: input,
      ...(hc.actor ? {actor: hc.actor} : {})};
    const link = linkOverride || dispensingLink();
    const reviewInfo = link ? form.reviewPatient?.() : null;
    return {
      values: {...input, patient_id: patientId, ...(copiedFrom ? {copied_from: copiedFrom.id} : {})},
      ...read?.terms(),
      ...(copiedFrom ? {expected_source_version: copiedFrom.version} : {}),
      ...(selectedSource ? {expected_previous_key: rxDoSourceKey(selectedSource)} : {}),
      ...(link ? {actor: hc.actor, dispensing_link: link, expected_patient_version: reviewInfo?.expected_patient_version} : {}),
    };
  };
  // A text field can fire change on blur after its input has already been compared.
  // Bind the links to the submitted values, rows and edition, not the event count.
  const captureSubmission = input => {
    const before = snapshot(input), submitted = rxSubmittedPositions(grid);
    const positions = rxReadPositions(form, () => formValues(form, RX_FORM), rxEqual, submitted);
    const rows = submitted.sent.map(item => item.row);
    return {input, before, submitted, positions, rows, matches: () => submitted.sameRows() && before === snapshot()};
  };
  // The comparison and confirmation can overlap. Only share in-flight checks for the
  // very same draft, never a past approval, and never a write.
  let checking = null;
  const inspect = ({input, positions}, selected = {}) => {
    const body = {...asRequest(input), ...selected}, key = JSON.stringify([edits, body]);
    if (checking?.key === key && checking.scope.current() && checking.scope.writable()) return checking.result;
    const request = dispensingReads?.beginRequest(body);
    const result = csrfPost("api/hc/pharmacy/prescription.preview", body, hc.csrf).then(async ({ok, data, status}) => {
      const link = body.dispensing_link;
      if (!ok) {
        const reason = status === 413 ? "処方の入力が上限を超えています。メモや補足の長さを確認してください。" :
          HC_ERRORS[data?.error] || "処方の内容を確認できません。";
        const error = Object.assign(new Error(reason), {code: data?.error, status, positions,
          fields: Array.isArray(data?.fields) ? data.fields : []});
        error.dispensingChanged = await request?.confirmedChange(error);
        throw error;
      }
      const proposal = link && !link.pairs;
      if (!rxSameHeader(data?.header, input, patientId) ||
          (proposal ? data.digest !== null : typeof data.digest !== "string" || !/^[a-f0-9]{64}$/.test(data.digest)) ||
          (link && !rxCheckedDispensing(data.dispensing_link, link, rxEqual)) ||
          (input.paper_origin && !rxEqual(input.paper_origin, rxPaperValues(data.paper_origin))) ||
          (body.read && !read?.matchesDate(data.header, body)) ||
          !rxEqual(data.prep_groups, input.prep_groups) || !rxEqual(data.mixes, input.mixes) ||
          !rxSameInstructions(data.instructions, rxReviewInstruction(input.instructions)) ||
          !Array.isArray(data.lines) || data.lines.length !== input.lines.length ||
          !Array.isArray(data.unverified_products) || data.unverified_products.some(index =>
            !Number.isInteger(index) || index < 1 || index > input.lines.length) ||
          data.lines.some((line, i) => !rxSamePrescriptionLine(line, input.lines[i]))) {
        throw new Error("確認結果が入力と一致しません。処方を送信していません。");
      }
      return data;
    }).finally(() => {
      request?.finish();
      if (checking?.result === result) checking = null;
    });
    checking = {key, result, scope: rxWriteScope(form, patientId)};
    return result;
  };
  const comparisonPosition = ({row, edition, sameEdition}) => {
    const valid = sameEdition() && comparisonList.edition === edition;
    const link = valid && comparisonList.links?.get(row);
    return {field: link, heading: outlook.querySelector("h3") || outlook,
      reason: !valid ? "比較する処方か資料の版が変わりました。最新の内容を確認してください。" :
        !form.contains(row) ? "修正した薬は今回の処方から外れています。" :
        link ? "この薬の差は解消し、現在の絞り込みには表示されません。" : "最新の比較結果を確認してください。"};
  };
  const comparisonParts = (data, {rows, matches}, reviewing = false) => {
    const source = grid.viewSource();
    const copy = !current && copiedFrom && source ? {...source, issued_on: copiedFrom.issued_on,
      label: selectedSource ? "前回Doの写し元" : "写し元の処方"} : null;
    const turn = previewTurn, allowed = grid.changeScope(), level = hc.meta?.write_level;
    const edition = JSON.stringify([data.previous?.prescription_id, data.previous?.version,
      data.three_layer?.layers?.paper_origin?.header?.version,
      data.three_layer?.dispensing_sources?.map(item => [item.read_source_id, item.version]),
      data.dispensing_link?.source?.read_source_id, data.dispensing_link?.source?.version]);
    if (!reviewing && comparisonList.edition !== edition) comparisonList = {edition};
    const available = button => {
      if (turn !== previewTurn || !allowed() || !navigation.ready() || level !== hc.meta?.write_level ||
          !outlook.contains(button) || !rxShown(button)) return false;
      if (matches()) return true;
      navigation.explain("処方の版か入力が変わりました。もう一度比較してください。", outlook);
      return false;
    };
    return rxPrescriptionComparison(data, {reviewing, copy, kinds: RX_KINDS, defaults: !current && defaults?.review,
      current, loadedPositions: current && rows.map(row => row.loadedPosition), list: comparisonList, sources: rows,
      available, jump: index => {
        const row = rows[index], stage = form.dataset.stage, view = lines.dataset.rxView;
        if (!row || row.inputs.drug_name.value.trim() !== data.lines[index].drug_name) return false;
        const position = {row, edition, sameEdition: grid.sameEdition()};
        return navigation.move({row}, {label: "前回との差", heading: outlook, restore: same => {
          stages.select(stage);
          if (stage === "lines" && view && view !== "order") views.show(view);
          // The side column disappears at narrow widths. The review tab owns the same list.
          if (outlook.getClientRects && !outlook.getClientRects().length) stages.select("review");
          if (same && !comparisonList.links && (previewTimer || checking)) {
            // Keep focus on the comparison while the normal preview finishes.
            // Do not follow a late result after the operator has moved on.
            comparisonReturn = position;
            outlook.tabIndex = -1;
            return {field: outlook};
          }
          return comparisonPosition(position);
        }});
      }});
  };
  const drawComparison = (data, submission) => {
    comparisonList.links = null;
    comparedBooks = data?.three_layer?.dispensing_sources;
    rxDrawMarks(grid, data);
    grid.renderInstructionComparison?.(data?.instruction_comparison);
    if (data) outlook.replaceChildren(...comparisonParts(data, submission));
    if (comparisonReturn && data && document.activeElement === outlook && navigation.ready()) {
      navigation.land(comparisonPosition(comparisonReturn));
    }
    comparisonReturn = null;
  };
  // A failed check invalidates dispensing for the entire prescription. Simply
  // opening a legacy record or waiting for the next check does not.
  const comparisonFailed = () => {
    grid.clearDispensingDays();
    drawComparison(null);
  };
  const readError = error => {
    if (error.fields?.includes("dispensing_link.dispensed_on")) return RX_EARLY_DISPENSING;
    if (!read) return "";
    const retry = "入力は残っています。「やめる」で閉じ、最初から撮り直してください。";
    const reasons = {
      version_conflict: "撮影後に患者情報か設定が変わりました。" + retry,
      scan_expired: "読み取りの期限が切れました。" + retry,
      scan_unavailable: "読み取りを利用できません。事業所の設定を確認するか、手入力してください。",
      read_registered: "このコードの処方は登録済みです。「やめる」で閉じ、処方履歴を確認してください。",
      read_rows: "読み取った薬と入力行が一致しません。外した行を確認し、必要なら撮り直してください。",
    };
    if (error.fields?.some(key => key.endsWith(".selection_digest"))) return "薬を検索し、候補から選び直してください。";
    if (Object.hasOwn(reasons, error.code) && error.code !== "read_rows") {
      blocked = true;
      showMatches(null);
      options.onReadState?.(error.code);
    }
    return Object.hasOwn(reasons, error.code) ? reasons[error.code] : "";
  };
  const preview = async () => {
    const turn = ++previewTurn, scope = rxWriteScope(form, patientId);
    previewPaused = !canUseRead();
    if (busy || blocked || form.rxComposing || previewPaused || !scope.writable() || !current && linkage?.problem()) return;
    if (rxProblems(form).length) {
      comparisonFailed();
      outlook.replaceChildren(el("h3", "前回との違い"), el("p", "処方日と必要な欄がそろうと、前回との違いを表示します。", "hc-quiet"));
      return;
    }
    const submission = captureSubmission(values());
    try {
      const data = await inspect(submission);
      if (turn !== previewTurn || !scope.current() || !scope.writable() || retireComparison(data.three_layer?.dispensing_sources)) return;
      receiveIssues();
      read?.duplicate(data.duplicate);
      showMatches(data);
      drawComparison(data, submission);
    } catch (error) {
      if (turn !== previewTurn || !scope.current() || !scope.writable()) return;
      comparisonFailed();
      const reason = readError(error);
      if (!blocked && error.fields?.length) receiveIssues(error.positions, error.fields);
      if (reason) {
        outlook.replaceChildren(el("p", reason, "hc-caution", {role: "alert"}));
        if (blocked) {
          message.textContent = reason;
          const onSave = document.activeElement === save;
          lock(false);
          if (onSave && scope.visible()) focusReadingStart(next);
        }
      }
      else outlookFailed();
    }
  };
  const outlookFailed = (reason = "前回との違いを計算できませんでした。入力を続けると計算し直します。") =>
    outlook.replaceChildren(el("h3", "前回との違い"), el("p", reason, "state-note", {role: "status"}),
    el("button", "もう一度計算する", "button", {type: "button", onclick: () => {
      outlook.replaceChildren(el("p", "前回との違いを計算しています…", "hc-quiet", {role: "status"}));
      return preview();
    }}));
  function changed(checked = false, initial = false) {
    if (!ready) return;
    // The displayed table follows the refreshed values. A trailing blur
    // change after input must not retire the buttons just drawn for them.
    grid.invalidateDisplay();
    if (entryPhase === "invalid" || entryPhase === "conflict" || entryPhase === "saved_history_failed") {
      entryPhase = "";
      showState();
    }
    previewPaused = false;
    if (!initial) read?.duplicate(null);
    // Before a new comparison, only the original scan can still be quoted.
    if (matched && matched !== options.read) {
      showMatches(read && !blocked ? options.read : null);
    }
    if (!checked) {rowDraft?.sync(); reset.compare(); markUnsaved();}
    if (issued.value && message.textContent === "処方日を入力してください。") message.textContent = "";
    defaults?.refresh();
    if (message.textContent === RX_EARLY_DISPENSING) message.textContent = "";
    batchStarts.refresh();
    refreshNext();
    if (!form.rxComposing) refreshProblems();
    drawComparison(null);
    views.refresh();
    // An answer for the input before never stands for this one: the older comparison waits for the new answer.
    previewTurn++;
    if (previewTimer) clearTimeout(previewTimer);
    const issue = !current && linkage?.problem();
    outlook.replaceChildren(el("h3", "前回との違い"),
      el("p", issue?.text || "入力に合わせて計算し直しています…", "hc-quiet", {role: "status"}));
    previewTimer = issue ? null : setTimeout(() => {previewTimer = null; if (form.isConnected) preview();}, 600);
  }
  // Every edit by the staff counts (typed, chosen from a list, or a row operation), so an answer read for an older state
  // of the form is not laid over a newer one.
  const startNext = target => {
    if (!target?.closest?.(".rx-new-rp") || !(target.value?.trim() || target.validity?.badInput)) return;
    const promoted = grid.promote();
    if (promoted) batchStarts.apply(promoted);
  };
  // Every submitted header field participates in the comparison, across all three stages.
  const headerInputs = new Set(RX_FORM.map(([key]) => rxInput(form, key)));
  const entryInput = event => {
    const target = event?.target;
    if (!event.isComposing && !form.rxComposing) startNext(target);
    if (target === startAll) checkDate(event);
    else if (headerInputs.has(target) || target?.closest?.(".rx-grid-scroll")) changed(true);
  };
  // A long conversion can outlast the preview timer. Some IMEs send no input after commit.
  form.addEventListener("compositionstart", event => {form.rxComposing = event.target;});
  form.addEventListener("compositionend", event => {
    form.rxComposing = null;
    entryInput(event);
  });
  form.addEventListener("input", entryInput);

  // ---- 前回Do: every rp, group, mix and comment of the previous prescription from one source (design 3.6).
  let sources = [], selectedSource = null, retrySources = false, sourceOmitted = false;
  const availableSources = () => sources.filter(source => source !== selectedSource &&
    !usedSources.has(source.prescription_id) && !usedSources.has(rxDoSourceKey(source)));
  const onlyAvailable = open => open.length === 1 && !sourceOmitted && !open[0].fill_basis?.review;
  const rememberSource = source => {
    usedSources.add(source.prescription_id);
    usedSources.add(rxDoSourceKey(source));
  };
  const records = new Map();
  const sourceAdvice = () => retrySources ? "前回Do でもう一度読み込んでください。" :
    availableSources().length ? "前回Do の処方元を選び直してください。" : "写せる処方がありません。処方の記録を確認してください。";
  const doSourceTitle = source => {
    const merged = [source.merged_institution, source.merged_department].filter(Boolean).join(" ");
    const recorded = rxSourceName(source);
    return merged && merged !== recorded ? `${merged}（旧: ${recorded}）` : recorded;
  };
  const doLabel = source => {
    const found = records.get(source.prescription_id);
    const rpCount = source.rp_count ?? (found && found.version === source.version ? rxRpCount(found) : null);
    const drugCount = source.drug_count ?? (found && found.version === source.version ? found.lines.length : null);
    const count = rpCount != null && drugCount != null ? `${rpCount}剤・${drugCount}薬` :
      rpCount != null ? `${rpCount}剤` : "";
    return [
      source.issued_on && `交付日 ${dayLabel(source.issued_on)}`,
      source.dispensed_on && `手帳の調剤日 ${dayLabel(source.dispensed_on)}`,
      doSourceTitle(source),
      source.prescription_kind && RX_KINDS[source.prescription_kind],
      count,
    ].filter(Boolean).join(" ");
  };
  const readSources = (id = null) => {
    const used = [...usedSources].filter(Number.isSafeInteger);
    return api("hc/pharmacy/prescriptions", {patient: patientId, previous: "1",
      ...(id == null ? {} : {id}), ...(used.length ? {used: used.join(",")} : {})});
  };
  const setSources = data => {
    if (!Array.isArray(data.previous)) throw new Error();
    for (const item of data.items || []) if (item.patient_id === patientId) records.set(item.prescription_id, item);
    sources = data.previous.filter(source => source.patient_id === patientId);
    sourceOmitted = Boolean(data.previous_omitted);
    for (const source of sources) if (usedSources.has(source.prescription_id)) rememberSource(source);
  };
  const loadSources = async startFrom => {
    const scope = rxWriteScope(form, patientId), generation = edits;
    const list = startFrom && options.listSelection;
    doButton.disabled = true;
    try {
      const data = await readSources();
      if (!scope.current() || current || (list && !list.current())) return;
      setSources(data);
      const retried = retrySources;
      retrySources = false;
      showSources();
      if (blocked) return;
      if (retried) message.textContent = "前回の処方の表示を更新しました。" + sourceAdvice();
      if (startFrom && generation !== edits && !busy) {
        message.textContent = "読み込むあいだに入力が変わったので、前回の処方を写していません。";
      } else if (startFrom && !busy) {
        const start = availableSources().find(source => sameDoSource(source, startFrom));
        if (!start || (options.onlyPrevious && !onlyAvailable(availableSources())) ||
            (list && rxDoSourceKey(list.forecast) !== rxDoSourceKey(start))) {
          message.textContent = "前回の処方が変わりました。" + sourceAdvice();
        } else if (list?.choose) {
          message.textContent = [list.calculation, "前回Doの写し元を選んでください。"].filter(Boolean).join("。");
          if (scope.visible() && !document.hidden && form.dataset.stage === "reception" && !menu.isOpen() &&
              (form.contains(document.activeElement) || canFocusCareTarget())) {
            const doses = start.fill_basis?.doses;
            const days = list.calculation && doses?.length === 1 && doses[0].days;
            rxPreviousMenu(menu, band, doButton, [start], source => doLabel(source) + (days ? ` ${days}日分` : ""), source => {
              if (scope.current() && list.current() && sources.includes(source)) return doFrom(source, false, list.current);
            });
          }
        } else await doFrom(start, options.onlyPrevious, list?.current);
      }
    } catch {
      if (!scope.current() || current) return;
      retrySources = true;
      doButton.disabled = false;
      doButton.lastChild.textContent = "読み込めませんでした。もう一度読み込む";
      doButton.removeAttribute("aria-label");
    }
  };
  // The sources not yet used in this sitting; once all are used, none is offered again.
  const showSources = () => {
    const open = availableSources();
    const none = !sources.length && !usedSources.size ? "前回の処方はありません" : "前回の処方はすべて写しました";
    doButton.disabled = !open.length;
    doButton.hidden = !open.length;
    doButton.lastChild.textContent = !open.length ? none : onlyAvailable(open) ? doLabel(open[0]) :
      open.length === 1 ? "写せる処方元を選ぶ" : `処方元 ${open.length}か所から選ぶ`;
    doButton.setAttribute("aria-label", open.length ? `前回Do　${doButton.lastChild.textContent}` : `前回Do（${none}）`);
  };
  // A continuation can still be loading its source list when a manual registration finishes.
  // The same form is now an editor. Never start a copy into a saved or saving record.
  let doReading = false;
  const canCopy = () => !read && !doReading && !busy && !blocked && !current && form.isConnected;
  const receipt = !record && options.receipt?.patient_id === patientId && !options.doFrom && !options.origin ?
    rxReceiptReference(options.receipt, {institution, department, prescriber, issued}, () => canCopy() && !copiedFrom, () => edits) : null;
  if (receipt) reception.insertBefore(receipt, sheet);
  const defaults = current || read ? null : rxDefaultBar(grid, patientId, issued, {
    active: canCopy, edits: () => edits, scope: () => rxWriteScope(form, patientId), identity,
  });
  const priorNotes = el("details", null, "rx-keys", {hidden: true});
  if (defaults) shortcuts.append(defaults, priorNotes);
  const showStarts = (suggestedStart = "", lastEnd = "") => {
    const action = (label, onclick) => el("button", label, "button", {type: "button", onclick});
    batchDays.close();
    const daysOnly = action("日数だけ違う", () => batchDays.begin(daysOnly));
    const editChanged = action("変わった所を直す", () => {
      counter?.choose("edit");
      if (typeof el("dialog").showModal === "function" && form.isConnected) openFinder(editChanged);
      else grid.rows()[0]?.inputs.drug_name.focus();
    });
    editChanged.setAttribute("aria-haspopup", "dialog");
    const items = [
      action("同じ内容", () => {
        counter?.choose("same");
        if (!issued.value) {message.textContent = "処方日を入力してください。"; issued.focus(); return;}
        return submit();
      }),
      daysOnly,
      editChanged,
    ];
    if (suggestedStart) {
      items.push(el("button", `開始日候補 ${dayLabel(suggestedStart)}（前回内服 ${dayLabel(lastEnd)} の翌日）`,
        "text-button rx-start-suggestion", {type: "button", onclick: () => {
          startAll.value = suggestedStart;
          rxNotify(startAll, {byStaff: true});
        }}));
    }
    starts.replaceChildren(...items);
  };
  const doFrom = async (source, requireOnly = false, listCurrent = null) => {
    if (!canCopy()) return;
    const scope = rxWriteScope(form, patientId);
    // Anything typed by hand is asked about first: the drugs, and the heading 前回Do writes over (the received time
    // the screen filled is not the staff's own).
    const entered = grid.rows().filter(row => row.inputs.drug_name.value.trim()).length;
    const fields = [issued, institution, department, prescriber, kind, note, startAll];
    const heading = fields.some(input => String(input.value ?? "").trim() || input.validity?.badInput);
    if ((entered || heading || hasEditors(form)) && !await reviewAction({title: entered ? `入力中の${entered}行を置き換えますか？` : "入力中の内容を置き換えますか？",
      fields: [identity(), ["前回Do", doLabel(source)]],
      description: "入力中の剤と薬剤、医療機関・診療科・処方医・定期/臨時を前回の内容に置き換えます。処方日とメモは空欄になり、前回のメモは参考として表示します。",
      accept: "置き換える"})) return;
    if (!canCopy() || !scope.current() || (listCurrent && !listCurrent())) return;
    // What the read is laid over: the rows as typed (every edit counts) and the record as saved (a save while it reads
    // makes the rows a saved prescription, which 前回Do never replaces).
    const generation = edits, selected = ledgerPatient(patientId);
    // Some date controls show partial input before committing a value or emitting an event.
    const before = fields.map(input => [input, input.value, Boolean(input.validity?.badInput)]);
    message.textContent = "前回の処方を読み込んでいます…";
    doReading = true;
    doButton.disabled = true;
    try {
      const [found, {patient}] = await Promise.all([
        readSources(source.prescription_id),
        api("hc/patient", {patient: patientId})]);
      const previous = found?.items?.[0];
      // The saved state may still be unknown. Keep the exact inputs and the retry notice together.
      if (!form.isConnected || blocked) return;
      if (current) {
        message.textContent = "読み込むあいだに処方を保存したので、前回Do を写していません。";
        return;
      }
      if (!rxPatientMatches(selected, patient) || !rxPatientMatches(opened, patient)) {
        message.textContent = "患者の情報が変わったため写していません。台帳の表示を更新してください。";
        return;
      }
      if (edits !== generation || !scope.current() || (listCurrent && !listCurrent()) || busy ||
          before.some(([input, value, partial]) => input.value !== value || Boolean(input.validity?.badInput) !== partial)) {
        message.textContent = "読み込むあいだに入力が変わったので、前回Do を写していません。入力を確かめて、もう一度前回Do を押してください。";
        return;
      }
      // The patient snapshot used for this copy supersedes even a pending initial safety read.
      allergies.updatePatient(patient);
      setSources(found);
      if (selectedSource) selectedSource = sources.find(item => sameDoSource(item, selectedSource)) || selectedSource;
      // Even a named source must not be copied implicitly if a second institution appeared while loading.
      const open = availableSources();
      const latest = (!requireOnly || onlyAvailable(open)) && open.find(item => sameDoSource(item, source));
      if (!latest || !previous || previous.prescription_id !== source.prescription_id || previous.patient_id !== patientId ||
          previous.version !== source.version || previous.voided_at) {
        message.textContent = "前回の処方が変わったため写していません。" + sourceAdvice(); return;
      }
      if (rxCheckedTargets(previous).unreadable_targets) {
        message.textContent = "指示の対象の薬を特定できないため写していません。原本を確認してください。";
        if (document.activeElement === doButton) message.scrollIntoView?.({block: "nearest"});
        return;
      }
      if (previous.lines.some(line => line.unreadable_direction)) {
        message.textContent = "用法を読み取れないため写していません。処方の履歴で用法を直してください。";
        return;
      }
      for (const [input, key] of [[institution, "institution"], [department, "department"], [prescriber, "prescriber"], [kind, "prescription_kind"]]) {
        input.value = previous[key] || "";
      }
      // A value written here fires no input event: the note on an unset kind follows it the same way.
      syncKindNote();
      note.value = "";
      memo.open = false;
      defaults.invalidate();
      issued.value = "";
      clearResume();
      // The grid reads the source while restoring dated instructions. Bind the whole edition first.
      copySource = previous;
      copiedFrom = {id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on, patient};
      selectedSource = latest;
      grid.load(rxStoredLines(previous).map(line => ({...line, started_on: null, ended_on: null})), previous.prep_groups, previous.mixes, previous.rp_numbers);
      const references = previous.note ? ["前回のメモ　" + previous.note] : [];
      grid.loadInstructions?.(previous.instructions, {mode: "copy", previous: references,
        source: {id: copiedFrom.id, version: copiedFrom.version}});
      priorNotes.hidden = !references.length;
      priorNotes.open = false;
      priorNotes.replaceChildren(el("summary", "前回のメモ・期間指定（参考）"),
        ...references.map(text => el("p", text, "hc-note")));
      for (const row of grid.rows()) if (row.more.comment.value.trim()) {row.copiedComment = true; row.refreshMarks();}
      receipt?.remove();
      counter?.previous(options.fromList && sameDoSource(source, options.doFrom));
      // Offer the day after the previous regular course ends as an explicit suggestion (design 3.6, #1655).
      const ends = previous.lines.filter(line => line.line_kind === "regular" && line.ended_on).map(line => line.ended_on).sort();
      const lastEnd = ends.at(-1) || "";
      const suggestedStart = lastEnd ? shiftDay(lastEnd, 1) : "";
      startAll.value = "";
      showStarts(suggestedStart, lastEnd);
      showSources();
      origin.textContent = `前回 ${dayLabel(previous.issued_on)} から作成`;
      stages.select("lines");
      message.textContent = "処方日を入力してください。";
      draft = true;
      changed();
      defaults.previous();
      rowDraft?.reset();
      bindPrescription();
      if (!document.hidden && !document.documentElement?.hidden) focusReadingStart(issued, form);
    } catch {
      if (scope.current() && !blocked) message.textContent = "前回の処方を読み込めませんでした。もう一度お試しください。";
    } finally {
      doReading = false;
      showSources();
    }
  };
  doButton.onclick = async () => {
    if (doButton.disabled) return;
    if (retrySources) return loadSources();
    const open = availableSources();
    if (onlyAvailable(open)) return doFrom(open[0], true);
    rxPreviousMenu(menu, band, doButton, open, doLabel, doFrom);
  };
  if (!doButton.hidden) loadSources(options.doFrom);

  // ---- The original document, shown only when asked for (design 3.16).
  let originalTurn = 0;
  originalButton.setAttribute("aria-expanded", "false");
  const loadOriginal = async () => {
    const turn = ++originalTurn, scope = rxWriteScope(form, patientId);
    const currentPanel = () => form.isConnected && turn === originalTurn && !original.hidden;
    const samePatient = () => {
      if (!currentPanel()) return false;
      const person = ledgerPatient(patientId);
      if (scope.current() && hc.patient === patientId && person && opened?.patient_id === patientId && person.name === opened.name) return true;
      original.replaceChildren(el("p", RX_PATIENT_CHANGED, "state-note", {role: "alert"}));
      return false;
    };
    if (!samePatient()) return;
    original.replaceChildren(el("p", "原本を探しています…", "hc-quiet", {role: "status"}));
    try {
      const {items} = await api("hc/files", {patient: patientId});
      if (!samePatient()) return;
      if (!Array.isArray(items) || items.some(row => row.patient_id !== patientId)) throw new Error();
      const documents = items.filter(row => row.kind === "document" && row.withdrawn_at == null);
      if (!documents.length) {
        original.replaceChildren(el("p", "書類はありません。患者のファイルから登録できます。", "hc-quiet"));
        return;
      }
      // Keep at most one page above the prescription. The list is metadata only; fileViewer opens the chosen file.
      if (!canOpenPatientFiles()) {
        original.replaceChildren(el("p", "原本を開くには職員としてログインしてください。", "hc-quiet"));
        return;
      }
      const size = 5;
      const registered = {year: "numeric", month: "numeric", day: "numeric"};
      const show = offset => {
        if (!samePatient()) return;
        const files = documents.slice(offset, offset + size);
        const rows = files.map(row => {
          const name = row.taken_on ? `${row.title}　作成・撮影 ${row.taken_on}` : row.title;
          const meta = `登録 ${fmt(row.added_at, registered)}　番号 ${row.file_id}`;
          const view = fileViewer(opened, row);
          view.setAttribute("aria-label", `${name}　${meta}　${view.textContent}`);
          const open = view.onclick;
          view.onclick = event => {
            if (!samePatient() || !canOpenPatientFiles()) {event.preventDefault(); return;}
            open?.(event);
          };
          return el("p", null, "rx-original-file", el("span", name), el("span", meta, "hc-quiet"), view);
        });
        original.replaceChildren(...rows);
        const notice = sharedPdfNotice(files);
        if (notice) original.append(el("p", notice, "hc-caution"));
        if (documents.length <= size) return;
        const end = offset + rows.length;
        const range = rows.length === 1 ? String(end) : `${offset + 1}〜${end}`;
        const page = (text, next, disabled) => el("button", text, "text-button", {type: "button", disabled, onclick: () => {
          if (disabled || !currentPanel()) return;
          show(next);
          original.querySelector(".rx-original-file")?.querySelector("a, button")?.focus();
        }});
        original.append(el("div", null, "hc-inline",
          page("新しい書類", offset - size, offset === 0),
          el("span", `${range} / ${documents.length}件`, "hc-quiet", {role: "status"}),
          page("古い書類", end, end === documents.length)));
      };
      show(0);
    } catch {
      if (samePatient()) original.replaceChildren(readProblem("原本を読み込めませんでした。", null, () => {
        if (samePatient()) return loadOriginal();
      }));
    }
  };
  // Keep a visible dose and its unit in view as the file list grows. Do not scroll
  // on a late answer after a different field, panel or operator has taken over.
  const closeOriginal = () => {
    originalTurn++;
    original.hidden = true;
    original.replaceChildren();
    originalButton.setAttribute("aria-expanded", "false");
    originalButton.textContent = "原本を開く";
  };
  originalButton.onclick = async () => {
    if (!original.hidden) {
      closeOriginal();
      restorePlace?.();
      if (lastField) form.focusEntry();
      return;
    }
    const field = lastField, page = scroller(), top = postStart(page, field);
    restorePlace = null;
    original.hidden = false;
    originalButton.setAttribute("aria-expanded", "true");
    originalButton.textContent = "原本を閉じる";
    const request = loadOriginal(), turn = originalTurn;
    await request;
    if (turn !== originalTurn || document.activeElement !== originalButton || field !== lastField ||
        top === null || top < 0 || top >= page.clientHeight || !field.isConnected) return;
    restorePlace = () => {if (field === lastField && field.isConnected) page.scrollTop += postStart(page, field) - top;};
    restorePlace();
    field.scrollIntoView({block: "nearest"});
    page.scrollTop += Math.min(0, postStart(page, originalButton));
  };

  // A patient tab can survive selection of an operator. Retire the previous operator's reads
  // even when the same person is chosen again before their request completes.
  let operator = hc.actor;
  form.refreshActorRead = () => {
    if (operator === hc.actor) return false;
    operator = hc.actor;
    form.actorTurn++;
    views.reset();
    comparisonList = {};
    menu.close(false);
    defaults?.invalidate();
    clearResume();
    previewTurn++;
    grid.clearDispensingDays();
    refreshProblems();
    closeOriginal();
    sourcePicker.hidden = true;
    sourcePicker.replaceChildren();
    institution.removeAttribute("list");
    return true;
  };
  form.refreshActor = () => {
    if (!form.refreshActorRead() || !form.isConnected || hc.patient !== patientId || busy || blocked) return;
    sourcePicker.reload();
    allergies.reload();
    if (!current && !copiedFrom && !options.origin) loadSources();
  };

  // ---- The screen's menu on the band and the heading.
  const openScreenMenu = back => menu.show(band, "rx-screen-menu", "処方の操作", [
    {label: "前回Do", hint: "P", keys: ["p", "P"], disabled: doButton.hidden || doButton.disabled, run: () => doButton.onclick()},
    {label: originalButton.textContent, hint: "G", keys: ["g", "G"], run: () => {stages.select("lines"); originalButton.focus(); originalButton.click();}},
    {label: "服用開始日をまとめて入れる", hint: "S", keys: ["s", "S"], run: () => focusField(startAll)},
    {label: save.textContent, hint: "Ctrl+Enter", keys: [], run: () => submit()},
  ], back);

  // ---- Keys: one listener for the whole workspace (design 3.4).
  form.addEventListener("keydown", event => {
    if (rxEditingKey(event) || menu.key(event)) return;
    const target = event.target || document.activeElement;
    const tag = rxTag(target);
    const text = tag === "textarea", date = ["date", "datetime-local"].includes(target.type);
    if (event.key === "Enter" && event.repeat && (!text || event.ctrlKey || event.metaKey)) {
      event.preventDefault(); return;
    }
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault(); menu.close(false); submit(); return;
    }
    if (text && event.key === "Enter" || date && event.key === "Enter" && event.shiftKey) return;
    if (event.key === "Enter" && event.shiftKey && !event.altKey) {
      const rp = target?.closest?.(".rx-rp");
      if (rp) {
        event.preventDefault();
        menu.close(false);
        if (!busy && !blocked && !grid.pendingChoice()) grid.appendDrug(rp);
      }
      return;
    }
    if (event.key === "Escape") {
      const editor = target?.closest?.(".rx-prep-editor, .rx-instruction-editor");
      const details = target?.closest?.("details");
      if (details?.open && (!editor || editor.contains(details))) {
        event.preventDefault();
        details.open = false;
        details.querySelector("summary")?.focus();
        return;
      }
      // Leave any unsaved instruction and the form containing it open.
      if (editor && (grid.prepInput || grid.instructionInput)) {
        event.preventDefault();
        return;
      }
    }
    if (readFocus.key(event)) return;
    if ((event.key === "Enter" && event.altKey) || event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
      const row = grid.drugOf(target);
      if (row && grid.rpOf(row)) {event.preventDefault(); grid.openRowMenu(row, target); return;}
      const rp = target?.closest?.(".rx-rp");
      if (rp) {event.preventDefault(); grid.openRpMenu(rp, target); return;}
      if (target?.closest?.(".rx-recv, .rx-sheet, .rx-date")) {event.preventDefault(); stages.select("reception"); openScreenMenu(target);}
      return;
    }
    if (event.key !== "Enter" || event.shiftKey || event.altKey) return;
    if (!["input", "select"].includes(tag) || ["checkbox", "radio", "file", "button", "submit"].includes(target.type)) return;
    // Enter in a field never sends the form by itself; it goes on to the next field.
    event.preventDefault();
    if (target.dataset?.enter !== "1") return;
    advance(target);
  });
  // The move Enter makes from a field; the usage field also calls it once the candidates it waited for came.
  function advance(target) {
    if (grid.enter(target)) return;
    const order = [...form.querySelectorAll('[data-enter="1"]')].filter(reachable);
    const following = order[order.indexOf(target) + 1];
    focusField(following || save);
  }

  // A row starts from the last approved identity even when groups change position.
  function drugChanges(rows, input) {
    const fields = [];
    let needsCarry = false;
    rows.forEach((row, index) => {
      const was = row.line, line = input.lines[index];
      if (was.drug_name === line.drug_name && (was.drug_code || null) === line.drug_code &&
          (was.code_system || null) === line.code_system) return;
      const carried = was.drug_name ? rxPrepDetails({...line, drug_code: null, comment: line.comment === was.comment ? line.comment : ""}, index + 1, input) : [];
      const original = grid.rpOf(row).originalSupplements;
      for (const item of line.direction.supplements) {
        if (["2", "4"].includes(item.kind) && original.some(old => old.kind === item.kind && old.text === item.text)) {
          carried.push(rxSupplementText(item));
        }
      }
      const label = drug => [drug.drug_name, rxPublicDrugCode(drug)].filter(Boolean).join("　");
      const sameName = was.drug_name && was.drug_code && line.drug_code &&
        was.drug_code !== line.drug_code && label(was) === label(line);
      if (!sameName && !carried.length) return;
      const change = !was.drug_name ? label(line) : label(was) !== label(line) ? label(was) + " → " + label(line) :
        label(line) + (sameName ? "（同名の別製品に変更）" : "（同名の別製品）");
      const title = "剤" + line.rp_no + (sameName ? "　" + (index + 1) + "行目" : "");
      if (carried.length) {
        needsCarry = true;
        fields.push([title + "　引継ぎ", change + "　" + carried.join("／")]);
      } else fields.push([title, change]);
    });
    return {fields, needsCarry};
  }

  // The new form never drops incompatible draft values. A deliberate removal
  // from a saved prescription is still named in the final review.
  function removedInstructions(rows, input) {
    const fields = [];
    const removedSupplements = new Set();
    rows.forEach((row, index) => {
      const was = row.line, line = input.lines[index];
      if (!was.drug_name) return;
      const lost = [];
      if (was.route && !line.route || was.administration && !line.administration) lost.push(...rxAdministration(was));
      if (was.direction?.form && was.direction.form !== line.direction.form) {
        lost.push(rxShownForm(was) + " → " + rxShownForm(line));
        if (rxAsNeeded(was) !== rxAsNeeded(line) && rxLineCount(was)) lost.push(rxLineCount(was));
      }
      if (was.dosage?.single && !line.dosage.single || was.dosage?.portions?.length && !line.dosage.portions.length ||
          was.dosage?.conversion && !line.dosage.conversion) lost.push(rxDose(was));
      for (const item of was.direction?.supplements || []) {
        const key = JSON.stringify([line.rp_no, item.kind, item.text]);
        if (removedSupplements.has(key) || line.direction.supplements.some(now => item.kind === now.kind && item.text === now.text)) continue;
        removedSupplements.add(key);
        lost.push(rxSupplementText(item));
      }
      if (lost.length) fields.push(["剤" + line.rp_no + "で外す項目", was.drug_name + "　" + lost.join(" ／ ")]);
    });
    return fields;
  }

  // ---- Saving.
  const lock = state => {
    busy = state;
    main.inert = state || blocked;
    if (linkage) linkage.container.inert = main.inert;
    date.inert = main.inert;
    form.setAttribute("aria-busy", String(state));
    refreshNext();
  };
  const openLatest = latest => {
    trackEditor(form, false);
    if (options.openLatest) return options.openLatest(latest);
    const next = latest.voided_at ? rxReadView(latest) : rxForm(patientId, latest, onSaved, {used: [...usedSources], dispensingReads});
    if (latest.voided_at) next.prepend(el("p", "取消済みの処方", "hc-caution"));
    form.parentNode.insertBefore(next, form);
    form.remove();
    next.querySelector("input:not([disabled])")?.focus();
  };
  // Confirmation is another write of this prescription. A continuation stays open and must
  // edit the confirmed version even when refreshing the history fails.
  const confirmation = remaining => rxConfirmation(patientId, current, confirmed => {
    current = confirmed;
    showState();
    bindPrescription();
    views.refresh();
    return onSaved(current, {remaining});
  }, form, lock, openLatest);
  if (current) {
    const status = confirmation([]);
    if (status.querySelector("button")) context.insertBefore(after, next);
    after.append(status);
  }
  function recheckPatient() {
    const retry = el("button", "患者情報の表示を更新する", "text-button rx-reload-person", {type: "button"});
    retry.onclick = async () => {
      if (busy || retry.disabled) return;
      retry.disabled = true;
      await allergies.reload();
      if (!retry.isConnected) return;
      retry.disabled = false;
      if (form.reviewPatient()) {
        message.dataset.tone = "";
        message.textContent = "患者情報の表示を更新しました。入力内容を確認してください。";
      }
      allergies.scrollIntoView?.({block: "center"});
    };
    message.append(retry);
  }
  const missing = () => {
    const checked = validate();
    if (!checked.issues.length) return false;
    comparisonFailed();
    // The workspace must be interactive before jumping to a field.
    if (busy) lock(false);
    return refreshProblems(true, checked);
  };
  const submit = async () => {
    const returnTo = document.activeElement;
    if (busy || save.disabled) {if (held()) message.textContent = nextText.textContent; return;}
    if (form.rxComposing) return;
    const choiceField = grid.pendingChoice();
    if (choiceField) {
      // Keep all missing-field links, even when submission interrupts a lookup.
      problems.clear();
      if (missing()) return;
      message.textContent = "候補を選ぶか、Esc で閉じてください。";
      focusField(choiceField);
      return;
    }
    if (!canUseRead()) {
      message.textContent = "読み取り時の患者と職員を確認できません。登録せず、入力を残しています。";
      return;
    }
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const actor = hc.actor;
    const scope = rxWriteScope(form, patientId);
    const reportPermission = () => {
      message.textContent = "処方を保存していません。入力は残っています。編集権限を確認してください。";
      if (scope.visible() && navigation.canFocus()) focusReadingStart(next);
    };
    if (!scope.writable()) return reportPermission();
    menu.close(false);
    problems.clear(); message.textContent = ""; message.dataset.tone = "";
    const review = form.reviewPatient();
    if (!review) {
      message.textContent = "患者情報を確認できません。";
      recheckPatient();
      return;
    }
    const issue = !current && linkage?.problem();
    if (issue) {
      problems.show([issue]);
      revealEditorField(issue.input);
      focusField(issue.input);
      return;
    }
    const samePatient = () => JSON.stringify(review) === JSON.stringify(form.reviewPatient());
    const stillReviewing = () => scope.visible() && scope.writable() && samePatient() && canUseRead() && (current || !linkage?.expired());
    const stopReview = reason => {
      entryPhase = "";
      showState();
      lock(false);
      if (!scope.writable()) return reportPermission();
      if (reason) message.textContent = reason;
    };
    lock(true);
    entryPhase = "reviewing";
    showState();
    let choice;
    try {
      // Committing from a field can start its blur read. Review the settled values, never a second live read.
      await Promise.all(grid.rps().map(rp => rp.settleReads()));
      if (!stillReviewing()) return stopReview("患者情報か操作者が変わりました。もう一度、入力内容を確認してください。");
      if (missing()) {entryPhase = "invalid"; showState(); if (busy) lock(false); return;}
      if (previewTimer) clearTimeout(previewTimer);
      previewTimer = null;
      previewTurn++;
      const plan = grid.mixPlan();
      const submission = captureSubmission(values(plan)), revision = grid.displayRevision();
      const {input, before, submitted, positions, rows} = submission;
      const reviewCurrent = () => stillReviewing() && revision() && submission.matches();
      const checked = await inspect(submission);
      const books = checked.three_layer?.dispensing_sources;
      const sameInput = reviewCurrent();
      const retired = sameInput && retireComparison(books);
      if (!sameInput || retired) {
        return stopReview(retired ? "調剤資料が更新されました。もう一度確認してください。" :
          "確認中に入力か患者情報が変わりました。もう一度確認してください。");
      }
      receiveIssues();
      read?.duplicate(checked.duplicate);
      showMatches(checked);
      drawComparison(checked, submission);
      const method = current ? current.entry_method : copiedFrom ? "copy" : options.origin?.kind || "manual";
      const rpTotal = new Set(input.lines.map(line => line.rp_no)).size;
      const dated = read ? options.read : current?.entry_method === "read" || current?.dispensed_on ? current : null;
      const dates = dated ? rxReadDates(checked.header, dated) : [["処方日", input.issued_on]];
      const previous = reviewReturn?.sameEdition() && rxInputTarget(grid, reviewReturn.target) && reviewReturn.target;
      const corrections = rxReviewCorrections(grid, submitted, previous);
      dates[0] = corrections.field(dates[0], {input: issued});
      const institutionField = input.institution ? ["医療機関", input.institution] :
        corrections.field(["医療機関", "未入力"], {input: institution});
      const details = [identity(), ...form.allergyFields(), ...dates, ["受付日時（日本時間）", input.received_at.replace("T", " ")],
        ["定期・臨時", RX_KINDS[input.prescription_kind]], ["登録方法", RX_METHODS[method || ""]], institutionField,
        ["診療科", input.department], ["処方医", input.prescriber], ["メモ", input.note], ["剤と薬剤", `${rpTotal}剤・${input.lines.length}件`],
        ["作成される記録", current ? "既存の処方を更新（新規受付 +0・調剤作業 +0）" : "処方 +1・調剤作業 +1"]];
      if (reviewReturn && !previous) details.splice(1, 0,
        ["修正した項目", "処方の版か対象が変わりました。今回の内容を確認してください。"]);
      const link = dispensingLink();
      if (link) {
        const {source} = checked.dispensing_link;
        details.push(["調剤資料の関連付け", [`調剤日 ${source.dispensed_on}`, source.source_institution, source.source_department,
          source.read_source_id ? `資料ID ${source.read_source_id}・第${source.version}版` : "撮影した手帳"].filter(Boolean).join("　")]);
      }
      grid.instructionReviewFields().forEach((pair, i) => {
        details.push(corrections.field(pair, {kind: "instructions", item: grid.instructions[i]}));
      });
      if (read) details.push(...read.review(checked));
      if (!current && defaults?.review) details.push(["調剤の初期値", defaults.review]);
      if (!current && !priorNotes.hidden) {
        for (const row of priorNotes.querySelectorAll("p")) details.push(["前回の参考情報", row.textContent]);
      }
      if (copiedFrom && !current) {
        const dispensed = grid.viewSource()?.dispensed_on;
        const sourceInfo = [
          copiedFrom.issued_on && dayLabel(copiedFrom.issued_on),
          dispensed && `手帳の調剤日 ${dayLabel(dispensed)}`,
          `処方ID ${copiedFrom.id}`,
        ].filter(Boolean).join("　");
        details.push([selectedSource ? "前回Doの写し元" : "写し元の処方",
          `${sourceInfo}（加工可否・注射流量・服用期間は今回の処方として確認）`]);
      }
      grid.rps().filter(rp => grid.rowsOf(rp).some(row => row.inputs.drug_name.value.trim())).forEach((rp, index) => {
        if (rp.periodWarning.textContent) details.push([`剤${index + 1}の期間`, rp.periodWarning.textContent]);
      });
      const removed = removedInstructions(rows, input);
      details.push(...removed);
      // A pharmacist registering a new prescription with every start entered confirms it in the same approval.
      // Without a staff sign-in the server refuses the confirmation, and with it the registration (#452).
      const confirmable = !current && hc.resident && canConfirmClinical() && rxProfession() &&
        input.lines.length > 0 && input.lines.every(line => line.started_on);
      const box = confirmable ? el("input", null, "", {type: "checkbox", name: "confirm_periods", checked: true}) : null;
      const decision = current ? null : rxRegistrationReview(patientId, checked, () =>
        reviewCurrent() && (!box?.checked || (hc.resident && canConfirmClinical() && rxProfession())));
      const accept = () => {
        if (decision) return (removed.length ? "項目を外して" : "") + "別処方として登録" + (box?.checked ? "・期間確定" : "");
        if (removed.length) return current ? "項目を外して保存" : box?.checked ? "項目を外して登録・期間確定" : "項目を外して登録";
        if (link) return box?.checked ? "一緒に登録・期間確定" : "一緒に登録";
        return current ? "変更を保存" : box?.checked ? "登録して服用期間を確定" : "処方を登録";
      };
      const displayLines = checked.lines.map((line, index) => ({
        ...line, selectedIngredient: rows[index].selectedIngredient, selectedProduct: rows[index].selectedProduct,
      }));
      const reviewed = {...input, ...checked, lines: displayLines};
      const inspection = rxDoseTable(() => reviewed, corrections.inspect);
      const controls = [rxTable(displayLines, reviewed, "", corrections.edit), inspection, ...comparisonParts(checked, submission, true)];
      details.push(...corrections.overflow);
      if (!link && checked.three_layer) {
        controls.unshift(rxThreeLayerView(checked.three_layer, true, checked));
        if (checked.three_layer.recheck_dispensing) controls.unshift(el("p",
          "手帳の調剤結果は訂正前の処方に対するものです。訂正後は薬の対応を確認し直してください。", "hc-caution"));
      }
      const later = checked.matches?.filter(match => match.reason === "later_dispensed" && match.read_source_kind === "techo");
      const separate = later?.length ? el("input", null, "", {type: "checkbox", name: "separate_prescription", required: true}) : null;
      if (separate) {
        const reminder = el("section", null, "hc-caution",
          el("p", "交付後に手帳から登録した処方があります。同じ処方なら登録を中止し、処方履歴から訂正してください。"),
          ...later.map(match => rxMatchSummary(match, true)),
          el("label", null, "rx-confirm-periods", separate, el("span", "原本で別の処方と確認しました")));
        controls.unshift(reminder);
      }
      if (box) {
        box.onchange = () => {
          const send = box.closest?.("form")?.querySelector(".button-primary");
          if (send) send.textContent = accept();
        };
        controls.unshift(el("label", null, "rx-confirm-periods", box, el("span", "服用期間も確定する（薬剤師）")));
      }
      const changes = drugChanges(rows, input);
      details.push(...changes.fields);
      const carry = changes.needsCarry ? el("input", null, "", {type: "checkbox", name: "carry_prep", required: true}) : null;
      if (carry) {
        controls.unshift(el("label", null, "rx-confirm-periods", carry, el("span", "変更後の薬にも適用する")));
      }
      const release = plan.changes.size ? el("input", null, "", {type: "checkbox", name: "release_mixes", required: true}) : null;
      if (release) {
        for (const {mix, reason} of plan.changes.values()) {
          const instruction = [mix.members.map(member => member.name).join("、"), mix.ratio_text, mix.note].filter(Boolean).join("　");
          details.push([`元の混合${mix.mix_no}`, `${reason}${instruction}`]);
        }
        controls.unshift(el("p", `混合を続けるには「${decision?.cancel || "戻る"}」を押し、元の混合を開いてください。対象の薬・分量・服用時点と比率を原本と照合してください。`),
          el("label", null, "rx-confirm-periods", release, el("span", "上記の混合指示を解除し、対象薬の混合の印も外す")));
      }
      const prepReason = el("input", null, "", {name: "prep_reason", maxLength: 200});
      controls.push(rxLabeled("調剤方法を変えた理由（任意・200字まで）", prepReason));
      if (checked.instruction_comparison?.items?.length) {
        controls.push(el("div", null, "rx-instruction-comparison-review",
          el("h3", "追加指示の比較"), grid.instructionComparisonList(checked.instruction_comparison)));
      }
      const sample = !current && counter?.review();
      const joined = link && rxJoinedDecision(patientId, checked, link, decision, box,
        () => reviewCurrent() && rxCanConfirmDispensing(), selected => inspect(submission, selected), rxEqual);
      activeReview = joined || (current && {invalidate: () => inspection.closest("dialog")?.close()});
      choice = await reviewAction({
        prescriptionPages: true,
        title: current ? "処方の変更を確認" : "処方の登録を確認", fields: details, controls,
        accept: accept(), decision: joined || decision,
        collect: problems => {
          if ((release && !release.checked) || (carry && !carry.checked) || (separate && !separate.checked)) return null;
          const registration = (joined || decision)?.collect(problems);
          if ((joined || decision) && !registration) return null;
          return {confirm: box?.checked, prepReason: prepReason.value.trim(), registration};
        },
      });
      if (joined?.conflict) throw joined.conflict;
      const unchanged = reviewCurrent() && !(current && dispensingReads?.superseded(books));
      const edit = corrections.choice();
      reviewReturn = null;
      const patientUnchanged = samePatient();
      if (!choice || !unchanged || !patientUnchanged) {
        stopReview(choice && (patientUnchanged ? "入力内容か操作者が変わりました。もう一度確かめてください。" :
          "患者情報が変わりました。もう一度確かめてください。"));
        if (scope.visible() && scope.writable() && canUseRead() && navigation.ready()) {
          if (!choice && patientUnchanged && linkage?.expired()) {
            focusField(linkage.problem().input);
          } else if (!choice && unchanged && patientUnchanged && edit) {
            if (navigation.move(edit.target, edit.view && views.origin(edit.view, edit.target))) {
              // Only the original view needs the precise heading, drug and time.
              // A shared instruction has one correction in the next review.
              const {kind, item} = edit.target;
              reviewReturn = {target: item ? {kind, item} : edit.target, sameEdition: grid.sameEdition()};
            }
          } else if (!choice && unchanged && patientUnchanged && form.contains(returnTo) && reachable(returnTo)) {
            focusField(returnTo, {preventScroll: true});
          } else if (edit) {
            navigation.explain("確認後に処方か患者情報が変わりました。最新の入力を確認してください。", heading);
          } else save.focus();
        }
        return;
      }
      const op = current ? "pharmacy/prescription.update" : "pharmacy/prescription.create";
      const body = current ? {...asRequest(input), ...review} : {
        ...asRequest(input), expected_patient_version: review.expected_patient_version,
        ...(review.expected_allergies_digest ? {expected_allergies_digest: review.expected_allergies_digest} : {}),
      };
      if (joined || decision) {
        if (!choice.registration) throw new Error("別処方として登録する理由を確認してください。");
        Object.assign(body, choice.registration);
      } else body.expected_digest = checked.digest;
      if (choice.prepReason) body.prep_reason = choice.prepReason;
      if (sample) body.entry_stats = sample;
      if (!current && choice?.confirm) body.confirm_periods = true;
      const key = !current && newRequestKey();
      const at = Date.now();
      if (key) body.request_key = at + "-" + key;
      return send({op, body, scope, actor, before, review, checked, at, positions});
    } catch (error) {
      return reportFailure(error, scope.visible);
    } finally {activeReview = null;}
  };
  const reportFailure = async (error, active, positions = error.positions) => {
    // A history receipt can retire just this choice while its check is in flight.
    if (error.dispensingChanged && !current && linkage?.expired()) {
      entryPhase = "";
      showState();
      lock(false);
      return;
    }
    const conflict = error.code === "version_conflict" || (current && error.code === "prescription_voided");
    entryPhase = conflict ? "conflict" : error.fields?.length ? "invalid" : "";
    showState();
    if (conflict && !active()) {lock(false); return;}
    comparisonFailed();
    outlook.replaceChildren(el("h3", "前回との違い"), el("p", "もう一度確認すると、比較結果を表示します。", "hc-quiet"));
    saveFailed(error, save, message, !current);
    blocked = save.disabled;
    if (!current && selectedSource && error.code === "version_conflict") {
      await loadSources();
      message.textContent = "患者または前回の処方が変わったため、登録していません。入力を残しています。" + sourceAdvice();
    }
    const reason = readError(error);
    if (reason) {
      message.textContent = reason;
    } else if (conflict) {
      if (!current && !copiedFrom) message.textContent = "患者情報が変わったため、登録していません。入力は残っています。";
      if (current) await rxResolveConflict(current, active, message, openLatest, recheckPatient, true);
      else recheckPatient();
    }
    if (error.fields?.includes("expected_digest") || error.fields?.includes("registration_choice")) {
      message.textContent = "処方内容・薬品の照合結果・比較先のいずれかが変わりました。入力を残しています。もう一度確認してください。";
      changed();
    }
    if (error.fields?.includes("request_key")) message.textContent = "受付番号を照合できません。端末の日時と登録済みの処方を確認してください。";
    lock(false);
    if (reason && blocked && active() && (canFocusCareTarget() || form.contains(document.activeElement))) {
      focusReadingStart(next);
    } else if (!blocked && active()) receiveIssues(positions, error.fields, true);
  };
  const stopResending = reason => {
    resend.hidden = true;
    message.textContent = "登録結果が不明です。" + reason + "再登録せず、処方履歴を確認してください。";
    if (read) options.onReadState?.("unresolved");
    refreshNext();
  };
  // Only this button can resend a lost create. Reuse the exact approved body and
  // request key in memory. The server rechecks authorization and the stored version.
  resend.onclick = async () => {
    if (busy || resend.hidden || !pending || !form.isConnected) return;
    const elapsed = Date.now() - pending.at;
    if (elapsed < 0 || elapsed > RESEND_WINDOW_MS ||
        !pending.scope.visible() || !pending.scope.writable() || !canUseRead() || pending.before !== snapshot() ||
        JSON.stringify(pending.review) !== JSON.stringify(form.reviewPatient())) {
      stopResending("確認時の条件が変わりました。");
      if (pending.scope.visible()) focusReadingStart(next);
      return;
    }
    lock(true);
    return send(pending);
  };
  const send = async approved => {
    const {op, body, checked} = approved;
    const request = dispensingReads?.beginRequest(body);
    sending = true;
    entryPhase = "saving";
    showState();
    try {
      const result = await rxWrite(form, save, () => saveRecord(op, body, "prescription_id", current, patientId, (record, response) =>
        rxMatchesReview(record, checked) && (!body.dispensing_link ||
          rxDispensingReceipt(response.dispensing_source, record, body.dispensing_link)) && (!body.read || record.entry_method === "read" &&
          record.dispensed_on === options.read.dispensed_on && record.read_source_kind === options.read.source_kind &&
          record.read_source_version === options.read.source_version) &&
        (!body.confirm_periods || rxPeriodConfirmed(record, approved.actor))));
      current = result.record;
      copySource = null;
      if (body.dispensing_link) linkage?.registered(body.dispensing_link, result.dispensing_source);
      linkage?.container.remove();
      pending = null;
      blocked = false;
      entryPhase = "";
      resend.hidden = true;
      // A backdated save need not become the latest. Use its surviving source, never a namesake's spelling.
      rememberSource({...current, effective_source_id: result.effective_source_id ?? current.source_id});
    } catch (error) {
      if (error.requestKeyUnused) {
        pending = null;
        if (read) options.onReadState?.("ready");
        showState();
        resend.hidden = true;
      }
      if (read && error.code === "outcome_unknown") options.onReadState?.("outcome_unknown");
      if (!pending && !(error.code === "outcome_unknown" && body.request_key)) {
        error.dispensingChanged = await request?.confirmedChange(error);
        return reportFailure(error, approved.scope.visible, approved.positions);
      }
      pending = approved;
      showState();
      blocked = true;
      message.dataset.tone = "warn";
      if (["outcome_unknown", "storage_unavailable", "access_log_unavailable"].includes(error.code)) {
        resend.hidden = false;
        message.textContent = "登録結果が不明です。通信の回復後に再送してください。";
      } else stopResending("再送できません。");
      lock(false);
      if (approved.scope.visible() && (canFocusCareTarget() || form.contains(document.activeElement))) focusReadingStart(next);
      return;
    } finally {
      request?.finish();
      sending = false;
    }
    batchDays.close();
    navigation.clear();
    reviewReturn = null;
    starts.replaceChildren();
    matchButton?.remove();
    matched = matchButton = null;
    if (read) {
      delete form.readOriginal;
      readFocus.removeComparison();
      read.remove();
      read = null;
      if (current.dispensed_on) issued.max = current.dispensed_on;
      origin.textContent = `${options.origin.label}から登録済み`;
    }
    counter?.stop();
    receipt?.remove();
    defaults?.remove();
    priorNotes.remove();
    applicable = null;
    readFocus.reset();
    drawComparison(null);
    grid.saved(current);
    grid.loadInstructions?.(current.instructions, {mode: "edit"});
    refreshProblems();
    // Loading the instructions retires the view drawn when the rows were replaced.
    views.refresh();
    rowDraft?.reset();
    saved();
    delete received.dataset.draftClock;
    bindPrescription();
    doButton.hidden = true;
    // A replaced draft did not use its source. A successful save can become the next read's latest prescription.
    if (selectedSource) rememberSource(selectedSource);
    const remaining = availableSources();
    after.replaceChildren(confirmation(remaining));
    stages.select("review");
    const nextLabel = source => {
      const title = [doSourceTitle(source), source.issued_on && dayLabel(source.issued_on)].filter(Boolean).join(" ");
      return `続けて ${rxDoLabel(source, title)}をDo`;
    };
    const nextSources = remaining.map(source =>
      el("button", nextLabel(source), "button rx-do-next",
        {type: "button", disabled: true, onclick: () => {
          if (busy || blocked || !form.isConnected) return;
          return leaveEditors(form, () => {
            const fresh = rxForm(patientId, null, onSaved, {doFrom: source, used: [...usedSources],
              dispensingReads: options.dispensingReads});
            form.parentNode.insertBefore(fresh, form);
            form.remove();
          }).catch(fail);
        }}));
    after.append(...nextSources.slice(0, 3));
    if (nextSources.length > 3) after.append(el("details", null, "hc-details",
      el("summary", `ほかの処方元（${nextSources.length - 3}か所）`), ...nextSources.slice(3)));
    // A successful write still closes the old draft, but never refreshes a different chart.
    await afterSave(save, message, async () => {
      if (!approved.scope.current()) return;
      try {
        await onSaved(current, {remaining});
        if (entryPhase === "saved_history_failed") {entryPhase = ""; showState();}
      } catch (error) {
        entryPhase = "saved_history_failed";
        showState();
        throw error;
      }
    }, editLabel);
    lock(false);
  };
  form.onsubmit = event => {event.preventDefault(); return submit();};
  ready = true;
  baseline = snapshot();
  if (!current) changed(true, true);
  else refreshProblems();
  markUnsaved();
  refreshNext();
  return form;
}
