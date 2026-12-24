"use strict";
// The visit report (pharmacy.visit_report): the records it cites and what its first version cannot make.
// Its opener (open) is registered with the form switch, so the old 「報告を作る」 and the new entry never show together.
// A cited visit record or prescription opens that very row in the patient's register, as a search hit does.
documentKinds["pharmacy.visit_report"] = {
  evidence: {"pharmacy.visit_day": {label: "訪問"},
    "pharmacy.visit_record": {label: "訪問記録", open: (row, record) =>
      openRegisterSearchHit({source: "records", patient_id: record.patient_id, record_id: row}, "records")},
    "pharmacy.coverage": {label: "保険の別"},
    "pharmacy.prescription": {label: "処方", open: (row, record) =>
      openRegisterSearchHit({source: "prescriptions", patient_id: record.patient_id, prescription_id: row}, "prescriptions")}},
  note: "医師あては主治医だけに作れます。主治医以外の医師・歯科医師あての報告書は、最初の版では作れません。",
};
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
