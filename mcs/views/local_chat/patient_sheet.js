"use strict";
// The patient sheet: contacts, visits, the linked MCS room and its summary. homecare.js chooses the patient and the tab.
// ---------- 訪問時の情報 ----------
function preferredContact(patient, keyperson = keypersonContact(patient)) {
  const preferred = patient.preferred_contact;
  // The preferred contact is the entry it names, never another entry's number: 施設・その他 alone use contact_phone.
  return preferred === "patient" ? withPhone("本人", patient.phone)
    : preferred === "keyperson" ? keyperson || el("span", "キーパーソン 未登録", "hc-quiet")
    : CONTACTS[preferred] ? withPhone(CONTACTS[preferred], patient.contact_phone) : null;
}
function contactPairs(patient) {
  const preferred = patient.preferred_contact, keyperson = keypersonContact(patient);
  const reach = preferredContact(patient, keyperson);
  const place = [patient.postal_code && `〒${patient.postal_code}`, patient.address].filter(Boolean).join(" ");
  const residency = patient.current_residency;
  const placeRows = residency?.label
    ? [["今の入居先", residency.label], ["本人の住所", place]]
    : [["住所", [place, patient.residence].filter(Boolean).join("\n")]];
  const window = residency?.shared_window;
  if (window) {
    const shifts = window.shifts.map(({role, hours}) => [role, hours].join("　"));
    placeRows.push(["施設の窓口", [`代表電話　${window.phone}`, ...shifts].join("\n")]);
  }
  return [...placeRows, ["優先連絡先", reach],
    ["本人電話", preferred !== "patient" && patient.phone ? telLink(patient.phone) : null],
    ["キーパーソン", preferred !== "keyperson" ? keyperson : null],
    ["連絡しやすい時間", patient.contact_note], ["アクセス", patient.access_note]];
}
function visitItem(visit, big = false) {
  const item = el("div", null, big ? "sheet-visit sheet-visit-next" : "sheet-visit"), head = el("div", null, "sheet-visit-head");
  head.append(el("span", big ? longDay(visit.visit_date) : dayLabel(visit.visit_date), "sheet-visit-date"));
  const actual = visitActualText(visit);
  if (visit.start_time) head.append(el("span", actual ? `予定 ${visit.start_time}` : visit.start_time, "sheet-visit-time"));
  head.append(visitChip(visit));
  appendConfirmedTime(head, visit);
  item.append(head);
  if (actual) item.append(el("p", actual, "visit-actual-time"));
  item.append(el("p", [kindLabel(visit.kind), visit.staff_name ? `訪問担当 ${visit.staff_name}` : "訪問担当 未定"].join(" · "), "hc-quiet"));
  if (visit.note) item.append(el("p", visit.note, "hc-note"));
  return item;
}

// Only show what the visit audit captured. In particular, notes never appear in this history.
function visitChangeValue(label, value) {
  if (value == null || value === "") return "登録なし";
  if (label === "種類") return kindLabel(value);
  if (label === "目的" && Array.isArray(value)) return visitPurposeText({purposes: value});
  if (label === "きっかけ") return hc.meta.visit_causes?.[value] || value;
  if (label === "状態") return VISIT_STATUS[value] || value;
  if (label === "担当") return `職員ID ${value}`;
  if (label === "患者") return `患者ID ${value}`;
  if (label === "巡回") return `巡回番号 ${value}`;
  if (label === "訪問時刻の連絡済み") return value ? "連絡済み" : "印なし";
  if (label === "終了は翌日") return value ? "はい" : "いいえ";
  return String(value);
}
// ``mixed`` marks a list of several visits, where the change before this one is not the next row.
function visitHistoryEntry(item, current, mixed = false) {
  const when = item.visit_date ? `訪問予定 ${visitWhen(item)}` : null;
  const row = el("details", null, "visit-change");
  const names = {series_id: "繰り返し番号", staff_name: "担当者名"}, internal = ["登録日時", "訪問"];
  const changed = item.kind === "visit.update" ? item.fields.map(part => part.field)
    .filter(name => name !== "staff_name" && !internal.includes(name)).map(name => names[name] || name) : [];
  const about = [changed.length && `変更した項目　${changed.join("、")}`, item.batches?.length && "まとめ操作"].filter(Boolean).join(" ・ ");
  const head = el("summary", null, "",
    el("b", item.kind_label),
    el("span", [when, `訪問番号 ${item.entity_id}`].filter(Boolean).join(" ・ ")),
    about ? el("span", about) : null,
    el("span", [`${item.kind === "visit.create" ? "登録" : "変更"} ${postTime(item.at)}`, item.actor].filter(Boolean).join(" ・ "), "hc-quiet"));
  row.append(head);
  row.ontoggle = () => {
    if (!row.open || row.childElementCount > 1) return;
    const changes = [];
    for (const part of item.fields) {
      if (internal.includes(part.field)) continue;
      if (item.kind === "visit.create" && !part.changed && (part.after == null || part.after === "")) continue;
      const title = names[part.field] || part.field;
      const value = visitChangeValue(part.field, part.after);
      const before = visitChangeValue(part.field, part.before);
      changes.push([title, part.changed ? (item.kind === "visit.create" ? "記入あり" : "変更あり") :
        item.kind === "visit.create" ? value : `${before} → ${value}`]);
    }
    row.append(changes.length ? kv(changes) : el("p", "変更項目の記録はありません。", "hc-quiet"));
    // An undo is a bulk operation too. Its own name reads as if it had cancelled the visit.
    for (const batch of item.batches || []) {
      const name = batch.kind === "core.revert" ? "元に戻した変更" : batch.kind_label;
      row.append(batchHistory(`まとめ操作　${name}（操作番号 ${batch.batch_id}）`, batch.batch_id, current, item.entity_id));
    }
    if (mixed) row.append(visitHistory(item.entity_id, current));
  };
  return row;
}
// One appointment's own changes. Unlike the patient's history this read has no boundary: a change saved between two
// pages moves every row down, so a page that repeats a shown one asks for a fresh start instead of listing it twice.
function visitHistory(visitId, current, label = "この訪問の変更履歴", className) {
  return historyDetails(label, async (valid, reload) => {
    const shown = new Set();
    const read = async offset => {
      const page = await api("hc/history/visit", {id: visitId, ...(offset && {offset})}).catch(error => {
        // The first page is read again, so a refusal replaces the rows already shown.
        if (offset && valid() && patientReadDenied(error)) reload();
        throw error;
      });
      if (!Array.isArray(page?.items) || page.items.some(item => item.entity_id !== visitId)) {
        throw new Error("訪問番号が一致しません。画面を更新してください。");
      }
      const keys = page.items.map(item => [item.at, item.kind, item.version].join(":")), moved = keys.some(key => shown.has(key));
      for (const key of keys) shown.add(key);
      return {...page, history_revision: moved};
    };
    const first = await read(0), list = el("div", null, "visit-changes");
    if (!first.items.length) return [el("p", "この訪問の変更の記録は見つかりません。", "hc-quiet")];
    return [list, historyPages(list, first, item => visitHistoryEntry(item, valid), read, "以前の変更を表示", valid, reload)];
  }, current, className);
}
hcNav.visitHistory = (...args) => visitHistory(...args);
function historyCard(patientId, current) {
  const title = "訪問予定の変更履歴";
  const box = el("div");
  let turn = 0;
  const read = page => api("hc/history/patient", {patient: patientId, ...page}).catch(error => {
    if (current() && box.isConnected && patientReadDenied(error)) invalidatePatient();
    throw error;
  });
  const show = async () => {
    const now = ++turn, shown = () => turn === now && current();
    box.replaceChildren(el("p", "変更履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const first = await read();
      if (!shown() || !box.isConnected) return;
      const list = el("div", null, "visit-changes");
      if (!first.items.length) {
        box.replaceChildren(el("p", "訪問予定の変更履歴はまだありません。", "hc-quiet", {role: "status"}));
        return;
      }
      const pages = historyPages(list, first, item => visitHistoryEntry(item, shown, true),
        offset => read({offset, through: first.through}),
        "以前の変更を表示", shown);
      box.replaceChildren(list, pages);
      if (document.activeElement === document.body) list.querySelector("summary").focus({preventScroll: true});
    } catch (error) {
      if (shown() && box.isConnected) box.replaceChildren(readProblem("訪問予定の変更履歴を読み込めませんでした。", error, show));
    }
  };
  // An open history holds the sheet's own re-read back (sheetInUse), so the same button puts it away.
  const name = el("span", "履歴を読む");
  const button = el("button", null, "text-button", {type: "button", "aria-expanded": "false", onclick: () => {
    const open = button.getAttribute("aria-expanded") !== "true";
    button.setAttribute("aria-expanded", String(open));
    name.textContent = open ? "履歴を閉じる" : "履歴を読む";
    if (open) return show();
    ++turn;
    box.replaceChildren();
  }}, icon("list"), name);
  box.classList.add("sheet-history");
  return card(title, [box], {actions: [button]});
}

// The same patient, reader and range as when a read of the sheet started.
function patientReader(patientId, current) {
  const {actor, scope, scopeResolved, user} = hc;
  return () => current() && !closingSession && hc.patient === patientId &&
    actor === hc.actor && user === hc.user && scope === hc.scope && scopeResolved === hc.scopeResolved;
}
async function drawSheet(data, current, pending, full) {
  const {patient, sheet_revision: revision} = data;
  const id = patient.patient_id, sameReader = patientReader(id, current);
  if (!full && (!revision || !Number.isSafeInteger(patient.version))) return invalidatePatient();
  const layout = sheetOverview(data, current);
  const {grid} = layout;
  hcMain(grid);
  sheetNowNotice(layout.now, "MCSの記録を読み込んでいます。");
  hc.page.reloadForActor = () => showHcPatient(id, "sheet");
  if (full) return completeSheet(layout, data, current, pending);
  const loading = el("div", null, "sheet-loading card");
  const modules = hc.enabledModules();
  const sections = modules.length === 1 && typeof modules[0].sectionSummary === "string" ?
    modules[0].sectionSummary : "訪問・担当・書類";
  layout.overview.append(loading);
  const active = () => grid.isConnected && sameReader();
  async function read() {
    if (!active()) return;
    if (loading.contains(document.activeElement)) $("patient-name").focus({preventScroll: true});
    loading.replaceChildren(
      el("p", sections + "を読込中…", "hc-quiet is-loading", {role: "status"}),
      el("span", null, "skel-line skel-line-body", {"aria-hidden": "true"}),
      el("span", null, "skel-line skel-line-short", {"aria-hidden": "true"}));
    const collabRead = typeof readPatientCollab === "function" ? readPatientCollab(id) : null;
    let details;
    try {
      details = await patientApi("hc/sheet", scopeParams({patient: id, part: "details"}));
    } catch (error) {
      if (!active()) return;
      if (patientScopeDenied(error)) return invalidatePatient();
      loading.replaceChildren(readProblem(sections + "を取得できませんでした。", null, async () => {
        const {afterRetry} = loading;
        await read();
        // The retry may have rebuilt the whole sheet for the same reader.
        if (sameReader()) return afterRetry?.();
      }));
      return;
    }
    if (!active()) return;
    if (details?.patient?.patient_id !== id || details.clinical_restricted || !scopeAllowsPatient(id)) {
      return invalidatePatient();
    }
    const linked = data.mcs?.project_id != null || details.mcs?.project_id != null;
    if (details.sheet_revision !== revision || details.patient.version !== patient.version ||
        details.mcs?.kind !== data.mcs?.kind || linked && !sameChannel(details.mcs, data.mcs)) {
      // The two reads crossed a write or a new room snapshot. Rebuild from one consistent read, once.
      hc.patientIdentity = null;
      shell.heading("患者情報を再確認中…", "", [], [], `患者ID ${id}`);
      hcMain(el("p", "読込中…", "empty is-loading", {role: "status"}));
      return drawPatient(id, "sheet", current, "", null, true);
    }
    loading.remove();
    completeSheet(layout, {...details, patient}, current, pending, collabRead);
  }
  return read();
}

// When the shown sheet was read. Coming back to a sheet left open past SHEET_STALE_MS reads it again in place,
// so a sheet open since the morning never passes for current; an open editor or dialog keeps what is on screen.
// The shown sheet stays until the new one has arrived: without a connection it is all the reader has.
const SHEET_STALE_MS = 5 * 60 * 1000;
// A section the reader opened or closed is named by its class and summary, so the re-read sheet shows it the same way.
// Two records can share every word of their heading, so a record's row (sheetRecord) is named by its patient, number and
// edition instead. Its child panels are identified by their kind within that row, independent of the heading.
// What cannot be told apart is not restored.
function sheetDetailsKey(node) {
  const outer = node.parentElement?.closest("details"), within = outer ? sheetDetailsKey(outer) : "";
  const own = node.sheetRecord ? node.sheetRecord.key : outer?.sheetRecord ? node.className || null :
    `${node.className}|${node.querySelector("summary")?.textContent.trim() || ""}`;
  return within == null || own == null ? null : `${within}\n${own}`;
}
function sheetDetails(root) {
  const nodes = new Map();
  for (const node of root.querySelectorAll("details")) {
    const key = sheetDetailsKey(node);
    if (key != null) nodes.set(key, nodes.has(key) ? null : node);
  }
  return new Map([...nodes].filter(([, node]) => node));
}
const sheetRecordRows = root => [...root.querySelectorAll("details")].filter(node => node.sheetRecord);
const sheetCardTitle = node => node.closest(".card")?.querySelector("h3")?.textContent;
function sheetDetailsState(root) {
  return {open: new Map([...sheetDetails(root)].map(([key, node]) => [key, node.open])),
    records: sheetRecordRows(root).filter(node => node.open)
      .map(node => ({...node.sheetRecord, path: sheetDetailsKey(node), card: sheetCardTitle(node)}))};
}
function restoreSheetDetails(root, state) {
  const nodes = sheetDetails(root);
  function restore(node, key) {
    const open = state.open.get(key);
    if (open === undefined) return;
    // A panel inside a closed row must not start a read.
    let outer = node.parentElement?.closest("details");
    while (outer?.open) outer = outer.parentElement?.closest("details");
    if (open && outer) return;
    if (node.open !== open) node.open = open;
    // A lazy row's children did not exist when we indexed the sheet.
    if (open && node.sheetRecord?.show()) sheetDetails(node).forEach(restore);
  }
  nodes.forEach(restore);
  // The reader had this record open. Say what became of it, and never pass another row off as it.
  const told = new Set();
  for (const record of state.records) {
    if (state.open.has(record.path) && nodes.has(record.path) || told.has(record.label)) continue;
    told.add(record.label);
    const next = record.id == null ? [] : sheetRecordRows(root).filter(node => node.sheetRecord.id === record.id);
    if (next.length === 1 && next[0].sheetRecord.key && next[0].sheetRecord.key !== record.key) {
      next[0].before(el("p", `${record.label}は${next[0].sheetRecord.edition}に更新されています。内容を確かめ直してください。`,
        "state-note", {role: "status"}));
      continue;
    }
    const card = [...root.querySelectorAll(".card")].find(node => sheetCardTitle(node) === record.card);
    (card?.querySelector(".card-head") || root.querySelector(".sheet-stamp"))?.after(
      el("p", `開いていた${record.label}を、更新後の表示で確認できません。${record.recheck}`, "state-note", {role: "status"}));
  }
}
// Rows of records that read the same carry their own numbers.
function nameSheetRecords(root) {
  const rows = sheetRecordRows(root).map(node => node.sheetRecord);
  for (const row of rows) if (rows.some(other => other !== row && other.heading === row.heading)) row.showNumber();
}
function sheetStamp(patientId, current) {
  const readAt = Date.now(), sameReader = patientReader(patientId, current);
  const active = () => stamp.isConnected && sameReader();
  const stamp = el("p", null, "hc-quiet sheet-stamp"), status = el("span", null, "", {role: "status"});
  const again = el("button", "更新する", "text-button", {type: "button"});
  let reading = false;
  async function read({automatic = false} = {}) {
    if (reading || !active()) return;
    if (!scopeAllowsPatient(patientId)) return invalidatePatient();
    if (automatic && sheetInUse()) return;
    if (automatic && connection.lost) {connection.missedRead = true; return;}
    reading = true;
    again.setAttribute("aria-disabled", "true");
    status.textContent = "最新の内容を読み込んでいます…";
    let data;
    try {
      // The new sheet reads its MCS part from the generation it adopts, so find out about a newer one first.
      [data] = await Promise.all([patientApi("hc/sheet", scopeParams({patient: patientId, actor: hc.actor})), checkSnapshotGeneration()]);
    } catch (error) {
      if (!active()) return;
      if (patientScopeDenied(error) || [401, 403, 404].includes(error.status)) return invalidatePatient();
      status.textContent = automatic ? "更新できませんでした。前に読み込んだ内容を表示しています。"
        : "最新の内容を読み込めませんでした。前に読み込んだ内容を表示しています。";
      throw error;
    } finally {
      reading = false;
      again.removeAttribute("aria-disabled");
    }
    if (!active()) return;
    // An entry or a decision started during the read keeps the sheet it belongs to.
    if (automatic ? sheetInUse() : hasEditors(hc.page) || document.querySelector('dialog[open], [aria-modal="true"]')) {
      status.textContent = "入力中または確認中のため、内容を更新していません。";
      return;
    }
    return replaceSheet(data, patientId, stamp);
  }
  // The failure is already said beside the time; leaveEditors needs it thrown to keep protecting a draft.
  stamp.reread = options => read(options).catch(() => {});
  again.onclick = () => leaveEditors(hc.page, () => read()).catch(() => {});
  stamp.stale = () => Date.now() - readAt >= SHEET_STALE_MS;
  stamp.append(el("span", `${fmt(readAt / 1000, {hour: "2-digit", minute: "2-digit"})} 時点の内容`), status, again);
  return stamp;
}
// The same guard as a reconnect re-read, plus an open review: redrawing under it would drop its decision.
// A later page of the MCS records counts too, as in chatReadingHistory: the redraw would return it to the first.
// So do an open visit history and an open row of 患者のいま, which the redraw would close.
const sheetInUse = () => Boolean(hasEditors(document.body) || pageDrafts.size ||
  document.querySelector('dialog[open], [aria-modal="true"]') || hc.page?.querySelector(".visit-changes") ||
  hc.page?.querySelector(".now-entry[open]") ||
  [...(hc.page?.querySelectorAll(".brief-item") || [])].some(item => item.dataset.page > 0));
async function replaceSheet(data, patientId, stamp) {
  const top = scroller().scrollTop, sections = sheetDetailsState(stamp.closest(".hc-sheet") || stamp);
  const focused = stamp.contains(document.activeElement), sameReader = patientReader(patientId, () => true);
  if (pendingSnapshotGeneration) {
    invalidateNavBadges();
    usePendingSnapshot();
    refreshNavBadges();
  }
  startPatientReads({defer: false});
  closeDetail();
  await drawPatientData(data, {patientId, tab: "sheet", current: hcTurn(), fullSheet: true});
  const sheet = hc.page?.querySelector(".hc-sheet");
  // What one reader opened is never opened for another, or under another range.
  if (!sheet || !sameReader()) return;
  restoreSheetDetails(sheet, sections);
  scroller().scrollTop = top;
  if (focused) sheet.querySelector(".sheet-stamp").querySelector("button").focus({preventScroll: true});
}
document.addEventListener?.("visibilitychange", () => {
  if (document.hidden) return;
  const stamp = hc.page?.querySelector(".sheet-stamp");
  if (stamp?.stale()) stamp.reread({automatic: true});
});
// The enclosing read supplies only pending changes to registered contacts. Never refresh the roster here.
function memberReviewLink(patientId, review, current) {
  if (!review || !hc.enabled || hc.readOnly || !Number.isSafeInteger(patientId) || patientId <= 0 ||
      review.patient_id !== patientId || !scopeAllowsPatient(patientId) ||
      !Number.isSafeInteger(review.count) || review.count <= 0 ||
      !Number.isFinite(review.valid_until) || !Number.isFinite(review.valid_for_seconds)) return null;
  const now = Date.now();
  const expires = Math.min(review.valid_until * 1000, now + review.valid_for_seconds * 1000);
  const remaining = expires - now;
  if (remaining <= 0 || remaining > 24 * 60 * 60 * 1000) return null;
  const sameReader = careScopeGuard();
  const link = el("button", `関係機関で連携先 ${review.count}件を確認`, "text-button actor-restricted", {type: "button"});
  link.onclick = () => {
    if (!link.isConnected || !current() || !sameReader() || !scopeAllowsPatient(patientId)) return;
    if (Date.now() >= expires) return link.remove();
    return openPatient(patientId, {tab: "edit", section: "organizations"});
  };
  link.refreshActor = link.refreshActorRead = () => {if (!sameReader()) link.remove();};
  const timer = setTimeout(() => link.remove(), Math.ceil(remaining));
  current.signal?.addEventListener("abort", () => clearTimeout(timer), {once: true});
  return link;
}

function sheetOverview(data, current) {
  const patient = data.patient, grid = el("div", null, "cards hc-sheet");
  const sections = data.profile_sections || [], reported = reportedPatientAlerts(sections);
  const alerts = patientAlerts(patient, sections, reported);
  if (alerts) grid.append(alerts);
  // How the patient is now, beside the work to open. Narrow screens stack the same two columns.
  const now = el("div", null, "sheet-state"), toolbar = el("div", null, "sheet-toolbar");
  for (const mod of hc.enabledModules()) {
    if (mod.stateReview) {
      const review = mod.stateReview(patient.patient_id, patientReader(patient.patient_id, current));
      if (review) now.append(review);
    }
  }
  for (const mod of visitWorkModules()) {
    const flow = mod.visitWork.patientFlow?.(patient.patient_id, current);
    if (flow) toolbar.append(flow);
  }
  // Jump within the checked patient sheet without starting any more reads.
  const jumps = el("nav", null, "sheet-jumps", {"aria-label": "患者情報内の移動"});
  const jump = (label, target) => {
    const button = el("button", label, "chip chip-link", {type: "button"});
    button.onclick = () => {
      if (!current() || !target.isConnected) return;
      const heading = target.querySelector("h3") || target;
      heading.tabIndex = -1;
      heading.focus({preventScroll: true});
      target.scrollIntoView({block: "start"});
    };
    jumps.append(button);
  };
  toolbar.append(el("div", null, "sheet-navigation", jumps, sheetStamp(patient.patient_id, current)));
  if (hc.enabledModules().some(mod => mod.evidenceSearch || mod.evidenceSources))
    toolbar.append(patientEvidenceSearch(patient, patientReader(patient.patient_id, current), current.signal));
  grid.append(el("div", null, "sheet-main", now, toolbar));
  grid.append(...patientProfileSections(patient, sections, reported));
  const overview = el("div", null, "sheet-overview");
  const go = (section, label) => el("button", label, "text-button",
    {type: "button", onclick: () => showHcPatient(patient.patient_id, "edit", section)});
  const contact = contactPairs(patient);
  const registered = contact.some(([, value]) => value);
  const contacts = registered ? [kv(contact)] : [];
  const review = memberReviewLink(patient.patient_id, data.member_review, current);
  if (review) contacts.push(review);
  const contactCard = card("連絡と訪問先", contacts, {actions: [
    !registered ? chip("未登録", "muted") : null, go("basic", "登録内容を開く"),
  ].filter(Boolean)});
  overview.append(...[contactCard, patientTagCard(patient, current)].filter(Boolean));
  grid.append(overview);
  jump("連絡先", contactCard);
  return {grid, now, overview, go, jump};
}
// Whether this server answers with 患者のいま. Until it has, nothing stands in for the part: it may not be enabled.
let nowOffered = false;
// Where the reader left 患者のいま for another screen of this patient: a row's number in one generation, never its words.
let nowPlace = null;
// The part comes first beside the work. The cards around it keep their state, and what is being read keeps its place.
function showSheetNow(box, nodes) {
  const shown = [...box.querySelectorAll(".patient-now")];
  if (!shown.length && !nodes.length) return;
  const following = [...box.children].find(node => !shown.includes(node)) || box.nextElementSibling;
  preserveFollowing(scroller(), following, () => {
    for (const old of shown) old.remove();
    box.prepend(...nodes);
  });
}
function sheetNowNotice(box, text) {
  if (!nowOffered) return;
  const notice = card("患者のいま", [el("p", text, "state-note", {role: "status"})], {wide: true});
  notice.className += " patient-now";
  showSheetNow(box, [notice]);
}
// 患者のいま as the MCS records have it. Originals recheck the ledger link (readLinkedPost); histories cannot, so none is offered.
function linkedNow(data, {patientId, link, live, signal, denied, links = null}) {
  const linked = room => live() && room?.kind === link.kind && sameChannel(room, link);
  const get = (kind, values, aborted) => patientApi(kind, scopeParams({patient: patientId, ...values}), aborted);
  const read = (...args) => readLinkedPost(link, patientId, linked, get, ...args);
  return patientNow(data, {channel: link, live, read, signal, denied, links,
    sheet: {room: link, patient: patientId, scope: hc.scope, current: live, read}});
}
function drawSheetNow(box, data, live, {patientId, link}) {
  if (!data) return sheetNowNotice(box, "MCSの記録は未確認です。下の「MCS のやりとり」で再取得できます。");
  nowOffered = Boolean(data.now?.length);
  const sameReader = careScopeGuard(), generation = data.snapshot?.generation_id;
  const go = (index, section, label) => el("button", label, "text-button", {type: "button", onclick: () => {
    if (!live()) return;
    nowPlace = {patientId, generation, index, valid: sameReader, top: scroller().scrollTop};
    return openPatientTab(patientId, "edit", section);
  }});
  const links = ({item, reasons}, index) => [
    ...(reasons.includes("allergy_report") ? [go(index, "allergies", "登録済みのアレルギー・副作用歴を見る")] : []),
    ...hc.enabledModules().flatMap(mod => mod.stateLinks?.[item] || []).map(([section, label]) => go(index, section, label))];
  const denied = error => {
    if (!patientScopeDenied(error) && error?.code !== "patient_link_changed") return false;
    invalidatePatient();
    return true;
  };
  showSheetNow(box, linkedNow(data, {patientId, link, live: () => live() && sameReader(), denied, links}));
  const place = nowPlace;
  nowPlace = null;
  if (place?.patientId !== patientId || place.generation !== generation || !place.valid() || !canFocusCareTarget()) return;
  const row = box.querySelector(`[data-now="${place.index}"]`);
  if (!row) return;
  row.open = true;
  scroller().scrollTop = place.top;
  row.querySelector("summary").focus({preventScroll: true});
  row.scrollIntoView({block: "nearest"});
}

// Records past their keeping period, or without the day it is counted from. Only a declared kind of record is asked for.
function recordRetentionCard(patientId, current) {
  const body = el("div"), title = "記録の保存期間";
  const box = card(title, [body], {actions: [
    actionHelp(title, "完結の日から数えます。記録は自動では削除しません。期間は自治体の条例を確かめて設定してください。")]});
  box.hidden = true;
  async function read() {
    const active = () => current() && hc.patient === patientId;
    let data;
    try {
      data = await patientApi("hc/record-retention", {patient: patientId});
    } catch (error) {
      if (!active()) return;
      if (patientScopeDenied(error)) return invalidatePatient();
      body.replaceChildren(readProblem("記録の保存期間を読み込めませんでした。", null, read));
      box.hidden = false;
      return;
    }
    if (!active()) return;
    // Several records of one kind often share a day; each is counted once.
    const notes = new Map();
    for (const row of data.items) {
      const text = row.past ? `保存期間を過ぎた（${row.until} まで）` : row.years && !row.completed_on ? "完結の日が登録されていません" : "";
      if (!text) continue;
      const key = `${row.kind}|${text}`, note = notes.get(key) || {label: row.label, text, count: 0};
      note.count += 1;
      notes.set(key, note);
    }
    body.replaceChildren(kv([...notes.values()].map(({label, text, count}) => [label, count > 1 ? `${text}　${count}件` : text])));
    box.hidden = !notes.size;
  }
  read();
  return box;
}

function completeSheet({grid, now, overview, go, jump}, data, current, pending, collabRead) {
  const {patient} = data;
  const visits = [];
  if (data.next_visits.length) {
    visits.push(el("h4", "次の予定"));
    const ended = endedPatientVisits(patient.status, data.next_visits.length);
    if (ended) visits.push(ended);
    data.next_visits.forEach((visit, index) => visits.push(visitItem(visit, index === 0)));
  }
  if (data.recent_visits.length) {
    visits.push(el("h4", "最近の実施"));
    for (const visit of data.recent_visits) visits.push(visitItem(visit));
  }
  const missing = [!data.next_visits.length && "予定", !data.recent_visits.length && "実施記録"].filter(Boolean);
  const visitCard = card("訪問", visits, {actions: [
    ...(missing.length ? [chip(missing.join("・") + "なし", "muted")] : []),
    el("button", "訪問・業務", "text-button", {type: "button", onclick: () => {
      const work = current.workTarget;
      return openPatientTab(patient.patient_id, "visits", "", work ? {...work, section: ""} : null);
    }}),
  ]});
  overview.append(visitCard);
  const team = data.team.length ? kv(data.team.map(member => [roleLabel(member.role), teamMemberLabel(member)]))
    : el("p", "事業所の担当未登録", "hc-quiet");
  const teamNotes = [team];
  if (data.professionals?.length) teamNotes.push(el("h4", "連携する他職種"), professionalSummary(data.professionals));
  overview.append(card("担当と連携", teamNotes, {actions: [
    go("team", "担当職員"), go("organizations", "関係機関"),
    actionHelp("担当と連携", "訪問担当は訪問ごとに表示します。主治医・訪問看護・ケアマネジャーは「関係機関」で確認できます。"),
  ]}));
  const rooms = channelIds(data.mcs), project = rooms.length && rooms.every(scopeAllowsProject) ? data.mcs.project_id : null;
  const previsit = card("訪問前の確認", [
    previsitCheck(patient, data.next_visits[0] || null, project, current, "前回からの変化と持越しをまとめて見る")], {wide: true});
  grid.append(previsit);
  jump("訪問前", previsit);
  const conversations = mcsCard(data.mcs, current, patient.patient_id, pending, now);
  const updates = el("div", null, "sheet-updates", conversations);
  grid.append(updates);
  if (conversations.querySelector(".sheet-brief")) jump("MCSの変化", conversations);
  jump("訪問", visitCard);
  if (typeof patientCollabCard === "function") {
    const collab = patientCollabCard(patient, current, collabRead);
    if (collab) updates.append(collab);
  }
  const related = el("div", null, "sheet-related");
  for (const mod of hc.enabledModules()) {
    if (!mod.sheet || !Object.hasOwn(data.modules, mod.name)) continue;
    const part = data.modules[mod.name];
    const section = mod.sheet(part, go);
    if (mod.sheetJumpLabel) jump(mod.sheetJumpLabel, section);
    related.append(section);
  }
  if (hc.meta?.workflows) related.append(patientWorkflowsCard(patient, current));
  if (contactsEnabled()) related.append(patientContactsCard(patient, current));
  const files = filesCard(patient, data.files, data.file_rules, current);
  files.dataset.registerSection = "files";
  const tools = el("div", null, "sheet-tools", files, historyCard(patient.patient_id, current));
  const documentTarget = current.workTarget?.patient === patient.patient_id && current.workTarget.current?.()
    ? current.workTarget : null;
  if (documentsEnabled()) {
    const docsCard = patientDocumentsCard(patient.patient_id, {period: documentTarget?.period || null});
    tools.append(docsCard);
    if (documentTarget?.section === "documents") {
      docsCard.ready?.then?.(() => {
        if (!current() || hc.patient !== patient.patient_id || !docsCard.isConnected) return;
        focusRegisterSection(docsCard);
      });
    }
  }
  tools.append(audioConsentCard(patient, current));
  if (hc.meta?.record_retention) tools.append(recordRetentionCard(patient.patient_id, current));
  related.append(tools);
  grid.append(related);
  nameSheetRecords(grid);
}
function mcsRoomNotices(link) {
  const notice = [];
  if (link.kind === "facility_group") notice.push(el("p", `この MCS の部屋は${groupLabel(link.residents)}で共有しています。ほかの入居者についての投稿も含まれます。`, "state-note"));
  if (link.on_hold) notice.push(el("p", "もう一方の部屋は患者を確認できないため、確認できた部屋の記録だけを表示します。", "state-note"));
  return notice;
}
function mcsCard(link, current, patientId, pending, now) {
  const ids = channelIds(link);
  if (!ids.length || !ids.every(scopeAllowsProject)) {
    const reason = link.on_hold ? "MCSでこの患者の部屋を確認できないため、連携を保留しています。"
      : "MCS の患者と対応付けていないか、閲覧範囲の外です。";
    sheetNowNotice(now, reason);
    return card("MCS のやりとり", [el("p", reason, "hc-quiet")], {wide: true});
  }
  const open = el("button", "MCSの投稿・背景を開く", "button", {type: "button", "data-view": ""});
  open.onclick = () => current() && openPatientRoom(patientId, link).catch(fail);
  const brief = el("div", null, "sheet-brief", el("p", "MCS の記録を読み込んでいます。", "state-note is-loading", {role: "status"}));
  sheetBrief(brief, link, current, patientId, pending, {
    onData: (data, live) => drawSheetNow(now, data, live, {patientId, link}),
    open: row => openLinkedMessage(row.project_id ?? link.project_id, row.message_id, {patient: patientId, room: link}).catch(fail)});
  const posts = latestPosts(link, current, patientId);
  const group = link.kind === "facility_group";
  const records = el("div", null, "sheet-records");
  const drawRecords = () => records.replaceChildren(
    recordLinks(recordSections().slice(1), key => current() && openPatientRoom(patientId, link, key).catch(fail),
      null, `${roomName(link)}の記録`),
    ...(state.sectionsFailed ? [readProblem("記録の一覧を読み込めませんでした。", null, async () => {
      clearPageError();
      await loadSections();
    }, current)] : []));
  // The list is the same for every patient; the room and the guard stay those of this card.
  records.refresh = () => {
    if (!current() || !records.isConnected) return;
    const restore = holdFocus(records), key = document.activeElement?.dataset?.view;
    drawRecords();
    restore(key && [...records.querySelectorAll(".ledger-link")].find(node => node.dataset.view === key));
  };
  drawRecords();
  return card(`MCS のやりとり · ${roomName(link)}${group ? `（${groupLabel(link.residents)}）` : ""}`, [...mcsRoomNotices(link), posts, brief, records], {wide: true, actions: [open]});
}
// This is a recorded view of the room. Request the three newest parent posts only on expansion.
const LATEST_POSTS = 3;
function latestPosts(link, current, patientId) {
  const list = el("div", null, "sheet-posts-list");
  const box = el("details", null, "sheet-posts", el("summary", `直近の投稿（${LATEST_POSTS}件まで）`), list);
  const active = () => current() && box.isConnected;
  let started = false;
  async function read() {
    list.replaceChildren(el("p", "投稿を読込中…", "state-note is-loading", {role: "status"}));
    let timeline, problem = null;
    try {
      timeline = await readPatientRoom(linkedRoom(patientId, link), "latest");
    } catch (error) {
      if (active() && patientScopeDenied(error)) return invalidatePatient();
      problem = error;
    }
    if (!active()) return;
    if (!timeline) return list.replaceChildren(readProblem("直近の投稿を読み込めませんでした。", problem, read));
    const rows = chronological(timeline.items).slice(-LATEST_POSTS).reverse();
    list.replaceChildren(...rows.map(row => latestPost(row, expandOriginal =>
      active() && openLinkedMessage(row.project_id, row.message_id, {patient: patientId, room: link, expandOriginal}).catch(fail))));
    if (!rows.length) list.append(el("p", "保存済みの投稿はありません。", "hc-quiet"));
  }
  box.addEventListener("toggle", () => {
    if (!box.open || started) return;
    started = true;
    return read();
  });
  return box;
}
function latestPost(row, open) {
  const deleted = row.body_state === "deleted", original = !deleted && Boolean(row.body_text);
  const from = [row.sender_name || "投稿者未取得", !deleted && row.organization, !deleted && row.profession, roomSource(row)]
    .filter(Boolean).join(" · ");
  return el("button", null, "sheet-post", {type: "button", onclick: () => open(original)},
    el("span", `${postTime(row.posted_at_ts)}　${from}`, "hc-quiet"), postFacilityMatch(row),
    el("span", original ? "　原文を開く" : "　投稿を開く"), postBody(row));
}
function readSheetBrief(patient, project, {section, page, compare, visit, digest, signal, checkSnapshot, onError = () => null} = {}) {
  const params = {patient, project, section, page};
  if (compare !== undefined) params.compare = compare;
  if (visit !== undefined) params.visit = visit;
  if (digest !== undefined) params.digest = digest;
  return patientApi("hc/sheet-brief", scopeParams(params), signal, checkSnapshot).catch(onError);
}
// Requests before and after the last visit stay apart; a post without a time is put in neither.
function requestsBySince(items, since, origin) {
  const groups = [[`${origin}より後の依頼`, []], [`${origin}より前からの依頼`, []], ["投稿日時未確認の依頼", []]];
  for (const item of items) groups[item.posted_at_ts == null ? 2 : item.posted_at_ts >= since ? 0 : 1][1].push(item);
  return groups.flatMap(([label, rows]) => rows.map(item => ({...item, group: [label, item.group].filter(Boolean).join(" · ")})));
}
function sheetBriefMatches(result, patientId, link) {
  if (!result?.data || !link) return false;
  // The render names its rooms only for a paired channel; an absent key is the single room.
  const rendered = {project_id: link.project_id};
  if (Object.hasOwn(result.data, "project_ids")) rendered.project_ids = result.data.project_ids;
  const rooms = channelIds(link);
  // Check the room of every returned post, including panels not displayed in visit preparation.
  const inRoom = panel => !Array.isArray(panel?.items) || panel.items.every(item =>
    item == null || !Object.hasOwn(item, "project_id") || rooms.includes(item.project_id));
  return result.patient_id === patientId && result.mcs &&
    sameChannel(result.mcs, link) && result.mcs.kind === link.kind && result.mcs.since === link.since &&
    result.mcs.since_visit?.visit_id === link.since_visit?.visit_id &&
    result.mcs.from_guidance === link.from_guidance && result.mcs.guidance_missing === link.guidance_missing &&
    result.mcs.comparison_key === link.comparison_key && result.mcs.guidance_key === link.guidance_key &&
    result.mcs.comparison_visit?.visit_id === link.comparison_visit?.visit_id &&
    result.mcs.comparison_visit?.version === link.comparison_visit?.version &&
    sameChannel(rendered, link) && rooms.every(scopeAllowsProject) && inRoom(result.data.panel) && inRoom({items: result.data.now}) &&
    (!Array.isArray(result.data.sections) || result.data.sections.every(inRoom));
}
// A mismatch inside the response is retryable. It does not mean the patient or room changed.
function sheetBriefDataMatches(result, patientId, link) {
  return sheetBriefMatches(result, patientId, link) &&
    (!Object.hasOwn(result.data, "since") || result.data.since === link.since) &&
    (!result.snapshot || result.snapshot.generation_id === result.data.snapshot?.generation_id);
}
function validSheetBriefPanel(panel) {
  return Array.isArray(panel?.items) && panel.items.every(item => item && typeof item === "object" && !Array.isArray(item)) &&
    (panel.notes == null || Array.isArray(panel.notes));
}
// ``open`` shows a row's post; without it the rows carry no way out, as beside a report being written.
// ``places`` gives each panel its own heading and counts ({key: {target, title}}) instead of one shared grid, and
// ``pages`` the page to return to. ``onData`` gets the checked answer with its guard, or null when it cannot be shown.
async function sheetBrief(box, link, current, patientId, pending, {open = null, places = null, pages = {}, onError, signal, onData,
  retry = () => current() && openPatientTab(patientId, "sheet")} = {}) {
  const clear = () => {
    for (const place of Object.values(places || {})) {
      delete place.target.dataset.page;
      previsitWaiting(place, "MCS の記録は未確認です。");
    }
  };
  const unconfirmed = () => {
    clear();
    onData?.(null);
    box.replaceChildren(readProblem("MCS の記録を確認できませんでした。", null, retry));
  };
  // The two requests may straddle a room reassignment or a completed visit.
  const matches = result => sheetBriefDataMatches(result, patientId, link);
  const result = await (pending?.project === link.project_id ? pending.result : readSheetBrief(patientId, link.project_id));
  if (!current() || !box.isConnected) return;
  const data = matches(result) ? result.data : null;
  if (!Array.isArray(data?.sections) || !data.sections.length || data.since !== link.since ||
      !data.sections.every(section => section?.key && validSheetBriefPanel(section))) {
    clear();
    onData?.(null);
    box.replaceChildren(pending?.problem?.() || readProblem("MCS の記録を確認できませんでした。", null, retry));
    return false;
  }
  const grid = places ? null : el("div", null, "brief-grid");
  // The panels come from one read and repeat its caveats (not fetched, not analysed). Say each once above them, and
  // keep a warning that only one panel carries on that panel.
  const seen = new Map();
  for (const section of data.sections) {
    const bare = !section.items.length && section.body == null;
    const caveats = [...(section.head || []), ...(bare ? [section.empty] : [])].filter(line => /未(?:確認|取得|解析|完了)/.test(line || ""));
    for (const line of new Set([...(section.notes || []), ...caveats])) seen.set(line, (seen.get(line) || 0) + 1);
  }
  const common = new Set([...seen].filter(([, times]) => times > 1).map(([line]) => line));
  box.replaceChildren();
  if (common.size) box.append(panelNotes(common));
  if (grid) box.append(grid);
  clear();
  onData?.(data, () => current() && box.isConnected && matches(result));
  // The range or the room may have changed since the read. The old rows then go instead of opening a post.
  const opener = view => open && (row => {
    if (!current() || !box.isConnected) return;
    return matches(result) ? open(row, view) : unconfirmed();
  });
  const origin = link.from_guidance ? "前回の指導記録" : "前回の訪問";
  const changes = data.since == null ? "直近7日の変化" : `${origin}からの変化`;
  const trimmed = view => ({...view, title: view.key === "changes" ? changes : view.title,
    head: view.head?.filter(line => !common.has(line)).map(line =>
      link.from_guidance && view.key === "changes" ? line.replace("前回の訪問:", origin + ":") : line),
    notes: view.notes?.filter(line => !common.has(line)),
    // The short form still tells an unread panel from an empty one.
    empty: common.has(view.empty) ? "未確認" : view.empty,
    items: open ? view.items : view.items.map(item => ({...item, message_id: null}))});
  // Nothing found in an unfinished reading is not a count of zero.
  const counted = (view, {empty}) => {
    if (!view.items.length && /未確認|確認でき/.test(empty)) return /未確認/.test(view.empty) ? [] : ["有無は未確認です。"];
    // A panel of several pages says itself which rows this page holds.
    const range = view.head?.map(line => /^全(\d+)件中 (.+)$/.exec(line)).find(Boolean);
    if (range) return [`${range[2]} / ${range[1]}件`];
    if (!Number.isSafeInteger(view.total) || !Number.isSafeInteger(view.shown))
      return view.key === "signals" ? ["総数未確認"] : [];
    // Paired replies have ranges per room. A page's length alone cannot tell where it starts.
    if (view.key === "replies" && view.page > 0)
      return [`表示${view.shown}件 / ${view.total}件`, ...(view.head || []).filter(line => /全\d+件中 /.test(line))];
    // In a paired channel the shorter room may already be exhausted.
    const end = view.key === "signals" && Number.isSafeInteger(view.more) ? view.total - view.more : view.shown;
    return [shownCount(view.total, view.shown, end)];
  };
  const placed = (view, read) => ({...view, title: places[view.key].title,
    head: [...(view.key === "changes" && link.from_guidance ? [changes] : []), ...counted(view, read), ...(view.head || []).filter(line => !/全\d+件中 /.test(line))],
    items: view.key === "replies" && data.since != null ? requestsBySince(view.items, data.since, origin) : view.items});
  for (const section of data.sections) {
    // Later pages come from the same snapshot route, counted from the same last visit.
    const reads = panelReads(signal);
    const show = (target, view) => target.replaceChildren(
      renderPanel(places ? placed(trimmed(view), view) : trimmed(view), page => follow(target, page), opener(view)));
    const turn = async (target, page) => {
      if (!current() || !target.isConnected) return false;
      const request = reads.begin(() => current() && target.isConnected);
      if (places) target.closest(".previsit-check")?.querySelector(".brief-digest")?.remove();
      const matchesPage = answer => matches(answer) && answer.data.section === section.key &&
        data.snapshot?.generation_id && answer.data.snapshot?.generation_id === data.snapshot.generation_id &&
        answer.data.panel?.page === page && validSheetBriefPanel(answer.data.panel);
      const next = await readSheetBrief(patientId, link.project_id, {section: section.key, page,
        compare: link.comparison_key || (link.from_guidance ? link.guidance_key : places ? "visit" : undefined),
        visit: link.comparison_visit?.visit_id, signal: request.signal,
        checkSnapshot: answer => {
          if (!request.current() || !matchesPage(answer)) throw new Error("投稿の対象が変わりました。");
        },
        onError: error => request.current() && onError?.(error)});
      if (!request.current()) return false;
      if (!matchesPage(next)) {
        delete target.dataset.page;
        target.replaceChildren(el("h2", places ? places[section.key].title : trimmed(section).title),
          readProblem("MCS の記録の続きを確認できませんでした。", null, retry));
      } else {
        target.dataset.page = page;
        show(target, {...next.data.panel, key: section.key});
      }
      return true;
    };
    // The pager that was pressed goes with its page. The focus continues at the new page, or at the retry of a failed one.
    const follow = async (target, page) => {
      if (!await turn(target, page)) return;
      const at = document.activeElement;
      if (!current() || !target.isConnected || (at !== document.body && !target.contains(at))) return;
      const heading = target.querySelector("h2"), next = target.querySelector(".read-problem")?.querySelector("button") || heading;
      heading.tabIndex = -1;
      next.focus({preventScroll: true});
      heading.scrollIntoView({block: "nearest"});
    };
    const target = places ? places[section.key].target : el("div", null, "brief-item");
    show(target, section);
    grid?.append(target);
    if (pages[section.key] > 0 && pages[section.key] < section.pages) await turn(target, pages[section.key]);
  }
  return true;
}

// ---------- 訪問前の確認 ----------
// A panel without its rows still says which one it is.
function previsitWaiting(place, text) {
  place.target.replaceChildren(el("h2", place.title), el("p", text, "hc-quiet"));
  return place;
}
function previsitBaseline({since, since_visit: visit, guidance_missing: missing}) {
  if (missing) return "確定した指導の記録なし（直近7日）";
  if (since == null) return "前回なし（直近7日）";
  if (!visit) return postTime(since);
  const time = visit.actual_start_time || visit.start_time;
  return [longDay(visit.visit_date), time && ` ${time}`, visit.actual_start_time ? "" : time ? "（予定時刻を起点）" : "（時刻の記録なし・当日0時を起点）",
    ` ・ ${kindLabel(visit.kind)}`].filter(Boolean).join("");
}
// Keep the read and the mark on the same visit revision. Only the ledger can establish actual order.
async function readCarryovers(patientId, visit, {includeClosed = false} = {}) {
  const target = visit?.visit_id;
  const {items} = await api("hc/visit-carryovers", {patient: patientId, ...target ? {target} : {}});
  if (!Array.isArray(items) || items.some(item => item.patient_id !== patientId ||
    target && (item.target_id !== target || visit.version != null && item.target_version !== visit.version ||
      !["earlier", "unknown", "exclude"].includes(item.order)))) throw new Error("訪問が変わりました。画面を更新してください。");
  return items.filter(item => (includeClosed || item.state === "open") && item.from_visit_id !== target);
}
function carryoverOrder(item, visit) {
  if (!visit?.visit_date) return "earlier";
  if (item.from_visit_date > visit.visit_date || item.from_visit_id === visit.visit_id) return "exclude";
  if (visit.visit_id) return item.order;
  // A new appointment has no reliable times and can only be used to prepare a purpose.
  return item.from_visit_date === visit.visit_date || item.from_actual_end_next_day &&
    shiftDay(item.from_visit_date, 1) === visit.visit_date ? "unknown" : "earlier";
}
async function openCarryovers(patientId, visit = null) {
  const items = await readCarryovers(patientId, visit);
  const earlier = [], unknown = [];
  for (const item of items) {
    const order = carryoverOrder(item, visit);
    if (order === "earlier") earlier.push(item);
    else if (order === "unknown") unknown.push(item);
  }
  return {earlier, unknown};
}
function carryoverReview(item) {
  return item.recheck ? chip("実績を再確認", "warn") : null;
}
function carryoverOrderHeading(items, visit) {
  const label = items.every(row => row.from_visit_date === visit?.visit_date) ? "同日の訪問" : "日をまたぐ訪問を含む";
  return `${label}・順序未確認（${items.length}件）`;
}
function carryoverReason(item) {
  return el("p", item.order_reason || "両方の訪問の実績を確かめてください。", "hc-quiet");
}
async function markCarryover(item, visit, action, quiet = false) {
  const actor = hc.actor, withdraw = action === "withdrawn";
  const source = withdraw ? visit.version : item.from_visit_version;
  const target = withdraw ? null : visit.visit_id, version = withdraw ? null : visit.version;
  if (!withdraw && (item.order !== "earlier" || item.target_id !== target || item.target_version !== version) ||
      !Number.isInteger(source) || !Number.isInteger(item.version)) throw new Error("訪問の実績を確認して画面を更新してください。");
  return hcPost("visit_carryover.mark", {
    carryover: item.carryover_id, action, expected_version: item.version, expected_source_version: source,
    ...withdraw ? {} : {visit: target, expected_visit_version: version},
  }, {quiet, verify: data => {
    const mark = data?.mark;
    return Number.isInteger(mark?.mark_id) && mark.mark_id > 0 && mark.carryover_id === item.carryover_id &&
      mark.actor === actor && mark.action === action && mark.visit_id === target &&
      mark.visit_version === version && mark.source_version === source;
  }});
}
function carryoverSource(patientId, item, current) {
  const time = item.from_actual_start_time || (item.from_start_time && item.from_start_time + "予定");
  return el("button", `${item.from_visit_date}${time ? " " + time : ""}の訪問を見る`, "text-button", {type: "button",
    onclick: () => current() && setScreen("patients", {patient: patientId, tab: "visits",
      section: {visit: item.from_visit_id, date: item.from_visit_date}})});
}
function previsitCarryovers(patientId, visit, current, onError) {
  const box = el("div", null, "previsit-lines");
  const row = item => el("div", null, "", {"data-onsite-carryover": String(item.carryover_id)},
    el("p", item.body), carryoverReview(item), carryoverSource(patientId, item, current),
    item.carried ? chip(`持越し ${item.carried}回・未確認`, "warn") : null,
    ...(item.marks || []).filter(mark => !mark.recheck && mark.action === "carried" && mark.note)
      .map(mark => el("p", `${postTime(mark.at)}　${mark.note}`, "hc-quiet")));
  let turn = 0;
  const load = async () => {
    const request = ++turn;
    box.replaceChildren(el("p", "申し送りを読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const {earlier, unknown} = await openCarryovers(patientId, visit);
      if (!current() || request !== turn) return;
      const items = [...earlier, ...unknown];
      box.replaceChildren(el("h4", "未確認の申し送り（比較期間より前も含む）"),
        el("p", items.length ? `申し送り　${shownCount(items.length, items.length)}` :
          "未確認の申し送りはありません。", "hc-quiet"), ...earlier.map(row));
      if (unknown.length) box.append(el("h4", carryoverOrderHeading(unknown, visit)),
        ...unknown.map(item => el("div", null, "", row(item), carryoverReason(item))));
      const carryoverIds = items.map(item => item.carryover_id);
      for (const mod of hc.visitModules(visit?.kind)) {
        if (mod.outcomeSection) {
          const node = mod.outcomeSection(patientId, current, carryoverIds);
          if (node) box.append(node);
        }
      }
    } catch (error) {
      if (request !== turn) return;
      onError(error);
      if (current()) box.replaceChildren(readProblem("申し送りを読み込めませんでした。", error, load));
    }
  };
  box.refreshCarryovers = () => {
    if (current() && !preserveEditors(box, load, "申し送り")) return load();
  };
  return {box, ready: load()};
}
// What to check before a visit, in one order: open questions, changes, each module's own part, what was carried over.
// The MCS snapshot and the ledger are read side by side, so a failed one leaves the other on screen. Read on opening.
// ``project`` is the linked room, null for none, undefined when the caller does not know.
function previsitCheck(patient, visit, project, current, label = "訪問前の確認", run = null) {
  // Where the reader left the check to open a post. Only the place is kept: coming back reads the contents again.
  const id = patient.patient_id, place = run?.back || hc.previsitPlace;
  let resume = place?.patient === id && place.valid() && (!place.run || run?.back === place) ? place : null;
  hc.previsitPlace = null;
  const box = el("details", null, "hc-details previsit-check", el("summary", label));
  const mcsReads = panelReads();
  let cycle = 0, referenceOwner;
  const load = async () => {
    const back = resume?.valid() ? resume : null;
    resume = null;
    const turn = ++cycle, range = careScopeGuard(), selected = hc.patient;
    const sameReader = () => selected === hc.patient && range();
    const ownsVisit = () => referenceOwner === turn && box.isConnected && current() && sameReader();
    referenceOwner = turn;
    const expire = () => {
      referenceOwner = null;
      ++cycle;
      mcsReads.cancel();
      box.replaceChildren(box.querySelector("summary"), el("p", "閲覧範囲が変わりました。画面を更新してください。", "state-note"));
      box.closest(".visit-run")?.expireVisit?.();
      return false;
    };
    const active = () => turn === cycle && current() && box.open && box.isConnected && (sameReader() || expire());
    const onDenied = () => {if (ownsVisit()) expire();};
    const onError = error => {
      if (patientScopeDenied(error) || [401, 403].includes(error?.status)) onDenied();
      return null;
    };
    const readAt = Date.now() / 1000;
    const head = el("div"), notices = el("div"), status = el("div", null, "sheet-brief");
    const place = title => previsitWaiting({title, target: el("div", null, "brief-item")}, "読み込んでいます…");
    const places = {signals: place("未解消のシグナル"), replies: place("連絡・返答の確認"), changes: place("MCSの投稿・記録")};
    const part = (title, ...nodes) => el("section", null, "previsit-part", el("h4", title), ...nodes);
    const changeSection = part("前回からの変化", places.changes.target);
    const heading = (mcs, room, at) => {
      changeSection.querySelector("h4").textContent = mcs && mcs.since == null ? "直近7日の変化" : "前回からの変化";
      head.replaceChildren(kv([
        ["患者", `${patient.name || "氏名未取得"}（患者ID ${id}）`],
        ["今回の訪問", visit ? `${visitWhen(visit)} ・ ${kindLabel(visit.kind)}` : "予定なし"],
        [mcs?.from_guidance ? "前回の指導記録" : "比較の起点", mcs ? previsitBaseline(mcs) : "未確認"],
        ["MCSの記録", at == null ? room : `${postTime(at)} 時点`], ["台帳の読取り", postTime(readAt)]]));
    };
    const unread = (text, node) => {
      heading(null, text);
      for (const place of Object.values(places)) previsitWaiting(place, "MCS の記録は未確認です。");
      status.replaceChildren(node);
    };
    const readMcs = async (compare = "guidance", returning = false) => {
      const {current: live, signal} = mcsReads.begin(active);
      heading(null, "読込中");
      for (const place of Object.values(places)) {
        delete place.target.dataset.page;
        previsitWaiting(place, "読み込んでいます…");
      }
      notices.replaceChildren();
      box.querySelector(".brief-digest")?.remove();
      status.replaceChildren(el("p", "MCS の記録を読み込んでいます。", "state-note is-loading", {role: "status"}));
      // A room that was moved is looked up again, never asked for under its old number.
      const retry = () => {
        if (!live()) return;
        project = undefined;
        return readMcs(compare === "visit" ? "visit" : "guidance");
      };
      if (project === undefined) {
        const sheet = await patientApi("hc/sheet", scopeParams({patient: id, part: "overview"}), signal).catch(onError);
        if (!live()) return;
        if (sheet?.patient?.patient_id !== id || !sheet.mcs)
          return unread("未確認", readProblem("MCS の部屋を確認できませんでした。", null, retry));
        const rooms = channelIds(sheet.mcs);
        project = rooms.length && rooms.every(scopeAllowsProject) ? sheet.mcs.project_id : null;
      }
      if (project === null || !scopeAllowsProject(project))
        return unread("未連携または閲覧範囲外", el("p", "MCS の部屋を確認できないため、変化と連絡は確認していません。", "state-note"));
      if (returning && back?.link.project_id === project && back.link.comparison_visit?.visit_id === visit?.visit_id &&
          back.link.comparison_visit?.version === visit?.version)
        compare = back.link.comparison_key || (back.link.from_guidance ? back.link.guidance_key : "visit");
      // A late answer, or one for another patient or room, must not become the time the whole screen is shown at.
      const matches = answer => answer?.patient_id === id && answer.mcs?.project_id === project &&
        answer.mcs.comparison_visit?.visit_id === visit?.visit_id &&
        (visit?.version == null || answer.mcs.comparison_visit?.version === visit.version) &&
        (compare === "guidance" ? !answer.mcs.guidance_key || answer.mcs.from_guidance || answer.mcs.guidance_missing :
          compare === "visit" ? !answer.mcs.from_guidance && !answer.mcs.guidance_missing :
          (answer.mcs.from_guidance || answer.mcs.guidance_missing) &&
            (answer.mcs.comparison_key || answer.mcs.guidance_key) === compare) &&
        sheetBriefDataMatches(answer, id, answer.mcs);
      const rejected = error => live() && onError(error);
      const result = await readSheetBrief(id, project, {compare, visit: visit?.visit_id, digest: "fixed", signal, onError: rejected, checkSnapshot: answer => {
        if (!live() || !matches(answer)) throw new Error("投稿の対象が変わりました。");
      }});
      if (!live()) return;
      const data = result?.data, link = matches(result) ? result.mcs : null;
      heading(link, "未確認", link && data?.snapshot?.generated_at);
      if (link) notices.append(...mcsRoomNotices(link));
      const sections = Array.isArray(data?.sections) ? data.sections.filter(section => section?.key in places) : null;
      const same = Boolean(returning && back && link && back.generation && back.generation === data?.snapshot?.generation_id &&
        sheetBriefMatches(result, id, back.link));
      // Settling a draft can outlive the operator, comparison or room that opened it.
      const leave = (position, follow) => leaveEditors(hc.page, () => {
        hc.previsitPlace = {patient: id, valid: careScopeGuard(), link, generation: data.snapshot?.generation_id, ...position,
          run: run?.target()};
        return follow().catch(fail);
      }, {current: () => live() && matches(result)});
      // A refusal closes this check. The sheet or the visit around it decides for itself.
      const showNow = (answer, valid) => {
        for (const old of notices.querySelectorAll(".patient-now")) old.remove();
        if (answer) notices.append(...linkedNow(answer, {patientId: id, link, signal, live: () => live() && valid(),
          denied: error => {rejected(error); return error?.code === "patient_link_changed" || !live();}}));
      };
      const shown = await sheetBrief(status, link || {project_id: project}, live, id,
        {project, result: link && {...result, data: {...data, sections}}}, {places, retry, signal, onError: rejected, onData: showNow,
          pages: same ? {[back.section]: back.page} : {},
          open: (row, view) => leave({section: view.key, page: view.page || 0, post: rowPost(row)},
            () => openLinkedMessage(row.project_id ?? link.project_id, row.message_id, {patient: id, room: link, expandOriginal: true}))});
      if (shown && live() && link && data?.state_comparison) {
        for (const mod of hc.visitModules(visit?.kind)) {
          if (!mod.stateBrief) continue;
          const comparison = mod.stateBrief(id, data.state_comparison, live);
          if (!comparison) continue;
          // Closing the check cancels rendering. A denial still belongs to this visit until a new read replaces it.
          comparison.onReferenceInvalid = (_error, denied) => {
            if (denied && (!box.open || live())) onDenied();
          };
          notices.append(comparison);
        }
      }
      if (shown && live() && link && (data?.digest?.length || data?.digest_state)) {
        for (const mod of hc.visitModules(visit?.kind)) {
          mod.deferBriefDigest?.(box, data, places, sections, live, {id, link, signal, onError: rejected});
        }
      }
      if (shown && live() && link?.guidance_key) {
        const guided = link.from_guidance || link.guidance_missing;
        const choice = link.guidance_unavailable ? "直近7日から" : "前回の指導記録から";
        const toggle = el("button", guided ? "前回の訪問から" : choice, "button", {type: "button"});
        toggle.onclick = async () => {
          if (!live()) return;
          await readMcs(guided ? "visit" : link.guidance_key);
          if (active() && document.activeElement === document.body)
            (head.querySelector("button") || status.querySelector("button"))?.focus({preventScroll: true});
        };
        head.append(toggle);
      }
      if (shown && live() && link && link.kind === "patient_room") {
        const states = el("button", "患者の状態を見る", "text-button", {type: "button"});
        states.onclick = () => live() && leave({section: "changes", page: Number(places.changes.target.dataset.page) || 0, states: true},
          () => openPatientRoom(id, link, "states"));
        head.append(states);
      }
      return same;
    };
    const owners = hc.visitModules(visit?.kind);
    const modules = owners.map(mod => mod.previsit?.(id, active, onError, visit)).filter(Boolean);
    const carryovers = hc.meta?.visit_purposes ? previsitCarryovers(id, visit, active, onError) : null;
    const onsiteNodes = [];
    if (visit) {
      for (const mod of owners) {
        const node = mod.onsiteChecks?.(patient, visit, active, {fallback: carryovers?.box});
        if (node) {
          node.onReferenceInvalid = onDenied;
          onsiteNodes.push(node);
        }
      }
    }
    const carried = [carryovers?.box, ...modules.map(module => module.carry)].filter(Boolean);
    box.append(el("div", null, "previsit-parts", head, notices, ...onsiteNodes, status,
      part("要確認・食い違い", el("div", null, "brief-grid", places.signals.target, places.replies.target), ...modules.map(module => module.check)),
      changeSection, ...modules.map(module => part(module.title, ...module.nodes)),
      carried.length ? part("前回の持越し", ...carried) : null));
    // Only the MCS page owns the return target. The ledger and its counts can finish independently.
    const before = document.activeElement;
    const same = await readMcs("guidance", true);
    // Back at the row that was open. Another room or another visit to compare with starts from the top instead.
    if (!same || !active() || document.activeElement !== before && document.activeElement !== document.body ||
        document.activeElement?.closest?.("input, textarea, select, dialog")) return;
    const target = (back.states ? head.querySelector(".text-button") :
      places[back.section].target.querySelector(`[data-post="${back.post}"]`)) || box.querySelector("summary");
    target.focus({preventScroll: true});
    target.scrollIntoView({block: "center"});
  };
  box.ontoggle = () => {
    if (!box.open) {
      if (hasEditors(box)) {
        // Keep in-flight reads and the draft alive while the reader decides whether to discard it.
        box.open = true;
        return leaveEditors(box, () => {box.open = false;}, {closing: true, current});
      }
      ++cycle;
      resume = null;
      mcsReads.cancel();
      box.replaceChildren(box.querySelector("summary"));
    } else if (box.children.length === 1) return load();
  };
  if (resume) box.open = true;
  return box;
}
hcNav.drawSheet = (...args) => drawSheet(...args);
hcNav.readSheetBrief = (...args) => readSheetBrief(...args);
