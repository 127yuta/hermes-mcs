"use strict";
// Reports keep the confirmed visit text as it was when the draft was made. No action here sends a message.
function reportRef(report) {
  return `報告 ${report.report_id} ・ 第${report.version}版 ・ 記録ID ${report.record_id}`;
}
function reportState(report) {
  if (report.status === "draft") return "下書き";
  return report.provided_on ? "提供を記録済み" : "確定 ・ 提供の記録なし";
}
function reportVisitLabel(visit) {
  return [VISIT_STATUS[visit.status], longDay(visit.visit_date), visit.start_time && `予定開始 ${visit.start_time}`,
    visitActualText(visit), `訪問番号 ${visit.visit_id}（第${visit.version}版）`].filter(Boolean).join(" ・ ");
}
function reportVisitCheck(doc) {
  return doc.visit ? {expected_visit_version: doc.visit.version} : {};
}
function reportScope(patientId) {
  const current = careRangeGuard();
  return () => current() && scopeAllowsPatient(patientId);
}
function reportOverview(report, data, doc) {
  // A report can be re-read without refreshing the chart heading.
  const name = doc?.fields.find(([key]) => key === "患者")?.[1];
  const patient = name ? ["患者", ledgerIdentity(name, report.patient_id)] : rxPatient(report.patient_id);
  return [patient, ["対象", reportRef(report)],
    ...(doc?.visit ? [["現在の訪問", reportVisitLabel(doc.visit)]] : []),
    ["宛先", [data.kinds[report.recipient_kind], report.recipient || "名称未入力"].join(" ・ ")]];
}
function reportField(key, label, type, choices) {
  const node = field([key, label, type, choices], "", "pharmacy-report");
  return {node, input: node.querySelector("[name]")};
}
function reportDraft(patientId, data, records, reload, target = null) {
  const guard = reportScope(patientId);
  const form = el("form", null, "pharmacy-note-form report-form", {noValidate: true});
  const issues = formProblems(form);
  const action = recordActions("報告の下書き", () => leaveEditors(form, reload));
  const visit = reportField("record_id", "確定した訪問の記録（必須）", "select", {"": "訪問の記録を選択"});
  for (const record of records) {
    visit.input.append(el("option", `${visitWhen(record)} ・ 記録ID ${record.record_id}`,
      "", {value: String(record.record_id)}));
  }
  const kind = reportField("recipient_kind", "宛先の区分（必須）", "select", {"": "医師かケアマネジャーを選択", ...data.kinds});
  const name = reportField("recipient", "宛先の名称", "text");
  name.input.maxLength = data.recipient_limit;
  name.node.append(el("small", `氏名や機関名を${data.recipient_limit}字まで入力できます。`, "hc-quiet"));
  const chosen = () => records.find(row => String(row.record_id) === visit.input.value);
  const context = el("div", null, "report-source", {role: "status"});
  const existingCount = () => data.reports.filter(row => String(row.record_id) === visit.input.value &&
    row.recipient_kind === kind.input.value).length;
  const showContext = () => {
    context.replaceChildren();
    const record = chosen();
    if (!record) return;
    context.append(el("p", `${recordVisitLabel(record)} ・ 記録ID ${record.record_id}`, "visit-context"),
      el("details", null, "review-evidence", el("summary", `報告に写す記録を見る（第${record.version}版）`), pharmacyRecordContents(record)));
    const count = existingCount();
    if (count) context.append(el("p", `同じ記録から${data.kinds[kind.input.value]}宛の報告が${count}件作成されています。`, "hc-caution"));
  };
  visit.input.onchange = kind.input.onchange = showContext;
  visit.input.dataset.draftChange = kind.input.dataset.draftChange = "true";
  if (target?.visit) {
    const matches = records.filter(row => row.patient_id === patientId && row.visit_id === target.visit);
    if (matches.length === 1 && matches[0].visit_status !== "cancelled" && pharmacyMatchesVisit(target, matches[0])) {
      visit.input.value = String(matches[0].record_id);
      showContext();
    } else {
      const message = matches.length > 1 ? "確定記録が複数あります。記録IDを確認して選んでください。" :
        "選んだ訪問の確定記録を確認できません。「訪問の記録」で対象の訪問と確定状況を確認してください。";
      context.append(el("p", message, "state-note"), reportRecordButton(target));
    }
  }
  const next = el("button", "下書きの内容を確認", "button button-primary", {type: "submit"});
  form.append(el("h4", "報告の下書き"), rxPatientHeading(patientId),
    el("p", "確定した訪問の記録を選ぶと、その時点の内容を報告に写します。宛先ごとに作成してください。", "hc-quiet"), issues.summary);
  action.controls.append(visit.node, context, el("div", null, "note-group", kind.node, name.node), next);
  form.append(action.box);
  const reset = guardForm(form, "報告の下書き");
  bindEditorDraft(form, ["reportDraft", patientId, target?.visit ?? null,
    records.map(row => [row.visit_id, row.visit_version, row.visit_date, row.record_id, row.version])]);
  form.onsubmit = event => {
    event.preventDefault();
    const record = chosen();
    const problems = [];
    if (!record) problems.push({input: visit.input, text: "訪問の記録を選択してください。"});
    const who = kind.input.value;
    if (!data.kinds[who]) problems.push({input: kind.input, text: "宛先の区分を選択してください。"});
    if (issues.show(problems)) return;
    const recipient = name.input.value.trim();
    const fields = [...recordOverview(patientId, record, record), ["宛先の区分", data.kinds[who]], ["宛先の名称", recipient || "未入力"]];
    const existing = existingCount();
    if (existing) fields.push(["同じ記録と区分", `作成済み ${existing}件 ・ 新しい報告を追加します`]);
    return action.submit({op: "pharmacy/report.draft",
      body: {patient_id: patientId, record_id: record.record_id, expected_record_version: record.version,
        expected_visit_version: record.visit_version, expected_report_count: existing, recipient_kind: who, recipient},
      staleNotice: "訪問や記録、報告の件数が変わったため、下書きは追加していません。画面を更新して、同じ宛先の報告がないか確認してください。",
      review: {title: "この内容で報告を作りますか？", fields, controls: [pharmacyRecordContents(record)],
        description: "宛先と本文は作成後に変更できません。元の記録を後から訂正しても、報告には反映されません。送信は行いません。",
        accept: "下書きを作成"},
      onResult: pharmacyFollowupSaved(action, reload, record, "報告の下書きを作成しました。", reset)}, {guard});
  };
  return form;
}
function reportRecordButton(target, turn = null) {
  const current = careRangeGuard();
  return el("button", "訪問記録を開く", "text-button", {type: "button",
    onclick: () => current() && scopeAllowsPatient(target.patient) && (!turn || turn()) &&
      pharmacyOpenRegister(turn ? pharmacyTarget(target.patient, turn) : target, "records")});
}
function newReport(patientId, data, read, reload, target = null) {
  const area = el("div", null, "report-new");
  const current = reportScope(patientId);
  const valid = () => area.isConnected && current();
  const load = async () => {
    area.replaceChildren(el("p", "確定した訪問の記録を確認しています…", "hc-quiet", {role: "status"}));
    try {
      const {records} = await read();
      if (!valid()) return;
      const confirmed = records.filter(row => row.status === "confirmed" && row.patient_id === patientId);
      if (!confirmed.length) {
        area.replaceChildren(el("p", "確定した訪問記録がありません。「訪問の記録」で薬剤師が確定すると報告を作れます。", "hc-quiet"),
          reportRecordButton(target || {patient: patientId}),
          el("button", "記録の表示を更新する", "text-button", {type: "button", onclick: load}));
        return;
      }
      area.replaceChildren(reportDraft(patientId, data, confirmed, reload, target));
    } catch (error) {
      if (valid()) area.replaceChildren(readProblem("元になる訪問記録を読み込めませんでした。", error, load));
    }
  };
  load();
  return area;
}
function provisionForm(report, data, doc, reload) {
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
    report.record_id, doc.visit?.visit_id ?? null, doc.visit?.version ?? null]);
  form.onsubmit = event => {
    event.preventDefault();
    const problems = [];
    if (!data.methods[method.input.value]) problems.push({input: method.input, text: "提供した方法を選択してください。"});
    date.input.max = siteToday();
    if (!date.input.value || !date.input.validity.valid) problems.push({input: date.input, text: "提供した日を今日までの日付で入力してください。"});
    if (issues.show(problems)) return;
    const values = {provided_method: method.input.value, provided_on: date.input.value, provided_note: note.input.value.trim()};
    return action.submit({op: "pharmacy/report.provided",
      body: {id: report.report_id, expected_version: report.version, ...reportVisitCheck(doc), values},
      staleNotice: "訪問か報告が変わりました。提供の記録は保存していません。画面を更新して確認してください。",
      review: {title: "提供したことを記録しますか？", fields: [...overview,
        ["提供した方法", data.methods[values.provided_method]], ["提供した日", values.provided_on], ["メモ", values.provided_note]],
        description: "記録後は上書きできません。相手への送信や受け取りの確認は行いません。",
        accept: "提供を記録"},
      onResult: pharmacyFollowupSaved(action, reload, report, "報告を提供したことを記録しました。", reset)}, {guard});
  };
  return form;
}
async function readReportDocument(report) {
  const {document: doc} = await api("hc/pharmacy/report-document",
    {id: report.report_id, patient_id: report.patient_id, version: report.version});
  const visit = doc?.visit;
  if (!doc?.fields?.length || doc.patient_id !== report.patient_id || doc.report_id !== report.report_id ||
      doc.record_id !== report.record_id || doc.version !== report.version || doc.status !== report.status ||
      (visit !== undefined && (!Number.isSafeInteger(visit?.visit_id) || visit.visit_id < 1 ||
        !Number.isSafeInteger(visit.version) || visit.version < 1 || !isDayValue(visit.visit_date) || !Object.hasOwn(VISIT_STATUS, visit.status))) ||
      Boolean(doc.watermark) !== (report.status === "draft") || !Number.isInteger(doc.source_version)) {
    throw new Error("対象の報告を確認できません。画面を更新してください。");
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
    throw new Error("訪問が変わりました。表示を更新して日時と状態を確認してください。");
  if (fresh.source_version !== doc.source_version || fresh.source_changed !== doc.source_changed ||
      fresh.digest !== doc.digest || fresh.title !== doc.title || JSON.stringify(fresh.fields) !== JSON.stringify(doc.fields))
    throw new Error("元の訪問記録、患者名、事業所の注記のいずれかが変わりました。表示を更新して内容を確認してください。");
  return fresh;
}
function reportDetails(report, data, doc, reload, reread) {
  const guard = reportScope(report.patient_id);
  const box = el("div", null, "note-confirm");
  const text = () => el("div", null, "pharmacy-record-text", kv(doc.fields));
  const currentInfo = "患者名と事業所の注記は、報告を開いた時点の情報です。";
  const warning = "元の訪問記録と内容が異なります。本文は下書き作成時の内容です。";
  if (doc.visit) box.append(el("p", `現在の訪問　${reportVisitLabel(doc.visit)}`, doc.visit.status === "done" ? "hc-quiet" : "hc-caution"));
  if (doc.source_changed) box.append(el("p", warning + " 訂正後の内容を使う場合は、新しく報告を作ってください。", "hc-caution"));
  box.append(el("p", currentInfo, "hc-quiet"), text());
  if (report.status === "draft") {
    if (!canChange("pharmacy.report", report.status, "confirmed")) return box;
    if (!canConfirmClinical()) {
      box.append(el("p", "報告の確定は、薬剤師が常駐モードでログインして行います。", "hc-quiet"));
      return box;
    }
    const action = recordActions("報告の確定", reread);
    const decide = el("button", "報告を確定する", "button", {type: "button"});
    decide.onclick = () => {
      if (!canConfirmClinical() || !rxProfession()) return;
      return action.submit({op: "pharmacy/report.confirm",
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
      const valid = () => current() && guard() && hc.view === view && hc.patient === patient &&
        hc.meta?.write_level === level && print.isConnected && box.closest("details")?.open !== false;
      try {
        const fresh = await readSameReport(report, doc);
        if (!valid()) {
          result.replaceChildren();
          return;
        }
        result.replaceChildren();
        const sheet = pharmacyDocument(fresh, print);
        sheet?.requirePrintCheck?.(async () => {
          if (!valid() || !fresh.visit || !/^[a-f0-9]{64}$/.test(fresh.digest)) return false;
          await readSameReport(report, fresh);
          return valid();
        }, "印刷を中止しました。元の記録と共有範囲を確認し、書面を開き直してください。");
      } catch (error) {
        if (box.isConnected && guard()) result.replaceChildren(readProblem("書面を開けませんでした。", error,
          error.code === "version_conflict" ? reload : reread || reload));
      } finally {
        print.disabled = false;
      }
    };
    box.append(print, result);
  }
  return box;
}
function reportEntry(report, data, reload) {
  const entry = el("details", null, "pharmacy-entry report-entry");
  const header = el("summary", null, "pharmacy-entry-head",
    el("b", `報告 ${report.report_id} ・ ${data.kinds[report.recipient_kind]}`),
    el("span", null, "", report.visit_date && el("span", visitWhen(report) + " ・ 訪問ID " + report.visit_id +
      (report.visit_status === "cancelled" ? " ・ 訪問取消済み" : "")),
      el("small", `${postTime(report.created_at)}作成 ・ 記録ID ${report.record_id}`, "hc-quiet")),
    el("span", report.recipient || "宛先の名称未入力"),
    el("strong", reportState(report), report.status === "draft" ? "hc-caution" : "hc-quiet"));
  const body = el("div", null, "pharmacy-entry-body");
  entry.append(header, body);
  const current = reportScope(report.patient_id);
  const valid = () => entry.isConnected && current();
  const read = async () => {
    if (!valid()) return;
    body.replaceChildren(el("p", "報告の内容を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const doc = await readReportDocument(report);
      if (!valid()) return;
      const by = hc.staff.find(person => person.staff_id === report.confirmed_by);
      const updated = [`第${report.version}版`, `作成　${postTime(report.created_at)}`];
      if (report.confirmed_at) updated.push(`確定　${postTime(report.confirmed_at)}　${by ? staffRef(by)[1] : "職員ID " + report.confirmed_by}`);
      body.replaceChildren(el("p", updated.join(" ・ "), "hc-quiet"));
      const contents = () => reportDetails(report, data, doc, reload, read);
      if (report.provided_on) {
        body.append(kv([["提供日", report.provided_on], ["方法", data.methods[report.provided_method]], ["メモ", report.provided_note]]));
      }
      if (report.status === "confirmed" && !report.provided_on && canWriteNonclinical()) {
        const panels = new Map([
          ["read", ["報告の内容", contents]], ["provided", ["提供したことを記録", () => provisionForm(report, data, doc, reload)]],
        ]);
        recordTasks(body, `報告 ${report.report_id}`, "pharmacy-note", panels, "read", reload);
      } else body.append(contents());
    } catch (error) {
      if (!valid()) return;
      const stale = ["version_conflict", "not_found"].includes(error.code);
      body.replaceChildren(readProblem("報告の内容を読み込めませんでした。", error, stale ? reload : read));
    }
  };
  entry.ontoggle = () => {if (entry.open && !body.childElementCount) read();};
  return registerRecord(entry, report, "report_id");
}
function pharmacyReports(patientId, current, readRecords, readPart = api, visitChanged = null) {
  const title = "医師・ケアマネジャーへの報告";
  const read = () => readPart("hc/pharmacy/reports", {patient_id: patientId, summary: "1"});
  const scope = reportScope(patientId);
  let pending = null;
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
    const list = el("div", null, "pharmacy-notes");
    const useDocuments = documentOpener("pharmacy.visit_report");
    if (!data.reports.length) list.append(el("p", useDocuments ? "従来の様式で保存した報告はありません。" :
      "この患者の報告はまだありません。", "hc-quiet"));
    const lead = el("div", null, "pharmacy-selected");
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
        const entry = reportEntry(row, data, reload);
        entry.open = true;
        lead.append(el("strong", "保存した報告"), entry);
      } else lead.append(el("p", "保存した報告を照合できませんでした。一覧を確認してください。", "state-note"));
    }
    pending = null;
    const selected = target.visit ? data.reports.filter(report => report !== opened && pharmacyMatchesVisit(target, report)) : [];
    if (selected.length) lead.append(el("strong", (opened ? "選んだ訪問のほかの報告 " : "この訪問の報告 ") + selected.length + "件"));
    for (const report of data.reports) {
      if (report.patient_id !== patientId || report === opened) continue;
      const entry = reportEntry(report, data, reload);
      if (selected.includes(report)) lead.append(entry);
      else list.append(entry);
    }
    lead.hidden = !lead.childElementCount;
    // After the switch to the new form, new reports start from the visit record; saved ones stay usable here.
    if (useDocuments) {
      const guide = canDraftClinical() ? "新しい報告書は、確定した訪問記録の「この訪問の文書」から作ります。" :
        "新しい様式の報告書は、確定した訪問記録の「この訪問の文書」から開けます。";
      return el("div", null, "pharmacy-notes-wrap",
        el("p", guide + "ここでは従来の様式の報告を確認できます。", "hc-quiet"),
        reportRecordButton(target, current), lead, list);
    }
    if (!canDraftClinical()) return el("div", null, "pharmacy-notes-wrap",
      el("p", canWriteNonclinical() ? "報告の下書きを作るには、常駐モードでログインしてください。保存済みの報告はここで確認できます。" :
        "閲覧のみです。保存済みの報告を確認できます。", "hc-quiet"), lead, list);
    const add = adder("＋ 報告を作る", () => newReport(patientId, data, readRecords, reload, pharmacyTarget(patientId, current)));
    return el("div", null, "pharmacy-notes-wrap", lead, add.button, add.area,
      el("p", "確定した訪問記録から宛先別に作ります。報告を渡した後で、提供した方法と日付を記録してください。", "hc-quiet"), list);
  });
  return {node: registerCard(title, [part.box], part.ready), refresh: part.refresh};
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
