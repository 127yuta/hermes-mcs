"use strict";
// Parts every pharmacy screen shares: the independent register read, a closed row that reads its evidence once opened,
// the opener of a patient's register section and the name of a prescription. Nothing here may call another pharmacy
// script, so the screens can use it without a loop.

const isDayValue = value => /^\d{4}-\d{2}-\d{2}$/.test(value || "");

function rxPatient(patientId) {
  const person = ledgerPatient(patientId);
  return person ? patientRef(person) : ["患者", `患者ID ${patientId}`];
}
const rxSourceName = source => [source.institution || "処方元未登録", source.department].filter(Boolean).join(" ");

const INQUIRY_STATE = {draft: "下書き", sent: "提案済", reflected: "反映", partial: "一部反映",
  rejected: "不採用", withdrawn: "取消"};

function inquiryState(row) {
  if (row.status !== "sent") return INQUIRY_STATE[row.status];
  const sent = row.kind === "inquiry" ? "照会済" : "提案済";
  return sent + (row.answered_at ? "・回答あり・反映未確認" : "・回答の記録なし");
}

// Opens the register of one patient at one section.
function pharmacyPatientOpen(patientId, section) {
  return () => setScreen("patients", {patient: patientId, tab: "edit", section});
}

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

function pharmacyOpenRegister(target, section) {
  const {patient, prescription} = target;
  const workTarget = {...target, section, current: careRangeGuard()};
  if (section === "prescriptions" && prescription) {
    return openRegisterSearchHit({source: "prescriptions", patient_id: patient, prescription_id: prescription},
      section, {caption: "選んだ処方", workTarget});
  }
  return setScreen("patients", {patient, tab: "edit", section, workTarget});
}

function pharmacyPatientFlow(patient, current, step = "") {
  return pharmacyFlow(step, pharmacyTarget(patient, current), current);
}

// The register index keeps each card mounted, including hidden ones with unsaved input.
// Share the selection only for this render of the patient's chart.
function pharmacyRegisterFlow(card, patient, current, step) {
  const menus = current.pharmacyMenus ??= new Map();
  menus.set(card, step);
  const menu = pharmacyPatientFlow(patient, current, step);
  card.firstElementChild.after(menu);
  return menu;
}

function pharmacyDaySelection({prescription, order, orderKind, sourceOnly}) {
  return {prescription, order, orderKind, sourceOnly};
}

function pharmacyWithoutPrescription(target) {
  return {...target, prescription: null, order: null, orderKind: null, sourceOnly: false};
}

function pharmacySelectWork(current, target) {
  current.workTarget = target;
  const origin = patientChartOrigin(target.patient);
  if (origin?.workVisit) {
    if (target.back === origin) origin.work = pharmacyDaySelection(target);
    else delete origin.work;
  }
  current.refreshVisitFlows?.();
  for (const [card, step] of current.pharmacyMenus || []) {
    const receipt = card.querySelector(".rx-saved-next");
    if (receipt && receipt.dataset.prescription !== String(target.prescription)) receipt.replaceChildren();
    // Replace the menu where it stands: the QR entry can sit above it.
    const previous = card.querySelector(".pharmacy-flow");
    (previous || card.firstElementChild).after(pharmacyPatientFlow(target.patient, current, step));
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
  const next = active ? pharmacyVisitTarget(row, current, created) : {patient, prescription: previous.prescription};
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

// Both the day board and the open visit check the exact appointment the operator saw.
function pharmacyRunMatches(row, data, version = row.version, status = "planned") {
  const target = {patient: row.patient_id, visit: row.visit_id, created: row.created_at};
  return Boolean(data?.visit && pharmacyMatchesVisit(target, data.visit, data.visit.created_at) &&
    data.visit.kind === row.kind && data.visit.version === version && data.visit.status === status &&
    (status !== "planned" || data.visit.staff_id === row.staff_id));
}

function pharmacyVisitTarget(row, current, created = row.created_at) {
  const patient = row.patient_id, visit = row.visit_id;
  const previous = pharmacyTarget(patient, current);
  const target = {patient, visit, date: row.visit_date, time: row.start_time, created};
  if (pharmacyMatchesVisit(previous, row, created)) return {...previous, ...target};
  if (!previous.visit && previous.prescription) {
    target.prescription = previous.prescription;
    target.order = previous.order;
    target.orderKind = previous.orderKind;
    target.sourceOnly = true;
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

function pharmacyPreparation(row, origin) {
  const prep = row.preparation;
  if (!prep || row.status !== "planned") return null;
  const step = preparationSteps[prep.stage];
  if (!Array.isArray(step)) return el("span", "準備状況を取得できません", "visit-caution");
  const [label, key] = step;
  const destination = {register: "処方登録", dispensing: "調剤", work: "訪問業務"}[key];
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
    ["prescriptions", "処方登録", () => pharmacyOpenRegister(target, "prescriptions")],
    ["dispensing", "調剤", () => pharmacyDispensingTarget(target)],
    ["schedule", "スケジュール", schedule],
    ["reports", "報告書", () => pharmacyOpenRegister(target, documentOpener("pharmacy.visit_report") ? "records" : "reports")],
  ];
  for (const [key, label, open] of steps) {
    links.append(key === active ? el("span", label, "", {"aria-current": "step"}) :
      el("button", label, "", {type: "button", "data-pharmacy-step": key, onclick: () => valid() && open()}));
  }
  return nav;
}
// A prescription is named the way the office reads it: issue date and institution, never an internal number.
function pharmacyRxLabel(row, position = null) {
  const source = scopeAllowsPatient(row.patient_id) && row.institution !== null && (row.institution || "医療機関の登録なし");
  return [row.issued_on ? dayLabel(row.issued_on) : "処方日なし", source,
    position != null && `${position}行目`].filter(Boolean).join("・");
}

// A follow-up save has committed before the history read. Keep the submitted controls
// locked while a sibling editor holds the list, and only retry the read on failure.
function pharmacyFollowupSaved(action, reload, source, message, acknowledge = null) {
  return async ({record}) => {
    action.controls.disabled = true;
    acknowledge?.();
    action.message.textContent = message;
    showNotice(message, "done");
    await refreshAfterWrite(() => reload(source, record));
  };
}

// Independent register reads. An unavailable part must not turn into an empty list or erase a sibling draft.
function pharmacyPart(title, current, read, render) {
  const box = el("div", null, "pharmacy-part");
  let generation = 0;
  async function load(focus) {
    if (preserveEditors(box, reload, title)) return;
    const turn = ++generation;
    box.replaceChildren(el("p", `${title}を読み込んでいます…`, "state-note"));
    const before = document.activeElement;
    try {
      const data = await read();
      if (!current() || turn !== generation) return;
      box.replaceChildren(render(data, reload));
    } catch (error) {
      if (!current() || turn !== generation) return;
      box.replaceChildren(readProblem(`${title}を読み込めませんでした。`, error, reload));
    }
    if (focus && box.isConnected && !document.hidden && document.activeElement === before) {
      // The whole list may be taller than the viewport. Return to the open entry itself.
      const heading = box.querySelector(".pharmacy-selected")?.querySelector(".pharmacy-entry[open]")?.querySelector("summary");
      if (!heading) box.tabIndex = -1;
      const target = heading || box;
      target.focus({preventScroll: true});
      target.scrollIntoView({block: heading ? "start" : "nearest"});
    }
  }
  const reload = () => load(true);
  return {box, ready: load(false), refresh: () => load(false)};
}

// Read on opening and release on closing, except while the row holds an unsaved edit.
function pharmacyEvidence(label, read, refresh) {
  const details = el("details", null, "review-evidence", el("summary", label));
  const body = el("div", null, "pharmacy-evidence");
  details.append(body);
  // The live region is in place before the first read so the loading text is announced.
  const status = el("p", "", "hc-quiet", {role: "status"}), result = el("div");
  body.append(status, result);
  let turn = 0;
  const load = async () => {
    if (hasEditors(details)) return;
    const now = ++turn;
    if (!details.open) {status.textContent = ""; result.replaceChildren(); return;}
    status.textContent = "元の記録を読み込んでいます…";
    result.replaceChildren();
    try {
      const value = await read();
      if (turn !== now || !details.isConnected) return;
      status.textContent = "";
      result.replaceChildren(value || readProblem("表示後に記録が変わりました。画面を更新して最新の記録を確認してください。", null, refresh));
    } catch (error) {
      if (turn !== now || !details.isConnected) return;
      status.textContent = "";
      result.replaceChildren(readProblem("元の記録を読み込めませんでした。", error, load));
    }
  };
  details.ontoggle = load;
  return details;
}

function pharmacyReferenceDenied(error) {
  return patientScopeDenied(error) || [401, 403].includes(error?.status) ||
    ["auth_required", "pharmacist_required", "actor_required", "actor_mismatch", "not_qualified", "staff_inactive",
      "role_not_allowed", "forbidden", "session_expired"].includes(error?.code);
}

// Lazy patient sections outlive neither a selection nor a change of operator. Keep focus on the
// same summary when closing. A form with unsaved changes is kept until the page's leave guard runs.
function pharmacyReadPanel(patient, label, render, {current = () => true, initial = label,
  loading = label + "を読み込んでいます…", failure = label + "を読み込めませんでした。", className = "review-evidence"} = {}) {
  const summary = el("summary", initial);
  summary.style.minHeight = "var(--control)";
  const body = el("div", null, "pharmacy-evidence");
  const panel = el("details", null, className + " actor-restricted", summary, body);
  let turn = 0;
  const clear = () => {turn++; body.replaceChildren();};
  panel.refreshActorRead = panel.refreshActor = () => {
    clear();
    summary.textContent = label;
    panel.open = false;
  };
  const reload = async () => {
    if (hasEditors(panel)) {
      for (const form of panel.querySelectorAll("form")) form.refreshDraftAvailability?.();
      return;
    }
    clear();
    if (!panel.open) return;
    const request = turn, same = careScopeGuard(), selected = hc.patient;
    const attached = () => request === turn && panel.isConnected && same() &&
      selected === hc.patient && scopeAllowsPatient(patient);
    const owned = () => attached() && current();
    const valid = () => panel.open && owned();
    summary.textContent = label;
    if (!valid()) return;
    body.append(el("p", loading, "hc-quiet", {role: "status"}));
    // A save and a late read can retire only their own mounted panel, never a replacement.
    const refresh = () => reload();
    refresh.readBackRoot = panel;
    // A worklist can suspend a retained form while checking its row. A reply still belongs
    // to that form, even when it is temporarily barred from displaying or submitting data.
    const owner = panel.writeOwner;
    // A collapsed ancestor can retain the submitted form. Its visibility restricts new
    // actions, not a rejection of that same write. Replaced generations stay isolated.
    const ownsWrite = () => attached() && (owner ? owner === panel.writeOwner && owner.current() :
      (current.ownsWrite || current)());
    valid.ownsWrite = refresh.ownsPanel = ownsWrite;
    refresh.hold = (message, retry = reload) => {
      if (!ownsWrite() || preserveEditors(body, retry, label, false, message)) return;
      const focus = body.contains(document.activeElement);
      clear();
      body.append(readProblem(message, null, retry));
      if (focus && panel.open) summary.focus();
    };
    if (owner) {
      refresh.ownsDraft = ownsWrite;
      refresh.onReadBack = () => {
        if (ownsWrite()) return current() ? reload() : owner.reload();
      };
    }
    refresh.onDenied = error => {
      if (!ownsWrite() || !pharmacyReferenceDenied(error)) return false;
      refresh.onAccessLost?.();
      panel.onReferenceInvalid?.(error);
      if (ownsWrite()) {
        clear();
        const notice = "記録を表示できません。職員と閲覧権限を確認してください。";
        if (panel.open) body.append(el("p", notice, "state-note", {role: "alert"}));
        else summary.textContent = label + "　" + notice;
        summary.focus();
      }
      return true;
    };
    // Rechecking an original can invalidate the surrounding counts and excerpts as well.
    const original = async (route, params) => {
      if (!valid()) throw new Error(WRITE_GUARD_MOVED);
      try {
        const data = await api(route, {...params, patient});
        if (!valid()) throw new Error(WRITE_GUARD_MOVED);
        return data;
      } catch (error) {
        if (valid() && !refresh.onDenied(error) && error?.code === "version_conflict") {
          panel.onReferenceInvalid?.(error);
          if (valid()) {summary.focus(); await reload();}
        }
        throw error;
      }
    };
    try {
      const node = await render(refresh, valid, summary, original);
      if (valid()) {body.replaceChildren(node); node?.afterMount?.();}
    } catch (error) {
      if (!valid() || refresh.onDenied(error)) return;
      if (valid() && error?.code === "version_conflict") panel.onReferenceInvalid?.(error);
      if (valid()) body.replaceChildren(readProblem(failure, error, reload));
    }
  };
  panel.ontoggle = reload;
  return panel;
}
