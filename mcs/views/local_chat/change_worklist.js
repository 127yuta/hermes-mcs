"use strict";
// A reminder points to the existing ledger. No independent completion state or timer.
function canReadChangeWork() {
  return hc.enabled && !hc.readOnly && hc.resident && hc.meta?.write_level === "clinical_confirm" &&
    typeof rxProfession === "function" && rxProfession();
}
function changeWorkKey(r) {
  return [r.patient_id, r.kind, r.id, r.version, r.kind === "handover" ? r.visit_id : "", r.inquiry_version, r.current_version].join("/");
}
function changeWorkLabel(r) {
  return [r.label, r.time, r.purpose, r.recipient, r.start, r.kind === "order" && "処方 " + r.prescription,
    r.kind === "document" && "文書 " + r.id, r.direct_use && "使用記録 " + r.id,
    r.direct_use && r.observed_at?.replace("T", " ")].filter(Boolean).join("　");
}
function changeWorkContact(id) {
  return [...(hc.page?.querySelector(".contact-replies")?.querySelectorAll(".notice-row") || [])].find(line => line.threadId === id);
}
function changeWorkAction(row, current, remember, reload) {
  const patient = row.patient_id, name = ledgerIdentity(row.patient, patient), label = changeWorkLabel(row);
  const group = el("div", null, "change-action"), button = el("button", label, "text-button", {type: "button",
    "aria-label": name + "　" + label});
  group.workKey = changeWorkKey(row);
  group.forVisit = row.for_visit;
  group.verified = true;
  const live = () => group.verified && group.isConnected && current() && scopeAllowsPatient(patient) && canReadChangeWork();
  group.append(button);
  button.onclick = () => {
    if (!live()) return;
    const back = remember(row);
    if (row.kind === "contact") {
      const existing = changeWorkContact(row.id);
      if (existing) {
        existing.resume.focus();
        existing.scrollIntoView?.({block: "center"});
      } else if (row.round_day) setScreen("visits", {date: row.round_day});
      else if (!row.visit_id && canWriteNonclinical()) {
        if (!group.editor) {
          group.editor = contactAdder("続きを記録", {patient_id: patient, name: row.patient},
            {threadId: row.id, expectedLastId: row.version, current: live, saved: reload});
          group.append(group.editor.area);
        }
        group.editor.area.reveal();
      } else openPatient(patient, {back, tab: "visits", section: {visit: row.visit_id}});
    } else if (row.kind === "order") {
      pharmacyOpenRegister({patient, prescription: row.prescription, order: row.id, back}, "prescriptions");
    } else if (row.kind === "document") {
      openRegisterSearchHit({source: "reports", patient_id: patient, document_id: row.id}, "reports", {
        caption: label, openDocument: true, workTarget: {patient, visit: row.visit_id, documentKind: row.document_kind,
          organization: row.organization, contact: row.contact, relation: row.relation, back}});
    } else if (row.kind === "assessment") {
      for (const other of hc.page.querySelectorAll(".change-action")) {
        if (other !== group && other.details?.open && !hasEditors(other.details)) other.details.open = false;
      }
      if (!group.details) {
        const use = row.direct_use ? {patient_id: patient, inquiry_id: row.inquiry_id, outcome_id: row.id, version: row.version,
          prescription_id: row.prescription_id, position: row.position} : null;
        group.details = proposalOutcomes({patient_id: patient, inquiry_id: row.inquiry_id, version: row.inquiry_version}, use, live);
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
  if (page?.date !== params.date || !Array.isArray(page.items) ||
      page.items.some(row => !row.patient_id || !scopeAllowsPatient(row.patient_id))) throw new Error("表示範囲を確認できません。");
  return page;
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
    group.verified = Boolean(page?.items.some(item => item.for_visit === group.forVisit && changeWorkKey(item) === group.workKey));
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
  let place, date, page, current = () => false, linked = new Map();
  const clear = () => {
    reads.cancel();
    box.replaceChildren();
    box.hidden = true;
    shortcuts.forEach(({slot}) => slot.replaceChildren());
    linked.clear();
    page = null;
  };
  const remember = row => {
    const key = changeWorkKey(row);
    return {screen: "today", row: "change:" + key, changeWork: true, focus: key, index: page.items.indexOf(row),
      owner: place.owner, day: date, offset: place.offset};
  };
  function reference(row, target) {
    const label = changeWorkLabel(row);
    return el("button", label, "text-button", {type: "button", "aria-label": ledgerIdentity(row.patient, row.patient_id) + "　" + label,
      onclick() {
        if (!current() || !target.isConnected) return;
        target.focus();
        target.scrollIntoView?.({block: "center"});
      }});
  }
  function linkVisits() {
    for (const [key, {slot, patient}] of shortcuts) {
      if (!slot.isConnected) {shortcuts.delete(key); continue;}
      const row = page?.items.find(r => r.patient_id === patient && (!r.visit_id || r.visit_id === key));
      const target = row && linked.get(changeWorkKey(row));
      slot.replaceChildren(...(target ? [reference(row, target)] : []));
      slot.hidden = !target;
    }
  }
  function render() {
    const status = el("p", "", "hc-quiet", {role: "status"});
    const title = el("h3", "確認を続ける作業", "", {tabIndex: -1});
    const filters = el("div", null, "today-work-filters", {role: "group", "aria-label": "作業の担当"});
    for (const [key, text] of [["all", "担当範囲"], ["mine", "自分"], ["unassigned", "未割当"]]) {
      const button = el("button", text, "chip chip-filter", {type: "button", "aria-pressed": String(key === place.owner)});
      button.onclick = () => {
        if (!current() || hasEditors(box)) return;
        Object.assign(place, {owner: key, offset: 0, focus: null});
        return load(date, true);
      };
      filters.append(button);
    }
    const list = el("ol", null, "care-records");
    linked.clear();
    let referenced = 0;
    for (const row of page.items) {
      const key = changeWorkKey(row), existing = row.kind === "contact" && changeWorkContact(row.id);
      if (existing) {linked.set(key, existing.resume); referenced++; continue;}
      const action = changeWorkAction(row, () => current(), remember, () => load(siteToday(), true));
      const identity = ledgerIdentity(row.patient, row.patient_id);
      const li = el("li", null, "today-board-row", el("strong", identity), action,
        el("small", [row.due ? dayLabel(row.due) : "期限の記録なし", row.staff || "担当未割当"].join("　")));
      if (row.kind === "order") li.append(rxChangeImpact(row.patient_id, row.prescription, row.current_version));
      linked.set(key, action.querySelector("button"));
      list.append(li);
    }
    const footer = el("div", null, "card-actions");
    for (const [step, label] of [[-25, "前の作業"], [25, "次の作業"]]) {
      if (step < 0 ? !place.offset : !page.more) continue;
      footer.append(el("button", label, "text-button", {type: "button", onclick() {
        if (!current() || hasEditors(box)) return;
        place.offset += step;
        return load(date, true);
      }}));
    }
    const counts = `${page.patients}人　作業${page.total}件` + (referenced ? `（うち${referenced}件は連絡の返事待ちに表示）` : "");
    status.textContent = counts;
    box.replaceChildren(title, filters, status, list, footer);
    const gaps = changeWorkGaps(page, () => load(siteToday()));
    if (gaps) box.append(gaps);
    box.hidden = !gaps && !page.total && place.owner === "all" && !place.focus;
    linkVisits();
    if (place.focus && !document.hidden && canFocusCareReturn()) {
      const prior = linked.get(place.focus);
      if (!prior) status.textContent = "元の行は一覧から外れました。 " + counts;
      const target = prior || [...linked.values()][Math.min(place.index, linked.size - 1)] || title;
      target.focus({preventScroll: true});
      target.scrollIntoView?.({block: "center"});
      place.focus = null;
    }
  }
  async function load(day, focusFilter = false) {
    if (screenSignal?.aborted || document.hidden) return;
    const keep = current() && canReadChangeWork() && hasEditors(box);
    if (keep) {
      for (const action of box.querySelectorAll(".change-action")) action.verified = false;
    } else clear();
    date = day;
    if (!canReadChangeWork() || document.hidden) return;
    const memory = boardPlace(), selected = hc.patient, range = careScopeGuard();
    if (!memory.changes?.range() || memory.changes.day !== day) {
      memory.changes = {day, range, owner: "all", offset: 0};
    }
    place = memory.changes;
    if (origin?.changeWork && origin.day === day && origin.current() && origin.screen === "today") {
      Object.assign(place, {focus: origin.focus, index: origin.index, owner: origin.owner, offset: origin.offset});
      origin = null;
    }
    const read = reads.begin(() => range() && selected === hc.patient && box.isConnected && !document.hidden);
    current = read.current;
    try {
      const result = await readChangeWork({date: day, offset: place.offset, owner: place.owner}, read.signal);
      if (!read.current()) return;
      if (keep && hasEditors(box)) {
        verifyChangeEditors(box, result, day, () => load(siteToday()), read.current);
        return;
      }
      if (place.offset && !result.items.length) {
        place.offset = 0;
        return load(day, true);
      }
      page = result;
      render();
      if (focusFilter) box.querySelector('[aria-pressed="true"]')?.focus();
    } catch (error) {
      if (!read.current()) return;
      if (keep && hasEditors(box)) {
        verifyChangeEditors(box, null, day, () => load(siteToday()), read.current);
        return;
      }
      box.hidden = false;
      box.replaceChildren(readProblem("変更後の作業を取得できませんでした。", error, () => load(date)));
    }
  }
  function visible() {
    if (document.hidden) {
      if (!hasEditors(box)) clear();
      else for (const action of box.querySelectorAll(".change-action")) action.verified = false;
    } else if (box.isConnected && date) void load(siteToday());
  }
  document.addEventListener?.("visibilitychange", visible);
  let observer;
  contacts?.loaded?.then(() => {
    if (screenSignal?.aborted) return;
    if (page && current() && !hasEditors(box)) render();
    if (typeof MutationObserver === "undefined") return;
    observer = new MutationObserver(() => {if (page && current() && !hasEditors(box)) void load(date);});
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
  const slot = el("div", null, "actor-restricted", {hidden: true});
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
  function stop() {
    reads.cancel();
    observer?.disconnect();
    document.removeEventListener?.("visibilitychange", visible);
  }
  function visible() {
    if (document.hidden) reads.cancel();
    else void load();
  }
  async function load() {
    if (!valid()) return;
    for (const {slot} of mounted()) {
      const action = slot.querySelector(".change-action");
      if (action) action.verified = false;
    }
    const {current, signal} = reads.begin(valid);
    const visits = [...new Set(mounted().map(item => item.visit.visit_id))].join(",");
    try {
      const page = await readChangeWork({date: day, visits}, signal);
      if (!current()) return;
      const found = new Map(page.items.map(item => [item.for_visit, item]));
      for (const {slot, visit, back} of mounted()) {
        const row = found.get(visit.visit_id);
        if (hasEditors(slot)) {
          verifyChangeEditors(slot, page, day, load, current);
          continue;
        }
        slot.replaceChildren();
        slot.hidden = !row || row.patient_id !== visit.patient_id;
        if (!slot.hidden) slot.append(changeWorkAction(row, valid,
          () => ({screen: "visits", date: day, visitId: visit.visit_id, ...back?.(), changeWork: true}), load));
      }
      const gaps = changeWorkGaps(page, load);
      if (gaps && !mounted().some(item => hasEditors(item.slot))) {
        const first = mounted()[0].slot;
        first.hidden = false;
        first.append(gaps);
      }
    } catch (error) {
      if (!current()) return;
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
