"use strict";
// Reports keep the confirmed visit text as it was when the draft was made. No action here sends a message.
function reportRef(report) {
  return `報告 ${report.report_id} ・ 第${report.version}版 ・ 記録ID ${report.record_id}`;
}
function reportState(report) {
  if (report.status === "draft") return "下書き";
  if (report.provided_on && ["before_visit", "unknown"].includes(report.provided_date_state)) return "提供日の確認が必要";
  return report.provided_on ? "提供を記録済み" : "確定 ・ 提供の記録なし";
}
function reportVisitLabel(visit) {
  return [VISIT_STATUS[visit.status], longDay(visit.visit_date), visit.start_time && `予定開始 ${visit.start_time}`,
    visitActualText(visit), `訪問番号 ${visit.visit_id}（第${visit.version}版）`].filter(Boolean).join(" ・ ");
}
function reportVisitCheck(doc) {
  return doc.visit ? {expected_visit_version: doc.visit.version, expected_visit_created_at: doc.visit.created_at} : {};
}
function fixedReportStale(error) {
  return error?.status === 404 || ["version_conflict", "not_found", "already_confirmed", "not_confirmed",
    "already_provided", "evidence_missing", "report_form_replaced"].includes(error?.code);
}
// A failed write may invalidate the paper without revoking permission to read or losing the typed values.
function fixedReportWrite(source, onDenied, root) {
  const current = patientWriteGuard(source.patient_id);
  return {readBackRoot: root, isStale: fixedReportStale, onDenied(error) {
    if (!current()) return false;
    if (reportWriteDenied(error) && onDenied) {
      onDenied(error);
      return true;
    }
    if (fixedReportStale(error)) onDenied?.(error, source);
    return false;
  }};
}
function reportOverview(report, data, doc) {
  // A report can be re-read without refreshing the chart heading.
  const name = doc?.fields.find(([key]) => key === "患者")?.[1];
  const patient = name ? ["患者", ledgerIdentity(name, report.patient_id)] : rxPatient(report.patient_id);
  return [patient, ["対象", reportRef(report)],
    ...(report.status === "confirmed" ? [["対象の訪問日", report.provision_target_date ? longDay(report.provision_target_date) : "確認できません"]] : []),
    ...(doc?.visit ? [["現在の訪問", reportVisitLabel(doc.visit)]] : []),
    ["宛先", [data.kinds[report.recipient_kind], report.recipient || "名称未入力"].join(" ・ ")]];
}
function reportField(key, label, type, choices) {
  const node = field([key, label, type, choices], "", "pharmacy-report");
  return {node, input: node.querySelector("[name]")};
}
// Only a record change needs a read. Recipient edits stay in the current form, outside the request.
function fixedReportPreview(patientId, form, chosen, kind, name, kinds, onDenied) {
  const workspace = paperWorkspace(form);
  const reads = sectionRuntime({generation: 0}, "generation");
  const scope = careRangeGuard();
  let source, paper, valid;
  function clear(message) {
    reads.cancel();
    paper = null;
    workspace.hold(message);
  }
  function reviewed() {
    if (!paper || !valid() || chosen() !== source) return null;
    const role = kinds[kind.value], title = role ? `訪問結果の報告（${role}宛）` : "訪問結果の報告";
    const fields = paper.fields.map(([label, value]) => [label, label === "宛先" ? name.value.trim() || "—" : value]);
    return {...paper, title, fields};
  }
  function draw(reset = false) {
    if (!paper) return;
    const doc = reviewed();
    if (!doc) return clear("対象が変わりました。画面を更新してください。");
    workspace.display(pharmacyPaper(doc), "作成前・未保存", {reset});
  }
  async function read() {
    paper = null;
    source = chosen();
    if (!source) return clear("確定した訪問記録を選ぶと、書面を確認できます。");
    if (!scope() || hc.patient !== patientId || !scopeAllowsPatient(patientId) || !canDraftClinical()) {
      return clear("患者と表示範囲を確認し、画面を更新してください。");
    }
    if (!hc.actor) return clear("操作者を選ぶと書面を確認できます。");
    const record = source;
    const allowed = patientWriteGuard(patientId), intent = documentIntent(patientId);
    const {current, signal} = reads.begin(() => form.isConnected && chosen() === record);
    valid = () => current() && allowed() && canDraftClinical();
    workspace.hold("書面を読み込んでいます…");
    try {
      const {preview} = await api("hc/pharmacy/reports", {preview: "1", patient_id: patientId, actor: hc.actor,
        record_id: record.record_id, record_version: record.version, visit_version: record.visit_version}, {signal});
      if (!current()) return;
      if (valid() && !intent()) {
        workspace.display(readProblem("表示範囲の切り替え中に取得したため、書面を更新してください。", null, read, valid), "表示待ち");
        return;
      }
      if (!valid() || preview?.patient_id !== patientId || preview.record_id !== record.record_id ||
          preview.record_version !== record.version || preview.visit_id !== record.visit_id ||
          preview.visit_version !== record.visit_version || !Number.isFinite(record.visit_created_at) ||
          preview.visit_created_at !== record.visit_created_at ||
          preview.watermark !== "下書き" || !Array.isArray(preview.fields) ||
          !preview.fields.every(pair => Array.isArray(pair) && pair.length === 2) ||
          preview.fields[0]?.[0] !== "患者" || preview.fields[1]?.[0] !== "宛先") {
        return clear("訪問記録を照合できません。画面を更新してください。");
      }
      paper = preview;
      draw(true);
    } catch (error) {
      if (!current()) return;
      if (allowed() && pharmacyReferenceDenied(error)) return onDenied(error);
      if (allowed() && fixedReportStale(error)) return onDenied(error, record);
      if (!valid() || pharmacyReferenceDenied(error)) return clear("表示範囲を確認して、画面を更新してください。");
      // A new paper requires a completed visit. Provision for an existing confirmed report does not.
      if (error.code === "visit_not_done") return clear(visitReportProblem(error.code));
      workspace.display(readProblem("書面を表示できません。", error, read, valid), "表示待ち", {reset: true});
    }
  }
  // A launch without an actor can still start typing before selecting one.
  let actor = hc.actor;
  workspace.node.classList.add("actor-restricted");
  workspace.node.refreshActor = () => {
    if (actor === hc.actor && scope() && canDraftClinical()) return;
    if (actor != null || !scope()) return clear("操作者や表示範囲が変わりました。画面を更新してください。");
    actor = hc.actor;
    read();
  };
  name.addEventListener("input", () => draw());
  return {node: workspace.node, read, clear, draw: () => draw(), reviewed};
}

// The confirmed text is immutable for this storage format. The same maker supplies its record picker.
function fixedReportFields({patientId, data, records, reload, target, visit, form, onDenied}) {
  const guard = reportScope(patientId);
  form.classList.add("report-form");
  const issues = formProblems(form);
  const action = recordActions("報告の下書き", () => leaveEditors(form, reload));
  const kind = reportField("recipient_kind", "宛先の区分（必須）", "select", {"": "医師かケアマネジャーを選択", ...data.kinds});
  const name = reportField("recipient", "宛先の名称", "text");
  name.input.maxLength = data.recipient_limit;
  name.node.append(el("small", `氏名や機関名を${data.recipient_limit}字まで入力できます。`, "hc-quiet"));
  const chosen = () => records.find(row => String(row.record_id) === visit.input.value);
  const context = el("div", null, "report-source", {role: "status"});
  const existing = () => data.reports.filter(row => row.patient_id === patientId &&
    String(row.record_id) === visit.input.value && row.recipient_kind === kind.input.value);
  const showContext = () => {
    context.replaceChildren();
    const record = chosen();
    if (!record) return;
    context.append(el("p", `${recordVisitLabel(record)} ・ 記録ID ${record.record_id}`, "visit-context"),
      el("details", null, "review-evidence", el("summary", `元の訪問記録を見る（第${record.version}版）`), pharmacyRecordContents(record)));
    const previous = existing();
    if (previous.length) context.append(el("p", `同じ記録から${data.kinds[kind.input.value]}宛の報告が${previous.length}件作成されています。`, "hc-caution"),
      el("ul", null, "report-existing", previous.map(row => el("li",
        `報告 ${row.report_id} ・ ${row.recipient || "名称未入力"} ・ ${reportState(row)}`))));
  };
  const retire = (error, source) => {
    visit.input.value = "";
    context.replaceChildren();
    preview.clear(source ? "訪問記録か報告が変わりました。画面を更新してください。" : "表示範囲を確認してください。");
    onDenied?.(error, source);
  };
  const preview = fixedReportPreview(patientId, form, chosen, kind.input, name.input, data.kinds, retire);
  visit.input.onchange = () => {showContext(); return preview.read();};
  kind.input.onchange = () => {showContext(); preview.draw();};
  visit.input.dataset.draftChange = kind.input.dataset.draftChange = "true";
  showContext();
  const next = el("button", "下書きの内容を確認", "button button-primary", {type: "submit"});
  form.append(el("h4", "訪問の報告書を作る"), rxPatientHeading(patientId),
    el("p", "宛先ごとに、確定した訪問記録を写します。作成後は宛先と本文を変更できません。", "hc-quiet"), issues.summary);
  action.controls.append(visit.node, context, el("div", null, "note-group", kind.node, name.node), next);
  form.append(action.box);
  const reset = guardForm(form, "報告の下書き");
  bindEditorDraft(form, ["reportDraft", patientId, target?.visit ?? null,
    records.map(row => [row.visit_id, row.visit_created_at, row.visit_version, row.visit_date, row.record_id, row.version])]);
  form.onsubmit = event => {
    event.preventDefault();
    const record = chosen();
    const problems = [];
    if (!record) problems.push({input: visit.input, text: "訪問の記録を選択してください。"});
    const who = kind.input.value;
    if (!data.kinds[who]) problems.push({input: kind.input, text: "宛先の区分を選択してください。"});
    if (issues.show(problems)) return;
    const doc = preview.reviewed();
    if (!doc) {
      action.message.textContent = !guard() ? WRITE_GUARD_MOVED : !hc.actor ? HC_ERRORS.actor_required :
        "報告書の内容を照合できるまで下書きは作れません。書面の表示を確認してください。";
      if (!hc.actor) focusOperator();
      else action.message.focus();
      return;
    }
    const recipient = name.input.value.trim();
    const intent = documentIntent(patientId);
    const fields = [...recordOverview(patientId, record, record), ["宛先の区分", data.kinds[who]], ["宛先の名称", recipient || "未入力"]];
    const count = existing().length;
    if (count) fields.push(["同じ記録と区分", `作成済み ${count}件 ・ 新しい報告を追加します`]);
    return action.submit({op: "pharmacy/report.draft",
      ...fixedReportWrite(record, retire, form),
      body: {patient_id: patientId, record_id: record.record_id, expected_record_version: record.version,
        expected_visit_version: record.visit_version, expected_visit_created_at: record.visit_created_at,
        expected_report_count: count, recipient_kind: who, recipient},
      staleNotice: "訪問や記録、報告の件数が変わったため、下書きは追加していません。画面を更新して、同じ宛先の報告がないか確認してください。",
      review: {title: "この内容で報告を作りますか？", fields, controls: [kv(doc.fields)],
        description: "宛先と本文は作成後に変更できません。元の記録を後から訂正しても、報告には反映されません。送信は行いません。",
        accept: "下書きを作成"},
      onResult: pharmacyFollowupSaved(action, reload, record, "報告の下書きを作成しました。", reset)},
      {guard: () => guard() && intent() && chosen() === record && kind.input.value === who &&
        name.input.value.trim() === recipient && Boolean(preview.reviewed())});
  };
  Promise.resolve().then(() => {if (form.isConnected) preview.read();});
  return preview.node;
}
function provisionForm(report, data, doc, reload, denied) {
  const overview = reportOverview(report, data, doc);
  const form = el("form", null, "pharmacy-note-form report-form", {noValidate: true});
  const issues = formProblems(form);
  const action = recordActions("提供の記録", () => leaveEditors(form, reload));
  const guard = reportScope(report.patient_id);
  const method = reportField("provided_method", "提供した方法（必須）", "select", {"": "方法を選択", ...data.methods});
  const date = reportField("provided_on", "提供した日（必須）", "date");
  date.input.max = siteToday();
  const note = reportField("provided_note", "提供時のメモ", "textarea");
  note.input.rows = 2;
  note.input.maxLength = data.note_limit;
  note.node.append(el("small", `${data.note_limit}字まで`, "hc-quiet"));
  form.append(el("p", overview[0][1], "rx-person"), el("p", "実際に提供した方法と日付を選んでください。この操作で送信は行いません。", "hc-quiet"), issues.summary);
  action.controls.append(el("div", null, "note-group", method.node, date.node), note.node,
    el("button", "提供の記録を確認", "button button-primary", {type: "submit"}));
  form.append(action.box);
  const reset = guardForm(form, "報告の提供記録");
  bindEditorDraft(form, ["reportProvision", report.patient_id, report.report_id, report.version,
    report.record_id, doc.visit?.visit_id ?? null, doc.visit?.created_at ?? null, doc.visit?.version ?? null]);
  form.onsubmit = event => {
    event.preventDefault();
    const problems = [];
    if (!data.methods[method.input.value]) problems.push({input: method.input, text: "提供した方法を選択してください。"});
    date.input.max = siteToday();
    if (!date.input.value || !date.input.validity.valid) problems.push({input: date.input, text: "提供した日を今日までの日付で入力してください。"});
    if (issues.show(problems)) return;
    const values = {provided_method: method.input.value, provided_on: date.input.value, provided_note: note.input.value.trim()};
    return action.submit({op: "pharmacy/report.provided", ...fixedReportWrite(report, denied, form),
      body: {id: report.report_id, expected_version: report.version, ...reportVisitCheck(doc), values},
      staleNotice: "訪問か報告が変わりました。提供の記録は保存していません。画面を更新して確認してください。",
      review: {title: "提供したことを記録しますか？", fields: [...overview,
        ["提供した方法", data.methods[values.provided_method]], ["提供した日", values.provided_on], ["メモ", values.provided_note]],
        description: "記録後は上書きできません。相手への送信や受け取りの確認は行いません。",
        accept: "提供を記録"},
      failure: error => {
        const text = provisionDateErrorText(error) || error.message;
        if (["provision_before_visit", "provision_date_unknown"].includes(error.code) &&
            error.fields?.includes("provided_on")) issues.show([{input: date.input, text}]);
        return text;
      },
      onResult: pharmacyFollowupSaved(action, reload, report, "報告を提供したことを記録しました。", reset)}, {guard});
  };
  return form;
}
// Keep the editor mounted. Both paper formats are read-only here, even when the
// operator could record a delivery from the report workspace.
function residualReportReferences(row, patient, reference) {
  const positive = n => Number.isSafeInteger(n) && n > 0;
  const current = () => reference.current() && scopeAllowsPatient(patient);
  const items = [], seen = new Set();
  if (row.provision_date_review) items.push(el("p", "処方日・訪問日と提供日を確認してください。", "hc-caution"));
  if (row.provision_unavailable) items.push(el("p", "提供記録と確定版を照合できません。", "hc-caution"));
  for (const p of row.provisions) {
    const modern = p.report_id == null && positive(p.document_id) && positive(p.confirmed_version);
    const legacy = p.document_id == null && positive(p.report_id) && positive(p.report_version);
    const source = modern ? `文書${p.document_id}・確定第${p.confirmed_version}版` :
      legacy ? `報告${p.report_id}・第${p.report_version}版` : null;
    if (!source || !rxDoseValidDay(p.provided_on)) throw new Error();
    const id = [source, p.provision_id].join("/");
    if (seen.has(id)) continue;
    seen.add(id);
    const title = `医師への提供記録　${source}　${p.provided_on}`;
    if (!positive(p.provision_id) || !positive(p.report_version) || !rxDoseValidDay(p.provision_target_date) ||
        p.provided_on < p.provision_target_date || !p.recipient || modern && (!positive(p.organization_id) || !p.digest)) {
      items.push(el("p", title + "　確定版を照合できません。", "hc-caution"));
      continue;
    }
    const panel = pharmacyReadPanel(patient, `${title}　${p.recipient}　提供記録${p.provision_id}`, async () => {
      const stale = () => el("p", "提供記録か確定版が変わりました。残薬調整をもう一度確認してください。", "hc-caution");
      if (legacy) {
        const paper = await readReportDocument({patient_id: patient, report_id: p.report_id, version: p.report_version,
          record_id: row.record_id, visit_id: row.visit_id, status: "confirmed"});
        if (paper.visit.status === "cancelled" || paper.provided_date_state !== "valid" ||
            paper.provision_target_date !== p.provision_target_date ||
            paper.fields.find(([name]) => name === "宛先")?.[1] !== p.recipient) return stale();
        return pharmacyPaper(paper);
      }
      const [{record}, {provisions}] = await Promise.all([
        api("hc/document-version", {id: p.document_id, confirmed_version: p.confirmed_version}),
        api("hc/document-provisions", {id: p.document_id})]);
      const matches = provisions.filter(item => item.provision_id === p.provision_id), [event] = matches;
      if (!documentVersionOf({patient_id: patient, document_id: p.document_id}, record) || !record.current ||
          record.kind !== "pharmacy.visit_report" || record.status !== "confirmed" || record.visit_id !== row.visit_id ||
          record.version !== p.report_version || record.confirmed_version !== p.confirmed_version || record.digest !== p.digest ||
          record.values.visit_date !== p.provision_target_date || record.recipient?.relation !== "physician" ||
          record.recipient.organization_id !== p.organization_id || record.recipient.contact_id !== p.contact_id ||
          !Object.values(record.evidence || {}).flat().some(ref => ref[0] === "pharmacy.visit_record" && ref[1] === row.record_id) ||
          matches.length !== 1 || event.document_id !== p.document_id || event.confirmed_version !== p.confirmed_version ||
          event.reverses !== null || event.reversed !== false || event.superseded !== false ||
          event.provided_on !== p.provided_on || event.provided_date_state !== "valid" ||
          event.provision_target_date !== p.provision_target_date || !rxEqual(event.recipient, record.header?.recipient) ||
          [event.recipient?.organization, event.recipient?.contact].filter(Boolean).join(" ").trim() !== p.recipient) return stale();
      return documentPaper(record);
    }, {current, loading: "提供記録と確定版を照合しています…", failure: "提供記録と確定版を読み込めませんでした。"});
    panel.onReferenceInvalid = reference.onDenied;
    bindDisclosureEscape(panel);
    items.push(panel);
  }
  if (!items.length) items.push(el("p", "この訪問に結び付く医師への提供記録は見つかりません。", "hc-quiet"));
  return items;
}

async function readReportDocument(report) {
  const {document: doc} = await api("hc/pharmacy/report-document",
    {id: report.report_id, patient_id: report.patient_id, version: report.version});
  const visit = doc?.visit;
  if (!doc?.fields?.length || doc.patient_id !== report.patient_id || doc.report_id !== report.report_id ||
      doc.record_id !== report.record_id || doc.version !== report.version || doc.status !== report.status ||
      (visit !== undefined && (!Number.isSafeInteger(visit?.visit_id) || visit.visit_id < 1 ||
        !Number.isFinite(visit.created_at) || !Number.isSafeInteger(visit.version) || visit.version < 1 ||
        !isDayValue(visit.visit_date) || !Object.hasOwn(VISIT_STATUS, visit.status))) ||
      Boolean(doc.watermark) !== (report.status === "draft") || !Number.isInteger(doc.source_version)) {
    throw Object.assign(new Error("対象の報告を確認できません。画面を更新してください。"), {code: "version_conflict"});
  }
  if (report.visit_id != null && (visit?.visit_id !== report.visit_id ||
      (report.visit_created_at != null && visit.created_at !== report.visit_created_at))) {
    throw Object.assign(new Error("報告の対象の訪問が変わりました。一覧を更新してください。"), {code: "version_conflict"});
  }
  return doc;
}
async function readSameReport(report, doc) {
  const fresh = await readReportDocument(report);
  if (JSON.stringify(fresh.visit) !== JSON.stringify(doc.visit))
    throw Object.assign(new Error("訪問が変わりました。表示を更新して日時と状態を確認してください。"), {code: "version_conflict"});
  if (fresh.source_version !== doc.source_version || fresh.source_changed !== doc.source_changed ||
      fresh.digest !== doc.digest || fresh.title !== doc.title || JSON.stringify(fresh.fields) !== JSON.stringify(doc.fields))
    throw Object.assign(new Error("元の訪問記録、患者名、事業所の注記のいずれかが変わりました。表示を更新して内容を確認してください。"),
      {code: "version_conflict"});
  return fresh;
}
function reportDetails(report, data, doc, reload, reread, denied) {
  const guard = reportScope(report.patient_id);
  const box = el("div", null, "note-confirm");
  const view = paperWorkspace(box);
  view.display(pharmacyPaper(doc), reportState(report));
  const text = () => el("div", null, "pharmacy-record-text", kv(doc.fields));
  const currentInfo = "患者名と事業所の注記は、報告を開いた時点の情報です。";
  const warning = "元の訪問記録と内容が異なります。本文は下書き作成時の内容です。";
  if (doc.visit) box.append(el("p", `現在の訪問　${reportVisitLabel(doc.visit)}`, doc.visit.status === "done" ? "hc-quiet" : "hc-caution"));
  const instructions = reportInstructionAlert(doc);
  if (instructions) box.append(instructions);
  if (doc.source_changed) box.append(el("p", warning + " 訂正後の内容を使う場合は、新しく報告を作ってください。", "hc-caution"));
  box.append(el("p", currentInfo, "hc-quiet"), text());
  if (report.status === "draft") {
    if (!canChange("pharmacy.report", report.status, "confirmed")) return view.node;
    if (!canConfirmClinical()) {
      box.append(el("p", "報告の確定は、薬剤師が常駐モードでログインして行います。", "hc-quiet"));
      return view.node;
    }
    const action = recordActions("報告の確定", reread);
    const decide = el("button", "報告を確定する", "button", {type: "button"});
    decide.onclick = () => {
      if (!canConfirmClinical() || !rxProfession()) return;
      return action.submit({op: "pharmacy/report.confirm", ...fixedReportWrite(report, denied, box),
        body: {id: report.report_id, expected_version: report.version, expected_record_version: doc.source_version,
          ...reportVisitCheck(doc),
          ...(doc.digest ? {expected_digest: doc.digest} : {})},
        review: {title: "この報告を確定しますか？", fields: reportOverview(report, data, doc),
          controls: [text()], description: (doc.source_changed ? warning + " " : "") + currentInfo + "確定しても相手には送信されません。",
          accept: "報告を確定"},
        staleNotice: "報告は確定していません。画面を更新し、訪問の日時と状態、患者名、事業所の注記、訪問記録を確認してください。",
        onResult: pharmacyFollowupSaved(action, reload, report, "報告を確定しました。宛先への送信は行っていません。")}, {guard});
    };
    action.controls.append(restrictToActor(decide, rxProfession));
    box.append(restrictToActor(el("p", "報告の確定は薬剤師が行います。", "hc-quiet"), () => !rxProfession()), action.box);
  } else if (!report.provided_on) {
    const print = el("button", "書面を確認", "button", {type: "button"});
    const result = el("div", null, "record-result", {role: "status"});
    print.onclick = async () => {
      if (print.disabled || !guard()) return;
      print.disabled = true;
      result.textContent = "書面を読み込んでいます…";
      const current = careScopeGuard(), {view, patient} = hc, level = hc.meta?.write_level;
      const owner = box.closest(".report-entry") || box;
      const owns = () => current() && guard() && hc.view === view && hc.patient === patient && owner.isConnected;
      const valid = () => owns() && print.isConnected && hc.meta?.write_level === level && box.closest("details")?.open !== false;
      // A denial while the print dialog is open also retires the paper on the underlying page.
      async function readForPrint(previous) {
        try {return await readSameReport(report, previous);}
        catch (error) {
          if (!owns() || !denied || !(pharmacyReferenceDenied(error) || fixedReportStale(error))) throw error;
          denied(error, report);
          return null;
        }
      }
      try {
        const fresh = await readForPrint(doc);
        if (!fresh || !valid()) {
          result.replaceChildren();
          return;
        }
        result.replaceChildren();
        const sheet = pharmacyDocument(fresh, print);
        sheet?.requirePrintCheck?.(async () => {
          if (!valid() || !fresh.visit || !/^[a-f0-9]{64}$/.test(fresh.digest)) return false;
          return Boolean(await readForPrint(fresh)) && valid();
        }, "印刷を中止しました。元の記録と共有範囲を確認し、書面を開き直してください。");
      } catch (error) {
        if (valid()) result.replaceChildren(readProblem("書面を開けませんでした。", error,
          error.code === "version_conflict" ? reload : reread || reload));
      } finally {
        print.disabled = false;
      }
    };
    box.append(print, result);
  }
  return view.node;
}
function reportEntry(report, data, reload, denied) {
  const entry = el("details", null, "pharmacy-entry report-entry");
  const header = el("summary", null, "pharmacy-entry-head",
    el("b", `報告 ${report.report_id} ・ ${data.kinds[report.recipient_kind]} ・ 第${report.version}版`),
    el("span", null, "", report.visit_date && el("span", visitWhen(report) + " ・ 訪問ID " + report.visit_id +
      (report.visit_status === "cancelled" ? " ・ 訪問取消済み" : "")),
      el("small", `${postTime(report.created_at)}作成 ・ 記録ID ${report.record_id}`, "hc-quiet")),
    el("span", report.recipient || "宛先の名称未入力"),
    el("strong", reportState(report), report.status === "draft" ? "hc-caution" : "hc-quiet"));
  const body = el("div", null, "pharmacy-entry-body");
  entry.append(header, body);
  entry.matchesWorkTarget = target => pharmacyMatchesVisit(target, report);
  const current = reportScope(report.patient_id);
  const valid = () => entry.isConnected && current();
  let generation = 0, actor;
  const read = async () => {
    if (!valid()) return;
    actor = hc.actor;
    const turn = ++generation, patient = hc.patient;
    const active = () => turn === generation && valid() && hc.patient === patient;
    const changed = () => {
      if (!active()) return true;
      if (actor === hc.actor) return false;
      body.replaceChildren(readProblem("操作者が変わりました。報告の内容を更新してください。", null, read));
      return true;
    };
    body.replaceChildren(el("p", "報告の内容を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const doc = await readReportDocument(report);
      if (changed()) return;
      const by = hc.staff.find(person => person.staff_id === report.confirmed_by);
      const updated = [`第${report.version}版`, `作成　${postTime(report.created_at)}`];
      if (report.confirmed_at) updated.push(`確定　${postTime(report.confirmed_at)}　${by ? staffRef(by)[1] : "職員ID " + report.confirmed_by}`);
      body.replaceChildren(el("p", updated.join(" ・ "), "hc-quiet"));
      const contents = () => reportDetails(report, data, doc, reload, read, denied);
      if (report.provided_on) {
        body.append(kv([["提供日", report.provided_on], ["対象の訪問日", report.provision_target_date ? longDay(report.provision_target_date) : "確認できません"],
          ["方法", data.methods[report.provided_method]], ["メモ", report.provided_note]]));
        if (["before_visit", "unknown"].includes(report.provided_date_state)) {
          body.append(el("p", "日付の確認が必要です。記録は残っています。", "hc-caution"));
        }
      }
      if (report.status === "confirmed" && !report.provided_on && canWriteNonclinical()) {
        const panels = new Map([
          ["read", ["報告の内容", contents]], ["provided", ["提供したことを記録", () => provisionForm(report, data, doc, reload, denied)]],
        ]);
        recordTasks(body, `報告 ${report.report_id}`, "pharmacy-note", panels, "read", reload);
      } else body.append(contents());
    } catch (error) {
      if (changed()) return;
      const stale = fixedReportStale(error);
      if ((pharmacyReferenceDenied(error) || stale) && denied) return denied(error, report);
      body.replaceChildren(readProblem("報告の内容を読み込めませんでした。", error, stale ? reload : read));
    }
  };
  entry.classList.add("actor-restricted");
  entry.refreshActor = () => {
    if (!valid() || actor === hc.actor || !body.childElementCount) return;
    if (preserveEditors(body, read, "報告書")) return;
    ++generation;
    body.replaceChildren();
    if (entry.open) return read();
  };
  entry.ontoggle = () => {if (entry.open && !body.childElementCount) read();};
  return registerRecord(entry, report, "report_id");
}
// Group only the summaries already read for this patient. Numbers in the two stores are independent.
// Reuse the mounted rows and set controls across a document refresh, including pending provision forms.
function reportHistory(patientId, data, opened, reload, current, denied) {
  const entries = data.reports.filter(row => row.patient_id === patientId).map(item => ({
    item, node: el("li", null, "report-history-row", reportEntry(item, data, reload, denied)),
  }));
  // Keep unrelated document editors and the provision values of this row mounted while the old paper is retired.
  function retire(source) {
    for (const {item, node} of entries) {
      if (source.report_id ? item.report_id !== source.report_id : item.record_id !== source.record_id) continue;
      const form = node.querySelector(".report-form");
      const problem = readProblem("報告か元の記録が変わりました。報告書の一覧を更新してください。", null,
        () => leaveEditors(node, reload, {reloading: true}));
      if (form && hasEditors(form)) {
        form.querySelector(".rx-person")?.remove();
        form.querySelector(".record-actions").disabled = true;
        node.replaceChildren(problem, form);
      } else node.replaceChildren(problem);
    }
  }
  const count = el("span", null, "hc-quiet", {role: "status"});
  const filter = el("button", "下書き・訂正中のみ", "button", {type: "button", "aria-pressed": "false"});
  const tools = el("div", null, "report-history-tools", el("h4", "作成した報告書"), count, filter);
  const sets = new Map();
  let visible = [], pendingOnly = false, complete = false, documents;
  const unfinished = row => EDITABLE_DOCUMENT.includes(row.status);
  function show() {
    let total = 0, pending = 0;
    for (const group of visible) {
      let shown = 0;
      for (const {node, item} of group.rows) {
        ++total;
        if (unfinished(item)) ++pending;
        node.hidden = pendingOnly && !unfinished(item);
        if (!node.hidden) ++shown;
      }
      group.node.hidden = !shown;
      group.title.textContent = group.label + shown + "件" + (pendingOnly ? ` / 全${group.rows.length}件` : "");
    }
    count.textContent = (complete ? "" : "取得分 ") + `${total}通のうち下書き・訂正中 ${pending}通`;
    filter.hidden = !total;
    filter.setAttribute("aria-pressed", String(pendingOnly));
  }
  filter.onclick = () => {
    if (!current()) return;
    const page = tools.closest(".report-workspace");
    if (!pendingOnly && page && (hasEditors(page) || scopeLeavePending(page) ||
        page.querySelector('.report-entry[open], [data-editing-document]:not([data-editing-document=""]), .report-set-panel[open]'))) {
      count.textContent = "入力や確認が終わったら、開いている報告書を閉じてください。";
      return;
    }
    pendingOnly = !pendingOnly;
    show();
  };
  const visitKey = item => [item.visit_id, item.visit_date, item.visit_created_at].join("/");
  function openFixed(reportId, key) {
    const found = entries.filter(({item}) => item.report_id === reportId && visitKey(item) === key);
    if (!current() || found.length !== 1 || !found[0].node.isConnected) return false;
    const entry = found[0].node.querySelector("details");
    if (!entry) return false;
    pendingOnly = false;
    show();
    entry.open = true;
    focusRegisterSection(tools.closest(".report-workspace"), entry.querySelector("summary"));
    return true;
  }
  function setFor(item) {
    const visitId = item.visit_id, visitDate = item.visit_date;
    if (!Number.isSafeInteger(visitId) || !isDayValue(visitDate)) return null;
    const key = visitKey(item);
    if (!sets.has(key)) {
      const panel = el("details", null, "report-set-panel", el("summary", "宛先ごとに確認・印刷・提供", "button"));
      panel.ontoggle = () => {
        if (!panel.open || !current() || !panel.isConnected || panel.querySelector(".visit-report-set")) return;
        panel.append(visitReportSet({patientId, visitId, visitDate, visitCreatedAt: item.visit_created_at, changed: () => documents.refresh(),
          openReport: id => openFixed(id, key), onDenied: denied}));
      };
      sets.set(key, panel);
    }
    return sets.get(key);
  }
  function rows(items, loaded) {
    complete = loaded;
    const target = pharmacyTarget(patientId, current);
    const byVisit = new Map();
    for (const row of [...items, ...entries]) {
      const {item} = row;
      const key = item.visit_id == null ? "unknown/" + (item.report_id ? "r" + item.report_id : "d" + item.document_id) : visitKey(item);
      if (!byVisit.has(key)) byVisit.set(key, {date: item.visit_date || "", id: item.visit_id, rows: []});
      byVisit.get(key).rows.push(row);
    }
    visible = Array.from(byVisit.values());
    for (const group of visible) {
      const saved = group.rows.find(row => row.item === opened);
      group.rows.sort((a, b) => Number(b === saved) - Number(a === saved) ||
        (b.item.updated_at ?? b.item.created_at ?? 0) - (a.item.updated_at ?? a.item.created_at ?? 0));
      const selected = target.visit === group.id && (!target.date || target.date === group.date) &&
        pharmacyMatchesVisit(target, group.rows[0].item);
      group.order = saved ? 2 : selected ? 1 : 0;
      group.label = (saved ? "保存した報告 ・ " : "") + (selected ? "この訪問の報告 " : "");
      const visit = group.id ? "訪問番号 " + group.id : "訪問番号を確認できません";
      group.title = el("span");
      const heading = el("h5", null, "", group.title,
        " ・ " + (isDayValue(group.date) ? longDay(group.date) + " ・ " : "") + visit);
      if (saved && !saved.revealed && saved.node.querySelector("details")) {
        saved.node.querySelector("details").open = true;
        saved.revealed = true;
      }
      const doc = group.rows.find(row => row.item.document_id);
      const panel = doc && setFor(doc.item);
      const list = el("ul", null, "report-visit-rows", group.rows.map(row => row.node));
      group.node = el("li", null, group.order ? "report-visit pharmacy-selected" : "report-visit", heading, panel, list);
    }
    visible.sort((a, b) => b.order - a.order || b.date.localeCompare(a.date) || b.id - a.id);
    pendingOnly = false;
    show();
    return visible.length || !complete ? visible.map(group => group.node) : [el("li", "この患者の報告はまだありません。", "hc-quiet")];
  }
  const kind = "pharmacy.visit_report";
  if (!hc.meta?.documents?.[kind]) {
    return {retire, node: el("div", null, "report-history", tools, el("ul", null, "document-list", rows([], true)))};
  }
  documents = patientDocuments(patientId, {workspace: {kind, entries: rows, denied},
    covered: item => Number.isSafeInteger(item.visit_id) && isDayValue(item.visit_date),
    onChanged: update => {
      for (const panel of sets.values()) panel.querySelector(".visit-report-set")?.follow(update);
    }});
  return {retire, node: el("div", null, "report-history", tools, documents.node), ready: documents.ready,
    changed: documents.moved, made: id => documents.made(id, kind)};
}

function reportMakerButton(page, patientId, data, readRecords, reload, history, current, visitChanged, denied) {
  const kind = "pharmacy.visit_report";
  const opener = documentOpener(kind);
  const add = adder("＋ 訪問の報告書を作る", () => {
    const range = reportScope(patientId), target = pharmacyTarget(patientId, current);
    const valid = () => range() && current() && hc.patient === patientId && canDraftClinical() && documentOpener(kind) === opener;
    if (!valid()) return el("p", "作成できる報告書を確認するため、画面を更新してください。", "hc-caution");
    let previous = current.workTarget;
    const select = record => {
      if (!record || !valid() || !maker.isConnected || current.workTarget !== previous ||
          record.patient_id !== patientId || record.visit_status === "cancelled") return;
      const selected = pharmacyTarget(patientId, current);
      if (pharmacyMatchesVisit(selected, record) && selected.created === record.visit_created_at &&
          selected.date === record.visit_date && selected.time === record.start_time) return;
      if (pharmacySelectVisit(record, current, record.visit_created_at, true, "reports")) {
        previous = current.workTarget;
        visitChanged?.();
      }
    };
    const maker = visitReportMaker({patientId, target, readRecords, grouped: true,
      fixed: opener ? null : options => fixedReportFields({...options, data, reload, onDenied: denied}),
      onPrepared: select, onDenied: denied, onChanged: history.changed, done: (id, record) => {
        if (!valid() || !maker.isConnected || !add.area.contains(maker)) return;
        select(record);
        add.close();
        history.made(id);
      }});
    return maker;
  }, false, "作成画面を閉じる");
  if (opener) page.reportRecipient = async (target, active) => {
    if (target.patient !== patientId || !current() || !active() || !add.area.isConnected) return;
    // Pass the finding to a new maker before the record list returns. Reuse any retained input.
    if (!add.area.firstChild) add.area.reveal();
    const maker = add.area.firstChild;
    const valid = () => current() && active() && maker === add.area.firstChild;
    const result = await maker?.recipientEntry?.(target, valid);
    if (!valid()) return;
    if (result?.entry && add.area.hidden) add.area.reveal();
    return result;
  };
  return [add.button, add.area];
}

function pharmacyReports(patientId, current, readRecords, readPart = api, visitChanged = null) {
  const title = "報告書";
  const read = () => readPart("hc/pharmacy/reports", {patient_id: patientId, summary: "1"});
  const scope = reportScope(patientId);
  let pending = null, documentsReady;
  const part = pharmacyPart(title, () => current() && scope(), read, (data, refresh) => {
    const reload = (source, record) => {
      // Draft receipts identify the source record but omit the patient and visit.
      const known = source?.patient_id === patientId && source.visit_created_at != null &&
        record?.record_id === source.record_id &&
        Number.isSafeInteger(record.report_id) && record.report_id > 0 && Number.isSafeInteger(record.version) &&
        (!source.report_id || source.report_id === record.report_id) &&
        (record.patient_id == null || record.patient_id === patientId);
      pending = source ? {patient: patientId, visit: source.visit_id, created: source.visit_created_at,
        report: known ? record.report_id : null, record: source.record_id, version: record?.version,
        previous: current.workTarget} : null;
      return refresh();
    };
    let target = pharmacyTarget(patientId, current);
    const lead = el("div", null, "report-notice");
    // Keep the receipt through a failed read. A retry only reads the list, never resubmits the form.
    let opened = null;
    if (pending && pending.previous === current.workTarget) {
      const matches = pending.report ? data.reports.filter(row => row.report_id === pending.report) : [];
      const row = matches.length === 1 && matches[0];
      if (row && row.patient_id === patientId && row.record_id === pending.record && row.version === pending.version &&
          pharmacyMatchesVisit(pending, row)) {
        opened = row;
        const sameVisit = pharmacyMatchesVisit(target, row);
        if (pharmacySelectVisit(row, current, row.visit_created_at, row.visit_status !== "cancelled", "reports")) {
          target = current.workTarget;
          if (!sameVisit || !target.visit) visitChanged?.();
        }
      } else lead.append(el("p", "保存した報告を照合できませんでした。一覧を確認してください。", "state-note"));
    }
    pending = null;
    const page = el("div", null, "pharmacy-notes-wrap report-workspace");
    const denied = (error, source) => {
      if (!current() || !scope() || !page.isConnected || hc.patient !== patientId) return;
      if (source && fixedReportStale(error) && !pharmacyReferenceDenied(error)) {
        history.retire(source);
        return;
      }
      if (hc.page?.contains(page)) return invalidatePatient();
      page.replaceChildren(readProblem("報告書を表示できません。患者と閲覧範囲を確認してください。"));
    };
    const history = reportHistory(patientId, data, opened, reload, current, denied);
    documentsReady = history.ready;
    const start = canDraftClinical() ? reportMakerButton(page, patientId, data, readRecords, reload, history, current, visitChanged, denied) :
      el("p", canWriteNonclinical() ? "報告の下書きを作るには、常駐モードでログインしてください。保存済みの報告書はここで確認できます。" :
        "閲覧のみです。保存済みの報告書を確認できます。", "hc-quiet");
    if (lead.childElementCount) page.append(lead);
    page.append(...(Array.isArray(start) ? start : [start]), history.node);
    return page;
  });
  const ready = part.ready.then(() => documentsReady);
  return {node: registerCard(title, [part.box], ready), refresh: part.refresh};
}

// 点検表は事業所の設定の一括保存に含めず、表示した版を1行ずつ確認する。
function reportChecklistSettings(current) {
  const list = el("div", null, "settings-list");
  const status = el("p", "", "hc-quiet", {role: "status", tabIndex: -1});
  const open = el("button", "点検表を開く", "button", {type: "button"});
  const actor = hc.actor;
  const canDecide = () => hc.resident && hc.staffAdmin && !hc.readOnly && actor && actor === hc.actor &&
    actor === hc.user?.staff_id && hc.staff.some(s => s.staff_id === actor && s.active &&
      s.qualifications?.includes("pharmacy.pharmacist"));
  let busy = false;
  function entry(row) {
    const active = row.state === "approved";
    const state = active ? "承認済み" : row.state === "stopped" ? "停止" : "案";
    const title = row.code + "　" + row.item;
    const details = el("details", null, "", el("summary", title + "（" + state + "）", "button"));
    const target = [row.insurances.map(k => k === "medical" ? "医療保険" : "介護保険").join("・") || "保険の別を問わない",
      ...row.visit_kinds.map(kindLabel), row.care_levels.join("・")].filter(Boolean).join("　");
    const fields = [["対象", target], ["点検方法", row.method === "manual" ? "薬剤師が確認" : "記録と照合"],
      row.effective_from ? ["適用開始日", row.effective_from] : ["", row.effective_from_notice]];
    if (active) fields.push(["適用終了日", row.decision.effective_until || "指定なし"]);
    for (const source of [row.source, ...row.additional_sources]) {
      fields.push([source.origin, source.title + "　" + source.section], ["原文", source.quotation],
        ["確認日", source.checked_on || "未確認"]);
    }
    for (const [label, value] of fields) details.append(el("p", label ? label + "　" + value : value));
    if (!active && row.source.origin === "転載") {
      details.append(el("p", "一次資料を確認するまで、この行は承認できません。", "hc-quiet"));
      return details;
    }
    if (!canDecide() || !(active || row.can_approve)) return details;
    const action = active ? "この行を停止" : "この行を承認";
    const button = el("button", action, "button", {type: "button"});
    details.append(button);
    button.onclick = async () => {
      if (busy || !current() || !canDecide() || !list.contains(button)) return;
      const until = active ? null : el("input", null, "", {type: "date", min: row.effective_from});
      const accepted = await reviewAction({title: action, fields: [["事項", title], ...fields], accept: action,
        controls: until ? [reviewField("適用終了日（任意）", until, "開始日以降の日付を選びます。空欄なら期限はありません。")] : [],
        description: active ? "過去の訪問も点検の対象から外れます。" : "この行だけを適用開始日から使います。"});
      if (!accepted || busy || !current() || !canDecide() || !list.contains(button)) return;
      busy = true;
      open.disabled = button.disabled = true;
      const values = {code: row.code, edition: row.edition, expected_decision_id: row.decision_id,
        row_digest: row.row_digest, state: active ? "stopped" : "approved"};
      if (!active) {
        values.effective_from = row.effective_from;
        values.effective_until = until.value;
      }
      let message;
      try {
        await hcPost("pharmacy/checklist.decide", {values}, {quiet: true, verify: data =>
          data.record?.row_code === row.code && data.record.state === values.state});
        message = row.code + (active ? " を停止しました。" : " を承認しました。");
      } catch (error) {
        message = error.message + " 点検表の状態を確かめてください。";
      }
      busy = false;
      if (current()) await load(message);
    };
    return details;
  }
  async function load(message = "") {
    if (busy || !current()) return;
    busy = open.disabled = true;
    status.textContent = "点検表を読み込んでいます。";
    list.replaceChildren();
    try {
      const data = await api("hc/pharmacy/checklist");
      if (!current()) return;
      list.replaceChildren(...data.items.map(entry));
      open.textContent = "点検表を更新する";
      status.textContent = message || (canDecide() ? "行を開いて根拠と適用開始日を確認してください。" :
        "閲覧専用です。承認と停止には管理者権限を持つ薬剤師のサインインが必要です。");
    } catch {
      if (!current()) return;
      status.textContent = message + " 点検表を読み込めませんでした。";
      open.textContent = "点検表を再読み込み";
    } finally {
      busy = open.disabled = false;
      if (current()) status.focus();
    }
  }
  open.onclick = () => load();
  return card("報告の点検表", [open, status, list], {wide: true});
}
