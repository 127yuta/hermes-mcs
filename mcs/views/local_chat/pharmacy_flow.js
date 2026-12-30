"use strict";
// Patient-scoped navigation between prescription, dispensing, schedule, visit record and report.

// Keep the source of a visit separate from the prescription. A trip through the
// register is not evidence that the prescription has been linked to that visit.
function pharmacyTarget(patient, current) {
  const target = current.workTarget;
  if (target?.patient === patient && target.current()) return target;
  const origin = patientChartOrigin(patient);
  return origin?.screen === "visits" && origin.workVisit && origin.visitId ?
    {patient, visit: origin.visitId, time: origin.time, back: origin, ...origin.work} : {patient};
}

function pharmacyDispensingTarget(target) {
  const {patient, prescription, visit} = target;
  const options = {patient, workTarget: {...target, current: careRangeGuard()}};
  if (prescription) options.prescription = prescription;
  else if (visit) options.visit = visit;
  return setScreen("pharmacy.dispensing", options);
}

function pharmacyOpenRegister(target, section, line = null) {
  const {patient, prescription} = target;
  // The all-period document list belongs to the sheet, outside the register and its visit selection.
  if (section === "documents") {
    if (!Number.isSafeInteger(patient) || patient < 1 || !scopeAllowsPatient(patient)) return;
    return openPatient(patient, {tab: "sheet", workTarget: {patient, section, current: careScopeGuard()}});
  }
  const workTarget = {...target, section, current: careRangeGuard()};
  // Keep the Today row when switching tabs, including a jump to a specific edition or line.
  const navigate = options => {
    if (hc.mode === "patients" && hc.patient === patient && patientChartOrigin(patient)?.screen === "today") {
      return openPatientTab(patient, "edit", section, workTarget, options.onShown);
    }
    return setScreen("patients", options);
  };
  if (section === "prescriptions" && prescription) {
    // A related prescription is only a read destination. The dispensing step keeps its original order.
    const ref = target.orderReference;
    if (ref && (!ref.current() || line != null)) return;
    return openRegisterSearchHit({source: "prescriptions", patient_id: patient, prescription_id: ref?.prescription ?? prescription},
      section, {caption: ref ? "指図の確認先" : "選んだ処方", workTarget, expectedVersion: ref?.version ?? target.prescriptionVersion, line, navigate});
  }
  return navigate({patient, tab: "edit", section, workTarget});
}

function reportRecordButton(target, turn = null) {
  const current = careRangeGuard();
  return el("button", "訪問記録を開く", "text-button", {type: "button",
    onclick: () => current() && scopeAllowsPatient(target.patient) && (!turn || turn()) &&
      pharmacyOpenRegister(turn ? pharmacyTarget(target.patient, turn) : target, "records")});
}
function reportPageButton(patientId, current, target = null) {
  const allowed = patientWriteGuard(patientId);
  return el("button", "報告書を開く", "button", {type: "button", onclick: () => current() && allowed() &&
    pharmacyOpenRegister(target || pharmacyTarget(patientId, current), "reports")});
}

function pharmacyPatientFlow(patient, current, step = "") {
  const target = pharmacyTarget(patient, current);
  if (step === "episode") step = target.section === "reports" ? "reports" : "records";
  return pharmacyFlow(step, target, current);
}

// The register index keeps each card mounted, including hidden ones with unsaved input.
// Share the selection only for this render of the patient's chart.
function pharmacyRegisterFlow(card, patient, current, step) {
  const menus = current.pharmacyMenus ??= new Map();
  const render = () => pharmacyPatientFlow(patient, current, step);
  menus.set(card, render);
  const menu = render();
  if (step === "episode") card.prepend(menu);
  else card.firstElementChild.after(menu);
  return menu;
}

function pharmacyDaySelection({prescription, prescriptionVersion, order, orderKind, sourceOnly}) {
  return {prescription, prescriptionVersion, order, orderKind, sourceOnly};
}

function pharmacyWithoutPrescription(target) {
  return {...target, prescription: null, prescriptionVersion: null, order: null, orderKind: null, sourceOnly: false};
}

function pharmacySelectWork(current, target) {
  current.workTarget = target;
  const origin = patientChartOrigin(target.patient);
  if (origin?.workVisit) {
    if (target.back === origin) origin.work = pharmacyDaySelection(target);
    else delete origin.work;
  }
  current.refreshVisitFlows?.();
  for (const [card, render] of current.pharmacyMenus || []) {
    const receipt = card.querySelector(".rx-saved-next");
    if (receipt && receipt.dataset.prescription !== String(target.prescription)) receipt.replaceChildren();
    // Replace the menu where it stands: the QR entry can sit above it.
    const previous = card.querySelector(".pharmacy-flow");
    (previous || card.firstElementChild).after(render());
    previous?.remove();
  }
}

function pharmacyWorkVisit(row) {
  return row.kind?.startsWith("pharmacy.") && !row.kind.startsWith("pharmacy.task.") && row.status !== "cancelled";
}

// Only an edit of the selected appointment can move its return destination.
function pharmacyVisitUpdated(row, current) {
  const patient = row.patient_id, target = pharmacyTarget(patient, current);
  if (row.created_at == null || !pharmacyMatchesVisit(target, row, row.created_at)) return false;
  return pharmacySelectVisit(row, current, row.created_at, pharmacyWorkVisit(row));
}

// Read the date, time and assignment from the verified visit, including a fresh record or report list.
function pharmacySelectVisit(row, current, created, active, section) {
  const patient = row.patient_id;
  if (created == null || !row.visit_id || !isDayValue(row.visit_date)) return false;
  const previous = pharmacyTarget(patient, current);
  if (!active && !pharmacyMatchesVisit(previous, row, created)) return false;
  const next = active ? pharmacyVisitTarget(row, current, created) :
    {patient, prescription: previous.prescription, prescriptionVersion: previous.prescriptionVersion};
  pharmacyUpdateReturn(active ? next.back : previous.back, row, active);
  pharmacySelectWork(current, {...next, section: section ?? next.section, current: careRangeGuard()});
  return true;
}

function pharmacyUpdateReturn(back, row, active) {
  if (!back) return;
  back.workVisit = active;
  if (!active) delete back.work;
  if (isDayValue(row.visit_date)) {
    back.date = row.visit_date;
    back.time = row.start_time;
    if (row.staff_id !== undefined && back.staff !== (row.staff_id ?? "none")) back.staff = "all";
  }
}

// Records and episodes have their own creation times. Compare the parent visit's timestamp.
function pharmacyMatchesVisit(target, row, created = row.visit_created_at) {
  const expected = target.back?.created ?? target.created;
  return row.patient_id === target.patient && row.visit_id === target.visit && (expected == null || expected === created);
}

// Pin the patient as shown on the board or in the chart, never a newer version from a later read.
const hasRunPatientVersion = row => Number.isSafeInteger(row.patient_version) && row.patient_version > 0;
function pharmacyRunVersions(row, episode) {
  if (!hasRunPatientVersion(row)) throw Object.assign(new Error(HC_ERRORS.version_conflict), {code: "version_conflict"});
  return {visit: row.visit_id, expected_patient_version: row.patient_version, expected_visit_version: row.version,
    expected_episode_version: episode === null ? null : episode?.version};
}

// Both the day board and the open visit check the exact appointment the operator saw.
function pharmacyRunMatches(row, data, version = row.version, status = "planned") {
  const target = {patient: row.patient_id, visit: row.visit_id, created: row.created_at};
  return Boolean(data?.visit && pharmacyMatchesVisit(target, data.visit, data.visit.created_at) &&
    hasRunPatientVersion(row) && data.visit.patient_version === row.patient_version &&
    data.visit.kind === row.kind && data.visit.version === version && data.visit.status === status &&
    (status !== "planned" || data.visit.staff_id === row.staff_id));
}

function pharmacyVisitTarget(row, current, created = row.created_at) {
  const patient = row.patient_id, visit = row.visit_id;
  const previous = pharmacyTarget(patient, current);
  const target = {patient, visit, date: row.visit_date, time: row.start_time, created};
  if (pharmacyMatchesVisit(previous, row, created)) return {...previous, ...target};
  if (!previous.visit && previous.prescription) {
    return {...target, ...pharmacyDaySelection(previous), sourceOnly: true};
  }
  return target;
}

function pharmacyVisitFlow(row, current) {
  if (!pharmacyWorkVisit(row)) return null;
  return pharmacyFlow("", pharmacyVisitTarget(row, current.chart || current), current);
}

// The day card names one outstanding step. A previous trip through another order must not
// supply the prescription or order for this shortcut. The board verifies the visit again.
const preparationSteps = {
  entry: ["受取済み・処方未入力", "register"], no_record: ["処方の記録なし", "register"],
  receipt_unknown: ["処方箋の受取未確認", "register"], no_receipt: ["処方箋の受取なしの記録", "register"],
  import_unknown: ["取込状況未確認", "register"], unlinked: ["調剤指図との対応未確認", "dispensing"],
  corrected: ["処方の訂正・取消を確認", "dispensing"], input: ["調剤入力未完", "dispensing"],
  packaging: ["一包化・ピッキング未完", "dispensing"], audit: ["監査未完", "dispensing"],
  stapling: ["ホチキス止め未完", "dispensing"], set: ["セット未完", "dispensing"],
  visit_check: ["訪問状況を確認", "work"], delivery_blocked: ["配達中断", "work"],
  delivery: ["配達の作業あり", "work"], delivery_done: ["配達作業済み", "work"],
  delivery_unknown: ["調剤済み・配達未確認", "work"]
};

function pharmacyPrescriptionLabel() {
  return canWriteNonclinical() ? "処方登録" : "処方履歴";
}

function pharmacyPreparation(row, origin) {
  const prep = row.preparation;
  if (!prep || row.status !== "planned") return null;
  const step = preparationSteps[prep.stage];
  if (!Array.isArray(step)) return el("span", "準備状況を取得できません", "visit-caution");
  const [label, key] = step;
  const destination = {register: pharmacyPrescriptionLabel(), dispensing: "調剤", work: "訪問業務"}[key];
  const valid = careScopeGuard();
  const button = el("button", null, "text-button", {type: "button", "data-preparation": prep.stage,
    "aria-label": visitActionLabel(label + "、" + destination + "を開く", row)},
    el("span", null, "", label, el("br"), el("span", destination + "を開く", "hc-quiet")));
  button.onclick = () => {
    if (!button.isConnected || !valid() || explainPatientScope(button.parentElement, row.patient_id)) return;
    const back = {...origin(), current: valid};
    delete back.work;
    const patient = row.patient_id, visit = row.visit_id;
    const workTarget = {patient, visit, date: row.visit_date, time: row.start_time, created: row.created_at,
      back, current: valid};
    if (key === "dispensing") return setScreen("pharmacy.dispensing", {patient, visit, order: prep.order_id, workTarget});
    if (key === "work") return openPatient(patient, {back, tab: "visits",
      section: {visit, date: row.visit_date, work: true}, workTarget});
    return openPatient(patient, {back, tab: "edit", section: "prescriptions", workTarget});
  };
  return button;
}

function pharmacyDayFlow(row, origin) {
  if (!pharmacyWorkVisit(row)) return null;
  const current = careRangeGuard();
  const details = el("details", null, "pharmacy-day-flow",
    el("summary", "薬局業務", "", {"aria-label": visitActionLabel("薬局業務", row)}));
  details.preparation = pharmacyPreparation(row, origin);
  details.ontoggle = () => {
    if (!details.open || !details.isConnected || !current() || explainPatientScope(details, row.patient_id)) return;
    const back = {...origin(), current};
    const target = {patient: row.patient_id, visit: row.visit_id, time: row.start_time, back, ...back.work};
    details.querySelector(".pharmacy-flow")?.remove();
    details.append(pharmacyFlow("schedule", target, current));
  };
  return details;
}

function pharmacyFlow(active, target, current) {
  const {patient, visit, prescription, back} = target;
  const scope = careRangeGuard();
  const nav = el("nav", null, "pharmacy-flow", {"aria-label": "この患者の薬局業務"});
  const valid = () => nav.isConnected && current() && scope() && scopeAllowsPatient(patient);
  const note = el("span", "", "pharmacy-flow-note", {role: "status"});
  const date = back?.date || target.date;
  const when = date && visitWhen({visit_date: date, start_time: target.time});
  const context = ["患者ID " + patient, when, visit && (target.sourceOnly ? "移動元の訪問ID " : "訪問ID ") + visit,
    prescription && "処方ID " + prescription, target.order && "指図 " + target.order].filter(Boolean);
  const links = el("div", null, "pharmacy-flow-links");
  nav.append(el("div", null, "pharmacy-flow-context", context.map(label => el("span", label)), note), links);
  let reading = false;
  async function schedule() {
    if (!visit) return setScreen("patients", {patient, tab: "visits", workTarget: {...target, current: scope}});
    const openDay = origin => setScreen("visits", {date: origin.date,
      chartTarget: {...origin, work: pharmacyDaySelection(target)}});
    if (back?.current()) return openDay(back);
    // An order's delivery date can differ from the visit date.
    if (reading) return;
    reading = true;
    note.textContent = "訪問を確認中…";
    try {
      const {items} = await api("hc/visits", {patient, visit});
      if (!valid()) return;
      const row = items.length === 1 && items[0];
      if (!row || !pharmacyMatchesVisit(target, row, row.created_at) || !pharmacyWorkVisit(row) ||
          !isDayValue(row.visit_date)) throw new Error();
      note.textContent = "";
      const chartTarget = {patientId: patient, visitId: visit, date: row.visit_date, created: row.created_at,
        staff: "all", current: scope};
      return openDay(chartTarget);
    } catch {
      if (valid()) note.textContent = "訪問日を確認できません。もう一度お試しください。";
    } finally {reading = false;}
  }
  const steps = [
    ["prescriptions", pharmacyPrescriptionLabel(), () => pharmacyOpenRegister(target, "prescriptions")],
    ["dispensing", "調剤", () => pharmacyDispensingTarget(target)],
    ["schedule", "スケジュール", schedule],
    ["records", "訪問記録", () => pharmacyOpenRegister(target, "records")],
    ["reports", "報告書", () => pharmacyOpenRegister(target, "reports")],
  ];
  for (const [key, label, open] of steps) {
    links.append(key === active ? el("span", label, "", {"aria-current": "step"}) :
      el("button", label, "", {type: "button", "data-pharmacy-step": key, onclick: () => valid() && open()}));
  }
  return nav;
}
