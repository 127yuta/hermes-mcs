"use strict";
// The visit report (pharmacy.visit_report): the records it cites and what its first version cannot make.
// The patient register owns the one report page. Other lists pass the typed row and recipient to it.
function reportScope(patientId) {
  const current = careRangeGuard();
  return () => current() && scopeAllowsPatient(patientId);
}
// A cited visit record, prescription or insurance period opens that very row in the patient's register, as a search
// hit does; the visit day and its purpose open that visit on the patient's visits tab (its day from the document).
function openReportVisit(patient, row, date) {
  return setScreen("patients", {patient, tab: "visits",
    ...(typeof date === "string" && date ? {section: {visit: row, date}} : {})});
}
const visitReportOpenVisit = (row, record) => openReportVisit(record.patient_id, row, record.values?.visit_date);
// 「載せない処方」: the rule's prescriptions for this visit as check boxes, read from the making materials of the cited
// visit record. A stored number that is not among them stays checked and is named, so nothing passes unseen; unchecking
// it drops it. The boxes for stored numbers are drawn at once, so the shared draft guard sees only what a person changed.
function visitReportExcludedInput(entry, value, id, record, onReadError) {
  const holder = el("input", null, "", {type: "hidden", id, name: entry.item});
  holder.value = documentControlText(entry, value);
  const list = el("ul", null, "visit-report-excluded");
  const status = el("p", "載る処方の候補を読み込んでいます…", "hc-quiet", {role: "status"});
  const node = el("div", null, "visit-report-excluded-field", {role: "group", "aria-labelledby": `${id}-label`},
    el("p", "印を付けた処方は書面に載りません。", "hc-quiet"), list, status, holder);
  const boxes = new Map(), names = new Map();
  const stored = () => holder.value.split("\n").map(line => line.trim()).filter(Boolean);
  let refreshReferences = () => {};
  const write = () => {
    holder.value = [...boxes].filter(([, box]) => box.checked).map(([key]) => key).join("\n");
    refreshReferences();
  };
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
    refreshReferences();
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
    const visit = materials.visit;
    if (visit?.visit_id !== record.visit_id || visit?.visit_date !== record.values?.visit_date ||
        visit?.status === "cancelled" || !["physician", "caremanager"].includes(record.recipient?.relation)) return;
    const references = el("div");
    node.append(references);
    let selection;
    refreshReferences = () => {
      const excluded = new Set(stored());
      const sources = known.filter(item => !excluded.has(String(item.prescription_id)));
      const key = JSON.stringify([...excluded].sort());
      if (selection === key) return;
      selection = key;
      references.replaceChildren(rxVisitFollowups(record.patient_id, visit, sources, () => permit() && selection === key, excluded));
    };
    refreshReferences();
  }, error => {
    if (!node.isConnected || !permit.sameScreen() || onReadError?.(error)) return;
    status.textContent = "載る処方の候補を読み込めませんでした。書面を開き直してください。";
  });
  return {node, input: holder, sync};
}

// The report's own mark is independent of the visit note, printing and provision.
// Opening the report alone never reads this history or writes a decision.
function visitReportCopies(record, onChanged, intent, onReadError) {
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
    const {current, signal} = reads.begin(() => panel.open && panel.isConnected && active.sameScreen());
    list.replaceChildren(el("p", "記録を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {record: state} = await api("hc/pharmacy/report-copy", {id}, {signal});
      if (!current()) return;
      if (!valid(state)) {
        onReadError?.({code: "version_conflict"});
        list.replaceChildren(el("p", "報告書の版が変わりました。文書を開き直してください。", "hc-caution"));
        return;
      }
      if (!active()) {
        list.replaceChildren(readProblem("表示範囲を切り替えていたため、転記の記録を確認してください。", null,
          () => load(true), current));
        return;
      }
      draw(state, current, active);
      if (focus) list.focus();
    } catch (error) {
      if (panel.isConnected && active.sameScreen() && onReadError?.(error)) return;
      if (current()) list.replaceChildren(readProblem("転記の記録を読み込めませんでした。", error, () => load(true)));
    }
  }
  function draw(state, current, active) {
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
        readBackRoot: panel,
        onDenied: error => active.sameScreen() && onReadError?.(error, false),
        review: {title: mark ? "この転記の記録を打ち消しますか" : "この報告書を薬歴へ写しましたか", fields,
          description: mark ? "元の記録を残し、打ち消したことを記録します。薬歴の内容は変わりません。" :
            "ご自身がこの版を薬歴へ写した場合だけ記録してください。電子薬歴への書き込みや、提供の記録は行いません。",
          controls: mark ? [] : [documentPaper(record)], accept: mark ? "記録を打ち消す" : "写したことを記録する"},
        verify: data => data?.record?.document_id === id && data.record.confirmed_version === number &&
          data.record.reverses === (mark?.copy_id ?? null) && Number.isSafeInteger(data.record.copy_id),
        hold: () => {saving = true; return () => {saving = false;};},
        saved: mark ? "転記の記録を打ち消しました。" : "この報告書を薬歴へ写したことを記録しました。"},
      {guard: () => current() && active() && signed(), pending: "報告書の転記の記録"});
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

const VISIT_REPORT_RELATIONS = {physician: "主治医", caremanager: "ケアマネジャー"};
documentKinds["pharmacy.visit_report"] = {
  workspace: {label: "報告書を開く", open: openVisitReportPage, recipientLinks: visitReportRecipientLinks},
  relations: VISIT_REPORT_RELATIONS,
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
  paper: {date: "報告日", empty: "記載なし", live: true, lines: header => {
    const drafter = header.drafter || {}, manager = drafter.care_manager;
    const managerText = manager?.organization ? `${manager.organization}${manager.contact ? `（${manager.contact}）` : ""}` : "";
    return {issuer: [["訪問した薬剤師", drafter.pharmacist]], patient: [["担当ケアマネジャー", managerText]],
      closing: [drafter.footer_note]};
  }},
};

// ---------- Making the visit reports of one confirmed visit record: choose the recipients once, one draft each ----------
// The server decides every rule (materials and prepare); this form only shows them and sends one request. Nothing is
// kept in browser storage, and answers that arrive after the patient or the operator changed are dropped.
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
      "下の一覧で内容を確かめてから作ってください。", "hc-caution"),
      el("label", null, "hc-field hc-check", {htmlFor: seen.id}, seen, el("span", "旧い様式の報告を確かめました")));
  }
  return {item, box, seen, entry};
}

// What prepare answered, one line per recipient. 「書面を開く」 draws that document's editor inside its line, so the
// other lines stay readable, and closing it returns focus to the button. 「文書一覧で開く」 hands the first document to
// done, which closes this form and reads the patient's list again.
function visitReportResults(patientId, results, recipients, done, visit, retry, onChanged, grouped = false) {
  const heading = el("h4", "作成の結果", "", {tabIndex: -1});
  const list = el("ul", null, "visit-report-results");
  const set = grouped ? null : visitReportSet({patientId, visitId: visit.visit_id, visitDate: visit.visit_date, changed: onChanged});
  const moved = update => {
    if (set?.isConnected) set.follow(update);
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
    if (!result.document_id) {
      list.append(row);
      continue;
    }
    const opener = el("button", null, "text-button", {type: "button"});
    function showPaper(open) {
      opener.textContent = open ? "書面を閉じる" : "書面を開く";
      opener.setAttribute("aria-label", `${name}の${opener.textContent}`);
      opener.setAttribute("aria-expanded", String(open));
    }
    showPaper(false);
    const holder = el("div", null, "visit-report-paper");
    holder.dataset.editingDocument = String(result.document_id);
    opener.onclick = () => {
      if (!holder.firstChild) {
        holder.append(documentEditor(result.document_id, {patientId, visitId: visit.visit_id,
          kind: "pharmacy.visit_report", recipient: recipient || null, onChanged: moved}));
        showPaper(true);
        return;
      }
      leaveEditors(holder, () => {
        holder.replaceChildren();
        showPaper(false);
        opener.focus();
      }, {closing: true}).catch(fail);
    };
    row.append(opener, holder);
    list.append(row);
  }
  const section = el("section", null, "visit-report-result-list", {"aria-label": "作成の結果"}, heading, list);
  if (set) section.append(set);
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
    const finish = el("button", "文書一覧で開く", "button", {type: "button"});
    finish.onclick = () => leaveEditors(section, () => done(made), {closing: true}).catch(fail);
    section.append(finish);
  }
  return {node: section, heading};
}

// Switch only among checked recipients. The reader is not a writable field or a choice of whom to send to.
function visitReportFirstPaper(patientId, visit, form, available, key) {
  const choice = el("select", null, "", {"aria-label": "プレビューする宛先"});
  const view = paperWorkspace(form, choice);
  // Cancelling a scope switch retires pending actions, but leaves this local view with the same reader.
  const current = patientWriteGuard(patientId);
  let rows = [], displayed, stopped = false;
  function stop(message) {
    stopped = true;
    choice.replaceChildren();
    choice.hidden = true;
    view.hold(message);
  }
  function render() {
    if (stopped) return;
    if (!current() || !canDraftClinical()) return stop("操作者や表示範囲を確認して、報告書を開き直してください。");
    const next = available.filter(row => row.box.checked);
    if (next.length !== rows.length || next.some((row, index) => row !== rows[index])) {
      rows = next;
      choice.replaceChildren(...rows.map(({entry}, index) => el("option",
        [VISIT_REPORT_RELATIONS[entry.relation], entry.organization, entry.contact].filter(Boolean).join(" ・ "),
        "", {value: String(index)})));
      choice.value = String(Math.max(rows.indexOf(displayed), 0));
    }
    choice.hidden = rows.length < 2;
    const row = rows[Number(choice.value)], reset = displayed !== row;
    displayed = row;
    if (!row) return view.hold("宛先を選ぶと、その宛先の書面を確認できます。");
    const {entry} = row, paper = entry.preview;
    if (entry.document) return view.hold("作成済みの文書があります。下の一覧から文書を開いて内容を確認してください。");
    if (entry.old_reports?.length || entry.former?.length) {
      return view.hold("以前の報告書や宛先を確認し、下書きを作ってから書面を確認してください。");
    }
    if (!paper || paper.status !== "draft" || paper.patient_id !== patientId || !paper.header?.recipient ||
        !Array.isArray(paper.form) || !paper.values || !documentMatches(paper, {
          kind: "pharmacy.visit_report", visitId: visit.visit_id, recipient: entry})) {
      return view.hold("作成前に書面を表示できません。宛先と元の記録を確認してください。");
    }
    const message = rxProfession() && key.value.trim() ? key.value : "";
    view.display(documentPaper({...paper, values: {...paper.values, key_message: message}}, {preparing: true}),
      "作成前・未保存", {reset});
  }
  choice.onchange = render;
  key.addEventListener("input", render);
  for (const row of available) row.box.addEventListener("change", render);
  render();
  return {node: view.node, render, stop};
}

// A transfer keeps handwritten notes. Bind the choice to the draft actually shown, including after settings.
const visitReportChoiceKey = entry => entry.document?.retarget ?
  JSON.stringify([documentRecipientKey(entry), entry.document.document_id, entry.document.version]) : documentRecipientKey(entry);
const visitReportTransfers = entries => entries.filter(entry => entry.document?.retarget).map(visitReportChoiceKey).sort();

// Keep the message and the exact recipients across a re-read, never an earlier check of the old reports.
function visitReportForm(patientId, materials, {reread, done, kept, onChanged, onPrepared, onDenied, grouped, fixed, source}) {
  const form = el("form", null, "hc-form visit-report-form", {noValidate: true});
  if (fixed) return fixed({patientId, form, ...source});
  const problems = formProblems(form);
  const status = el("div", null, "visit-report-status", {role: "status"});
  const visit = materials.visit, coverage = materials.coverage;
  const insurance = coverage ? `${{medical: "医療保険", care: "介護保険"}[coverage.kind] || coverage.kind}${coverage.care_level ? `（${coverage.care_level}）` : ""}` :
    "未登録";
  form.append(el("h4", "訪問の報告書を作る"), problems.summary, kv([
    ["訪問", `${longDay(visit.visit_date)} ・ ${kindLabel(visit.kind)} ・ 訪問番号 ${visit.visit_id} ・ 記録ID ${materials.record.record_id}`],
    ["保険の別", insurance]]));
  const blockers = materials.blockers || [];
  const permit = patientWriteGuard(patientId);
  const canEditOffice = () => (hc.resident ? hc.staffAdmin === true :
    hc.staff.some(person => person.staff_id === hc.actor && person.active && person.admin)) && canWriteNonclinical();
  const officeLabels = {name: "事業所名（必須）", address: "事業所の住所", phone: "事業所の電話番号", fax: "事業所のFAX番号"};
  const missingOfficeKeys = Array.isArray(materials.office_missing) && materials.office_missing.length
    ? materials.office_missing : ["name"];
  const missingOfficeText = missingOfficeKeys.map(k => officeLabels[k] || k).join("、");
  let firstProblem = null, officeAction = null;
  let syncOfficeAction = () => {};
  for (const code of blockers) {
    const line = el("p", VISIT_REPORT_BLOCKERS[code] || visitReportProblem(code), "hc-caution");
    if (code === "office_profile_missing") {
      officeAction = el("span", null, "visit-report-office-action");
      line.append(" ", officeAction);
    }
    if (code === "visit_not_done") {
      const pending = documentIntent(patientId);
      const check = el("button", "訪問の状態を確認", "text-button", {type: "button"});
      check.onclick = () => {
        if (form.isConnected && permit() && pending()) return openReportVisit(patientId, visit.visit_id, visit.visit_date);
      };
      line.append(" ", check);
    }
    line.tabIndex = -1;
    firstProblem ??= line;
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
  let finished = false, preview;
  form.classList.add("actor-restricted");
  form.refreshActor = () => {
    key.readOnly = finished || !permit() || !canDraft || !canDraftClinical() || !rxProfession();
    writerNote.hidden = !canDraft || rxProfession();
    syncOfficeAction();
    preview?.render();
  };
  form.append(el("div", null, "hc-field visit-report-key", el("label", "一番伝えたいこと（任意）", "", {htmlFor: keyId}), key,
    el("small", "ここに書いた文は、選んだ宛先の新しい下書きすべての先頭に入ります。後から宛先ごとに直せます。", "hc-quiet"),
    writerNote));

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
  const choiceKey = ({entry}) => visitReportChoiceKey(entry);
  if (canDraft && materials.record) bindEditorDraft(form, ["visitReport", patientId, visit.visit_id, visit.created_at, visit.version, visit.visit_date,
    materials.record.record_id, materials.record.version, available.map(choiceKey)]);
  if (kept) {
    if (kept.forceReselect) {
      for (const row of available) row.box.checked = false;
      reset();
    } else {
      key.value = kept.message;
      if (kept.selected) for (const row of available) row.box.checked = kept.selected.has(choiceKey(row));
      reset.compare();
    }
  }
  const selected = () => available.filter(row => row.box.checked);
  syncOfficeAction = () => {
    if (!officeAction) return;
    if (canEditOffice()) {
      const settings = el("button", "事業所の設定を開く", "text-button", {type: "button"});
      settings.onclick = () => {
        if (!form.isConnected || !permit() || !canEditOffice()) return;
        const returnScope = careScopeGuard();
        // Leaving discards edits. Keep only the references needed to check the new materials.
        const snapshot = {
          patient: patientId,
          visit: visit.visit_id,
          created: visit.created_at,
          date: visit.visit_date,
          visitVersion: visit.version,
          recordId: materials.record.record_id,
          recordVersion: materials.record.version,
          recipientKeys: materials.recipients.map(documentRecipientKey),
          transfers: visitReportTransfers(materials.recipients),
        };
        const returnTo = {
          label: "元の報告書作成に戻る",
          summary: `患者ID ${patientId}・${longDay(visit.visit_date)}（訪問番号 ${visit.visit_id}）の報告書作成`,
          current: () => returnScope() && scopeAllowsPatient(patientId),
          open: () => {
            if (!returnTo.current()) return;
            const workTarget = {
              patient: patientId, visit: visit.visit_id, created: visit.created_at, date: visit.visit_date,
              section: "reports", current: returnTo.current, reportReturn: snapshot,
            };
            const onShown = async tab => {
              if (tab !== "edit" || hc.mode !== "patients" || hc.patient !== patientId || !returnTo.current()) return;
              const card = hc.page?.querySelector('[data-register-section="reports"]');
              if (!card) return;
              await card.registerReady;
              if (!card.isConnected || hc.mode !== "patients" || hc.patient !== patientId || !returnTo.current()) return;
              const addArea = card.querySelector(".report-workspace")?.querySelector(".hc-adder");
              if (addArea && (!addArea.firstChild || addArea.hidden) && typeof addArea.reveal === "function") {
                addArea.reveal();
              }
            };
            return setScreen("patients", {patient: patientId, tab: "edit", section: "reports", workTarget, onShown});
          },
        };
        return setScreen("office", {section: "settings", focusSetting: "core.office.name", returnTo});
      };
      officeAction.replaceChildren(settings);
    } else {
      officeAction.replaceChildren(el("span",
        `設定を変更する権限がありません。管理者へ次の不足項目の設定を依頼してください：${missingOfficeText}（自動での連絡や下書きの作成は行いません）。`));
    }
  };
  form.refreshActor();
  if (canDraft && hc.actor && !blockers.length && available.length) {
    preview = visitReportFirstPaper(patientId, visit, form, available, key);
  }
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
      expected_visit_version: visit.version, expected_visit_created_at: visit.created_at, key_message: text,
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
    if (error && permit() && reportWriteDenied(error) && onDenied?.(error)) return;
    if (!current() || !canDraftClinical()) {
      reset.compare();
      preview?.stop("表示範囲が変わりました。画面を更新してください。");
      status.replaceChildren(el("p", "送信後に患者の範囲や操作者、権限が変わりました。再送せず、対象の患者の「作成した報告書」で結果を確認してください。",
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
        preview?.stop("作成状況を更新して、保存された内容を確認してください。");
        const again = el("button", "作成状況を更新する", "text-button", {type: "button"});
        again.onclick = () => {
          // The original submission is over. A new read on the retained form has its own scope request.
          if (!form.isConnected || !pending.sameScreen()) return;
          onChanged?.();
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
    if (preview) {
      preview.stop("下書きの作成結果を確認してください。");
      part.replaceChildren(form, result);
    }
    form.refreshActor();
    set.disabled = true;
    make.hidden = true;
    const shown = visitReportResults(patientId, answer.record.results, materials.recipients || [], done, visit, retry, onChanged, grouped);
    result.replaceChildren(shown.node);
    if (answer.record.results.some(row => row.document_id && row.state !== "failed")) onPrepared?.();
    onChanged?.();
    shown.heading.focus();
  };
  // The results, the editors they open and the set's own forms live beside this form, never inside it: a submit in
  // them must not reach this form and send prepare again, and their input must not count as this form's.
  const part = el("div", null, "visit-report-make", preview?.node || form, result);
  part.focusEntry = () => (firstProblem || available[0]?.box || recipients[0]?.open || key).focus();
  // In particular, an unknown result keeps "prepare" disabled until the user checks its outcome.
  part.canFollowRecipient = () => !make.disabled && !finished && !form.inert && permit();
  part.recipientEntry = (target, fresh) => {
    if (!part.canFollowRecipient() || patientId !== target.patient || visit.status === "cancelled" ||
        visit.visit_id !== target.visit || visit.created_at !== target.created) return;
    const matches = recipients.filter(row => row.entry.relation === target.relation);
    if (matches.length !== 1) return;
    const [row] = matches;
    if (!Number.isSafeInteger(row.entry.organization_id) || row.entry.organization_id < 1) return;
    if (fresh) {
      const now = fresh.recipients.filter(entry => entry?.relation === target.relation);
      if (now.length !== 1 || documentRecipientKey(now[0]) !== documentRecipientKey(row.entry)) return;
    }
    if (!row.box.disabled) return row.box;
    // The only button on a blocked row opens the former recipient's draft.
    row.item.tabIndex = -1;
    return row.item;
  };
  return part;
}

// A checklist row names a role, not an organization. Never check a box or infer a recipient from the text.
function visitReportRecipientLinks(panel, record, issue) {
  if (issue.item !== "recipient" || !Array.isArray(issue.missing_recipients)) return;
  const page = panel.closest(".report-workspace");
  const {patient_id: patient, visit_id: visit} = record, created = issue.visit_created_at;
  const opener = documentOpener(record.kind);
  if (!page?.reportRecipient || !opener || !hc.actor || record.current === false ||
      !Number.isSafeInteger(patient) || patient < 1 || !Number.isSafeInteger(visit) || visit < 1 ||
      !Number.isFinite(created) || (record.visit_created_at != null && record.visit_created_at !== created)) return;
  const shown = documentIntent(patient);
  const allowed = () => shown.sameScreen() && canDraftClinical() && documentOpener(record.kind) === opener;
  if (!allowed()) return;
  const notice = el("p", "", "hc-caution", {role: "status", hidden: true});
  const links = el("div", null, "output-filters");
  for (const relation of new Set(issue.missing_recipients)) {
    if (typeof relation !== "string" || !Object.hasOwn(VISIT_REPORT_RELATIONS, relation)) continue;
    const button = el("button", VISIT_REPORT_RELATIONS[relation] + "の宛先欄へ", "text-button", {type: "button"});
    button.onclick = async () => {
      const intent = documentIntent(patient);
      let cancelled = false;
      const current = () => !cancelled && button.isConnected && page.contains(button) && allowed() && intent();
      if (!current() || scopeLeavePending(page) || links.getAttribute("aria-busy")) return;
      notice.hidden = true;
      const follow = watchActionFocus(document.activeElement, {reading: true, owner: button, onCancel: () => {cancelled = true;}});
      links.setAttribute("aria-busy", "true");
      let result, keepFocus;
      try {
        result = await page.reportRecipient({patient, visit, created, relation}, current);
      } finally {
        links.removeAttribute("aria-busy");
        keepFocus = follow();
      }
      if (!keepFocus || !current()) return;
      const entry = result?.entry;
      if (!entry?.isConnected) {
        notice.textContent = result?.notice || "宛先欄を開けません。作成中の入力、訪問記録、患者の関係機関を確認してください。";
        notice.hidden = false;
        return;
      }
      entry.focus({preventScroll: true});
      entry.scrollIntoView({block: "center"});
    };
    links.append(button);
  }
  if (links.childElementCount) return el("div", null, "", links, notice);
}

function openVisitReportPage(patientId, visitId, item, back) {
  if (!scopeAllowsPatient(patientId)) return;
  if (!item) return pharmacyOpenRegister({patient: patientId, visit: visitId}, "reports");
  if (item.patient_id !== patientId || item.kind !== "pharmacy.visit_report" || item.visit_id !== visitId) return;
  const target = {patient: patientId, visit: visitId, created: item.visit_created_at,
    documentKind: item.kind, schemaVersion: item.schema_version, organization: item.recipient?.organization_id,
    relation: item.recipient?.relation, contact: item.recipient?.contact_id, back};
  return openRegisterSearchHit({source: "reports", patient_id: patientId, document_id: item.document_id}, "reports",
    {caption: "この訪問の報告書", openDocument: true, workTarget: target});
}

// A named visit must never fall through to the newest record, even on the same day.
function visitReportMatch(records, target) {
  const matches = records.filter(row => row.visit_id === target.visit);
  if (matches.length === 1 && matches[0].visit_status !== "cancelled" && pharmacyMatchesVisit(target, matches[0])) return matches[0];
}

// Both storage formats use this selector.
function visitReportSource(records, target) {
  const node = field(["record_id", "確定した訪問記録", "select", {}], "", "pharmacy-report");
  const visit = {node, input: node.querySelector("select")};
  for (const record of records) {
    visit.input.append(el("option", `${visitWhen(record)} ・ 訪問番号 ${record.visit_id} ・ 記録ID ${record.record_id}`,
      "", {value: String(record.record_id)}));
  }
  const row = target?.visit ? visitReportMatch(records, target) : records[0];
  visit.input.value = row ? String(row.record_id) : "";
  return {...visit, row};
}

function visitReportMaker({patientId, visitId = null, target = null, readRecords: loadRecords, done, onChanged,
  onPrepared, onDenied, grouped = false, fixed = null}) {
  const box = el("div", null, "visit-report-maker");
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const scope = reportScope(patientId), view = hc.view;
  let actor = hc.actor;
  const permit = () => scope() && hc.patient === patientId && hc.view === view && sameReader(actor);
  function refuse(error) {
    if (!pharmacyReferenceDenied(error) && error?.status !== 404 && error?.code !== "not_found") return false;
    reads.cancel();
    records = [];
    chosenId = null;
    for (const editor of editingControls(box)) trackEditor(editor, false);
    picker.replaceChildren();
    area.replaceChildren(el("p", "報告書を表示できません。患者と閲覧範囲を確認してください。", "hc-caution", {role: "alert"}));
    onDenied?.(error);
    return true;
  }
  function beginRead(retry) {
    // A pending read expires on a scope attempt. A retained page may start a fresh read after cancellation.
    const request = scopeRequest;
    const {current, signal} = reads.begin(() => box.isConnected && hc.patient === patientId);
    const active = () => current() && permit();
    const valid = () => {
      if (!current()) return false;
      if (permit() && request === scopeRequest) return true;
      area.replaceChildren(readProblem("操作者か表示範囲が変わりました。報告書の作成画面を開き直してください。",
        null, permit() ? retry : null, active));
      return false;
    };
    return {current: valid, active, signal};
  }
  let records = [], chosenId = null, wantFocus = false, loading = null;
  let officeReturn = target?.reportReturn && target.reportReturn.patient === patientId ? target.reportReturn : null;
  if (officeReturn) target.reportReturn = null;
  const picker = el("div");
  const area = el("div");
  box.append(picker, area);
  // A later selection replaces the initial read. A superseded response cannot clear its successor.
  function trackRead(read) {
    return options => {
      const pending = read(options);
      loading = pending;
      return pending.finally(() => {if (loading === pending) loading = null;});
    };
  }
  async function materialsFor(chosen, signal) {
    if (!chosen) return;
    const preview = canDraftClinical() && hc.actor ? {preview: "1", actor: hc.actor} : {};
    const materials = await api("hc/pharmacy/visit-report-materials", {record_id: chosen.record_id, ...preview}, {signal});
    const record = materials?.record, visit = materials?.visit;
    if (!Number.isSafeInteger(chosen.visit_id) || chosen.visit_id < 1 || record?.record_id !== chosen.record_id ||
        record.patient_id !== patientId || record.status !== "confirmed" || visit?.visit_id !== chosen.visit_id ||
        (record.visit_id != null && record.visit_id !== chosen.visit_id) ||
        (visit.patient_id != null && visit.patient_id !== patientId) ||
        !Number.isSafeInteger(chosen.version) || chosen.version < 1 || record.version !== chosen.version ||
        !Number.isSafeInteger(chosen.visit_version) || chosen.visit_version < 1 || visit.version !== chosen.visit_version ||
        !isDayValue(chosen.visit_date) || visit.visit_date !== chosen.visit_date ||
        !Number.isFinite(chosen.visit_created_at) || visit.created_at !== chosen.visit_created_at ||
        !Array.isArray(materials.recipients)) return;
    return materials;
  }
  const readMaterials = trackRead(async ({notice = "", kept = null} = {}) => {
    if (!permit()) return;
    if (actor == null && !hc.actor && canDraftClinical()) {
      const prompt = el("div", null, "actor-restricted",
        el("p", "操作者を選ぶと、報告書の作成を始められます。", "hc-quiet"), operatorPrompt());
      prompt.refreshActor = () => {
        if (prompt.isConnected && hc.actor && permit() && canDraftClinical()) return readMaterials();
      };
      area.replaceChildren(prompt);
      if (wantFocus) prompt.querySelector("button")?.focus();
      wantFocus = false;
      return;
    }
    actor ??= hc.actor;
    const retry = () => readMaterials({notice, kept});
    const {current, active, signal} = beginRead(retry);
    const chosen = records.find(row => row.record_id === chosenId);
    // The form is temporarily absent. Its text and choices still guard a record switch or a closed page.
    trackEditor(area, Boolean(kept), "報告書の作成");
    area.replaceChildren(el("p", "報告書の材料を読み込んでいます…", "hc-quiet", {role: "status"}));
    let materials, mismatch = false;
    try {
      materials = await materialsFor(chosen, signal);
      if (!current()) return;
      if (!materials) {
        mismatch = true;
        throw new Error("読み込んだ材料が選んだ訪問記録と合いません。一覧を更新して、訪問日と記録を確認してください。");
      }
    } catch (error) {
      if ((active() && refuse(error)) || !current()) return;
      const recover = mismatch ? () => readRecords({previous: chosen, notice, kept}) : retry;
      area.replaceChildren(readProblem("報告書の材料を読み込めませんでした。", error, recover, active),
        ...(kept?.message ? [el("p", "未保存の入力", "hc-quiet"), el("p", kept.message)] : []));
      return;
    }
    trackEditor(area, false);
    let effectiveNotice = notice, effectiveKept = kept;
    // Keep the return snapshot through a source re-selection and any superseded material reads.
    if (officeReturn && chosen.visit_id === officeReturn.visit && chosen.visit_created_at === officeReturn.created) {
      const beforeRecipients = JSON.stringify([...(officeReturn.recipientKeys || [])].sort());
      const changedRecipients = beforeRecipients !== JSON.stringify(materials.recipients.map(documentRecipientKey).sort());
      const changedTransfers = JSON.stringify(officeReturn.transfers || []) !== JSON.stringify(visitReportTransfers(materials.recipients));
      officeReturn = null;
      if (changedRecipients || changedTransfers) {
        effectiveNotice = changedRecipients ?
          "事業所の設定から戻った間に宛先が変わりました。最新の宛先を確認して選び直してください。" :
          "事業所の設定中に引き継ぐ下書きが変わりました。文書番号と版を確認し、宛先を選び直してください。";
        effectiveKept = {forceReselect: true};
      }
      wantFocus = true;
    }
    const form = visitReportForm(patientId, materials, {reread: readMaterials, done: id => done(id, chosen),
      onPrepared: () => onPrepared?.(chosen), onDenied: refuse, kept: effectiveKept, onChanged, grouped});
    area.replaceChildren(...(effectiveNotice ? [el("p", effectiveNotice, "hc-caution", {role: "alert"})] : []), form);
    if (effectiveNotice || wantFocus) form.focusEntry();
    wantFocus = false;
  });
  function switchRecord(select, next) {
    chosenId = next;
    select.value = String(next);
    return readMaterials();
  }
  const readRecords = trackRead(async ({previous, notice, kept} = {}) => {
    const retry = () => readRecords({previous, notice, kept});
    const {current, active, signal} = beginRead(retry);
    picker.replaceChildren();
    area.replaceChildren(el("p", "確定した訪問記録を確かめています…", "hc-quiet", {role: "status"}));
    try {
      const answer = await (loadRecords ? loadRecords() : api("hc/pharmacy/visit-records", {patient_id: patientId}, {signal}));
      if (!current()) return;
      records = answer.records.filter(row => row.patient_id === patientId && row.status === "confirmed" &&
        (visitId == null || row.visit_id === visitId));
      if (records.some(row => !Number.isSafeInteger(row.record_id) || row.record_id <= 0) ||
          new Set(records.map(row => row.record_id)).size !== records.length) throw new Error("訪問記録を照合できません。");
    } catch (error) {
      if ((active() && refuse(error)) || !current()) return;
      area.replaceChildren(readProblem("元になる訪問記録を読み込めませんでした。", error, retry, active));
      return;
    }
    const returned = officeReturn;
    const source = visitReportSource(records, previous ? {patient: patientId, visit: previous.visit_id,
      created: previous.visit_created_at} : target);
    if (!records.length || !source.input.value) {
      const again = el("button", "記録の表示を更新する", "text-button", {type: "button"});
      again.onclick = () => active() && retry();
      const message = records.length ? "選んだ訪問の確定記録を特定できません。訪問番号と記録IDを確認してください。" :
        "確定した訪問記録がありません。「訪問の記録」で薬剤師が確定すると報告書を作れます。";
      area.replaceChildren(el("p", message, "hc-quiet"), reportRecordButton(target || {patient: patientId}), again);
      return;
    }
    if (fixed) {
      if (records.length > 1 && !target?.visit) {
        source.input.prepend(el("option", "訪問の記録を選択", "", {value: ""}));
        source.input.value = "";
      }
      area.replaceChildren(visitReportForm(patientId, null, {fixed, source: {records, target, visit: source, onDenied: refuse}}));
      if (wantFocus) source.input.focus();
      wantFocus = false;
      return;
    }
    const {input: select, row: latest} = source;
    const returnedChanged = Boolean(returned && (returned.recordId !== latest.record_id || returned.recordVersion !== latest.version ||
      returned.visitVersion !== latest.visit_version || returned.date !== latest.visit_date ||
      returned.created !== latest.visit_created_at));
    const reselect = returnedChanged || Boolean(previous && (previous.record_id !== latest.record_id || previous.version !== latest.version ||
      previous.visit_version !== latest.visit_version || previous.visit_date !== latest.visit_date ||
      previous.visit_created_at !== latest.visit_created_at));
    chosenId = reselect ? null : latest.record_id;
    if (reselect) {
      select.prepend(el("option", "訪問の記録を選択", "", {value: "", disabled: true}));
      select.value = "";
      const reselectMsg = returnedChanged ?
        "事業所の設定から戻った間に、訪問または訪問記録が変わりました。最新の訪問日と記録IDを確認して、選び直してください。" :
        "訪問か記録が変わりました。最新の訪問日と記録IDを確認して、選び直してください。";
      area.replaceChildren(el("p", reselectMsg, "hc-caution", {role: "alert"}));
    }
    if (records.length > 1 || reselect) {
      // Only an explicit choice of the original visit and record may recover its unsaved input.
      select.onchange = async () => {
        const next = Number(select.value);
        if (!select.isConnected || !permit()) return;
        if (!chosenId && next === previous?.record_id && next === latest.record_id &&
            previous.visit_created_at === latest.visit_created_at) {
          chosenId = next;
          return readMaterials({notice, kept});
        }
        await leaveEditors(area, () => {switchRecord(select, next);},
          {current: () => select.isConnected && permit() && Number(select.value) === next}).catch(fail);
        select.value = chosenId == null ? "" : String(chosenId);
      };
      picker.replaceChildren(source.node);
    }
    if (reselect) select.focus();
    else return readMaterials({notice, kept});
  });
  // Opening moves focus to the first control; while the materials are still read, it moves once they are drawn.
  box.focusEntry = () => {
    const entry = picker.querySelector("select") || area.querySelector("form")?.querySelector("select, input, textarea");
    if (entry) entry.focus(); else wantFocus = true;
  };
  readRecords();
  box.recipientEntry = async (destination, current) => {
    // A finding can overtake the normal open while its record list is still pending.
    wantFocus = false;
    if (!records.length) target = destination;
    // The selected record's materials may already be in flight, even if its form is not mounted yet.
    const selectedAtClick = chosenId;
    if (loading) await loading;
    const valid = () => box.isConnected && current() && permit() && !scopeLeavePending(box);
    if (!valid()) return;
    const row = visitReportMatch(records, destination);
    if (!row) return;
    const form = area.querySelector(".visit-report-make");
    if (form && !form.canFollowRecipient()) {
      return {notice: "宛先欄を開けません。先に報告書の作成結果を確認してください。"};
    }
    if (row.record_id !== chosenId) {
      // Never discard another visit's input, pending save or result just to follow a finding.
      const select = picker.querySelector("select");
      if (!select || !chosenId || hasEditors(area)) return;
      await switchRecord(select, row.record_id);
    }
    if (!valid() || chosenId !== row.record_id) return;
    const shown = area.querySelector(".visit-report-make");
    if (!shown) return;
    if (row.record_id !== selectedAtClick) return {entry: shown.recipientEntry(destination)};
    // Recheck the current contact without replacing the form, its edits or the outcome of a save.
    const {current: displayed, signal} = reads.begin(() => box.isConnected && permit() &&
      area.contains(shown) && chosenId === row.record_id);
    let fresh;
    try {
      fresh = await materialsFor(row, signal);
    } catch (error) {
      if (displayed()) refuse(error);
      return;
    }
    if (!displayed() || !valid() || !fresh || fresh.visit.status === "cancelled") return;
    const entry = shown.recipientEntry(destination, fresh);
    return entry ? {entry} : {notice: "宛先欄を開けません。現在の宛先と照合できませんでした。入力は残っています。患者の関係機関を確認してください。"};
  };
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

documentKinds["pharmacy.visit_report"].open = visitReportMaker;
// Build the local preview as text. Reuse the print tray, so the current page and patient list stay off paper.
function pharmacyPaper(doc) {
  const head = [{text: doc.watermark || "確定済み", className: doc.watermark ? "draft-label" : ""}];
  if (doc.plan_id && doc.as_of) {
    const patient = doc.fields.find(([key]) => key === "患者")?.[1];
    const context = [patient, "患者ID " + doc.patient_id, "計画 " + doc.plan_id, "第" + doc.version + "版"];
    if (!doc.fields.some(([key]) => key === "書面の作成方法")) context.push("資料の基準日 " + doc.as_of);
    head.push({text: context.join(" ・ ")});
  }
  return carePaper({title: doc.title, head, rows: doc.fields, watermark: doc.watermark,
    className: doc.plan_id ? "pharmacy-document care-paper" : "pharmacy-document"});
}
function pharmacyDocument(doc, trigger) {
  return showPrintPreview(doc.title, trigger, pharmacyPaper(doc));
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
