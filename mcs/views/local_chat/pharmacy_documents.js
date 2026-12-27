"use strict";
// The visit report (pharmacy.visit_report): the records it cites and what its first version cannot make.
// Its opener (open, visitReportMaker below) is registered with the form switch (documentOpener), so the old
// 「報告を作る」 and the new entry never show together.
// A cited visit record, prescription or insurance period opens that very row in the patient's register, as a search
// hit does; the visit day and its purpose open that visit on the patient's visits tab (its day from the document).
const visitReportOpenVisit = (row, record) => {
  const date = record.values?.visit_date;
  return setScreen("patients", {patient: record.patient_id, tab: "visits",
    ...(typeof date === "string" && date ? {section: {visit: row, date}} : {})});
};
// 「載せない処方」: the rule's prescriptions for this visit as check boxes, read from the making materials of the cited
// visit record. A stored number that is not among them stays checked and is named, so nothing passes unseen; unchecking
// it drops it. The boxes for stored numbers are drawn at once, so the shared draft guard sees only what a person changed.
function visitReportExcludedInput(entry, value, id, record) {
  const holder = el("input", null, "", {type: "hidden", id, name: entry.item});
  holder.value = documentControlText(entry, value);
  const list = el("ul", null, "visit-report-excluded");
  const status = el("p", "載る処方の候補を読み込んでいます…", "hc-quiet", {role: "status"});
  const node = el("div", null, "visit-report-excluded-field", {role: "group", "aria-labelledby": `${id}-label`},
    el("p", "印を付けた処方は書面に載りません。", "hc-quiet"), list, status, holder);
  const boxes = new Map(), names = new Map();
  const stored = () => holder.value.split("\n").map(line => line.trim()).filter(Boolean);
  const write = () => {holder.value = [...boxes].filter(([, box]) => box.checked).map(([key]) => key).join("\n");};
  const add = key => {
    const box = el("input", null, "", {type: "checkbox", id: `${id}-${key}`, value: key});
    box.addEventListener("change", write);
    const text = el("span", `処方 ${key}`);
    names.set(key, text);
    boxes.set(key, box);
    list.append(el("li", null, "", el("label", null, "hc-field hc-check", {htmlFor: box.id}, box, text)));
    return box;
  };
  let known = null;
  const name = key => {
    const found = known?.find(item => String(item.prescription_id) === key);
    names.get(key).textContent = found ? [found.issued_on, found.institution, found.department,
      VISIT_REPORT_KINDS[found.prescription_kind] ?? found.prescription_kind].filter(Boolean).join(" ・ ") + `（処方 ${key}）` :
      known ? `処方 ${key}（この訪問の載る処方の候補にありません。外す意味が無いので、印を外してください）` : `処方 ${key}`;
  };
  const sync = () => {
    const chosen = new Set(stored());
    for (const key of chosen) if (!boxes.has(key)) add(key);
    for (const [key, box] of boxes) {box.checked = chosen.has(key); name(key);}
  };
  sync();
  const recordId = Object.values(record.evidence || {}).flat().find(ref => ref?.[0] === "pharmacy.visit_record")?.[1];
  if (!Number.isSafeInteger(recordId)) {
    status.textContent = "元の訪問記録が分からないため、載る処方の候補を出せません。";
    return {node, input: holder, sync};
  }
  const permit = documentIntent(record.patient_id);
  api("hc/pharmacy/visit-report-materials", {record_id: recordId}).then(materials => {
    if (!node.isConnected || !permit() || materials?.record?.record_id !== recordId ||
        materials.record.patient_id !== record.patient_id || record.visit_id != null && materials.visit?.visit_id !== record.visit_id) {
      status.textContent = "処方の候補を照合できませんでした。書面を開き直してください。";
      return;
    }
    known = materials.prescriptions?.items || [];
    for (const item of known) if (!boxes.has(String(item.prescription_id))) add(String(item.prescription_id));
    for (const key of boxes.keys()) name(key);
    status.textContent = known.length ? "" : "この訪問で載る処方はありません。";
  }, () => {
    if (node.isConnected && permit()) status.textContent = "載る処方の候補を読み込めませんでした。書面を開き直してください。";
  });
  return {node, input: holder, sync};
}

// The report's own mark is independent of the visit note, printing and provision.
// Opening the report alone never reads this history or writes a decision.
function visitReportCopies(record, onChanged, intent) {
  const id = record.document_id, patient = record.patient_id;
  const list = el("div", null, "document-provisions", {tabIndex: -1});
  const panel = el("details", null, "report-copy output-breakdown actor-restricted",
    el("summary", "この報告書を薬歴へ写した記録"), list);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const valid = state => state?.patient_id === patient && state.document_id === id && state.version === record.version &&
    state.confirmed_version === record.confirmed_version && state.digest === (record.confirmed?.digest || record.digest) &&
    state.recipient && state.revision && Array.isArray(state.marks);
  let saving = false;
  async function load(focus = false) {
    if (saving) return;
    const active = intent();
    const {current, signal} = reads.begin(() => panel.open && panel.isConnected && active());
    list.replaceChildren(el("p", "記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {record: state} = await api("hc/pharmacy/report-copy", {id}, {signal});
      if (!current()) return;
      if (!valid(state)) {
        list.replaceChildren(el("p", "報告書の版が変わりました。文書を開き直してください。", "hc-caution"));
        return;
      }
      draw(state, current);
      if (focus) list.focus();
    } catch (error) {
      if (current()) list.replaceChildren(readProblem("転記の記録を読み込めませんでした。", error, () => load(true)));
    }
  }
  function draw(state, current) {
    const signed = () => state.actor && state.actor === hc.actor && canWriteNonclinical();
    const update = async () => {if (current()) {onChanged?.(); await load(true);}};
    const action = recordActions("報告書の転記の記録", update);
    const revoked = new Set(state.marks.map(mark => mark.reverses));
    const recipient = documentRecipientText(state.recipient);
    const rows = [];
    const decide = mark => {
      const number = mark?.confirmed_version || state.confirmed_version;
      const body = {id, confirmed_version: number, expected_version: state.version, expected_digest: state.digest,
        expected_revision: state.revision, ...(mark ? {copy_id: mark.copy_id} : {token: state.token})};
      const name = mark?.patient_name || state.patient_name || record.header.patient.name;
      const fields = [["患者", `${name}（ID ${patient}）`], ["宛先", mark?.recipient ? documentRecipientText(mark.recipient) : recipient],
        ["文書", `${id} ・ 確定 第${number}版`]];
      if (mark) fields.push(["記録番号", String(mark.copy_id)], ["記録した日時", postTime(mark.created_at)]);
      return action.submit({op: mark ? "pharmacy/report-copy.reverse" : "pharmacy/report-copy.mark", body,
        review: {title: mark ? "この転記の記録を打ち消しますか" : "この報告書を薬歴へ写しましたか", fields,
          description: mark ? "元の記録を残し、打ち消したことを記録します。薬歴の内容は変わりません。" :
            "ご自身がこの版を薬歴へ写した場合だけ記録してください。電子薬歴への書き込みや、提供の記録は行いません。",
          controls: mark ? [] : [documentPaper(record)], accept: mark ? "記録を打ち消す" : "写したことを記録する"},
        verify: data => data?.record?.document_id === id && data.record.confirmed_version === number &&
          data.record.reverses === (mark?.copy_id ?? null) && Number.isSafeInteger(data.record.copy_id),
        hold: () => {saving = true; return () => {saving = false;};},
        saved: mark ? "転記の記録を打ち消しました。" : "この報告書を薬歴へ写したことを記録しました。"},
      {guard: () => current() && signed(), pending: "報告書の転記の記録"});
    };
    for (const mark of state.marks) {
      const by = hc.staff.find(person => person.staff_id === mark.actor_staff_id);
      const reversed = revoked.has(mark.copy_id);
      const text = mark.reverses ? `記録 ${mark.reverses} の打ち消し` :
        `記録 ${mark.copy_id} ・ 転記${reversed ? "（打ち消し済み）" : ""}`;
      rows.push(el("li", [`第${mark.confirmed_version}版`, text, postTime(mark.created_at),
        by ? staffRef(by)[1] : "職員ID " + mark.actor_staff_id].join(" ・ ")));
      if (!mark.reverses && !reversed && signed() && mark.actor_staff_id === state.actor) {
        action.controls.append(el("button", `第${mark.confirmed_version}版の記録 ${mark.copy_id} を打ち消す`,
          "text-button", {type: "button", onclick: () => decide(mark)}));
      }
    }
    const number = state.confirmed_version;
    list.replaceChildren(el("p", `${recipient} ・ 第${number}版` +
      (state.current ? "の転記記録があります。" : "の転記記録は見つかりません。")));
    if (rows.length) list.append(el("ul", null, "document-provision-list", rows));
    if (signed() && state.token && !state.current && record.status === "confirmed") {
      action.controls.prepend(el("button", "薬歴へ写したことを記録", "button", {type: "button", onclick: () => decide(null)}));
    } else if (!state.current && canWriteNonclinical()) {
      list.append(el("p", signed() ? "確定版の宛先と元の記録を確認してください。訂正中は新たに記録できません。" :
        "転記を記録するには職員としてログインしてください。", "hc-quiet"));
    }
    if (action.controls.children.length) list.append(action.box);
  }
  panel.ontoggle = () => {
    if (saving) return;
    if (panel.open) return load();
    reads.cancel();
    list.replaceChildren();
  };
  panel.refreshActor = () => {panel.open = false; reads.cancel(); list.replaceChildren();};
  return panel;
}

// An empty report field is not evidence of an empty visit record. Only offer the
// shortcut for one current, cited visit record. Never infer what was withheld.
function visitReportMissingFinding(record) {
  const item = "patient_specific", refs = record.evidence?.[item];
  if (!record.generated || !record.missing?.includes(item) || !documentBlank(record.values?.[item]) ||
      !record.form?.some(field => field.item === item && field.method === "rule" && field.required) ||
      !Array.isArray(refs) || refs.length !== 1 || refs[0]?.[0] !== "pharmacy.visit_record" ||
      !Number.isSafeInteger(refs[0][1]) || refs[0][1] <= 0 || !Array.isArray(record.changed) || record.problems?.length ||
      documentEvidenceCheck(record)(refs)) return null;
  return {item, ref: refs[0], reason: "「患者個別の確認結果」が空欄です。",
    detail: "聞き取りに登録した文は自動で載りません。必要に応じて訪問記録を訂正し、「下書きを作り直す」を押してください。",
    label: "訪問記録を確認する"};
}

documentKinds["pharmacy.visit_report"] = {
  history: visitReportCopies,
  missingRule: visitReportMissingFinding,
  confirmation: {allowed: rxProfession, note: "確定は薬剤師が行います。", notice: visitReportPeriodCheck},
  suggestion: {purpose: "pharmacy.report_shorten", qualification: "pharmacy.pharmacist", label: "短縮案",
    clear: "全文に戻す", waiting: "記録から残す文を選んでいます…", choose: "紙面に残す文を欄ごとに選んでください。"},
  inputs: {prescription_excluded: visitReportExcludedInput},
  evidence: {"pharmacy.visit_day": {label: "訪問", open: visitReportOpenVisit},
    "pharmacy.hearing": {label: "聞き取りの採用記録", open: (_row, record) => visitReportOpenVisit(record.visit_id, record)},
    "pharmacy.visit_record": {label: "訪問記録", open: (row, record) =>
      openRegisterSearchHit({source: "records", patient_id: record.patient_id, record_id: row}, "records")},
    "pharmacy.coverage": {label: "保険の別", open: (row, record) =>
      openRegisterSearchHit({source: "coverage", patient_id: record.patient_id, coverage_id: row}, "coverage")},
    "pharmacy.visit_purpose": {label: "訪問の目的と依頼", open: visitReportOpenVisit},
    "pharmacy.visit_report_selection": {label: "この訪問で選んだ処方と保険"},
    "pharmacy.prescription": {label: "処方", open: (row, record) =>
      openRegisterSearchHit({source: "prescriptions", patient_id: record.patient_id, prescription_id: row}, "prescriptions")}},
  note: "医師あては主治医だけに作れます。主治医以外の医師・歯科医師あての報告書は、最初の版では作れません。",
  // The report's own heading (header.drafter, fixed at confirmation): the pharmacist who visited under the office, the
  // care manager in charge on the visit day after the patient, and the office's fixed note after the body. An older
  // version without these, or a blank one, adds nothing.
  paper: {date: "報告日", empty: "記載なし", lines: header => {
    const drafter = header.drafter || {}, manager = drafter.care_manager;
    const managerText = manager?.organization ? `${manager.organization}${manager.contact ? `（${manager.contact}）` : ""}` : "";
    return {issuer: [["訪問した薬剤師", drafter.pharmacist]], patient: [["担当ケアマネジャー", managerText]],
      closing: [drafter.footer_note]};
  }},
};

// ---------- Making the visit reports of one confirmed visit record: choose the recipients once, one draft each ----------
// The server decides every rule (materials and prepare); this form only shows them and sends one request. Nothing is
// kept in browser storage, and answers that arrive after the patient or the operator changed are dropped.
const VISIT_REPORT_RELATIONS = {physician: "主治医", caremanager: "ケアマネジャー"};
const VISIT_REPORT_REASONS = {
  care_insurance: "介護保険のため、主治医とケアマネジャーを選んでいます。",
  medical_insurance: "医療保険のため、主治医を選んでいます。",
  transition_initial: "在宅移行の初めの訪問のため、主治医とケアマネジャーを選んでいます。",
  emergency_visit: "緊急の訪問です。訪問を求めた医師は記録から分からないため、宛先は選んでいません。",
  no_coverage: "訪問日の保険の別が登録されていないため、宛先は選んでいません。",
};
const VISIT_REPORT_BLOCKERS = {
  not_confirmed: "訪問記録が確定していません。薬剤師が確定すると作れます。",
  invalid_visit_kind: "この種類の訪問からは報告書を作れません。",
  visit_not_done: "訪問が「実施」になっていません。訪問の状態を確かめてください。",
  pharmacist_required: "訪問した職員が薬剤師として登録されていないため、作れません。訪問した職員を確かめてください。",
  office_profile_missing: "事業所の名前が設定されていないため、作れません。",
};
const VISIT_REPORT_PROBLEMS = {...VISIT_REPORT_BLOCKERS,
  version_conflict: "訪問か記録が変わりました。最新の内容を表示したので、確かめてからもう一度押してください。",
  not_qualified: "「一番伝えたいこと」を書けるのは薬剤師だけです。欄を空にして作るか、薬剤師が操作してください。",
  unlinked_recipient: "宛先の事業所との関係が変わりました。最新の内容を表示したので、宛先を選び直してください。",
  not_found: "この訪問記録を確かめられません。画面を更新してください。",
  report_form_disabled: "新しい様式の報告書は、いま作れない設定になっています。画面を更新してください。",
};
const VISIT_REPORT_STATES = {created: "作成しました", regenerated: "作り直しました", kept: "既にあります", failed: "作れませんでした"};
// materials names a document by its status only (no version number), so the stage is worded here.
const VISIT_REPORT_STAGES = {draft: "下書き", correcting: "訂正中", confirmed: "確定済み"};
const visitReportStage = doc => VISIT_REPORT_STAGES[doc.status] || "状態を確認できない";
const VISIT_REPORT_KINDS = {regular: "定期", temporary: "臨時", "": "定期・臨時の区分は未入力"};
// A recipient's line in the answer: nothing was read again here, so these never say so. The line also says how to go on.
const VISIT_REPORT_RESULT_PROBLEMS = {
  version_conflict: "作っている途中に訪問か記録が変わりました。",
  selection_changed: "下書きを作った後に、書面に載せる内容の選び方が変わりました。",
  evidence_corrected: "下書きを作った後に元の記録（処方・保険の登録など）が変わりました。",
  evidence_missing: "下書きの元の記録が見つかりません。",
  visit_changed: "対象の訪問の日付か状態が変わりました。",
  link_changed: "患者の対応付けが変わりました。",
};
const visitReportResultProblem = code => VISIT_REPORT_RESULT_PROBLEMS[code] || DOCUMENT_PROBLEMS[code] || HC_ERRORS[code] ||
  "作れませんでした。";
const visitReportProblem = code => VISIT_REPORT_PROBLEMS[code] || DOCUMENT_PROBLEMS[code] || HC_ERRORS[code] ||
  "作れませんでした。画面を更新してください。";

function visitReportKeptProblem(document) {
  if (!document.problems?.length) return [];
  const reason = document.problems.includes("evidence_corrected") ? "元の記録が変わりました。" :
    "元の記録や宛先を照合できませんでした。";
  return [el("p", reason + "書面を開き、現在の内容と見比べてください。", "hc-caution")];
}

function visitReportPeriod(chosen) {
  const range = chosen.previous_visit_on ?
    `確定記録のある ${chosen.previous_visit_on} の翌日から ${chosen.visit_on} までの処方を調べました。` :
    `${chosen.visit_on} より前に確定した訪問記録はありません。`;
  const fallback = chosen.state === "latest" ? "訪問日までの最新の定期処方を選びました。" :
    chosen.state === "none" ? "対象の処方は見つかりませんでした。" : "";
  return el("p", `直前の実施日は ${chosen.previous_done_on} です。${range}${fallback}`, "hc-caution");
}

function visitReportPeriodCheck(record, chosen) {
  const excluded = (record.values.prescription_excluded || []).map(key =>
    chosen.issued_on[key] ? `${chosen.issued_on[key]}（処方 ${key}）` : `処方 ${key}（対象外）`);
  const input = el("input", null, "", {type: "checkbox", required: true});
  return el("div", null, "document-check",
    el("strong", `${visitReportRunName(record)}　文書 ${record.document_id} の処方`),
    visitReportPeriod(chosen),
    el("p", `載せない処方　${excluded.join("、") || "なし"}`),
    el("label", null, "review-reason document-check-mark",
      el("span", `文書 ${record.document_id} の対象期間と除外を確認しました`), input));
}

function visitReportPrescriptions(chosen) {
  const lead = chosen.state === "since_previous" ? `前の訪問（${chosen.previous_visit_on}）の後に出た処方を載せます。` :
    chosen.state === "latest" ? (chosen.previous_visit_on ? "前の訪問の後に出た処方が無いため、" : "前の訪問の記録が無いため、") +
      "この訪問日までのいちばん新しい定期の処方を載せます。" :
    "載せる処方の記録がありません。報告書には、何を探して見つからなかったかを書きます。";
  const list = el("ul", null, "visit-report-prescriptions");
  for (const item of chosen.items || []) {
    list.append(el("li", [item.issued_on, item.institution, item.department, VISIT_REPORT_KINDS[item.prescription_kind] ??
      item.prescription_kind].filter(Boolean).join(" ・ ")));
  }
  return el("div", null, "", chosen.previous_done_on ? visitReportPeriod(chosen) : el("p", lead, "hc-quiet"),
    ...(list.children.length ? [list] : []));
}

// One recipient: its check box with the first choice, an existing document (its text stays as it is) and any old-form
// report that has to be seen first.
function visitReportRecipient(entry, index, openFormer) {
  const id = `visit-report-recipient-${index}-${++recordControlId}`;
  const box = el("input", null, "", {type: "checkbox", id, name: "recipient", value: entry.relation});
  box.checked = Boolean(entry.selected);
  const contact = entry.contact ? `（${entry.contact}）` : "";
  const item = el("li", null, "visit-report-recipient",
    el("label", null, "hc-field hc-check", {htmlFor: id}, box,
      el("span", `${VISIT_REPORT_RELATIONS[entry.relation]}　${entry.organization}${contact}`)));
  const held = entry.document;
  if (held?.remove_references_first) {
    box.checked = false;
    box.disabled = true;
    const open = el("button", "前の担当者宛ての下書きを開く", "text-button", {type: "button",
      onclick: () => openFormer(held.document_id)});
    item.append(el("p", `前の担当者宛ての文書 ${held.document_id} に引用があります。宛先を替える前に、薬剤師が引用を外し、残す文を確認して保存してください。`,
      "hc-caution"), open);
    return {item, box, entry, open};
  }
  if (held) {
    const edition = held.retarget ? `・第${held.version}版` : "";
    item.append(el("p", `${visitReportStage(held)}の文書が既にあります（文書 ${held.document_id}${edition}）。` + (held.retarget ?
      "選ぶと、前の担当あての下書きの宛先を今の担当者に替えて使います。人が書いた欄は残り、記録から作る欄は作り直します。" : held.status === "draft" ?
      "この下書きを使います。人が書いた欄（「一番伝えたいこと」を含む）は変えません。" : "この文書には触れません。"), "hc-quiet"));
    if (held.key_message) item.append(el("p", `先頭の文　${held.key_message}`, "visit-report-key-held"));
    if (held.status !== "draft") item.append(...visitReportKeptProblem(held));
    if (!held.retarget && held.status === "draft" && held.problems?.length) {
      item.append(el("p", "作った後に元の記録（処方・保険の登録など）が変わりました。「下書きを作る」で今の内容に作り直します。", "hc-caution"));
    }
  }
  for (const former of entry.former || []) {
    item.append(el("p", `前の担当（${former.contact || "担当者未登録"}）あての${visitReportStage(former)}の文書があります（文書 ${former.document_id}）。` +
      "読むことはできますが、訂正はできません。" + (held ? "" : "選ぶと今の担当者あてに新しく作ります。"), "hc-quiet"));
  }
  let seen = null;
  if (entry.old_reports?.length) {
    const ids = entry.old_reports.map(report => `報告 ${report.report_id}（${report.status === "draft" ? "下書き" : "確定"}）`);
    seen = el("input", null, "", {type: "checkbox", id: `${id}-seen`, name: "old_report_seen"});
    item.append(el("p", `この記録から旧い様式で作った${VISIT_REPORT_RELATIONS[entry.relation]}あての報告があります: ${ids.join("、")}。` +
      "「医師・ケアマネジャーへの報告」で内容を確かめてから作ってください。", "hc-caution"),
      el("label", null, "hc-field hc-check", {htmlFor: seen.id}, seen, el("span", "旧い様式の報告を確かめました")));
  }
  return {item, box, seen, entry};
}

// What prepare answered, one line per recipient. 「書面を開く」 draws that document's editor inside its line, so the
// other lines stay readable, and closing it returns focus to the button. 「作成を終える」 hands the first document to
// done, which closes this form and reads the patient's list again.
function visitReportResults(patientId, results, recipients, done, visit, retry, onChanged) {
  const heading = el("h4", "作成の結果", "", {tabIndex: -1});
  const list = el("ul", null, "visit-report-results");
  const set = visitReportSet({patientId, visitId: visit.visit_id, visitDate: visit.visit_date, changed: onChanged});
  const moved = update => {
    if (set.isConnected) set.follow(update);
    onChanged?.(update);
  };
  for (const result of results) {
    const recipient = recipients.find(entry => entry.relation === result.relation && entry.organization_id === result.organization_id);
    const name = `${VISIT_REPORT_RELATIONS[result.relation]}　${recipient?.organization || `事業所ID ${result.organization_id}`}`;
    const outcome = VISIT_REPORT_STATES[result.state] || result.state;
    const text = result.attempted === false ? "本文は未着手です。訪問か記録が変わりました。" :
      result.state === "failed" ? `${outcome}（${visitReportResultProblem(result.code)}）` : outcome;
    const row = el("li", null, "visit-report-result", el("span", `${name}：${text}`, result.state === "failed" ? "hc-caution" : ""));
    if (result.attempted === false) {
      row.append(el("p", "下書きは残っています。「最新の材料で続きを作る」で宛先と内容を確認してください。", "hc-quiet"));
    } else if (result.state === "failed" && result.document_id) {
      row.append(el("p", "下書きは残っています。下の「最新の材料で続きを作る」を押すか、書面を開いて" +
        "「記録から下書きを作る」か「下書きを作り直す」を押してください。", "hc-quiet"));
    }
    if (result.state === "kept") {
      row.append(el("p", "既にある文書なので、「一番伝えたいこと」を含めて中身は変えていません。", "hc-quiet"));
      row.append(...visitReportKeptProblem(result));
      const held = recipient?.document?.key_message;
      if (held) row.append(el("p", `先頭の文　${held}`, "visit-report-key-held"));
    }
    const opener = el("button", "書面を開く", "text-button", {type: "button", "aria-expanded": "false",
      "aria-label": `${name}の書面を開く`});
    const holder = el("div", null, "visit-report-paper");
    holder.dataset.editingDocument = String(result.document_id);
    opener.onclick = () => {
      if (!holder.firstChild) {
        holder.append(documentEditor(result.document_id, {patientId, visitId: visit.visit_id,
          kind: "pharmacy.visit_report", recipient: recipient || null, onChanged: moved}));
        opener.textContent = "書面を閉じる"; opener.setAttribute("aria-expanded", "true");
        return;
      }
      leaveEditors(holder, () => {
        holder.replaceChildren();
        opener.textContent = "書面を開く"; opener.setAttribute("aria-expanded", "false");
        opener.focus();
      }, {closing: true}).catch(fail);
    };
    row.append(opener, holder);
    list.append(row);
  }
  const section = el("section", null, "visit-report-result-list", {"aria-label": "作成の結果"}, heading, list, set);
  const failed = results.filter(result => result.state === "failed");
  if (failed.length) {
    const again = el("button", "最新の材料で続きを作る", "button", {type: "button"});
    const targets = failed.map(result => VISIT_REPORT_RELATIONS[result.relation]).join("・");
    const changed = results.some(row => row.code === "version_conflict" || row.problems?.length);
    const notice = changed ? `作成を続ける宛先は${targets}です。元の記録や書面に変更がないか、すべての宛先で確認してください。` :
      `作成を続ける宛先は${targets}です。最新の材料と宛先を確認してください。`;
    const review = () => retry(notice, failed);
    again.onclick = () => leaveEditors(section, review, {closing: true}).catch(fail);
    section.append(again);
  }
  const made = results.find(result => result.document_id)?.document_id;
  if (made) {
    const finish = el("button", "作成を終える", "button", {type: "button"});
    finish.onclick = () => leaveEditors(section, () => done(made), {closing: true}).catch(fail);
    section.append(finish);
  }
  return {node: section, heading};
}

// Keep the message and the exact recipients across a re-read, never an earlier check of the old reports.
function visitReportForm(patientId, materials, {reread, done, kept, onChanged}) {
  const form = el("form", null, "hc-form visit-report-form", {noValidate: true});
  const problems = formProblems(form);
  const status = el("div", null, "visit-report-status", {role: "status"});
  const visit = materials.visit, coverage = materials.coverage;
  const insurance = coverage ? `${{medical: "医療保険", care: "介護保険"}[coverage.kind] || coverage.kind}${coverage.care_level ? `（${coverage.care_level}）` : ""}` :
    "未登録";
  form.append(el("h4", "訪問の報告書を作る"), problems.summary, kv([
    ["訪問", `${longDay(visit.visit_date)} ・ ${kindLabel(visit.kind)} ・ 訪問番号 ${visit.visit_id}`], ["保険の別", insurance]]));
  const blockers = materials.blockers || [];
  for (const code of blockers) {
    const line = el("p", VISIT_REPORT_BLOCKERS[code] || visitReportProblem(code), "hc-caution");
    if (code === "office_profile_missing") {
      const settings = el("button", "事業所の設定を開く", "text-button", {type: "button"});
      settings.onclick = () => setScreen("office", {section: "settings"});
      line.append(" ", settings);
    }
    form.append(line);
  }
  const missing = (materials.office_missing || []).filter(key => key !== "name");
  if (missing.length && !blockers.includes("office_profile_missing")) {
    form.append(el("p", "事業所の住所・電話・FAX のうち未設定のものは、書面に出ません。", "hc-quiet"));
  }

  const keyId = `visit-report-key-${++recordControlId}`;
  const key = el("textarea", null, "", {id: keyId, name: "key_message", rows: 4, maxLength: 1000});
  const writerNote = el("small", "薬剤師が書く欄です。空のままでも下書きは作れます。", "hc-quiet");
  const canDraft = canDraftClinical();
  let finished = false;
  form.classList.add("actor-restricted");
  form.refreshActor = () => {
    key.readOnly = finished || !canDraft || !canDraftClinical() || !rxProfession();
    writerNote.hidden = !canDraft || rxProfession();
  };
  form.refreshActor();
  form.append(el("div", null, "hc-field visit-report-key", el("label", "一番伝えたいこと（任意）", "", {htmlFor: keyId}), key,
    el("small", "ここに書いた文は、選んだ宛先の新しい下書きすべての先頭に入ります。後から宛先ごとに直せます。", "hc-quiet"),
    writerNote));

  const permit = patientWriteGuard(patientId);
  const openFormer = id => {
    const pending = documentIntent(patientId);
    return leaveEditors(form, () => done(id), {closing: true,
      current: () => form.isConnected && !finished && !form.inert && permit() && pending() && canDraftClinical()}).catch(fail);
  };
  const recipients = (materials.recipients || []).map((entry, index) => visitReportRecipient(entry, index, openFormer));
  const available = recipients.filter(row => !row.open);
  const set = el("fieldset", null, "hc-group visit-report-recipients", el("legend", "宛先"));
  const reason = kept ? "宛先や引き継ぐ下書きが変わった場合は、選択を外しています。宛先を確認してください。" :
    recipients.some(row => row.open) ? (available.length ? "ほかの宛先は先に作成できます。" : "") :
    VISIT_REPORT_REASONS[materials.selection_reason];
  if (reason) set.append(el("p", reason, "hc-quiet"));
  if (recipients.length) set.append(el("ul", null, "", ...recipients.map(row => row.item)));
  else {
    const organizations = el("button", "患者の関係機関を開く", "text-button", {type: "button"});
    organizations.onclick = () => showHcPatient(patientId, "edit", "organizations");
    set.append(el("p", "関係する事業所（主治医・ケアマネジャー）が登録されていません。", "hc-caution"), organizations);
  }
  for (const other of materials.unsupported || []) {
    set.append(el("p", `${other.label}あての報告書は、この版では作れません。`, "hc-quiet"));
  }
  form.append(set, el("fieldset", null, "hc-group", el("legend", "載る処方"), visitReportPrescriptions(materials.prescriptions || {})),
    visitReportPrepChanges(materials.prep_changes), visitReportContext(patientId));

  const make = el("button", "下書きを作る", "button button-primary", {type: "submit"});
  const result = el("div", null, "visit-report-outcome");
  if (!canDraft) form.append(el("p", "この起動方法では下書きを作れません。サインインしてから作ってください。", "hc-quiet"));
  else if (!blockers.length && available.length) form.append(make);
  form.append(status);
  const label = "報告書の作成";
  const reset = guardForm(form, label);
  // Reusing a selection may transfer handwritten notes. Bind it to the draft actually shown.
  const choiceKey = ({entry}) => entry.document?.retarget ?
    JSON.stringify([documentRecipientKey(entry), entry.document.document_id, entry.document.version]) : documentRecipientKey(entry);
  if (canDraft && materials.record) bindEditorDraft(form, ["visitReport", patientId, visit.visit_id, visit.version, visit.visit_date,
    materials.record.record_id, materials.record.version, available.map(choiceKey)]);
  if (kept) {
    key.value = kept.message;
    for (const row of available) row.box.checked = kept.selected.has(choiceKey(row));
    reset.compare();
  }
  const selected = () => available.filter(row => row.box.checked);
  const retry = (notice, failed) => reread({notice, kept: {message: key.value,
    selected: new Set(selected().filter(({entry}) => !failed || failed.some(row =>
      row.relation === entry.relation && row.organization_id === entry.organization_id)).map(choiceKey))}});
  form.onsubmit = async event => {
    event.preventDefault();
    if (!form.isConnected || make.disabled || !form.contains(make)) return;
    const pending = documentIntent(patientId);
    const current = () => permit() && pending();
    if (!current() || !canDraftClinical()) {
      status.replaceChildren(el("p", current() ? "下書きを作る権限が変わりました。送信していません。" : WRITE_GUARD_MOVED,
        "hc-caution", {role: "alert"}));
      return;
    }
    const chosen = selected();
    const issues = chosen.length ? chosen.filter(row => row.seen && !row.seen.checked)
      .map(row => ({input: row.seen, text: "旧い様式の報告を確かめてから、印を付けてください。"})) :
      [{input: available[0].box, text: "宛先を1つ以上選んでください。"}];
    if (problems.show(issues)) return;
    const text = rxProfession() ? key.value : "";
    const body = {record_id: materials.record.record_id, expected_record_version: materials.record.version,
      expected_visit_version: visit.version, key_message: text,
      recipients: chosen.map(({entry}) => ({organization_id: entry.organization_id, contact_id: entry.contact_id ?? null,
        relation: entry.relation, ...(entry.document?.retarget ? {
          retarget: {document_id: entry.document.document_id, version: entry.document.version}
        } : {})})),
      seen_old_reports: chosen.flatMap(({entry}) => (entry.old_reports || []).map(report => report.report_id))};
    make.disabled = true; form.inert = true;
    form.setAttribute("aria-busy", "true");
    trackEditor(form, true, label);
    status.textContent = "下書きを作っています…";
    let answer, error;
    try {
      answer = await hcPost("pharmacy/visit-report.prepare", body,
        {verify: data => data?.record?.record_id === body.record_id && Array.isArray(data.record.results)});
    } catch (reason) {error = reason;}
    if (!form.isConnected) return;
    form.inert = false;
    form.removeAttribute("aria-busy");
    status.textContent = "";
    if (!current() || !canDraftClinical()) {
      reset.compare();
      status.replaceChildren(el("p", "送信後に患者の範囲や操作者、権限が変わりました。再送せず、対象の患者の書類で結果を確認してください。",
        "hc-caution", {role: "alert"}));
      return;
    }
    if (error) {
      if (["version_conflict", "unlinked_recipient"].includes(error.code)) {
        reset();
        retry(error.code === "version_conflict" && body.recipients.some(row => row.retarget) ?
          "訪問・記録・下書きのいずれかが変わりました。引き継ぐ文と宛先を確認し、選び直してください。" :
          visitReportProblem(error.code));
        return;
      }
      reset.compare();
      if (error.code === "outcome_unknown") {
        const again = el("button", "作成状況を更新する", "text-button", {type: "button"});
        again.onclick = () => {
          if (!current() || !form.isConnected) return;
          return retry("送信後の結果を確認できませんでした。宛先ごとに作成済みの文書を確認してください。");
        };
        status.replaceChildren(el("p", "下書きを作成できたか確認できませんでした。再送する前に作成状況を確認してください。", "hc-caution",
          {role: "alert"}), again);
        again.focus();
        return;
      }
      make.disabled = false;
      status.replaceChildren(el("p", VISIT_REPORT_PROBLEMS[error.code] || error.message || visitReportProblem(error.code), "hc-caution",
        {role: "alert"}));
      make.focus();
      return;
    }
    reset();
    if (answer.record.old_reports?.length) {
      // An old-form report appeared after this form was drawn: show it, and nothing was made.
      retry("旧い様式の報告が新しく見つかったため、作っていません。確かめてからもう一度押してください。");
      return;
    }
    finished = true;
    form.refreshActor();
    set.disabled = true;
    make.hidden = true;
    const shown = visitReportResults(patientId, answer.record.results, materials.recipients || [], done, visit, retry, onChanged);
    result.replaceChildren(shown.node);
    shown.heading.focus();
  };
  // The results, the editors they open and the set's own forms live beside this form, never inside it: a submit in
  // them must not reach this form and send prepare again, and their input must not count as this form's.
  const part = el("div", null, "visit-report-make", form, result);
  part.focusEntry = () => (available[0]?.box || recipients[0]?.open || key).focus();
  return part;
}

// The opener of the patient's 「書類」 and of a visit record's 「この訪問の文書」: pick the confirmed record (only that
// visit's when visitId is given), read its materials, then draw the form. done(documentId) opens a made document.
function visitReportMaker({patientId, visitId = null, done, onChanged}) {
  const box = el("div", null, "visit-report-maker");
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const permit = patientWriteGuard(patientId);
  function beginRead() {
    const pending = documentIntent(patientId);
    const {current, signal} = reads.begin(() => box.isConnected && hc.patient === patientId);
    const valid = () => {
      if (!current()) return false;
      if (permit() && pending()) return true;
      area.replaceChildren(el("p", "操作者か表示範囲が変わりました。報告書の作成画面を開き直してください。", "hc-caution", {role: "alert"}));
      return false;
    };
    return {current: valid, signal};
  }
  let records = [], chosenId = null, wantFocus = false;
  const picker = el("div");
  const area = el("div");
  box.append(picker, area);
  async function readMaterials({notice = "", kept = null} = {}) {
    const {current, signal} = beginRead();
    const chosen = records.find(row => row.record_id === chosenId);
    // The form is temporarily absent. Its text and choices still guard a record switch or a closed page.
    trackEditor(area, Boolean(kept), "報告書の作成");
    area.replaceChildren(el("p", "報告書の材料を読み込んでいます…", "hc-quiet", {role: "status"}));
    let materials;
    try {
      materials = await api("hc/pharmacy/visit-report-materials", {record_id: chosenId}, {signal});
      if (!current()) return;
      if (!Number.isSafeInteger(chosen?.visit_id) || materials?.record?.record_id !== chosenId ||
          materials.record.patient_id !== patientId || materials.visit?.visit_id !== chosen.visit_id || !Array.isArray(materials.recipients)) {
        throw new Error("読み込んだ材料が選んだ訪問記録と合いません。表示を更新してください。");
      }
    } catch (error) {
      if (current()) area.replaceChildren(readProblem("報告書の材料を読み込めませんでした。", error, () => readMaterials({notice, kept})),
        ...(kept?.message ? [el("p", "未保存の入力", "hc-quiet"), el("p", kept.message)] : []));
      return;
    }
    trackEditor(area, false);
    const form = visitReportForm(patientId, materials, {reread: readMaterials, done, kept, onChanged});
    area.replaceChildren(...(notice ? [el("p", notice, "hc-caution", {role: "alert"})] : []), form);
    if (notice || wantFocus) form.focusEntry();
    wantFocus = false;
  }
  async function readRecords() {
    const {current, signal} = beginRead();
    picker.replaceChildren();
    area.replaceChildren(el("p", "確定した訪問記録を確かめています…", "hc-quiet", {role: "status"}));
    try {
      const answer = await api("hc/pharmacy/visit-records", {patient_id: patientId}, {signal});
      if (!current()) return;
      records = (answer?.records || []).filter(row => row.patient_id === patientId && row.status === "confirmed" &&
        (visitId == null || row.visit_id === visitId));
    } catch (error) {
      if (current()) area.replaceChildren(readProblem("元になる訪問記録を読み込めませんでした。", error, readRecords));
      return;
    }
    if (!records.length) {
      const again = el("button", "記録の表示を更新する", "text-button", {type: "button"});
      again.onclick = readRecords;
      area.replaceChildren(el("p", "確定した訪問記録がありません。「訪問の記録」で薬剤師が確定すると報告書を作れます。", "hc-quiet"), again);
      return;
    }
    chosenId = records.some(row => row.record_id === chosenId) ? chosenId : records[0].record_id;
    if (records.length > 1) {
      const id = `visit-report-record-${++recordControlId}`;
      const select = el("select", null, "", {id, name: "record_id"});
      for (const row of records) {
        select.append(el("option", `${visitWhen(row)} ・ 記録ID ${row.record_id}`, "", {value: String(row.record_id)}));
      }
      select.value = String(chosenId);
      // Kept unsaved input refuses the switch, and the picker then shows the record still drawn.
      select.onchange = () => leaveEditors(area, () => {chosenId = Number(select.value); readMaterials();})
        .then(() => {select.value = String(chosenId);}).catch(fail);
      picker.replaceChildren(el("div", null, "hc-field", el("label", "確定した訪問記録", "", {htmlFor: id}), select));
    }
    readMaterials();
  }
  // Opening moves focus to the first control; while the materials are still read, it moves once they are drawn.
  box.focusEntry = () => {
    const entry = box.querySelector("select, input, textarea");
    if (entry) entry.focus(); else wantFocus = true;
  };
  readRecords();
  return box;
}
// What changed in how the medicine is prepared since the previous visit: read here, written by the pharmacist into the
// visit record or the key message. The paper never adds it by itself.
function visitReportPrepChanges(prep) {
  const box = el("details", null, "hc-details visit-report-reading", el("summary", "変えた調剤方法（書面には入りません）"));
  const since = prep?.since;
  // Only an explicit null means there was no previous visit.
  const previous = typeof since === "string" && Number.isFinite(dayOf(since).getTime()) && shiftDay(since, 0) === since;
  const period = previous ? `前回の訪問（${since}）の後から今回の訪問日まで` : since === null ? "今回の訪問日まで" : "";
  const notes = rxPrepChangeNotes(prep, period ? "この期間" : "取得した範囲", period && "この間の変更の記録はありません。");
  const instruction = "報告に使う内容は、薬剤師が訪問記録か「一番伝えたいこと」に記入します。";
  if (!notes) {
    box.append(el("p", "調剤方法の変更記録を取得できませんでした。", "state-note"), el("p", instruction, "hc-quiet"));
    return box;
  }
  if (!period) box.append(el("p", "対象期間を確認できません。", "state-note"));
  box.append(el("p", (period ? `${period}の記録です。` : "") + instruction, "hc-quiet"), ...notes);
  if (prep.items.length) box.append(el("ul", null, "", ...prep.items.map(item => el("li", [item.date,
    item.kind === "default" ? "いつもの調剤方法" : "処方", item.text, `理由　${item.reason}`].join("　")))));
  return box;
}

// The patient context as the patient sheet shows it (sheetBrief), folded and read on first open. It is material to
// read: only what the pharmacist takes into the visit record reaches the report.
function visitReportContext(patientId) {
  const box = el("details", null, "hc-details visit-report-reading", el("summary", "患者コンテキスト（書面には入りません）"));
  const body = el("div", null, "sheet-brief");
  box.append(el("p", "要点を報告に使うときは、訪問記録へ書き写してください。", "hc-quiet"), body);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  let read = false;
  box.ontoggle = async () => {
    if (!box.open || read) return;
    read = true;
    const permit = documentIntent(patientId);
    const {current} = reads.begin(() => box.isConnected && permit());
    body.replaceChildren(el("p", "患者コンテキストを読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      // The same read as the patient sheet, so the room carries the same last-visit mark the brief is checked against.
      const data = await patientApi("hc/sheet", scopeParams({patient: patientId, part: "details"}));
      if (!current()) return;
      if (data?.patient?.patient_id !== patientId) throw new Error("患者を照合できませんでした。");
      const ids = data.clinical_restricted ? [] : channelIds(data.mcs);
      if (!ids.length || !ids.every(scopeAllowsProject)) {
        body.replaceChildren(el("p", data.mcs?.on_hold ? "MCSでこの患者の部屋を確認できないため、患者コンテキストは読めません。" :
          "MCS の患者と対応付けていないか閲覧範囲の外のため、患者コンテキストは読めません。", "hc-quiet"));
        return;
      }
      const brief = el("div");
      body.replaceChildren(...mcsRoomNotices(data.mcs), brief);
      await sheetBrief(brief, data.mcs, current, patientId, null);
    } catch (error) {
      read = false;
      if (current()) body.replaceChildren(readProblem("患者コンテキストを読み込めませんでした。", error, () => {box.ontoggle();}));
    }
  };
  return box;
}

// ---------- The reports of one visit as a set: draft → confirm → output → provision, the recipients in one row ----------
// The stage of each document comes from the same read the monthly output uses (hc/pharmacy/report-status); a draft's
// stop reasons from the document itself. Each confirm and each provision is its own transaction, sent one after the
// other: a refusal keeps what was done, and a lost answer stops the run until the set is read again.
const VISIT_REPORT_SET_STAGES = {draft: "下書き", correcting: "訂正中"};
function visitReportSetStage(row) {
  if (row.status !== "confirmed") return VISIT_REPORT_SET_STAGES[row.status] || "状態を確認できない";
  if (row.provided_on) return `提供した（${row.provided_on}）`;
  return row.output_version === row.confirmed_version ? "出力した" : "確定済み";
}
function visitReportSetName(row) {
  const name = row.recipient || (row.organization_id ? `事業所ID ${row.organization_id}` : "宛先の名称未入力");
  return `${VISIT_REPORT_RELATIONS[row.recipient_kind] || "宛先"}　${name}`;
}
// Why a draft cannot be confirmed yet, in the editor's words.
function visitReportSetReasons(row, record) {
  if (!record) return row.message ? [row.message] : [];
  const reasons = (record.problems || []).map(code => DOCUMENT_PROBLEMS[code] || documentNotices(record) || code);
  if (record.missing?.length) {
    const finding = visitReportMissingFinding(record);
    if (finding) reasons.push(finding.reason);
    if (!finding || record.missing.length > 1) reasons.push(`未記入の必須項目が${record.missing.length}か所あります。`);
  }
  if (!record.generated) reasons.push("まだ記録から作っていません。");
  return [...new Set(reasons)];
}

// What the shared check found in a draft, shown before its paper: one press for several papers must not pass it unseen.
const visitReportSetIssues = (record, check) => check.issues.length || check.notices.length || check.unread_dates ? [el("section", null, "document-checks",
  {"aria-label": `${visitReportRunName(record)}の照合の指摘`}, el("h5", `${visitReportRunName(record)}：` +
    (check.issues.length ? `照合の指摘 ${check.issues.length}件` : "照合の注意")),
  ...documentReview.details(record, check))] : [];

function refreshVisitReportHistory(id) {
  for (const editor of documentEditors(id)) editor.querySelector(".document-provisions")?.refresh();
}

function visitReportSet({patientId, visitId, visitDate, changed = () => {}}) {
  const box = el("section", null, "visit-report-set", {"aria-label": "この訪問の報告書"}, el("h4", "この訪問の報告書"));
  const status = el("div", "", "hc-quiet", {role: "status"});
  const list = el("ul", null, "visit-report-set-list");
  const tools = el("div", null, "visit-report-set-tools");
  const message = el("div", null, "record-result", {role: "status", tabIndex: -1});
  box.append(status, list, tools, message);
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const view = hc.view;
  const valid = () => box.isConnected && hc.view === view && hc.patient === patientId && scopeAllowsPatient(patientId);
  let busy = false, deferred = false, uncertain = null, drawn = "", ready = [];
  const available = () => valid() && !busy && !tools.hidden && !uncertain;
  const canConfirmHere = current => valid() && current() && rxProfession() && canConfirmClinical();
  // A provision can replace the button before or after a scope review interrupts confirmation.
  // Match only the papers to be confirmed, including a changed heading at the same revision.
  let confirmButton = null, retry = null;
  const retryKey = targets => JSON.stringify(targets.map(({row, record}) =>
    [row.document_id, row.version, row.status, record.version, record.status, record.digest]));
  function syncRetry(next = retry) {
    if (!next && !retry) return;
    if (next && (!canConfirmHere(next.current) || !hc.page?.contains(box) || !confirmButton?.isConnected ||
        ready.some(({record}) => !record.digest) || next.key !== retryKey(ready))) next = null;
    if (!next || tools.hidden) {
      retry?.note.remove();
      confirmButton?.removeAttribute("aria-describedby");
    } else if (confirmButton.nextElementSibling !== next.note) {
      confirmButton.after(next.note);
      confirmButton.setAttribute("aria-describedby", next.note.id);
    }
    retry = next;
  }
  function showTools(show) {
    tools.hidden = !show;
    syncRetry();
  }
  function lock(value) {
    busy = value;
    tools.inert = value;
    if (!busy) resume();
  }
  function unknown(documentId, op) {
    reads.cancel();
    uncertain = {documentId, op};
    showTools(false);
  }
  const provisions = visitReportProvisions({patientId, refresh, changed, valid, message, available, lock, unknown});
  const matches = (record, row) => record?.document_id === row.document_id && record.patient_id === patientId &&
    documentMatches(record, {visitId, kind: "pharmacy.visit_report", recipient: {
      relation: row.recipient_kind, organization_id: row.organization_id, contact_id: row.contact_id}});
  box.classList.add("actor-restricted");
  box.refreshActor = () => {
    showTools(false);
    return refresh();
  };

  async function refresh(update = null) {
    deferred = false;
    const scope = careScopeGuard();
    const {current, signal} = reads.begin(() => valid() && scope());
    status.replaceChildren("報告書の状態を読み込んでいます…");
    let rows, drafts;
    try {
      const answer = await api("hc/pharmacy/report-status",
        {from: visitDate, to: visitDate, scope: "all", patient_id: patientId, visit_id: visitId}, {signal});
      if (!current()) return;
      if (answer?.from !== visitDate || answer.to !== visitDate || !Array.isArray(answer.items)) {
        throw new Error("報告書の状態を照合できませんでした。");
      }
      rows = answer.items.filter(row => row.visit_id === visitId && row.patient_id === patientId &&
        (row.document_id || row.report_id));
      const open = rows.filter(row => row.document_id && row.status !== "confirmed");
      const records = await Promise.all(open.map(async row => {
        // Share only this operation's read-back, and only for the revision the list just returned.
        if (row.document_id === update?.documentId) {
          const record = await update.reading;
          if (!current()) return;
          if (matches(record, row) && record.version === row.version && record.status === row.status) return record;
        }
        return (await api("hc/document", {id: row.document_id}, {signal}))?.record;
      }));
      if (!current()) return;
      drafts = new Map(open.map((row, index) => [row.document_id, records[index]]));
      if (open.some(row => !matches(drafts.get(row.document_id), row))) {
        throw new Error("下書きを照合できませんでした。");
      }
    } catch (error) {
      if (current()) {
        showTools(false);
        list.replaceChildren();
        status.replaceChildren(readProblem("報告書の状態を読み込めませんでした。", error, uncertain ? null : refresh));
      }
      return;
    }
    draw(rows, drafts);
    showTools(true);
    if (uncertain) {
      const {documentId, op} = uncertain;
      if (op === "document.confirm") {
        const row = rows.find(item => item.document_id === documentId);
        if (row?.status === "confirmed") refreshDocumentConfirmation(row);
      } else refreshVisitReportHistory(documentId);
      uncertain = null;
      changed();
      message.replaceChildren("更新しました。宛先ごとの結果を確かめてから続けてください。");
      message.focus();
    }
  }

  function draw(rows, drafts) {
    const current = rows.filter(row => row.document_id);
    // Legacy reports keep their own register even after the office starts using the new form.
    box.hidden = !rows.length;
    status.replaceChildren();
    list.replaceChildren(...rows.map(row => {
      if (!row.document_id) {
        return el("li", null, "visit-report-set-row", el("strong", `${visitReportSetName(row)}　旧い様式 ・ 報告 ${row.report_id}`),
          el("button", "従来の報告を開く", "text-button", {type: "button", "aria-label": `従来の報告を開く（報告 ${row.report_id}）`, onclick: () =>
            openRegisterSearchHit({source: "reports", patient_id: patientId, report_id: row.report_id}, "reports",
              {caption: "この訪問の報告"})}));
      }
      const record = drafts.get(row.document_id);
      const version = row.confirmed_version > 0 ? `確定 第${row.confirmed_version}版` : "未確定";
      const reasons = row.status === "confirmed" ? (row.message ? [row.message] : []) : visitReportSetReasons(row, record);
      return el("li", null, "visit-report-set-row", {"data-document-id": String(row.document_id)},
        el("strong", visitReportSetName(row)), el("span", `${visitReportSetStage(row)} ・ ${version} ・ 文書 ${row.document_id}`),
        ...(row.report_copied_on ? [el("p", "この版を薬歴へ写した記録 " + row.report_copied_on, "hc-quiet")] : []),
        ...reasons.map(text => el("p", text, "hc-caution")));
    }));
    // The tools are drawn again only when a document moved: the focus and a provision being typed stay otherwise.
    const open = current.filter(row => row.status !== "confirmed");
    ready = open.filter(row => !visitReportSetReasons(row, drafts.get(row.document_id)).length)
      .map(row => ({row, record: drafts.get(row.document_id)}));
    const confirmed = current.filter(row => row.status === "confirmed" && row.confirmed_version > 0 && row.digest);
    provisions.update(confirmed);
    const state = JSON.stringify([hc.actor, hc.meta.write_level, hc.readOnly, current.map(row => [row.document_id, row.status, row.version, row.confirmed_version,
      row.provided_on, visitReportSetReasons(row, drafts.get(row.document_id))])]);
    if (state === drawn) return;
    drawn = state;
    confirmButton?.removeAttribute("aria-describedby");
    confirmButton = null;
    tools.replaceChildren();
    if (!current.length) return;
    if (!canWriteNonclinical()) {
      tools.append(el("p", "この起動方法では閲覧だけができます。", "hc-quiet"));
      return;
    }
    if (open.length) {
      if (!rxProfession()) tools.append(el("p", "確定は薬剤師が行います。", "hc-quiet"));
      else if (!canConfirmClinical()) tools.append(el("p", "この起動方法では確定できません。サインインしてから確定してください。", "hc-quiet"));
      else if (ready.length) {
        const confirm = el("button", `${ready.length}通をまとめて確定`, "button button-primary", {type: "button"});
        confirmButton = confirm;
        confirm.onclick = () => confirmAll(ready, confirm).catch(fail);
        tools.append(confirm);
      }
      if (ready.length < open.length) tools.append(el("p", "止まっている文書は、1件ずつ開いて直してください。", "hc-quiet"));
    }
    if (confirmed.length) {
      tools.append(documentBundlePrint(confirmed, {load: () => {drawn = ""; return refresh();}, closed: () => box.follow()}), provisions);
    }
  }

  // One review shows every paper one after another; the pharmacist's one press confirms them in order.
  async function confirmAll(targets, trigger) {
    if (!available() || !trigger.isConnected || !rxProfession() || !canConfirmClinical()) return;
    syncRetry(null);
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const current = patientWriteGuard(patientId);
    if (!current()) {message.textContent = WRITE_GUARD_MOVED; return;}
    // The editor keeps its dirty guard until the save succeeds, including while it waits for the answer.
    const editing = () => {
      for (const {row} of targets) {
        const reason = documentConfirmationBlock(row.document_id, `${visitReportSetName(row)}の書面`);
        if (reason) {message.textContent = reason; message.focus(); return true;}
      }
      return false;
    };
    if (editing()) return;
    lock(true);
    const here = () => canConfirmHere(current);
    try {
      message.replaceChildren("最新の文書を確認しています…");
      let fresh;
      try {
        fresh = await Promise.all(targets.map(({row}) => api("hc/document", {id: row.document_id}).then(data => data?.record)));
      } catch {
        if (here()) message.textContent = "最新の文書を確認できませんでした。確定していません。";
        return;
      }
      if (!here()) return;
      if (fresh.some((record, index) => !matches(record, targets[index].row) ||
          record.version !== targets[index].record.version || record.digest !== targets[index].record.digest ||
          record.status !== targets[index].record.status || visitReportSetReasons(targets[index].row, record).length)) {
        message.textContent = "表示の後に文書が変わりました。最新の内容を確かめてからもう一度押してください。";
        await refresh();
        return;
      }
      let checks;
      try {
        checks = await Promise.all(fresh.map(record => documentReview.readCheck(record, api, {expected_version: record.version})));
      } catch {
        if (here()) message.textContent = "下書きの照合結果を読み込めませんでした。確定していません。";
        return;
      }
      if (!here() || editing()) return;
      message.textContent = "";
      if (scopeLeavePending(box)) {
        const note = el("div", "確定していません。もう一度押してください。", "state-note",
          {role: "status", id: `visit-report-confirm-${++recordControlId}`});
        syncRetry({current, key: retryKey(targets), note});
        return;
      }
      const confirmations = new Map(fresh.map(record => [record, documentConfirmation(record)]));
      const choice = await reviewAction({title: `${fresh.length}通をこの内容で確定しますか`, owner: box,
        fields: fresh.map((record, index) => [visitReportRunName(record), [documentPaperTitle(record), `文書 ${record.document_id}`,
          checks[index].issues.length && `照合の指摘 ${checks[index].issues.length}件`].filter(Boolean).join(" ・ ")]),
        controls: fresh.flatMap((record, index) => [...visitReportSetIssues(record, checks[index]),
          ...confirmations.get(record).controls]),
        description: "宛先ごとに順に確定します。途中で断られた文書があっても、確定できた文書はそのままです。確定した版は変えられません。直すときは「訂正する」で次の版を作ります。",
        accept: `${fresh.length}通を確定する`});
      if (!here()) {if (box.isConnected) message.textContent = WRITE_GUARD_MOVED; return;}
      if (!choice) {trigger.focus(); return;}
      if (editing()) return;
      const release = holdDocumentConfirmations(fresh);
      const outcome = await visitReportRun(fresh, record => ["document.confirm",
        confirmations.get(record).body,
        data => data?.record?.document_id === record.document_id && data.record.status === "confirmed"],
      {message, here, unknown, progress: "確定しています", done: "確定しました",
        skip: record => documentHasEdits(record.document_id) && "未保存の入力があるため、確定していません",
        detached: target => {
          if (current() && hc.view === view) changed({documentId: target.document_id, uncertain: true});
        },
        recorded: refreshDocumentConfirmation}).finally(release);
      if (!outcome) return;
      changed();
      await refresh();
      message.focus();
    } finally {lock(false);}
  }
  box.refresh = refresh;
  // Individual operations can finish while a provision is being typed. Coalesce them until the input is clean.
  function resume(update) {
    if (deferred && available() && !hasEditors(box)) refresh(update);
  }
  box.follow = update => {deferred = true; resume(update);};
  box.addEventListener("input", resume);
  box.addEventListener("change", resume);
  refresh();
  return box;
}

// Sends one write per document in order and reports each. A refusal is that document's own and the rest still run;
// a lost answer stops the run, since whether it was written is not known, and asks for a re-read before going on.
const visitReportRunName = target => target.name || (target.header?.recipient ? documentRecipientText(target.header.recipient) : "") ||
  `文書 ${target.document_id}`;
async function visitReportRun(targets, request, {message, here, progress, done, unknown, recorded, skip, detached}) {
  const lines = el("ul", null, "visit-report-run");
  message.replaceChildren(el("p", `${progress}…`), lines);
  for (const [index, target] of targets.entries()) {
    const name = visitReportRunName(target);
    const reason = skip?.(target);
    if (reason) {
      lines.append(el("li", `${name}：${reason}`, "hc-caution"));
      continue;
    }
    message.firstChild.textContent = `${progress}（${index + 1}/${targets.length}通）…`;
    const [op, body, verify] = request(target);
    // Even without edits, closing the results or leaving the page stops the rest of this run.
    const label = op === "document.confirm" ? "報告書の確定" : "報告書の提供記録";
    const warning = index + 1 < targets.length ? "（画面を離れると、未送信の分は処理しません）" : "";
    message.setAttribute("aria-busy", "true");
    trackEditor(message, true, label + warning);
    let error;
    try {await hcPost(op, body, {quiet: true, verify});}
    catch (failure) {error = failure || {code: "outcome_unknown"};}
    try {
      if (!await editorCanContinue(message)) {
        if (!error || error.code === "outcome_unknown") detached?.(target);
        return null;
      }
      if (!here()) return null;
      if (!error) {
        recorded?.(target);
        lines.append(el("li", `${name}：${done}`));
        continue;
      }
      if (error.code === "outcome_unknown") {
        unknown(target.document_id, op);
        lines.append(el("li", `${name}：応答が届かず、記録できたかどうか分かりません`, "hc-caution"));
        for (const rest of targets.slice(index + 1)) {
          lines.append(el("li", `${visitReportRunName(rest)}：まだ送っていません`, "hc-quiet"));
        }
        message.firstChild.textContent = "途中で応答が届きませんでした。続ける前に、画面を更新して結果を確かめてください。";
        message.append(el("button", "画面を更新する", "text-button", {type: "button", onclick: () => message.closest(".visit-report-set")?.refresh()}));
        message.focus();
        return null;
      }
      lines.append(el("li", `${name}：できませんでした（${documentProblem(error)}）`, "hc-caution"));
    } finally {
      trackEditor(message, false);
      message.removeAttribute("aria-busy");
    }
  }
  message.firstChild.textContent = `${targets.length}通の操作が終わりました。`;
  return lines;
}

// The provision of each confirmed document, recorded with its own method and day: nothing is carried over from one
// recipient to another, and one press records them in order. Recording is a fact; nothing is sent.
// The results go to the set's own message, which stays when the set is read again afterwards.
function visitReportProvisions({patientId, refresh, changed, valid, message, available, lock, unknown}) {
  const root = el("details", null, "document-provision-sheet", el("summary", "提供したことをまとめて記録"));
  const form = el("form", null, "document-provision-form", {noValidate: true});
  const problems = formProblems(form);
  root.append(form);
  let rows = [], entries = [], methods = null, loading = false;
  root.update = next => {
    rows = next;
    if (methods) draw();
  };
  root.ontoggle = async () => {
    if (!root.open || methods || loading || !rows.length) return;
    loading = true;
    form.replaceChildren(el("p", "提供の方法を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const data = await api("hc/document-provisions", {id: rows[0].document_id});
      if (!valid()) return;
      if (!data?.methods || typeof data.methods !== "object") throw new Error("提供の方法を照合できませんでした。");
      methods = data.methods;
    } catch (error) {
      if (valid()) form.replaceChildren(readProblem("提供の方法を読み込めませんでした。", error, () => root.ontoggle()));
      return;
    } finally {loading = false;}
    draw();
  };
  function draw() {
    const today = siteToday();
    const next = rows.map((row, index) => {
      // Keep the controls themselves, including an incomplete date and their original dirty baseline.
      const kept = entries.find(entry => entry.row.document_id === row.document_id &&
        entry.row.confirmed_version === row.confirmed_version);
      if (kept && (kept.row.provided_on === row.provided_on || hasEditors(kept.set))) {
        kept.row = row;
        kept.legend.textContent = visitReportSetName(row);
        kept.notice.textContent = notice(row);
        kept.notice.hidden = !row.provided_on;
        return kept;
      }
      const pick = el("input", null, "", {type: "checkbox", name: "provide", checked: !row.provided_on});
      const method = el("select", null, "", {name: "method"});
      for (const [code, text] of [["", "方法を選ぶ"], ...Object.entries(methods)]) method.append(el("option", text, "", {value: code}));
      const date = el("input", null, "", {type: "date", name: "provided_on", max: today, value: today});
      const id = `visit-report-provide-${index}-${++recordControlId}`;
      pick.id = id;
      const legend = el("legend", visitReportSetName(row));
      const info = el("p", notice(row), "hc-quiet", {hidden: !row.provided_on});
      const set = el("fieldset", null, "hc-group", legend,
        el("label", null, "hc-field hc-check", {htmlFor: id}, pick, el("span", `確定 第${row.confirmed_version}版の提供を記録する`)),
        info,
        el("div", null, "output-filters", reviewField("方法（必須）", method), reviewField("渡した日（必須）", date)));
      const reset = guardForm(set, "提供の記録");
      bindEditorDraft(set, ["visitReportProvision", patientId, row.document_id, row.version, row.confirmed_version, row.digest, row.provided_on ?? null]);
      return {row, pick, method, date, set, legend, notice: info, reset};
    });
    if (entries.length === next.length && next.every((entry, index) => entry === entries[index])) return;
    for (const entry of entries) if (!next.includes(entry)) entry.reset();
    entries = next;
    problems.show([]);
    form.replaceChildren(problems.summary, el("p", "宛先ごとに、実際に渡した方法と日付を選びます。送信は行いません。", "hc-quiet"),
      ...entries.map(entry => entry.set), el("button", "記録内容を確認", "button button-primary", {type: "submit"}));
  }
  function notice(row) {
    return row.provided_on ? `提供の記録があります（${row.provided_on}）。同じ日・方法の記録は重ねません。` : "";
  }
  form.onsubmit = event => {event.preventDefault(); return submit().catch(fail);};
  async function submit() {
    if (!available() || !root.isConnected || !entries.length) return;
    if (!hc.actor) {message.textContent = HC_ERRORS.actor_required; focusOperator(); return;}
    const chosen = entries.filter(entry => entry.pick.checked);
    const today = siteToday(), issues = [];
    if (!chosen.length) issues.push({input: entries[0].pick, text: "記録する宛先を1つ以上選んでください。"});
    for (const entry of chosen) {
      if (!Object.hasOwn(methods, entry.method.value)) issues.push({input: entry.method, text: "渡した方法を選んでください。"});
      entry.date.max = today;
      if (!/^\d{4}-\d{2}-\d{2}$/.test(entry.date.value) || entry.date.value > today) {
        issues.push({input: entry.date, text: "渡した日を今日までの日付で選んでください。"});
      }
    }
    if (problems.show(issues)) return;
    const current = patientWriteGuard(patientId);
    const here = () => valid() && root.isConnected && current() && canWriteNonclinical();
    if (!here()) {message.textContent = WRITE_GUARD_MOVED; return;}
    lock(true);
    try {
      const choice = await reviewAction({title: `${chosen.length}通の提供を記録しますか`, owner: root,
        fields: chosen.map(entry => [visitReportSetName(entry.row),
          `${methods[entry.method.value]} ・ ${longDay(entry.date.value)} ・ 確定 第${entry.row.confirmed_version}版`]),
        description: "宛先ごとに順に記録します。記録は上書きできません。誤って記録したときは、文書の提供の記録から打ち消せます。",
        accept: "提供を記録"});
      if (!here()) {if (root.isConnected) message.textContent = WRITE_GUARD_MOVED; return;}
      if (!choice) return;
      const targets = chosen.map(entry => ({...entry.row, entry, name: visitReportSetName(entry.row),
        values: {method: entry.method.value, provided_on: entry.date.value, note: ""}}));
      const recorded = ({entry, document_id}) => {
        entry.pick.checked = false;
        entry.method.value = "";
        entry.date.value = siteToday();
        entry.reset();
        refreshVisitReportHistory(document_id);
      };
      const outcome = await visitReportRun(targets, target => ["document.provided",
        {id: target.document_id, confirmed_version: target.confirmed_version, expected_version: target.version, values: target.values},
        data => data?.record?.document_id === target.document_id && data.record.confirmed_version === target.confirmed_version],
      {message, here, unknown, recorded, progress: "提供を記録しています", done: "記録しました"});
      if (!outcome) return;
      changed();
      await refresh();
      message.focus();
    } finally {lock(false);}
  }
  return root;
}
documentKinds["pharmacy.visit_report"].open = visitReportMaker;
// Build the local preview as text. Reuse the print tray, so the current page and patient list stay off paper.
function pharmacyDocument(doc, trigger) {
  const head = [{text: doc.watermark || "確定済み", className: doc.watermark ? "draft-label" : ""}];
  if (doc.plan_id && doc.as_of) {
    const patient = doc.fields.find(([key]) => key === "患者")?.[1];
    const context = [patient, "患者ID " + doc.patient_id, "計画 " + doc.plan_id, "第" + doc.version + "版"];
    if (!doc.fields.some(([key]) => key === "書面の作成方法")) context.push("資料の基準日 " + doc.as_of);
    head.push({text: context.join(" ・ ")});
  }
  return showPrintPreview(doc.title, trigger, carePaper({title: doc.title, head, rows: doc.fields, watermark: doc.watermark,
    className: doc.plan_id ? "pharmacy-document care-paper" : "pharmacy-document"}));
}
function planRef(plan) {
  return `計画 ${plan.plan_id} ・ 第${plan.version}版 ・ ${plan.status === "confirmed" ? "確定済み" : "下書き"}`;
}
// The history tab replaces the reader. Keep only receipt identifiers and digests until the outcome is known.
// Do not retain the paper, the patient name, the DOM, or a copy of the review in this map.
const planIssuesInFlight = new Map();
function planIssueGuard(patientId) {
  const owns = patientWriteGuard(patientId), {csrf, resident, view, mode} = hc, level = hc.meta?.write_level;
  return () => owns() && hc.enabled && hc.csrf === csrf && hc.resident === resident && hc.view === view &&
    hc.mode === mode && hc.meta?.write_level === level && canWriteNonclinical();
}
function planDocumentAction(patientId, plan, reload) {
  const draft = plan.status === "draft";
  const label = draft ? "下書きの書面を確認" : "書面を確認";
  const source = "現在の資料で再作成します。病名・保険・処方・担当者は現在の台帳の内容です。";
  const matches = doc => doc?.patient_id === patientId && doc.plan_id === plan.plan_id &&
    doc.version === plan.version && doc.confirmed === !draft && Boolean(doc.watermark) === draft &&
    doc.digest && doc.fields?.length;
  const read = async (printActor = null) => {
    try {
      const {document: doc, print_actor} = await api("hc/pharmacy/care-plan-document", {patient_id: patientId,
        plan_id: plan.plan_id, version: plan.version, draft: draft ? "1" : "0",
        ...(printActor !== null ? {print_actor: printActor} : {})});
      if (printActor !== null && print_actor !== printActor) return null;
      return matches(doc) ? doc : null;
    } catch (error) {
      if (["version_conflict", "not_found"].includes(error.code)) return null;
      throw error;
    }
  };
  if (!canWriteNonclinical()) {
    return el("div", null, "", el("p", "閲覧のみのため、計画書は発行できません。", "hc-quiet"),
      pharmacyEvidence(label, async () => {
        const doc = await read();
        return doc && el("div", null, "pharmacy-record-text", el("p", source, "hc-quiet"), kv(doc.fields));
      }, reload));
  }
  const current = planIssueGuard(patientId), actor = hc.actor;
  const ticket = JSON.stringify([actor, patientId, plan.plan_id]);
  const pending = () => planIssuesInFlight.get(ticket);
  const print = el("button", label, "text-button", {type: "button"});
  const closed = () => print.closest("details")?.open === false;
  const live = () => print.isConnected && !closed() && current();
  const lookup = "発行記録を確認";
  const stale = "計画か台帳の内容が変わりました。書面は発行していません。画面を更新して内容を確認してください。";
  let checking = false, retry = null, outdated = false;
  const waitForReceipt = (text, focus = false) => {
    action.controls.disabled = true;
    action.message.replaceChildren(el("span", text), el("button", lookup, "text-button", {type: "button", onclick: check}));
    if (focus) action.message.focus();
  };
  const check = async () => {
    if (checking || !live()) return;
    const saved = pending();
    if (!saved) return reload();
    checking = true;
    action.message.textContent = "発行記録を確認しています…";
    action.message.focus();
    try {
      const {receipt} = await api("hc/pharmacy/care-plan-document", {patient_id: patientId, plan_id: plan.plan_id,
        version: saved.version, issue_key: saved.key, actor});
      if (!print.isConnected || !current()) return;
      if (closed() || pending() !== saved) return waitForReceipt("もう一度、発行記録を確認してください。");
      const version = `第${saved.version}版`;
      if (receipt === null) {
        if (saved.sending) return waitForReceipt("発行処理が続いています。少し待ってから確認してください。");
        // A delayed first write may still arrive. Reuse its key only for the same edition.
        if (saved.version === plan.version) {
          if (outdated) return reload();
          retry = saved;
        } else planIssuesInFlight.delete(ticket);
        action.message.textContent = `${version}の発行記録はまだありません。現在の資料で第${plan.version}版を確認できます。`;
        action.controls.disabled = false;
        print.focus();
      } else if (receipt?.output_id && saved.attempts.has(receipt.digest)) {
        planIssuesInFlight.delete(ticket);
        const prior = receipt.digest !== saved.digest ? "資料が変わる前の内容で" : "";
        action.message.textContent = `${version}は${prior}発行済みです（記録 ${receipt.output_id}）。印刷や提供の結果は確認できません。`;
        action.controls.disabled = saved.version === plan.version;
      } else throw new Error("receipt");
    } catch {
      if (print.isConnected && current() && pending() === saved) waitForReceipt("発行結果を確認できませんでした。もう一度確認してください。");
    } finally {checking = false;}
  };
  const action = recordActions(`${planRef(plan)}の書面`, check);
  action.controls.append(print);
  action.box.classList.add("actor-restricted");
  action.box.refreshActor = action.box.refreshActorRead = () => {
    if (hc.actor !== actor) action.box.replaceWith(planDocumentAction(patientId, plan, reload));
  };
  const previous = pending();
  if (previous && current()) waitForReceipt(`第${previous.version}版の発行結果が不明です。先に発行記録を確認してください。`);
  print.onclick = () => action.submit(async () => {
    const saved = pending();
    if (saved && saved !== retry) return {notice: "発行結果を確認してから操作してください。", stale: true};
    const doc = await read();
    if (closed()) return {notice: "計画を閉じたため、発行していません。"};
    if (!doc?.review || !doc.issue_key || doc.review.digest !== doc.digest) {
      outdated = true;
      return {notice: stale, stale: true};
    }
    // Only a negative receipt lookup unlocks this retry. Bind a fresh decision to the same key.
    const changed = saved && saved.digest !== doc.digest;
    const key = saved?.key || doc.issue_key;
    // Match what the operator reviewed, including the fields actually drawn in the print tray.
    const paper = row => JSON.stringify([row.title, row.watermark, row.as_of, row.fields]);
    const reviewed = paper(doc), digest = doc.digest;
    const samePaper = row => matches(row) && row.digest === digest && row.review?.digest === digest && paper(row) === reviewed;
    const verified = row => samePaper(row) && Number.isSafeInteger(row.output_id) && row.output_id > 0;
    const request = {
      op: "pharmacy/care-plan-document.issue",
      body: {patient: patientId, plan_id: plan.plan_id, expected_version: plan.version, draft, expected_digest: doc.digest,
        expected_actor: actor, issue_key: key},
      blocked: () => !live() || pending() !== saved ? "対象か発行状況が変わったため、発行していません。" : "",
      hold: () => {
        const attempts = new Set(saved?.attempts);
        const sending = {key, version: plan.version, digest: doc.digest, attempts: attempts.add(doc.digest), sending: true};
        planIssuesInFlight.set(ticket, sending);
        return () => {sending.sending = false;};
      },
      unknownAction: lookup,
      failure: error => {
        if (error.code === "outcome_unknown") return "発行結果が不明です。先に発行記録を確認してください。";
        if (saved) planIssuesInFlight.set(ticket, saved);
        else planIssuesInFlight.delete(ticket);
        return error.message;
      },
      review: {controls: [], title: draft ? "下書きの書面を確認" : "計画書の内容を確認",
        fields: [rxPatient(patientId), ["対象", planRef(plan)], ...doc.fields.map(([k, v]) => [k === "患者" ? "書面の氏名" : k, v])],
        description: (changed ? "前回の確認後に資料が変わりました。" : "") + source + (doc.as_of ? "資料の基準日 " + doc.as_of + "。" : "") +
          "印刷を取り消しても発行記録は残ります。印刷・PDF保存や提供の完了は記録しません。",
        accept: "発行して印刷画面へ"},
      staleNotice: stale, progress: "書面を確認して発行しています…",
      onResult: ({document: issued}) => {
        if (!verified(issued)) {
          waitForReceipt("発行結果を確認できません。再発行の前に発行記録を確認してください。", true);
          return;
        }
        planIssuesInFlight.delete(ticket);
        if (closed()) {
          action.message.textContent = "発行済みです。再発行すると別の記録が残ります。";
          showNotice("計画書の発行を記録しました。計画を閉じたため、印刷画面は開いていません。");
          return;
        }
        action.message.textContent = "発行を記録しました。";
        pharmacyDocument(issued, print)?.requirePrintCheck?.(async () => {
          if (!live()) return false;
          const fresh = await read(actor);
          return live() && samePaper(fresh);
        }, "印刷を中止しました。計画と現在の資料、発行できる範囲を確認してください。発行記録は残ります。");
      }
    };
    request.verify = data => verified(data?.document);
    return documentReview.withChecks({values: plan}, doc.review, request);
  }, {guard: current});
  return action.box;
}
