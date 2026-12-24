"use strict";
// Parts every pharmacy screen shares: the independent register read, a closed row that reads its evidence once opened,
// the opener of a patient's register section and the name of a prescription. Nothing here may call another pharmacy
// script, so the screens can use it without a loop.

// Opens the register of one patient at one section.
function pharmacyPatientOpen(patientId, section) {
  return () => setScreen("patients", {patient: patientId, tab: "edit", section});
}
// A prescription is named the way the office reads it: issue date and institution, never an internal number.
function pharmacyRxLabel(row, position = null) {
  const source = scopeAllowsPatient(row.patient_id) && row.institution !== null && (row.institution || "医療機関の登録なし");
  return [row.issued_on ? dayLabel(row.issued_on) : "処方日なし", source,
    position != null && `${position}行目`].filter(Boolean).join("・");
}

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
      result.replaceChildren(value || readProblem("表示後に記録が変わりました。最新の記録を読み直してください。", null, refresh));
    } catch (error) {
      if (turn !== now || !details.isConnected) return;
      status.textContent = "";
      result.replaceChildren(readProblem("元の記録を読み込めませんでした。", error, load));
    }
  };
  details.ontoggle = load;
  return details;
}
