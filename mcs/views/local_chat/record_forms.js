"use strict";
// Shared ledger fields and forms. The server owns validation, permissions and record versions.
let recordControlId = 0;

// Drafts live only on the editing controls. A different tab, patient or screen must not silently lose them.
const changedEditors = new Map(), changedField = new WeakMap();
const editorLeaveDecisions = new WeakMap();
const editorChanges = new WeakMap();
// A dialog can be visually closed before its close event resolves the choice. A batch must not
// send its next write during either part of the decision, even if the first receipt already arrived.
async function editorCanContinue(control) {
  const decision = editorLeaveDecisions.get(control);
  if (decision && await decision) return false;
  return control.isConnected && changedEditors.has(control);
}
// In-memory drafts survive tab switches, but not a page reload.
const pageDrafts = new Map();
const closedEditors = typeof MutationObserver === "undefined" ? null : new MutationObserver(() => {
  for (const control of changedEditors.keys()) if (!control.isConnected) trackEditor(control, false);
});
function hasEditors(root) {return changedEditors.size > 0 && editingControls(root).length > 0;}
function editorAwaitingResult(control) {
  return control.getAttribute("aria-busy") === "true" || control.dataset.awaitingResult === "true";
}
function editingControls(root) {
  for (const control of changedEditors.keys()) if (!control.isConnected) trackEditor(control, false);
  return [...changedEditors.keys()].filter(control => root?.contains?.(control));
}
function guardPageLeave(event) {
  if (pageDrafts.size || editingControls(document.body).length) {event.preventDefault(); event.returnValue = "";}
}
function syncUnloadGuard() {
  if (!globalThis.window?.addEventListener) return;
  if (changedEditors.size || pageDrafts.size) window.addEventListener("beforeunload", guardPageLeave);
  else window.removeEventListener("beforeunload", guardPageLeave);
}
function trackPageDraft(draft, dirty, label) {
  if (dirty) pageDrafts.set(draft, label);
  else pageDrafts.delete(draft);
  syncUnloadGuard();
}
function trackEditor(control, dirty, label) {
  if (dirty) {
    if (!changedEditors.size) closedEditors?.observe(document.body, {childList: true, subtree: true});
    editorChanges.set(control, (editorChanges.get(control) || 0) + 1);
    changedEditors.set(control, label);
  }
  else changedEditors.delete(control);
  if (!changedEditors.size) closedEditors?.disconnect();
  syncUnloadGuard();
}
function revealEditorField(input) {
  for (let parent = input.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === "DETAILS") parent.open = true;
    if (parent.matches(".tabbed-panel")) parent.reveal?.();
    // A part that hides its own fields (a closed rp detail row) opens itself.
    parent.revealField?.();
  }
}
function focusChangedEditor(controls) {
  const first = controls.find(control => control.isConnected);
  if (!first || first.closest("[inert]")) return;
  const target = changedField.get(first) || first;
  revealEditorField(target);
  first.closest(".hc-adder")?.reveal?.();
  const row = first.closest(".hc-form-row");
  if (row?.hidden) row.previousElementSibling.querySelector(".hc-toggle").click();
  target.focus();
}
function discardEditorDrafts(controls) {
  // Keep the owner, the unload guard and the form intact until every deletion has been acknowledged.
  const discarded = new Set(controls);
  for (const control of controls) {
    for (const nested of control.querySelectorAll?.('[data-draft-bound="true"]') || []) discarded.add(nested);
    for (const nested of control.detachedDrafts?.() || []) discarded.add(nested);
  }
  const pending = [];
  for (const editor of discarded) {
    const clearing = clearEditorDraft(editor, {leaving: true});
    if (clearing !== undefined) pending.push(clearing);
  }
  return pending.length ? Promise.allSettled(pending).then(results =>
    results.every(result => result.status === "fulfilled" && result.value === true)) : null;
}
async function leaveEditors(root, proceed, {closing = false, reloading = false, current = () => true,
  also = null, rechecksEditors = false, locking = false} = {}) {
  // A draft that saves by itself is in the ledger before anything is called unsaved.
  const settling = settleDrafts(root, () => null);
  if (settling) await settling;
  if (!current()) return false;
  const controls = editingControls(root);
  if (also) controls.push(...editingControls(also));
  // Refreshing one record keeps drafts owned by other screens.
  const drafts = (reloading || locking) && root === document.body ? [...pageDrafts] : [];
  if (!controls.length && !drafts.length) return current() && proceed();
  // The choice covers these edits only. Typing and undoing a change is still a new edit.
  const before = new Map(controls.map(control => [control, editorChanges.get(control)]));
  const sameInput = () => root.isConnected && current() &&
    controls.every(control => editorChanges.get(control) === before.get(control)) &&
    (!also || editingControls(also).every(control => before.has(control)));
  const added = () => editingControls(root).some(control => !before.has(control));
  // Keep the current operator and patient until every late editor
  // has been reviewed. A canceled second decision must not retire the original owner.
  const reviewAdded = () => rechecksEditors &&
    leaveEditors(root, proceed, {closing, reloading, current, also, rechecksEditors});
  const waiting = controls.filter(editorAwaitingResult).length + drafts.filter(([draft]) => draft.pending).length;
  // The same editor can hold both a submitted value and newer, unsent input.
  const unsaved = controls.length + drafts.length - waiting +
    controls.filter(control => editorAwaitingResult(control) && control.dataset.editedAfterSend === "true").length;
  const active = waiting > 0;
  const needsCheck = controls.some(control => control.dataset.awaitingResult === "true");
  const labels = [...new Set([...controls.map(control => changedEditors.get(control)), ...drafts.map(([, label]) => label)])];
  const fields = [[active ? "対象" : "入力中", labels.join("、")]];
  if (waiting) fields.push(["結果待ち", `${waiting}か所`]);
  if (unsaved) fields.push(["未保存", `${unsaved}か所`]);
  const leaveReviews = controls.map(control => control.leaveReview?.()).filter(Boolean);
  for (const review of leaveReviews) fields.push(...review.fields || []);
  shell.openList(false);
  const review = reviewAction({
    title: locking ? "職員を切り替えますか" : needsCheck ? "保存結果が未確認です" :
      active ? "保存結果を確認しています" : "未保存の入力があります",
    fields,
    description: locking ? "このブラウザの各タブをロックします。未保存の入力は失われます。送信済みの内容は取り消せません。" :
      active ? "送信済みの内容は取り消せません。" + (unsaved ? "未保存の入力は失われます。" : "") +
        (needsCheck ? "画面を離れるとここで結果を確認できなくなります。" : "") + "結果を確認するには「戻る」を押してください。" :
      reloading ? "更新すると、ここでの入力は失われます。入力を残すには「戻る」を押してください。" :
        "このまま閉じると入力中の内容は失われます。入力を残すには「戻る」を押してください。",
    accept: locking ? "入力を閉じてロック" : active ? "結果を待たずに閉じる" :
      reloading ? "入力を破棄して更新" : closing ? "入力を破棄して閉じる" : "入力を破棄して移動",
    controls: leaveReviews.flatMap(review => review.controls || []),
  });
  for (const control of controls) editorLeaveDecisions.set(control, review);
  const earlier = controls.map(control => [control, changedEditors.get(control)]);
  try {
    if (!await review) {
      if (!leaveReviews.some(review => review.activate?.()) &&
          !leaveReviews.some(review => review.fallback?.())) focusChangedEditor(controls);
      return false;
    }
    // The unlock belongs to this session. End it immediately, even when the draft store is offline.
    if (locking) return current() && proceed();
    if (!sameInput()) return false;
    if (added()) return reviewAdded();
    const pending = discardEditorDrafts(controls);
    if (pending) {
      const cleared = await pending;
      if (!sameInput()) return false;
      if (!cleared) {
        focusChangedEditor(controls);
        fail(new Error("一時保存の破棄を確認できませんでした。入力を残したまま移動を止めました。"));
        return false;
      }
      if (added()) return reviewAdded();
    }
  } finally {
    for (const control of controls) if (editorLeaveDecisions.get(control) === review) editorLeaveDecisions.delete(control);
  }
  for (const control of controls) trackEditor(control, false);
  for (const [draft] of drafts) trackPageDraft(draft, false);
  try {return await proceed();}
  catch (error) {
    // A failed reload may have kept the original form. Its draft still needs protection.
    for (const [control, label] of earlier) if (control.isConnected && label) trackEditor(control, true, label);
    for (const [draft, label] of drafts) trackPageDraft(draft, true, label);
    throw error;
  }
}

// Re-evaluate role-specific actions in place when a different operator is selected. Server checks remain authoritative.
function restrictToActor(control, allowed) {
  control.classList.add("actor-restricted");
  control.refreshActor = () => {control.hidden = !allowed();};
  control.refreshActor();
  return control;
}

// Long enough to leave a sentence alone while it is typed; leaving a field saves at once.
const RECORD_SAVE_DELAY = 1500;
// Parts that save by themselves finish their pending save before a screen asks about unsaved input.
// With nothing pending the screen moves on in the same turn, as it does without such a part.
// A save that gets no answer does not hold the screen: after the wait, the part is still marked as saving and the
// usual question about unsaved input takes over.
const DRAFT_SETTLE_WAIT = 3000;
function settleDrafts(root, proceed) {
  const pending = [...(root?.querySelectorAll?.('[data-autosave="true"]') || [])].filter(part => part.needsSave?.());
  if (!pending.length) return proceed();
  const waited = new Promise(resolve => setTimeout(resolve, DRAFT_SETTLE_WAIT));
  return Promise.race([Promise.all(pending.map(part => part.saveNow())), waited]).then(proceed);
}
// Compare with this form's own starting values. Adding and removing an empty contact is not an edit.

function guardForm(form, label, onChange = null) {
  const inputs = () => [form, ...(form.detachedDrafts?.() || [])]
    .flatMap(part => [...part.querySelectorAll("input, select, textarea")]);
  const value = input => input.type === "checkbox" || input.type === "radio" ? input.checked : input.value;
  const initial = new WeakMap();
  const reset = () => {
    for (const input of inputs()) initial.set(input, value(input));
    clearEditorDraft(form);
    changedField.delete(form);
    trackEditor(form, false);
    delete form.dataset.unsaved;
  };
  const compare = () => {
    // Partial numbers and dates can have visible input while the DOM still reports an empty value.
    const changed = inputs().filter(input => input.validity?.badInput ||
      (initial.has(input) ? initial.get(input) !== value(input) : value(input)));
    const first = changed.find(input => form.contains(input) && !input.disabled && !input.closest("[hidden]")) ||
      (changed.length ? changed.find(input => form.contains(input)) || form.detachedFocus || form : null);
    trackEditor(form, Boolean(first), label);
    onChange?.(Boolean(first));
    if (first) {
      changedField.set(form, first);
      form.dataset.unsaved = "true";
    } else {
      changedField.delete(form);
      delete form.dataset.unsaved;
    }
  };
  // Newly fetched choices start with their displayed defaults. Preserve earlier edits in the rest of this form.
  reset.compare = compare;
  reset.captureAdded = () => {
    for (const input of inputs()) if (!initial.has(input)) initial.set(input, value(input));
    compare();
  };
  // A form may save in stages. Only acknowledge the submitted values in the part that succeeded.
  reset.captureSubmitted = () => {
    const submitted = inputs().map(input => [input, value(input)]);
    return (part = form) => {
      for (const [input, sent] of submitted) if (part.contains(input)) initial.set(input, sent);
      compare();
      if (!form.dataset.unsaved) clearEditorDraft(form);
    };
  };
  reset();
  form.addEventListener("input", compare);
  form.addEventListener("change", compare);
  return reset;
}

// A successful write can change a list while another row is being edited.
// Keep it mounted, disclose the stale list, and offer a guarded re-read. ``notice`` replaces the advice to save when
// the draft can no longer be saved as it is.
function preserveEditors(box, reload, name, failed = false, notice = null) {
  if (!hasEditors(box)) return false;
  const keep = el("div", null, "draft-refresh", {role: "status"});
  keep.problemLabel = el("p", notice || `${name}の${failed ? "最新の記録を読み込めませんでした" : "再表示を保留しています"}。入力を保存するか、破棄して表示を更新してください。`);
  keep.append(keep.problemLabel);
  const read = el("button", `${name}の表示を更新する`, "button", {type: "button"});
  // Reading again removes this notice, and the button that was pressed with it.
  read.onclick = async () => {
    const resume = holdReadPlace(keep);
    try {await leaveEditors(box, reload, {reloading: true});} catch (error) {fail(error);}
    resume();
  };
  keep.append(read);
  box.querySelector(":scope > .draft-refresh")?.remove();
  box.prepend(keep);
  return true;
}
// Directory lookups ignore case, width, kana type and spacing, matching the register search.
const directoryKey = text => String(text || "").normalize("NFKC").toLowerCase().replace(/\s+/g, "")
  .replace(/[ぁ-ゖ]/g, c => String.fromCharCode(c.charCodeAt(0) + 0x60));

// An IME can commit text without a final non-composing input event.
function bindDirectorySearch(search, filter) {
  let composing = false;
  search.addEventListener("compositionstart", () => {composing = true;});
  search.addEventListener("compositionend", () => {composing = false; filter();});
  search.oninput = event => {if (!composing && !event?.isComposing) filter();};
  return () => composing;
}

// Staff and organizations share the same local search. Never hide a draft when the filter changes.
function directoryResults(search, filters, rows, {label, unit, sync, reveal}) {
  const count = el("p", null, "hc-quiet", {role: "status"});
  const reset = el("button", "検索条件をリセット", "text-button", {type: "button"});
  const update = () => {
    const key = directoryKey(search.value);
    let shown = 0, editing = 0, extra = false;
    for (const row of rows) {
      const match = row.key.includes(key) && row.matches();
      const draft = !match && hasEditors(row.card);
      row.card.hidden = !match && !draft && row.card !== reveal;
      if (!row.card.hidden) shown++;
      if (draft) editing++;
      else if (!match && row.card === reveal) extra = true;
    }
    const changed = filters.filter(([field, initial]) => field.value !== initial);
    reset.hidden = !search.value && !changed.length && !extra;
    const active = changed.map(([field]) => [...field.options].find(option => option.value === field.value)?.textContent);
    const summary = shown ? `${shown} / ${rows.length}${unit}を表示` :
      rows.length ? `条件に合う${label}は0${unit}です。` : `${label}はまだ登録されていません。`;
    const kept = [editing && `編集中の${editing}${unit}`, extra && `条件外の${label}1${unit}`].filter(Boolean);
    count.textContent = [...active, summary].join("　") + (kept.length ? `（${kept.join("・")}を含む）` : "");
    sync?.();
  };
  const filter = () => {reveal = null; update();};
  bindDirectorySearch(search, filter);
  for (const [field] of filters) field.onchange = filter;
  reset.onclick = () => {
    search.value = "";
    for (const [field, initial] of filters) field.value = initial;
    filter();
    search.focus();
  };
  update();
  return el("div", null, "directory-results", count, reset);
}

// One selected task for this record. Switching with an unsaved editor uses the same guard as leaving the page.
function recordTasks(content, owner, kind, panels, initial, reload) {
  const nav = el("div", null, `record-subnav ${kind}-nav`, {role: "group", "aria-label": `${owner}の操作`});
  const panel = el("section", null, `${kind}-panel`);
  let active = "";
  const buttons = new Map();
  const show = key => {
    if (active === key) return;
    active = key;
    for (const [name, button] of buttons) button.setAttribute("aria-pressed", String(name === key));
    const [name, make] = panels.get(key);
    panel.setAttribute("aria-label", `${owner}の${name}`);
    // A superseded read can release its own selection before an editor opens.
    const task = make(() => reload(key), () => {
      if (panel.firstChild !== task || hasEditors(panel)) return;
      active = "";
      buttons.get(key).setAttribute("aria-pressed", "false");
      panel.removeAttribute("aria-label");
      panel.replaceChildren();
    });
    panel.replaceChildren(task);
  };
  for (const [key, [label]] of panels) {
    const button = el("button", label, "button", {type: "button",
      onclick: () => active !== key && leaveEditors(panel, () => show(key)).catch(fail)});
    nav.append(button); buttons.set(key, button);
  }
  content.append(nav, panel);
  show(panels.has(initial) ? initial : panels.keys().next().value);
  return buttons;
}

const RECORD_NAMES = {patient: "患者情報", keyperson: "キーパーソン", condition: "病名", allergy: "アレルギー", visit: "訪問",
  organization: "関係機関", "organization-contact": "機関の担当者",
  "patient-preferences": "患者の都合", "external-visit": "他の事業所の訪問", "external-visit.accompany": "往診同行",
  absence: "不在期間", meeting: "会議", series: "繰り返しの訪問", facility: "施設", "facility-contact": "施設の連絡先",
  staff: "職員", "staff-event": "職員の予定", "office-calendar": "休業日・祝日", "received-document": "受け取った文書",
  communication: "伝達の記録", "communication-confirmation": "相手の確認", tag: "患者のタグ"};


// Keep the add form mounted when a list changes. Never turn a failed read into a claim of no records.
function patientRecordSection(patient, current, {key, title, label, render, makeForm, refreshGroups = null, notify = null, rows = state => state, limit = null, sync = null}) {
  let request = 0, state = patient[key];
  const body = el("div", null, "hc-section-body");
  const reload = async () => {
    const turn = ++request;
    notify?.(body, null);
    const fresh = await api("hc/patient", {patient: patient.patient_id}).catch(() => null);
    if (turn !== request || !current()) return;
    state = fresh?.patient?.[key];
    if (fresh?.patient) sync?.(patient, fresh.patient);
    notify?.(body, state ?? undefined, fresh?.patient);
    if (!draw() || hasEditors(add.area)) return;
    const target = body.closest(".card")?.querySelector("h3");
    if (target) {target.tabIndex = -1; target.focus();}
  };
  const add = sectionAdder(label, saved => makeForm(saved, () => state, reload), reload);
  const draw = () => {
    const available = Array.isArray(rows(state));
    add.button.disabled = !available || Boolean(limit?.(state));
    add.area.inert = !available;
    const problem = () => readProblem(`${title}の記録を読み込めませんでした。`, null, reload);
    if (hasEditors(body)) {
      if (refreshGroups) refreshGroups(body, patient, available ? state : null, reload, problem);
      else preserveEditors(body, reload, title);
      return false;
    }
    body.replaceChildren(...(available ? render(patient, state, reload) : [problem()]));
    return true;
  };
  draw();
  return card(title, [add.area, body], {wide: true, actions: [add.button]});
}

function requiredField(input, required) {
  if (!input) return;
  const label = input.closest(".hc-field")?.firstChild;
  if (!label) return;
  label.textContent = label.textContent.replace(/（必須）$/, "") + (required ? "（必須）" : "");
  input.setAttribute("aria-required", String(Boolean(required)));
}

function carePeriodNeedsReview(patient) {
  return !patient.care_started_on && Boolean(patient.first_visit_on && patient.care_ended_on &&
    patient.first_visit_on > patient.care_ended_on);
}

function setFormRequirements(form, kind, keypersons, current = () => null) {
  const input = key => form.querySelector(`[name="${key}"]`);
  if (kind === "patient") {
    const contact = input("preferred_contact");
    if (!contact) return;
    const birth = input("birth_date");
    if (birth) {
      const years = el("span", "", "field-age", {role: "status"});
      birth.parentNode.firstChild.append(years);
      const refreshAge = () => {
        const value = birth.value ? age(birth.value) : null;
        years.textContent = value != null && value >= 0 ? `（${value}歳）` : "";
      };
      birth.addEventListener("input", refreshAge);
      refreshAge();
    }
    const first = current()?.first_visit_on, start = input("care_started_on"), end = input("care_ended_on");
    if (first && start) {
      const hint = el("span", "", "field-age", {role: "status"});
      start.parentNode.firstChild.append(hint);
      const explain = () => {
        const period = {first_visit_on: first, care_started_on: start.value, care_ended_on: end?.value};
        hint.textContent = carePeriodNeedsReview(period) ? `（要確認　初回の訪問日 ${longDay(first)} は終了日より後です）` :
          `（空欄なら初回の訪問日 ${longDay(first)}）`;
      };
      start.addEventListener("input", explain);
      end?.addEventListener("input", explain);
      explain();
    }
    const sync = () => {
      requiredField(input("phone"), contact.value === "patient" && !current()?.awaiting_phone);
      requiredField(input("contact_phone"), ["facility", "other"].includes(contact.value));
      keypersons?.prefer(contact.value === "keyperson");
    };
    contact.addEventListener("change", sync); sync();
    return sync;
  } else if (kind === "visit") {
    const status = input("status"), type = input("kind");
    if (!status || !type) return;
    const sync = () => {
      requiredField(input("staff_id"), status.value === "done");
      // Keep the recorded state readable. Changing any completed visit needs the original qualification too.
      const source = current(), locked = source?.status === "done" && !canChangeDoneVisit(source.kind);
      const mayComplete = canChangeDoneVisit(type.value);
      for (const option of status.children) {
        option.hidden = option.disabled = option.value !== status.value && (locked || option.value === "done" && !mayComplete);
      }
    };
    status.classList.add("actor-restricted");
    status.refreshActor = sync;
    // Changing the kind can lock just this option without changing the draft's fields.
    status.draftDynamicOption = [...status.children].find(option => option.value === "done");
    type.addEventListener("change", sync);
    status.addEventListener("change", sync); sync();
    return sync;
  }
}

// When a done visit actually started and ended (homecare_visits.ACTUAL_FIELDS). They belong to the visit itself:
// the visit form and the pharmacy visit record edit them through visit.update, and a round's completion sends them
// with its visits (schedule.js roundActualEditor); none keeps a copy of its own.
const VISIT_ACTUAL_SPEC = [["actual_start_time", "実際の開始", "time"], ["actual_end_time", "実際の終了", "time"],
  ["actual_end_next_day", "終了は翌日", "checkbox", false]];
function visitActualGroup(fields) {
  const set = el("fieldset", null, "hc-group visit-actual", el("legend", "実際の時刻"));
  set.append(el("div", null, "hc-group-fields visit-actual-fields", ...fields),
    el("p", "予定の時刻は変わりません。日付をまたいで終わったときは「終了は翌日」に印を付けます。", "hc-quiet"));
  // Clearing an overnight end leaves a start-only visit. Never infer the next day
  // from a newly entered end: the operator still has to confirm that explicitly.
  const end = set.querySelector('[name="actual_end_time"]');
  end.addEventListener("change", () => {
    if (!end.value && !end.validity?.badInput) set.querySelector('[name="actual_end_next_day"]').checked = false;
  });
  return set;
}
// As sent: an empty time is not recorded, and the mark exists only with an end (or is kept, to be refused, without one).
function visitActualValues(values) {
  const end = values.actual_end_time || null, mark = Boolean(values.actual_end_next_day);
  return {actual_start_time: values.actual_start_time || null, actual_end_time: end, actual_end_next_day: end || mark ? Number(mark) : null};
}
function visitActualRead(root) {
  const input = name => root?.querySelector(`[name="${name}"]`);
  return visitActualValues({actual_start_time: input("actual_start_time")?.value, actual_end_time: input("actual_end_time")?.value,
    actual_end_next_day: input("actual_end_next_day")?.checked});
}
// The server's rule, checked before sending: an end needs its start and comes after it, or before it on the next day.
function visitActualProblems(values, root = null) {
  // A partially entered time and a deliberate clear both read as "". Check the controls before testing the pair.
  const partial = VISIT_ACTUAL_SPEC.filter(([key]) => root?.querySelector(`[name="${key}"]`)?.validity?.badInput);
  if (partial.length) return partial.map(([key]) => key);
  const {actual_start_time: start, actual_end_time: end, actual_end_next_day: mark} = values;
  if (!end) return mark ? ["actual_end_next_day"] : [];
  if (!start) return ["actual_end_time"];
  return (mark ? end >= start : end <= start) ? ["actual_end_time"] : [];
}
function visitActualIssue(key, values, input) {
  if (input?.validity?.badInput) return `${key === "actual_start_time" ? "実際の開始" : "実際の終了"}の時と分を両方入力するか、時刻をすべて消してください。`;
  if (key === "actual_end_next_day") return "「終了は翌日」は、実際の終了を入れたときに付けてください。";
  if (key === "actual_start_time") return "実際の開始の時刻を確かめてください。";
  if (!values.actual_start_time) return "実際の終了を入れるときは、実際の開始も入れてください。";
  return values.actual_end_next_day ? "「終了は翌日」のときは、終了を開始より前の時刻にしてください。" :
    "終了が開始と同じか前になっています。日付をまたいで終わったときは「終了は翌日」に印を付けてください。";
}
// Shown only when entered: 「実際 23:40〜翌 00:25」, or 「実際 23:40〜（終了は未入力）」 with the start alone.
function visitActualText(visit) {
  if (!visit?.actual_start_time) return "";
  const end = visit.actual_end_time ? `${visit.actual_end_next_day ? "翌 " : ""}${visit.actual_end_time}` : "（終了は未入力）";
  return `実際 ${visit.actual_start_time}〜${end}`;
}
// A selected operator and a signed-in session are separate checks (homecare_api.launch_level).
function canWriteNonclinical() {
  return !hc.readOnly && hc.meta?.write_level !== "read_only";
}
function canConfirmClinical() {
  return !hc.readOnly && hc.meta?.write_level === "clinical_confirm";
}
// A change that asks for one of these qualifications needs a signed-in session as well.
function canWriteQualified(needed) {
  if (!needed?.length) return canWriteNonclinical();
  const staff = hc.staff.find(row => row.staff_id === hc.actor);
  return canConfirmClinical() && Boolean(staff?.active && staff.qualifications?.some(code => needed.includes(code)));
}
// A stored visit keeps its clinical requirements after its module is disabled (homecare_visits._require_clinical).
function canChangeDoneVisit(kind, performer = null) {
  const needed = hc.meta?.done_requires?.[kind] ?? hc.meta?.known_done_requires?.[kind];
  return canWriteQualified(needed) && (!performer || !needed?.length ||
    Boolean(performer.qualifications?.some(code => needed.includes(code))));
}
function sameVisitActual(visit, values) {
  const held = visitActualValues(visit || {});
  return Object.keys(held).every(key => held[key] === values[key]);
}

// Use the field definitions for labels and links. Server field names never become selectors.
// Match the staff register: empty is optional, whitespace alone is not an identifier.
function staffLoginIssue(value) {
  const login = value.trim(), length = [...login].length;
  return value && (length < 3 || length > 254 || login.includes(" ")) ?
    "Tailscale のログイン名は空白を入れずに3〜254文字で入力してください。" : "";
}
// The server names only the field. A filled-in end of a period is refused for its order, its length or the date itself;
// ``data-limit`` is the longest period in words, where there is one.
function periodEndIssue(input, label) {
  const start = input.closest("form").querySelector('[name="valid_from"]')?.value;
  if (input.value && start && input.value < start) return `${label}は、開始と同じ日か、それより後の日付を選んでください。`;
  return input.value && input.dataset.limit ? `${label}は、開始の日を含めて${input.dataset.limit}までの日付を選んでください。` :
    `${label}の年・月・日を確かめてください。`;
}
function recordIssueText(error, key, input, label) {
  if (error.code === "event_crosses_midnight") return error.message;
  if (error.code !== "invalid_fields") return error.message || "入力を確認してください。";
  if (key.startsWith("actual_")) return visitActualIssue(key, visitActualRead(input.closest("form")), input);
  if (key === "preferred_contact") return HC_ERRORS.keyperson_required;
  if (key === "phone" || key === "contact_phone") {
    if (!input.value?.trim()) return `${label}を入力してください。`;
    return `${label}は数字を含む20文字以内で入力してください。記号は + - ( ) と空白が使えます。`;
  }
  if (key === "postal_code") return "郵便番号は7桁の数字で入力してください。ハイフンも使えます。";
  if (key === "birth_date" && input.value) return `${label}は1900年1月1日から今日までの日付を入力してください。`;
  // Over the length limit is the other refusal; a name or cause within it is already registered.
  const registered = input.value?.trim() && input.value.trim().length <= (input.maxLength > 0 ? input.maxLength : 100);
  if (key === "cause" && input.id?.startsWith("hc-allergy-") && registered) return "同じ原因の記録がすでにあります。登録済みの記録を編集してください。";
  if (key === "name" && input.id?.startsWith("hc-condition-") && registered) {
    return "同じ病名が登録済みか、既往歴にあります。既往歴の病名は「現在の病名に戻す」で戻せます。";
  }
  if (key === "name" && input.id?.startsWith("hc-tag-") && registered) return "同じ名前のタグがすでにあります。";
  if (key === "tailscale_login") return staffLoginIssue(input.value) ||
    "Tailscale のログイン名がほかの職員に登録されていないか確認してください。";
  // Another kind is refused while the meeting has, or may have, the items of the kind it was entered for (``data-held``).
  if (key === "kind" && input.id?.startsWith("hc-meeting-") && input.value) {
    return input.dataset.held && input.value !== input.dataset.held ?
      "種類別の項目が記録されているか、項目を読み込めないため、会議の種類は変更できません。" :
      "この種類は現在選べません。画面を更新してください。";
  }
  if (key === "staff_id") return "担当する職員を選んでください。";
  if (key === "facility_id" && input.id?.startsWith("hc-organization-")) return "この施設は登録済みか、参照できません。機関の一覧を更新してください。";
  if (key === "staff_ids") return "出席する職員が現在も選べるか確かめてください。";
  // A whole date is refused for its order: against the start or, without one, the first visit. A date field can also hold
  // a year of five or six digits, which the server refuses as a date; that falls through to the wording for dates.
  if (key === "care_ended_on" && input.type === "date" && /^\d{4}-\d\d-\d\d$/.test(input.value)) {
    return `${label}は${input.closest("form").querySelector('[name="care_started_on"]')?.value ? "開始日" : "初回の訪問日"}以降の日付を選んでください。`;
  }
  if (input.type === "date" && ["end_date", "ended_on"].includes(key)) return `${label}は開始日以降の日付を選んでください。`;
  if (input.type === "date" && !input.value && !input.validity?.badInput) return `${label}を入力してください。`;
  if (key === "valid_until") return periodEndIssue(input, label);
  if (input.type === "date") return `${label}の年・月・日を確かめてください。`;
  if (input.type === "time") return `${label}の時刻と、開始・終了の順を確かめてください。`;
  if (input.tagName.toLowerCase() === "select") return `${label}を選んでください。`;
  return !input.value?.trim() ? `${label}を入力してください。` : `${label}の長さと内容を確かめてください。`;
}

function formProblems(form, jump = null) {
  const summary = el("div", null, "form-problems", {tabIndex: -1, role: "group"});
  summary.hidden = true;
  const heading = el("strong"), list = el("ul");
  summary.append(heading, list);
  let headingText;
  const marked = new Map();
  if (jump) jump.onclick = () => marked.values().next().value?.link.click();
  function count() {
    summary.hidden = !marked.size;
    heading.textContent = `${headingText}（${marked.size}か所）`;
    summary.setAttribute("aria-label", heading.textContent);
    if (jump) {
      jump.hidden = !marked.size;
      jump.textContent = `入力エラー ${marked.size}か所`;
      jump.setAttribute("aria-label", jump.textContent + "。先頭の項目に移動");
    }
  }
  function unmark(input) {
    if (!marked.has(input)) return;
    const {box, item, message} = marked.get(input);
    box.classList.remove("invalid"); input.removeAttribute("aria-invalid");
    // Other descriptions may have appeared or disappeared since validation.
    const other = (input.getAttribute("aria-describedby") || "").split(/[ \t\n\f\r]+/).filter(id => id && id !== message.id);
    if (other.length) input.setAttribute("aria-describedby", other.join(" "));
    else input.removeAttribute("aria-describedby");
    item.remove(); message.remove(); marked.delete(input); count();
  }
  function clear() {
    for (const input of marked.keys()) unmark(input);
  }
  form.addEventListener("input", event => {
    const {type, name} = event.target;
    unmark(event.target);
    // A radio group is one answer: the mark sits on whichever button was refused, not on the one chosen now.
    if (type === "radio") {
      for (const input of marked.keys()) if (input.type === "radio" && input.name === name) unmark(input);
    }
    // A corrected start or next-day mark may resolve an error shown on the end field.
    const group = event.target.closest?.(".visit-actual");
    if (group || (event.target.name === "status" && event.target.value !== "done")) {
      const invalid = group && visitActualProblems(visitActualRead(group), group);
      for (const input of marked.keys()) {
        const actual = input.closest(".visit-actual");
        if (actual && (!group || (actual === group && !invalid.includes(input.name)))) unmark(input);
      }
    }
    // A corrected start date can resolve an order error shown on the paired end date.
    if (name === "starts_on" && !event.target.validity?.badInput) {
      const end = (event.target.closest?.("fieldset") || form).querySelector('[name="ends_on"]');
      if (end && !end.validity?.badInput && (!event.target.value || !end.value || !(end.value < event.target.value))) {
        unmark(end);
      }
    }
    // Changing the preferred contact or choosing an all-day event can remove other requirements.
    if (event.target.name === "preferred_contact" || event.target.name === "all_day") {
      for (const input of marked.keys()) {
        if (["phone", "contact_phone", "kp-phone", "start_time", "end_time"].includes(input.name) && !input.value) unmark(input);
      }
    }
    // Which of these an order needs, and how long its period may be, follow the kind (received_documents.js). A date
    // typed halfway and an end before its start are wrong for every kind.
    if (event.target.name === "kind") {
      const start = form.querySelector('[name="valid_from"]')?.value;
      for (const input of marked.keys()) {
        const {name: field, value, validity} = input;
        if (field === "physician_name" || ["issued_on", "valid_from", "valid_until"].includes(field) && !value && !validity?.badInput ||
            field === "valid_until" && value && !(value < start)) unmark(input);
      }
    }
  });
  function show(problems, {focus = true, jump: open, label = "入力を確認してください"} = {}) {
    clear();
    if (!problems.length) return false;
    headingText = label;
    for (const problem of problems) {
      const {input, text, prefix = "", focusWhenDisabled} = problem;
      // One field can fail more than one rule. Keep every explanation under
      // one target so fixing it leaves neither a stale link nor an orphaned hint.
      const existing = marked.get(input);
      if (existing) {
        existing.message.textContent += " " + text;
        existing.link.textContent += " " + text;
        continue;
      }
      const box = input.closest(".hc-field") || input.parentNode;
      const message = el("span", text, "field-problem"), original = input.getAttribute("aria-describedby");
      const id = `hc-issue-${++recordControlId}`;
      message.id = id;
      input.setAttribute("aria-invalid", "true");
      input.setAttribute("aria-describedby", [original, id].filter(Boolean).join(" "));
      box.classList.add("invalid"); box.append(message);
      const panel = input.closest(".tabbed-panel");
      const tab = panel && form.contains(panel) && panel.getAttribute("aria-labelledby");
      const section = tab && document.getElementById(tab)?.textContent;
      const link = el("button", (section ? `${section}　` : "") + prefix + text, "text-button", {type: "button"});
      link.onclick = () => {
        if (open) return open(problem, link);
        const target = input.disabled && focusWhenDisabled ? focusWhenDisabled : input;
        revealEditorField(target);
        target.focus({preventScroll: true});
        target.scrollIntoView({block: "center"});
      };
      const item = el("li", null, "", link);
      list.append(item); marked.set(input, {box, item, message, link});
    }
    count();
    if (focus) {summary.focus({preventScroll: true}); summary.scrollIntoView({block: "start"});}
    return true;
  }
  return {summary, clear, unmark, show, linkFor: input => marked.get(input)?.link,
    messageFor: input => marked.get(input)?.message};
}

function recordProblems(form, spec, error, keypersons) {
  const row = keypersons?.row(error.batchIndex);
  if (error.batchIndex && !row) return [];
  const problems = [];
  for (const [key, title] of (row ? KEYPERSON_FORM : spec)) {
    if (!error.fields?.includes(key)) continue;
    const field = (row || form).querySelector(`[name="${row ? "kp-" : ""}${key}"]`);
    const input = field?.tagName.toLowerCase() === "fieldset" ? field.querySelector("input") : field;
    if (!input || input.disabled) continue;
    const label = title.replace(/（必須）$/, "");
    const text = recordIssueText(error, key, input, label);
    problems.push({input, text, prefix: row ? `キーパーソン${error.batchIndex}番　` : ""});
  }
  return problems;
}

const RECORD_CHECKS = {weekdays: "weekday", "keyperson-roles": "keyperson-role", qualifications: "qualification", attendees: "attendee"};
function recordCheckOptions(type, held) {
  if (type === "weekdays") return WEEKDAY_LABELS.map((day, i) => [String(i), day + "曜"]);
  if (type === "keyperson-roles") return Object.entries(KEYPERSON_ROLES);
  if (type === "attendees") {
    const members = hc.staff.filter(person => person.active || held.includes(person.staff_id));
    const choices = members.map(person => [person.staff_id, staffOptionLabel(person)]);
    for (const id of held) {
      if (!members.some(person => person.staff_id === id)) choices.push([id, `職員ID ${id}（登録済み）`]);
    }
    return choices;
  }
  const codes = new Set([...Object.keys(hc.meta.qualifications), ...held]);
  return [...codes].map(code => [code, qualificationLabel(code)]);
}

function staffLabel(id) {
  const person = hc.staff.find(staff => staff.staff_id === id);
  return person ? staffOptionLabel(person) : id ? `職員ID ${id}` : "担当未定";
}
function hasSameStaffName(person) {
  return hc.staff.some(other => other.staff_id !== person.staff_id && other.name === person.name);
}
function staffOptionLabel(person) {
  return person.name + (hasSameStaffName(person) ? `（職員ID ${person.staff_id}）` : "") + (person.active ? "" : "（非稼働）");
}

// The server's half_width_number: a number typed in full width, with a Japanese dash, as ASCII.
function halfWidthNumber(value) {
  return value.normalize("NFKC").replace(/[\u2010-\u2015\u2212\u30fc]/g, "-");
}
function field([key, label, type, option], value, form) {
  if (Object.hasOwn(RECORD_CHECKS, type)) {
    const set = el("fieldset", null, "hc-field hc-checks");
    const held = type === "weekdays" ? (value || "").split(",") : value || [];
    set.name = key; set.append(el("legend", label));
    for (const [code, text] of recordCheckOptions(type, held)) {
      const box = el("input");
      box.type = "checkbox"; box.name = RECORD_CHECKS[type]; box.value = String(code); box.checked = held.includes(code);
      set.append(el("label", null, "", box, el("span", text)));
    }
    return set;
  }
  const wrap = el("label", null, "hc-field"), id = `hc-${form}-${key}-${++recordControlId}`;
  wrap.append(el("span", label, "", {id: `${id}-label`}));
  let input;
  if (type === "staff") {
    input = el("select"); input.append(el("option", "未定")); input.firstChild.value = "";
    for (const person of hc.staff.filter(s => s.active || s.staff_id === value)) {
      input.append(el("option", staffOptionLabel(person), "", {value: String(person.staff_id)}));
    }
    if (value != null && !hc.staff.some(person => person.staff_id === value)) {
      input.append(el("option", `職員 ${value}（現在の担当）`, "", {value: String(value)}));
    }
    input.value = value == null ? "" : String(value);
  } else if (type === "select" || type === "organization") {
    input = el("select");
    // An object lists number-like keys first, whatever order it was written in. The blank choice still leads the record ids.
    const choices = Object.entries(option).sort(([a], [b]) => Boolean(a) - Boolean(b));
    for (const [choice, text] of choices) {const node = el("option", text); node.value = choice; input.append(node);}
    if (value != null) input.value = String(value);
  } else if (type === "textarea") {input = el("textarea"); input.value = value ?? "";}
  else if (type === "checkbox") {input = el("input"); input.type = "checkbox"; input.checked = value == null ? option : Boolean(value); wrap.classList.add("hc-check");}
  else {input = el("input"); input.type = type || "text"; input.value = value ?? ""; input.autocomplete = "off";}
  // Show the number as it will be saved before the review, so the reviewed and stored values agree.
  if (type === "tel" || key === "postal_code") input.addEventListener("change", () => {input.value = halfWidthNumber(input.value);});
  input.id = id; input.name = key; input.setAttribute("aria-labelledby", `${id}-label`);
  if (label.endsWith("（必須）")) input.setAttribute("aria-required", "true");
  wrap.append(input);
  return wrap;
}
function formValues(form, spec, prefix = "") {
  const values = {};
  for (const [key, , type] of spec) {
    if (Object.hasOwn(RECORD_CHECKS, type)) {
      const choices = [...form.querySelectorAll(`[name="${RECORD_CHECKS[type]}"]`)].filter(box => box.checked);
      const selected = choices.map(box => type === "attendees" ? Number(box.value) : box.value);
      values[key] = type === "weekdays" ? selected.join(",") : selected;
      continue;
    }
    const input = form.querySelector(`[name="${prefix}${key}"]`);
    values[key] = type === "checkbox" ? input.checked : ["staff", "organization"].includes(type) ? (input.value ? Number(input.value) : null) : input.value;
  }
  return values;
}
// Only a matching, versioned record can become the basis of the next edit. The series
// creation response instead describes the generated batch; it is never an editable version.
function saveRecord(op, body, key, current, patientId = null, matchesReview = null) {
  return hcPost(op, body, {verify: response => {
    const {record, warnings} = response;
    if (warnings != null && (!Array.isArray(warnings) || warnings.some(item => !item || typeof item !== "object"))) return false;
    const id = record?.[key];
    if (!Number.isSafeInteger(id) || id < 1 || (current && current[key] !== id)) return false;
    if (key === "event_id") {
      const event = body.values;
      if (!Number.isFinite(record.created_at) || current && current.created_at !== record.created_at ||
          record.staff_id !== event.staff_id || record.event_date !== event.event_date || record.kind !== event.kind ||
          record.all_day !== Number(event.all_day) || record.start_time !== (event.start_time || null) ||
          record.end_time !== (event.end_time || null)) return false;
    }
    if (["organization.create", "organization-contact.create"].includes(op) && !sameDirectoryValues(record, body.values)) return false;
    if (op === "series.create") return Number.isSafeInteger(record.created) && record.created >= 0;
    if ((op === "patient.create" || op === "patient.update") && !patientFields(record)) return false;
    // The next period confirmation uses the returned lines. A partial receipt cannot replace the draft.
    if (key === "prescription_id" && (!Array.isArray(record.lines) || !record.lines.length ||
      record.lines.length !== body.values.lines.length ||
      record.lines.some((line, index) => line?.drug_name !== body.values.lines[index].drug_name))) return false;
    if (!Number.isSafeInteger(record.version) || record.version <= (current?.version ?? 0)) return false;
    if (matchesReview && !matchesReview(record, response)) return false;
    return patientId == null || record.patient_id === patientId;
  }});
}
// Directory text is trimmed on the server. IDs and nullable fields must agree exactly.
function sameDirectoryValues(row, values) {
  return Object.entries(values).every(([key, value]) => row[key] === (typeof value === "string" ? value.trim() : value));
}
function recordWrite(kind, record, values, extra = {}, idField = null) {
  if (!record) return {op: `${kind}.create`, body: {values, ...extra}};
  return {op: `${kind}.update`, body: {id: record[idField || `${kind}_id`], values, expected_version: record.version}};
}

function recordForm(kind, spec, record, onSaved, {fixed = {}, groups = null, idField = null, keypersons = null, additions = [], arrange = null,
  prepare = null, review = null, onConflict = null, compare = null, createLabel = "登録", defaults = {}, request = null, openProblem = false} = {}) {
  const form = el("form", null, groups ? "hc-form hc-form-grouped" : "hc-form");
  const message = el("p", null, "state-note", {role: "status", tabIndex: -1});
  const initial = record || defaults;
  const resetDraft = guardForm(form, RECORD_NAMES[kind] || "台帳", dirty => {
    if (message.textContent && !["done", "draft"].includes(message.dataset.tone)) return;
    message.dataset.tone = "draft";
    const text = dirty ? "未保存の入力があります。" : "";
    if (text !== message.textContent) message.textContent = text;
  });
  const jump = arrange ? el("button", null, "text-button form-problem-jump", {type: "button", hidden: true}) : null;
  const problems = formProblems(form, jump);
  // With ``openProblem`` a long form, whose refused field can be inside a closed part far from the save button, opens the
  // first one and moves there; the summary keeps the full list. While a lost create waits for its resend the fields are locked, so stay above.
  const showProblems = issues => {
    if (!problems.show(issues)) return false;
    if (openProblem && !pendingCreate) jump?.click();
    return true;
  };
  form.append(problems.summary);
  if (groups) for (const [title, fields] of groups) {
    const set = el("fieldset", null, "hc-group"), grid = el("div", null, "hc-group-fields");
    grid.append(...fields.map(item => field(item, initial[item[0]], kind))); set.append(el("legend", title), grid);
    form.append(set);
  }
  else for (const item of spec) form.append(field(item, initial[item[0]], kind));
  const editors = [record ? null : keypersons, ...additions].filter(Boolean);
  if (arrange) arrange(form);
  else if (editors.length) form.append(el("div", null, "registration-extras", ...editors.map(editor => editor.node)));
  // The form's own baseline: other sections may refresh the shared record (a keyperson save
  // updates preferred_contact), but the comparison must keep what this form displayed.
  let current = record ? {...record} : record;
  const syncRequirements = setFormRequirements(form, kind, keypersons, () => current);
  resetDraft();
  const targets = data => Object.entries(data || {}).filter(([key]) => key.endsWith("_id") || key === "version");
  function bindCurrentDraft() {
    if (kind === "communication-confirmation" || kind === "series") return;
    const source = current;
    const allowed = () => kind !== "visit" ||
      ((source?.status !== "done" || canChangeDoneVisit(source.kind)) &&
        (form.querySelector('[name="status"]').value !== "done" || canChangeDoneVisit(form.querySelector('[name="kind"]').value)));
    bindEditorDraft(form, ["record", kind, source ? "edit" : "new", targets(source), targets(fixed), targets(defaults)], allowed);
  }
  bindCurrentDraft();
  const save = el("button", record ? "保存" : createLabel, "button button-primary", {type: "submit"});
  const actions = arrange ? el("div", null, "patient-create-actions", save, jump, message) : null;
  if (actions) form.append(actions);
  else form.append(save, message);
  form.addEventListener("change", event => {
    if (editors.some(editor => event.target === editor.node)) problems.clear();
    if (message.dataset.tone === "done") message.textContent = "";
  });
  // A create whose answer was lost. It is resent unchanged with the same request key, so the
  // server returns the first answer instead of storing the record twice; the fields stay locked until then.
  let pendingCreate = null;
  form.onsubmit = async event => {
    event.preventDefault();
    if (save.disabled) return;
    if (kind === "patient" && !hc.actor && !hc.resident) {
      message.textContent = HC_ERRORS.actor_required;
      chooseOperator();
      return;
    }
    problems.clear(); message.textContent = ""; message.dataset.tone = "";
    let data, write, owner;
    const creating = !current, resend = pendingCreate, actor = hc.actor;
    // The server keeps a create's answer for a day. Past that a resend would be a new create, so stop well before.
    if (resend && Date.now() - resend.since > RESEND_WINDOW_MS) {
      message.dataset.tone = "warn";
      message.textContent = "最初の送信から時間がたったため、送り直していません。二重に登録しないよう、画面を更新して記録を確かめてください。";
      save.disabled = true;
      return;
    }
    if (resend && resend.actor !== actor) {
      message.dataset.tone = "warn";
      message.textContent = "操作者が変わったため、送り直していません。登録したときの操作者に戻してから「もう一度送信」を押してください。";
      return;
    }
    const values = resend ? null : {...formValues(form, spec), ...(creating ? fixed : {})};
    if (!resend && editors.length) {
      const issues = editors.flatMap(editor => editor.collect(form, values));
      if (showProblems(issues)) return;
    }
    const fields = [...form.children].filter(node => node !== save && node !== message && node !== actions && node !== problems.summary);
    const lock = busy => {
      form.setAttribute("aria-busy", String(busy));
      for (const node of fields) node.inert = busy || Boolean(pendingCreate);
    };
    // The first send time precedes the server's processing, so the client window always
    // expires inside the server's retention no matter when the failure surfaces.
    let started = null;
    save.disabled = true; lock(true);
    try {
      if (resend) ({write, owner} = resend);
      else {
        const extra = prepare && creating ? await prepare(values) : {};
        const accepted = extra && (!review || await review(values, current, form));
        if (!accepted || actor !== hc.actor || ((prepare || review) && !form.isConnected)) {
          save.disabled = false; lock(false);
          if (actor !== hc.actor) message.textContent = "操作者が変わったため、登録を中止しました。";
          if (form.isConnected) save.focus();
          return;
        }
        write = request ? request(current, values, extra) : recordWrite(kind, current, values, extra, idField);
        owner = current?.patient_id ?? fixed.patient_id ?? fixed.patient ?? write.body.patient ?? write.body.values?.patient_id;
        const key = creating && hc.meta?.request_key_ops?.includes?.(write.op) && newRequestKey();
        if (key) write = {...write, body: {...write.body, request_key: key}};
      }
      save.textContent = "保存中…";
      started = Date.now();
      data = await saveRecord(write.op, write.body, idField || `${kind}_id`, current, owner);
    } catch (failure) {
      // An access-log refusal of the first create is treated like a lost answer: resending the same key is safe either way.
      let way = null;
      const error = creating && failure.code === "access_log_unavailable" ?
        Object.assign(new Error(failure.message), {code: "outcome_unknown", fields: []}) : failure;
      // A lost answer may have stored the create. Once a key may be stored, only the server's word that the create
      // itself refused (nothing stored under the key) releases it: a gate, session or storage refusal of a resend
      // says nothing about the earlier attempt, and a new key could register the record twice.
      const keep = creating && write?.body?.request_key && !error.requestKeyUnused && (resend || error.code === "outcome_unknown");
      pendingCreate = keep ? {write, owner, actor, since: resend?.since ?? started ?? Date.now()} : null;
      lock(false); save.textContent = pendingCreate ? "もう一度送信" : creating ? createLabel : "保存";
      saveFailed(error, save, message, creating, Boolean(pendingCreate));
      if (compare && !pendingCreate && (error.code === "outcome_unknown" || !creating && error.code === "version_conflict")) {
        compareBeforeSaving({form, spec, record: current, save, message, compare, lock, resetDraft, onSaved,
          uncertain: error.code === "outcome_unknown", apply: saved => {current = saved; syncRequirements?.();}});
      } else if (onConflict && error.code === "version_conflict") {
        save.disabled = true;
        try {way = await onConflict();} finally {save.disabled = false;}
      }
      const issues = editors.flatMap(editor => editor.problems?.(error) || []);
      if (showProblems(issues.length ? issues : recordProblems(form, spec, error, keypersons))) message.textContent = "";
      else if (way?.matches?.(".draft-refresh")) {
        // Only reading again helps: the focus goes to that button, unless the reader has moved on.
        if (document.activeElement === document.body || form.contains(document.activeElement)) {
          way.querySelector("button").focus({preventScroll: true});
          way.scrollIntoView({block: "nearest"});
        }
      } else message.focus();
      return;
    }
    pendingCreate = null;
    current = data.record;
    if (kind === "patient") {
      // The retained form must match the next read, including text normalized by the server.
      const saved = patientFields(current);
      for (const [key] of spec) {
        const field = form.querySelector(`[name="${key}"]`);
        if (saved && field && Object.hasOwn(saved, key)) field.value = saved[key];
      }
      syncRequirements?.();
    }
    // A successful status change clears the stored times. A failed refresh can
    // leave this editor mounted: never bring those old times back on the next edit.
    if (kind === "visit") {
      syncRequirements?.();
      for (const key of ["request_on", "request_note", "outcome"]) {
        const input = form.querySelector(`[name="${key}"]`);
        if (input && Object.hasOwn(current, key)) input.value = current[key] ?? "";
      }
    }
    if (kind === "visit" && current.status !== "done") {
      for (const [key, , type] of VISIT_ACTUAL_SPEC) {
        const input = form.querySelector(`[name="${key}"]`);
        if (type === "checkbox") input.checked = false;
        else input.value = "";
      }
    }
    if (creating && !arrange) for (const editor of editors) editor.node.remove();
    resetDraft();
    // Clear the previous revision before binding edits to the saved one.
    bindCurrentDraft();
    const close = form.closest?.(".hc-adder")?.querySelector(":scope > .text-button");
    if (close) close.textContent = "閉じる";
    if (!data.warnings?.length && form.isConnected) showNotice(creating ? "登録しました。" : "保存しました。", "done");
    await afterSave(save, message, () => onSaved(data.record));
    lock(false);
  };
  return form;
}
// Comparing never submits a draft. A lost create can reuse a confirmed directory entry,
// while editing a newer version still requires an explicit save.
function compareBeforeSaving({form, spec, record, save, message, compare, lock, resetDraft, apply, onSaved, uncertain, fill = null}) {
  const check = el("button", "最新の記録と比べる", "button button-primary", {type: "button"});
  const notice = uncertain ? "保存できたか確認できませんでした。" : "この記録はすでに更新されています。";
  message.textContent = notice + (record ? "入力した内容は残しています。" : "再登録せずに、入力と同じ内容があるか確認できます。");
  if (!record) {
    // Preserve the submitted values for comparison and allow the text to be copied.
    for (const input of form.querySelectorAll("input, textarea")) input.readOnly = true;
    for (const select of form.querySelectorAll("select")) select.disabled = true;
  }
  message.dataset.tone = "warn";
  save.disabled = true; save.hidden = true;
  if (save.parentElement === form || !save.parentElement) form.append(check);
  else save.after(check);
  check.onclick = async () => {
    if (check.disabled) return;
    const actor = hc.actor, draft = formValues(form, spec);
    const active = () => form.isConnected && actor === hc.actor && JSON.stringify(formValues(form, spec)) === JSON.stringify(draft);
    check.disabled = true; lock(true);
    message.textContent = "最新の記録を読み込んでいます…";
    try {
      const result = await compare(record, draft, active);
      if (!result || !active()) {
        message.textContent = "比較を中止しました。入力内容は変わっていません。";
        return;
      }
      if (result.notice) {message.textContent = result.notice; return;}
      if (result.replaceEditor) {
        result.replaceEditor();
        resetDraft();
        return;
      }
      if (!record) {
        await onSaved(result.record, {existing: true});
        resetDraft();
        return;
      }
      const write = fill || (values => {
        for (const [key] of spec) form.querySelector(`[name="${key}"]`).value = values[key];
      });
      write(result.saved);
      resetDraft();
      write(result.values);
      apply(result.record);
      resetDraft.compare();
      check.remove(); save.hidden = false;
      const dirty = Boolean(form.dataset.unsaved);
      message.dataset.tone = dirty ? "draft" : "done";
      message.textContent = dirty ? "入力欄に反映しました。変更を記録するには「保存」を押してください。" :
        "最新の記録を表示しています。未保存の変更はありません。";
      await onSaved(result.record);
    } catch {
      message.dataset.tone = "warn";
      message.textContent = save.hidden ? "最新の記録を確認できませんでした。入力は残っています。もう一度比べてください。" :
        "入力欄に反映しました。患者一覧を更新できませんでした。";
    } finally {
      lock(false); check.disabled = false; save.disabled = save.hidden;
      if (form.isConnected) message.focus();
    }
  };
}

// A create whose answer was lost may be stored. Without a request key, saving again could register it twice,
// so 登録 waits for a re-read; with one, the same request can be resent safely.
// An update carries its version, so a second try is refused rather than applied twice.
function saveFailed(error, save, message, creating, resendable = false) {
  const unsure = creating && error.code === "outcome_unknown";
  message.textContent = !unsure ? error.message + (resendable ?
    "前に送った登録はまだ確かめられていません。入力はそのまま残しています。「もう一度送信」で同じ内容を送り直せます。" : "") : resendable ?
    "登録できたか確認できませんでした。入力は残しています。通信が戻ったら「もう一度送信」を押してください。同じ内容を二重に登録することはありません。" :
    "登録できたか確認できませんでした。二重に登録しないよう、画面を更新して記録を確かめてください。";
  save.disabled = unsure && !resendable;
}
// Well inside the day the server keeps a create's answer (homecare_write_requests).
const RESEND_WINDOW_MS = 20 * 60 * 60 * 1000;
// A random key for one create request. Without browser support the form keeps the re-read path above.
function newRequestKey() {
  return globalThis.crypto?.randomUUID?.() || null;
}
async function afterSave(save, message, refresh, editLabel = "保存") {
  // From here the form edits the stored record, so a retry after a failed refresh never creates it twice.
  save.textContent = editLabel;
  try {
    await refresh();
    message.dataset.tone = "done"; message.textContent = "保存しました。";
  } catch {
    message.dataset.tone = "warn"; message.textContent = "保存しました。画面を更新できませんでした。もう一度更新して記録を確かめてください。";
  } finally {save.disabled = false;}
}

// A "＋ …" button and its new-record form. The form is built on first open; collapsing only hides it, so a draft
// survives; a successful save (close) or 「取り消す」 discards it.
function adder(label, makeForm, open = false, closeLabel = "取り消す") {
  const area = el("div", null, "hc-adder"), button = el("button", label, "button"); button.type = "button";
  const show = visible => {
    if (visible && !area.firstChild) {
      const discard = el("button", closeLabel, "text-button", {type: "button"});
      discard.onclick = () => leaveEditors(area, () => {close(); button.focus();}, {closing: true});
      area.append(makeForm(), discard);
    }
    area.hidden = !visible; button.setAttribute("aria-expanded", String(visible));
  };
  const close = () => {area.replaceChildren(); show(false);};
  area.reveal = () => show(true);
  area.close = close;
  button.onclick = () => {
    show(area.hidden);
    // Only a deliberate open moves focus. Mounting a saved draft must not interrupt typing elsewhere.
    if (!area.hidden) area.firstChild?.focusEntry?.();
  };
  show(open);
  return {button, area, close};
}
// A person can discard a pending form and start another during either the write or the read-back.
function sectionAdder(label, makeForm, reload) {
  let generation = 0;
  const add = adder(label, () => {
    const opened = ++generation;
    return makeForm(async record => {
      const refreshed = await reload(record);
      if (opened !== generation || refreshed === false) return;
      // Saving took the focus off the form that goes now. A reader who has moved on is left alone.
      const held = document.activeElement === document.body || add.area.contains(document.activeElement);
      add.close();
      if (held) add.button.focus({preventScroll: true});
    });
  });
  return add;
}
