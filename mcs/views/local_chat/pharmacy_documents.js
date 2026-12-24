"use strict";
// The visit report (pharmacy.visit_report): the records it cites and what its first version cannot make.
// Its opener (open, visitReportMaker below) is registered with the form switch (documentOpener), so the old
// 「報告を作る」 and the new entry never show together.
// A cited visit record or prescription opens that very row in the patient's register, as a search hit does.
documentKinds["pharmacy.visit_report"] = {
  suggestion: {purpose: "pharmacy.report_shorten", qualification: "pharmacy.pharmacist"},
  evidence: {"pharmacy.visit_day": {label: "訪問"},
    "pharmacy.visit_record": {label: "訪問記録", open: (row, record) =>
      openRegisterSearchHit({source: "records", patient_id: record.patient_id, record_id: row}, "records")},
    "pharmacy.coverage": {label: "保険の別"}, "pharmacy.visit_purpose": {label: "訪問の目的と依頼"},
    "pharmacy.visit_report_selection": {label: "この訪問で選んだ処方と保険"},
    "pharmacy.prescription": {label: "処方", open: (row, record) =>
      openRegisterSearchHit({source: "prescriptions", patient_id: record.patient_id, prescription_id: row}, "prescriptions")}},
  note: "医師あては主治医だけに作れます。主治医以外の医師・歯科医師あての報告書は、最初の版では作れません。",
  // The report's own heading (header.drafter, fixed at confirmation): the pharmacist who visited under the office, the
  // care manager in charge on the visit day after the patient, and the office's fixed note after the body. An older
  // version without these, or a blank one, adds nothing.
  paper: {date: "報告日", lines: header => {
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
  version_conflict: "訪問か記録が変わりました。最新の内容を読み直したので、確かめてからもう一度押してください。",
  not_qualified: "「一番伝えたいこと」を書けるのは薬剤師だけです。欄を空にして作るか、薬剤師が操作してください。",
  unlinked_recipient: "宛先の事業所との関係が変わりました。最新の内容を読み直したので、宛先を選び直してください。",
  not_found: "この訪問記録を確かめられません。画面を読み直してください。",
  report_form_disabled: "新しい様式の報告書は、いま作れない設定になっています。画面を読み直してください。",
};
const VISIT_REPORT_STATES = {created: "作成しました", regenerated: "作り直しました", kept: "既にあります", failed: "作れませんでした"};
// materials names a document by its status only (no version number), so the stage is worded here.
const VISIT_REPORT_STAGES = {draft: "下書き", correcting: "訂正中", confirmed: "確定済み"};
const visitReportStage = doc => VISIT_REPORT_STAGES[doc.status] || "状態を確認できない";
const VISIT_REPORT_KINDS = {regular: "定期", temporary: "臨時", "": "定期・臨時の区分は未入力"};
const visitReportProblem = code => VISIT_REPORT_PROBLEMS[code] || DOCUMENT_PROBLEMS[code] || HC_ERRORS[code] ||
  "作れませんでした。画面を読み直してください。";

function visitReportPrescriptions(chosen) {
  const lead = chosen.state === "since_previous" ? `前の訪問（${chosen.previous_visit_on}）の後に出た処方を載せます。` :
    chosen.state === "latest" ? "前の訪問の後に出た処方が無いため、この訪問日までのいちばん新しい定期の処方を載せます。" :
    "載せる処方の記録がありません。報告書には、何を探して見つからなかったかを書きます。";
  const list = el("ul", null, "visit-report-prescriptions");
  for (const item of chosen.items || []) {
    list.append(el("li", [item.issued_on, item.institution, item.department, VISIT_REPORT_KINDS[item.prescription_kind] ??
      item.prescription_kind].filter(Boolean).join(" ・ ")));
  }
  return el("div", null, "", el("p", lead, "hc-quiet"), ...(list.children.length ? [list] : []));
}

// One recipient: its check box with the first choice, an existing document (its text stays as it is) and any old-form
// report that has to be seen first.
function visitReportRecipient(entry, index) {
  const id = `visit-report-recipient-${index}-${++recordControlId}`;
  const box = el("input", null, "", {type: "checkbox", id, name: "recipient", value: entry.relation});
  box.checked = Boolean(entry.selected);
  const contact = entry.contact ? `（${entry.contact}）` : "";
  const item = el("li", null, "visit-report-recipient",
    el("label", null, "hc-field hc-check", {htmlFor: id}, box,
      el("span", `${VISIT_REPORT_RELATIONS[entry.relation]}　${entry.organization}${contact}`)));
  const held = entry.document;
  if (held) {
    item.append(el("p", `${visitReportStage(held)}の文書が既にあります（文書 ${held.document_id}）。この宛先の文書は変わりません。`, "hc-quiet"));
    if (held.key_message) item.append(el("p", `先頭の文　${held.key_message}`, "visit-report-key-held"));
    if (held.status === "draft" && held.problems?.length) {
      item.append(el("p", "作った後に元の記録（処方・保険の登録など）が変わりました。「下書きを作る」で今の内容に作り直します。", "hc-caution"));
    }
  }
  for (const former of entry.former || []) {
    item.append(el("p", `前の担当（${former.contact || "担当者未登録"}）あての${visitReportStage(former)}の文書があります（文書 ${former.document_id}）。` +
      "読むことはできますが、訂正はできません。選ぶと今の担当者あてに新しく作ります。", "hc-quiet"));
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
function visitReportResults(patientId, results, recipients, done) {
  const heading = el("h4", "作成の結果", "", {tabIndex: -1});
  const list = el("ul", null, "visit-report-results");
  for (const result of results) {
    const recipient = recipients.find(entry => entry.relation === result.relation);
    const name = `${VISIT_REPORT_RELATIONS[result.relation]}　${recipient?.organization || `事業所ID ${result.organization_id}`}`;
    const outcome = VISIT_REPORT_STATES[result.state] || result.state;
    const text = result.state === "failed" ? `${outcome}（${visitReportProblem(result.code)}）` : outcome;
    const row = el("li", null, "visit-report-result", el("span", `${name}：${text}`, result.state === "failed" ? "hc-caution" : ""));
    if (result.state === "kept") {
      row.append(el("p", "既にある文書なので、「一番伝えたいこと」を含めて中身は変えていません。", "hc-quiet"));
      const held = recipient?.document?.key_message;
      if (held) row.append(el("p", `先頭の文　${held}`, "visit-report-key-held"));
    }
    const opener = el("button", "書面を開く", "text-button", {type: "button", "aria-expanded": "false",
      "aria-label": `${name}の書面を開く`});
    const holder = el("div", null, "visit-report-paper");
    opener.onclick = () => {
      if (!holder.firstChild) {
        holder.append(documentEditor(result.document_id, {patientId}));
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
  const section = el("section", null, "visit-report-result-list", {"aria-label": "作成の結果"}, heading, list);
  const made = results.find(result => result.document_id)?.document_id;
  if (made) {
    const finish = el("button", "作成を終える", "button", {type: "button"});
    finish.onclick = () => leaveEditors(list, () => done(made), {closing: true}).catch(fail);
    section.append(finish);
  }
  return {node: section, heading};
}

// The form drawn from one materials answer. `kept` carries the key message typed before a re-read.
function visitReportForm(patientId, materials, {reread, done, kept = ""}) {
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
  key.value = kept;
  const writer = rxProfession();
  key.readOnly = !writer;
  form.append(el("div", null, "hc-field visit-report-key", el("label", "一番伝えたいこと（任意）", "", {htmlFor: keyId}), key,
    el("small", "ここに書いた文は、選んだ宛先の新しい下書きすべての先頭に入ります。後から宛先ごとに直せます。", "hc-quiet"),
    ...(writer ? [] : [el("small", "薬剤師が書く欄です。空のままでも下書きは作れます。", "hc-quiet")])));

  const recipients = (materials.recipients || []).map(visitReportRecipient);
  const set = el("fieldset", null, "hc-group visit-report-recipients", el("legend", "宛先"));
  const reason = VISIT_REPORT_REASONS[materials.selection_reason];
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
  form.append(set, el("fieldset", null, "hc-group", el("legend", "載る処方"), visitReportPrescriptions(materials.prescriptions || {})));

  const make = el("button", "下書きを作る", "button button-primary", {type: "submit"});
  const result = el("div", null, "visit-report-outcome");
  if (!blockers.length && recipients.length) form.append(make);
  form.append(status, result);
  const reset = guardForm(form, "報告書の作成");
  let busy = false;
  form.onsubmit = async event => {
    event.preventDefault();
    if (busy) return;
    const chosen = recipients.filter(row => row.box.checked);
    const issues = chosen.length ? chosen.filter(row => row.seen && !row.seen.checked)
      .map(row => ({input: row.seen, text: "旧い様式の報告を確かめてから、印を付けてください。"})) :
      [{input: recipients[0].box, text: "宛先を1つ以上選んでください。"}];
    if (problems.show(issues)) return;
    const text = writer ? key.value : "";
    const body = {record_id: materials.record.record_id, expected_record_version: materials.record.version,
      expected_visit_version: visit.version, key_message: text,
      recipients: chosen.map(({entry}) => ({organization_id: entry.organization_id, contact_id: entry.contact_id ?? null,
        relation: entry.relation})),
      seen_old_reports: chosen.flatMap(({entry}) => (entry.old_reports || []).map(report => report.report_id))};
    const actor = hc.actor;
    const here = () => form.isConnected && hc.patient === patientId && hc.actor === actor;
    busy = true; make.disabled = true; form.inert = true;
    status.textContent = "下書きを作っています…";
    let answer;
    try {
      answer = await hcPost("pharmacy/visit-report.prepare", body,
        {verify: data => data?.record?.record_id === body.record_id && Array.isArray(data.record.results)});
    } catch (error) {
      if (!here()) return;
      busy = false; make.disabled = false; form.inert = false; status.textContent = "";
      if (["version_conflict", "unlinked_recipient"].includes(error.code)) {
        reset();
        reread({notice: visitReportProblem(error.code), kept: key.value});
        return;
      }
      status.replaceChildren(el("p", VISIT_REPORT_PROBLEMS[error.code] || error.message || visitReportProblem(error.code), "hc-caution",
        {role: "alert"}));
      make.focus();
      return;
    }
    if (!here()) return;
    busy = false; form.inert = false; status.textContent = "";
    reset();
    if (answer.record.old_reports?.length) {
      // An old-form report appeared after this form was drawn: show it, and nothing was made.
      reread({notice: "旧い様式の報告が新しく見つかったため、作っていません。確かめてからもう一度押してください。", kept: key.value});
      return;
    }
    make.hidden = true;
    const shown = visitReportResults(patientId, answer.record.results, materials.recipients || [], done);
    result.replaceChildren(shown.node);
    shown.heading.focus();
  };
  form.focusEntry = () => (recipients[0]?.box || key).focus();
  return form;
}

// The opener of the patient's 「書類」 and of a visit record's 「この訪問の文書」: pick the confirmed record (only that
// visit's when visitId is given), read its materials, then draw the form. done(documentId) opens a made document.
function visitReportMaker({patientId, visitId = null, done}) {
  const box = el("div", null, "visit-report-maker");
  const owner = {generation: 0}, reads = sectionRuntime(owner, "generation");
  const valid = () => box.isConnected && hc.patient === patientId;
  let records = [], chosenId = null, wantFocus = false;
  const picker = el("div");
  const area = el("div");
  box.append(picker, area);
  async function readMaterials({notice = "", kept = ""} = {}) {
    const {current} = reads.begin(valid);
    area.replaceChildren(el("p", "報告書の材料を読み込んでいます…", "hc-quiet", {role: "status"}));
    let materials;
    try {
      materials = await api("hc/pharmacy/visit-report-materials", {record_id: chosenId});
      if (!current()) return;
      if (materials?.record?.record_id !== chosenId || !materials.visit || !Array.isArray(materials.recipients)) {
        throw new Error("読み込んだ材料が選んだ訪問記録と合いません。読み直してください。");
      }
    } catch (error) {
      if (current()) area.replaceChildren(readProblem("報告書の材料を読み込めませんでした。", error, () => readMaterials({kept})));
      return;
    }
    const form = visitReportForm(patientId, materials, {reread: readMaterials, done, kept});
    area.replaceChildren(...(notice ? [el("p", notice, "hc-caution", {role: "alert"})] : []), form);
    if (notice || wantFocus) form.focusEntry();
    wantFocus = false;
  }
  async function readRecords() {
    const {current} = reads.begin(valid);
    picker.replaceChildren();
    area.replaceChildren(el("p", "確定した訪問記録を確かめています…", "hc-quiet", {role: "status"}));
    try {
      const answer = await api("hc/pharmacy/visit-records", {patient_id: patientId});
      if (!current()) return;
      records = (answer?.records || []).filter(row => row.patient_id === patientId && row.status === "confirmed" &&
        (visitId == null || row.visit_id === visitId));
    } catch (error) {
      if (current()) area.replaceChildren(readProblem("元になる訪問記録を読み込めませんでした。", error, readRecords));
      return;
    }
    if (!records.length) {
      const again = el("button", "記録を読み直す", "text-button", {type: "button"});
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
documentKinds["pharmacy.visit_report"].open = visitReportMaker;
// Build the local preview as text. Reuse the print tray, so the current page and patient list stay off paper.
function pharmacyDocument(doc, trigger) {
  const head = [{text: doc.watermark || "確定済み", className: doc.watermark ? "draft-label" : ""}];
  return showPrintPreview(doc.title, trigger, carePaper({title: doc.title, head, rows: doc.fields, watermark: doc.watermark}));
}
function planRef(plan) {
  return `計画 ${plan.plan_id} ・ 第${plan.version}版 ・ ${plan.status === "confirmed" ? "確定済み" : "下書き"}`;
}
function planDocumentAction(patientId, plan, reload) {
  const action = recordActions(`${planRef(plan)}の書面`, reload);
  const draft = plan.status === "draft";
  const print = el("button", draft ? "下書きの書面を確認" : "書面を確認", "text-button", {type: "button"});
  const stale = "計画か台帳の内容が変わりました。書面は発行していません。読み直して内容を確認してください。";
  // Closing a plan keeps its controls mounted. Do not open a dialog over a different plan.
  const closed = () => print.closest("details")?.open === false;
  const matches = doc => doc?.patient_id === patientId && doc.plan_id === plan.plan_id &&
    doc.version === plan.version && doc.confirmed === !draft && Boolean(doc.watermark) === draft &&
    doc.digest && doc.fields?.length;
  print.onclick = () => action.submit(async () => {
    let doc;
    try {
      const result = await api("hc/pharmacy/care-plan-document", {patient_id: patientId,
        plan_id: plan.plan_id, version: plan.version, draft: draft ? "1" : "0"});
      doc = result.document;
    } catch (error) {
      if (["version_conflict", "not_found"].includes(error.code)) return {notice: stale, stale: true};
      throw error;
    }
    if (closed()) return {notice: "計画を閉じたため、発行していません。"};
    if (!matches(doc)) return {notice: stale, stale: true};
    return {
      op: "pharmacy/care-plan-document.issue",
      body: {patient: patientId, plan_id: plan.plan_id, expected_version: plan.version, draft, expected_digest: doc.digest},
      review: {title: draft ? "下書きの書面を確認" : "計画書の内容を確認",
        fields: [rxPatient(patientId), ["対象", planRef(plan)], ...doc.fields.map(([k, v]) => [k === "患者" ? "書面の氏名" : k, v])],
        description: "病名・保険・処方・担当者は現在の台帳から補っています。印刷を取り消しても発行記録は残ります。",
        accept: "発行して印刷画面へ"},
      staleNotice: stale, progress: "書面を確認して発行しています…",
      onResult: ({document: issued}) => {
        if (!matches(issued) || issued.digest !== doc.digest) {
          action.message.textContent = "発行結果を確認できません。再発行せず、画面を読み直してください。";
          action.controls.disabled = true;
          return;
        }
        if (closed()) {
          action.message.textContent = "発行済みです。再発行すると別の記録が残ります。";
          showNotice("計画書の発行を記録しました。計画を閉じたため、印刷画面は開いていません。");
          return;
        }
        action.message.textContent = "発行を記録しました。";
        pharmacyDocument(issued, print);
      }
    };
  });
  action.controls.append(print);
  return action.box;
}
