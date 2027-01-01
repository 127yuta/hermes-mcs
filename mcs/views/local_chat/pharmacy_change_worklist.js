"use strict";
// A reminder points to the existing ledger. No independent completion state or timer.
function canReadChangeWork() {
  return hc.enabled && !hc.readOnly && hc.resident && hc.meta?.write_level === "clinical_confirm" &&
    hc.enabledModules().some(mod => mod.name === "pharmacy" && mod.canReadChangeWork?.());
}
function changeWorkKey(r) {
  return [r.patient_id, r.kind, r.id, r.version, r.kind === "handover" || r.kind === "order" ? r.visit_id : "",
    r.kind === "document" ? (r.edition ?? "") : "",
    r.inquiry_version, r.record_version, r.current_version].join("/");
}
function changeRoundReturn(back) {
  if (back.screen !== "visits") return todayReturn(back);
  const current = careScopeGuard();
  return {current, label: "訪問予定に戻る",
    open: () => current() && setScreen("visits", {date: back.date, chartTarget: {...back, current}})};
}
function changeWorkSubject(row) {
  return [row.purpose, row.recipient, row.kind === "order" && "処方 " + row.prescription,
    row.kind === "document" && "文書 " + row.id,
    row.kind === "assessment" && (row.record_id != null ? "訪問記録 " + row.record_id : "提案 " + row.inquiry_id),
    row.direct_use && "使用記録 " + row.id,
    row.direct_use && row.observed_at?.replace("T", " "), row.start && "訪問 " + row.start].filter(Boolean);
}
function changeWorkContact(row) {
  return [...(hc.page?.querySelector(".contact-replies")?.querySelectorAll(".notice-row") || [])].find(line =>
    line.patientId === row.patient_id && line.threadId === row.id && line.contactId === row.version);
}
function changeWorkTiming(row) {
  if (!row.due) return "期限の記録なし";
  const today = siteToday();
  const date = row.due === today ? "今日" : dayLabel(row.due);
  return [row.due < today ? "期限経過" : "期限", date, row.time].filter(Boolean).join(" ");
}
function changeWorkSummary(row, schedule) {
  const task = el("div", null, "change-facts");
  const subject = changeWorkSubject(row);
  const reason = el("div", null, "change-reason", el("strong", row.label), subject.map(text => el("span", text)));
  const time = el("span", changeWorkTiming(row), row.due ? "change-due" : "");
  if (schedule && row.kind === "contact") time.textContent = "連絡の" + time.textContent;
  const staff = row.staff ? "担当　" + row.staff : row.staff_id ? "担当者名を確認できません" : "担当未割当";
  task.append(reason, el("div", null, "change-meta", time, el("span", staff)));
  return task;
}
function changeWorkAction(row, current, remember, reload, deny) {
  const patient = row.patient_id, name = ledgerIdentity(row.patient, patient), label = [row.label, ...changeWorkSubject(row)].join("　");
  const command = {order: "処方を開く", document: "文書を開く", assessment: "評価を開く",
    contact: row.round_day ? "予定を開く" : "連絡を開く", handover: "訪問を開く"}[row.kind];
  const group = el("div", null, "change-action"), button = el("button", command, "text-button", {type: "button",
    "aria-label": [command, name, label, changeWorkTiming(row)].join("　")});
  group.workKey = changeWorkKey(row);
  group.workPatient = patient;
  group.identity = name;
  group.forVisit = row.for_visit;
  group.verified = true;
  // Keep the original draft owner throughout a read. Only a verified row can
  // start a new save or apply a recovered draft.
  group.setVerified = verified => {
    if (verified === group.verified) return;
    group.verified = verified;
    for (const form of group.details?.querySelectorAll("form") || []) form.refreshDraftAvailability?.();
  };
  const live = () => group.verified && group.isConnected && current() && scopeAllowsPatient(patient) && canReadChangeWork();
  group.append(el("div", null, "change-task", changeWorkSummary(row, row.for_visit != null), button));
  button.onclick = () => {
    if (!live()) return;
    const back = remember(row);
    if (row.kind === "contact") {
      const existing = changeWorkContact(row);
      if (existing) {
        existing.resume.focus();
        existing.scrollIntoView?.({block: "center"});
      } else if (row.round_day) {
        openDayVisit(button, {patient, visit: row.visit_id, date: row.round_day, wholeRound: true, label: "連絡した巡回",
          checkReturn: changeRoundReturn(back)});
      }
      else if (!row.visit_id && canWriteNonclinical()) {
        if (!group.editor) {
          group.editor = contactAdder("続きを記録", {patient_id: patient, name: row.patient},
            {threadId: row.id, expectedLastId: row.version, current: live, saved: reload});
          group.append(group.editor.area);
        }
        group.editor.area.reveal();
      } else openPatient(patient, {back, tab: "visits", section: {visit: row.visit_id}});
    } else if (row.kind === "order") {
      pharmacyOpenRegister({
        patient,
        prescription: row.prescription,
        prescriptionVersion: Number.isSafeInteger(row.current_version) && row.current_version > 0 ? row.current_version : 0,
        visit: row.visit_id,
        order: row.id,
        orderVersion: Number.isSafeInteger(row.version) && row.version > 0 ? row.version : null,
        back,
      }, "prescriptions");
    } else if (row.kind === "document") {
      const documentVersion = Number.isSafeInteger(row.version) && row.version > 0 ? row.version : null;
      const confirmedVersion = Number.isSafeInteger(row.edition) && row.edition > 0 ? row.edition : null;
      // Only older responses lack the date. Their known reasons indicate presence, never a date.
      const provided = !confirmedVersion ? undefined : Object.hasOwn(row, "provided_on") ? row.provided_on :
        {"提供先の再確認": true, "訂正後の提供先を再確認": false, "文書の処方を再確認": false}[row.label];
      openRegisterSearchHit({source: "reports", patient_id: patient, document_id: row.id}, "reports", {
        caption: label, openDocument: true, workTarget: {patient, visit: row.visit_id, documentKind: row.document_kind,
          organization: row.organization, contact: row.contact, relation: row.relation,
          documentVersion, confirmedVersion, documentStatus: provided === undefined ? null : "confirmed",
          listedProvidedOn: provided || null, provisionEvents: row.provision_events, documentReviewReason: row.label || "", back}});
    } else if (row.kind === "assessment") {
      for (const other of hc.page.querySelectorAll(".change-action")) {
        if (other !== group && other.details?.open && !hasEditors(other.details)) other.details.open = false;
      }
      if (!group.details) {
        const isRecord = row.record_id != null && row.inquiry_id == null;
        const use = row.direct_use ? {patient_id: patient,
          ...(isRecord ? {record_id: row.record_id} : {inquiry_id: row.inquiry_id}),
          outcome_id: row.id, version: row.version,
          prescription_id: row.prescription_id, position: row.position} : null;
        const anchor = isRecord ? {patient_id: patient, record_id: row.record_id, version: row.record_version, source_kind: "visit_record"} :
          {patient_id: patient, inquiry_id: row.inquiry_id, version: row.inquiry_version};
        group.details = proposalOutcomes(anchor, use, live, reload);
        const page = hc.page, screen = hc.mode;
        const mounted = () => hc.page === page && hc.mode === screen && page.contains(group) && group.contains(group.details);
        group.details.writeOwner = {current: mounted, reload,
          permitsDraft: canReadChangeWork, editable: live};
        group.details.onReferenceInvalid = error => {
          if (mounted() && pharmacyReferenceDenied(error)) deny();
        };
        group.append(group.details);
      }
      group.details.open = true;
      group.details.querySelector("summary")?.focus();
    } else openPatient(patient, {back, tab: "visits", section: {visit: row.visit_id, date: row.visit_date}});
  };
  return group;
}
async function readChangeWork(params, signal) {
  const page = await api("hc/pharmacy/change-worklist", scopeParams({...params, actor: hc.actor}), {signal});
  if (page?.date !== params.date || !Array.isArray(page.items)) throw new Error("作業の一覧を確認できません。");
  if (page.items.some(row => !row.patient_id || !scopeAllowsPatient(row.patient_id))) {
    throw Object.assign(new Error("表示範囲を確認できません。"), {code: "bad_scope"});
  }
  return page;
}

// A failed network read can keep the editor, an explicit denial cannot keep patient information visible.
function changeWorkDenied(error) {
  return patientScopeDenied(error) || [401, 403].includes(error.status) || ["not_qualified",
    "forbidden", "actor_required", "auth_required", "role_not_allowed", "staff_inactive"].includes(error.code) ||
    Boolean(hc.deniedCodes?.includes(error.code));
}
function changeWorkAccessNotice() {
  return el("p", "作業を表示できません。職員と閲覧権限を確認してください。", "state-note", {role: "alert"});
}
function changeWorkGaps(page, reload) {
  if (!page.gaps?.length) return null;
  const names = {contact: "連絡", handover: "申し送り", document: "文書", assessment: "再評価", order: "調剤"};
  const parts = page.gaps.map(key => names[key] || "作業").join("・");
  return readProblem(parts + "の根拠を一部確認できません。確認できた作業を表示しています。", null, reload);
}

// Preserve the editor and its own draft identity. Do not rebind it to a different day, thread or use.
function verifyChangeEditors(root, page, day, reload, current) {
  for (const group of root.querySelectorAll(".change-action")) {
    group.setVerified(Boolean(page?.items.some(item => item.for_visit === group.forVisit && changeWorkKey(item) === group.workKey)));
    group.querySelector("button").disabled = !group.verified;
  }
  root.querySelector(".change-recheck")?.remove();
  const stale = [...root.querySelectorAll(".change-action")].some(group => !group.verified && hasEditors(group));
  const label = !page ? "作業を確認できません。入力は残しています。" :
    stale ? "元の作業を確認できません。入力を残し、保存を止めています。" :
      "入力は残しています。一覧の更新は入力を終えてから行ってください。";
  const notice = el("div", null, "change-recheck", el("p", day + "　" + label, "state-note", {role: "status"}),
    el("button", page ? "一覧を更新する" : "もう一度確認する", "text-button", {type: "button", onclick: () =>
      page ? leaveEditors(root, reload, {reloading: true, current}) : current() && reload()}));
  if (page?.gaps?.length) notice.append(changeWorkGaps(page, reload));
  root.prepend(notice);
}

function todayChangeWork(screenSignal, contacts, origin, boardPlace) {
  const box = el("section", null, "today-board-part", {hidden: true, "aria-label": "確認を続ける作業"});
  const reads = panelReads(screenSignal), shortcuts = new Map();
  let place, date, page, resume, checkingReplies, current = () => false, linked = new Map();
  const clear = () => {
    reads.cancel();
    box.replaceChildren();
    box.hidden = true;
    shortcuts.forEach(({slot}) => slot.replaceChildren());
    linked.clear();
    page = null;
  };
  function deny() {
    clear();
    box.hidden = false;
    box.append(changeWorkAccessNotice());
  }
  const remember = row => {
    const key = changeWorkKey(row);
    return {screen: "today", row: "change:" + key, changeWork: true, focus: key, index: page.items.findIndex(item => changeWorkKey(item) === key),
      owner: place.owner, day: date, offset: place.offset};
  };
  function reference(row, target) {
    const label = [row.label, row.time, row.kind === "order" && "処方 " + row.prescription,
      row.kind === "document" && "文書 " + row.id].filter(Boolean).join("　");
    const hint = row.kind === "contact" && row.due ? "連絡の期限" : "作業";
    const direct = !!target.closest(".change-action");
    const link = el("button", label, "text-button", {type: "button",
      "aria-label": [ledgerIdentity(row.patient, row.patient_id), row.label, ...changeWorkSubject(row), changeWorkTiming(row), direct ? target.textContent : "作業へ移動"].join("　"),
      onclick() {
        if (!current() || !canReadChangeWork() || !scopeAllowsPatient(row.patient_id) || !target.isConnected) return;
        if (direct) return target.click();
        target.focus();
        target.scrollIntoView?.({block: "center"});
      }});
    return el("div", null, "change-reference", el("span", hint),
      link, row.due ? el("span", row.due === siteToday() ? "今日" : dayLabel(row.due)) : null);
  }
  function linkVisits() {
    const counts = new Map();
    for (const {slot, patient} of shortcuts.values()) {
      if (slot.isConnected) counts.set(patient, (counts.get(patient) || 0) + 1);
    }
    for (const [key, {slot, patient}] of shortcuts) {
      if (!slot.isConnected) {shortcuts.delete(key); continue;}
      // An unlinked callback is a patient deadline, never the appointment time of an arbitrary repeat visit.
      const row = page?.items.find(r => r.patient_id === patient && r.visit_id === key) ||
        (counts.get(patient) === 1 && page?.items.find(r => r.patient_id === patient && !r.visit_id));
      const target = row && linked.get(changeWorkKey(row));
      slot.replaceChildren(...(target ? [reference(row, target)] : []));
      slot.hidden = !target;
    }
  }
  function render() {
    // Move only dirty controls. The counts, visit shortcuts and other actions belong to the new page.
    const editors = new Map();
    for (const action of box.querySelectorAll(".change-action")) {
      if (hasEditors(action) && scopeAllowsPatient(action.workPatient)) editors.set(action.workKey, action);
    }
    const active = document.activeElement;
    const status = el("p", "", "hc-quiet", {role: "status"});
    const canSwitch = () => {
      if (!current()) return false;
      if (!hasEditors(box)) return true;
      status.textContent = "入力中の内容を保存するか、入力を閉じてから切り替えてください。";
      return false;
    };
    const title = el("h3", "確認を続ける作業", "", {tabIndex: -1});
    const filters = el("div", null, "today-work-filters", {role: "group", "aria-label": "作業の担当"});
    for (const [key, text] of [["all", "担当範囲"], ["mine", "自分"], ["unassigned", "未割当"]]) {
      const button = el("button", text, "chip chip-filter", {type: "button", "aria-pressed": String(key === place.owner)});
      button.onclick = () => {
        if (!canSwitch()) return;
        Object.assign(place, {owner: key, offset: 0, focus: null});
        return load(date, true);
      };
      filters.append(button);
    }
    const list = el("ol", null, "care-records change-list");
    box.append(list);
    const addRow = (identity, heading, action) => {
      const li = el("li", null, "today-board-row", {"aria-label": identity},
        heading ? el("h4", heading, "change-patient") : null);
      list.append(li);
      if (li.moveBefore && action.isConnected) li.moveBefore(action, null);
      else li.append(action);
      return li;
    };
    let previous;
    linked.clear();
    let referenced = 0;
    for (const row of page.items) {
      const key = changeWorkKey(row), existing = row.kind === "contact" && changeWorkContact(row);
      const retained = editors.get(key);
      if (existing && !retained) {linked.set(key, existing.resume); referenced++; continue;}
      const action = retained || changeWorkAction(row, () => current(), remember, () => load(siteToday(), true), deny);
      if (retained) {
        editors.delete(key);
        action.setVerified(true);
        const button = action.querySelector("button");
        button.disabled = false;
        button.setAttribute("aria-label", [button.textContent, action.identity, row.label, ...changeWorkSubject(row),
          changeWorkTiming(row)].join("　"));
        action.querySelector(".change-task").replaceChildren(changeWorkSummary(row, false), button);
      }
      const identity = ledgerIdentity(row.patient, row.patient_id);
      const li = addRow(identity, previous !== row.patient_id && identity, action);
      previous = row.patient_id;
      if (row.kind === "order") li.append(rxChangeImpact(row.patient_id, row.prescription, row.current_version));
      linked.set(key, action.querySelector("button"));
    }
    for (const action of editors.values()) {
      action.setVerified(false);
      action.querySelector("button").disabled = true;
      const li = addRow(action.identity, action.identity + "　更新前の入力", action);
      li.append(el("p", "元の作業を確認できません。入力を残し、保存を止めています。", "state-note", {role: "status"}),
        el("button", "この入力を破棄して更新", "text-button", {type: "button", onclick: () =>
          leaveEditors(action, () => load(siteToday()), {reloading: true, current: () => current() && box.contains(action) && !action.verified})}));
    }
    const footer = el("div", null, "card-actions");
    for (const [step, label] of [[-25, "前の作業"], [25, "次の作業"]]) {
      if (step < 0 ? !place.offset : !page.more) continue;
      footer.append(el("button", label, "text-button", {type: "button", onclick() {
        if (!canSwitch()) return;
        place.offset += step;
        return load(date, true);
      }}));
    }
    const counts = `${page.patients}人　作業${page.total}件` + (referenced ? `（うち${referenced}件は連絡の返事待ちに表示）` : "");
    status.textContent = counts;
    const gaps = changeWorkGaps(page, () => load(siteToday(), true));
    if (gaps) status.textContent = "確認できた分　" + counts;
    else if (!page.total) status.textContent = "この担当に該当する作業はありません。";
    for (const node of [...box.children]) if (node !== list) node.remove();
    list.before(title, filters, status, ...(gaps ? [gaps] : []));
    box.append(footer);
    if (active && list.contains(active) && active !== document.activeElement) active.focus({preventScroll: true});
    box.hidden = !editors.size && !gaps && !page.total && place.owner === "all" && !place.focus;
    linkVisits();
    // Returning to this tab can keep a nonzero scroll position. Restore only the same task without scrolling.
    if (resume?.place === place && canFocusCareTarget({allowPanel: true})) {
      linked.get(resume.key)?.focus({preventScroll: true});
    }
    resume = null;
    if (place.focus && !document.hidden && canFocusCareReturn()) {
      const prior = linked.get(place.focus);
      if (!prior) status.textContent = "元の行は一覧から外れました。 " + counts;
      const target = prior || [...linked.values()][Math.min(place.index, linked.size - 1)] || title;
      target.focus({preventScroll: true});
      target.scrollIntoView?.({block: "center"});
      place.focus = null;
    }
  }
  async function load(day, focusFilter = false, replies = null) {
    if (screenSignal?.aborted || document.hidden) return;
    const keep = current() && canReadChangeWork() && hasEditors(box);
    const restoreFilter = focusFilter && box.contains(document.activeElement);
    if (keep) {
      for (const action of box.querySelectorAll(".change-action")) {
        // Once the user has discarded a retired editor it must stay gone, even if the GET fails.
        if (!action.verified && !hasEditors(action)) action.closest(".today-board-row").remove();
        action.setVerified(false);
      }
    } else clear();
    date = day;
    if (!canReadChangeWork() || document.hidden) return;
    const memory = boardPlace(), selected = hc.patient, range = careScopeGuard(), permission = careOperatorReadGuard();
    if (!memory.changes?.range() || memory.changes.day !== day) {
      memory.changes = {day, range, owner: "all", offset: 0};
    }
    place = memory.changes;
    if (origin?.changeWork && origin.day === day && origin.current() && origin.screen === "today") {
      Object.assign(place, {focus: origin.focus, index: origin.index, owner: origin.owner, offset: origin.offset});
      origin = null;
    }
    const read = reads.begin(() => range() && selected === hc.patient && box.isConnected && !document.hidden);
    const responseCurrent = () => permission() && read.current();
    current = read.current;
    // Suppress only the notification caused by our own refresh of the contact list.
    // A later answer supersedes this GET even while the worklist is still in flight.
    checkingReplies = replies;
    const finished = replies?.finally(() => {if (checkingReplies === replies) checkingReplies = null;});
    try {
      const [result] = await Promise.all([
        readChangeWork({date: day, offset: place.offset, owner: place.owner}, read.signal), finished]);
      if (!responseCurrent()) return;
      if (place.offset && !result.items.length) {
        place.offset = 0;
        return load(day, true);
      }
      page = result;
      render();
      if (restoreFilter && canFocusCareTarget({allowPanel: true})) {
        box.querySelector(".today-work-filters")?.querySelector('[aria-pressed="true"]')?.focus();
      }
    } catch (error) {
      if (!responseCurrent()) return;
      if (changeWorkDenied(error)) return deny();
      if (keep && hasEditors(box)) {
        shortcuts.forEach(({slot}) => slot.replaceChildren());
        verifyChangeEditors(box, null, day, () => load(siteToday()), read.current);
        return;
      }
      box.hidden = false;
      box.replaceChildren(readProblem("変更後の作業を取得できませんでした。", error, () => load(date)));
    }
  }
  function visible() {
    if (document.hidden) {
      if (!hasEditors(box)) {
        if (place && page) {
          const index = page.items.findIndex(row => linked.get(changeWorkKey(row)) === document.activeElement);
          if (index >= 0) resume = {place, key: changeWorkKey(page.items[index])};
        }
        clear();
      }
      else for (const action of box.querySelectorAll(".change-action")) action.setVerified(false);
    } else if (box.isConnected && date && !screenSignal?.aborted) {
      // Do not link a revised deadline to a button bound to an earlier entry of the same thread.
      return load(siteToday(), false, contacts?.reread({verify: true}));
    }
  }
  document.addEventListener?.("visibilitychange", visible);
  let observer;
  contacts?.loaded?.then(() => {
    if (screenSignal?.aborted) return;
    if (page && current() && !hasEditors(box)) render();
    if (typeof MutationObserver === "undefined") return;
    observer = new MutationObserver(() => {if (current() && !checkingReplies) void load(date);});
    observer.observe(contacts, {childList: true});
  });
  screenSignal?.addEventListener?.("abort", () => {
    observer?.disconnect();
    document.removeEventListener?.("visibilitychange", visible);
    reads.cancel();
  }, {once: true});
  return {box, load, visit(li, visit) {
    const slot = el("div", null, "card-actions", {hidden: true});
    shortcuts.set(visit.visit_id, {slot, patient: visit.patient_id});
    li.append(slot);
    if (page) Promise.resolve().then(linkVisits);
  }};
}

// Collect only mounted schedule rows from this render. A day has one scope and at most 500 IDs per read.
const scheduledWork = new Map();
function appendScheduleWork(parent, visit, back) {
  if (visit.status !== "planned" || !canReadChangeWork() || !scopeAllowsPatient(visit.patient_id)) return;
  const slot = el("div", null, "actor-restricted change-schedule", {hidden: true});
  parent.append(slot);
  const day = visit.visit_date, same = careScopeGuard();
  if (!scheduledWork.has(day)) {
    scheduledWork.set(day, []);
    Promise.resolve().then(() => {
      const batch = scheduledWork.get(day).filter(item => item.slot.isConnected && item.same());
      scheduledWork.delete(day);
      while (batch.length) scheduleWorkDay(day, batch.splice(0, 500));
    });
  }
  scheduledWork.get(day).push({slot, visit, same, back});
}
function scheduleWorkDay(day, batch) {
  const reads = panelReads(), selected = hc.patient;
  const mounted = () => batch.filter(item => item.slot.isConnected);
  const valid = () => hc.mode === "visits" && selected === hc.patient && canReadChangeWork() &&
    !document.hidden && batch[0].same() && mounted().length > 0;
  let observer;
  function deny() {
    reads.cancel();
    const slots = mounted();
    for (const {slot} of slots) {
      slot.replaceChildren();
      slot.hidden = true;
    }
    const first = slots[0].slot;
    first.hidden = false;
    first.append(changeWorkAccessNotice());
  }
  function stop() {
    reads.cancel();
    observer?.disconnect();
    document.removeEventListener?.("visibilitychange", visible);
  }
  function visible() {
    if (document.hidden) {
      reads.cancel();
      for (const {slot} of mounted()) slot.querySelector(".change-action")?.setVerified(false);
    }
    else void load();
  }
  async function load() {
    if (!valid()) return;
    for (const {slot} of mounted()) {
      const action = slot.querySelector(".change-action");
      if (action) action.setVerified(false);
    }
    const {current, signal} = reads.begin(valid);
    const visits = [...new Set(mounted().map(item => item.visit.visit_id))].join(",");
    try {
      const page = await readChangeWork({date: day, visits}, signal);
      if (!current()) return;
      const found = new Map(page.items.map(item => [item.for_visit, item]));
      const shared = new Set(), seen = new Set();
      for (const row of found.values()) {
        if (row.kind !== "contact" || row.visit_id) continue;
        const key = changeWorkKey(row);
        if (seen.has(key)) shared.add(key);
        seen.add(key);
      }
      const active = mounted().find(item => item.slot.contains(document.activeElement));
      for (const {slot, visit, back} of mounted()) {
        const row = found.get(visit.visit_id);
        if (hasEditors(slot)) {
          verifyChangeEditors(slot, page, day, load, current);
          continue;
        }
        slot.replaceChildren();
        slot.hidden = !row || row.patient_id !== visit.patient_id;
        if (!slot.hidden) {
          const action = changeWorkAction(row, valid,
            () => ({screen: "visits", date: day, visitId: visit.visit_id, ...back?.(), changeWork: true}), load, deny);
          if (shared.has(action.workKey)) {
            action.querySelector(".change-reason").prepend(el("span", "同じ連絡を他の予定にも表示", "hc-quiet"));
          }
          slot.append(action);
          if (slot === active?.slot) action.querySelector("button").focus({preventScroll: true});
        }
      }
      const gaps = changeWorkGaps(page, load);
      if (gaps && !mounted().some(item => hasEditors(item.slot))) {
        const first = mounted()[0].slot;
        first.hidden = false;
        first.prepend(gaps);
      }
    } catch (error) {
      if (!current()) return;
      if (changeWorkDenied(error)) return deny();
      for (const {slot} of mounted()) {
        if (hasEditors(slot)) verifyChangeEditors(slot, null, day, load, current);
        else slot.replaceChildren();
      }
      if (mounted().some(item => hasEditors(item.slot))) return;
      const first = mounted()[0].slot;
      first.hidden = false;
      first.append(readProblem("この日の変更後の作業を確認できませんでした。", error, load));
    }
  }
  for (const {slot} of batch) slot.refreshActor = slot.refreshActorRead = () => {
    stop();
    slot.replaceChildren();
    slot.hidden = true;
  };
  if (typeof MutationObserver !== "undefined") {
    observer = new MutationObserver(() => {if (!mounted().length) stop();});
    observer.observe(hc.page, {childList: true, subtree: true});
  }
  document.addEventListener?.("visibilitychange", visible);
  void load();
}
