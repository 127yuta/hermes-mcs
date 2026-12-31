"use strict";
// Parts every pharmacy screen shares: the independent register read, a closed row that reads its evidence once opened,
// the opener of a patient's register section and the name of a prescription. Nothing here may call another pharmacy
// script, so the screens can use it without a loop.

const isDayValue = value => /^\d{4}-\d{2}-\d{2}$/.test(value || "");

function rxProfession() {
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return !!staff?.active && staff.qualifications?.includes("pharmacy.pharmacist");
}

function rxPatient(patientId) {
  const person = ledgerPatient(patientId);
  return person ? patientRef(person) : ["患者", `患者ID ${patientId}`];
}
// A clinical edit can change just the allergy digest without advancing the patient version.
function rxPatientEdition(patientId) {
  const patient = ledgerPatient(patientId);
  return [patient?.version, patient?.allergies_digest];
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
function pharmacyPatientOpen(patientId, section, onShown) {
  return () => setScreen("patients", {patient: patientId, tab: "edit", section, onShown});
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

// Enrollment and QR controls can start together. Never reuse a completed office read.
const pharmacySettingsReads = new Map();
function pharmacyRegisterSettings(patientId) {
  const pending = pharmacySettingsReads.get(patientId);
  if (pending?.current()) return pending.request;
  const scope = careScopeGuard(), {patient, resident, view} = hc;
  const current = () => view === hc.view && patient === hc.patient && resident === hc.resident && scope();
  const request = api("hc/settings", {module: "pharmacy"}).then(data => {
    if (!current() || pharmacySettingsReads.get(patientId)?.request !== request) {
      throw new DOMException("Staff or patient changed", "AbortError");
    }
    return data;
  }).finally(() => {
    if (pharmacySettingsReads.get(patientId)?.request === request) pharmacySettingsReads.delete(patientId);
  });
  pharmacySettingsReads.set(patientId, {current, request});
  return request;
}

// Independent register reads. An unavailable part must not turn into an empty list or erase a sibling draft.
function pharmacyPart(title, current, read, render, locate = null) {
  const box = el("div", null, "pharmacy-part");
  let generation = 0;
  async function load(focus) {
    if (preserveEditors(box, reload, title)) return;
    const turn = ++generation;
    box.replaceChildren(el("p", `${title}を読み込んでいます…`, "state-note"));
    const before = document.activeElement;
    const follow = locate ? watchActionFocus(before, {reading: true}) : null;
    let canFollow;
    try {
      const data = await read();
      if (!current() || turn !== generation) return;
      box.replaceChildren(render(data, reload));
    } catch (error) {
      if (!current() || turn !== generation) return;
      box.replaceChildren(readProblem(`${title}を読み込めませんでした。`, error, reload));
    } finally {
      canFollow = follow?.();
    }
    const picked = canFollow && box.isConnected && locate(box, focus);
    if (picked || (focus && !locate && box.isConnected && !document.hidden && document.activeElement === before)) {
      // The whole list may be taller than the viewport. Return to the open entry itself.
      const heading = picked || box.querySelector(".pharmacy-selected")?.querySelector(".pharmacy-entry[open]")?.querySelector("summary");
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
  return patientReadDenied(error) || ["pharmacist_required", "not_qualified"].includes(error?.code);
}

// Reconnecting or lacking a write qualification can stop a save without revoking access to the source.
function reportWriteDenied(error) {
  if (["not_qualified", "pharmacist_required", "auth_required", "screen_changed"].includes(error?.code)) return false;
  return patientReadDenied(error) || error?.status === 404 || error?.code === "not_found";
}
// A visit can be removed independently of the patient screen. Watch only while a read
// is pending, and keep its cancellation separate from the owner of a submitted form.
function pharmacyPanelReads(panel, screenSignal) {
  const reads = panelReads();
  function begin() {
    const {signal, current} = reads.begin();
    const live = () => current() && !screenSignal?.aborted;
    async function get(route, params) {
      if (!live()) throw new DOMException("Panel changed", "AbortError");
      const {disconnect} = watchPanelRemoval(panel, () => {if (current()) reads.cancel();}, screenSignal);
      signal?.addEventListener("abort", disconnect, {once: true});
      try {return await patientApi(route, params, signal);}
      finally {
        signal?.removeEventListener("abort", disconnect);
        disconnect();
      }
    }
    return {get, current: live};
  }
  return {begin, cancel: reads.cancel, follow: reads.follow};
}
// Lazy patient sections outlive neither a selection nor a change of operator. Keep focus on the
// same summary when closing. A form with unsaved changes is kept until the page's leave guard runs.
function pharmacyReadPanel(patient, label, render, {current = () => true, initial = label, cancelReads = false,
  loading = label + "を読み込んでいます…", failure = label + "を読み込めませんでした。", className = "review-evidence"} = {}) {
  const summary = el("summary", initial);
  summary.style.minHeight = "var(--control)";
  const body = el("div", null, "pharmacy-evidence");
  const panel = el("details", null, className + " actor-restricted", summary, body);
  // A reference inside a still-current visit must deliver its parent's denial even after closing.
  const reads = pharmacyPanelReads(panel, cancelReads ? current.signal : null);
  const clear = () => {reads.cancel(); delete panel.resumeRead; body.replaceChildren();};
  panel.refreshActorRead = panel.refreshActor = () => {
    clear();
    summary.textContent = label;
    panel.open = false;
  };
  const reload = async () => {
    if (hasEditors(panel)) {
      for (const form of panel.querySelectorAll("form")) form.refreshDraftAvailability?.();
      if (!panel.open) return;
      // Opening a parent does not fire toggle on its already-open descendants.
      // Only panels that suspended a read have anything to resume.
      const pending = [];
      for (const child of [panel, ...body.querySelectorAll("details[open]")]) {
        if (child.resumeRead) pending.push(child.resumeRead());
      }
      return Promise.all(pending);
    }
    clear();
    if (!panel.open) return;
    const read = cancelReads ? reads.begin() : {current: reads.follow(), get: api};
    const same = careScopeGuard(), selected = hc.patient;
    const attached = () => read.current() && panel.isConnected && same() &&
      selected === hc.patient && scopeAllowsPatient(patient);
    const owned = () => attached() && current();
    const valid = () => panel.open && owned();
    summary.textContent = label;
    if (!valid()) return;
    const progress = el("p", loading, "hc-quiet", {role: "status"});
    body.append(progress);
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
    refresh.deferRead = retry => {
      if (!ownsWrite()) return;
      panel.resumeRead = () => {
        if (!valid()) return;
        delete panel.resumeRead;
        return retry();
      };
    };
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
        const data = await read.get(route, {...params, patient});
        if (data?.clinical_restricted) throw Object.assign(new Error(), {code: "forbidden"});
        if (!valid()) throw new Error(WRITE_GUARD_MOVED);
        return data;
      } catch (error) {
        // A collapsed panel can still own a draft and its pending read.
        // A denial retires that owner even while hidden, never a replacement.
        if (!refresh.onDenied(error) && valid() && error?.code === "version_conflict") {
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
    } finally {
      // A retired read must remove only its own progress message, never its successor.
      progress.remove();
    }
  };
  panel.ontoggle = reload;
  return panel;
}
