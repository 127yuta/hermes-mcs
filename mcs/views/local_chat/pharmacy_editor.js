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
  " 調剤は薬数、服用は剤数です。変更の薬数で根拠を、指示や差分で対象の薬を開けます。" +
  " Shift+F10 またはメニューキーでも行や剤の操作を開けます。Esc で元の欄に戻ります。" +
  " 行のメニューの先頭で Space を押すと、その薬の選択を切り替えます。ほかの項目で Space を押すと、その操作を実行します。G（調剤）と C（混合）はこの薬と選択中の薬、I（追加指示）と X（包外）はこの薬だけが対象です。" +
  " 日数や開始日は「探す」で変更範囲を選びます。「選択済み全体」には別のページの薬も含みます。包装・加工は2薬以上を選んで行のメニューから開き、表示外の薬も含めるか確認します。" +
  " 夕だけを変えるときは「服用・投与」の夕の欄を開きます。X はこの薬を全時点で一包化から外す操作です。" +
  " 処方を訂正するときは薬の詳細で手持ちの使用予定と活用済みの量を見比べられます。指図の「手帳に明細なし」は非交付を意味しません。" +
  " 照会の回答で剤を分けた後は、作業に戻ったときと保存直前に回答を照合します。変更があれば対象の薬から日数欄へ移れます。入力した日数は残ります。" +
  " 一包化・別包や、本人や家族の希望による包外は、調剤の指示で「今回だけ」を選べます。もう一度押すと印だけが外れます。いつもの調剤方法は変わりません。" +
  " 「次回の定期に何が残る？」は「今回だけ」のそば、差分・確認、登録前の確認で開けます。次回の候補を見ても、今回の入力や確定状態は変わりません。" +
  " 前回の期間が未確定なら「開始日を指定」で定期の剤を選び、今回の開始日を入力します。" +
  " 登録後は「登録した処方を調剤ボードで開く」で指図を確認できます。候補が複数なら種別と訪問日で選びます。" +
  " F8 で次の要入力欄や薬剤師の訂正が必要な薬へ、Shift+F8 で前へ移ります。調剤の要約や差分・確認で変更理由を選ぶと該当欄へ移ります。「元の位置へ」で入力を再開できます。" +
  " 薬品を選び、用量・単位・力価区分、剤形・用法、日数か回数の順に入力します。Enter で空行を追加せず、次の剤へ進みます。" +
  " 同じ剤に続けて入力するには、力価区分で Shift+Enter を押すか「＋ 薬品を追加」を選びます。" +
  " 登録後は「薬ごとの変更と服用時点を照合」で旧包の予定と現物を見比べ、「影響一覧へ」から元の時点に戻れます。";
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
  const heading = () => rxPatientEdition(patientId);
  let seen = heading();
  let reviewed = initial, caution = "";
  // A candidate and multiple history rows can be open while this read settles.
  const detailNotes = new Set();
  const sameHeading = () => range() && hc.patient === patientId && seen[0] === heading()[0] &&
    ledgerPatient(patientId)?.name === opened?.name;
  const updateNote = note => {
    const known = sameHeading() && caution;
    note.hidden = !known;
    note.textContent = known ? `患者の注意事項　${known}` : "";
  };
  form.patientCaution = (signal, existing) => {
    if (detailNotes.has(existing)) return existing;
    const note = el("p", "", "rx-patient-caution", {role: "status"});
    detailNotes.add(note);
    signal?.addEventListener("abort", () => detailNotes.delete(note), {once: true});
    updateNote(note);
    return note;
  };
  const showCaution = patient => {
    // A partial response may omit the note. Never carry it across known editions.
    if (patient && !Object.hasOwn(patient, "caution_note")) {
      const person = ledgerPatient(patientId);
      patient = !person?.version || person.version === patient.version ? person : null;
    }
    caution = patient?.caution_note || "";
    area.querySelector(".rx-patient-caution")?.remove();
    if (caution) allergies.after(el("p", `患者の注意事項　${caution}`, "rx-patient-caution"));
    for (const note of detailNotes) {
      if (note.isConnected) updateNote(note);
      else detailNotes.delete(note);
    }
  };
  const allergies = prescriptionAllergies(patientId, initial?.allergies, patient => {
    const [version, digest] = heading();
    if (!range() || !rxPatientMatches(opened, patient) || patient.version < version ||
        patient.version < reviewed?.version ||
        (version === patient.version && digest && digest !== seen[1] && patient.allergies_digest !== digest)) return false;
    reviewed = patient;
    seen = [version, digest];
    showCaution(patient);
    // The allergy band sets ready only after accepting this patient.
    if (form.periodCheck?.patientReady) Promise.resolve().then(form.periodCheck.patientReady);
  }, () => {
    // Both retry buttons suspend approval. Keep a note only on its own heading.
    if (caution && !sameHeading()) showCaution(null);
  });
  area.prepend(allergies);
  showCaution(initial || opened);
  const patientReady = selected => allergies.ready && rxEqual(seen, heading()) && rxPatientMatches(selected, reviewed);
  form.reviewPatient = () => patientReady(opened) ? rxPatientReview(patientId, reviewed) : null;
  form.safetyFields = () => [
    ...reviewed.allergies.items.map(item =>
      [ALLERGY_KINDS[item.kind] || item.kind, [item.cause, item.symptom].filter(Boolean).join("　")]),
    ...(caution ? [["患者の注意事項", caution]] : []),
  ];
  form.invalidatePatient = (offerReload = false) => {
    form.grid?.savedComparison?.clear();
    reviewed = null;
    allergies.clear(offerReload);
    showCaution(null);
  };
  form.reloadPatient = (current, signal = globalThis.AbortSignal?.timeout?.(15000)) => allergies.reload(current, signal);
  // A reload suspends permission to submit, but does not change the last
  // patient details seen at the cursor. Never authorize a write with this value.
  const lastReview = () => rxPatientReview(patientId, reviewed);
  return {allergies, opened, patientReady, lastReview};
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
      // This scoped entry read is shared by manual, QR, copy and correction forms.
      form.grid.setPrnMinutes(data.prn_interval_minutes === true);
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
      form.grid.setPrnMinutes(false);
      area.hidden = false;
      area.replaceChildren(readProblem("過去の処方元を取得できません。医療機関と診療科は直接入力できます。", error, area.reload));
    }
  };
  area.reload = () => {
    area.ready = load();
    return area.ready;
  };
  area.reload();
  return area;
}

function rxServerProblem(row, rp, name) {
  const [group, part] = name.split(".");
  const key = group === "dosage" || group === "direction" ? part : group;
  const target = group === "direction" && ["extra", "side", "site", "site_mismatch", "supplements", "single"].includes(part)
    ? rp.directions.supplements.at(name.slice("direction.".length))
    : key === "timings" ? rp.timingBoxes[0]
    : key === "portions" || key === "single" ? row.portionTarget(key)
    : (key === "drug_code" || key === "code_system") && !row.manualEntry() ? row.inputs.drug_name
    : key === "line_kind" ? rp.inputs.form
    : row.inputs[key] || row.more[key] || rp.inputs[key] ||
      (group === "direction" ? rp.inputs.usage : group === "dosage" ? row.inputs.amount : row.inputs.drug_name);
  const text = name === "drug_code" && row.inputs.code_system.value === "general_name" ?
    "一般名コードは末尾がZZZの12桁です。原本の種別とコードを確認してください。" :
    name === "dosage.single" && target === row.portionTotal ? RX_SINGLE_FROM_PORTIONS :
    RX_EP_ERRORS[name] || RX_EP_ERRORS[group + "." + part] || "入力を確認してください。";
  return {target, text};
}
function rxProblems(form, serverFields, order = new Map()) {
  const grid = form.grid, issues = new Map();
  // Keep the place of a corrected field in the current prescription. Only
  // references survive the next edit, never these temporary display offsets.
  const identity = input => input.prepItem || input.instructionItem || input.rxItem || input;
  const remaining = new Set(serverFields || []);
  const place = (...inputs) => {
    for (const input of inputs) {
      const key = input && identity(input);
      if (key && !order.has(key)) order.set(key, order.size);
    }
  };
  const issue = (input, text, prefix = "", open = null, options = {}) => {
    if (!input) return;
    if (typeof options === "boolean") options = {recheck: options};
    const {item, part, recheck = false, doseRow = null, pharmacistTarget} = options || {};
    const key = item || identity(input), existing = issues.get(key);
    const detail = entry => {
      if (doseRow) (entry.doseSources ??= new Map()).set(doseRow, text);
      else entry.sharedText ??= text;
    };
    const reference = () => {
      const row = rxDrugForField(input);
      return key !== input ? {item: key} : {input, row, key: row?.dataset.key, period: !row && grid.rpOf(input)};
    };
    if (existing) {
      detail(existing);
      // A row correction names the same exclusion as its open editor. Keep the
      // specific field and its RP instead of the generic pending-edit message.
      if (!item || existing.input !== grid.prepInput) return;
      Object.assign(existing, {input, text, prefix, open, part, recheck, ref: reference()});
      return;
    }
    place(key);
    const entry = {input, text, prefix, open, part, recheck, pharmacistTarget, ref: reference()};
    issues.set(key, entry);
    detail(entry);
  };
  const withPrefix = prefix => (input, text, options) => issue(input, text, prefix + "　", null, options);
  if (grid.bulkDays) issue(grid.bulkDays, "日数を反映するか、一括入力をやめてください。");
  // An editor shares the item's position. Only an unsaved new item needs its own slot.
  place(...grid.legend.querySelectorAll(".rx-prep-edit"), grid.prepInput);
  grid.prepProblems?.(issue, serverFields);
  if (grid.instructions) place(...grid.instructions.map((_, i) => grid.instructionTarget(i + 1)), grid.instructionInput);
  grid.instructionProblems?.(issue, serverFields || []);
  grid.medication?.problems(issue, serverFields || []);
  const issued = rxInput(form, "issued_on");
  const band = rxInput(form, "start_all"), received = rxInput(form, "received_at");
  place(issued, band, received, ...RX_FORM.slice(2).map(([key]) => rxInput(form, key)));
  if (!issued.value) issue(issued, issued.dateName === "交付日" ? "原本の交付日を入力してください。" : "処方日を入力してください。");
  else if (issued.max && issued.value > issued.max) issue(issued, issued.dateName + "が調剤日より後です。原本を確認してください。");
  form.regularProblems?.(issue, serverFields);
  if (band.validity?.badInput) issue(band, "一括入力の開始日を最後まで入力してください。");
  else if (grid.bulkStart) issue(band, "開始日を反映するか、変更を取り消してください。");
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
    let doseConflict = false;
    for (const row of drugs) {
      place(...Object.values(row.inputs), row.amountCheck, ...Object.values(row.more), row.op);
      const problem = withPrefix(prefix + " 薬剤" + row.number);
      const {drug_name, code_system, drug_code, potency, amount, unit} = row.inputs;
      if (row.composingDrug) problem(drug_name, "薬品名の変換を確定してください。");
      if (grid.needsName(row) || (!drug_name.value.trim() && form.readOriginal?.(row))) {
        problem(drug_name, "薬剤名を入力するか、行の操作で「この薬剤を外す」を選んでください。");
      }
      if (!drug_name.value.trim()) continue;
      if (form.readOriginal?.(row) && rxReadNeedsDrugSelection(row)) {
        problem(drug_name, "読み取った行の薬は、薬を検索して候補から選んでください。");
      }
      if (!row.manualEntry() && (!code_system.value || !drug_code.value.trim())) {
        problem(drug_name, "薬品を選んでください。見つからない場合は「候補にない薬」から指定できます。");
      } else {
        if (!code_system.value) problem(code_system, "コード種別を選んでください。");
        if (!drug_code.value.trim()) problem(drug_code, "薬品コードを入力してください。");
      }
      if (!amount.value.trim()) problem(amount, amount.rxFieldName + "を入力してください。");
      if (!unit.value.trim()) problem(unit, "単位を入力してください。");
      if (!potency.value) problem(potency, RX_EP_ERRORS["dosage.potency"], {recheck: row.potencyCleared});
      if (row.amountCheck) problem(row.amountCheck, "変更後の薬品と用量を確認してください。", {recheck: true});
      for (const [input, text, field, shared] of row.doseProblems()) {
        if (field === "direction.extra") doseConflict = true;
        if (shared) mark(input, text);
        else problem(input, text, {doseRow: rxDrugForField(input) ? null : row});
        // _daily_count can report the same Rp conflict on every submitted line.
        // A scanned 221 or 241 belongs only to the original drug.
        if (field && remaining.size) for (const source of shared ? named : [row]) {
          const key = "lines." + (namedRows.indexOf(source) + 1) + ".";
          remaining.delete(key + field);
          // A wrong frequency can also invalidate an otherwise correct 241
          // and 181 in the preview. Both were checked against the scan above.
          if (field === "per_day") {
            if (rxReadDoseCounts(source)?.singleCount) remaining.delete(key + "dosage.single");
            if (rp.directions.conflictingSupplements().length) remaining.delete(key + "direction.extra");
          }
        }
      }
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
    else if (rxDirectionFormConflict(entry, dosageForm)) mark(get("form"), RX_EP_ERRORS["direction.form"]);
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
    const countProblem = rp.directions.countProblem();
    if (countProblem) {
      // A retained manual count may agree with the scan and only the usage needs changing.
      if (!issues.get(get("usage"))?.doseSources) mark(get("per_day"), countProblem);
    } else if (!doseConflict && !named.some(rxReadDoseCounts)) {
      // Without a more precise comparison, check the shared declarations
      // against the usage, or against each other when 111 has no count.
      const conflicts = rp.directions.conflictingSupplements();
      for (const {input, text} of conflicts) mark(input, text);
      if (conflicts.length && remaining.size) for (const row of named) {
        remaining.delete("lines." + (namedRows.indexOf(row) + 1) + ".direction.extra");
      }
    }
    if (get("interval_days").validity?.valid === false) mark(get("interval_days"), "間隔は1〜31の整数で入力してください。");
  });
  for (const key of remaining) {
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
      const name = fields.join(".");
      // A preview can reject 181 before any portions are entered. Resolve
      // explicit count conflicts first; unrelated errors keep their usual target.
      if (name === "direction.extra") {
        const conflicts = rp.directions.conflictingSupplements();
        if (conflicts.length) {
          for (const {input, text} of conflicts) issue(input, text, rp.getAttribute("aria-label") + "　");
          continue;
        }
      }
      const {target, text} = rxServerProblem(row, rp, name);
      issue(target, text, rp.getAttribute("aria-label") + " 薬剤" + row.number + "　");
    } else if (RX_FORM.some(([field]) => field === top)) issue(rxInput(form, top), "入力を確認してください。");
  }
  // Keep one destination for F8 and the summary. Only the finder splits reasons by source.
  for (const item of issues.values()) {
    if (!item.doseSources) continue;
    item.prefix = grid.rpOf(item.input).getAttribute("aria-label") + "　";
    const details = Array.from(item.doseSources, ([row, text]) => "薬剤" + row.number + "　" + text);
    item.text = [item.sharedText, ...details].filter(Boolean).join("　");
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
  return rxEqual(line.dosage, rxReviewedDosage(dosage));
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
    rxSameInstructions(record.medication_changes, checked.medication_changes) &&
    (checked.paper_origin === undefined || rxEqual(rxPaperValues(record.paper_origin), rxPaperValues(checked.paper_origin)));
}

const rxCarryDay = day => typeof day === "string" && !day.startsWith("0000") &&
  Number.isFinite(Date.parse(day + "T00:00:00Z")) && shiftDay(day, 0) === day;
function rxPeriodConfirmed(record, actor) {
  return record.period_confirmed_by === actor && Number.isFinite(record.period_confirmed_at) && record.period_confirmed_at > 0;
}
const rxEntryCovered = () => document.hidden || Boolean(document.documentElement?.hidden);
function rxWriteScope(form, patientId, record = null) {
  const {actor, view, mode, patient, resident} = hc, range = careRangeGuard(), turn = form.actorTurn;
  const level = hc.meta?.write_level;
  const {prescription_id: id, version} = record || {};
  // A receipt can still belong to this chart after permission to send has changed.
  const writable = () => level && level === hc.meta?.write_level && resident === hc.resident && rxCanEnter(patientId);
  // Folding the entry can hide its controls without leaving the chart that owns the receipt.
  const current = () => form.isConnected && range() && turn === form.actorTurn && actor === hc.actor && view === hc.view && mode === hc.mode &&
    patient === hc.patient && (!patient || patient === patientId) && scopeAllowsPatient(patientId);
  // A decision, including a conflict after submission, belongs to the edition first reviewed.
  const visible = () => current() && resident === hc.resident && level === hc.meta?.write_level && rxShown(form) &&
    (!record || record.patient_id === patientId && record.prescription_id === id && record.version === version);
  return {current, visible, writable};
}
// The editor and the history view share the lifetime of a conflict read and its dialog.
function rxEntryDecisions(ready, checking) {
  // A failed or superseded check retires any confirmation already on screen.
  // Retrying can unblock a new decision, never a delayed acceptance of the old one.
  let invalidated = 0;
  // A superseded read or dialog need not settle to release the editor. Never
  // include a write in these waits: it still owns its receipt after a return.
  const waiting = new Set();
  const wait = async (start, expireOnHide = false, dismiss = null) => {
    const task = {expireOnHide, dismiss};
    const retired = new Promise(resolve => {task.retire = resolve;});
    waiting.add(task);
    try {return await Promise.race([retired, start()]);}
    finally {waiting.delete(task);}
  };
  const invalidate = () => {
    invalidated++;
    for (const task of waiting) {
      task.dismiss?.();
      task.retire();
    }
    waiting.clear();
  };
  const approval = ({expireOnHide = false} = {}) => {
    const opened = invalidated;
    const current = () => opened === invalidated;
    const allowed = async (canProceed = ready) => {
      if (!current()) return false;
      const pending = checking();
      if (pending && !canProceed()) await pending;
      return current() && canProceed();
    };
    const review = (options, dismissMatches = null) => {
      const dialog = globalThis.AbortController ? new AbortController() : null;
      // The registration choices and their nested detail share one preview.
      return wait(() => reviewAction({...options, signal: dialog?.signal}), expireOnHide || !!dismissMatches, () => {
        dismissMatches?.();
        dialog?.abort();
      });
    };
    return {current, allowed, prepare: start => wait(start, true), review};
  };
  const interrupt = force => {
    if (force || [...waiting].some(task => task.expireOnHide)) invalidate();
  };
  return {ready, wait, approval, interrupt, invalidate};
}
// Confirmations from history and from the editor must agree on the edition.
// Only an intentional copy from history can refer to a cancelled prescription.
function rxEditionProblem(data, patientId, id, version, {choice, copySource, copying, refresh} = {}) {
  const unavailable = "処方の最新版を確認できません。入力は残っています。";
  try {
    if (!Array.isArray(data?.items) || choice && !Array.isArray(data.previous)) return unavailable;
    refresh?.(data);
    const latest = data.items[0];
    const voidedCopy = !choice && copySource?.voided_at && copySource.voided_at === latest?.voided_at &&
      copySource.void_kind === latest.void_kind && latest.void_kind !== "wrong_patient";
    if (data.items.length !== 1 || latest?.patient_id !== patientId || latest.prescription_id !== id ||
        latest.version !== version || latest.void_kind === "wrong_patient" || latest.voided_at && !voidedCopy ||
        !Array.isArray(latest.lines) || !latest.lines.length || rxCheckedTargets(latest).unreadable_targets ||
        choice && !data.previous.some(item => item.patient_id === patientId && sameDoSource(item, choice)) ||
        copying && latest.lines.some(line => line.unreadable_direction)) {
      return "処方が更新されたか、元の処方を確認できません。入力を残しました。履歴と原本を確認してください。";
    }
  } catch {
    return unavailable;
  }
}
async function rxResolveConflict(decisions, record, active, label, open, sameVersion, period, editing = false) {
  // The write has already been refused. Its follow-up read and decision can
  // expire independently, even when the same editor is visible again.
  const approval = decisions.approval({expireOnHide: true});
  // A refusal can arrive after the interruption, before there is a read to retire.
  const current = () => decisions.ready() && active() && approval.current();
  if (!current()) return;
  const {patient_id: patient, prescription_id: id, version} = record;
  const read = () => rxPrescriptionDetail(patient, id, (path, params) =>
    api(path, params, {signal: globalThis.AbortSignal?.timeout?.(15000)})).catch(() => null);
  const result = await approval.prepare(read);
  if (!current()) return;
  const latest = result?.items?.[0];
  if (latest?.patient_id !== patient || latest.prescription_id !== id ||
      !Number.isSafeInteger(latest.version) || latest.version < version || !Array.isArray(latest.lines)) {
    label.textContent = "最新の処方を確認できませんでした。入力を残しています。もう一度お試しください。";
    return;
  }
  if (!latest.voided_at && latest.version === version) {
    const problem = rxEditionProblem(result, patient, id, version);
    if (problem) {label.textContent = problem; return;}
    return approval.prepare(() => sameVersion(current));
  }
  // This edition stays retired even if the dialog is closed or the history panel is rebuilt.
  period.expiredVersion = version;
  period.reason = latest.voided_at ? "処方が取り消されました。" : "処方が変更されました。";
  label.textContent = period.reason +
    (editing ? "入力は保存していません。" : "今回の確定操作は反映されていません。");
  const fields = [...rxIdentity(latest), ["版", `第${version}版 → 第${latest.version}版`]];
  if (latest.note) fields.push(["最新のメモ", latest.note]);
  const accepted = await approval.review({title: latest.voided_at ? "取り消された処方" : "最新の処方を確認",
    fields, controls: [rxTable(latest.lines, latest)], accept: editing ? "入力を破棄して最新を開く" : "最新を開く"});
  if (accepted && current()) await open(latest);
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
function rxMedicationConflict(error) {
  if (error.code !== "version_conflict" || error.fields?.length !== 1) return null;
  return /^medication_changes\.([1-9]\d*)\.(previous|reason_id)$/.exec(error.fields[0]);
}
function rxConfirmation(patientId, record, onSaved, form, lock = null, open = onSaved, period = {}) {
  const area = el("div", null, "rx-period-status");
  form.periodCheck = null;
  if (record.period_confirmed_at) {
    area.append(el("p", "服用期間は確定済みです。日付・日数・服用間隔や薬ごとの指示を変更した場合や、訂正で前回から採用した日付の根拠が変わった場合は、再確定が必要です。", "hc-quiet"));
    return area;
  }
  const missing = record.lines.filter(line => !line.started_on);
  if (missing.length) {
    const line = missing.length === 1 && record.lines.length > 1 && missing[0];
    // A shared RP cannot have a start for just one of its medicines.
    if (line && Number.isSafeInteger(line.rp_no) && line.rp_no > 0 && line.drug_name &&
        !record.lines.some(other => other !== line && other.rp_no === line.rp_no)) {
      area.startPosition = record.lines.indexOf(line) + 1;
    }
    const target = area.startPosition ? `　剤${line.rp_no} ${line.drug_name}` : "";
    const title = lock && target ? "保存時の服用期間" : "服用期間";
    area.append(el("p", `${title}　未確定（開始日未入力　${missing.length}薬）` + target, "hc-quiet"));
    return area;
  }
  const history = !form.reviewPatient && rxSafetyBand(form, patientId);
  if (!canConfirmClinical()) {
    area.append(el("p", canWriteNonclinical() ? "服用期間の確定は、薬剤師が常駐モードでログインして行います。" :
      "服用期間は未確定です。", "hc-quiet"));
    return area;
  }
  const label = el("p", null, "hc-caution", {role: "status"});
  area.append(restrictToActor(el("p", "薬剤師による服用期間の確定待ち", "hc-caution"), () => !rxProfession()), label);
  const confirm = el("button", "服用期間を確定する（薬剤師）", "button", {type: "button"});
  const refused = "服用期間を確定できませんでした。履歴を更新して最新の処方を確認してください。";
  const changed = "患者情報が変わりました。もう一度確認してください。";
  const checking = () => period.check?.version === record.version;
  const expired = () => period.expiredVersion === record.version;
  const held = () => checking() || expired();
  const hold = "処方と患者情報を確認するまで服用期間の確定を保留します。";
  const readEdition = signal => rxPrescriptionDetail(patientId, record.prescription_id,
    (path, params) => api(path, params, {signal})).catch(() => null);
  const showHeld = () => {
    confirm.setAttribute("aria-disabled", "true");
    label.textContent = (period.reason || "") + (checking() ? hold : refused);
  };
  // The record owns the check. Each new panel still needs its own patient
  // review and approval, even if the first panel left while the reads ran.
  const panel = period.panel = {};
  const edition = form.periodCheck = {
    start(reading) {
      const scope = rxWriteScope(form.closest(".rx-record") || form, patientId, record);
      edition.patientReady = null;
      period.check = {version: record.version, reading, current: scope.visible};
      showHeld();
    },
    finish(problem, reading) {
      if (period.panel !== panel || reading && period.check?.reading !== reading) return;
      edition.patientReady = null;
      if (checking()) period.check = null;
      if (problem || expired() && period.reason) {
        period.expiredVersion = record.version;
        showHeld();
        return;
      }
      period.expiredVersion = null;
      confirm.removeAttribute("aria-disabled");
      label.textContent = period.failure?.version === record.version ? period.failure.text : "";
    },
  };
  if (held()) showHeld();
  else if (period.failure?.version === record.version) label.textContent = period.failure.text;
  if (checking() && !rxEntryCovered()) {
    const check = period.check;
    // A return via another task has no editor to restart the check. This
    // panel already reads the patient, so only the prescription is missing.
    if (!check.reading && check.current()) check.reading = readEdition(globalThis.AbortSignal?.timeout?.(15000));
    check.reading?.then(data => {
      const problem = rxEditionProblem(data, patientId, record.prescription_id, record.version);
      const settle = () => {
        if (period.check !== check || !check.current() || !form.isConnected || rxEntryCovered()) return;
        if (problem || form.reviewPatient()) edition.finish(problem);
        else edition.patientReady = settle;
      };
      settle();
    });
  }
  const reviewScope = () => {
    const turn = form.actorTurn, scope = rxWriteScope(area, patientId, record);
    const active = () => period.panel === panel && scope.visible() && turn === form.actorTurn && canConfirmClinical() && rxProfession();
    return {turn, scope, active, review: form.reviewPatient()};
  };
  let reviewing = null, rechecking = null;
  const decisions = form.entryResume || rxEntryResume(form, () => {
    // Folding a history panel can leave a retired clinical read on screen.
    if (history.allergies.readVersion() === null) form.invalidatePatient(true);
    // A second interruption retires the dialog, but not the outstanding check.
    if (reviewing) rechecking = reviewing;
    else if (!rechecking && checking()) rechecking = reviewScope();
    if (!rechecking) return null;
    const {active, review} = rechecking;
    const {prescription_id: id, version} = record;
    const patientChanged = () => !rxEqual(review, form.reviewPatient());
    return {
      canCompare: active,
      patientChanged,
      verify: async () => {
        const signal = globalThis.AbortSignal?.timeout?.(15000);
        const prescription = readEdition(signal);
        await form.reloadPatient(active, signal);
        return prescription;
      },
      editionProblem: data => rxEditionProblem(data, patientId, id, version) && "処方の最新版を確認できません。",
      patientProblem: () => !form.reviewPatient() && "患者情報を確認できません。",
      resume: () => {
        rechecking = null;
        if (patientChanged()) label.textContent = changed;
      },
    };
  });
  const ready = () => !held() && rxShown(confirm) && canConfirmClinical() && rxProfession() && !hasEditors(form) && form.getAttribute("aria-busy") !== "true";
  const comparing = "服用期間の根拠を照合しています。";
  function carryoverCheck(result) {
    if (result === null) return {};
    const {digest, positions, reason, dispensing_positions: dispensing = []} = result || {};
    if (reason !== "basis_changed" || typeof digest !== "string" || !/^[a-f0-9]{64}$/.test(digest) ||
        !Array.isArray(positions) || !positions.length || positions.some((n, i) =>
          !Number.isSafeInteger(n) || n < 1 || n > record.lines.length || i && n <= positions[i - 1])) return null;
    if (!Array.isArray(dispensing) || dispensing.some((n, i) => !positions.includes(n) || i && n <= dispensing[i - 1])) return null;
    const notice = el("section", null, "hc-caution",
      el("strong", "前回から採用した日付の根拠が変わりました。"),
      el("p", "前回の日付を採用している次の薬をすべて、原本や最新の記録と照合してください。"));
    for (const n of positions) {
      const {drug_name, started_on, ended_on} = record.lines[n - 1];
      if (typeof drug_name !== "string" || !drug_name.trim() || !rxCarryDay(started_on) ||
          ended_on != null && (!rxCarryDay(ended_on) || ended_on < started_on)) return null;
      const drug = [n + "行目", drug_name, rxPublicDrugCode(record.lines[n - 1])].filter(Boolean).join("　");
      const timing = rxTimings(record.lines[n - 1].timings);
      const target = [drug, timing].filter(Boolean).join("　");
      const dates = "服用開始 " + started_on + (ended_on ? "〜" + ended_on : "から");
      const item = el("p", null, "", el("strong", target), el("br"), dates);
      if (dispensing.includes(n)) item.append(el("br"), "前回の交付記録が変わりました。");
      const jump = el("button", "服用期間を見直す", "text-button", {type: "button",
        "aria-label": target + "の服用期間を見直す", onclick: () => {
          const row = notice.parentElement?.querySelector(".rx-table")?.querySelector("tbody")?.children[n - 1];
          if (!row) return;
          row.tabIndex = -1;
          row.setAttribute("aria-label", target + "　" + dates);
          row.focus();
          row.scrollIntoView?.({block: "center"});
        }});
      notice.append(item, jump);
    }
    const box = el("input", null, "", {type: "checkbox", name: "review_carryover", required: true});
    notice.append(el("label", null, "rx-confirm-periods", box, el("span", "薬と日付を再確認しました")));
    return {notice, box, digest};
  }
  const editionConflict = code => ["version_conflict", "prescription_voided"].includes(code);
  function retireEdition(code) {
    period.expiredVersion = record.version;
    period.reason = code === "prescription_voided" ? "処方が取り消されました。" : "";
    period.failure = null;
  }
  async function handleFailure(error, {active, scope, turn}) {
    const ref = rxMedicationConflict(error);
    const medConflict = ref && record.medication_changes?.[Number(ref[1]) - 1]?.[ref[2]];
    // Retire the shared edition even if the panel that sent it was replaced.
    const conflict = !medConflict && editionConflict(error.code);
    if (conflict) retireEdition(error.code);
    if (!scope.current() || turn !== form.actorTurn) {confirm.disabled = error.code === "outcome_unknown"; return;}
    const notice = medConflict ?
      `薬の変更${ref[1]}の${ref[2] === "previous" ? "旧指示" : "変更理由"}を確認できないため、服用期間を確定できません。処方を訂正して${ref[2] === "previous" ? "旧指示" : "変更理由"}を選び直してください。` :
      (conflict ? refused : error.message);
    if (!conflict) period.failure = {version: record.version, text: notice};
    label.textContent = notice;
    if (conflict) {
      // A history panel has no editor to recheck a refused edition on return.
      if (history) form.invalidatePatient(true);
      await rxResolveConflict(decisions, record, active, label, open, current => {
        if (error.code === "prescription_voided") return;
        edition.finish();
        label.textContent = "患者情報の表示を更新します。内容を確認してから再度確定してください。";
        return form.reloadPatient(current);
      }, period);
      if (held()) showHeld();
      form.entryResume?.deferConflict(error, active, label);
    }
    confirm.disabled = error.code === "outcome_unknown";
  }
  confirm.onclick = async () => {
    if (confirm.disabled || reviewing) return;
    if (held()) {
      showHeld();
      form.querySelector(".rx-reload-person")?.focus();
      return;
    }
    if (!decisions.ready()) {
      label.textContent = "処方の最新版を確認してから、服用期間を確定してください。";
      return;
    }
    if (!ready()) {label.textContent = "編集中の処方を保存してから、服用期間を確定してください。"; return;}
    const context = reviewScope(), {active, review} = context;
    if (!review) {
      const retry = form.querySelector(".rx-reload-person");
      if (retry) retry.focus();
      else label.textContent = RX_PATIENT_CHANGED;
      return;
    }
    if (!active()) return;
    const actor = hc.actor, approval = decisions.approval();
    const body = {id: record.prescription_id, expected_version: record.version, ...review};
    const lines = JSON.stringify(record.lines);
    reviewing = {active, review};
    try {
      label.textContent = comparing;
      const response = await approval.prepare(() => csrfPost("api/hc/pharmacy/prescription.preview",
        {...body, actor, review_carryover: true}, hc.csrf).catch(() => null));
      if (!approval.current() || !active()) return;
      label.textContent = "";
      const code = response?.ok === false && response.data?.error;
      if (!ready() || !decisions.ready() || !rxEqual(review, form.reviewPatient())) {
        // An edit during the read must never be replaced by opening the latest edition.
        if (editionConflict(code)) {
          retireEdition(code);
          showHeld();
        } else label.textContent = changed;
        return;
      }
      if (editionConflict(code)) {
        confirm.disabled = true;
        lock?.(true);
        try {await handleFailure({code}, context);}
        finally {lock?.(false);}
        return;
      }
      const check = response?.ok === true && lines === JSON.stringify(record.lines) &&
        carryoverCheck(response.data?.carryover_review);
      if (!check) {
        label.textContent = refused;
        return;
      }
      const controls = rxSavedDoseTables(() => record);
      if (check.notice) controls.unshift(check.notice);
      const decision = check.box ? decisions.approval({expireOnHide: true}) : approval;
      const accepted = await decision.review({title: "保存済みの服用期間を確認", fields: [...rxIdentity(record), ...form.safetyFields()],
        controls, accept: check.box ? "処方全体の服用期間を確定" : "服用期間を確定"});
      if (!accepted || !await decision.allowed() || !decision.current()) return;
      if (lines !== JSON.stringify(record.lines)) {label.textContent = refused; return;}
      if (check.box) {
        if (!check.box.checked || check.box.disabled) return;
        body.carryover_review_digest = check.digest;
      }
    } finally {
      reviewing = null;
      if (label.textContent === comparing) label.textContent = "";
    }
    if (!active() || !ready()) return;
    if (!rxEqual(review, form.reviewPatient())) {
      label.textContent = changed;
      return;
    }
    const receive = form.entryResume?.beginEdition();
    period.failure = null;
    confirm.disabled = true;
    lock?.(true);
    try {
      const {record: saved} = await rxWrite(form, confirm, () => hcPost("pharmacy/prescription.confirm-periods",
        body, {verify: ({record: item}) =>
          item?.prescription_id === record.prescription_id && item.patient_id === patientId &&
          Number.isSafeInteger(item.version) && item.version === record.version + 1 && rxPeriodConfirmed(item, actor) &&
          rxSameInstructions(item.medication_changes, record.medication_changes)}));
      period.failure = null;
      label.textContent = "服用期間を確定しました。";
      if (confirm.isConnected) await refreshAfterWrite(() => onSaved(saved, receive));
    } catch (error) {
      await handleFailure(error, context);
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
    return {label: label(source), hint, keys: hint ? [hint] : [], run: () => choose(source)};
  }), button, button);
}
// Match pharmacy_sources.group_key for a previous prescription and the surviving source returned at save.
const rxDoSourceKey = source => source.effective_source_id != null ? `source:${source.effective_source_id}` :
  "text:" + JSON.stringify([source.institution || "", source.department || ""]);
const sameDoSource = (a, b) => a.patient_id === b.patient_id && a.prescription_id === b.prescription_id && a.version === b.version &&
  rxDoSourceKey(a) === rxDoSourceKey(b) && a.fill_basis?.revision === b.fill_basis?.revision;
function rxDoSourceTitle(source) {
  const merged = [source.merged_institution, source.merged_department].filter(Boolean).join(" ");
  const recorded = rxSourceName(source);
  return merged && merged !== recorded ? `${merged}（旧: ${recorded}）` : recorded;
}

function rxRegularSources(form, patient, issued, institution, department, used, windowForCopy, choose) {
  const area = el("div", null, "rx-regular-sources", {role: "group", "aria-label": "前回の定期", hidden: true});
  area.dataset.noDraft = "true";
  let request = null;
  const clear = () => {
    request = null;
    area.hidden = true;
    area.replaceChildren();
  };
  const matches = item => rxRegularSource(item, institution, department, true);
  // An unnamed prescription still belongs to its recorded department.
  const globalIssue = issue => !issue.prescription_id && !issue.effective_source_id && !issue.institution && !issue.department;
  const draw = () => {
    if (!request?.data) return;
    const {data, active, date, usedRows} = request;
    if (!active()) {clear(); return;}
    const parts = [];
    const range = data.on !== date || data.through !== date ? `　開始日 ${rxRegularDates(data)} で照合` : "";
    for (const item of data.items.filter(matches)) {
      const title = `${dayLabel(item.issued_on)}　${rxDoSourceTitle(item)}　元の${item.rp_count}剤・${item.drug_count}薬　${rxSourceEdition(item)}${range}`;
      const label = "前回の定期" + (date ? "　" + rxRegularCount(item) : "の候補");
      const enabled = date && item.positions.length > 0;
      const choice = el(enabled ? "button" : "div", null, enabled ? "button rx-regular-copy" : "rx-regular-label",
        el("b", label), el("span", title, "rx-do-source"));
      const descriptions = [];
      const exceptions = date ? rxRegularExceptions(item, (text, row) => {
        const note = el("span", text, "hc-caution", {id: `rx-exception-${++recordControlId}`});
        descriptions.push(note.id);
        if (row?.status !== "review") return note;
        // The lookup window is for possible start dates. It is not a proposed end for this drug.
        const {prescription_id: prescription, version, stored_position: position} = row;
        if (item.rows.some(other => other !== row && other.stored_position === position)) return note;
        const check = pharmacyContinuation({patient, prescription, version, position},
          () => active() && area.contains(note) && matches(item) && item.version === version &&
            item.prescription_id === prescription && row.version === version && row.prescription_id === prescription &&
            row.stored_position === position, {drug: row.line.drug_name});
        return [note, check];
      }, {includeSharedHolds: true}) : [];
      if (enabled) {
        choice.type = "button";
        if (descriptions.length) choice.setAttribute("aria-describedby", descriptions.join(" "));
        choice.onclick = () => {
          if (!area.contains(choice)) return;
          if (!active() || !matches(item)) return draw();
          return choose(item, {issued_on: date, on: data.on, through: data.through, used: usedRows, revision: item.revision}, active);
        };
      }
      parts.push(el("div", null, "rx-regular-option", choice, ...exceptions));
    }
    if (parts.length && !date) parts.push(el("span", "今回の処方日を入力すると、写せる定期薬を確認できます。", "hc-quiet"));
    parts.push(...rxRegularUnresolved(data.unresolved.filter(issue => globalIssue(issue) || matches(issue))));
    if (data.omitted && !data.unresolved.length) parts.push(el("span", "読み取れない定期処方があります。履歴を確認してください。", "hc-caution"));
    if (!parts.length) parts.push(el("span", "条件に合う前回の定期はありません。", "hc-quiet", {role: "status"}));
    area.replaceChildren(...parts);
  };
  const read = async query => {
    const {date, usedRows, range, active} = query;
    try {
      const data = await rxReadRegular(patient, date, usedRows, ...range);
      if (!active()) {if (request === query) clear(); return;}
      query.data = data;
      draw();
      return data;
    } catch (error) {
      if (!active()) {if (request === query) clear(); return;}
      query.data = null;
      query.denied = pharmacyReferenceDenied(error);
      area.replaceChildren(el("span", query.denied ? "前回の定期を閲覧できません。閲覧範囲と権限を確認してください。" :
        "前回の定期を取得できませんでした。", "hc-caution", {role: "status"}));
      if (!query.denied) area.append(el("button", "前回の定期を再取得", "text-button", {type: "button", onclick: () => active() && load()}));
    }
  };
  const load = () => {
    clear();
    if (!rxCanEnter(patient) || hc.patient !== patient || issued.validity?.badInput) return;
    const scope = rxWriteScope(form, patient), date = issued.value, usedRows = used(), range = windowForCopy();
    const query = {date, usedRows, range, active: () => request === query && scope.current() &&
      rxCanEnter(patient) && hc.patient === patient && issued.value === date && !issued.validity?.badInput &&
      usedRows === used() && rxEqual(range, windowForCopy())};
    request = query;
    area.hidden = false;
    area.append(el("span", "前回の定期を確認しています…", "hc-quiet", {role: "status"}));
    query.result = read(query);
    return query.result;
  };
  // A pending or failed lookup is not evidence that the same source has no regular prescription.
  const mayHave = source => {
    if (!request?.active() || request.denied) return false;
    const {data} = request, key = rxDoSourceKey(source);
    const sameSeries = item => rxDoSourceKey(item) === key && rxSourceFold(item.department) === rxSourceFold(source.department);
    return !data || data.omitted && !data.unresolved.length ||
      data.unresolved.some(issue => globalIssue(issue) || sameSeries(issue)) || data.items.some(sameSeries);
  };
  return {area, load, clear, draw, mayHave, sync: () => request?.active() ? request.result : load()};
}

function rxDoSummary(source, found) {
  const same = found?.version === source.version && found?.lines;
  const rpCount = source.rp_count ?? (same ? rxRpCount(found) : null);
  const drugCount = source.drug_count ?? (same ? found.lines.length : null);
  const title = [source.issued_on && `交付日 ${dayLabel(source.issued_on)}`,
    source.dispensed_on && `手帳の調剤日 ${dayLabel(source.dispensed_on)}`, rxDoSourceTitle(source),
    "直近　" + (RX_KINDS[source.prescription_kind] || "区分未入力"),
    rpCount != null && drugCount != null && `${rpCount}剤・${drugCount}薬`, `第${source.version}版`].filter(Boolean).join(" ");
  return rxDoLabel(source, title);
}

// Positions count submitted drugs, excluding spare rows. Shared instructions can cover several changes.
function rxDrawMarks(grid, data) {
  for (const node of grid.diffNodes || []) node.remove();
  grid.diffNodes = [];
  const marks = data?.previous && data.marks;
  const warnings = new Set();
  if (!marks) {grid.setPrepWarnings?.(warnings); grid.setComparison?.(data); return;}
  const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
  const seen = new Map();
  const show = (target, state, text) => {
    if (!target) return;
    const labels = seen.get(target) || new Set();
    if (labels.has(text)) return;
    labels.add(text);
    seen.set(target, labels);
    const warning = state === "uncertain" || state === "missing";
    const node = el("span", text, "rx-diff chip chip-" + (warning ? "warn" : "info"));
    target.append(node);
    if (warning && target.prepItem) warnings.add(target.prepItem);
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
    const {kind, status, axes, interval} = rxPriorInstructionLabel(entry);
    const text = rxInstructionLine(kind, status + axes, interval);
    const state = entry.status === "different" && !entry.uncomparable_axes?.length ? "changed" : "uncertain";
    if (!entry.current_positions?.length) show(grid.missing, state, text);
    else for (const pos of entry.current_positions) show(rows[pos - 1]?.querySelector(".rx-c-name"), state, text);
  }
  for (const mark of marks.missing) show(grid.missing, mark.state, "前回" + mark.position + "行目　" + mark.text);
  for (const [kind, items] of [["prep_groups", marks.groups], ["mixes", marks.mixes]]) {
    for (const mark of items) {
      const number = mark.number || mark.previous_number;
      const label = kind === "mixes" ? "混合" + number : rxGroupName({kind: mark.kind, group_no: number});
      const state = states[mark.state];
      const fields = mark.fields.filter(field => field.before !== field.after).map(field => {
        if (!mark.number) return field.label + " " + field.before;
        if (!mark.previous_number) return field.label + " " + field.after;
        return describe(field);
      });
      if (!mark.number) {
        show(grid.missing, mark.state, rxInstructionLine("前回" + mark.previous_positions.join("・") + "行目", label, state, ...fields));
      } else {
        // The edit button already names the group and lists its current settings.
        show(grid.prepTarget(kind, mark.number), mark.state, mark.previous_number ? rxInstructionLine(state, ...fields) : state);
        const text = rxInstructionLine(label, state, ...fields);
        for (const pos of mark.positions) show(rows[pos - 1]?.parts.prep, mark.state, text);
      }
    }
  }
  grid.setPrepWarnings?.(warnings);
  grid.setComparison?.(data);
}

// A shared visible-time clock keeps no reference to any editor after navigation.
const rxVisibleTime = (() => {
  let hiddenAt = document.hidden ? Date.now() : null, hidden = 0;
  const notify = () => {
    const covered = rxEntryCovered();
    for (const entry of document.body.querySelectorAll(".rx-record, .rx-workspace, .rx-read, .rx-read-queue")) entry.entryVisibility?.(covered);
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
      const warning = el("p", "受取が変わった可能性があります。「処方入力・紐付けの確認」の表示を更新してください。", "hc-caution",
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
    form.grid?.savedComparison?.place();
    const bottom = scroll === $("timeline-panel") ? scroll.getBoundingClientRect().bottom : scroll.clientHeight;
    const space = bottom - readingEdge(scroll) - (parseFloat(getComputedStyle(scroll).scrollPaddingBottom) || 0);
    if (space > 0) form.style.setProperty("--rx-room", Math.floor(space) + "px");
  };
  // Changing --rx-room can resize the observed form when the scrolling surface switches.
  const observer = new ResizeObserver(() => requestAnimationFrame(fit));
  observer.observe(form);
  form.fitWorkspace = fit;
}

// Keep the input nodes, their row identities and the page anchor alive while inspecting the same draft.
function rxEntryViews(form, grid, lines, pages, menu, refreshPage, navigation) {
  const body = el("div", null, "rx-view-body", {role: "region", tabIndex: 0, hidden: true});
  const views = [["order", "処方順"], ["prep", "調剤別"], ["dose", "服用・投与"]];
  const bar = rxViewButtons(views, key => select(key, true));
  const notice = el("p", null, "hc-quiet", {role: "status", hidden: true});
  let row = null, back = null, restoring = null, turn = 0, position = 0;
  lines.prepend(notice);
  lines.append(body);
  const setOrigin = (source, target) => {
    position++;
    row = source;
    back = target;
  };
  const canReturn = () => back && lines.contains(back) && rxShown(back, lines);
  const clearNotice = () => {notice.hidden = true;};
  grid.table.addEventListener("input", clearNotice);
  const rememberOrigin = target => {
    if (target.closest(".rx-menu") || !(grid.table.contains(target) ||
        grid.prepPanel?.contains(target) || grid.instructionPanel?.contains(target))) return;
    const source = rxDrugForField(target);
    // Opening the menu by touch focuses its button before the action runs.
    if (source && target === source.op && source === row && canReturn()) return;
    setOrigin(source, target);
  };
  const focus = field => {
    if (!field || !lines.contains(field) || field.disabled) return;
    // A disclosure heading is already visible when its details are closed.
    if (rxTag(field) !== "summary") revealEditorField(field);
    field.focus({preventScroll: true});
    field.scrollIntoView?.({block: "nearest", inline: "nearest"});
  };
  // Cell details are built on demand. Open the referenced cell before looking for its buttons.
  const targets = ref => {
    if (ref.timing) for (const box of body.querySelectorAll(".rx-dose-source")) {
      if (box.rxCell.source !== ref.member || box.rxCell.timing !== ref.timing) continue;
      box.open = true;
      box.ontoggle();
    }
    return [...body.querySelectorAll("button")].filter(button => {
      if (!button.rxViewRef) return false;
      const now = rxViewReference(grid, button.rxViewRef);
      return rxSameReference(now, ref);
    });
  };
  const origin = (key, ref, pressed) => {
    const top = body.scrollTop, found = pressed ? targets(ref) : [], at = found.indexOf(pressed);
    return {label: views.find(([id]) => id === key)[1], heading: body, restore: same => {
      lines.closest(".tabbed-panel").reveal();
      const drug = ref.component && grid.table.contains(ref.component) && ref.component;
      if (drug) setOrigin(drug, drug.inputs.drug_name);
      select(key);
      body.scrollTop = top;
      if (!same) return {heading: body, reason: "処方の版が変わりました。最新の表で対象を確認してください。"};
      // Several views can offer the same target; keep the pressed one while the list is unchanged.
      const matches = targets(ref);
      return {field: at >= 0 && matches.length === found.length ? matches[at] : matches.length === 1 && matches[0] ||
        drug && [...body.querySelectorAll(".rx-view-drug")].find(button => button.rxSource === drug), heading: body};
    }};
  };
  function draw(key) {
    const current = ++turn, visible = grid.changeScope(), rx = grid.displayRx();
    // The table can redraw while saving. Capture edit permission only when a cell opens.
    rx.readSelection = grid.readSelection;
    rxDrawDoseView(body, rx, key, (ref, button) => {
      if (current !== turn || !visible()) return;
      const target = rxViewReference(grid, ref);
      navigation.move(target, origin(key, target, button));
    }, grid.viewContext());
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
    if (!editing) grid.savedComparison?.clear();
    lines.dataset.rxView = key;
    navigation.placeBack();
    bar.show(key);
    body.hidden = editing;
    pages.hidden = !editing;
    if (editing) {
      turn++;
      body.replaceChildren();
      refreshPage();
      if (restore) {
        // focusin fires inside focus(). During a recheck this is not a new choice.
        const field = canReturn() ? back : grid.prepInput || grid.instructionInput;
        if (!form.entryResume.ready()) restoring = field;
        try {focus(field);} finally {restoring = null;}
      }
    } else {
      body.setAttribute("aria-label", views.find(([id]) => id === key)[1] + "・処方全体");
      savedScroll = null;
      body.scrollTop = 0;
      const matches = draw(key);
      if (fromRow) (matches.length === 1 ? matches[0] : body).focus({preventScroll: true});
      matches[0]?.scrollIntoView?.({block: "nearest", inline: "nearest"});
    }
  }
  grid.viewDrug = (key, source, trigger) => {
    if (!grid.table.contains(source)) return;
    if (row !== source || back === source.op || !canReturn()) setOrigin(source, trigger);
    select(key, false, true);
  };
  // Validation, F8 and the final dialog all use revealEditorField.
  lines.revealField = () => {if (!body.hidden) select("order");};
  bar.show("order");
  const reset = () => {
    setOrigin(null, null);
    clearNotice();
    if (!body.hidden) select("order");
  };
  const captureOrigin = () => {
    const saved = position;
    return () => {
      if (saved !== position) return;
      setOrigin(null, null);
      // The reader may already be inspecting the table. Keep its focus and scroll position.
      for (const mark of body.querySelectorAll(".rx-view-mark")) {
        mark.parentNode.removeAttribute("aria-current");
        mark.remove();
      }
    };
  };
  // A hidden tab reports zero offsets. Keep the last visible position without
  // revealing the tab, which can itself change the height and clamp the scroll.
  let savedScroll = null;
  const rememberScroll = () => {
    if (body.hidden || lines.closest(".tabbed-panel").hidden) return;
    const top = body.scrollTop, left = body.scrollLeft;
    savedScroll = {top, left, bottom: top > 0 && body.scrollHeight - body.clientHeight - top < 1};
  };
  body.addEventListener("scroll", rememberScroll);
  const bookmark = () => {
    rememberScroll();
    const scroll = savedScroll;
    const dose = () => body.querySelector(".rx-dose-grid");
    const filter = dose()?.captureFilter();
    return () => {
      if (filter && !dose()?.restoreFilter(filter)) return false;
      if (scroll) {
        body.scrollTop = scroll.bottom ? body.scrollHeight : scroll.top;
        body.scrollLeft = scroll.left;
        rememberScroll();
      }
      return true;
    };
  };
  return {bar, reset, origin, show: select, bookmark, captureOrigin, rememberOrigin, isRestoring: target => target === restoring,
    refresh: () => {if (!body.hidden) draw(lines.dataset.rxView);}};
}

// A previous answer may become stale while the form is covered. Recheck the edition
// independently of the cursor: typing can retire the return point without changing the source.
function rxEntryResume(form, capture, {grid, activeField, focusField, resumePreview, refreshStart} = {}) {
  const guide = el("div", null, "rx-undo-bar rx-entry-return", {hidden: true});
  const status = el("span", "", "", {role: "status"});
  const back = el("button", "編集に戻る", "text-button", {type: "button"});
  const retry = el("button", "もう一度確認", "text-button", {type: "button", hidden: true});
  guide.append(status);
  if (grid) guide.append(back);
  guide.append(retry);
  form.prepend(guide);
  const visible = () => !rxEntryCovered() && rxShown(form);
  // A scan may finish under the shared screen curtain, before this editor existed.
  let point = null, interrupted = rxEntryCovered() ? capture() : null, check = null;
  const clear = () => {
    point = null;
    guide.hidden = true;
    status.textContent = "";
  };
  const held = () => !!(interrupted || check);
  const ready = () => visible() && !held();
  const {wait, approval, interrupt, invalidate} = rxEntryDecisions(ready, () => check?.pending);
  const reset = (owner, replacement) => {
    invalidate();
    check = null;
    clear();
    interrupted = owner ? capture(owner, replacement) : null;
    refreshStart?.();
  };
  const pause = visit => {
    if (form.refreshActorRead?.()) return;
    invalidate();
    clear();
    check = visit.verify ? visit : null;
    refreshStart?.();
    visit.parked = true;
    visit.pending = null;
  };
  const valid = () => point && !rxEntryCovered() && !check && point.canReturn() &&
    (point.verified || point.otherDrug?.()) && form.contains(point.field) &&
    rxShown(point.field) && !point.field.closest("details:not([open])") && !point.field.matches(":disabled");
  // The prescription read can still be pending when the next interruption
  // captures the updated patient. Retire the old cursor as soon as we know.
  const discardStalePosition = (visit, problem) => {
    if (check !== visit) return false;
    const changed = visit.patientChanged();
    if (!changed && !problem) return false;
    point = null;
    if (changed) visit.discardPosition?.();
    return true;
  };
  const finish = (visit, data, decision, reading) => {
    if (check !== visit) return;
    if (!visible() || !visit.canCompare()) return pause(visit);
    // Only the active visit can refresh the choices or decide which draft to keep.
    const editionProblem = visit.editionProblem?.(data);
    const patientProblem = visit.patientProblem?.();
    const problem = editionProblem || patientProblem;
    // A later replacement has its own approval and patient read. This
    // check still governs the retained draft if the replacement fails.
    if (discardStalePosition(visit, problem) && decision.current()) invalidate();
    // A failed patient read keeps the hold, but does not retire a matching prescription.
    if (reading && (editionProblem || !patientProblem)) form.periodCheck?.finish(editionProblem, reading);
    if (problem) {
      visit.pending = null;
      // A retry verifies only what is still in the form, never a discarded proposal.
      if (visit.replacementOwner) check = capture(visit.replacementOwner);
      status.textContent = problem;
      back.hidden = true;
      retry.hidden = guide.hidden = false;
      return;
    }
    check = null;
    // A failed answer check retires approval even when another drug is still editable.
    const verified = visit.resume(data) !== false;
    refreshStart?.();
    if (!verified && decision.current()) invalidate();
    resumePreview?.();
    if (point) point.verified = verified;
    if (!valid()) return clear();
    status.textContent = point.note;
    retry.hidden = true;
    back.hidden = guide.hidden = false;
  };
  const compare = visit => {
    if (!visible() || !visit.canCompare()) return pause(visit);
    visit.parked = false;
    check = visit;
    const decision = approval();
    if (!visit.verify) return finish(visit, null, decision);
    guide.hidden = true;
    visit.pending = wait(() => {
      const reading = visit.verify(() => discardStalePosition(visit));
      form.periodCheck?.start(reading);
      return reading.then(data => finish(visit, data, decision, reading));
    });
    return visit.pending;
  };
  retry.onclick = () => {
    if (check && visible() && !guide.hidden) return compare(check);
  };
  // A split names drugs by their original positions. Only offer a return independent
  // of that answer when the same other drugs are still selected in the same edition.
  const otherDrugReturn = (pending, targets, row) => {
    const split = grid.rpSplit;
    if (!split || !rxProfession()) return;
    const drugs = targets || (row ? [row] : []);
    const changed = new Set(split.days_by_line.map(item => item.position));
    const source = grid.viewSource();
    if (!drugs.length || drugs.some(drug => !source?.lines[drug.loadedPosition - 1] || changed.has(drug.loadedPosition))) return;
    const scope = grid.evidenceScope();
    const saved = drugs.map(drug => ({drug, key: drug.dataset.key, ordinal: drug.loadedPosition, rp: grid.rpOf(drug)}));
    return () => {
      if (grid.rpSplit !== split || !scope()) return false;
      const selected = targets ? pending.rxTargets() : drugs;
      return selected.length === saved.length && saved.every(({drug, key, ordinal, rp}, i) =>
        drug === selected[i] && grid.table.contains(drug) && grid.rpOf(drug) === rp &&
        drug.dataset.key === key && drug.loadedPosition === ordinal && !drug.editingProduct &&
        ["drug_name", "drug_code", "code_system"].every(k => drug.inputs[k].value.trim() === (source.lines[ordinal - 1][k] || "")));
    };
  };
  form.entryVisibility = (hidden, parked = false) => {
    if (!hidden) {
      if (!visible() || !interrupted) return;
      const visit = interrupted;
      interrupted = null;
      return compare(visit);
    }
    interrupt(parked || check);
    if (interrupted) return;
    check = null;
    guide.hidden = true;
    interrupted = capture();
    refreshStart?.();
    if (!grid) return;
    const field = activeField();
    // Skip only the shared screen curtain. A parked form is still hidden.
    if (!field || !rxShown(field, document.documentElement)) return;
    clear();
    const pending = field.closest(".rx-prep-editor") ? grid.prepInput :
      field.closest(".rx-instruction-editor") ? grid.instructionInput :
      field.closest(".rx-med-editor") ? grid.medication.editing : null;
    // The opening row may no longer be selected. Name only the position shared by all current targets.
    const targets = pending?.rxTargets?.();
    const row = targets ? targets[0] : rxDrugForField(field);
    const rp = row ? grid.rpOf(row) : !targets && field.closest(".rx-rp");
    const shared = rp?.number && (!targets || targets.every(drug => grid.rpOf(drug) === rp));
    const index = shared && row && (!targets || targets.length === 1) ? grid.rowsOf(rp).indexOf(row) : -1;
    const position = shared ? `剤${rp.number}` + (index >= 0 ? `・${index + 1}薬目` : "") : "";
    const kind = grid.instructionPanel?.querySelector('[name="ix_kind"]')?.value;
    const label = pending?.rxLabel || (field.closest(".rx-med-editor") ? "薬の変更" : RX_IX_KINDS[kind]?.split("（")[0]);
    const note = [position, pending ? (label || "指示") + "の入力途中（未反映）" :
      form.dataset.unsaved === "true" ? "処方の変更は未保存" : "処方の入力途中"].filter(Boolean).join("　");
    const {canReturn, blurred} = interrupted;
    point = {field, note, canReturn, blurred, otherDrug: otherDrugReturn(pending, targets, row),
      value: field.value, checked: field.checked,
      start: field.selectionStart, end: field.selectionEnd, direction: field.selectionDirection};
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
  const dismissPoint = () => {if (point) clear();};
  for (const type of ["click", "input"]) form.addEventListener(type, dismissPoint);
  return {reset, ready, held, approval, dismissPoint,
    // Choosing again ends the earlier proposal before the next prompt opens.
    // Only the draft actually in the form may still need a return check.
    choosePrevious: () => {
      const visit = interrupted || check;
      if (visit?.replacementOwner) {
        reset(visit.replacementOwner);
        form.entryVisibility(false);
      }
      invalidate();
      // Only the new choice may proceed while the retained source is pending
      // or failed. Saving still requires ready() for the actual draft.
      const held = check && !check.parked ? check : null;
      return () => ready() || Boolean(held && check === held && visible() && held.canCompare());
    },
    // Navigating to another prescription ends the decision even if this tab stays visible.
    park: () => form.entryVisibility(true, true),
    activate: focus => {
      if (interrupted) form.entryVisibility(false);
      else if (check?.parked && visible() && check.canCompare()) compare(check);
      if (focus && check?.pending) {
        // Only a deliberate return from the parked entry may wait for its field.
        const visit = check, {current} = approval();
        const follow = watchActionFocus(document.activeElement, {reading: true, owner: form});
        visit.pending.then(() => {
          if (follow() && ready() && current() && visit.canReturn() && !form.rxComposing) focus();
        });
      }
      return ready();
    },
    changed: event => {
      // The trailing change for text entered before the interruption may
      // arrive as late as the move to the return button. Match the captured field.
      if (event.type === "change" && point && event.target === point.field &&
          point.value === point.field.value && point.checked === point.field.checked) point.blurred();
    }};
}

// The prescription workspace. ``options``: copiedFrom {id, version, issued_on, patient} for a draft from a saved
// prescription; origin {kind, label} for a draft read from elsewhere; doFrom, a source of 前回Do to start with;
// used, the source keys and prescription IDs already saved in this sitting.
function rxForm(patientId, record, onSaved, options = {}) {
  record = rxCheckedTargets(record);
  if (record?.unreadable_targets) return el("p", RX_MISSING_TARGET_NOTICE, "hc-caution", {role: "status"});
  let copiedFrom = options.copiedFrom || null;
  let regularCopy = null, regularOwner = null, retainedStarts = null;
  const form = el("form", null, "rx-form rx-workspace actor-restricted", {noValidate: true});
  form.actorTurn = 0;
  const problems = formProblems(form), message = el("p", null, "state-note", {role: "status"});
  const splitSaveWarning = "照会の回答か訂正元を確認できないため、保存していません。入力は残っています。";
  const warn = text => {message.dataset.tone = "warn"; message.textContent = text;};
  const identity = () => rxPatient(patientId);
  const context = el("div", null, "rx-context");
  const {opened, allergies, patientReady, lastReview} = rxSafetyBand(form, patientId, copiedFrom?.patient, context);
  const period = options.period || {};
  let current = record?.prescription_id && !copiedFrom ? record : null;
  let copySource = copiedFrom ? record : null, selectedSource = null;
  const usedSources = new Set(options.used || []);
  const counter = current || options.origin ? null : rxEntryCounter(form, copiedFrom ? "copy" : "blank");
  // The table reports changes while it is built; the rail listens once it exists.
  let ready = false, temporaryWarning = null;
  const grid = rxGrid(record, {patientId, copied: Boolean(copiedFrom), changed: refreshForm, unmark: problems.unmark, edited: () => {edits++;},
    leave: () => {memo.open = true; focusField(note);}, reviewTarget: () => save,
    message: (text, {untilChange = false} = {}) => {
      message.dataset.tone = "warn";
      message.textContent = text;
      temporaryWarning = untilChange ? text : null;
    }, advance: target => advance(target),
    excludeId: () => current?.prescription_id ?? null});
  form.grid = grid;
  grid.viewSource = () => {
    if (current || !copySource || !copiedFrom) return current || copySource;
    const edition = {patient_id: patientId, prescription_id: copiedFrom.id, version: copiedFrom.version};
    if (Object.keys(edition).some(key => copySource[key] != null && copySource[key] !== edition[key])) return null;
    return {...copySource, ...edition};
  };
  grid.onetimePaused = () => hc.meta?.module_recovery?.pharmacy?.includes("onetime");
  grid.onetime?.start({current, copy: copySource, origin: options.read || options.origin, loaded: true});
  if (current?.onetime) grid.changed();
  grid.viewContext = review => {
    const stage = review ? (current ? "保存前の確認" : "登録前の確認") : "編集中";
    const source = rxPrescriptionEditionLabel(grid.viewSource());
    return rxInstructionLine(stage, source && (current ? "訂正元 " : "写し元 ") + source);
  };
  // A stored breakdown is meaningful only in this editor's original patient and edition.
  grid.portionSource = row => {
    if (hc.patient !== patientId) return null;
    const position = row.loadedPosition;
    if (!Number.isInteger(position) || position < 1) return null;
    const read = form.readOriginal?.(row), source = read ? grid.record : grid.viewSource?.();
    const saved = source?.lines?.[position - 1], dose = saved?.dosage;
    if (!dose || row.line.dosage !== dose || saved.position != null && saved.position !== position ||
        source.patient_id != null && source.patient_id !== patientId ||
        !read && ![source.patient_id, source.prescription_id, source.version].every(n => Number.isSafeInteger(n) && n > 0) ||
        grid.rows().filter(item => item.loadedPosition === position).length !== 1) return null;
    const codes = rxViewPortionCodes(saved, source, position) ?? (read ? source.portion_codes?.[position] : null);
    return {read, saved, codes};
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
  const dateName = options.read ? "交付日" : "処方日";
  const dateLabel = dateName + "（必須）";
  const book = options.read?.source_kind === "techo";
  const issued = rxEnter(control("issued_on", book ? "" : record?.issued_on, dateLabel, {type: "date", required: true}));
  issued.dateName = dateName;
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
    kindNote.textContent = kind.value ? "" : copiedFrom?.requireKind ? "今回の区分を選択" : "未入力は推定扱い";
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
  doButton.append(el("b", "前回Do（全行）"), el("span", "前回の処方を確かめています…", "rx-do-source"));
  const starts = el("div", null, "rx-starts");
  const originalButton = el("button", "原本を開く", "text-button rx-original-open", {type: "button"});
  const original = el("div", null, "rx-original", {id: `rx-original-${++recordControlId}`});
  originalButton.setAttribute("aria-controls", original.id);
  original.hidden = true;
  const band = el("div", null, "rx-recv", {role: "group", "aria-label": "受付"},
    rxLabeled("受付日時（日本時間）", received), rxLabeled("開始日を一括入力", startAll), doButton);
  if (current || copiedFrom || options.origin) doButton.hidden = true;
  if (options.origin) origin.textContent = options.read ? options.origin.label : `${options.origin.label}から作成`;
  if (copiedFrom) origin.textContent = `履歴指定　${copiedFrom.issued_on ? dayLabel(copiedFrom.issued_on) + "の" : ""}処方から作成（第${copiedFrom.version}版）`;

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
  const entrySummary = el("div", null, "rx-entry-summary");
  const transferNotes = el("div", null, "rx-regular-label", {hidden: true});
  const showTransfers = source => {
    const notes = rxWholeTransferNotes(source);
    transferNotes.hidden = !notes.length;
    transferNotes.replaceChildren(...notes.map(text => el("span", text, "hc-caution")));
  };
  if (copiedFrom) showTransfers(copySource);
  const lines = el("div", null, "rx-lines", entrySummary, transferNotes, shortcuts, instructions, original,
    el("div", null, "rx-grid-scroll", grid.table), grid.missing, grid.undoBar);
  grid.history = rxBatchHistory(grid, lines);
  lines.append(grid.history.bar);
  const navigation = rxInputNavigation(form, patientId, () => paging.bookmark(), () => ({
    lines, views, restoreComparison, position, comparisonList,
  }));
  const views = rxEntryViews(form, grid, lines, pages, menu, () => paging.refresh(), navigation);
  const tools = el("div", null, "rx-table-tools", grid.count, views.bar, originalButton, pages);
  const extras = el("div", null, "rx-options", memo,
      el("details", null, "rx-keys hc-quiet", el("summary", "キー操作", "", icon("help")), el("p", RX_KEY_HINTS),
        el("p", "訂正時は薬の「内訳」で保存版と原指示を比較できます。Escで薬に戻ります。"),
        el("p", "今回記載のない薬は、元の処方と残薬調整の記録を確認できます。「元の位置へ」で入力に戻ります。"),
        ...[kind, grid.rps()[0].inputs.form, grid.rows()[0].inputs.potency].map(select => el("p", select.title))));

  // ---- The rail: the next step with the one green button, what will change, and what comes after.
  const editLabel = "保存前に確認";
  const save = el("button", current ? editLabel : "登録前に確認", "button button-primary", {type: "submit"});
  const resend = el("button", "同じ内容で再送", "button button-primary rx-resend", {type: "button", hidden: true});
  const nextText = el("p", "", "rx-next-text hc-caution", {id: `rx-next-text-${++recordControlId}`});
  const outlook = el("section", null, "rx-outlook", {"aria-label": "前回との違い"},
    el("h3", "前回との違い"), el("p", current ? "訂正すると、同じ処方元の前回と比べます。" :
      "必要な欄を入力すると、前回との違いが表示されます。", "hc-quiet"));
  const after = el("div", null, "rx-after");
  const toInputs = el("button", "入力に戻る", "text-button rx-jump", {type: "button"});
  const next = el("section", null, "rx-next", {tabIndex: -1, "aria-label": "処方の登録・保存"},
    el("h2", "次にすること", "sr-only"), nextText, save, resend, message, toInputs, navigation.back, navigation.notice);
  const toReview = el("button", "確認欄へ", "text-button rx-jump", {type: "button"});
  toReview.onclick = () => {stages.select("review"); next.focus({preventScroll: true});};
  toInputs.onclick = () => form.focusEntry();
  band.append(toReview);
  const comparison = el("div", null, "rx-comparison", outlook, grid.instructionComparisonBox);
  grid.savedComparison = rxSavedComparison(grid, comparison, () => current);
  const rail = el("div", null, "rx-rail", extras, comparison, after);
  const nextRegular = rxNextRegularOutlook(form, comparison, captureOutlook, (...args) => inspect(...args), () => retryPreview());
  // Share the live result across stages. Container queries handle resizing without moving focus.
  const placeComparison = stage => {
    if (stage === "lines") lines.parentNode.append(comparison);
    // The period button can move 'after' into the patient band during correction.
    else if (comparison.parentNode !== rail) extras.after(comparison);
    nextRegular.place();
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
  if (initialInstructions?.length || copiedFrom) {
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
    grid.savedComparison.clear();
    placeComparison(stage);
    tools.hidden = stage !== "lines";
    readFocus?.place();
    navigation.placeBack();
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
  // A draft acknowledgement may arrive before or after the registration result.
  form.draftSavedNote = el("span");
  form.draftRestoredNote = el("span");
  const draftNotice = el("span"), draftLimits = el("span");
  form.draftSavedNote.append(draftNotice, draftLimits);
  let busy = false, blocked = false, pending = null, entryPhase = "";
  const refreshStart = () => {
    const jump = current && after.querySelector(".rx-missing-start");
    if (jump) jump.disabled = form.dataset.unsaved === "true" || busy || blocked || !!pending || form.entryResume.held();
  };
  const showState = () => {
    refreshStart();
    let statusCode = current ? (form.dataset.unsaved === "true" ? "unsaved" : "saved") : "unsaved";
    let text = current ? rxPrescriptionEditionLabel(current) +
      (form.dataset.unsaved === "true" ? "・変更は未保存" : "") :
      // A scan keeps its input in this reading only, until it is registered.
      options.read ? "未登録（一時保存なし）" : "未登録";
    if (pending || entryPhase === "unknown") {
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
      text = rxPrescriptionEditionLabel(current) + "・登録済み（履歴更新に失敗）";
    } else if (entryPhase === "conflict") {
      statusCode = "conflict";
      text += "・競合あり";
    } else if (entryPhase === "invalid") {
      statusCode = "invalid";
    }
    form.dataset.rxStatus = statusCode;
    if (state.textContent !== text) state.textContent = text;
    const notice = current || statusCode === "saving" || statusCode === "unknown" ?
      "下書きを一時保存済み" : "一時保存済み（未登録）";
    if (draftNotice.textContent !== notice) draftNotice.textContent = notice;
    if (!ready) return;
    // While the result is open, checking the history comes before any re-entry.
    const limits = ["saving", "unknown"].includes(statusCode) ? "" : leftOut();
    const restored = loaded ? restoredNote(limits) : "";
    if (draftLimits.textContent === limits && form.draftRestoredNote.textContent === restored) return;
    // Both notices can be mounted above the form. Keep the pressed button in place.
    if (press) return void press.done.then(showState);
    if (form.draftRestoredNote.textContent !== restored) form.draftRestoredNote.textContent = restored;
    if (draftLimits.textContent !== limits) draftLimits.textContent = limits;
  };
  showState();
  heading.append(state);
  let position = {}, restorePlace = null;
  const isField = target => ["input", "textarea", "select"].includes(rxTag(target));
  const activeField = () => {
    const target = document.activeElement;
    return form.contains(target) && isField(target) && target !== position.discarded ? target : null;
  };
  const discardField = () => {
    // A view switch can leave the old input focused. A second interruption
    // must not turn that focus into a new choice after the patient changed.
    const target = document.activeElement;
    position = {discarded: form.contains(target) ? target : null};
    restorePlace = null;
  };
  const rememberPosition = event => {
    const {target} = event;
    // A visit moves focus for reading. Only a click or actual edit makes it a new input origin.
    if (views.isRestoring(target) || event.type === "focusin" && navigation.visitingChange()) return;
    // Applying or cancelling a medication change closes its temporary fields.
    // The editor returns focus to the exact change button, even for a duplicate drug.
    const field = isField(target) && !sourcePicker.contains(target) ||
      rxTag(target) === "button" && grid.medication?.targets().includes(target);
    // Clicking or editing the already focused field does not fire another focusin.
    if (event.type !== "focusin" && !(field && target === document.activeElement && rxByStaff(event))) return;
    if (lines.contains(target)) views.rememberOrigin(target);
    if (field) position = {field: target, edition: grid.sameEdition()};
  };
  for (const type of ["focusin", "click", "input"]) form.addEventListener(type, rememberPosition);
  const resumePreview = () => {
    if (!rxCanEnter(patientId)) return;
    if (canResumePreview?.() && !grid.prnMinutesBlocked()) return retryPreview();
    if (previewPaused && canUseRead()) preview();
  };
  form.focusEntry = () => {
    if (!rxShown(form) || document.hidden || document.documentElement?.hidden || !canUseRead()) return;
    if (form.holdEntry()) return;
    // A field from a replaced edition is explained at once: its return check can never pass.
    const replaced = Boolean(position.field) && !position.edition();
    const resumed = resume.activate(replaced ? null : form.focusEntry);
    if (replaced) {
      navigation.explain("処方の版が変わりました。最新の処方内容を確認してください。", heading);
      return;
    }
    if (!resumed || !navigation.ready({resuming: true})) return;
    resumePreview();
    form.fitWorkspace?.();
    const shown = input => reachable(input) && !input.closest?.("details:not([open])");
    const lastField = position.field;
    if (lastField) {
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
  const paging = rxTablePages(form, grid, pages, navigation.placeBack, () => waitForRelease());
  const unreadable = record?.lines?.flatMap((line, i) => line.unreadable_direction ? [i + 1] : []);
  if (unreadable?.length) form.prepend(el("p",
    unreadable.join("・") + "行目の用法を読み取れません。原本で剤形と用法、補足を確認し、同じ剤の分も入力し直してください。", "hc-caution"));

  let read = options.read ? rxReadNotes(form, options.read) : null;
  grid.prepContext = () => ({read, receipt: options.receipt, header: formValues(form, RX_FORM), link: dispensingLink()});
  grid.unresolvedPaperPrep = ({batch = false} = {}) => read?.source.draft.checks.some(c => c.kind === "prep" ||
    c.kind === "instruction_unresolved" && (batch || ["packing", "processing"].includes(c.instruction_kind)));
  grid.paperSource = () => read?.source.draft.source_kind === "rx" ? read.source : null;
  // A parked form remains connected, but belongs to its original scan and operator.
  const canUseRead = () => (!read || !document.documentElement?.hidden && options.canEnterRead?.() !== false) &&
    (!regularCopy || regularOwner() && rxCanEnter(patientId));
  const activeOperator = () => !hc.resident || hc.actor && hc.staff.some(person => person.staff_id === hc.actor && person.active);
  const canWriteEntry = () => hc.enabled && canWriteNonclinical() && activeOperator();
  let staffHold = null;
  const resumeStaffDraft = () => {
    if (!staffHold) return;
    staffHold = null;
    form.refreshDraftAvailability?.();
  };
  const canSend = scope => scope.visible() && canUseRead() && canWriteEntry();
  const canConfirmNew = () => hc.resident && canConfirmClinical() && rxProfession();
  const canSendChoice = (periods, dispensing) =>
    (!periods || canConfirmNew()) && (!dispensing || rxCanConfirmDispensing());
  grid.changeScope = () => {
    const scope = rxWriteScope(form, patientId);
    return () => !busy && !blocked && !pending && canUseRead() && scope.visible();
  };
  // A new reception or a different scan can have the same patient and no saved prescription ID.
  // The review locks the inputs. A read of the already adopted evidence must
  // still match the same reception and edition while that lock is held.
  grid.evidenceScope = () => {
    const reception = () => [received.value, options.receipt?.receipt_id, options.receipt?.version,
      options.read?.read_id, options.read?.source_version, hc.resident, hc.meta?.write_level, rxProfession(), ...rxPatientEdition(patientId)];
    const before = reception(), sameSource = rxEditionScope(grid.viewSource);
    return () => {
      const source = grid.viewSource();
      // Only a draft opened from history can use a voided source. A correction
      // or 前回Do still requires an effective prescription.
      const historyDraft = !current && copiedFrom && !selectedSource;
      return sameSource() && rxCanEnter(patientId) && (!copiedFrom || !!source) &&
        (historyDraft ? rxCanDraftFrom(source) : !source?.voided_at) &&
        [source, copiedFrom?.patient, options.receipt].every(item => item?.patient_id == null || item.patient_id === patientId) &&
        rxEqual(before, reception());
    };
  };
  grid.operationScope = () => {
    const valid = grid.changeScope(), same = grid.evidenceScope();
    return () => valid() && same();
  };
  grid.medication = rxMedicationEditor(grid, patientId, current, kind);
  instructions.append(grid.medication.panel);
  const {dispensingReads} = options;
  let matchButton = null, matched = null;
  const showMatches = data => {
    if (matched === data) return;
    matched = data;
    if (matchButton) matchButton.updateMatches(data);
    else if (data?.matches?.length) {
      matchButton = rxMatchButton(patientId, data, () =>
        !blocked && !busy && !pending && !current && canUseRead() && rxShown(form),
        {sourceVersions: dispensingReads, patientCaution: form.patientCaution});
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
    const fields = applicable?.() || [];
    // A locally blocked retry still needs any unrelated server errors.
    const {issues, order} = checked && !fields?.length ? checked : validate(fields);
    invalidDates = new Set(issues.map(issue => issue.input).filter(invalidDate));
    grid.refreshHeads(issues);
    if (applicable && !fields.length) applicable = null;
    return readFocus.refresh(issues, order, jump);
  };
  const blockedDo = RX_PRN_READ_ONLY + "前回の処方は写していません。履歴で内容を確認してください。";
  const retryDo = "前回の処方は写していません。もう一度「前回Do」を押してください。";
  const refreshNextDo = () => {
    for (const button of after.querySelectorAll(".rx-do-next")) button.disabled = busy || blocked || !rxCanEnter(patientId);
  };
  // The form can stay mounted while the operator loses permission to enter prescriptions.
  const checkDoPermission = () => {
    if (rxCanEnter(patientId)) return true;
    doButton.disabled = true;
    refreshNextDo();
    warn("入力権限がないため、前回の処方は写していません。入力内容はそのままです。");
    const active = document.activeElement;
    if (!document.hidden && rxShown(form) && (active === document.body || (active?.disabled && form.contains(active)))) {
      focusReadingStart(next, form);
    }
    return false;
  };
  // Only refresh the notice that is still on screen. Never replay a copy or a submission.
  grid.prnMinutesChanged = affected => {
    if ((message.textContent === blockedDo || message.textContent === retryDo) && checkDoPermission()) {
      message.textContent = grid.prnMinutes ? retryDo : blockedDo;
    }
    if (!affected) return;
    const inSummary = problems.summary.contains(document.activeElement);
    const remaining = refreshProblems();
    if (remaining === false && entryPhase === "invalid") {
      entryPhase = "";
      showState();
    }
    if (inSummary) focusReadingStart(problems.summary.hidden ? heading : problems.summary, form);
    if (grid.prnMinutes) resumePreview();
  };
  grid.refreshProblems = refreshProblems;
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
  let rowDraft = null, draftWarning = null;
  const reset = guardForm(form, "処方");
  band.dataset.draftAnchor = "true";
  if (!record?.prescription_id) received.dataset.draftClock = "true";
  // Even a header-only draft must wait for the open editor. Its controls
  // are deliberately absent from the persisted field list.
  form.draftRestoreBlock = () => grid.prepInput || grid.instructionInput || grid.medication.editing ?
    "前の下書きがあります。入力中の指示を反映するか「やめる」を選んでから、下書きを確認してください。" : "";
  // Reopening loads the registered instructions and medication changes again.
  // Only a difference from what this entry loaded is lost with the form.
  const instructionDetail = item => {
    if (!item) return "";
    const kind = (RX_IX_KINDS[item.kind] || "追加指示").split("（")[0];
    const origin = {manual: "手入力", corrected: "訂正", prescription: "前の処方", dispensing: "調剤記録"}[item.origin?.kind];
    const rows = grid.instructionRows?.(item, grid.rows().filter(row => row.inputs.drug_name.value.trim())) || [];
    const names = [...new Set(rows.map(row => row.inputs.drug_name.value.trim()).filter(Boolean))];
    const drugs = names.slice(0, 2).join("・") + (names.length > 2 ? "など" : "");
    return [kind, origin, drugs, item.timings?.length && rxTimings(item.timings)].filter(Boolean).join("　");
  };
  const instructionData = () => {
    const rows = grid.rows().filter(row => row.inputs.drug_name.value.trim());
    const references = [];
    const collected = grid.collectInstructions?.(references) || [];
    const items = collected.map(({origin, targets, ...item}, index) => {
      const serialized = [item, targets.map(({scope, number}) =>
        [scope, scope === "line" ? rows[number - 1]?.dataset.key : number])];
      const source = references[index];
      return {type: "追加指示", label: "追加指示", detail: instructionDetail(source), identity: source,
        item: source, instruction: source, serialized, signature: JSON.stringify(serialized)};
    });
    return {items, serialized: JSON.stringify([items.map(entry => entry.serialized),
      grid.instructions?.map(item => Boolean(item._needsReconfirm))])};
  };
  const outsideDraft = () => {
    const instructions = instructionData();
    const medication = grid.medication.reviewEntries();
    return {
      instructions: instructions.serialized,
      instructionItems: instructions.items,
      medication: medication.serialized,
      medicationItems: medication.items,
    };
  };
  let loaded = null;
  const reviewKey = entry => entry.identity ?? entry.item;
  const changedReviewItems = (before, after) => {
    const keyed = new Map(), signatures = new Map(), unmatched = new Set();
    before.forEach((entry, index) => {
      unmatched.add(index);
      const key = reviewKey(entry);
      if (key != null && !keyed.has(key)) keyed.set(key, index);
      if (!signatures.has(entry.signature)) signatures.set(entry.signature, []);
      signatures.get(entry.signature).push(index);
    });
    const changed = [];
    for (const currentItem of after) {
      let index, key = reviewKey(currentItem);
      if (key != null && keyed.has(key) && unmatched.has(keyed.get(key))) index = keyed.get(key);
      if (index == null) index = (signatures.get(currentItem.signature) || []).find(i => unmatched.has(i));
      if (index == null) changed.push({...currentItem, added: true});
      else {
        unmatched.delete(index);
        if (before[index].signature !== currentItem.signature) changed.push({...currentItem, changed: true});
      }
    }
    for (const index of unmatched) {
      changed.push({...before[index], item: null, instruction: null, target: null, removed: true});
    }
    return changed;
  };
  const outsideReviewItems = () => {
    if (["saving", "unknown"].includes(form.dataset.rxStatus)) return [];
    if (!loaded) {
      const link = options.read && !current && linkage?.reviewState?.();
      return link ? [{type: "調剤資料", ...link, reviewIndex: 0}] : [];
    }
    const now = outsideDraft();
    const items = [];
    items.push(...grid.onetime?.reviewEntries?.() || []);
    for (const row of grid.rows()) items.push(...row.residualReview?.() || []);
    if (defaults?.hasApplied()) {
      items.push({type: "いつもの調剤方法", label: "いつもの調剤方法の反映分",
        detail: defaults.review || "患者既定の調剤方法", target: () => defaults.undoTarget?.()});
    }
    if (carry?.request()) {
      items.push({type: "前回からの調剤方法", label: "前回から入れた調剤方法",
        detail: "調剤方法と開始日の自動分", target: () => carry.undoTarget?.()});
    }
    if (!current || now.instructions !== loaded.instructions) {
      const changed = current ? changedReviewItems(loaded.instructionItems, now.instructionItems) : now.instructionItems;
      for (const item of changed) {
        items.push({...item, detail: [item.detail, item.removed && "対象は外されています",
          item.changed && current && "登録済みの内容に戻ります"].filter(Boolean).join("　")});
      }
    }
    if (!current || now.medication !== loaded.medication) {
      const changed = current ? changedReviewItems(loaded.medicationItems, now.medicationItems) : now.medicationItems;
      for (const item of changed) {
        items.push({...item, detail: [item.detail, item.removed && "対象は外されています",
          item.changed && current && "登録済みの内容に戻ります"].filter(Boolean).join("　")});
      }
    }
    const link = !current && linkage?.reviewState?.();
    if (link) items.push({type: "調剤資料", ...link});
    return items.map((item, index) => ({...item, type: item.type || item.label, reviewIndex: index}));
  };
  const outsideSummary = items => {
    const priority = ["追加指示", "薬ごとの変更", "「今回だけ」", "いつもの調剤方法", "前回からの調剤方法", "調剤資料", "交付試算", "照会後の日数案"];
    const types = [...new Set(items.map(item => item.type))].sort((a, b) => priority.indexOf(a) - priority.indexOf(b));
    return types.length === 1 ? types[0] + items.length + "項目" : types[0] + "など" + items.length + "項目";
  };
  const leftOut = () => {
    if (options.read && !current) return "";
    const items = outsideReviewItems();
    return [items.length && "　一時保存の対象外　" + outsideSummary(items) + "。開き直すと入れ直しが必要。",
      carry?.removed(values) && "　開き直して「定期（前回の続き）」を選ぶと、外した一包化・包外が再び入ることがあります。"].filter(Boolean).join("");
  };
  const activateOutsideItem = item => {
    if (!form.isConnected) return false;
    if (item.instruction && grid.instructions.includes(item.instruction) &&
        navigation.move({item: item.instruction, kind: "instructions"})) return true;
    const target = item.target?.();
    if (!target?.isConnected || target.disabled) return false;
    if (item.residual) return navigation.move({input: target});
    if (item.openTarget) {
      target.click();
      if (!grid.medication.editing) return false;
    } else focusField(target, {preventScroll: true});
    target.scrollIntoView?.({block: "nearest", inline: "nearest"});
    return true;
  };
  form.leaveReview = () => {
    const items = outsideReviewItems();
    if (!items.length) return null;
    let chosen = null;
    const list = el("ul", null, "rx-leave-review", {"aria-label": "一時保存の対象外"});
    for (const item of items) {
      const text = [item.label, item.detail].filter(Boolean).join("　");
      const choice = el("button", text, "text-button rx-leave-review-choice", {type: "button", onclick: () => {
        chosen = item;
        choice.closest("dialog")?.close();
      }});
      list.append(el("li", null, "", choice));
    }
    const summary = outsideSummary(items);
    return {
      summary,
      fields: [],
      controls: [el("p", "一時保存の対象外　" + summary, "rx-leave-review-summary"), list],
      activate: () => {
        const item = chosen || (items.length === 1 ? items[0] : null);
        return item ? activateOutsideItem(item) : false;
      },
      fallback: () => {
        focusField(heading, {preventScroll: true});
        return true;
      },
    };
  };
  const restoredNote = limits => {
    const intro = "一時保存した項目を復元しました。";
    const review = "原本から再確認してください。";
    if (!current) return intro +
      "いつもの調剤方法の反映分、「今回だけ」の指定、追加指示と薬剤師の確認は下書きに含まれません。薬ごとの変更も対象外です。" + review;
    const excluded = "「今回だけ」の指定、追加指示と薬剤師の確認、薬ごとの変更は下書きに含まれません。";
    if (limits) return intro + excluded + "下書きに含まれない変更は未保存のまま残っています。" + review;
    return intro + excluded +
      (current.onetime ? `「今回だけ」の印は登録済みの第${current.version}版の内容です。` : "") +
      (current.instructions?.length || current.medication_changes?.length ?
        `表示中の追加指示と薬ごとの変更は、登録済みの第${current.version}版の内容です。` : "") + review;
  };
  const bindPrescription = () => {
    // The scan owns all unsaved documents in memory. Only a confirmed record
    // can later use the normal correction draft path.
    if (read) return;
    loaded = outsideDraft();
    showState();
    if (!draftsEnabled && hc.editorDrafts !== false && !draftWarning) {
      draftWarning = el("p", "この端末では一時保存できません。画面を閉じると入力が失われます。開き直したときは原本から再確認してください。",
        "hc-caution", {role: "status"});
      form.prepend(draftWarning);
    }
    if (draftsEnabled && !rowDraft) rowDraft = rxDraftRows(form, grid);
    bindEditorDraft(form, ["prescription", patientId, opened?.version ?? null,
      ...(current ? ["edit", current.prescription_id, current.version] : ["create", copiedFrom?.id ?? null,
        copiedFrom?.version ?? null, options.receipt?.receipt_id ?? null, options.receipt?.version ?? null,
        options.origin?.kind ?? "manual", regularCopy?.revision ?? null])], undefined, () => !staffHold && canWriteEntry());
  };
  bindPrescription();
  // ---- Unsaved: a field changed, the rows changed (a drug taken out, moved or split: no field shows it), or a draft
  // never saved. One decision, made after the field comparison, so a field typed back never hides the rest.
  let draft = Boolean(copiedFrom || options.origin), baseline = null, edits = 0;
  const comparisonScope = () => {
    const allowed = grid.changeScope(), source = current || copySource;
    const {prescription_id, version} = source || {};
    const {receipt_id, version: receiptVersion} = options.receipt || {};
    const patient = ledgerPatient(patientId), patientVersion = patient?.version, level = hc.meta?.write_level;
    const resident = hc.resident;
    return () => allowed() && hc.enabled && resident === hc.resident && (!resident || hc.actor) && canWriteNonclinical() &&
      level && level === hc.meta?.write_level &&
      hc.patient === patientId && patient && patient === ledgerPatient(patientId) && patient.version === patientVersion &&
      (current || copySource) === source && source?.prescription_id === prescription_id && source?.version === version &&
      (!source?.patient_id || source.patient_id === patientId) && !source?.voided_at &&
      options.receipt?.receipt_id === receipt_id && options.receipt?.version === receiptVersion;
  };
  let previewTimer = null, previewTurn = 0, previewPaused = false, canResumePreview = null;
  // A late preview can move a row between pointerdown and click. This guard
  // lasts for the gesture only, including a release outside the form.
  let press = null;
  const waitForRelease = async () => {while (press) await press.done;};
  form.addEventListener("pointerdown", event => {
    if (event.isPrimary === false || event.button !== 0 || !globalThis.AbortController) return;
    press?.finish();
    const {pointerId} = event, controller = new AbortController();
    const options = {capture: true, signal: controller.signal};
    const held = {};
    // Blurring a composing field can scroll it into view before mouseup,
    // moving the evidence link away from the pointer. Leave focus in the
    // editor until a real click passes the link's ownership checks.
    const jump = form.rxComposing && event.target?.closest("button");
    if (jump?.closest(".rx-evidence-status")) {
      held.jump = jump;
      event.preventDefault();
    }
    held.done = new Promise(resolve => {
      held.finish = () => {
        controller.abort();
        if (press === held) press = null;
        resolve();
      };
    });
    press = held;
    const release = e => {
      if (e.pointerId != null && e.pointerId !== pointerId) return;
      if (e.type === "pointercancel") held.finish();
      else setTimeout(held.finish, e.type === "pointerup" && e.pointerType === "touch" ? 400 : 0);
    };
    for (const type of ["pointerup", "pointercancel", "click"]) document.addEventListener(type, release, options);
    // A press on a different field blurs the previous input before mouseup.
    globalThis.addEventListener?.("blur", held.finish, {signal: controller.signal});
  });
  let checking = null, interruptions = 0, doReading = null, returningPatient = null;
  // A previous prescription can start loading before this form is first visible.
  let openingPrevious = Boolean(options.doFrom);
  // List reads (including retries) and the replacement prompt precede the
  // detail read. Cancelling either cannot cancel a patient check on return.
  const preparePrevious = async (scope, start) => {
    openingPrevious = scope;
    try {return await start();}
    finally {if (openingPrevious === scope) openingPrevious = null;}
  };
  let refusal = null;
  let sources = [], retrySources = false, sourceOmitted = false;
  const entryOwner = () => {
    const scope = rxWriteScope(form, patientId);
    const {receipt_id, version: receiptVersion} = options.receipt || {};
    const patient = ledgerPatient(patientId), patientVersion = patient?.version;
    return () => canSend(scope) && hc.meta?.write_level &&
      hc.patient === patientId && patient && ledgerPatient(patientId)?.patient_id === patientId &&
      (!read || patient === ledgerPatient(patientId) && patient.version === patientVersion) &&
      options.receipt?.receipt_id === receipt_id && options.receipt?.version === receiptVersion;
  };
  let manualReference;
  const clearManualReference = () => {
    if (!manualReference) return;
    const {trigger} = manualReference;
    trigger.removeAttribute("aria-haspopup");
    trigger.hidden = true;
    trigger.textContent = "服用開始日（まとめて）へ";
    manualReference = null;
  };
  // Only the same draft and operator may compare the pre-interruption source keys.
  let lastMissing, interruptedMissing;
  const resume = rxEntryResume(form, (previousOwner, replacement) => {
    if (lastMissing && !previousOwner && !replacement) interruptedMissing = lastMissing;
    const source = current, copy = copiedFrom, choice = replacement?.choice || (current ? null : selectedSource);
    const version = current?.version ?? copy?.version;
    const id = choice?.prescription_id ?? current?.prescription_id ?? copy?.id;
    const stage = form.dataset.stage, reviewing = entryPhase === "reviewing";
    const patientReview = lastReview();
    const patientChanged = () => !rxEqual(patientReview, form.reviewPatient());
    // Selecting a field again during the check counts even if it is the same node.
    const savedPosition = position, discardView = views.captureOrigin();
    const discardPosition = () => {
      // A new entry may have been parked before its first patient read finished.
      if (!patientReview) return;
      if (savedPosition === position) discardField();
      discardView();
    };
    let revision = edits;
    const suggestion = starts.querySelector(".rx-start-manual");
    if (suggestion) suggestion.hidden = suggestion.disabled = true;
    clearManualReference();
    // Retire the shared read too: the first comparison after unlock needs a fresh response.
    checking = null;
    interruptions++;
    grid.readCarry?.withdrawOffer();
    nextRegular.clear();
    grid.scheduleImpact?.clear();
    grid.savedComparison.clear();
    grid.splitEvidence?.pause();
    for (const row of grid.rows()) row.pauseEvidence?.();
    // A pending copy cannot bring a clinical response across an interruption,
    // even if the patient was read before the source finished loading.
    const pendingCopy = openingPrevious || doReading || returningPatient;
    const checkPatient = Boolean(source || copy || replacement || reviewing || pendingCopy || staffHold ||
      previousOwner && !form.reviewPatient());
    if (!previousOwner && pendingCopy) {
      allergies.clear();
      returningPatient = null;
    }
    if (ready) {
      matchButton?.dismissMatches();
      showMatches(null);
    }
    for (const rp of grid.rps()) rp.pausePeriod();
    if (ready && !blocked && !pending) {
      read?.duplicate(null);
      drawComparison(null);
      outlook.replaceChildren(el("h3", "前回との違い"), el("p", "処方を確認してから比較を更新します。", "hc-quiet"));
    }
    previewTurn++;
    previewPaused = true;
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = null;
    const owner = previousOwner || entryOwner();
    // The lock covers every write until its receipt or refusal has been handled.
    // Only a pre-submit review can resume before the lock is released.
    const canCompare = () => owner() &&
      source === current && copy === copiedFrom && version === (current?.version ?? copiedFrom?.version) &&
      !blocked && !pending && (!busy || reviewing && entryPhase === "reviewing");
    // A returned draft needs a fresh clinical read even when another tab
    // changed only the allergy record and the local heading did not change.
    // A pending proposal may arrive after the earlier draft's return check.
    // Only a clinical read that survived that return can cover the proposal.
    const needsPatient = () => checkPatient && !refusal;
    let evidenceReady = true;
    const verify = async patientRead => {
      const turn = interruptions;
      // Wait for the same visible, writable form before restarting the discarded reads.
      if (staffHold?.reloadSources) {
        staffHold.reloadSources = false;
        reloadActorSources();
      }
      const signal = globalThis.AbortSignal?.timeout?.(15000);
      const prescription = id && (choice ? readSources(id, signal) :
        source && dispensingReads ? rxPrescriptionDetail(patientId, id, (path, params) => api(path, params, {signal})) :
        api("hc/pharmacy/prescriptions", {patient: patientId, id}, {signal})).catch(() => null);
      const regularRead = replacement?.terms
        ? rxReadRegular(patientId, replacement.terms.issued_on, replacement.terms.used,
            replacement.terms.on, replacement.terms.through).catch(() => null)
        : replacement?.checkHeadings ? regular?.sync().catch(() => null) : null;
      if (needsPatient() && !(previousOwner && !source && form.reviewPatient())) {
        // The return can start before the proposed source arrives. Its clinical
        // read covers both drafts of the same patient until another interruption.
        const read = returningPatient ??= form.reloadPatient(() => returningPatient === read && owner() && !rxEntryCovered(), signal);
        await read;
        if (returningPatient === read) {
          returningPatient = null;
          patientRead();
        }
      }
      const data = await prescription;
      if (source && grid.rpSplit && turn === interruptions && canCompare() && form.reviewPatient() &&
          !rxEditionProblem(data, patientId, id, version)) {
        evidenceReady = await grid.splitEvidence?.compare(false) === true;
      }
      return regularRead ? {data, regulars: await regularRead} : data;
    };
    // Only an edition already in the form can block saving. Check a proposed
    // replacement just as on first selection, using the newly read rows.
    return {canCompare, patientChanged, discardPosition, replacementOwner: replacement && owner,
      verify: id || checkPatient ? verify : null,
      editionProblem: data => {
        if (!id || replacement) return;
        const problem = rxEditionProblem(data, patientId, id, version, {choice, copySource: copy && copySource, copying: !source,
          refresh: choice && (staffHold || refusal?.active()) ? refreshSources : null});
        if (problem && Array.isArray(data?.items)) grid.resumeResidualTrials?.(true);
        if (problem || !source || !dispensingReads || !form.reviewPatient()) return problem;
        const latest = data.items[0];
        if (!dispensingReads.observePrescription(latest)) return "処方と調剤資料を照合できません。処方履歴を更新してください。";
        // Unlinking can remove the book from this prescription without returning its new edition.
        const links = latest.three_layer?.dispensing_sources || [];
        if (comparedBooks?.some(old => !links.some(book => book.read_source_id === old.read_source_id))) comparisonFailed();
      },
      patientProblem: () => {
        if (!needsPatient() || form.reviewPatient()) return;
        // Retire only the proposal that was waiting for this patient check.
        finishPreviousRead(pendingCopy);
        return "患者情報を確認できません。入力は残っています。";
      },
      blurred: () => {if (revision === edits) revision++;},
      resume: result => {
        const useRegular = Boolean(replacement?.terms || replacement?.checkHeadings);
        const data = useRegular ? result?.data : result;
        const regulars = useRegular ? result?.regulars : null;
        resumeStaffDraft();
        if (replacement?.unchanged()) {
          const selected = checkPrevious(data, choice, replacement.requireOnly, {
            terms: replacement.terms, regulars, checkHeadings: replacement.checkHeadings,
            explicitWhole: replacement.explicitWhole, replacement: replacement.replacement,
            scope: replacement.scope, active: replacement.active,
          });
          showSources();
          if (selected) return applyPrevious(selected);
        }
        // If the draft still contains an earlier copy, verify its own source.
        if (replacement && copy) {
          clearResume(owner);
          resume.activate();
          return;
        }
        // A refusal can arrive on either side of the return. This check has
        // already verified the edition, so no second prescription read is needed.
        if (refusal?.active()) patientConflict(refusal.periodLabel);
        refusal = null;
        for (const rp of grid.rps()) rp.resumePeriod();
        grid.resumeResidualTrials?.();
        if (suggestion && starts.contains(suggestion)) suggestion.hidden = suggestion.disabled = false;
        return evidenceReady;
      },
      canReturn: () => canCompare() && !patientChanged() && !busy && revision === edits && stage === form.dataset.stage};
  }, {grid, activeField, focusField, resumePreview, refreshStart});
  grid.instructionSelectionInput = event => {
    rememberPosition(event);
    resume.dismissPoint();
  };
  const clearResume = (owner, replacement) => {
    nextRegular.clear();
    grid.scheduleImpact?.clear();
    grid.splitEvidence?.clear();
    navigation.clear();
    readFocus.reset();
    applicable = null;
    comparisonReturn = reviewReturn = null;
    refusal = null;
    resume.reset(owner, replacement);
    discardField();
  };
  // Follow the whole operation, including the list that starts a copy. The old
  // edition may have finished its own return check before the new one arrives.
  const beginEdition = (available = resume.ready) => {
    const started = interruptions, active = available(), owner = entryOwner();
    return incoming => {
      const uninterrupted = active && started === interruptions && available() && owner();
      // Never install an implicit choice before checking that it is still the only one.
      const replacement = !uninterrupted && (incoming?.replacing || incoming?.requireOnly) ? incoming : null;
      if (incoming && !replacement) applyPrevious(incoming);
      clearResume(uninterrupted ? null : owner, replacement);
      if (incoming && uninterrupted) resumeStaffDraft();
      if (!busy) resume.activate();
      return uninterrupted;
    };
  };
  const deferConflict = (error, active, periodLabel = null) => {
    if (!resume.ready() && error.code === "version_conflict") {
      form.invalidatePatient();
      refusal = {active, periodLabel};
    }
  };
  // Keep the focused control visible even when its context cannot fit at high zoom.
  const showTogether = (context, field) => {
    context.scrollIntoView?.({block: "nearest", inline: "nearest"});
    field.scrollIntoView?.({block: "nearest", inline: "nearest"});
  };
  const evidenceHead = input => {
    const rp = grid.rpOf(input);
    return rp?.inputs.days === input ? rp.head : null;
  };
  form.entryResume = {...resume, beginEdition, deferConflict,
    refreshEvidence: navigation.refreshOrigin,
    toEvidence: (input, button, drugName, valid) => {
      if (press?.jump === button && form.rxComposing) button.focus({preventScroll: true});
      if (!form.contains(button) || !resume.ready() || !valid()) return;
      // Keep the return link with the Rp identity, above the fields and
      // independent of how many lines the other actions wrap onto.
      const actions = evidenceHead(input);
      // Only the checked source row identifies the drug. A days field can
      // belong to several drugs, and the open instruction can name another.
      const visit = () => {
        const name = el("strong", drugName, "rx-evidence-drug rx-batch-caption", {id: "rx-evidence-" + ++recordControlId});
        actions.querySelector(".rx-rp-head-meta").after(name);
        input.setAttribute("aria-describedby", [input.getAttribute("aria-describedby"), name.id].filter(Boolean).join(" "));
        return () => {
          name.remove();
          const other = (input.getAttribute("aria-describedby") || "").split(" ").filter(id => id && id !== name.id);
          if (other.length) input.setAttribute("aria-describedby", other.join(" "));
          else input.removeAttribute("aria-describedby");
        };
      };
      const restore = same => ({field: same && button, heading: message,
        afterFocus: () => showTogether(button.closest(".rx-evidence-status"), button)});
      if (actions && navigation.move({input}, {label: "照合結果", heading: message, actions, restore, valid, visit}) &&
          actions.contains(navigation.back)) showTogether(actions, input);
    }};
  form.usageSearchScope = () => rxWriteScope(form, patientId).visible;
  form.drugSearchScope = () => {
    const scope = rxWriteScope(form, patientId), version = edits;
    return () => scope.visible() && edits === version;
  };
  const snapshot = (input = values()) => JSON.stringify([input, grid.rpSplit, grid.onetime?.request(),
    grid.defaultPrep?.request(), read?.terms(), dispensingLink(), grid.medication.canSubmit()]);
  grid.canSplit = () => current && !grid.rpSplit && !rxBatchPendingInput(grid) && !grid.medication.editing &&
    !grid.hasIncompleteInput() && snapshot() === baseline;
  const markUnsaved = () => {
    if (!ready) return;
    if (!draft && form.dataset.unsaved === "true") return showState();
    const label = draft ? "作成中の処方" : baseline !== null && snapshot() !== baseline ? "処方" : "";
    if (!label) return showState();
    trackEditor(form, true, label);
    form.dataset.unsaved = "true";
    showState();
  };
  // Trial inputs never change the prescription or trigger a draft write.
  grid.residualEdited = () => {
    if (!ready || !form.isConnected || pending || entryPhase === "saving") return;
    reset.compare();
    markUnsaved();
  };
  const saved = () => {draft = false; reset(); baseline = snapshot(); showState();};
  for (const type of ["input", "change"]) form.addEventListener(type, event => {
    if (event.draftRestored) grid.draftRestored = true;
    if (rxByStaff(event)) {
      resume.changed(event);
      edits++;
    }
    markUnsaved();
  });
  form.holdEntry = () => {
    if (entryPhase !== "saving" && !pending && (!busy || current)) return false;
    focusReadingStart(next);
    return true;
  };
  const held = () => grid.rows().filter(row => row.review && !row.review.done).length;
  const refreshNext = () => {
    const count = held();
    nextText.textContent = blocked && !pending ? read ?
      "「やめる」で閉じると、今回読み取った未保存の処方と手直しがすべて消えます。" :
      "入力はこの画面に残しています。ここからは再登録できません。" :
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
    refreshNextDo();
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
  grid.scheduleImpact = rxScheduleImpact(form, captureSchedule);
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
    resume: () => {refreshProblems(); resumePreview();},
  });
  const openFinder = rxBatchNavigator(form, patientId, navigation, readFocus,
    (trigger, operation) => batchDays.begin(trigger, operation), (trigger, operation) => batchStarts.choose(trigger, operation));
  const findButton = el("button", "探す", "text-button rx-page-find", {type: "button", "aria-haspopup": "dialog",
    onclick: () => openFinder(findButton)});
  pages.prepend(findButton);

  // ---- The outlook: the difference from the prescription a save would be compared with (design 3.15).
  let activeReview = null;
  const linkage = !current && !copiedFrom && !options.dispensingLink
    ? rxDispensingChoice(patientId, options.read, dispensingReads, issued, () => {changed(true); showState();}) : null;
  if (linkage) (read ? context : sheet).append(linkage.container);
  // A saved day count can remain visible while an edit awaits its first preview.
  let comparedBooks = current?.three_layer?.dispensing_sources;
  let comparisonList = {}, comparisonReturn = null, reviewReturn = null;
  // A correction has no picker. Its comparison depends on the editions returned by the server.
  function retireComparison(books) {
    if (!current || !dispensingReads?.superseded(books)) return false;
    previewTurn++;
    comparisonFailed();
    outlookFailed("調剤資料が更新されました。もう一度計算して、最新の内容を確認してください。");
    activeReview?.invalidate();
    return true;
  }
  form.refreshDispensing = restored => {
    nextRegular.clear();
    grid.scheduleImpact?.clear();
    grid.savedComparison.clear();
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
      ...rxSavedRowLinks(current, copySource, positions), ...grid.medication.collect()};
    if (regularCopy) base.regular_copy = {...regularCopy, positions};
    const instructions = grid.collectInstructions?.() || [];
    if (instructions.length || grid.hasSavedInstructions?.() || regularCopy && copySource.instructions?.length ||
        rxHasPrnMinutes(grid.viewSource()?.instructions)) {
      base.instructions = instructions;
    }
    return base;
  };
  const asRequest = ({input, defaultsUsed}) => {
    const recovery = grid.onetime?.recoveryProblem();
    if (recovery) throw new Error(recovery);
    if (rxHasPrnMinutes(input.instructions) || rxHasPrnMinutes(grid.viewSource()?.instructions)) {
      if (!grid.prnMinutes) throw new Error(RX_PRN_READ_ONLY);
      input = {...input, prn_interval_minutes: true};
    }
    const packaging = grid.onetime?.request();
    if (current) return {id: current.prescription_id, expected_version: current.version, values: input, ...packaging,
      ...(grid.rpSplit && {rp_split: grid.rpSplit}),
      ...(hc.actor ? {actor: hc.actor} : {})};
    const link = dispensingLink();
    return {
      values: {...input, patient_id: patientId, ...(copiedFrom ? {copied_from: copiedFrom.id} : {})},
      ...packaging, ...defaultsUsed, ...read?.terms(),
      ...(copiedFrom ? {expected_source_version: copiedFrom.version} : {}),
      ...(selectedSource ? {expected_previous_key: rxDoSourceKey(selectedSource)} : {}),
      ...(link ? {dispensing_link: link} : {}),
    };
  };
  // A text field can fire change on blur after its input has already been compared.
  // Bind the links to the submitted values, rows and edition, not the event count.
  let periodGeneration = 1, adopted = null, startsRemoved = false;
  const regularNotice = el("span", "", "hc-quiet", {role: "status"});
  const startOptions = el("div", null, "rx-starts");
  // Keep the comparison after a date edit, but never reuse permission to fill a date.
  let startBasis = null;
  const courseKey = input => snapshot({...input, lines: input.lines.map(({started_on, ended_on, ...line}) => line)});
  const daysBetween = (from, to) => (Date.parse(to) - Date.parse(from)) / 86400000;
  const refreshStartBasis = () => {
    if (manualReference && !manualReference.current()) clearManualReference();
    if (!startBasis) return;
    const {dates, current, key, applied} = startBasis;
    const input = values();
    const valid = !startsRemoved && current() && key === courseKey(input);
    if (!valid || applied !== snapshot(input)) startOptions.replaceChildren();
    for (const [rp, next] of dates) {
      const start = rp.inputs.started_on.value;
      const entered = valid && rxCarryDay(start);
      const gap = entered ? daysBetween(next, start) : 0;
      const before = entered ? daysBetween(start, issued.value) : 0;
      rp.showStartDifference([gap > 0 && "空白" + gap + "日", gap < 0 && "重複" + -gap + "日",
        before > 0 && "処方日より" + before + "日前", (gap || before > 0) && "原本で確認"].filter(Boolean).join("　"));
    }
    if (!valid) startBasis = null;
  };
  const startGroups = el("div", null, "rx-starts");
  const toggleStarts = el("button", "開始日の自動分を外す", "text-button", {type: "button", hidden: true,
    onclick: () => {
      if (toggleStarts.disabled || !starts.contains(toggleStarts) || form.refreshActorRead() ||
          !resume.ready() || !grid.operationScope()() || !adopted && !startsRemoved) return;
      startsRemoved = !startsRemoved;
      if (!startsRemoved) carry?.restoreDates();
      toggleStarts.textContent = startsRemoved ? "前回の続きに戻す" : "開始日の自動分を外す";
      changed();
      if (!startsRemoved) focusField(issued);
    }});
  const resetStarts = (withdraw = false) => {
    if (withdraw) {
      startsRemoved = true;
      retireStarts();
      refreshStartBasis();
    }
    startsRemoved = false;
    toggleStarts.hidden = true;
    toggleStarts.textContent = "開始日の自動分を外す";
    regularNotice.textContent = "";
  };
  // An empty period can be protected by clearing just the end. Send that
  // protection for every line so the server groups only the remaining RPs.
  const periodOrigin = rp => {
    if (rp.periodOrigin !== "unknown_draft" || rp.inputs.started_on.value || rp.inputs.ended_on.value) return rp.periodOrigin;
    const [, , endCleared] = rp.draftDates();
    return endCleared ? "cleared" : "unknown_draft";
  };
  const canFill = rp => {
    const {started_on, ended_on} = rp.inputs;
    return periodOrigin(rp) === "unknown_draft" && !started_on.value && !ended_on.value &&
      !invalidDate(started_on) && !invalidDate(ended_on);
  };
  const offerStart = (rp, choice, unchanged) => {
    const next = choice.reference_started_on;
    const label = "剤" + rp.number + "　前回" + choice.previous_ended_on + "まで";
    const message = choice.start_choices ? label + "　" + next + "は処方日より" + choice.before_issued_diff + "日前。原本で確認" :
      "剤" + rp.number + "　前回終了の翌日 " + next + " は処方日 " + issued.value + " の" +
      choice.before_issued_diff + "日前です。原本で開始日を確認してください。";
    const box = el("div", null, "rx-starts", el("span", message, "hc-quiet", {role: "status"}));
    for (const option of choice.start_choices ?? [{label: "開始日欄へ"}]) {
      const button = el("button", option.label, "text-button", {type: "button", "aria-label": "剤" + rp.number + " " + option.label,
        onclick: () => {
          if (button.disabled || !starts.contains(button) || form.refreshActorRead() || !canWriteEntry() ||
              !resume.ready() || !grid.operationScope()() || !unchanged() || !canFill(rp)) return;
          const field = rp.inputs.started_on;
          if (option.kind === "from_previous_next_day") {
            grid.usedStartReference = true;
            field.value = next;
            field.dispatchEvent(Object.assign(new Event("input", {bubbles: true}), {rxPreviousStart: true}));
          }
          revealEditorField(field);
          field.focus();
        }});
      box.append(button);
    }
    startOptions.append(box);
  };
  const canCompareStarts = ({input, periods}) => !current && !read && !regularCopy && selectedSource &&
    periods && !startsRemoved && !dispensingLink() && input.prescription_kind === "regular" && input.issued_on;
  const wantsStarts = submission => canCompareStarts(submission) && !adopted &&
    submission.submitted.sent.some(({rp, row}) => row.loadedPosition && rp.inputs.form.value === "1" && canFill(rp));
  const retireStarts = () => {
    if (!selectedSource && !adopted || !startsRemoved && adopted?.matches()) return;
    if (!adopted && !grid.rps().some(rp => rp.periodOrigin === "auto")) return;
    if (adopted && !startsRemoved && !selectedSource && grid.rps().some(rp => rp.periodOrigin === "auto")) {
      carry?.restoreDates();
    }
    adopted = null;
    startGroups.replaceChildren();
    toggleStarts.hidden = !startsRemoved;
    regularNotice.textContent = "";
    for (const rp of grid.rps()) if (rp.previousEnd || rp.periodOrigin === "auto") rp.retireRegularStart();
    grid.refreshInstructionReview?.();
  };
  const carryRoute = () => {
    if (current || copiedFrom || !canUseRead() || blocked) return null;
    const link = dispensingLink();
    if (link && (!read || options.read?.source_kind !== "techo" || !link.read_id ||
        link.read_id !== options.read.read_id)) return null;
    if (!read) return options.read || options.origin ? null : "manual";
    return {rx: "paper_qr", techo: "techo_qr"}[options.read?.source_kind];
  };
  const captureSubmission = input => {
    const before = snapshot(input), submitted = rxSubmittedPositions(grid);
    const positions = rxReadPositions(form, () => formValues(form, RX_FORM), rxEqual, submitted);
    const rows = submitted.sent.map(item => item.row);
    const patient = !current && form.reviewPatient();
    const origins = () => submitted.sent.map(({rp}) => ({origin: periodOrigin(rp) || "unknown_draft"}));
    const periods = patient && hc.actor ? {
      actor: hc.actor, expected_patient_version: patient.expected_patient_version, period_origins: origins(),
      ...(adopted && {carryover: adopted.carryover}),
      ...(carry?.request(adopted) && {read_carryover: carry.request(adopted)}),
      period_context: {generation: periodGeneration + edits + interruptions, auto_used: !!grid.usedStartReference},
    } : null;
    const defaultsUsed = grid.defaultPrep?.request();
    return {input, before, submitted, positions, rows, periods, defaultsUsed, matches: () => submitted.sameRows() && before === snapshot() &&
      (!periods || rxEqual(periods.period_origins, origins()) && periods.period_context.auto_used === !!grid.usedStartReference)};
  };
  // Project an edit against the submitted draft without touching the form, its history or the
  // usual comparison. Only an explicitly entered end is fixed; a calculated end follows the edit.
  function captureSchedule() {
    const scope = rxWriteScope(form, patientId), valid = grid.operationScope(), turn = interruptions;
    const patient = form.reviewPatient();
    const allowed = () => valid() && turn === interruptions && canSend(scope) && scope.writable() &&
      resume.ready() && !form.rxComposing && !linkage?.problem() && rxEqual(patient, form.reviewPatient());
    if (!allowed()) return null;
    const submission = captureSubmission(values()), {submitted} = submission;
    const normalized = input => ({...input, lines: input.lines.map((line, i) =>
      ({...line, ended_on: submitted.sent[i].rp.enteredEnd()}))});
    const input = normalized(submission.input), key = snapshot(input);
    return {
      sent: submitted.sent, lines: input.lines,
      current: () => allowed() && submitted.sameRows() && key === snapshot(normalized(values())),
      async read(lines, schedule_preview) {
        const result = await inspect({...submission, input: {...input, lines}}, {schedule_preview});
        return result.schedule_preview;
      },
    };
  }
  function captureOutlook(reviewed) {
    if (!reviewed && (busy || form.rxComposing || rxProblems(form).length)) return null;
    const submission = reviewed || captureSubmission(values());
    const scope = rxWriteScope(form, patientId), edition = rxEditionScope(grid.viewSource);
    const patient = form.reviewPatient();
    return {submission, current: () => patient && rxEqual(patient, form.reviewPatient()) && canSend(scope) &&
      scope.writable() && edition() && !grid.viewSource()?.voided_at && resume.ready() && !blocked && !pending &&
      !linkage?.problem() && submission.matches()};
  }
  // The comparison and confirmation can overlap. Only share in-flight checks for the
  // very same draft, never a past approval, and never a write.
  const requestPreview = async (body, scope, positions) => {
    const copy = body.values.regular_copy;
    let candidate;
    if (copy) {
      // The reception choices and the review must describe the very same lookup.
      const before = snapshot(), source = selectedSource;
      const data = await regular.sync();
      if (!scope.current() || !canUseRead() || before !== snapshot() || !data) {
        throw new Error("服用開始日に写せる定期薬を確認できません。「受付・処方元」で照会結果を確認してください。");
      }
      candidate = data.items.find(item => sameDoSource(item, source));
      if (!candidate || !rxEqual(candidate.positions, source.positions) ||
          data.on === copy.on && data.through === copy.through && candidate.revision !== copy.revision) {
        throw Object.assign(new Error("写せる定期薬が変わりました。「受付・処方元」で開始日と対象の薬を確認し、選び直してください。"),
          {positions, fields: ["regular_copy.positions"], regularChanged: true});
      }
      body.values.regular_copy = {...copy, on: data.on, through: data.through, revision: candidate.revision};
    }
    const response = await csrfPost("api/hc/pharmacy/prescription.preview", body, hc.csrf);
    return candidate ? {...response, candidate} : response;
  };
  const packetViewer = () => hc.resident && rxProfession() ? hc.actor : null;
  const inspect = (submission, selected = {}) => {
    const {input, positions, periods} = submission;
    const body = {...asRequest(submission), ...periods, ...selected};
    if (body.entry_summary && packetViewer() && !body.rp_split_preview && !body.review_carryover) {
      body.packet_references = true;
    }
    if (input.prescription_kind === "regular") {
      const days = input.lines.map(row => row.started_on || input.issued_on).sort();
      // 訂正では保存済みの版を照合し、後続の受付で使った行を混ぜない。
      body.regular_references = input.regular_copy ? {} : {on: days[0], through: days.at(-1), ...(!current && {used: regularUsed()})};
    }
    // The optional read projection changes neither the digest nor the registration.
    const key = JSON.stringify([edits, {...body, entry_summary: undefined}]);
    if (checking?.key === key && checking.scope.current() && checking.scope.writable()) return checking.result;
    // Reading an optional explanation must not replace the ordinary review or consume its conflict.
    const optional = selected.next_regular_outlook || selected.schedule_preview;
    const request = optional ? null : dispensingReads?.beginRequest(body);
    const scope = rxWriteScope(form, patientId), started = interruptions;
    const result = requestPreview(body, scope, positions).then(async ({ok, data, status, candidate}) => {
      const link = body.dispensing_link;
      if (started !== interruptions) {
        // The queue still owns the read ID. It may have expired while another draft was open.
        if (!ok && body.read && !optional) options.onReadState?.(data?.error, {interrupted: true});
        throw new Error("画面を開き直したため、もう一度処方を確認してください。");
      }
      if (!ok) {
        const reason = status === 413 ? "処方の入力が上限を超えています。メモや補足の長さを確認してください。" :
          HC_ERRORS[data?.error] || "処方の内容を確認できません。";
        const error = Object.assign(new Error(reason), {code: data?.error, status, positions,
          fields: Array.isArray(data?.fields) ? data.fields : []});
        error.dispensingChanged = await request?.confirmedChange(error);
        throw error;
      }
      const proposal = link && !Object.hasOwn(link, "pairs");
      const digestMatches = proposal ? data?.digest === null : typeof data?.digest === "string" && /^[a-f0-9]{64}$/.test(data.digest);
      // The server checks the applied defaults only after the dispensing rows have been paired.
      if (body.prep_default && (!digestMatches ||
          (proposal ? Object.hasOwn(data, "prep_default") : !rxEqual(data.prep_default, body.prep_default)))) {
        throw Object.assign(new Error("いつもの調剤方法を照合できません。"), {fields: ["prep_default"], positions});
      }
      if (current && data && ("period_confirmation_kept" in data || "carryover_invalidated" in data) &&
          (typeof data.period_confirmation_kept !== "boolean" || typeof data.carryover_invalidated !== "boolean" ||
           data.period_confirmation_kept && data.carryover_invalidated ||
           !current.period_confirmed_at && (data.period_confirmation_kept || data.carryover_invalidated))) {
        throw new Error("訂正後の服用期間の確認状態を取得できません。処方を送信していません。");
      }
      if (!rxSameHeader(data?.header, input, patientId) ||
          !rxEqual(data.regular_copy, body.values.regular_copy) ||
          (data.regular_references && !rxRegularMatches(data.regular_references, body, patientId)) ||
          !digestMatches ||
          (link && !rxCheckedDispensing(data.dispensing_link, link, rxEqual)) ||
          (input.paper_origin && !rxEqual(input.paper_origin, rxPaperValues(data.paper_origin))) ||
          (body.read && !read?.matchesDate(data.header, body)) ||
          !rxEqual(data.prep_groups, input.prep_groups) || !rxEqual(data.mixes, input.mixes) ||
          !rxSameInstructions(data.instructions, rxReviewInstruction(input.instructions)) ||
          !rxSameInstructions(data.medication_changes, input.medication_changes) ||
          !rxSameInstructions(data.medication_withdrawals, input.medication_withdrawals) ||
          !Array.isArray(data.lines) || data.lines.length !== input.lines.length ||
          !Array.isArray(data.unverified_products) || data.unverified_products.some(index =>
            !Number.isInteger(index) || index < 1 || index > input.lines.length) ||
          data.lines.some((line, i) => !rxSamePrescriptionLine(line, input.lines[i]))) {
        throw new Error("確認結果が入力と一致しません。処方を送信していません。");
      }
      return candidate ? {...data, regularSource: candidate} : data;
    }).finally(() => {
      request?.finish();
      if (checking?.result === result) checking = null;
    });
    if (!optional) checking = {key, result, scope};
    return result;
  };
  // A position only identifies a line inside this preview. Never widen a partial
  // decision to the other drugs sharing its dates, or to rows added after Do.
  const startPlan = ({submitted, input}, result, eligible, previous = null) => {
    const {lines, carryover} = result;
    const invalid = () => {throw new Error("前回の期間を照合できません。処方元と開始日を確認してください。");};
    if (!Array.isArray(lines) || lines.length !== submitted.sent.length ||
        lines.some((item, i) => item?.position !== i + 1 || item.rp_no !== input.lines[i].rp_no ||
          !["auto_initial", "reference_only", "excluded"].includes(item.decision) || !Array.isArray(item.reasons))) invalid();
    if (carryover !== null && (!Array.isArray(carryover?.targets) || carryover.patient_id !== patientId ||
        carryover.prescription_id !== (previous?.prescription_id ?? copiedFrom?.id) ||
        carryover.version !== (previous?.version ?? copiedFrom?.version) ||
        !carryover.source_key || !previous && carryover.source_key !== rxDoSourceKey(selectedSource))) invalid();
    const matches = new Map(), positions = new Set(), targets = [], groups = new Map(), notes = [];
    for (const item of carryover?.targets || []) {
      const n = item?.target?.number, row = submitted.sent[n - 1]?.row;
      if (!Number.isInteger(n) || !row || positions.has(n) || item.target.scope !== "line" ||
          item.source?.scope !== "line" || !Number.isInteger(item.source.number) ||
          !rxEqual(item.fields, ["started_on", "ended_on"]) || !rxEqual(item.manual, []) ||
          !rxCarryDay(item.on) || !rxCarryDay(item.through) || item.through < item.on) invalid();
      positions.add(n);
      if (lines[n - 1].decision === "auto_initial" && !lines[n - 1].reasons.length &&
          (previous ? previous.positions.get(n) : row.loadedPosition) === item.source.number &&
          rxCarryDay(lines[n - 1].previous_ended_on) && shiftDay(lines[n - 1].previous_ended_on, 1) === item.on &&
          item.on >= input.issued_on && shiftDay(item.on, input.lines[n - 1].days - 1) === item.through) matches.set(row, item);
    }
    const choices = new Map();
    for (const line of lines) {
      const {row} = submitted.sent[line.position - 1], next = line.reference_started_on;
      const original = copySource?.lines[row.loadedPosition - 1];
      if (line.decision !== "reference_only" || !rxCarryDay(next) || !rxCarryDay(line.previous_ended_on) ||
          !rxCarryDay(input.issued_on) || next >= input.issued_on || shiftDay(line.previous_ended_on, 1) !== next ||
          !line.reasons.includes("issued_on_after_next_day") ||
          !line.reasons.every(reason => ["issued_on_after_next_day", "period_conflict", "shared_period"].includes(reason)) ||
          line.before_issued_diff !== daysBetween(next, input.issued_on)) continue;
      if (previous?.manual && previous.positions.has(line.position) && line.start_choices === undefined) {
        choices.set(row, line);
        continue;
      }
      if (original?.ended_on !== line.previous_ended_on || !copySource.period_confirmed_at || !copySource.period_confirmed_by ||
          copySource.voided_at || line.paper_source_check_required !== true ||
          !rxEqual(line.start_choices, [{kind: "from_previous_next_day", label: "前回終了翌日から", started_on: next},
            {kind: "specify_start_date", label: "開始日を指定", started_on: null}])) continue;
      choices.set(row, line);
    }
    const accepted = [], references = [];
    for (const {rp, rows, continueStart} of batchStarts.continuation(row => matches.has(row) || choices.has(row))) {
      if (!eligible(rp)) continue;
      const members = rows.filter(row => row.inputs.drug_name.value.trim());
      const items = members.map(row => matches.get(row)), first = items[0];
      const choice = choices.get(members[0]);
      if (continueStart.eligible && choice && members.every(row =>
          choices.get(row)?.reference_started_on === choice.reference_started_on)) {
        references.push({rp, choice, next: choice.reference_started_on});
        continue;
      }
      if (!continueStart.eligible || !first || !items.every(item => item?.on === first.on && item.through === first.through)) {
        for (const line of lines.filter(line => line.rp_no === rp.number)) {
          const reason = line.reasons.includes("paper_schedule_untranscribed") ? "紙の原文で服用日を確認" :
            line.decision === "reference_only" && copySource?.period_confirmed_at && rxCarryDay(line.reference_started_on) ?
              "参考 " + line.reference_started_on + "から。原本で確認" : "";
          if (reason) notes.push("剤" + rp.number + " " + input.lines[line.position - 1].drug_name + "　" + reason);
        }
        continue;
      }
      accepted.push({rp, first});
      references.push({rp, next: first.on});
      targets.push(...items);
      const group = groups.get(first.on) || {count: 0, drugs: 0};
      group.count++;
      group.drugs += items.length;
      groups.set(first.on, group);
    }
    return {accepted, references, targets, groups, notes};
  };
  const startScope = submitted => {
    const owner = rxWriteScope(form, patientId), turn = interruptions, source = copySource;
    const current = () => turn === interruptions && owner.current() && owner.writable() && submitted.sameRows() &&
      source === copySource && source?.version === copiedFrom?.version && source?.prescription_id === copiedFrom?.id;
    return current;
  };
  // A date only selects a preview. Check all its RPs against the same submitted
  // rows, even the ones which are not in the currently displayed group.
  const manualPlan = ({submitted, input}, result) => {
    const source = result?.unconfirmed;
    if (!source || !copySource || copySource.period_confirmed_at || copySource.voided_at || result.carryover !== null ||
        source.reference_prescription_id !== copiedFrom?.id || source.reference_previous_version !== copiedFrom?.version ||
        !source.unconfirmed_reason || !Array.isArray(source.eligible_rps) || !Array.isArray(source.excluded_rps) ||
        source.initial_filled_count !== 0 || !rxEqual(source.preselected_rp_nos, []) ||
        source.initial_confirm_periods !== false || source.confirm_periods !== false) return;
    const {reference_previous_ended_on: end, reference_end_groups: groups, eligible_rps, excluded_rps} = source;
    if (groups !== undefined && (!Array.isArray(groups) || groups.length < 2)) return;
    const members = new Map(), candidates = new Set(), eligible = new Set();
    submitted.sent.forEach(({rp}, i) => {
      if (!members.has(rp.number)) members.set(rp.number, []);
      members.get(rp.number).push(i + 1);
    });
    // Groups describe every selectable RP. Only eligible_rps authorizes the displayed subset.
    const dates = new Map();
    let previousDay = "";
    for (const group of groups || []) {
      if (!rxCarryDay(group?.ended_on) || group.ended_on <= previousDay ||
          !Array.isArray(group.rp_nos) || !group.rp_nos.length ||
          !rxEqual(group.positions, group.rp_nos.flatMap(n => members.get(n) || []))) return;
      previousDay = group.ended_on;
      for (const n of group.rp_nos) {
        if (!members.has(n) || dates.has(n)) return;
        dates.set(n, group.ended_on);
      }
    }
    for (const item of [...eligible_rps, ...excluded_rps]) {
      const positions = members.get(item?.rp_no);
      if (!positions || !rxEqual(positions, item.positions)) return;
      members.delete(item.rp_no);
      const day = groups ? dates.get(item.rp_no) : end;
      const {rp} = submitted.sent[positions[0] - 1];
      if (excluded_rps.includes(item)) {
        if (!Array.isArray(item.reasons)) return;
        if (!groups || !day) continue;
        if (day === end || !rxEqual(item.reasons, ["different_previous_end"])) return;
      } else {
        if (day !== end || item.selected !== false || item.previous_prescription_id !== copiedFrom.id ||
            item.previous_version !== copiedFrom.version || item.previous_ended_on !== end ||
            !positions.every(n => item.days === input.lines[n - 1].days)) return;
        eligible.add(rp);
      }
      if (!rxCarryDay(day) || !canFill(rp) || rp.inputs.form.value !== "1" || !positions.every(n => {
        const {row} = submitted.sent[n - 1], record = copySource.lines[row.loadedPosition - 1];
        const line = result.lines[n - 1];
        // An end date alone is a manual reference, never a continuation basis.
        const endOnly = record?.started_on === null && line.previous_ended_on === null;
        return line.decision !== "auto_initial" && !line.start_choices && record?.ended_on === day &&
          (endOnly || line.previous_ended_on === day) && !input.lines[n - 1].started_on && !input.lines[n - 1].ended_on;
      })) return;
      candidates.add(rp);
    }
    if (members.size || !candidates.size || (end === null ? eligible.size : !eligible.size)) return;
    return {source, eligible, candidates};
  };
  const offerManualReference = (submission, {regular_starts: result, digest}) => {
    const trigger = starts.querySelector(".rx-start-manual");
    if (!trigger || !result?.unconfirmed || copySource?.period_confirmed_at) return;
    trigger.hidden = true;
    const plan = manualPlan(submission, result);
    if (!plan) return;
    const {source, candidates} = plan, groups = source.reference_end_groups;
    const owns = startScope(submission.submitted), evidence = grid.evidenceScope(), generation = edits + periodGeneration;
    const current = () => generation === edits + periodGeneration && owns() && evidence() && submission.matches() &&
      starts.contains(trigger) && [...candidates].every(canFill) && !startsRemoved && !copySource.period_confirmed_at;
    if (!current()) return;
    const active = () => manualReference?.current === current && current() && resume.ready() && canWriteEntry() && !form.rxComposing;
    const refresh = async day => {
      if (!active() || groups && !groups.some(group => group.ended_on === day)) return;
      const data = await inspect(submission, {regular_starts: true, ...(groups && {reference_ended_on: day})});
      await waitForRelease();
      const latest = data.regular_starts;
      if (!active() || data.digest !== digest || data.period_review?.can_register !== true ||
          latest?.unconfirmed?.reference_previous_ended_on !== day ||
          !rxEqual(latest.unconfirmed.reference_end_groups, groups) ||
          !groups && !rxEqual(latest.unconfirmed.eligible_rps, source.eligible_rps)) return;
      startPlan(submission, latest, canFill);
      return manualPlan(submission, latest);
    };
    trigger.hidden = false;
    trigger.textContent = "開始日を指定（未確定・定期" + candidates.size + "剤）";
    trigger.setAttribute("aria-haspopup", "dialog");
    manualReference = {trigger, current, open: () => batchStarts.reference(trigger, plan, active, field => {
      revealEditorField(field);
      field.focus();
    }, refresh)};
  };
  const applyStarts = (submission, result, previous = null) => {
    const {submitted, input} = submission;
    if (!result) {
      regularNotice.textContent = "前回の続きは未取得です。開始日は個別に指定できます。";
      return false;
    }
    const {lines, carryover} = result;
    const {accepted, references, targets, groups, notes} = startPlan(submission, result, canFill, previous);
    for (const {rp, first} of accepted) rp.applyRegularStart(first, lines[first.target.number - 1].previous_ended_on);
    regularNotice.textContent = [targets.length && "前回から（期間未確定）", ...notes].filter(Boolean).join("　");
    if (targets.length) {
      grid.usedStartReference = true;
      grid.refreshInstructionReview?.();
    }
    if (previous) {
      startOptions.replaceChildren();
      if (targets.length || references.length) starts.replaceChildren(regularNotice, startOptions, startGroups, toggleStarts);
    }
    // 同じ照合で先に反映した包装も、参考日を表示した時点の入力に含める。
    const current = startScope(submitted), key = courseKey(previous ? values() : input);
    const applied = snapshot();
    const dates = startBasis?.current() && startBasis.key === key ? startBasis.dates : new Map();
    for (const {rp, choice, next} of references) {
      dates.set(rp, next);
      if (choice) offerStart(rp, choice, () => current() && applied === snapshot());
    }
    startBasis = dates.size ? {dates, current, key, applied} : null;
    if (!targets.length) return false;
    // 手入力・読取りでは、別の剤で本人が入力した日付は renew で再照合する。
    // 採用した期間の編集や明細の変更は、従来どおり自動入力を失効させる。
    const automatic = new Set(targets.map(item => item.target.number));
    const adoptedKey = () => {
      if (!previous) return snapshot();
      const draft = values();
      return snapshot({...draft, lines: draft.lines.map((line, i) => automatic.has(i + 1) ?
        line : {...line, started_on: null, ended_on: null})});
    };
    let adoptedAt = adoptedKey();
    adopted = {carryover: {...carryover, targets},
      keepDates: () => {if (previous && current()) adoptedAt = adoptedKey();},
      matches: () => current() && adoptedAt === adoptedKey() &&
      accepted.every(({rp}) => rp.periodOrigin === "auto" && rp.carry().endDerived)};
    const basis = adopted;
    startGroups.replaceChildren(...Array.from(groups, ([date, {count, drugs}]) => {
      const label = date + "開始 " + count + "剤" + drugs + "薬";
      const current = () => basis === adopted && basis.matches() && resume.ready();
      const button = el("button", label, "text-button", {type: "button", "aria-label": label + "の開始日を変更",
        "aria-haspopup": "dialog", onclick: () => {
          if (current()) batchStarts.changeGroup(button, date, current);
        }});
      return button;
    }));
    toggleStarts.hidden = false;
    changed();
    return true;
  };
  // A course edit invalidates the comparison even for a retyped suggestion.
  // Probe blank periods for display only, preserving the actual origin for saving.
  const explicitStart = rp => ["manual", "manual_retype_auto", "batch_reference"].includes(rp.periodOrigin);
  const compareExplicitStarts = async (submission, active) => {
    const {input, periods, submitted} = submission;
    if (!canCompareStarts(submission) || copySource?.voided_at || !copySource?.period_confirmed_at || !copySource.period_confirmed_by ||
        copySource.version !== copiedFrom.version || copySource.prescription_id !== copiedFrom.id) return;
    const explicit = new Set();
    for (const {rp, row} of submitted.sent) {
      const end = copySource.lines[row.loadedPosition - 1]?.ended_on;
      if (explicitStart(rp) && rp.inputs.form.value === "1" && rxCarryDay(rp.inputs.started_on.value) &&
          !startBasis?.dates.has(rp) && rxCarryDay(end)) explicit.add(rp);
    }
    if (!explicit.size) return;
    const project = (items, blank) => items.map((item, i) => explicit.has(submitted.sent[i].rp) ? {...item, ...blank} : item);
    const probe = {...submission, input: {...input, lines: project(input.lines, {started_on: null, ended_on: null})},
      periods: {...periods, period_origins: project(periods.period_origins, {origin: "unknown_draft"})}};
    const current = startScope(submitted), generation = edits;
    const valid = () => active() && current() && generation === edits && !form.rxComposing && submission.matches();
    let plan;
    try {
      const data = await inspect(probe, {regular_starts: true});
      await waitForRelease();
      if (!valid() || !data.regular_starts || data.period_review?.can_register !== true) return;
      plan = startPlan(probe, data.regular_starts, rp => explicit.has(rp));
    } catch {
      await waitForRelease();
      if (valid() && !regularNotice.textContent) regularNotice.textContent = "前回の終了日との差を取得できません。";
      return;
    }
    const dates = startBasis?.dates || new Map();
    for (const {rp, next} of plan.references) dates.set(rp, next);
    if (!dates.size) return;
    startBasis = {dates, current, key: courseKey(input), applied: submission.before};
    refreshStartBasis();
  };
  const inspectEntry = async (submission, active) => {
    const generation = edits, scope = rxWriteScope(form, patientId);
    const valid = () => generation === edits && !form.rxComposing && scope.current() && scope.writable() && active();
    // Both proposal and regular previews can change the rows under a held pointer.
    const inspectReady = async (...args) => {
      try {return await inspect(...args);}
      finally {await waitForRelease();}
    };
    if (!wantsStarts(submission)) {
      if (carry) await carry.renew(submission, inspectReady, valid);
      if (!valid() || !submission.matches()) throw new Error("入力が変わりました。もう一度確認してください。");
      const data = await inspectReady(submission, {entry_summary: true});
      if (valid() && submission.matches()) adopted?.changedStarts?.remove();
      const carried = carry && await carry.compare(submission, data, inspectReady, valid, startsRemoved || adopted ? null : applyStarts);
      showState();
      if (carried) return null;
      return data;
    }
    clearManualReference();
    startOptions.replaceChildren();
    if (startBasis) {
      for (const rp of startBasis.dates.keys()) if (canFill(rp)) startBasis.dates.delete(rp);
    }
    const data = await inspectReady(submission, {regular_starts: true, entry_summary: true});
    if (!valid() || !submission.matches() || !wantsStarts(submission)) throw new Error("入力が変わりました。もう一度確認してください。");
    if (data.regular_starts && (data.period_review?.can_register !== true || data.digest === null)) {
      regularNotice.textContent = "服用期間を照合できないため、前回の開始日は保留しています。";
      return data;
    }
    if (applyStarts(submission, data.regular_starts)) return null;
    offerManualReference(submission, data);
    return data;
  };
  const restoreComparison = (stage, view, restoreView) => {
    if (view && view !== "order") {
      stages.select("lines");
      views.show(view);
      // Restore the filter and scroll before the review tab hides the table.
      if (restoreView && !restoreView()) return false;
    }
    stages.select(stage);
    // Resizing or zooming can hide the side column. The review tab owns the same list.
    if (stage === "lines" && outlook.getClientRects && !outlook.getClientRects().length) stages.select("review");
    return true;
  };
  const comparisonPosition = ({row, edition, sameEdition}) => {
    const valid = sameEdition() && comparisonList.edition === edition;
    const link = valid && comparisonList.links?.get(row);
    return {field: link, heading: outlook.querySelector("h3") || outlook,
      reason: !valid ? "比較する処方か資料の版が変わりました。最新の内容を確認してください。" :
        !form.contains(row) ? "修正した薬は今回の処方から外れています。" :
        link ? "この薬の差は解消し、現在の絞り込みには表示されません。" : "最新の比較結果を確認してください。"};
  };
  const comparisonParts = (data, {rows, matches}, {reviewing = false, standalone = standaloneMarks(data),
    missing = data.zero_dispense && rxUnlistedReview(data.zero_dispense, data.entry_summary?.change_navigation?.zero_dispense)} = {}) => {
    const source = grid.viewSource();
    const copy = !current && copiedFrom && source ? {...source, issued_on: copiedFrom.issued_on,
      label: selectedSource ? "前回Doの写し元" : "写し元の処方"} : null;
    const turn = previewTurn, allowed = grid.changeScope(), level = hc.meta?.write_level;
    const edition = JSON.stringify([data.previous?.prescription_id, data.previous?.version,
      data.zero_dispense?.status, data.zero_dispense?.revision,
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
    const parts = rxPrescriptionComparison(data, {reviewing, copy, missing, kinds: RX_KINDS, defaults: !current && defaults?.review,
      standalone, current, loadedPositions: current && rows.map(row => row.loadedPosition), list: comparisonList, sources: rows,
      changeNavigation: !reviewing && ((entries, restoreFilter) => navigation.changes.buttons("previous_diff", entries, {
        edition, restoreFilter, heading: () => outlook.querySelector("h3") || outlook,
        current: () => turn === previewTurn && comparisonList.edition === edition && matches(),
      })),
      available, jump: index => {
        const row = rows[index], stage = form.dataset.stage, view = lines.dataset.rxView;
        if (!row || row.inputs.drug_name.value.trim() !== data.lines[index].drug_name) return false;
        const position = {row, edition, sameEdition: grid.sameEdition()};
        return navigation.move({row}, {label: "前回との差", heading: outlook, restore: same => {
          restoreComparison(stage, stage === "lines" && view);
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
    if (missing) {
      const text = rxUnlistedStatus(missing);
      if (missing.items.length || missing.held.length) {
        const details = el("details", null, "rx-entry-reasons", el("summary", text, "text-button rx-review-jump"));
        for (const entry of missing.items) details.append(...rxUnlistedEvidence(entry));
        details.append(...rxUnlistedHeld(missing.held));
        parts.push(details);
      } else if (text) parts.push(el("p", text, "hc-quiet"));
    }
    return parts;
  };
  const standaloneMarks = data => {
    const summary = data.entry_summary, result = [], items = data.standalone_preparation_comparison?.items;
    if (!items?.length || summary?.status !== "ready" || summary.disabled || !summary.dispensing?.show_comparison) return result;
    const ordinals = rxEntryPositions(data.lines);
    for (const bucket of ["dispensing_changed", "dispensing_uncomparable"]) {
      const refs = summary.references?.[bucket];
      if (!Array.isArray(refs)) continue;
      for (const ref of refs) {
        const position = ordinals.get(ref?.position), line = data.lines[position - 1];
        if (!line || !Number.isSafeInteger(position) || ref.bucket !== bucket || ref.drug_name !== line.drug_name ||
            ref.rp_no !== line.rp_no || !Array.isArray(ref.basis_kinds)) continue;
        for (const [kind, label] of [["one_pack", "一包化"], ["mixing", "混合"]]) {
          // A group or an extra instruction can share the basis code. Only the
          // standalone comparison establishes whether the mark itself changed.
          if (!ref.basis_kinds.includes(kind) && !ref.basis_kinds.includes(kind + "_uncomparable")) continue;
          const item = items.find(item => item.kind === kind &&
            item.current_positions?.length === 1 && item.current_positions[0] === position);
          if (!item) continue;
          const uncertain = !rxEntryMarkMatches(data, {...ref, position}, item);
          const change = uncertain ? "比較不能" : item.after ? "前回なし → 今回あり" : "前回あり → 今回なし";
          result.push({position, text: label + "の印　" + change, uncertain});
        }
      }
    }
    return result;
  };
  const priorPackets = (data, {sources, timing, period}, paired) => {
    const records = data.entry_summary.packet_references;
    if (!packetViewer() || !Array.isArray(records) || !sources?.length) return [];
    const active = (id, slot) => sources.some(ref => {
      if (id !== ref.reference_id) return false;
      // Keep a shared instruction on this stop. Only a one-to-one move
      // establishes a different prior time without guessing.
      const before = ref.before_timings;
      if (!before?.length || before.includes(timing)) return slot === timing;
      return before.length === 1 && ref.timings.length === 1 && slot === before[0];
    });
    const notes = [], byId = new Map();
    // The service returns one observation even when it covers several drugs.
    // Never pick a version if the same observation is reported twice.
    if (paired) for (const row of records) {
      const id = row?.observation_id;
      if (Number.isSafeInteger(id) && id > 0) byId.set(id, byId.has(id) ? null : row);
    }
    for (const record of byId.values()) {
      const {reference_ids: ids, observation_id: id, observation_version: version,
        timing: slot, starts_on: first, ends_on: last} = record || {};
      if (!Array.isArray(ids) || !Object.hasOwn(RX_TIMINGS, slot) || !ids.some(key => active(key, slot)) ||
          !Number.isSafeInteger(version) || version < 1 ||
          !rxCarryDay(first) || !rxCarryDay(last) || first > last ||
          period?.starts_on && last < period.starts_on || period?.ends_on && first > period.ends_on) continue;
      notes.push({timing: RX_TIMINGS[slot], first, last, id, version});
    }
    return notes.length ? notes : ["旧包のセット　未確認"];
  };
  const entryBasis = (data, target, standalone) => {
    const ref = target.info;
    const {position, source, bucket} = ref, marks = data.marks;
    const line = data.lines[position - 1];
    const methods = rxPrepDetails({...line, drug_code: null, comment: ""}, position, data);
    const notes = [];
    const {sameSource, paired, applies} = rxEntryTarget(data, ref);
    if (bucket === "new_only") notes.push("前回の対応行なし");
    else if (bucket === "dispensing_uncomparable") notes.push("前回の方法と照合できません");
    else if (sameSource) notes.push("前回　" + data.previous.issued_on + "　" + source.position + "行目");
    for (const mark of standalone) notes.push(mark.text);
    const exclusion = paired && line.pack_exclusion === "" && marks?.lines.find(mark =>
      mark.state === "changed" && mark.position === position && mark.previous_position === source.position)
      ?.fields.find(field => field.key === "pack_exclusion" && field.after === "（空）" && field.before && field.before !== "（空）");
    if (exclusion) notes.push("包外　前回 " + exclusion.before + " → 今回 指定なし");
    let priorOnly = false;
    for (const entry of data.instruction_comparison?.items || []) {
      if (entry.status === "same" || !applies(entry.current_positions, entry.previous_positions)) continue;
      const item = rxEntryInstruction(data, entry);
      if (item && ["packing", "processing", "mixing", "topical_mix", "powder_liquid_mix", "injection_mix"].includes(entry.kind)) {
        methods.push(rxInstructionLine("追加指示" + entry.current_number, rxInstructionSummary(item, data)));
      }
      const {kind, status, axes, interval, where} = rxPriorInstructionLabel(entry);
      const previous = !entry.current_positions?.length;
      notes.push(rxInstructionLine(previous && where, kind, status + axes, interval, previous && "今回の指示に対応する行なし"));
      priorOnly ||= previous;
    }
    if (marks) {
      const start = marks.lines.length + marks.missing.length;
      [...marks.groups, ...marks.mixes].forEach((mark, i) => {
        const text = data.differences?.[start + i];
        if (!text || !applies(mark.positions, mark.previous_positions)) return;
        if (mark.positions.length) notes.push(text);
        else {
          priorOnly = true;
          notes.push(rxInstructionLine(text, mark.state === "missing" ? "今回の処方に記載なし" : "対応未確定"));
        }
      });
    }
    if (methods.length) notes.unshift("今回　" + methods.join("、"));
    else if (!priorOnly && !standalone.length && !exclusion) notes.unshift("今回　包装・加工の欄を確認");
    return notes.concat(priorPackets(data, target, paired));
  };
  const drawComparison = (data, submission) => {
    navigation.changes.clearSummary();
    entrySummary.replaceChildren();
    nextRegular.sync(data);
    grid.onetime?.proposal(data?.onetime_carry, submission);
    comparisonList.links = null;
    if (current && data) {
      comparedBooks = data.three_layer?.dispensing_sources;
      if (dispensingReads && !dispensingReads.observePrescription(current, data)) {
        throw new Error("処方と調剤資料を照合できません。処方履歴を更新してください。");
      }
    }
    rxDrawMarks(grid, data);
    grid.renderInstructionComparison?.(data?.instruction_comparison);
    const prior = data?.previous || data?.medication_previous;
    const turn = previewTurn, scope = prior && rxWriteScope(form, patientId);
    grid.medication.compare(prior, records,
      () => turn === previewTurn && scope.current() && canUseRead() && canWriteNonclinical());
    lastMissing = null;
    if (data) {
      const standalone = standaloneMarks(data);
      const missing = data.zero_dispense && rxUnlistedReview(data.zero_dispense, data.entry_summary?.change_navigation?.zero_dispense);
      let resumed = "";
      if (missing?.status === "ok") {
        const items = [...missing.items, ...missing.confirmed];
        const records = new Map(items.map(item => [rxUnlistedKey(item), [item.revision, item.state, item.inquiry?.version]]));
        if (interruptedMissing?.current() && interruptedMissing.matches()) {
          const before = interruptedMissing.records;
          const names = items.filter(item => !rxEqual(records.get(rxUnlistedKey(item)), before.get(rxUnlistedKey(item))))
            .map(item => item.source_info?.drug_name || "元の薬");
          const gone = [...before.keys()].filter(key => !records.has(key)).length;
          if (gone) names.push("確認対象を再照合 " + gone + "件");
          if (names.length) resumed = "中断中の変更　" + names.join("、");
        }
        lastMissing = {current: entryOwner(), matches: submission.matches, records};
      }
      interruptedMissing = null;
      outlook.replaceChildren(...comparisonParts(data, submission, {standalone, missing}));
      navigation.changes.entry(entrySummary, data, submission, comparison,
        target => entryBasis(data, target, standalone.filter(mark => mark.position === target.info.position)), missing, resumed);
    }
    if (comparisonReturn && data && document.activeElement === outlook && navigation.ready()) {
      navigation.land(comparisonPosition(comparisonReturn));
    }
    comparisonReturn = null;
  };
  // A failed check invalidates dispensing for the entire prescription. Simply
  // opening a legacy record or waiting for the next check does not.
  const comparisonFailed = () => {
    nextRegular.clear();
    comparedBooks = null;
    grid.clearDispensingDays();
    drawComparison(null);
  };
  // A rejected write supplies no fresh approval. Probe the adopted dates together,
  // retaining typed values, and use the reply only to locate the affected courses.
  const locateChangedStarts = async (error, active) => {
    if (error.code !== "invalid_fields" || !error.fields?.includes("carryover") || !adopted?.matches() || !active()) return;
    const submission = captureSubmission(values()), owner = adopted, generation = edits;
    if (!submission.periods?.carryover) return;
    const {probe, options, automatic} = carry ? carry.periodProbe(submission) : rxPeriodProbe(submission);
    const {input} = probe;
    const current = () => owner === adopted && generation === edits && owner.matches() && submission.matches();
    const result = await inspect(probe, {...options, regular_starts: true}).catch(() => null);
    await waitForRelease();
    const lines = result?.regular_starts?.lines;
    if (!active() || !current() || form.rxComposing || !Array.isArray(lines) || lines.length !== input.lines.length ||
        lines.some((line, i) => line?.position !== i + 1 || line.rp_no !== input.lines[i].rp_no ||
          !["auto_initial", "reference_only", "excluded"].includes(line.decision) || !Array.isArray(line.reasons))) return;
    const buttons = [];
    for (const {position, reasons, decision} of lines) {
      if (!automatic.has(position) || decision === "auto_initial" ||
          reasons.length && reasons.every(reason => ["shared_period", "rp_mixed_eligibility"].includes(reason))) continue;
      const {drug_name, timings} = input.lines[position - 1], {rp} = submission.submitted.sent[position - 1];
      const cause = reasons.some(reason => ["delivery_conflict", "ambiguous_dispense_breakdown"].includes(reason)) ?
        "前回の交付記録を確認してください。" : "前回からの開始日を照合できません。";
      const label = [position + "行目", drug_name, rxTimings(timings), cause].filter(Boolean).join("　");
      const button = el("button", "服用期間を見直す", "text-button", {type: "button", "aria-label": label + " 服用期間を見直す",
        onclick: () => {
          if (!startOptions.contains(button) || !current() || !resume.ready() || form.refreshActorRead() || !canWriteEntry()) return;
          revealEditorField(rp.inputs.started_on);
          rp.inputs.started_on.focus();
        }});
      buttons.push(el("div", null, "rx-starts", el("span", label, "hc-caution"), button));
    }
    owner.changedStarts?.remove();
    if (buttons.length) {
      owner.changedStarts = el("div", null, "rx-starts", {role: "status"}, ...buttons);
      startOptions.append(owner.changedStarts);
    }
  };
  let referenceError;
  const readError = error => {
    if (current && error.code === "invalid_fields" && error.fields?.includes("mix_recheck")) {
      return "処方を保存していません。外用混合の処方量と配合量をもう一度確認してください。";
    }
    if (grid.onetime && error.code === "invalid_fields" && error.fields?.includes("onetime.disabled")) {
      temporaryWarning = "処方を保存していません。" + grid.onetime.stop();
      return temporaryWarning;
    }
    const preparation = defaults?.conflict(error);
    if (preparation) return preparation;
    if (carry && !current && !copiedFrom && error.code === "invalid_fields" && error.fields?.includes("read_carryover.disabled")) {
      return "処方は未登録です。" + carry.stop();
    }
    if (adopted && error.code === "invalid_fields" && error.fields?.includes("carryover")) {
      return "前回からの開始日を照合できません。入力を残しています。服用期間を見直してください。";
    }
    if (error.regularChanged) return error.message;
    const ref = rxMedicationConflict(error);
    if (ref && grid.medication.targets()[Number(ref[1]) - 1]) {
      const label = ref[2] === "previous" ? "旧指示" : "変更理由";
      referenceError = `薬の変更${ref[1]}の${label}を確認できません。入力は残っています。${label}を選び直してください。`;
      return referenceError;
    }
    if (error.fields?.includes("dispensing_link.dispensed_on")) return RX_EARLY_DISPENSING;
    if (!read) return "";
    const retry = "入力を確認してから「やめる」で閉じ、最初から撮り直してください。";
    const reasons = {
      version_conflict: "撮影後に患者情報か設定が変わりました。" + retry,
      scan_expired: "読み取りの期限が切れました。" + retry,
      scan_unavailable: "読み取りを利用できません。事業所の設定を確認してください。",
      read_registered: "このコードの処方は登録済みです。入力を残したまま処方履歴を確認できます。",
      read_rows: "読み取った薬と入力行が一致しません。外した行を確認し、必要なら撮り直してください。",
    };
    if (error.fields?.some(key => key.endsWith(".selection_digest"))) return "薬を検索し、候補から選び直してください。";
    if (Object.hasOwn(reasons, error.code) && error.code !== "read_rows") {
      blocked = true;
      grid.readCarry?.withdrawOffer();
      showMatches(null);
      options.onReadState?.(error.code);
    }
    return Object.hasOwn(reasons, error.code) ? reasons[error.code] : "";
  };
  // A delayed comparison can add or remove a summary above the table after
  // navigation. Preserve the position at paint time, not when the request began.
  const paintPreview = draw => {
    const field = document.activeElement;
    if (!grid.table.contains(field)) return draw();
    const panel = scroller(), top = postStart(panel, field);
    const port = grid.table.parentElement, inner = port.scrollTop;
    const adjusted = paging.beforeAdjustment(panel, field);
    draw();
    if (top != null && top >= 0 && top < panel.clientHeight && document.activeElement === field && field.isConnected) {
      // The grid can temporarily scroll as comparison rows are replaced.
      // Pagination realigns it separately. Don't move the outer panel twice.
      panel.scrollTop += (postStart(panel, field) - top) + (port.scrollTop - inner);
      adjusted?.();
    }
  };
  const preview = async (canCompare = comparisonScope()) => {
    const turn = ++previewTurn, scope = rxWriteScope(form, patientId);
    // Either the editor or minute support can become unavailable while a comparison is in flight.
    // Only this turn may arrange a retry, and only for its original operator, patient and edition.
    const active = () => {
      if (turn !== previewTurn) return false;
      if (canUseRead() && rxShown(form)) {
        if (!canCompare()) return false;
        if (!grid.prnMinutesBlocked()) return true;
        outlook.replaceChildren(el("h3", "前回との違い"), el("p", "分指定が使えるようになるまで、比較を保留しています。", "hc-quiet"));
      }
      canResumePreview = () => turn === previewTurn && canCompare();
      return false;
    };
    // The debounce can expire during a press even when validation needs no request.
    if (press) {
      await waitForRelease();
      if (turn !== previewTurn || !scope.current()) return;
    }
    canResumePreview = null;
    previewPaused = !canUseRead() || !resume.ready() || busy && entryPhase === "reviewing";
    if (busy || blocked || form.rxComposing || previewPaused || !scope.writable() || !current && linkage?.problem()) return;
    if (!active()) return;
    retireStarts();
    const issues = rxProblems(form);
    if (issues.length) {
      // A pending day count can be dismissed without another input event.
      previewPaused = !!grid.bulkDays;
      comparisonFailed();
      outlook.replaceChildren(el("h3", "前回との違い"), readFocus.comparisonHint(issues));
      return;
    }
    const submission = captureSubmission(values());
    try {
      const data = await inspectEntry(submission, () => !busy && active());
      if (!data) return;
      await waitForRelease();
      if (!active() || form.rxComposing || !scope.current() || !scope.writable() ||
          retireComparison(data.three_layer?.dispensing_sources)) return;
      paintPreview(() => {
        receiveIssues();
        read?.duplicate(data.duplicate);
        showMatches(data);
        drawComparison(data, submission);
      });
      if (data.period_review?.can_register === true) await compareExplicitStarts(submission, () => !busy && active());
    } catch (error) {
      await waitForRelease();
      if (!active() || form.rxComposing || !scope.current() || !scope.writable()) return;
      paintPreview(() => {
        comparisonFailed();
        if (!error.fields?.length) entrySummary.append(el("strong", "調剤・服用"), el("span", "照合できません", "hc-quiet"));
      });
      await locateChangedStarts(error, active);
      if (!active() || form.rxComposing || !scope.current() || !scope.writable()) return;
      const reason = readError(error);
      if (!blocked && error.fields?.length) receiveIssues(error.positions, error.fields);
      if (reason) {
        outlook.replaceChildren(el("p", reason, "hc-caution", {role: "alert"}));
        if (blocked || reason === referenceError) message.textContent = reason;
        if (blocked) {
          const onSave = document.activeElement === save;
          lock(false);
          if (onSave && rxShown(form)) focusReadingStart(next);
        }
      }
      else outlookFailed();
    }
  };
  const retryPreview = () => {
    outlook.replaceChildren(el("p", "前回との違いを計算しています…", "hc-quiet", {role: "status"}));
    return preview();
  };
  const outlookFailed = (reason = "前回との違いを計算できませんでした。入力を続けると計算し直します。") =>
    outlook.replaceChildren(el("h3", "前回との違い"), el("p", reason, "state-note", {role: "status"}),
    el("button", "もう一度計算する", "button", {type: "button", onclick: retryPreview}));
  function changed(checked = false, initial = false) {
    // The displayed table follows the refreshed values. A trailing blur
    // change after input must not retire the buttons just drawn for them.
    grid.invalidateDisplay();
    refreshForm(checked, initial);
  }
  // A notification from the grid already invalidated the display. A calculated end is not another edit.
  function refreshForm(checked = false, initial = false) {
    if (!ready) return;
    grid.scheduleImpact?.refresh();
    // All verified trials see the same submitted order, including after a batch or undo.
    if (grid.residualTrials?.size) {
      const positions = [];
      const {lines} = grid.collect(undefined, positions);
      for (const check of grid.residualTrials) check(lines, positions);
    }
    grid.savedComparison.check();
    grid.splitEvidence?.refresh();
    retireStarts();
    carry?.refresh(values);
    refreshStartBasis();
    if (!adopted) regularNotice.textContent = startsRemoved ? "前回からの開始日を外しました。" : "";
    if (entryPhase === "invalid" || entryPhase === "conflict" || entryPhase === "saved_history_failed") {
      entryPhase = "";
      showState();
    }
    canResumePreview = null;
    previewPaused = false;
    if (!initial) read?.duplicate(null);
    // Before a new comparison, only the original scan can still be quoted.
    if (matched && matched !== options.read) {
      showMatches(read && !blocked ? options.read : null);
    }
    if (!checked) {rowDraft?.sync(); reset.compare(); markUnsaved();}
    if (issued.value && message.textContent === "処方日を入力してください。") message.textContent = "";
    if (!grid.rpSplit && message.textContent === splitSaveWarning) message.textContent = "";
    defaults?.refresh();
    if (message.textContent === defaults?.error || message.textContent === RX_EARLY_DISPENSING ||
        message.textContent === referenceError || message.textContent === temporaryWarning) message.textContent = "";
    temporaryWarning = null;
    batchStarts.refresh();
    if (regularCopy && !doReading && canUseRead()) regular.sync();
    refreshNext();
    const issue = !current && linkage?.problem();
    const hadSummary = entrySummary.firstChild && !form.rxComposing && !issue;
    drawComparison(null);
    // The comparison can replace the medication buttons used by the list and F8.
    if (!form.rxComposing) refreshProblems();
    if (hadSummary) entrySummary.append(el("strong", "調剤・服用"), el("span", "照合中", "hc-quiet"));
    views.refresh();
    // An answer for the input before never stands for this one: the older comparison waits for the new answer.
    previewTurn++;
    if (previewTimer) clearTimeout(previewTimer);
    outlook.replaceChildren(el("h3", "前回との違い"),
      el("p", issue?.text || "入力に合わせて計算し直しています…", "hc-quiet", {role: "status"}));
    const canCompare = comparisonScope();
    previewTimer = issue ? null : setTimeout(() => {previewTimer = null; if (form.isConnected) preview(canCompare);}, 600);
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
    const composing = event.isComposing || form.rxComposing;
    if (!composing) startNext(target);
    if (target === startAll) checkDate(event);
    else if (headerInputs.has(target) || target?.closest?.(".rx-grid-scroll")) {
      changed(true);
      // The list above the grid grows or shrinks as errors change. Keep the
      // correction with its error or return link only during the user's edit.
      if (!composing && rxByStaff(event) && document.activeElement === target && grid.table.contains(target)) {
        const head = navigation.back.hidden ? null : evidenceHead(target);
        const context = problems.messageFor(target) || (head?.contains(navigation.back) && head);
        if (!context) return;
        paging.refresh(target);
        showTogether(context, target);
      }
    }
  };
  // A long conversion can outlast the preview timer. Some IMEs send no input after commit.
  form.addEventListener("compositionstart", event => {form.rxComposing = event.target;});
  form.addEventListener("compositionend", event => {
    form.rxComposing = null;
    entryInput(event);
  });
  form.addEventListener("input", entryInput);

  // ---- 前回Do: every rp, group, mix and comment of the previous prescription from one source (design 3.6).
  // Latest Do consumes a whole source. The regular lookup consumes only prescriptions
  // or versioned rows, so using a temporary prescription doesn't hide the regular one.
  const availableSources = () => sources.filter(source => (regularCopy || source !== selectedSource) &&
    !usedSources.has(source.prescription_id) && !usedSources.has(rxDoSourceKey(source)));
  const onlyAvailable = open => open.length === 1 && !sourceOmitted && !open[0].fill_basis?.review;
  const findSource = (source, requireOnly) => {
    const open = availableSources();
    return (!requireOnly || onlyAvailable(open)) && open.find(item => sameDoSource(item, source));
  };
  const rememberSource = source => {
    usedSources.add(source.prescription_id);
    usedSources.add(rxDoSourceKey(source));
  };
  const records = new Map();
  const sourceAdvice = () => !rxCanEnter(patientId) ? "" : retrySources ? "前回Do でもう一度読み込んでください。" :
    availableSources().length ? "前回Do の処方元を選び直してください。" : "写せる処方がありません。処方の記録を確認してください。";
  const doLabel = source => rxDoSummary(source, records.get(source.prescription_id));
  const regularUsed = () => [...usedSources].filter(id => Number.isSafeInteger(id) || /^[1-9]\d*:[1-9]\d*:[1-9]\d*$/.test(id)).join(",");
  const copiedStarts = () => {
    const dates = {};
    for (const rp of grid.rps()) for (const row of grid.rowsOf(rp)) {
      if (row.loadedPosition && row.inputs.drug_name.value.trim()) {
        dates[row.loadedPosition] = {day: rp.inputs.started_on.value, follow: Boolean(rp.startFromBand), origin: rp.periodOrigin};
      }
    }
    return dates;
  };
  const regularWindow = () => {
    const date = issued.value;
    if (!regularCopy || date !== regularCopy.issued_on || !canUseRead()) return [date, date];
    const starts = copiedStarts();
    // Removing an ineligible row can remove one end of the window. Keep the
    // range just confirmed until a start changes, or the row could reappear.
    const days = Object.values(starts).map(({day}) => day || date).sort();
    if (rxEqual(starts, retainedStarts) && days[0] >= regularCopy.on && days.at(-1) <= regularCopy.through) {
      return [regularCopy.on, regularCopy.through];
    }
    return [days[0] || date, days.at(-1) || date];
  };
  const regular = doButton.hidden ? null : rxRegularSources(form, patientId, issued, institution, department, regularUsed, regularWindow,
    (item, terms, active) => doFrom(item, {terms, active}));
  if (regular) {
    doButton.after(regular.area);
    for (const event of ["input", "change"]) form.addEventListener(event, ({target}) => {
      if (current) return;
      if (target === issued) regular.sync();
      if (target === institution || target === department) regular.draw();
    });
  }
  form.regularProblems = (issue, fields) => {
    if (!current && copiedFrom?.requireKind && !kind.value) issue(kind, "臨時薬や変更指示を含むため、今回の区分を選んでください。");
    if (!regularCopy || current) return;
    const again = "「受付・処方元」で前回の定期を選び直してください。";
    if (!regularOwner() || !rxCanEnter(patientId)) issue(issued, "患者・職員・閲覧範囲を確認できません。" + again);
    if (issued.value !== regularCopy.issued_on) issue(issued, "処方日が変わりました。" + again);
    if (kind.value !== "regular") issue(kind, "前回の定期を写した処方は「定期」を選んでください。");
    if (!rxRegularSource(selectedSource, institution, department)) {
      const name = rxSourceFold(institution.value.trim());
      const field = name && [selectedSource.institution, selectedSource.merged_institution].map(rxSourceFold).includes(name) ? department : institution;
      issue(field, "写し元と医療機関・診療科が異なります。" + again);
    }
    if (fields?.some(key => key.startsWith("regular_copy"))) {
      issue(issued, "元行の薬・用量・用法・服用時点と今回の開始日を確認してください。" + again);
    }
  };
  const readSources = (id = null, signal = null) => {
    const used = [...usedSources].filter(Number.isSafeInteger);
    return api("hc/pharmacy/prescriptions", {patient: patientId, previous: "1",
      ...(id == null ? {} : {id}), ...(used.length ? {used: used.join(",")} : {})}, {signal});
  };
  const setSources = data => {
    if (!Array.isArray(data.previous)) throw new Error();
    for (const item of data.items || []) if (item.patient_id === patientId) records.set(item.prescription_id, item);
    sources = data.previous.filter(source => source.patient_id === patientId);
    sourceOmitted = Boolean(data.previous_omitted);
    if (selectedSource) selectedSource = sources.find(item => sameDoSource(item, selectedSource)) || selectedSource;
    for (const source of sources) if (usedSources.has(source.prescription_id)) rememberSource(source);
  };
  const refreshSources = data => {
    setSources(data);
    retrySources = false;
    showSources();
  };
  let sourceTurn = 0;
  const loadSources = async (startFrom, conflict = null) => {
    const scope = rxWriteScope(form, patientId), generation = edits, turn = ++sourceTurn;
    const list = startFrom && options.listSelection;
    const active = () => turn === sourceTurn && scope.current() && !current &&
      (!list || list.current()) && (!conflict || conflict.current());
    const receive = startFrom && beginEdition();
    doButton.disabled = true;
    try {
      // A manual form also preloads the menu without starting a copy.
      const load = () => conflict ? conflict.prepare(readSources) : readSources();
      const data = await (startFrom || retrySources ? preparePrevious(scope, load) : load());
      if (!active()) return;
      // Entering a date can start a regular lookup before this initial list arrives.
      setSources(data);
      if (regular && rxCanEnter(patientId)) {
        if (sources.length || usedSources.size || sourceOmitted || issued.value) regular.sync();
        else regular.clear();
      }
      const retried = retrySources;
      refreshSources(data);
      if (blocked) return;
      if (!rxCanEnter(patientId)) {
        if (retried || startFrom) checkDoPermission();
        return;
      }
      if (retried) message.textContent = "前回の処方の表示を更新しました。" + sourceAdvice();
      if (startFrom && generation !== edits && !busy) {
        message.textContent = "読み込むあいだに入力が変わったので、前回の処方を写していません。";
      } else if (startFrom && !busy) {
        const start = findSource(startFrom, options.onlyPrevious);
        if (!start || (list && rxDoSourceKey(list.forecast) !== rxDoSourceKey(start))) {
          message.textContent = "前回の処方が変わりました。" + sourceAdvice();
        } else if (list?.choose) {
          message.textContent = [list.calculation, "前回Doの写し元を選んでください。"].filter(Boolean).join("。");
          if (scope.visible() && !document.hidden && form.dataset.stage === "reception" && !menu.isOpen() &&
              (form.contains(document.activeElement) || canFocusCareTarget())) {
            const doses = start.fill_basis?.doses;
            const days = list.calculation && doses?.length === 1 && doses[0].days;
            rxPreviousMenu(menu, band, doButton, [start], source => doLabel(source) + (days ? ` ${days}日分` : ""), source => {
              if (active() && sources.includes(source)) return doFrom(source, {active: list.current});
            });
          }
        } else await doFrom(start, {automatic: options.onlyPrevious, requireOnly: options.onlyPrevious, receive, active: list?.current});
      }
    } catch {
      if (!active()) return;
      retrySources = true;
      doButton.hidden = false;
      doButton.disabled = !rxCanEnter(patientId);
      doButton.lastChild.textContent = doButton.disabled ? "読み込めませんでした。" : "読み込めませんでした。もう一度読み込む";
      doButton.removeAttribute("aria-label");
    }
  };
  // The sources not yet used in this sitting; once all are used, none is offered again.
  const showSources = () => {
    const open = availableSources();
    const none = !sources.length && !usedSources.size ? "前回の処方はありません" : "前回の処方はすべて写しました";
    doButton.disabled = !open.length || !!doReading || !rxCanEnter(patientId);
    doButton.hidden = !open.length || !!current;
    doButton.lastChild.textContent = !open.length ? none : onlyAvailable(open) ? doLabel(open[0]) :
      open.length === 1 ? "写せる処方元を選ぶ" : `処方元 ${open.length}か所から選ぶ`;
    doButton.setAttribute("aria-label", open.length ? `前回Do（全行）　${doButton.lastChild.textContent}` : `前回Do（${none}）`);
  };
  // A continuation can still be loading its source list when a manual registration finishes.
  // The same form is now an editor. Never start a copy into a saved or saving record.
  const readingPrevious = "前回の処方を読み込んでいます…";
  const finishPreviousRead = scope => {
    if (!scope || scope !== doReading) return;
    doReading = null;
    if (message.textContent === readingPrevious) message.textContent = "";
    if (!current) showSources();
  };
  const entryOpen = () => !doReading && !busy && !blocked && !current && form.isConnected &&
    hc.patient === patientId;
  const formOpen = () => !read && entryOpen();
  const canCopy = () => formOpen() && rxCanEnter(patientId);
  // Same conditions, but tell the staff when only the permission is missing.
  const canStartDo = () => formOpen() && checkDoPermission();
  const receipt = !record && options.receipt?.patient_id === patientId && !options.doFrom && !options.origin ?
    rxReceiptReference(options.receipt, {institution, department, prescriber, issued}, () => canCopy() && !copiedFrom, () => edits) : null;
  if (receipt) reception.insertBefore(receipt, sheet);
  const defaults = current ? null : rxDefaultBar(grid, patientId, issued, {
    continuation: !copiedFrom && {kind, note: kindNote, route: carryRoute, resetStarts,
      available: () => entryOpen() && canUseRead() && rxCanEnter(patientId) && resume.ready() && !grid.prepInput && !grid.instructionInput},
    readOnly: !!read,
    active: () => canCopy() && activeOperator() && canUseRead() && resume.ready(),
    edits: () => edits, scope: () => rxWriteScope(form, patientId), identity, waitForRelease, invalidateOutlook: nextRegular.clear,
    context: () => [interruptions, form.reviewPatient()], validDay: rxCarryDay,
  });
  const carry = grid.readCarry;
  if (carry) {
    carry.keepDates = () => adopted?.keepDates();
    carry.beforePacking = () => {
      const basis = adopted;
      return basis?.matches() ? () => {if (basis === adopted) basis.keepDates();} : null;
    };
  }
  // A history copy can be present before the defaults bar supplies the comparison.
  if (copySource?.onetime) grid.changed();
  const priorNotes = el("details", null, "rx-keys", {hidden: true});
  if (defaults) shortcuts.append(defaults, priorNotes);
  if (carry) shortcuts.append(carry.bar);
  const showStarts = (previous, same = true) => {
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
      action(regularCopy ? "写した定期薬を確認" : "同じ内容", () => {
        counter?.choose("same");
        if (!issued.value) {message.textContent = "処方日を入力してください。"; issued.focus(); return;}
        return submit();
      }),
      daysOnly,
      editChanged,
    ];
    const ends = new Set(previous.lines.filter(line => line.line_kind === "regular" && line.ended_on).map(line => line.ended_on));
    if (ends.size) {
      const hint = !previous.period_confirmed_at ? "" : ends.size === 1 ? "（前回内服 " + dayLabel([...ends][0]) + "まで）" : "（前回は終了日が異なります）";
      const manual = el("button", "開始日を指定" + hint, "text-button rx-start-manual", {type: "button", onclick: () => {
        if (manual.hidden || manual.disabled || !starts.contains(manual) || form.refreshActorRead() ||
            !canWriteEntry() || !resume.ready() || !grid.changeScope()()) return;
        if (manualReference?.trigger === manual) return manualReference.open();
        focusField(startAll);
      }});
      if (!previous.period_confirmed_at) manual.textContent = "服用開始日（まとめて）へ";
      items.push(manual);
    }
    resetStarts();
    items.push(regularNotice, startOptions, startGroups, toggleStarts);
    starts.replaceChildren(...(same ? items : items.slice(1)));
  };
  const mixed = el("div", null, "rx-regular-option", {hidden: true});
  if (regular) band.append(mixed);
  const checkPrevious = (data, source, requireOnly, {terms = null, regulars = null, checkHeadings = false,
      explicitWhole = false, replacement = null, scope = null, active = () => true} = {}) => {
    try {
      setSources(data);
      sourceTurn++;
      retrySources = false;
      if (!regularCopy && selectedSource) selectedSource = sources.find(item => sameDoSource(item, selectedSource)) || selectedSource;
      // Even a named source must not be copied implicitly if a second institution appeared while loading.
      const open = availableSources();
      const latest = terms ? regulars?.items?.find(item => sameDoSource(item, source) && item.revision === terms.revision &&
        rxEqual(item.positions, source.positions)) : (!requireOnly || onlyAvailable(open)) && open.find(item => sameDoSource(item, source));
      const spelling = terms && latest && rxRegularSource(latest, institution, department, true);
      const previous = data.items?.[0];
      if (!latest || !previous || data.items.length !== 1 || previous.prescription_id !== source.prescription_id ||
          previous.patient_id !== patientId || previous.version !== source.version || previous.voided_at ||
          previous.void_kind === "wrong_patient" || !previous.lines?.length ||
          terms && (!spelling || previous.prescription_kind !== "regular" ||
            previous.issued_on !== latest.issued_on || previous.institution !== latest.institution ||
            previous.department !== latest.department || previous.lines?.length !== latest.rows.length ||
            latest.rows.some(({position, line}) => ["drug_code", "code_system", "drug_name"].some(key =>
              line[key] !== previous.lines[position - 1][key])))) {
        if (terms) regular?.load();
        message.textContent = "前回の処方が変わったため写していません。" + (terms ? "前回の定期を選び直してください。" : sourceAdvice()); return;
      }
      if (checkHeadings && (rxDifferentDepartment(latest) || !regulars || regulars.omitted || regulars.unresolved.length ||
          regulars.items.length !== 1 || !sameDoSource(regulars.items[0], latest) ||
          regulars.items[0].issues.some(issue => issue.reason !== "issued_on_required"))) {
        message.textContent = "「受付・処方元」で写し元を選んでください。";
        return;
      }
      if (previous.lines.some(rxUnreadableTiming)) {
        message.textContent = rxHistoryProblem(previous);
        return;
      }
      if (rxCheckedTargets(previous).unreadable_targets) {
        message.textContent = "指示の対象の薬を特定できないため写していません。原本を確認してください。";
        if (document.activeElement === doButton) message.scrollIntoView?.({block: "nearest"});
        return;
      }
      if (!grid.prnMinutes && rxHasPrnMinutes(previous.instructions)) {
        message.textContent = blockedDo;
        return;
      }
      if (previous.lines.some(line => line.unreadable_direction)) {
        message.textContent = "用法を読み取れないため写していません。処方の履歴で用法を直してください。";
        return;
      }
      const wholeRegular = !terms && previous.prescription_kind === "regular";
      const needsChoice = wholeRegular && rxDosingChanges(previous).some(change =>
        ["temporary", "bridge", "unknown"].includes(change.role) || change.relation !== "none" || change.confirmation !== "confirmed");
      const transfers = wholeRegular && !explicitWhole ? rxWholeTransferNotes(previous) : [];
      if ((needsChoice || transfers.length) && !explicitWhole) {
        stages.select("reception");
        const warning = needsChoice ?
          "定期処方に臨時薬や変更指示があります。定期薬だけを写すには、今回の処方日を入力して「前回の定期」を選んでください。全行を写す場合、薬ごとの変更指示は引き継ぎません。" :
          "今回の処方日を入力して「前回の定期」を選ぶと、転院の発効日をもとに対象の薬を確認できます。";
        const whole = el("button", rxSourceEdition(previous) + " の全行を写す" + (needsChoice ? "（区分は空欄）" : ""), "button", {type: "button",
          onclick: () => doFrom(source, {explicitWhole: true,
            active: () => active() && (!scope || scope.current()) && mixed.contains(whole) && !mixed.hidden})});
        mixed.hidden = false;
        mixed.replaceChildren(el("span", [...transfers, warning].join("　"), "hc-caution", {role: "status"}), whole);
        message.textContent = "処方はまだ写していません。";
        if (!document.hidden) focusReadingStart(issued, form);
        return;
      }
      const projection = terms ? rxRegularDraft(previous, latest, replacement?.keep) : null;
      if (projection?.problem) {
        message.textContent = projection.problem + "対象を分けて写せません。原本を確認してください。";
        return;
      }
      return {choice: latest, previous, terms, spelling, needsChoice, projection, replacement, scope};
    } catch {
      message.textContent = "前回の処方を確認できないため写していません。入力は残っています。";
    }
  };
  const doFrom = async (source, opts = {}, receiveArg = null, listCurrentArg = null) => {
    const {automatic = false, requireOnly = automatic, terms = null, active: activeOpt = null, explicitWhole = false,
      receive: receiveOpt = null} = typeof opts === "boolean" ? {requireOnly: opts} : (opts || {});
    const listCurrent = activeOpt || listCurrentArg;
    let receive = receiveOpt || receiveArg;
    const scope = rxWriteScope(form, patientId);
    const active = () => scope.current() && !form.refreshActorRead() && canWriteEntry() && (!listCurrent || listCurrent());
    if (!canStartDo() || !active()) return;
    const canRead = resume.choosePrevious();
    receive ??= beginEdition(canRead);
    // Anything typed by hand is asked about first: the drugs, and the heading 前回Do writes over (the received time
    // the screen filled is not the staff's own).
    const entered = grid.rows().filter(row => row.inputs.drug_name.value.trim()).length;
    const fields = [issued, institution, department, prescriber, kind, note, startAll];
    const heading = fields.some(input => !(terms && input === issued) && (String(input.value ?? "").trim() || input.validity?.badInput));
    const replacing = entered > 0 || heading || (terms ? draft || grid.rows().some(grid.needsName) || grid.prepInput || grid.instructionInput ||
      grid.instructions?.length || grid.medication.editing || grid.medication.targets().length || grid.prep.groups.length || grid.prep.mixes.length :
      hasEditors(form) || Boolean(grid.prepInput || grid.instructionInput));
    // The decision covers the draft shown when the prompt opened, including any earlier copy.
    const generation = edits, selected = ledgerPatient(patientId), copy = copiedFrom;
    const regularReplacement = terms && regularCopy && canUseRead() && terms.issued_on === regularCopy.issued_on &&
      sameDoSource(source, selectedSource) ? rxRegularReplacement(source, terms, copiedStarts(), copySource) : null;
    // Staged instruction targets (including bulk choices) deliberately do not
    // notify the prescription. Partial dates can also change without an event.
    const protectedFields = () => [...fields, ...instructions.querySelectorAll("input, select, textarea")];
    const before = protectedFields().map(input => [input, input.value, input.checked, Boolean(input.validity?.badInput)]);
    if (replacing) {
      const approval = resume.approval();
      const accepted = await preparePrevious(scope, () => approval.review({
        title: entered ? `入力中の${entered}行を置き換えますか？` : "入力中の内容を置き換えますか？",
        fields: [identity(), terms ? ["前回の定期", `${dayLabel(source.issued_on)}　${rxDoSourceTitle(source)}　${rxSourceEdition(source)}　${rxRegularCount(source)}`] :
          ["前回Do（全行）", doLabel(source)], ...(regularReplacement?.fields || [])],
        description: regularReplacement ? "明細と処方元を置き換えます。今回の処方日と、引き続き対象になる薬の開始日は変わりません。手入力の薬や終了日、メモ、コメントは残りません。" :
          terms ? "今回の処方日は残し、明細と処方元を選んだ定期に置き換えます。除外・保留の薬、服用期間、メモ、コメントは写しません。" :
          "入力中の剤と薬剤、医療機関・診療科・処方医・定期/臨時を前回の内容に置き換えます。処方日とメモは空欄になり、前回のメモは参考として表示します。",
        accept: "置き換える"}));
      if (!scope.current() || !checkDoPermission()) return;
      if (!accepted || !await approval.allowed(canRead) || !approval.current()) return;
    }
    if (!canStartDo() || !active()) return;
    message.textContent = readingPrevious;
    doReading = scope;
    doButton.disabled = true;
    try {
      // A list started earlier can select a source while this form is parked.
      // Only an uninterrupted, visible read can clear the patient check.
      const turn = interruptions, visible = !rxEntryCovered() && rxShown(form);
      if (replacing) returningPatient = null;
      const checkHeadings = automatic && source.prescription_kind === "regular";
      const [found, patient, regulars] = await Promise.all([
        readSources(source.prescription_id),
        resume.approval().prepare(() => returningPatient || form.reloadPatient(() => visible && active() && turn === interruptions)),
        terms ? rxReadRegular(patientId, terms.issued_on, terms.used, terms.on, terms.through) : checkHeadings && regular?.sync()]);
      if (rxHasPrnMinutes(found?.items?.[0]?.instructions)) await sourcePicker.ready;
      // The saved state may still be unknown. Keep the exact inputs and the retry notice together.
      if (scope !== doReading || !form.isConnected || blocked) return;
      if (visible && turn === interruptions && (hc.patient !== patientId || patient && !rxPatientMatches(selected, patient))) {
        message.textContent = "患者の情報が変わったため写していません。台帳の表示を更新してください。";
        return;
      }
      if (current) {
        message.textContent = "読み込むあいだに処方を保存したので、前回Do を写していません。";
        return;
      }
      if (!checkDoPermission()) return;
      const unchanged = () => {
        const now = protectedFields();
        if (edits === generation && copy === copiedFrom && active() && !busy && now.length === before.length &&
            before.every(([input, value, checked, partial], i) => input === now[i] && input.value === value &&
              input.checked === checked && Boolean(input.validity?.badInput) === partial)) return true;
        message.textContent = "読み込むあいだに入力が変わったので、前回Do を写していません。入力を確かめて、もう一度前回Do を押してください。";
        return false;
      };
      if (!unchanged()) return;
      if (visible && turn === interruptions && (!patientReady(selected) || !patientReady(opened))) {
        message.textContent = "患者の情報を確認できないため写していません。台帳の表示を更新してください。";
        return;
      }
      const candidate = checkPrevious(found, source, requireOnly, {terms, regulars, checkHeadings, explicitWhole,
        replacement: regularReplacement, scope, active});
      if (!candidate) return;
      message.textContent = "";
      if (receive({...candidate, replacing, requireOnly, checkHeadings, explicitWhole, active, unchanged}) &&
          !document.hidden && !document.documentElement?.hidden) {
        focusReadingStart(terms ? starts.firstChild : issued, form);
      }
    } catch (error) {
      if (scope !== doReading || !scope.current() || blocked || !checkDoPermission() || !active()) return;
      if (pharmacyReferenceDenied(error)) {
        regular?.clear();
        message.textContent = "前回の処方を閲覧できません。閲覧範囲と権限を確認してください。";
      } else message.textContent = "前回の処方を読み込めませんでした。もう一度お試しください。";
    } finally {finishPreviousRead(scope);}
  };
  const applyPrevious = ({previous, choice: latest, terms = null, spelling = null, needsChoice = false,
      projection = null, replacement = null, scope = null}) => {
    mixed.hidden = true;
    mixed.replaceChildren();
    institution.value = (spelling || previous).institution || "";
    department.value = (spelling || previous).department || "";
    prescriber.value = previous.prescriber || "";
    kind.value = needsChoice ? "" : previous.prescription_kind || "";
    // A value written here fires no input event: the note on an unset kind follows it the same way.
    syncKindNote();
    note.value = "";
    memo.open = false;
    defaults.invalidate();
    issued.value = terms?.issued_on || "";
    // The grid reads the source while restoring dated instructions. Bind the whole edition first.
    copySource = previous;
    showTransfers(terms ? null : previous);
    copiedFrom = {id: previous.prescription_id, version: previous.version, issued_on: previous.issued_on,
      dispensed_on: previous.dispensed_on || null, requireKind: needsChoice};
    selectedSource = latest;
    regularCopy = terms;
    regularOwner = terms && (scope?.current || rxWriteScope(form, patientId).current);
    retainedStarts = null;
    const copied = projection || previous;
    const lines = projection?.lines || rxStoredLines(previous).map(line => ({...line, started_on: null, ended_on: null}));
    const priorStarts = replacement && copiedStarts();
    grid.onetime?.start({copy: previous, previousDo: true});
    carry?.reset();
    grid.load(lines, copied.prep_groups, copied.mixes, copied.rp_numbers, projection && latest.positions);
    if (replacement) {
      for (const rp of grid.rps()) {
        const rows = grid.rowsOf(rp);
        const origins = new Set(rows.map(row => priorStarts[row.loadedPosition]?.origin).filter(Boolean));
        if (origins.size === 1) rp.periodOrigin = [...origins][0];
        if (!rp.inputs.started_on.value) continue;
        rp.startFromBand = rows.every(row => replacement.follow.has(row.loadedPosition));
        rp.refreshPeriod();
      }
      retainedStarts = copiedStarts();
    }
    const references = previous.note ? ["前回のメモ　" + previous.note] : [];
    grid.medication.load(null);
    if (terms) for (const n of latest.positions) {
      const text = previous.lines[n - 1].comment;
      if (text) references.push(`元の${n}行目のコメント　${text}`);
    }
    grid.loadInstructions?.(copied.instructions, {mode: "copy", previous: references, reference: projection,
      source: {id: copiedFrom.id, version: copiedFrom.version}});
    priorNotes.hidden = !references.length;
    priorNotes.open = false;
    const label = copied.instructions?.some(rxIsInfusion) ? "前回のメモ・期間指定・投与指示（参考）" : "前回のメモ・期間指定（参考）";
    priorNotes.replaceChildren(el("summary", label),
      ...references.map(text => el("p", text, "hc-note")));
    for (const row of grid.rows()) if (row.more.comment.value.trim()) {row.copiedComment = true; row.refreshMarks();}
    receipt?.remove();
    counter?.previous(options.fromList && sameDoSource(latest, options.doFrom));
    if (!replacement?.follow.size) startAll.value = "";
    showStarts(copied, !needsChoice);
    showSources();
    if (regular) {
      if (terms) {regular.sync(); regular.draw();}
      else regular.load();
    }
    origin.textContent = terms ? `前回の定期　${dayLabel(previous.issued_on)}・第${previous.version}版から${lines.length}薬` :
      `前回 ${dayLabel(previous.issued_on)} から作成（全行・第${previous.version}版）`;
    stages.select("lines");
    message.textContent = terms ? "定期薬を写しました。今回の服用期間を確認してください。" :
      needsChoice ? "臨時薬などを含む全行を写しました。今回の区分と変更指示を原本で確認してください。" : "処方日を入力してください。";
    draft = true;
    changed();
    defaults.previous();
    rowDraft?.reset();
    bindPrescription();
  };
  doButton.onclick = async () => {
    if (doButton.disabled || !canStartDo()) return;
    if (retrySources) return loadSources();
    const open = availableSources();
    if (onlyAvailable(open)) return doFrom(open[0], {requireOnly: true});
    rxPreviousMenu(menu, band, doButton, open, doLabel, doFrom);
  };
  if (!doButton.hidden) loadSources(options.doFrom);

  // ---- The original document, shown only when asked for (design 3.16).
  let originalTurn = 0;
  // 同じフォームが生きている間だけ、最後に開いていたページを先頭の書類で覚える。閉じて開き直したときに最初から送り直さない。
  let originalPageAnchor = null, originalPageOffset = 0;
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
        originalPageOffset = offset;
        if (files.length) originalPageAnchor = files[0].file_id;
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
      let startOffset = 0;
      if (originalPageAnchor != null) {
        const index = documents.findIndex(row => row.file_id === originalPageAnchor);
        // 先頭に書類が増えても同じ書類が見えるページへ。取り下げで見つからなければ最後の位置を件数に合わせる。
        startOffset = index >= 0 ? Math.floor(index / size) * size
          : Math.min(originalPageOffset, Math.max(0, (Math.ceil(documents.length / size) - 1) * size));
      }
      show(startOffset);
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
      if (position.field) form.focusEntry();
      return;
    }
    const field = position.field, page = scroller(), top = postStart(page, field);
    restorePlace = null;
    original.hidden = false;
    originalButton.setAttribute("aria-expanded", "true");
    originalButton.textContent = "原本を閉じる";
    const request = loadOriginal(), turn = originalTurn;
    await request;
    if (turn !== originalTurn || document.activeElement !== originalButton || field !== position.field ||
        top === null || top < 0 || top >= page.clientHeight || !field.isConnected) return;
    restorePlace = () => {if (field === position.field && field.isConnected) page.scrollTop += postStart(page, field) - top;};
    restorePlace();
    field.scrollIntoView({block: "nearest"});
    page.scrollTop += Math.min(0, postStart(page, originalButton));
  };

  // A patient tab can survive selection of an operator. Retire the previous operator's reads
  // even when the same person is chosen again before their request completes.
  let operator = hc.actor, viewer = packetViewer();
  form.refreshActorRead = () => {
    grid.scheduleImpact?.refresh();
    grid.savedComparison.check();
    grid.splitEvidence?.refresh();
    const changed = operator !== hc.actor;
    // A qualification can change while the operator and the editor stay put.
    const nextViewer = packetViewer();
    if (viewer && viewer !== nextViewer) navigation.changes.clear();
    viewer = nextViewer;
    if (!changed && activeOperator()) {nextRegular.sync(); return false;}
    nextRegular.clear();
    operator = hc.actor;
    lastMissing = interruptedMissing = null;
    grid.readCarry?.withdrawOffer();
    // A submitted write still owns its receipt when the same staff ID is deactivated.
    if (changed || !busy && !pending) form.actorTurn++;
    refreshStartBasis();
    grid.setPrnMinutes(false);
    grid.refreshPrepUndo?.();
    openingPrevious = false;
    finishPreviousRead(doReading);
    returningPatient = null;
    if (changed) starts.querySelector(".rx-start-manual")?.remove();
    else {
      staffHold = {reloadSources: true};
      form.refreshDraftAvailability?.();
      form.invalidatePatient();
    }
    menu.close(false);
    views.reset();
    comparisonList = {};
    defaults?.invalidate({keepApplied: true});
    // Selecting an operator retires the cursor and approvals, not the obligation
    // to verify a prescription whose return check is still outstanding.
    clearResume(changed && resume.ready() ? null : entryOwner());
    previewTurn++;
    grid.clearDispensingDays();
    refreshProblems();
    closeOriginal();
    // 職員が代われば前の職員のページ位置は引き継がない。
    originalPageAnchor = null;
    originalPageOffset = 0;
    sourcePicker.hidden = true;
    sourcePicker.replaceChildren();
    sourceTurn++;
    regular?.clear();
    mixed.hidden = true;
    mixed.replaceChildren();
    institution.removeAttribute("list");
    return true;
  };
  const reloadActorSources = () => {
    sourcePicker.reload();
    if (!current && !copiedFrom && !options.origin) loadSources();
  };
  form.refreshStaff = () => {
    if (!form.refreshActorRead() && staffHold) resume.activate();
  };
  form.refreshActor = () => {
    if (!form.refreshActorRead() || !activeOperator() || !form.isConnected || hc.patient !== patientId || busy || blocked) return;
    if (!staffHold) {
      reloadActorSources();
      allergies.reload();
    }
    resume.activate();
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
    const menuKey = (event.key === "Enter" && event.altKey) || event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey);
    const submitKey = event.key === "Enter" && (event.ctrlKey || event.metaKey);
    if ((menuKey || submitKey) && target.name === "usage" && target.closest(".rx-rp")?.directions.choosing()) {
      event.preventDefault();
      return;
    }
    const tag = rxTag(target);
    const text = tag === "textarea", date = ["date", "datetime-local"].includes(target.type);
    if (event.key === "Enter" && event.repeat && (!text || event.ctrlKey || event.metaKey)) {
      event.preventDefault(); return;
    }
    if (submitKey) {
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
    if (menuKey) {
      const row = rxDrugForField(target);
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
    refreshStart();
    refreshNext();
    // The user may have returned before the history refresh released the editor.
    if (!state) resume.activate();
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
  const confirmation = remaining => rxConfirmation(patientId, current, (confirmed, receive) => {
    nextRegular.clear();
    current = confirmed;
    // Period confirmation advances the edition without replacing the medicine rows.
    grid.savedComparison.clear();
    for (const row of grid.rows()) row.refreshEvidence();
    receive();
    grid.medication.load(current);
    showState();
    bindPrescription();
    views.refresh();
    return onSaved(current, {remaining});
  }, form, state => {
    lock(state);
    if (!state) for (const row of grid.rows()) row.refreshEvidence();
  }, openLatest, period);
  if (current) {
    const status = confirmation([]);
    if (status.startPosition) {
      const row = grid.rows().find(item => item.loadedPosition === status.startPosition);
      const rp = row && grid.rpOf(row);
      if (rp && grid.rowsOf(rp).length === 1 && !rp.inputs.started_on.value) {
        const sameEdition = grid.sameEdition();
        const valid = grid.changeScope();
        const jump = el("button", "開始日へ", "button rx-missing-start", {type: "button"});
        const target = {row, key: row.dataset.key, period: rp};
        jump.onclick = () => {
          if (!jump.isConnected || jump.disabled || !resume.ready() || !valid()) return;
          if (!sameEdition() || rp.inputs.started_on.value || snapshot() !== baseline) {
            navigation.explain("処方の版か入力が変わりました。現在の開始日を確認してください。", heading);
            return;
          }
          navigation.move(target);
        };
        status.append(jump);
      }
    }
    if (status.querySelector("button")) context.insertBefore(after, next);
    after.append(status);
    refreshStart();
  }
  function recheckPatient() {
    const retry = el("button", "患者情報の表示を更新する", "text-button rx-reload-person", {type: "button"});
    retry.onclick = async () => {
      if (busy || retry.disabled) return;
      retry.disabled = true;
      await form.reloadPatient();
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
  function patientConflict(periodLabel = null) {
    // Enter and the period button must not reuse the refused clinical review.
    form.invalidatePatient();
    if (periodLabel) {
      periodLabel.textContent = "";
      message.textContent = "服用期間を確定できませんでした。患者情報を更新して、内容を確認してください。";
    } else if (current && grid.rpSplit) {
      message.textContent = "訂正は保存していません。患者情報を更新し、訂正元の処方と照会の回答を読み直してください。";
    } else if (current) message.textContent = "訂正は保存していません。患者情報を更新して、入力内容を確認してください。";
    else if (copiedFrom) {
      message.textContent = "患者情報または写し元の処方が変わったため、登録していません。入力は残っています。";
      if (selectedSource && (retrySources || !sources.includes(selectedSource))) message.textContent += sourceAdvice();
    } else message.textContent = "患者情報が変わったため、登録していません。入力は残っています。";
    recheckPatient();
  }
  const showProblems = (issues, focus = true) => {
    const available = grid.changeScope();
    return problems.show(issues, {focus, jump: (issue, link) => {
      if (!available() || !problems.summary.contains(link)) return;
      navigation.move(issue, {label: "入力エラー", restore: same => ({
        field: same && problems.linkFor(issue.input),
        heading: problems.summary.hidden ? heading : problems.summary,
        reason: "この欄は現在の入力エラーの一覧にありません。"
      })});
    }});
  };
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
    if (!resume.activate()) {
      message.textContent = "処方の最新版を確認してから、もう一度お試しください。入力は残っています。";
      return;
    }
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
      message.textContent = regularCopy ? "患者・職員・閲覧範囲が変わりました。「受付・処方元」で前回の定期を選び直してください。" :
        "読み取り時の患者と職員を確認できません。登録せず、入力を残しています。";
      return;
    }
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const actor = hc.actor;
    const scope = rxWriteScope(form, patientId, current);
    const reportPermission = () => {
      message.textContent = "処方を保存していません。入力は残っています。編集権限を確認してください。";
      if (scope.current() && rxShown(form) && navigation.canFocus()) focusReadingStart(next);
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
    const sameEdition = rxEditionScope(grid.viewSource);
    const approval = resume.approval();
    const mayReview = () => canSend(scope) && scope.writable() && sameEdition() && resume.ready();
    const stillReviewing = () => approval.current() && mayReview() && samePatient() && (current || !linkage?.expired());
    const endReview = reason => {
      entryPhase = "";
      showState();
      lock(false);
      if (!scope.writable()) return reportPermission();
      if (!scope.current()) return;
      if (samePatient() && mayReview()) resumePreview();
      if (!approval.current()) message.textContent = "処方は送信していません。もう一度内容を確認してください。";
      else if (reason) message.textContent = reason;
    };
    lock(true);
    entryPhase = "reviewing";
    showState();
    let choice;
    try {
      retireStarts();
      // Committing from a field can start its blur read. Review the settled values, never a second live read.
      await approval.prepare(() => Promise.all(grid.rps().map(rp => rp.settleReads())));
      if (!stillReviewing()) return endReview("患者情報か操作者が変わりました。もう一度、入力内容を確認してください。");
      if (missing()) {entryPhase = "invalid"; showState(); if (busy) lock(false); return;}
      if (previewTimer) clearTimeout(previewTimer);
      previewTimer = null;
      previewTurn++;
      const capture = () => {
        const plan = grid.mixPlan(), submission = captureSubmission(values(plan));
        const revision = grid.displayRevision();
        return {plan, submission, reviewCurrent: () => stillReviewing() && revision() && submission.matches()};
      };
      let entry = capture();
      if (!current && !entry.submission.periods) return endReview("患者情報と操作者を確認してください。");
      // A later opening must not reuse this decision, even when every field was restored.
      if (!current) periodGeneration++;
      let checked = await approval.prepare(() => inspectEntry(entry.submission, entry.reviewCurrent));
      if (!checked) {
        if (!stillReviewing() || !adopted?.matches()) return endReview("入力が変わりました。もう一度確認してください。");
        if (missing()) {entryPhase = "invalid"; showState(); if (busy) lock(false); return;}
        entry = capture();
        checked = await approval.prepare(() => inspect(entry.submission, {entry_summary: true}));
      }
      const {plan, submission, reviewCurrent} = entry;
      // A validated preview can omit an empty list. Keep the editor's distinction
      // between no instructions, a cleared list and a missing or unreadable history.
      const instructionState = rxInstructionState(grid.displayRx());
      const {input, before, submitted, positions, rows} = submission;
      const books = checked?.three_layer?.dispensing_sources;
      const medicationReview = checked?.medication_changes && reviewCurrent() ?
        await approval.prepare(() => grid.medication.review(checked)) : [];
      const sameInput = reviewCurrent();
      const retired = sameInput && retireComparison(books);
      if (!sameInput || retired) {
        return endReview(retired ? "調剤資料が更新されました。もう一度確認してください。" :
          "確認中に入力か患者情報が変わりました。もう一度確認してください。");
      }
      receiveIssues();
      read?.duplicate(checked.duplicate);
      showMatches(checked);
      drawComparison(checked, submission);
      const checkPackaging = data => {
        const problem = grid.onetime?.copyProblem(data.onetime_carry);
        if (problem) throw Object.assign(new Error(problem), {packagingProblem: true});
        return data;
      };
      checkPackaging(checked);
      // Once validated, only an applied restoration still requires a carry.
      // Manual packaging and undo can share the very same source_binding.
      const needsCarry = checked.onetime_carry?.action === "restore" && Boolean(grid.onetime?.copyProblem());
      const method = current ? current.entry_method : copiedFrom ? "copy" : options.origin?.kind || "manual";
      const rpTotal = new Set(input.lines.map(line => line.rp_no)).size;
      const dated = read ? options.read : current?.entry_method === "read" || current?.dispensed_on ? current : null;
      const dates = dated ? rxReadDates(checked.header, dated) : [["処方日", input.issued_on]];
      const previous = reviewReturn?.sameEdition() && rxInputTarget(grid, reviewReturn.target) && reviewReturn.target;
      const corrections = rxReviewCorrections(grid, submitted, previous);
      const mixReview = current && checked.mix_recheck !== undefined &&
        rxReviewMixAmounts(checked.mix_recheck, submitted, corrections);
      if (mixReview?.blocked) {
        endReview(mixReview.blocked.warning);
        if (stillReviewing() && submission.matches()) navigation.move(mixReview.blocked);
        return;
      }
      dates[0] = corrections.field(dates[0], {input: issued});
      const institutionField = input.institution ? ["医療機関", input.institution] :
        corrections.field(["医療機関", "未入力"], {input: institution});
      const details = [identity(), ...form.safetyFields(), ...dates, ["受付日時（日本時間）", input.received_at.replace("T", " ")],
        ["定期・臨時", RX_KINDS[input.prescription_kind]], ["登録方法", RX_METHODS[method || ""]], institutionField,
        ["診療科", input.department], ["処方医", input.prescriber], ["メモ", input.note], ["剤と薬剤", `${rpTotal}剤・${input.lines.length}件`],
        ["作成される記録", current ? "既存の処方を更新（新規受付 +0・調剤作業 +0）" : "処方 +1・調剤作業 +1"]];
      if (current?.period_confirmed_at && checked.period_confirmation_kept !== undefined) {
        details.splice(1, 0, ["訂正後の服用期間", checked.period_confirmation_kept ? "確定済みのままです。" :
          checked.carryover_invalidated ? "前回から採用した日付の根拠が変わります。日付は残り、処方全体が確定待ちに戻ります。" :
            "処方全体が確定待ちに戻ります。"]);
      }
      if (reviewReturn && !previous) details.splice(1, 0,
        ["修正した項目", "処方の版か対象が変わりました。今回の内容を確認してください。"]);
      const link = dispensingLink();
      if (link) {
        const {source} = checked.dispensing_link;
        details.push(["調剤資料の関連付け", [`調剤日 ${source.dispensed_on}`, source.source_institution, source.source_department,
          source.read_source_id ? `資料ID ${source.read_source_id}・第${source.version}版` : "撮影した電子お薬手帳QR"].filter(Boolean).join("　")]);
      }
      if (grid.rpSplit) details.push(...grid.splitEvidence.review());
      grid.instructionReviewFields().forEach((pair, i) => {
        details.push(corrections.field(pair, {kind: "instructions", item: grid.instructions[i]}));
      });
      const packaging = grid.onetime?.review();
      const outlookField = packaging ? ["今回だけの包装", packaging] : ["次回の定期", ""];
      details.push([...outlookField, () => el("div", null, "", packaging && el("p", packaging),
        nextRegular.register(checked, submission, reviewCurrent))]);
      if (read) details.push(...read.review(checked));
      if (!current && defaults?.review) details.push(["調剤の初期値", defaults.review]);
      if (!current && !transferNotes.hidden) {
        for (const notice of transferNotes.children) details.push(["写し元の転院", notice.textContent]);
      }
      if (!current && !priorNotes.hidden) {
        for (const row of priorNotes.querySelectorAll("p")) details.push(["前回の参考情報", row.textContent]);
      }
      if (copiedFrom && !current) {
        const dispensed = grid.viewSource()?.dispensed_on;
        const sourceInfo = [
          copiedFrom.issued_on && dayLabel(copiedFrom.issued_on),
          dispensed && `手帳の調剤日 ${dayLabel(dispensed)}`,
          `処方ID ${copiedFrom.id}・第${copiedFrom.version}版`,
        ].filter(Boolean).join("　");
        details.push([regularCopy ? "前回の定期の写し元" : selectedSource ? "前回Doの写し元" : "履歴で選んだ写し元の処方",
          `${sourceInfo}（加工可否・注射流量・服用期間は今回の処方として確認）`]);
        if (regularCopy) details.push(["写した定期薬", [rxRegularCount(checked.regularSource),
          ...rxRegularExceptions(checked.regularSource)].join("　")]);
      }
      grid.rps().filter(rp => grid.rowsOf(rp).some(row => row.inputs.drug_name.value.trim())).forEach((rp, index) => {
        if (rp.periodWarning.textContent) details.push([`剤${index + 1}の期間`, rp.periodWarning.textContent]);
      });
      const removed = removedInstructions(rows, input);
      details.push(...removed);
      const {periods, decision} = current ? {} : rxRegistrationReview(patientId, checked, () =>
        reviewCurrent() && canSendChoice(box?.checked, false), {
          sourceVersions: dispensingReads, patientCaution: form.patientCaution, submission, pharmacist: canConfirmNew(),
        });
      const box = periods?.box;
      const accept = (confirm = box?.checked) => {
        if (decision) return (removed.length ? "項目を外して" : "") + "別処方として登録" + (confirm ? "・期間確定" : "");
        if (removed.length) return current ? "項目を外して保存" : confirm ? "項目を外して登録・期間確定" : "項目を外して登録";
        if (link) return confirm ? "一緒に登録・期間確定" : "一緒に登録";
        return current ? "変更を保存" : confirm ? "登録して服用期間を確定" : "処方を登録";
      };
      const displayLines = checked.lines.map((line, index) => ({
        ...line, selectedIngredient: rows[index].selectedIngredient, selectedProduct: rows[index].selectedProduct,
        // collect() already removed the proposed releases from the submitted lines.
        pendingMixRelease: plan.changes.has(rows[index].line.mix_no),
      }));
      const reviewed = {...input, ...checked, lines: displayLines, instruction_state: instructionState};
      const inspection = rxDoseTable(() => reviewed, corrections.inspect, grid.viewContext(true));
      const controls = [rxTable(displayLines, reviewed, "", corrections.edit), inspection,
        ...comparisonParts(checked, submission, {reviewing: true})];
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
          el("p", "交付後に電子お薬手帳QRから登録した処方があります。同じ処方なら登録を中止し、処方履歴から訂正してください。"),
          ...later.map(match => rxMatchSummary(match, true)),
          el("label", null, "rx-confirm-periods", separate, el("span", "原本で別の処方と確認しました")));
        controls.unshift(reminder);
      }
      if (box) {
        box.onchange = () => {
          const send = box.closest?.("form")?.querySelector(".button-primary");
          if (send) send.textContent = accept();
        };
      }
      if (periods) controls.unshift(periods.node);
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
      if (mixReview) controls.unshift(...mixReview.controls);
      controls.push(...medicationReview, rxLabeled("調剤方法を変えた理由（任意・200字まで）", prepReason));
      if (checked.instruction_comparison?.items?.length) {
        controls.push(el("div", null, "rx-instruction-comparison-review",
          el("h3", "追加指示の比較"), grid.instructionComparisonList(checked.instruction_comparison)));
      }
      // Medication changes have no inline correction, so they keep their own jumps.
      const medicationTargets = grid.medication.targets();
      if (medicationTargets.length) controls.push(el("div", null, "rx-review-jumps", {role: "group", "aria-label": "該当欄を直す"},
        ...medicationTargets.map((target, i) => corrections.jump(`薬の変更${i + 1}を直す`,
          {input: target, open: () => target.click()}))));
      const sample = !current && counter?.review();
      const recheck = selected => inspect(submission, selected).then(checkPackaging);
      const joined = link && rxJoinedDecision(patientId, checked, link, decision, periods,
        () => reviewCurrent() && canSendChoice(box?.checked, true), recheck, rxEqual, defaults?.conflict);
      activeReview = joined || (current && {invalidate: () => inspection.closest("dialog")?.close()});
      choice = await approval.review({
        prescriptionPages: true,
        title: current ? "処方の変更を確認" : "処方の登録を確認", fields: details, controls,
        accept: accept(), acceptSize: box ? accept(true) : null, decision: joined || decision,
        collect: problems => {
          if ((release && !release.checked) || (carry && !carry.checked) || (separate && !separate.checked)) return null;
          const mixChecks = mixReview && mixReview.collect();
          if (mixReview && !mixChecks) return null;
          const registration = (joined || decision)?.collect(problems);
          if ((joined || decision) && !registration) return null;
          if (box?.checked && (box.disabled || !periods.review?.can_confirm)) return null;
          return {confirm: box?.checked, prepReason: prepReason.value.trim(), registration, mixChecks};
        },
      }, decision?.dismissMatches);
      nextRegular.back();
      if (joined?.conflict) throw joined.conflict;
      const accepted = !choice || await approval.allowed();
      const unchanged = accepted && approval.current() && mayReview() && reviewCurrent() &&
        !(current && dispensingReads?.superseded(books)) && canSendChoice(choice?.confirm, joined);
      const edit = corrections.choice();
      reviewReturn = null;
      const patientUnchanged = samePatient();
      if (!choice || !unchanged || !patientUnchanged) {
        endReview(choice && (!patientUnchanged ? "患者情報が変わりました。もう一度確かめてください。" :
          !accepted ? "処方は送信していません。もう一度内容を確認してください。" :
          !sameEdition() ? "処方の版か編集権限が変わりました。処方を開き直してください。" :
          "入力内容か操作者が変わりました。もう一度確かめてください。"));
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
          } else if (unchanged && patientUnchanged) save.focus();
        }
        return;
      }
      const op = current ? "pharmacy/prescription.update" : "pharmacy/prescription.create";
      const body = current ? {...asRequest(submission), ...review} : {
        ...asRequest(submission), ...submission.periods, expected_period_digest: periods.review.digest,
        ...(review.expected_allergies_digest ? {expected_allergies_digest: review.expected_allergies_digest} : {}),
      };
      if (current && choice.mixChecks?.length) body.mix_recheck = choice.mixChecks;
      if (input.regular_copy) body.values.regular_copy = checked.regular_copy;
      if (joined || decision) {
        if (!choice.registration) throw new Error("別処方として登録する理由を確認してください。");
        Object.assign(body, choice.registration);
      } else body.expected_digest = checked.digest;
      // A separate reason first binds the period evidence here. Otherwise the
      // last preview must match the digest already approved, including any pairs.
      const separateReason = decision && !joined;
      if (separateReason || needsCarry) {
        const {expected_digest, expected_period_digest, ...selected} = choice.registration || {};
        const fresh = await approval.prepare(() => recheck(selected));
        if (!reviewCurrent() || !canSendChoice(choice.confirm, joined) ||
            !rxEqual(fresh.period_review, periods.review) || !rxEqual(fresh.registration, checked.registration) ||
            !rxEqual(fresh.regular_copy, checked.regular_copy) ||
            !separateReason && fresh.digest !== body.expected_digest) {
          return endReview("処方か服用期間の根拠が変わりました。もう一度確認してください。");
        }
        body.expected_digest = fresh.digest;
      }
      if (choice.prepReason) body.prep_reason = choice.prepReason;
      if (body.rp_split) {
        const verified = await approval.prepare(() => grid.splitEvidence?.compare(true));
        if (!verified || !reviewCurrent() || !canSendChoice(choice.confirm, joined) ||
            dispensingReads?.superseded(books)) {
          return endReview(splitSaveWarning);
        }
      }
      if (sample) body.entry_stats = sample;
      if (!current && choice?.confirm) body.confirm_periods = true;
      const key = !current && newRequestKey();
      if (!current && (input.regular_copy || body.onetime || body.prep_default) && !key) throw new Error("登録の再送に必要な識別子を作成できません。画面を開き直してください。");
      const at = Date.now();
      if (key) body.request_key = at + "-" + key;
      return send({op, body, scope, actor, before, review, checked, at, positions});
    } catch (error) {
      if (!approval.current()) return endReview();
      if (error.packagingProblem) {
        temporaryWarning = error.message;
        endReview(temporaryWarning);
        if (choice && scope.visible() && samePatient() && navigation.ready()) focusReadingStart(next);
        return;
      }
      return reportFailure(error, scope.visible);
    } finally {activeReview = null; nextRegular.back();}
  };
  const reportFailure = async (error, active, positions = error.positions) => {
    nextRegular.clear();
    // A history receipt can retire just this choice while its check is in flight.
    if (error.dispensingChanged && !current && linkage?.expired()) {
      entryPhase = "";
      showState();
      lock(false);
      return;
    }
    const conflict = error.code === "version_conflict" || (current && error.code === "prescription_voided");
    entryPhase = !current && entryPhase === "saving" && error.code === "outcome_unknown" ? "unknown" :
      conflict ? "conflict" : error.fields?.length ? "invalid" : "";
    showState();
    comparisonFailed();
    outlook.replaceChildren(el("h3", "前回との違い"), el("p", "もう一度確認すると、比較結果を表示します。", "hc-quiet"));
    // Settle the write even under the screen curtain. In particular an unused
    // request key ends the resend lock before the return check can start.
    saveFailed(error, save, message, !current);
    blocked = save.disabled;
    const reason = readError(error);
    if (reason) {
      message.textContent = reason;
    } else if (conflict) {
      const visible = () => resume.ready() && active();
      if (current) await rxResolveConflict(resume, current, active, message, openLatest, () => patientConflict(), period, true);
      else {
        if (selectedSource && visible()) {
          regular?.clear();
          await loadSources(null, resume.approval());
        }
        if (visible()) {
          patientConflict();
          if (regularCopy && message.textContent.includes("患者または前回の処方が変わったため")) {
            message.textContent = "患者または前回の処方が変わったため、登録していません。入力を残しています。前回の定期を選び直してください。";
          }
        }
      }
      if (!visible()) {
        deferConflict(error, active);
        lock(false);
        return;
      }
    }
    if (error.fields?.some(field => ["expected_digest", "registration_choice", "expected_period_digest", "period_review"].includes(field))) {
      message.textContent = "処方内容・薬品の照合結果・比較先のいずれかが変わりました。入力を残しています。もう一度確認してください。";
      changed();
    }
    if (error.fields?.includes("request_key")) message.textContent = "受付番号を照合できません。端末の日時と登録済みの処方を確認してください。";
    lock(false);
    if (reason && blocked && active() && (canFocusCareTarget() || form.contains(document.activeElement))) {
      focusReadingStart(next);
    } else if (!blocked && active()) {
      await locateChangedStarts(error, active);
      if (!active()) return;
      receiveIssues(positions, error.fields, true);
      if (reason && reason === defaults?.error && navigation.ready()) focusField(defaults.undoTarget());
    }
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
        !canSend(pending.scope) || !pending.scope.writable() ||
        !canSendChoice(pending.body.confirm_periods, pending.body.dispensing_link) ||
        pending.before !== snapshot() ||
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
    const matchesPeriod = record => {
      if (!current) return body.confirm_periods ? rxPeriodConfirmed(record, approved.actor) :
        record.period_confirmed_by == null && record.period_confirmed_at == null;
      if (checked.period_confirmation_kept === undefined) return true;
      return checked.period_confirmation_kept ?
        record.period_confirmed_at === current.period_confirmed_at && record.period_confirmed_by === current.period_confirmed_by :
        record.period_confirmed_at == null && record.period_confirmed_by == null;
    };
    let offerRegular;
    const receive = beginEdition();
    nextRegular.clear();
    entryPhase = "saving";
    showState();
    try {
      const result = await rxWrite(form, save, () => saveRecord(op, body, "prescription_id", current, patientId, (record, response) =>
        rxMatchesReview(record, checked) && (!grid.onetime || grid.onetime.matches(record, body.onetime)) &&
          (!body.values.regular_copy || record.copied_from === body.values.copied_from &&
          record.copy_origin?.kind === "previous_do" && record.copy_origin.source_version === body.expected_source_version) && (!body.dispensing_link ||
          rxDispensingReceipt(response.dispensing_source, record, body.dispensing_link)) && (!body.read || record.entry_method === "read" &&
          record.dispensed_on === options.read.dispensed_on && record.read_source_kind === options.read.source_kind &&
          record.read_source_version === options.read.source_version) &&
        matchesPeriod(record)));
      offerRegular = selectedSource?.prescription_kind === "temporary" && regular?.mayHave(selectedSource);
      current = result.record;
      regularCopy = regularOwner = retainedStarts = null;
      receive();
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
        message.textContent = "登録結果が不明です。通信が戻ったら同じ受付番号で再送できます。";
      } else stopResending("再送できません。");
      lock(false);
      if (approved.scope.visible() && (canFocusCareTarget() || form.contains(document.activeElement))) focusReadingStart(next);
      return;
    } finally {
      request?.finish();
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
    carry?.reset();
    defaults?.remove();
    delete grid.defaultPrep;
    priorNotes.remove();
    transferNotes.remove();
    applicable = null;
    readFocus.reset();
    comparedBooks = current.three_layer?.dispensing_sources;
    drawComparison(null);
    grid.onetime?.start({current});
    grid.savedComparison.clear();
    grid.saved(current);
    grid.loadInstructions?.(current.instructions, {mode: "edit"});
    grid.medication.load(current);
    refreshProblems();
    // Loading the instructions retires the view drawn when the rows were replaced.
    views.refresh();
    rowDraft?.reset();
    saved();
    delete received.dataset.draftClock;
    bindPrescription();
    doButton.hidden = true;
    // A replaced draft did not use its source. A successful save can become the next read's latest prescription.
    if (body.values.regular_copy) {
      usedSources.add(rxDoSourceKey(selectedSource));
      for (const n of body.values.regular_copy.positions) if (n) usedSources.add(`${copiedFrom.id}:${copiedFrom.version}:${n}`);
    } else if (selectedSource) rememberSource(selectedSource);
    regular?.clear();
    mixed.hidden = true;
    const remaining = availableSources();
    if (offerRegular && current.prescription_kind === "temporary") {
      remaining.push({...selectedSource, regularOnly: true});
    }
    after.replaceChildren(confirmation(remaining));
    stages.select("review");
    const nextLabel = source => {
      if (source.regularOnly) return `続けて ${rxDoSourceTitle(source)} の前回の定期を探す`;
      const title = [rxDoSourceTitle(source), source.issued_on && dayLabel(source.issued_on)].filter(Boolean).join(" ");
      return `続けて ${rxDoLabel(source, title)}をDo`;
    };
    const nextSources = remaining.map(source =>
      el("button", nextLabel(source), "button rx-do-next",
        {type: "button", disabled: true, onclick: () => {
          const active = () => !busy && !blocked && approved.scope.current() && checkDoPermission();
          if (!active()) return;
          return leaveEditors(form, () => {
            if (!approved.scope.current() || !checkDoPermission()) return;
            const fresh = rxForm(patientId, null, onSaved, {doFrom: source.regularOnly ? null : source, used: [...usedSources],
              dispensingReads: options.dispensingReads});
            form.parentNode.insertBefore(fresh, form);
            form.remove();
          }, {current: active}).catch(fail);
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
