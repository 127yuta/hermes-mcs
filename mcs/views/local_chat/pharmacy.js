"use strict";
// Pharmacy module screens: prescription history in the patient register and on the visit sheet.
// Uses the core's el, api, hcPost and hc from homecare.js; routes live under api/hc/pharmacy/.
// Occupation-specific error wording lives here, not in the core screen.
Object.assign(HC_ERRORS, {
  already_provided: "提供の記録があります。提供日と方法を読み直してください。",
  already_confirmed: "すでに確定済みです。最新の記録を確認してください。",
  not_confirmed: "まだ確定していません。最新の記録を確認してください。",
  already_ended: "この期間はすでに終わっています。",
  pharmacist_required: "この確定は薬剤師が行います。薬剤師の資格のある職員でやり直してください。",
  prescription_voided: "取り消し済みの処方は直せません。先に取消しを戻してください。",
  copy_not_allowed: "この処方から別の患者へは写せません。取り消した理由を確認してください。",
  not_voided: "この処方の取消しはすでに戻されています。最新の処方を確認してください。",
  source_merged: "この処方元はすでに別の処方元にまとめられています。まとめ先を選んでください。",
});
function pharmacyFollowup(patientId, current, changed, readPart = api) {
  const readRecords = () => readPart("hc/pharmacy/visit-records", {patient_id: patientId});
  const reports = pharmacyReports(patientId, current, readRecords, readPart);
  const visitRecords = pharmacyVisitRecords(patientId, current, readRecords, () => {
    changed?.();
    reports.refresh();
  });
  return [visitRecords, reports.node];
}
const EPISODE_TAB = {
  key: "pharmacy.episode", label: "訪問記録",
  render: (patientId, current) => el("div", null, "cards hc-episode", pharmacyFollowup(patientId, current)),
};
hcScreens.register(EPISODE_TAB.key, {
  label: EPISODE_TAB.label, order: 45, nav: true,
  available: () => hc.enabled && Boolean(hc.meta?.modules?.some(m => m.name === "pharmacy")),
  listKind: "hc", usesPatientSheet: true,
  show(options) {
    if (options.invalidTarget) return patientUnavailable("リンクを確認してください", "患者の指定を読み取れません。一覧から選び直してください。");
    const patientId = options.patient ?? options.id ?? hc.patient;
    if (patientId != null) return showHcPatient(patientId);
    shell.heading("訪問記録", "患者を選んでください");
    const open = el("button", "患者の一覧を開く", "button hc-phone-only"); open.type = "button"; open.onclick = () => shell.openList(true, open);
    const hint = el("div", null, "hc-start"); hint.append(el("p", "患者を選ぶと、訪問の記録と医師・ケアマネジャーへの報告を開けます。", "hc-quiet"), open);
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
  get patientTab() {return hc.mode === EPISODE_TAB.key ? EPISODE_TAB : null;},
  accompany: "pharmacy/external-visit.accompany",
  // The register section: prescriptions as rows that open to their edit form, newest first.
  patient(patientId, current, readPart = api) {
    const previsit = previsitReview(patientId, current, readPart);
    const prescriptions = rxHistory(patientId, current, previsit.refresh, readPart);
    prescriptions.dataset.registerSection = "prescriptions";
    const requirements = pharmacyRequirements(patientId, current, readPart);
    const coverage = coveragePeriods(patientId, current, requirements.refresh, readPart);
    const notes = pharmacyFollowup(patientId, current, previsit.refresh, readPart);
    const carePlans = pharmacyPlans(patientId, current, readPart);
    const cooperation = coopPatientSection(patientId, current, readPart);
    return [previsit.node, prescriptions, cooperation, coverage, requirements.node, ...notes, carePlans];
  },
  // The visit-sheet card: today's insurance first (unregistered stays unregistered), then the latest prescriptions.
  sheet(part, go) {
    const kindNames = {medical: "医療保険", care: "介護保険"};
    const nodes = [];
    if ("coverage" in part) {
      const coverage = part.coverage;
      const level = coverage && coverage.care_level ? `（${coverage.care_level}）` : "";
      nodes.push(el("p", coverage ? `保険: ${kindNames[coverage.kind] || coverage.kind}${level}` : "保険: 未登録", "hc-quiet"));
      if (part.count_exception) nodes.push(el("p", "回数の例外: あり", "hc-caution"));
    }
    nodes.push(...coopSheetNodes(part));
    if (part.prescriptions.length) {
      const latest = part.prescriptions[0].issued_on;
      nodes.push(el("p", "取消しを除き、処方日の新しい順に3件まで表示します。", "hc-quiet"));
      for (const rx of part.prescriptions) nodes.push(rxSheetEntry(rx, rx.issued_on === latest));
    } else {
      nodes.push(el("p", "取消しを除く処方の登録はありません。", "hc-quiet"));
    }
    return card(part.label, nodes, {wide: true, actions: [go("prescriptions", "処方歴を開く")]});
  },
};
