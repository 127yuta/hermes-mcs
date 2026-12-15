"use strict";
// Pharmacy module screens: prescription history in the patient register and on the visit sheet.
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/pharmacy/.
// Occupation-specific error wording lives here, not in the core screen.
Object.assign(HC_ERRORS, {
  already_confirmed: "すでに確定済みです。最新の記録を確認してください。",
  not_confirmed: "まだ確定していません。最新の記録を確認してください。",
  already_ended: "この期間はすでに終わっています。",
  pharmacist_required: "この確定は薬剤師が行います。薬剤師の資格のある職員でやり直してください。",
  prescription_voided: "取り消し済みの処方は直せません。先に取消しを戻してください。",
  copy_not_allowed: "この処方から別の患者へは写せません。取り消した理由を確認してください。",
  not_voided: "この処方の取消しはすでに戻されています。最新の処方を確認してください。",
  source_merged: "この処方元はすでに別の処方元にまとめられています。まとめ先を選んでください。",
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

// Independent register reads. An unavailable part must not turn into an empty list or erase a sibling draft.
function pharmacyPart(title, current, read, render) {
  const box = el("div", null, "pharmacy-part");
  let generation = 0;
  async function load(focus) {
    if (preserveEditors(box, reload, title)) return;
    const turn = ++generation;
    box.replaceChildren(el("p", `${title}を読み込んでいます…`, "state-note"));
    try {
      const data = await read();
      if (!current() || turn !== generation) return;
      box.replaceChildren(render(data, reload));
    } catch (error) {
      if (!current() || turn !== generation) return;
      box.replaceChildren(readProblem(`${title}を読み込めませんでした。`, error, reload));
    }
    if (focus && box.isConnected) {
      box.tabIndex = -1;
      box.focus({preventScroll: true});
      box.scrollIntoView({block: "nearest"});
    }
  }
  const reload = () => load(true);
  load(false);
  return {box, refresh: () => load(false)};
}

hc.modules.pharmacy = {
  accompany: "pharmacy/external-visit.accompany",
  // The register section: prescriptions as rows that open to their edit form, newest first.
  patient(patientId, current) {
    const previsit = previsitReview(patientId, current);
    const prescriptions = rxHistory(patientId, current, previsit.refresh);
    const requirements = pharmacyRequirements(patientId, current);
    const coverage = coveragePeriods(patientId, current, requirements.refresh);
    const readRecords = () => api("hc/pharmacy/visit-records", {patient_id: patientId});
    const initialRecords = readRecords();
    let firstRead = true, refreshReports;
    const visitRecords = pharmacyVisitRecords(patientId, current, () => {
      if (!firstRead) return readRecords();
      firstRead = false;
      return initialRecords;
    }, () => {previsit.refresh(); refreshReports?.();});
    const reports = registerSection("医師・ケアマネジャーへの報告", async (box, reload, initial) => {
      refreshReports = reload;
      const [data, recordsData] = await Promise.all([
        api("hc/pharmacy/reports", {patient_id: patientId}).catch(() => null),
        (initial ? initialRecords : readRecords()).catch(() => null)]);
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
    const carePlans = pharmacyPlans(patientId, current);
    return [previsit.node, prescriptions, coverage, requirements.node, visitRecords, reports, carePlans];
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
    nodes.push(...part.prescriptions.map(rxSummary));
    return card(part.label, nodes.length ? nodes : [el("p", "処方の記録はまだありません。", "hc-quiet")]);
  },
};
