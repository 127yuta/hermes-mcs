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
  return String(value);
}
function visitHistoryEntry(item) {
  const when = item.visit_date ? visitWhen(item) : null;
  const row = el("details", null, "visit-change");
  const head = el("summary", null, "",
    el("b", item.kind_label),
    el("span", [when, `訪問番号 ${item.entity_id}`].filter(Boolean).join(" ・ ")),
    el("span", [postTime(item.at), item.actor].filter(Boolean).join(" ・ "), "hc-quiet"));
  row.append(head);
  row.ontoggle = () => {
    if (!row.open || row.childElementCount > 1) return;
    const changes = [];
    const names = {series_id: "繰り返し番号", staff_name: "担当者名"};
    for (const part of item.fields) {
      if (["created_at", "visit_id"].includes(part.field)) continue;
      if (item.kind === "visit.create" && !part.changed && (part.after == null || part.after === "")) continue;
      const title = names[part.field] || part.field;
      const value = visitChangeValue(part.field, part.after);
      const before = visitChangeValue(part.field, part.before);
      changes.push([title, part.changed ? (item.kind === "visit.create" ? "記入あり" : "変更あり") :
        item.kind === "visit.create" ? value : `${before} → ${value}`]);
    }
    for (const batch of item.batches || []) changes.push(["まとめ操作", `${batch.kind_label}（操作番号 ${batch.batch_id}）`]);
    row.append(changes.length ? kv(changes) : el("p", "変更項目の記録はありません。", "hc-quiet"));
  };
  return row;
}
function historyCard(patientId, current) {
  const title = "訪問予定の変更履歴";
  const box = el("div");
  const show = async () => {
    box.replaceChildren(el("p", "変更履歴を読み込んでいます…", "hc-quiet", {role: "status"}));
    try {
      const first = await api("hc/history/patient", {patient: patientId});
      if (!current() || !box.isConnected) return;
      const list = el("div", null, "visit-changes");
      if (!first.items.length) {
        box.replaceChildren(el("p", "訪問予定の変更履歴はまだありません。", "hc-quiet", {role: "status"}));
        return;
      }
      const pages = historyPages(list, first, visitHistoryEntry,
        offset => api("hc/history/patient", {patient: patientId, offset, through: first.through}),
        "以前の変更を表示", current);
      box.replaceChildren(list, pages);
      if (document.activeElement === document.body) list.querySelector("summary").focus({preventScroll: true});
    } catch (error) {
      if (current() && box.isConnected) box.replaceChildren(readProblem("訪問予定の変更履歴を読み込めませんでした。", error, show));
    }
  };
  const button = el("button", null, "text-button", {type: "button", onclick: () => {
    button.hidden = true;
    show();
  }}, icon("list"), el("span", "履歴を読む"));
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
  hc.page.reloadForActor = () => showHcPatient(id, "sheet");
  if (full) return completeSheet(layout, data, current, pending);
  const loading = el("div", null, "sheet-loading card");
  const sections = hc.modules.pharmacy?.sheet ? "訪問・処方・書類" : "訪問・担当・書類";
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
      loading.replaceChildren(readProblem(sections + "を取得できませんでした。", null, read));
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
const sheetDetailsKey = node => `${node.className}|${node.querySelector("summary")?.textContent.trim() || ""}`;
function sheetDetailsState(root) {
  return new Map([...root.querySelectorAll("details")].map(node => [sheetDetailsKey(node), node.open]));
}
function restoreSheetDetails(root, state) {
  for (const node of root.querySelectorAll("details")) {
    const key = sheetDetailsKey(node);
    if (state.has(key) && node.open !== state.get(key)) node.open = state.get(key);
  }
}
function sheetStamp(patientId, current) {
  const readAt = Date.now(), sameReader = patientReader(patientId, current);
  const active = () => stamp.isConnected && sameReader();
  const stamp = el("p", null, "hc-quiet sheet-stamp"), status = el("span", null, "", {role: "status"});
  const again = el("button", "読み直す", "text-button", {type: "button"});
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
      status.textContent = automatic ? "読み直せませんでした。前に読み込んだ内容を表示しています。"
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
// So does an open visit history, which the redraw would close.
const sheetInUse = () => Boolean(hasEditors(document.body) || pageDrafts.size ||
  document.querySelector('dialog[open], [aria-modal="true"]') || hc.page?.querySelector(".visit-changes") ||
  [...(hc.page?.querySelectorAll(".brief-item") || [])].some(item => item.dataset.page > 0));
async function replaceSheet(data, patientId, stamp) {
  const top = scroller().scrollTop, sections = sheetDetailsState(stamp.closest(".hc-sheet") || stamp);
  const focused = stamp.contains(document.activeElement);
  if (pendingSnapshotGeneration) {
    invalidateNavBadges();
    usePendingSnapshot();
    refreshNavBadges();
  }
  startPatientReads({defer: false});
  closeDetail();
  await drawPatientData(data, {patientId, tab: "sheet", current: hcTurn(), fullSheet: true});
  const sheet = hc.page?.querySelector(".hc-sheet");
  if (!sheet || hc.patient !== patientId) return;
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
  const flow = visitWork()?.patientFlow?.(patient.patient_id, current);
  const toolbar = el("div", null, "sheet-toolbar");
  if (flow) toolbar.append(flow);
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
  grid.append(toolbar);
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
  overview.append(contactCard);
  grid.append(overview);
  jump("連絡先", contactCard);
  return {grid, overview, go, jump};
}

function completeSheet({grid, overview, go, jump}, data, current, pending, collabRead) {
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
  const conversations = mcsCard(data.mcs, current, patient.patient_id, pending);
  const updates = el("div", null, "sheet-updates", conversations);
  grid.append(updates);
  if (conversations.querySelector(".sheet-brief")) jump("MCSの変化", conversations);
  jump("訪問", visitCard);
  if (typeof patientCollabCard === "function") {
    const collab = patientCollabCard(patient, current, collabRead);
    if (collab) updates.append(collab);
  }
  const related = el("div", null, "sheet-related");
  for (const [name, part] of Object.entries(data.modules)) {
    if (!hc.modules[name]?.sheet) continue;
    const section = hc.modules[name].sheet(part, go);
    if (name === "pharmacy") jump("処方", section);
    related.append(section);
  }
  const tools = el("div", null, "sheet-tools",
    filesCard(patient, data.files, data.file_rules, current), historyCard(patient.patient_id, current));
  if (documentsEnabled()) tools.append(patientDocumentsCard(patient.patient_id));
  tools.append(audioConsentCard(patient, current));
  related.append(tools);
  grid.append(related);
}
// A facility group room is shared by its residents: it is never drawn as one person's own room.
const groupLabel = residents => Number.isSafeInteger(residents) ? `施設グループ（入居者${residents}名）` : "施設グループ";
// A room whose MCS name has not been read yet is still named, never shown as "null".
const roomName = room => room?.patient_name || "名称を確認できない部屋";
function mcsRoomNotices(link) {
  const notice = [];
  if (link.kind === "facility_group") notice.push(el("p", `この MCS の部屋は${groupLabel(link.residents)}で共有しています。ほかの入居者についての投稿も含まれます。`, "state-note"));
  if (link.on_hold) notice.push(el("p", "もう一方の部屋は患者を確認できないため、確認できた部屋の記録だけを表示します。", "state-note"));
  return notice;
}
function mcsCard(link, current, patientId, pending) {
  const ids = channelIds(link);
  if (!ids.length || !ids.every(scopeAllowsProject)) return card("MCS のやりとり", [el("p", link.on_hold
    ? "MCSでこの患者の部屋を確認できないため、連携を保留しています。"
    : "MCS の患者と対応付けていないか、閲覧範囲の外です。", "hc-quiet")], {wide: true});
  const open = el("button", "MCSの投稿・背景を開く", "button"); open.type = "button";
  open.onclick = () => current() && openPatientRoom(patientId, link).catch(fail);
  const brief = el("div", null, "sheet-brief", el("p", "MCS の記録を読み込んでいます。", "state-note is-loading", {role: "status"}));
  sheetBrief(brief, link, current, patientId, pending);
  const posts = latestPosts(link, current, patientId);
  const group = link.kind === "facility_group";
  return card(`MCS のやりとり · ${roomName(link)}${group ? `（${groupLabel(link.residents)}）` : ""}`, [...mcsRoomNotices(link), posts, brief], {wide: true, actions: [open]});
}
// The posts themselves, beside what was drawn from them. One page of the timeline carries up to 50 whole posts and is
// a recorded view of the room, so it is read when the reader opens the section, not with every sheet.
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
      timeline = await readPatientRoom(linkedRoom(patientId, link));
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
    el("span", `${postTime(row.posted_at_ts)}　${from}`, "hc-quiet"),
    el("span", original ? "　原文を開く" : "　投稿を開く"), postBody(row));
}
function readSheetBrief(patient, project, {section, page, checkSnapshot, onError = () => null} = {}) {
  return patientApi("hc/sheet-brief", scopeParams({patient, project, section, page}), null, checkSnapshot).catch(onError);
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
    sameChannel(rendered, link) && rooms.every(scopeAllowsProject) && inRoom(result.data.panel) &&
    (!Array.isArray(result.data.sections) || result.data.sections.every(inRoom));
}
function validSheetBriefPanel(panel) {
  return Array.isArray(panel?.items) && panel.items.every(item => item && typeof item === "object" && !Array.isArray(item)) &&
    (panel.notes == null || Array.isArray(panel.notes));
}
async function sheetBrief(box, link, current, patientId, pending) {
  // The two requests may straddle a room reassignment or a completed visit.
  const matches = result => sheetBriefMatches(result, patientId, link);
  const result = await (pending?.project === link.project_id ? pending.result : readSheetBrief(patientId, link.project_id));
  if (!current() || !box.isConnected) return;
  const data = matches(result) ? result.data : null;
  if (!Array.isArray(data?.sections) || !data.sections.length || data.since !== link.since ||
      !data.sections.every(section => section?.key && validSheetBriefPanel(section))) {
    box.replaceChildren(pending?.problem?.() || readProblem("MCS の記録を確認できませんでした。", null,
      () => current() && openPatientTab(patientId, "sheet")));
    return false;
  }
  const grid = el("div", null, "brief-grid");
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
  box.append(grid);
  // Posts open from the timeline: the sheet does not carry the chat's selected patient.
  const changes = data.since == null ? "直近7日の変化" : "前回の訪問からの変化";
  const unlinked = view => ({...view, title: view.key === "changes" ? changes : view.title,
    head: view.head?.filter(line => !common.has(line)), notes: view.notes?.filter(line => !common.has(line)),
    // The short form still tells an unread panel from an empty one.
    empty: common.has(view.empty) ? "未確認" : view.empty,
    items: view.items.map(item => ({...item, message_id: null}))});
  for (const section of data.sections) {
    // Later pages come from the same snapshot route, counted from the same last visit.
    const show = (target, view) => target.replaceChildren(renderPanel(unlinked(view), async page => {
      target.dataset.page = page;
      const next = await readSheetBrief(patientId, link.project_id, {section: section.key, page});
      if (!current() || !target.isConnected) return;
      if (!matches(next) || next.data?.section !== section.key ||
          !data.snapshot?.generation_id || next.data.snapshot?.generation_id !== data.snapshot.generation_id ||
          next.data.panel?.page !== page || !validSheetBriefPanel(next.data.panel)) {
        delete target.dataset.page;
        target.replaceChildren(readProblem("MCS の記録の続きを確認できませんでした。", null,
          () => current() && openPatientTab(patientId, "sheet")));
        return;
      }
      show(target, {...next.data.panel, key: section.key});
    }));
    const target = el("div", null, "brief-item"); show(target, section); grid.append(target);
  }
  return true;
}
